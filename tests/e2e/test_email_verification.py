"""Offline tests for process-local verification and web authority."""
from concurrent.futures import ThreadPoolExecutor

import pytest

from dfsa.contracts.v03 import SubjectInput
from dfsa.service import email_verification as mail
from dfsa.service.orchestrator_v03 import SessionError

PERSON = {"name": "Alex", "organization": "Example University", "email": "alex@example.org"}
SUBJECT = SubjectInput(**PERSON)


@pytest.fixture
def inbox():
    now, messages = [0], []

    def deliver(address, code):
        messages.append((address, code))

    store = mail.EmailVerification(b"s" * 32, deliver, lambda: now[0])
    return store, now, messages


def test_expiry_and_cleanup(inbox):
    store, now, messages = inbox
    store.send("a", SUBJECT)
    now[0] = 300
    with pytest.raises(SessionError):
        store.verify("a", SUBJECT, messages[-1][1])
    store.send("a", SUBJECT)
    store.verify("a", SUBJECT, messages[-1][1])
    now[0] += 600
    with pytest.raises(SessionError):
        store.consume("a", SUBJECT)
    now[0] += 31 * 86400
    store.expire_due()
    assert not store._records and not store._total and not store._attempts


def test_resend_cannot_reset_failures(inbox, monkeypatch):
    store, now, messages = inbox
    codes = iter([1, 2, 3])
    monkeypatch.setattr(mail, "randbelow", lambda _: next(codes))
    store.send("a", SUBJECT)
    for _ in range(4):
        with pytest.raises(SessionError) as error:
            store.verify("a", SUBJECT, "000000")
        assert error.value.code == "otp_invalid"
    now[0] += 60
    store.send("a", SUBJECT)
    with pytest.raises(SessionError) as error:
        store.verify("a", SUBJECT, messages[0][1])
    assert error.value.code == "otp_locked"
    now[0] += 899
    for owner in ("a", "b"):
        with pytest.raises(SessionError) as error:
            store.send(owner, SUBJECT)
        assert error.value.status_code == 429
    now[0] += 1
    store.send("b", SUBJECT)


def test_failed_deliveries_count_for_both_limits(inbox):
    store, now, _ = inbox

    def fail(*_):
        raise TimeoutError("private")

    store._deliver = fail
    other = SubjectInput(**{**PERSON, "email": "other@example.org"})
    for _ in range(5):
        with pytest.raises(SessionError) as error:
            store.send("a", SUBJECT)
        assert error.value.code == "delivery_failed" and not store._records
        for owner, subject in (("b", SUBJECT), ("a", other)):
            with pytest.raises(SessionError) as error:
                store.send(owner, subject)
            assert error.value.status_code == 429
        now[0] += 60
    for owner, subject in (("b", SUBJECT), ("a", other)):
        with pytest.raises(SessionError) as error:
            store.send(owner, subject)
        assert error.value.status_code == 429
    assert len(store._total) == 5


def test_global_budget(inbox):
    store, now, messages = inbox
    for i in range(150):
        store.send(str(i), SubjectInput(**{**PERSON, "email": f"u{i}@example.org"}))
        now[0] += 1
    now[0] = 31 * 86400 - 1
    with pytest.raises(SessionError) as error:
        store.send("a", SUBJECT)
    assert error.value.code == "mail_budget" and len(messages) == 150
    now[0] = 31 * 86400
    store.send("a", SUBJECT)


def test_atomic_send_verify_consume(inbox):
    store, _, messages = inbox
    def attempt(action):
        try:
            action()
            return True
        except SessionError:
            return False
    with ThreadPoolExecutor(4) as pool:
        for action in (lambda: store.send("a", SUBJECT),
                       lambda: store.verify("a", SUBJECT, messages[0][1]),
                       lambda: store.consume("a", SUBJECT)):
            assert sum(pool.map(attempt, [action] * 4)) == 1
    assert len(messages) == 1


def test_provider_rate_applies_across_sessions(inbox):
    store, now, messages = inbox
    other = SubjectInput(**{**PERSON, "email": "other@example.org"})
    store.send("a", SUBJECT)
    with pytest.raises(SessionError) as error:
        store.send("b", other)
    assert error.value.code == "mail_busy" and len(messages) == 1
    now[0] += 1
    store.send("b", other)


@pytest.mark.parametrize("missing", ["DFSA_EMAILJS_PUBLIC_KEY", "DFSA_EMAILJS_PRIVATE_KEY", "DFSA_OTP_SECRET"])
def test_emailjs_requires_all_credentials(monkeypatch, missing):
    for key in ("DFSA_EMAILJS_PUBLIC_KEY", "DFSA_EMAILJS_PRIVATE_KEY", "DFSA_OTP_SECRET"):
        monkeypatch.setenv(key, "s" * 32)
    monkeypatch.delenv(missing)
    assert mail.EmailVerification.from_env() is None


@pytest.mark.parametrize("status, text", [(429, "private error"), (403, "denied"), (200, "unexpected")])
def test_emailjs_request_and_failure_redaction(monkeypatch, status, text):
    requests = []

    def post(url, **kwargs):
        requests.append((url, kwargs))
        if len(requests) == 1:
            return mail.httpx.Response(200, text="OK")
        return mail.httpx.Response(status, text=text)

    monkeypatch.setattr(mail.httpx, "post", post)
    deliver = mail.emailjs_sender("synthetic-public", "synthetic-private")
    deliver(PERSON["email"], "012345")
    url, options = requests[0]
    assert url == "https://api.emailjs.com/api/v1.0/email/send" and not options["follow_redirects"]
    assert options["json"] == {
        "user_id": "synthetic-public", "accessToken": "synthetic-private",
        "service_id": "dfsa_email_service", "template_id": "dfsa_email_verification",
        "template_params": {"to_email": PERSON["email"], "otp_code": "012345"},
    }
    with pytest.raises(RuntimeError, match="^Delivery unavailable$"):
        deliver(PERSON["email"], "012345")


@pytest.mark.parametrize("status, category", [
    (200, "accepted"), (400, "bad_request"), (401, "unauthorized"), (403, "access_denied"),
    (404, "not_found"), (422, "invalid_parameters"), (429, "rate_limited"), (503, "provider_error"),
    (302, "unexpected_response"), (None, "timeout"), (None, "transport_error"), (None, "client_error"),
])
def test_emailjs_diagnostics_are_allowlisted(monkeypatch, caplog, status, category):
    monkeypatch.setenv("DFSA_EMAILJS_PUBLIC_KEY", "public-marker")
    monkeypatch.setenv("DFSA_EMAILJS_PRIVATE_KEY", "private-marker")
    monkeypatch.setenv("DFSA_OTP_SECRET", "s" * 32)
    store = mail.EmailVerification.from_env()
    caplog.set_level("INFO", logger=mail.logger.name)

    def post(url, **kwargs):
        payload = kwargs["json"]
        if payload.get("user_id") != "public-marker" or payload.get("accessToken") != "private-marker":
            pytest.fail("Unexpected credential mapping")
        if status is None:
            error = {"timeout": mail.httpx.ReadTimeout, "transport_error": mail.httpx.ConnectError,
                     "client_error": ValueError}[category]
            raise error(str(payload))
        return mail.httpx.Response(status, text="OK" if status == 200 else str(payload))

    monkeypatch.setattr(mail.httpx, "post", post)
    if status == 200:
        store.send("a", SUBJECT)
    else:
        with pytest.raises(SessionError) as error:
            store.send("a", SUBJECT)
        assert error.value.code == "delivery_failed"
        assert not store._records
    assert caplog.messages == [f"emailjs_send status={status or 'none'} category={category}"]
    assert not caplog.records[0].exc_info


def test_emailjs_private_key_rejection(monkeypatch, caplog):
    def post(*args, **kwargs):
        return mail.httpx.Response(403, text="Missing or invalid Private Key provided.")

    monkeypatch.setattr(mail.httpx, "post", post)
    with pytest.raises(RuntimeError, match="^Delivery unavailable$"):
        mail.emailjs_sender("public-marker", "private-marker")(PERSON["email"], "012345")
    assert caplog.messages == ["emailjs_send status=403 category=private_key_rejected"]

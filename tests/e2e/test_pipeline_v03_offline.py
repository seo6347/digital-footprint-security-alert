"""Exercise ST5 through the actual modules with offline provider and site transports."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from email.message import Message
from io import BytesIO
import json
from pathlib import Path
from runpy import run_path
from secrets import token_urlsafe
import socket
from threading import Barrier, local
from urllib.error import URLError
from urllib.parse import parse_qs, urlsplit
from urllib.request import HTTPHandler, HTTPSHandler
from urllib.response import addinfourl

import pytest

from dfsa.contracts.v03 import (
    AnalysisRequest, ConfirmationResponse, DFSAResult, SessionState, Status, SubjectInput,
)
from dfsa.modules.explorer.runner_v03 import Limits
from dfsa.modules.risk import analysis_v03
from dfsa.service.orchestrator_v03 import OrchestratorV03, SessionError


_ROOT = Path(__file__).parents[1]
_ST4 = run_path(str(_ROOT / "integration" / "test_v03_context_profiling_integration.py"))
_ST3 = _ST4["ST3"]
_EXPLORER = _ST3["_EXPLORER"]
MAIN, PEOPLE, PROFILE, EMAIL = (_ST4[key] for key in ("MAIN", "PEOPLE", "PROFILE", "EMAIL"))
SUBJECT = SubjectInput(name="Alex Kim", organization="Example University", email=EMAIL)
OWNER = "trusted-browser-owner"
SERPAPI_KEY = "synthetic-serpapi-secret"


@pytest.fixture(autouse=True)
def deny_network(monkeypatch):
    """Allow only the local wakeup socketpair that Windows asyncio creates."""
    marker = local()
    socketpair, connect = socket.socketpair, socket.socket.connect

    def forbidden(*args, **kwargs):
        pytest.fail("ST5 must use the offline site and provider transports")

    def local_pair(*args, **kwargs):
        marker.pairing = True
        try:
            return socketpair(*args, **kwargs)
        finally:
            marker.pairing = False

    def guarded_connect(sock, address):
        if getattr(marker, "pairing", False) and address[0] in ("127.0.0.1", "::1"):
            return connect(sock, address)
        return forbidden()

    for name in ("getaddrinfo", "gethostbyname", "gethostbyname_ex", "gethostbyaddr", "create_connection"):
        monkeypatch.setattr(socket, name, forbidden)
    for name in ("connect_ex", "sendto"):
        monkeypatch.setattr(socket.socket, name, forbidden)
    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
    monkeypatch.setattr(socket, "socketpair", local_pair)
    monkeypatch.setattr(HTTPHandler, "http_open", forbidden)
    monkeypatch.setattr(HTTPSHandler, "https_open", forbidden)
    monkeypatch.setattr("httpx.HTTPTransport.handle_request", forbidden)
    monkeypatch.setattr("httpx.AsyncHTTPTransport.handle_async_request", forbidden)


@pytest.fixture
def search_wire(monkeypatch):
    monkeypatch.setenv("SERPAPI_API_KEY", SERPAPI_KEY)
    monkeypatch.setenv("DFSA_SERPAPI_NO_CACHE", "0")
    requests = []

    def install(*, result=None, status=200, location=None, payload=None, failure=None):
        def send(self, request):
            parts = urlsplit(request.full_url)
            requests.append((parts.hostname, parts.path, parse_qs(parts.query)))
            assert (parts.scheme, parts.hostname, parts.path) == ("https", "serpapi.com", "/search.json")
            if failure is not None:
                raise failure
            headers = Message()
            if location:
                headers["Location"] = location
            body = payload if payload is not None else {
                "search_metadata": {"status": "Success"},
                "organic_results": [{"link": result, "position": 1}] if result else [],
            }
            response = addinfourl(BytesIO(json.dumps(body).encode()), headers, request.full_url, status)
            response.msg = "synthetic provider response"
            return response

        monkeypatch.setattr(HTTPSHandler, "https_open", send)
        return requests

    return install


def setup(routes=None, *, scope=MAIN, limits=Limits(), gateway=None, rules=None, synthetic_renderer=None):
    clock = _EXPLORER["Clock"]()
    if routes is None:
        routes = _ST4["site"]()
    wire = _EXPLORER["Network"](
        clock, _ST3["_RESPONSE"], routes, _EXPLORER["robots"]() if rules is None else rules,
    )
    service = OrchestratorV03(
        approved_scopes=(scope,), limits=limits, network_factory=lambda: wire,
        gateway=gateway, clock=clock, wall_clock=clock.utc, wait=clock.wait,
        synthetic_renderer=synthetic_renderer,
    )
    return service, wire, clock


def approve(service, state, url=MAIN, *, candidate_id=None, **consent):
    approval = {"origin": "direct_url", "scope_url": url}
    if candidate_id is not None:
        approval.update(origin="search_candidate", candidate_id=candidate_id)
    return service.approve(state.request_id, approval, owner=OWNER, revision=state.revision, **consent)


def advance(service, state):
    return service.advance(state.request_id, owner=OWNER, revision=state.revision)


def drive(service, view, clock):
    for _ in range(60):
        if view.state.phase != "running":
            return view.state
        if view.retry_after_seconds:
            clock.wait(view.retry_after_seconds)
        view = advance(service, view.state)
    pytest.fail("The static run did not reach a session boundary")


def respond(service, state, action):
    candidate_id = None if action == "defer" else state.confirmation.candidates[0].candidate_id
    return service.respond_confirmation(
        state.request_id, ConfirmationResponse(
            schema_version="v0.3", request_id=state.request_id, revision=state.revision,
            action=action, candidate_id=candidate_id,
        ), owner=OWNER,
    )


def assert_contract(result):
    assert DFSAResult.model_validate_json(result.model_dump_json()) == result
    if result.analysis:
        result.analysis.validate_against(AnalysisRequest(
            schema_version="v0.3", request_id=result.request_id, subject=result.subject, approval=result.approval,
            sources=result.exploration.sources, snapshots=result.exploration.snapshots, context=result.context,
        ))


def test_search_candidate_then_verified_analysis(search_wire):
    root = f"https://{urlsplit(MAIN).hostname}/"
    routes = {url.replace(MAIN, root, 1): html for url, html in _ST4["site"]().items()}
    search = search_wire(result=root + "people")
    service, wire, clock = setup(routes, scope=root)
    start = service.start(SUBJECT, owner=OWNER)
    candidate, = start.selectable_candidate_ids
    assert start.state.discoverability.outcome == "found"
    assert search[0][2]["q"] == ["Alex Kim Example University"]
    assert EMAIL not in repr(search) and wire.urls == []
    state = drive(service, approve(service, start.state, root, candidate_id=candidate), clock)
    assert state.phase == "completed"
    result = service.get_result(state.request_id, owner=OWNER)
    assert result.status == Status.SUCCESS
    assert result.affiliated_laboratory_discovered
    assert state.membership.method == "web_exact_email"
    assert result.analysis.personal_profile and result.analysis.organization_context
    assert SessionState.model_validate_json(state.model_dump_json()) == state
    assert_contract(result)
    diagnostics = service.get_diagnostics(state.request_id, owner=OWNER)
    assert diagnostics.discovery_queries == 1
    assert diagnostics.http_requests == len(wire.urls) == result.exploration.budget.requests_used
    assert diagnostics.acquired_snapshots == len(result.exploration.snapshots)
    assert diagnostics.personal_claims and diagnostics.organization_claims and diagnostics.relations
    assert diagnostics.gateway_calls == 0 and diagnostics.gateway_total_tokens is None
    assert EMAIL not in repr(asdict(diagnostics))
    final_revision = state.revision
    result.context.claims.clear()
    assert service.get_result(state.request_id, owner=OWNER).context.claims
    with pytest.raises(SessionError) as completed:
        service.advance(state.request_id, owner=OWNER, revision=final_revision)
    assert completed.value.status_code == 409
    assert len(wire.urls) == diagnostics.http_requests


@pytest.mark.parametrize("search_status", ["not_run", "failed", "not_found"])
def test_direct_approval_independent_of_discovery(search_status, search_wire):
    requests = search_wire(status=503 if search_status == "failed" else 200)
    service, wire, clock = setup()
    start = service.start(SUBJECT, owner=OWNER, discover=search_status != "not_run")
    assert len(requests) == (0 if search_status == "not_run" else 1)
    assert start.state.discoverability.outcome == {"not_run": "not_run", "failed": "indeterminate",
                                                  "not_found": "not_found"}[search_status]
    assert not wire.urls
    result = drive(service, approve(service, start.state), clock).result
    assert result.status == "success" and not result.affiliated_laboratory_discovered
    assert result.approved_target_match == {"not_run": "not_applicable", "failed": "indeterminate",
                                            "not_found": "not_matched"}[search_status]
    assert result.errors == result.profiling_errors == []
    assert_contract(result)


@pytest.mark.parametrize("action", ["confirm", "reject"])
def test_real_confirmation_defer_and_resume(action, monkeypatch):
    gateway_sent = []
    gateway = _ST4["gateway"](lambda _: [], gateway_sent, monkeypatch)
    service, wire, clock = setup(_ST4["site"](address=None), gateway=gateway)
    pending = drive(service, approve(service, service.start(SUBJECT, owner=OWNER, discover=False).state), clock)
    assert pending.phase == "awaiting_member_confirmation"
    prior = wire.urls
    assert pending.exploration.budget.requests_used == len(prior)
    assert _ST4["RESEARCH"] not in prior and not gateway_sent
    assert respond(service, pending, "defer").state == pending
    with pytest.raises(SessionError) as paused:
        advance(service, pending)
    assert paused.value.status_code == 409
    assert wire.urls == prior and gateway_sent == []
    restarted = respond(service, pending, action)
    with pytest.raises(SessionError) as duplicate:
        respond(service, pending, action)
    assert duplicate.value.status_code == 409
    result = drive(service, restarted, clock).result
    assert wire.urls[:len(prior)] == prior
    assert len(wire.urls) == len(set(wire.urls))
    assert {item.snapshot_id for item in pending.exploration.snapshots} <= {
        item.snapshot_id for item in result.exploration.snapshots
    }
    expected_scopes = {"personal", "organization"} if action == "confirm" else {"organization"}
    assert {payload["scope"] for _, payload in gateway_sent} == expected_scopes
    if action == "confirm":
        assert result.context.membership.method == "user_confirmed"
        evidence = {item.evidence_id: item for item in result.context.evidence}
        assert all(evidence[item.evidence_id] == item for item in pending.confirmation.evidence)
    else:
        assert result.context.membership.reason == "user_rejected"
        assert result.context.membership.method is None and not result.context.ownerships
        assert result.analysis.personal_profile is None
        assert not any(item.owner_id == result.subject.subject_id for item in result.context.claims)
        assert not any(result.subject.subject_id in (edge.from_id, edge.to_id) for edge in result.context.relations)
    assert_contract(result)


@pytest.mark.parametrize(("b_approved", "c_enabled", "c_approved", "factchat"), [
    (False, False, True, "unused"),
    (True, True, False, "unused"),
    (False, True, True, "applied"),
    (True, True, True, "fallback"),
])
def test_independent_hybrid_approval_survives_confirmation(
    b_approved, c_enabled, c_approved, factchat, monkeypatch,
):
    from dfsa.modules.risk.llm_adapter_v03 import FactChatAdapter, LLMRequestError

    b_calls, c_calls = [], []
    gateway = _ST4["gateway"](lambda _: [], b_calls, monkeypatch)
    monkeypatch.setenv("DFSA_C_FACTCHAT_API_KEY", "synthetic-factchat-key")

    def post(adapter, payload):
        wire = json.dumps(payload, ensure_ascii=False)
        assert all(secret not in wire for secret in (EMAIL, SUBJECT.name, adapter.config.api_key))
        c_calls.append(True)
        if factchat == "fallback":
            raise LLMRequestError("Synthetic gateway failure")
        items = []
        for item in json.loads(payload["messages"][1]["content"])["items"]:
            common = {"output_id": item["output_id"], "output_type": item["output_type"],
                      "title": "공개 정보 점검", "fact_refs": ["F1"]}
            if item["output_type"] == "awareness":
                common.update(explanation="[[F1]]의 공개 범위를 확인하세요.", safety_checks=["공개 범위를 점검하세요."])
            else:
                common.update(description="[[F1]]의 공개 필요성을 확인하세요.")
            items.append(common)
        return {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps({"items": items})}}]}

    monkeypatch.setattr(FactChatAdapter, "_post", post)
    service, _, clock = setup(_ST4["site"](address=None), gateway=gateway)
    start = service.start(SUBJECT, owner=OWNER, discover=False, use_analysis_llm=c_enabled)
    pending = drive(service, approve(service, start.state, profiling_llm_approved=b_approved,
                                     analysis_llm_approved=c_approved), clock)
    assert pending.phase == "awaiting_member_confirmation"
    assert respond(service, pending, "defer").state == pending
    assert not b_calls and not c_calls
    resumed = respond(service, pending, "confirm")
    result = drive(service, resumed, clock).result
    with pytest.raises(SessionError, match="Refresh"):
        advance(service, resumed.state)
    assert len(b_calls) == (2 if b_approved else 0)
    assert len(c_calls) == (1 if c_enabled and c_approved else 0)
    assert result.context.membership.method == "user_confirmed"
    assert result.context.evidence and result.context.relations
    assert result.analysis.personal_profile and result.analysis.organization_context
    assert_contract(result)
    rule = analysis_v03.run_analysis(AnalysisRequest(
        schema_version="v0.3", request_id=result.request_id, subject=result.subject, approval=result.approval,
        sources=result.exploration.sources, snapshots=result.exploration.snapshots, context=result.context,
    ))
    assert result.analysis.relationship_graph == rule.relationship_graph
    assert result.analysis.personal_profile == rule.personal_profile
    assert result.analysis.organization_context == rule.organization_context
    assert (result.analysis != rule) == (factchat == "applied")


@pytest.fixture
def web_environment(monkeypatch):
    for key in ("DFSA_EMAILJS_PUBLIC_KEY", "DFSA_EMAILJS_PRIVATE_KEY", "DFSA_OTP_SECRET", "DFSA_APPROVED_SCOPES",
                "DFSA_DEMO_MODE", "DFSA_DEMO_TARGETS", "DFSA_V03_LIVE_ENABLED",
                "SERPAPI_API_KEY", "DFSA_LLM_API_KEY", "DFSA_C_FACTCHAT_API_KEY",
                "RENDER", "RENDER_EXTERNAL_HOSTNAME", "DFSA_ALLOWED_HOSTS", "DFSA_DEPLOYMENT_PASSWORD"):
        monkeypatch.delenv(key, raising=False)


def web_client(service=None, *, base_url="http://localhost", auth=None):
    from fastapi.testclient import TestClient
    from dfsa.service.api_v03 import create_app

    client = TestClient(create_app(service=service), base_url=base_url)
    client.auth = auth
    return client


@pytest.fixture
def render_config(monkeypatch, web_environment):
    password = token_urlsafe(32)
    monkeypatch.setenv("RENDER", "true")
    monkeypatch.setenv("RENDER_EXTERNAL_HOSTNAME", "dfsa.example.onrender.com")
    monkeypatch.setenv("DFSA_DEPLOYMENT_PASSWORD", password)
    return "https://dfsa.example.onrender.com", ("dfsa", password)


def configure_mail(monkeypatch):
    from dfsa.service import email_verification
    monkeypatch.setenv("DFSA_EMAILJS_PUBLIC_KEY", "synthetic")
    monkeypatch.setenv("DFSA_EMAILJS_PRIVATE_KEY", "synthetic-private")
    monkeypatch.setenv("DFSA_OTP_SECRET", token_urlsafe(32))
    monkeypatch.setattr(email_verification, "emailjs_sender", lambda *_: lambda address, code: None)
    monkeypatch.setattr(email_verification, "randbelow", lambda _: 42)


def authenticate(client, subject):
    body = {"subject": subject, "consent": True}
    sent = client.post("/api/v03/email/send", json=body)
    assert sent.status_code == 200 and "httponly" in sent.headers["set-cookie"].lower()
    assert client.post("/api/v03/email/verify", json={**body, "code": "000042"}).status_code == 200
    return sent


def verified_start(client, subject):
    authenticate(client, subject)
    return client.post("/api/v03/sessions", json={"subject": subject, "consent": True})


def configure_web_scope(monkeypatch, scope):
    subject = {**SUBJECT.model_dump(), "email": EMAIL}
    monkeypatch.setenv("DFSA_APPROVED_SCOPES", json.dumps([scope]))
    configure_mail(monkeypatch)
    return subject


def test_owner_subject_consent_and_one_time_grant(web_environment, monkeypatch, caplog):
    configure_mail(monkeypatch)
    body = {"subject": {**SUBJECT.model_dump(), "email": EMAIL}, "consent": True}
    send, verify, start = "/api/v03/email/send", "/api/v03/email/verify", "/api/v03/sessions"
    for key in ("DFSA_DEMO_MODE", "DFSA_DEMO_TARGETS", "DFSA_V03_LIVE_ENABLED"):
        monkeypatch.setenv(key, "1")
    a, b = web_client(), web_client()
    assert a.post(start, json=body).status_code == 403
    assert a.post(start, json={**body, "search_approved": False}).status_code == 422
    assert a.post(send, json={**body, "consent": False}).status_code == 403
    sent = a.post(send, json=body)
    assert sent.status_code == 200
    address, code = EMAIL, "000042"
    payload = {**body, "code": code}
    assert b.post(verify, json=payload).status_code == 404
    assert a.post(start, json=body).status_code == 403
    checked = a.post(verify, json=payload)
    assert checked.status_code == 200
    assert a.post(verify, json=payload).status_code == 403
    assert b.post(start, json=body).status_code == 403
    for field, value in (("email", "other@example.org"), ("name", "Taylor"), ("organization", "Other")):
        assert a.post(start, json={**body, "subject": {**body["subject"], field: value}}).status_code == 403
    assert a.post(start, json={**body, "consent": False}).status_code == 403
    started = a.post(start, json=body)
    assert started.status_code == 200
    assert a.post(start, json=body).status_code == 403
    assert b.get(start + "/" + started.json()["request_id"]).status_code == 404
    for secret in (address, code):
        assert secret not in sent.text + checked.text + caplog.text


@pytest.mark.parametrize("status", [401, 429, 500])
def test_recover_search_failure_only_with_offered_scope(web_environment, monkeypatch, search_wire, status):
    subject = configure_web_scope(monkeypatch, MAIN)
    requests = search_wire(status=status)
    service, wire, clock = setup()
    client = web_client(service)
    pending = verified_start(client, subject).json()
    assert pending["direct_scopes"] == [MAIN] and not wire.urls
    path = f'/api/v03/sessions/{pending["request_id"]}/approve'
    def choose(url):
        return client.post(path, json={"revision": pending["revision"],
                                      "approval": {"origin": "direct_url", "scope_url": url}})
    assert choose("https://other.example.org/").status_code == 403 and not wire.urls
    current = choose(MAIN).json()
    final = DFSAResult.model_validate(drive_web(client, current, clock)["result"])
    assert final.approval.origin == "direct_url" and not final.affiliated_laboratory_discovered
    assert final.context.membership.method == "web_exact_email"
    assert len(requests) == 1 and wire.urls


@pytest.mark.parametrize("foreign_owner", [False, True])
def test_web_conflict_never_calls_gateways(web_environment, monkeypatch, foreign_owner):
    subject = configure_web_scope(monkeypatch, MAIN)
    routes = _ST4["site"](address="other@example.org")
    if foreign_owner:
        routes[PEOPLE] += f'<section><h2>Jamie Lee</h2><a href="mailto:{EMAIL}">Email</a></section>'
    b_calls, c_calls = [], []
    gateway = _ST4["gateway"](lambda _: [], b_calls, monkeypatch)
    web_factchat(monkeypatch, c_calls)
    service, _, clock = setup(routes, gateway=gateway)
    client = web_client(service)
    pending = verified_start(client, subject).json()
    path = f'/api/v03/sessions/{pending["request_id"]}/approve'
    running = client.post(path, json={
        "revision": pending["revision"], "approval": {"origin": "direct_url", "scope_url": MAIN},
        "profiling_llm_approved": True, "analysis_llm_approved": True,
    }).json()
    result = DFSAResult.model_validate(drive_web(client, running, clock)["result"])
    assert result.context.membership.status != "verified"
    assert not result.context.ownerships and not result.context.claims
    assert not b_calls and not c_calls and result.analysis is None


def drive_web(client, session, clock):
    for _ in range(60):
        if session["phase"] != "running":
            return session
        if session["retry_after_seconds"]:
            clock.wait(session["retry_after_seconds"])
        response = client.post(f'/api/v03/sessions/{session["request_id"]}/advance',
                               json={"revision": session["revision"]})
        assert response.status_code == 200
        session = response.json()
    pytest.fail("The web session did not reach a boundary")


def test_v03_web_requires_operator_configuration_and_hides_local_files(web_environment, monkeypatch):
    monkeypatch.setenv("SERPAPI_API_KEY", SERPAPI_KEY)
    client = web_client()
    assert client.get("/api/v03/config").json()["mode"] == "disabled"
    page, script = client.get("/"), client.get("/analysis.js")
    assert page.status_code == script.status_code == 200
    assert '<script src="analysis.js" defer></script>' in page.text
    assert page.text.count("<script") == 1
    assert '/api/v03/config' in script.text and '/api/v03/sessions' in script.text
    assert all(route not in page.text + script.text for route in ("/api/analyze", "/api/v0.3/sessions"))
    assert client.get("/.env").status_code == 404
    assert client.get("/api/v03/config", headers={"Host": "external.example.org"}).status_code == 400
    subject = {**SUBJECT.model_dump(), "email": EMAIL}
    result = client.post("/api/v03/sessions", json={"subject": subject, "consent": True})
    assert result.status_code == 503
    assert result.headers["cache-control"] == "no-store"
    invalid = client.post("/api/v03/sessions", json={"subject": subject, "demo": True})
    assert invalid.status_code == 422 and EMAIL not in invalid.text


@pytest.mark.parametrize(("host", "message"), [
    ("", "Render requires"),
    ("*", "explicit names"),
    ("https://dfsa.example.org", "explicit names"),
    ("dfsa.example.org:443", "explicit names"),
    ("dfsa.example.org", "DFSA_DEPLOYMENT_PASSWORD"),
])
def test_v03_render_rejects_incomplete_deployment_configuration(web_environment, monkeypatch, host, message):
    monkeypatch.setenv("RENDER", "true")
    monkeypatch.setenv("RENDER_EXTERNAL_HOSTNAME", host)
    with pytest.raises(RuntimeError, match=message):
        web_client()


def test_v03_render_protects_host_api_and_new_session_budget(render_config, monkeypatch):
    from dfsa.service import api_v03

    base_url, auth = render_config
    monkeypatch.setenv("DFSA_ALLOWED_HOSTS", "demo.example.org")
    monkeypatch.setenv("SERPAPI_API_KEY", SERPAPI_KEY)
    clock = iter([100] * 6 + [161])
    monkeypatch.setattr(api_v03, "monotonic", lambda: next(clock))
    client = web_client(base_url=base_url, auth=auth)
    for path in ("/", "/analysis.js", "/docs", "/api/v03/config", "/api/v03/sessions/unknown"):
        denied = client.get(path, auth=("dfsa", "incorrect"))
        assert denied.status_code == 401
        assert denied.headers["www-authenticate"] == 'Basic realm="DFSA Demo"'
        assert denied.headers["cache-control"] == "no-store"
    assert client.get("https://demo.example.org/").status_code == 200
    assert client.get("https://wrong.example.org/").status_code == 400
    for path in ("/", "/analysis.js", "/api/v03/config", "/.env"):
        response = client.get(path)
        assert auth[1] not in response.text and SERPAPI_KEY not in response.text
        assert response.status_code == (404 if path == "/.env" else 200)

    body = {"consent": True, "subject": {**SUBJECT.model_dump(), "email": EMAIL}}
    path = "/api/v03/sessions"
    denied = client.post(path, json=body, headers={"Origin": "https://other.example.org"})
    assert denied.status_code == 403 and EMAIL not in denied.text
    for _ in range(5):
        assert client.post(path, json=body, headers={"Origin": base_url}).status_code == 503
    throttled = client.post(path, json=body, headers={"Origin": base_url})
    assert throttled.status_code == 429 and int(throttled.headers["retry-after"]) > 0
    assert throttled.json()["detail"]["code"] == "dfsa_rate_limited"
    assert client.get("/api/v03/config").status_code == 200
    assert client.post(path, json=body, headers={"Origin": base_url}).status_code == 503


def web_factchat(monkeypatch, calls):
    from dfsa.modules.risk.llm_adapter_v03 import FactChatAdapter

    adapter = run_path(str(_ROOT / "modules" / "risk" / "test_hybrid_v03.py"))["SuccessAdapter"]()
    generate = adapter.generate
    monkeypatch.setenv("DFSA_C_FACTCHAT_API_KEY", "synthetic-demo-factchat")

    def record(request, prompt):
        calls.append(request.model_dump_json())
        return generate(request, prompt)

    monkeypatch.setattr(adapter, "generate", record)
    monkeypatch.setattr(FactChatAdapter, "from_env", lambda: adapter)


@pytest.mark.parametrize("late_profile", [False, True])
def test_strict_obfuscated_profile_uses_original_evidence(monkeypatch, late_profile):
    from dfsa.modules.profiling.pipeline_v03 import ProfilingState

    spelling = EMAIL.replace("@", "_at_")
    routes = _ST4["site"](address=None)
    routes[PROFILE] = routes[PROFILE].replace(
        "</h1>", f"</h1><section><h2>Contact me</h2><p>{spelling}</p></section>",
    )
    b_calls, c_calls = [], []
    gateway = _ST4["gateway"](lambda _: [], b_calls, monkeypatch)
    web_factchat(monkeypatch, c_calls)
    service, _, clock = setup(routes, gateway=gateway)
    state = service.start(SUBJECT, owner=OWNER, discover=False, use_analysis_llm=True,
                          require_public_email=True).state
    running = approve(service, state, profiling_llm_approved=True, analysis_llm_approved=True)
    if late_profile:
        # Simulate the linked profile becoming available only on re-review.
        pages = ProfilingState._pages
        with monkeypatch.context() as patch:
            patch.setattr(ProfilingState, "_pages", lambda self: {
                sid: page for sid, page in pages(self).items() if page.document.final_url != PROFILE
            })
            pending = drive(service, running, clock)
        assert pending.phase == "awaiting_member_confirmation" and not b_calls and not c_calls
        running = respond(service, pending, "confirm")
    result = drive(service, running, clock).result
    assert_contract(result)
    context = result.context
    assert context.membership.status == "verified"
    assert context.membership.method == ("user_confirmed" if late_profile else "web_exact_email")
    claim, = [item for item in context.claims if item.content.value == EMAIL]
    assert claim.ownership_ids and claim.owner_id == result.subject.subject_id
    evidence, = [item for item in context.evidence if item.quote == spelling]
    assert evidence.evidence_id in context.membership.evidence_ids
    assert evidence.evidence_id in claim.evidence_ids
    assert routes[PROFILE][evidence.start:evidence.end] == spelling
    assert b_calls and c_calls and result.analysis.personal_profile
    assert spelling not in str(b_calls) and spelling not in str(c_calls)


@pytest.mark.parametrize(("overrides", "tokens", "b_error", "c_mode"), [
    ({}, " ", None, "applied"),
    ({"profiling_llm_approved": False}, "", None, "applied"),
    ({"analysis_llm_approved": False}, "", None, "not_approved"),
    ({"profiling_llm_approved": False, "analysis_llm_approved": False}, "", None, "not_approved"),
    ({}, "invalid", "invalid_configuration", "applied"),
    ({}, "", "authentication", "timeout"),
    ({}, "", None, "response"),
    ({}, "", None, "validation"),
])
def test_direct_recovery_preserves_grants_and_reports_gateway_outcomes(
    web_environment, search_wire, monkeypatch, caplog, overrides, tokens, b_error, c_mode,
):
    from dfsa.modules.risk.llm_adapter_v03 import FactChatAdapter, LLMTimeoutError

    caplog.set_level("INFO", logger="uvicorn.error.dfsa.discovery.service")
    subject = configure_web_scope(monkeypatch, MAIN)
    search_wire(status=429)
    b_calls, c_calls = [], []
    gateway = _ST4["gateway"](lambda _: 401 if b_error == "authentication" else [], b_calls, monkeypatch)
    monkeypatch.setenv("DFSA_LLM_MAX_COMPLETION_TOKENS", tokens)
    monkeypatch.setenv("DFSA_C_FACTCHAT_API_KEY", "synthetic-demo-factchat")
    monkeypatch.setenv("DFSA_C_FACTCHAT_MODEL", "synthetic-model")

    def post(adapter, payload):
        c_calls.append(True)
        if c_mode == "timeout":
            raise LLMTimeoutError("private-provider-text")
        if c_mode == "response":
            return {"choices": []}
        items = []
        for item in json.loads(payload["messages"][1]["content"])["items"]:
            ref = "F999" if c_mode == "validation" else "F1"
            body = f"[[{ref}]] 관련 연락을 확인하세요."
            text = ({"description": body} if item["output_type"] == "recommendation"
                    else {"explanation": body, "safety_checks": ["발신자를 확인하세요."]})
            items.append(dict(output_id=item["output_id"], output_type=item["output_type"],
                              title="공개 정보 점검", fact_refs=[ref], **text))
        return {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps({"items": items})}}]}

    monkeypatch.setattr(FactChatAdapter, "_post", post)
    service, wire, clock = setup(gateway=gateway)
    client = web_client(service)
    pending = verified_start(client, subject).json()
    path = f'/api/v03/sessions/{pending["request_id"]}'
    pending = client.get(path).json()
    assert pending["direct_scopes"] == [MAIN] and not wire.urls and not b_calls and not c_calls
    running = client.post(path + "/approve", json={
        "revision": pending["revision"], "approval": {"origin": "direct_url", "scope_url": MAIN}, **overrides,
    }).json()
    end = drive_web(client, running, clock)
    final = DFSAResult.model_validate(end["result"])
    assert final.approval.origin == "direct_url" and not final.affiliated_laboratory_discovered
    assert final.context.claims and final.analysis.security_recommendations
    assert bool(b_calls) == (overrides.get("profiling_llm_approved", True) and tokens != "invalid")
    assert [e.code for e in final.profiling_errors] == (["gateway_" + b_error] if b_error else [])
    assert final.status == final.stages.profiling == ("partial_success" if b_error else "success")
    assert len(c_calls) == int(c_mode != "not_approved")
    outcome = c_mode if c_mode in {"applied", "not_approved"} else "rule_fallback"
    assert end["module_c_outcome"] == client.get(path).json()["module_c_outcome"] == outcome
    assert (final.analysis.security_recommendations[0].title == "공개 정보 점검") == (outcome == "applied")
    log, = [r.getMessage() for r in caplog.records if r.msg.startswith("discovery_status=")]
    assert f"module_b_gateway_attempts={len(b_calls)} module_b_error_category={b_error or 'none'}" in log
    assert f"module_c_gateway_attempts={len(c_calls)}" in log
    assert f"module_c_structured_response={c_mode in ('applied', 'validation')}" in log
    assert f"module_c_validation_completed={outcome == 'applied'}" in log
    assert f"module_c_outcome={outcome} module_c_error_category={c_mode if outcome == 'rule_fallback' else 'none'}" in log
    assert all(value not in log for value in (EMAIL, SUBJECT.name, MAIN, pending["request_id"], "000042"))
    assert all(value not in caplog.text for value in ("private-provider-text", "synthetic-demo-factchat", "test-st4-credential"))


@pytest.mark.parametrize(("hybrid", "legacy_flag"), [(True, False), (False, False), (True, True)])
def test_v03_demo_http_uses_approved_search_and_preserves_fallback(
    web_environment, search_wire, monkeypatch, hybrid, legacy_flag,
):
    root = f"https://{urlsplit(MAIN).hostname}/"
    subject = configure_web_scope(monkeypatch, root)
    if legacy_flag:
        monkeypatch.setenv("DFSA_DEMO_MODE", "1")
    search = search_wire(result=root + "people")
    b_calls, c_calls = [], []
    gateway = _ST4["gateway"](lambda _: [], b_calls, monkeypatch) if hybrid else None
    if hybrid:
        web_factchat(monkeypatch, c_calls)
    routes = {url.replace(MAIN, root, 1): html for url, html in _ST4["site"]().items()}
    service, wire, clock = setup(routes, scope=root, gateway=gateway)
    client = web_client(service)
    denied = client.post("/api/v03/sessions", json={"consent": True, "subject": {**subject, "email": "other@example.org"}})
    assert denied.status_code == 403 and not search and not wire.urls
    started = verified_start(client, subject)
    assert started.status_code == 200 and len(search) == 1 and not wire.urls
    path = f'/api/v03/sessions/{started.json()["request_id"]}'
    assert web_client(service).get(path).status_code == 404
    assert client.post(path + "/approve", json={"revision": 1, "approval": {
        "origin": "direct_url", "scope_url": "https://outside.example.org/",
    }}).status_code == 403
    end = drive_web(client, started.json(), clock)
    assert end["phase"] == "completed"
    final = DFSAResult.model_validate(end["result"])
    assert final.affiliated_laboratory_discovered
    assert final.context.membership.method == "web_exact_email"
    assert final.analysis.relationship_graph.edges and final.analysis.security_risk_awareness
    assert all(urlsplit(url).hostname == urlsplit(root).hostname for url in wire.urls)
    assert bool(b_calls) == hybrid and len(c_calls) == int(hybrid)
    assert end["module_c_outcome"] == ("applied" if hybrid else "disabled")
    assert EMAIL not in repr(search) and EMAIL not in repr(c_calls)
    assert "synthetic-demo-factchat" not in repr(end)
    assert any(item.title == "개인화된 공개 정보 점검" for item in final.analysis.security_risk_awareness) == hybrid


@pytest.mark.parametrize(("legacy_mode", "advanced", "expected"), [("0", False, "email"), ("", True, "email"), ("1", True, "email")])
def test_v03_web_ignores_legacy_mode_overrides(web_environment, monkeypatch, legacy_mode, advanced, expected):
    configure_web_scope(monkeypatch, MAIN)
    monkeypatch.setenv("DFSA_DEMO_MODE", legacy_mode)
    if advanced:
        monkeypatch.setenv("DFSA_V03_LIVE_ENABLED", "1")
    assert web_client().get("/api/v03/config").json()["mode"] == expected


@pytest.mark.parametrize("missing_search", [True, False])
def test_v03_demo_never_explores_without_an_approved_search_match(
    web_environment, search_wire, monkeypatch, missing_search,
):
    subject = configure_web_scope(monkeypatch, MAIN)
    other_scope = "https://otherlab.example.org/"
    monkeypatch.setenv("DFSA_DEMO_TARGETS", json.dumps([
        {"subject": subject, "scope_url": MAIN},
        {"subject": {**subject, "name": "Another Approved Researcher"}, "scope_url": other_scope},
    ]))
    search = search_wire(result=other_scope + "people")
    if missing_search:
        monkeypatch.delenv("SERPAPI_API_KEY")
    response = verified_start(web_client(), subject)
    assert response.status_code == 200 and response.json()["direct_scopes"] == [MAIN]
    assert response.json()["diagnostic"]["code"] == ("search_unavailable" if missing_search else "demo_lab_scope_mismatch")
    assert len(search) == int(not missing_search)


@pytest.mark.parametrize(("failure", "provider_code"), [
    (URLError(TimeoutError("private transport detail")), "SEARCH_TIMEOUT"),
    (URLError("private transport detail"), "SEARCH_NETWORK_ERROR"),
])
def test_v03_demo_logs_transport_attempt_without_http_response(
    web_environment, search_wire, monkeypatch, caplog, failure, provider_code,
):
    subject = configure_web_scope(monkeypatch, MAIN)
    requests = search_wire(failure=failure)
    caplog.set_level("INFO", logger="uvicorn.error.dfsa.discovery")

    response = verified_start(web_client(), subject)

    assert response.status_code == 200
    assert response.json()["diagnostic"]["code"] == "demo_search_failed"
    assert len(requests) == 1
    assert "http_attempt" in caplog.text and "http_response" not in caplog.text
    assert f"code={provider_code}" in caplog.text
    assert "private transport detail" not in caplog.text + response.text


@pytest.mark.parametrize(("status", "payload", "config", "provider_code", "api_code"), [
    (200, None, "true", None, "demo_lab_not_found"),
    (200, {"error": "private response"}, "false", "SEARCH_API_ERROR", "demo_search_failed"),
    (200, {"search_metadata": {"status": "Success"}, "organic_results": "private response"},
     "false", "SEARCH_INVALID_RESPONSE", "demo_search_failed"),
    (401, None, "false", "SEARCH_AUTH_ERROR", "demo_search_failed"),
    (429, None, "false", "SEARCH_LIMIT_ERROR", "serpapi_rate_limited"),
    (200, None, "private config", "SEARCH_INVALID_CONFIG", "demo_search_failed"),
])
def test_v03_demo_search_diagnostics_are_safe(
    web_environment, search_wire, monkeypatch, caplog, status, payload, config, provider_code, api_code,
):
    subject = configure_web_scope(monkeypatch, MAIN)
    requests = search_wire(status=status, payload=payload)
    monkeypatch.setenv("DFSA_SERPAPI_NO_CACHE", config)
    caplog.set_level("INFO", logger="uvicorn.error.dfsa.discovery")
    response = verified_start(web_client(), subject)

    assert response.status_code == 200
    assert response.json()["diagnostic"]["code"] == api_code
    assert MAIN not in caplog.text
    assert "query_count=1" in caplog.text
    if config == "private config":
        assert requests == []
        assert "http_attempt" not in caplog.text and "provider_initialized" not in caplog.text
    else:
        assert len(requests) == 1
        assert requests[0][2].get("no_cache") == (["true"] if config == "true" else None)
        for event in ("provider_initialized", "http_attempt"):
            assert f"{event} provider=serpapi no_cache={config == 'true'}" in caplog.text
        assert f"http_status={status}" in caplog.text
    if provider_code:
        assert f"code={provider_code}" in caplog.text
    else:
        assert "provider_results=0" in caplog.text
        assert "unique_results=0" in caplog.text
    assert "scope_matches=0 selectable_scope_matches=0" in caplog.text
    for private in (SERPAPI_KEY, subject["name"], subject["organization"], EMAIL, "private response",
                    "private config", "https://serpapi.com", "api_key="):
        assert private not in response.text + caplog.text


def test_v03_demo_search_requires_selection_for_multiple_matching_candidates(web_environment, search_wire, monkeypatch):
    from dfsa.modules.search.runner_v3 import run_discovery
    from dfsa.service import orchestrator_v03

    root = f"https://{urlsplit(MAIN).hostname}/"
    subject = configure_web_scope(monkeypatch, root)
    search_wire(result=root + "people")

    def discover(request):
        report = run_discovery(request)
        report.candidates.append(report.candidates[0].model_copy(update={"candidate_id": "another_candidate"}))
        return report

    monkeypatch.setattr(orchestrator_v03, "run_discovery", discover)
    client = web_client()
    response = verified_start(client, subject)

    assert response.status_code == 200
    assert response.json()["diagnostic"]["code"] == "demo_lab_ambiguous"
    pending = response.json()
    assert not pending["direct_scopes"] and len(pending["candidates"]) == 2
    path = f'/api/v03/sessions/{pending["request_id"]}/approve'
    assert client.post(path, json={"revision": pending["revision"],
                                   "approval": {"origin": "direct_url", "scope_url": root}}).status_code == 403
    assert client.post(path, json={"revision": pending["revision"],
                                   "approval": pending["candidates"][0]}).json()["phase"] == "running"


@pytest.mark.parametrize(("demo", "action", "deployed"), [
    (True, "confirm", False), (True, "reject", False), (False, "confirm", False), (True, "confirm", True),
])
def test_v03_web_resumes_reviewed_membership(
    web_environment, search_wire, monkeypatch, request, demo, action, deployed, caplog,
):
    caplog.set_level("INFO", logger="uvicorn.error.dfsa.discovery.service")
    from dfsa.service import api_v03

    root = f"https://{urlsplit(MAIN).hostname}/"
    routes = {url.replace(MAIN, root, 1): html for url, html in _ST4["site"](address=None).items()}
    subject = {**SUBJECT.model_dump(), "email": EMAIL}
    b_calls, c_calls = [], []
    gateway = None
    if demo:
        configure_web_scope(monkeypatch, root)
        search = search_wire(result=root + "people")
        gateway = _ST4["gateway"](lambda _: [], b_calls, monkeypatch)
        web_factchat(monkeypatch, c_calls)
    else:
        monkeypatch.setenv("DFSA_V03_LIVE_ENABLED", "1")
        monkeypatch.delenv("SERPAPI_API_KEY", raising=False)
        monkeypatch.setattr(api_v03, "_DEFAULT_SCOPE", root)
    service, wire, clock = setup(routes, scope=root, gateway=gateway)
    configure_mail(monkeypatch)
    options = {}
    if deployed:
        base_url, auth = request.getfixturevalue("render_config")
        options = {"base_url": base_url, "auth": auth}
    client = web_client(service, **options)
    if deployed:
        assert web_client(service, base_url=base_url).post("/api/v03/sessions", json={"subject": subject}).status_code == 401
        assert not search and not wire.urls
        # The proxy forwards over HTTP while the browser sees the HTTPS origin.
        proxy_url = base_url.replace("https:", "http:", 1)
        sent = authenticate(client, subject)
        started = client.post("/api/v03/sessions", json={"subject": subject, "consent": True}, headers={"Origin": base_url})
        cookie = sent.headers["set-cookie"].lower()
        assert all(attribute in cookie for attribute in ("secure", "httponly", "samesite=strict"))
    else:
        started = verified_start(client, subject)
    assert started.status_code == 200
    current = started.json()
    path = f'/api/v03/sessions/{current["request_id"]}'
    if deployed:
        assert client.get(proxy_url + path).status_code == 404
    if not demo:
        assert current["phase"] == "awaiting_laboratory_approval" and not wire.urls
        current = client.post(path + "/approve", json={"revision": current["revision"], "approval": {
            "origin": "direct_url", "scope_url": root,
        }}).json()
    pending = drive_web(client, current, clock)
    assert pending["phase"] == "awaiting_member_confirmation"
    assert pending["confirmation"]["evidence"]
    owner = client.cookies.get("dfsa_v03_owner")
    checkpoint = service.get_state(pending["request_id"], owner=owner).state
    before = tuple(wire.urls)
    assert not b_calls and not c_calls
    reply = {"schema_version": "v0.3", "revision": pending["revision"], "request_id": pending["request_id"]}
    confirm_path = path + "/confirmation"
    assert web_client(service, **options).post(confirm_path, json={**reply, "action": "defer"}).status_code == 404
    assert client.post(confirm_path, json={**reply, "action": "defer"}).json() == pending
    assert client.get(path).json() == pending
    assert client.post(path + "/advance", json={"revision": pending["revision"]}).status_code == 409
    candidate_id = pending["confirmation"]["candidates"][0]["candidate_id"]
    decision = {**reply, "action": action, "candidate_id": candidate_id}
    resumed = client.post(confirm_path, json=decision)
    assert resumed.status_code == 200
    assert resumed.json()["phase"] == "running" and resumed.json()["request_id"] == pending["request_id"]
    assert resumed.json()["revision"] == pending["revision"] + 1
    assert client.post(confirm_path, json=decision).status_code == 409
    assert tuple(wire.urls) == before and not b_calls and not c_calls
    completed = drive_web(client, resumed.json(), clock)
    final = DFSAResult.model_validate(completed["result"])
    assert final.approval == checkpoint.approval
    assert {item.snapshot_id: item for item in checkpoint.exploration.snapshots}.items() <= {
        item.snapshot_id: item for item in final.exploration.snapshots
    }.items()
    assert tuple(wire.urls[:len(before)]) == before and len(set(wire.urls)) == len(wire.urls)
    assert final.context.membership.reason == ("public_email_required" if action == "confirm" else "user_rejected")
    assert not final.context.ownerships and final.analysis is None
    summaries = [record.getMessage() for record in caplog.records if record.msg.startswith("acquired_documents=")]
    assert len(summaries) == 1
    summary = summaries[0]
    assert f"membership_hold_reason={final.context.membership.reason}" in summary
    assert "public_email_candidates_count=0 unique_email_match=False" in summary
    assert "personal_claims=0 organization_claims=0 evidence_count=0" in summary
    assert "module_b_gateway_attempts=0 module_c_gateway_attempts=0 module_c_outcome=skipped" in summary
    assert all(value not in summary for value in (EMAIL, SUBJECT.name, SUBJECT.organization, owner, root))
    assert not b_calls and not c_calls
    if demo:
        assert len(search) == 1
    else:
        assert final.approval.origin == "direct_url"
        assert not final.affiliated_laboratory_discovered
    calls = len(b_calls), len(c_calls)
    assert client.post(path + "/advance", json={"revision": completed["revision"]}).status_code == 409
    assert (len(b_calls), len(c_calls)) == calls


@pytest.mark.parametrize("address", ["other@example.org", None])
def test_unverified_or_conflicting_membership_limits_to_org(address):
    site = _ST4["site"](address=address, member=address is not None)
    if address is not None:
        site[PEOPLE] += f'<section><h2>Jamie Lee</h2><a href="mailto:{EMAIL}">Email</a></section>'
    service, _, clock = setup(site)
    result = drive(service, approve(service, service.start(SUBJECT, owner=OWNER, discover=False).state), clock).result
    assert result.status == "limited"
    assert result.context.membership.status == ("conflict" if address else "unverified")
    assert result.analysis.organization_context
    assert not result.analysis.personal_profile
    assert not any(item.audience == "personalized" for item in result.analysis.security_risk_awareness)
    assert_contract(result)


def test_relation_only_from_real_profiling_reaches_c():
    html = (
        '<h1>People</h1><section class="org-context"><h2>Alex Kim</h2>'
        f'<p>PhD student</p><p>{EMAIL}</p></section>'
    )
    service, _, clock = setup({MAIN: html})
    result = drive(service, approve(service, service.start(SUBJECT, owner=OWNER, discover=False).state), clock).result
    assert result.context.membership.status == "verified"
    assert not result.context.claims and not result.context.ownerships
    assert [relation.kind for relation in result.context.relations] == ["MEMBER_OF"]
    assert result.analysis.personal_profile and len(result.analysis.relationship_graph.edges) == 1
    assert_contract(result)


@pytest.mark.parametrize("deny_profile", [False, True])
def test_bilingual_mixed_roster_uses_the_name_link_and_keeps_robots(deny_profile):
    target = SUBJECT.model_copy(update={"name": "김민수"})
    profile = MAIN + "people/member"
    unrelated = MAIN + "people/other"
    display_name = "Alex Kim (김민수)"
    routes = {
        MAIN: '<h1>Welcome</h1><a href="people">People</a>',
        PEOPLE: (
            '<h1>People</h1><h2>Undergraduate Students</h2><ul>'
            f'<li><a href="{profile}">{display_name}</a><span> Directory entry</span></li>'
            f'<li><a href="{unrelated}">Jamie Lee (이영희)</a><span> Directory entry</span></li></ul>'
        ),
        profile: f'<h1>{display_name}</h1><h2>Activities</h2><p>Activity: systems workshop</p>',
    }
    rules = _EXPLORER["robots"]("User-agent: DFSA\nDisallow: /group/people/member\n") if deny_profile else None
    service, wire, clock = setup(routes, rules=rules)
    started = service.start(target, owner=OWNER, discover=False).state
    pending = drive(service, approve(service, started), clock)
    assert pending.phase == "awaiting_member_confirmation"
    result = drive(service, respond(service, pending, "confirm"), clock).result
    assert result.context.membership.method == "user_confirmed"
    assert all(url != unrelated for url in wire.preparations)
    assert (profile in wire.urls) == (not deny_profile)
    evidence = {item.evidence_id: item for item in result.context.evidence}
    name, = [claim for claim in result.context.claims if getattr(claim.content, "subtype", None) == "name"]
    assert name.content.value == display_name
    assert all(evidence[item].quote == display_name for item in name.evidence_ids)
    role, = [claim for claim in result.context.claims if getattr(claim.content, "subtype", None) == "role"]
    assert role.content.value == "Undergraduate Student" and role.temporal is None
    ownership = next(item for item in result.context.ownerships if item.ownership_id in role.ownership_ids)
    assert {evidence[item].quote for item in role.evidence_ids} == {display_name, "Undergraduate Students"}
    direct, = set(role.evidence_ids) & set(ownership.region_evidence_ids)
    assert direct in name.evidence_ids and evidence[direct].quote == display_name
    if deny_profile:
        assert result.exploration.stop_reason == "policy_blocked"
        assert [claim for claim in result.context.claims if claim.owner_id == result.subject.subject_id] == [role, name]
    else:
        assert any(claim.content.value == "systems workshop" for claim in result.context.claims)
        assert result.exploration.stop_reason == "frontier_exhausted"
    assert result.analysis.personal_profile.claim_ids
    assert_contract(result)


@pytest.mark.parametrize("anchor", ["visible_h2", "title_with_about", "conflicting_about", "conflicting_main"])
def test_organization_navigation_keeps_citable_lab_claims_separate(anchor):
    title = "<title>Example Lab</title>"
    headings = {
        "visible_h2": "<h1>Welcome</h1><header><h2>Example Lab</h2></header>",
        "conflicting_main": "<h1>Another Lab</h1>",
    }.get(anchor, "<h1>Welcome</h1>")
    about = MAIN + "about"
    research = MAIN + "research"
    other = MAIN + "archive"
    unrelated_about = MAIN + "side-article"
    lab = "Another Lab" if anchor == "conflicting_about" else "Example Lab"
    routes = {
        MAIN: (title + headings + '<nav><a href="people">People</a><a href="about">About</a>'
               '<a href="research">Research</a><a href="archive">Archive</a></nav>'
               f'<article><h2>References</h2><a href="{unrelated_about}">About</a></article>'),
        PEOPLE: '<h1>People</h1><section><h2>Alex Kim</h2><p>PhD student</p></section>',
        about: f"<h1>{lab}</h1><h2>About</h2><p>University: Example University</p>",
        research: "<h1>Example Lab</h1><h2>Research</h2><p>distributed systems</p>",
    }
    service, wire, clock = setup(routes)
    pending = drive(service, approve(service, service.start(SUBJECT, owner=OWNER, discover=False).state), clock)
    assert pending.phase == "awaiting_member_confirmation" and about not in wire.urls
    completed = drive(service, respond(service, pending, "confirm"), clock)
    result = completed.result
    assert other not in wire.preparations
    assert unrelated_about not in wire.preparations
    assert (about in wire.urls) == (anchor != "conflicting_main")
    assert (research in wire.urls) == (anchor != "conflicting_main")
    lab = next(entity for entity in result.context.entities if entity.entity_id == result.approval.laboratory_id)
    if anchor != "conflicting_main":
        assert lab.label == "Example Lab"
        assert result.analysis.organization_context
        assert result.analysis.personal_profile
        organization_claims = [claim for claim in result.context.claims if claim.owner_id == result.approval.laboratory_id]
        assert any(claim.content.subtype == "research_field" for claim in organization_claims)
        assert all(claim.content.subtype != "research_field" for claim in result.context.claims
                   if claim.owner_id == result.subject.subject_id)
        if anchor in {"title_with_about", "conflicting_about"}:
            main_source = next(source.source_id for source in result.exploration.sources if source.final_url == MAIN)
            main_snapshot = next(snapshot.snapshot_id for snapshot in result.exploration.snapshots
                                 if snapshot.source_id == main_source)
            assert all(evidence.snapshot_id != main_snapshot for evidence in result.context.evidence)
        if anchor == "conflicting_about":
            assert {claim.content.value for claim in organization_claims} == {"Example Lab", "distributed systems"}
            assert {edge.kind for edge in result.context.relations if edge.from_id == lab.entity_id} == {"RESEARCHES"}
    else:
        assert lab.label == "승인된 연구실"
        assert not any(claim.owner_id == result.approval.laboratory_id for claim in result.context.claims)
        assert not any(relation.from_id == result.approval.laboratory_id for relation in result.context.relations)
        assert result.analysis.organization_context is None
    assert_contract(result)


@pytest.mark.parametrize("discover", [False, True])
def test_unnamed_lab_bootstraps_org_context_and_reaches_c(discover, search_wire):
    main = f"https://{urlsplit(MAIN).hostname}/" if discover else MAIN
    people, about, research, partner = (main + path for path in ("people", "about", "research", "partner-news"))
    routes = {
        main: ('<title>Welcome to the site</title><h1>Welcome</h1>'
               '<nav><a href="people">People</a><a href="about">About</a>'
               '<a href="research">Research</a><a href="partner-news">News</a></nav>'),
        people: _ST3["ROSTER"].format(f'<a href="mailto:{EMAIL}">Email</a>'),
        about: ('<title>Our Laboratory</title><h1>Our Laboratory</h1><p>Our laboratory is part of Example University. '
                'We study dependable computing.</p>'
                '<p>Lab director: Dr. Rowan Vale</p>'
                '<blockquote><p>We study stolen quotes.</p><a href="quote-about">About</a></blockquote>'
                '<article><h2>Partner Lab</h2><h3>About</h3><p>We study foreign systems.</p></article>'
                '<section><h2>Another University</h2><h3>About</h3><p>We study external systems.</p></section>'
                '<section><h2>Jamie Lee</h2><h3>About</h3><p>We study personal topics.</p></section>'
                '<p>Unverified Lab researches unrelated subjects.</p>'
                '<h2>Another Institute</h2><h3>About</h3><p>We study borrowed technologies.</p>'
                '<a href="institute-about">About</a>'),
        research: ('<h1>Research</h1><p>Our lab researches accessible interfaces.</p>'
                   '<ul><li>unspecified research topic</li></ul>'),
        partner: ('<h1>Partner Institute</h1><h2>About</h2><p>We study hidden systems.</p>'
                  '<nav><a href="partner-about">About</a></nav>'),
    }
    if discover:
        search_wire(result=people)
    service, wire, clock = setup(routes, scope=main)
    start = service.start(SUBJECT, owner=OWNER, discover=discover)
    candidate = start.selectable_candidate_ids[0] if discover else None
    result = drive(service, approve(service, start.state, main, candidate_id=candidate), clock).result
    assert {about, research, partner} <= set(wire.urls)
    assert not {main + path for path in ("partner-about", "quote-about", "institute-about")} & set(wire.preparations)
    lab = next(entity for entity in result.context.entities if entity.entity_id == result.approval.laboratory_id)
    assert lab.label == "승인된 연구실"
    claims = [item for item in result.context.claims if item.owner_id == lab.entity_id]
    assert {item.content.value for item in claims} == {
        "Example University", "dependable computing", "accessible interfaces", "Dr. Rowan Vale",
    }
    assert {relation.kind for relation in result.context.relations if relation.from_id == lab.entity_id} == {
        "PART_OF", "RESEARCHES", "LED_BY",
    }
    assert result.analysis.organization_context.claim_ids == [item.claim_id for item in claims]
    assert result.analysis.personal_profile
    assert_contract(result)


@pytest.mark.parametrize("body", [
    "<p>The visitor said: “I work remotely. We study textile systems. We study garden tools.”</p>",
    "<p><q>We study textile systems.</q></p>",
    "<p>We study <code>fabricated results</code>.</p>",
    "<header><h2>Partner Systems Lab</h2></header><p>We study textile systems.</p>",
    "<p>Our lab is part of Example University.</p><p>Our lab is not part of Example University.</p>",
])
def test_unnamed_org_excludes_unattributable_or_denied_statements(body):
    about = MAIN + "about"
    service, _, clock = setup({
        MAIN: '<h1>Welcome</h1><nav><a href="about">About</a></nav>',
        about: "<h1>About</h1>" + body,
    })
    start = service.start(SUBJECT, owner=OWNER, discover=False).state
    result = drive(service, approve(service, start), clock).result
    assert result.context.claims == result.context.relations == []
    assert result.analysis is None
    assert_contract(result)


def test_unnamed_org_cannot_borrow_field_support_from_another_section():
    service, _, clock = setup({
        MAIN: '<h1>Welcome</h1><nav><a href="about">About</a></nav>',
        MAIN + "about": ("<h1>About</h1><section><p>Our lab studies dependable computing.</p>"
                         "<p>Research field: fault tolerance</p></section>"
                         "<section><p>Research field: fabric design</p></section>"),
    })
    start = service.start(SUBJECT, owner=OWNER, discover=False).state
    result = drive(service, approve(service, start), clock).result
    assert {item.content.value for item in result.context.claims} == {"dependable computing", "fault tolerance"}
    assert_contract(result)


@pytest.mark.parametrize(("body", "keep_field"), [
    ('<div class="intro"><div><p>Our lab studies dependable computing.</p></div>'
     '<div><p>Research field: fault tolerance</p></div></div>', True),
    ('<p>Our lab studies dependable computing.</p>'
     '<div role="presentation"><p>Research field: fault tolerance</p></div>', True),
    ('<div><p>Our lab studies dependable computing.</p></div>'
     '<div><p>Research field: fault tolerance</p></div>', False),
    ('<div><p>Our lab studies dependable computing.</p></div>'
     '<p>Research field: fault tolerance</p>', False),
    ('<div class="layout"><div><p>Our lab studies dependable computing.</p></div>'
     '<div role="region" aria-label="Additional information">'
     '<p>Research field: fault tolerance</p></div></div>', False),
    ('<div class="layout"><div><p>Our lab studies dependable computing.</p></div>'
     '<div><p>Research field: fault tolerance</p><h2>Partner Institute</h2></div></div>', False),
    ('<div class="layout"><div><p>Our lab studies dependable computing.</p></div>'
     '<div aria-label="Visitor profile"><p>Research field: fault tolerance</p></div></div>', False),
], ids=["shared-layout", "presentational-wrapper", "independent-divs", "outside-proof-div",
        "nested-labeled-region", "partner-div", "visitor-div"])
def test_unnamed_org_field_support_stays_in_the_same_intro_region(body, keep_field):
    service, _, clock = setup({
        MAIN: '<h1>Welcome</h1><nav><a href="about">About</a></nav>',
        MAIN + "about": "<h1>About</h1>" + body,
    })
    start = service.start(SUBJECT, owner=OWNER, discover=False).state
    result = drive(service, approve(service, start), clock).result
    claims = {item.content.value: item for item in result.context.claims}
    assert set(claims) == ({"dependable computing", "fault tolerance"} if keep_field else {"dependable computing"})
    assert set(result.analysis.organization_context.claim_ids) == {claim.claim_id for claim in claims.values()}
    if keep_field:
        evidence = {item.evidence_id: item.quote for item in result.context.evidence}
        assert {evidence[key] for key in claims["fault tolerance"].evidence_ids} == {
            "Research field: fault tolerance", "About", "Our lab studies dependable computing.",
        }
    else:
        assert all("fault tolerance" not in item.quote for item in result.context.evidence)
    assert_contract(result)


def test_named_org_does_not_inherit_fields_or_links_through_an_article():
    research = MAIN + "research"
    service, wire, clock = setup({
        MAIN: ('<h1>Official Design Lab</h1><h2>Research</h2><article>'
               '<p>Research field: borrowed robotics</p><a href="research">Research</a></article>'),
        research: "<h1>Research</h1><p>Our lab studies synthetic claims.</p>",
    })
    start = service.start(SUBJECT, owner=OWNER, discover=False).state
    result = drive(service, approve(service, start), clock).result
    assert research not in wire.preparations
    assert {item.content.value for item in result.context.claims} == {"Official Design Lab"}
    assert_contract(result)


@pytest.mark.parametrize("official_heading", [False, True])
def test_partner_article_does_not_supply_official_context(official_heading):
    lead = ("<title>Official Design Lab</title><h1>Official Design Lab</h1>"
            "<h2>Research</h2><p>Reliable computing</p>" if official_heading
            else "<title>Welcome to the site</title><h1>Welcome</h1>")
    partner_research = MAIN + "partner-research"
    article = ("<article><h1>Partner Systems Lab</h1><h2>Research</h2>"
               f'<p>Distributed storage</p><a href="{partner_research}">Research</a></article>'
               '<article><h2>About</h2><p>We study partner resources.</p></article>')
    service, wire, clock = setup({MAIN: f"<main>{lead}{article}</main>"})
    start = service.start(SUBJECT, owner=OWNER, discover=False).state
    result = drive(service, approve(service, start), clock).result
    assert partner_research not in wire.preparations
    values = {claim.content.value for claim in result.context.claims} if result.context else set()
    if official_heading:
        assert values == {"Official Design Lab", "Reliable computing"}
        assert result.analysis.organization_context
    else:
        assert not values
        assert result.analysis is None
    assert_contract(result)


def test_real_c_accepts_relation_only_contract_fixture():
    request = AnalysisRequest.model_validate_json(
        (_ROOT / "fixtures" / "v03" / "analysis_relations_only.json").read_text(encoding="utf-8"),
    )
    assert not request.context.claims and request.context.has_context()
    analysis = analysis_v03.run_analysis(request)
    analysis.validate_against(request)
    assert analysis.relationship_graph.edges


def test_owner_revision_expiry_cancel_and_deep_copies():
    service, wire, clock = setup(_ST4["site"](address=None))
    start = service.start(SUBJECT, owner=OWNER, discover=False).state
    start.subject.name = "altered"
    assert service.get_state(start.request_id, owner=OWNER).state.subject.name == SUBJECT.name
    with pytest.raises(SessionError) as other:
        service.approve(start.request_id, {"origin": "direct_url", "scope_url": MAIN}, owner="other", revision=0)
    assert other.value.status_code == 404 and wire.urls == []
    running = approve(service, start)
    with pytest.raises(SessionError) as stale:
        advance(service, start)
    assert stale.value.status_code == 409 and wire.urls == []
    pending = drive(service, running, clock)
    before = wire.urls
    clock.wait(899)
    assert respond(service, pending, "defer").state == pending
    clock.wait(1)
    assert service.expire_due() == 1
    assert service.get_state(pending.request_id, owner=OWNER).state.phase == "expired"
    with pytest.raises(SessionError) as expired:
        respond(service, pending, "confirm")
    assert expired.value.status_code == 410 and wire.urls == before
    second = approve(service, service.start(SUBJECT, owner=OWNER, discover=False).state).state
    stopped = service.cancel(second.request_id, owner=OWNER, revision=second.revision).state
    assert stopped.phase == "cancelled"
    with pytest.raises(SessionError) as cancelled:
        advance(service, stopped)
    assert cancelled.value.status_code == 410 and wire.urls == before


def test_concurrent_duplicate_advances_execute_one_batch():
    service, wire, _ = setup()
    running = approve(service, service.start(SUBJECT, owner=OWNER, discover=False).state).state
    gate = Barrier(2)

    def submit():
        gate.wait(timeout=3)
        try:
            return advance(service, running).state.revision
        except SessionError as exc:
            assert exc.status_code == 409
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = (pool.submit(submit) for _ in range(2))
        revisions = [first.result(timeout=5), second.result(timeout=5)]
    assert revisions.count(None) == 1 and revisions.count(running.revision + 1) == 1
    assert wire.urls == [_EXPLORER["ROBOTS"], MAIN]


def test_concurrent_duplicate_confirmation_consumes_one_reply():
    service, wire, clock = setup(_ST4["site"](address=None))
    pending = drive(service, approve(service, service.start(SUBJECT, owner=OWNER, discover=False).state), clock)
    before = wire.urls
    gate = Barrier(2)

    def submit():
        gate.wait(timeout=3)
        try:
            return respond(service, pending, "confirm")
        except SessionError as exc:
            assert exc.status_code == 409
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = (pool.submit(submit) for _ in range(2))
        replies = [first.result(timeout=5), second.result(timeout=5)]
    assert wire.urls == before
    resumed, = (reply for reply in replies if reply is not None)
    assert drive(service, resumed, clock).result.context.membership.method == "user_confirmed"
    assert wire.urls[:len(before)] == before and len(set(wire.urls)) == len(wire.urls)


def test_unreviewed_approval_and_out_of_scope_redirect():
    outside = "https://outside.example.org/group/"
    service, wire, clock = setup({MAIN: _EXPLORER["redirect"](outside)})
    state = service.start(SUBJECT, owner=OWNER, discover=False).state
    for url in [outside, "https://github.com/example/", MAIN + "people/alex", MAIN.split("/group/")[0] + "/"]:
        with pytest.raises(SessionError) as invalid:
            approve(service, state, url)
        assert invalid.value.status_code == 422
    assert wire.urls == []
    result = drive(service, approve(service, state), clock).result
    assert result.exploration.stop_reason == "policy_blocked"
    assert result.stages.profiling == "skipped" and result.analysis is None
    assert outside not in wire.preparations
    assert_contract(result)


def test_serpapi_redirect_is_rejected_and_email_never_leaves_search_input(search_wire, caplog):
    requests = search_wire(status=302, location=MAIN)
    service, wire, _ = setup()
    private = SubjectInput(name=f"Alex {EMAIL.replace('@', '%40')}", organization="Example University", email=EMAIL)
    with pytest.raises(SessionError) as names:
        service.start(private, owner=OWNER)
    assert names.value.status_code == 422 and EMAIL not in str(names.value)
    assert requests == []
    start = service.start(SUBJECT, owner=OWNER).state
    assert start.discoverability.status == "failed" and wire.urls == []
    assert len(requests) == 1
    assert SERPAPI_KEY not in start.model_dump_json() + caplog.text
    assert EMAIL not in start.model_dump_json() + caplog.text


def test_pacing_pause_has_no_budget_exhaustion_and_can_continue():
    service, wire, clock = setup(limits=Limits(request_interval=1, page_seconds=5),
                                 rules=_EXPLORER["robots"]("User-agent: DFSA\nCrawl-delay: 7\n"))
    view = approve(service, service.start(SUBJECT, owner=OWNER, discover=False).state)
    for _ in range(10):
        if view.retry_after_seconds:
            break
        view = advance(service, view.state)
    assert view.retry_after_seconds > 0
    count = len(wire.sent)
    assert advance(service, view.state).retry_after_seconds == view.retry_after_seconds
    assert len(wire.sent) == count
    final = drive(service, view, clock)
    assert final.phase == "completed"
    assert final.result.exploration.stop_reason == "frontier_exhausted"
    assert final.result.exploration.budget.requests_used == len(wire.urls)
    assert service.get_diagnostics(final.request_id, owner=OWNER).pacing_seconds > 0


def test_actual_budget_limit_is_reported():
    service, wire, clock = setup(limits=Limits(max_requests=2))
    result = drive(service, approve(service, service.start(SUBJECT, owner=OWNER, discover=False).state), clock).result
    assert len(wire.urls) == result.exploration.budget.requests_used == 2
    assert result.exploration.stop_reason == "budget_exhausted"
    assert result.status == "limited"
    assert_contract(result)


@pytest.mark.parametrize("http_status", [200, 500])
def test_no_usable_context_skips_c_and_distinguishes_acquisition_failure(http_status, monkeypatch):
    def forbidden(_):
        pytest.fail("C must only run with usable B context")

    monkeypatch.setattr("dfsa.service.orchestrator_v03.run_analysis", forbidden)
    service, _, clock = setup({MAIN: {"body": b"<h1>Information</h1>", "code": http_status}})
    result = drive(service, approve(service, service.start(SUBJECT, owner=OWNER, discover=False).state), clock).result
    assert result.analysis is None and result.stages.analysis == "skipped"
    assert not result.profiling_errors
    if http_status == 200:
        assert result.status == "limited" and not result.context.has_context()
        assert result.stages.profiling == "limited"
    else:
        assert result.status == "failed" and result.exploration.errors and result.exploration.snapshots == []
        assert result.stages.profiling == "skipped" and result.context is None
    assert_contract(result)


def test_real_c_contract_failure_preserves_b_without_publishing_bad_references(monkeypatch):
    actual_graph = analysis_v03.build_relationship_graph

    def bad_graph(context):
        graph = actual_graph(context)
        graph.edges[0].relation_id = "invalid-analysis-reference"
        return graph

    monkeypatch.setattr(analysis_v03, "build_relationship_graph", bad_graph)
    service, _, clock = setup()
    result = drive(service, approve(service, service.start(SUBJECT, owner=OWNER, discover=False).state), clock).result
    assert result.status == "partial_success" and result.analysis.status == "failed"
    assert result.context.has_context() and result.context.membership.status == "verified"
    assert result.analysis.errors[0].code == "ANALYSIS_VALIDATION_ERROR"
    assert "invalid-analysis-reference" not in result.model_dump_json()
    assert_contract(result)


def test_explorer_gateway_and_c_errors_preserve_verified_context(monkeypatch, caplog):
    gateway_sent = []
    gateway = _ST4["gateway"](lambda _: 503, gateway_sent, monkeypatch)
    routes = _ST4["site"]()
    routes[_ST4["RESEARCH"]] = {"code": 500, "body": b"sensitive-html-provider-exception"}
    service, wire, clock = setup(routes, gateway=gateway)

    def fail_graph(context):
        raise RuntimeError("private-c-exception synthetic-secret")

    monkeypatch.setattr(analysis_v03, "build_relationship_graph", fail_graph)
    final = drive(service, approve(service, service.start(SUBJECT, owner=OWNER, discover=False).state), clock)
    result = final.result
    assert result.status == "partial_success"
    assert result.context.has_context() and result.analysis.personal_profile
    assert result.exploration.errors and result.profiling_errors and result.analysis.errors and not result.errors
    assert result.exploration.stop_reason == "technical_failure"
    assert [result.stages.exploration, result.stages.profiling, result.stages.analysis] == ["partial_success"] * 3
    diagnostics = service.get_diagnostics(final.request_id, owner=OWNER)
    assert diagnostics.gateway_calls == len(gateway_sent) > 0 and diagnostics.gateway_total_tokens is None
    assert diagnostics.http_requests == len(wire.urls)
    public = result.model_dump_json() + caplog.text + repr(diagnostics)
    assert all(secret not in public for secret in ("private-c-exception", "synthetic-secret",
                                                   "sensitive-html-provider-exception", "test-st4-credential"))
    assert_contract(result)

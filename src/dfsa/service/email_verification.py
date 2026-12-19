"""Process-local email challenges. Only keyed digests survive delivery."""
from collections import deque
from dataclasses import dataclass
import hmac
import json
import logging
import os
from secrets import compare_digest, randbelow, token_bytes
from threading import Lock
from time import monotonic

import httpx

from .orchestrator_v03 import SessionError


# Reserve part of the 200 monthly requests for tests and other account activity.
_SEND_WINDOW = 31 * 86400
_SEND_LIMIT = 150


logger = logging.getLogger("uvicorn.error.dfsa.email")


def _delivery_category(response):
    # Only return fixed labels. Provider text can include request data.
    status = response.status_code
    if status == 200 and response.text.strip() == "OK":
        return "accepted"
    if (status == 403 and response.text.strip().casefold().rstrip(".")
            == "missing or invalid private key provided"):
        return "private_key_rejected"
    if status >= 500:
        return "provider_error"
    return {
        400: "bad_request", 401: "unauthorized", 403: "access_denied",
        404: "not_found", 422: "invalid_parameters", 429: "rate_limited",
    }.get(status, "unexpected_response")


def emailjs_sender(public_key, private_key):
    def deliver(address, code):
        status = "none"
        try:
            response = httpx.post(
                "https://api.emailjs.com/api/v1.0/email/send", timeout=8, follow_redirects=False,
                json={
                    "user_id": public_key,
                    "accessToken": private_key,
                    "service_id": "dfsa_email_service",
                    "template_id": "dfsa_email_verification",
                    "template_params": {"to_email": address, "otp_code": code},
                },
            )
            status = response.status_code
            category = _delivery_category(response)
        except httpx.TimeoutException:
            category = "timeout"
        except httpx.RequestError:
            category = "transport_error"
        except Exception:
            category = "client_error"
        accepted = category == "accepted"
        logger.log(logging.INFO if accepted else logging.WARNING,
                   "emailjs_send status=%s category=%s", status, category)
        if not accepted:
            raise RuntimeError("Delivery unavailable")
    return deliver


@dataclass(repr=False)
class Challenge:
    binding: bytes
    nonce: bytes
    expires: float
    digest: bytes | None = None
    verified: bool = False


class EmailVerification:
    def __init__(self, secret, deliver, clock=monotonic):
        self._secret = secret
        self._deliver = deliver
        self._clock = clock
        self._lock = Lock()
        self._records = {}
        self._attempts = {}
        self._failures = {}
        self._total = deque()

    @classmethod
    def from_env(cls):
        secret = os.getenv("DFSA_OTP_SECRET", "").strip()
        public_key = os.getenv("DFSA_EMAILJS_PUBLIC_KEY", "").strip()
        private_key = os.getenv("DFSA_EMAILJS_PRIVATE_KEY", "").strip()
        if len(secret) < 32 or not public_key or not private_key:
            return None
        return cls(secret.encode(), emailjs_sender(public_key, private_key))

    def _mac(self, data):
        return hmac.digest(self._secret, data, "sha256")

    def _identity(self, owner, subject):
        email = subject.email.get_secret_value()
        values = [owner, subject.name, subject.organization, email, True]
        return self._mac(json.dumps(values).encode()), (owner, self._mac(email.casefold().encode()))

    def _expire(self, now):
        for owner, record in list(self._records.items()):
            if record.expires <= now:
                del self._records[owner]
        while self._total and self._total[0] <= now - _SEND_WINDOW:
            self._total.popleft()
        for table in (self._attempts, self._failures):
            for key, times in list(table.items()):
                if table is self._failures and len(times) >= 5 and times[-1] > now - 900:
                    continue
                while times and times[0] <= now - 900:
                    times.popleft()
                if not times:
                    del table[key]

    def expire_due(self):
        with self._lock:
            self._expire(self._clock())

    def _check_lock(self, keys):
        if any(len(self._failures.get(k, ())) >= 5 for k in keys):
            raise SessionError(429, "otp_locked", "인증 실패 한도에 도달했습니다. 15분 후 다시 시도해 주세요.")

    def send(self, owner, subject):
        binding, keys = self._identity(owner, subject)
        with self._lock:
            now = self._clock()
            self._expire(now)
            self._check_lock(keys)
            if len(self._total) >= _SEND_LIMIT:
                raise SessionError(429, "mail_budget", "최근 31일간 서버의 메일 발송 한도에 도달했습니다. 운영자에게 문의해 주세요.")
            for key in keys:
                times = self._attempts.get(key)
                if times and (len(times) >= 5 or now - times[-1] < 60):
                    delay = times[0] + 900 if len(times) >= 5 else times[-1] + 60
                    raise SessionError(429, "mail_limit", f"{int(delay - now) + 1}초 후 다시 요청해 주세요.")
            if self._total and now - self._total[-1] < 1:
                raise SessionError(429, "mail_busy", "다른 메일을 발송 중입니다. 1초 후 다시 시도해 주세요.")
            self._total.append(now)
            for key in keys:
                self._attempts.setdefault(key, deque()).append(now)
            record = Challenge(binding, token_bytes(16), now + 300)
            self._records[owner] = record
        code = f"{randbelow(1_000_000):06d}"
        try:
            self._deliver(subject.email.get_secret_value(), code)
        except Exception:
            with self._lock:
                if self._records.get(owner) is record:
                    del self._records[owner]
            raise SessionError(503, "delivery_failed", "인증번호 발송에 실패했습니다. 60초 후 다시 시도해 주세요.") from None
        with self._lock:
            if self._records.get(owner) is not record:
                raise SessionError(409, "otp_replaced", "최근 발송 요청을 확인해 주세요.")
            record.digest = self._mac(record.nonce + code.encode())
            record.expires = self._clock() + 300

    def verify(self, owner, subject, code):
        binding, keys = self._identity(owner, subject)
        with self._lock:
            now = self._clock()
            self._expire(now)
            self._check_lock(keys)
            record = self._records.get(owner)
            if not record or not record.digest or record.binding != binding:
                raise SessionError(403, "otp_expired", "인증 요청이 만료되었거나 변경되었습니다. 다시 발송해 주세요.")
            if not compare_digest(record.digest, self._mac(record.nonce + code.encode())):
                for key in keys:
                    self._failures.setdefault(key, deque()).append(now)
                if any(len(self._failures[key]) >= 5 for key in keys):
                    del self._records[owner]
                    self._check_lock(keys)
                raise SessionError(403, "otp_invalid", "인증번호가 일치하지 않습니다.")
            record.digest = None
            record.verified = True
            record.expires = now + 600

    def consume(self, owner, subject):
        binding, _ = self._identity(owner, subject)
        with self._lock:
            self._expire(self._clock())
            record = self._records.get(owner)
            if not record or not record.verified or record.binding != binding:
                raise SessionError(403, "verification_required", "입력한 정보로 이메일 인증을 완료해 주세요.")
            del self._records[owner]

"""Web interface for server-approved DFSA v0.3 analysis."""

import asyncio
from base64 import b64encode
from collections import deque
from contextlib import asynccontextmanager
from dataclasses import dataclass
import logging
from math import ceil
import os
from pathlib import Path
import re
from secrets import compare_digest, token_urlsafe
from time import monotonic

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from pydantic import Field, StrictBool, TypeAdapter
from starlette.middleware.trustedhost import TrustedHostMiddleware

from dfsa.contracts.v03 import (
    ApprovalInput, ConfirmationResponse, DirectURLApproval, DiscoveryStatus, SearchCandidateApproval,
    SessionPhase, SubjectInput,
)
from dfsa.contracts.v03.common import ContractModel, Count
from dfsa.contracts.v03.discovery import scope_contains
from dfsa.service.email_verification import EmailVerification
from dfsa.service.orchestrator_v03 import OrchestratorV03, SessionError, SessionView

_COOKIE = "dfsa_v03_owner"
_DEFAULT_SCOPE = "https://adsl.ssu.ac.kr/"
_HOST_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_START_LIMIT = 5
_START_WINDOW = 60
logger = logging.getLogger("uvicorn.error.dfsa.discovery.api")


def _deployment_boundary() -> tuple[list[str], bytes | None]:
    hosts = ["localhost", "127.0.0.1"]
    configured = (
        os.getenv("RENDER_EXTERNAL_HOSTNAME", ""),
        *os.getenv("DFSA_ALLOWED_HOSTS", "").split(","),
    )
    for value in configured:
        host = value.strip().lower()
        if not host:
            continue
        if len(host) > 253 or not all(_HOST_LABEL.fullmatch(label) for label in host.split(".")):
            raise RuntimeError("Allowed hosts must be explicit names without wildcards, URLs or ports.")
        if host not in hosts:
            hosts.append(host)
    if len(hosts) == 2:
        if os.getenv("RENDER", "").lower() == "true":
            raise RuntimeError("Render requires RENDER_EXTERNAL_HOSTNAME or an explicit DFSA_ALLOWED_HOSTS entry.")
        return hosts, None

    password = os.getenv("DFSA_DEPLOYMENT_PASSWORD", "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{32,}", password):
        raise RuntimeError("Set DFSA_DEPLOYMENT_PASSWORD to a random URL-safe secret of at least 32 characters.")
    return hosts, b64encode(f"dfsa:{password}".encode("ascii"))


def _same_scope(first: str, second: str) -> bool:
    return scope_contains(first, second) and scope_contains(second, first)


@dataclass(frozen=True)
class Settings:
    search_ready: bool
    profiling_ready: bool
    analysis_ready: bool
    scopes: tuple[str, ...]

    @classmethod
    def from_env(cls):
        raw = os.getenv("DFSA_APPROVED_SCOPES", "").strip()
        try:
            urls = TypeAdapter(list[str]).validate_json(raw) if raw else [_DEFAULT_SCOPE]
            scopes = []
            for url in urls:
                scope = DirectURLApproval(origin="direct_url", scope_url=url).scope_url
                if not any(_same_scope(scope, previous) for previous in scopes):
                    scopes.append(scope)
            if not scopes:
                raise ValueError
        except ValueError:
            raise RuntimeError("DFSA_APPROVED_SCOPES requires reviewed HTTPS laboratory URLs.") from None
        return cls(
            bool(os.getenv("SERPAPI_API_KEY", "").strip()),
            bool(os.getenv("DFSA_LLM_API_KEY", "").strip()),
            bool(os.getenv("DFSA_C_FACTCHAT_API_KEY", "").strip()),
            tuple(scopes),
        )


class StartInput(ContractModel):
    subject: SubjectInput
    consent: StrictBool


class VerifyInput(StartInput):
    code: str = Field(pattern=r"^[0-9]{6}$", repr=False, exclude=True)


class RevisionInput(ContractModel):
    revision: Count


class ApproveInput(RevisionInput):
    approval: ApprovalInput
    profiling_llm_approved: StrictBool = False
    analysis_llm_approved: StrictBool = False


def _owner(request: Request) -> str:
    owner = request.cookies.get(_COOKIE, "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", owner):
        raise SessionError(404, "session_not_found", "분석 세션을 찾을 수 없습니다.")
    return owner


def _diagnostic(discovery, candidates):
    if discovery.status == DiscoveryStatus.NOT_RUN:
        return "search_unavailable", "서버의 검색 서비스 설정을 확인해 주세요."
    if len(candidates) > 1:
        code, message = "demo_lab_ambiguous", "승인 범위와 일치하는 연구실 후보가 여러 개입니다."
    elif any(error.code == "SEARCH_LIMIT_ERROR" for error in discovery.errors):
        code, message = "serpapi_rate_limited", "검색 서비스의 요청 한도에 도달했습니다."
    elif discovery.status == DiscoveryStatus.FAILED or any(
        query.status == "failed" for query in discovery.queries
    ):
        code, message = "demo_search_failed", "검색 서비스 호출을 완료하지 못했습니다."
    elif discovery.candidates:
        code, message = "demo_lab_scope_mismatch", "검색 후보 중 승인된 탐색 범위로 선택할 수 있는 연구실이 없습니다."
    else:
        code, message = "demo_lab_not_found", "검색에서 연구실 후보를 찾지 못했습니다."
    return code, message


def _view(view: SessionView, settings: Settings) -> dict:
    state = view.state
    data = {
        "request_id": state.request_id, "revision": state.revision, "phase": state.phase,
        "retry_after_seconds": view.retry_after_seconds,
    }
    if state.phase == SessionPhase.AWAITING_LABORATORY_APPROVAL:
        data["candidates"] = [
            {"origin": "search_candidate", "candidate_id": candidate.candidate_id, "scope_url": scope}
            for candidate in state.discoverability.candidates if candidate.candidate_id in view.selectable_candidate_ids
            for scope in settings.scopes if _same_scope(scope, candidate.main_url)
        ]
        data["direct_scopes"] = () if data["candidates"] else settings.scopes
        code, message = _diagnostic(state.discoverability, data["candidates"])
        data["diagnostic"] = {"code": code, "message": message}
    if state.confirmation is not None:
        data["confirmation"] = state.confirmation.model_dump(mode="json")
    if state.result is not None:
        data["result"] = state.result.model_dump(mode="json")
        data["module_c_outcome"] = view.module_c_outcome
    return data


def create_app(*, service: OrchestratorV03 | None = None) -> FastAPI:
    allowed_hosts, deployment_token = _deployment_boundary()
    settings = Settings.from_env()
    email = EmailVerification.from_env()
    if service is None:
        try:
            service = OrchestratorV03(approved_scopes=settings.scopes)
        except ValueError:
            raise RuntimeError("A configured laboratory scope is invalid.") from None

    @asynccontextmanager
    async def lifespan(_app):
        render_commit = os.getenv("RENDER_GIT_COMMIT", "")
        if re.fullmatch(r"[a-f0-9]{40}", render_commit):
            logger.info("discovery deployment render_git_commit=%s", render_commit)

        async def expire_sessions():
            while True:
                await asyncio.sleep(60)
                await asyncio.to_thread(service.expire_due)
                if email:
                    email.expire_due()

        task = asyncio.create_task(expire_sessions())
        try:
            yield
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    app = FastAPI(title="DFSA v0.3", lifespan=lifespan)
    start_attempts: deque[float] = deque()

    @app.middleware("http")
    async def browser_boundary(request: Request, call_next):
        response = None
        if deployment_token is not None:
            scheme, _, credential = request.headers.get("authorization", "").partition(" ")
            if scheme.lower() != "basic" or not compare_digest(credential.encode("latin-1"), deployment_token):
                response = JSONResponse(
                    {"detail": {"message": "시연 접속 권한이 필요합니다."}}, status_code=401,
                    headers={"WWW-Authenticate": 'Basic realm="DFSA Demo"'},
                )
            elif request.method not in {"GET", "HEAD", "OPTIONS"}:
                origin = request.headers.get("origin")
                if origin is not None and origin != f"https://{request.url.netloc}":
                    response = JSONResponse({"detail": {"message": "같은 사이트에서 요청해 주세요."}}, status_code=403)
                elif request.method == "POST" and request.url.path.rstrip("/") == "/api/v03/sessions":
                    now = monotonic()
                    while start_attempts and start_attempts[0] <= now - _START_WINDOW:
                        start_attempts.popleft()
                    if len(start_attempts) >= _START_LIMIT:
                        retry_after = ceil(start_attempts[0] + _START_WINDOW - now)
                        logger.warning("discovery start_rejected code=dfsa_rate_limited retry_after=%d", retry_after)
                        response = JSONResponse(
                            {"detail": {"code": "dfsa_rate_limited",
                                        "message": "분석 시작 요청이 많습니다. 잠시 뒤 다시 시도해 주세요."}},
                            status_code=429, headers={"Retry-After": str(retry_after)},
                        )
                    else:
                        start_attempts.append(now)
        if response is None:
            response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response

    app.add_middleware(TrustedHostMiddleware, allowed_hosts=allowed_hosts, www_redirect=False)

    @app.exception_handler(RequestValidationError)
    async def invalid_input(_request, _error):
        return JSONResponse({"detail": {"message": "입력 형식을 확인해 주세요."}}, status_code=422)

    @app.exception_handler(SessionError)
    async def session_error(_request, error):
        return JSONResponse(
            {"detail": {"code": error.code, "message": error.message}}, status_code=error.status_code,
        )

    @app.get("/api/v03/config")
    def config():
        return {
            "mode": "email" if email else "disabled",
            "ready": email is not None,
            "search_available": settings.search_ready,
            "profiling_llm_available": settings.profiling_ready,
            "analysis_llm_available": settings.analysis_ready,
        }

    def require_consent(body):
        if not email:
            raise SessionError(503, "mail_unavailable", "서버의 이메일 인증 설정을 확인해 주세요.")
        if not body.consent:
            raise SessionError(403, "consent_required", "본인 분석 및 외부 전송 동의가 필요합니다.")

    @app.post("/api/v03/email/send")
    def send(body: StartInput, request: Request):
        require_consent(body)
        try:
            owner = _owner(request)
        except SessionError:
            owner = token_urlsafe(32)
        try:
            email.send(owner, body.subject)
            response = JSONResponse({"expires_in": 300, "resend_after": 60})
        except SessionError as error:
            # Bind even a failed delivery to the same browser's attempt budget.
            response = JSONResponse({"detail": {"code": error.code, "message": error.message}},
                                    status_code=error.status_code)
        response.set_cookie(
            _COOKIE, owner, httponly=True, samesite="strict",
            secure=deployment_token is not None or request.url.scheme == "https",
        )
        return response

    @app.post("/api/v03/email/verify")
    def verify(body: VerifyInput, request: Request):
        require_consent(body)
        email.verify(_owner(request), body.subject, body.code)
        return {"verified": True, "expires_in": 600}

    @app.post("/api/v03/sessions")
    def start(body: StartInput, request: Request):
        require_consent(body)
        owner = request.cookies.get(_COOKIE, "")
        email.consume(owner, body.subject)
        if not settings.search_ready:
            logger.warning("discovery start_rejected code=SEARCH_API_KEY_MISSING")
        # The same verified consent covers both selection paths within these reviewed scopes.
        allow_b = body.consent and settings.profiling_ready
        allow_c = body.consent and settings.analysis_ready
        view = service.start(
            body.subject, owner=owner, discover=settings.search_ready,
            use_analysis_llm=allow_c, require_public_email=True,
        )
        discovery = view.state.discoverability
        matches = [(candidate, scope) for candidate in discovery.candidates for scope in settings.scopes
                   if _same_scope(scope, candidate.main_url)]
        candidates = [(c, s) for c, s in matches if c.candidate_id in view.selectable_candidate_ids]
        logger.info(
            "discovery demo_scope_check status=%s candidates=%d selectable_candidates=%d "
            "scope_matches=%d selectable_scope_matches=%d",
            discovery.status.value, len(discovery.candidates), len(view.selectable_candidate_ids),
            len(matches), len(candidates),
        )
        if len(candidates) != 1:
            service._remember_web_approvals(
                view.state.request_id, owner=owner, revision=view.state.revision, profiling=allow_b, analysis=allow_c,
            )
            code, _ = _diagnostic(discovery, candidates)
            logger.warning("discovery demo_start_rejected code=%s", code)
            return _view(view, settings)
        candidate, scope = candidates[0]
        return _view(service.approve(
            view.state.request_id,
            SearchCandidateApproval(origin="search_candidate", candidate_id=candidate.candidate_id,
                                    scope_url=scope),
            owner=owner, revision=view.state.revision,
            profiling_llm_approved=allow_b, analysis_llm_approved=allow_c,
        ), settings)

    @app.get("/api/v03/sessions/{request_id}")
    def state(request_id: str, request: Request):
        return _view(service.get_state(request_id, owner=_owner(request)), settings)

    @app.post("/api/v03/sessions/{request_id}/approve")
    def approve(request_id: str, body: ApproveInput, request: Request):
        view = service.get_state(request_id, owner=_owner(request))
        offered = _view(view, settings)
        if body.approval.origin == "direct_url":
            allowed = body.approval.scope_url in offered.get("direct_scopes", ())
        else:
            allowed = body.approval.model_dump(mode="json") in offered.get("candidates", ())
        if not allowed:
            raise SessionError(403, "scope_denied", "서버가 제시한 연구실만 선택할 수 있습니다.")
        # Omission retains the initial grant. Explicit refusals always take precedence.
        allow_b, allow_c = view.web_approvals
        if "profiling_llm_approved" in body.model_fields_set:
            allow_b = allow_b and body.profiling_llm_approved
        if "analysis_llm_approved" in body.model_fields_set:
            allow_c = allow_c and body.analysis_llm_approved
        return _view(service.approve(
            request_id, body.approval, owner=_owner(request), revision=body.revision,
            profiling_llm_approved=allow_b, analysis_llm_approved=allow_c,
        ), settings)

    @app.post("/api/v03/sessions/{request_id}/advance")
    def advance(request_id: str, body: RevisionInput, request: Request):
        return _view(service.advance(request_id, owner=_owner(request), revision=body.revision), settings)

    @app.post("/api/v03/sessions/{request_id}/confirmation")
    def confirm(request_id: str, body: ConfirmationResponse, request: Request):
        return _view(service.respond_confirmation(request_id, body, owner=_owner(request)), settings)

    @app.post("/api/v03/sessions/{request_id}/cancel")
    def cancel(request_id: str, body: RevisionInput, request: Request):
        return _view(service.cancel(request_id, owner=_owner(request), revision=body.revision), settings)

    frontend = Path(__file__).resolve().parents[3] / "frontend"

    @app.get("/", include_in_schema=False)
    def index():
        return FileResponse(frontend / "index.html")

    @app.get("/{asset}", include_in_schema=False)
    def frontend_asset(asset: str):
        if asset not in {"analysis.js", "background.png", "cat.png", "logo.png", "tubeCircle.png", "tubeRectangle.png"}:
            raise HTTPException(404)
        return FileResponse(frontend / asset)

    return app

"""Web interface for server-approved DFSA v0.3 analysis."""

import asyncio
from base64 import b64encode
from collections import deque
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
import logging
from math import ceil
import os
from pathlib import Path
import re
from secrets import compare_digest, token_urlsafe
from time import monotonic

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from pydantic import TypeAdapter
from starlette.middleware.trustedhost import TrustedHostMiddleware

from dfsa.contracts.v03 import (
    ApprovalInput, ConfirmationResponse, DirectURLApproval, DiscoveryStatus, SearchCandidateApproval,
    SessionPhase, SubjectInput,
)
from dfsa.contracts.v03.common import ContractModel, Count
from dfsa.contracts.v03.discovery import scope_contains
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


class DemoTarget(ContractModel):
    subject: SubjectInput
    scope_url: str


def _identity(subject: SubjectInput) -> tuple[str, str, str]:
    return subject.name, subject.organization, subject.email.get_secret_value()


def _same_scope(first: str, second: str) -> bool:
    return scope_contains(first, second) and scope_contains(second, first)


@dataclass(frozen=True)
class Settings:
    demo: bool
    live: bool
    search_ready: bool
    profiling_ready: bool
    analysis_ready: bool
    scopes: tuple[str, ...]
    targets: dict[tuple[str, str, str], str] = field(repr=False)

    @classmethod
    def from_env(cls):
        legacy_mode = os.getenv("DFSA_DEMO_MODE", "").strip()
        advanced = os.getenv("DFSA_V03_LIVE_ENABLED") == "1"
        configured_targets = os.getenv("DFSA_DEMO_TARGETS", "").strip()
        use_approved_targets = legacy_mode == "1" or (not legacy_mode and not advanced and bool(configured_targets))
        targets = {}
        if use_approved_targets:
            try:
                approved = TypeAdapter(list[DemoTarget]).validate_json(configured_targets or "[]")
                for target in approved:
                    scope = DirectURLApproval(origin="direct_url", scope_url=target.scope_url).scope_url
                    identity = _identity(target.subject)
                    if identity in targets:
                        raise ValueError("Duplicate demo target")
                    targets[identity] = scope
                if not targets and legacy_mode == "1":
                    raise ValueError("Missing demo targets")
            except ValueError:
                raise RuntimeError("DFSA_DEMO_TARGETS must contain unique approved subjects and valid HTTPS scopes.") from None
        demo = bool(targets)
        scopes = tuple(dict.fromkeys(targets.values())) if demo else (_DEFAULT_SCOPE,)
        return cls(
            demo, demo or advanced,
            bool(os.getenv("SERPAPI_API_KEY", "").strip()),
            bool(os.getenv("DFSA_LLM_API_KEY", "").strip()),
            bool(os.getenv("DFSA_C_FACTCHAT_API_KEY", "").strip()),
            scopes, targets,
        )


class StartInput(ContractModel):
    subject: SubjectInput
    search_approved: bool = False


class RevisionInput(ContractModel):
    revision: Count


class ApproveInput(RevisionInput):
    approval: ApprovalInput
    profiling_llm_approved: bool = False
    analysis_llm_approved: bool = False


def _owner(request: Request) -> str:
    owner = request.cookies.get(_COOKIE, "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", owner):
        raise SessionError(404, "session_not_found", "분석 세션을 찾을 수 없습니다.")
    return owner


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
        data["direct_scopes"] = settings.scopes
    if state.confirmation is not None:
        data["confirmation"] = state.confirmation.model_dump(mode="json")
    if state.result is not None:
        data["result"] = state.result.model_dump(mode="json")
    return data


def create_app(*, service: OrchestratorV03 | None = None) -> FastAPI:
    allowed_hosts, deployment_token = _deployment_boundary()
    settings = Settings.from_env()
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
            "mode": "demo" if settings.demo else "normal" if settings.live else "disabled",
            "ready": settings.live and (not settings.demo or settings.search_ready),
            "search_available": settings.search_ready,
            "profiling_llm_available": settings.profiling_ready,
            "analysis_llm_available": settings.analysis_ready,
        }

    @app.post("/api/v03/sessions")
    def start(body: StartInput, request: Request, response: Response):
        scope = None
        if not settings.live:
            raise SessionError(503, "live_disabled", "이 서버에서는 실제 분석이 꺼져 있습니다.")
        if settings.demo:
            scope = settings.targets.get(_identity(body.subject))
            if scope is None:
                raise SessionError(403, "demo_scope_denied", "사전에 승인된 대상 정보만 분석할 수 있습니다.")
        if (settings.demo or body.search_approved) and not settings.search_ready:
            logger.warning("discovery start_rejected code=SEARCH_API_KEY_MISSING")
            raise SessionError(503, "search_unavailable", "서버의 검색 서비스 설정을 확인해 주세요.")
        try:
            owner = _owner(request)
        except SessionError:
            owner = token_urlsafe(32)
            response.set_cookie(
                _COOKIE, owner, httponly=True, samesite="strict",
                secure=deployment_token is not None or request.url.scheme == "https",
            )
        view = service.start(
            body.subject, owner=owner, discover=settings.demo or body.search_approved,
            use_analysis_llm=settings.analysis_ready,
        )
        if settings.demo:
            discovery = view.state.discoverability
            scope_matches = [
                candidate for candidate in discovery.candidates if _same_scope(scope, candidate.main_url)
            ]
            candidates = [
                candidate for candidate in scope_matches if candidate.candidate_id in view.selectable_candidate_ids
            ]
            logger.info(
                "discovery demo_scope_check status=%s candidates=%d selectable_candidates=%d "
                "scope_matches=%d selectable_scope_matches=%d",
                discovery.status.value, len(discovery.candidates), len(view.selectable_candidate_ids),
                len(scope_matches), len(candidates),
            )
            if len(candidates) != 1:
                service.cancel(view.state.request_id, owner=owner, revision=view.state.revision)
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
                logger.warning("discovery demo_start_rejected code=%s", code)
                raise SessionError(409, code, message)
            view = service.approve(
                view.state.request_id,
                SearchCandidateApproval(origin="search_candidate", candidate_id=candidates[0].candidate_id,
                                        scope_url=scope),
                owner=owner, revision=view.state.revision,
                profiling_llm_approved=settings.profiling_ready, analysis_llm_approved=settings.analysis_ready,
            )
        return _view(view, settings)

    @app.get("/api/v03/sessions/{request_id}")
    def state(request_id: str, request: Request):
        return _view(service.get_state(request_id, owner=_owner(request)), settings)

    @app.post("/api/v03/sessions/{request_id}/approve")
    def approve(request_id: str, body: ApproveInput, request: Request):
        if settings.demo:
            raise SessionError(403, "server_approval_only", "승인된 탐색 범위는 서버에서 관리합니다.")
        return _view(service.approve(
            request_id, body.approval, owner=_owner(request), revision=body.revision,
            profiling_llm_approved=body.profiling_llm_approved and settings.profiling_ready,
            analysis_llm_approved=body.analysis_llm_approved and settings.analysis_ready,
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

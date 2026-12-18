"""Local development HTTP API for DFSA v0.3."""
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from typing import Any, Literal
from urllib.parse import unquote, urlparse
from uuid import uuid4

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator

from dfsa.contracts.v03 import (
    ApprovalInput,
    ConfirmationResponse,
    Discoverability,
    DiscoveryReport,
    DiscoveryRequest,
    DiscoveryStatus,
    ErrorDetail,
    SessionPhase,
    SubjectInput,
)
from dfsa.modules.search.runner_v3 import run_discovery
from dfsa.service import orchestrator

try:
    from dfsa.service import orchestrator_v03 as _orchestrator_v03
except ImportError:  # pragma: no cover
    _orchestrator_v03 = None

_APPROVAL_INPUT_ADAPTER = TypeAdapter(ApprovalInput)


class AnalyzeRequestV03(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=1, max_length=80)
    official_organization: str = Field(..., min_length=1, max_length=120)
    verified_abbreviation: str | None = Field(default=None, max_length=80)
    email: str | None = Field(default=None, max_length=254)
    emails: list[str] = Field(default_factory=list)
    approved_urls: list[str] = Field(default_factory=list)
    direct_urls: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def normalize_inputs(self) -> "AnalyzeRequestV03":
        merged_emails: list[str] = []
        for raw in [*(self.emails or []), *([self.email] if self.email else [])]:
            cleaned = (raw or "").strip()
            if cleaned and cleaned not in merged_emails:
                merged_emails.append(cleaned)
        self.emails = merged_emails
        self.email = merged_emails[0] if merged_emails else None

        self.approved_urls = _dedupe_urls(self.approved_urls)
        self.direct_urls = _dedupe_urls(self.direct_urls)
        return self


class SessionSubjectPayload(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str = Field(..., min_length=1, max_length=80)
    official_organization: str = Field(..., min_length=1, max_length=120)
    email: str | None = Field(default=None, max_length=254)
    emails: list[str] = Field(default_factory=list)
    verified_abbreviation: str | None = Field(default=None, max_length=80)


class SessionStartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    subject: SessionSubjectPayload
    discover: bool = True
    use_analysis_llm: bool = False
    approved_scopes: list[str] = Field(default_factory=list)


class SessionApproveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    approval: dict[str, Any]
    revision: int = Field(..., ge=0)
    profiling_llm_approved: bool = False
    analysis_llm_approved: bool = False


class SessionAdvanceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    revision: int | None = Field(default=None, ge=0)


class SessionConfirmationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["confirm", "reject", "defer"]
    revision: int = Field(..., ge=0)
    candidate_id: str | None = None


@dataclass
class _SessionEntry:
    request_id: str
    owner: str
    orchestrator: Any
    subject: SessionSubjectPayload
    use_analysis_llm: bool


class _SessionStore:
    def __init__(self) -> None:
        self._lock = Lock()
        self._entries: dict[str, _SessionEntry] = {}

    def put(self, entry: _SessionEntry) -> None:
        with self._lock:
            self._entries[entry.request_id] = entry

    def get(self, request_id: str) -> _SessionEntry | None:
        with self._lock:
            return self._entries.get(request_id)


_SESSION_STORE = _SessionStore()


def _dedupe_urls(urls: list[str]) -> list[str]:
    result: list[str] = []
    for raw in urls or []:
        cleaned = (raw or "").strip()
        if cleaned and cleaned not in result:
            result.append(cleaned)
    return result


def _clean_evidence(text: Any, fallback: str = "") -> str:
    cleaned = str(text or "").strip()
    if not cleaned:
        return fallback
    lowered = cleaned.lower()
    if "연결된 검색 결과 id" in lowered:
        return fallback
    if lowered.startswith("q_") and ("(#" in lowered or "_r_" in lowered):
        return fallback
    return cleaned


def _infer_page_title(url: str, fallback: str) -> str:
    if not url:
        return fallback
    try:
        parsed = urlparse(url)
        segments = [seg for seg in parsed.path.strip("/").split("/") if seg]
        if segments:
            return f"{parsed.hostname} · {unquote(segments[-1])}"
        return parsed.hostname or fallback
    except Exception:
        return fallback


def _get_v03_pipeline_fn():
    candidates = [
        getattr(orchestrator, "run_pipeline_v03", None),
        getattr(orchestrator, "run_pipeline", None),
    ]
    if _orchestrator_v03 is not None:
        candidates.extend(
            [
                getattr(_orchestrator_v03, "run_pipeline_v03", None),
                getattr(_orchestrator_v03, "run_pipeline", None),
            ]
        )
    not_connected = getattr(orchestrator, "_not_connected", None)
    for fn in candidates:
        if callable(fn) and fn is not not_connected:
            return fn
    return None


def _get_orchestrator_v03_cls():
    if _orchestrator_v03 is None:
        return None
    return getattr(_orchestrator_v03, "OrchestratorV03", None)


def _has_v03_pipeline() -> bool:
    return _get_v03_pipeline_fn() is not None or _get_orchestrator_v03_cls() is not None


def _resolve_owner(x_owner: str | None) -> str:
    cleaned = (x_owner or "").strip()
    return cleaned or "local_browser_owner"


def _require_entry(request_id: str, owner: str) -> _SessionEntry:
    entry = _SESSION_STORE.get(request_id)
    if entry is None:
        raise HTTPException(
            status_code=404,
            detail={"code": "SESSION_NOT_FOUND", "message": "세션을 찾을 수 없습니다."},
        )
    if entry.owner != owner:
        raise HTTPException(
            status_code=403,
            detail={"code": "OWNER_MISMATCH", "message": "세션 소유자가 일치하지 않습니다."},
        )
    return entry


def _call_with_supported_kwargs(fn: Any, *args: Any, **kwargs: Any) -> Any:
    try:
        return fn(*args, **kwargs)
    except TypeError:
        filtered = {k: v for k, v in kwargs.items() if k not in {"use_analysis_llm", "profiling_llm_approved", "analysis_llm_approved"}}
        return fn(*args, **filtered)


from enum import Enum


def _serialize_model(obj: Any) -> Any:
    if obj is None:
        return None
    if isinstance(obj, Enum):
        return obj.value
    if hasattr(obj, "model_dump"):
        return obj.model_dump(mode="json")
    if isinstance(obj, dict):
        return {k: _serialize_model(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [_serialize_model(item) for item in obj]
    if hasattr(obj, "__dataclass_fields__"):
        return {
            name: _serialize_model(getattr(obj, name))
            for name in obj.__dataclass_fields__
        }
    return obj


def _build_session_view_payload(entry: _SessionEntry, view: Any) -> dict[str, Any]:
    raw = _serialize_model(view)
    if not isinstance(raw, dict):
        raw = {"state": {}}
    state = raw.get("state") if isinstance(raw.get("state"), dict) else {}
    req_id = state.get("request_id") or raw.get("request_id") or entry.request_id
    revision = state.get("revision") if isinstance(state.get("revision"), int) else raw.get("revision", 0)
    phase = state.get("phase") or raw.get("phase") or raw.get("status")
    return {
        "schema_version": "v0.3",
        "request_id": req_id,
        "revision": revision,
        "status": phase,
        "selectable_candidate_ids": raw.get("selectable_candidate_ids") or [],
        "retry_after_seconds": raw.get("retry_after_seconds"),
        "state": {
            **state,
            "request_id": req_id,
            "revision": revision,
            "phase": phase,
        },
    }


def _build_fallback_v03_report(
    payload: AnalyzeRequestV03, discovery_report: DiscoveryReport
) -> dict[str, Any]:
    dumped = discovery_report.model_dump(mode="json")

    merged_urls = _dedupe_urls([*payload.approved_urls, *payload.direct_urls])
    if not merged_urls:
        merged_urls = _dedupe_urls([c.main_url for c in discovery_report.candidates])

    candidates_out: list[dict[str, Any]] = []
    for idx, url in enumerate(merged_urls, start=1):
        matched = next((c for c in discovery_report.candidates if c.main_url == url), None)
        candidates_out.append(
            {
                "candidate_id": matched.candidate_id if matched else f"approved_{idx:04d}",
                "main_url": url,
                "search_result_ids": list(matched.search_result_ids) if matched else [],
                "approved": True,
            }
        )

    personal_context: list[dict[str, str]] = [
        {
            "category": "대상 식별 정보",
            "value": f"{payload.name} ({payload.official_organization})",
            "evidence": (
                f"로컬 식별 이메일 {len(payload.emails)}건 등록됨"
                if payload.emails
                else "이름 및 공식 소속 입력"
            ),
        }
    ]
    organization_context: list[dict[str, str]] = [
        {
            "category": "승인된 연구실 범위",
            "value": url,
            "evidence": "사용자 승인 또는 직접 입력 Main URL",
        }
        for url in merged_urls
    ]

    exposures: list[dict[str, Any]] = []
    for c in candidates_out:
        main_url = c["main_url"]
        exposures.append(
            {
                "id": c["candidate_id"],
                "type": "공식 연구실",
                "page_title": _infer_page_title(main_url, "승인 연구실 페이지"),
                "value": main_url,
                "source": main_url,
                "evidence": "사용자 승인 또는 직접 입력 URL",
            }
        )
    for r in discovery_report.results:
        source_url = str(r.url)
        exposures.append(
            {
                "id": r.search_result_id,
                "type": "검색 결과",
                "page_title": _infer_page_title(source_url, "공개 검색 결과"),
                "value": source_url,
                "source": source_url,
                "evidence": "검색 결과",
            }
        )

    paths: list[dict[str, Any]] = []
    if candidates_out:
        paths.append(
            {
                "title": "연구실 소속 및 공개 출처 기반 사칭 가능성",
                "status": "승인 범위 확인",
                "description": "승인된 연구실 Main URL과 공개 검색 출처가 연결된 잠재 경로",
                "ids": [e["id"] for e in exposures[:3]],
                "reason": "공식 소속 정보와 승인된 연구실 URL이 확인되어 연구실 관계자 사칭 시나리오에 활용될 수 있습니다.",
                "actions": [
                    "연구실 구성원·지도교수 명의로 전달되는 외부 링크나 자료 요청은 공식 채널로 재확인하세요.",
                    "연구실 웹페이지의 구성원 소개란에 불필요한 개인 연락처가 함께 노출되어 있는지 점검하세요.",
                ],
            }
        )

    primary_url = merged_urls[0] if merged_urls else ""
    membership_info = {
        "status": "candidate_approved" if candidates_out else "unverified",
        "member_name": payload.name,
        "organization_name": payload.official_organization,
        "lab_name": _infer_page_title(primary_url, "승인 연구실"),
        "main_url": primary_url,
    }

    outcome = discovery_report.outcome.value
    if outcome == Discoverability.NOT_FOUND.value and candidates_out:
        outcome = Discoverability.FOUND.value

    status_out = dumped.get("status", "success")
    errors_out = dumped.get("errors", [])
    if candidates_out and status_out == "failed":
        status_out = "partial_success"

    dumped["schema_version"] = "v0.3"
    dumped["status"] = status_out
    dumped["outcome"] = outcome
    dumped["errors"] = errors_out
    dumped["candidates"] = candidates_out
    dumped["membership"] = membership_info
    dumped["personal_context"] = personal_context
    dumped["organization_context"] = organization_context
    dumped["exposures"] = exposures
    dumped["paths"] = paths
    dumped["limitations"] = [
        "이메일 주소는 검색어에 포함하지 않고 로컬 식별 근거로만 사용됩니다.",
        "승인된 연구실 URL 범위 기준으로 구성되었습니다.",
    ]
    dumped["summary"] = {
        "search_result_count": len(discovery_report.results),
        "confirmed_source_count": len(candidates_out),
        "total_exposures": len(exposures),
        "total_risk_paths": len(paths),
    }
    return dumped


def _build_confirmation_reply(
    request_id: str,
    revision: int,
    confirmation: Any,
    subject_name: str,
) -> ConfirmationResponse | None:
    if confirmation is None:
        return None
    candidates = getattr(confirmation, "candidates", None) or []
    if not candidates:
        return None

    normalized_name = subject_name.strip().lower()
    selected = candidates[0]
    for cand in candidates:
        label = str(getattr(cand, "label", "") or "").lower()
        if normalized_name and (normalized_name in label or subject_name.strip() in label):
            selected = cand
            break

    candidate_id = getattr(selected, "candidate_id", None)
    if not candidate_id:
        return None

    conf_revision = getattr(confirmation, "revision", None)
    target_revision = conf_revision if isinstance(conf_revision, int) else revision

    return ConfirmationResponse(
        schema_version="v0.3",
        request_id=request_id,
        revision=target_revision,
        action="confirm",
        candidate_id=candidate_id,
    )


def _run_orchestrator_v03_session(
    payload: AnalyzeRequestV03, discovery_report: DiscoveryReport
) -> dict[str, Any] | None:
    orchestrator_cls = _get_orchestrator_v03_cls()
    if orchestrator_cls is None:
        return None

    target_urls = _dedupe_urls([*payload.approved_urls, *payload.direct_urls])
    if not target_urls:
        return None

    email = payload.email or (payload.emails[0] if payload.emails else None)
    if not email:
        return None

    try:
        service = orchestrator_cls(approved_scopes=tuple(target_urls))
    except Exception as exc:
        print(f"[DFSA v0.3] OrchestratorV03 초기화 실패: {exc}", flush=True)
        return None

    owner = f"api_local_{uuid4().hex}"
    subject = SubjectInput(
        name=payload.name,
        organization=payload.official_organization,
        email=email,
    )

    try:
        view = _call_with_supported_kwargs(service.start, subject, owner=owner, discover=False)
        req_id = view.state.request_id
        primary_url = target_urls[0]

        matched_candidate = next(
            (c for c in discovery_report.candidates if c.main_url == primary_url),
            None,
        )
        if (
            matched_candidate is not None
            and matched_candidate.candidate_id in view.selectable_candidate_ids
        ):
            approval = _APPROVAL_INPUT_ADAPTER.validate_python(
                {
                    "origin": "search_candidate",
                    "candidate_id": matched_candidate.candidate_id,
                    "scope_url": primary_url,
                }
            )
        else:
            approval = _APPROVAL_INPUT_ADAPTER.validate_python(
                {
                    "origin": "direct_url",
                    "scope_url": primary_url,
                }
            )

        view = _call_with_supported_kwargs(service.approve, req_id, approval, owner=owner, revision=view.state.revision)

        max_steps = 32
        steps = 0
        while steps < max_steps:
            if view.state.phase == SessionPhase.RUNNING:
                view = service.advance(req_id, owner=owner, revision=view.state.revision)
            elif view.state.phase == SessionPhase.AWAITING_MEMBER_CONFIRMATION:
                reply = _build_confirmation_reply(
                    req_id,
                    view.state.revision,
                    view.state.confirmation,
                    payload.name,
                )
                if reply is None:
                    return None
                view = service.respond_confirmation(req_id, reply, owner=owner)
            else:
                break
            steps += 1

        if view.state.phase != SessionPhase.COMPLETED:
            return None

        result = service.get_result(req_id, owner=owner)
    except Exception as exc:
        print(f"[DFSA v0.3] OrchestratorV03 세션 실행 실패: {type(exc).__name__}: {exc}", flush=True)
        return None

    dumped = _build_fallback_v03_report(payload, discovery_report)
    result_dump = _serialize_model(result) or {}
    context = result_dump.get("context") or {}
    analysis = result_dump.get("analysis") or {}

    claims = context.get("claims") or []
    relations = context.get("relations") or []
    membership = context.get("membership") or {}

    lab_id = (result_dump.get("approval") or {}).get("laboratory_id")
    subject_id = (result_dump.get("subject") or {}).get("subject_id")

    lab_name = dumped["membership"]["lab_name"]
    pi_name: str | None = None
    research_fields: list[str] = []
    parsed_personal: list[dict[str, str]] = []
    parsed_org: list[dict[str, str]] = []

    for claim in claims:
        if not isinstance(claim, dict):
            continue
        owner_id = claim.get("owner_id")
        content = claim.get("content") or {}
        kind = content.get("kind")
        ctype = content.get("type")
        subtype = content.get("subtype")
        value = content.get("value")
        if not value:
            continue

        value_str = str(value).strip()
        if kind == "taxonomy" and ctype == "identity" and subtype == "name" and owner_id == lab_id:
            lab_name = value_str
        if kind == "taxonomy" and ctype == "relationship" and subtype == "lab_lead":
            pi_name = value_str
        if kind == "taxonomy" and ctype == "interest" and subtype == "research_field":
            if value_str not in research_fields:
                research_fields.append(value_str)

        category_label = subtype or ctype or kind or "문맥"
        item = {
            "category": str(category_label),
            "value": value_str,
            "evidence": "",
        }
        if owner_id == subject_id:
            parsed_personal.append(item)
        elif owner_id == lab_id:
            parsed_org.append(item)

    if parsed_personal:
        dumped["personal_context"] = parsed_personal
    if parsed_org:
        dumped["organization_context"] = [*dumped["organization_context"], *parsed_org]

    dumped["status"] = result_dump.get("status", dumped["status"])
    dumped["claims"] = claims
    dumped["relations"] = relations
    dumped["membership"] = {
        **dumped["membership"],
        "status": membership.get("status", dumped["membership"]["status"]),
        "method": membership.get("method"),
        "lab_name": lab_name,
        "pi_name": pi_name or "",
        "research_area": " · ".join(research_fields),
        "research_areas": research_fields,
    }

    risk_items = analysis.get("security_risk_awareness") or []
    rec_items = analysis.get("security_recommendations") or []
    if risk_items:
        default_actions = dumped["paths"][0]["actions"] if dumped["paths"] else []
        extracted_actions = [
            rec.get("action") or str(rec)
            for rec in rec_items
            if isinstance(rec, dict) and (rec.get("action") or rec)
        ] or default_actions
        dumped["paths"] = [
            {
                "title": item.get("title") or "잠재적 사칭·위험 경로",
                "status": "분석 결과",
                "description": item.get("summary") or item.get("description") or "",
                "ids": [e["id"] for e in dumped["exposures"][:3]],
                "reason": item.get("rationale") or "검증된 문맥과 공개 출처 연결 기반",
                "actions": extracted_actions,
            }
            for item in risk_items
            if isinstance(item, dict)
        ]

    for exp in dumped.get("exposures", []):
        exp["evidence"] = _clean_evidence(exp.get("evidence"), "확인된 공개 출처")

    dumped["summary"]["total_risk_paths"] = len(dumped["paths"])
    dumped["limitations"] = [
        "이메일 주소는 검색어에 포함하지 않고 로컬 식별 근거로만 사용됩니다.",
        "승인·구성원 확인·프로파일링·위험 분석 결과 기준으로 구성되었습니다.",
    ]
    return dumped


def _invoke_v03_pipeline(payload: AnalyzeRequestV03) -> dict[str, Any]:
    req = DiscoveryRequest(
        schema_version="v0.3",
        request_id="req_ui_v03",
        name=payload.name,
        official_organization=payload.official_organization,
        verified_abbreviation=payload.verified_abbreviation,
    )

    pipeline_fn = _get_v03_pipeline_fn()
    if pipeline_fn is not None:
        try:
            raw_result = pipeline_fn(
                payload,
                approved_urls=payload.approved_urls,
                direct_urls=payload.direct_urls,
                emails=payload.emails,
            )
            if hasattr(raw_result, "model_dump"):
                dumped = raw_result.model_dump(mode="json")
            elif isinstance(raw_result, dict):
                dumped = raw_result
            else:
                dumped = dict(raw_result)
            dumped.setdefault("schema_version", "v0.3")
            return dumped
        except TypeError:
            pass
        except RuntimeError as exc:
            if "No v0.2 module connected" not in str(exc):
                raise

    discovery_report = run_discovery(req)
    session_report = _run_orchestrator_v03_session(payload, discovery_report)
    if session_report is not None:
        return session_report
    return _build_fallback_v03_report(payload, discovery_report)


def create_app(*, configure: bool = True) -> FastAPI:
    app = FastAPI(title="DFSA Local API", version="0.3.0")

    @app.middleware("http")
    async def disable_response_caching(request: Request, call_next):
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/favicon.ico", include_in_schema=False)
    def favicon() -> Response:
        return Response(status_code=204)

    @app.get("/api/health")
    def health():
        v03_ready = _has_v03_pipeline()
        return {
            "schema_version": "v0.3",
            "ready": True,
            "modules": {
                "discovery": True,
                "pipeline_v03": v03_ready,
                "sessions": _get_orchestrator_v03_cls() is not None,
            },
        }

    @app.post("/api/v0.3/discovery", response_model=DiscoveryReport)
    def discover(req: DiscoveryRequest) -> DiscoveryReport:
        try:
            return run_discovery(req)
        except Exception:
            return DiscoveryReport(
                schema_version="v0.3",
                request_id=req.request_id,
                status=DiscoveryStatus.FAILED,
                outcome=Discoverability.INDETERMINATE,
                queries=[],
                results=[],
                candidates=[],
                errors=[
                    ErrorDetail(
                        stage="discovery",
                        code="DISCOVERY_ENDPOINT_ERROR",
                        message="Failed to execute discovery request.",
                        retryable=True,
                    )
                ],
            )

    @app.post("/api/v0.3/sessions")
    def create_session(payload: SessionStartRequest, x_owner: str | None = Header(default=None)):
        orchestrator_cls = _get_orchestrator_v03_cls()
        if orchestrator_cls is None:
            raise HTTPException(
                status_code=503,
                detail={"code": "ORCHESTRATOR_UNAVAILABLE", "message": "OrchestratorV03를 사용할 수 없습니다."},
            )
        owner = _resolve_owner(x_owner)
        emails = _dedupe_urls([*(payload.subject.emails or []), *([payload.subject.email] if payload.subject.email else [])])
        email = emails[0] if emails else None
        subject_input = SubjectInput(
            name=payload.subject.name,
            organization=payload.subject.official_organization,
            email=email,
        )
        scopes = tuple(_dedupe_urls(payload.approved_scopes))
        service = orchestrator_cls(approved_scopes=scopes) if scopes else orchestrator_cls()
        view = _call_with_supported_kwargs(
            service.start,
            subject_input,
            owner=owner,
            discover=payload.discover,
            use_analysis_llm=payload.use_analysis_llm,
        )
        req_id = view.state.request_id
        entry = _SessionEntry(
            request_id=req_id,
            owner=owner,
            orchestrator=service,
            subject=payload.subject,
            use_analysis_llm=payload.use_analysis_llm,
        )
        _SESSION_STORE.put(entry)
        return _build_session_view_payload(entry, view)

    @app.get("/api/v0.3/sessions/{request_id}")
    def get_session_state(request_id: str, x_owner: str | None = Header(default=None)):
        entry = _require_entry(request_id, _resolve_owner(x_owner))
        view = entry.orchestrator.get_state(request_id, owner=entry.owner)
        return _build_session_view_payload(entry, view)

    @app.post("/api/v0.3/sessions/{request_id}/approve")
    def approve_session(
        request_id: str,
        payload: SessionApproveRequest,
        x_owner: str | None = Header(default=None),
    ):
        entry = _require_entry(request_id, _resolve_owner(x_owner))
        current_view = entry.orchestrator.get_state(request_id, owner=entry.owner)
        current_rev = getattr(getattr(current_view, "state", None), "revision", None)
        if isinstance(current_rev, int) and current_rev != payload.revision:
            raise HTTPException(
                status_code=409,
                detail={"code": "REVISION_CONFLICT", "message": "세션 revision이 변경되었습니다.", "revision": current_rev},
            )
        approval_obj = _APPROVAL_INPUT_ADAPTER.validate_python(payload.approval)
        view = _call_with_supported_kwargs(
            entry.orchestrator.approve,
            request_id,
            approval_obj,
            owner=entry.owner,
            revision=payload.revision,
            profiling_llm_approved=payload.profiling_llm_approved,
            analysis_llm_approved=payload.analysis_llm_approved,
        )
        return _build_session_view_payload(entry, view)

    @app.post("/api/v0.3/sessions/{request_id}/advance")
    def advance_session(
        request_id: str,
        payload: SessionAdvanceRequest | None = None,
        x_owner: str | None = Header(default=None),
    ):
        entry = _require_entry(request_id, _resolve_owner(x_owner))
        current_view = entry.orchestrator.get_state(request_id, owner=entry.owner)
        current_rev = getattr(getattr(current_view, "state", None), "revision", None)
        req_rev = payload.revision if payload is not None else current_rev
        if isinstance(current_rev, int) and req_rev is not None and current_rev != req_rev:
            raise HTTPException(
                status_code=409,
                detail={"code": "REVISION_CONFLICT", "message": "세션 revision이 변경되었습니다.", "revision": current_rev},
            )
        view = entry.orchestrator.advance(request_id, owner=entry.owner, revision=current_rev)
        return _build_session_view_payload(entry, view)

    @app.post("/api/v0.3/sessions/{request_id}/confirmation")
    def respond_session_confirmation(
        request_id: str,
        payload: SessionConfirmationRequest,
        x_owner: str | None = Header(default=None),
    ):
        entry = _require_entry(request_id, _resolve_owner(x_owner))
        current_view = entry.orchestrator.get_state(request_id, owner=entry.owner)
        current_rev = getattr(getattr(current_view, "state", None), "revision", None)
        if isinstance(current_rev, int) and current_rev != payload.revision:
            raise HTTPException(
                status_code=409,
                detail={"code": "REVISION_CONFLICT", "message": "세션 revision이 변경되었습니다.", "revision": current_rev},
            )
        reply = ConfirmationResponse(
            schema_version="v0.3",
            request_id=request_id,
            revision=payload.revision,
            action=payload.decision,
            candidate_id=payload.candidate_id,
        )
        view = entry.orchestrator.respond_confirmation(request_id, reply, owner=entry.owner)
        return _build_session_view_payload(entry, view)

    @app.get("/api/v0.3/sessions/{request_id}/result")
    def get_session_result(request_id: str, x_owner: str | None = Header(default=None)):
        entry = _require_entry(request_id, _resolve_owner(x_owner))
        result = entry.orchestrator.get_result(request_id, owner=entry.owner)
        dumped = _serialize_model(result)
        if isinstance(dumped, dict):
            dumped.setdefault("schema_version", "v0.3")
        return dumped

    @app.get("/api/v0.3/sessions/{request_id}/diagnostics")
    def get_session_diagnostics(request_id: str, x_owner: str | None = Header(default=None)):
        entry = _require_entry(request_id, _resolve_owner(x_owner))
        diag_fn = getattr(entry.orchestrator, "get_diagnostics", None)
        if not callable(diag_fn):
            return {"schema_version": "v0.3", "stages": {}, "profiling_errors": [], "errors": []}
        dumped = _serialize_model(diag_fn(request_id, owner=entry.owner))
        if isinstance(dumped, dict):
            dumped.setdefault("schema_version", "v0.3")
        return dumped

    @app.post("/api/analyze")
    def analyze(payload: AnalyzeRequestV03):
        try:
            data = _invoke_v03_pipeline(payload)
            if isinstance(data, dict):
                data.setdefault("schema_version", "v0.3")
            return data
        except Exception as exc:
            import traceback

            print(f"[DFSA v0.3] 파이프라인 예외: {type(exc).__name__}: {exc}", flush=True)
            traceback.print_exc()
            return JSONResponse(
                status_code=500,
                content={
                    "schema_version": "v0.3",
                    "detail": {
                        "code": "ANALYSIS_FAILED",
                        "message": "분석 처리 중 서버 오류가 발생했습니다.",
                    },
                },
            )

    frontend_dir = Path(__file__).resolve().parents[3] / "frontend"

    if not (frontend_dir / "index.html").is_file():
        raise RuntimeError(f"index.html을 찾을 수 없다: {frontend_dir / 'index.html'}")

    app.mount(
        "/",
        StaticFiles(directory=str(frontend_dir), html=True),
        name="frontend",
    )

    return app
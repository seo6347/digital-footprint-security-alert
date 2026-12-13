"""Local development HTTP API for DFSA v0.3."""
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from fastapi import FastAPI
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, model_validator

from dfsa.contracts import Subject
from dfsa.contracts.v03 import (
    Discoverability,
    DiscoveryReport,
    DiscoveryRequest,
    DiscoveryStatus,
    ErrorDetail,
)
from dfsa.modules.search.runner_v3 import run_discovery
from dfsa.service import orchestrator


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


def _dedupe_urls(urls: list[str]) -> list[str]:
    result: list[str] = []
    for raw in urls or []:
        cleaned = (raw or "").strip()
        if cleaned and cleaned not in result:
            result.append(cleaned)
    return result


def _get_v03_pipeline_fn():
    fn = getattr(orchestrator, "run_pipeline_v03", None) or getattr(
        orchestrator, "run_pipeline", None
    )
    if callable(fn) and fn is not getattr(orchestrator, "_not_connected", None):
        return fn
    return None


def _has_v03_pipeline() -> bool:
    return _get_v03_pipeline_fn() is not None


def _build_fallback_v03_report(
    payload: AnalyzeRequestV03, discovery_report: DiscoveryReport
) -> dict[str, Any]:
    dumped = discovery_report.model_dump(mode="json")

    merged_urls = _dedupe_urls([*payload.approved_urls, *payload.direct_urls])
    if not merged_urls:
        merged_urls = _dedupe_urls([c.main_url for c in discovery_report.candidates])

    candidates_out = []
    for idx, url in enumerate(merged_urls, start=1):
        matched = next(
            (c for c in discovery_report.candidates if c.main_url == url),
            None,
        )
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
    for idx, c in enumerate(candidates_out, start=1):
        exposures.append(
            {
                "id": c["candidate_id"],
                "type": "승인 연구실 후보",
                "value": c["main_url"],
                "source": c["main_url"],
                "evidence": (
                    f"연결된 검색 결과 ID: {', '.join(c['search_result_ids'])}"
                    if c["search_result_ids"]
                    else "사용자 승인 또는 직접 입력 URL"
                ),
            }
        )
    for r in discovery_report.results:
        exposures.append(
            {
                "id": r.search_result_id,
                "type": "검색 결과",
                "value": r.url,
                "source": r.url,
                "evidence": ", ".join(
                    f"{d.query_id} (#{d.provider_rank})" for d in r.discovered_by
                )
                or "v0.3 Discovery 검색 결과",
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

    outcome = discovery_report.outcome.value
    if outcome == Discoverability.NOT_FOUND.value and candidates_out:
        outcome = Discoverability.FOUND.value

    dumped["schema_version"] = "v0.3"
    dumped["outcome"] = outcome
    dumped["candidates"] = candidates_out
    dumped["personal_context"] = personal_context
    dumped["organization_context"] = organization_context
    dumped["exposures"] = exposures
    dumped["paths"] = paths
    dumped["limitations"] = [
        "이메일 주소는 검색어에 포함하지 않고 로컬 식별 근거로만 사용됩니다.",
        "현재 응답은 v0.3 Discovery 및 승인된 연구실 URL 범위 기준으로 구성되었습니다.",
    ]
    dumped["summary"] = {
        "search_result_count": len(discovery_report.results),
        "confirmed_source_count": len(candidates_out),
        "total_exposures": len(exposures),
        "total_risk_paths": len(paths),
    }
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
            subject_dict: dict[str, Any] = {
                "name": payload.name,
                "organization": payload.official_organization,
                "official_organization": payload.official_organization,
                "verified_abbreviation": payload.verified_abbreviation,
                "email": payload.email,
                "emails": payload.emails,
                "approved_urls": payload.approved_urls,
                "direct_urls": payload.direct_urls,
            }
            subject_fields = set(Subject.model_fields.keys())
            filtered_subject = {
                k: v
                for k, v in subject_dict.items()
                if k in subject_fields and v is not None
            }
            subject_obj = Subject.model_validate(filtered_subject)

            try:
                raw_result = pipeline_fn(
                    subject_obj,
                    approved_urls=payload.approved_urls,
                    direct_urls=payload.direct_urls,
                    emails=payload.emails,
                )
            except TypeError:
                raw_result = pipeline_fn(subject_obj)

            if hasattr(raw_result, "model_dump"):
                dumped = raw_result.model_dump(mode="json")
            elif isinstance(raw_result, dict):
                dumped = raw_result
            else:
                dumped = dict(raw_result)

            dumped.setdefault("schema_version", "v0.3")
            return dumped
        except RuntimeError as exc:
            if "No v0.2 module connected" not in str(exc):
                raise

    discovery_report = run_discovery(req)
    return _build_fallback_v03_report(payload, discovery_report)


def create_app(*, configure: bool = True) -> FastAPI:
    app = FastAPI(title="DFSA Local API", version="0.3.0")

    @app.middleware("http")
    async def disable_response_caching(request, call_next):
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
        raise RuntimeError(
            f"index.html을 찾을 수 없다: {frontend_dir / 'index.html'}"
        )

    app.mount(
        "/",
        StaticFiles(directory=str(frontend_dir), html=True),
        name="frontend",
    )

    return app
"""v0.3 Search (Discovery) module runner."""

from __future__ import annotations

import logging
from urllib.parse import urlunsplit

from pydantic import ValidationError

from dfsa.contracts.v03 import (
    Discoverability,
    DiscoveryReport,
    DiscoveryRequest,
    DiscoveryStatus,
    ErrorDetail,
    LaboratoryCandidate,
    QueryExecution,
    QueryReference,
    SearchResult,
)
from dfsa.contracts.v03.discovery import _site_parts
from dfsa.modules.search.normalizer import (
    URLNormalizationError,
    normalize_url,
)
from dfsa.modules.search.provider import (
    SAFE_PROVIDER_ERROR_CODES,
    SearchProviderError,
    SerpApiProvider,
)
from dfsa.modules.search.query_builder_v3 import build_discovery_queries

logger = logging.getLogger("uvicorn.error.dfsa.discovery.runner")

_FILE_EXTENSIONS = (".html", ".htm", ".php", ".jsp", ".asp", ".aspx", ".pdf")

# 확인된 연구실 전용 호스트 (소문자 기준)
CONFIRMED_LAB_HOSTS: set[str] = {
    "adsl.ssu.ac.kr",
}

# 연구실 후보로 인정하지 않을 외부 서비스/일반 호스트 접미사·정확 일치
_NON_LAB_HOSTS = {
    "github.com",
    "www.github.com",
    "gist.github.com",
    "gitlab.com",
    "www.gitlab.com",
    "bitbucket.org",
    "linkedin.com",
    "www.linkedin.com",
    "kr.linkedin.com",
    "scholar.google.com",
    "orcid.org",
    "researchgate.net",
    "www.researchgate.net",
    "medium.com",
    "velog.io",
    "tistory.com",
    "blog.naver.com",
    "cafe.naver.com",
    "youtube.com",
    "www.youtube.com",
}

# 여러 연구실이 모여 있는 컨테이너 경로 (하위 첫 세그먼트까지 개별 연구실 단위로 구분)
_LAB_CONTAINER_SEGMENTS = {
    "lab",
    "labs",
    "laboratory",
    "laboratories",
    "research-lab",
    "research-labs",
}

# 연구실 루트 도출 시 잘라낼 세부 하위 섹션 세그먼트
_SUBSECTION_SEGMENTS = {
    "people",
    "person",
    "member",
    "members",
    "faculty",
    "professor",
    "students",
    "student",
    "alumni",
    "research",
    "researches",
    "project",
    "projects",
    "publication",
    "publications",
    "papers",
    "paper",
    "course",
    "courses",
    "lecture",
    "lectures",
    "news",
    "notice",
    "notices",
    "event",
    "events",
    "board",
    "bbs",
    "gallery",
    "contact",
    "about",
    "join",
    "recruitment",
}

# Main URL을 자동으로 단정하지 않을 호스트 접두사
_AMBIGUOUS_HOST_PREFIXES = ("www.", "portal.", "mail.", "sso.", "lms.", "lib.", "library.")


def _normalize_text(value: str) -> str:
    return " ".join(value.split()).strip()


def _normalize_query_key(text: str) -> str:
    return _normalize_text(text).casefold()


def _build_planned_queries(request: DiscoveryRequest) -> list[tuple[str, str, str]]:
    """Build deduplicated discovery queries matching DiscoveryReport variant rules."""
    try:
        built_queries = build_discovery_queries(
            name=request.name,
            organization=request.official_organization,
            verified_abbreviation=request.verified_abbreviation,
        )
    except TypeError:
        built_queries = build_discovery_queries(
            name=request.name,
            organization=request.official_organization,
        )

    seen_texts: set[str] = set()
    planned: list[tuple[str, str, str]] = []

    for raw_q in built_queries:
        cleaned = _normalize_text(str(raw_q))
        key = _normalize_query_key(cleaned)
        if not cleaned or key in seen_texts:
            continue
        if len(planned) >= 2:
            break
        seen_texts.add(key)
        variant = "official_name" if not planned else "verified_abbreviation"
        query_id = f"q_{len(planned) + 1}"
        planned.append((query_id, cleaned, variant))

    return planned


def _extract_provider_rank(item: object, fallback_rank: int) -> int:
    for attr in ("provider_rank", "rank"):
        val = getattr(item, attr, None)
        if isinstance(val, int) and not isinstance(val, bool) and val >= 1:
            return val
    return max(1, fallback_rank)


def _is_blocked_non_lab_host(host: str) -> bool:
    lowered = host.lower()
    if lowered == "serpapi.com" or lowered.endswith(".serpapi.com"):
        return True
    if lowered in _NON_LAB_HOSTS:
        return True
    return any(lowered.endswith(f".{blocked}") for blocked in _NON_LAB_HOSTS)


def _is_dedicated_lab_host(host: str) -> bool:
    lowered = host.lower()
    if _is_blocked_non_lab_host(lowered):
        return False
    if lowered in CONFIRMED_LAB_HOSTS:
        return True
    if lowered.startswith(_AMBIGUOUS_HOST_PREFIXES):
        return False
    labels = lowered.split(".")
    if not labels or not labels[0]:
        return False
    first_label = labels[0]
    lab_tokens = ("lab", "labs", "ai", "ml", "nlp", "cv", "sec", "sys", "net", "db", "hci", "soft")
    return any(tok in first_label for tok in lab_tokens)


def _has_lab_path_evidence(segment: str) -> bool:
    lowered = segment.lower()
    if lowered in _LAB_CONTAINER_SEGMENTS:
        return True
    tokens = ("lab", "labs", "ai", "ml", "nlp", "cv", "sec", "sys", "net", "db", "hci", "soft", "adsl")
    return any(tok in lowered for tok in tokens)


def _derive_candidate_scope_url(normalized_url: str) -> str | None:
    """Derive a clean HTTPS lab main_url conservatively.

    - Confirmed/dedicated lab hosts (such as adsl.ssu.ac.kr) map to host root '/'.
    - Lab container paths (such as /labs/alpha/ vs /labs/beta/) preserve distinct lab roots.
    - Non-lab hosts (e.g., GitHub, LinkedIn) or ambiguous paths return None so
      SearchResult is still preserved for direct URL approval flows.
    """
    try:
        host, path, _ = _site_parts(normalized_url, scope=False, allow_http=True)
    except ValueError:
        return None

    lower_host = host.lower()
    if _is_blocked_non_lab_host(lower_host):
        return None

    is_ambiguous_host = lower_host.startswith(_AMBIGUOUS_HOST_PREFIXES)
    raw_segments = [seg for seg in path.split("/") if seg]

    if not raw_segments:
        if lower_host in CONFIRMED_LAB_HOSTS or _is_dedicated_lab_host(lower_host):
            scope_path = "/"
        else:
            return None
    else:
        last_lower = raw_segments[-1].lower()
        dir_segments = (
            raw_segments[:-1] if last_lower.endswith(_FILE_EXTENSIONS) else raw_segments
        )

        if _is_dedicated_lab_host(lower_host):
            scope_path = "/"
        else:
            if is_ambiguous_host or not dir_segments:
                return None

            first_lower = dir_segments[0].lower()
            if first_lower in _SUBSECTION_SEGMENTS:
                return None

            if first_lower in _LAB_CONTAINER_SEGMENTS:
                if len(dir_segments) < 2:
                    return None
                second_lower = dir_segments[1].lower()
                if second_lower in _SUBSECTION_SEGMENTS:
                    return None
                scope_path = f"/{dir_segments[0]}/{dir_segments[1]}/"
            elif _has_lab_path_evidence(dir_segments[0]):
                scope_path = f"/{dir_segments[0]}/"
            else:
                return None

    candidate_url = urlunsplit(("https", lower_host, scope_path, "", ""))
    try:
        scope_host, scope_p, _ = _site_parts(candidate_url, scope=True)
        target_host, target_path, _ = _site_parts(normalized_url, allow_http=True)
    except ValueError:
        return None

    if scope_host != target_host.lower():
        return None

    if target_path == scope_p or target_path.startswith(scope_p.rstrip("/") + "/"):
        return candidate_url
    return None


def _determine_status_and_outcome(
    *,
    successful_query_count: int,
    total_query_count: int,
    has_errors: bool,
    has_candidates: bool,
) -> tuple[DiscoveryStatus, Discoverability]:
    if successful_query_count <= 0:
        return DiscoveryStatus.FAILED, Discoverability.INDETERMINATE

    if has_errors or successful_query_count < total_query_count:
        status = DiscoveryStatus.PARTIAL_SUCCESS
    else:
        status = DiscoveryStatus.SUCCESS

    if has_candidates:
        outcome = Discoverability.FOUND
    elif status == DiscoveryStatus.SUCCESS:
        outcome = Discoverability.NOT_FOUND
    else:
        outcome = Discoverability.INDETERMINATE

    return status, outcome


def _failed_report(
    request: DiscoveryRequest,
    planned_queries: list[tuple[str, str, str]],
    error: ErrorDetail,
) -> DiscoveryReport:
    failed_queries = [
        QueryExecution(
            query_id=q_id,
            text=text,
            variant=var,
            provider="serpapi",
            status="failed",
        )
        for q_id, text, var in planned_queries
    ]
    return DiscoveryReport(
        schema_version="v0.3",
        request_id=request.request_id,
        status=DiscoveryStatus.FAILED,
        outcome=Discoverability.INDETERMINATE,
        queries=failed_queries,
        results=[],
        candidates=[],
        errors=[error],
    )


def run_discovery(request: DiscoveryRequest) -> DiscoveryReport:
    """Entry point for v0.3 Module A (Discovery)."""
    planned_queries = _build_planned_queries(request)
    logger.info("discovery queries_planned query_count=%d", len(planned_queries))

    if not planned_queries:
        logger.warning("discovery query_plan_failed code=SEARCH_EMPTY_QUERY")
        return DiscoveryReport(
            schema_version="v0.3",
            request_id=request.request_id,
            status=DiscoveryStatus.FAILED,
            outcome=Discoverability.INDETERMINATE,
            queries=[],
            results=[],
            candidates=[],
            errors=[
                ErrorDetail(
                    stage="discovery",
                    code="SEARCH_EMPTY_QUERY",
                    message="No valid search queries generated from subject input.",
                    retryable=False,
                )
            ],
        )

    try:
        provider = SerpApiProvider(follow_redirects=False)
    except SearchProviderError as exc:
        code = exc.code if exc.code in SAFE_PROVIDER_ERROR_CODES else "SERPAPI_PROVIDER_UNAVAILABLE"
        logger.warning("discovery provider_init_failed code=%s", code)
        return _failed_report(
            request,
            planned_queries,
            ErrorDetail(
                stage="discovery",
                code=code,
                message="Search provider is currently unavailable.",
                retryable=exc.retryable,
            ),
        )
    except Exception:
        logger.warning("discovery provider_init_failed code=SERPAPI_INIT_UNEXPECTED")
        return _failed_report(
            request,
            planned_queries,
            ErrorDetail(
                stage="discovery",
                code="SERPAPI_INIT_UNEXPECTED",
                message="Search provider initialization failed unexpectedly.",
                retryable=True,
            ),
        )

    query_executions: list[QueryExecution] = []
    results_by_url: dict[str, SearchResult] = {}
    errors: list[ErrorDetail] = []
    error_keys: set[tuple[str, str, bool, str | None, str | None]] = set()
    successful_query_count = 0

    def _add_error(
        *,
        code: str,
        message: str,
        retryable: bool,
        query_id: str | None = None,
    ) -> None:
        key = (code, message, retryable, None, query_id)
        if key not in error_keys:
            error_keys.add(key)
            errors.append(
                ErrorDetail(
                    stage="discovery",
                    code=code,
                    message=message,
                    retryable=retryable,
                    query_id=query_id,
                )
            )

    for query_id, text, variant in planned_queries:
        try:
            raw_items = provider.search(text)
        except SearchProviderError as exc:
            code = exc.code if exc.code in SAFE_PROVIDER_ERROR_CODES else "SERPAPI_SEARCH_FAILED"
            logger.warning("discovery query_failed code=%s query_id=%s", code, query_id)
            query_executions.append(
                QueryExecution(
                    query_id=query_id,
                    text=text,
                    variant=variant,
                    provider="serpapi",
                    status="failed",
                )
            )
            _add_error(
                code=code,
                message="Search provider request failed.",
                retryable=exc.retryable,
                query_id=query_id,
            )
            continue
        except Exception:
            logger.warning("discovery query_failed code=SERPAPI_SEARCH_UNEXPECTED query_id=%s", query_id)
            query_executions.append(
                QueryExecution(
                    query_id=query_id,
                    text=text,
                    variant=variant,
                    provider="serpapi",
                    status="failed",
                )
            )
            _add_error(
                code="SERPAPI_SEARCH_UNEXPECTED",
                message="Unexpected search execution error.",
                retryable=True,
                query_id=query_id,
            )
            continue

        successful_query_count += 1
        logger.info("discovery query_succeeded query_id=%s provider_results=%d", query_id, len(raw_items or []))

        for res_idx, item in enumerate(raw_items or [], start=1):
            raw_url = getattr(item, "url", "")
            if not raw_url:
                continue

            try:
                norm_url = normalize_url(raw_url)
            except URLNormalizationError:
                _add_error(
                    code="SEARCH_RESULT_URL_INVALID",
                    message="Excluded a search result with an invalid URL.",
                    retryable=False,
                    query_id=query_id,
                )
                continue

            rank = _extract_provider_rank(item, res_idx)
            new_ref = QueryReference(query_id=query_id, provider_rank=rank)

            existing = results_by_url.get(norm_url)
            if existing is not None:
                if all(ref.query_id != query_id for ref in existing.discovered_by):
                    updated_refs = [*existing.discovered_by, new_ref]
                    try:
                        results_by_url[norm_url] = SearchResult(
                            search_result_id=existing.search_result_id,
                            url=existing.url,
                            discovered_by=updated_refs,
                        )
                    except (ValueError, ValidationError):
                        _add_error(
                            code="SEARCH_RESULT_CONTRACT_REJECTED",
                            message="Excluded a search result that violated contract rules.",
                            retryable=False,
                            query_id=query_id,
                        )
                continue

            res_id = f"{query_id}_r_{len(results_by_url) + 1}"
            try:
                result_obj = SearchResult(
                    search_result_id=res_id,
                    url=norm_url,
                    discovered_by=[new_ref],
                )
            except (ValueError, ValidationError):
                _add_error(
                    code="SEARCH_RESULT_CONTRACT_REJECTED",
                    message="Excluded a search result that violated contract rules.",
                    retryable=False,
                    query_id=query_id,
                )
                continue

            results_by_url[norm_url] = result_obj

        query_executions.append(
            QueryExecution(
                query_id=query_id,
                text=text,
                variant=variant,
                provider="serpapi",
                status="success",
            )
        )

    all_search_results = list(results_by_url.values())

    scope_to_result_ids: dict[str, list[str]] = {}
    results_without_scope = 0
    for res_obj in all_search_results:
        scope_url = _derive_candidate_scope_url(res_obj.url)
        if not scope_url:
            results_without_scope += 1
            continue
        bucket = scope_to_result_ids.setdefault(scope_url, [])
        if res_obj.search_result_id not in bucket:
            bucket.append(res_obj.search_result_id)

    candidates: list[LaboratoryCandidate] = []
    for scope_url, res_ids in scope_to_result_ids.items():
        cand_id = f"cand_{len(candidates) + 1:06d}"
        try:
            candidate_obj = LaboratoryCandidate(
                candidate_id=cand_id,
                main_url=scope_url,
                search_result_ids=res_ids,
            )
        except (ValueError, ValidationError):
            _add_error(
                code="CANDIDATE_SCOPE_INVALID",
                message="Excluded a candidate URL that did not satisfy scope rules.",
                retryable=False,
            )
            continue
        candidates.append(candidate_obj)

    status, outcome = _determine_status_and_outcome(
        successful_query_count=successful_query_count,
        total_query_count=len(planned_queries),
        has_errors=bool(errors),
        has_candidates=bool(candidates),
    )
    logger.info(
        "discovery summary status=%s successful_queries=%d failed_queries=%d unique_results=%d "
        "results_without_scope=%d candidate_scopes=%d rejected_scopes=%d candidates=%d errors=%d",
        status.value, successful_query_count, len(planned_queries) - successful_query_count,
        len(all_search_results), results_without_scope, len(scope_to_result_ids),
        len(scope_to_result_ids) - len(candidates), len(candidates), len(errors),
    )

    return DiscoveryReport(
        schema_version="v0.3",
        request_id=request.request_id,
        status=status,
        outcome=outcome,
        queries=query_executions,
        results=all_search_results,
        candidates=candidates,
        errors=errors,
    )

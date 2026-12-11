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
    SearchProviderError,
    SerpApiProvider,
)
from dfsa.modules.search.query_builder_v3 import build_discovery_queries

logger = logging.getLogger(__name__)

_FILE_EXTENSIONS = (".html", ".htm", ".php", ".jsp", ".asp", ".aspx", ".pdf")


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


def _derive_candidate_scope_url(normalized_url: str) -> str | None:
    """Derive a valid HTTPS scope main_url within the result's host and path."""
    try:
        host, path, _ = _site_parts(normalized_url, scope=False, allow_http=True)
    except ValueError:
        return None

    segments = [seg for seg in path.split("/") if seg]

    if not segments:
        scope_path = "/"
    else:
        last = segments[-1].lower()
        dir_segments = segments[:-1] if last.endswith(_FILE_EXTENSIONS) else segments
        if not dir_segments:
            scope_path = "/"
        else:
            prefix_len = min(len(dir_segments), 2)
            scope_path = "/" + "/".join(dir_segments[:prefix_len]) + "/"

    candidate_url = urlunsplit(("https", host, scope_path, "", ""))
    try:
        scope_host, scope_p, _ = _site_parts(candidate_url, scope=True)
        target_host, target_path, _ = _site_parts(normalized_url, allow_http=True)
    except ValueError:
        return None

    if scope_host != target_host or host == "serpapi.com":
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

    if not planned_queries:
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
        provider = SerpApiProvider()
    except SearchProviderError:
        logger.warning("SerpApiProvider initialization failed.")
        return _failed_report(
            request,
            planned_queries,
            ErrorDetail(
                stage="discovery",
                code="SERPAPI_PROVIDER_UNAVAILABLE",
                message="Search provider is currently unavailable.",
                retryable=True,
            ),
        )
    except Exception:
        logger.exception("Unexpected error initializing search provider.")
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
        except SearchProviderError:
            logger.warning("Search provider error on query_id=%s", query_id)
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
                code="SERPAPI_SEARCH_FAILED",
                message="Search provider request failed.",
                retryable=True,
                query_id=query_id,
            )
            continue
        except Exception:
            logger.exception("Unexpected error during search execution for query_id=%s", query_id)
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
    for res_obj in all_search_results:
        scope_url = _derive_candidate_scope_url(res_obj.url)
        if not scope_url:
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
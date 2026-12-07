"""v0.3 Search (Discovery) module runner."""

from __future__ import annotations

import logging
from urllib.parse import urlparse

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


def _extract_main_url(raw_url: str) -> str:
    """Extract candidate main root URL (https://domain.com/) to comply with discovery.py scope rules."""
    try:
        raw_url = normalize_url(raw_url)
    except URLNormalizationError:
        pass

    parsed = urlparse(raw_url)
    scheme = "https" if parsed.scheme in ("http", "https") else "https"
    netloc = parsed.netloc

    return f"{scheme}://{netloc}/"


def run_discovery(request: DiscoveryRequest) -> DiscoveryReport:
    """Entry point for v0.3 Module A (Discovery)."""
    # 1. 쿼리 생성
    query_texts = build_discovery_queries(
        name=request.name,
        organization=request.official_organization,
    )

    if not query_texts:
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

    planned_queries = [
        (f"q_{idx}", text, "official_name" if idx == 1 else "verified_abbreviation")
        for idx, text in enumerate(query_texts, start=1)
    ]

    # 2. Provider 초기화 예외 처리
    try:
        provider = SerpApiProvider()
    except SearchProviderError as exc:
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
            errors=[
                ErrorDetail(
                    stage="discovery",
                    code=getattr(exc, "code", "SERPAPI_INIT_ERROR"),
                    message=getattr(exc, "message", str(exc)),
                    retryable=getattr(exc, "retryable", True),
                )
            ],
        )

    query_executions: list[QueryExecution] = []
    all_search_results: list[SearchResult] = []
    main_url_to_results: dict[str, list[str]] = {}
    errors: list[ErrorDetail] = []
    successful_query_count = 0

    # 3. 쿼리별 검색 실행 및 수집
    for query_id, text, variant in planned_queries:
        try:
            results = provider.search(text)
        except SearchProviderError as exc:
            logger.error("SerpApi search failed for query '%s': %s", text, exc)
            query_executions.append(
                QueryExecution(
                    query_id=query_id,
                    text=text,
                    variant=variant,
                    provider="serpapi",
                    status="failed",
                )
            )
            errors.append(
                ErrorDetail(
                    stage="discovery",
                    code=getattr(exc, "code", f"SERPAPI_EXECUTION_ERROR_{query_id}"),
                    message=getattr(exc, "message", f"Search provider request failed for {query_id}."),
                    retryable=getattr(exc, "retryable", True),
                    query_id=query_id,  # query_id를 넘겨 레코드 중복 방지
                )
            )
            continue
        except Exception as exc:
            logger.error("Unexpected search error for query '%s': %s", text, exc)
            query_executions.append(
                QueryExecution(
                    query_id=query_id,
                    text=text,
                    variant=variant,
                    provider="serpapi",
                    status="failed",
                )
            )
            errors.append(
                ErrorDetail(
                    stage="discovery",
                    code=f"SERPAPI_UNEXPECTED_ERROR_{query_id}",
                    message=str(exc),
                    retryable=True,
                    query_id=query_id,  # query_id를 넘겨 레코드 중복 방지
                )
            )
            continue

        successful_query_count += 1

        for res_idx, item in enumerate(results, start=1):
            raw_url = getattr(item, "url", "")
            if not raw_url:
                continue

            try:
                norm_url = normalize_url(raw_url)
            except URLNormalizationError:
                err_code = f"SEARCH_RESULT_URL_INVALID_{query_id}_{res_idx}"
                errors.append(
                    ErrorDetail(
                        stage="discovery",
                        code=err_code,
                        message="Excluded one search result because URL normalization failed.",
                        retryable=False,
                        query_id=query_id,
                    )
                )
                continue

            res_id = f"{query_id}_r_{res_idx}"
            rank = getattr(item, "rank", res_idx)

            query_ref = QueryReference(
                query_id=query_id,
                provider_rank=rank,
            )

            search_res_obj = SearchResult(
                search_result_id=res_id,
                url=norm_url,
                discovered_by=[query_ref],
            )
            all_search_results.append(search_res_obj)

            main_url = _extract_main_url(norm_url)
            if main_url not in main_url_to_results:
                main_url_to_results[main_url] = []
            if res_id not in main_url_to_results[main_url]:
                main_url_to_results[main_url].append(res_id)

        query_executions.append(
            QueryExecution(
                query_id=query_id,
                text=text,
                variant=variant,
                provider="serpapi",
                status="success",
            )
        )

    # 4. LaboratoryCandidate 생성
    candidates: list[LaboratoryCandidate] = []
    for cand_idx, (main_url, res_ids) in enumerate(main_url_to_results.items(), start=1):
        candidates.append(
            LaboratoryCandidate(
                candidate_id=f"cand_{cand_idx:06d}",
                main_url=main_url,
                search_result_ids=res_ids,
            )
        )

    # 5. 상태 판정 및 최종 응답 반환
    if successful_query_count > 0:
        status = DiscoveryStatus.PARTIAL_SUCCESS if errors else DiscoveryStatus.SUCCESS
        outcome = Discoverability.FOUND if candidates else Discoverability.NOT_FOUND
    else:
        status = DiscoveryStatus.FAILED
        outcome = Discoverability.INDETERMINATE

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
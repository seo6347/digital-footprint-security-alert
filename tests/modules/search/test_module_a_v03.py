import logging
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from dfsa.contracts.v03 import (
    Discoverability,
    DiscoveryRequest,
    DiscoveryStatus,
)
from dfsa.modules.search.provider import SearchProviderError
from dfsa.modules.search.query_builder_v3 import build_discovery_queries
from dfsa.modules.search.runner_v3 import run_discovery


def test_build_discovery_queries_uses_verified_abbreviation_and_deduplicates():
    assert build_discovery_queries("홍길동", "한국대학교", "한국대") == [
        "홍길동 한국대학교",
        "홍길동 한국대",
    ]
    assert build_discovery_queries("홍길동", "한국대학교", "한국대학교") == [
        "홍길동 한국대학교",
    ]
    assert build_discovery_queries("  ", "한국대학교") == []


@patch("dfsa.modules.search.runner_v3.SerpApiProvider")
def test_discovery_adsl_host_and_distinct_lab_paths(mock_provider_cls, caplog):
    caplog.set_level(logging.INFO, logger="uvicorn.error.dfsa.discovery")
    provider = MagicMock()
    mock_provider_cls.return_value = provider
    provider.search.side_effect = [
        [
            SimpleNamespace(url="https://adsl.ssu.ac.kr/people/members.html", provider_rank=1),
            SimpleNamespace(url="https://adsl.ssu.ac.kr/research/topics.html", provider_rank=2),
            SimpleNamespace(url="https://univ.example.org/labs/alpha/people/", provider_rank=3),
            SimpleNamespace(url="https://univ.example.org/labs/beta/research/", provider_rank=4),
            SimpleNamespace(url="https://github.com/sample-user/repo", provider_rank=5),
            SimpleNamespace(url="https://www.linkedin.com/in/sample-profile", provider_rank=6),
            SimpleNamespace(url="https://example.org/articles/post-1.html", provider_rank=7),
        ],
        [
            SimpleNamespace(url="https://adsl.ssu.ac.kr/people/members.html", provider_rank=8),
        ],
    ]

    req = DiscoveryRequest(
        schema_version="v0.3",
        request_id="req_adsl_and_labs_001",
        name="김도현",
        official_organization="숭실대학교",
        verified_abbreviation="숭실대",
    )
    report = run_discovery(req)

    assert report.status == DiscoveryStatus.SUCCESS
    assert report.outcome == Discoverability.FOUND
    assert len(report.queries) == 2
    assert len(report.results) == 7
    assert [r.provider_rank for r in report.results[0].discovered_by] == [1, 8]
    assert {r.query_id for r in report.results[0].discovered_by} == {"q_1", "q_2"}

    # GitHub, LinkedIn, 근거 없는 일반 경로는 results에는 남지만 candidates에는 생성되지 않음
    result_urls = [res.url for res in report.results]
    assert "https://github.com/sample-user/repo" in result_urls
    assert "https://www.linkedin.com/in/sample-profile" in result_urls
    assert "https://example.org/articles/post-1.html" in result_urls

    main_urls = [cand.main_url for cand in report.candidates]
    assert "https://adsl.ssu.ac.kr/" in main_urls
    assert "https://univ.example.org/labs/alpha/" in main_urls
    assert "https://univ.example.org/labs/beta/" in main_urls
    assert "https://univ.example.org/labs/" not in main_urls
    assert len(report.candidates) == 3
    assert "unique_results=7 results_without_scope=3 candidate_scopes=3 rejected_scopes=0 candidates=3" in caplog.text

    adsl_cand = next(c for c in report.candidates if c.main_url == "https://adsl.ssu.ac.kr/")
    assert adsl_cand.search_result_ids == ["q_1_r_1", "q_1_r_2"]


@patch("dfsa.modules.search.runner_v3.SerpApiProvider")
def test_discovery_ambiguous_url_preserves_result_without_forcing_candidate(mock_provider_cls):
    provider = MagicMock()
    mock_provider_cls.return_value = provider
    provider.search.return_value = [
        SimpleNamespace(url="https://www.example.org/", provider_rank=1),
        SimpleNamespace(url="https://github.com/sample-org", provider_rank=2),
    ]

    req = DiscoveryRequest(
        schema_version="v0.3",
        request_id="req_ambiguous_001",
        name="홍길동",
        official_organization="한국대학교",
    )
    report = run_discovery(req)

    assert report.status == DiscoveryStatus.SUCCESS
    assert report.outcome == Discoverability.NOT_FOUND
    assert len(report.results) == 2
    assert report.candidates == []


@patch("dfsa.modules.search.runner_v3.SerpApiProvider")
def test_discovery_not_found(mock_provider_cls):
    provider = MagicMock()
    mock_provider_cls.return_value = provider
    provider.search.return_value = []

    req = DiscoveryRequest(
        schema_version="v0.3",
        request_id="req_not_found_001",
        name="김영희",
        official_organization="대한대학교",
    )
    report = run_discovery(req)

    assert report.status == DiscoveryStatus.SUCCESS
    assert report.outcome == Discoverability.NOT_FOUND
    assert report.results == []
    assert report.candidates == []
    assert report.errors == []


@patch("dfsa.modules.search.runner_v3.SerpApiProvider")
def test_discovery_partial_failure_without_candidates_is_indeterminate(mock_provider_cls, caplog):
    caplog.set_level(logging.WARNING, logger="uvicorn.error.dfsa.discovery")
    provider = MagicMock()
    mock_provider_cls.return_value = provider
    secret = "SECRET_API_KEY_12345"
    provider.search.side_effect = [
        [],
        SearchProviderError(secret, secret, retryable=True),
    ]

    req = DiscoveryRequest(
        schema_version="v0.3",
        request_id="req_partial_001",
        name="이철수",
        official_organization="서울공과대학교",
        verified_abbreviation="서울공대",
    )
    report = run_discovery(req)

    assert report.status == DiscoveryStatus.PARTIAL_SUCCESS
    assert report.outcome == Discoverability.INDETERMINATE
    assert report.candidates == []
    assert len(report.errors) == 1
    assert report.errors[0].code == "SERPAPI_SEARCH_FAILED"
    assert "code=SERPAPI_SEARCH_FAILED" in caplog.text
    assert secret not in report.errors[0].message
    assert secret not in caplog.text


@patch("dfsa.modules.search.runner_v3.SerpApiProvider")
def test_discovery_total_failure_is_indeterminate(mock_provider_cls, caplog):
    caplog.set_level(logging.WARNING, logger="uvicorn.error.dfsa.discovery")
    provider = MagicMock()
    mock_provider_cls.return_value = provider
    secret = "INTERNAL_TRACEBACK_TOKEN_XYZ"
    provider.search.side_effect = RuntimeError(secret)

    req = DiscoveryRequest(
        schema_version="v0.3",
        request_id="req_failed_001",
        name="박민수",
        official_organization="연세공과대학교",
        verified_abbreviation="연세공대",
    )
    report = run_discovery(req)

    assert report.status == DiscoveryStatus.FAILED
    assert report.outcome == Discoverability.INDETERMINATE
    assert report.candidates == []
    assert len(report.errors) == 2
    assert "code=SERPAPI_SEARCH_UNEXPECTED" in caplog.text
    for err in report.errors:
        assert secret not in err.message
    assert secret not in caplog.text


@patch("dfsa.modules.search.runner_v3.SerpApiProvider")
def test_verified_abbreviation_deduplicates_identical_query(mock_provider_cls):
    provider = MagicMock()
    mock_provider_cls.return_value = provider
    provider.search.return_value = []

    req = DiscoveryRequest(
        schema_version="v0.3",
        request_id="req_dedup_001",
        name="최지우",
        official_organization="한빛대학교",
        verified_abbreviation="한빛대학교",
    )
    report = run_discovery(req)

    assert len(report.queries) == 1
    assert report.queries[0].variant == "official_name"

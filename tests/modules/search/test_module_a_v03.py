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
def test_discovery_found_merges_url_and_preserves_provider_rank(mock_provider_cls):
    provider = MagicMock()
    mock_provider_cls.return_value = provider
    provider.search.side_effect = [
        [
            SimpleNamespace(url="https://lab-alpha.example.org/people/index.html", provider_rank=2),
            SimpleNamespace(url="https://lab-alpha.example.org/research/projects.html", provider_rank=3),
            SimpleNamespace(url="http://serpapi.com/search?q=leak", provider_rank=1),
        ],
        [
            SimpleNamespace(url="https://lab-alpha.example.org/people/index.html", provider_rank=4),
        ],
    ]

    req = DiscoveryRequest(
        schema_version="v0.3",
        request_id="req_found_001",
        name="홍길동",
        official_organization="한국대학교",
        verified_abbreviation="한국대",
    )
    report = run_discovery(req)

    assert report.status == DiscoveryStatus.SUCCESS
    assert report.outcome == Discoverability.FOUND
    assert len(report.queries) == 2
    assert len(report.results) == 3
    assert [r.provider_rank for r in report.results[0].discovered_by] == [2, 4]
    assert {r.query_id for r in report.results[0].discovered_by} == {"q_1", "q_2"}
    # /people/ 과 /research/가 따로 쪼개지지 않고 연구실 루트 후보 하나로 통합되어야 함
    assert len(report.candidates) == 1
    assert report.candidates[0].main_url == "https://lab-alpha.example.org/"
    assert report.candidates[0].search_result_ids == ["q_1_r_1", "q_1_r_2"]


@patch("dfsa.modules.search.runner_v3.SerpApiProvider")
def test_discovery_ambiguous_url_preserves_result_without_forcing_candidate(mock_provider_cls):
    provider = MagicMock()
    mock_provider_cls.return_value = provider
    provider.search.return_value = [
        SimpleNamespace(url="https://www.example.org/", provider_rank=1),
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
    assert len(report.results) == 1
    assert report.results[0].url == "https://www.example.org/"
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
    caplog.set_level(logging.WARNING, logger="dfsa.modules.search.runner_v3")
    provider = MagicMock()
    mock_provider_cls.return_value = provider
    secret = "SECRET_API_KEY_12345"
    provider.search.side_effect = [
        [],
        SearchProviderError("SERPAPI_ERROR", secret, retryable=True),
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
    assert secret not in report.errors[0].message
    assert secret not in caplog.text


@patch("dfsa.modules.search.runner_v3.SerpApiProvider")
def test_discovery_total_failure_is_indeterminate(mock_provider_cls, caplog):
    caplog.set_level(logging.WARNING, logger="dfsa.modules.search.runner_v3")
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
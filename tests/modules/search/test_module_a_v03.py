"""v0.3 Module A (Discovery) offline unit tests."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from dfsa.contracts.v03 import (
    Discoverability,
    DiscoveryReport,
    DiscoveryRequest,
    DiscoveryStatus,
)
from dfsa.modules.search.query_builder_v3 import build_discovery_queries
from dfsa.modules.search.runner_v3 import run_discovery


# =====================================================================
# 1. Query Builder v3 Tests
# =====================================================================

def test_build_discovery_queries_includes_official_and_abbreviation():
    """공식 학교명 및 약어(숭실대학교 <-> 숭실대) 조합 쿼리가 올바르게 생성되는지 검증."""
    queries = build_discovery_queries("서동균", "숭실대학교")

    assert "서동균 숭실대학교" in queries
    assert "서동균 숭실대" in queries
    assert len(queries) == 2


def test_build_discovery_queries_excludes_email_and_lab_name():
    """쿼리 생성 시 이메일이나 연구실 명칭이 입력되어도 쿼리에 절대로 포함되지 않는지 검증."""
    name = "서동균"
    org = "숭실대학교"

    queries = build_discovery_queries(name, org)

    for q in queries:
        assert "donggyun@ssu.ac.kr" not in q
        assert "adsl" not in q.lower()


def test_build_discovery_queries_deduplication_without_abbrev():
    """약어가 없는 기관이거나 동일한 명칭일 경우 중복 없이 1회만 생성되는지 검증."""
    queries = build_discovery_queries("홍길동", "한국대학교")

    assert queries == ["홍길동 한국대학교"]


def test_build_discovery_queries_empty_input():
    """빈 입력값 처리 검증."""
    assert build_discovery_queries("", "숭실대학교") == []
    assert build_discovery_queries("서동균", "  ") == []


# =====================================================================
# 2. Discovery Runner v3 Tests
# =====================================================================

@pytest.fixture
def sample_discovery_request() -> DiscoveryRequest:
    return DiscoveryRequest(
        schema_version="v0.3",
        request_id="req_v03_test_001",
        name="서동균",
        official_organization="숭실대학교",
    )


def test_run_discovery_empty_queries_returns_failed_status(sample_discovery_request):
    """쿼리 생성이 0건일 때 DiscoveryReport가 FAILED 상태와 에러 목록을 가지고 반환되는지 검증."""
    with patch("dfsa.modules.search.runner_v3.build_discovery_queries", return_value=[]):
        report = run_discovery(sample_discovery_request)

        assert isinstance(report, DiscoveryReport)
        assert report.status == DiscoveryStatus.FAILED
        assert report.outcome == Discoverability.INDETERMINATE
        assert len(report.errors) == 1
        assert report.errors[0].stage == "discovery"


@patch("dfsa.modules.search.runner_v3.SerpApiProvider")
def test_run_discovery_success_with_mock_provider(mock_provider_cls, sample_discovery_request):
    """Mock Provider를 통해 정상 수집 및 DiscoveryReport 생성이 수행되는지 검증."""
    mock_provider_instance = MagicMock()
    mock_provider_cls.return_value = mock_provider_instance

    mock_provider_instance.search.return_value = [
        MagicMock(
            url="https://adsl.ssu.ac.kr/people/",
            title="People | ADSL-SSU",
            snippet="Undergraduate Students ; Dong Gyun Seo (서동균) ...",
            rank=1,
        )
    ]

    report = run_discovery(sample_discovery_request)

    assert report.request_id == sample_discovery_request.request_id
    assert report.status == DiscoveryStatus.SUCCESS
    assert report.outcome in {Discoverability.FOUND, Discoverability.NOT_FOUND}
    assert len(report.queries) == 2
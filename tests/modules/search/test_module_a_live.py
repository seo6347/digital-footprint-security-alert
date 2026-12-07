"""Module A (Discovery) Live Integration Test.

Runs real search requests against SerpApi when SERPAPI_API_KEY is present in the environment.
"""

import os
import pytest

from dfsa.contracts.v03 import (
    Discoverability,
    DiscoveryReport,
    DiscoveryRequest,
    DiscoveryStatus,
)
from dfsa.modules.search.runner_v3 import run_discovery

SERPAPI_KEY_PRESENT = bool(os.getenv("SERPAPI_API_KEY"))


@pytest.mark.skipif(
    not SERPAPI_KEY_PRESENT,
    reason="SERPAPI_API_KEY is not set in environment. Skipping live integration test.",
)
def test_run_discovery_live_serpapi():
    """실제 SerpApi를 호출하여 서동균/숭실대학교 키워드로 Live DiscoveryReport를 검증한다."""
    request = DiscoveryRequest(
        schema_version="v0.3",
        request_id="req_live_test_001",
        name="서동균",
        official_organization="숭실대학교",
        verified_abbreviation="숭실대",
    )

    report: DiscoveryReport = run_discovery(request)

    assert report.schema_version == "v0.3"
    assert report.request_id == "req_live_test_001"
    assert report.status in (DiscoveryStatus.SUCCESS, DiscoveryStatus.PARTIAL_SUCCESS)
    assert report.outcome in (Discoverability.FOUND, Discoverability.NOT_FOUND)
    assert len(report.queries) == 2


@pytest.mark.skipif(
    not SERPAPI_KEY_PRESENT,
    reason="SERPAPI_API_KEY is not set in environment. Skipping live integration test.",
)
def test_run_discovery_live_no_results():
    """실제 SerpApi 호출 시 무작위 입력에 대해 에러 없이 DiscoveryReport를 정상 생성하는지 검증."""
    request = DiscoveryRequest(
        schema_version="v0.3",
        request_id="req_live_test_empty",
        name="qwertyuiop123456",
        official_organization="zxcvbnm987654",
    )

    report: DiscoveryReport = run_discovery(request)

    assert report.schema_version == "v0.3"
    assert report.status == DiscoveryStatus.SUCCESS
    assert report.outcome in (Discoverability.FOUND, Discoverability.NOT_FOUND)


def test_run_discovery_invalid_api_key(monkeypatch):
    """잘못된 API Key가 설정되었을 때 FAILED 상태와 ErrorDetail을 안전하게 반환하는지 검증."""
    monkeypatch.setenv("SERPAPI_API_KEY", "invalid_key_12345")

    request = DiscoveryRequest(
        schema_version="v0.3",
        request_id="req_live_test_invalid_key",
        name="서동균",
        official_organization="숭실대학교",
    )

    report: DiscoveryReport = run_discovery(request)

    assert report.status == DiscoveryStatus.FAILED
    assert report.outcome == Discoverability.INDETERMINATE
    assert len(report.errors) == len(report.queries)
    for err in report.errors:
        assert err.stage == "discovery"
        assert err.query_id is not None
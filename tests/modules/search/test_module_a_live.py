"""Opt-in Module A (Discovery) Live Integration Test.

Runs real SerpApi calls ONLY when RUN_LIVE_SERPAPI=1, SERPAPI_API_KEY,
LIVE_TEST_NAME, and LIVE_TEST_ORG are provided in the environment.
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

LIVE_ENABLED = (
    os.getenv("RUN_LIVE_SERPAPI") == "1"
    and bool(os.getenv("SERPAPI_API_KEY"))
    and bool(os.getenv("LIVE_TEST_NAME"))
    and bool(os.getenv("LIVE_TEST_ORG"))
)

pytestmark = pytest.mark.skipif(
    not LIVE_ENABLED,
    reason=(
        "Live SerpApi test disabled. Set RUN_LIVE_SERPAPI=1, SERPAPI_API_KEY, "
        "LIVE_TEST_NAME, and LIVE_TEST_ORG in the shell to run."
    ),
)


def test_run_discovery_live_opt_in():
    request = DiscoveryRequest(
        schema_version="v0.3",
        request_id="req_live_opt_in_001",
        name=os.environ["LIVE_TEST_NAME"],
        official_organization=os.environ["LIVE_TEST_ORG"],
        verified_abbreviation=os.getenv("LIVE_TEST_ABBR") or None,
    )

    report: DiscoveryReport = run_discovery(request)

    assert report.schema_version == "v0.3"
    assert report.request_id == "req_live_opt_in_001"
    assert report.status in (
        DiscoveryStatus.SUCCESS,
        DiscoveryStatus.PARTIAL_SUCCESS,
        DiscoveryStatus.FAILED,
    )
    assert report.outcome in (
        Discoverability.FOUND,
        Discoverability.NOT_FOUND,
        Discoverability.INDETERMINATE,
    )
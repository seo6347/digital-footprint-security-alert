"""Tests for context-aware defensive rules."""

from datetime import date
from pathlib import Path
from dataclasses import replace

import pytest

from dfsa.contracts.common import ExposureType
from dfsa.contracts.v03.analysis import AnalysisRequest
from dfsa.contracts.v03.profiling import RelationKind

from dfsa.modules.risk.context_v03 import (
    AnalyzedClaim,
    AnalyzedRelation,
    AnalyzedContext,
    analyze_context,
)

from dfsa.modules.risk.temporal_v03 import TemporalStatus

from dfsa.modules.risk.context_rules_v03 import (
    match_context_rules,
)


FIXTURES = (
    Path(__file__).resolve().parents[2]
    / "fixtures"
    / "v03"
)

REFERENCE = date(2026, 12, 12)


@pytest.fixture
def analyzed_context():
    request = AnalysisRequest.model_validate_json(
        (FIXTURES / "st4_analysis_request.json")
        .read_text(encoding="utf-8")
    )

    return analyze_context(
        request.context,
        REFERENCE,
    )


def make_claim(
    claim_id,
    exposure_type,
    status=TemporalStatus.UNKNOWN,
    subtype=None,
    has_temporal=False,
):
    return AnalyzedClaim(
        claim_id=claim_id,
        exposure_type=exposure_type,
        subtype=subtype,
        temporal_status=status,
        evidence_ids=("ev_synthetic",),
        has_temporal=has_temporal,
    )


def make_context(claims=(), relations=(), verified=True):
    return AnalyzedContext(
        membership_verified=verified,
        claims=tuple(claims),
        relations=tuple(relations),
    )


def get_matches(context):
    return {
        item.rule_id: item
        for item in match_context_rules(context)
    }


def test_fixture_matches(analyzed_context):
    matches = get_matches(analyzed_context)

    assert set(matches) == {
        "CR01",
        "CR02",
        "CR04",
    }


def test_empty_context():
    assert match_context_rules(make_context()) == []


def test_unverified_context(analyzed_context):
    context = replace(
        analyzed_context,
        membership_verified=False,
    )

    assert match_context_rules(context) == []


def test_identity_contact():
    context = make_context(claims=[
        make_claim("c1", ExposureType.IDENTITY),
        make_claim("c2", ExposureType.CONTACT),
    ])

    matches = get_matches(context)

    assert "CR01" in matches
    assert matches["CR01"].claim_ids == ("c1", "c2")


def test_identity_only():
    context = make_context(claims=[
        make_claim("c1", ExposureType.IDENTITY),
    ])

    assert "CR01" not in get_matches(context)


def test_contact_affiliation():
    context = make_context(claims=[
        make_claim("c1", ExposureType.CONTACT),
        make_claim("c2", ExposureType.AFFILIATION),
    ])

    matches = get_matches(context)

    assert "CR02" in matches
    assert matches["CR02"].claim_ids == ("c1", "c2")


def test_contact_only():
    context = make_context(claims=[
        make_claim("c1", ExposureType.CONTACT),
    ])

    assert "CR02" not in get_matches(context)


def test_advisor_claim():
    context = make_context(claims=[
        make_claim(
            "c1",
            ExposureType.RELATIONSHIP,
            subtype="advisor",
        ),
    ])

    assert "CR03" in get_matches(context)


def test_advisor_relation():
    relation = AnalyzedRelation(
        relation_id="r1",
        kind=RelationKind.ADVISED_BY,
        temporal_status=TemporalStatus.UNKNOWN,
        evidence_ids=("ev_synthetic",),
        has_temporal=False,
    )

    context = make_context(relations=[relation])

    matches = get_matches(context)

    assert matches["CR03"].relation_ids == ("r1",)


@pytest.mark.parametrize(
    "status,rule_id",
    [
        (TemporalStatus.HISTORICAL, "CR04"),
        (TemporalStatus.FUTURE, "CR05"),
        (TemporalStatus.UNKNOWN, "CR06"),
    ],
)
def test_temporal_rules(status, rule_id):
    context = make_context(claims=[
        make_claim(
            "c1",
            ExposureType.ACTIVITY,
            status=status,
            has_temporal=True,
        ),
    ])

    matches = get_matches(context)

    assert set(matches) == {rule_id}
    assert matches[rule_id].claim_ids == ("c1",)


def test_missing_temporal_not_uncertain():
    context = make_context(claims=[
        make_claim(
            "c1",
            ExposureType.ACTIVITY,
            has_temporal=False,
        ),
    ])

    assert "CR06" not in get_matches(context)


def test_current_not_historical():
    context = make_context(claims=[
        make_claim(
            "c1",
            ExposureType.ACTIVITY,
            status=TemporalStatus.CURRENT,
            has_temporal=True,
        ),
    ])

    matches = get_matches(context)

    assert "CR04" not in matches
    assert "CR05" not in matches


def test_account():
    context = make_context(claims=[
        make_claim("c1", ExposureType.ACCOUNT),
    ])

    assert "CR07" in get_matches(context)


def test_no_empty_matches(analyzed_context):
    for item in match_context_rules(analyzed_context):
        assert item.claim_ids or item.relation_ids


def test_no_duplicate_references(analyzed_context):
    for item in match_context_rules(analyzed_context):
        assert len(item.claim_ids) == len(set(item.claim_ids))
        assert len(item.relation_ids) == len(set(item.relation_ids))


def test_preserve_references(analyzed_context):
    claim_ids = {
        item.claim_id
        for item in analyzed_context.claims
    }

    relation_ids = {
        item.relation_id
        for item in analyzed_context.relations
    }

    for match in match_context_rules(analyzed_context):
        assert set(match.claim_ids) <= claim_ids
        assert set(match.relation_ids) <= relation_ids


def test_deterministic_matches(analyzed_context):
    assert (
        match_context_rules(analyzed_context)
        == match_context_rules(analyzed_context)
    )

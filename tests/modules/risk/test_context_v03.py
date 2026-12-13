"""Tests for verified context analysis."""

from datetime import date
from pathlib import Path

import pytest

from dfsa.contracts.v03.analysis import AnalysisRequest
from dfsa.contracts.v03.result import DFSAResult

from dfsa.modules.risk.context_v03 import analyze_context

from dfsa.modules.risk.temporal_v03 import TemporalStatus


FIXTURES = (
    Path(__file__).resolve().parents[2]
    / "fixtures"
    / "v03"
)

REFERENCE = date(2026, 12, 12)


@pytest.fixture
def full_context():
    return AnalysisRequest.model_validate_json(
        (FIXTURES / "st4_analysis_request.json")
        .read_text(encoding="utf-8")
    ).context


@pytest.fixture
def relations_context():
    return AnalysisRequest.model_validate_json(
        (FIXTURES / "analysis_relations_only.json")
        .read_text(encoding="utf-8")
    ).context


@pytest.fixture
def organization_context():
    return DFSAResult.model_validate_json(
        (FIXTURES / "direct_organization_only.json")
        .read_text(encoding="utf-8")
    ).context


def test_verified_membership(full_context):
    result = analyze_context(full_context, REFERENCE)

    assert result.membership_verified is True


def test_personal_claim_count(full_context):
    result = analyze_context(full_context, REFERENCE)

    assert len(result.claims) == 9


def test_personal_relation_count(full_context):
    result = analyze_context(full_context, REFERENCE)

    assert len(result.relations) == 3


def test_organization_exclusion(full_context):
    result = analyze_context(full_context, REFERENCE)

    organization_ids = {
        claim.claim_id
        for claim in full_context.claims
        if claim.owner_id
        == full_context.membership.laboratory_id
    }

    assert {
        claim.claim_id for claim in result.claims
    }.isdisjoint(organization_ids)


def test_extension_exclusion(full_context):
    result = analyze_context(full_context, REFERENCE)

    extension_ids = {
        claim.claim_id
        for claim in full_context.claims
        if claim.content.kind == "extension"
    }

    assert {
        claim.claim_id for claim in result.claims
    }.isdisjoint(extension_ids)


def test_relation_exclusion(full_context):
    result = analyze_context(full_context, REFERENCE)

    allowed = {
        relation.relation_id
        for relation in full_context.relations
        if relation.from_id
        == full_context.membership.subject_id
    }

    assert {
        relation.relation_id
        for relation in result.relations
    } == allowed


def test_claim_types(full_context):
    result = analyze_context(full_context, REFERENCE)

    assert {
        item.value for item in result.claim_types
    } == {
        "identity",
        "contact",
        "affiliation",
        "activity",
        "interest",
    }


def test_relation_kinds(full_context):
    result = analyze_context(full_context, REFERENCE)

    assert {
        item.value for item in result.relation_kinds
    } == {
        "MEMBER_OF",
        "INTERESTED_IN",
        "PARTICIPATED_IN",
    }


def test_historical_claims(full_context):
    result = analyze_context(full_context, REFERENCE)

    historical = [
        claim for claim in result.claims
        if claim.temporal_status
        == TemporalStatus.HISTORICAL
    ]

    assert len(historical) == 3


def test_historical_relations(full_context):
    result = analyze_context(full_context, REFERENCE)

    historical = [
        relation for relation in result.relations
        if relation.temporal_status
        == TemporalStatus.HISTORICAL
    ]

    assert len(historical) == 1


def test_unknown_temporal(full_context):
    result = analyze_context(full_context, REFERENCE)

    unknown = [
        claim for claim in result.claims
        if claim.temporal_status
        == TemporalStatus.UNKNOWN
    ]

    assert len(unknown) == 6


def test_temporal_presence(full_context):
    result = analyze_context(full_context, REFERENCE)

    assert sum(
        claim.has_temporal
        for claim in result.claims
    ) == 3

    assert sum(
        relation.has_temporal
        for relation in result.relations
    ) == 1


def test_preserve_claim_evidence(full_context):
    result = analyze_context(full_context, REFERENCE)

    originals = {
        claim.claim_id: claim
        for claim in full_context.claims
    }

    for claim in result.claims:
        assert claim.evidence_ids == tuple(
            originals[claim.claim_id].evidence_ids
        )


def test_preserve_relation_evidence(full_context):
    result = analyze_context(full_context, REFERENCE)

    originals = {
        relation.relation_id: relation
        for relation in full_context.relations
    }

    for relation in result.relations:
        assert relation.evidence_ids == tuple(
            originals[relation.relation_id].evidence_ids
        )


def test_organization_only(organization_context):
    result = analyze_context(
        organization_context,
        REFERENCE,
    )

    assert result.membership_verified is False
    assert result.claims == ()
    assert result.relations == ()


def test_relations_only(relations_context):
    result = analyze_context(
        relations_context,
        REFERENCE,
    )

    assert result.membership_verified is True
    assert result.claims == ()
    assert len(result.relations) == 1
    assert result.relations[0].relation_id == "rel_member"


def test_deterministic_context(full_context):
    assert (
        analyze_context(full_context, REFERENCE)
        == analyze_context(full_context, REFERENCE)
    )


def test_input_not_modified(full_context):
    before = full_context.model_dump()

    analyze_context(full_context, REFERENCE)

    assert full_context.model_dump() == before

"""Tests for DFSA v0.3 profile generation."""

from pathlib import Path

import pytest

from dfsa.contracts.v03.analysis import AnalysisRequest
from dfsa.contracts.v03.result import DFSAResult
from dfsa.contracts.v03.profiling import (
    MembershipMethod,
    ExtensionContent,
    ContextBundle,
)

from dfsa.modules.risk.profile_v03 import (
    build_personal_profile,
    build_organization_context,
)


FIXTURES = (
    Path(__file__).resolve().parents[2]
    / "fixtures"
    / "v03"
)


@pytest.fixture
def full_context():
    path = FIXTURES / "st4_analysis_request.json"
    return AnalysisRequest.model_validate_json(
        path.read_text(encoding="utf-8")
    ).context


@pytest.fixture
def relations_context():
    path = FIXTURES / "analysis_relations_only.json"
    return AnalysisRequest.model_validate_json(
        path.read_text(encoding="utf-8")
    ).context


@pytest.fixture
def organization_context():
    path = FIXTURES / "direct_organization_only.json"
    return DFSAResult.model_validate_json(
        path.read_text(encoding="utf-8")
    ).context


def test_personal_profile(full_context):
    profile = build_personal_profile(full_context)

    assert profile is not None
    assert len(profile.claim_ids) == 10
    assert len(profile.relation_ids) == 3


def test_organization_profile(full_context):
    profile = build_organization_context(full_context)

    assert profile is not None
    assert len(profile.claim_ids) == 6
    assert len(profile.relation_ids) == 3


def test_membership_method(full_context):
    profile = build_personal_profile(full_context)

    assert (
        profile.membership_method
        == MembershipMethod.WEB_EXACT_EMAIL
    )


def test_relations_only_personal(relations_context):
    profile = build_personal_profile(relations_context)

    assert profile is not None
    assert profile.claim_ids == []
    assert profile.relation_ids == ["rel_member"]

    assert (
        profile.membership_method
        == MembershipMethod.USER_CONFIRMED
    )


def test_relations_only_organization(relations_context):
    profile = build_organization_context(relations_context)

    assert profile is not None
    assert profile.claim_ids == []
    assert profile.relation_ids == ["rel_part"]


def test_unverified_personal_profile(organization_context):
    profile = build_personal_profile(organization_context)

    assert profile is None


def test_organization_only(organization_context):
    profile = build_organization_context(organization_context)

    assert profile is not None
    assert profile.claim_ids == [
        "claim_field",
        "claim_catalogue",
    ]
    assert profile.relation_ids == ["rel_part"]


def test_claim_separation(full_context):
    personal = build_personal_profile(full_context)
    organization = build_organization_context(full_context)

    assert set(personal.claim_ids).isdisjoint(
        organization.claim_ids
    )

    assert (
        set(personal.claim_ids)
        | set(organization.claim_ids)
    ) == {
        claim.claim_id
        for claim in full_context.claims
    }


def test_relation_separation(full_context):
    personal = build_personal_profile(full_context)
    organization = build_organization_context(full_context)

    assert set(personal.relation_ids).isdisjoint(
        organization.relation_ids
    )

    assert (
        set(personal.relation_ids)
        | set(organization.relation_ids)
    ) == {
        relation.relation_id
        for relation in full_context.relations
    }


def test_extension_claims(full_context):
    personal = build_personal_profile(full_context)
    organization = build_organization_context(full_context)

    for claim in full_context.claims:
        if isinstance(claim.content, ExtensionContent):

            if claim.owner_id == full_context.membership.subject_id:
                assert claim.claim_id in personal.claim_ids

            else:
                assert claim.claim_id in organization.claim_ids


def test_empty_organization_context(relations_context):
    data = relations_context.model_dump(mode="json")

    data["entities"] = [
        entity for entity in data["entities"]
        if entity["kind"] != "university"
    ]

    data["relations"] = [
        relation for relation in data["relations"]
        if relation["kind"] == "MEMBER_OF"
    ]

    data["evidence"] = [
        evidence for evidence in data["evidence"]
        if evidence["evidence_id"] == "ev_member"
    ]

    context = ContextBundle.model_validate(data)

    assert build_organization_context(context) is None


def test_membership_only(relations_context):
    data = relations_context.model_dump(mode="json")

    data["entities"] = [
        entity for entity in data["entities"]
        if entity["kind"] in {"subject", "laboratory"}
    ]

    data["relations"] = []

    data["evidence"] = [
        evidence for evidence in data["evidence"]
        if evidence["evidence_id"] == "ev_member"
    ]

    context = ContextBundle.model_validate(data)
    profile = build_personal_profile(context)

    assert profile is not None
    assert profile.claim_ids == []
    assert profile.relation_ids == []

    assert (
        profile.membership_method
        == MembershipMethod.USER_CONFIRMED
    )


def test_conflict_personal_profile(organization_context):
    data = organization_context.model_dump(mode="json")

    data["membership"]["status"] = "conflict"
    data["membership"]["reason"] = "conflicting_evidence"
    data["membership"]["evidence_ids"] = ["ev_conflict"]

    data["evidence"].append({
        "evidence_id": "ev_conflict",
        "snapshot_id": "snap_lab",
        "block_id": 4,
        "text_id": 4,
        "start": 0,
        "end": 26,
        "quote": "Membership claim rejected."
    })

    context = ContextBundle.model_validate(data)

    assert build_personal_profile(context) is None
    assert build_organization_context(context) is not None

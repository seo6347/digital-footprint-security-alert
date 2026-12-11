"""Tests for DFSA v0.3 defensive risk rules."""

from pathlib import Path

import pytest

from dfsa.contracts.v03.analysis import AnalysisRequest
from dfsa.contracts.v03.result import DFSAResult
from dfsa.contracts.v03.profiling import (
    ContextBundle,
    TaxonomyContent,
    ExtensionContent,
)

from dfsa.modules.risk.rules_v03 import (
    RULES,
    match_rules,
)


FIXTURES = (
    Path(__file__).resolve().parents[2]
    / "fixtures"
    / "v03"
)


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


def test_rule_count():
    assert len(RULES) == 8


def test_unique_rule_ids():
    ids = [rule.rule_id for rule in RULES]
    assert len(ids) == len(set(ids))


def test_expected_matches(full_context):
    matches = match_rules(full_context)

    assert {match.rule_id for match in matches} == {
        "R01", "R02", "R03",
        "R05", "R06", "R08",
    }


@pytest.mark.parametrize(
    "rule_id,claim_count,relation_count",
    [
        ("R01", 3, 0),
        ("R02", 1, 0),
        ("R03", 2, 1),
        ("R05", 1, 1),
        ("R06", 2, 1),
        ("R08", 3, 1),
    ],
)
def test_match_counts(
    full_context,
    rule_id,
    claim_count,
    relation_count,
):
    matches = {
        match.rule_id: match
        for match in match_rules(full_context)
    }

    match = matches[rule_id]

    assert len(match.claim_ids) == claim_count
    assert len(match.relation_ids) == relation_count


def test_no_advisor_inference(full_context):
    matches = match_rules(full_context)

    assert "R04" not in {
        match.rule_id for match in matches
    }


def test_no_account_inference(full_context):
    matches = match_rules(full_context)

    assert "R07" not in {
        match.rule_id for match in matches
    }


def test_only_personal_claims(full_context):
    allowed = {
        claim.claim_id
        for claim in full_context.claims
        if (
            claim.owner_id
            == full_context.membership.subject_id
            and isinstance(
                claim.content,
                TaxonomyContent,
            )
        )
    }

    for match in match_rules(full_context):
        assert set(match.claim_ids) <= allowed


def test_only_personal_relations(full_context):
    allowed = {
        relation.relation_id
        for relation in full_context.relations
        if (
            relation.from_id
            == full_context.membership.subject_id
        )
    }

    for match in match_rules(full_context):
        assert set(match.relation_ids) <= allowed


def test_extension_exclusion(full_context):
    extension_ids = {
        claim.claim_id
        for claim in full_context.claims
        if isinstance(
            claim.content,
            ExtensionContent,
        )
    }

    assert extension_ids

    for match in match_rules(full_context):
        assert set(
            match.claim_ids
        ).isdisjoint(extension_ids)


def test_organization_only_no_matches(
    organization_context,
):
    assert match_rules(organization_context) == []


def test_relation_only_matching(relations_context):
    matches = match_rules(relations_context)

    assert len(matches) == 1

    match = matches[0]

    assert match.rule_id == "R03"
    assert match.claim_ids == ()
    assert match.relation_ids == ("rel_member",)


def test_temporal_matching(full_context):
    matches = {
        match.rule_id: match
        for match in match_rules(full_context)
    }

    temporal = matches["R08"]

    expected_claims = {
        claim.claim_id
        for claim in full_context.claims
        if (
            claim.owner_id
            == full_context.membership.subject_id
            and isinstance(
                claim.content,
                TaxonomyContent,
            )
            and (
                claim.temporal is not None
                or claim.content.type.value == "temporal"
            )
        )
    }

    expected_relations = {
        relation.relation_id
        for relation in full_context.relations
        if (
            relation.from_id
            == full_context.membership.subject_id
            and relation.temporal is not None
        )
    }

    assert set(
        temporal.claim_ids
    ) == expected_claims

    assert set(
        temporal.relation_ids
    ) == expected_relations


def test_every_match_has_evidence(full_context):
    for match in match_rules(full_context):
        assert match.claim_ids or match.relation_ids


def test_no_duplicate_references(full_context):
    for match in match_rules(full_context):

        assert len(match.claim_ids) == len(
            set(match.claim_ids)
        )

        assert len(match.relation_ids) == len(
            set(match.relation_ids)
        )


def test_membership_only_no_matches(
    relations_context,
):
    data = relations_context.model_dump(mode="json")

    data["relations"] = []

    data["entities"] = [
        entity
        for entity in data["entities"]
        if entity["kind"] in {
            "subject",
            "laboratory",
        }
    ]

    data["evidence"] = [
        evidence
        for evidence in data["evidence"]
        if evidence["evidence_id"] == "ev_member"
    ]

    context = ContextBundle.model_validate(data)

    assert match_rules(context) == []


def test_conflict_no_matches(organization_context):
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
        "quote": "Membership claim rejected.",
    })

    context = ContextBundle.model_validate(data)

    assert match_rules(context) == []


def test_deterministic_matching(full_context):
    first = match_rules(full_context)
    second = match_rules(full_context)

    assert first == second


def test_input_not_modified(full_context):
    before = full_context.model_dump()

    match_rules(full_context)

    assert full_context.model_dump() == before


def test_advisor_positive(full_context):
    data = full_context.model_dump(mode="json")

    original = next(
        claim for claim in data["claims"]
        if claim["owner_id"] == data["membership"]["subject_id"]
        and claim["content"]["kind"] == "taxonomy"
        and claim["content"]["type"] == "identity"
    )

    evidence = {
        item["evidence_id"]: item
        for item in data["evidence"]
    }

    for evidence_id in original["evidence_ids"]:
        item = evidence[evidence_id]
        item["quote"] = "Advisor: Synthetic Professor"
        item["end"] = item["start"] + len(item["quote"])

    original["content"] = {
        "kind": "taxonomy",
        "type": "relationship",
        "subtype": "advisor",
        "value": "Synthetic Professor",
    }

    context = ContextBundle.model_validate(data)

    matches = {
        match.rule_id: match
        for match in match_rules(context)
    }

    assert "R04" in matches
    assert original["claim_id"] in matches["R04"].claim_ids


def test_account_positive(full_context):
    data = full_context.model_dump(mode="json")

    original = next(
        claim for claim in data["claims"]
        if claim["owner_id"] == data["membership"]["subject_id"]
        and claim["content"]["kind"] == "taxonomy"
        and claim["content"]["type"] == "contact"
    )

    evidence = {
        item["evidence_id"]: item
        for item in data["evidence"]
    }

    for evidence_id in original["evidence_ids"]:
        item = evidence[evidence_id]
        item["quote"] = "Synthetic account: example_user"
        item["end"] = item["start"] + len(item["quote"])

    original["content"] = {
        "kind": "taxonomy",
        "type": "account",
        "subtype": None,
        "value": "example_user",
    }

    context = ContextBundle.model_validate(data)

    matches = {
        match.rule_id: match
        for match in match_rules(context)
    }

    assert "R07" in matches
    assert original["claim_id"] in matches["R07"].claim_ids

"""Tests for evidence-linked personalization context."""

import json
from pathlib import Path

import pytest

from dfsa.contracts.v03.analysis import (
    AnalysisRequest,
    RiskAwareness,
)
from dfsa.contracts.v03.profiling import TaxonomyContent
from dfsa.modules.risk.analysis_v03 import run_analysis
from dfsa.modules.risk.personalization_v03 import (
    build_item_context,
    build_personalization_context,
)


FIXTURE = (
    Path(__file__).resolve().parents[2]
    / "fixtures"
    / "v03"
    / "st4_analysis_request.json"
)


@pytest.fixture
def analysis_request():
    return AnalysisRequest.model_validate_json(
        FIXTURE.read_text(encoding="utf-8")
    )


@pytest.fixture
def response(analysis_request):
    return run_analysis(analysis_request)


@pytest.fixture
def contexts(analysis_request, response):
    return build_personalization_context(
        analysis_request,
        response,
    )


def test_context_count(contexts):
    assert len(contexts) == 6


def test_output_types(contexts):
    awareness = [
        item for item in contexts
        if item["output_type"] == "awareness"
    ]

    recommendations = [
        item for item in contexts
        if item["output_type"] == "recommendation"
    ]

    assert len(awareness) == 3
    assert len(recommendations) == 3


def test_unique_output_ids(contexts):
    ids = [
        item["output_id"]
        for item in contexts
    ]

    assert len(ids) == len(set(ids))


def test_expected_output_ids(contexts):
    assert {
        item["output_id"]
        for item in contexts
    } == {
        "awareness_R05",
        "awareness_G01",
        "awareness_G03",
        "rec_R05",
        "rec_G01",
        "rec_G03",
    }


def test_reference_date(contexts):
    assert all(
        item["reference_date"] == "2026-12-03"
        for item in contexts
    )


def test_membership_status(contexts):
    assert all(
        item["membership_status"] == "verified"
        for item in contexts
    )


def test_personalized_only(contexts, response):
    expected = [
        item
        for item in (
            *response.security_risk_awareness,
            *response.security_recommendations,
        )
        if item.audience == "personalized"
    ]

    assert len(contexts) == len(expected)

    assert all(
        item["audience"] == "personalized"
        for item in contexts
    )


def test_preserve_claim_references(contexts, response):
    outputs = {
        item.awareness_id: item
        for item in response.security_risk_awareness
    }

    outputs.update({
        item.recommendation_id: item
        for item in response.security_recommendations
    })

    for context in contexts:
        original = outputs[context["output_id"]]

        assert context["claim_ids"] == original.claim_ids


def test_preserve_relation_references(contexts, response):
    outputs = {
        item.awareness_id: item
        for item in response.security_risk_awareness
    }

    outputs.update({
        item.recommendation_id: item
        for item in response.security_recommendations
    })

    for context in contexts:
        original = outputs[context["output_id"]]

        assert (
            context["relation_ids"]
            == original.relation_ids
        )


def test_claim_values(analysis_request, contexts):
    original = {
        claim.claim_id: claim
        for claim in analysis_request.context.claims
    }

    for context in contexts:
        for claim in context["claims"]:
            expected = original[claim["claim_id"]]

            assert claim["value"] == expected.content.value

            assert claim["type"] == expected.content.type.value

            assert claim["subtype"] == expected.content.subtype


def test_relation_details(analysis_request, contexts):
    relations = {
        relation.relation_id: relation
        for relation in analysis_request.context.relations
    }

    entities = {
        entity.entity_id: entity
        for entity in analysis_request.context.entities
    }

    for context in contexts:
        for relation in context["relations"]:
            expected = relations[relation["relation_id"]]

            assert relation["kind"] == expected.kind.value

            assert relation["from_id"] == expected.from_id

            assert relation["to_id"] == expected.to_id

            assert (
                relation["to_label"]
                == entities[expected.to_id].label
            )

            assert (
                relation["to_kind"]
                == entities[expected.to_id].kind.value
            )


def test_only_personal_claims(analysis_request, contexts):
    subject_id = (
        analysis_request.context.membership.subject_id
    )

    for context in contexts:
        assert all(
            claim["owner_id"] == subject_id
            for claim in context["claims"]
        )


def test_only_personal_relations(analysis_request, contexts):
    subject_id = (
        analysis_request.context.membership.subject_id
    )

    for context in contexts:
        assert all(
            relation["from_id"] == subject_id
            for relation in context["relations"]
        )


def test_extension_claims_excluded(
    analysis_request,
    contexts,
):
    claims = {
        claim.claim_id: claim
        for claim in analysis_request.context.claims
    }

    for context in contexts:
        for claim in context["claims"]:
            assert isinstance(
                claims[claim["claim_id"]].content,
                TaxonomyContent,
            )


def test_evidence_resolution(analysis_request, contexts):
    valid_ids = {
        item.evidence_id
        for item in analysis_request.context.evidence
    }

    for context in contexts:
        assert context["evidence_ids"]

        assert set(context["evidence_ids"]) <= valid_ids


def test_exact_evidence_scope(contexts):
    for context in contexts:
        expected = {
            evidence_id
            for item in (
                context["claims"]
                + context["relations"]
            )
            for evidence_id in item["evidence_ids"]
        }

        assert set(context["evidence_ids"]) == expected


def test_snapshot_resolution(analysis_request, contexts):
    evidence_index = {
        item.evidence_id: item
        for item in analysis_request.context.evidence
    }

    for context in contexts:
        expected = {
            evidence_index[evidence_id].snapshot_id
            for evidence_id in context["evidence_ids"]
        }

        assert set(context["snapshot_ids"]) == expected


def test_source_resolution(analysis_request, contexts):
    snapshots = {
        item.snapshot_id: item
        for item in analysis_request.snapshots
    }

    for context in contexts:
        expected = {
            snapshots[snapshot_id].source_id
            for snapshot_id in context["snapshot_ids"]
        }

        assert set(context["source_ids"]) == expected


def test_no_duplicate_evidence(contexts):
    for context in contexts:
        values = context["evidence_ids"]

        assert len(values) == len(set(values))


def test_temporal_information(analysis_request, contexts):
    claims = {
        item.claim_id: item
        for item in analysis_request.context.claims
    }

    relations = {
        item.relation_id: item
        for item in analysis_request.context.relations
    }

    temporal_count = 0

    for context in contexts:

        for claim in context["claims"]:
            original = claims[
                claim["claim_id"]
            ].temporal

            expected = (
                original.model_dump(mode="json")
                if original is not None
                else None
            )

            assert claim["temporal"] == expected

            if expected is not None:
                temporal_count += 1

        for relation in context["relations"]:
            original = relations[
                relation["relation_id"]
            ].temporal

            expected = (
                original.model_dump(mode="json")
                if original is not None
                else None
            )

            assert relation["temporal"] == expected

            if expected is not None:
                temporal_count += 1

    assert temporal_count > 0


def test_preserve_rule_output(contexts, response):
    outputs = {
        item.awareness_id: item
        for item in response.security_risk_awareness
    }

    outputs.update({
        item.recommendation_id: item
        for item in response.security_recommendations
    })

    for context in contexts:
        original = outputs[context["output_id"]]
        rule_output = context["rule_output"]

        assert rule_output["title"] == original.title

        if isinstance(original, RiskAwareness):
            assert (
                rule_output["explanation"]
                == original.explanation
            )

            assert (
                rule_output["safety_checks"]
                == original.safety_checks
            )

        else:
            assert (
                rule_output["description"]
                == original.description
            )


def test_awareness_recommendation_pairing(contexts):
    awareness = {
        item["output_id"].removeprefix("awareness_"): item
        for item in contexts
        if item["output_type"] == "awareness"
    }

    recommendations = {
        item["output_id"].removeprefix("rec_"): item
        for item in contexts
        if item["output_type"] == "recommendation"
    }

    assert awareness.keys() == recommendations.keys()

    for rule_id, item in awareness.items():
        recommendation = recommendations[rule_id]

        assert (
            item["claim_ids"]
            == recommendation["claim_ids"]
        )

        assert (
            item["relation_ids"]
            == recommendation["relation_ids"]
        )


def test_general_output_rejected(
    analysis_request,
    response,
):
    general = next(
        item
        for item in response.security_recommendations
        if item.audience == "general"
    )

    with pytest.raises(ValueError):
        build_item_context(
            analysis_request,
            general,
        )


def test_invalid_claim_reference(
    analysis_request,
    response,
):
    item = response.security_risk_awareness[0]

    invalid = item.model_copy(
        update={
            "claim_ids": ["invalid_claim"],
        }
    )

    with pytest.raises(ValueError):
        build_item_context(
            analysis_request,
            invalid,
        )


def test_invalid_relation_reference(
    analysis_request,
    response,
):
    item = response.security_risk_awareness[0]

    invalid = item.model_copy(
        update={
            "relation_ids": ["invalid_relation"],
        }
    )

    with pytest.raises(ValueError):
        build_item_context(
            analysis_request,
            invalid,
        )


def test_organization_claim_rejected(
    analysis_request,
    response,
):
    laboratory_id = (
        analysis_request.context.membership.laboratory_id
    )

    organization_claim = next(
        claim
        for claim in analysis_request.context.claims
        if claim.owner_id == laboratory_id
    )

    item = response.security_risk_awareness[0]

    invalid = item.model_copy(
        update={
            "claim_ids": [
                organization_claim.claim_id,
            ],
        }
    )

    with pytest.raises(ValueError):
        build_item_context(
            analysis_request,
            invalid,
        )


def test_organization_relation_rejected(
    analysis_request,
    response,
):
    laboratory_id = (
        analysis_request.context.membership.laboratory_id
    )

    organization_relation = next(
        relation
        for relation in analysis_request.context.relations
        if relation.from_id == laboratory_id
    )

    item = response.security_risk_awareness[0]

    invalid = item.model_copy(
        update={
            "relation_ids": [
                organization_relation.relation_id,
            ],
        }
    )

    with pytest.raises(ValueError):
        build_item_context(
            analysis_request,
            invalid,
        )


def test_json_serialization(contexts):
    serialized = json.dumps(
        contexts,
        ensure_ascii=False,
    )

    assert json.loads(serialized) == contexts


def test_deterministic_context(
    analysis_request,
    response,
):
    first = build_personalization_context(
        analysis_request,
        response,
    )

    second = build_personalization_context(
        analysis_request,
        response,
    )

    assert first == second


def test_request_not_modified(
    analysis_request,
    response,
):
    before = analysis_request.model_dump()

    build_personalization_context(
        analysis_request,
        response,
    )

    assert analysis_request.model_dump() == before


def test_response_not_modified(
    analysis_request,
    response,
):
    before = response.model_dump()

    build_personalization_context(
        analysis_request,
        response,
    )

    assert response.model_dump() == before

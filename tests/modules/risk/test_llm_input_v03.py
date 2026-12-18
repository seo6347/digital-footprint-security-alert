"""Tests for privacy-aware LLM input preparation."""

from datetime import date
from pathlib import Path

import pytest

from dfsa.contracts.v03.analysis import AnalysisRequest

from dfsa.modules.risk.analysis_v03 import run_analysis

from dfsa.modules.risk.llm_contracts_v03 import LLMRequest

from dfsa.modules.risk.llm_input_v03 import (
    FactBinding,
    PreparedLLMInput,
    build_llm_input,
    _resolve_temporal,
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
def prepared(analysis_request, response):
    result = build_llm_input(
        analysis_request,
        response,
    )

    assert result is not None

    return result


def test_prepared_input_type(prepared):
    assert isinstance(prepared, PreparedLLMInput)


def test_request_type(prepared):
    assert isinstance(prepared.request, LLMRequest)


def test_item_count(prepared):
    assert len(prepared.request.items) == 6


def test_language(prepared):
    assert prepared.request.language == "ko"


def test_output_ids(prepared):
    assert {
        item.output_id
        for item in prepared.request.items
    } == {
        "awareness_R05",
        "awareness_G01",
        "awareness_G03",
        "rec_R05",
        "rec_G01",
        "rec_G03",
    }


def test_binding_coverage(prepared):
    assert set(prepared.bindings) == {
        item.output_id
        for item in prepared.request.items
    }


def test_fact_reference_coverage(prepared):
    for item in prepared.request.items:

        expected = {
            fact.fact_ref
            for fact in item.facts
        }

        assert (
            set(prepared.bindings[item.output_id])
            == expected
        )


def test_fact_token_sequence(prepared):
    for item in prepared.request.items:

        expected = [
            f"F{index}"
            for index in range(
                1, len(item.facts) + 1
            )
        ]

        assert [
            fact.fact_ref
            for fact in item.facts
        ] == expected


def test_fact_binding_type(prepared):
    for bindings in prepared.bindings.values():

        assert all(
            isinstance(binding, FactBinding)
            for binding in bindings.values()
        )


def test_claim_value_preservation(
    analysis_request,
    prepared,
):
    claims = {
        claim.claim_id: claim
        for claim in analysis_request.context.claims
    }

    for bindings in prepared.bindings.values():

        for binding in bindings.values():

            if binding.kind != "claim":
                continue

            original = claims[binding.original_id]

            assert binding.value == original.content.value


def test_relation_value_preservation(
    analysis_request,
    prepared,
):
    relations = {
        relation.relation_id: relation
        for relation in analysis_request.context.relations
    }

    entities = {
        entity.entity_id: entity
        for entity in analysis_request.context.entities
    }

    for bindings in prepared.bindings.values():

        for binding in bindings.values():

            if binding.kind != "relation":
                continue

            relation = relations[
                binding.original_id
            ]

            assert (
                binding.value
                == entities[relation.to_id].label
            )


@pytest.mark.parametrize(
    "private_value",
    [
        "Alex Kim",
        "Alex+lab@example.org",
        "Example Lab",
        "Example University",
        "PhD student",
        "Research assistant",
        "programming languages",
        "systems workshop",
    ],
)
def test_raw_value_not_transmitted(
    prepared,
    private_value,
):
    serialized = prepared.request.model_dump_json()

    assert (
        private_value.casefold()
        not in serialized.casefold()
    )


def test_no_raw_claim_ids(
    analysis_request,
    prepared,
):
    serialized = prepared.request.model_dump_json()

    for claim in analysis_request.context.claims:

        assert claim.claim_id not in serialized


def test_no_raw_relation_ids(
    analysis_request,
    prepared,
):
    serialized = prepared.request.model_dump_json()

    for relation in analysis_request.context.relations:

        assert relation.relation_id not in serialized


def test_no_raw_evidence_ids(
    analysis_request,
    prepared,
):
    serialized = prepared.request.model_dump_json()

    for evidence in analysis_request.context.evidence:

        assert evidence.evidence_id not in serialized


def test_no_raw_temporal_fields(prepared):
    serialized = prepared.request.model_dump_json()

    assert '"temporal_start"' not in serialized
    assert '"temporal_end"' not in serialized
    assert '"temporal_kind"' not in serialized


def test_historical_role(prepared):
    bindings = prepared.bindings["awareness_G01"]

    role = next(
        item
        for item in bindings.values()
        if item.value == "Research assistant"
    )

    assert role.temporal_state == "historical"
    assert role.temporal_start == "2021"
    assert role.temporal_end == "2022"


def test_unspecified_role(prepared):
    bindings = prepared.bindings["awareness_G01"]

    role = next(
        item
        for item in bindings.values()
        if item.value == "PhD student"
    )

    assert role.temporal_state == "unknown"


def test_historical_activity(prepared):
    bindings = prepared.bindings["awareness_G03"]

    activities = [
        item
        for item in bindings.values()
        if item.value == "systems workshop"
    ]

    assert activities

    assert all(
        item.temporal_state == "historical"
        for item in activities
    )


@pytest.mark.parametrize(
    "temporal,expected",
    [
        (
            None,
            "unknown",
        ),
        (
            {
                "kind": "event",
                "start": "2024",
            },
            "historical",
        ),
        (
            {
                "kind": "period",
                "start": "2026-01-01",
                "end": "2026-12-31",
            },
            "current",
        ),
        (
            {
                "kind": "event",
                "start": "2027",
            },
            "future",
        ),
        (
            {
                "kind": "event",
                "start": "2026-12-03",
            },
            "contemporaneous",
        ),
    ],
)
def test_all_temporal_states(
    temporal,
    expected,
):
    result = _resolve_temporal(
        temporal,
        date(2026, 12, 3),
    )

    assert result["temporal_state"] == expected


def test_temporal_state_consistency(prepared):
    for item in prepared.request.items:

        bindings = prepared.bindings[item.output_id]

        for fact in item.facts:

            assert (
                fact.temporal_state
                == bindings[fact.fact_ref].temporal_state
            )


def test_awareness_recommendation_binding_consistency(
    prepared,
):
    for output_id, bindings in prepared.bindings.items():

        if not output_id.startswith("awareness_"):
            continue

        rule_id = output_id.removeprefix("awareness_")

        recommendation_id = f"rec_{rule_id}"

        assert (
            bindings
            == prepared.bindings[recommendation_id]
        )


def test_general_output_excluded(prepared, response):
    general_ids = {
        item.recommendation_id
        for item in response.security_recommendations
        if item.audience == "general"
    }

    prepared_ids = {
        item.output_id
        for item in prepared.request.items
    }

    assert general_ids.isdisjoint(prepared_ids)


def test_empty_security_outputs(
    analysis_request,
    response,
):
    empty_response = response.model_copy(
        update={
            "security_risk_awareness": [],
            "security_recommendations": [],
        }
    )

    assert build_llm_input(
        analysis_request,
        empty_response,
    ) is None


def test_local_bindings_not_serialized(prepared):
    serialized = prepared.request.model_dump_json()

    assert '"bindings"' not in serialized
    assert '"original_id"' not in serialized
    assert '"value"' not in serialized


def test_binding_repr_privacy(prepared):
    assert (
        "Alex+lab@example.org"
        not in repr(prepared)
    )

    assert "Alex Kim" not in repr(prepared)


def test_deterministic_input(
    analysis_request,
    response,
):
    first = build_llm_input(
        analysis_request,
        response,
    )

    second = build_llm_input(
        analysis_request,
        response,
    )

    assert first == second


def test_original_request_not_modified(
    analysis_request,
    response,
):
    before = analysis_request.model_dump()

    build_llm_input(
        analysis_request,
        response,
    )

    assert analysis_request.model_dump() == before


def test_original_response_not_modified(
    analysis_request,
    response,
):
    before = response.model_dump()

    build_llm_input(
        analysis_request,
        response,
    )

    assert response.model_dump() == before

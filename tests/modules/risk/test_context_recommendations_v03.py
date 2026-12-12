"""Tests for context-aware security recommendations."""

from datetime import date
from pathlib import Path
from dataclasses import replace

import pytest

from dfsa.contracts.v03.analysis import (
    AnalysisRequest,
    SecurityRecommendation,
)

from dfsa.modules.risk.context_v03 import (
    analyze_context,
)

from dfsa.modules.risk.context_rules_v03 import (
    match_context_rules,
)

from dfsa.modules.risk.context_awareness_v03 import (
    build_context_awareness,
)

from dfsa.modules.risk.context_recommendations_v03 import (
    CONTEXT_RECOMMENDATION_TEMPLATES,
    build_context_recommendations,
)


FIXTURES = (
    Path(__file__).resolve().parents[2]
    / "fixtures"
    / "v03"
)

REFERENCE = date(2026, 12, 12)


@pytest.fixture
def full_request():
    return AnalysisRequest.model_validate_json(
        (FIXTURES / "st4_analysis_request.json")
        .read_text(encoding="utf-8")
    )


@pytest.fixture
def matches(full_request):
    return match_context_rules(
        analyze_context(
            full_request.context,
            REFERENCE,
        )
    )


@pytest.fixture
def recommendations(full_request, matches):
    return build_context_recommendations(
        full_request,
        matches,
    )


def test_template_count():
    assert len(CONTEXT_RECOMMENDATION_TEMPLATES) == 7


@pytest.mark.parametrize(
    "category",
    list(CONTEXT_RECOMMENDATION_TEMPLATES),
)
def test_template_fields(category):

    template = CONTEXT_RECOMMENDATION_TEMPLATES[
        category
    ]

    assert template["title"].strip()
    assert template["description"].strip()


def test_recommendation_count(recommendations):
    assert len(recommendations) == 3


def test_recommendation_contract(recommendations):
    assert all(
        isinstance(item, SecurityRecommendation)
        for item in recommendations
    )


def test_recommendation_ids(recommendations):
    assert {
        item.recommendation_id
        for item in recommendations
    } == {
        "rec_CR01",
        "rec_CR02",
        "rec_CR04",
    }


def test_personalized_audience(recommendations):
    assert all(
        item.audience == "personalized"
        for item in recommendations
    )


def test_empty_matches(full_request):
    assert build_context_recommendations(
        full_request,
        [],
    ) == []


def test_preserve_references(
    matches,
    recommendations,
):

    by_id = {
        f"rec_{item.rule_id}": item
        for item in matches
    }

    for item in recommendations:

        original = by_id[item.recommendation_id]

        assert item.claim_ids == list(
            original.claim_ids
        )

        assert item.relation_ids == list(
            original.relation_ids
        )


def test_unique_ids(recommendations):

    ids = [
        item.recommendation_id
        for item in recommendations
    ]

    assert len(ids) == len(set(ids))


def test_awareness_consistency(
    full_request,
    matches,
    recommendations,
):

    awareness = build_context_awareness(
        full_request,
        matches,
    )

    by_id = {
        item.awareness_id.removeprefix("awareness_"): item
        for item in awareness
    }

    for item in recommendations:

        rule_id = item.recommendation_id.removeprefix(
            "rec_"
        )

        original = by_id[rule_id]

        assert item.claim_ids == original.claim_ids
        assert item.relation_ids == original.relation_ids


def test_historical_recommendation(recommendations):

    item = next(
        item for item in recommendations
        if item.recommendation_id == "rec_CR04"
    )

    assert "past activities" in item.description
    assert "current roles" in item.description


def test_invalid_reference(full_request, matches):

    invalid = replace(
        matches[0],
        claim_ids=("claim_nonexistent",),
        relation_ids=(),
    )

    with pytest.raises(ValueError):
        build_context_recommendations(
            full_request,
            [invalid],
        )


def test_organization_reference_rejected(
    full_request,
    matches,
):

    context = full_request.context

    organization_claim = next(
        claim for claim in context.claims
        if claim.owner_id
        == context.membership.laboratory_id
    )

    invalid = replace(
        matches[0],
        claim_ids=(organization_claim.claim_id,),
        relation_ids=(),
    )

    with pytest.raises(ValueError):
        build_context_recommendations(
            full_request,
            [invalid],
        )


def test_missing_evidence(full_request, matches):

    invalid = replace(
        matches[0],
        claim_ids=(),
        relation_ids=(),
    )

    with pytest.raises(ValueError):
        build_context_recommendations(
            full_request,
            [invalid],
        )


def test_unknown_category(full_request, matches):

    invalid = replace(
        matches[0],
        category="unknown_category",
    )

    with pytest.raises(KeyError):
        build_context_recommendations(
            full_request,
            [invalid],
        )


def test_deterministic_result(full_request, matches):

    assert (
        build_context_recommendations(
            full_request,
            matches,
        )
        == build_context_recommendations(
            full_request,
            matches,
        )
    )


def test_input_not_modified(full_request, matches):

    before = full_request.model_dump()
    original_matches = tuple(matches)

    build_context_recommendations(
        full_request,
        matches,
    )

    assert full_request.model_dump() == before
    assert tuple(matches) == original_matches

"""Tests for context-aware security awareness."""

from datetime import date
from pathlib import Path
from dataclasses import replace

import pytest

from dfsa.contracts.v03.analysis import (
    AnalysisRequest,
    RiskAwareness,
)

from dfsa.modules.risk.context_v03 import (
    analyze_context,
)

from dfsa.modules.risk.context_rules_v03 import (
    match_context_rules,
)

from dfsa.modules.risk.context_awareness_v03 import (
    CONTEXT_AWARENESS_TEMPLATES,
    build_context_awareness,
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
def awareness(full_request, matches):
    return build_context_awareness(
        full_request,
        matches,
    )


def test_template_count():
    assert len(CONTEXT_AWARENESS_TEMPLATES) == 7


@pytest.mark.parametrize(
    "category",
    list(CONTEXT_AWARENESS_TEMPLATES),
)
def test_template_fields(category):

    template = CONTEXT_AWARENESS_TEMPLATES[
        category
    ]

    assert template["title"].strip()
    assert template["explanation"].strip()
    assert template["safety_checks"]

    assert all(
        item.strip()
        for item in template["safety_checks"]
    )


def test_awareness_count(awareness):
    assert len(awareness) == 3


def test_awareness_contract(awareness):
    assert all(
        isinstance(item, RiskAwareness)
        for item in awareness
    )


def test_awareness_ids(awareness):
    assert {
        item.awareness_id
        for item in awareness
    } == {
        "awareness_CR01",
        "awareness_CR02",
        "awareness_CR04",
    }


def test_personalized_audience(awareness):
    assert all(
        item.audience == "personalized"
        for item in awareness
    )


def test_empty_matches(full_request):
    assert build_context_awareness(
        full_request,
        [],
    ) == []


def test_preserve_references(matches, awareness):

    by_id = {
        f"awareness_{item.rule_id}": item
        for item in matches
    }

    for item in awareness:

        original = by_id[item.awareness_id]

        assert item.claim_ids == list(
            original.claim_ids
        )

        assert item.relation_ids == list(
            original.relation_ids
        )


def test_unique_awareness_ids(awareness):

    ids = [
        item.awareness_id
        for item in awareness
    ]

    assert len(ids) == len(set(ids))


def test_historical_explanation(awareness):

    item = next(
        item for item in awareness
        if item.awareness_id == "awareness_CR04"
    )

    assert "historical" in item.explanation

    assert "do not establish current" in (
        item.explanation
    )


def test_invalid_reference(full_request, matches):

    invalid = replace(
        matches[0],
        claim_ids=("claim_nonexistent",),
        relation_ids=(),
    )

    with pytest.raises(ValueError):
        build_context_awareness(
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
        build_context_awareness(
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
        build_context_awareness(
            full_request,
            [invalid],
        )


def test_unknown_category(full_request, matches):

    invalid = replace(
        matches[0],
        category="unknown_category",
    )

    with pytest.raises(KeyError):
        build_context_awareness(
            full_request,
            [invalid],
        )


def test_deterministic_result(full_request, matches):

    assert (
        build_context_awareness(full_request, matches)
        == build_context_awareness(full_request, matches)
    )


def test_input_not_modified(full_request, matches):

    before = full_request.model_dump()
    original_matches = tuple(matches)

    build_context_awareness(
        full_request,
        matches,
    )

    assert full_request.model_dump() == before
    assert tuple(matches) == original_matches

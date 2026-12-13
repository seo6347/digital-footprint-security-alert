"""Tests for conservative output deduplication."""

import pytest

from dfsa.contracts.v03.analysis import (
    RiskAwareness,
    SecurityRecommendation,
)

from dfsa.modules.risk.deduplication_v03 import (
    normalize_text,
    merge_references,
    deduplicate_awareness,
    deduplicate_recommendations,
)


def make_awareness(
    item_id="a1",
    title="Verify public information",
    explanation="Review verified public records.",
    checks=None,
    claims=None,
    relations=None,
    audience="personalized",
):

    return RiskAwareness(
        awareness_id=item_id,
        audience=audience,
        title=title,
        explanation=explanation,
        safety_checks=(
            ["Verify official sources."]
            if checks is None else checks
        ),
        claim_ids=(
            ["c1"] if claims is None else claims
        ),
        relation_ids=(
            [] if relations is None else relations
        ),
    )


def make_recommendation(
    item_id="r1",
    title="Verify official requests",
    description="Use trusted channels.",
    claims=None,
    relations=None,
    audience="personalized",
):

    return SecurityRecommendation(
        recommendation_id=item_id,
        audience=audience,
        title=title,
        description=description,
        claim_ids=(
            ["c1"] if claims is None else claims
        ),
        relation_ids=(
            [] if relations is None else relations
        ),
    )


@pytest.mark.parametrize(
    "original,expected",
    [
        ("Verify  public records", "Verify public records"),
        ("  Review information  ", "Review information"),
        ("Verify\nsources", "Verify sources"),
    ],
)
def test_normalization(original, expected):

    assert normalize_text(original) == expected


def test_merge_references():

    assert merge_references(
        ["c1", "c2"],
        ["c2", "c3"],
    ) == ["c1", "c2", "c3"]


def test_empty_awareness():

    assert deduplicate_awareness([]) == []


def test_empty_recommendations():

    assert deduplicate_recommendations([]) == []


def test_duplicate_awareness():

    first = make_awareness(
        item_id="a1",
        claims=["c1"],
    )

    second = make_awareness(
        item_id="a2",
        claims=["c2"],
    )

    result = deduplicate_awareness(
        [first, second]
    )

    assert len(result) == 1
    assert result[0].awareness_id == "a1"
    assert result[0].claim_ids == ["c1", "c2"]


def test_duplicate_recommendations():

    first = make_recommendation(
        item_id="r1",
        claims=["c1"],
    )

    second = make_recommendation(
        item_id="r2",
        claims=["c2"],
    )

    result = deduplicate_recommendations(
        [first, second]
    )

    assert len(result) == 1
    assert result[0].recommendation_id == "r1"
    assert result[0].claim_ids == ["c1", "c2"]


def test_awareness_relation_preserved():

    first = make_awareness(
        relations=["rel1"],
    )

    second = make_awareness(
        item_id="a2",
        relations=["rel1", "rel2"],
    )

    result = deduplicate_awareness(
        [first, second]
    )

    assert result[0].relation_ids == [
        "rel1", "rel2"
    ]


def test_recommendation_relation_preserved():

    first = make_recommendation(
        relations=["rel1"],
    )

    second = make_recommendation(
        item_id="r2",
        relations=["rel2"],
    )

    result = deduplicate_recommendations(
        [first, second]
    )

    assert result[0].relation_ids == [
        "rel1", "rel2"
    ]


def test_different_explanations_preserved():

    first = make_awareness(
        explanation="Review historical records.",
    )

    second = make_awareness(
        item_id="a2",
        explanation="Review future activities.",
    )

    result = deduplicate_awareness(
        [first, second]
    )

    assert len(result) == 2


def test_different_descriptions_preserved():

    first = make_recommendation(
        description="Review past activities.",
    )

    second = make_recommendation(
        item_id="r2",
        description="Review future activities.",
    )

    result = deduplicate_recommendations(
        [first, second]
    )

    assert len(result) == 2


def test_different_safety_checks_preserved():

    first = make_awareness(
        checks=["Verify official sources."],
    )

    second = make_awareness(
        item_id="a2",
        checks=["Review account settings."],
    )

    result = deduplicate_awareness(
        [first, second]
    )

    assert len(result) == 2


def test_safety_check_order():

    first = make_awareness(
        checks=["Check A.", "Check B."],
    )

    second = make_awareness(
        item_id="a2",
        checks=["Check B.", "Check A."],
    )

    result = deduplicate_awareness(
        [first, second]
    )

    assert len(result) == 1


def test_awareness_audience_separation():

    personal = make_awareness()

    general = make_awareness(
        item_id="a2",
        audience="general",
        claims=[],
    )

    result = deduplicate_awareness(
        [personal, general]
    )

    assert len(result) == 2


def test_recommendation_audience_separation():

    personal = make_recommendation()

    general = make_recommendation(
        item_id="r2",
        audience="general",
        claims=[],
    )

    result = deduplicate_recommendations(
        [personal, general]
    )

    assert len(result) == 2


def test_duplicate_references_removed():

    first = make_awareness(
        claims=["c1", "c2"],
    )

    second = make_awareness(
        item_id="a2",
        claims=["c2", "c3"],
    )

    result = deduplicate_awareness(
        [first, second]
    )

    assert result[0].claim_ids == [
        "c1", "c2", "c3"
    ]


def test_awareness_input_not_modified():

    first = make_awareness()

    second = make_awareness(
        item_id="a2",
        claims=["c2"],
    )

    before = [
        item.model_dump()
        for item in [first, second]
    ]

    deduplicate_awareness(
        [first, second]
    )

    assert before == [
        item.model_dump()
        for item in [first, second]
    ]


def test_recommendation_input_not_modified():

    first = make_recommendation()

    second = make_recommendation(
        item_id="r2",
        claims=["c2"],
    )

    before = [
        item.model_dump()
        for item in [first, second]
    ]

    deduplicate_recommendations(
        [first, second]
    )

    assert before == [
        item.model_dump()
        for item in [first, second]
    ]


def test_deterministic_result():

    items = [
        make_awareness(),
        make_awareness(
            item_id="a2",
            claims=["c2"],
        ),
    ]

    assert (
        deduplicate_awareness(items)
        == deduplicate_awareness(items)
    )


def test_awareness_idempotence():

    items = [
        make_awareness(),
        make_awareness(item_id="a2"),
    ]

    result = deduplicate_awareness(items)

    assert deduplicate_awareness(result) == result


def test_recommendation_idempotence():

    items = [
        make_recommendation(),
        make_recommendation(item_id="r2"),
    ]

    result = deduplicate_recommendations(items)

    assert (
        deduplicate_recommendations(result)
        == result
    )

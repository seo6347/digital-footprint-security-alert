"""Tests for DFSA v0.3 security recommendations."""

from pathlib import Path

import pytest

from dfsa.contracts.v03.analysis import AnalysisRequest
from dfsa.contracts.v03.result import DFSAResult

from dfsa.modules.risk.rules_v03 import (
    RULES,
    RuleMatch,
    match_rules,
)

from dfsa.modules.risk.recommendations_v03 import (
    RECOMMENDATION_TEMPLATES,
    build_security_recommendations,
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


def test_recommendation_count(full_context):
    results = build_security_recommendations(
        match_rules(full_context)
    )

    assert len(results) == 7


def test_template_coverage():
    assert {
        rule.category for rule in RULES
    } == set(RECOMMENDATION_TEMPLATES)


@pytest.mark.parametrize(
    "rule",
    RULES,
    ids=lambda rule: rule.rule_id,
)
def test_each_rule_template(rule):
    match = RuleMatch(
        rule_id=rule.rule_id,
        category=rule.category,
        claim_ids=("claim_test",),
        relation_ids=(),
    )

    results = build_security_recommendations(
        [match]
    )

    assert len(results) == 2

    result = results[0]

    assert result.title
    assert result.description
    assert result.audience == "personalized"
    assert result.claim_ids == ["claim_test"]


def test_unique_recommendation_ids(full_context):
    results = build_security_recommendations(
        match_rules(full_context)
    )

    ids = [
        result.recommendation_id
        for result in results
    ]

    assert len(ids) == len(set(ids))


def test_preserve_references(full_context):
    matches = match_rules(full_context)

    results = build_security_recommendations(
        matches
    )

    personalized = [
        result for result in results
        if result.audience == "personalized"
    ]

    for match, result in zip(
        matches, personalized, strict=True
    ):
        assert result.claim_ids == list(
            match.claim_ids
        )

        assert result.relation_ids == list(
            match.relation_ids
        )


def test_personalized_count(full_context):
    results = build_security_recommendations(
        match_rules(full_context)
    )

    assert sum(
        result.audience == "personalized"
        for result in results
    ) == 6


def test_general_recommendation(full_context):
    results = build_security_recommendations(
        match_rules(full_context)
    )

    general = [
        result for result in results
        if result.audience == "general"
    ]

    assert len(general) == 1
    assert general[0].claim_ids == []
    assert general[0].relation_ids == []


def test_relation_only_recommendation(
    relations_context,
):
    results = build_security_recommendations(
        match_rules(relations_context)
    )

    assert len(results) == 2
    assert results[0].audience == "personalized"
    assert results[0].claim_ids == []
    assert results[0].relation_ids == ["rel_member"]


def test_organization_only_general(
    organization_context,
):
    results = build_security_recommendations(
        match_rules(organization_context)
    )

    assert len(results) == 1
    assert results[0].audience == "general"
    assert results[0].claim_ids == []
    assert results[0].relation_ids == []


def test_empty_matches():
    results = build_security_recommendations([])

    assert len(results) == 1
    assert results[0].audience == "general"


def test_deterministic_recommendations(full_context):
    matches = match_rules(full_context)

    first = build_security_recommendations(matches)
    second = build_security_recommendations(matches)

    assert first == second


def test_input_not_modified(full_context):
    matches = match_rules(full_context)
    before = matches.copy()

    build_security_recommendations(matches)

    assert matches == before

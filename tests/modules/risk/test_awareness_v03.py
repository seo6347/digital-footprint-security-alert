"""Tests for DFSA v0.3 security risk awareness."""

from pathlib import Path

import pytest

from dfsa.contracts.v03.analysis import AnalysisRequest
from dfsa.contracts.v03.result import DFSAResult

from dfsa.modules.risk.rules_v03 import (
    RULES,
    RuleMatch,
    match_rules,
)

from dfsa.modules.risk.awareness_v03 import (
    AWARENESS_TEMPLATES,
    build_security_risk_awareness,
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


def test_awareness_count(full_context):
    matches = match_rules(full_context)
    results = build_security_risk_awareness(matches)

    assert len(results) == 6


def test_template_coverage():
    assert {
        rule.category for rule in RULES
    } == set(AWARENESS_TEMPLATES)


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

    results = build_security_risk_awareness([match])

    assert len(results) == 1

    result = results[0]

    assert result.title
    assert result.explanation
    assert result.safety_checks
    assert result.audience == "personalized"
    assert result.claim_ids == ["claim_test"]


def test_unique_awareness_ids(full_context):
    results = build_security_risk_awareness(
        match_rules(full_context)
    )

    ids = [
        result.awareness_id
        for result in results
    ]

    assert len(ids) == len(set(ids))


def test_preserve_references(full_context):
    matches = match_rules(full_context)

    results = build_security_risk_awareness(matches)

    for match, result in zip(
        matches, results, strict=True
    ):
        assert result.claim_ids == list(
            match.claim_ids
        )

        assert result.relation_ids == list(
            match.relation_ids
        )


def test_personalized_audience(full_context):
    results = build_security_risk_awareness(
        match_rules(full_context)
    )

    assert all(
        result.audience == "personalized"
        for result in results
    )


def test_relation_only_awareness(relations_context):
    results = build_security_risk_awareness(
        match_rules(relations_context)
    )

    assert len(results) == 1
    assert results[0].claim_ids == []
    assert results[0].relation_ids == ["rel_member"]


def test_organization_only_no_awareness(
    organization_context,
):
    results = build_security_risk_awareness(
        match_rules(organization_context)
    )

    assert results == []


def test_empty_matches():
    assert build_security_risk_awareness([]) == []


def test_temporal_explanation(full_context):
    results = build_security_risk_awareness(
        match_rules(full_context)
    )

    temporal = next(
        result for result in results
        if result.awareness_id == "awareness_R08"
    )

    assert "Historical records" in temporal.explanation

    assert "do not establish current" in (
        temporal.explanation
    )


def test_deterministic_awareness(full_context):
    matches = match_rules(full_context)

    first = build_security_risk_awareness(matches)
    second = build_security_risk_awareness(matches)

    assert first == second


def test_template_not_modified(full_context):
    matches = match_rules(full_context)

    results = build_security_risk_awareness(matches)

    results[0].safety_checks.append("Temporary check")

    rebuilt = build_security_risk_awareness(matches)

    assert "Temporary check" not in (
        rebuilt[0].safety_checks
    )

"""Tests for semantic security consolidation."""

import pytest

from dfsa.modules.risk.semantic_merge_v03 import (
    FACTS,
    ACTIONS,
    RULE_SEMANTICS,
    consolidate_semantics,
)


def test_rule_count():
    assert len(RULE_SEMANTICS) == 14


@pytest.mark.parametrize(
    "rule_id",
    list(RULE_SEMANTICS),
)
def test_semantic_references(rule_id):

    rule = RULE_SEMANTICS[rule_id]

    assert rule.facts
    assert rule.actions

    assert set(rule.facts) <= FACTS.keys()
    assert set(rule.actions) <= ACTIONS.keys()


def test_request_verification_deduplication():

    result = consolidate_semantics(
        ("R01", "R03", "CR02")
    )

    assert result.safety_checks.count(
        ACTIONS["verify_request"]
    ) == 1


def test_historical_deduplication():

    result = consolidate_semantics(
        ("R06", "R08", "CR04")
    )

    assert result.explanation.count(
        FACTS["historical"]
    ) == 1


def test_combined_disclosure():

    result = consolidate_semantics(
        ("R01", "R02", "CR01")
    )

    assert FACTS["combined_disclosure"] in (
        result.explanation
    )

    assert ACTIONS["minimize_disclosure"] in (
        result.safety_checks
    )


def test_no_unmatched_combined_disclosure():

    result = consolidate_semantics(
        ("R01", "R03")
    )

    assert FACTS["combined_disclosure"] not in (
        result.explanation
    )


def test_historical_without_future():

    result = consolidate_semantics(
        ("CR04",)
    )

    assert FACTS["historical"] in result.explanation
    assert FACTS["future"] not in result.explanation


def test_future_without_historical():

    result = consolidate_semantics(
        ("CR05",)
    )

    assert FACTS["future"] in result.explanation
    assert FACTS["historical"] not in result.explanation


def test_mixed_temporal_context():

    result = consolidate_semantics(
        ("CR04", "CR05", "CR06")
    )

    for key in (
        "historical",
        "future",
        "uncertain",
    ):
        assert FACTS[key] in result.explanation


def test_uncertain_without_future():

    result = consolidate_semantics(
        ("CR06",)
    )

    assert FACTS["uncertain"] in result.explanation
    assert FACTS["future"] not in result.explanation


def test_preserve_unique_password_advice():

    result = consolidate_semantics(
        ("R07", "CR07")
    )

    assert "unique passwords" in result.description


def test_preserve_reporting_advice():

    result = consolidate_semantics(
        ("R01", "R02", "CR01", "CR02")
    )

    assert ACTIONS["report"] in result.safety_checks


def test_preserve_account_access_advice():

    result = consolidate_semantics(
        ("R07", "CR07")
    )

    assert ACTIONS["official_account"] in (
        result.safety_checks
    )


def test_preserve_temporal_privacy():

    result = consolidate_semantics(
        ("R06", "R08", "CR04")
    )

    assert ACTIONS["limit_schedule"] in (
        result.safety_checks
    )


def test_duplicate_rule_ids():

    first = consolidate_semantics(
        ("R01", "R01", "CR01")
    )

    second = consolidate_semantics(
        ("R01", "CR01")
    )

    assert first == second


def test_no_duplicate_checks():

    result = consolidate_semantics(
        tuple(RULE_SEMANTICS)
    )

    assert len(result.safety_checks) == len(
        set(result.safety_checks)
    )


def test_deterministic_result():

    rules = ("R01", "R02", "CR01")

    assert (
        consolidate_semantics(rules)
        == consolidate_semantics(rules)
    )


def test_empty_rules():

    with pytest.raises(ValueError):
        consolidate_semantics(())


def test_unknown_rule():

    with pytest.raises(KeyError):
        consolidate_semantics(
            ("UNKNOWN_RULE",)
        )

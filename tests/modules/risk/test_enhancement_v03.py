"""Integration tests for context-aware analysis enhancement."""

from pathlib import Path
from datetime import timezone

import pytest

from dfsa.contracts.v03.analysis import AnalysisRequest
from dfsa.contracts.v03.common import Status

from dfsa.modules.risk import analysis_v03

from dfsa.modules.risk.analysis_v03 import (
    run_analysis,
    run_baseline_analysis,
)

from dfsa.modules.risk.enhancement_v03 import (
    get_reference_date,
    enhance_security_outputs,
)

from dfsa.modules.risk.evidence_v03 import resolve_evidence


FIXTURES = (
    Path(__file__).resolve().parents[2]
    / "fixtures"
    / "v03"
)


@pytest.fixture
def full_request():
    return AnalysisRequest.model_validate_json(
        (FIXTURES / "st4_analysis_request.json")
        .read_text(encoding="utf-8")
    )


@pytest.fixture
def baseline(full_request):
    return run_baseline_analysis(full_request)


@pytest.fixture
def enhanced(full_request):
    return run_analysis(full_request)


def collect_refs(items, field):
    return {
        ref
        for item in items
        for ref in getattr(item, field)
    }


def test_reference_date(full_request):

    expected = max(
        item.captured_at.astimezone(timezone.utc)
        for item in full_request.snapshots
    ).date()

    assert get_reference_date(full_request) == expected


def test_success(enhanced):

    assert enhanced.status == Status.SUCCESS
    assert enhanced.errors == []


def test_contract(full_request, enhanced):

    enhanced.validate_against(full_request)


def test_preserve_profile(baseline, enhanced):

    assert enhanced.personal_profile == (
        baseline.personal_profile
    )


def test_preserve_organization(baseline, enhanced):

    assert enhanced.organization_context == (
        baseline.organization_context
    )


def test_preserve_graph(baseline, enhanced):

    assert enhanced.relationship_graph == (
        baseline.relationship_graph
    )


def test_context_group_exists(enhanced):

    assert "awareness_G01" in {
        item.awareness_id
        for item in enhanced.security_risk_awareness
    }


def test_preserve_interest_rule(enhanced):

    assert "awareness_R05" in {
        item.awareness_id
        for item in enhanced.security_risk_awareness
    }


def test_preserve_general_recommendation(
    baseline,
    enhanced,
):

    old = [
        item
        for item in baseline.security_recommendations
        if item.audience == "general"
    ]

    new = [
        item
        for item in enhanced.security_recommendations
        if item.audience == "general"
    ]

    assert old == new


@pytest.mark.parametrize(
    "field",
    ["claim_ids", "relation_ids"],
)
def test_awareness_reference_coverage(
    baseline,
    enhanced,
    field,
):

    assert collect_refs(
        baseline.security_risk_awareness,
        field,
    ) <= collect_refs(
        enhanced.security_risk_awareness,
        field,
    )


@pytest.mark.parametrize(
    "field",
    ["claim_ids", "relation_ids"],
)
def test_recommendation_reference_coverage(
    baseline,
    enhanced,
    field,
):

    assert collect_refs(
        baseline.security_recommendations,
        field,
    ) <= collect_refs(
        enhanced.security_recommendations,
        field,
    )


def test_evidence_resolution(
    full_request,
    enhanced,
):

    outputs = (
        enhanced.security_risk_awareness
        + enhanced.security_recommendations
    )

    for item in outputs:

        if item.audience == "general":
            continue

        result = resolve_evidence(
            full_request,
            tuple(item.claim_ids),
            tuple(item.relation_ids),
        )

        assert result.evidence


def test_awareness_recommendation_pairing(enhanced):

    recommendations = {
        item.recommendation_id: item
        for item in enhanced.security_recommendations
    }

    for item in enhanced.security_risk_awareness:

        suffix = item.awareness_id.removeprefix(
            "awareness_"
        )

        recommendation = recommendations[
            f"rec_{suffix}"
        ]

        assert item.claim_ids == (
            recommendation.claim_ids
        )

        assert item.relation_ids == (
            recommendation.relation_ids
        )


def test_deterministic_response(full_request):

    assert (
        run_analysis(full_request).model_dump()
        == run_analysis(full_request).model_dump()
    )


def test_input_not_modified(full_request):

    before = full_request.model_dump()

    run_analysis(full_request)

    assert full_request.model_dump() == before


def test_baseline_not_modified(
    full_request,
    baseline,
):

    before = baseline.model_dump()

    enhance_security_outputs(
        full_request,
        baseline,
    )

    assert baseline.model_dump() == before


def test_fallback_on_exception(
    full_request,
    baseline,
    monkeypatch,
):

    def fail(*args, **kwargs):
        raise RuntimeError("SYNTHETIC_PRIVATE_VALUE")

    monkeypatch.setattr(
        analysis_v03,
        "enhance_security_outputs",
        fail,
    )

    response = run_analysis(full_request)

    assert response.status == Status.PARTIAL_SUCCESS

    assert response.security_risk_awareness == (
        baseline.security_risk_awareness
    )

    assert response.security_recommendations == (
        baseline.security_recommendations
    )

    assert response.personal_profile == (
        baseline.personal_profile
    )

    assert response.organization_context == (
        baseline.organization_context
    )

    assert response.relationship_graph == (
        baseline.relationship_graph
    )

    assert response.errors[-1].code == (
        "CONTEXT_ENHANCEMENT_ERROR"
    )

    assert "SYNTHETIC_PRIVATE_VALUE" not in (
        response.model_dump_json()
    )

    response.validate_against(full_request)


def test_fallback_on_invalid_reference(
    full_request,
    baseline,
    monkeypatch,
):

    def invalid(*args, **kwargs):

        response = baseline.model_copy(deep=True)

        response.security_risk_awareness[0].claim_ids.append(
            "claim_nonexistent"
        )

        return response

    monkeypatch.setattr(
        analysis_v03,
        "enhance_security_outputs",
        invalid,
    )

    response = run_analysis(full_request)

    assert response.status == Status.PARTIAL_SUCCESS

    assert response.security_risk_awareness == (
        baseline.security_risk_awareness
    )

    assert response.security_recommendations == (
        baseline.security_recommendations
    )

    response.validate_against(full_request)

def test_semantic_group_checks(enhanced):

    group = next(
        item
        for item in enhanced.security_risk_awareness
        if item.awareness_id == "awareness_G01"
    )

    assert len(group.safety_checks) == 4

    assert len(group.safety_checks) == len(
        set(group.safety_checks)
    )


def test_semantic_temporal_group(enhanced):

    group = next(
        item
        for item in enhanced.security_risk_awareness
        if item.awareness_id == "awareness_G03"
    )

    assert group.explanation.count(
        "Historical records do not establish"
    ) == 1

    assert "Future-dated activity records" not in (
        group.explanation
    )


def test_semantic_output_compactness(
    baseline,
    enhanced,
):

    def text_length(response):

        return sum(
            len(item.title)
            + len(item.explanation)
            + sum(map(len, item.safety_checks))
            for item in response.security_risk_awareness
        ) + sum(
            len(item.title)
            + len(item.description)
            for item in response.security_recommendations
        )

    # Compare against the previous enhanced output
    # measured using the same ST4 fixture.
    assert text_length(enhanced) < 3599

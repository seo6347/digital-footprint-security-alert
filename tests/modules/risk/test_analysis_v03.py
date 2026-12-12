"""Integration tests for DFSA v0.3 Module C."""

from pathlib import Path

import pytest

from dfsa.contracts.v03.analysis import AnalysisRequest
from dfsa.contracts.v03.common import Status
from dfsa.contracts.v03.result import DFSAResult

from dfsa.modules.risk import analysis_v03
from dfsa.modules.risk.analysis_v03 import run_analysis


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
def relations_request():
    return AnalysisRequest.model_validate_json(
        (FIXTURES / "analysis_relations_only.json")
        .read_text(encoding="utf-8")
    )


@pytest.fixture
def organization_request():
    result = DFSAResult.model_validate_json(
        (FIXTURES / "direct_organization_only.json")
        .read_text(encoding="utf-8")
    )

    return AnalysisRequest(
        schema_version=result.schema_version,
        request_id=result.request_id,
        subject=result.subject,
        approval=result.approval,
        sources=result.exploration.sources,
        snapshots=result.exploration.snapshots,
        context=result.context,
    )


def test_success_status(full_request):
    response = run_analysis(full_request)

    assert response.status == Status.SUCCESS
    assert response.errors == []


def test_preserve_request_metadata(full_request):
    response = run_analysis(full_request)

    assert response.schema_version == (
        full_request.schema_version
    )
    assert response.request_id == (
        full_request.request_id
    )


def test_complete_output(full_request):
    response = analysis_v03.run_baseline_analysis(
        full_request
    )
    assert len(
        response.personal_profile.claim_ids
    ) == 10

    assert len(
        response.organization_context.claim_ids
    ) == 6

    assert len(
        response.relationship_graph.nodes
    ) == 7

    assert len(
        response.relationship_graph.edges
    ) == 6

    assert len(
        response.security_risk_awareness
    ) == 6

    assert len(
        response.security_recommendations
    ) == 7


def test_contract_validation(full_request):
    response = run_analysis(full_request)

    response.validate_against(full_request)


def test_relations_only(relations_request):
    response = run_analysis(relations_request)

    assert response.status == Status.SUCCESS
    assert response.personal_profile is not None
    assert response.personal_profile.claim_ids == []
    assert len(response.relationship_graph.edges) == 2
    assert len(response.security_risk_awareness) == 1
    assert len(response.security_recommendations) == 2

    response.validate_against(relations_request)


def test_organization_only(organization_request):
    response = run_analysis(organization_request)

    assert response.status == Status.SUCCESS
    assert response.personal_profile is None
    assert response.organization_context is not None
    assert response.security_risk_awareness == []

    assert len(
        response.security_recommendations
    ) == 1

    assert (
        response.security_recommendations[0].audience
        == "general"
    )

    response.validate_against(organization_request)


def test_organization_graph_no_subject(
    organization_request,
):
    response = run_analysis(organization_request)

    subject_id = (
        organization_request.subject.subject_id
    )

    assert subject_id not in {
        node.entity_id
        for node in response.relationship_graph.nodes
    }


def test_awareness_recommendation_consistency(
    full_request,
):
    response = run_analysis(full_request)

    personalized = {
        item.recommendation_id: item
        for item in response.security_recommendations
        if item.audience == "personalized"
    }

    for awareness in response.security_risk_awareness:

        rule_id = awareness.awareness_id.removeprefix(
            "awareness_"
        )

        recommendation = personalized[
            f"rec_{rule_id}"
        ]

        assert awareness.claim_ids == (
            recommendation.claim_ids
        )

        assert awareness.relation_ids == (
            recommendation.relation_ids
        )


def test_deterministic_response(full_request):
    first = run_analysis(full_request)
    second = run_analysis(full_request)

    assert first.model_dump() == second.model_dump()


def test_input_not_modified(full_request):
    before = full_request.model_dump()

    run_analysis(full_request)

    assert full_request.model_dump() == before


def raise_error(*args, **kwargs):
    raise RuntimeError("Synthetic test error")


@pytest.mark.parametrize(
    "function_name,error_code",
    [
        (
            "build_personal_profile",
            "PROFILE_GENERATION_ERROR",
        ),
        (
            "build_organization_context",
            "ORGANIZATION_GENERATION_ERROR",
        ),
        (
            "build_relationship_graph",
            "GRAPH_GENERATION_ERROR",
        ),
        (
            "match_rules",
            "RULE_MATCHING_ERROR",
        ),
        (
            "build_security_risk_awareness",
            "AWARENESS_GENERATION_ERROR",
        ),
        (
            "build_security_recommendations",
            "RECOMMENDATION_GENERATION_ERROR",
        ),
    ],
)
def test_partial_success(
    full_request,
    monkeypatch,
    function_name,
    error_code,
):
    monkeypatch.setattr(
        analysis_v03,
        function_name,
        raise_error,
    )

    response = run_analysis(full_request)

    assert response.status == Status.PARTIAL_SUCCESS

    assert error_code in {
        error.code for error in response.errors
    }

    response.validate_against(full_request)


def test_failed_status(full_request, monkeypatch):

    functions = [
        "build_personal_profile",
        "build_organization_context",
        "build_relationship_graph",
        "match_rules",
        "build_security_risk_awareness",
        "build_security_recommendations",
    ]

    for function_name in functions:
        monkeypatch.setattr(
            analysis_v03,
            function_name,
            raise_error,
        )

    response = run_analysis(full_request)

    assert response.status == Status.FAILED
    assert len(response.errors) == 6

    assert response.personal_profile is None
    assert response.organization_context is None
    assert response.relationship_graph.edges == []
    assert response.security_risk_awareness == []
    assert response.security_recommendations == []

    response.validate_against(full_request)


def test_limited_status(full_request, monkeypatch):

    monkeypatch.setattr(
        analysis_v03,
        "build_personal_profile",
        lambda context: None,
    )

    monkeypatch.setattr(
        analysis_v03,
        "build_organization_context",
        lambda context: None,
    )

    monkeypatch.setattr(
        analysis_v03,
        "build_relationship_graph",
        lambda context: analysis_v03.RelationshipGraph(),
    )

    monkeypatch.setattr(
        analysis_v03,
        "match_rules",
        lambda context: [],
    )

    monkeypatch.setattr(
        analysis_v03,
        "build_security_recommendations",
        lambda matches: [],
    )

    response = run_analysis(full_request)

    assert response.status == Status.LIMITED
    assert response.errors == []


def test_error_message_sanitization(
    full_request,
    monkeypatch,
):
    def sensitive_error(*args, **kwargs):
        raise RuntimeError("SYNTHETIC_PRIVATE_VALUE")

    monkeypatch.setattr(
        analysis_v03,
        "build_personal_profile",
        sensitive_error,
    )

    response = run_analysis(full_request)

    assert (
        "SYNTHETIC_PRIVATE_VALUE"
        not in response.model_dump_json()
    )

    assert all(
        error.stage == "analysis"
        for error in response.errors
    )


def test_invalid_reference_rejected(
    full_request,
    monkeypatch,
):
    original = analysis_v03.build_personal_profile

    def invalid_profile(context):
        profile = original(context)
        profile.claim_ids.append("claim_nonexistent")
        return profile

    monkeypatch.setattr(
        analysis_v03,
        "build_personal_profile",
        invalid_profile,
    )

    response = run_analysis(full_request)

    assert response.status == Status.FAILED
    assert response.personal_profile is None

    assert "ANALYSIS_VALIDATION_ERROR" in {
        error.code for error in response.errors
    }

    response.validate_against(full_request)

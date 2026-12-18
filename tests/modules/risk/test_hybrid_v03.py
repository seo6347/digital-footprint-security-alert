"""Integration tests for grounded hybrid analysis."""

from pathlib import Path
from unittest.mock import Mock

import pytest

import dfsa.modules.risk.analysis_v03 as analysis_module

from dfsa.contracts.v03.analysis import AnalysisRequest

from dfsa.contracts.v03.common import Status

from dfsa.modules.risk.analysis_v03 import run_analysis

from dfsa.modules.risk.hybrid_v03 import run_hybrid_analysis

from dfsa.modules.risk.llm_adapter_v03 import (
    FactChatAdapter,
    LLMTimeoutError,
    LLMAuthenticationError,
    LLMRequestError,
    LLMResponseError,
    LLMConfigurationError,
)

from dfsa.modules.risk.llm_contracts_v03 import LLMResponse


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
def baseline(analysis_request):

    return run_analysis(
        analysis_request,
        use_llm=False,
    )


class SuccessAdapter:

    def generate(
        self,
        request,
        system_prompt,
    ):

        items = []

        for item in request.items:

            if item.output_type == "awareness":

                items.append({
                    "output_id": item.output_id,
                    "output_type": "awareness",
                    "title": "개인화된 공개 정보 점검",
                    "explanation": (
                        "[[F1]]의 공개 범위를 확인하세요."
                    ),
                    "safety_checks": [
                        "공개 정보의 정확성을 검토하세요."
                    ],
                    "fact_refs": ["F1"],
                })

            else:

                items.append({
                    "output_id": item.output_id,
                    "output_type": "recommendation",
                    "title": "개인화된 보안 권고",
                    "description": (
                        "[[F1]]의 공개 필요성을 점검하세요."
                    ),
                    "fact_refs": ["F1"],
                })

        return LLMResponse.model_validate({
            "items": items,
        })


@pytest.fixture
def hybrid_response(
    analysis_request,
    baseline,
):

    return run_hybrid_analysis(
        analysis_request,
        baseline,
        adapter=SuccessAdapter(),
    )


def test_hybrid_success(
    baseline,
    hybrid_response,
):

    assert hybrid_response.status == Status.SUCCESS

    assert hybrid_response != baseline


def test_preserve_metadata(
    baseline,
    hybrid_response,
):

    assert (
        hybrid_response.request_id
        == baseline.request_id
    )

    assert (
        hybrid_response.schema_version
        == baseline.schema_version
    )


def test_preserve_personal_profile(
    baseline,
    hybrid_response,
):

    assert (
        hybrid_response.personal_profile
        == baseline.personal_profile
    )


def test_preserve_organization(
    baseline,
    hybrid_response,
):

    assert (
        hybrid_response.organization_context
        == baseline.organization_context
    )


def test_preserve_graph(
    baseline,
    hybrid_response,
):

    assert (
        hybrid_response.relationship_graph
        == baseline.relationship_graph
    )


def test_preserve_output_counts(
    baseline,
    hybrid_response,
):

    assert (
        len(hybrid_response.security_risk_awareness)
        == len(baseline.security_risk_awareness)
    )

    assert (
        len(hybrid_response.security_recommendations)
        == len(baseline.security_recommendations)
    )


def test_preserve_awareness_references(
    baseline,
    hybrid_response,
):

    for original, result in zip(
        baseline.security_risk_awareness,
        hybrid_response.security_risk_awareness,
        strict=True,
    ):

        assert original.awareness_id == result.awareness_id
        assert original.claim_ids == result.claim_ids
        assert original.relation_ids == result.relation_ids
        assert original.audience == result.audience


def test_preserve_recommendation_references(
    baseline,
    hybrid_response,
):

    for original, result in zip(
        baseline.security_recommendations,
        hybrid_response.security_recommendations,
        strict=True,
    ):

        assert (
            original.recommendation_id
            == result.recommendation_id
        )

        assert original.claim_ids == result.claim_ids
        assert original.relation_ids == result.relation_ids
        assert original.audience == result.audience


def test_general_recommendations_preserved(
    baseline,
    hybrid_response,
):

    original = [
        item
        for item in baseline.security_recommendations
        if item.audience == "general"
    ]

    result = [
        item
        for item in hybrid_response.security_recommendations
        if item.audience == "general"
    ]

    assert original == result


def test_no_unresolved_tokens(hybrid_response):

    serialized = hybrid_response.model_dump_json()

    assert "[[" not in serialized
    assert "]]" not in serialized


def test_verified_value_rendered(hybrid_response):

    awareness = next(
        item
        for item in hybrid_response.security_risk_awareness
        if item.awareness_id == "awareness_R05"
    )

    assert (
        "programming languages"
        in awareness.explanation
    )


def test_contract_validation(
    analysis_request,
    hybrid_response,
):

    hybrid_response.validate_against(
        analysis_request,
    )


@pytest.mark.parametrize(
    "error_type",
    [
        LLMTimeoutError,
        LLMAuthenticationError,
        LLMRequestError,
        LLMResponseError,
        LLMConfigurationError,
    ],
)
def test_api_failure_fallback(
    analysis_request,
    baseline,
    error_type,
):

    adapter = Mock()

    adapter.generate.side_effect = error_type(
        "Simulated failure."
    )

    result = run_hybrid_analysis(
        analysis_request,
        baseline,
        adapter=adapter,
    )

    assert result == baseline
    assert result.status == baseline.status
    assert result.errors == baseline.errors


def test_invalid_reference_fallback(
    analysis_request,
    baseline,
):

    class InvalidReferenceAdapter(SuccessAdapter):

        def generate(
            self,
            request,
            system_prompt,
        ):

            response = super().generate(
                request,
                system_prompt,
            )

            data = response.model_dump()

            data["items"][0]["explanation"] = (
                "[[F999]]을 확인하세요."
            )

            data["items"][0]["fact_refs"] = [
                "F999"
            ]

            return LLMResponse.model_validate(data)

    result = run_hybrid_analysis(
        analysis_request,
        baseline,
        adapter=InvalidReferenceAdapter(),
    )

    assert result == baseline


def test_current_state_error_fallback(
    analysis_request,
    baseline,
):

    class InvalidTemporalAdapter(SuccessAdapter):

        def generate(
            self,
            request,
            system_prompt,
        ):

            response = super().generate(
                request,
                system_prompt,
            )

            data = response.model_dump()

            for item in data["items"]:

                if item["output_id"] == "awareness_G01":

                    item["explanation"] = (
                        "현재 역할로 기록된 정보[[F2]]가 있습니다."
                    )

                    item["fact_refs"] = ["F2"]

            return LLMResponse.model_validate(data)

    result = run_hybrid_analysis(
        analysis_request,
        baseline,
        adapter=InvalidTemporalAdapter(),
    )

    assert result == baseline


def test_empty_personalization_skips_llm(
    analysis_request,
    baseline,
):

    response = baseline.model_copy(
        update={
            "security_risk_awareness": [],
            "security_recommendations": [],
        }
    )

    adapter = Mock()

    result = run_hybrid_analysis(
        analysis_request,
        response,
        adapter=adapter,
    )

    assert result == response

    adapter.generate.assert_not_called()


def test_original_request_not_modified(
    analysis_request,
    baseline,
):

    before = analysis_request.model_dump()

    run_hybrid_analysis(
        analysis_request,
        baseline,
        adapter=SuccessAdapter(),
    )

    assert analysis_request.model_dump() == before


def test_baseline_not_modified(
    analysis_request,
    baseline,
):

    before = baseline.model_dump()

    run_hybrid_analysis(
        analysis_request,
        baseline,
        adapter=SuccessAdapter(),
    )

    assert baseline.model_dump() == before


def test_default_mode_does_not_call_llm(
    analysis_request,
    monkeypatch,
):

    hybrid = Mock(
        side_effect=AssertionError(
            "LLM must not be called."
        )
    )

    monkeypatch.setattr(
        analysis_module,
        "run_hybrid_analysis",
        hybrid,
    )

    response = run_analysis(
        analysis_request,
    )

    assert response.status == Status.SUCCESS

    hybrid.assert_not_called()


def test_explicit_rule_only_mode(
    analysis_request,
    monkeypatch,
):

    hybrid = Mock(
        side_effect=AssertionError(
            "LLM must not be called."
        )
    )

    monkeypatch.setattr(
        analysis_module,
        "run_hybrid_analysis",
        hybrid,
    )

    response = run_analysis(
        analysis_request,
        use_llm=False,
    )

    assert response.status == Status.SUCCESS

    hybrid.assert_not_called()


def test_explicit_hybrid_mode(
    analysis_request,
    baseline,
    monkeypatch,
):

    monkeypatch.setattr(
        FactChatAdapter,
        "from_env",
        classmethod(
            lambda cls: SuccessAdapter()
        ),
    )

    response = run_analysis(
        analysis_request,
        use_llm=True,
    )

    assert response.status == Status.SUCCESS

    assert response != baseline


def test_hybrid_configuration_failure(
    analysis_request,
    baseline,
    monkeypatch,
):

    def fail_configuration(cls):

        raise LLMConfigurationError(
            "Missing API key."
        )

    monkeypatch.setattr(
        FactChatAdapter,
        "from_env",
        classmethod(fail_configuration),
    )

    result = run_analysis(
        analysis_request,
        use_llm=True,
    )

    assert result == baseline

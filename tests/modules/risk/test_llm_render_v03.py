"""Tests for verified fact token rendering."""

from dataclasses import replace
from pathlib import Path

import pytest

from dfsa.contracts.v03.analysis import AnalysisRequest

from dfsa.modules.risk.analysis_v03 import run_analysis

from dfsa.modules.risk.llm_input_v03 import (
    FactBinding,
    build_llm_input,
)

from dfsa.modules.risk.llm_contracts_v03 import LLMResponse

from dfsa.modules.risk.llm_render_v03 import (
    render_fact,
    render_text,
    render_personalized_response,
    LLMRenderError,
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
def baseline(analysis_request):

    return run_analysis(
        analysis_request,
        use_llm=False,
    )


@pytest.fixture
def prepared(analysis_request, baseline):

    result = build_llm_input(
        analysis_request,
        baseline,
    )

    assert result is not None

    return result


@pytest.fixture
def binding():

    return FactBinding(
        fact_ref="F1",
        kind="claim",
        original_id="claim_example",
        value="programming languages",
        category="interest",
    )


@pytest.fixture
def generated(prepared):

    items = []

    for original in prepared.request.items:

        if original.output_type == "awareness":

            items.append({
                "output_id": original.output_id,
                "output_type": "awareness",
                "title": "개인화된 공개 정보 점검",
                "explanation": (
                    "[[F1]]의 공개 범위를 확인하세요."
                ),
                "safety_checks": [
                    "공개 정보의 정확성을 점검하세요."
                ],
                "fact_refs": ["F1"],
            })

        else:

            items.append({
                "output_id": original.output_id,
                "output_type": "recommendation",
                "title": "개인화 대응 권고",
                "description": (
                    "[[F1]]의 공개 필요성을 확인하세요."
                ),
                "fact_refs": ["F1"],
            })

    return LLMResponse.model_validate({
        "items": items,
    })


@pytest.fixture
def rendered(
    analysis_request,
    baseline,
    prepared,
    generated,
):

    return render_personalized_response(
        analysis_request,
        baseline,
        prepared,
        generated,
    )


def test_render_claim(binding):

    assert render_fact(binding) == (
        "‘programming languages’"
    )


def test_render_relation(binding):

    relation = replace(
        binding,
        kind="relation",
        category="INTERESTED_IN",
        original_id="relation_example",
    )

    assert render_fact(relation) == (
        "‘programming languages’"
    )


def test_render_name(binding):

    name = replace(
        binding,
        category="identity",
        subtype="name",
        value="Alex Kim",
    )

    assert render_fact(name) == "본인 이름"


def test_render_contact(binding):

    contact = replace(
        binding,
        category="contact",
        subtype="email",
        value="Alex+lab@example.org",
    )

    assert render_fact(contact) == "공개 이메일 주소"


def test_render_account(binding):

    account = replace(
        binding,
        category="account",
        value="example_account",
    )

    assert render_fact(account) == "공개 계정 정보"


def test_render_historical_period(binding):

    historical = replace(
        binding,
        value="Research assistant",
        temporal_state="historical",
        temporal_kind="period",
        temporal_start="2021",
        temporal_end="2022",
    )

    assert render_fact(historical) == (
        "‘Research assistant’(2021~2022년)"
    )


def test_render_event_year(binding):

    event = replace(
        binding,
        value="systems workshop",
        temporal_kind="event",
        temporal_state="historical",
        temporal_start="2024",
    )

    assert render_fact(event) == (
        "‘systems workshop’(2024년)"
    )


def test_render_event_month(binding):

    event = replace(
        binding,
        temporal_kind="event",
        temporal_start="2024-05",
    )

    assert "(2024년 5월)" in render_fact(event)


def test_render_exact_date(binding):

    event = replace(
        binding,
        temporal_kind="event",
        temporal_start="2024-05-12",
    )

    assert "(2024년 5월 12일)" in render_fact(event)


def test_render_open_period(binding):

    period = replace(
        binding,
        temporal_kind="period",
        temporal_start="2024",
        temporal_end=None,
    )

    assert render_fact(period).endswith(
        "(2024년, 종료 시점 미확인)"
    )


def test_render_text(binding):

    result = render_text(
        "[[F1]]의 공개 범위를 확인하세요.",
        {"F1": binding},
    )

    assert result == (
        "‘programming languages’의 공개 범위를 확인하세요."
    )


def test_unknown_token(binding):

    with pytest.raises(LLMRenderError):

        render_text(
            "[[F999]]을 확인하세요.",
            {"F1": binding},
        )


def test_malformed_token(binding):

    with pytest.raises(LLMRenderError):

        render_text(
            "[[F1]을 확인하세요.",
            {"F1": binding},
        )


def test_duplicate_values(binding):

    duplicate = replace(
        binding,
        fact_ref="F2",
        kind="relation",
        original_id="relation_example",
    )

    with pytest.raises(LLMRenderError):

        render_text(
            "[[F1]]과 [[F2]]를 확인하세요.",
            {
                "F1": binding,
                "F2": duplicate,
            },
        )


@pytest.mark.parametrize(
    "value",
    [
        "",
        "   ",
        "invalid\nvalue",
        "invalid\x00value",
        "[[F2]]",
        "<script>",
        "x" * 1001,
    ],
)
def test_invalid_fact_value(
    binding,
    value,
):

    invalid = replace(
        binding,
        value=value,
    )

    with pytest.raises(LLMRenderError):
        render_fact(invalid)


def test_rendered_values(rendered):

    awareness = next(
        item
        for item in rendered.security_risk_awareness
        if item.awareness_id == "awareness_R05"
    )

    assert (
        "programming languages"
        in awareness.explanation
    )


def test_no_unresolved_tokens(rendered):

    for item in rendered.security_risk_awareness:

        assert "[[" not in item.explanation
        assert "]]" not in item.explanation

    for item in rendered.security_recommendations:

        assert "[[" not in item.description
        assert "]]" not in item.description


def test_preserve_profile_and_graph(
    baseline,
    rendered,
):

    assert (
        baseline.personal_profile
        == rendered.personal_profile
    )

    assert (
        baseline.organization_context
        == rendered.organization_context
    )

    assert (
        baseline.relationship_graph
        == rendered.relationship_graph
    )


def test_preserve_general_recommendations(
    baseline,
    rendered,
):

    original = [
        item
        for item in baseline.security_recommendations
        if item.audience == "general"
    ]

    result = [
        item
        for item in rendered.security_recommendations
        if item.audience == "general"
    ]

    assert original == result


def test_preserve_references(
    baseline,
    rendered,
):

    original_items = [
        *baseline.security_risk_awareness,
        *baseline.security_recommendations,
    ]

    rendered_items = [
        *rendered.security_risk_awareness,
        *rendered.security_recommendations,
    ]

    for original, result in zip(
        original_items,
        rendered_items,
        strict=True,
    ):

        assert original.claim_ids == result.claim_ids
        assert original.relation_ids == result.relation_ids
        assert original.audience == result.audience


def test_tampered_binding_rejected(
    analysis_request,
    baseline,
    prepared,
    generated,
):

    bindings = {
        output_id: dict(values)
        for output_id, values
        in prepared.bindings.items()
    }

    original = bindings["awareness_R05"]["F1"]

    bindings["awareness_R05"]["F1"] = replace(
        original,
        value="unverified fabricated value",
    )

    tampered = replace(
        prepared,
        bindings=bindings,
    )

    with pytest.raises(LLMRenderError):

        render_personalized_response(
            analysis_request,
            baseline,
            tampered,
            generated,
        )


def test_contract_validation(
    rendered,
    analysis_request,
):

    rendered.validate_against(
        analysis_request,
    )


def test_baseline_not_modified(
    analysis_request,
    baseline,
    prepared,
    generated,
):

    before = baseline.model_dump()

    render_personalized_response(
        analysis_request,
        baseline,
        prepared,
        generated,
    )

    assert baseline.model_dump() == before

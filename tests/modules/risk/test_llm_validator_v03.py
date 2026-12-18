"""Tests for grounded LLM output validation."""

from pathlib import Path

import pytest

from dfsa.contracts.v03.analysis import AnalysisRequest

from dfsa.modules.risk.analysis_v03 import run_analysis

from dfsa.modules.risk.llm_input_v03 import build_llm_input

from dfsa.modules.risk.llm_contracts_v03 import LLMResponse

from dfsa.modules.risk.llm_validator_v03 import (
    validate_llm_output,
    LLMValidationError,
)


FIXTURE = (
    Path(__file__).resolve().parents[2]
    / "fixtures"
    / "v03"
    / "st4_analysis_request.json"
)


@pytest.fixture
def prepared():

    request = AnalysisRequest.model_validate_json(
        FIXTURE.read_text(encoding="utf-8")
    )

    response = run_analysis(request)

    result = build_llm_input(
        request,
        response,
    )

    assert result is not None

    return result


@pytest.fixture
def valid_output(prepared):

    items = []

    for original in prepared.request.items:

        if original.output_type == "awareness":

            items.append({
                "output_id": original.output_id,
                "output_type": "awareness",
                "title": "공개 정보 점검",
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
                "title": "공개 정보 관리",
                "description": (
                    "[[F1]]의 공개 필요성을 확인하세요."
                ),
                "fact_refs": ["F1"],
            })

    return LLMResponse.model_validate({
        "items": items,
    })


def replace_item(
    response,
    target_id,
    **changes,
):

    data = response.model_dump()

    for item in data["items"]:

        if item["output_id"] == target_id:
            item.update(changes)

    return LLMResponse.model_validate(data)



def test_valid_output(prepared, valid_output):

    result = validate_llm_output(
        prepared,
        valid_output,
    )

    assert result == valid_output


def test_output_order_restored(
    prepared,
    valid_output,
):

    reversed_output = LLMResponse(
        items=list(
            reversed(valid_output.items)
        ),
    )

    result = validate_llm_output(
        prepared,
        reversed_output,
    )

    assert [
        item.output_id
        for item in result.items
    ] == [
        item.output_id
        for item in prepared.request.items
    ]


def test_missing_output(prepared, valid_output):

    invalid = LLMResponse(
        items=valid_output.items[:-1],
    )

    with pytest.raises(LLMValidationError):
        validate_llm_output(
            prepared,
            invalid,
        )


def test_unknown_output_id(
    prepared,
    valid_output,
):

    invalid = replace_item(
        valid_output,
        "awareness_R05",
        output_id="awareness_UNKNOWN",
    )

    with pytest.raises(LLMValidationError):
        validate_llm_output(
            prepared,
            invalid,
        )


def test_duplicate_output_id(
    prepared,
    valid_output,
):

    invalid = valid_output.model_copy(
        update={
            "items": [
                *valid_output.items,
                valid_output.items[0],
            ],
        }
    )

    with pytest.raises(LLMValidationError):
        validate_llm_output(
            prepared,
            invalid,
        )


def test_output_type_changed(
    prepared,
    valid_output,
):

    data = valid_output.model_dump()

    data["items"][0] = {
        "output_id": data["items"][0]["output_id"],
        "output_type": "recommendation",
        "title": "공개 정보 점검",
        "description": "[[F1]]을 확인하세요.",
        "fact_refs": ["F1"],
    }

    invalid = LLMResponse.model_validate(data)

    with pytest.raises(LLMValidationError):
        validate_llm_output(
            prepared,
            invalid,
        )


def test_unknown_declared_reference(
    prepared,
    valid_output,
):

    invalid = replace_item(
        valid_output,
        "awareness_R05",
        fact_refs=["F999"],
    )

    with pytest.raises(LLMValidationError):
        validate_llm_output(
            prepared,
            invalid,
        )


def test_unknown_text_token(
    prepared,
    valid_output,
):

    invalid = replace_item(
        valid_output,
        "awareness_R05",
        explanation="[[F999]]를 확인하세요.",
    )

    with pytest.raises(LLMValidationError):
        validate_llm_output(
            prepared,
            invalid,
        )


def test_unused_declared_reference(
    prepared,
    valid_output,
):

    invalid = replace_item(
        valid_output,
        "awareness_R05",
        fact_refs=["F1", "F2"],
    )

    with pytest.raises(LLMValidationError):
        validate_llm_output(
            prepared,
            invalid,
        )


def test_undeclared_used_reference(
    prepared,
    valid_output,
):

    invalid = replace_item(
        valid_output,
        "awareness_R05",
        explanation="[[F1]]과 [[F2]]를 확인하세요.",
        fact_refs=["F1"],
    )

    with pytest.raises(LLMValidationError):
        validate_llm_output(
            prepared,
            invalid,
        )


def test_no_fact_tokens(
    prepared,
    valid_output,
):

    invalid = replace_item(
        valid_output,
        "awareness_R05",
        explanation="공개 정보를 확인하세요.",
    )

    with pytest.raises(LLMValidationError):
        validate_llm_output(
            prepared,
            invalid,
        )


@pytest.mark.parametrize(
    "malformed",
    [
        "[[F0]]",
        "[[F01]]",
        "[[F1]",
        "[F1]]",
        "[[UNKNOWN]]",
    ],
)
def test_malformed_token(
    prepared,
    valid_output,
    malformed,
):

    invalid = replace_item(
        valid_output,
        "awareness_R05",
        explanation=f"[[F1]]과 {malformed}를 확인하세요.",
    )

    with pytest.raises(LLMValidationError):
        validate_llm_output(
            prepared,
            invalid,
        )


def test_token_in_title(
    prepared,
    valid_output,
):

    invalid = replace_item(
        valid_output,
        "awareness_R05",
        title="[[F1]] 공개 정보",
    )

    with pytest.raises(LLMValidationError):
        validate_llm_output(
            prepared,
            invalid,
        )


def test_unknown_as_current(
    prepared,
    valid_output,
):

    invalid = replace_item(
        valid_output,
        "awareness_G01",
        explanation=(
            "현재 역할로 기록된 정보[[F2]]가 있습니다."
        ),
        fact_refs=["F2"],
    )

    with pytest.raises(
        LLMValidationError,
        match="Unsupported current-state assertion",
    ):
        validate_llm_output(
            prepared,
            invalid,
        )


def test_historical_as_current(
    prepared,
    valid_output,
):

    invalid = replace_item(
        valid_output,
        "awareness_G01",
        explanation="[[F3]]은 현재 역할입니다.",
        fact_refs=["F3"],
    )

    with pytest.raises(
        LLMValidationError,
        match="Unsupported current-state assertion",
    ):
        validate_llm_output(
            prepared,
            invalid,
        )


def test_historical_information_allowed(
    prepared,
    valid_output,
):

    output = replace_item(
        valid_output,
        "awareness_G01",
        explanation="[[F3]]은 과거 역할 기록입니다.",
        fact_refs=["F3"],
    )

    result = validate_llm_output(
        prepared,
        output,
    )

    assert result == output


@pytest.mark.parametrize(
    "phrase",
    [
        "공격에 쉽게 노출됩니다.",
        "반드시 피해가 발생합니다.",
        "매우 위험한 상태입니다.",
        "공격 성공 가능성이 높습니다.",
        "이미 계정이 침해되었습니다.",
    ],
)
def test_unsupported_risk_assertion(
    prepared,
    valid_output,
    phrase,
):

    invalid = replace_item(
        valid_output,
        "awareness_R05",
        explanation=f"[[F1]]이 공개되면 {phrase}",
    )

    with pytest.raises(
        LLMValidationError,
        match="Unsupported risk assertion",
    ):
        validate_llm_output(
            prepared,
            invalid,
        )


def test_unexpected_email(
    prepared,
    valid_output,
):

    invalid = replace_item(
        valid_output,
        "rec_R05",
        description=(
            "[[F1]] 관련 문의를 "
            "unknown@example.com으로 보내세요."
        ),
    )

    with pytest.raises(LLMValidationError):
        validate_llm_output(
            prepared,
            invalid,
        )


def test_unexpected_url(
    prepared,
    valid_output,
):

    invalid = replace_item(
        valid_output,
        "rec_R05",
        description=(
            "[[F1]]과 관련하여 "
            "https://example.com을 확인하세요."
        ),
    )

    with pytest.raises(LLMValidationError):
        validate_llm_output(
            prepared,
            invalid,
        )


def test_duplicate_safety_checks(
    prepared,
    valid_output,
):

    invalid = replace_item(
        valid_output,
        "awareness_R05",
        safety_checks=[
            "공개 정보를 확인하세요.",
            "공개 정보를 확인하세요.",
        ],
    )

    with pytest.raises(LLMValidationError):
        validate_llm_output(
            prepared,
            invalid,
        )


def test_reference_in_safety_check(
    prepared,
    valid_output,
):

    output = replace_item(
        valid_output,
        "awareness_R05",
        explanation="공개 정보 관리가 필요합니다.",
        safety_checks=[
            "[[F1]]의 공개 범위를 확인하세요."
        ],
        fact_refs=["F1"],
    )

    result = validate_llm_output(
        prepared,
        output,
    )

    assert result == output


def test_input_not_modified(
    prepared,
    valid_output,
):

    before = prepared.request.model_dump()

    validate_llm_output(
        prepared,
        valid_output,
    )

    assert prepared.request.model_dump() == before


def test_response_not_modified(
    prepared,
    valid_output,
):

    before = valid_output.model_dump()

    validate_llm_output(
        prepared,
        valid_output,
    )

    assert valid_output.model_dump() == before

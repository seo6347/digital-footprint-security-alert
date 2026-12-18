"""Tests for Module C internal LLM contracts."""

from copy import deepcopy

import pytest
from pydantic import ValidationError

from dfsa.modules.risk.llm_contracts_v03 import (
    LLMFact,
    LLMRequest,
    LLMResponse,
)


@pytest.fixture
def fact():
    return {
        "fact_ref": "F1",
        "kind": "claim",
        "category": "interest",
    }


@pytest.fixture
def awareness_input(fact):
    return {
        "output_id": "awareness_R05",
        "output_type": "awareness",
        "facts": [fact],
        "rule_output": {
            "title": "Research Information Exposure",
            "explanation": "Review public research interests.",
            "safety_checks": [
                "Review public profile information."
            ],
        },
    }


@pytest.fixture
def recommendation_input(fact):
    return {
        "output_id": "rec_R05",
        "output_type": "recommendation",
        "facts": [fact],
        "rule_output": {
            "title": "Research Information Review",
            "description": "Review publicly available details.",
        },
    }


@pytest.fixture
def awareness_output():
    return {
        "output_id": "awareness_R05",
        "output_type": "awareness",
        "title": "연구 관심사 공개 정보 점검",
        "explanation": "[[F1]]의 공개 범위를 확인하세요.",
        "safety_checks": [
            "공개 프로필 정보를 점검하세요."
        ],
        "fact_refs": ["F1"],
    }


@pytest.fixture
def recommendation_output():
    return {
        "output_id": "rec_R05",
        "output_type": "recommendation",
        "title": "연구 정보 공개 범위 관리",
        "description": "[[F1]]의 공개 필요성을 확인하세요.",
        "fact_refs": ["F1"],
    }


def test_valid_fact(fact):
    result = LLMFact.model_validate(fact)

    assert result.fact_ref == "F1"
    assert result.kind == "claim"
    assert result.category == "interest"


def test_relation_fact():
    result = LLMFact(
        fact_ref="F2",
        kind="relation",
        category="INTERESTED_IN",
        target_kind="research_topic",
    )

    assert result.target_kind == "research_topic"


@pytest.mark.parametrize(
    "reference",
    ["F0", "F01", "claim_123", "", "F-1"],
)
def test_invalid_fact_reference(fact, reference):
    fact["fact_ref"] = reference

    with pytest.raises(ValidationError):
        LLMFact.model_validate(fact)


def test_invalid_fact_kind(fact):
    fact["kind"] = "unknown"

    with pytest.raises(ValidationError):
        LLMFact.model_validate(fact)


def test_fact_extra_field(fact):
    fact["unknown"] = "unexpected"

    with pytest.raises(ValidationError):
        LLMFact.model_validate(fact)


def test_valid_awareness_request(awareness_input):
    request = LLMRequest(
        items=[awareness_input],
    )

    assert len(request.items) == 1
    assert request.language == "ko"
    assert request.items[0].output_type == "awareness"


def test_valid_recommendation_request(
    recommendation_input,
):
    request = LLMRequest(
        items=[recommendation_input],
    )

    assert (
        request.items[0].output_type
        == "recommendation"
    )


def test_mixed_request(
    awareness_input,
    recommendation_input,
):
    request = LLMRequest(
        items=[
            awareness_input,
            recommendation_input,
        ],
    )

    assert len(request.items) == 2


def test_invalid_language(awareness_input):
    with pytest.raises(ValidationError):
        LLMRequest(
            language="en",
            items=[awareness_input],
        )


def test_empty_request():
    with pytest.raises(ValidationError):
        LLMRequest(items=[])


def test_empty_facts(awareness_input):
    awareness_input["facts"] = []

    with pytest.raises(ValidationError):
        LLMRequest(items=[awareness_input])


def test_duplicate_awareness_facts(
    awareness_input,
    fact,
):
    awareness_input["facts"] = [
        fact,
        deepcopy(fact),
    ]

    with pytest.raises(ValidationError):
        LLMRequest(items=[awareness_input])


def test_duplicate_recommendation_facts(
    recommendation_input,
    fact,
):
    recommendation_input["facts"] = [
        fact,
        deepcopy(fact),
    ]

    with pytest.raises(ValidationError):
        LLMRequest(items=[recommendation_input])


def test_duplicate_input_ids(awareness_input):
    with pytest.raises(ValidationError):
        LLMRequest(
            items=[
                awareness_input,
                deepcopy(awareness_input),
            ],
        )


def test_invalid_input_type(awareness_input):
    awareness_input["output_type"] = "unknown"

    with pytest.raises(ValidationError):
        LLMRequest(items=[awareness_input])


def test_valid_awareness_response(
    awareness_output,
):
    response = LLMResponse(
        items=[awareness_output],
    )

    assert len(response.items) == 1
    assert response.items[0].fact_refs == ["F1"]


def test_valid_recommendation_response(
    recommendation_output,
):
    response = LLMResponse(
        items=[recommendation_output],
    )

    assert (
        response.items[0].output_type
        == "recommendation"
    )


def test_mixed_response(
    awareness_output,
    recommendation_output,
):
    response = LLMResponse(
        items=[
            awareness_output,
            recommendation_output,
        ],
    )

    assert len(response.items) == 2


def test_empty_response():
    with pytest.raises(ValidationError):
        LLMResponse(items=[])


def test_empty_fact_refs(awareness_output):
    awareness_output["fact_refs"] = []

    with pytest.raises(ValidationError):
        LLMResponse(items=[awareness_output])


def test_duplicate_awareness_refs(awareness_output):
    awareness_output["fact_refs"] = ["F1", "F1"]

    with pytest.raises(ValidationError):
        LLMResponse(items=[awareness_output])


def test_duplicate_recommendation_refs(
    recommendation_output,
):
    recommendation_output["fact_refs"] = [
        "F1",
        "F1",
    ]

    with pytest.raises(ValidationError):
        LLMResponse(items=[recommendation_output])


def test_duplicate_output_ids(awareness_output):
    with pytest.raises(ValidationError):
        LLMResponse(
            items=[
                awareness_output,
                deepcopy(awareness_output),
            ],
        )


def test_output_extra_field(awareness_output):
    awareness_output["claim_ids"] = ["new_claim"]

    with pytest.raises(ValidationError):
        LLMResponse(items=[awareness_output])


def test_empty_title(awareness_output):
    awareness_output["title"] = "   "

    with pytest.raises(ValidationError):
        LLMResponse(items=[awareness_output])


def test_title_length_limit(awareness_output):
    awareness_output["title"] = "가" * 121

    with pytest.raises(ValidationError):
        LLMResponse(items=[awareness_output])


def test_explanation_length_limit(awareness_output):
    awareness_output["explanation"] = "가" * 1201

    with pytest.raises(ValidationError):
        LLMResponse(items=[awareness_output])


def test_empty_safety_checks(awareness_output):
    awareness_output["safety_checks"] = []

    with pytest.raises(ValidationError):
        LLMResponse(items=[awareness_output])


def test_safety_check_count_limit(awareness_output):
    awareness_output["safety_checks"] = [
        "공개 범위를 점검하세요."
    ] * 9

    with pytest.raises(ValidationError):
        LLMResponse(items=[awareness_output])


def test_invalid_text_type(awareness_output):
    awareness_output["title"] = 123

    with pytest.raises(ValidationError):
        LLMResponse(items=[awareness_output])


def test_request_batch_limit(awareness_input):
    items = []

    for index in range(33):
        item = deepcopy(awareness_input)
        item["output_id"] = f"awareness_{index}"
        items.append(item)

    with pytest.raises(ValidationError):
        LLMRequest(items=items)


def test_response_batch_limit(awareness_output):
    items = []

    for index in range(33):
        item = deepcopy(awareness_output)
        item["output_id"] = f"awareness_{index}"
        items.append(item)

    with pytest.raises(ValidationError):
        LLMResponse(items=items)


def test_request_json_roundtrip(
    awareness_input,
    recommendation_input,
):
    request = LLMRequest(
        items=[
            awareness_input,
            recommendation_input,
        ],
    )

    restored = LLMRequest.model_validate_json(
        request.model_dump_json()
    )

    assert restored == request


def test_response_json_roundtrip(
    awareness_output,
    recommendation_output,
):
    response = LLMResponse(
        items=[
            awareness_output,
            recommendation_output,
        ],
    )

    restored = LLMResponse.model_validate_json(
        response.model_dump_json()
    )

    assert restored == response

"""Render verified fact tokens into Module C security outputs."""

import re

from dfsa.contracts.v03.analysis import (
    AnalysisRequest,
    AnalysisResponse,
)

from .llm_contracts_v03 import (
    LLMResponse,
    LLMAwarenessOutput,
)

from .llm_input_v03 import (
    FactBinding,
    PreparedLLMInput,
    build_llm_input,
)

from .llm_validator_v03 import (
    TOKEN_PATTERN,
    validate_llm_output,
)


class LLMRenderError(ValueError):
    """A fact token cannot be safely rendered."""


def _format_date(value: str) -> str:

    parts = value.split("-")

    if len(parts) == 1:
        return f"{parts[0]}년"

    if len(parts) == 2:
        return (
            f"{parts[0]}년 "
            f"{int(parts[1])}월"
        )

    return (
        f"{parts[0]}년 "
        f"{int(parts[1])}월 "
        f"{int(parts[2])}일"
    )


def _format_temporal(
    binding: FactBinding,
) -> str:

    start = binding.temporal_start
    end = binding.temporal_end

    if start is None:
        return ""

    if binding.temporal_kind == "period":

        if end is not None:

            if (
                len(start) == 4
                and len(end) == 4
            ):
                return f"({start}~{end}년)"

            return (
                f"({_format_date(start)}"
                f"~{_format_date(end)})"
            )

        return (
            f"({_format_date(start)}, "
            "종료 시점 미확인)"
        )

    return f"({_format_date(start)})"


def render_fact(
    binding: FactBinding,
) -> str:
    """Render one locally verified fact."""

    if (
        binding.category == "identity"
        and binding.subtype == "name"
    ):
        return "본인 이름"

    if binding.category == "contact":
        return "공개 이메일 주소"

    if binding.category == "account":
        return "공개 계정 정보"

    value = binding.value.strip()

    if not value:
        raise LLMRenderError(
            "Verified fact value is empty."
        )

    if len(value) > 1000:
        raise LLMRenderError(
            "Verified fact value exceeds size limit."
        )

    if any(
        ord(character) < 32
        or ord(character) == 127
        for character in value
    ):
        raise LLMRenderError(
            "Invalid control character in fact value."
        )

    if (
        "[[" in value
        or "]]" in value
        or "<" in value
        or ">" in value
    ):
        raise LLMRenderError(
            "Unsafe fact value format."
        )

    temporal = _format_temporal(binding)

    return f"‘{value}’{temporal}"


def _check_duplicate_values(
    text: str,
    bindings: dict[str, FactBinding],
) -> None:
    """Avoid rendering different tokens as identical values."""

    refs = list(
        dict.fromkeys(
            TOKEN_PATTERN.findall(text)
        )
    )

    seen = {}

    for fact_ref in refs:

        binding = bindings.get(fact_ref)

        if binding is None:
            raise LLMRenderError(
                "Unknown fact token."
            )

        value = re.sub(
            r"\s+",
            " ",
            binding.value.strip(),
        ).casefold()

        signature = (
            value,
            binding.temporal_state,
            binding.temporal_kind,
            binding.temporal_start,
            binding.temporal_end,
        )

        previous = seen.get(signature)

        if (
            previous is not None
            and previous != fact_ref
        ):
            raise LLMRenderError(
                "Duplicate fact values in generated text."
            )

        seen[signature] = fact_ref


def render_text(
    text: str,
    bindings: dict[str, FactBinding],
) -> str:
    """Replace fact tokens using verified local bindings."""

    _check_duplicate_values(
        text,
        bindings,
    )

    def replace(match):

        fact_ref = match.group(1)

        binding = bindings.get(fact_ref)

        if binding is None:
            raise LLMRenderError(
                "Unknown fact token."
            )

        return render_fact(binding)

    rendered = TOKEN_PATTERN.sub(
        replace,
        text,
    )

    if "[[" in rendered or "]]" in rendered:
        raise LLMRenderError(
            "Unresolved or malformed fact token."
        )

    return rendered


def render_personalized_response(
    request: AnalysisRequest,
    rule_response: AnalysisResponse,
    prepared: PreparedLLMInput,
    generated: LLMResponse,
) -> AnalysisResponse:
    """Apply validated personalized text to the Rule response."""

    rule_response.validate_against(request)

    expected = build_llm_input(
        request,
        rule_response,
    )

    if expected is None or expected != prepared:
        raise LLMRenderError(
            "Fact bindings do not match verified input."
        )

    validated = validate_llm_output(
        prepared,
        generated,
    )

    outputs = {
        item.output_id: item
        for item in validated.items
    }

    data = rule_response.model_dump()

    for awareness in data["security_risk_awareness"]:

        if awareness["audience"] != "personalized":
            continue

        output_id = awareness["awareness_id"]

        generated_item = outputs[output_id]

        if not isinstance(
            generated_item,
            LLMAwarenessOutput,
        ):
            raise LLMRenderError(
                "Unexpected awareness output type."
            )

        bindings = prepared.bindings[output_id]

        awareness["title"] = generated_item.title

        awareness["explanation"] = render_text(
            generated_item.explanation,
            bindings,
        )

        awareness["safety_checks"] = [
            render_text(check, bindings)
            for check in generated_item.safety_checks
        ]

    for recommendation in data["security_recommendations"]:

        if recommendation["audience"] != "personalized":
            continue

        output_id = recommendation["recommendation_id"]

        generated_item = outputs[output_id]

        bindings = prepared.bindings[output_id]

        recommendation["title"] = generated_item.title

        recommendation["description"] = render_text(
            generated_item.description,
            bindings,
        )

    result = AnalysisResponse.model_validate(data)

    result.validate_against(request)

    return result

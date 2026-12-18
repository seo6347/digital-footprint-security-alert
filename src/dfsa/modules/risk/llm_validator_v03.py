"""Validation of grounded LLM personalization outputs."""

import re

from .llm_contracts_v03 import (
    LLMAwarenessOutput,
    LLMResponse,
)

from .llm_input_v03 import (
    FactBinding,
    PreparedLLMInput,
)


TOKEN_PATTERN = re.compile(
    r"\[\[(F[1-9][0-9]*)\]\]"
)



EMAIL_PATTERN = re.compile(
    r"\b[A-Za-z0-9._%+-]+"
    r"@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b",
    re.ASCII,
)




URL_PATTERN = re.compile(
    r"https?://",
    re.IGNORECASE,
)


UNSUPPORTED_RISK_PHRASES = (
    "공격에 쉽게 노출",
    "반드시 피해",
    "매우 위험한 상태",
    "공격 성공 가능성이 높",
    "이미 계정이 침해",
)


CURRENT_CONTEXT_PATTERN = re.compile(
    r"현재\s*(?:의\s*)?"
    r"(?:역할|소속|활동|직책|참여|일정|연구\s*관심사)"
    r"[^.!?\n,;]{0,30}$"
)


CURRENT_AFTER_PATTERN = re.compile(
    r"^(?:은|는|이|가)?\s*"
    r"현재(?:의)?\s*"
    r"(?:역할|소속|활동|직책|연구\s*관심사)"
    r"\s*(?:입니다|이다|으로 확인됩니다)"
)


class LLMValidationError(ValueError):
    """LLM output cannot be safely accepted."""


def _output_texts(item) -> list[str]:

    if isinstance(
        item,
        LLMAwarenessOutput,
    ):

        return [
            item.title,
            item.explanation,
            *item.safety_checks,
        ]

    return [
        item.title,
        item.description,
    ]


def _validate_text_content(
    texts: list[str],
) -> None:

    for text in texts:

        if EMAIL_PATTERN.search(text):
            raise LLMValidationError(
                "Unexpected email in generated text."
            )

        if URL_PATTERN.search(text):
            raise LLMValidationError(
                "Unexpected URL in generated text."
            )

        for phrase in UNSUPPORTED_RISK_PHRASES:

            if phrase in text:
                raise LLMValidationError(
                    "Unsupported risk assertion."
                )


def _validate_temporal_context(
    text: str,
    bindings: dict[str, FactBinding],
) -> None:
    """Conservatively detect explicit current-state claims."""

    for match in TOKEN_PATTERN.finditer(text):

        fact_ref = match.group(1)

        binding = bindings[fact_ref]

        if binding.temporal_state == "current":
            continue

        before = re.split(
            r"[.!?\n,;]",
            text[:match.start()],
        )[-1]

        after = text[match.end():]

        if CURRENT_CONTEXT_PATTERN.search(before):

            raise LLMValidationError(
                "Unsupported current-state assertion."
            )

        if CURRENT_AFTER_PATTERN.match(after):

            raise LLMValidationError(
                "Unsupported current-state assertion."
            )


def _validate_item_tokens(
    item,
    bindings: dict[str, FactBinding],
) -> None:

    allowed_refs = set(bindings)

    declared_refs = set(item.fact_refs)

    if not declared_refs <= allowed_refs:
        raise LLMValidationError(
            "Unknown declared fact reference."
        )

    texts = _output_texts(item)

    if TOKEN_PATTERN.search(item.title):
        raise LLMValidationError(
            "Titles cannot contain fact tokens."
        )

    used_refs = set()

    for text in texts:

        refs = set(
            TOKEN_PATTERN.findall(text)
        )

        if not refs <= allowed_refs:
            raise LLMValidationError(
                "Unknown fact token in generated text."
            )

        remaining = TOKEN_PATTERN.sub(
            "",
            text,
        )

        if "[[" in remaining or "]]" in remaining:
            raise LLMValidationError(
                "Malformed fact token."
            )

        used_refs.update(refs)

        _validate_temporal_context(
            text,
            bindings,
        )

    if not used_refs:
        raise LLMValidationError(
            "Personalized output requires fact tokens."
        )

    if used_refs != declared_refs:
        raise LLMValidationError(
            "Used fact tokens do not match declared references."
        )

    _validate_text_content(texts)


def validate_llm_output(
    prepared: PreparedLLMInput,
    response: LLMResponse,
) -> LLMResponse:
    """Validate LLM structure and reference consistency."""

    expected = {
        item.output_id: item
        for item in prepared.request.items
    }

    received = {
        item.output_id: item
        for item in response.items
    }

    if len(received) != len(response.items):
        raise LLMValidationError(
            "Duplicate output IDs."
        )

    if expected.keys() != received.keys():
        raise LLMValidationError(
            "LLM output IDs do not match the request."
        )

    validated = []

    for original in prepared.request.items:

        item = received[original.output_id]

        if item.output_type != original.output_type:
            raise LLMValidationError(
                "LLM output type was changed."
            )

        bindings = prepared.bindings[
            original.output_id
        ]

        _validate_item_tokens(
            item,
            bindings,
        )

        if isinstance(item, LLMAwarenessOutput):

            checks = [
                check.strip()
                for check in item.safety_checks
            ]

            if len(checks) != len(set(checks)):
                raise LLMValidationError(
                    "Duplicate safety checks."
                )

        validated.append(item)

    return LLMResponse(
        items=validated,
    )

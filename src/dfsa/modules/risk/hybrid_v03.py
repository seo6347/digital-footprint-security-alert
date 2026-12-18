"""Grounded Rule-LLM hybrid analysis for DFSA Module C."""

import logging

from dfsa.contracts.v03.analysis import (
    AnalysisRequest,
    AnalysisResponse,
)

from dfsa.contracts.v03.common import Status

from .llm_adapter_v03 import FactChatAdapter

from .llm_input_v03 import build_llm_input

from .llm_prompts_v03 import build_system_prompt

from .llm_render_v03 import (
    render_personalized_response,
)


logger = logging.getLogger(__name__)


def run_hybrid_analysis(
    request: AnalysisRequest,
    rule_response: AnalysisResponse,
    *,
    adapter: FactChatAdapter | None = None,
) -> AnalysisResponse:
    """Enhance a validated Rule result using an optional LLM."""

    rule_response.validate_against(request)

    # Preserve unsuccessful Rule analysis results.
    if rule_response.errors:
        return rule_response

    if rule_response.status != Status.SUCCESS:
        return rule_response

    try:

        # 1. Build verified personalization context.
        prepared = build_llm_input(
            request,
            rule_response,
        )

        if prepared is None:
            return rule_response

        # 2. Initialize the Module C LLM adapter.
        if adapter is None:
            adapter = FactChatAdapter.from_env()

        # 3. Generate structured personalized output.
        generated = adapter.generate(
            prepared.request,
            build_system_prompt(),
        )

        # 4. Validate and render verified values.
        personalized = render_personalized_response(
            request,
            rule_response,
            prepared,
            generated,
        )

        # 5. Validate the final public contract.
        personalized.validate_against(request)

        return personalized

    except Exception as error:

        # Never expose raw input, API keys, or LLM responses.
        logger.warning(
            "Module C personalization skipped (%s).",
            type(error).__name__,
        )

        # Preserve the enhanced Rule-based result.
        return rule_response

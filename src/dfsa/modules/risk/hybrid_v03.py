"""Grounded Rule-LLM hybrid analysis for DFSA Module C."""

import logging
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

from dfsa.contracts.v03.analysis import (
    AnalysisRequest,
    AnalysisResponse,
)

from dfsa.contracts.v03.common import Status

from .llm_adapter_v03 import (
    FactChatAdapter, LLMAuthenticationError, LLMConfigurationError,
    LLMRequestError, LLMResponseError, LLMTimeoutError,
)

from .llm_input_v03 import build_llm_input

from .llm_prompts_v03 import build_system_prompt

from .llm_render_v03 import (
    render_personalized_response,
)


logger = logging.getLogger(__name__)


@dataclass
class HybridDiagnostics:
    attempts: int = 0
    structured_response: bool = False
    validation_completed: bool = False
    outcome: str = "skipped"
    error_category: str = "none"


_observation = ContextVar[HybridDiagnostics | None]("module_c_observation", default=None)


@contextmanager
def observe_hybrid(diagnostics: HybridDiagnostics):
    """Capture only this call's status without changing the analysis contract."""
    token = _observation.set(diagnostics)
    try:
        yield
    finally:
        _observation.reset(token)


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

    diagnostics = _observation.get() or HybridDiagnostics()
    diagnostics.outcome = "rule_no_call"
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
        prompt = build_system_prompt()
        diagnostics.attempts += 1
        generated = adapter.generate(prepared.request, prompt)
        diagnostics.structured_response = True

        # 4. Validate and render verified values.
        personalized = render_personalized_response(
            request,
            rule_response,
            prepared,
            generated,
        )

        # 5. Validate the final public contract.
        personalized.validate_against(request)
        diagnostics.validation_completed = True
        diagnostics.outcome = "applied" if personalized != rule_response else "validated_no_change"

        return personalized

    except Exception as error:

        diagnostics.outcome = "rule_fallback"
        diagnostics.error_category = {
            LLMConfigurationError: "configuration", LLMAuthenticationError: "authentication",
            LLMTimeoutError: "timeout", LLMRequestError: "request", LLMResponseError: "response",
        }.get(type(error), "validation" if diagnostics.structured_response else "internal")
        logger.warning("Module C personalization skipped (%s).", diagnostics.error_category)

        # Preserve the enhanced Rule-based result.
        return rule_response

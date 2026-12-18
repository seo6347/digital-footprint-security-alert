"""Public entry point for DFSA v0.3 Module C analysis."""
from .enhancement_v03 import enhance_security_outputs
from .hybrid_v03 import run_hybrid_analysis
from dfsa.contracts.v03.analysis import (
    AnalysisRequest,
    AnalysisResponse,
    RelationshipGraph,
)

from dfsa.contracts.v03.common import (
    ErrorDetail,
    Status,
)

from .profile_v03 import (
    build_personal_profile,
    build_organization_context,
)

from .graph_v03 import build_relationship_graph
from .rules_v03 import match_rules
from .awareness_v03 import build_security_risk_awareness
from .recommendations_v03 import build_security_recommendations


def run_baseline_analysis(
    request: AnalysisRequest,
) -> AnalysisResponse:

    context = request.context

    profile = None
    organization = None
    graph = RelationshipGraph()
    matches = []
    awareness = []
    recommendations = []
    errors = []

    # 1. Personal Profile
    try:
        profile = build_personal_profile(context)

    except Exception:
        errors.append(
            ErrorDetail(
                stage="analysis",
                code="PROFILE_GENERATION_ERROR",
                message="Personal profile generation failed.",
                retryable=False,
            )
        )

    # 2. Organization Context
    try:
        organization = build_organization_context(
            context
        )

    except Exception:
        errors.append(
            ErrorDetail(
                stage="analysis",
                code="ORGANIZATION_GENERATION_ERROR",
                message="Organization context generation failed.",
                retryable=False,
            )
        )

    # 3. Relationship Graph
    try:
        graph = build_relationship_graph(context)

    except Exception:
        errors.append(
            ErrorDetail(
                stage="analysis",
                code="GRAPH_GENERATION_ERROR",
                message="Relationship graph generation failed.",
                retryable=False,
            )
        )

    # 4. Rule-based Matching
    try:
        matches = match_rules(context)

    except Exception:
        errors.append(
            ErrorDetail(
                stage="analysis",
                code="RULE_MATCHING_ERROR",
                message="Security rule matching failed.",
                retryable=False,
            )
        )

    # 5. Security Risk Awareness
    try:
        awareness = build_security_risk_awareness(
            matches
        )

    except Exception:
        errors.append(
            ErrorDetail(
                stage="analysis",
                code="AWARENESS_GENERATION_ERROR",
                message="Security risk awareness generation failed.",
                retryable=False,
            )
        )

    # 6. Security Recommendations
    try:
        recommendations = build_security_recommendations(
            matches
        )

    except Exception:
        errors.append(
            ErrorDetail(
                stage="analysis",
                code="RECOMMENDATION_GENERATION_ERROR",
                message="Security recommendation generation failed.",
                retryable=False,
            )
        )

    # 7. Determine analysis status
    usable = bool(
        profile is not None
        or organization is not None
        or graph.edges
        or awareness
        or recommendations
    )

    if errors:
        status = (
            Status.PARTIAL_SUCCESS
            if usable
            else Status.FAILED
        )

    else:
        status = (
            Status.SUCCESS
            if usable
            else Status.LIMITED
        )

    # 8. Build and validate final response
    try:
        response = AnalysisResponse(
            schema_version=request.schema_version,
            request_id=request.request_id,
            status=status,
            personal_profile=profile,
            organization_context=organization,
            relationship_graph=graph,
            security_risk_awareness=awareness,
            security_recommendations=recommendations,
            errors=errors,
        )

        response.validate_against(request)

        return response

    except Exception:
        errors.append(
            ErrorDetail(
                stage="analysis",
                code="ANALYSIS_VALIDATION_ERROR",
                message="Analysis response validation failed.",
                retryable=False,
            )
        )

        response = AnalysisResponse(
            schema_version=request.schema_version,
            request_id=request.request_id,
            status=Status.FAILED,
            errors=errors,
        )

        response.validate_against(request)

        return response


def run_analysis(
    request: AnalysisRequest,
    *,
    use_llm: bool = False,
) -> AnalysisResponse:
    """Run Rule-based analysis with optional LLM personalization."""

    baseline = run_baseline_analysis(request)

    # Preserve existing failure and partial-success behavior.
    if baseline.errors:
        return baseline

    if baseline.status != Status.SUCCESS:
        return baseline

    if not baseline.security_risk_awareness:
        return baseline

    # 1. Existing context-aware Rule enhancement.
    try:

        enhanced = enhance_security_outputs(
            request,
            baseline,
        )

        enhanced.validate_against(request)

    except Exception:

        data = baseline.model_dump()

        data["status"] = Status.PARTIAL_SUCCESS

        data["errors"].append(
            ErrorDetail(
                stage="analysis",
                code="CONTEXT_ENHANCEMENT_ERROR",
                message=(
                    "Context-aware enhancement failed. "
                    "Baseline security results were preserved."
                ),
                retryable=False,
            ).model_dump()
        )

        response = AnalysisResponse.model_validate(data)

        response.validate_against(request)

        return response

    # 2. Optional LLM personalization.
    if use_llm:

        return run_hybrid_analysis(
            request,
            enhanced,
        )

    # 3. Default Rule-based output.
    return enhanced

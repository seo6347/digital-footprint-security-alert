"""Context-aware security analysis enhancement."""

from datetime import date, timezone

from dfsa.contracts.v03.analysis import (
    AnalysisRequest,
    AnalysisResponse,
)

from .context_v03 import analyze_context
from .context_rules_v03 import match_context_rules

from .context_awareness_v03 import (
    build_context_awareness,
)

from .context_recommendations_v03 import (
    build_context_recommendations,
)

from .security_merge_v03 import (
    merge_security_outputs,
)

from .evidence_v03 import resolve_evidence


def get_reference_date(
    request: AnalysisRequest,
) -> date:

    captured_times = [
        snapshot.captured_at.astimezone(timezone.utc)
        for snapshot in request.snapshots
    ]

    if captured_times:
        return max(captured_times).date()

    return request.approval.approved_at.astimezone(
        timezone.utc
    ).date()


def enhance_security_outputs(
    request: AnalysisRequest,
    baseline: AnalysisResponse,
) -> AnalysisResponse:

    reference_date = get_reference_date(request)

    context = analyze_context(
        request.context,
        reference_date,
    )

    if not context.membership_verified:
        return baseline

    matches = match_context_rules(context)

    if not matches:
        return baseline

    new_awareness = build_context_awareness(
        request,
        matches,
    )

    new_recommendations = build_context_recommendations(
        request,
        matches,
    )

    awareness, recommendations = merge_security_outputs(
        baseline.security_risk_awareness + new_awareness,
        baseline.security_recommendations
        + new_recommendations,
    )

    # Recheck all final personalized evidence references.
    for item in (*awareness, *recommendations):

        if item.audience != "personalized":
            continue

        evidence = resolve_evidence(
            request,
            claim_ids=tuple(item.claim_ids),
            relation_ids=tuple(item.relation_ids),
        )

        if not evidence.evidence:
            raise ValueError(
                "Personalized output requires evidence."
            )

    awareness_by_rule = {
        item.awareness_id.removeprefix("awareness_"): item
        for item in awareness
        if item.audience == "personalized"
    }

    recommendation_by_rule = {
        item.recommendation_id.removeprefix("rec_"): item
        for item in recommendations
        if item.audience == "personalized"
    }

    if awareness_by_rule.keys() != recommendation_by_rule.keys():
        raise ValueError(
            "Security output pairing failed."
        )

    for rule_id, item in awareness_by_rule.items():

        recommendation = recommendation_by_rule[rule_id]

        if item.claim_ids != recommendation.claim_ids:
            raise ValueError(
                "Security claim pairing failed."
            )

        if item.relation_ids != recommendation.relation_ids:
            raise ValueError(
                "Security relation pairing failed."
            )

    data = baseline.model_dump()

    data["security_risk_awareness"] = [
        item.model_dump()
        for item in awareness
    ]

    data["security_recommendations"] = [
        item.model_dump()
        for item in recommendations
    ]

    response = AnalysisResponse.model_validate(data)

    response.validate_against(request)

    return response

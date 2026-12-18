"""Build evidence-linked personalization context for Module C."""

from dfsa.contracts.v03.analysis import (
    AnalysisRequest,
    AnalysisResponse,
    RiskAwareness,
    SecurityRecommendation,
)

from dfsa.contracts.v03.profiling import (
    TaxonomyContent,
)

from .evidence_v03 import resolve_evidence
from .enhancement_v03 import get_reference_date


SecurityOutput = RiskAwareness | SecurityRecommendation


def _serialize_temporal(temporal):
    """Preserve the original verified temporal meaning."""

    if temporal is None:
        return None

    return temporal.model_dump(mode="json")


def build_item_context(
    request: AnalysisRequest,
    item: SecurityOutput,
) -> dict:
    """Resolve verified facts for one security output."""

    if item.audience != "personalized":
        raise ValueError(
            "Personalization requires a personalized output."
        )

    context = request.context

    evidence = resolve_evidence(
        request,
        claim_ids=tuple(item.claim_ids),
        relation_ids=tuple(item.relation_ids),
    )

    if not evidence.evidence:
        raise ValueError(
            "Personalization requires verified evidence."
        )

    claim_index = {
        claim.claim_id: claim
        for claim in context.claims
    }

    relation_index = {
        relation.relation_id: relation
        for relation in context.relations
    }

    entity_index = {
        entity.entity_id: entity
        for entity in context.entities
    }

    claims = []

    for claim_id in evidence.claim_ids:

        claim = claim_index[claim_id]

        if not isinstance(
            claim.content,
            TaxonomyContent,
        ):
            raise ValueError(
                "Unsupported personalization claim."
            )

        claims.append({
            "claim_id": claim.claim_id,
            "owner_id": claim.owner_id,
            "type": claim.content.type.value,
            "subtype": claim.content.subtype,
            "value": claim.content.value,
            "temporal": _serialize_temporal(
                claim.temporal
            ),
            "evidence_ids": list(
                claim.evidence_ids
            ),
        })

    relations = []

    for relation_id in evidence.relation_ids:

        relation = relation_index[relation_id]

        source = entity_index[relation.from_id]
        target = entity_index[relation.to_id]

        relations.append({
            "relation_id": relation.relation_id,
            "kind": relation.kind.value,
            "from_id": source.entity_id,
            "from_kind": source.kind.value,
            "to_id": target.entity_id,
            "to_kind": target.kind.value,
            "to_label": target.label,
            "temporal": _serialize_temporal(
                relation.temporal
            ),
            "evidence_ids": list(
                relation.evidence_ids
            ),
        })

    if isinstance(item, RiskAwareness):

        output_id = item.awareness_id
        output_type = "awareness"

        rule_output = {
            "title": item.title,
            "explanation": item.explanation,
            "safety_checks": list(
                item.safety_checks
            ),
        }

    else:

        output_id = item.recommendation_id
        output_type = "recommendation"

        rule_output = {
            "title": item.title,
            "description": item.description,
        }

    return {
        "output_id": output_id,
        "output_type": output_type,
        "audience": item.audience,
        "reference_date": (
            get_reference_date(request).isoformat()
        ),
        "membership_status": (
            context.membership.status.value
        ),
        "claim_ids": list(evidence.claim_ids),
        "relation_ids": list(evidence.relation_ids),
        "claims": claims,
        "relations": relations,
        "evidence_ids": list(
            evidence.evidence_ids
        ),
        "snapshot_ids": list(
            evidence.snapshot_ids
        ),
        "source_ids": list(
            evidence.source_ids
        ),
        "rule_output": rule_output,
    }


def build_personalization_context(
    request: AnalysisRequest,
    response: AnalysisResponse,
) -> list[dict]:
    """Build context for every personalized security output."""

    response.validate_against(request)

    results = []

    outputs = (
        *response.security_risk_awareness,
        *response.security_recommendations,
    )

    for item in outputs:

        if item.audience != "personalized":
            continue

        results.append(
            build_item_context(
                request,
                item,
            )
        )

    return results

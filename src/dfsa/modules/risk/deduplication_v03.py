"""Conservative security output deduplication for DFSA v0.3."""

from dfsa.contracts.v03.analysis import (
    RiskAwareness,
    SecurityRecommendation,
)


def normalize_text(value: str) -> str:
    """Normalize whitespace without changing text meaning."""

    return " ".join(value.split())


def merge_references(
    first: list[str],
    second: list[str],
) -> list[str]:

    return list(dict.fromkeys(
        first + second
    ))


def deduplicate_awareness(
    items: list[RiskAwareness],
) -> list[RiskAwareness]:

    groups = {}

    for item in items:

        key = (
            item.audience,
            normalize_text(item.title),
            normalize_text(item.explanation),
            tuple(
                sorted({
                    normalize_text(check)
                    for check in item.safety_checks
                })
            ),
        )

        if key not in groups:

            groups[key] = item.model_copy(
                deep=True
            )

            continue

        existing = groups[key]

        groups[key] = RiskAwareness(
            awareness_id=existing.awareness_id,
            audience=existing.audience,
            title=existing.title,
            explanation=existing.explanation,
            safety_checks=list(
                existing.safety_checks
            ),
            claim_ids=merge_references(
                existing.claim_ids,
                item.claim_ids,
            ),
            relation_ids=merge_references(
                existing.relation_ids,
                item.relation_ids,
            ),
        )

    return list(groups.values())


def deduplicate_recommendations(
    items: list[SecurityRecommendation],
) -> list[SecurityRecommendation]:

    groups = {}

    for item in items:

        key = (
            item.audience,
            normalize_text(item.title),
            normalize_text(item.description),
        )

        if key not in groups:

            groups[key] = item.model_copy(
                deep=True
            )

            continue

        existing = groups[key]

        groups[key] = SecurityRecommendation(
            recommendation_id=(
                existing.recommendation_id
            ),
            audience=existing.audience,
            title=existing.title,
            description=existing.description,
            claim_ids=merge_references(
                existing.claim_ids,
                item.claim_ids,
            ),
            relation_ids=merge_references(
                existing.relation_ids,
                item.relation_ids,
            ),
        )

    return list(groups.values())

"""Merge related defensive security outputs for DFSA v0.3."""
from .semantic_merge_v03 import consolidate_semantics

from dfsa.contracts.v03.analysis import (
    RiskAwareness,
    SecurityRecommendation,
)

from .deduplication_v03 import (
    normalize_text,
    deduplicate_awareness,
    deduplicate_recommendations,
)


SECURITY_GROUPS = (
    (
        "G01",
        "Personal Disclosure and Request Verification",
        (
            "R01", "R02", "R03",
            "CR01", "CR02",
        ),
    ),
    (
        "G02",
        "Professional Relationship Security",
        ("R04", "CR03"),
    ),
    (
        "G03",
        "Activity and Temporal Information",
        (
            "R06", "R08",
            "CR04", "CR05", "CR06",
        ),
    ),
    (
        "G04",
        "Public Account Security",
        ("R07", "CR07"),
    ),
)


def unique_texts(values):
    result = {}

    for value in values:
        result.setdefault(
            normalize_text(value),
            value,
        )

    return list(result.values())


def collect_references(items, field):
    return list(dict.fromkeys(
        ref
        for item in items
        for ref in getattr(item, field)
    ))


def merge_security_outputs(
    awareness: list[RiskAwareness],
    recommendations: list[SecurityRecommendation],
) -> tuple[
    list[RiskAwareness],
    list[SecurityRecommendation],
]:

    awareness = deduplicate_awareness(awareness)

    recommendations = deduplicate_recommendations(
        recommendations
    )

    for group_id, title, rule_ids in SECURITY_GROUPS:

        awareness_ids = {
            f"awareness_{rule_id}"
            for rule_id in rule_ids
        }

        recommendation_ids = {
            f"rec_{rule_id}"
            for rule_id in rule_ids
        }

        selected_awareness = [
            item for item in awareness
            if item.audience == "personalized"
            and item.awareness_id in awareness_ids
        ]

        selected_recommendations = [
            item for item in recommendations
            if item.audience == "personalized"
            and item.recommendation_id
            in recommendation_ids
        ]

        # Merge only when a context-aware rule exists.
        if not any(
            item.awareness_id.startswith("awareness_CR")
            for item in selected_awareness
        ):
            continue

        if len(selected_awareness) < 2:
            continue

        awareness_rules = {
            item.awareness_id.removeprefix("awareness_")
            for item in selected_awareness
        }

        recommendation_rules = {
            item.recommendation_id.removeprefix("rec_")
            for item in selected_recommendations
        }

        if awareness_rules != recommendation_rules:
            raise ValueError(
                "Security output groups are inconsistent."
            )

        claim_ids = collect_references(
            selected_awareness,
            "claim_ids",
        )

        relation_ids = collect_references(
            selected_awareness,
            "relation_ids",
        )

        if set(claim_ids) != set(collect_references(
            selected_recommendations,
            "claim_ids",
        )):
            raise ValueError(
                "Security claim references are inconsistent."
            )

        if set(relation_ids) != set(collect_references(
            selected_recommendations,
            "relation_ids",
        )):
            raise ValueError(
                "Security relation references are inconsistent."
            )
        semantics = consolidate_semantics(
            tuple(
                item.awareness_id.removeprefix(
                    "awareness_"
                )
                for item in selected_awareness
            )
        )
        merged_awareness = RiskAwareness(
            awareness_id=f"awareness_{group_id}",
            audience="personalized",
            title=title,
            explanation=semantics.explanation,
            safety_checks=list(
                semantics.safety_checks
            ),
            claim_ids=claim_ids,
            relation_ids=relation_ids,
        )
        merged_recommendation = SecurityRecommendation(
            recommendation_id=f"rec_{group_id}",
            audience="personalized",
            title=title,
            description=semantics.description,
            claim_ids=claim_ids,
            relation_ids=relation_ids,
        )
        awareness = [
            item for item in awareness
            if item not in selected_awareness
        ] + [merged_awareness]

        recommendations = [
            item for item in recommendations
            if item not in selected_recommendations
        ] + [merged_recommendation]

    # Keep general recommendations at the end.
    recommendations = [
        item for item in recommendations
        if item.audience == "personalized"
    ] + [
        item for item in recommendations
        if item.audience == "general"
    ]

    return awareness, recommendations

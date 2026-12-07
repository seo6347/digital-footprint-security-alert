"""Generate evidence-linked security recommendations for v0.3."""

from dfsa.contracts.v03.analysis import SecurityRecommendation

from .rules_v03 import RuleMatch


RECOMMENDATION_TEMPLATES = {
    "identity": {
        "title": "Verify personal identity",
        "description": (
            "Independently verify unexpected requests. "
            "Do not rely solely on familiar names "
            "or publicly documented roles."
        ),
    },

    "contact": {
        "title": "Minimize public contact exposure",
        "description": (
            "Review publicly available contact information "
            "and remove unnecessary personal details. "
            "Use institutional contact channels when appropriate."
        ),
    },

    "affiliation": {
        "title": "Verify institutional requests",
        "description": (
            "Confirm unexpected institutional requests "
            "through established official communication channels."
        ),
    },

    "relationship": {
        "title": "Verify trust-based requests",
        "description": (
            "Independently confirm unusual requests "
            "involving academic relationships before "
            "sharing information or taking action."
        ),
    },

    "interest": {
        "title": "Verify research-related communication",
        "description": (
            "Check the legitimacy of unfamiliar links, "
            "attachments, and invitations even when "
            "they appear relevant to research interests."
        ),
    },

    "activity": {
        "title": "Review public activity information",
        "description": (
            "Regularly review publicly shared activity "
            "records and limit unnecessary disclosure."
        ),
    },

    "account": {
        "title": "Strengthen account security",
        "description": (
            "Enable multi-factor authentication, "
            "use unique passwords, and review "
            "account privacy and security settings."
        ),
    },

    "temporal": {
        "title": "Limit unnecessary temporal disclosure",
        "description": (
            "Review publicly available dated records "
            "and limit unnecessary disclosure of "
            "current schedules or availability."
        ),
    },
}


def build_security_recommendations(
    matches: list[RuleMatch],
) -> list[SecurityRecommendation]:

    recommendations = []

    for match in matches:

        template = RECOMMENDATION_TEMPLATES[
            match.category
        ]

        recommendations.append(
            SecurityRecommendation(
                recommendation_id=f"rec_{match.rule_id}",
                audience="personalized",
                title=template["title"],
                description=template["description"],
                claim_ids=list(match.claim_ids),
                relation_ids=list(match.relation_ids),
            )
        )

    # General advice does not require personal evidence.
    recommendations.append(
        SecurityRecommendation(
            recommendation_id="rec_general",
            audience="general",
            title="Maintain general security awareness",
            description=(
                "Keep software updated, "
                "review privacy settings regularly, "
                "and report suspicious communications "
                "through official channels."
            ),
            claim_ids=[],
            relation_ids=[],
        )
    )

    return recommendations

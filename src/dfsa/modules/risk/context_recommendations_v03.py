"""Context-aware security recommendations for DFSA v0.3."""

from dfsa.contracts.v03.analysis import (
    AnalysisRequest,
    SecurityRecommendation,
)

from .context_rules_v03 import ContextRuleMatch
from .evidence_v03 import resolve_evidence


CONTEXT_RECOMMENDATION_TEMPLATES = {
    "disclosure_review": {
        "title": "Minimize Combined Personal Disclosure",
        "description": (
            "Review identity and contact information "
            "published across approved public sources. "
            "Retain only details necessary for legitimate "
            "professional communication and request "
            "removal of unnecessary information where "
            "appropriate."
        ),
    },

    "channel_verification": {
        "title": "Verify Official Communication Channels",
        "description": (
            "Independently verify unexpected requests "
            "using a previously trusted official channel. "
            "Do not rely solely on publicly listed contact "
            "details or claimed institutional affiliation "
            "to authenticate a sender."
        ),
    },

    "relationship_verification": {
        "title": "Verify Relationship-based Requests",
        "description": (
            "Confirm requests that refer to advisors "
            "or known professional relationships through "
            "an independently trusted communication "
            "channel before sharing sensitive information "
            "or performing requested actions."
        ),
    },

    "historical_activity": {
        "title": "Review Historical Activity Records",
        "description": (
            "Clearly distinguish past activities from "
            "current roles and commitments. Review "
            "outdated public records and request "
            "correction or clarification when appropriate."
        ),
    },

    "future_activity_review": {
        "title": "Review Future Activity Disclosure",
        "description": (
            "Evaluate whether future-dated activity "
            "information needs to remain publicly "
            "accessible. Confirm event details through "
            "official sources and avoid unnecessary "
            "disclosure of additional personal details."
        ),
    },

    "temporal_uncertainty": {
        "title": "Clarify Uncertain Temporal Information",
        "description": (
            "Review records with incomplete dates "
            "or unspecified end dates. Clarify their "
            "validity through authoritative sources "
            "rather than assuming that historical "
            "information remains current."
        ),
    },

    "account_privacy_review": {
        "title": "Strengthen Public Account Privacy",
        "description": (
            "Review public account visibility, profile "
            "information, and available security settings. "
            "Enable multi-factor authentication where "
            "supported and remove unnecessary public "
            "personal information."
        ),
    },
}


def build_context_recommendations(
    request: AnalysisRequest,
    matches: list[ContextRuleMatch],
) -> list[SecurityRecommendation]:

    results = []

    for match in matches:

        template = CONTEXT_RECOMMENDATION_TEMPLATES[
            match.category
        ]

        evidence = resolve_evidence(
            request,
            claim_ids=match.claim_ids,
            relation_ids=match.relation_ids,
        )

        if not evidence.evidence:
            raise ValueError(
                "Context recommendation requires evidence."
            )

        results.append(
            SecurityRecommendation(
                recommendation_id=f"rec_{match.rule_id}",
                audience="personalized",
                title=template["title"],
                description=template["description"],
                claim_ids=list(evidence.claim_ids),
                relation_ids=list(evidence.relation_ids),
            )
        )

    return results

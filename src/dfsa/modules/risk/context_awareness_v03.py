"""Context-aware security awareness for DFSA v0.3."""

from dfsa.contracts.v03.analysis import (
    AnalysisRequest,
    RiskAwareness,
)

from .context_rules_v03 import ContextRuleMatch
from .evidence_v03 import resolve_evidence


CONTEXT_AWARENESS_TEMPLATES = {
    "disclosure_review": {
        "title": "Combined Personal Information Exposure",
        "explanation": (
            "The verified public context contains both "
            "identity and contact information. "
            "Review whether the combined disclosure "
            "is necessary for its intended purpose."
        ),
        "safety_checks": (
            "Review the scope of publicly available "
            "personal information.",
            "Remove unnecessary personal details "
            "where appropriate.",
        ),
    },

    "channel_verification": {
        "title": "Communication Channel Verification",
        "explanation": (
            "Verified contact and affiliation information "
            "is present in the public context. "
            "Public contact details alone do not "
            "authenticate an incoming request."
        ),
        "safety_checks": (
            "Verify unexpected requests through "
            "an independently trusted official channel.",
            "Confirm sensitive requests before responding.",
        ),
    },

    "relationship_verification": {
        "title": "Relationship-based Request Verification",
        "explanation": (
            "The verified context contains advisor-related "
            "information. A reference to a known "
            "relationship does not establish the "
            "authenticity of a request or its sender."
        ),
        "safety_checks": (
            "Independently verify requests referring "
            "to known professional relationships.",
            "Do not treat familiarity as authentication.",
        ),
    },

    "historical_activity": {
        "title": "Historical Activity Context",
        "explanation": (
            "The verified context contains historical "
            "activity records. These records do not "
            "establish current participation, availability, "
            "or an ongoing schedule."
        ),
        "safety_checks": (
            "Distinguish historical records from "
            "current activities.",
            "Review outdated public information "
            "where appropriate.",
        ),
    },

    "future_activity_review": {
        "title": "Future-dated Activity Disclosure",
        "explanation": (
            "The verified context contains future-dated "
            "activity information. The recorded dates "
            "do not guarantee that the activity will "
            "take place as described."
        ),
        "safety_checks": (
            "Review whether future activity details "
            "need to remain public.",
            "Confirm event information through "
            "official sources.",
        ),
    },

    "temporal_uncertainty": {
        "title": "Uncertain Temporal Context",
        "explanation": (
            "The verified context contains temporal "
            "information whose current validity cannot "
            "be determined from the available dates. "
            "An incomplete date or missing end date "
            "does not establish continuity."
        ),
        "safety_checks": (
            "Check whether the public information "
            "is still accurate.",
            "Avoid treating incomplete dates as "
            "confirmed current information.",
        ),
    },

    "account_privacy_review": {
        "title": "Public Account Privacy",
        "explanation": (
            "The verified context includes public "
            "account information. Its presence does "
            "not establish account ownership beyond "
            "the verified claim or indicate compromise."
        ),
        "safety_checks": (
            "Review public account visibility settings.",
            "Enable available account security controls.",
        ),
    },
}


def build_context_awareness(
    request: AnalysisRequest,
    matches: list[ContextRuleMatch],
) -> list[RiskAwareness]:

    results = []

    for match in matches:

        template = CONTEXT_AWARENESS_TEMPLATES[
            match.category
        ]

        evidence = resolve_evidence(
            request,
            claim_ids=match.claim_ids,
            relation_ids=match.relation_ids,
        )

        if not evidence.evidence:
            raise ValueError(
                "Context awareness requires evidence."
            )

        results.append(
            RiskAwareness(
                awareness_id=f"awareness_{match.rule_id}",
                audience="personalized",
                title=template["title"],
                explanation=template["explanation"],
                safety_checks=list(
                    template["safety_checks"]
                ),
                claim_ids=list(evidence.claim_ids),
                relation_ids=list(evidence.relation_ids),
            )
        )

    return results

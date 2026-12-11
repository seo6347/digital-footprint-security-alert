"""Generate evidence-linked security risk awareness for v0.3."""

from dfsa.contracts.v03.analysis import RiskAwareness

from .rules_v03 import RuleMatch


AWARENESS_TEMPLATES = {
    "identity": {
        "title": "Identity impersonation risk",
        "explanation": (
            "Public identity information may increase "
            "exposure to impersonation. Familiar names "
            "and roles do not establish authenticity."
        ),
        "safety_checks": [
            "Verify identities independently.",
            "Do not trust requests based only on names or roles.",
        ],
    },

    "contact": {
        "title": "Public contact information risk",
        "explanation": (
            "Public contact information may increase "
            "exposure to unwanted or fraudulent communication."
        ),
        "safety_checks": [
            "Review publicly available contact information.",
            "Report suspicious communication.",
        ],
    },

    "affiliation": {
        "title": "Organization impersonation risk",
        "explanation": (
            "Publicly verified affiliation information may "
            "increase exposure to institutional impersonation."
        ),
        "safety_checks": [
            "Verify requests through official channels.",
            "Check the authenticity of institutional messages.",
        ],
    },

    "relationship": {
        "title": "Trust relationship risk",
        "explanation": (
            "Publicly documented personal relationships "
            "may increase exposure to trust-based "
            "social engineering."
        ),
        "safety_checks": [
            "Independently confirm unexpected requests.",
            "Do not rely solely on claimed relationships.",
        ],
    },

    "interest": {
        "title": "Public interest information risk",
        "explanation": (
            "Public research interests may increase exposure "
            "to personalized fraudulent communication."
        ),
        "safety_checks": [
            "Verify unfamiliar research-related communications.",
            "Avoid opening unverified links or attachments.",
        ],
    },

    "activity": {
        "title": "Public activity information risk",
        "explanation": (
            "Public activity records may reveal more "
            "personal context than intended."
        ),
        "safety_checks": [
            "Review publicly shared activity details.",
            "Verify unexpected activity-related communications.",
        ],
    },

    "account": {
        "title": "Online account exposure risk",
        "explanation": (
            "Public account information may increase "
            "exposure to account-related security threats."
        ),
        "safety_checks": [
            "Enable multi-factor authentication.",
            "Access accounts through official websites.",
        ],
    },

    "temporal": {
        "title": "Public temporal information risk",
        "explanation": (
            "Publicly documented dates and periods may "
            "reveal personal history or activity patterns. "
            "Historical records do not establish current "
            "availability or schedules."
        ),
        "safety_checks": [
            "Review the visibility of dated personal records.",
            "Avoid unnecessary real-time information disclosure.",
        ],
    },
}


def build_security_risk_awareness(
    matches: list[RuleMatch],
) -> list[RiskAwareness]:

    awareness = []

    for match in matches:

        template = AWARENESS_TEMPLATES[match.category]

        awareness.append(
            RiskAwareness(
                awareness_id=f"awareness_{match.rule_id}",
                audience="personalized",
                title=template["title"],
                explanation=template["explanation"],
                safety_checks=template["safety_checks"].copy(),
                claim_ids=list(match.claim_ids),
                relation_ids=list(match.relation_ids),
            )
        )

    return awareness

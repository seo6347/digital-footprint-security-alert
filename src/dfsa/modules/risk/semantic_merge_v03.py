"""Rule-based semantic consolidation for DFSA v0.3."""

from dataclasses import dataclass


@dataclass(frozen=True)
class SemanticRule:
    facts: tuple[str, ...]
    actions: tuple[str, ...]


@dataclass(frozen=True)
class ConsolidatedText:
    explanation: str
    safety_checks: tuple[str, ...]
    description: str


FACTS = {
    "identity": (
        "Public identity information may enable "
        "impersonation."
    ),
    "contact": (
        "Public contact information may expose users "
        "to unwanted or fraudulent communication."
    ),
    "affiliation": (
        "Public affiliation information may enable "
        "institutional impersonation."
    ),
    "relationship": (
        "Public professional relationships may expose "
        "users to trust-based social engineering."
    ),
    "activity": (
        "Public activity records may reveal more "
        "personal context than intended."
    ),
    "account": (
        "Public account information may increase "
        "exposure to account-related threats."
    ),
    "temporal": (
        "Published dates and periods may reveal "
        "personal history or activity patterns."
    ),
    "combined_disclosure": (
        "The verified context contains both identity "
        "and contact information."
    ),
    "contact_affiliation": (
        "Verified contact and affiliation information "
        "is present in the public context."
    ),
    "authentication": (
        "Familiar names, roles, contact details, "
        "and claimed affiliations do not authenticate "
        "a sender."
    ),
    "advisor": (
        "Advisor-related information does not establish "
        "the authenticity of a request."
    ),
    "historical": (
        "Historical records do not establish current "
        "participation, availability, or schedules."
    ),
    "future": (
        "Future-dated activity records do not guarantee "
        "that the activity will occur as described."
    ),
    "uncertain": (
        "Incomplete dates or missing end dates do not "
        "establish that information remains current."
    ),
    "account_limit": (
        "Public account information does not establish "
        "ownership beyond the verified claim or "
        "indicate compromise."
    ),
}


ACTIONS = {
    "verify_request": (
        "Verify unexpected or sensitive requests through "
        "an independently trusted official channel."
    ),
    "minimize_contact": (
        "Remove unnecessary public contact details "
        "and use institutional channels when appropriate."
    ),
    "minimize_disclosure": (
        "Retain only personal information necessary "
        "for legitimate professional purposes."
    ),
    "report": (
        "Report suspicious communications."
    ),
    "verify_relationship": (
        "Confirm relationship-based requests before "
        "sharing sensitive information or taking action."
    ),
    "review_activity": (
        "Review public activity records regularly "
        "and limit unnecessary disclosure."
    ),
    "verify_activity": (
        "Independently verify unexpected "
        "activity-related communications."
    ),
    "review_history": (
        "Distinguish historical records from current "
        "activities and request corrections when needed."
    ),
    "limit_schedule": (
        "Limit unnecessary disclosure of current "
        "schedules or availability."
    ),
    "review_future": (
        "Review the need for public future activity "
        "details and confirm them through official sources."
    ),
    "clarify_dates": (
        "Clarify uncertain dates and record validity "
        "through authoritative sources."
    ),
    "review_account": (
        "Review public account visibility and "
        "privacy settings."
    ),
    "secure_account": (
        "Enable multi-factor authentication where "
        "available and use unique passwords."
    ),
    "official_account": (
        "Access accounts through official websites."
    ),
}


RULE_SEMANTICS = {
    "R01": SemanticRule(
        ("identity", "authentication"),
        ("verify_request",),
    ),
    "R02": SemanticRule(
        ("contact",),
        ("minimize_contact", "report"),
    ),
    "R03": SemanticRule(
        ("affiliation",),
        ("verify_request",),
    ),
    "R04": SemanticRule(
        ("relationship",),
        ("verify_relationship",),
    ),
    "R06": SemanticRule(
        ("activity",),
        ("review_activity", "verify_activity"),
    ),
    "R07": SemanticRule(
        ("account",),
        (
            "review_account",
            "secure_account",
            "official_account",
        ),
    ),
    "R08": SemanticRule(
        ("temporal", "historical"),
        ("review_activity", "limit_schedule"),
    ),
    "CR01": SemanticRule(
        ("combined_disclosure",),
        ("minimize_disclosure",),
    ),
    "CR02": SemanticRule(
        ("contact_affiliation", "authentication"),
        ("verify_request",),
    ),
    "CR03": SemanticRule(
        ("advisor",),
        ("verify_relationship",),
    ),
    "CR04": SemanticRule(
        ("historical",),
        ("review_history",),
    ),
    "CR05": SemanticRule(
        ("future",),
        ("review_future",),
    ),
    "CR06": SemanticRule(
        ("uncertain",),
        ("clarify_dates",),
    ),
    "CR07": SemanticRule(
        ("account_limit",),
        ("review_account", "secure_account"),
    ),
}


def consolidate_semantics(
    rule_ids: tuple[str, ...],
) -> ConsolidatedText:

    if not rule_ids:
        raise ValueError(
            "Semantic consolidation requires rules."
        )

    fact_keys = []
    action_keys = []

    for rule_id in rule_ids:

        semantics = RULE_SEMANTICS[rule_id]

        fact_keys.extend(semantics.facts)
        action_keys.extend(semantics.actions)

    fact_keys = tuple(dict.fromkeys(fact_keys))
    action_keys = tuple(dict.fromkeys(action_keys))

    explanation = " ".join(
        FACTS[key]
        for key in fact_keys
    )

    checks = tuple(
        ACTIONS[key]
        for key in action_keys
    )

    description = " ".join(checks)

    return ConsolidatedText(
        explanation=explanation,
        safety_checks=checks,
        description=description,
    )

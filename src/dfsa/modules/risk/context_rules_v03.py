"""Context-aware defensive rules for DFSA v0.3."""

from dataclasses import dataclass

from dfsa.contracts.common import ExposureType
from dfsa.contracts.v03.profiling import RelationKind

from .context_v03 import AnalyzedContext
from .temporal_v03 import TemporalStatus


@dataclass(frozen=True)
class ContextRuleMatch:
    rule_id: str
    category: str
    claim_ids: tuple[str, ...]
    relation_ids: tuple[str, ...]


def match_context_rules(
    context: AnalyzedContext,
) -> list[ContextRuleMatch]:

    if not context.membership_verified:
        return []

    matches = []

    def add_match(
        rule_id,
        category,
        claims=(),
        relations=(),
    ):
        claim_ids = tuple(dict.fromkeys(
            item.claim_id for item in claims
        ))

        relation_ids = tuple(dict.fromkeys(
            item.relation_id for item in relations
        ))

        if claim_ids or relation_ids:
            matches.append(
                ContextRuleMatch(
                    rule_id=rule_id,
                    category=category,
                    claim_ids=claim_ids,
                    relation_ids=relation_ids,
                )
            )

    identity = tuple(
        item for item in context.claims
        if item.exposure_type == ExposureType.IDENTITY
    )

    contact = tuple(
        item for item in context.claims
        if item.exposure_type == ExposureType.CONTACT
    )

    affiliation = tuple(
        item for item in context.claims
        if item.exposure_type == ExposureType.AFFILIATION
    )

    membership = tuple(
        item for item in context.relations
        if item.kind == RelationKind.MEMBER_OF
    )

    advisors = tuple(
        item for item in context.claims
        if (
            item.exposure_type == ExposureType.RELATIONSHIP
            and item.subtype == "advisor"
        )
    )

    advisor_relations = tuple(
        item for item in context.relations
        if item.kind == RelationKind.ADVISED_BY
    )

    activities = tuple(
        item for item in context.claims
        if item.exposure_type == ExposureType.ACTIVITY
    )

    activity_relations = tuple(
        item for item in context.relations
        if item.kind == RelationKind.PARTICIPATED_IN
    )

    accounts = tuple(
        item for item in context.claims
        if item.exposure_type == ExposureType.ACCOUNT
    )

    # CR01: Review the combined disclosure scope.
    if identity and contact:
        add_match(
            "CR01",
            "disclosure_review",
            claims=identity + contact,
        )

    # CR02: Verify communication channels.
    if contact and (affiliation or membership):
        add_match(
            "CR02",
            "channel_verification",
            claims=contact + affiliation,
            relations=membership,
        )

    # CR03: Verify requests referring to known relationships.
    if advisors or advisor_relations:
        add_match(
            "CR03",
            "relationship_verification",
            claims=advisors,
            relations=advisor_relations,
        )

    # CR04: Historical activity is not current activity.
    add_match(
        "CR04",
        "historical_activity",
        claims=tuple(
            item for item in activities
            if item.temporal_status
            == TemporalStatus.HISTORICAL
        ),
        relations=tuple(
            item for item in activity_relations
            if item.temporal_status
            == TemporalStatus.HISTORICAL
        ),
    )

    # CR05: Review future-dated public information.
    add_match(
        "CR05",
        "future_activity_review",
        claims=tuple(
            item for item in activities
            if item.temporal_status
            == TemporalStatus.FUTURE
        ),
        relations=tuple(
            item for item in activity_relations
            if item.temporal_status
            == TemporalStatus.FUTURE
        ),
    )

    # CR06: Explicit but uncertain temporal information.
    add_match(
        "CR06",
        "temporal_uncertainty",
        claims=tuple(
            item for item in context.claims
            if item.has_temporal
            and item.temporal_status
            == TemporalStatus.UNKNOWN
        ),
        relations=tuple(
            item for item in context.relations
            if item.has_temporal
            and item.temporal_status
            == TemporalStatus.UNKNOWN
        ),
    )

    # CR07: Review public account privacy settings.
    add_match(
        "CR07",
        "account_privacy_review",
        claims=accounts,
    )

    return matches

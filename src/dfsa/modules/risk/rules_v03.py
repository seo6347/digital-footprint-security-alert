"""Evidence-linked defensive risk rules for DFSA v0.3."""

from dataclasses import dataclass

from dfsa.contracts.common import ExposureType

from dfsa.contracts.v03.profiling import (
    ContextBundle,
    MembershipStatus,
    TaxonomyContent,
    RelationKind,
)


@dataclass(frozen=True)
class RuleDefinition:
    rule_id: str
    category: str
    claim_types: frozenset[ExposureType]
    relation_kinds: frozenset[RelationKind]
    match_temporal: bool = False


@dataclass(frozen=True)
class RuleMatch:
    rule_id: str
    category: str
    claim_ids: tuple[str, ...]
    relation_ids: tuple[str, ...]


RULES = (
    RuleDefinition(
        "R01",
        "identity",
        frozenset({ExposureType.IDENTITY}),
        frozenset(),
    ),
    RuleDefinition(
        "R02",
        "contact",
        frozenset({ExposureType.CONTACT}),
        frozenset(),
    ),
    RuleDefinition(
        "R03",
        "affiliation",
        frozenset({ExposureType.AFFILIATION}),
        frozenset({RelationKind.MEMBER_OF}),
    ),
    RuleDefinition(
        "R04",
        "relationship",
        frozenset({ExposureType.RELATIONSHIP}),
        frozenset({RelationKind.ADVISED_BY}),
    ),
    RuleDefinition(
        "R05",
        "interest",
        frozenset({ExposureType.INTEREST}),
        frozenset({RelationKind.INTERESTED_IN}),
    ),
    RuleDefinition(
        "R06",
        "activity",
        frozenset({ExposureType.ACTIVITY}),
        frozenset({RelationKind.PARTICIPATED_IN}),
    ),
    RuleDefinition(
        "R07",
        "account",
        frozenset({ExposureType.ACCOUNT}),
        frozenset(),
    ),
    RuleDefinition(
        "R08",
        "temporal",
        frozenset({ExposureType.TEMPORAL}),
        frozenset(),
        match_temporal=True,
    ),
)


def match_rules(
    context: ContextBundle,
) -> list[RuleMatch]:

    membership = context.membership

    # Only verified personal context is eligible.
    if membership.status != MembershipStatus.VERIFIED:
        return []

    subject_id = membership.subject_id

    # Exclude organization and extension claims.
    personal_claims = [
        claim
        for claim in context.claims
        if claim.owner_id == subject_id
        and isinstance(
            claim.content,
            TaxonomyContent,
        )
    ]

    # Only verified personal relations.
    personal_relations = [
        relation
        for relation in context.relations
        if relation.from_id == subject_id
    ]

    matches = []

    for rule in RULES:

        claim_ids = tuple(
            claim.claim_id
            for claim in personal_claims
            if (
                claim.content.type in rule.claim_types
                or (
                    rule.match_temporal
                    and claim.temporal is not None
                )
            )
        )

        relation_ids = tuple(
            relation.relation_id
            for relation in personal_relations
            if (
                relation.kind in rule.relation_kinds
                or (
                    rule.match_temporal
                    and relation.temporal is not None
                )
            )
        )

        if not claim_ids and not relation_ids:
            continue

        matches.append(
            RuleMatch(
                rule_id=rule.rule_id,
                category=rule.category,
                claim_ids=claim_ids,
                relation_ids=relation_ids,
            )
        )

    return matches

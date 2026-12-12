"""Analyze verified personal context for defensive risk assessment."""

from dataclasses import dataclass
from datetime import date

from dfsa.contracts.common import ExposureType

from dfsa.contracts.v03.profiling import (
    ContextBundle,
    MembershipStatus,
    TaxonomyContent,
    RelationKind,
)

from .temporal_v03 import (
    TemporalStatus,
    classify_temporal,
)


@dataclass(frozen=True)
class AnalyzedClaim:
    claim_id: str
    exposure_type: ExposureType
    subtype: str | None
    temporal_status: TemporalStatus
    evidence_ids: tuple[str, ...]
    has_temporal: bool


@dataclass(frozen=True)
class AnalyzedRelation:
    relation_id: str
    kind: RelationKind
    temporal_status: TemporalStatus
    evidence_ids: tuple[str, ...]
    has_temporal: bool


@dataclass(frozen=True)
class AnalyzedContext:
    membership_verified: bool
    claims: tuple[AnalyzedClaim, ...]
    relations: tuple[AnalyzedRelation, ...]

    @property
    def claim_types(self) -> frozenset[ExposureType]:
        return frozenset(
            claim.exposure_type
            for claim in self.claims
        )

    @property
    def relation_kinds(self) -> frozenset[RelationKind]:
        return frozenset(
            relation.kind
            for relation in self.relations
        )


def analyze_context(
    context: ContextBundle,
    reference_date: date,
) -> AnalyzedContext:

    if context.membership.status != MembershipStatus.VERIFIED:
        return AnalyzedContext(
            membership_verified=False,
            claims=(),
            relations=(),
        )

    subject_id = context.membership.subject_id

    claims = tuple(
        AnalyzedClaim(
            claim_id=claim.claim_id,
            exposure_type=claim.content.type,
            subtype=claim.content.subtype,
            temporal_status=classify_temporal(
                claim.temporal,
                reference_date,
            ),
            evidence_ids=tuple(claim.evidence_ids),
            has_temporal=claim.temporal is not None,
        )
        for claim in context.claims
        if (
            claim.owner_id == subject_id
            and isinstance(
                claim.content,
                TaxonomyContent,
            )
        )
    )

    relations = tuple(
        AnalyzedRelation(
            relation_id=relation.relation_id,
            kind=relation.kind,
            temporal_status=classify_temporal(
                relation.temporal,
                reference_date,
            ),
            evidence_ids=tuple(relation.evidence_ids),
            has_temporal=relation.temporal is not None,
        )
        for relation in context.relations
        if relation.from_id == subject_id
    )

    return AnalyzedContext(
        membership_verified=True,
        claims=claims,
        relations=relations,
    )

"""Resolve existing evidence references for DFSA v0.3."""

from dataclasses import dataclass

from dfsa.contracts.v03.analysis import AnalysisRequest
from dfsa.contracts.v03.profiling import (
    MembershipStatus,
    TaxonomyContent,
)


@dataclass(frozen=True)
class ResolvedEvidence:
    evidence_id: str
    snapshot_id: str
    source_id: str


@dataclass(frozen=True)
class EvidenceSummary:
    claim_ids: tuple[str, ...]
    relation_ids: tuple[str, ...]
    evidence: tuple[ResolvedEvidence, ...]

    @property
    def evidence_ids(self) -> tuple[str, ...]:
        return tuple(
            item.evidence_id
            for item in self.evidence
        )

    @property
    def snapshot_ids(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(
            item.snapshot_id
            for item in self.evidence
        ))

    @property
    def source_ids(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(
            item.source_id
            for item in self.evidence
        ))


def resolve_evidence(
    request: AnalysisRequest,
    claim_ids: tuple[str, ...] = (),
    relation_ids: tuple[str, ...] = (),
) -> EvidenceSummary:

    context = request.context

    claim_ids = tuple(dict.fromkeys(claim_ids))
    relation_ids = tuple(dict.fromkeys(relation_ids))

    if not claim_ids and not relation_ids:
        return EvidenceSummary(
            claim_ids=(),
            relation_ids=(),
            evidence=(),
        )

    if context.membership.status != MembershipStatus.VERIFIED:
        raise ValueError(
            "Personal evidence requires verified membership."
        )

    subject_id = context.membership.subject_id

    claims = {
        claim.claim_id: claim
        for claim in context.claims
        if claim.owner_id == subject_id
        and isinstance(claim.content, TaxonomyContent)
    }

    relations = {
        relation.relation_id: relation
        for relation in context.relations
        if relation.from_id == subject_id
    }

    evidence_index = {
        item.evidence_id: item
        for item in context.evidence
    }

    snapshots = {
        item.snapshot_id: item
        for item in request.snapshots
    }

    source_ids = {
        item.source_id
        for item in request.sources
    }

    evidence_ids = []

    for claim_id in claim_ids:

        if claim_id not in claims:
            raise ValueError(
                "Invalid personal claim reference."
            )

        evidence_ids.extend(
            claims[claim_id].evidence_ids
        )

    for relation_id in relation_ids:

        if relation_id not in relations:
            raise ValueError(
                "Invalid personal relation reference."
            )

        evidence_ids.extend(
            relations[relation_id].evidence_ids
        )

    resolved = []

    for evidence_id in dict.fromkeys(evidence_ids):

        item = evidence_index.get(evidence_id)

        if item is None:
            raise ValueError(
                "Unknown evidence reference."
            )

        snapshot = snapshots.get(item.snapshot_id)

        if snapshot is None:
            raise ValueError(
                "Unknown snapshot reference."
            )

        if snapshot.source_id not in source_ids:
            raise ValueError(
                "Unknown source reference."
            )

        resolved.append(
            ResolvedEvidence(
                evidence_id=item.evidence_id,
                snapshot_id=item.snapshot_id,
                source_id=snapshot.source_id,
            )
        )

    return EvidenceSummary(
        claim_ids=claim_ids,
        relation_ids=relation_ids,
        evidence=tuple(resolved),
    )

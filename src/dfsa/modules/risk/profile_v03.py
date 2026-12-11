"""Build personal and organization context views for DFSA v0.3."""

from dfsa.contracts.v03.analysis import (
    ContextView,
    PersonalProfile,
)
from dfsa.contracts.v03.profiling import (
    ContextBundle,
    MembershipStatus,
)


def build_personal_profile(
    context: ContextBundle,
) -> PersonalProfile | None:

    membership = context.membership

    if membership.status != MembershipStatus.VERIFIED:
        return None

    subject_id = membership.subject_id

    claim_ids = [
        claim.claim_id
        for claim in context.claims
        if claim.owner_id == subject_id
    ]

    relation_ids = [
        relation.relation_id
        for relation in context.relations
        if relation.from_id == subject_id
    ]

    return PersonalProfile(
        membership_method=membership.method,
        claim_ids=claim_ids,
        relation_ids=relation_ids,
    )


def build_organization_context(
    context: ContextBundle,
) -> ContextView | None:

    laboratory_id = context.membership.laboratory_id

    claim_ids = [
        claim.claim_id
        for claim in context.claims
        if claim.owner_id == laboratory_id
    ]

    relation_ids = [
        relation.relation_id
        for relation in context.relations
        if relation.from_id == laboratory_id
    ]

    if not claim_ids and not relation_ids:
        return None

    return ContextView(
        claim_ids=claim_ids,
        relation_ids=relation_ids,
    )

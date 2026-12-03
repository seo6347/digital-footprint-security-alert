"""Membership decisions and grounded context at the Module B boundary."""

import re
from calendar import monthrange
from datetime import date
from enum import Enum
from typing import Annotated, Literal, Self

from pydantic import Field, StringConstraints, model_validator

from ..common import ExposureType
from .common import (
    ID, ContractModel, Count, ErrorDetail, RequestContract, Status, SubjectRef, Text,
    require_refs, require_same_request, unique_ids, validate_stage_errors,
)
from .discovery import LaboratoryApproval
from .exploration import SnapshotRef, SourceRef, validate_acquisition

References = Annotated[list[ID], Field(min_length=1)]
Quote = Annotated[str, StringConstraints(pattern=r"\S")]


class Evidence(ContractModel):
    evidence_id: ID
    snapshot_id: ID
    block_id: Count
    start: Count
    end: Count
    quote: Quote
    text_id: Count | None = None
    attribute: Literal["alt", "href", "src"] | None = None

    @model_validator(mode="after")
    def validate_locator(self) -> Self:
        if self.end <= self.start or (self.text_id is None) == (self.attribute is None):
            raise ValueError("Evidence needs a nonempty span and exactly one locator")
        return self


def _require_consistent_evidence(*groups: list[Evidence]):
    by_id: dict[str, Evidence] = {}
    for records in groups:
        for item in records:
            if by_id.setdefault(item.evidence_id, item) != item:
                raise ValueError("An Evidence ID must identify the same complete record within the request")


class MembershipStatus(str, Enum):
    VERIFIED = "verified"
    NEEDS_CONFIRMATION = "needs_confirmation"
    UNVERIFIED = "unverified"
    CONFLICT = "conflict"


class MembershipMethod(str, Enum):
    WEB_EXACT_EMAIL = "web_exact_email"
    USER_CONFIRMED = "user_confirmed"


class MembershipSummary(ContractModel):
    status: MembershipStatus
    method: MembershipMethod | None = None

    @model_validator(mode="after")
    def validate_method(self) -> Self:
        if (self.status == MembershipStatus.VERIFIED) != (self.method is not None):
            raise ValueError("A verification method is required exactly when membership is verified")
        return self


class Membership(MembershipSummary):
    subject_id: ID
    laboratory_id: ID
    reason: ID | None = None
    evidence_ids: list[ID] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_decision(self) -> Self:
        if self.status != MembershipStatus.UNVERIFIED and not self.evidence_ids:
            raise ValueError("Verified membership, confirmation and conflict decisions require evidence")
        return self


class MemberCandidate(ContractModel):
    candidate_id: ID
    label: Text
    evidence_ids: References


class MemberConfirmationOffer(RequestContract):
    """Candidates and minimal evidence produced by Module B."""

    subject_id: ID
    laboratory_id: ID
    candidates: list[MemberCandidate] = Field(min_length=1)
    evidence: list[Evidence] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_candidates(self) -> Self:
        unique_ids(self.candidates, "candidate_id")
        evidence_ids = unique_ids(self.evidence, "evidence_id")
        for candidate in self.candidates:
            require_refs(candidate.evidence_ids, evidence_ids, "Member candidate")
        if {ref for candidate in self.candidates for ref in candidate.evidence_ids} != evidence_ids:
            raise ValueError("Confirmation offer can only publish evidence used by its candidates")
        return self

    def _require_eligible_membership(self, membership: Membership):
        if (membership.status != MembershipStatus.NEEDS_CONFIRMATION
                or (self.subject_id, self.laboratory_id) != (membership.subject_id, membership.laboratory_id)):
            raise ValueError("Membership is not eligible for this confirmation")

    def _validate_snapshots(self, snapshots: list[SnapshotRef]):
        snapshot_ids = {snapshot.snapshot_id for snapshot in snapshots}
        if any(item.snapshot_id not in snapshot_ids for item in self.evidence):
            raise ValueError("Confirmation offer references an unknown snapshot")


class ConfirmationRequest(MemberConfirmationOffer):
    """Candidate offer published by Service at the current session revision."""

    revision: Count

    def validate_against(self, candidate_offer: MemberConfirmationOffer):
        require_same_request(self, candidate_offer)
        if self.model_dump(exclude={"revision"}) != candidate_offer.model_dump():
            raise ValueError("Published confirmation must preserve the B candidate offer")


class ConfirmationResponse(RequestContract):
    revision: Count
    action: Literal["confirm", "reject", "defer"]
    candidate_id: ID | None = None

    @model_validator(mode="after")
    def validate_action(self) -> Self:
        if (self.action == "defer") != (self.candidate_id is None):
            raise ValueError("Confirm and reject select a candidate. Defer does not.")
        return self


def validate_confirmation(
    response: ConfirmationResponse, offer: ConfirmationRequest, membership: Membership,
) -> MemberCandidate | None:
    """Check a reply against the current server offer and decision, without changing state."""
    require_same_request(response, offer)
    if response.revision != offer.revision:
        raise ValueError("Confirmation revision is stale")
    offer._require_eligible_membership(membership)
    if response.action == "defer":
        return None
    for candidate in offer.candidates:
        if candidate.candidate_id == response.candidate_id:
            return candidate
    raise ValueError("Member candidate was not offered for this request")


class ProfileOwnership(ContractModel):
    ownership_id: ID
    subject_id: ID
    snapshot_id: ID
    region_block_id: Count
    evidence_ids: References
    region_evidence_ids: list[ID] = Field(default_factory=list)


class EntityKind(str, Enum):
    SUBJECT = "subject"
    LABORATORY = "laboratory"
    UNIVERSITY = "university"
    PERSON = "person"
    RESEARCH_TOPIC = "research_topic"
    ACTIVITY = "activity"


class Entity(ContractModel):
    entity_id: ID
    kind: EntityKind
    label: Text


def _date_bound(value: str, *, upper: bool) -> date:
    if not re.fullmatch(r"[0-9]{4}(?:-[0-9]{2}(?:-[0-9]{2})?)?", value):
        raise ValueError("Expected a year, a year and month, or a calendar date")
    parts = [int(part) for part in value.split("-")]
    year = parts[0]
    month = parts[1] if len(parts) >= 2 else (12 if upper else 1)
    day = parts[2] if len(parts) == 3 else (monthrange(year, month)[1] if upper else 1)
    return date(year, month, day)


class TemporalMeaning(ContractModel):
    kind: Literal["as_of", "event", "period"]
    start: str
    end: str | None = None

    @model_validator(mode="after")
    def validate_interval(self) -> Self:
        start = _date_bound(self.start, upper=False)
        if self.end is not None and (self.kind != "period" or _date_bound(self.end, upper=True) < start):
            raise ValueError("Only periods support an end date at or after the start")
        return self


_SUBTYPES = {
    ExposureType.IDENTITY: {"name", "role"},
    ExposureType.AFFILIATION: {"university", "laboratory"},
    ExposureType.CONTACT: {"email"},
    ExposureType.RELATIONSHIP: {"advisor", "lab_lead"},
    ExposureType.INTEREST: {"research_field"},
}
_INSTITUTION_SUBTYPES = {
    (ExposureType.INTEREST, "research_field"), (ExposureType.RELATIONSHIP, "lab_lead"),
}


class TaxonomyContent(ContractModel):
    kind: Literal["taxonomy"]
    type: ExposureType
    subtype: ID | None = None
    value: Text

    @model_validator(mode="after")
    def validate_subtype(self) -> Self:
        if self.subtype is not None and self.subtype not in _SUBTYPES.get(self.type, ()):
            raise ValueError("Unsupported exposure type and subtype combination")
        return self


class ExtensionContent(ContractModel):
    kind: Literal["extension"]
    label: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
    value: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]


class ContextClaim(ContractModel):
    claim_id: ID
    owner_id: ID
    content: Annotated[TaxonomyContent | ExtensionContent, Field(discriminator="kind")]
    evidence_ids: References
    ownership_ids: list[ID] = Field(default_factory=list)
    temporal: TemporalMeaning | None = None


class RelationKind(str, Enum):
    MEMBER_OF = "MEMBER_OF"
    PART_OF = "PART_OF"
    LED_BY = "LED_BY"
    RESEARCHES = "RESEARCHES"
    INTERESTED_IN = "INTERESTED_IN"
    PARTICIPATED_IN = "PARTICIPATED_IN"
    ADVISED_BY = "ADVISED_BY"


_RELATION_ENDPOINTS = {
    RelationKind.MEMBER_OF: (EntityKind.SUBJECT, EntityKind.LABORATORY),
    RelationKind.PART_OF: (EntityKind.LABORATORY, EntityKind.UNIVERSITY),
    RelationKind.LED_BY: (EntityKind.LABORATORY, EntityKind.PERSON),
    RelationKind.RESEARCHES: (EntityKind.LABORATORY, EntityKind.RESEARCH_TOPIC),
    RelationKind.INTERESTED_IN: (EntityKind.SUBJECT, EntityKind.RESEARCH_TOPIC),
    RelationKind.PARTICIPATED_IN: (EntityKind.SUBJECT, EntityKind.ACTIVITY),
    RelationKind.ADVISED_BY: (EntityKind.SUBJECT, EntityKind.PERSON),
}


class VerifiedRelation(ContractModel):
    relation_id: ID
    kind: RelationKind
    from_id: ID
    to_id: ID
    evidence_ids: References
    ownership_ids: list[ID] = Field(default_factory=list)
    temporal: TemporalMeaning | None = None


class ContextBundle(ContractModel):
    entities: list[Entity]
    membership: Membership
    ownerships: list[ProfileOwnership] = Field(default_factory=list)
    claims: list[ContextClaim] = Field(default_factory=list)
    evidence: list[Evidence] = Field(default_factory=list)
    relations: list[VerifiedRelation] = Field(default_factory=list)

    def has_context(self) -> bool:
        return bool(self.claims or self.relations or self.membership.status == MembershipStatus.VERIFIED)

    @model_validator(mode="after")
    def validate_context(self) -> Self:
        unique_ids(self.entities, "entity_id")
        unique_ids(self.claims, "claim_id")
        unique_ids(self.relations, "relation_id")
        evidence_ids = unique_ids(self.evidence, "evidence_id")
        ownership_ids = unique_ids(self.ownerships, "ownership_id")
        evidence = {item.evidence_id: item for item in self.evidence}
        ownerships = {item.ownership_id: item for item in self.ownerships}
        entities = {item.entity_id: item.kind for item in self.entities}
        membership = self.membership
        subject, lab = membership.subject_id, membership.laboratory_id
        if ({key for key in entities if entities[key] == EntityKind.SUBJECT} != {subject}
                or {key for key in entities if entities[key] == EntityKind.LABORATORY} != {lab}):
            raise ValueError("Context requires exactly the membership subject and laboratory")
        verified = membership.status == MembershipStatus.VERIFIED
        require_refs(membership.evidence_ids, evidence_ids, "Membership")
        for ownership in self.ownerships:
            require_refs(ownership.evidence_ids, evidence_ids, "Profile ownership")
            require_refs(ownership.region_evidence_ids, evidence_ids, "Profile region")
            if not verified or ownership.subject_id != subject or not any(
                evidence[ref].snapshot_id == ownership.snapshot_id for ref in ownership.evidence_ids
            ):
                raise ValueError("Personal ownership requires verified membership and local snapshot evidence")
            if any(evidence[ref].snapshot_id != ownership.snapshot_id for ref in ownership.region_evidence_ids):
                raise ValueError("Profile region evidence must belong to the ownership snapshot")
        for claim in self.claims:
            if claim.owner_id not in {subject, lab}:
                raise ValueError("Claim owner must be the subject or approved laboratory")
            if isinstance(claim.content, TaxonomyContent):
                category = (claim.content.type, claim.content.subtype)
                if claim.owner_id == subject and category in _INSTITUTION_SUBTYPES:
                    raise ValueError("Institutional taxonomy cannot describe the subject")
                if claim.owner_id == lab and (claim.content.type == ExposureType.CONTACT or
                                             category == (ExposureType.RELATIONSHIP, "advisor")):
                    raise ValueError("Personal taxonomy cannot describe the laboratory")
        for relation in self.relations:
            if (entities.get(relation.from_id), entities.get(relation.to_id)) != _RELATION_ENDPOINTS[relation.kind]:
                raise ValueError("Relation endpoints do not match the relation kind")
            if relation.kind == RelationKind.MEMBER_OF and (
                not verified or not set(relation.evidence_ids) <= set(membership.evidence_ids)
                or relation.ownership_ids
            ):
                raise ValueError("Membership edge must use the verified membership evidence")
        if set(entities) - {subject, lab} - {
            endpoint for relation in self.relations for endpoint in (relation.from_id, relation.to_id)
        }:
            raise ValueError("Other entities must appear in verified relations")
        attributed = [
            (claim, claim.owner_id == subject) for claim in self.claims
        ] + [
            (relation, relation.from_id == subject and relation.kind != RelationKind.MEMBER_OF)
            for relation in self.relations
        ]
        for item, needs_ownership in attributed:
            require_refs(item.evidence_ids, evidence_ids, "Claim or relation")
            require_refs(item.ownership_ids, ownership_ids, "Claim or relation ownership")
            if needs_ownership:
                supporting_ids = set(item.evidence_ids)
                if not verified or not item.ownership_ids or any(
                    supporting_ids.isdisjoint(ownerships[ref].region_evidence_ids) for ref in item.ownership_ids
                ):
                    raise ValueError("Personal attribution requires supporting evidence from each referenced ownership region")
            elif item.ownership_ids:
                raise ValueError("Only a personal claim or relation may reference personal ownership")
        used_evidence = {ref for item in (membership, *self.ownerships, *self.claims, *self.relations)
                         for ref in item.evidence_ids}
        used_evidence.update(ref for item in self.ownerships for ref in item.region_evidence_ids)
        if used_evidence != evidence_ids:
            raise ValueError("Context can only publish evidence used by its records")
        return self

    def validate_against(self, subject: SubjectRef, approval: LaboratoryApproval, snapshots: list[SnapshotRef]):
        _validate_membership_ids(self.membership, subject, approval)
        snapshot_ids = {snapshot.snapshot_id for snapshot in snapshots}
        if any(item.snapshot_id not in snapshot_ids for item in (*self.evidence, *self.ownerships)):
            raise ValueError("Context references an unknown snapshot")
        if any(entity.label != subject.name for entity in self.entities if entity.kind == EntityKind.SUBJECT):
            raise ValueError("Subject entity label disagrees with the input subject")


def _validate_membership_ids(membership: Membership, subject: SubjectRef, approval: LaboratoryApproval):
    if (membership.subject_id, membership.laboratory_id) != (subject.subject_id, approval.laboratory_id):
        raise ValueError("Membership must refer to the request subject and approved laboratory")


class ProfilingRequest(RequestContract):
    subject: SubjectRef
    approval: LaboratoryApproval
    sources: list[SourceRef]
    snapshots: list[SnapshotRef]
    membership: Membership | None = None
    membership_evidence: list[Evidence] = Field(default_factory=list)
    candidate_offer: MemberConfirmationOffer | None = None
    confirmation_offer: ConfirmationRequest | None = None
    confirmation_response: ConfirmationResponse | None = None

    @model_validator(mode="after")
    def validate_request(self) -> Self:
        require_same_request(self, self.approval)
        validate_acquisition(self.sources, self.snapshots, self.approval)
        snapshot_ids = {snapshot.snapshot_id for snapshot in self.snapshots}
        evidence_ids = unique_ids(self.membership_evidence, "evidence_id")
        refs = [] if self.membership is None else self.membership.evidence_ids
        require_refs(refs, evidence_ids, "Previous membership")
        if set(refs) != evidence_ids or any(item.snapshot_id not in snapshot_ids for item in self.membership_evidence):
            raise ValueError("Previous membership evidence must belong to the acquired snapshots")
        if self.membership is not None:
            _validate_membership_ids(self.membership, self.subject, self.approval)
        candidate_offer, published, reply = self.candidate_offer, self.confirmation_offer, self.confirmation_response
        if candidate_offer is None and published is None and reply is None:
            return self
        if candidate_offer is None or published is None or reply is None or self.membership is None:
            raise ValueError("A confirmation reply requires its B candidate offer, published offer and membership")
        require_same_request(self, candidate_offer)
        validate_confirmation(reply, published, self.membership)
        candidate_offer._validate_snapshots(self.snapshots)
        _require_consistent_evidence(self.membership_evidence, candidate_offer.evidence, published.evidence)
        published.validate_against(candidate_offer)
        return self


def profiling_status(context: ContextBundle | None, errors: list[ErrorDetail]) -> Status:
    if errors:
        return Status.PARTIAL_SUCCESS if context is not None and context.has_context() else Status.FAILED
    if context is not None and context.membership.status == MembershipStatus.VERIFIED:
        return Status.SUCCESS
    return Status.LIMITED


class ProfilingResponse(RequestContract):
    status: Status
    context: ContextBundle | None = None
    errors: list[ErrorDetail] = Field(default_factory=list)
    candidate_offer: MemberConfirmationOffer | None = None

    @model_validator(mode="after")
    def validate_status(self) -> Self:
        validate_stage_errors(self.errors, "profiling")
        if self.status != profiling_status(self.context, self.errors):
            raise ValueError("Profiling status does not match the available context")
        pending = self.context is not None and self.context.membership.status == MembershipStatus.NEEDS_CONFIRMATION
        if pending != (self.candidate_offer is not None):
            raise ValueError("B must provide a candidate offer exactly when membership needs confirmation")
        if self.candidate_offer is not None:
            require_same_request(self, self.candidate_offer)
            self.candidate_offer._require_eligible_membership(self.context.membership)
            _require_consistent_evidence(self.context.evidence, self.candidate_offer.evidence)
        return self

    def validate_against(self, request: ProfilingRequest):
        require_same_request(self, request)
        validate_stage_errors(self.errors, "profiling", source_ids={source.source_id for source in request.sources})
        if self.context is None:
            return
        self.context.validate_against(request.subject, request.approval, request.snapshots)
        offered = [] if request.candidate_offer is None else request.candidate_offer.evidence
        new_offer = [] if self.candidate_offer is None else self.candidate_offer.evidence
        if self.candidate_offer is not None:
            self.candidate_offer._validate_snapshots(request.snapshots)
        _require_consistent_evidence(request.membership_evidence, offered, self.context.evidence, new_offer)
        self._validate_membership_transition(request, self.context.membership)

    def _validate_membership_transition(self, request: ProfilingRequest, membership: Membership):
        prior, reply = request.membership, request.confirmation_response
        accepted_ids = None
        if prior is not None and prior.method == MembershipMethod.USER_CONFIRMED:
            accepted_ids = prior.evidence_ids
        elif reply is not None and reply.action == "confirm":
            selected = validate_confirmation(reply, request.confirmation_offer, prior)
            accepted_ids = selected.evidence_ids
        elif reply is not None and reply.action == "defer":
            if membership.status == MembershipStatus.VERIFIED:
                raise ValueError("A deferred reply cannot verify membership without an accepted confirmation")
            if self.candidate_offer is not None and self.candidate_offer != request.candidate_offer:
                raise ValueError("A deferred reply must preserve the B candidate offer")

        if accepted_ids is None:
            if membership.method == MembershipMethod.USER_CONFIRMED:
                raise ValueError("User-confirmed membership requires a previously accepted confirmation")
        elif membership.status == MembershipStatus.NEEDS_CONFIRMATION:
            raise ValueError("An accepted confirmation cannot reopen candidate selection")
        elif membership.status == MembershipStatus.VERIFIED:
            if membership.method != MembershipMethod.USER_CONFIRMED:
                raise ValueError("Verified membership after confirmation must keep the user_confirmed method")
            if not set(accepted_ids) <= set(membership.evidence_ids):
                raise ValueError("User-confirmed membership must retain the accepted confirmation evidence IDs")

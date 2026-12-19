"""Offline-capable v0.3 Module B and request-local confirmation state."""

from copy import deepcopy
from dataclasses import dataclass, replace
from os import getenv
from uuid import uuid4

from dfsa.contracts.v03 import (
    ConfirmationRequest, ConfirmationResponse, ContextBundle, ContextClaim, Entity, EntityKind, ErrorDetail, Evidence,
    ExtensionContent, TaxonomyContent, TemporalMeaning,
    ExplorationPurpose, ExplorationRequest, LaboratoryApproval, MemberCandidate, MemberConfirmationOffer,
    Membership, MembershipMethod, MembershipStatus, ProfileOwnership, ProfilingRequest, ProfilingResponse, RelationKind,
    SubjectInput, SubjectRef, VerifiedRelation, validate_confirmation,
)
from dfsa.contracts.v03.common import utc_instant
from dfsa.contracts.v03.discovery import scope_contains
from dfsa.contracts.v03.profiling import profiling_status
from dfsa.modules.explorer.runner_v03 import ExplorationProgress, ExplorationSession, ObservedDestination

from ._context_gateway_v03 import ContextGateway, GatewayResult
from ._context_v03 import (
    ENDPOINT_KINDS, TAXONOMY, ContextDiagnostics, gateway_exclusions, prepare_context, rule_proposals,
    validate_proposals,
)
from ._evidence_v03 import EvidenceLedger, SnapshotEvidence, Span
from ._structure import _normalize
from .membership_v03 import Candidate, MembershipReview, review_membership
from .ownership_v03 import OwnedRegion, inherited_contact_proof, resolve_ownership, validate_region_evidence

_SCHEMA = "v0.3"


@dataclass(frozen=True)
class _Draft:
    response: ProfilingResponse
    keys: dict[str, tuple]


@dataclass(frozen=True)
class _Publication:
    draft: _Draft
    posted: ConfirmationRequest
    acquisition: ProfilingRequest


@dataclass(frozen=True)
class _Accepted:
    publication: _Publication
    key: tuple
    membership: Membership
    records: tuple[Evidence, ...]


@dataclass(frozen=True)
class _Rejection:
    snapshots: frozenset[str]
    signatures: frozenset[tuple]


@dataclass(frozen=True)
class _Decision:
    review: MembershipReview
    selected: Candidate | None
    method: MembershipMethod | None
    evidence: tuple[Span, ...]
    accepted: _Accepted | None


def _same_snapshot(left, right):
    return (left.model_dump(exclude={"captured_at"}) == right.model_dump(exclude={"captured_at"})
            and utc_instant(left.captured_at) == utc_instant(right.captured_at))


class ProfilingState:
    """One trusted request's sequential B boundary. Service owns its lifecycle."""

    def __init__(self, subject_input: SubjectInput, subject: SubjectRef, approval: LaboratoryApproval, *,
                 exploration: ExplorationSession, gateway: ContextGateway | None = None,
                 organization_only_on_reject: bool = False, require_public_email: bool = False):
        self._require_public_email = require_public_email
        self._subject = SubjectRef.model_validate(subject)
        self._approval = LaboratoryApproval.model_validate(approval)
        if (subject_input.name, subject_input.organization) != (self._subject.name, self._subject.organization):
            raise ValueError("Profiling input must match the bound subject")
        self._email = SubjectInput.model_validate(subject_input).email
        self.exploration = exploration
        self.exploration.require_profiling_binding(self.exploration_request(ExplorationPurpose.MEMBERSHIP),
                                                   self._subject)
        self._evidence = EvidenceLedger()
        self._candidate_ids = {}
        self._draft: _Draft | None = None
        self._published: _Publication | None = None
        self._accepted: _Accepted | None = None
        self._rejected: dict[tuple, _Rejection] = {}
        self._responses: list[tuple[_Publication, ConfirmationResponse]] = []
        self._last_revision = -1
        self._progress: ExplorationProgress | None = None
        self._membership_progress: ExplorationProgress | None = None
        self._ownership_ids: dict[tuple[str, int], str] = {}
        self._membership_relation_id = f"rel_{uuid4().hex}"
        self._context_ids: dict[tuple, str] = {}
        self._gateway = gateway
        self._gateway_result: GatewayResult | None = None
        self._context_diagnostics = ContextDiagnostics()
        self.public_email_candidates_count: int | None = None
        self.unique_email_match: bool | None = None
        self._organization_only_on_reject = organization_only_on_reject
        self._organization_only = False

    @property
    def context_diagnostics(self) -> ContextDiagnostics:
        """Safe local counters for offline evaluation and request diagnostics."""
        return deepcopy(self._context_diagnostics)

    def _context_id(self, prefix, key):
        index = prefix, key
        if index not in self._context_ids:
            self._context_ids[index] = f"{prefix}_{uuid4().hex}"
        return self._context_ids[index]

    def exploration_request(self, purpose):
        return ExplorationRequest(schema_version=_SCHEMA, request_id=self._approval.request_id,
                                  approval=self._approval, purpose=purpose)

    def _historical_acquisition(self):
        if self._published is not None:
            return self._published.acquisition
        if self._accepted is not None:
            return self._accepted.publication.acquisition
        return None

    def request(self, reply: ConfirmationResponse | None = None) -> ProfilingRequest:
        """Build the current input with historical metadata only for contract reference checks."""
        sources, snapshots = self.exploration.documents.metadata()
        historical = self._historical_acquisition()
        if historical is not None and (reply is not None or self._accepted is not None):
            sources = list({item.source_id: item for item in (*historical.sources, *sources)}.values())
            snapshots = list({item.snapshot_id: item for item in (*historical.snapshots, *snapshots)}.values())
        data = dict(schema_version=_SCHEMA, request_id=self._approval.request_id, subject=self._subject,
                    approval=self._approval, sources=sources, snapshots=snapshots)
        if reply is not None:
            if self._published is None:
                raise ValueError("No posted confirmation for this request")
            draft = self._published.draft.response
            data.update(membership=draft.context.membership, membership_evidence=draft.context.evidence,
                        candidate_offer=draft.candidate_offer, confirmation_offer=self._published.posted,
                        confirmation_response=reply)
        elif self._accepted is not None:
            data.update(membership=self._accepted.membership, membership_evidence=list(self._accepted.records))
        return ProfilingRequest(**data)

    def record_publication(self, response: ProfilingResponse, published: ConfirmationRequest) -> None:
        """Remember the actual Service publication before a user reply can be consumed."""
        published = ConfirmationRequest.model_validate(published)
        if self._draft is None or self._draft.response != response or response.candidate_offer is None:
            raise ValueError("Publication must use the latest B candidate offer")
        if self._published is not None or published.revision <= self._last_revision:
            raise ValueError("The publication revision must advance after the prior decision")
        published.validate_against(response.candidate_offer)
        request = self.request()
        response.validate_against(request)
        pages = self._pages()
        review = self._review(pages, self._rejected)
        if (review.status != MembershipStatus.NEEDS_CONFIRMATION
                or any(link.observation.pending for link in review.links)
                or set(self._draft.keys.values()) != {self._identity(pages, item) for item in review.offer_candidates}):
            raise ValueError("Publication requires the current candidates and completion of relevant exploration")
        if not self._current_records(pages, published.evidence):
            raise ValueError("Publication no longer has current evidence")
        self._published = _Publication(self._draft, published, request)
        self._last_revision = published.revision

    def _check_request(self, request):
        trusted = self.request(request.confirmation_response)
        if (request.request_id != trusted.request_id or request.subject != trusted.subject
                or request.approval.model_dump(exclude={"approved_at"})
                != trusted.approval.model_dump(exclude={"approved_at"})
                or utc_instant(request.approval.approved_at) != utc_instant(trusted.approval.approved_at)):
            raise ValueError("Profiling request does not match the bound subject and approval")
        if (request.membership != trusted.membership or request.membership_evidence != trusted.membership_evidence
                or request.candidate_offer != trusted.candidate_offer
                or request.confirmation_offer != trusted.confirmation_offer):
            raise ValueError("Profiling resume does not match the posted publication or accepted decision")
        actual = {item.snapshot_id: item for item in request.snapshots}
        if ({item.source_id: item for item in request.sources} != {item.source_id: item for item in trusted.sources}
                or set(actual) != {item.snapshot_id for item in trusted.snapshots}
                or any(not _same_snapshot(actual[item.snapshot_id], item) for item in trusted.snapshots)):
            raise ValueError("Profiling request must carry the current acquisition and its trusted history")

    def _pages(self):
        sources, snapshots = self.exploration.documents.metadata()
        by_source = {source.source_id: source for source in sources}
        by_snapshot = {snapshot.snapshot_id: snapshot for snapshot in snapshots}
        pages = {}
        for meta in snapshots:
            record = self.exploration.documents.snapshots.get(meta.snapshot_id)
            if record is None:
                continue
            expected = by_source[meta.source_id]
            snapshot = record.snapshot
            if (snapshot.snapshot_id != meta.snapshot_id or snapshot.method != meta.method
                    or snapshot.parent_http_snapshot_id != meta.parent_snapshot_id
                    or snapshot.source_id != expected.source_id or snapshot.final_url != expected.final_url
                    or not scope_contains(self._approval.scope_url, snapshot.final_url)
                    or utc_instant(record.captured_at) != utc_instant(meta.captured_at)
                    or utc_instant(record.captured_at) < utc_instant(self._approval.approved_at)):
                continue
            if meta.parent_snapshot_id is not None:
                parent_meta = by_snapshot.get(meta.parent_snapshot_id)
                if (parent_meta is None or parent_meta.source_id != meta.source_id
                        or utc_instant(parent_meta.captured_at) > utc_instant(meta.captured_at)):
                    continue
            try:
                pages[meta.snapshot_id] = SnapshotEvidence(
                    snapshot, verified=record.verified, captured_on=utc_instant(record.captured_at).date(),
                    parent=pages.get(meta.parent_snapshot_id),
                )
            except ValueError:
                continue
        return pages

    def _inspect(self, pages, ref, anchor, purpose):
        page = pages[ref.snapshot_id]
        reference = anchor.as_reference(page.snapshot.source_id) if anchor is not None else None
        return self.exploration.inspect_link(self.exploration_request(purpose), ref, evidence=reference)

    def _identity(self, pages, candidate):
        anchor = candidate.region.name_refs[0]
        page = pages[anchor.snapshot_id]
        return page.document.final_url, anchor.start, candidate.region.name

    def _exact_signatures(self, pages, candidate):
        return frozenset(
            (pages[address.refs[0].snapshot_id].document.final_url, address.address)
            for address in candidate.exact
        )

    def _review(self, pages, rejected):
        if self._organization_only:
            return MembershipReview(MembershipStatus.UNVERIFIED, "user_rejected", ())

        def rejected_candidate(candidate, exact):
            history = rejected.get(self._identity(pages, candidate))
            if history is None:
                return False
            if not exact:
                return True
            new = tuple(item for item in candidate.exact
                        if all(ref.snapshot_id not in history.snapshots for ref in item.refs))
            return not (self._exact_signatures(pages, replace(candidate, exact=new)) - history.signatures)

        def inspect(ref, anchor):
            options = [item for purpose in (ExplorationPurpose.MEMBERSHIP, ExplorationPurpose.PERSONAL_CONTEXT)
                       if (item := self._inspect(pages, ref, anchor, purpose)) is not None]
            if not options:
                return None
            destination = next((item.snapshot_id for item in options if item.snapshot_id is not None), None)
            return ObservedDestination(snapshot_id=destination,
                                       pending=destination is None and any(item.pending for item in options),
                                       context_unavailable=destination is None and
                                       any(item.context_unavailable for item in options),
                                       dom_snapshot_id=next((item.dom_snapshot_id for item in options
                                                             if item.snapshot_id == destination), None))

        main = self.exploration.main_snapshot_id()
        return review_membership(
            self._subject, self._email, pages.values(), rejected=rejected_candidate, main_snapshot_id=main,
            inspect=inspect, destination_key=self.exploration.link_destination_key,
            inherited_contacts=inherited_contact_proof if self._require_public_email else None,
        )

    def _candidate(self, review, pages, key):
        return next((item for item in review.candidates if self._identity(pages, item) == key), None)

    def _current_records(self, pages, records):
        return all(self._evidence.span(record.evidence_id) == Span.from_evidence(record)
                   and (page := pages.get(record.snapshot_id)) is not None
                   and page.validate(Span.from_evidence(record)) for record in records)

    def _decision(self, review, pages, reply, publication):
        accepted = self._accepted
        selected = review.selected
        if accepted is not None or (reply is not None and reply.action == "confirm"):
            if accepted is None:
                posted = publication.posted
                chosen = next(item for item in posted.candidates if item.candidate_id == reply.candidate_id)
                records = tuple(item for item in posted.evidence if item.evidence_id in chosen.evidence_ids)
                key = publication.draft.keys[chosen.candidate_id]
            else:
                records, key = accepted.records, accepted.key
            candidate = self._candidate(review, pages, key)
            if (candidate is not None and not candidate.contradiction and not review.foreign_exact
                    and review.reason != "competing_email_owner"
                    and (selected is None or selected.key == candidate.key)
                    and self._current_records(pages, records)):
                confirmed = tuple(Span.from_evidence(item) for item in records)
                if accepted is None:
                    membership = self._membership(MembershipStatus.VERIFIED, MembershipMethod.USER_CONFIRMED,
                                                  "user_confirmed", records)
                    accepted = _Accepted(publication, key, membership, records)
                # Keep the accepted evidence for resume, but never grant ownership
                # solely on a click. Re-evaluate the unique public match on every pass.
                if self._require_public_email and selected is None:
                    limited = replace(review, status=MembershipStatus.UNVERIFIED, reason="public_email_required",
                                      evidence=(), offer_candidates=())
                    return _Decision(limited, None, None, (), accepted)
                kept = tuple(dict.fromkeys((*confirmed, *(candidate.evidence if candidate.exact else ()))))
                return _Decision(replace(review, status=MembershipStatus.VERIFIED, reason="user_confirmed"),
                                 candidate, MembershipMethod.USER_CONFIRMED, kept, accepted)
            if review.status != MembershipStatus.CONFLICT:
                review = replace(review, status=MembershipStatus.UNVERIFIED, reason="confirmation_no_longer_supported",
                                 evidence=(), offer_candidates=())
            return _Decision(review, None, None, review.evidence, accepted)
        if selected is not None:
            return _Decision(review, selected, MembershipMethod.WEB_EXACT_EMAIL, review.evidence, None)
        return _Decision(review, None, None, review.evidence, None)

    def _membership(self, status, method, reason, evidence):
        return Membership(subject_id=self._subject.subject_id, laboratory_id=self._approval.laboratory_id,
                          status=status, method=method, reason=reason,
                          evidence_ids=[item.evidence_id for item in evidence])

    def _offer(self, review, pages):
        candidates, records, keys = [], {}, {}
        for candidate in review.offer_candidates:
            key = self._identity(pages, candidate)
            if key not in self._candidate_ids:
                self._candidate_ids[key] = f"member_{uuid4().hex}"
            candidate_id = self._candidate_ids[key]
            keys[candidate_id] = key
            refs = [self._evidence.record(span) for span in candidate.region.member_refs]
            records.update((item.evidence_id, item) for item in refs)
            label = self._subject.name + (f" ({candidate.region.role})" if candidate.region.role else "")
            candidates.append(MemberCandidate(candidate_id=candidate_id, label=label,
                                              evidence_ids=[item.evidence_id for item in refs]))
        return MemberConfirmationOffer(
            schema_version=_SCHEMA, request_id=self._approval.request_id, subject_id=self._subject.subject_id,
            laboratory_id=self._approval.laboratory_id, candidates=candidates, evidence=list(records.values()),
        ), keys

    def _owned(self, pages, decision):
        regions = resolve_ownership(
            decision.selected, pages, profile_links=decision.review.links,
            laboratory_name=decision.review.laboratory_name,
        )
        return tuple(region for region in regions
                     if all(pages.get(span.snapshot_id) is not None and pages[span.snapshot_id].validate(span)
                            for span in region.ownership_refs)
                     and all(validate_region_evidence(pages[region.snapshot_id], region, span)
                             for span in region.direct_refs))

    def owned_regions(self) -> dict[str, OwnedRegion]:
        """ST4 input, derived again from the current store without advancing exploration."""
        if self._published is not None:
            return {}
        pages = self._pages()
        review = self._review(pages, self._rejected)
        decision = self._decision(review, pages, None, None)
        return {self._ownership_ids[key]: region for region in self._owned(pages, decision)
                if (key := (region.snapshot_id, region.root)) in self._ownership_ids}

    def check_region_evidence(self, ownership_id: str, span: Span) -> bool:
        """Revalidate a proposed ST4 citation against an existing ownership ID."""
        region = self.owned_regions().get(ownership_id)
        page = self._pages().get(span.snapshot_id)
        return region is not None and page is not None and validate_region_evidence(page, region, span)

    def _response(self, decision, pages):
        review = decision.review
        records = [self._evidence.record(span) for span in decision.evidence]
        membership = self._membership(review.status, decision.method, review.reason, records)
        entities = [
            Entity(entity_id=self._subject.subject_id, kind=EntityKind.SUBJECT, label=self._subject.name),
            Entity(entity_id=self._approval.laboratory_id, kind=EntityKind.LABORATORY,
                   label="승인된 연구실"),
        ]
        relations = []
        if decision.selected is not None:
            relations.append(VerifiedRelation(
                relation_id=self._membership_relation_id, kind=RelationKind.MEMBER_OF,
                from_id=membership.subject_id, to_id=membership.laboratory_id, evidence_ids=membership.evidence_ids,
            ))
        ownerships = []
        published = {item.evidence_id: item for item in records}
        for region in self._owned(pages, decision):
            key = (region.snapshot_id, region.root)
            if key not in self._ownership_ids:
                self._ownership_ids[key] = f"ownership_{uuid4().hex}"
            proof = [self._evidence.record(span) for span in region.ownership_refs]
            direct = [self._evidence.record(span) for span in region.direct_refs]
            published.update((item.evidence_id, item) for item in (*proof, *direct))
            ownerships.append(ProfileOwnership(
                ownership_id=self._ownership_ids[key], subject_id=membership.subject_id,
                snapshot_id=region.snapshot_id, region_block_id=region.root,
                evidence_ids=[item.evidence_id for item in proof],
                region_evidence_ids=[item.evidence_id for item in direct],
            ))
        context = ContextBundle(entities=entities, membership=membership, evidence=list(published.values()),
                                relations=relations, ownerships=ownerships)
        offer, keys = self._offer(review, pages) if review.status == MembershipStatus.NEEDS_CONFIRMATION else (None, {})
        return _Draft(ProfilingResponse(schema_version=_SCHEMA, request_id=self._approval.request_id,
                                        status=profiling_status(context, []), context=context, candidate_offer=offer),
                      keys)


def _resolve_membership(request: ProfilingRequest, state: ProfilingState) -> ProfilingResponse:
    """Process the trusted ST3 transition before any context enrichment."""
    request = ProfilingRequest.model_validate(request)
    state._check_request(request)
    pages = state._pages()
    rejected = state._rejected.copy()
    reply, publication = request.confirmation_response, state._published
    if publication is not None and (reply is None or reply.action == "defer"):
        review = state._review(pages, rejected)
        pending = publication.draft.response
        eligible_keys = {state._identity(pages, item) for item in review.offer_candidates}
        if (set(publication.draft.keys.values()) <= eligible_keys
                and state._current_records(pages, publication.posted.evidence)):
            pending.validate_against(request)
            if reply is not None:
                state._responses.append((publication, reply))
            return pending.model_copy(deep=True)
        limited = replace(review, status=MembershipStatus.UNVERIFIED, reason="offer_no_longer_supported",
                          evidence=(), offer_candidates=())
        decision = _Decision(limited, None, None, (), None)
    else:
        rejected_offer = reply is not None and reply.action == "reject"
        if rejected_offer and state._organization_only_on_reject:
            state._organization_only = True
        elif rejected_offer:
            key = publication.draft.keys[reply.candidate_id]
            before = state._review(pages, rejected)
            candidate = state._candidate(before, pages, key)
            signatures = state._exact_signatures(pages, candidate) if candidate is not None else frozenset()
            rejected[key] = _Rejection(state.exploration.documents.acquired_snapshot_ids(), signatures)
        decision = state._decision(state._review(pages, rejected), pages, reply, publication)

    draft = state._response(decision, pages)
    response = draft.response
    response.validate_against(request)
    _, current_snapshots = state.exploration.documents.metadata()
    response.context.validate_against(request.subject, request.approval, current_snapshots)
    current_pages = state._pages()
    offered = response.candidate_offer.evidence if response.candidate_offer else []
    if not state._current_records(current_pages, (*response.context.evidence, *offered)):
        raise ValueError("Profiling output lost its original evidence")
    # Count only contacts attributed to candidate regions, never page-wide addresses.
    if state._require_public_email and not state._organization_only:
        state.public_email_candidates_count = len({
            address.address for candidate in decision.review.candidates for address in candidate.addresses
        })
        state.unique_email_match = decision.review.selected is not None
    state._accepted = decision.accepted
    state._rejected = rejected
    state._draft = draft
    if reply is not None:
        state._responses.append((publication, reply))
    if reply is not None or publication is not None:
        state._published = None
    return response.model_copy(deep=True)


def _context_input(state):
    pages = state._pages()
    review = state._review(pages, state._rejected)
    decision = state._decision(review, pages, None, None)
    owned = {state._ownership_ids[key]: region for region in state._owned(pages, decision)
             if (key := (region.snapshot_id, region.root)) in state._ownership_ids}
    return pages, owned, prepare_context(state, pages, owned, decision.selected, profile_links=review.links)


def _enrich(state, request, base, *, use_gateway=False):
    if base.candidate_offer is not None:
        return base, request
    if state._require_public_email and base.context.membership.status != MembershipStatus.VERIFIED:
        return base, request
    pages, owned, prepared = _context_input(state)
    if use_gateway and state._gateway is not None and state._gateway_result is None:
        try:
            state._gateway_result = state._gateway.collect(prepared, email=state._email.get_secret_value())
        except Exception:
            state._gateway_result = GatewayResult(
                errors=(ErrorDetail(stage="profiling", code="gateway_execution_failed",
                                    message="Profiling Gateway completion could not be used", retryable=False),),
                diagnostics=ContextDiagnostics(gateway_calls=None),
            )
        # Rebuild both the ST3 decision and the allowed citations after the call.
        request = state.request()
        base = _resolve_membership(request, state)
        if base.candidate_offer is not None:
            return base, request
        if state._require_public_email and base.context.membership.status != MembershipStatus.VERIFIED:
            return base, request
        pages, owned, prepared = _context_input(state)
    gateway = state._gateway_result if use_gateway and state._gateway_result is not None else GatewayResult()
    diagnostics = deepcopy(gateway.diagnostics)
    diagnostics.omitted.update(prepared.omitted)
    diagnostics.prepared_units.update(unit.scope for unit in prepared.units)
    email = state._email.get_secret_value()
    api_key = getenv("DFSA_LLM_API_KEY", "").strip()
    for unit, reason in zip(prepared.units, gateway_exclusions(prepared, email, api_key), strict=True):
        if reason:
            if not use_gateway or state._gateway is None:
                diagnostics.omitted[reason] += 1
        else:
            diagnostics.gateway_eligible_units[unit.scope] += 1
    rules = rule_proposals(prepared, diagnostics)
    diagnostics.rule_candidates = len(rules)
    verified = validate_proposals(prepared, pages, owned, rules, gateway.proposals, diagnostics)

    original = base.context
    subject, lab = original.entities
    if lab.entity_id != prepared.laboratory_id:
        raise ValueError("Prepared context must belong to the approved laboratory")
    lab_name = next((fact.value for scope, fact, _ in verified if scope == "organization" and fact.kind == "name"), None)
    if lab_name is not None:
        lab = Entity(entity_id=lab.entity_id, kind=lab.kind, label=lab_name)
    entities = {entity.entity_id: entity for entity in (subject, lab)}
    relations = {item.relation_id: item for item in original.relations}
    evidence = {item.evidence_id: item for item in original.evidence}
    direct = {item.ownership_id: list(item.region_evidence_ids) for item in original.ownerships}
    claims = {}
    for scope, fact, units in verified:
        owner = subject if scope == "personal" else lab
        ownership_ids, evidence_ids = {}, {}
        for unit in units:
            records = {span: state._evidence.record(span) for span in unit.evidence}
            evidence.update((item.evidence_id, item) for item in records.values())
            evidence_ids.update(dict.fromkeys(item.evidence_id for item in records.values()))
            if unit.ownership_id:
                ownership_ids[unit.ownership_id] = None
                direct[unit.ownership_id].extend(records[span].evidence_id for span in unit.refs)
        temporal = (TemporalMeaning(kind=fact.temporal[0], start=fact.temporal[1], end=fact.temporal[2])
                    if fact.temporal else None)
        if fact.kind == "extension":
            content = ExtensionContent(kind="extension", label=fact.label, value=fact.value)
            category = (fact.kind, _normalize(fact.label))
        else:
            kind, subtype = TAXONOMY[fact.kind]
            content = TaxonomyContent(kind="taxonomy", type=kind, subtype=subtype, value=fact.value)
            category = (kind, subtype)
        value = fact.value if fact.kind == "email" else _normalize(fact.value)
        claim_key = (owner.entity_id, category, value, fact.temporal)
        claim_id = state._context_id("claim", claim_key)
        previous = claims.get(claim_id)
        claims[claim_id] = ContextClaim(
            claim_id=claim_id, owner_id=owner.entity_id, content=previous.content if previous else content,
            temporal=temporal,
            evidence_ids=list(dict.fromkeys((*(previous.evidence_ids if previous else ()), *evidence_ids))),
            ownership_ids=list(dict.fromkeys((*(previous.ownership_ids if previous else ()), *ownership_ids))),
        )
        if fact.relation is not None:
            endpoint = ENDPOINT_KINDS[fact.relation]
            entity_id = state._context_id("ent", (endpoint, value))
            entities.setdefault(entity_id, Entity(entity_id=entity_id, kind=endpoint, label=fact.value))
            edge_key = (fact.relation, owner.entity_id, entity_id, fact.temporal)
            relation_id = state._context_id("rel", edge_key)
            previous = relations.get(relation_id)
            relations[relation_id] = VerifiedRelation(
                relation_id=relation_id, kind=fact.relation, from_id=owner.entity_id, to_id=entity_id,
                evidence_ids=list(dict.fromkeys((*(previous.evidence_ids if previous else ()), *evidence_ids))),
                ownership_ids=list(dict.fromkeys((*(previous.ownership_ids if previous else ()), *ownership_ids))),
                temporal=temporal,
            )
    ownerships = [ProfileOwnership.model_validate(
        {**item.model_dump(), "region_evidence_ids": list(dict.fromkeys(direct[item.ownership_id]))}
    ) for item in original.ownerships]
    context = ContextBundle(entities=list(entities.values()), membership=original.membership,
                            ownerships=ownerships, claims=list(claims.values()), evidence=list(evidence.values()),
                            relations=list(relations.values()))
    errors = list(gateway.errors)
    response = ProfilingResponse(schema_version=_SCHEMA, request_id=request.request_id, context=context,
                                 status=profiling_status(context, errors), errors=errors)
    response.validate_against(request)
    _, current_snapshots = state.exploration.documents.metadata()
    context.validate_against(request.subject, request.approval, current_snapshots)
    if not state._current_records(pages, context.evidence):
        raise ValueError("Profiling output lost its original evidence")
    diagnostics.adopted_dom_snapshots = len({
        item.snapshot_id for item in context.evidence if pages[item.snapshot_id].snapshot.method == "rendered_dom"
    })
    state._context_diagnostics = diagnostics
    return response, request


def run_profiling_v03(request: ProfilingRequest, *, state: ProfilingState) -> ProfilingResponse:
    """Analyze current acquired documents locally, or process a confirmation transition."""
    request = ProfilingRequest.model_validate(request)
    publication = state._published
    base = _resolve_membership(request, state)
    if publication is not None or request.confirmation_response is not None:
        return base
    response, _ = _enrich(state, request, base)
    return response


@dataclass(frozen=True)
class ProfilingAdvance:
    """Internal progress. A missing response means the same session can continue."""

    purpose: ExplorationPurpose
    response: ProfilingResponse | None = None
    exploration: ExplorationProgress | None = None
    retry_after_seconds: float | None = None
    profile_link_context_unavailable: bool = False
    request: ProfilingRequest | None = None
    frontier_resolved: bool = False


def _static_context_for_rendering(state, pages):
    http = {sid: page for sid, page in pages.items() if page.snapshot.method == "http_html"}
    review = state._review(http, state._rejected)
    decision = state._decision(review, http, None, None)
    selected = decision.selected
    if selected is None and len(review.offer_candidates) == 1:
        selected = review.offer_candidates[0]
    links = review.links if decision.selected is not None else ()
    regions = resolve_ownership(selected, http, profile_links=links, laboratory_name=review.laboratory_name)
    owned = {str(index): region for index, region in enumerate(regions)}
    context = prepare_context(state, http, owned, selected)
    verified = validate_proposals(context, http, owned, rule_proposals(context), (), ContextDiagnostics())
    useful = {(scope, ref.snapshot_id) for scope, fact, units in verified if fact.kind != "name"
              for unit in units for ref in unit.refs}
    return context, useful


def _try_personal_render(state, decision, links, pages, purpose):
    if not state.exploration.synthetic_rendering or decision.review.status == MembershipStatus.CONFLICT:
        return False
    candidates = (decision.selected,) if decision.selected is not None else decision.review.offer_candidates
    if not candidates:
        return False
    keys = {candidate.key for candidate in candidates}
    targets = tuple(link for link in links if link.origin.key in keys and link.reviewable_destination
                    and not link.owner_conflict
                    and link.observation.snapshot_id in pages and link.observation.dom_snapshot_id is None)
    if targets:
        _, useful = _static_context_for_rendering(state, pages)
        for link in targets:
            sid = link.observation.snapshot_id
            if ("personal", sid) not in useful and state.exploration.attempt_synthetic_render(
                state.exploration_request(purpose), "profile", sid,
            ):
                return True
    if decision.review.status == MembershipStatus.NEEDS_CONFIRMATION:
        return any(state.exploration.attempt_synthetic_render(
            state.exploration_request(ExplorationPurpose.MEMBERSHIP), "directory", candidate.region.key[0],
        ) for candidate in candidates if not candidate.exact)
    return False


def _try_organization_render(state, pages):
    if not state.exploration.synthetic_rendering:
        return False
    context, useful = _static_context_for_rendering(state, pages)
    request = state.exploration_request(ExplorationPurpose.ORGANIZATION_CONTEXT)
    return any(state.exploration.attempt_synthetic_render(request, "organization", sid)
               for sid in context.organization_http if ("organization", sid) not in useful)


def advance_profiling_v03(state: ProfilingState, *, reply: ConfirmationResponse | None = None) -> ProfilingAdvance:
    """Advance one bounded batch or produce B's final response/confirmation offer."""
    membership = ExplorationPurpose.MEMBERSHIP
    personal = ExplorationPurpose.PERSONAL_CONTEXT
    organization = ExplorationPurpose.ORGANIZATION_CONTEXT
    if reply is not None or state._published is not None:
        request = state.request(reply)
        response = _resolve_membership(request, state)
        if reply is None or reply.action == "defer":
            return ProfilingAdvance(membership, response, state._progress, request=request)

    def inspect():
        pages = state._pages()
        review = state._review(pages, state._rejected)
        decision = state._decision(review, pages, None, None)
        purpose = personal if decision.selected is not None else membership
        if state._organization_only:
            purpose = organization
        links = [link for link in review.links
                 if decision.selected is None or link.origin.key == decision.selected.key]
        return purpose, decision, links, pages

    def result(purpose, *, response=None, retry=None, links=(), request=None):
        return ProfilingAdvance(purpose, response, state._progress, retry,
                                any(link.observation.context_unavailable for link in links),
                                request, frontier_resolved=request is not None and retry is None)

    purpose, decision, links, pages = inspect()
    pending = [link for link in links if link.observation.pending]
    progress = state._progress
    membership_progress = state._membership_progress
    advanced = False
    scan_roster = (purpose == membership and not decision.review.candidates and state._accepted is None
                   and (membership_progress is None or membership_progress.purpose_pending))
    if (pending or scan_roster) and (progress is None or state.exploration.can_advance):
        if (delay := state.exploration.pacing_delay) is not None:
            return result(purpose, retry=delay, links=links)
        # Once a candidate is grounded, use only targeted batches. A new
        # purpose needs its own context suggestion for an uncertain link.
        options = [
            state._inspect(pages, link.ref, link.origin.name_refs[0]
                           if len(link.origin.name_refs) == 1 else None, purpose)
            for link in pending
        ]
        preferred = tuple(link.ref for link, option in zip(pending, options, strict=True)
                          if option is not None and option.pending)
        suggestions = tuple(dict.fromkeys(option.suggestion for option in options
                                          if option is not None and option.suggestion is not None))
        if preferred or scan_roster:
            state._progress = state.exploration.advance(
                state.exploration_request(purpose), max_candidates=1, preferred_links=preferred,
                context_links=suggestions, only_preferred=not scan_roster,
            )
            advanced = True
            if purpose == membership:
                state._membership_progress = state._progress
            purpose, decision, links, pages = inspect()
            if (state._progress.retry_after_seconds is not None
                    or any(link.observation.pending for link in links)
                    or (purpose == membership and not decision.review.candidates
                        and state._progress.purpose_pending)):
                return result(purpose, retry=state._progress.retry_after_seconds, links=links)
    if _try_personal_render(state, decision, links, pages, purpose):
        return result(purpose, links=links)
    if decision.review.status != MembershipStatus.NEEDS_CONFIRMATION and state.exploration.can_advance:
        preferred = prepare_context(state, pages, {}, None, links_only=True)
        if preferred:
            if (delay := state.exploration.pacing_delay) is not None:
                return result(organization, retry=delay, links=links)
            if not advanced:
                state._progress = state.exploration.advance(
                    state.exploration_request(organization), max_candidates=1,
                    preferred_links=preferred, only_preferred=True,
                )
            return result(organization, retry=state._progress.retry_after_seconds, links=links)
    if decision.review.status != MembershipStatus.NEEDS_CONFIRMATION and _try_organization_render(state, pages):
        return result(organization, links=links)
    request = state.request()
    # At publication only the membership review is complete. The organization
    # queue remains available after a decision and is reached in later steps.
    base = _resolve_membership(request, state)
    response, request = _enrich(state, request, base, use_gateway=True)
    final_purpose = organization if state._progress and state._progress.purpose == organization else purpose
    return result(final_purpose, response=response, links=links, request=request)

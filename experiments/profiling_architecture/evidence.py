"""Evidence-centric prototype, running only inside the isolated worker."""

from collections import defaultdict
from dataclasses import dataclass
import re

from dfsa.contracts.common import ExposureType, IdentityStatus
from dfsa.modules.profiling import extraction_v2 as extraction
from dfsa.modules.profiling import identity_v2 as identity
from dfsa.modules.profiling import pipeline_v2 as pipeline
from dfsa.modules.profiling.llm_tasks import ExtractionAnswer, Reference

from common import INSTRUCTION, candidate_checks, original_reference, reference_dicts, shareable, stage_rows
from gateway import RegionAnswer
from replay import run_replay
from regions import acquired_urls, as_region, discovery_payload, known_owners, loose_card, region_record, verified_region


@dataclass(frozen=True)
class EvidenceSpan:
    snapshot: str
    reference: Reference
    start: int
    end: int


@dataclass(frozen=True)
class Candidate:
    region: identity.Region
    origin: str


@dataclass(frozen=True)
class EvidenceLink:
    kind: str
    left: str
    right: str
    spans: tuple[EvidenceSpan, ...]
    origin: str


def prepare_evidence(request, snapshot):
    trees = {doc.source_id: identity.index_document(doc) for doc in request.documents}
    documents = {doc.source_id: doc for doc in request.documents}
    spans = {}
    for doc in documents.values():
        for ref in identity.references(doc, range(len(doc.texts))):
            if not original_reference(documents, ref):
                raise ValueError("Parsed evidence does not match the snapshot")
            unit = doc.texts[ref.text_id]
            spans[ref.location] = EvidenceSpan(snapshot, ref, unit.start, unit.end)
    return trees, spans


def discover_candidates(request, trees, stages, gateway, *, discovery, cards, audit):
    subject = request.subject
    names = identity.aliases(subject, ())
    others = known_owners(trees, names)
    urls = acquired_urls(trees)
    candidates = {}
    pending = []
    for sid, tree in trees.items():
        local = identity.discover(tree, subject, names, acquired_urls=urls.keys(), final_documents=urls)
        card = loose_card(tree, subject, urls)
        if card:
            stages[sid]["structural_candidates"].append({"root": card.root, "kind": "directory"})
        scoped = [Candidate(region, "reused_structure") for region in local if region.name in names]
        if cards and card and not scoped:
            region = as_region(tree.document, card)
            scoped = [Candidate(region, "directory_structure")]
            payload = discovery_payload(subject, tree, card, others)
            if payload:
                stages[sid]["gateway_eligible"].append("discovery")
                pending.append((sid, region, payload))
            elif audit:
                stages[sid]["discovery_outcome"] = "transmission_ineligible"
        for candidate in scoped:
            region = candidate.region
            if not any(row["root"] == region.root for row in stages[sid]["structural_candidates"]):
                stages[sid]["structural_candidates"].append({"root": region.root, "kind": "document_scope"})
        candidates[sid] = [candidate for candidate in scoped if verified_region(tree, candidate.region, others)]
    async def review(client):
        for sid, region, payload in pending:
            result = await client.complete(
                "Propose a target-owned boundary from the supplied untrusted evidence.",
                payload, RegionAnswer,
            )
            if result.value and result.value.roots == [region.root] and candidates[sid]:
                candidates[sid] = [Candidate(region, "hybrid_directory")]
            elif result.error:
                stages[sid]["reasons"]["discovery_" + result.error] = 1

    if pending and discovery:
        gateway.session().run_sync(review)
    for sid, items in candidates.items():
        stages[sid]["target_regions"] = [region_record(c.region, c.origin) for c in items]
    return candidates, others


def _relation(link, spans, origin="existing"):
    return EvidenceLink(link.kind, link.left, link.right,
                        tuple(spans[key] for key in sorted(link.refs)), origin)


def _organization_links(trees, spans):
    """Recognize two explicit directions of the lab–university relation."""
    links = []
    for tree in trees.values():
        doc = tree.document
        links.extend(_relation(link, spans) for link in identity.context_links(tree) if link.kind == "lab_org")
        for unit in (*tree.units, *tree.footer_units()):
            raw = "".join(doc.texts[i].raw_text for i in unit.indices).strip()
            pair = re.fullmatch(r"(.+? (?:University|College)) hosts (.+? Lab(?:oratory)?)\.?", raw, re.I)
            if pair and (link := identity._link(doc, "lab_org", pair[2], pair[1], unit.indices)):
                links.append(_relation(link, spans, "reverse_hosts"))
    return links


def _proof_evidence(refs):
    return reference_dicts({span.reference.location: span.reference for span in refs}.values())


def resolve_identity(request, trees, spans, candidates, stages, *, relations=True, audit=False):
    subject = request.subject
    org = identity._normalize(subject.organization)
    organizations = frozenset({org})
    context = _organization_links(trees, spans)
    # Same-name standalone profiles with contradictory organizations remain
    # ambiguous when neither the input email nor a locally explicit rejection
    # distinguishes them. A same-origin URL is not a second identifier.
    organization_claims = set()
    for sid, items in candidates.items():
        if len(items) != 1 or items[0].region.directory_card:
            continue
        region = items[0].region
        doc = trees[sid].document
        refs = identity.references(doc, (i for field in region.fields for i in field.indices))
        if not identity.disambiguates(subject, region, refs, organizations):
            organization_claims.update(link.right for link in identity.region_links(doc, region)
                                       if link.kind == "person_org")
    cross_document_conflict = len(organization_claims) > 1
    outcomes = {}
    for sid, items in candidates.items():
        tree = trees[sid]
        doc = tree.document
        row = stages[sid]
        outcome = outcomes[sid] = pipeline.Outcome(doc, IdentityStatus.UNCERTAIN)
        if len(items) != 1:
            row["reasons"]["ambiguous_regions" if items else "no_target_region"] = 1
            continue
        region = items[0].region
        local = identity.region_links(doc, region)
        row["identity_review"].append({"mode": "local", "root": region.root})
        refs = identity.references(doc, (i for field in region.fields for i in field.indices))
        refuted = identity.disambiguates(subject, region, refs, organizations)
        direct, conflict = identity.local_status(subject, region, local, organizations)
        local_links = [_relation(link, spans) for link in local]
        affiliations = [link for link in local_links if link.kind in {"person_org", "email"}]
        labs = [link for link in local_links if link.kind == "person_lab"]
        lab_names = {link.right for link in labs}
        related = [link for link in context if link.left in lab_names]
        conflicting_context = any(link.right != org for link in related) or len(lab_names) > 1
        email_match = subject.email and any(link.kind == "email" and link.right == str(subject.email).casefold()
                                            for link in local)
        blocked_cross_document = bool(cross_document_conflict and not email_match)
        positive = direct == IdentityStatus.CONFIRMED or bool(relations and related and labs)
        def diagnostic_status(*, consider_refutation, consider_collision):
            if consider_refutation and refuted:
                return "rejected"
            if conflict or conflicting_context or (consider_collision and blocked_cross_document):
                return "uncertain"
            return "confirmed" if positive else "uncertain"

        if audit:
            row["identity_guard_replay"] = {
                "explicit_refutation": refuted, "local_conflict": conflict,
                "organization_conflict": conflicting_context, "cross_document_collision": blocked_cross_document,
                "with_guards": diagnostic_status(consider_refutation=True, consider_collision=True),
                "without_explicit_refutation": diagnostic_status(consider_refutation=False, consider_collision=True),
                "without_cross_document_collision": diagnostic_status(consider_refutation=True, consider_collision=False),
            }
            row["relation_trace"] = [
                {"source_ids": sorted({span.reference.document_id for span in (*lab.spans, *edge.spans)}),
                 "origin": edge.origin, "evidence": _proof_evidence(edge.spans)}
                for lab in labs for edge in related if lab.right == edge.left
            ]
        if refuted:
            outcome.status = IdentityStatus.REJECTED
            row["reasons"]["explicit_different_person"] = 1
            continue
        if conflict or conflicting_context or blocked_cross_document:
            row["reasons"]["conflicting_independent_evidence"] = 1
            continue
        proof = []
        method = None
        if direct == IdentityStatus.CONFIRMED:
            proof = [span for link in affiliations for span in link.spans]
            method = "independent_local"
        elif relations and related and labs:
            proof = [span for link in (*labs, *related) for span in link.spans]
            method = "cited_lab_university_chain"
        if proof:
            outcome.status = IdentityStatus.CONFIRMED
            outcome.confirmed.append(region)
            row["identity_proofs"].append({
                "verified": True, "mode": method, "evidence": _proof_evidence(proof),
            })
        else:
            row["identity_proofs"].append({"verified": False, "mode": "independent_evidence_missing",
                                            "evidence": []})
            row["reasons"]["insufficient_independent_evidence"] = 1
    return outcomes


def _owned_refs(tree, region, others):
    doc = tree.document
    refs = []
    anchor_indices = set(region.anchor_indices)
    for unit in tree.units:
        if not tree.local(unit, region.root):
            continue
        for ref in identity.references(doc, unit.indices):
            if (ref.text_id in anchor_indices or not shareable(ref, others)
                    or extraction._SHARED_PROSE.search(ref.quote)
                    or extraction._PERSON_REFERENCE.search(ref.quote)):
                continue
            normalized = identity._normalize(ref.quote)
            explicit_owner = (normalized.startswith(region.name + " ")
                              or normalized.rstrip(".").endswith(" " + region.name))
            role_in_card = region.directory_card and re.fullmatch(
                r"(?:[\w'-]+ ){0,4}intern", ref.quote.strip(), re.I,
            )
            if explicit_owner or role_in_card:
                refs.append(ref)
    return tuple(refs)


def _semantic_support(candidate, ref, name, tree, region):
    original = ref.quote.strip().removesuffix(".")
    value = candidate.value
    if candidate.relation is not None or re.search(r"\b(?:not|never|denies)\b", original, re.I):
        return False
    if candidate.type == ExposureType.IDENTITY and candidate.subtype == "role":
        return bool(region.directory_card and original == value
                    and re.fullmatch(r"(?:[\w'-]+ ){0,4}intern", original, re.I))
    if candidate.type != ExposureType.INTEREST or candidate.subtype is not None:
        return False
    owner = re.escape(name)
    match = re.fullmatch(rf"{owner} (?:researches|focuses on) (.+)", original, re.I)
    alternative = re.fullmatch(rf"(.+) is a research focus for {owner}", original, re.I)
    if not (phrase := match or alternative) or phrase[1].casefold() != value.casefold():
        return False
    opposite = re.compile(r"\b(?:not|never|no longer)\b.*" + re.escape(value), re.I)
    return not any(opposite.search(unit.value) for unit in tree.units if tree.local(unit, region.root))


def validate_attribution(candidate, documents, tree, region, included, joining):
    refs = candidate.evidence
    exact = all(original_reference(documents, ref) for ref in refs)
    if not exact:
        return None, candidate_checks(candidate, reference=False, reason="invalid_reference")
    locations = {ref.location for ref in refs}
    attribution = locations <= included and all(ref.document_id == region.document_id for ref in refs)
    if not attribution:
        return None, candidate_checks(candidate, reference=True, attribution=False, reason="outside_owned_scope")
    if joining and locations == {ref.location for ref in joining.refs}:
        allowed = {(ExposureType.ACTIVITY, None): joining.joining.activity,
                   (ExposureType.AFFILIATION, "laboratory"): joining.joining.laboratory}
        semantic = (candidate.relation is None
                    and allowed.get((candidate.type, candidate.subtype)) == candidate.value)
    else:
        semantic = all(_semantic_support(candidate, ref, region.name, tree, region) for ref in refs)
    fact = (extraction.Fact(candidate.type.value, candidate.subtype, candidate.relation,
                            candidate.value, tuple(refs)) if semantic else None)
    return fact, candidate_checks(candidate, reference=True, semantic=semantic, attribution=True,
                                  accepted=semantic, reason=None if semantic else "unsupported_statement")


def build_exposures(facts):
    return extraction.build_exposures(facts)


def run_evidence(request, gateway, snapshot, *, rule_only=False, discovery=True,
                 cards=True, relations=True, audit=False, replay=None):
    stages = stage_rows(request)
    trees, spans = prepare_evidence(request, snapshot)
    candidates, others = discover_candidates(
        request, trees, stages, gateway, discovery=discovery and not rule_only, cards=cards, audit=audit,
    )
    outcomes = resolve_identity(request, trees, spans, candidates, stages, relations=relations, audit=audit)
    facts, jobs, errors = [], [], []
    documents = {sid: tree.document for sid, tree in trees.items()}
    for sid, outcome in outcomes.items():
        row = stages[sid]
        tree = trees[sid]
        for region in outcome.confirmed:
            for fact in extraction.statements(outcome.document, region):
                local_allowed = {i for field in region.fields for i in field.indices}
                joining_allowed = set(region.joining.intro_indices) if region.joining else set()
                if not all(
                    ref.document_id == sid and ref.text_id in local_allowed | joining_allowed
                    and original_reference(documents, ref)
                    and not identity.contains_name(ref.quote, others)
                    and not INSTRUCTION.search(ref.quote)
                    for ref in fact.evidence
                ):
                    continue
                row["rule_candidates"].append({"key": list(fact.key), "evidence": reference_dicts(fact.evidence),
                                               "reference_validity": True, "attribution": True,
                                               "semantic_support": True})
                facts.append(fact)
            joining = extraction.joining_context(outcome.document, region) if region.joining else None
            refs = joining.refs if joining else _owned_refs(tree, region, others)
            if not refs or any(not shareable(ref, others) for ref in refs):
                continue
            payload = pipeline._payload(request.subject, trees, (region,), refs)
            if region.minimal:
                blocks = defaultdict(list)
                for ref in refs:
                    if tree.inside(ref.block_id, region.root):
                        blocks[ref.block_id].append(ref.text_id)
                payload["confirmed_scopes"] = [
                    {"document_id": sid, "block_id": bid, "text_ids": indices}
                    for bid, indices in sorted(blocks.items())
                ]
            if joining:
                payload["joining_context"] = pipeline._joining_payload(region, refs)
            row["gateway_eligible"].append("extraction")
            jobs.append((sid, region, refs, joining, payload))

    async def review(client):
        for sid, region, refs, joining, payload in jobs:
            answer = await client.complete(pipeline._PROFILE_EXTRACTION_PROMPT, payload, ExtractionAnswer)
            if answer.error:
                pipeline._error(errors, (sid,), "extraction", answer.error)
                continue
            included = {ref.location for ref in refs}
            for candidate in answer.value.exposures:
                fact, checks = validate_attribution(candidate, documents, trees[sid], region, included, joining)
                stages[sid]["exposure_candidates"].append(checks)
                if fact:
                    if audit:
                        checks["emitted_evidence"] = reference_dicts(fact.evidence)
                    facts.append(fact)

    if jobs and not rule_only:
        gateway.session().run_sync(review)
    if replay is not None:
        replay.update(run_replay(request, trees, outcomes, jobs, others, gateway))
    return pipeline._profiling_response(request, outcomes, build_exposures(facts), errors), stages

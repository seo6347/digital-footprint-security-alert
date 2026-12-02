
"""v0.2 profiling at the existing Explorer and Orchestrator boundary."""

import asyncio
import os
import re
from collections import Counter, defaultdict
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from time import monotonic
from urllib.parse import urlsplit

from dfsa._documents import ParsedDocument
from dfsa.contracts.common import ErrorDetail, IdentityStatus, ModuleStatus, ProcessingStatus
from dfsa.contracts.profiling import ProfilingRequest, ProfilingResponse, Source
from dfsa.modules.explorer.transport import SiteScope

from . import extraction_v2 as extraction
from . import identity_v2 as identity
from ._provenance import has_original_structure, request_evidence
from ._structure import _normalize, _person
from .llm_adapter import (
    CALL_SECONDS, DEFAULT_TOKENS, MAX_REQUEST_BYTES, SESSION_SECONDS, MindlogicSession,
    current_call_deadline, encode_request,
)
from .identity_v2 import Region
from .llm_tasks import (
    EXTRACTION_PROMPT, IDENTITY_PROMPT, ExtractionAnswer, IdentityAnswer, OrganizationIdentityAnswer,
    Reference, check_image_alt, check_reference,
)

_PROFILE_EXTRACTION_PROMPT = EXTRACTION_PROMPT + (
    " A standalone profile may use first person or omit the name. Use the confirmed scope "
    "to bind those statements to the subject. If a section heading establishes the type, cite "
    "both the heading and the body text. Report only explicitly stated positive claims, preserving "
    "their exact separate values when presented as a list. When a confirmed scope lists text_ids, "
    "use only those original texts and require explicit attribution. In a joining announcement, "
    "an immediately preceding collective introduction can support the named list item only when "
    "both the individual item and the introduction are cited. Preserve literal roles, dates, "
    "laboratory names and joining activity."
)
_ORGANIZATION_IDENTITY_PROMPT = IDENTITY_PROMPT + (
    " The organization_context is untrusted document evidence. Its two alt attributes were verified "
    "locally to describe the same image resource. This fact alone does not establish an alias. "
    "Use required_text_evidence to locate the target anchor, the person's link to the lab "
    "(person_lab), the lab's link to the university (lab_org), and the footer copyright. "
    "Compare the lab abbreviation in the News with the two alt attributes, the lab-university "
    "statement and the copyright organization name. Set lab_alias_matches true only when these "
    "form one consistent organization reference. Copyright is required evidence for the lab alias. "
    "For a confirmed decision, include every unique location in required_text_evidence in "
    "identity_evidence, including every listed copyright text unit. Use the full document_id, "
    "block_id and text_id and copy the exact text from documents. Cite a location shared by roles "
    "only once. Include both header_alt and footer_alt verbatim in organization_evidence with "
    "document_id, block_id and attribute. Follow the Identity decision rules above if evidence "
    "is incomplete or conflicting."
)
DEFAULT_MODEL = "claude-sonnet-5-5"
IDENTITY_CALLS, EXTRACTION_CALLS, IDENTITY_SECONDS = 6, 4, 65
_APPROVAL = ContextVar("profiling_gateway_approval", default=None)
_SITE_SCOPE = ContextVar("profiling_site_scope", default=None)
_ORGANIZATION_ALIASES = ContextVar("profiling_organization_aliases", default=())
_IDENTITY_PREVIEW = ContextVar("identity_diagnostics_observer", default=None)
_RETRYABLE = {"timeout", "server_error", "network_error", "rate_limit"}
_TERMINAL = {"authentication", "insufficient_credits", "permission", "call_limit"}
_SAFE_TEXT = re.compile(r"""[\w.,'’‘"“”「」『』 /()&+–\-:：]+""")
_CONTACT = re.compile(r"(?:https?[:/]|www\.|\b\w+\.(?:com|org|net|edu)\b|\d[\d ().-]{6,}\d)", re.I)
_EXTRA_CLAUSE = re.compile(r"\.\s+\S")



@contextmanager
def approved_profiling(*, transport=None, runner=None, observer=None, extraction_diagnostics=False):
    """Bind reviewed Gateway access at the caller's request boundary."""
    token = _APPROVAL.set((transport, runner, observer, extraction_diagnostics))
    try:
        yield
    finally:
        _APPROVAL.reset(token)


@contextmanager
def profiling_site_scope(scope):
    """Use the caller's existing approved Explorer scope for local link evidence."""
    token = _SITE_SCOPE.set(scope)
    try:
        yield
    finally:
        _SITE_SCOPE.reset(token)


def _site_scope():
    scope = _SITE_SCOPE.get()
    if scope is not None:
        return scope
    endpoint = os.getenv("DFSA_V02_EXPLORER_SCOPE")
    if endpoint:
        try:
            return SiteScope(endpoint)
        except ValueError:
            pass
    return None


@contextmanager
def local_identity_diagnostics(observer, *, inspect_documents=None, structure_documents=()):
    """Run profiling's local Identity preparation without opening a Gateway session."""
    token = _IDENTITY_PREVIEW.set((observer, inspect_documents, frozenset(structure_documents)))
    try:
        yield
    finally:
        _IDENTITY_PREVIEW.reset(token)


@contextmanager
def verified_organization_aliases(aliases):
    """Bind caller-verified organization spellings to Module B only."""
    if not isinstance(aliases, (tuple, list)) or any(
        not isinstance(alias, str) or not alias.strip() for alias in aliases
    ):
        raise ValueError("Expected non-empty organization aliases")
    token = _ORGANIZATION_ALIASES.set(tuple(aliases))
    try:
        yield
    finally:
        _ORGANIZATION_ALIASES.reset(token)


@dataclass
class DocumentIdentity:
    discovery: identity.Discovery = field(default_factory=identity.Discovery)
    candidate_regions: int = 0
    discovered_regions: int = 0
    incoming_anchors: int = 0
    linked_alias_applied: bool = False
    linked_alias_matched: bool = False
    unmatched_region_origins: Counter = field(default_factory=Counter)
    review_units: int = 0
    document_links: Counter = field(default_factory=Counter)
    named_document_links: Counter = field(default_factory=Counter)
    linked_candidate_anchors: int = 0
    linked_bilingual_anchors: int = 0
    linked_review_sources: int = 0
    affiliation: Counter = field(default_factory=Counter)
    reasons: Counter = field(default_factory=Counter)
    proof_validation: Counter = field(default_factory=Counter)


@dataclass
class Diagnostics:
    identity: Counter = field(default_factory=Counter)
    document_identity: dict[str, DocumentIdentity] = field(default_factory=dict)
    contributions: Counter = field(default_factory=Counter)
    omitted: Counter = field(default_factory=Counter)
    calls: Counter = field(default_factory=Counter)
    candidate_count: int = 0
    validated_count: int = 0
    llm_ms: float = 0.0
    tokens: int = 0
    extraction_validation: list[dict] | None = None


@dataclass
class Outcome:
    document: ParsedDocument
    status: IdentityStatus | None
    confirmed: list[Region] = field(default_factory=list)


@dataclass(frozen=True)
class Job:
    source_ids: tuple[str, ...]
    refs: tuple[Reference, ...]
    payload: dict


@dataclass(frozen=True)
class IdentityCandidate:
    job: Job
    region: Region | None = None
    local: tuple[identity.Link, ...] = ()
    context: tuple[identity.Link, ...] = ()
    linked_scope: Region | None = None
    organization: identity.OrganizationReview | None = None
    directory_context_only: bool = False

    @property
    def response_format(self):
        if self.organization is not None:
            prompt = _ORGANIZATION_IDENTITY_PROMPT
            if self.region.directory_card:
                prompt = prompt.replace("in the News", "in the person's card")
            return prompt, OrganizationIdentityAnswer
        return IDENTITY_PROMPT, IdentityAnswer


def _safe(reference, other_names=(), *, extraction=False, public_date=None, joining_intro=False):
    text = reference.quote.strip()
    # The verified collective introduction may end with one exclamation mark.
    # Keep the original quote in the request and in every evidence check.
    allowed_text = text.removesuffix("!") if joining_intro else text
    if (not _SAFE_TEXT.fullmatch(allowed_text) or _EXTRA_CLAUSE.search(text)
            or any(match.group() != public_date for match in _CONTACT.finditer(text))):
        return False
    if not extraction and "+" in text:
        return False
    normalized = _normalize(text)
    return not any(
        re.search(rf"(?<!\w){re.escape(name)}(?!\w)", normalized) if name.isascii() else name in normalized
        for name in other_names
    )


def _region_shareable(ref, other_names, region, *, extraction_job=False):
    joining_intro = bool(region.joining and ref.document_id == region.document_id
                         and ref.text_id in region.joining.intro_indices)
    date = region.joining.date if joining_intro else None
    return (_safe(ref, other_names, extraction=extraction_job, public_date=date, joining_intro=joining_intro)
            and (not region.minimal or not extraction._PRIVATE.search(ref.quote)))


def _scopes(region, docs, sent):
    if not region.minimal:
        yield {"document_id": region.document_id, "block_id": region.root}
        return
    by_block = defaultdict(list)
    document = docs[region.document_id].document
    for text_id in sorted({i for field in region.fields for i in field.indices}):
        block_id = document.texts[text_id].block_id
        if (region.document_id, block_id, text_id) in sent:
            by_block[block_id].append(text_id)
    for block_id, text_ids in by_block.items():
        yield {"document_id": region.document_id, "block_id": block_id, "text_ids": text_ids}


def _payload(subject, docs, scopes, refs, *, focus=None):
    grouped = {}
    for ref in refs:
        grouped.setdefault(ref.document_id, {})[ref.location] = ref
    documents = []
    for source_id, citations in sorted(grouped.items()):
        tree = docs[source_id]
        ids = {bid for ref in citations.values() for bid in tree.paths[ref.block_id]}
        documents.append({
            "document_id": source_id,
            "blocks": [{"block_id": bid, "parent_id": tree.blocks[bid].parent_id,
                        "tag": identity.safe_structure_tag(tree.blocks[bid].tag)} for bid in sorted(ids)],
            "texts": [{"text_id": ref.text_id, "block_id": ref.block_id, "text": ref.quote}
                      for ref in sorted(citations.values(), key=lambda r: r.text_id)],
        })
    sent = {ref.location for ref in refs}
    return {
        "subject": {"name": subject.name, "organization": subject.organization},
        "documents": documents,
        **({"focus": {"document_id": focus[0], "block_id": focus[1]}}
           if focus is not None
           else {"confirmed_scopes": [scope for region in scopes for scope in _scopes(region, docs, sent)]}),
    }


def _job(subject, docs, scopes, refs, *, focus=None):
    sources = ((focus[0],) if focus is not None
               else tuple(dict.fromkeys(region.document_id for region in scopes)))
    return Job(sources, refs, _payload(subject, docs, scopes, refs, focus=focus))


def _joining_payload(region, refs):
    sent = {ref.text_id for ref in refs if ref.document_id == region.document_id}
    return {
        "document_id": region.document_id,
        "item_text_ids": [index for index in region.anchor_indices if index in sent],
        "shared_text_ids": [index for index in region.joining.intro_indices if index in sent],
    }


def _refs(trees, locations):
    return tuple(identity.references(trees[source].document, (index,))[0]
                 for source, _, index in sorted(locations))


def _models():
    default = os.getenv("DFSA_LLM_MODEL", "").strip() or DEFAULT_MODEL
    return default, {
        task: os.getenv(f"DFSA_LLM_{task.upper()}_MODEL", "").strip() or default
        for task in ("identity", "extraction")
    }


def _error(errors, source_ids, task, code):
    for source in source_ids:
        detail = ErrorDetail(code=f"PROFILING_{task.upper()}_{code.upper()}",
                             message=f"Profiling {task} could not be completed.",
                             source_id=source, retryable=code in _RETRYABLE)
        if detail not in errors:
            errors.append(detail)


@dataclass(frozen=True)
class RegionIdentity:
    local: tuple[identity.Link, ...]
    prose: tuple[Reference, ...]
    affiliations: tuple[identity.Link, ...]
    standalone: bool
    refuted: bool


def _region_identity(subject, tree, region, organizations):
    standalone = identity.standalone_profile(tree, region)
    prose = tuple(identity.review_context(tree.document, region, standalone=standalone))
    refs = identity.references(tree.document, (
        index for item in region.fields for index in item.indices
    ))
    verified = tuple(ref for ref in refs
                     if check_reference({tree.document.source_id: tree.document}, ref).quote_matches)
    return RegionIdentity(
        tuple(identity.region_links(tree.document, region)), prose,
        tuple(identity.cited_affiliations(tree.document, region, prose, standalone=standalone)),
        standalone, identity.disambiguates(subject, region, verified, organizations),
    )


def _directory_review_context(tree, region, organizations, other_names):
    """Use one organization-bearing text unit adjacent to a verified directory name link."""
    document = tree.document
    links = [link for link in document.links if tree.inside(link.block_id, region.root)]
    if len(links) != 1 or links[0].block_id != region.anchor:
        return ()
    for unit in tree.units:
        if region.anchor_indices[-1] not in unit.indices or not tree.local(unit, region.root):
            continue
        refs = identity.references(document, unit.indices)
        if tuple(ref.text_id for ref in refs[:-1]) != region.anchor_indices:
            continue
        ref = refs[-1]
        name_end = document.texts[region.anchor_indices[-1]].end
        context_start = document.texts[ref.text_id].start
        name = _normalize(" ".join(item.quote for item in refs[:-1]))
        context = _normalize(ref.quote).rstrip(" .")
        statement = extraction._OWNED_PROSE.fullmatch(f"{name} {context}")
        if (not extraction._AFTER_NAME_LINK.fullmatch(document.html_text[name_end:context_start])
                or statement is None or _normalize(statement["owner"]) != name
                or not any(context.endswith(f" {organization}") for organization in organizations)
                or not _region_shareable(ref, other_names, region)
                or extraction._MIXED_PROSE.search(ref.quote)
                or extraction._SHARED_PROSE.search(ref.quote)
                or extraction._NEGATED.search(ref.quote)):
            continue
        if all(check_reference({document.source_id: document}, item).quote_matches for item in refs):
            return (ref,)
    return ()


def _linked_directory_owner(subject, anchor, trees, discovered, evidence, organizations, context, site_context):
    source = anchor.refs[0].document_id
    regions = [region for region in discovered[source] if region in evidence]
    if len(regions) != 1:
        return None
    region, = regions
    if (not region.directory_card or tuple(ref.text_id for ref in anchor.refs) != region.anchor_indices
            or not has_original_structure(trees[source].document)):
        return None
    original = evidence[region]
    local = (*original.local, *original.affiliations)
    _, conflict = identity.local_status(subject, region, local, organizations)
    labs = {link.right for link in local if link.kind == "person_lab"}
    if original.refuted or conflict or len(labs) > 1:
        return None
    affiliations = (*context, *identity.matching_footer_links(site_context, labs))
    if any(link.kind == "lab_org" and link.matches_lab(labs) and not link.matches_organization(organizations)
           for link in affiliations):
        return None
    return region.name


def _linked_affiliation(subject, region, trees, discovered, incoming, competing_links, evidence, names, organizations):
    """Join a named outgoing link to a destination's own positive affiliation."""
    matches = [
        (sid, anchor) for sid, anchors in incoming.items() if sid not in competing_links
        for anchor in anchors if anchor.refs
        and all(ref.document_id == region.document_id and ref.text_id in region.anchor_indices
                for ref in anchor.refs)
    ]
    if len(matches) != 1 or not any(field.indices != region.anchor_indices for field in region.fields):
        return ()
    sid, anchor = matches[0]
    tree = trees[sid]
    candidates = [item for item in discovered[sid] if item.name in names[sid]]
    if len(candidates) != 1 or identity.competing_profile_owner(tree, discovered[sid], names[sid]):
        return ()
    destination = candidates[0]
    if (destination.minimal or (destination.name != region.name and anchor.alias is None)
            or not all(tree.inside(unit.block_id, destination.root) for unit in tree.units)):
        return ()
    proof = evidence[destination]
    claims = [link for link in (*proof.local, *proof.affiliations) if link.kind == "person_org"]
    _, conflict = identity.local_status(subject, destination, [*proof.local, *proof.affiliations], organizations)
    if proof.refuted or conflict or not claims:
        return ()
    named_link = {ref.location for ref in anchor.refs}
    return tuple(identity.Link("person_org", region.name, link.right, link.refs | named_link, link.variants)
                 for link in claims)


def _explicit_lab_proof(region, labs, relevant, trees):
    """Directly stated relations of the relevant lab, in approved organization context."""
    exact = []
    for link in relevant:
        if (link.kind != "lab_org" or link.left not in labs or not identity._named_laboratory(link.left)
                or not identity._UNIVERSITY_NAME.fullmatch(link.right)
                or identity._NON_ORGANIZATION.search(link.right)):
            continue
        if link.footer and not region.joining:
            continue
        if region.joining and any(sid != region.document_id for sid, _, _ in link.refs):
            continue
        if any(
            (sid != region.document_id and (
                trees[sid].scope is None or not trees[sid].scope.contains(trees[sid].document.final_url)
            )) or any(
                _person(trees[sid].blocks[block]) or trees[sid].blocks[block].tag in {"li", "tr", "address"}
                for block in trees[sid].paths[bid] if not (sid == region.document_id and block == region.root)
            )
            for sid, bid, _ in link.refs
        ):
            continue
        exact.append(link)
    return exact


def _prepare(request, trees, diagnostics, organizations):
    subject = request.subject
    diagnostics.document_identity = {sid: DocumentIdentity() for sid in trees}
    initial = []
    site_context = defaultdict(list)
    origins = {}
    for sid, tree in trees.items():
        url = urlsplit(tree.document.final_url)
        origins[sid] = (url.scheme, url.netloc.lower())
        for link in identity.context_links(tree, diagnostics.document_identity[sid].affiliation):
            if link.footer or link.kind == "lab_alias":
                site_context[origins[sid]].append(link)
            else:
                initial.append(link)
    names = identity.aliases(subject, initial)
    document_urls, final_documents = defaultdict(list), defaultdict(list)
    for sid, tree in trees.items():
        if tree.scope is not None and tree.scope.contains(tree.document.final_url):
            final_documents[tree.scope.prepare(tree.document.final_url)].append(sid)
        for url in {tree.document.original_url, tree.document.final_url}:
            document_urls[url].append(sid)
    acquired_urls = final_documents.keys()
    discovered = {sid: identity.discover(tree, subject, names, acquired_urls=acquired_urls)
                  for sid, tree in trees.items()}
    context = initial + [
        link for sid, regions in discovered.items() for region in regions if region.name in names
        for link in identity.region_links(trees[sid].document, region) if link.kind == "alias"
    ]
    names = identity.aliases(subject, context)
    preview = _IDENTITY_PREVIEW.get()
    inspect_documents = preview[1] if preview else None
    if inspect_documents is not None:
        structure_documents = preview[2]
        for number, trace in enumerate(diagnostics.document_identity.values(), 1):
            if not structure_documents:
                trace.discovery.unit_decisions = {}
            elif number in structure_documents:
                trace.discovery.directory_structure = []
    incoming = defaultdict(list)
    incoming_owners = defaultdict(set)
    primary_name = identity.aliases(subject, ())
    for sid, tree in trees.items():
        for _, destination, _, owners in identity.directory_link_owners(tree, final_documents):
            incoming_owners[destination].add(owners)
        for anchor in identity.candidate_anchors(tree, primary_name, final_documents):
            trace = diagnostics.document_identity[sid]
            trace.linked_candidate_anchors += 1
            if anchor.alias:
                trace.linked_bilingual_anchors += 1
            incoming[anchor.destination_id].append(anchor)
    competing_links = {
        sid for sid, anchors in incoming.items()
        if any(owners - (names | identity.aliases(subject, (anchor.alias,) if anchor.alias else ()))
               for anchor in anchors for owners in incoming_owners[sid])
    }
    linked_aliases = {
        sid: (anchors[0].alias,) for sid, anchors in incoming.items()
        if len(anchors) == 1 and sid not in competing_links and anchors[0].alias
    }
    local_names = {sid: names | identity.aliases(subject, linked_aliases.get(sid, ())) for sid in trees}
    discovered = {
        sid: identity.discover(tree, subject, local_names[sid], diagnostics.document_identity[sid].discovery,
                               acquired_urls=acquired_urls, final_documents=final_documents)
        for sid, tree in trees.items()
    }
    other_names = {region.name for sid, regions in discovered.items() for region in regions
                   if region.name not in local_names[sid]}
    evidence = {
        region: _region_identity(subject, trees[sid], region, organizations)
        for sid, regions in discovered.items() for region in regions if region.name in local_names[sid]
    }
    claims = defaultdict(set)
    for region, original in evidence.items():
        tree = trees[region.document_id]
        if (original.refuted or region.minimal
                or not all(tree.inside(unit.block_id, region.root) for unit in tree.units)):
            continue
        for link in (*original.local, *original.affiliations):
            if link.kind == "person_org":
                claims[region.document_id].add(
                    _normalize(subject.organization) if link.matches_organization(organizations) else link.right
                )
    cross_collision = len(claims) > 1 and len(set().union(*claims.values())) > 1
    outcomes, pending = {}, []
    for sid, tree in trees.items():
        regions = discovered[sid]
        trace = diagnostics.document_identity[sid]
        trace.document_links, trace.named_document_links = identity.document_link_counts(
            tree.document, names, document_urls,
        )
        outcome = outcomes[sid] = Outcome(tree.document, IdentityStatus.UNCERTAIN)
        candidates = [region for region in regions if region.name in local_names[sid]]
        trace.candidate_regions = len(candidates)
        trace.discovered_regions = len(regions)
        trace.incoming_anchors = len(incoming[sid])
        alias_names = identity.aliases(subject, linked_aliases.get(sid, ())) - primary_name
        trace.linked_alias_applied = bool(alias_names)
        trace.linked_alias_matched = any(identity.contains_name(unit.value, alias_names) for unit in tree.units)
        trace.unmatched_region_origins.update(
            identity.region_origin(tree, region) for region in regions if region.name not in local_names[sid]
        )
        anchors = incoming[sid]
        linked_owner_conflict = (
            sid in competing_links or identity.competing_profile_owner(tree, regions, local_names[sid])
        ) if anchors else False
        if anchors:
            if len(anchors) == 1:
                trace.reasons["linked_unique_destination"] += 1
            if not trace.discovery.name_present:
                trace.reasons["linked_visible_name_missing"] += 1
            if linked_owner_conflict and not any(region.joining or region.directory_card for region in candidates):
                trace.reasons["linked_competing_owner"] += 1
                if sid in competing_links or candidates:
                    trace.reasons["linked_context_competing_boundary"] = 1
                    trace.reasons["llm_review_ineligible"] += 1
                    diagnostics.identity["rule"] += 1
                    continue
        if not candidates:
            if not trace.discovery.name_present:
                trace.reasons["target_name_not_found"] += 1
            elif trace.discovery.target_anchors:
                trace.reasons["target_region_not_found"] += 1
            else:
                trace.reasons["target_anchor_not_found"] += 1
            if regions:
                trace.reasons["candidate_name_mismatch"] += 1
                if len(local_names[sid]) == 1:
                    trace.reasons["explicit_alias_not_found"] += 1
            if len(regions) == 1 and _person(tree.blocks[regions[0].root]) and subject.email:
                links = identity.region_links(tree.document, regions[0])
                addresses = {link.right for link in links if link.kind == "email"}
                if len(addresses) == 1 and _normalize(str(subject.email)) not in addresses:
                    outcome.status = IdentityStatus.REJECTED
                    trace.reasons["rule_rejected"] += 1
            if outcome.status == IdentityStatus.UNCERTAIN and anchors:
                if regions:
                    trace.reasons["linked_context_unmatched_regions"] += 1
                if len(anchors) != 1:
                    trace.reasons["linked_context_ambiguous"] += 1
                    trace.reasons["linked_context_multiple_anchors"] += 1
                elif (review := _linked_identity_candidate(
                    subject, trees, sid, anchors[0], other_names, organizations, regions, trace,
                    directory_owner=_linked_directory_owner(
                        subject, anchors[0], trees, discovered, evidence, organizations, context,
                        site_context[origins[anchors[0].refs[0].document_id]],
                    ) if not trace.discovery.name_present and not cross_collision else None,
                )) is not None:
                    pending.append(review)
                    trace.linked_review_sources = 1
                    trace.review_units += len(review.job.refs)
                    trace.reasons["llm_review_without_region"] += 1
                    trace.reasons["llm_review_eligible"] += 1
                    continue
                else:
                    trace.reasons["linked_context_unavailable"] += 1
            trace.reasons["llm_review_ineligible"] += 1
            diagnostics.identity["rule"] += 1
            continue
        for region in candidates:
            original = evidence[region]
            if original.refuted:
                positive = any(
                    link.kind == "person_org" and link.matches_organization(organizations)
                    or link.kind == "email" and subject.email and link.right == _normalize(str(subject.email))
                    for link in (*original.local, *original.affiliations)
                )
                reason = "identity_evidence_conflict" if positive else "explicit_identity_refutation"
                trace.reasons[reason] += 1
                diagnostics.identity["rule"] += 1
                continue
            local = list(original.local)
            labs = {link.right for link in local if link.kind == "person_lab"}
            if region.joining is not None or region.directory_card:
                trace.affiliation["person_lab"] += len(labs)
            status, conflict = identity.local_status(subject, region, local, organizations)
            email_match = subject.email and any(
                link.kind == "email" and link.right == _normalize(str(subject.email)) for link in local
            )
            standalone = original.standalone
            raw_prose = original.prose
            related_prose = tuple(ref for ref in raw_prose
                                  if identity.contains_name(ref.quote, organizations))
            prose = tuple(
                ref for ref in related_prose if _safe(ref, other_names)
                and not extraction._MIXED_PROSE.search(
                    re.sub(r"\baffiliated with\b", "affiliated", ref.quote, flags=re.I)
                )
                and not (standalone and extraction._PRIVATE.search(ref.quote))
            )
            _, prose_conflict = identity.local_status(subject, region, local + list(original.affiliations), organizations)
            if (prose_conflict or conflict or len(labs) > 1 or (
                cross_collision and sid in claims and not email_match
            )):
                trace.reasons["identity_evidence_conflict"] += 1
                trace.reasons["llm_review_ineligible"] += 1
                diagnostics.identity["rule"] += 1
                continue
            rule_confirmed = status == IdentityStatus.CONFIRMED and (len(candidates) == 1 or email_match)
            if len(candidates) > 1 and not rule_confirmed:
                trace.reasons["multiple_candidate_regions"] += 1
                trace.reasons["llm_review_ineligible"] += 1
                diagnostics.identity["rule"] += 1
                continue
            # Keep only identity links relevant to this focus and its possible lab.
            relevant = [link for link in (*context, *linked_aliases.get(sid, ()))
                        if (link.kind == "lab_org" and link.matches_lab(labs))
                        or (link.kind == "alias" and region.name in (link.left, link.right)
                            and _normalize(subject.name) in (link.left, link.right))]
            site_proof = region.joining is not None or region.directory_card
            if site_proof and origins[sid][0] == "https" and origins[sid][1]:
                site = site_context[origins[sid]]
                relevant.extend(identity.matching_footer_links(site, labs))
                trace.affiliation["footer_lab_org_available"] = sum(link.kind == "lab_org" for link in site)
                trace.affiliation["explicit_lab_aliases_available"] = sum(
                    link.kind == "lab_alias" or bool(link.lab_variants) for link in site
                )
                trace.affiliation["lab_name_matches"] = sum(link.kind == "lab_org" for link in relevant)
                trace.affiliation["organization_name_matches"] = sum(
                    link.kind == "lab_org" and link.matches_organization(organizations) for link in relevant
                )
            expected_org = _normalize(subject.organization)
            context_organizations = {
                expected_org if link.matches_organization(organizations) else link.right
                for link in relevant if link.kind == "lab_org"
            }
            if len(context_organizations) > 1 or (
                (region.directory_card or rule_confirmed) and context_organizations - {expected_org}
            ):
                trace.reasons["identity_evidence_conflict"] += 1
                trace.reasons["llm_review_ineligible"] += 1
                diagnostics.identity["rule"] += 1
                continue
            if rule_confirmed:
                outcome.confirmed.append(region)
                trace.reasons["rule_confirmed"] += 1
                diagnostics.identity["rule"] += 1
                continue
            linked = () if cross_collision or region.joining else _linked_affiliation(
                subject, region, trees, discovered, incoming, competing_links, evidence, local_names, organizations,
            )
            # Marked standalone profiles, bounded cards and exact News relations can use
            # explicit local proof. Preserve the legacy review for other profile contexts.
            explicit = _explicit_lab_proof(region, labs, relevant, trees) if (
                standalone or site_proof
            ) else []
            local_proof = [*local, *linked]
            context_proof = [link for link in relevant if link.kind == "alias"] + explicit
            proof_locations = frozenset().union(*(link.refs for link in (*local_proof, *context_proof)))
            direct = any(link.kind == "person_org" for link in local)
            rule_proof = bool(linked or explicit or (region.directory_card and direct))
            if rule_proof and _final_identity_proof(
                subject, region, local_proof, context_proof, proof_locations,
                organizations, trace.proof_validation,
            ):
                outcome.confirmed.append(region)
                trace.reasons["rule_confirmed_by_profile_link" if linked else "rule_confirmed_by_proof"] += 1
                diagnostics.identity["rule"] += 1
                continue
            if region.minimal and not region.directory_card and len(labs) != 1:
                trace.reasons["identity_evidence_conflict"] += 1
                diagnostics.identity["rule"] += 1
                continue
            local = [link for link in local if link.kind != "email"]
            links = [link for link in local + relevant
                     if not link.footer and all(_region_shareable(ref, other_names, region)
                            for ref in _refs(trees, link.refs))]
            if site_proof:
                if not any(link.kind == "lab_org" and link.matches_organization(organizations) for link in links):
                    footer = _shareable_footer(trees, region, relevant, organizations, other_names)
                    if footer is not None:
                        links.append(footer)
                trace.affiliation["shareable_organization_links"] = sum(
                    link.kind == "lab_org" and link.matches_organization(organizations) for link in links
                )
                if region.directory_card:
                    trace.affiliation["directory_cross_document_org"] += sum(
                        link.kind == "lab_org" and any(source != sid for source, _, _ in link.refs)
                        for link in links
                    )
            anchor = identity.references(tree.document, region.anchor_indices)
            cited = frozenset().union(*(link.refs for link in links))
            has_context = related_prose or any(link.kind != "alias" for link in local + relevant)
            has_safe_context = prose or any(link.kind != "alias" for link in links)
            organization = None
            directory_context = ()
            if region.minimal:
                possible_refs = frozenset().union(*(link.refs for link in (*local, *relevant)))
                has_context = identity.proof(subject, region, local, relevant, possible_refs, organizations)
                has_safe_context = has_context and identity.proof(
                    subject, region, local, relevant, cited, organizations,
                )
                if site_proof:
                    trace.affiliation["independent_proof"] = int(has_context)
                    trace.affiliation["shareable_proof"] = int(has_safe_context)
                    if not has_context and not any(link.kind == "lab_org" for link in relevant):
                        organization = _organization_review(trees, region, labs, organizations, other_names,
                                                            trace.affiliation)
                        if organization is not None:
                            provisional = organization.lab_link(next(iter(labs)))
                            reviewed = cited | provisional.refs
                            if identity.proof(subject, region, local, (*relevant, provisional), reviewed, organizations):
                                cited = reviewed
                                if region.directory_card and (
                                    any(source != sid for source, _, _ in provisional.refs)
                                    or any(ref.document_id != sid for ref in organization.attributes)
                                ):
                                    trace.affiliation["directory_cross_document_org"] += 1
                            else:
                                organization = None
                        trace.affiliation["logo_review_eligible"] = int(organization is not None)
                if region.directory_card and not has_context and organization is None:
                    directory_context = _directory_review_context(tree, region, organizations, other_names)
            if ((has_safe_context or organization is not None or directory_context)
                    and anchor and all(_safe(ref, other_names) for ref in anchor)):
                if directory_context:
                    # Keep the new review limited to the anchor and the card's own context.
                    cited, prose = frozenset(), directory_context
                    trace.reasons["directory_context_review"] += 1
                cited = cited | {ref.location for ref in (*anchor, *prose)}
                job = _job(subject, trees, (), _refs(trees, cited), focus=(sid, region.anchor))
                if region.joining is not None:
                    job.payload["joining_context"] = _joining_payload(region, job.refs)
                if organization is not None:
                    job.payload["organization_context"] = _organization_payload(organization, anchor, local)
                pending.append(IdentityCandidate(job, region, tuple(local), tuple(relevant), organization=organization,
                                                 directory_context_only=bool(directory_context)))
                trace.review_units += len(cited) + (len(organization.attributes) if organization is not None else 0)
                trace.reasons["llm_review_eligible"] += 1
                if not region.minimal:
                    outcome.status = None
            else:
                trace.reasons["unsafe_review_context" if has_context else "insufficient_independent_evidence"] += 1
                trace.reasons["llm_review_ineligible"] += 1
                diagnostics.identity["rule"] += 1
        if outcome.confirmed:
            outcome.status = IdentityStatus.CONFIRMED
        elif candidates and trace.reasons["explicit_identity_refutation"] == len(candidates):
            outcome.status = IdentityStatus.REJECTED
    if inspect_documents is not None:
        inspect_documents(trees, local_names, incoming, discovered, diagnostics, organizations)

    def review_order(entry):
        region = entry.region
        if region and region.joining:
            priority = 0
        elif region and not region.directory_card:
            priority = 1
        else:
            priority = 2 if region is None else 3
        return entry.directory_context_only, priority, len(entry.job.refs), entry.job.source_ids

    return outcomes, other_names, sorted(
        (entry for entry in pending if not outcomes[entry.job.source_ids[0]].confirmed), key=review_order,
    )


def _shareable_footer(trees, region, context, organizations, other_names):
    """Choose one original citation bundle for the explicitly matched relationship."""
    footer = [link for link in context if link.footer and link.matches_organization(organizations)]
    if not footer:
        return None
    names = other_names | identity.other_joining_names(trees[region.document_id], region)
    for link in sorted(footer, key=lambda link: (
        len(link.refs), sum(sid != region.document_id for sid, _, _ in link.refs), sorted(link.refs),
    )):
        if any(identity.contains_name(value, names) or extraction._PRIVATE.search(value)
               for value in (link.left, link.right)):
            continue
        if all(_region_shareable(ref, names, region) for ref in _refs(trees, link.refs)):
            return link
    return None


def _organization_review(trees, region, labs, organizations, other_names, stages=None):
    if len(labs) != 1:
        return None
    url = urlsplit(trees[region.document_id].document.final_url)
    if url.scheme != "https" or not url.netloc:
        return None
    source_ids = [sid for sid, tree in trees.items()
                  if (site := urlsplit(tree.document.final_url)).scheme == url.scheme
                  and site.netloc.lower() == url.netloc.lower()]
    links = [link for sid in source_ids for link in identity.context_links(trees[sid])]
    review = identity.organization_review(trees, source_ids, links, next(iter(labs)), organizations, stages)
    if review is None:
        return None
    names = other_names | identity.other_joining_names(trees[region.document_id], region)
    relationship = review.relationship
    quotes = (relationship.left, relationship.right, *(ref.quote for ref in review.attributes),
              *(ref.quote for ref in review.copyright))
    if (any(identity.contains_name(value, names) or extraction._PRIVATE.search(value) for value in quotes)
            or not all(_region_shareable(ref, names, region) for ref in _refs(trees, relationship.refs))):
        if stages is not None:
            stages["logo_unsafe_context"] += 1
        return None
    return review


def _organization_text_evidence(review, anchor, local):
    person_lab = set().union(*(link.refs for link in local if link.kind == "person_lab"))
    return {
        # The anchor is already part of the joining item's person_lab link.
        "anchor": person_lab.intersection(ref.location for ref in anchor),
        "person_lab": person_lab,
        "lab_org": review.relationship.refs,
        "copyright": {ref.location for ref in review.copyright},
    }


def _organization_payload(review, anchor, local):
    return {
        "same_image_resource": True,
        "header_alt": review.header_alt.model_dump(),
        "footer_alt": review.footer_alt.model_dump(),
        "required_text_evidence": {
            role: [{"document_id": sid, "block_id": block_id, "text_id": text_id}
                   for sid, block_id, text_id in sorted(locations, key=lambda item: (item[0], item[2]))]
            for role, locations in _organization_text_evidence(review, anchor, local).items()
        },
    }


def _identity_citations(candidate, answer, documents, allowed, counts):
    counts[f"answer_{answer.identity.value}"] += 1
    refs = answer.identity_evidence
    counts["text_refs_returned"] += len(refs)
    cited = {ref.location for ref in refs}
    required = set()
    if (scope := candidate.linked_scope) is not None:
        required.update(allowed)
        anchor = identity.references(documents[scope.document_id], scope.anchor_indices)
        if any(ref.location not in cited for ref in anchor):
            counts["anchor_missing"] += 1
    elif (review := candidate.organization) is not None:
        region = candidate.region
        anchor = identity.references(documents[region.document_id], region.anchor_indices)
        evidence = _organization_text_evidence(review, anchor, candidate.local)
        for kind, locations in evidence.items():
            if locations - cited:
                counts[f"{kind}_missing"] += 1
        required.update(*evidence.values())
    counts["text_refs_required"] += len(required)
    counts["text_refs_missing"] += len(required - cited)
    valid = True
    for ref in refs:
        if ref.location not in allowed:
            counts["text_ref_id_mismatch"] += 1
            valid = False
        elif not check_reference(documents, ref).quote_matches:
            counts["text_original_mismatch"] += 1
            valid = False
    return cited, valid


def _organization_citations(review, answer, documents, counts):
    counts["lab_alias_matches_true" if answer.lab_alias_matches else "lab_alias_matches_false"] += 1
    refs = answer.organization_evidence
    expected = {ref.location for ref in review.attributes}
    cited = {ref.location for ref in refs}
    counts["image_refs_required"] += len(expected)
    counts["image_refs_returned"] += len(refs)
    counts["image_refs_missing"] += len(expected - cited)
    counts["image_ref_duplicate"] += len(refs) - len(cited)
    if review.header_alt.location not in cited:
        counts["header_alt_missing"] += 1
    if review.footer_alt.location not in cited:
        counts["footer_alt_missing"] += 1
    valid = len(refs) == len(review.attributes) and cited == expected
    for ref in refs:
        if ref.location not in expected:
            counts["image_ref_id_mismatch"] += 1
        elif not check_image_alt(documents, ref):
            counts["image_original_mismatch"] += 1
            valid = False
    return valid


def _cited_organization(candidate, answer, trees, local, organizations, other_names, image_valid, counts):
    if not answer.lab_alias_matches:
        return None
    labs = {link.right for link in local if link.kind == "person_lab"}
    stages = Counter()
    counts["organization_recheck_checked"] += 1
    original = _organization_review(trees, candidate.region, labs, organizations, other_names, stages)
    if original is None or original != candidate.organization:
        counts["organization_recheck_failed"] += 1
        if stages["logo_conflicts"]:
            counts["organization_conflict"] += 1
        return None
    if not image_valid:
        return None
    return original.lab_link(next(iter(labs)))


def _final_identity_proof(subject, region, local, context, cited, organizations, counts):
    counts["identity_proof_checked"] += 1
    verified = identity.proof(subject, region, local, context, cited, organizations)
    if not verified:
        counts["identity_proof_failed"] += 1
    return verified


def _linked_identity_candidate(subject, trees, sid, anchor, other_names, organizations, regions, trace,
                               *, directory_owner=None):
    tree = trees[sid]
    aliases = (anchor.alias,) if anchor.alias else ()
    names = identity.aliases(subject, aliases)
    records = tuple(identity.unscoped_review(tree, names, organizations, regions, trace.reasons))
    competing_owner = identity.competing_profile_owner(tree, regions, names)
    nameless = None
    if directory_owner and not records and not competing_owner and not trace.reasons["linked_context_competing_boundary"]:
        nameless = identity.nameless_profile_review(tree, directory_owner, organizations)
        if nameless is not None:
            records = (nameless,)
    if len(records) != 1 or competing_owner:
        if (records or trace.reasons["linked_context_competing_boundary"]
                or any(identity.region_origin(tree, region) != "heading_only" for region in regions)):
            trace.reasons["linked_context_ambiguous"] += 1
            trace.reasons["linked_context_competing_boundary"] = 1
        return None
    record = records[0]

    def shareable(ref):
        return (_safe(ref, other_names) and not extraction._PRIVATE.search(ref.quote)
                and check_reference({ref.document_id: trees[ref.document_id].document}, ref).quote_matches)

    refs = (*anchor.refs, *identity.references(tree.document, record.indices))
    if not all(shareable(ref) for ref in refs):
        trace.reasons["unsafe_review_context"] += 1
        return None
    scope = record.scope
    _, conflict = identity.local_status(
        subject, scope, identity.region_links(tree.document, scope), organizations,
    )
    if conflict:
        trace.reasons["identity_evidence_conflict"] += 1
        return None
    fields = tuple(field for field in scope.fields if (
        field.indices == scope.anchor_indices or field.label in identity._ORG_LABELS
        or (field.label in {"role", "title"} and extraction._ROLE.fullmatch(field.value))
        or (not field.label and (match := extraction._OWNED_PROSE.fullmatch(field.value))
            and _normalize(match["owner"]) == scope.name
            and not extraction._SHARED_PROSE.search(field.value)
            and not extraction._PERSON_REFERENCE.search(field.value)
            and not re.search(r"\b(?:[A-Z][a-z]+|[A-Z]{3,})(?:\s+(?:[A-Z][a-z]+|[A-Z]{3,}))+\b",
                              field.value[match.end("owner"):])
            and not extraction._NEGATED.search(field.value))
    ) and all(shareable(ref) for ref in identity.references(tree.document, field.indices)))
    scope = Region(scope.document_id, scope.anchor, scope.root, scope.name, scope.anchor_indices,
                   fields, minimal=True)
    job = _job(subject, trees, (), refs, focus=(sid, scope.anchor))
    job.payload["named_link"] = {
        "from_document_id": anchor.refs[0].document_id,
        "text_ids": [ref.text_id for ref in anchor.refs],
        "to_document_id": sid,
    }
    organization = record.organization
    if nameless is not None:
        organization = replace(organization, refs=organization.refs | {ref.location for ref in anchor.refs})
        trace.reasons["linked_nameless_profile_review"] += 1
    local = (organization,) if organization else ()
    return IdentityCandidate(job, local=local, context=aliases, linked_scope=scope)


def _extraction_jobs(subject, trees, outcomes, model, tokens, diagnostics, other_names):
    facts, jobs = [], []
    scopes, refs = {}, {}
    contexts = {}
    for outcome in outcomes.values():
        doc = outcome.document
        tree = trees[doc.source_id]
        for region in outcome.confirmed:
            facts.extend(extraction.statements(doc, region, tree=tree, other_names=other_names))
            if region.joining:
                joining = extraction.joining_context(doc, region)
                if joining and all(_region_shareable(ref, other_names, region, extraction_job=True)
                                   for ref in joining.refs):
                    job = _job(subject, trees, (region,), joining.refs)
                    job.payload["joining_context"] = _joining_payload(region, job.refs)
                    jobs.append(job)
                    contexts[joining.body.location] = joining
                else:
                    diagnostics.omitted["context_not_shareable"] += 1
            for context in extraction.prose_context(doc, tree, region):
                if context is None or not all(_safe(ref, other_names, extraction=True) for ref in context.refs):
                    diagnostics.omitted["context_not_shareable"] += 1
                    continue
                location = context.body.location
                if location in contexts:
                    continue
                key = (region.document_id, region.root)
                bundle = {ref.location: ref for ref in context.refs}
                next_scopes = {**scopes, key: region}
                next_refs = {**refs, **bundle}
                proposed = _job(subject, trees, tuple(next_scopes.values()), tuple(next_refs.values()))
                if scopes and len(encode_request(
                    _PROFILE_EXTRACTION_PROMPT, proposed.payload, ExtractionAnswer, model, tokens,
                )) > MAX_REQUEST_BYTES:
                    jobs.append(_job(subject, trees, tuple(scopes.values()), tuple(refs.values())))
                    scopes, refs = {key: region}, bundle
                else:
                    scopes, refs = next_scopes, next_refs
                contexts[location] = context
    if scopes:
        jobs.append(_job(subject, trees, tuple(scopes.values()), tuple(refs.values())))
    return facts, contexts, jobs


async def _hybrid(request, trees, outcomes, pending, diagnostics, errors, client, models, tokens, blocked,
                  other_names, organizations):
    documents = {sid: tree.document for sid, tree in trees.items()}
    start = monotonic()
    terminal = None
    expired = set()

    async def call(job, task, prompt, schema, maximum, deadline):
        nonlocal terminal
        model = models[task]
        code = terminal
        if code is None and client is None:
            code = blocked
        if code is None and (diagnostics.calls[task] >= maximum or task in expired or monotonic() >= deadline):
            code = "budget_exhausted"
        if code is None and any(not check_reference(documents, ref).quote_matches for ref in job.refs):
            code = "invalid_reference"
        if code is None and len(encode_request(prompt, job.payload, schema, model, tokens)) > MAX_REQUEST_BYTES:
            code = "request_too_large"
        if code is not None:
            if task == "identity":
                for sid in job.source_ids:
                    diagnostics.document_identity[sid].reasons[code] += 1
            _error(errors, job.source_ids, task, code)
            return None
        diagnostics.calls[task] += 1
        began = monotonic()
        active_deadline = min(began + CALL_SECONDS, deadline)
        token = current_call_deadline.set(active_deadline)
        try:
            async with asyncio.timeout(max(0, active_deadline - began)):
                result = await client.complete(prompt, job.payload, schema, model=model)
        except TimeoutError:
            if task == "identity":
                for sid in job.source_ids:
                    diagnostics.document_identity[sid].reasons["llm_call_failed"] += 1
            if active_deadline == deadline:
                expired.add(task)
            _error(errors, job.source_ids, task, "timeout")
            return None
        except ValueError:
            _error(errors, job.source_ids, task, "invalid_configuration")
            terminal = "invalid_configuration"
            return None
        finally:
            current_call_deadline.reset(token)
            diagnostics.llm_ms += (monotonic() - began) * 1000
        diagnostics.tokens += result.usage.total_tokens or 0
        if result.error:
            if task == "identity":
                for sid in job.source_ids:
                    diagnostics.document_identity[sid].reasons["llm_call_failed"] += 1
            _error(errors, job.source_ids, task, result.error)
            if result.error in _TERMINAL:
                terminal = result.error
            return None
        return result.value

    for candidate in pending:
        job = candidate.job
        prompt, schema = candidate.response_format
        answer = await call(job, "identity", prompt, schema, IDENTITY_CALLS,
                            start + IDENTITY_SECONDS)
        if answer is None:
            continue
        diagnostics.identity["llm"] += 1
        sid = job.source_ids[0]
        outcome = outcomes[sid]
        trace = diagnostics.document_identity[sid]
        # Count omissions per answer before adding them to the document totals.
        counts = Counter()
        allowed = {ref.location for ref in job.refs}
        cited, valid = _identity_citations(candidate, answer, documents, allowed, counts)
        outcome.status = IdentityStatus.UNCERTAIN
        region = candidate.region
        if region is None:
            scope = candidate.linked_scope
            if (valid and cited == allowed and answer.identity == IdentityStatus.CONFIRMED
                    and scope is not None and scope.fields and _final_identity_proof(
                        request.subject, scope, candidate.local, candidate.context, cited, organizations, counts,
                    )):
                outcome.status = IdentityStatus.CONFIRMED
                outcome.confirmed.append(scope)
                counts["confirmed_scope_created"] += 1
                trace.reasons["llm_confirmed_minimal_scope"] += 1
                diagnostics.contributions["llm_confirmed_regions"] += 1
            elif valid and answer.identity == IdentityStatus.UNCERTAIN:
                trace.reasons["llm_uncertain"] += 1
            else:
                trace.reasons["llm_proof_unverified"] += 1
                diagnostics.omitted["unverified_identity"] += 1
            trace.proof_validation.update(+counts)
            continue
        local, context = list(candidate.local), candidate.context
        standalone = identity.standalone_profile(trees[region.document_id], region)
        focus_prose = tuple(ref for ref in identity.review_context(outcome.document, region, standalone=standalone)
                            if ref.location in allowed)
        has_negative = identity.disambiguates(request.subject, region, focus_prose, organizations)
        local = local + list(identity.cited_affiliations(outcome.document, region, focus_prose, standalone=standalone))
        _, conflicting = identity.local_status(request.subject, region, local, organizations)
        if conflicting:
            counts["conflicting_affiliation"] += 1
        if has_negative:
            counts["negative_identity_evidence"] += 1
        if candidate.organization is not None:
            image_valid = _organization_citations(candidate.organization, answer, documents, counts)
            if valid and answer.identity == IdentityStatus.CONFIRMED:
                verified = _cited_organization(
                    candidate, answer, trees, local, organizations, other_names, image_valid, counts,
                )
                if verified is not None:
                    context = (*context, verified)
                else:
                    valid = False
        positive = identity.proof(request.subject, region, local, context, allowed, organizations)
        if (valid and not has_negative and not conflicting and answer.identity == IdentityStatus.CONFIRMED
                and _final_identity_proof(request.subject, region, local, context, cited, organizations, counts)):
            outcome.status = IdentityStatus.CONFIRMED
            outcome.confirmed.append(region)
            counts["confirmed_scope_created"] += 1
            trace.reasons["llm_confirmed"] += 1
            diagnostics.contributions["llm_confirmed_regions"] += 1
        elif (valid and not positive and not conflicting and answer.identity == IdentityStatus.REJECTED
              and {ref.location for ref in identity.references(outcome.document, region.anchor_indices)} <= cited
              and identity.disambiguates(request.subject, region, (ref for ref in focus_prose if ref.location in cited),
                                        organizations)):
            outcome.status = IdentityStatus.REJECTED
            trace.reasons["llm_rejected"] += 1
        else:
            reason = "llm_uncertain" if valid and answer.identity == IdentityStatus.UNCERTAIN else "llm_proof_unverified"
            trace.reasons[reason] += 1
            if reason == "llm_proof_unverified":
                diagnostics.omitted["unverified_identity"] += 1
        trace.proof_validation.update(+counts)

    facts, contexts, jobs = _extraction_jobs(
        request.subject, trees, outcomes, models["extraction"], tokens, diagnostics, other_names,
    )
    rule_keys = {fact.key for fact in facts}
    diagnostics.contributions["rule_exposures"] = len(rule_keys)
    diagnostics.candidate_count += len(facts)
    diagnostics.validated_count += len(facts)
    for job in jobs:
        answer = await call(job, "extraction", _PROFILE_EXTRACTION_PROMPT, ExtractionAnswer, EXTRACTION_CALLS,
                            start + SESSION_SECONDS)
        if answer is None:
            continue
        sent = {ref.location for ref in job.refs}
        diagnostics.candidate_count += len(answer.exposures)
        diagnostics.contributions["llm_extraction_candidates"] += len(answer.exposures)
        for candidate in answer.exposures:
            if diagnostics.extraction_validation is None:
                verified, reason = extraction.validate_candidate(candidate, documents, sent, contexts)
            else:
                detail = {"type": candidate.type.value, "subtype": candidate.subtype}
                verified, reason = extraction.validate_candidate(candidate, documents, sent, contexts, diagnostic=detail)
                detail["result"] = reason or "accepted"
                diagnostics.extraction_validation.append(detail)
            if verified is None:
                diagnostics.omitted[reason] += 1
            else:
                facts.append(verified)
                diagnostics.validated_count += 1
                diagnostics.contributions["llm_validated_candidates"] += 1
    diagnostics.contributions["llm_added_unique_exposures"] = len({fact.key for fact in facts} - rule_keys)
    return facts


def run_profiling(request: ProfilingRequest) -> ProfilingResponse:
    request = ProfilingRequest.model_validate(request)
    with request_evidence(request.documents):
        return _profile(request)


def _profile(request):
    scope = _site_scope()
    trees = {doc.source_id: identity.index_document(doc, scope=scope) for doc in request.documents}
    diagnostics = Diagnostics()
    organizations = frozenset(_normalize(value) for value in (request.subject.organization, *_ORGANIZATION_ALIASES.get()))
    outcomes, other_names, pending = _prepare(request, trees, diagnostics, organizations)
    errors = []
    default, models = _models()
    approval = _APPROVAL.get()
    transport, runner, observer, extraction_diagnostics = approval or (None, None, None, False)
    if extraction_diagnostics:
        diagnostics.extraction_validation = []
    blocked = "gateway_not_approved" if approval is None else "invalid_configuration"
    preview = _IDENTITY_PREVIEW.get()
    if preview is not None:
        planned = 0
        for candidate in pending:
            job = candidate.job
            prompt, schema = candidate.response_format
            sid = job.source_ids[0]
            outcomes[sid].status = IdentityStatus.UNCERTAIN
            reasons = diagnostics.document_identity[sid].reasons
            reasons["gateway_disabled_for_diagnostics"] += 1
            if planned >= IDENTITY_CALLS:
                reasons["budget_exhausted"] += 1
            elif len(encode_request(
                prompt, job.payload, schema, models["identity"], DEFAULT_TOKENS,
            )) > MAX_REQUEST_BYTES:
                reasons["request_too_large"] += 1
            else:
                planned += 1
        observer = preview[0]
        observer(diagnostics)
        return _profiling_response(request, outcomes, [], errors)
    try:
        tokens = int(os.getenv("DFSA_LLM_MAX_COMPLETION_TOKENS", str(DEFAULT_TOKENS))) if approval else DEFAULT_TOKENS
        session = MindlogicSession.from_env(model=default, max_completion_tokens=tokens,
                                            transport=transport) if approval else None
    except ValueError:
        session, tokens = None, DEFAULT_TOKENS

    async def run():
        if session is None:
            return await _hybrid(
                request, trees, outcomes, pending, diagnostics, errors, None, models, tokens, blocked,
                other_names, organizations,
            )
        async with session:
            return await _hybrid(
                request, trees, outcomes, pending, diagnostics, errors, session, models, tokens, blocked,
                other_names, organizations,
            )

    facts = runner(run()) if runner else asyncio.run(run())
    verified = extraction.build_exposures(facts)
    if observer:
        observer(diagnostics)
    return _profiling_response(request, outcomes, verified, errors)


def _profiling_response(request, outcomes, exposures, errors):
    sources = [
        Source(source_id=sid, url=outcome.document.final_url, processing_status=(
            ProcessingStatus.REJECTED if outcome.status == IdentityStatus.REJECTED else ProcessingStatus.SUCCESS
        ), identity_status=outcome.status)
        for sid, outcome in outcomes.items()
    ]
    status = ModuleStatus.SUCCESS
    if errors:
        status = (ModuleStatus.PARTIAL_SUCCESS if any(source.identity_status is not None for source in sources)
                  else ModuleStatus.FAILED)
    return ProfilingResponse(schema_version=request.schema_version, request_id=request.request_id,
                             status=status, errors=errors, sources=sources, exposures=exposures)

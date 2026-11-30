
"""v0.2 profiling at the existing Explorer and Orchestrator boundary."""

import asyncio
import os
import re
from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from time import monotonic

from dfsa._documents import ParsedDocument
from dfsa.contracts.common import ErrorDetail, IdentityStatus, ModuleStatus, ProcessingStatus
from dfsa.contracts.profiling import ProfilingRequest, ProfilingResponse, Source

from . import extraction_v2 as extraction
from . import identity_v2 as identity
from ._structure import _normalize, _person
from .llm_adapter import (
    CALL_SECONDS, DEFAULT_TOKENS, MAX_REQUEST_BYTES, SESSION_SECONDS, MindlogicSession,
    current_call_deadline, encode_request,
)
from .identity_v2 import Region
from .llm_tasks import (
    EXTRACTION_PROMPT, IDENTITY_PROMPT, ExtractionAnswer, IdentityAnswer, Reference, check_reference,
)

DEFAULT_MODEL = "claude-sonnet-5-5"
IDENTITY_CALLS, EXTRACTION_CALLS, IDENTITY_SECONDS = 6, 4, 65
_APPROVAL = ContextVar("profiling_gateway_approval", default=None)
_RETRYABLE = {"timeout", "server_error", "network_error", "rate_limit"}
_TERMINAL = {"authentication", "insufficient_credits", "permission", "call_limit"}
_SAFE_TEXT = re.compile(r"[\w.,'’ /()&–\-:：]+", re.UNICODE)
_CONTACT = re.compile(r"(?:https?[:/]|www\.|\d[\d ().-]{6,}\d)", re.I)


@contextmanager
def approved_profiling(*, transport=None, runner=None, observer=None):
    """Bind reviewed Gateway access at the caller's request boundary."""
    token = _APPROVAL.set((transport, runner, observer))
    try:
        yield
    finally:
        _APPROVAL.reset(token)


@dataclass
class Diagnostics:
    identity: Counter = field(default_factory=Counter)
    omitted: Counter = field(default_factory=Counter)
    calls: Counter = field(default_factory=Counter)
    candidate_count: int = 0
    validated_count: int = 0
    llm_ms: float = 0.0
    tokens: int = 0


@dataclass
class Outcome:
    document: ParsedDocument
    status: IdentityStatus | None
    confirmed: list[Region] = field(default_factory=list)


@dataclass(frozen=True)
class Job:
    source_ids: tuple[str, ...]
    scopes: tuple[Region, ...]
    refs: tuple[Reference, ...]
    payload: dict


def _safe(reference):
    text = reference.quote.strip()
    return bool(text and _SAFE_TEXT.fullmatch(text) and not _CONTACT.search(text))


def _scope(region):
    return {"document_id": region.document_id, "block_id": region.root}


def _payload(subject, docs, scopes, refs, *, task):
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
                        "tag": tree.blocks[bid].tag} for bid in sorted(ids)],
            "texts": [{"text_id": ref.text_id, "block_id": ref.block_id, "text": ref.quote}
                      for ref in sorted(citations.values(), key=lambda r: r.text_id)],
        })
    return {
        "subject": {"name": subject.name, "organization": subject.organization},
        "documents": documents,
        **({"focus": {"document_id": scopes[0].document_id, "block_id": scopes[0].anchor}}
           if task == "identity"
           else {"confirmed_scopes": [_scope(region) for region in scopes]}),
    }


def _job(subject, docs, scopes, refs, task):
    return Job(tuple(dict.fromkeys(region.document_id for region in scopes)), scopes, refs,
               _payload(subject, docs, scopes, refs, task=task))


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


def _prepare(request, trees, diagnostics):
    subject = request.subject
    initial = [link for tree in trees.values() for link in identity.context_links(tree)]
    names = identity.aliases(subject, initial)
    discovered = {sid: identity.discover(tree, subject, names) for sid, tree in trees.items()}
    context = initial + [
        link for sid, regions in discovered.items() for region in regions if region.name in names
        for link in identity.region_links(trees[sid].document, region) if link.kind == "alias"
    ]
    names = identity.aliases(subject, context)
    outcomes, pending = {}, []
    for sid, tree in trees.items():
        regions = discovered[sid] = identity.discover(tree, subject, names)
        outcome = outcomes[sid] = Outcome(tree.document, IdentityStatus.UNCERTAIN)
        candidates = [region for region in regions if region.name in names]
        if not candidates:
            if len(regions) == 1 and _person(tree.blocks[regions[0].root]) and subject.email:
                links = identity.region_links(tree.document, regions[0])
                if any(link.kind == "email" and link.right != _normalize(str(subject.email)) for link in links):
                    outcome.status = IdentityStatus.REJECTED
            diagnostics.identity["rule"] += 1
            continue
        for region in candidates:
            local = identity.region_links(tree.document, region)
            status, conflict = identity.local_status(subject, region, local)
            email_match = subject.email and any(
                link.kind == "email" and link.right == _normalize(str(subject.email)) for link in local
            )
            if status == IdentityStatus.CONFIRMED and (len(candidates) == 1 or email_match):
                outcome.confirmed.append(region)
                diagnostics.identity["rule"] += 1
                continue
            if conflict or len(candidates) > 1:
                diagnostics.identity["rule"] += 1
                continue
            # Keep only identity links relevant to this focus and its possible lab.
            labs = {link.right for link in local if link.kind == "person_lab"}
            relevant = [link for link in context
                        if (link.kind == "lab_org" and link.left in labs)
                        or (link.kind == "alias" and region.name in (link.left, link.right)
                            and _normalize(subject.name) in (link.left, link.right))]
            organizations = {link.right for link in relevant if link.kind == "lab_org"}
            if len(organizations) > 1:
                diagnostics.identity["rule"] += 1
                continue
            local = [link for link in local if link.kind != "email"]
            links = [link for link in local + relevant if all(_safe(ref) for ref in _refs(trees, link.refs))]
            cited = frozenset().union(*(link.refs for link in links))
            if identity.proof(subject, region, local, relevant, cited):
                pending.append((len(cited), _job(subject, trees, (region,), _refs(trees, cited), "identity"),
                                local, relevant))
                outcome.status = None
            else:
                diagnostics.identity["rule"] += 1
        if outcome.confirmed:
            outcome.status = IdentityStatus.CONFIRMED
    confirmed_profiles = {
        (outcome.document.final_url, region.name)
        for outcome in outcomes.values() for region in outcome.confirmed
    }
    for sid, regions in discovered.items():
        outcome = outcomes[sid]
        if outcome.confirmed or outcome.status == IdentityStatus.REJECTED:
            continue
        candidates = [region for region in regions if region.name in names]
        if len(candidates) != 1:
            continue
        region = candidates[0]
        _, conflict = identity.local_status(subject, region, identity.region_links(outcome.document, region))
        if not conflict and identity.linked_profile(outcome.document, region, confirmed_profiles):
            outcome.status = IdentityStatus.CONFIRMED
            outcome.confirmed.append(region)
    return outcomes, sorted(
        (entry for entry in pending if not outcomes[entry[1].source_ids[0]].confirmed),
        key=lambda entry: (entry[0], entry[1].source_ids),
    )


def _shareable_statement(fact, subject):
    if not all(_safe(ref) for ref in fact.evidence):
        return False
    if fact.type == "affiliation":
        return (_normalize(fact.value) == _normalize(subject.organization)
                or bool(re.search(r"\b(?:university|institute|lab|laboratory|college)\b", fact.value, re.I)))
    # Proper names and coordinations are ambiguous in unconstrained prose.
    return bool(re.fullmatch(r"[a-z][a-z0-9 -]{0,159}", fact.value)
                and not set(fact.value.split()) & {"with", "and", "for", "by"})


def _extraction_jobs(subject, trees, outcomes, model, tokens, diagnostics):
    facts, supported, jobs = [], [], []
    scopes, refs = [], []
    for outcome in outcomes.values():
        for region in outcome.confirmed:
            for fact, rule in extraction.statements(outcome.document, region):
                if rule:
                    facts.append(fact)
                supported.append(fact)
                if rule:
                    continue
                if not _shareable_statement(fact, subject):
                    diagnostics.omitted["context_not_shareable"] += 1
                    continue
                next_scopes = tuple(dict.fromkeys([*scopes, region]))
                next_refs = tuple(dict.fromkeys([*refs, *(ref.location for ref in fact.evidence)]))
                proposed = _job(subject, trees, next_scopes, _refs(trees, next_refs), "extraction")
                if scopes and len(encode_request(
                    EXTRACTION_PROMPT, proposed.payload, ExtractionAnswer, model, tokens,
                )) > MAX_REQUEST_BYTES:
                    jobs.append(_job(subject, trees, tuple(scopes), _refs(trees, refs), "extraction"))
                    scopes, refs = [region], [ref.location for ref in fact.evidence]
                else:
                    scopes, refs = list(next_scopes), list(next_refs)
    if scopes:
        jobs.append(_job(subject, trees, tuple(scopes), _refs(trees, refs), "extraction"))
    return facts, supported, jobs


async def _hybrid(request, trees, outcomes, pending, diagnostics, errors, client, models, tokens, blocked):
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
        if code is None and len(encode_request(prompt, job.payload, schema, model, tokens)) > MAX_REQUEST_BYTES:
            code = "request_too_large"
        if code is not None:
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
            _error(errors, job.source_ids, task, result.error)
            if result.error in _TERMINAL:
                terminal = result.error
            return None
        return result.value

    for _, job, local, context in pending:
        answer = await call(job, "identity", IDENTITY_PROMPT, IdentityAnswer, IDENTITY_CALLS,
                            start + IDENTITY_SECONDS)
        if answer is None:
            continue
        diagnostics.identity["llm"] += 1
        region = job.scopes[0]
        outcome = outcomes[region.document_id]
        allowed = {ref.location for ref in job.refs}
        cited = {ref.location for ref in answer.identity_evidence}
        valid = cited <= allowed and all(check_reference(documents, ref).quote_matches
                                         for ref in answer.identity_evidence)
        outcome.status = IdentityStatus.UNCERTAIN
        if valid and answer.identity == IdentityStatus.CONFIRMED and identity.proof(
            request.subject, region, local, context, cited,
        ):
            outcome.status = IdentityStatus.CONFIRMED
            outcome.confirmed.append(region)
        elif not valid or answer.identity == IdentityStatus.CONFIRMED:
            diagnostics.omitted["unverified_identity"] += 1

    facts, supported, jobs = _extraction_jobs(
        request.subject, trees, outcomes, models["extraction"], tokens, diagnostics,
    )
    diagnostics.candidate_count += len(facts)
    diagnostics.validated_count += len(facts)
    for job in jobs:
        answer = await call(job, "extraction", EXTRACTION_PROMPT, ExtractionAnswer, EXTRACTION_CALLS,
                            start + SESSION_SECONDS)
        if answer is None:
            continue
        allowed = {ref.location for ref in job.refs}
        diagnostics.candidate_count += len(answer.exposures)
        for candidate in answer.exposures:
            verified, reason = extraction.validate_candidate(candidate, documents, allowed, supported)
            if verified is None:
                diagnostics.omitted[reason] += 1
            else:
                facts.extend(verified)
                diagnostics.validated_count += 1
    return facts


def run_profiling(request: ProfilingRequest) -> ProfilingResponse:
    request = ProfilingRequest.model_validate(request)
    trees = {doc.source_id: identity.index_document(doc) for doc in request.documents}
    if len(trees) != len(request.documents):
        raise ValueError("Duplicate profiling document source_id")
    diagnostics = Diagnostics()
    outcomes, pending = _prepare(request, trees, diagnostics)
    errors = []
    default, models = _models()
    approval = _APPROVAL.get()
    transport, runner, observer = approval or (None, None, None)
    blocked = "gateway_not_approved" if approval is None else "invalid_configuration"
    try:
        tokens = int(os.getenv("DFSA_LLM_MAX_COMPLETION_TOKENS", str(DEFAULT_TOKENS))) if approval else DEFAULT_TOKENS
        session = MindlogicSession.from_env(model=default, max_completion_tokens=tokens,
                                            transport=transport) if approval else None
    except ValueError:
        session, tokens = None, DEFAULT_TOKENS

    async def run():
        if session is None:
            return await _hybrid(request, trees, outcomes, pending, diagnostics, errors, None, models, tokens, blocked)
        async with session:
            return await _hybrid(request, trees, outcomes, pending, diagnostics, errors, session, models, tokens, blocked)

    facts = runner(run()) if runner else asyncio.run(run())
    verified = extraction.build_exposures(facts)
    if observer:
        observer(diagnostics)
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
                             status=status, errors=errors, sources=sources, exposures=verified)

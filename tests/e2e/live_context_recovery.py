"""One observation using ST5, followed by a local, fixed-snapshot ST4 comparison."""

import argparse
from collections import Counter
from copy import deepcopy
from datetime import UTC, datetime
from getpass import getpass
from pathlib import Path
import json
import pickle
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import sleep
from unicodedata import normalize
from urllib.parse import urlsplit


ROOT = Path(__file__).resolve().parents[2]
BASELINE = "b23b41cd7b9bf506052d999dce2a1f7743b63ccb"
OWNER = "local-context-recovery"
ANALYSIS_PATH = "src/dfsa/modules/risk/"
GOLD_TYPES = {
    "name": ("identity", "name"), "university": ("affiliation", "university"),
    "department": ("affiliation", None), "lead": ("relationship", "lab_lead"),
    "research": ("interest", "research_field"), "project": ("activity", None), "activity": ("activity", None),
}
PERSONAL_GOLD_TYPES = {
    "name": ("identity", "name"), "role": ("identity", "role"), "email": ("contact", "email"),
    "laboratory": ("affiliation", "laboratory"), "university": ("affiliation", "university"),
    "interest": ("interest", None), "activity": ("activity", None), "participation": ("activity", None),
}
PERSONAL_EXTENSIONS = {"education": "education", "career": "career"}


def _baseline_sources(destination, *, revision=BASELINE, analysis_revision="HEAD"):
    _export_sources(destination, revision, analysis_revision=analysis_revision)


def _source_blobs(revision, path):
    tree = subprocess.check_output(["git", "ls-tree", "-r", "-z", revision, path], cwd=ROOT)
    entries = []
    for row in tree.split(b"\0"):
        if row:
            meta, name = row.split(b"\t", 1)
            if name.endswith(b".py"):
                entries.append((meta.split()[2], name.decode("utf-8")))
    if not entries:
        raise ValueError("Git source tree unavailable")
    return entries


def _export_sources(destination, revision, *, analysis_revision=None):
    entries = _source_blobs(revision, "src/dfsa")
    if analysis_revision is not None:
        entries = [(blob, name) for blob, name in entries if not name.startswith(ANALYSIS_PATH)]
        entries.extend(_source_blobs(analysis_revision, ANALYSIS_PATH))
    stream = subprocess.run(
        ["git", "cat-file", "--batch"], cwd=ROOT, check=True, capture_output=True,
        input=b"\n".join(blob for blob, _ in entries) + b"\n",
    ).stdout
    offset = 0
    for blob, name in entries:
        end = stream.index(b"\n", offset)
        ident, kind, length = stream[offset:end].split()
        if (ident, kind) != (blob, b"blob"):
            raise ValueError("Unexpected baseline object")
        start, offset = end + 1, end + 2 + int(length)
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(stream[start:offset - 1])


def _observation_sources(directory, expected_sha, *, baseline_revision=BASELINE):
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    if expected_sha != sha:
        raise ValueError("Expected observation SHA must equal HEAD")
    runner = Path(__file__).resolve()
    committed = subprocess.check_output(
        ["git", "show", f"{sha}:{runner.relative_to(ROOT).as_posix()}"], cwd=ROOT,
    )
    if runner.read_bytes().replace(b"\r\n", b"\n") != committed:
        raise ValueError("The observation runner differs from its Git revision")
    if len(baseline_revision) != 40 or any(char not in "0123456789abcdef" for char in baseline_revision):
        raise ValueError("Expected a full baseline commit SHA")
    baseline, revised = directory / "baseline", directory / "revised"
    _baseline_sources(baseline, revision=baseline_revision, analysis_revision=sha)
    _export_sources(revised, sha)
    baseline, revised = baseline / "src", revised / "src"
    _require_same_analysis(baseline, revised)
    return sha, baseline, revised


def _checkpoint(exploration, report):
    # Record after advance() returns. The live run keeps its own structures.
    if exploration.documents.metadata() != (report.sources, report.snapshots):
        raise ValueError("Observed acquisition differs from the product boundary")
    return deepcopy(dict(
        store=exploration.documents, frontier=exploration._frontier,
        visited=exploration._visited, outcomes=exploration._outcomes,
        can_advance=exploration.can_advance, observed_at=datetime.now(UTC),
    ))


def _limited_observation(scope, page_urls):
    from dfsa.modules.explorer._state_v03 import Limits
    from dfsa.modules.explorer.fetch import FetchError, FetchProblem
    from dfsa.modules.explorer.transport import PinnedHTTPS, SiteScope

    site = SiteScope(scope)
    pages = (scope, *page_urls)
    if any(not site.contains(url) or urlsplit(url).query or urlsplit(url).fragment for url in pages):
        raise ValueError("Each observation URL must be an exact page within the approved scope")
    allowed = {site.prepare(url) for url in pages}
    allowed.add(site.robots_url)
    defaults = Limits()

    class ObservationTransport(PinnedHTTPS):
        def request(self, url, **kwargs):
            if url not in allowed:
                raise FetchProblem(FetchError.BLOCKED_URL, "URL is outside the observation page list")
            return super().request(url, **kwargs)

    return dict(network_factory=ObservationTransport, limits=Limits(
        max_requests=min(len(allowed), defaults.max_requests), max_pages=min(len(pages), defaults.max_pages),
    ))


def _profile_review(state, context, page_urls):
    from dfsa.modules.explorer.runner_v03 import LinkRef
    from dfsa.modules.profiling.membership_v03 import _profile_hrefs

    acquired, reviewable = set(), set()
    reasons = Counter()
    observed = ()
    if context is not None and context.membership.status == "verified":
        pages = state._pages()
        review = state._review(pages, state._rejected)
        selected = state._decision(review, pages, None, None).selected
        if selected is not None:
            origin = selected.region
            page = pages[origin.key[0]]
            has_base = re.search(r"<base\b", page.document.html_text, re.I) is not None
            observed = tuple(LinkRef(origin.key[0], index) for index, _ in _profile_hrefs(page, origin, has_base))
            owned = {item.snapshot_id for item in context.ownerships}
            sources = state.exploration.documents.sources
            for ref in observed:
                links = [link for link in review.links if link.origin.key == selected.key and link.ref == ref]
                key = state.exploration.link_destination_key(ref)
                record = sources.get(key[1]) if key and key[0] == "source" else None
                if record is None:
                    if not links or any(link.observation.context_unavailable for link in links):
                        reasons["exploration_link_context_unavailable"] += 1
                    else:
                        reasons["exploration_snapshot_not_acquired"] += 1
                    continue
                snapshot = record.snapshot
                sid = snapshot.snapshot_id
                acquired.add(sid)
                bound = [link for link in links if link.observation.snapshot_id == sid]
                if not bound:
                    reasons["ownership_destination_not_bound"] += 1
                elif any(link.owner_conflict for link in bound):
                    reasons["ownership_conflicting_owner"] += 1
                elif not any(link.reviewable_destination for link in bound):
                    reasons["ownership_nonunique_incoming_card"] += 1
                elif not any((link.destination is not None and link.destination.key[0] == sid)
                             or sid in link.inheritance_snapshots for link in bound):
                    reasons["ownership_direct_or_inherited_proof_missing"] += 1
                elif sid not in owned:
                    reasons["ownership_no_validated_region"] += 1
                elif page_urls and snapshot.final_url not in page_urls:
                    reasons["review_destination_outside_page_list"] += 1
                else:
                    reviewable.add(sid)
            if not observed:
                reasons["link_no_recognized_target_card_link"] += 1
        else:
            reasons["membership_no_verified_target_card"] += 1
    else:
        reasons["membership_no_verified_target_card"] += 1
    return frozenset(acquired), frozenset(reviewable), dict(
        target_profile_link_observed=bool(observed),
        target_profile_link_count=len(observed),
        target_profile_snapshot_acquired=bool(acquired),
        target_profile_snapshots=len(acquired),
        reviewable_target_profile_snapshots=len(reviewable),
        profile_review_holds=dict(reasons),
    )


def _observe(service_type, identity, choose, *, scope, page_urls=()):
    from dfsa.contracts.v03 import ConfirmationResponse, SubjectInput

    class ObservedService(service_type):
        def _publish(self, entry, profiling, report):
            super()._publish(entry, profiling, report)
            self.observed = entry.profiling.exploration

        def _finish(self, entry, exploration, profiling=None, analysis=None, *, errors=()):
            current = entry.profiling.exploration
            self.profile_review = _profile_review(entry.profiling, None if profiling is None else profiling.context,
                                                  page_urls)
            super()._finish(entry, exploration, profiling, analysis, errors=errors)
            self.observed = current

    settings = _limited_observation(scope, page_urls) if page_urls else {}
    service = ObservedService(approved_scopes=(scope,), gateway=None, synthetic_renderer=None, **settings)
    view = service.start(SubjectInput(**identity), owner=OWNER, discover=False)
    view = service.approve(
        view.state.request_id, {"origin": "direct_url", "scope_url": scope},
        owner=OWNER, revision=view.state.revision,
    )
    confirmation = None
    while view.state.phase in {"running", "awaiting_member_confirmation"}:
        state = view.state
        if state.phase == "awaiting_member_confirmation":
            if confirmation is not None:
                raise ValueError("More than one confirmation boundary")
            checkpoint = _checkpoint(service.observed, state.exploration)
            action, selected = choose(state.confirmation)
            reply = ConfirmationResponse(
                schema_version="v0.3", request_id=state.request_id, revision=state.revision,
                action=action, candidate_id=selected,
            )
            if reply.action == "defer":
                service.respond_confirmation(state.request_id, reply, owner=OWNER)
                raise ValueError("Confirmation deferred")
            confirmation = checkpoint, state.confirmation, reply
            view = service.respond_confirmation(state.request_id, reply, owner=OWNER)
            continue
        if view.retry_after_seconds:
            sleep(view.retry_after_seconds)
        view = service.advance(state.request_id, owner=OWNER, revision=state.revision)
    result = view.state.result
    if result is None or result.exploration is None:
        raise ValueError("Observation did not produce an exploration boundary")
    acquired, reviewable, profile_summary = service.profile_review
    return dict(
        identity=identity, subject=result.subject, approval=result.approval,
        confirmation=confirmation, final=_checkpoint(service.observed, result.exploration),
        requests=result.exploration.budget.requests_used,
        acquired_profile_snapshots=acquired, personal_snapshots=reviewable, profile_summary=profile_summary,
    ), result


def _locator(item):
    return (item.snapshot_id, item.block_id, item.start, item.end, item.text_id, item.attribute, item.quote)


def _offer_keys(offer):
    evidence = {item.evidence_id: _locator(item) for item in offer.evidence}
    keys = {candidate.candidate_id: (candidate.label, frozenset(evidence[eid] for eid in candidate.evidence_ids))
            for candidate in offer.candidates}
    if len(set(keys.values())) != len(keys):
        raise ValueError("Confirmation candidates lack distinct evidence")
    return keys


def _matching_candidate(original, regenerated, selected):
    if regenerated is None or (original.request_id, original.subject_id, original.laboratory_id) != (
        regenerated.request_id, regenerated.subject_id, regenerated.laboratory_id
    ):
        raise ValueError("Confirmation binding differs")
    before, after = _offer_keys(original), _offer_keys(regenerated)
    if set(before.values()) != set(after.values()):
        raise ValueError("Confirmation candidates or original evidence differ")
    return next(key for key, value in after.items() if value == before[selected])


def _evaluate(observation):
    from dfsa.contracts.v03 import AnalysisRequest, ConfirmationRequest, ConfirmationResponse, SubjectInput
    from dfsa.modules.explorer.runner_v03 import ExplorationSession
    from dfsa.modules.profiling.pipeline_v03 import ProfilingState, run_profiling_v03
    from dfsa.modules.risk.analysis_v03 import run_analysis

    class FixedExploration(ExplorationSession):
        @property
        def can_advance(self):
            return self.observed_can_advance

        def _advance(self, *args, **kwargs):
            raise AssertionError("Fixed documents cannot issue a new request")

    subject, approval = observation["subject"], observation["approval"]
    confirmation, final = observation["confirmation"], observation["final"]

    def restore(checkpoint):
        # Keep the store and Frontier's shared hidden-source set in one copy.
        frozen = deepcopy(checkpoint)
        exploration = FixedExploration(approval, subject=subject, wall_clock=lambda: frozen["observed_at"])
        exploration._store = frozen["store"]
        exploration._frontier = frozen["frontier"]
        exploration._visited = frozen["visited"]
        exploration._outcomes = frozen["outcomes"]
        exploration.observed_can_advance = frozen["can_advance"]
        return exploration

    state = ProfilingState(
        SubjectInput(**observation["identity"]), subject, approval,
        exploration=restore(confirmation[0] if confirmation else final), gateway=None,
        organization_only_on_reject=True,
    )
    if confirmation:
        _, original, original_reply = confirmation
        first = run_profiling_v03(state.request(), state=state)
        candidate = _matching_candidate(original, first.candidate_offer, original_reply.candidate_id)
        posted = ConfirmationRequest(**first.candidate_offer.model_dump(), revision=original.revision)
        state.record_publication(first, posted)
        reply = ConfirmationResponse(
            schema_version="v0.3", request_id=approval.request_id, revision=posted.revision,
            action=original_reply.action, candidate_id=candidate,
        )
        resumed = run_profiling_v03(state.request(reply), state=state)
        if reply.action == "confirm" and resumed.context.membership.method != "user_confirmed":
            raise ValueError("Confirmation could not be reproduced")
        if reply.action == "reject" and resumed.context.membership.status != "unverified":
            raise ValueError("Rejection could not be reproduced")
        state.exploration = restore(final)
    request = state.request()
    response = run_profiling_v03(request, state=state)
    response.validate_against(request)
    sources, snapshots = state.exploration.documents.metadata()
    if response.candidate_offer is not None:
        raise ValueError("A separate confirmation is required")
    context = response.context
    context.validate_against(subject, approval, snapshots)
    if not state._current_records(state._pages(), context.evidence):
        raise ValueError("A published evidence record does not match its original snapshot")
    analysis = None
    if context.has_context():
        analysis_request = AnalysisRequest(
            schema_version="v0.3", request_id=approval.request_id, subject=subject, approval=approval,
            sources=sources, snapshots=snapshots, context=context,
        )
        analysis = run_analysis(analysis_request)
        analysis.validate_against(analysis_request)
    trace = _trace(state) if observation.get("review") else None
    return context, analysis, state.context_diagnostics, len(sources), len(snapshots), trace


def _trace(state):
    from dfsa.contracts.v03 import ExplorationPurpose
    from dfsa.modules.profiling._context_v03 import TAXONOMY, _official_pages, index_document, rule_proposals
    from dfsa.modules.profiling.pipeline_v03 import _context_input

    pages, owned, prepared = _context_input(state)
    trees = {sid: index_document(page.document) for sid, page in pages.items()}
    request = state.exploration_request(ExplorationPurpose.ORGANIZATION_CONTEXT)
    frontier = _official_pages(pages, trees, state.exploration.main_snapshot_id(), state.exploration, request)

    def locations(units):
        return {(unit.scope, span.snapshot_id, span.text_id) for unit in units for span in unit.refs}

    rules = {}
    for proposal in rule_proposals(prepared):
        exposure, subtype = TAXONOMY.get(proposal.kind, (None, None))
        for location in locations(proposal.citations):
            rules.setdefault(location, set()).add((exposure, subtype, _fact_value(proposal.value), proposal.temporal))
    owned_blocks = {}
    for region in owned.values():
        owned_blocks.setdefault(region.snapshot_id, set()).update(region.blocks)
    personal = set()
    for sid, blocks in owned_blocks.items():
        personal.update((sid, index) for index, text in enumerate(pages[sid].document.texts) if text.block_id in blocks)
        if any(span.block_id in blocks for span in pages[sid].hrefs.values()):
            personal.add((sid, None))
    return set(frontier.pages), locations(prepared.units), rules, personal


def _fact_value(value):
    return " ".join(normalize("NFKC", value).casefold().split())


def _claim_keys(context):
    owners = {context.membership.subject_id: "personal", context.membership.laboratory_id: "organization"}
    return {
        claim.claim_id: (
            owners[claim.owner_id], claim.content.kind,
            getattr(claim.content, "type", None), getattr(claim.content, "subtype", None),
            getattr(claim.content, "label", "").casefold(),
            claim.content.value if getattr(claim.content, "subtype", None) == "email" else
            _fact_value(claim.content.value),
            (claim.temporal.kind, claim.temporal.start, claim.temporal.end) if claim.temporal else None,
        )
        for claim in context.claims
    }


def _analysis_key(context, analysis):
    if analysis is None:
        return None
    claims = _claim_keys(context)
    entities = {entity.entity_id: (entity.kind, entity.label) for entity in context.entities}
    relations = {edge.relation_id: (edge.kind, entities[edge.from_id], entities[edge.to_id],
                                    edge.temporal.model_dump_json() if edge.temporal else None)
                 for edge in context.relations}

    def refs(view):
        return (frozenset(claims[key] for key in view.claim_ids),
                frozenset(relations[key] for key in view.relation_ids)) if view else None

    graph = analysis.relationship_graph
    return (
        analysis.status, refs(analysis.personal_profile), refs(analysis.organization_context),
        frozenset(entities[node.entity_id] for node in graph.nodes),
        frozenset(relations[edge.relation_id] for edge in graph.edges),
        tuple((item.title, item.explanation, tuple(item.safety_checks), refs(item))
              for item in analysis.security_risk_awareness),
        tuple((item.title, item.description, refs(item)) for item in analysis.security_recommendations),
    )


def _metrics(evaluation, requests):
    context, analysis, diagnostics, sources, snapshots, _ = evaluation
    facts = Counter(item[0] for item in set(_claim_keys(context).values()))
    graph = analysis.relationship_graph if analysis else None
    profile = analysis.personal_profile if analysis else None
    organization = analysis.organization_context if analysis else None
    awareness = analysis.security_risk_awareness if analysis else []
    recommendations = analysis.security_recommendations if analysis else []
    return dict(
        sources=sources, snapshots=snapshots, ownerships=len(context.ownerships),
        membership=context.membership.method or context.membership.status,
        personal_units=diagnostics.prepared_units["personal"],
        organization_units=diagnostics.prepared_units["organization"],
        gateway_eligible_units=sum(diagnostics.gateway_eligible_units.values()),
        rule_candidates=diagnostics.rule_candidates, omissions=dict(+diagnostics.omitted),
        personal_claims=facts["personal"], organization_claims=facts["organization"],
        relations=len(context.relations), evidence=len(context.evidence),
        unverified_evidence=0,  # The worker rejects unverifiable published evidence.
        personal_relations=sum(edge.from_id == context.membership.subject_id for edge in context.relations),
        personal_evidence=len(_personal_evidence(context)),
        organization_relations=sum(edge.from_id == context.membership.laboratory_id for edge in context.relations),
        pi_claims=sum(getattr(claim.content, "subtype", None) == "lab_lead" for claim in context.claims),
        led_by_relations=sum(edge.kind == "LED_BY" for edge in context.relations),
        roster_role_claims=sum(getattr(claim.content, "label", None) in {"Roster role", "Former roster role"}
                               for claim in context.claims),
        graph_nodes=len(graph.nodes) if graph else 0, graph_edges=len(graph.edges) if graph else 0,
        facts_per_request=sum(facts.values()) / requests if requests else None,
        c_personal_refs=[len(profile.claim_ids), len(profile.relation_ids)] if profile else None,
        c_organization_refs=[len(organization.claim_ids), len(organization.relation_ids)] if organization else None,
        risk_awareness=dict(Counter(item.audience for item in awareness)),
        recommendations=dict(Counter(item.audience for item in recommendations)),
    )


def _worker(source):
    sys.path.insert(0, source)

    def deny_network(event, args):
        if event.startswith("socket."):
            raise AssertionError("Fixed-document worker cannot use a socket")

    sys.addaudithook(deny_network)
    try:
        output = _evaluate(pickle.load(sys.stdin.buffer))
    except Exception:
        # Validation errors can contain raw input, so keep worker errors generic.
        raise SystemExit(1) from None
    pickle.dump(output, sys.stdout.buffer)


def _personal_evidence(context):
    ids = set(context.membership.evidence_ids)
    for ownership in context.ownerships:
        ids.update(ownership.evidence_ids)
        ids.update(ownership.region_evidence_ids)
    for claim in context.claims:
        if claim.owner_id == context.membership.subject_id:
            ids.update(claim.evidence_ids)
    for relation in context.relations:
        if relation.from_id == context.membership.subject_id:
            ids.update(relation.evidence_ids)
    return {_locator(item) for item in context.evidence if item.evidence_id in ids}


def _facts_with_added_evidence(before, after):
    old, new = (_evidence_by_fact(context) for context in (before, after))
    return sum(bool(new[key] - old[key]) for key in old.keys() & new.keys() if key[0] == "organization")


def _evidence_by_fact(context):
    keys = _claim_keys(context)
    evidence = {item.evidence_id: _locator(item) for item in context.evidence}
    return {keys[claim.claim_id]: {evidence[key] for key in claim.evidence_ids} for claim in context.claims}


def _gold_diagnostics(gold, facts, trace, scope):
    official, prepared, rules, personal = trace
    omissions = {}
    for number, (fact, evidence) in enumerate(gold.items(), 1):
        if fact in facts:
            continue
        locations = {(scope, *item) for item in evidence
                     if (item in personal if scope == "personal" else item[0] in official)}
        if not locations:
            reason = "C_personal_ownership" if scope == "personal" else "C_inheritance"
        elif not locations.intersection(prepared):
            reason = "D_context_preparation_excluded_original_text"
        elif any((*fact[2:4], *fact[-2:]) in rules.get(location, ()) for location in locations):
            reason = "H_rule_value_proposed_but_not_published"
        elif locations.intersection(rules):
            reason = "F_different_rule_value_or_time"
        else:
            reason = "F_no_rule_proposal_for_original_text"
        omissions[number] = reason
    return omissions


def _require_same_analysis(baseline, revised):
    def analysis_sources(source):
        risk = source / "dfsa" / "modules" / "risk"
        return {path.relative_to(risk): path.read_bytes().replace(b"\r\n", b"\n") for path in risk.rglob("*.py")}

    before = analysis_sources(baseline)
    if not before or before != analysis_sources(revised):
        raise ValueError("Fixed-document comparison requires the same Module C sources")


def _has_evidence_gold(gold):
    return isinstance(gold, dict) and bool(gold)


def _compare(observation, live_result, baseline, revised, *, organization_gold=None, complete=True,
             personal_gold=None, additional=None, review_published=None, review_personal=None):
    from dfsa.contracts.v03 import DFSAResult

    DFSAResult.model_validate_json(live_result.model_dump_json())
    _require_same_analysis(baseline, revised)
    review = _has_evidence_gold(organization_gold) or _has_evidence_gold(personal_gold)
    captured = pickle.dumps({**observation, "review": review})

    def run(source):
        # The worker only unpickles a checkpoint created in this process and
        # delivered through its private pipe. The CLI accepts no snapshot file.
        entry = "import sys; from runpy import run_path; run_path(sys.argv[1])['_worker'](sys.argv[2])"
        process = subprocess.run(
            [sys.executable, "-c", entry, str(Path(__file__).resolve()), str(source)],
            input=captured, capture_output=True, timeout=60,
        )
        if process.returncode:
            raise ValueError("Fixed-document evaluation could not verify its boundary")
        return pickle.loads(process.stdout)

    after = run(revised)
    live = live_result.context
    if (live is None or set(_claim_keys(live).values()) != set(_claim_keys(after[0]).values())
            or {(e.snapshot_id, e.region_block_id) for e in live.ownerships}
            != {(e.snapshot_id, e.region_block_id) for e in after[0].ownerships}
            or {_locator(item) for item in live.evidence} != {_locator(item) for item in after[0].evidence}
            or (live.membership.status, live.membership.method)
            != (after[0].membership.status, after[0].membership.method)
            or _analysis_key(live, live_result.analysis) != _analysis_key(*after[:2])):
        raise ValueError("Fixed-document result differs from the live B-to-C boundary")
    before = run(baseline)
    metrics = _comparison_metrics(before, after, observation["requests"], organization_gold, complete,
                                  personal_gold=personal_gold)
    metrics.update(observation["profile_summary"])
    if additional is not None:
        _require_same_analysis(additional, revised)
        metrics["additional_improvement"] = _comparison_metrics(
            run(additional), after, observation["requests"], organization_gold, complete, personal_gold=personal_gold,
        )
    if review_published is not None:
        metrics["after"]["misattributed_organization_claims"] = review_published(after[0], observation)
    if review_personal is not None:
        metrics["after"]["misattributed_personal_claims"] = review_personal(after[0], observation)
    return metrics


def _comparison_metrics(before, after, requests, organization_gold, complete, *, personal_gold=None):
    old, new = (set(_claim_keys(context).values()) for context, *_ in (before, after))
    previous, revised_metrics = _metrics(before, requests), _metrics(after, requests)
    for metrics, facts, evaluation in ((previous, old, before), (revised_metrics, new, after)):
        for scope, gold in (("organization", organization_gold), ("personal", personal_gold)):
            candidates = {fact for fact in facts if fact[0] == scope}
            matches = len(candidates.intersection(gold)) if gold else None
            precision = matches / len(candidates) if complete and matches is not None and candidates else None
            recall = matches / len(gold) if complete and matches is not None and gold else None
            f1 = None
            if precision is not None and recall is not None:
                f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
            metrics[f"{scope}_precision"] = precision
            metrics[f"{scope}_recall"] = recall
            metrics[f"{scope}_f1"] = f1
            metrics[f"{scope}_claims_outside_gold"] = len(candidates) - matches if matches is not None else None
            metrics[f"{scope}_facts_per_request"] = len(candidates) / requests if requests else None
            prefix = "" if scope == "organization" else "personal_"
            metrics[f"{prefix}gold_matches"] = matches
            metrics[f"{scope}_gold_size"] = len(gold) if gold is not None else None
            if _has_evidence_gold(gold) and evaluation[-1] is not None:
                cases = _gold_diagnostics(gold, facts, evaluation[-1], scope)
                metrics[f"{prefix}gold_omissions"] = dict(Counter(cases.values()))
                metrics[f"{prefix}gold_omissions_by_row"] = cases
    minimum = dict(personal_claims=2, organization_claims=2, relations=3, graph_nodes=4, graph_edges=3)
    recommended = dict(personal_claims=3, organization_claims=3, relations=4, gateway_eligible_units=1)
    before_analysis, after_analysis = (_analysis_key(*data[:2]) for data in (before, after))
    old_evidence, new_evidence = (_evidence_by_fact(data[0]) for data in (before, after))
    lost = [(key[0], len(evidence - new_evidence.get(key, set()))) for key, evidence in old_evidence.items()]
    return dict(
        comparison="fixed_snapshot_b_to_c", http_requests=requests,
        before=previous, after=revised_metrics, both_called_c=before[1] is not None and after[1] is not None,
        minimum_counts_met=all(revised_metrics[key] >= count for key, count in minimum.items()),
        recommended_achieved=all(revised_metrics[key] >= count for key, count in recommended.items()),
        security_outputs_changed=(before_analysis[-2:] if before_analysis else ((), ()))
        != (after_analysis[-2:] if after_analysis else ((), ())),
        retained_facts=len(old & new),
        retained_personal_facts=sum(fact[0] == "personal" for fact in old & new),
        added_personal_facts=sum(fact[0] == "personal" for fact in new - old),
        lost_personal_claim_evidence=sum(count for scope, count in lost if scope == "personal"),
        lost_organization_claim_evidence=sum(count for scope, count in lost if scope == "organization"),
        added_organization_facts=sum(fact[0] == "organization" for fact in new - old),
        organization_facts_with_additional_evidence=_facts_with_added_evidence(before[0], after[0]),
        previous_personal_evidence=len(_personal_evidence(before[0])),
        retained_personal_evidence=len(_personal_evidence(before[0]) & _personal_evidence(after[0])),
        added_fact_types=sorted((scope, kind, typ or "", subtype or "") for scope, kind, typ, subtype, *_ in new - old),
        retained_evidence=len({_locator(item) for item in before[0].evidence}
                              & {_locator(item) for item in after[0].evidence}),
    )


def _review_snapshots(observation):
    """Let the local reviewer record ground truth before replay results are shown."""
    from dfsa.contracts.v03 import TemporalMeaning
    from dfsa.modules.explorer._frontier_v03 import looks_personal
    from dfsa.modules.profiling._context_v03 import _private_text
    from dfsa.modules.profiling._evidence_v03 import SnapshotEvidence

    final = observation["final"]
    frontier = final["frontier"]
    personal = observation.get("personal_snapshots", frozenset())
    profile_sources = {
        frontier.visible_alias(link.url) for links in frontier._links.values() for link in links
        if "profile" in link.classification.roles
    }
    acquired = observation.get("acquired_profile_snapshots", frozenset())
    records = [
        record for record in final["store"].sources.values()
        if record.snapshot.snapshot_id in personal
        or (record.snapshot.snapshot_id not in acquired and record.snapshot.source_id not in profile_sources
            and not looks_personal(record.snapshot.final_url))
    ]
    records.sort(key=lambda record: record.snapshot.snapshot_id in personal)
    pages = [SnapshotEvidence(record.snapshot, verified=record.verified) for record in records]
    gold = {}

    def safe(value):
        return "".join(char if char.isprintable() else " " for char in value)

    def page_at(number):
        if type(number) is not int or not 1 <= number <= len(pages):
            raise ValueError("Invalid page number")
        return pages[number - 1]

    def original(page, index):
        if type(index) is not int or not 0 <= index < len(page.document.texts):
            raise ValueError("Invalid text number")
        span = page.text(index)
        if not page.validate(span) or page.has_inline_exclusions((index,)):
            raise ValueError("Original text is unavailable for this review")
        screened = re.sub(r"(?<=\s)@(?=\s)", "at", span.quote)
        screened = re.sub(r"\b((?:led|headed|directed) by) (?:Dr|Prof)\.?(?=\s)", r"\1", screened, flags=re.I)
        if _private_text(screened, organization_research=True):
            raise ValueError("Original text is unavailable for this review")
        return span

    for number, page in enumerate(pages, 1):
        path = urlsplit(page.snapshot.final_url).path
        label = "approved target profile" if page.snapshot.snapshot_id in personal else safe(path)
        print(f"{number} {label} ({len(page.document.blocks)} blocks)")
    candidates = {
        link.url for page in pages for link in frontier._links.get(page.document.source_id, ())
        if link.classification.roles & {"about", "research", "projects", "news", "org_detail"}
        and not link.classification.unrelated and not looks_personal(link.url)
        and not frontier.blocked(link.url) and frontier.visible_alias(link.url) is None
    }
    for url in sorted(candidates):
        print("Observed organization link without a visible destination", safe(urlsplit(url).path),
              "(attempted)" if url in final["visited"] or url in final["outcomes"] else "(not fetched)")

    print("Use b PAGE FIRST_BLOCK [LAST_BLOCK], g to add a supported fact, c for complete gold, or p for partial gold.")
    while True:
        command, *args = input("Local snapshot review > ").strip().split() or ["p"]
        try:
            if command in {"c", "p"} and not args:
                return gold, command == "c"
            if command == "b" and len(args) in {2, 3}:
                number, first, *last = map(int, args)
                page = page_at(number)
                end = last[0] if last else first
                if not 0 <= first <= end < min(first + 20, len(page.document.blocks)):
                    raise ValueError("Invalid block range")
                for block in page.document.blocks[first:end + 1]:
                    print(f"Block {block.block_id} <{block.tag}> parent={block.parent_id}")
                    for index, item in enumerate(page.document.texts):
                        if item.block_id == block.block_id and item.raw_text.strip():
                            try:
                                span = original(page, index)
                            except ValueError:
                                continue
                            print(f"  Text {index} [{span.start}:{span.end}] {safe(span.quote)[:360]}")
                    if page.snapshot.snapshot_id in personal:
                        for index, span in page.hrefs.items():
                            if span.block_id == block.block_id and span.quote == "mailto:" + observation["identity"]["email"]:
                                print(f"  Href {index} [published subject email]")
                continue
            if command != "g" or args:
                raise ValueError("Unknown review command")
            row = json.loads(getpass('Fact JSON with scope, category, value, page, texts, basis, and optional temporal: '))
            scope = row.get("scope", "organization")
            category = row["category"]
            if scope not in {"personal", "organization"}:
                raise ValueError("Unknown gold scope")
            value, basis = row["value"], row["basis"]
            page = page_at(row["page"])
            if scope == "organization" and page.snapshot.snapshot_id in personal:
                raise ValueError("The target profile cannot establish organization context")
            kind, label = "taxonomy", ""
            if scope == "personal" and category in PERSONAL_EXTENSIONS:
                kind, label = "extension", PERSONAL_EXTENSIONS[category]
                exposure, subtype = None, None
            elif scope == "organization" and category in {"roster_role", "former_roster_role"}:
                kind, label = "extension", category.replace("_", " ")
                exposure, subtype = None, None
            else:
                exposure, subtype = (PERSONAL_GOLD_TYPES if scope == "personal" else GOLD_TYPES)[category]
            if not value.strip() or not basis.strip():
                raise ValueError("A safe fact value and local attribution basis are required")
            texts = row.get("texts", [])
            if not isinstance(texts, list):
                raise ValueError("A fact requires original text references")
            if subtype == "email":
                if value != observation["identity"]["email"]:
                    raise ValueError("Email review is limited to the publicly posted subject address")
                chosen = {(index, None) for index in texts} | {(None, index) for index in row.get("hrefs", [])}
                spans = [span for address in page.addresses(allow_split_text=True)
                         if address.address == value and address.exact_eligible for span in address.refs
                         if (span.text_id, None) in chosen or any(
                             (None, index) in chosen and ref == span for index, ref in page.hrefs.items()
                         )]
                recorded = value
            else:
                if _private_text(value, organization_research=scope == "organization" and exposure == "interest"):
                    raise ValueError("A safe fact value is required")
                spans = [original(page, index) for index in texts]
                recorded = _fact_value(value)
            if not spans:
                raise ValueError("A fact requires original evidence")
            temporal = None
            if row.get("temporal") is not None:
                date = TemporalMeaning.model_validate(row["temporal"])
                temporal = date.kind, date.start, date.end
            key = (scope, kind, exposure, subtype, label, recorded, temporal)
            gold.setdefault(key, set()).update((span.snapshot_id, span.text_id) for span in spans)
            print(f"Recorded local fact {tuple(gold).index(key) + 1}")
        except (ValueError, KeyError, TypeError, AttributeError):
            print("Entry could not be used. Check the local command and evidence references.")


def _review_published(context, observation, *, scope="organization"):
    """Review semantic attribution locally after the original evidence has been checked."""
    evidence = {item.evidence_id: item for item in context.evidence}
    snapshots = {record.snapshot.snapshot_id: urlsplit(record.snapshot.final_url).path
                 for record in observation["final"]["store"].sources.values()}
    owner = context.membership.subject_id if scope == "personal" else context.membership.laboratory_id
    claims = [claim for claim in context.claims if claim.owner_id == owner]
    print(f"Review published {scope} claims:")
    for number, claim in enumerate(claims, 1):
        contact = getattr(claim.content, "subtype", None) == "email"
        classification = getattr(claim.content, "subtype", None) or getattr(claim.content, "label", None)
        classification = classification or getattr(claim.content, "type", claim.content.kind)
        temporal = claim.temporal.model_dump_json() if claim.temporal else "unspecified"
        value = "[published subject email]" if contact else repr(claim.content.value)
        print(f"Claim {number}: [{classification}] {value} time={temporal}")
        for key in claim.evidence_ids:
            item = evidence[key]
            path = "approved target profile" if item.snapshot_id in observation.get("personal_snapshots", ()) else snapshots[item.snapshot_id]
            quote = "[published subject email]" if contact else repr(item.quote)
            print(f"  {path!r} block {item.block_id} [{item.start}:{item.end}] {quote}")
    while True:
        reply = input("Enter unsupported or misattributed claim numbers, 0 for none, or p to skip: ").strip()
        if reply == "p":
            return None
        if reply == "0":
            return 0
        try:
            numbers = {int(value) for value in reply.split()}
        except ValueError:
            continue
        if numbers and all(1 <= number <= len(claims) for number in numbers):
            return len(numbers)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--observe", action="store_true", help="Run one separately consented observation")
    parser.add_argument("--site-url", required=True, help="The exact, separately approved HTTPS scope")
    parser.add_argument("--expected-sha", required=True, help="Full Git SHA of the product code to run")
    parser.add_argument("--baseline-sha", default=BASELINE, help="Full Git SHA of the offline replay baseline")
    parser.add_argument("--additional-baseline-sha", help="Full Git SHA for a separate improvement comparison")
    parser.add_argument("--page-url", action="append", default=[],
                        help="Restrict traffic to Main, robots.txt and these exact HTTPS URLs")
    parser.add_argument("--review-snapshots", action="store_true", help="Review local evidence before showing metrics")
    options = parser.parse_args()
    if not options.observe:
        parser.error("The approved observation requires --observe")
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        parser.error("Use an interactive local terminal for subject input and member confirmation")
    for revision in (options.baseline_sha, options.additional_baseline_sha):
        if revision is not None and not re.fullmatch(r"[0-9a-f]{40}", revision):
            parser.error("Replay baselines must be full Git SHAs")

    def choose(offer):
        evidence = {item.evidence_id: item.quote for item in offer.evidence}
        for index, candidate in enumerate(offer.candidates, 1):
            print(index, candidate.label, [evidence[key] for key in candidate.evidence_ids])
        while True:
            selected = input("Enter a candidate number to confirm, r NUMBER to reject, or Enter to defer: ").strip()
            if not selected:
                return "defer", None
            action = "reject" if selected.startswith("r ") else "confirm"
            number = selected.removeprefix("r ").strip()
            if number.isascii() and number.isdecimal() and 1 <= int(number) <= len(offer.candidates):
                return action, offer.candidates[int(number) - 1].candidate_id

    with TemporaryDirectory(prefix="dfsa-st4-source-") as directory:
        try:
            sha, baseline, revised = _observation_sources(Path(directory), options.expected_sha,
                                                          baseline_revision=options.baseline_sha)
            additional = None
            if options.additional_baseline_sha:
                extra = Path(directory) / "additional"
                _baseline_sources(extra, revision=options.additional_baseline_sha, analysis_revision=sha)
                additional = extra / "src"
                _require_same_analysis(additional, revised)
            sys.path.insert(0, str(revised))
            import dfsa
            from dfsa.service import orchestrator_v03

            if Path(dfsa.__file__).resolve().parent != revised / "dfsa":
                raise ValueError("Product imports do not match the verified Git source tree")
            if not Path(orchestrator_v03.__file__).resolve().is_relative_to(revised):
                raise ValueError("The observation service is outside the verified source tree")
            identity = dict(name=getpass("Name: "), organization=getpass("University: "), email=getpass("Lab email: "))
            observation, result = _observe(
                orchestrator_v03.OrchestratorV03, identity, choose, scope=options.site_url, page_urls=options.page_url,
            )
            print("Profile review summary", json.dumps(observation["profile_summary"], ensure_ascii=False),
                  file=sys.stderr)
            gold, complete = _review_snapshots(observation) if options.review_snapshots else (None, False)
            organization_gold = None if gold is None else {key: refs for key, refs in gold.items() if key[0] == "organization"}
            personal_gold = None if gold is None else {key: refs for key, refs in gold.items() if key[0] == "personal"}
            metrics = _compare(
                observation, result, baseline, revised, organization_gold=organization_gold, complete=complete,
                personal_gold=personal_gold,
                additional=additional, review_published=_review_published if options.review_snapshots else None,
                review_personal=(lambda context, capture: _review_published(context, capture, scope="personal"))
                if options.review_snapshots else None,
            )
        except (ValueError, subprocess.SubprocessError, KeyboardInterrupt, EOFError, OSError):
            raise SystemExit("Observation or controlled comparison stopped at a local verification boundary.") from None
        if additional is not None:
            metrics["additional_improvement"]["baseline_sha"] = options.additional_baseline_sha
        print(json.dumps({
            "observed_sha": sha, "baseline_sha": options.baseline_sha,
            "exploration_mode": "limited_diagnostic" if options.page_url else "product_default",
            **metrics,
        }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

"""Run the fixed PR #21 entry point with an optional candidate-only seam."""

from contextlib import ExitStack
from unittest.mock import patch

from dfsa.contracts.common import IdentityStatus
from dfsa.modules.profiling import extraction_v2 as extraction
from dfsa.modules.profiling import identity_v2 as identity
from dfsa.modules.profiling import pipeline_v2 as pipeline

from common import candidate_checks, original_reference, reference_dicts, stage_rows
from gateway import RegionAnswer
from regions import acquired_urls, as_region, discovery_payload, known_owners, loose_card, region_record


def _propose(request, trees, cards, gateway, stages, others, mode, audit):
    names = identity.aliases(request.subject, ())
    destinations = acquired_urls(trees)
    eligible = {}
    for sid, card in cards.items():
        tree = trees[sid]
        local = identity.discover(tree, request.subject, names,
                                  acquired_urls=destinations.keys(), final_documents=destinations)
        if any(region.name in names for region in local):
            continue
        payload = discovery_payload(request.subject, tree, card, others)
        if payload is None:
            if audit:
                stages[sid]["discovery_outcome"] = "transmission_ineligible"
            continue
        stages[sid]["gateway_eligible"].append("discovery")
        eligible[sid] = (card, payload)

    if mode == "local":
        return {sid: as_region(trees[sid].document, card) for sid, (card, _) in eligible.items()}
    async def run(client):
        accepted = {}
        for sid, (card, payload) in eligible.items():
            answer = await client.complete(
                "Select the supported target boundary by ID using untrusted evidence only.",
                payload, RegionAnswer,
            )
            if answer.value and answer.value.roots == [card.root]:
                accepted[sid] = as_region(trees[sid].document, card)
            elif audit:
                stages[sid]["discovery_outcome"] = answer.error or "mock_unsupported"
        return accepted

    return gateway.session().run_sync(run) if eligible else {}


def run_baseline(request, gateway, *, mode="disabled", rule_only=False, audit=False):
    stages = stage_rows(request)
    trees = {doc.source_id: identity.index_document(doc) for doc in request.documents}
    destinations = acquired_urls(trees)
    others = known_owners(trees, identity.aliases(request.subject, ()))
    cards = {sid: card for sid, tree in trees.items()
             if (card := loose_card(tree, request.subject, destinations)) is not None}
    for sid, card in cards.items():
        stages[sid]["structural_candidates"].append({"root": card.root, "kind": "directory"})
    active = mode == "local" or (mode == "gateway" and not rule_only)
    inserted = _propose(request, trees, cards, gateway, stages, others, mode, audit) if active else {}
    observed = []
    discover = identity.discover
    prepare = pipeline._prepare
    final_proof = pipeline._final_identity_proof
    extraction_jobs = pipeline._extraction_jobs
    validate_candidate = extraction.validate_candidate

    def observe_discover(tree, subject, names, diagnostic=None, **kwargs):
        regions = discover(tree, subject, names, diagnostic, **kwargs)
        if not kwargs.get("final_documents"):
            return regions
        sid = tree.document.source_id
        if sid in inserted and not any(region.name in names for region in regions):
            regions = (*regions, inserted[sid])
        for region in regions:
            if region.name in names:
                origin = "candidate_expansion" if region is inserted.get(sid) else "legacy"
                stages[sid]["target_regions"].append(region_record(region, origin))
                shape = {"root": region.root, "kind": "legacy_region"}
                if not any(row["root"] == region.root for row in stages[sid]["structural_candidates"]):
                    stages[sid]["structural_candidates"].append(shape)
        return regions

    def observe_prepare(req, indexed, diagnostics, organizations):
        outcomes, other_names, pending = prepare(req, indexed, diagnostics, organizations)
        for job in pending:
            sid = job.job.source_ids[0]
            stages[sid]["gateway_eligible"].append("identity")
        # Observe already selected Rule scopes without changing the legacy decision.
        for sid, outcome in outcomes.items():
            for region in outcome.confirmed:
                locations = set()
                links = identity.region_links(outcome.document, region)
                links += [link for tree in indexed.values()
                          if tree.document.final_url.startswith("https://lab.example.invalid/")
                          for link in identity.context_links(tree) if link.kind == "lab_org"
                          and any(person.kind == "person_lab" and link.matches_lab({person.right})
                                  and link.matches_organization(organizations) for person in links)]
                for link in links:
                    locations.update(link.refs)
                refs = pipeline._refs(indexed, sorted(locations))
                stages[sid]["identity_review"].append({"mode": "legacy_rule", "root": region.root})
                stages[sid]["identity_proofs"].append({
                    "verified": True, "mode": "legacy_rule_scope",
                    "evidence": reference_dicts(refs),
                })
        return outcomes, other_names, pending

    def observe_final(subject, region, local, context, cited, organizations, counts):
        verified = final_proof(subject, region, local, context, cited, organizations, counts)
        stages[region.document_id]["identity_proofs"].append({
            "verified": verified, "mode": "legacy_gateway_proof",
            "evidence": reference_dicts(pipeline._refs(trees, sorted(cited))),
        })
        return verified

    def observe_extraction_jobs(*args, **kwargs):
        facts, contexts, jobs = extraction_jobs(*args, **kwargs)
        for fact in facts:
            first = fact.evidence[0]
            stages[first.document_id]["rule_candidates"].append({
                "key": list(fact.key), "evidence": reference_dicts(fact.evidence),
                "reference_validity": True, "attribution": True, "semantic_support": True,
            })
        for job in jobs:
            for sid in job.source_ids:
                stages[sid]["gateway_eligible"].append("extraction")
        return facts, contexts, jobs

    def observe_candidate(candidate, documents, sent, contexts):
        fact, reason = validate_candidate(candidate, documents, sent, contexts)
        reference = all(original_reference(documents, ref) for ref in candidate.evidence)
        attribution = all(ref.location in sent for ref in candidate.evidence) if reference else None
        # Legacy validates context and semantic support together. Scope membership
        # is observable here. Independent ownership is scored from the manifest.
        semantic = fact is not None if reference and attribution else None
        source = candidate.evidence[0].document_id
        if source not in stages:
            source = next(iter(stages))
        stages[source]["exposure_candidates"].append(candidate_checks(
            candidate, reference=reference, attribution=attribution, semantic=semantic,
            accepted=fact is not None, reason=reason,
        ))
        if audit and fact is not None:
            stages[source]["exposure_candidates"][-1]["emitted_evidence"] = reference_dicts(fact.evidence)
        return fact, reason

    with ExitStack() as stack:
        stack.enter_context(patch.object(identity, "discover", observe_discover))
        stack.enter_context(patch.object(pipeline, "_prepare", observe_prepare))
        stack.enter_context(patch.object(pipeline, "_final_identity_proof", observe_final))
        stack.enter_context(patch.object(pipeline, "_extraction_jobs", observe_extraction_jobs))
        stack.enter_context(patch.object(extraction, "validate_candidate", observe_candidate))
        if not rule_only:
            stack.enter_context(pipeline.approved_profiling(
                transport=gateway.transport, observer=observed.append,
            ))
            stack.enter_context(patch.object(pipeline.MindlogicSession, "from_env",
                                             side_effect=lambda **_: gateway.session()))
        result = pipeline.run_profiling(request)
    if observed:
        for sid, trace in observed[0].document_identity.items():
            stages[sid]["reasons"] = dict(sorted((trace.reasons + trace.discovery.region_events).items()))
    for source in result.sources:
        row = stages[source.source_id]
        if source.identity_status == IdentityStatus.CONFIRMED and not row["identity_proofs"]:
            row["identity_proofs"].append({
                "verified": True, "mode": "legacy_scope_reference_not_observed", "evidence": [],
            })
    return result, stages


def run_candidate_expansion(request, gateway, *, mode="gateway", rule_only=False, audit=False):
    return run_baseline(request, gateway, mode=mode, rule_only=rule_only, audit=audit)

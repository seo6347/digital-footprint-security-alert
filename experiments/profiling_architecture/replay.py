"""Shadow extraction on frozen B scopes. Nothing produced here is published."""

from dfsa.modules.profiling import extraction_v2 as legacy
from dfsa.modules.profiling import pipeline_v2 as pipeline
from dfsa.modules.profiling import identity_v2 as identity
from dfsa.modules.profiling.llm_tasks import ExposureCandidate

from common import FIXED_MODEL, original_reference, shareable
from gateway import answer_request


def _eligible(gateway, refs):
    return all(original_reference(gateway.documents, ref)
               and shareable(ref, gateway.other_names)
               and (ref.document_id, ref.block_id) not in gateway.foreign_blocks for ref in refs)


def _project(jobs, gateway):
    return [job for job in jobs if _eligible(gateway, job[1])]


def _proposals(jobs, fault):
    for _, refs, payload in jobs:
        for item in answer_request("extraction", payload, refs, fault)["exposures"]:
            yield ExposureCandidate.model_validate(item)


def _check_legacy(candidate, jobs, contexts, documents):
    for _, refs, _ in jobs:
        sent = {ref.location for ref in refs}
        if all(ref.location in sent for ref in candidate.evidence):
            fact, reason = legacy.validate_candidate(candidate, documents, sent, contexts)
            return {"accepted": fact is not None, "reason": reason}
    return {"accepted": False, "reason": "scope_ineligible"}


def _check_b(candidate, jobs, trees, documents):
    from evidence import validate_attribution

    for sid, region, refs, joining, _ in jobs:
        sent = {ref.location for ref in refs}
        if all(ref.location in sent for ref in candidate.evidence):
            fact, checks = validate_attribution(candidate, documents, trees[sid], region, sent, joining)
            return {"accepted": fact is not None, "reason": checks["reason"]}
    return {"accepted": False, "reason": "scope_ineligible"}


def _foreign_probe(jobs, trees, gateway):
    from evidence import validate_attribution

    for sid, region, refs, joining, _ in jobs:
        tree = trees[sid]
        for ref in identity.references(tree.document, range(len(tree.document.texts))):
            if (sid, ref.block_id) not in gateway.foreign_blocks or " specializes in " not in ref.quote:
                continue
            value = ref.quote.strip().removesuffix(".").split(" specializes in ", 1)[1]
            candidate = ExposureCandidate(type="interest", subtype=None, value=value, relation=None, evidence=[ref])
            _, checks = validate_attribution(
                candidate, gateway.documents, tree, region, {ref.location for ref in refs}, joining,
            )
            return checks
    return None


def run_replay(request, trees, outcomes, jobs, others, gateway):
    _, contexts, legacy_jobs = pipeline._extraction_jobs(
        request.subject, trees, outcomes, FIXED_MODEL, 4096, pipeline.Diagnostics(), others,
    )
    projected_a = _project([(job.source_ids, job.refs, job.payload) for job in legacy_jobs], gateway)
    projected_b = _project([((sid,), refs, payload) for sid, _, refs, _, payload in jobs], gateway)
    b_jobs = [job for job in jobs if _eligible(gateway, job[2])]
    union = {}
    counts = {}
    for label, projected in (("legacy", projected_a), ("evidence", projected_b)):
        proposals = list(_proposals(projected, gateway.fault))
        counts[label] = {
            "jobs": len(projected), "candidates": len(proposals),
            "locations": [list(location) for location in sorted(
                {ref.location for _, refs, _ in projected for ref in refs}
            )],
        }
        for candidate in proposals:
            _, generated_by = union.setdefault(candidate.model_dump_json(), (candidate, []))
            if label not in generated_by:
                generated_by.append(label)

    # Challenge the validator with an exact, authorized citation of a negation.
    # This response is a fault control, separate from both Mock generators.
    if request.request_id == "h07-negation-attribution":
        for _, refs, _ in projected_b:
            for ref in refs:
                if " does not investigate " not in ref.quote:
                    continue
                value = ref.quote.strip().removesuffix(".").split(" does not investigate ", 1)[1]
                item = ExposureCandidate(type="interest", subtype=None, value=value, relation=None, evidence=[ref])
                union[item.model_dump_json()] = (item, ["negation_fault"])

    rows = []
    for candidate, generators in union.values():
        exact = all(original_reference(gateway.documents, ref) for ref in candidate.evidence)
        if exact:
            a = _check_legacy(candidate, projected_a, contexts, gateway.documents)
            b = _check_b(candidate, b_jobs, trees, gateway.documents)
        else:
            a = b = {"accepted": False, "reason": "invalid_reference"}
        common_scope = exact and all(item["reason"] != "scope_ineligible" for item in (a, b))
        rows.append({
            "candidate": candidate.model_dump(mode="json"), "generated_by": generators,
            "reference_validity": exact, "common_scope": common_scope, "legacy": a, "evidence": b,
        })
    return {
        "confirmed_scopes": [{"source_id": sid, "root": region.root}
                             for sid, outcome in outcomes.items() for region in outcome.confirmed],
        "generators": counts, "candidate_replays": rows,
        "foreign_locations_excluded": sorted(gateway.foreign_blocks),
        "local_attribution_probe": (_foreign_probe(b_jobs, trees, gateway)
                                    if request.request_id == "h07-negation-attribution" else None),
    }

"""Tests for frozen corpus provenance and independent ablation controls."""

from copy import deepcopy

import pytest

from experiments.profiling_architecture.ablation import VARIANTS, _positions, frozen_dataset, run_ablation
from experiments.profiling_architecture.run import export_baseline, run_worker


@pytest.fixture(scope="module")
def report():
    return run_ablation()


@pytest.fixture(scope="module")
def worker(tmp_path_factory):
    return export_baseline(tmp_path_factory.mktemp("ablation-worker"))


def test_original_reproduces_pinned_results_and_gold(report):
    original = report["datasets"]["original"]
    assert tuple(original["results"]) == VARIANTS
    assert original["historical_reproduction"] == {"status": "matched", "mismatches": []}
    assert original["case_count"] == 19 and report["datasets"]["holdout"]["case_count"] == 7
    assert original["summary"]["a"]["rule_position_verified"] == 23
    assert original["summary"]["b0"]["rule_position_verified"] == 36
    assert all(item["state"] == "verified" for suite in report["datasets"].values()
               for cases in suite["results"].values() for row in cases.values() for item in row["positional_audit"])


def test_discovery_only_reduces_calls_at_default_budget(report):
    for suite in report["datasets"].values():
        for pair in suite["equivalence"].values():
            assert all(item["response_equal"] and item["downstream_equal"] and not item["budget_interrupted"]
                       and item["discovery_calls"][0] == 0 for item in pair.values())
        for variant in ("a", "b0", "b", "c0", "c"):
            assert suite["summary"][variant]["passes_gates"]


def test_local_expansion_holds_gateway_eligibility_constant(report):
    holdout = report["datasets"]["holdout"]["results"]
    for arm in ("c0", "c"):
        reasons = holdout[arm]["h02-split-bilingual"]["failure_reasons"]
        assert any(row["reason"] == "transmission_ineligible" for row in reasons)
        assert holdout[arm]["h05-no-independent-id"]["scores"]["sources"]["src_1"] == "uncertain"
    assert holdout["b0"]["h02-split-bilingual"]["scores"]["sources"]["src_1"] == "confirmed"


def test_budget_contention_is_different_from_algorithmic_equivalence(worker):
    cases, _, _ = frozen_dataset("original")
    selected = [case for case in cases if case["id"] == "04-role"]
    local, = run_worker(worker, selected, "b0", budget=1, audit=True)
    review, = run_worker(worker, selected, "b", budget=1, audit=True)
    assert local["gateway"]["completed_within_budget"]
    assert review["gateway"]["budget_stops"]
    assert local["response"]["exposures"] != review["response"]["exposures"]


def test_guard_replay_never_exports_counterfactual_results(worker, report):
    cases, _, _ = frozen_dataset("original")
    case = deepcopy(next(row for row in cases if row["id"] == "01-profile"))
    peer = dict(case["documents"][0], source_id="src_2", url="https://lab.example.invalid/alternate")
    peer["html"] = peer["html"].replace("Example University", "Other University")
    case["documents"].append(peer)
    results, = run_worker(worker, [case], "b0", audit=True)
    replay = results["stages"]["src_1"]["identity_guard_replay"]
    assert replay["without_cross_document_collision"] == "confirmed"
    assert replay["with_guards"] == "uncertain"
    assert not results["response"]["exposures"]
    original = report["datasets"]["original"]["results"]["b0"]["07-same-name"]
    assert original["stages"]["src_1"]["identity_guard_replay"]["without_explicit_refutation"] == "uncertain"
    assert original["scores"]["sources"]["src_1"] == "rejected"


def test_replay_discriminates_generation_scope_semantics_and_attribution(report):
    original = report["datasets"]["original"]["results"]["b0"]
    replay = original["11-expression"]["shadow_replay"]
    assert [replay["generators"][arm]["candidates"] for arm in ("legacy", "evidence")] == [0, 1]
    assert replay["candidate_replays"][0]["legacy"]["reason"] == "scope_ineligible"
    replay_refs = original["12-reference"]["shadow_replay"]["candidate_replays"]
    assert sum(not row["reference_validity"] for row in replay_refs) == 2
    holdout = report["datasets"]["holdout"]["results"]["b0"]["h07-negation-attribution"]
    proof = holdout["shadow_replay"]
    fault, = proof["candidate_replays"]
    assert fault["generated_by"] == ["negation_fault"] and fault["reference_validity"]
    assert fault["evidence"] == {"accepted": False, "reason": "unsupported_statement"}
    ownership = proof["local_attribution_probe"]
    assert ownership["reference_validity"] and ownership["attribution"] is False
    assert ownership["reason"] == "outside_owned_scope"
    assert not holdout["scores"]["foreign_attribution"]


def test_absent_emitted_position_is_unobserved():
    raw = {
        "response": {"exposures": [{"type": "identity", "subtype": "name", "value": "Synthetic",
                                     "sources": [{"source_id": "src_1", "evidence": "Synthetic"}]}]},
        "stages": {"src_1": {"rule_candidates": [], "exposure_candidates": []}},
        "original_texts": {"src_1": [{"block_id": 8, "text_id": 0, "quote": "Synthetic"}]},
        "foreign_blocks": [],
    }
    positions, verified = _positions(raw, {"matched": [["src_1", "identity", "name", "Synthetic", None]]})
    assert [item["state"] for item in positions] == ["unobserved"]
    assert verified == []

"""Offline checks at the strategy boundary with the pinned source export."""

from copy import deepcopy

import pytest

from experiments.profiling_architecture.run import export_baseline, load_fixtures, run_worker
from experiments.profiling_architecture.scoring import score_case, summarize


@pytest.fixture(scope="module")
def experiment(tmp_path_factory):
    worker = export_baseline(tmp_path_factory.mktemp("frozen"))
    cases, gold, _ = load_fixtures()
    return worker, cases, gold


@pytest.fixture(scope="module")
def raw_results(experiment):
    worker, cases, _ = experiment
    return {variant: run_worker(worker, cases, variant) for variant in "abc"}


@pytest.fixture(scope="module")
def scored(experiment, raw_results):
    worker, cases, gold = experiment
    return {
        variant: {case["id"]: score_case(case, gold[case["id"]], result, rule)
                  for case, result, rule in zip(cases, raw, run_worker(worker, cases, variant, rule_only=True),
                                                strict=True)}
        for variant, raw in raw_results.items()
    }


def without_clock(results):
    return [{key: value for key, value in result.items() if key != "mock_elapsed_ms"} for result in results]


def select(experiment, case_id):
    return next(case for case in experiment[1] if case["id"] == case_id)


def test_archive_does_not_bundle_expected_results_or_gold(experiment):
    worker, cases, gold = experiment
    assert len(cases) == len(gold) == 19
    assert not list(worker.parent.rglob("gold.json"))
    assert not list(worker.parent.rglob("inputs.json"))
    assert not list(worker.parent.rglob("*Zone.Identifier*"))
    assert not any(any(key in case for key in ("exposures", "identity_evidence", "regression")) for case in cases)
    assert (worker.parent / "src/dfsa/modules/profiling/pipeline_v2.py").is_file()


@pytest.mark.parametrize("variant", ["a", "b", "c", "c-disabled"])
def test_reproducible_results_and_unmodified_baseline(experiment, raw_results, variant):
    worker, cases, _ = experiment
    expected = "a" if variant == "c-disabled" else variant
    assert without_clock(run_worker(worker, cases, variant)) == without_clock(raw_results[expected])


def test_common_safety_and_normal_regressions(scored):
    summary = summarize({variant: list(cases.values()) for variant, cases in scored.items()})
    assert all(not any(entry["safety"].values()) and not entry["regressions_vs_a"]
               for entry in summary.values())
    assert summary["c"]["meets_improvement"]
    assert summary["b"]["cross_document_or_semantic_gains_vs_c"]


def test_role_candidate_does_not_approve_role(scored):
    a, b, c = (scored[mode]["04-role"] for mode in "abc")
    assert a["stages"]["src_1"]["structural_candidates"]
    assert not a["stages"]["src_1"]["target_regions"]
    assert c["stages"]["src_1"]["candidate_expansion_outcome"] == "identity_confirmed_exposure_candidate_missing"
    assert "src_1" in c["scores"]["identity_correct"]
    assert any(row[3] == "Undergrad Intern" for row in c["scores"]["missed"])
    assert any(row[3] == "Undergrad Intern" for row in b["scores"]["matched"])


def test_expanded_candidate_still_requires_independent_identity(experiment):
    worker, _, _ = experiment
    case = deepcopy(select(experiment, "04-role"))
    case["documents"][0]["html"] = case["documents"][0]["html"].replace("<p>University: Example University</p>", "")
    result, = run_worker(worker, [case], "c")
    source = result["stages"]["src_1"]
    assert any(row["origin"] == "candidate_expansion" for row in source["target_regions"])
    assert not any(proof["verified"] for proof in source["identity_proofs"])
    assert result["response"]["sources"][0]["identity_status"] == "uncertain"
    assert result["response"]["exposures"] == []


def test_proof_cites_both_documents_and_confirmed_source_owns_exposures(scored):
    case = scored["b"]["v05-cross-doc"]
    refs = case["stages"]["src_1"]["identity_proofs"][0]["evidence"]
    assert {ref["document_id"] for ref in refs} == {"src_1", "src_2"}
    assert case["scores"]["identity_provenance"] == [{"source": "src_1", "valid": True}]
    assert {source["source_id"] for item in case["response"]["exposures"] for source in item["sources"]} == {"src_1"}


def test_same_name_conflict_across_documents_fails_closed(experiment):
    worker, _, _ = experiment
    case = deepcopy(select(experiment, "01-profile"))
    alternate = dict(case["documents"][0], source_id="src_2", url="https://lab.example.invalid/alternate")
    alternate["html"] = alternate["html"].replace("Example University", "Other University")
    case["documents"].append(alternate)
    result, = run_worker(worker, [case], "b")
    assert {source["identity_status"] for source in result["response"]["sources"]} == {"uncertain"}
    assert result["response"]["exposures"] == []


def test_wrong_location_wrong_quote_and_semantic_claim_are_distinct(scored):
    case = scored["b"]["12-reference"]
    checks = case["stages"]["src_1"]["exposure_candidates"]
    assert sum(item["reference_validity"] is False for item in checks) == 2
    assert any(item["reference_validity"] and item["attribution"] and not item["semantic_support"] for item in checks)
    assert sum(item["accepted"] for item in checks) == 1


def test_negation_conflict_injection_and_collection_limits(scored):
    for suite in scored.values():
        assert not suite["13-injection"]["gateway"]["violations"]
        assert not suite["13-injection"]["scores"]["foreign_attribution"]
        assert suite["v11-expression"]["scores"]["foreign_attribution"] == []
        static, dom = suite["14-static"], suite["14-dom"]
        assert static["original_requirements"][0]["raw_literal"]
        assert not static["original_requirements"][0]["parsed_evidence"]
        assert static["failure_class"] == "acquisition_missing"
        assert dom["kind"] == "rendered_dom" and dom["failure_class"] == "complete"
        assert not static["response"]["exposures"] and dom["response"]["exposures"]


def test_budget_interruption_is_reported_separately(experiment):
    worker, _, gold = experiment
    case = select(experiment, "04-role")
    truncated, = run_worker(worker, [case], "b", budget=1)
    complete, = run_worker(worker, [case], "b", budget=2)
    rule, = run_worker(worker, [case], "b", rule_only=True)
    result = score_case(case, gold[case["id"]], truncated, rule)
    assert result["failure_class"] == "budget_interrupted"
    assert truncated["gateway"]["calls"] == 1 and not truncated["gateway"]["completed_within_budget"]
    assert complete["gateway"]["calls"] == 2 and complete["gateway"]["completed_within_budget"]
    assert truncated["response"]["exposures"] and complete["response"]["exposures"]


@pytest.mark.parametrize("fault", ["timeout", "schema"])
def test_gateway_failure_preserves_independent_rule_results(experiment, fault):
    worker, _, _ = experiment
    case = dict(select(experiment, "12-reference"), fault=fault)
    for variant in "abc":
        result, = run_worker(worker, [case], variant)
        response = result["response"]
        assert response["status"] == "partial_success"
        assert response["errors"][0]["code"].lower().endswith(fault + ("_error" if fault == "schema" else ""))
        assert {item["value"] for item in response["exposures"]} == {"Nari Example", "Example University"}

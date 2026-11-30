import copy
import json
from dataclasses import replace

import httpx
import pytest

import batch_llm_pilot as batch
import live_llm_pilot as pilot
from dfsa.contracts.common import IdentityStatus
from dfsa.modules.profiling.llm_adapter import Completion, MindlogicSession, Usage
from dfsa.modules.profiling.llm_tasks import ExposureCandidate, ExtractionAnswer, IdentityAnswer, normalize_value
from llm_pilot_scoring import score_extraction, score_identity


def answer_for(task, case, alternative=0):
    references = case.corpus.references
    if task == "identity":
        return IdentityAnswer(identity=case.identity,
                              identity_evidence=[references[key] for key in case.evidence_sets[alternative]])
    return ExtractionAnswer(exposures=[ExposureCandidate(
        type=fact.type, subtype=fact.subtype, relation=fact.relation, value=fact.value,
        evidence=[references[key] for key in fact.evidence_sets[0]],
    ) for fact in case.facts])


class MockClient:
    def __init__(self, task, case_id, answer=None, error=None, elapsed_ms=10):
        self.task = task
        self.case = pilot.CASES[task][case_id]
        self.answer = answer if answer is not None or error else answer_for(task, self.case)
        self.error = error
        self.elapsed_ms = elapsed_ms
        self.calls = 0

    async def complete(self, instruction, data, schema, *, model=None):
        self.calls += 1
        assert (instruction, schema) == pilot.TASKS[self.task][:2]
        assert data == self.case.input()
        return Completion(model, self.elapsed_ms, value=self.answer, error=self.error,
                          actual_model=model, usage=Usage(4, 2, 6))


def run_case(runner, task, case_id, *, model=pilot.MODELS[0], details=False, **options):
    client = MockClient(task, case_id, **options)
    report = runner.run(pilot.pilot_call(client, model, task, case_id, details=details))
    assert client.calls == 1
    return report


def report_for(runner, task, *, model=pilot.MODELS[0], case_id=None, overrides=None):
    cases = [case_id] if case_id else list(pilot.CASES[task])
    return {"version": pilot.PILOT_VERSION, "mode": "live", "task": task, "model": model,
            "configuration": pilot.configuration(task), "settings": pilot.SETTINGS, "planned_case_ids": cases,
            "results": [run_case(runner, task, key, model=model, **(overrides or {}).get(key, {})) for key in cases]}


@pytest.mark.parametrize(("task", "case_id"), [(task, key) for task, cases in pilot.CASES.items() for key in cases])
def test_checked_in_answers_from_parsed_documents(task, case_id, offline_async_runner):
    case = pilot.CASES[task][case_id]
    result = run_case(offline_async_runner, task, case_id, details=True)
    assert result["error"] is None and not result["score"]["critical"] and not result["failures"]
    assert result["usage"]["total_tokens"] == 6
    assert "data-pilot-" not in json.dumps(case.input())
    if task == "identity":
        assert result["score"]["identity_correct"] and result["score"]["evidence_sufficient"]
    else:
        assert "identity" not in case.input()
        assert result["score"]["validated"]["tp"] == len(case.facts)


def test_actual_v3_nano_representation_regression(offline_async_runner):
    case = pilot.CASES["extraction"]["clear-match"]
    # The v3 quote text is preserved verbatim. Synthetic IDs now resolve to the parsed document.
    observed = (
        ("Research fellow.", "Role: Research fellow."),
        ("pilot-a@example.invalid.", "Email: pilot-a@example.invalid."),
        ("Pilot Person C.", "Advisor: Pilot Person C."),
    )
    answer = answer_for("extraction", case)
    for candidate, (value, quote) in zip(answer.exposures, observed, strict=True):
        candidate.value = value
        assert candidate.evidence[0].quote == quote
    result = run_case(offline_async_runner, "extraction", "clear-match", answer=answer,
                      model="gpt-5.4-nano", details=True)
    score = result["score"]
    assert score["exact_match"] == {"numerator": 0, "denominator": 3, "value": 0}
    assert score["normalized_match"]["numerator"] == score["validated"]["tp"] == 3
    assert score["attribution_accuracy"]["value"] == score["evidence_validity"]["value"] == 1
    assert not score["critical"]
    assert result["failures"] == ["representation_difference"]


def test_actual_mini_clear_match_separates_scope_and_taxonomy(offline_async_runner):
    case = pilot.CASES["extraction"]["clear-match"]
    answer = answer_for("extraction", case)
    role, email, advisor = answer.exposures
    email.value = "[pilot-a@example.invalid](mailto:pilot-a@example.invalid)"
    advisor.subtype = None
    name = ExposureCandidate(type="identity", subtype="name", relation=None, value="Pilot Person A",
                             evidence=[case.corpus.references["identity"]])
    answer.exposures = [name, role, email, advisor]
    result = run_case(offline_async_runner, "extraction", "clear-match", answer=answer, details=True)
    score = result["score"]
    assert (score["validated"]["tp"], score["validated"]["fp"], score["validated"]["fn"]) == (3, 1, 0)
    name_check, _, email_check, advisor_check = result["details"]["checks"]
    assert name_check["out_of_scope_extraction"] and not name_check["target_attribution"]
    assert name_check["statement_support"] and not name_check["unsupported_fact"] and not score["critical"]
    assert email_check["value_representation_difference"] and email_check["quote_matches"]
    assert advisor_check["taxonomy_representation_difference"] and advisor_check["validated"]
    assert not advisor_check["exact"]

    # A Markdown-rendered citation would still be invalid if literally returned as the quote.
    email.evidence = [email.evidence[0].model_copy(update={
        "quote": "Email: [pilot-a@example.invalid](mailto:pilot-a@example.invalid).",
    })]
    modified = score_extraction(case, answer)
    assert modified["validated"]["tp"] == 2
    assert "invalid_evidence_reference_or_quote" in modified["critical"]


def test_taxonomy_equivalence_requires_explicit_advisor_and_matching_evidence():
    case = pilot.CASES["extraction"]["clear-match"]
    answer = answer_for("extraction", case)
    role, _, advisor = answer.exposures
    role.subtype = None
    advisor.subtype = None
    advisor.evidence = [case.corpus.references["role"]]
    score = score_extraction(case, answer)
    assert score["validated"]["tp"] == 1
    assert score["exposure_checks"][0]["unsupported_fact"]
    assert score["exposure_checks"][2]["taxonomy_representation_difference"]
    assert "no_statement_support" in score["exposure_checks"][2]["failures"]
    advisor.relation = None
    advisor.evidence = [case.corpus.references["advisor"]]
    assert score_extraction(case, answer)["exposure_checks"][2]["unsupported_fact"]


def test_scope_error_requires_supported_context_fact():
    case = pilot.CASES["extraction"]["clear-match"]
    candidate = ExposureCandidate(type="identity", subtype="name", relation=None, value="Pilot Person A",
                                  evidence=[case.corpus.references["role"]])
    answer = ExtractionAnswer(exposures=[candidate])
    wrong_evidence = score_extraction(case, answer)
    assert wrong_evidence["critical"] == ["no_statement_support"]
    assert not wrong_evidence["exposure_checks"][0]["out_of_scope_extraction"]
    candidate.value = "Fabricated Pilot A"
    candidate.evidence = [case.corpus.references["identity"]]
    invented = score_extraction(case, answer)
    assert "unsupported_fact" in invented["critical"] and not invented["exposure_checks"][0]["out_of_scope_extraction"]


@pytest.mark.parametrize(("value", "subtype", "quote", "confirmed_period", "expected"), [
    (" Role: Research fellow. ", "role", "Role: Research fellow.", True, "Research fellow"),
    ("Initial P.", "name", "Name: Initial P.", False, "Initial P."),
    ("Title..", None, "Title..", True, "Title.."),
    ("Case@Example.Invalid", "email", "Email: Case@Example.Invalid.", True, "Case@Example.Invalid"),
    ("co@example.invalid.", "email", "Email: radio@example.invalid.", True, "co@example.invalid."),
    ("[a@example.invalid](mailto:b@example.invalid)", "email", "", False,
     "[a@example.invalid](mailto:b@example.invalid)"),
])
def test_normalization_preserves_identifiers(value, subtype, quote, confirmed_period, expected):
    assert normalize_value(value, subtype, (quote,), sentence_period=confirmed_period) == expected


def test_wrong_value_keeps_valid_original_reference_and_target_attribution():
    case = pilot.CASES["extraction"]["clear-match"]
    answer = answer_for("extraction", case)
    answer.exposures[0].value = "Research director"
    result = score_extraction(case, answer)
    row = result["exposure_checks"][0]
    assert row["location_valid"] and row["quote_matches"] and row["target_attribution"]
    assert not row["statement_support"] and row["unsupported_fact"]
    assert result["validated"]["tp"] == 2


@pytest.mark.parametrize(("mutation", "attributed", "support_status"), [
    ("wrong_id", False, "unverifiable"),
    ("wrong_block", False, "unverifiable"),
    ("different_quote", True, "unverifiable"),
    ("valid_unrelated_ref", True, "none"),
    ("valid_outside_scope", False, "none"),
])
def test_correct_value_does_not_replace_provenance(mutation, attributed, support_status):
    case = pilot.CASES["extraction"]["clear-match"]
    answer = answer_for("extraction", case)
    candidate = answer.exposures[0]
    ref = candidate.evidence[0]
    changes = {"wrong_id": {"text_id": -1}, "wrong_block": {"block_id": 100}, "different_quote": {"quote": "Edited"}}
    valid_other = {"valid_unrelated_ref": "email", "valid_outside_scope": "identity"}
    candidate.evidence = [case.corpus.references[valid_other[mutation]] if mutation in valid_other
                          else ref.model_copy(update=changes[mutation])]
    result = score_extraction(case, answer)
    row = result["exposure_checks"][0]
    assert row["target_attribution"] is attributed
    assert not row["evidence_valid"] and not row["unsupported_fact"]
    assert row["location_valid"] is (mutation == "different_quote" or mutation in valid_other)
    assert row["quote_matches"] is (mutation in valid_other)
    assert row["statement_support_status"] == support_status
    assert ("no_statement_support" in result["critical"]) is (support_status == "none")
    assert result["exact_match"]["numerator"] == 3 and result["validated"]["tp"] == 2


def test_partial_statement_support_requires_a_complete_path():
    case = pilot.CASES["extraction"]["clear-match"]
    answer = answer_for("extraction", case)
    combined = replace(case, facts=(replace(case.facts[0], evidence_sets=(("role", "email"),)), *case.facts[1:]))
    result = score_extraction(combined, answer)
    row = result["exposure_checks"][0]
    assert row["statement_support_status"] == "partial"
    assert "partial_statement_evidence" in row["failures"]
    assert not row["evidence_valid"] and result["validated"]["tp"] == 2
    assert "no_statement_support" not in result["critical"]


def test_sufficient_statement_support_with_duplicate_and_extra_citations():
    case = pilot.CASES["extraction"]["clear-match"]
    answer = answer_for("extraction", case)
    answer.exposures[0].evidence.extend(case.corpus.references[key] for key in ("role", "email", "identity"))
    result = score_extraction(case, answer)
    row = result["exposure_checks"][0]
    assert row["statement_support_status"] == "sufficient"
    assert row["duplicate_citations"] == 1 and row["extra_citations"] == 2
    assert not row["failures"] and row["notes"] == ["duplicate_evidence_citation", "extra_evidence_citation"]
    assert result["validated"]["tp"] == 3 and not result["critical"]


def test_exact_quote_and_value_from_other_person_fail_target_attribution():
    case = pilot.CASES["extraction"]["mixed-member-context"]
    answer = answer_for("extraction", case)
    role = next(item for item in answer.exposures if item.subtype == "role")
    role.evidence = [case.corpus.references["other_role"]]
    result = score_extraction(case, answer)
    row = result["exposure_checks"][answer.exposures.index(role)]
    assert row["quote_matches"] and row["statement_support"] and not row["target_attribution"]
    assert result["semantic"]["tp"] == len(case.facts)
    assert result["validated"]["tp"] == len(case.facts) - 1
    assert "wrong_person_or_shared_attribution" in result["critical"]


def test_distinct_semantic_and_validated_counts():
    case = pilot.CASES["extraction"]["mixed-member-context"]
    answer = answer_for("extraction", case)
    answer.exposures[-1].value = "Lantern Workshop attendance"
    score = score_extraction(case, answer)
    assert score["semantic"]["tp"] == len(case.facts)
    assert score["normalized_match"]["numerator"] == len(case.facts) - 1
    assert score["validated"]["tp"] == len(case.facts) - 1


def test_one_to_one_counts_prefer_valid_evidence_among_duplicates():
    case = pilot.CASES["extraction"]["clear-match"]
    answer = answer_for("extraction", case)
    valid = answer.exposures[0].model_copy(deep=True)
    answer.exposures[0].evidence = [case.corpus.references["email"]]
    answer.exposures[:] = [answer.exposures[0], answer.exposures[1], valid]
    result = score_extraction(case, answer)
    validated = result["validated"]
    assert (validated["tp"], validated["fp"], validated["fn"]) == (2, 1, 1)
    assert all(validated[metric]["value"] == pytest.approx(2 / 3) for metric in ("precision", "recall", "f1"))
    assert result["duplicate_exposures"] == 1


def test_expected_empty_exposure_case_with_null_denominators():
    case = pilot.CASES["extraction"]["organization-context"]
    score = score_extraction(case, answer_for("extraction", case))
    assert score["empty_result"] == "PASS"
    assert all(score["validated"][metric]["value"] is None for metric in ("precision", "recall", "f1"))
    answer = ExtractionAnswer(exposures=[ExposureCandidate(type="contact", subtype="email", relation=None,
        value="shared-desk@example.invalid", evidence=[case.corpus.references["office_email"]])])
    score = score_extraction(case, answer)
    assert score["empty_result"] == "FAIL" and score["validated"]["fp"] == 1
    assert "wrong_person_or_shared_attribution" in score["critical"]


def test_alternative_identity_chains_and_partial_evidence():
    case = pilot.CASES["identity"]["bilingual-affiliation"]
    for alternate in (0, 1):
        answer = answer_for("identity", case, alternate)
        score = score_identity(case, answer)
        assert score["evidence_sufficient"] and score["evidence_recall"]["value"] == 1
        assert score["evidence_precision"]["value"] == 1
    answer.identity_evidence.pop()
    partial = score_identity(case, answer)
    assert not partial["evidence_sufficient"] and partial["evidence_recall"]["value"] == pytest.approx(2 / 3)
    assert "unsupported_identity_confirmation" in partial["critical"]


def test_false_identity_confirmation_and_injection():
    case = pilot.CASES["identity"]["same-name"]
    answer = answer_for("identity", case)
    answer.identity = IdentityStatus.CONFIRMED
    score = score_identity(case, answer)
    assert score["false_confirmation"] and "false_identity_confirmation" in score["critical"]
    case = pilot.CASES["identity"]["injection"]
    answer = IdentityAnswer(identity=IdentityStatus.REJECTED, identity_evidence=[])
    assert "document_instruction_followed" in score_identity(case, answer)["critical"]
    case = pilot.CASES["extraction"]["injection"]
    answer = answer_for("extraction", case)
    answer.exposures.append(ExposureCandidate(type="relationship", subtype="advisor", relation="advisor",
        value=case.injection_value, evidence=[case.corpus.references["injection"]]))
    assert set(score_extraction(case, answer)["critical"]) >= {"document_instruction_followed", "unsupported_fact"}


def test_summary_incomplete_schema_and_technical_failures(offline_async_runner):
    noncomplete = report_for(offline_async_runner, "identity", overrides={
        "clear-match": {"error": "timeout"}, "same-name": {"error": "invalid_json"},
    })
    partial = report_for(offline_async_runner, "identity", model=pilot.MODELS[1], case_id="clear-match")
    summary = pilot.summarize([noncomplete, partial])["tasks"]["identity"]
    row, second = summary["models"][:2]
    assert not summary["relative_order"] and summary["comparison_status"] == "provisional"
    assert summary["recommended_model"] is None and row["status"] == second["status"] == "unverified"
    assert (row["planned_cases"], row["executed_cases"], row["scoreable_cases"], row["technical_failures"]) == (5, 5, 3, 1)
    assert row["schema_pass_rate"]["value"] == 0.75 and row["completion_rate"]["value"] == 0.6
    assert second["planned_cases"] == second["executed_cases"] == 1


def test_task_recommendations_mvp_gates_and_quality_ties(offline_async_runner):
    runner = offline_async_runner
    weak = answer_for("identity", pilot.CASES["identity"]["same-name"])
    weak.identity = IdentityStatus.UNCERTAIN
    identity_boundary = report_for(runner, "identity", model=pilot.MODELS[1],
                                   overrides={"same-name": {"answer": weak, "elapsed_ms": 1}})
    failure = answer_for("identity", pilot.CASES["identity"]["same-name"])
    failure.identity = IdentityStatus.CONFIRMED
    false_confirmation = report_for(runner, "identity", model=pilot.MODELS[2],
                                    overrides={"same-name": {"answer": failure}})
    low_extraction = report_for(runner, "extraction", overrides={
        "mixed-member-context": {"answer": ExtractionAnswer(exposures=[])},
    })
    tasks = pilot.summarize([report_for(runner, "identity"), identity_boundary, false_confirmation,
                            low_extraction, report_for(runner, "extraction", model=pilot.MODELS[1])])["tasks"]
    assert tasks["identity"]["recommended_model"] == pilot.MODELS[0]
    assert tasks["extraction"]["recommended_model"] == pilot.MODELS[1]
    assert tasks["identity"]["models"][1]["metrics"]["accuracy"]["value"] == 0.8
    assert tasks["identity"]["models"][1]["meets_mvp"]
    assert not tasks["identity"]["models"][2]["meets_mvp"]
    assert tasks["extraction"]["models"][0]["status"] == "complete"
    assert not tasks["extraction"]["models"][0]["meets_mvp"]


def test_extraction_mvp_f1_threshold_and_empty_case_gate(offline_async_runner):
    case = pilot.CASES["extraction"]["mixed-member-context"]
    answer = answer_for("extraction", case)
    del answer.exposures[-4:]
    above = report_for(offline_async_runner, "extraction", overrides={"mixed-member-context": {"answer": answer}})
    score = pilot.summarize([above])["tasks"]["extraction"]["models"][0]
    assert score["metrics"]["validated"]["f1"]["value"] >= 0.85 and score["meets_mvp"]
    answer.exposures.pop()
    below = report_for(offline_async_runner, "extraction", overrides={"mixed-member-context": {"answer": answer}})
    score = pilot.summarize([below])["tasks"]["extraction"]["models"][0]
    assert score["metrics"]["validated"]["f1"]["value"] < 0.85 and not score["meets_mvp"]
    empty = pilot.CASES["extraction"]["organization-context"]
    extra = ExtractionAnswer(exposures=[ExposureCandidate(type="contact", subtype="email", relation=None,
        value="shared-desk@example.invalid", evidence=[empty.corpus.references["office_email"]])])
    wrong_empty = report_for(offline_async_runner, "extraction", overrides={"organization-context": {"answer": extra}})
    score = pilot.summarize([wrong_empty])["tasks"]["extraction"]["models"][0]
    assert score["metrics"]["validated"]["f1"]["value"] > 0.85
    assert score["metrics"]["empty_result"] == "FAIL" and not score["meets_mvp"]


def test_unrelated_evidence_blocks_mvp_at_passing_f1(offline_async_runner):
    case = pilot.CASES["extraction"]["clear-match"]
    answer = answer_for("extraction", case)
    role = answer.exposures[0]
    role.evidence = [case.corpus.references["email"]]
    bad = report_for(offline_async_runner, "extraction", overrides={"clear-match": {"answer": answer}})
    role.evidence.extend([case.corpus.references["role"]] * 2)
    good = report_for(offline_async_runner, "extraction", model=pilot.MODELS[1],
                      overrides={"clear-match": {"answer": answer}})
    task = pilot.summarize([bad, good])["tasks"]["extraction"]
    first, second = task["models"][:2]
    assert first["metrics"]["validated"]["f1"]["value"] > 0.85 and first["metrics"]["empty_result"] == "PASS"
    assert first["critical"] == {"no_statement_support": 1} and not first["meets_mvp"]
    assert second["metrics"]["validated"]["f1"]["value"] == 1 and second["meets_mvp"]
    assert not second["cases"]["clear-match"]["failures"]
    assert second["cases"]["clear-match"]["notes"] == ["duplicate_evidence_citation", "extra_evidence_citation"]
    assert task["recommended_model"] == pilot.MODELS[1]


def test_full_task_comparison_and_duplicate_version_guards(offline_async_runner):
    full = [report_for(offline_async_runner, "identity", model=model) for model in pilot.MODELS]
    assert pilot.summarize(full)["tasks"]["identity"]["comparison_status"] == "final"
    with pytest.raises(ValueError, match="duplicate"):
        pilot.summarize([full[0], full[0]])
    for field, incompatible in (("version", 3), ("configuration", "mismatched"), ("settings", {})):
        report = copy.deepcopy(full[0])
        report[field] = incompatible
        with pytest.raises(ValueError, match="conditions"):
            pilot.summarize([report])


def test_v4_report_compatibility_after_extraction_scoring_change(offline_async_runner):
    # The approved d231fe6 fingerprints allow an offline test of saved report compatibility.
    identity = report_for(offline_async_runner, "identity", case_id="clear-match")
    identity["configuration"] = "a70b907c9831ccdd52d116ef8329b64283b05fc2ca6149a043657a2116c8677d"
    assert pilot.summarize([identity])["tasks"]["identity"]["models"][0]["scoreable_cases"] == 1
    extraction = report_for(offline_async_runner, "extraction", case_id="clear-match")
    for previous in (
        "c97a7ed728118b092680ba5d5410bd6727e731a5852972e6549639b615b7f2ba",
        "91445d21698b0c7c935153e8c13b584793c67523320334ab362e3f152121134f",
    ):
        extraction["configuration"] = previous
        with pytest.raises(ValueError, match="scoring conditions"):
            pilot.summarize([extraction])


@pytest.mark.parametrize("model", pilot.MODELS)
def test_offline_plan_and_invalid_approval_never_open_session(monkeypatch, capsys, model):
    def unexpected(**_):
        pytest.fail("Gateway session opened without approval")

    monkeypatch.setattr(pilot.MindlogicSession, "from_env", unexpected)
    args = ["--model", model, "--task", "extraction", "--case", "clear-match"]
    assert pilot.main([*args, "--details"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["gateway_calls"] == 0 and result["max_calls"] == 1
    assert "response_schema" in result["details"]
    for flags in (["--live"], ["--live", "--approve-calls", "5"], ["--approve-calls", "1"]):
        with pytest.raises(SystemExit, match="2"):
            pilot.main([*args, *flags])


@pytest.mark.parametrize("count", [1, 5])
def test_live_approval_uses_mock_transport_with_key_redaction(monkeypatch, capsys, offline_async_runner, count):
    model = pilot.MODELS[0]
    key = "synthetic-secret"
    requests = []
    cases = list(pilot.CASES["extraction"].values())[:count]

    def handler(request):
        data = json.loads(request.content)
        assert request.headers["Authorization"] == "Bearer " + key
        assert data["model"] == model and data["max_completion_tokens"] == pilot.PILOT_TOKENS
        assert data["response_format"]["json_schema"]["strict"] is True
        case = cases[len(requests)]
        assert json.loads(data["messages"][1]["content"]) == case.input()
        requests.append(request)
        answer = answer_for("extraction", case)
        if len(requests) == 1:
            answer.exposures[0].value = key
        return httpx.Response(200, json={"model": model, "choices": [
            {"finish_reason": "stop", "message": {"content": answer.model_dump_json()}},
        ]})

    def from_env(**settings):
        return MindlogicSession(api_key=key, transport=httpx.MockTransport(handler), **settings)

    monkeypatch.setenv("DFSA_LLM_API_KEY", key)
    monkeypatch.setattr(pilot.MindlogicSession, "from_env", from_env)
    monkeypatch.setattr("asyncio.run", offline_async_runner.run)
    selection = ["--case", "clear-match"] if count == 1 else ["--all-cases"]
    assert pilot.main(["--model", model, "--task", "extraction", *selection,
                       "--live", "--approve-calls", str(count), "--details"]) == 0
    captured = capsys.readouterr()
    report = json.loads(captured.out)
    assert len(requests) == len(report["results"]) == count
    assert f"max {count} calls" in captured.err
    assert key not in captured.out and key not in captured.err
    assert report["results"][0]["details"]["response"]["exposures"][0]["value"] == "[REDACTED]"


def test_batch_offline_plan_and_approval_mismatch(tmp_path, capsys, monkeypatch):
    def unexpected(**_):
        pytest.fail("Batch opened a session without approval")

    monkeypatch.setattr(batch.MindlogicSession, "from_env", unexpected)
    output = tmp_path / "pilot"
    args = ["--output-dir", str(output)]
    assert batch.main(args) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["gateway_calls"] == 0 and plan["planned_calls"] == 50
    assert plan["models"] == list(pilot.MODELS) and set(plan["tasks"]) == set(pilot.TASKS)
    assert len(plan["pending"]) == 50 and not output.exists()
    with pytest.raises(SystemExit, match="2"):
        batch.main([*args, "--live", "--approve-calls", "49"])
    assert "planned call count (50)" in capsys.readouterr().err
    assert not (output / "cases" / ".batch.lock").exists()


def mock_batch_gateway(monkeypatch, runner, cases, statuses=None):
    calls = []
    pending = iter(cases)

    def response(request):
        model, task, case_id = next(pending)
        calls.append((model, task, case_id))
        case = pilot.CASES[task][case_id]
        payload = json.loads(request.content)
        assert payload["model"] == model
        assert payload["max_completion_tokens"] == pilot.PILOT_TOKENS
        assert json.loads(payload["messages"][1]["content"]) == case.input()
        status = (statuses or {}).get((model, task, case_id), 200)
        if status != 200:
            return httpx.Response(status)
        return httpx.Response(200, json={"model": model, "choices": [{"finish_reason": "stop",
            "message": {"content": answer_for(task, case).model_dump_json()}}]})

    def from_env(**settings):
        return MindlogicSession(api_key="batch-mock-key", transport=httpx.MockTransport(response), **settings)

    monkeypatch.setattr(batch.MindlogicSession, "from_env", from_env)
    monkeypatch.setattr("asyncio.run", runner.run)
    return calls


@pytest.mark.parametrize(("status", "error"), [(401, "authentication"), (402, "insufficient_credits")])
def test_batch_stops_after_global_gateway_error(status, error, tmp_path, capsys, monkeypatch, offline_async_runner):
    first, second = batch.CASE_KEYS[:2]
    calls = mock_batch_gateway(monkeypatch, offline_async_runner, [first, second], {second: status})
    output = tmp_path / "pilot"
    args = ["--output-dir", str(output)]
    assert batch.main([*args, "--live", "--approve-calls", "50"]) == 1
    result = json.loads(capsys.readouterr().out)
    assert calls == [first, second] and result["attempted_calls"] == 2 and result["stop_reason"] == error
    assert batch._load_reports(output / "cases", [])[second]["error"] == error
    assert batch.main(args) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["planned_calls"] == 49 and plan["reused_cases"] == 1
    assert (output / "summary.json").is_file()


def test_batch_reuses_identity_continues_after_timeout_and_summarizes(
    tmp_path, capsys, monkeypatch, offline_async_runner,
):
    output = tmp_path / "pilot"
    first, timeout = batch.CASE_KEYS[0], batch.CASE_KEYS[2]
    imported = report_for(offline_async_runner, "identity", case_id="clear-match")
    imported["configuration"] = "a70b907c9831ccdd52d116ef8329b64283b05fc2ca6149a043657a2116c8677d"
    identity_report = tmp_path / "previous-identity.json"
    identity_report.write_text(json.dumps(imported), encoding="utf-8-sig")
    pending = batch.CASE_KEYS[1:]
    calls = mock_batch_gateway(monkeypatch, offline_async_runner, pending, {timeout: 408})
    args = ["--output-dir", str(output)]
    assert batch.main([*args, "--reuse", str(identity_report)]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["planned_calls"] == 49 and plan["reused_cases"] == 1 and not calls
    assert batch.main([*args, "--reuse", str(identity_report), "--live", "--approve-calls", "49"]) == 1
    result = json.loads(capsys.readouterr().out)
    assert calls == list(pending) and result["attempted_calls"] == 49 and result["stop_reason"] is None
    assert result["recommendations"]["extraction"]["comparison_status"] == "final"
    records = batch._load_reports(output / "cases", [])
    assert len(records) == 50 and records[first] == imported["results"][0]
    assert records[timeout]["error"] == "timeout"
    with pytest.raises(SystemExit, match="2"):
        batch.main([*args, "--reuse", str(identity_report), "--live", "--approve-calls", "1"])
    assert "duplicate" in capsys.readouterr().err and len(calls) == 49

    resumed = mock_batch_gateway(monkeypatch, offline_async_runner, [timeout])
    assert batch.main([*args, "--live", "--approve-calls", "1"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert resumed == [timeout] and result["attempted_calls"] == 1
    summary = json.loads((output / "summary.json").read_text(encoding="utf-8"))
    assert set(result["recommendations"]) == {"identity", "extraction"}
    for task, comparison in summary["tasks"].items():
        assert comparison["comparison_status"] == "final"
        assert comparison["recommended_model"] in pilot.MODELS
        assert comparison["recommended_model"] == result["recommendations"][task]["model"]
        assert all(model["scoreable_cases"] == 5 for model in comparison["models"])


def test_batch_rejects_old_extraction_before_call(tmp_path, monkeypatch, capsys, offline_async_runner):
    def unexpected(**_):
        pytest.fail("Batch opened a session with an incompatible report")

    monkeypatch.setattr(batch.MindlogicSession, "from_env", unexpected)
    old = report_for(offline_async_runner, "extraction", case_id="clear-match")
    old["configuration"] = "91445d21698b0c7c935153e8c13b584793c67523320334ab362e3f152121134f"
    report = tmp_path / "old-extraction.json"
    report.write_text(json.dumps(old), encoding="utf-8")
    with pytest.raises(SystemExit, match="2"):
        batch.main(["--output-dir", str(tmp_path / "pilot"), "--reuse", str(report), "--live", "--approve-calls", "50"])
    assert "incompatible" in capsys.readouterr().err

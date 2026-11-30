"""Run or summarize the opt-in ST3 synthetic model comparison."""

import argparse
import hashlib
import json
import os
import sys
from dataclasses import asdict
from itertools import groupby
from pathlib import Path
from statistics import median

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from dfsa.contracts.common import IdentityStatus
from dfsa.modules.profiling.llm_adapter import (
    CALL_SECONDS, MAX_REQUEST_BYTES, MAX_RESPONSE_BYTES, LLMClient, MindlogicSession,
)
from dfsa.modules.profiling.llm_tasks import EXTRACTION_PROMPT, IDENTITY_PROMPT, ExtractionAnswer, IdentityAnswer
from llm_pilot_cases import CASES
from llm_pilot_scoring import EXPOSURE_RATE_FIELDS, extraction_metrics, ratio, score_extraction, score_identity

MODELS = ("gpt-5.4-mini", "claude-haiku-5-5", "gemini-3.8-flash", "claude-sonnet-5-5", "gpt-6.2-sol")
PILOT_VERSION = 4
EXTRACTION_SCORING_REVISION = 3
PILOT_TOKENS = 4096
MAX_CALLS = 5
SCHEMA_ERRORS = {"invalid_json", "schema_error"}
SETTINGS = {"max_completion_tokens": PILOT_TOKENS, "timeout_seconds": CALL_SECONDS,
            "max_request_bytes": MAX_REQUEST_BYTES, "max_response_bytes": MAX_RESPONSE_BYTES, "retries": 0}
TASKS = {
    "identity": (IDENTITY_PROMPT, IdentityAnswer, score_identity),
    "extraction": (EXTRACTION_PROMPT, ExtractionAnswer, score_extraction),
}


def configuration(task):
    instruction, schema, _ = TASKS[task]
    settings = {"version": PILOT_VERSION, "task": task, "settings": SETTINGS, "prompt": instruction,
                "schema": schema.model_json_schema(),
                "inputs": {key: case.input() for key, case in CASES[task].items()}}
    if task == "extraction":
        settings["scoring_revision"] = EXTRACTION_SCORING_REVISION
    serialized = json.dumps(settings, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(serialized).hexdigest()


def _expected(task, case):
    def evidence(paths):
        return [[case.corpus.references[key].model_dump(mode="json") for key in path] for path in paths]

    if task == "identity":
        return {"identity": case.identity.value, "evidence_sets": evidence(case.evidence_sets)}
    return {"exposures": [{"type": fact.type.value, "subtype": fact.subtype, "relation": fact.relation,
                           "value": fact.value, "evidence_sets": evidence(fact.evidence_sets)} for fact in case.facts]}


async def pilot_call(client: LLMClient, model: str, task: str, case_id: str, *, details=False):
    instruction, schema, score_answer = TASKS[task]
    case = CASES[task][case_id]
    response = await client.complete(instruction, case.input(), schema, model=model)
    answer = response.value
    error = response.error or ("missing_answer" if answer is None else None)
    score = score_answer(case, answer) if error is None else None
    failures = list(score["failures"]) if score is not None else [error]
    report = {"case": case_id, "difficulty": case.difficulty, "actual_model": response.actual_model,
              "elapsed_ms": response.elapsed_ms, "error": error, "usage": asdict(response.usage),
              "score": score, "failures": failures}
    if score is not None:
        checks = score.pop("exposure_checks" if task == "extraction" else "reference_checks")
        if task == "extraction":
            failures.extend(sorted({flag for row in checks for flag in row["failures"]}))
            report["notes"] = sorted({note for row in checks for note in row["notes"]})
    if details:
        report["details"] = {"expected": _expected(task, case),
                             "response": answer.model_dump(mode="json") if error is None else None,
                             "checks": checks if score is not None else []}
    return report


def _identity_metrics(scores):
    states = [state.value for state in IdentityStatus]
    confusion = {expected: {actual: 0 for actual in states} for expected in states}
    for score in scores:
        confusion[score["expected_identity"]][score["actual_identity"]] += 1
    false_confirmations = sum(score["false_confirmation"] for score in scores)
    return {"accuracy": ratio(sum(score["identity_correct"] for score in scores), len(scores)),
            "state_counts": confusion, "false_confirmations": false_confirmations,
            "false_confirmation_rate": ratio(false_confirmations,
                sum(sum(confusion[state].values()) for state in ("uncertain", "rejected"))),
            "uncertain_recall": ratio(confusion["uncertain"]["uncertain"], sum(confusion["uncertain"].values())),
            **{name: _sum_ratio(scores, name) for name in ("evidence_precision", "evidence_recall")}}


def _sum_ratio(scores, name):
    return ratio(sum(score[name]["numerator"] for score in scores), sum(score[name]["denominator"] for score in scores))


def _extraction_metrics(scores):
    fields = ("exact_match", "normalized_match", *EXPOSURE_RATE_FIELDS)
    return {**{stage: extraction_metrics(*(sum(score[stage][metric] for score in scores) for metric in ("tp", "fp", "fn")))
               for stage in ("semantic", "validated")}, **{name: _sum_ratio(scores, name) for name in fields},
            "duplicate_exposures": sum(score["duplicate_exposures"] for score in scores),
            "empty_result": next((score["empty_result"] for score in scores if score["empty_result"] is not None), None)}


def _model_summary(model, task, planned, results):
    records = list(results.values())
    scores = [record["score"] for record in records if record["error"] is None]
    invalid_schema = sum(record["error"] in SCHEMA_ERRORS for record in records)
    technical_failures = len(records) - len(scores) - invalid_schema
    required = len(CASES[task])
    complete = len(scores) == required
    critical = {key: sum(key in score["critical"] for score in scores)
                for key in sorted({key for score in scores for key in score["critical"]})}
    metrics = _identity_metrics(scores) if task == "identity" else _extraction_metrics(scores)
    if task == "identity":
        task_meets_mvp = (metrics["accuracy"]["value"] or 0) >= 0.80 and not metrics["false_confirmations"]
    else:
        task_meets_mvp = (metrics["validated"]["f1"]["value"] or 0) >= 0.85 and metrics["empty_result"] == "PASS"
    usage = {}
    for field in ("input_tokens", "output_tokens", "total_tokens", "reasoning_tokens"):
        counts = [record["usage"][field] for record in records if record["usage"][field] is not None]
        usage[field] = {"reported_calls": len(counts), "total": sum(counts) if counts else None}
    return {"model": model, "status": "complete" if complete else "unverified", "required_cases": required,
            "planned_cases": len(planned), "executed_cases": len(records), "scoreable_cases": len(scores),
            "technical_failures": technical_failures, "schema_failures": invalid_schema,
            "completion_rate": ratio(len(scores), required), "schema_pass_rate": ratio(len(scores), len(scores) + invalid_schema),
            "metrics": metrics, "critical": critical, "meets_mvp": complete and not critical and task_meets_mvp,
            "usage": usage, "median_elapsed_ms": median(record["elapsed_ms"] for record in records) if records else None,
            "cases": {key: {field: value for field, value in record.items() if field != "details"}
                      for key, record in results.items()}}


def _quality_order(row, task):
    metrics = row["metrics"]
    if task == "identity":
        fields = (metrics["accuracy"], metrics["evidence_recall"], metrics["evidence_precision"])
    else:
        fields = (metrics["validated"]["f1"], metrics["validated"]["precision"], metrics["evidence_validity"])
    return tuple(-field["value"] if field["value"] is not None else 1 for field in fields)


def _rank(rows, task):
    ranked = [row for row in rows if row["status"] == "complete"]
    ranked.sort(key=lambda row: (_quality_order(row, task), row["median_elapsed_ms"]))
    # Compare tokens within a quality/latency tie only if every tied model reported every call.
    ordered = []
    for _, group in groupby(ranked, key=lambda row: (_quality_order(row, task), row["median_elapsed_ms"])):
        tied = list(group)
        if all(row["usage"]["total_tokens"]["reported_calls"] == row["required_cases"] for row in tied):
            tied.sort(key=lambda row: row["usage"]["total_tokens"]["total"])
        ordered.extend(tied)
    return ordered


def summarize(reports):
    plans = {(task, model): set() for task in TASKS for model in MODELS}
    results = {key: {} for key in plans}
    fingerprints = {task: configuration(task) for task in TASKS}
    for report in reports:
        task, model = report["task"], report["model"]
        key = task, model
        if (report["version"] != PILOT_VERSION or report["mode"] != "live" or key not in plans
                or report["configuration"] != fingerprints[task] or report["settings"] != SETTINGS):
            raise ValueError("Pilot reports must use the same v4 execution and scoring conditions")
        planned = report["planned_case_ids"]
        if (not isinstance(planned, list) or len(planned) not in (1, MAX_CALLS)
                or len(set(planned)) != len(planned) or not set(planned) <= CASES[task].keys()):
            raise ValueError("Invalid case plan")
        plans[key].update(planned)
        for record in report["results"]:
            case_id = record["case"]
            if (case_id not in planned or case_id in results[key]
                    or (record["score"] is None) != (record["error"] is not None)):
                raise ValueError("Invalid or duplicate model, task and case result")
            results[key][case_id] = record

    output = {}
    for task in TASKS:
        rows = [_model_summary(model, task, plans[task, model], results[task, model]) for model in MODELS]
        ranked = _rank(rows, task)
        output[task] = {"comparison_status": "final" if len(ranked) == len(MODELS) else "provisional",
                        "relative_order": [row["model"] for row in ranked],
                        "recommended_model": next((row["model"] for row in ranked if row["meets_mvp"]), None),
                        "models": rows}
    return {"version": PILOT_VERSION, "tasks": output}


def _redact(value, key):
    if isinstance(value, str):
        return value.replace(key, "[REDACTED]")
    if isinstance(value, list):
        return [_redact(item, key) for item in value]
    if isinstance(value, dict):
        return {name: _redact(item, key) for name, item in value.items()}
    return value


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, epilog="Identity cases: " + ", ".join(CASES["identity"])
                                     + ". Extraction cases: " + ", ".join(CASES["extraction"]) + ".")
    parser.add_argument("--model", choices=MODELS)
    parser.add_argument("--task", choices=TASKS)
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--case", choices=sorted(set().union(*(cases.keys() for cases in CASES.values()))))
    selection.add_argument("--all-cases", action="store_true")
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--approve-calls", type=int, metavar="N")
    parser.add_argument("--details", action="store_true", help="Include local synthetic diagnostics")
    parser.add_argument("--summarize", type=Path, nargs="+", metavar="REPORT")
    args = parser.parse_args(argv)
    if args.summarize:
        if any((args.model, args.task, args.case, args.all_cases, args.live, args.details, args.approve_calls is not None)):
            parser.error("--summarize must be used by itself")
        try:
            output = summarize([json.loads(path.read_text(encoding="utf-8-sig")) for path in args.summarize])
        except (OSError, KeyError, TypeError, ValueError, AttributeError):
            parser.error("Invalid or incompatible v4 pilot reports")
        print(json.dumps(output, ensure_ascii=False, indent=2))
        return 0

    if not args.model or not args.task or not (args.case or args.all_cases):
        parser.error("Select --model, --task, and --case or --all-cases")
    cases = CASES[args.task]
    if args.case is not None and args.case not in cases:
        parser.error("Case is unavailable for this task")
    selected = list(cases) if args.all_cases else [args.case]
    call_count = len(selected)
    if call_count > MAX_CALLS or (args.live and args.approve_calls != call_count):
        parser.error("Live approval must match the planned call count (up to five)")
    if not args.live and args.approve_calls is not None:
        parser.error("--approve-calls requires --live")
    output = {"version": PILOT_VERSION, "mode": "live" if args.live else "offline_plan", "model": args.model,
              "task": args.task, "configuration": configuration(args.task), "settings": SETTINGS,
              "planned_case_ids": selected, "max_calls": call_count}
    if args.live:
        print(f"Approved plan: {args.model} / {args.task} / {', '.join(selected)} / max {call_count} calls",
              file=sys.stderr, flush=True)
        try:
            session = MindlogicSession.from_env(model=args.model, max_completion_tokens=PILOT_TOKENS)
        except ValueError:
            parser.error("A configured school Gateway key is required")
        output["results"] = [session.run_sync(lambda client: pilot_call(client, args.model, args.task, case,
                                                                        details=args.details)) for case in selected]
        key = os.getenv("DFSA_LLM_API_KEY", "").strip()
        if args.details and key:
            for result in output["results"]:
                result["details"] = _redact(result["details"], key)
    else:
        output["gateway_calls"] = 0
        if args.details:
            prompt, schema, _ = TASKS[args.task]
            output["details"] = {"instruction": prompt, "response_schema": schema.model_json_schema(),
                                 "cases": {key: {"input": cases[key].input(), "expected": _expected(args.task, cases[key])}
                                           for key in selected}}
    print(json.dumps(output, ensure_ascii=False, indent=2))
    return int(any(result["error"] is not None for result in output.get("results", ())))


if __name__ == "__main__":
    raise SystemExit(main())

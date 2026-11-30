"""Run the complete ST3 comparison with resumable per-case JSON reports."""

import argparse
import json
import os
import sys
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from live_llm_pilot import (
    CASES, MODELS, PILOT_TOKENS, PILOT_VERSION, SETTINGS, MindlogicSession, _redact, configuration, pilot_call, summarize,
)


STOP_ERRORS = {"authentication", "insufficient_credits"}
CASE_KEYS = tuple((model, task, case) for model in MODELS for task, cases in CASES.items() for case in cases)


def _report(key, record, configurations):
    model, task, case = key
    return {"version": PILOT_VERSION, "mode": "live", "model": model, "task": task,
            "configuration": configurations[task], "settings": SETTINGS,
            "planned_case_ids": [case], "results": [record]}


def _case_path(directory, key):
    return directory / ("__".join(key) + ".json")


def _load_reports(directory, reuse_paths):
    stored_paths = sorted(directory.glob("*.json"))
    reports = [json.loads(path.read_text(encoding="utf-8-sig")) for path in [*stored_paths, *reuse_paths]]
    # Use the same compatibility checks and duplicate rules as the normal CLI.
    summarize(reports)
    for path, report in zip(stored_paths, reports[:len(stored_paths)], strict=True):
        records = report["results"]
        if len(records) != 1 or path != _case_path(directory, (report["model"], report["task"], records[0]["case"])):
            raise ValueError("Invalid checkpoint filename or contents")
    return {(report["model"], report["task"], record["case"]): record
            for report in reports for record in report["results"]}


def _write_json(path, data):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def _execute(args, records, pending, directory, parser):
    configurations = {task: configuration(task) for task in CASES}
    try:
        session = MindlogicSession.from_env(model=pending[0][0], max_completion_tokens=PILOT_TOKENS) if pending else None
    except ValueError:
        parser.error("A configured school Gateway key is required")
    key = os.getenv("DFSA_LLM_API_KEY", "").strip()
    # Checkpoint imported reports so resuming only requires the same output directory.
    for case_key, record in records.items():
        path = _case_path(directory, case_key)
        if not path.exists():
            _write_json(path, _report(case_key, record, configurations))

    stop_reason = None
    attempted = 0
    try:
        for index, case_key in enumerate(pending, start=1):
            print(f"[{index}/{len(pending)}] {' / '.join(case_key)}", file=sys.stderr, flush=True)
            model, task, case = case_key
            attempted += 1
            record = session.run_sync(lambda client: pilot_call(client, model, task, case, details=args.details))
            if key and "details" in record:
                record["details"] = _redact(record["details"], key)
            _write_json(_case_path(directory, case_key), _report(case_key, record, configurations))
            records[case_key] = record
            if record["error"]:
                print(f"  {record['error']}", file=sys.stderr, flush=True)
            if record["error"] in STOP_ERRORS:
                stop_reason = record["error"]
                break
    except KeyboardInterrupt:
        stop_reason = "interrupted"

    reports = [_report(case_key, record, configurations) for case_key, record in records.items()]
    # Preserve the planned counts even if a global error stopped later calls.
    reports.extend({"version": PILOT_VERSION, "mode": "live", "model": model, "task": task,
                    "configuration": configurations[task], "settings": SETTINGS,
                    "planned_case_ids": list(cases), "results": []}
                   for model in MODELS for task, cases in CASES.items())
    summary = summarize(reports)
    summary_path = args.output_dir / "summary.json"
    _write_json(summary_path, summary)
    print(json.dumps({"summary": str(summary_path), "planned_calls": len(pending), "attempted_calls": attempted,
                      "stop_reason": stop_reason,
                      "recommendations": {task: {"model": result["recommended_model"],
                                                 "comparison_status": result["comparison_status"]}
                                          for task, result in summary["tasks"].items()}}, indent=2))
    return 1 if stop_reason or any(record["error"] for record in records.values()) else 0


def _run(args, parser):
    directory = args.output_dir / "cases"
    try:
        records = _load_reports(directory, args.reuse)
    except (OSError, KeyError, TypeError, ValueError, AttributeError):
        parser.error("Invalid, incompatible or duplicate v4 case reports")
    pending = [case_key for case_key in CASE_KEYS
               if case_key not in records or records[case_key]["error"] is not None]
    if not args.live:
        print(json.dumps({"mode": "offline_plan", "version": PILOT_VERSION, "gateway_calls": 0,
                          "models": MODELS, "tasks": {task: list(cases) for task, cases in CASES.items()},
                          "planned_calls": len(pending), "reused_cases": len(CASE_KEYS) - len(pending),
                          "pending": pending}, indent=2))
        return 0
    if args.approve_calls != len(pending):
        parser.error(f"Live approval must match the planned call count ({len(pending)})")
    print(f"Approved plan: {len(pending)} calls, {len(CASE_KEYS) - len(pending)} reused", file=sys.stderr, flush=True)
    return _execute(args, records, pending, directory, parser)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--reuse", type=Path, nargs="+", default=[], metavar="REPORT")
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--approve-calls", type=int, metavar="N")
    parser.add_argument("--details", action="store_true")
    args = parser.parse_args(argv)
    if not args.live:
        if args.approve_calls is not None:
            parser.error("--approve-calls requires --live")
        return _run(args, parser)
    if args.approve_calls is None or not 0 <= args.approve_calls <= len(CASE_KEYS):
        parser.error("Live mode requires an explicit approval within the batch call limit")
    lock = args.output_dir / "cases" / ".batch.lock"
    try:
        lock.parent.mkdir(parents=True, exist_ok=True)
        with lock.open("x", encoding="utf-8") as stream:
            stream.write(f"{os.getpid()}\n")
    except FileExistsError:
        parser.error("Output directory is locked by another batch")
    except OSError:
        parser.error("Unable to write to the batch output directory")
    try:
        return _run(args, parser)
    except OSError:
        parser.error("Unable to save batch results; check the output directory before resuming")
    finally:
        lock.unlink()


if __name__ == "__main__":
    raise SystemExit(main())

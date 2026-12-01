"""Replay the frozen R-ST1.2 corpus through Production Module B, offline."""

import argparse
from collections import Counter
from contextlib import nullcontext
from contextvars import Context
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
from unittest.mock import patch


REPO = Path(__file__).resolve().parents[2]
EXPERIMENT = "c5bed85bd0b0d41ecdef3a9c715cd31a8025d044"
BASELINE = "a7d1b3d7d67be83829fdceb7af8a1876260e8bb4"
MIGRATION = "50ee67c6e004f0436e30f878fe3200f8ab5d4e7c"
PACKAGE = Path("experiments/profiling_architecture")


def git(*args):
    return subprocess.check_output(
        ["git", "-c", "core.protectNTFS=false", "-c", "core.autocrlf=false", *args], cwd=REPO,
    )


def export(destination, revision, *paths):
    with tarfile.open(fileobj=BytesIO(git("archive", revision, "--", *paths))) as bundle:
        bundle.extractall(destination, filter="data")


def worker(package, source):
    sys.path[:0] = [str(package), str(source)]
    import httpx
    from dfsa.modules.explorer.transport import SiteScope
    from dfsa.modules.profiling import pipeline_v2
    from gateway import MockGateway
    from worker import deny_network, execute

    data = json.load(sys.stdin)
    for key in ("DFSA_LLM_API_KEY", "DFSA_LLM_MODEL", "DFSA_LLM_IDENTITY_MODEL",
                "DFSA_LLM_EXTRACTION_MODEL", "DFSA_LLM_MAX_COMPLETION_TOKENS", "DFSA_V02_EXPLORER_SCOPE"):
        os.environ.pop(key, None)
    results = {}
    handle = MockGateway.handle

    def external_gateway(gateway, request):
        # A remote Gateway cannot see Module B's active request-local evidence.
        return Context().run(handle, gateway, request)

    with (patch.object(socket, "getaddrinfo", deny_network),
          patch.object(httpx.HTTPTransport, "handle_request", deny_network),
          patch.object(httpx.AsyncHTTPTransport, "handle_async_request", deny_network),
          patch.object(MockGateway, "handle", external_gateway)):
        for case in data:
            scope = SiteScope("https://lab.example.invalid/")
            approved_scope = getattr(pipeline_v2, "profiling_site_scope", nullcontext)
            with approved_scope(scope):
                results[case["id"]] = [
                    execute(case, "a", budget=10, rule_only=rule_only, audit=True)
                    for rule_only in (False, True)
                ]
    json.dump(results, sys.stdout, ensure_ascii=True)


def score(cases, gold, runs):
    from experiments.profiling_architecture.ablation import _detail

    return {case["id"]: _detail(case, gold[case["id"]], *runs[case["id"]]) for case in cases}


def summarize(before, migration, current, frozen):
    from experiments.profiling_architecture.ablation import _summary

    matrix = _summary({"a": before, "migration": migration, "production": current})
    for variant, cases in (("a", before), ("migration", migration), ("production", current)):
        rows = [row for row in cases.values() if not row["contract_errors"]]
        matrix[variant].update(
            rule_identity_correct=sum(len(row["rule_scores"]["identity_correct"])
                                      for row in rows if row["kind"] == "http_html"),
            candidate_sources=sum(bool(stage["target_regions"]) for row in rows for stage in row["stages"].values()),
            confirmed_candidate_sources=sum(
                bool(stage["target_regions"]) and row["scores"]["sources"][sid] == "confirmed"
                for row in rows for sid, stage in row["stages"].items()
            ),
            budget_stops=sum(
                row["gateway"]["budget_stops"]
                + sum(error["code"].endswith("_BUDGET_EXHAUSTED") for error in row["response"]["errors"])
                for row in rows
            ),
        )
    new_rule = {}
    for case_id, row in current.items():
        if row["contract_errors"] or before[case_id]["contract_errors"]:
            continue
        new_verified = {tuple(key) for key in row["rule_position_verified"]}
        old = before[case_id]
        old_verified = {tuple(key) for key in old["rule_position_verified"]}
        opened = {sid for sid, status in row["rule_scores"]["sources"].items()
                  if status == "confirmed" and old["rule_scores"]["sources"].get(sid) != "confirmed"}
        gained = sorted((key for key in new_verified - old_verified if key[0] in opened), key=str)
        if gained:
            new_rule[case_id] = gained
    matrix["production"]["rule_exposures_in_newly_confirmed_sources"] = new_rule
    matrix["production"]["failed_stages"] = dict(Counter(
        row["failure_class"] for row in current.values() if not row["contract_errors"]
    ))
    matrix["production"]["migration_matches_a"] = all(
        before[case_id].get("response") == migration[case_id].get("response")
        and before[case_id].get("scores") == migration[case_id].get("scores")
        and before[case_id].get("rule_scores") == migration[case_id].get("rule_scores")
        for case_id in before
    )
    matrix["production"]["passes_gates"] &= (
        matrix["production"]["migration_matches_a"]
        and not matrix["production"]["calls"].get("discovery", 0)
        and not matrix["production"]["budget_stops"]
        and all(matrix["a"][key] == frozen["summary"]["a"][key]
                for key in ("identity_correct", "position_verified", "rule_position_verified", "calls"))
    )
    for variant in ("c0", "b0"):
        matrix[variant] = frozen["summary"][variant]
    return matrix


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, help="Write the full synthetic case and provenance comparison.")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="dfsa-production-replay-") as scratch:
        root = Path(scratch)
        export(root, EXPERIMENT, PACKAGE.as_posix())
        sys.path.insert(0, str(root))
        package = root / PACKAGE
        frozen = json.loads((package / "results/ablation/ablation.json").read_bytes())
        inputs, gold = {}, {}
        for name, data in frozen["datasets"].items():
            for path, expected in data["fixture_sha256"].items():
                raw = (package / path).read_bytes()
                if sha256(raw).hexdigest() != expected:
                    raise ValueError(f"Frozen fixture changed: {path}")
                target = inputs if path.endswith("inputs.json") else gold
                target[name] = json.loads(raw)
        cases = [case for dataset in inputs.values() for case in dataset]
        scores = {}
        for label, revision in (("a", BASELINE), ("migration", MIGRATION), ("production", None)):
            if revision is None:
                source = REPO / "src"
            else:
                source = root / label / "src"
                export(source.parent, revision, "src/dfsa/modules", "src/dfsa/contracts",
                       "src/dfsa/_documents.py", "src/dfsa/__init__.py")
            result = json.loads(subprocess.check_output(
                [sys.executable, "-I", __file__, "--worker", str(package), str(source)],
                input=json.dumps(cases).encode(), cwd=REPO,
            ))
            scores[label] = {name: score(items, gold[name], result) for name, items in inputs.items()}
        summary = {
            name: summarize(*(scores[label][name] for label in ("a", "migration", "production")), data)
            for name, data in frozen["datasets"].items()
        }
        if args.report:
            report = {"experiment": EXPERIMENT, "live_calls": 0, "summary": summary, "results": scores}
            args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(summary, indent=2))
        return int(any(not row["production"]["passes_gates"] for row in summary.values()))


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--worker":
        worker(Path(sys.argv[2]), Path(sys.argv[3]))
    else:
        raise SystemExit(main())

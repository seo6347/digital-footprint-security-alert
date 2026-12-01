"""Archive the pinned baseline, run isolated workers and score in the parent."""

import argparse
from hashlib import sha256
from importlib.metadata import version
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory

from .scoring import decision, markdown, score_case, summarize


BASELINE = "a7d1b3d7d67be83829fdceb7af8a1876260e8bb4"
PACKAGE = Path(__file__).resolve().parent
REPO = PACKAGE.parents[1]
ARCHIVE_PATHS = (
    "src/dfsa/__init__.py", "src/dfsa/_documents.py", "src/dfsa/contracts",
    "src/dfsa/_v01/__init__.py", "src/dfsa/_v01/contracts", "src/dfsa/modules/__init__.py",
    "src/dfsa/modules/explorer", "src/dfsa/modules/profiling",
)
STRATEGY_FILES = ("worker.py", "common.py", "gateway.py", "regions.py", "baseline.py", "evidence.py", "replay.py")


def export_baseline(destination):
    archive = destination / "baseline.tar"
    subprocess.run(["git", "-c", "core.protectNTFS=false", "-c", "core.autocrlf=false",
                    "archive", "--format=tar", f"--output={archive}",
                    BASELINE, *ARCHIVE_PATHS], cwd=REPO, check=True)
    with tarfile.open(archive) as source:
        if any(":" in item.name for item in source.getmembers()):
            raise ValueError("Archive contains a Windows-incompatible path")
        source.extractall(destination, filter="data")
    archive.unlink()
    worker_dir = destination / "worker"
    worker_dir.mkdir()
    for file in STRATEGY_FILES:
        shutil.copyfile(PACKAGE / file, worker_dir / file)
    return worker_dir


def run_worker(worker_dir, cases, variant, budget=10, *, rule_only=False, audit=False):
    options = {"cases": cases, "variant": variant, "budget": budget, "rule_only": rule_only, "audit": audit}
    env = {key: value for key, value in os.environ.items()
           if key.upper() in {"SYSTEMROOT", "WINDIR", "TEMP", "TMP", "PATH", "LD_LIBRARY_PATH", "HOME"}}
    command = [sys.executable, "-I", "-B", "-X", "utf8", str(worker_dir / "worker.py")]
    execution = subprocess.run(command, input=json.dumps(options), encoding="utf-8",
                               cwd=worker_dir, env=env, capture_output=True, timeout=120, check=False)
    if execution.returncode:
        raise RuntimeError(execution.stderr.strip() or f"Worker {variant} exited {execution.returncode}")
    return json.loads(execution.stdout)


def load_fixtures():
    input_file = PACKAGE / "fixtures" / "inputs.json"
    gold_file = PACKAGE / "fixtures" / "gold.json"
    inputs = input_file.read_bytes()
    expected = gold_file.read_bytes()
    cases, manifest = json.loads(inputs), json.loads(expected)
    if len(cases) != 19 or len(manifest) != 19 or {case["id"] for case in cases} != manifest.keys():
        raise ValueError("Input and answer manifests must contain the same 19 cases")
    return cases, manifest, {"inputs": sha256(inputs).hexdigest(), "gold": sha256(expected).hexdigest()}


def run_comparison(variants=("a", "b", "c"), budget=10):
    cases, manifest, fingerprints = load_fixtures()
    per_variant = {}
    with TemporaryDirectory(prefix="dfsa-profiling-r-st1-") as folder:
        worker = export_baseline(Path(folder))
        for variant in variants:
            raw = run_worker(worker, cases, variant, budget)
            rule = run_worker(worker, cases, variant, budget, rule_only=True)
            per_variant[variant] = [score_case(case, manifest[case["id"]], value, rule_result)
                                    for case, value, rule_result in zip(cases, raw, rule, strict=True)]
    meta = {
        "baseline": BASELINE, "fixture_sha256": fingerprints, "gateway": "mock",
        "model": "claude-sonnet-5-5", "case_budget": budget, "live_calls": 0, "python": sys.version.split()[0],
        "versions": {package: version(package) for package in ("pydantic", "httpx", "pytest")},
        "future_pilot": {"maximum_calls": 12, "per_variant_case_cap": 2,
                         "report_actual_calls": True, "report_budget_completion": True,
                         "actual_model_quality": "unverified", "planned_cases": ["04-role", "v05-cross-doc"]},
    }
    summary = summarize(per_variant)
    return {"metadata": meta, "results": per_variant, "summary": summary, "decision": decision(summary)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--variants", nargs="+", choices=("a", "b", "c"), default=("a", "b", "c"))
    parser.add_argument("--gateway", choices=("mock",), default="mock")
    parser.add_argument("--budget", type=int, choices=range(1, 11), default=10, metavar="1..10")
    parser.add_argument("--suite", choices=("comparison", "ablation"), default="comparison")
    parser.add_argument("--dataset", choices=("original", "holdout", "all"), default="all")
    parser.add_argument("--output-dir", type=Path)

    args = parser.parse_args(argv)
    if args.suite == "ablation":
        from .ablation import run_ablation, write_reports

        output = args.output_dir or PACKAGE / "results" / "ablation"
        write_reports(run_ablation(args.dataset, args.budget), output)
        print(f"Mock ablation written to {output}")
        return
    args.output_dir = args.output_dir or PACKAGE / "results"
    report = run_comparison(tuple(dict.fromkeys(args.variants)), args.budget)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    (args.output_dir / "comparison.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n",
    )
    (args.output_dir / "comparison.md").write_text(markdown(report), encoding="utf-8", newline="\n")
    print(f"Mock comparison written to {args.output_dir}")


if __name__ == "__main__":
    main()

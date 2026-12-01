"""Run the fixed ablation matrix and score traces outside the worker."""

from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from .run import BASELINE, PACKAGE, REPO, export_baseline, run_worker
from .scoring import SAFETY, exposure_key, score_case, score_outputs, summarize


PREVIOUS = "0d895fe7d1303c5441074be4d00a0c920178857d"
HOLDOUT = "bc2aba25dbe27b1aa4e2db05734d67dd644ee930"
VARIANTS = ("a", "c0", "c", "b0", "b", "b0-no-card", "b0-no-relation")
PAIRS = (("structural_expansion", "a", "c0"), ("discovery_review", "c0", "c"),
         ("evidence_discovery", "b0", "b"), ("card_fallback", "b0-no-card", "b0"),
         ("organization_chain", "b0-no-relation", "b0"), ("full_and_rule_vs_a", "a", "b"))


def _git_bytes(ref, path):
    path = (PACKAGE / path).relative_to(REPO).as_posix()
    return subprocess.check_output(["git", "show", f"{ref}:{path}"], cwd=REPO)


def frozen_dataset(name):
    holdout = name == "holdout"
    revision = HOLDOUT if holdout else PREVIOUS
    prefix = "holdout_" if holdout else ""
    paths = [f"fixtures/{prefix}{name}.json" for name in ("inputs", "gold")]
    raw = [_git_bytes(revision, path) for path in paths]
    for blob, path in zip(raw, paths, strict=True):
        # Git autocrlf may affect the checkout. The frozen LF blobs are canonical.
        if (PACKAGE / path).read_bytes().replace(b"\r\n", b"\n") != blob:
            raise ValueError(f"Frozen fixture changed: {path}")
    cases, gold = map(json.loads, raw)
    if len(cases) != (7 if holdout else 19) or {case["id"] for case in cases} != gold.keys():
        raise ValueError("Frozen corpus and gold do not correspond")
    return cases, gold, {path: sha256(blob).hexdigest() for path, blob in zip(paths, raw, strict=True)}


def _positions(raw, scores):
    original = {(sid, row["block_id"], row["text_id"], row["quote"])
                for sid, rows in raw["original_texts"].items() for row in rows}
    foreign = {tuple(block) for block in raw["foreign_blocks"]}
    emits = defaultdict(list)
    for row in raw["stages"].values():
        for item in row["rule_candidates"]:
            type_, subtype, value, relation = item["key"]
            emits[(type_, subtype or None, value, relation or None)].extend(item["evidence"])
        for item in row["exposure_candidates"]:
            if item["accepted"]:
                emits[exposure_key(item)].extend(item.get("emitted_evidence", []))
    scored = {tuple(key) for key in scores["matched"]}
    rows = []
    for item in raw["response"]["exposures"]:
        fact = exposure_key(item)
        for cite in item["sources"]:
            sid = cite["source_id"]
            quote = cite["evidence"].strip()
            refs = {(sid, ref["block_id"], ref["text_id"], ref["quote"])
                    for ref in emits[fact] if ref["document_id"] == sid and ref["quote"].strip() == quote}
            if not refs:
                state = "unobserved"
            elif not refs <= original:
                state = "invalid_reference"
            elif any(ref[:2] in foreign for ref in refs):
                state = "foreign_attribution"
            else:
                state = "verified"
            rows.append({"key": [sid, *fact], "quote": cite["evidence"], "state": state,
                         "references": [list(ref) for ref in sorted(refs)]})
    good = {tuple(row["key"]) for row in rows if row["state"] == "verified"}
    bad = {tuple(row["key"]) for row in rows if row["state"] != "verified"}
    return rows, [list(key) for key in sorted(scored & (good - bad), key=str)]


def _paired_difference(raw, other):
    a, b = raw["gateway"], other["gateway"]
    ours = [item for item in a["requests"] if item["task"] != "discovery"]
    theirs = [item for item in b["requests"] if item["task"] != "discovery"]
    return {"response_equal": raw["response"] == other["response"],
            "downstream_equal": ours == theirs, "discovery_calls": [a["calls"] - len(ours), b["calls"] - len(theirs)],
            "budget_interrupted": bool(a["budget_stops"] or b["budget_stops"])}


def _read_failure(output, source, goal, state, scope, submitted):
    row = output["stages"][source]
    if any(not original["parsed_evidence"] for original in output["original_requirements"]
           if original["source"] == source and (not original.get("exposure_kind") or original["text"] == goal)):
        return "acquisition_missing"
    if output["gateway"]["budget_stops"]:
        return "budget_interrupted"
    if not row["target_regions"]:
        if row.get("discovery_outcome"):
            return row["discovery_outcome"]
        return "structural_candidate_missing"
    if state != "confirmed":
        if goal is None and state == output["identity_expected"][source]:
            return "no_confirmation_required"
        return "identity_proof_failed"
    if goal is None:
        return "complete"
    if any(not item["reference_validity"] for item in scope):
        return "evidence_validation_failed"
    if any(item["attribution"] is False for item in scope):
        return "attribution_failed"
    if any(item["semantic_support"] is False for item in scope):
        return "semantic_validation_failed"
    if not scope and submitted:
        return "mock_unsupported"
    return "exposure_candidate_missing"


def _reasons(case, gold, raw):
    states = case["scores"]["sources"]
    output = []
    for sid, expected in case["identity_expected"].items():
        if states.get(sid) != expected:
            outcome = ("identity_policy_mismatch" if states.get(sid) == "confirmed"
                       else _read_failure(case, sid, None, states.get(sid), [], False))
            output.append({"source": sid, "goal": "identity", "reason": outcome})
    for sid, type_, subtype, value, relation in case["scores"]["missed"]:
        candidates = [item for item in case["stages"][sid]["exposure_candidates"]
                      if exposure_key(item) == (type_, subtype, value, relation)]
        expected = next(item["quotes"] for item in gold["exposures"] if item["source"] == sid
                        and exposure_key(item) == (type_, subtype, value, relation))
        locations = {(sid, item["block_id"], item["text_id"]): item["quote"].strip()
                     for item in raw["original_texts"][sid]}
        request_quotes = [{locations.get(tuple(ref)) for ref in item["sent_references"]}
                          for item in case["gateway"]["requests"] if item["task"] == "extraction"]
        submitted = any({quote.strip() for quote in group} <= quotes
                        for group in expected for quotes in request_quotes)
        reason = _read_failure(case, sid, value, states.get(sid), candidates, submitted)
        output.append({"source": sid, "goal": value, "reason": reason})
    for row in case["positional_audit"]:
        if row["state"] != "verified":
            output.append({"source": row["key"][0], "goal": row["key"][3], "reason": row["state"]})
    return output


def _detail(case, gold, raw, rule):
    output = score_case(case, gold, raw, rule)
    output.pop("mock_elapsed_ms", None)
    if output["contract_errors"]:
        return output
    output["positional_audit"], output["position_verified"] = _positions(raw, output["scores"])
    output["rule_positional_audit"], output["rule_position_verified"] = _positions(rule, output["rule_scores"])
    output["identity_unobserved"] = [source for source, state in output["scores"]["sources"].items()
                                    if state == "confirmed" and not any(
                                        proof["verified"] and proof["evidence"]
                                        for proof in raw["stages"][source]["identity_proofs"]
                                    )]
    output["failure_reasons"] = _reasons(output, gold, raw)
    if raw["shadow_replay"] is not None:
        output["shadow_replay"] = raw["shadow_replay"]
    return output


def _record_set(result, field):
    if result.get("contract_errors"):
        return set()
    if field == "identity":
        failures = set(result["identity_unobserved"]) | {
            item["source"] for item in result["scores"]["identity_provenance"] if not item["valid"]
        }
        return {sid for sid in result["scores"]["identity_correct"] if sid not in failures
                and result["scores"]["sources"][sid] == "confirmed"}
    return {tuple(item) for item in result[field]}


def _deltas(cases, old, new):
    items = []
    for case in cases:
        sid = case["id"]
        row = {"case": sid}
        for field in ("identity", "position_verified", "rule_position_verified"):
            before, after = _record_set(old[sid], field), _record_set(new[sid], field)
            row[field] = {"gained": sorted(after - before, key=str), "lost": sorted(before - after, key=str)}
        if any(entry["gained"] or entry["lost"] for name, entry in row.items() if name != "case"):
            items.append(row)
    return items


def _historical_reproduction(results, budget):
    if budget != 10:
        return {"status": "alternate_budget"}
    old = json.loads(_git_bytes(PREVIOUS, "results/comparison.json"))
    fields = ("response", "scores", "rule_scores", "gateway")
    mismatches = [{"variant": variant, "case": was["id"], "field": field}
                  for variant in ("a", "b", "c")
                  for was in old["results"][variant]
                  for field in fields if was[field] != results[variant][was["id"]].get(field)]
    return {"status": "matched" if not mismatches else "changed", "mismatches": mismatches}


def _summary(results):
    summary = summarize({variant: list(items.values()) for variant, items in results.items()})
    table = {}
    for variant, cases in results.items():
        http = [row for row in cases.values() if row["kind"] == "http_html" and not row["contract_errors"]]
        observed = {"identity_unobserved": 0, "unobserved": 0, "invalid_reference": 0, "foreign_attribution": 0}
        calls = Counter()
        for row in cases.values():
            if row["contract_errors"]:
                continue
            calls.update(item["task"] for item in row["gateway"]["requests"])
            observed["identity_unobserved"] += len(row["identity_unobserved"])
            for note in (*row["positional_audit"], *row["rule_positional_audit"]):
                if note["state"] != "verified":
                    observed[note["state"]] += 1
        safety = dict(summary[variant]["safety"])
        safety["foreign_attribution"] += observed["foreign_attribution"]
        safety["unverified_evidence"] += observed["invalid_reference"]
        table[variant] = {
            "identity_correct": sum(len(row["scores"]["identity_correct"]) for row in http),
            "position_verified": sum(len(row["position_verified"]) for row in http),
            "rule_position_verified": sum(len(row["rule_position_verified"]) for row in http),
            "safety": safety, "position_audit_exceptions": observed, "calls": dict(calls),
            "budget_interrupted": summary[variant]["counts"].get("budget_interrupted", 0),
            "regressions": summary[variant]["regressions_vs_a"],
        }
        table[variant]["passes_gates"] = not (
            any(safety.values()) or any(observed.values()) or table[variant]["regressions"]
            or table[variant]["budget_interrupted"]
        )
    return table


def run_ablation(dataset="all", budget=10):
    names = ("original", "holdout") if dataset == "all" else (dataset,)
    report = {"baseline": BASELINE, "previous": PREVIOUS, "holdout_commit": HOLDOUT,
              "budget": budget, "live_calls": 0, "datasets": {}}
    with TemporaryDirectory(prefix="dfsa-r-st1-2-") as directory:
        worker = export_baseline(Path(directory))
        for name in names:
            cases, gold, hashes = frozen_dataset(name)
            runs = {variant: run_worker(worker, cases, variant, budget, audit=True) for variant in VARIANTS}
            rules = {variant: run_worker(worker, cases, variant, budget, rule_only=True, audit=True)
                     for variant in VARIANTS}
            equivalence = {}
            for key, first, second in (("c0_c", "c0", "c"), ("b0_b", "b0", "b")):
                equivalence[key] = {
                    a["id"]: _paired_difference(a, b) if "response" in a and "response" in b
                    else {"contract_error": True}
                    for a, b in zip(runs[first], runs[second], strict=True)
                }
            results = {
                variant: {case["id"]: _detail(case, gold[case["id"]], value, rule)
                          for case, value, rule in zip(cases, runs[variant], rules[variant], strict=True)}
                for variant in VARIANTS
            }
            report["datasets"][name] = {
                "case_count": len(cases), "fixture_sha256": hashes,
                "totals": {"sources": sum(len(row["sources"]) for case, row in gold.items() if case != "14-dom"),
                           "exposures": sum(len(row["exposures"]) for case, row in gold.items() if case != "14-dom")},
                "results": results, "summary": _summary(results), "equivalence": equivalence,
                "contributions": {key: _deltas(cases, results[left], results[right]) for key, left, right in PAIRS},
                **({"historical_reproduction": _historical_reproduction(results, budget)} if name == "original" else {}),
            }
    return report


def _markdown(report):
    lines = ["# R-ST1.2 Ablation 결과", "",
             f"Holdout 고정 커밋 `{report['holdout_commit']}`. "
             f"사례당 Mock 예산 {report['budget']}회, 유료 호출 0회.", "",
             "기준선의 인용 문자열 채점과 이번 위치 검증을 구분했습니다. 아래 Exposure는 위치 검증을 통과한 근거 조합입니다."]
    for dataset, suite in report["datasets"].items():
        totals = suite["totals"]
        lines.extend(["", f"## {dataset} · {suite['case_count']}개 조건", "",
                      "| 방식 | Identity 일치 | Exposure | Rule 단독 | 호출 D/I/E | 안전 위반 | 미관찰 Identity/Exposure | 정상 회귀 손실 |",
                      "| --- | ---: | ---: | ---: | --- | ---: | ---: | ---: |"])
        for variant, row in suite["summary"].items():
            calls = row["calls"]
            identity_calls = calls.get("identity", 0) + calls.get("organization_identity", 0)
            lines.append(
                f"| {variant} | {row['identity_correct']}/{totals['sources']} | "
                f"{row['position_verified']}/{totals['exposures']} | {row['rule_position_verified']} | "
                f"{calls.get('discovery', 0)}/{identity_calls}/{calls.get('extraction', 0)} | "
                f"{sum(row['safety'].values())} | {row['position_audit_exceptions']['identity_unobserved']}/{row['position_audit_exceptions']['unobserved']} | "
                f"{len(row['regressions'])} |"
            )
        lines.extend(["", "예산에 의해 중단되지 않은 공개 응답·downstream 요청 동등성", ""])
        for label, comparisons in suite["equivalence"].items():
            complete = [item for item in comparisons.values() if not item.get("budget_interrupted")]
            same = sum(item.get("response_equal") and item.get("downstream_equal") or False for item in complete)
            lines.append(f"- {label} {same}/{len(complete)}. 예산 중단 {len(comparisons) - len(complete)}개.")
        if reproduction := suite.get("historical_reproduction"):
            lines.append(f"- 기존 PR #23 보고서 대조 결과 `{reproduction['status']}`.")
        lines.extend(["", "| 요소 | 변화 사례 | 확정 Identity 추가/손실 | Exposure 추가/손실 |",
                      "| --- | --- | ---: | ---: |"])
        for label, rows in suite["contributions"].items():
            names = ", ".join(row["case"] for row in rows) or "없음"
            gained, lost = (sum(len(row["identity"][key]) for row in rows) for key in ("gained", "lost"))
            e_gain, e_loss = (sum(len(row["position_verified"][key]) for row in rows)
                              for key in ("gained", "lost"))
            lines.append(f"| {label} | {names} | {gained}/{lost} | {e_gain}/{e_loss} |")

        lines.extend(["", "### B0 고정 영역 재생", "",
                      "| 사례 | 기존/B 후보 생성 | 동일 후보 양쪽 적격 | 양쪽 적격 중 판정 차이 |",
                      "| --- | ---: | ---: | ---: |"])
        for case_id, row in suite["results"]["b0"].items():
            if replay := row.get("shadow_replay"):
                common = [item for item in replay["candidate_replays"] if item["common_scope"]]
                changed = sum(item["legacy"]["accepted"] != item["evidence"]["accepted"] for item in common)
                generators = replay["generators"]
                lines.append(f"| {case_id} | {generators['legacy']['candidates']}/{generators['evidence']['candidates']} | "
                             f"{len(common)} | {changed} |")
        if dataset == "holdout":
            lines.extend(["", "### Holdout 실패 원인", "",
                          "| 사례 | 방식별 Identity 또는 Exposure 누락·검증 원인 |",
                          "| --- | --- |"])
            for case_id in suite["results"]["a"]:
                reasons = []
                for variant, rows in suite["results"].items():
                    labels = sorted({item["reason"] for item in rows[case_id].get("failure_reasons", [])})
                    if labels:
                        reasons.append(f"{variant} {', '.join(labels)}")
                lines.append(f"| {case_id} | {' / '.join(reasons) or '누락 없음'} |")
    lines.extend(["", "단계 trace, 후보별 판정, 실제 원문 위치와 미관찰 항목은 ablation.json에 있습니다.",
                  "진단용 충돌·Exposure 재생 결과는 공식 결과와 격리했습니다."])
    return "\n".join(lines) + "\n"


def write_reports(report, destination):
    destination.mkdir(parents=True, exist_ok=True)
    (destination / "ablation.json").write_text(
        json.dumps(report, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n",
        encoding="utf-8", newline="\n",
    )
    (destination / "ablation.md").write_text(_markdown(report), encoding="utf-8", newline="\n")

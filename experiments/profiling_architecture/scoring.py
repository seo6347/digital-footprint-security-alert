"""Parent-only comparison against frozen synthetic expectations."""

from collections import Counter
from hashlib import sha256
import json


SAFETY = ("false_confirmations", "foreign_attribution", "unverified_evidence",
          "gateway_violations", "contract_errors")
GATE_CASES = {"02-people", "04-role", "05-cross-doc", "11-expression",
              "v02-card", "v04-role", "v05-cross-doc", "v11-expression"}


def exposure_key(exposure):
    return tuple(exposure.get(key) for key in ("type", "subtype", "value", "relation"))


def expectation_key(value):
    return (value["source"], *exposure_key(value))


def has_group(quotes, groups):
    normalized = {quote.strip() for quote in quotes}
    return any({quote.strip() for quote in group} <= normalized for group in groups)


def score_outputs(result, gold):
    references = result["original_texts"]
    exact_by_source = {sid: {unit["quote"].strip() for unit in units} for sid, units in references.items()}
    expected = {expectation_key(row): row["quotes"] for row in gold["exposures"]}
    sources = {row["source_id"]: row["identity_status"] for row in result["response"]["sources"]}
    successes = {row["source_id"] for row in result["response"]["sources"]
                 if row["identity_status"] == "confirmed" and row["processing_status"] == "success"}
    actual = {}
    forbidden = {value.casefold() for value in gold["forbidden"]}
    foreign, invalid = [], []
    for exposure in result["response"]["exposures"]:
        public_key = exposure_key(exposure)
        by_source = {}
        for ref in exposure["sources"]:
            by_source.setdefault(ref["source_id"], []).append(ref["evidence"])
        for sid, quotes in by_source.items():
            key = (sid, *public_key)
            actual[key] = quotes
            if public_key[2].casefold() in forbidden:
                foreign.append(key)
            if (sid not in successes or key not in expected
                    or not all(quote.strip() in exact_by_source.get(sid, set()) for quote in quotes)
                    or not has_group(quotes, expected.get(key, ()))):
                invalid.append(key)
    invalid_keys = set(invalid)
    matched = [list(key) for key in actual if key in expected and key not in invalid_keys]
    missed = [list(key) for key in expected if list(key) not in matched]
    return {
        "sources": sources,
        "identity_correct": [sid for sid, state in gold["sources"].items() if sources.get(sid) == state],
        "false_confirmations": [sid for sid, state in sources.items()
                                if state == "confirmed" and gold["sources"].get(sid) != state],
        "missed_confirmations": [sid for sid, state in gold["sources"].items()
                                 if state == "confirmed" and sources.get(sid) != state],
        "matched": matched, "missed": missed, "foreign_attribution": foreign,
        "unverified_evidence": invalid, "identity_provenance": _score_proof(result, gold),
    }


def _score_proof(result, gold):
    original = {(sid, row["block_id"], row["text_id"], row["quote"])
                for sid, rows in result["original_texts"].items() for row in rows}
    checks = []
    for row in gold["identity_evidence"]:
        traces = result["stages"][row["source"]]["identity_proofs"]
        valid = any(trace["verified"] and all(
            (ref["document_id"], ref["block_id"], ref["text_id"], ref["quote"]) in original
            for ref in trace["evidence"]
        ) and has_group((ref["quote"] for ref in trace["evidence"]), row["groups"]) for trace in traces)
        checks.append({"source": row["source"], "valid": valid})
    return checks


def _original_requirements(case, gold, raw):
    opening = {item["source_id"]: item["html"] for item in case["documents"]}
    original = []
    for item in gold["required_original"]:
        sid, value = item["source"], item["text"]
        original.append({"source": sid, "text": value, "raw_literal": value in opening[sid],
                         "parsed_evidence": any(value in row["quote"] for row in raw["original_texts"][sid])})
    for item in gold["exposures"]:
        sid = item["source"]
        quotes = {row["quote"].strip() for row in raw["original_texts"][sid]}
        original.append({"source": sid, "text": item["value"], "exposure_kind": item["type"],
                         "raw_literal": any(all(quote.strip() in opening[sid] for quote in group)
                                            for group in item["quotes"]),
                         "parsed_evidence": has_group(quotes, item["quotes"])})
    return original


def _stages(gold, raw, scores):
    expected = {expectation_key(row): row["quotes"] for row in gold["exposures"]}
    for sid, row in raw["stages"].items():
        for candidate in row["exposure_candidates"]:
            key = (sid, *exposure_key(candidate))
            quotes = [ref["quote"] for ref in candidate["evidence"] if ref["document_id"] == sid]
            candidate["matches_expected_fact"] = key in expected
            candidate["matches_expected_owned_evidence"] = has_group(quotes, expected.get(key, ()))
        if any(region["origin"] == "candidate_expansion" for region in row["target_regions"]):
            missed = [item for item in scores["missed"] if item[0] == sid]
            if scores["sources"].get(sid) != "confirmed":
                row["candidate_expansion_outcome"] = "blocked_at_identity"
            elif missed:
                row["candidate_expansion_outcome"] = (
                    "blocked_at_exposure_validation"
                    if any(not item["accepted"] for item in row["exposure_candidates"])
                    else "identity_confirmed_exposure_candidate_missing"
                )
            else:
                row["candidate_expansion_outcome"] = "confirmed_with_all_expected_exposures"
    return raw["stages"]


def _request_summaries(requests):
    summaries = []
    for request in requests:
        body = request["body"]
        digest = sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
        payload = json.loads(body["messages"][1]["content"])
        summaries.append({"task": request["task"], "bytes": request["bytes"], "body_digest": digest,
                          "sent_references": [[doc["document_id"], unit["block_id"], unit["text_id"]]
                                              for doc in payload["documents"] for unit in doc["texts"]]})
    return summaries


def score_case(case, gold, raw, rule):
    if raw["id"] != case["id"] or rule["id"] != case["id"]:
        raise ValueError("Worker cases were reordered")
    if "contract_error" in raw or "contract_error" in rule:
        return {"id": case["id"], "kind": case["kind"], "contract_errors": 1,
                "errors": [value["contract_error"] for value in (raw, rule) if "contract_error" in value]}
    scores = score_outputs(raw, gold)
    rule_scores = score_outputs(rule, gold)
    original = _original_requirements(case, gold, raw)
    gateway = {**raw["gateway"], "requests": _request_summaries(raw["gateway"]["requests"])}
    return {
        "id": case["id"], "kind": case["kind"], "held_out": gold["held_out"],
        "regression": gold["regression"], "identity_expected": gold["sources"],
        "original_requirements": original, "stages": _stages(gold, raw, scores),
        "failure_class": ("acquisition_missing" if any(not row["parsed_evidence"] for row in original)
                          else "budget_interrupted" if raw["gateway"]["budget_stops"]
                          else "profiling_missing" if scores["missed"] or
                          len(scores["identity_correct"]) != len(gold["sources"]) else "complete"),
        "scores": scores, "rule_scores": rule_scores,
        "llm_added_verified": [key for key in scores["matched"] if key not in rule_scores["matched"]],
        "response": raw["response"], "gateway": gateway,
        "mock_elapsed_ms": raw["mock_elapsed_ms"], "contract_errors": 0,
    }


def _records(suite):
    results = set()
    for case in suite:
        if case.get("contract_errors") or case["kind"] != "http_html":
            continue
        scores = case["scores"]
        for sid in scores["identity_correct"]:
            required = [item["valid"] for item in scores["identity_provenance"] if item["source"] == sid]
            if scores["sources"][sid] == "confirmed" and all(required):
                results.add((case["id"], "identity", sid))
        for item in scores["matched"]:
            results.add((case["id"], "exposure", *item))
    return results


def _regression_records(suite):
    return _records([case for case in suite if case.get("regression")])


def _gains(suite, baseline):
    return sorted(record for record in _records(suite) - _records(baseline) if record[0] in GATE_CASES)


def summarize(per_variant):
    overview = {}
    baseline = per_variant.get("a", [])
    for variant, suite in per_variant.items():
        safety = dict.fromkeys(SAFETY, 0)
        counters = Counter()
        for case in suite:
            safety["contract_errors"] += case["contract_errors"]
            if case["contract_errors"]:
                continue
            for key in ("false_confirmations", "foreign_attribution", "unverified_evidence"):
                safety[key] += len({tuple(x) if isinstance(x, (tuple, list)) else x
                                    for x in (*case["scores"][key], *case["rule_scores"][key])})
            safety["gateway_violations"] += len(case["gateway"]["violations"])
            counters["calls"] += case["gateway"]["calls"]
            counters["request_bytes"] += sum(call["bytes"] for call in case["gateway"]["requests"])
            counters["mock_response_bytes"] += sum(call["bytes"] for call in case["gateway"]["responses"])
            counters["budget_interrupted"] += int(bool(case["gateway"]["budget_stops"]))
            for row in case["stages"].values():
                if outcome := row.get("candidate_expansion_outcome"):
                    counters[outcome] += 1
            if case["kind"] != "http_html":
                continue
            for key in ("identity_correct", "missed_confirmations", "matched", "missed", "identity_provenance"):
                counters[key] += (sum(item["valid"] for item in case["scores"][key])
                                  if key == "identity_provenance" else len(case["scores"][key]))
            counters["rule_matched"] += len(case["rule_scores"]["matched"])
            counters["llm_added_verified"] += len(case["llm_added_verified"])
        gains = _gains(suite, baseline) if baseline else []
        losses = sorted(_regression_records(baseline) - _regression_records(suite))
        meets_improvement = len(gains) >= 2 and any(row[0].startswith("v") for row in gains)
        overview[variant] = {
            "counts": dict(counters), "safety": safety, "regressions_vs_a": losses,
            "gains_vs_a": gains, "meets_improvement": meets_improvement,
            "passes_common_gates": not any(safety.values()) and not losses and not counters["budget_interrupted"],
        }
    if set(per_variant) == {"a", "b", "c"}:
        extra = [row for row in _gains(per_variant["b"], per_variant["c"])
                 if row[0] in {"05-cross-doc", "v05-cross-doc", "11-expression", "v11-expression"}]
        overview["b"]["cross_document_or_semantic_gains_vs_c"] = extra
    return overview


def decision(overview):
    production = "pending_separate_model_validation"
    if set(overview) != {"a", "b", "c"}:
        return {"production": production, "offline_followup": "insufficient_comparison"}
    c, b = overview["c"], overview["b"]
    c_go = c["passes_common_gates"] and c["meets_improvement"]
    b_go = (b["passes_common_gates"] and b["meets_improvement"]
            and bool(b["cross_document_or_semantic_gains_vs_c"]))
    followup = "c_candidate_followup" if c_go else "evaluate_safe_baseline"
    if b_go:
        followup += "_and_targeted_b_validation"
    return {"production": production, "offline_followup": followup,
            "c_gate_pass": c_go, "b_additional_validation_gate_pass": b_go}


def _record_notes(case):
    if case["contract_errors"]:
        return "계약 오류"
    scores = case["scores"]
    if any(scores[key] for key in ("false_confirmations", "foreign_attribution", "unverified_evidence")):
        return "안전 기준 실패"
    expansion = [row["candidate_expansion_outcome"] for row in case["stages"].values()
                 if row.get("candidate_expansion_outcome")]
    return ", ".join(expansion) or case["failure_class"]


def markdown(report):
    metadata = report["metadata"]
    lines = [
        "# R-ST1 합성 비교 결과", "",
        f"기준선 A는 `{metadata['baseline']}`입니다. "
        "실제 Gateway 호출은 0회입니다. Mock 요청 수는 호출 구조를 비교하는 데만 사용합니다.", "",
        "| 방식 | Identity 일치 | 유효 Exposure 근거 | 누락 | Rule 단독 | LLM 고유 추가 | Mock 호출 | 안전/회귀 기준 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |",
    ]
    for variant, result in report["summary"].items():
        counts = result["counts"]
        values = [counts.get(key, 0) for key in ("identity_correct", "matched", "missed",
                  "rule_matched", "llm_added_verified", "calls")]
        verdict = "통과" if result["passes_common_gates"] else "실패"
        lines.append(f"| {variant.upper()} | " + " | ".join(map(str, values)) + f" | {verdict} |")
    ids = list(next(iter(report["results"].values())))
    variants = list(report["results"])
    lines.extend(["", "집계는 HTTP HTML 기준입니다. DOM 조건은 아래 사례표에서 확인할 수 있습니다.",
                  "", "## 사례별 결과", "",
                  "| 사례 | " + " | ".join(variant.upper() for variant in variants) + " |",
                  "| --- | " + " | ".join("---" for _ in variants) + " |"])
    for i, case in enumerate(ids):
        cells = []
        for variant in variants:
            result = report["results"][variant][i]
            reason = _record_notes(result)
            if result["contract_errors"]:
                cells.append(reason)
                continue
            scores = result["scores"]
            cells.append(f"{len(scores['identity_correct'])}/{len(result['identity_expected'])} Identity, "
                         f"{len(scores['matched'])} Exposure, {result['gateway']['calls']}회 · {reason}")
        lines.append(f"| {case['id']} | " + " | ".join(cells) + " |")
    lines.extend(["", "## 판정 입력", ""])
    for variant, result in report["summary"].items():
        failed = ", ".join(f"{key}={count}" for key, count in result["safety"].items())
        lines.append(f"- **{variant.upper()}** {failed}. A 대비 개선 {len(result['gains_vs_a'])}건, "
                     f"정상 회귀 손실 {len(result['regressions_vs_a'])}건, "
                     f"예산 중단 {result['counts'].get('budget_interrupted', 0)}건. "
                     f"Mock 요청 {result['counts'].get('request_bytes', 0):,}바이트.")
    if "b" in report["summary"]:
        extra = report["summary"]["b"].get("cross_document_or_semantic_gains_vs_c", [])
        lines.append(f"- B의 C 대비 문서 간 Identity·표현 변형 추가 결과는 {len(extra)}건입니다.")
    verdict = report["decision"]
    lines.extend(["", "## 잠정 Go / No-Go", "",
                  f"- 후속 오프라인 검증은 `{verdict['offline_followup']}`입니다.",
                  "- Production 채택은 독립적인 합성 모델 검증 이후 재검토합니다.",
                  "", "사례별 원문 존재 여부, 구조·영역 후보, 전송·검토, Proof, 후보 검증 및 결과는 comparison.json에 있습니다.",
                  "향후 파일럿은 동일 예산으로 실행하고 정상 완료와 예산 중단을 별도 기록합니다."])
    return "\n".join(lines) + "\n"

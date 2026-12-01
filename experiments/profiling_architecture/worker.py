"""Isolated process. Its stdin contains synthetic inputs and run options only."""

import json
from pathlib import Path
import socket
import os
import sys
from time import perf_counter
from unittest.mock import patch

# The launcher starts Python in isolated mode. These are the bundled worker
# directory and the src tree exported from the pinned baseline.
WORKER = Path(__file__).resolve().parent
sys.path[:0] = [str(WORKER), str(WORKER.parent / "src")]

import httpx
from pydantic import ValidationError

from baseline import run_baseline, run_candidate_expansion
from common import make_request
from evidence import run_evidence
from gateway import MockGateway


def deny_network(*args, **kwargs):
    raise AssertionError("Unexpected network access in offline experiment")


def execute(case, variant, *, budget, rule_only, audit=False):
    start = perf_counter()
    request = make_request(case)
    gateway = MockGateway(request, case["fault"], budget)
    replay = {} if audit and variant == "b0" and not rule_only and case["id"] in {
        "04-role", "11-expression", "12-reference", "v11-expression", "h03-role", "h07-negation-attribution",
    } else None
    try:
        if variant in {"b", "b0", "b0-no-card", "b0-no-relation"}:
            response, stages = run_evidence(
                request, gateway, case["kind"], rule_only=rule_only, discovery=variant == "b",
                cards=variant != "b0-no-card", relations=variant != "b0-no-relation", audit=audit, replay=replay,
            )
        elif variant == "a":
            response, stages = run_baseline(request, gateway, rule_only=rule_only, audit=audit)
        else:
            mode = {"c": "gateway", "c0": "local", "c-disabled": "disabled"}[variant]
            response, stages = run_candidate_expansion(
                request, gateway, mode=mode, rule_only=rule_only, audit=audit,
            )
        # Round-trip through the fixed v0.2 public model for all three variants.
        restored = type(response).model_validate_json(response.model_dump_json())
        assert restored == response
    except ValidationError as error:
        return {"id": case["id"], "contract_error": json.loads(error.json(include_input=False, include_url=False))}
    gateway_report = gateway.report()
    for entry in gateway_report["requests"]:
        call = json.loads(entry["body"]["messages"][1]["content"])
        if entry["task"] in {"identity", "organization_identity"}:
            focus = call.get("focus", {})
            if (sid := focus.get("document_id")) in stages:
                stages[sid]["identity_review"].append({"mode": "gateway", "root": focus.get("block_id")})
    for item in response.exposures:
        for source in item.sources:
            row = stages[source.source_id]["final_exposures"]
            if item.exposure_id not in row:
                row.append(item.exposure_id)
    return {
        "id": case["id"], "kind": case["kind"],
        "response": restored.model_dump(mode="json"), "stages": stages, "gateway": gateway_report,
        "original_texts": {
            doc.source_id: [{"text_id": i, "block_id": unit.block_id, "quote": unit.raw_text,
                             "start": unit.start, "end": unit.end}
                            for i, unit in enumerate(doc.texts) if unit.normalized_text]
            for doc in request.documents
        },
        "mock_elapsed_ms": (perf_counter() - start) * 1000,
        **({"shadow_replay": replay, "foreign_blocks": sorted(gateway.foreign_blocks)} if audit else {}),
    }


def main():
    options = json.load(sys.stdin)
    # Protect against OS-level lookups omitted by HTTPX transport checks.
    os.environ.pop('DFSA_LLM_API_KEY', None)
    with (patch.object(socket, "getaddrinfo", deny_network),
          patch.object(httpx.HTTPTransport, "handle_request", deny_network),
          patch.object(httpx.AsyncHTTPTransport, "handle_async_request", deny_network)):
        results = [execute(case, options["variant"], budget=options["budget"],
                           rule_only=options["rule_only"], audit=options.get("audit", False)) for case in options["cases"]]
    json.dump(results, sys.stdout, ensure_ascii=True, sort_keys=True)


if __name__ == "__main__":
    main()

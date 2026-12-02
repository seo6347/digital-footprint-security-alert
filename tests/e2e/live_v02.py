"""Run approved v0.2 integration checks through one selected stage."""

import argparse
import asyncio
import json
import logging
import os
import re
import sys
from collections import Counter
from contextlib import ExitStack, nullcontext, redirect_stderr, redirect_stdout
from contextvars import copy_context
from datetime import datetime, timezone
from functools import partial
from importlib import import_module
from pathlib import Path
from time import perf_counter
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.parse import quote, quote_plus, unquote_plus

from pydantic import ValidationError

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from dfsa.contracts import ExplorationResult, ProfilingResponse, SearchResponse, StageStatus, Subject
from dfsa.modules.explorer._types import FetchError, FetchProblem
from dfsa.modules.explorer.runner import approved_exploration
from dfsa.modules.explorer.transport import SiteScope
from dfsa.service import orchestrator

from live_v02_transport import GatewayTransport, LivePolicyError, LiveTransport, PolicyReason

MODULES = {
    "search": "dfsa.modules.search.runner_v2",
    "exploration": "dfsa.modules.explorer.runner",
    "profiling": "dfsa.modules.profiling.pipeline_v2",
    "analysis": "dfsa.modules.risk.analysis",
}
STAGES = tuple(MODULES)
_new_async_runner = asyncio.Runner
ERROR_CODES = frozenset(
    {"SEARCH_API_KEY_MISSING", "SEARCH_AUTH_ERROR", "SEARCH_LIMIT_ERROR", "SEARCH_HTTP_ERROR",
     "SEARCH_TIMEOUT", "SEARCH_NETWORK_ERROR", "SEARCH_INVALID_RESPONSE", "SEARCH_API_ERROR"}
    | {kind.value for kind in FetchError}
    | {f"PROFILING_{task}_{code}" for task in ("IDENTITY", "EXTRACTION") for code in (
        "TIMEOUT", "NETWORK_ERROR", "SCHEMA_ERROR", "INVALID_JSON", "INVALID_RESPONSE",
        "GATEWAY_NOT_APPROVED", "BUDGET_EXHAUSTED", "REQUEST_TOO_LARGE", "RESPONSE_TOO_LARGE",
        "INVALID_CONFIGURATION", "AUTHENTICATION", "INSUFFICIENT_CREDITS", "PERMISSION",
        "CALL_LIMIT", "RATE_LIMIT", "SERVER_ERROR", "INVALID_REQUEST", "MODEL_UNAVAILABLE",
        "TRUNCATED", "REFUSED", "EMPTY_RESPONSE", "REDIRECT_REJECTED", "INVALID_SCHEMA", "HTTP_ERROR",
    )}
)
_DETAIL_FIELDS = {
    "search": {"searched_at", "queries", "results"},
    "exploration": {"navigation_history", "limit_reached"},
    "profiling": {"sources", "exposures"},
    "analysis": {"personal_profile", "relationship_graph", "phishing_risk_scenarios", "security_recommendations"},
}
_VALIDATION_TYPES = {
    "bool_type", "enum", "extra_forbidden", "greater_than_equal", "int_type", "list_type",
    "literal_error", "missing", "model_type", "string_pattern_mismatch", "string_type", "value_error",
}
_SECRET_NAME = (
    r"(?:(?:serpapi[-_ ])?api[-_ ]?key|(?:access[-_ ]?|refresh[-_ ]?)?token|password|authorization|secret|key)"
)
_SECRET_QUERY = re.compile(r"([?&#])([^=#?&\s]+)=([^&#\s]*)")
_SECRET_ASSIGNMENT = re.compile(
    rf"(?i)(\b{_SECRET_NAME}[\"']?\s*[:=]\s*)(?:\"[^\"]*\"|'[^']*'|[^\s&,;]+)"
)
_URL_USERINFO = re.compile(r"(https?://)[^/?#\s]+@", re.IGNORECASE)
_AUTH_TOKEN = re.compile(r"\b(Bearer|Basic)\s+[^\s,;]+", re.IGNORECASE)
_HTML_PAGE = re.compile(r"<!doctype\s+html\b|<html(?:\s|>)", re.IGNORECASE)


class _StopAtBoundary(Exception):
    """The preceding stage was validated by Orchestrator."""


class _NotConnected(Exception):
    """The v0.2 module or its expected callable is absent."""


class _MissingSearchKey(Exception):
    """Only checked once an actual search callable is available."""


class _LiveParser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "Invalid live runner arguments. Use --help.\n")


def _load(stage):
    path = MODULES[stage]
    try:
        module = import_module(path)
    except ModuleNotFoundError as exc:
        if exc.name and (path == exc.name or path.startswith(exc.name + ".")):
            raise _NotConnected from None
        raise
    function = getattr(module, f"run_{stage}", None)
    if not callable(function) or function is orchestrator._not_connected:
        raise _NotConnected
    return function


def _counts(items, field):
    return dict(Counter("pending" if value is None else value.value
                        for value in (getattr(item, field) for item in items)))


def _output(stage, response):
    if stage == "search":
        return {"queries": _counts(response.queries, "status"), "discovered_sources": len(response.results)}
    if stage == "exploration":
        return {
            "documents": len(response.documents), "navigation": _counts(response.navigation_history, "status"),
            "visited_pages": len(set(response.attempted_source_ids)), "limit_reached": response.limit_reached,
        }
    if stage == "profiling":
        exposure_counts = Counter(
            source_id for exposure in response.exposures
            for source_id in {source.source_id for source in exposure.sources}
        )
        return {
            "sources": _counts(response.sources, "processing_status"),
            "identity_decisions": _counts(response.sources, "identity_status"),
            "document_statuses": [
                {"document_number": number, "processing_status": source.processing_status.value,
                 "identity_status": source.identity_status.value if source.identity_status else None,
                 "exposure_count": exposure_counts[source.source_id]}
                for number, source in enumerate(response.sources, 1)
            ],
            "exposures": _counts(response.exposures, "type"),
        }
    return {
        "has_profile": response.personal_profile is not None,
        "graph_nodes": len(response.relationship_graph.nodes), "graph_edges": len(response.relationship_graph.edges),
        "scenarios": len(response.phishing_risk_scenarios), "recommendations": len(response.security_recommendations),
    }


def _report_completed(stage, response, elapsed):
    return {
        "status": response.status.value, "elapsed_ms": elapsed, "output": _output(stage, response),
        "errors": [
            {"code": error.code if error.code in ERROR_CODES else "MODULE_ERROR", "retryable": error.retryable}
            for error in response.errors
        ],
    }


def _diagnostic(error, phase):
    """Keep exception types and metadata on a fixed allowlist."""
    if isinstance(error, LivePolicyError):
        reason = error.reason if isinstance(error.reason, PolicyReason) else PolicyReason.POLICY
        return {"phase": phase, "code": reason.value}
    if isinstance(error, ValidationError):
        kinds = Counter(
            item["type"] if item["type"] in _VALIDATION_TYPES else "other"
            for item in error.errors(include_input=False, include_context=False, include_url=False)
        )
        return {"phase": phase, "code": "contract_validation", "validation_errors": dict(kinds)}
    if isinstance(error, ImportError):
        code = "module_import_error"
    elif isinstance(error, HTTPError) and type(error.code) is int and 100 <= error.code <= 599:
        return {"phase": phase, "code": "http_error", "http_status": error.code}
    elif isinstance(error, TimeoutError) or (isinstance(error, URLError) and isinstance(error.reason, TimeoutError)):
        code = "network_timeout"
    elif isinstance(error, URLError):
        code = "network_error"
    elif phase == "analysis_input_validation" and isinstance(error, ValueError):
        code = "analysis_input_mismatch"
    elif phase == "reference_validation" and isinstance(error, ValueError):
        code = "invalid_reference"
    else:
        code = "unexpected_error"
    return {"phase": phase, "code": code}


def _redact_details(data, secrets, original_html):
    if isinstance(data, dict):
        return {key: _redact_details(value, secrets, original_html) for key, value in data.items()}
    if isinstance(data, list):
        return [_redact_details(value, secrets, original_html) for value in data]
    if isinstance(data, str):
        if _HTML_PAGE.search(data):
            return "[HTML omitted]"
        for html in original_html:
            data = data.replace(html, "[HTML omitted]")
        for secret in secrets:
            data = data.replace(secret, "[REDACTED]")
        data = _URL_USERINFO.sub(r"\1[REDACTED]@", data)
        data = _AUTH_TOKEN.sub(r"\1 [REDACTED]", data)
        data = _SECRET_QUERY.sub(
            lambda match: f"{match[1]}{match[2]}=[REDACTED]"
            if re.fullmatch(_SECRET_NAME, unquote_plus(match[2]), re.IGNORECASE) else match[0],
            data,
        )
        return _SECRET_ASSIGNMENT.sub(r"\1[REDACTED]", data)
    return data


def _test_seed_response(request, url):
    """Adapt an operator's test seed to the existing Search/Explorer contract."""
    return SearchResponse(
        schema_version=request.schema_version, request_id=request.request_id,
        status="success", searched_at=datetime.now(timezone.utc),
        queries=[{"query_id": "q_test_seed", "provider": "manual_test_seed",
                  "text": "Operator-provided test seed", "status": "success", "input_fields": []}],
        results=[{"source_id": "src_test_seed", "url": url, "normalized_url": url, "rank": 1,
                  "relevance": {"status": "uncertain"},
                  "discovered_by": [{"query_id": "q_test_seed"}]}],
    )


def _run(subject, until, transport, *, robots_approved=False, details=False,
         identity_diagnostics_only=False, organization_aliases=(), inspect_documents=None,
         test_seed_url=None, structure_documents=(), rule_only=False, extraction_diagnostics=False):
    selected = STAGES[:STAGES.index(until) + 1]
    if test_seed_url is not None:
        selected = selected[1:]
    reports = {
        stage: {"status": "not_started" if stage in selected else "out_of_scope", "elapsed_ms": None}
        for stage in STAGES
    }
    if test_seed_url is not None:
        reports["search"]["status"] = "skipped"
    responses = {}
    validated = set()
    returned = set()
    problem_stage = None
    final = None
    outcome = "completed"
    exit_code = 0
    phase = "runner_setup"
    profiling_exposures = ()
    analysis_handoff = None

    profiling_diagnostics = {}

    def record_profiling(diagnostics):
        if diagnostics.extraction_validation is not None:
            profiling_diagnostics["extraction_validation"] = diagnostics.extraction_validation
        document_numbers = {sid: number for number, sid in enumerate(diagnostics.document_identity, 1)}
        profiling_diagnostics.update(
            identity=dict(diagnostics.identity), omitted=dict(diagnostics.omitted),
            llm_calls=dict(diagnostics.calls), llm_ms=diagnostics.llm_ms,
            llm_tokens=diagnostics.tokens, candidates=diagnostics.candidate_count,
            validated_candidates=diagnostics.validated_count,
            contributions={key: diagnostics.contributions[key] for key in (
                "llm_confirmed_regions", "rule_exposures", "llm_extraction_candidates",
                "llm_validated_candidates", "llm_added_unique_exposures",
            )},
            identity_documents=[
                {"document_number": number, "name_present": trace.discovery.name_present,
                 "target_anchors": trace.discovery.target_anchors,
                 "candidate_regions": trace.candidate_regions, "review_units": trace.review_units,
                 "reasons": dict(trace.reasons),
                 "affiliation": dict(trace.affiliation),
                 "proof_validation": dict(trace.proof_validation),
                 "structure": {
                     "name_units": trace.discovery.name_units,
                     "discovered_regions": trace.discovered_regions,
                     "unmatched_regions": trace.discovered_regions - trace.candidate_regions,
                     "unmatched_region_origins": dict(trace.unmatched_region_origins),
                     "incoming_candidate_anchors": trace.incoming_anchors,
                     "linked_alias_applied": trace.linked_alias_applied,
                     "linked_alias_matched": trace.linked_alias_matched,
                     "linked_candidate_anchors": trace.linked_candidate_anchors,
                     "linked_bilingual_anchors": trace.linked_bilingual_anchors,
                     "linked_review_sources": trace.linked_review_sources,
                     "name_layouts": [
                         {"text_tags": text_tags, "block_path": path, "joined_inline": joined,
                          "has_name_link": linked, "bilingual_display": bilingual,
                          "decision": decision, "count": count}
                         for (text_tags, path, joined, linked, bilingual, decision), count
                         in trace.discovery.layouts.items()
                     ],
                     "region_events": dict(trace.discovery.region_events),
                     "links_to_documents": [
                         {"document_number": document_numbers[sid], "links": count,
                          "named_links": trace.named_document_links[sid]}
                         for sid, count in trace.document_links.items()
                     ],
                 }}
                for number, trace in enumerate(diagnostics.document_identity.values(), 1)
            ],
        )

    def boundary(stage):
        def call(request):
            nonlocal problem_stage, phase, analysis_handoff
            # Reaching this callable means existing response and cross-stage
            # validation for all preceding calls has already completed.
            validated.update(responses)
            if stage == "search" and test_seed_url is not None:
                problem_stage = stage
                return _test_seed_response(request, test_seed_url)
            if stage not in selected:
                raise _StopAtBoundary
            problem_stage = stage
            if stage == "analysis":
                phase = "analysis_input_validation"
                matches = tuple(request.exposures) == profiling_exposures
                analysis_handoff = {"exposures_match": matches, "exposure_count": len(request.exposures)}
                if not matches:
                    raise ValueError("Analysis input does not match the Profiling response")
            phase = "module_load"
            function = _load(stage)
            if stage == "search" and not os.environ.get("SERPAPI_API_KEY", "").strip():
                raise _MissingSearchKey
            transport.stage = stage
            start = perf_counter()
            phase = "module_execution"
            try:
                approval = (
                    approved_exploration(
                        transport.scope, robots_approved=robots_approved,
                        network=transport.network(), observer=transport.record_exploration,
                    )
                    if stage == "exploration" else nullcontext()
                )
                if stage == "profiling":
                    from dfsa.modules.profiling.pipeline_v2 import (
                        approved_profiling, local_identity_diagnostics, profiling_site_scope, verified_organization_aliases,
                    )

                    if identity_diagnostics_only:
                        approval = local_identity_diagnostics(
                            record_profiling, inspect_documents=inspect_documents,
                            structure_documents=structure_documents,
                        )
                    elif not rule_only:
                        approval = approved_profiling(
                            transport=GatewayTransport(transport), runner=loop.run, observer=record_profiling,
                            extraction_diagnostics=extraction_diagnostics,
                        )
                with ExitStack() as contexts:
                    contexts.enter_context(approval)
                    if stage == "profiling":
                        if transport.scope is not None:
                            contexts.enter_context(profiling_site_scope(transport.scope))
                        contexts.enter_context(verified_organization_aliases(organization_aliases))
                        if rule_only:
                            # Reuse the loop opened before the network guard on Windows.
                            # Carry B's request-local evidence into the coroutine.
                            contexts.enter_context(patch.object(
                                asyncio, "run", lambda coro: loop.run(coro, context=copy_context()),
                            ))
                    response = function(request)
                returned.add(stage)
                phase = "response_validation"
                return response
            finally:
                transport.stage = None
                reports[stage]["elapsed_ms"] = (perf_counter() - start) * 1000
        return call

    call_stage = orchestrator._call

    def observe(module, request, model):
        nonlocal phase, profiling_exposures
        response, elapsed = call_stage(module, request, model)
        if isinstance(response, ExplorationResult) and any(
            not transport.scope.contains(document.original_url)
            or not transport.scope.contains(document.final_url) for document in response.documents
        ):
            raise LivePolicyError("An acquired document is outside the approved scope", PolicyReason.PAGE_SCOPE)
        if isinstance(response, ProfilingResponse) and "analysis" in selected:
            profiling_exposures = tuple(exposure.model_copy(deep=True) for exposure in response.exposures)
        responses[problem_stage] = (response, elapsed)
        phase = "reference_validation"
        return response, elapsed

    start = perf_counter()
    previous_log_level = logging.root.manager.disable
    try:
        logging.disable(sys.maxsize)
        needs_loop = "profiling" in selected and not identity_diagnostics_only
        with (_new_async_runner() if needs_loop else nullcontext()) as loop:
            if loop is not None:
                # Windows creates its wakeup socket when initializing the loop.
                loop.get_loop()
            with open(os.devnull, "w", encoding="utf-8") as discarded, \
                    redirect_stdout(discarded), redirect_stderr(discarded), transport.install(), \
                    patch.multiple(orchestrator, _call=observe,
                                   **{f"run_{stage}": boundary(stage) for stage in STAGES}):
                final = orchestrator.run_pipeline(subject)
        validated.update(responses)
        if final.status.value != "success":
            outcome = final.status.value
            exit_code = 1
        elif getattr(final.stages, until) == StageStatus.NOT_STARTED:
            outcome = "no_input_for_next_stage"
    except _StopAtBoundary:
        outcome = "reached_requested_stage"
    except _NotConnected:
        reports[problem_stage]["status"] = "not_connected"
        outcome, exit_code = "not_connected", 2
    except _MissingSearchKey:
        reports[problem_stage]["status"] = "missing_search_key"
        outcome, exit_code = "missing_search_key", 2
    except LivePolicyError as exc:
        if problem_stage is not None:
            reports[problem_stage]["status"] = "policy_blocked"
            reports[problem_stage]["diagnostic"] = _diagnostic(exc, phase)
        outcome, exit_code = "policy_blocked", 1
    except Exception as exc:
        if problem_stage is not None:
            reports[problem_stage]["status"] = "invalid_response" if problem_stage in returned else "execution_error"
            reports[problem_stage]["diagnostic"] = _diagnostic(exc, phase)
        outcome, exit_code = "execution_error", 1
    finally:
        logging.disable(previous_log_level)

    keys = [os.getenv(name, "").strip() for name in ("SERPAPI_API_KEY", "DFSA_LLM_API_KEY")] if details else []
    secrets = sorted({value for key in keys for value in (key, quote(key, safe=""), quote_plus(key))}
                     - {""}, key=len, reverse=True)
    original_html = (
        tuple(document.html_text for document in responses["exploration"][0].documents if document.html_text)
        if details and "exploration" in validated else ()
    )
    for stage in selected:
        if stage in validated:
            response, elapsed = responses[stage]
            if final is not None:
                elapsed = getattr(final.execution_time, f"{stage}_ms")
            reports[stage] = _report_completed(stage, response, elapsed)
            if stage == "profiling" and profiling_diagnostics:
                reports[stage]["output"]["diagnostics"] = profiling_diagnostics
            if details:
                payload = response.model_dump(mode="json", include=_DETAIL_FIELDS[stage])
                if stage == "exploration":
                    payload["document_summaries"] = [
                        {
                            "source_id": document.source_id,
                            "original_url": document.original_url,
                            "final_url": document.final_url,
                            "title": document.title,
                            "encoding": document.encoding,
                            "text_count": len(document.texts),
                            "link_count": len(document.links),
                        }
                        for document in response.documents
                    ]
                reports[stage]["details"] = _redact_details(payload, secrets, original_html)
            if response.errors or response.status.value != "success":
                exit_code = exit_code or 1

    report = {
        "until": until, "outcome": outcome, "stage": problem_stage if outcome in {
            "not_connected", "missing_search_key", "policy_blocked", "execution_error",
        } else None,
        "pipeline_status": final.status.value if final is not None and test_seed_url is None else None,
        "elapsed_ms": (perf_counter() - start) * 1000,
        "stages": reports,
        "search_requests": transport.search_requests, "html_requests": transport.html_requests,
        "robots_requests": transport.robots_requests,
    }
    if test_seed_url is not None:
        report.update(mode="analysis_test_seed" if until == "analysis" else "profiling_test_seed",
                      seed_count=1, st6_integration=False)
    if rule_only:
        report["profiling_mode"] = "rule_only"
    if analysis_handoff is not None:
        report["analysis_handoff"] = analysis_handoff
    if outcome == "not_connected":
        report["expected_callable"] = f"{MODULES[problem_stage]}.run_{problem_stage}"
    return report, exit_code


def _interactive_terminal():
    return sys.stdin.isatty() and sys.stdout.isatty()


def main(argv=None):
    parser = _LiveParser(description=__doc__)
    parser.add_argument("--until", choices=STAGES, required=True)
    parser.add_argument("--live", action="store_true", help="Explicitly enable live execution")
    parser.add_argument("--consent-confirmed", action="store_true", help="Confirm target consent")
    parser.add_argument("--scope-approved", action="store_true", help="Confirm approval of site and providers")
    parser.add_argument("--site-url", help="Approved HTTPS page or subtree, required for Explorer and later")
    parser.add_argument("--test-seed-url", help="Operator-approved start URL for Profiling or Analysis without Search")
    parser.add_argument("--robots-approved", action="store_true", help="Confirm same-host robots.txt approval")
    parser.add_argument("--gateway-approved", action="store_true", help="Confirm reviewed Gateway transfer and retention")
    parser.add_argument("--rule-only", action="store_true", help="Run Profiling without Gateway access")
    parser.add_argument("--extraction-diagnostics", action="store_true",
                        help="Report Hybrid candidate validation codes without values or source quotes")
    parser.add_argument("--identity-diagnostics-only", action="store_true",
                        help="Run local Identity preflight with safe counts and no Gateway calls")
    parser.add_argument("--identity-inspect-documents", type=int, nargs="+", metavar="NUMBER",
                        help="Inspect up to three preflight document numbers in a local terminal")
    parser.add_argument("--identity-inspect-structure", type=int, nargs="+", metavar="NUMBER",
                        help="Include safe structure diagnostics for up to three preflight document numbers")
    parser.add_argument("--details", action="store_true", help="Show sensitive stage output in a local terminal")
    args = parser.parse_args(argv)
    if not (args.live and args.consent_confirmed and args.scope_approved):
        print("Live execution requires --live, --consent-confirmed and --scope-approved.")
        return 2
    if args.until != "search" and not args.robots_approved:
        print("Explorer requires approval for same-host /robots.txt and --robots-approved.")
        return 2
    if args.rule_only and (args.until not in {"profiling", "analysis"}
                           or args.gateway_approved or args.identity_diagnostics_only):
        print("--rule-only requires --until profiling or analysis, with Gateway and Identity preflight disabled.")
        return 2
    if args.test_seed_url is not None and (
        args.until not in {"profiling", "analysis"} or args.identity_inspect_documents
    ):
        print("--test-seed-url requires --until profiling or analysis without focused document inspection.")
        return 2
    if args.test_seed_url is not None and args.details and (args.until != "analysis" or not args.gateway_approved):
        print("Seeded detailed output requires --until analysis and --gateway-approved.")
        return 2
    if args.identity_diagnostics_only and (args.until != "profiling" or args.details or args.gateway_approved):
        print("Identity diagnostics require --until profiling with summary output and Gateway disabled.")
        return 2
    if args.extraction_diagnostics and (args.until not in {"profiling", "analysis"}
                                        or args.rule_only or args.identity_diagnostics_only or args.details):
        print("Extraction diagnostics require Hybrid Profiling or Analysis with summary output.")
        return 2
    numbers = args.identity_inspect_documents
    if numbers and (
        not args.identity_diagnostics_only or not _interactive_terminal()
        or len(numbers) > 3 or len(numbers) != len(set(numbers)) or any(number < 1 for number in numbers)
    ):
        print("Focused Identity inspection requires Gateway-free preflight, an interactive terminal and 1 to 3 distinct positive document numbers.")
        return 2
    structure_numbers = args.identity_inspect_structure or ()
    if structure_numbers and (
        not args.identity_diagnostics_only or numbers
        or len(structure_numbers) > 3 or len(structure_numbers) != len(set(structure_numbers))
        or any(number < 1 for number in structure_numbers)
    ):
        print("Structure inspection requires Gateway-free preflight and 1 to 3 distinct positive document numbers.")
        return 2
    if args.until in {"profiling", "analysis"} and not (args.identity_diagnostics_only or args.rule_only):
        if not args.gateway_approved or not os.getenv("DFSA_LLM_API_KEY", "").strip():
            print("Profiling requires --gateway-approved and a configured DFSA_LLM_API_KEY.")
            return 2
    if args.details and not _interactive_terminal():
        print("Detailed output requires a local terminal. Summary output is available without --details.")
        return 2
    try:
        scope = SiteScope(args.site_url) if args.site_url else None
        if scope is None and args.until != "search":
            raise LivePolicyError("Explorer requires an approved HTTPS site")
        subject = Subject.model_validate_json(os.environ["DFSA_V02_LIVE_SUBJECT_JSON"])
        organization_aliases = json.loads(os.environ.get("DFSA_V02_VERIFIED_ORGANIZATION_ALIASES_JSON", "[]"))
        if not isinstance(organization_aliases, list) or any(
            not isinstance(alias, str) or not alias.strip() for alias in organization_aliases
        ):
            raise ValueError("Invalid organization aliases")
    except (KeyError, ValueError, LivePolicyError):
        print("Invalid live configuration. Set the subject environment variable and approved HTTPS scope.")
        return 2
    test_seed_url = None
    if args.test_seed_url is not None:
        try:
            test_seed_url = scope.prepare(args.test_seed_url)
        except FetchProblem:
            print("The test seed must be an HTTPS URL inside the approved site scope.")
            return 2

    inspected = []
    inspect_documents = None
    if numbers:
        from live_identity_inspection import inspect_identity_documents

        inspect_documents = partial(
            inspect_identity_documents, inspected, frozenset(numbers), subject.name,
            tuple(os.getenv(key, "") for key in ("SERPAPI_API_KEY", "DFSA_LLM_API_KEY")),
        )
    elif structure_numbers:
        from live_identity_inspection import inspect_identity_structure

        inspect_documents = partial(inspect_identity_structure, inspected, frozenset(structure_numbers))

    report, exit_code = _run(
        subject, args.until, LiveTransport(scope, gateway_approved=args.gateway_approved),
        robots_approved=args.robots_approved, details=args.details,
        identity_diagnostics_only=args.identity_diagnostics_only, organization_aliases=organization_aliases,
        inspect_documents=inspect_documents,
        test_seed_url=test_seed_url,
        structure_documents=structure_numbers,
        rule_only=args.rule_only,
        extraction_diagnostics=args.extraction_diagnostics,
    )
    if structure_numbers and (output := report["stages"]["profiling"].get("output")):
        output["diagnostics"]["structure_inspection"] = inspected
    print(json.dumps(report, ensure_ascii=not args.details, indent=2 if args.details else None))
    if numbers and exit_code == 0:
        print("Local Identity inspection")
        print(json.dumps(inspected, ensure_ascii=False, indent=2))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())

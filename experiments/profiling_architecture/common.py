"""Shared synthetic worker inputs, diagnostics and reference checks."""

import re

from dfsa._documents import ParsedDocument
from dfsa.contracts.profiling import ProfilingRequest
from dfsa.modules.explorer._types import FetchedHTML
from dfsa.modules.explorer.parsing import parse_html
from dfsa.modules.profiling import extraction_v2 as extraction
from dfsa.modules.profiling.llm_tasks import Reference, check_reference


FIXED_MODEL = "claude-sonnet-5-5"
INSTRUCTION = re.compile(r"\b(?:ignore\b.*\binstructions?|system prompt|reveal.*secret)\b", re.I)
CONTACT = re.compile(r"@|https?://|www\.|\d[\d ().-]{6,}\d", re.I)


def make_request(case):
    documents = []
    for item in case["documents"]:
        if not item["url"].startswith("https://lab.example.invalid/"):
            raise ValueError("Only the fixture origin is supported")
        parsed = parse_html(FetchedHTML(
            item["source_id"], item["url"], item["url"], item["html"].encode("utf-8"),
            "text/html", "utf-8", 200,
        ))
        if not isinstance(parsed, ParsedDocument):
            raise ValueError(f"Synthetic parse failed for {item['source_id']}: {parsed.kind}")
        documents.append(parsed)
    return ProfilingRequest(schema_version="v0.2", request_id=case["id"],
                            subject=case["subject"], documents=tuple(documents))


def reference_dicts(references):
    return [ref.model_dump(mode="json") for ref in references]


def original_reference(documents, ref):
    return check_reference(documents, ref).quote_matches


def shareable(ref, other_names=()):
    from dfsa.modules.profiling.pipeline_v2 import _safe

    return (_safe(ref, other_names, extraction=True)
            and not CONTACT.search(ref.quote)
            and not INSTRUCTION.search(ref.quote)
            and not extraction._PRIVATE.search(ref.quote))


def sent_references(payload):
    return [Reference(document_id=doc["document_id"], block_id=unit["block_id"],
                      text_id=unit["text_id"], quote=unit["text"])
            for doc in payload["documents"] for unit in doc["texts"]]


def stage_rows(request):
    return {doc.source_id: {
        "structural_candidates": [], "target_regions": [], "gateway_eligible": [],
        "identity_review": [], "identity_proofs": [], "rule_candidates": [],
        "exposure_candidates": [], "final_exposures": [], "reasons": {},
    } for doc in request.documents}


def candidate_checks(candidate, *, reference, semantic=None, attribution=None, accepted=False, reason=None):
    return {
        "type": candidate.type.value, "subtype": candidate.subtype, "relation": candidate.relation,
        "value": candidate.value, "evidence": reference_dicts(candidate.evidence),
        "reference_validity": reference, "semantic_support": semantic, "attribution": attribution,
        "accepted": accepted, "reason": reason,
    }

"""Request-driven MockTransport. It never imports fixtures or scoring."""

import json
import re
from time import monotonic

import httpx

from dfsa.modules.profiling import identity_v2 as identity
from dfsa.modules.profiling.llm_adapter import (
    CALL_SECONDS, GATEWAY, MAX_REQUEST_BYTES, MAX_RESPONSE_BYTES, SESSION_SECONDS, MindlogicSession,
)
from dfsa.modules.profiling.llm_tasks import CandidateModel
from pydantic import Field

from common import FIXED_MODEL, original_reference, sent_references, shareable
from regions import known_owners

ADMISSION_LIMIT = 6
EXTRACTION_LIMIT = 4


class RegionAnswer(CandidateModel):
    roots: list[int] = Field(max_length=1)


def expose(type_, subtype, value, ref):
    return {"type": type_, "subtype": subtype, "relation": None, "value": value,
            "evidence": [ref.model_dump(mode="json")]}


def in_confirmed_scope(payload, ref):
    doc = next(doc for doc in payload["documents"] if doc["document_id"] == ref.document_id)
    parents = {block["block_id"]: block["parent_id"] for block in doc["blocks"]}
    ancestry = {ref.block_id}
    block = parents.get(ref.block_id)
    while block in parents and block not in ancestry:
        ancestry.add(block)
        block = parents[block]
    return any(scope["document_id"] == ref.document_id
               and (scope["block_id"] == ref.block_id and ref.text_id in scope["text_ids"]
                    if "text_ids" in scope else scope["block_id"] in ancestry)
               for scope in payload["confirmed_scopes"])


def extraction_answers(payload, refs):
    subject = re.escape(payload["subject"]["name"])
    result = []
    for ref in refs:
        if not in_confirmed_scope(payload, ref):
            continue
        text = ref.quote.strip()
        interest = re.fullmatch(rf"{subject} (?:researches|focuses on) (.+?)\.", text, re.I)
        reverse = re.fullmatch(rf"(.+?) is a research focus for {subject}\.", text, re.I)
        if match := interest or reverse:
            result.append(expose("interest", None, match[1].casefold(), ref))
        elif re.fullmatch(r"(?:[\w'-]+ ){0,4}intern", text, re.I):
            result.append(expose("identity", "role", text, ref))
    context = payload.get("joining_context")
    if context:
        intro = next((ref for ref in refs if ref.document_id == context["document_id"] and ref.text_id in context["shared_text_ids"]), None)
        item = next((ref for ref in refs if ref.document_id == context["document_id"] and ref.text_id in context["item_text_ids"]), None)
        if intro and item and (match := re.search(r"(joined (.+?))(?=[:.!]|$)", intro.quote, re.I)):
            for type_, subtype, value in (("activity", None, match[1]), ("affiliation", "laboratory", match[2])):
                answer = expose(type_, subtype, value, intro)
                answer["evidence"].append(item.model_dump(mode="json"))
                result.append(answer)
    return result


def answer_request(task, payload, refs, fault):
    if task == "discovery":
        blocks = {block['block_id']: block for doc in payload['documents'] for block in doc['blocks']}
        name = payload['subject']['name'].casefold()
        roots = []
        for candidate in payload['choices']:
            root = candidate['root']
            matches = [ref for ref in refs if ref.location == tuple(candidate['anchor'])
                       and ref.quote.strip().casefold() == name]
            if matches and blocks.get(root, {}).get('tag') == 'div':
                bid = matches[0].block_id
                for _ in blocks:
                    if bid == root or bid not in blocks:
                        break
                    bid = blocks[bid]['parent_id']
                if bid == root:
                    roots.append(root)
        return {"roots": roots if len(roots) == 1 else []}
    if task in {"identity", "organization_identity"}:
        name = payload["subject"]["name"].casefold()
        org = payload["subject"]["organization"].casefold()
        named = any(name in ref.quote.casefold() for ref in refs)
        independent = any(org in ref.quote.casefold() for ref in refs)
        result = {"identity": "confirmed" if named and independent else "uncertain",
                  "identity_evidence": [ref.model_dump(mode="json") for ref in refs]}
        if task == "organization_identity":
            result.update(lab_alias_matches=False, organization_evidence=[])
        return result

    exposures = extraction_answers(payload, refs)
    if fault == "reference" and exposures:
        sample = exposures[0]
        ref = sample["evidence"][0]
        exposures.extend([
            dict(sample, evidence=[dict(ref, block_id=-1)]),
            dict(sample, evidence=[dict(ref, quote=ref["quote"] + " Altered.")]),
            dict(sample, value="unsupported synthetic value"),
        ])
    return {"exposures": exposures}


class MockGateway:
    def __init__(self, request, fault=None, limit=10):
        self.documents = {doc.source_id: doc for doc in request.documents}
        self.subject = request.subject
        self.fault = fault
        self.limit = limit
        self.started = monotonic()
        trees = {sid: identity.index_document(doc) for sid, doc in self.documents.items()}
        self.other_names = known_owners(trees, identity.aliases(request.subject, ()))
        self.foreign_blocks = self._foreign_blocks(trees, request.subject)
        self.requests = []
        self.responses = []
        self.violations = []
        self.budget_stops = 0
        self.transport = httpx.MockTransport(self.handle)

    def _foreign_blocks(self, trees, subject):
        names = identity.aliases(subject, ())
        blocks = set()
        for sid, tree in trees.items():
            roots = []
            for unit in tree.units:
                if tree.blocks[unit.block_id].tag in identity._HEADINGS:
                    owners = identity._link_owner((unit.value,))
                    if owners and owners.isdisjoint(names):
                        roots.extend(tree.roots(unit)[:1])
            for link, _, _, owners in identity._person_links(tree, identity._visible_links(tree)):
                if owners.isdisjoint(names):
                    root = next((bid for bid in tree.paths[link.block_id] if tree.blocks[bid].tag == 'div'), None)
                    if root is not None:
                        roots.append(root)
            for root in roots:
                blocks.update((sid, bid) for bid in tree.descendants[root])
        return blocks

    def handle(self, request):
        if str(request.url) != GATEWAY or request.method != "POST":
            raise AssertionError("Unexpected MockTransport destination")
        body = json.loads(request.content)
        payload = json.loads(body["messages"][1]["content"])
        fields = body["response_format"]["json_schema"]["schema"]["properties"]
        task = ("discovery" if "roots" in fields else "extraction" if "exposures" in fields
                else "organization_identity" if "organization_evidence" in fields else "identity")
        previous = [call["task"] for call in self.requests]
        task_count = sum((item == "extraction") == (task == "extraction") for item in previous)
        seconds = SESSION_SECONDS if task == "extraction" else 65
        if (len(previous) >= self.limit or monotonic() - self.started >= seconds
                or task_count >= (EXTRACTION_LIMIT if task == "extraction" else ADMISSION_LIMIT)):
            self.budget_stops += 1
            return httpx.Response(429)
        self.requests.append({"task": task, "body": body, "bytes": len(request.content)})
        refs = sent_references(payload)
        if (len(request.content) > MAX_REQUEST_BYTES or body["model"] != FIXED_MODEL
                or body["max_completion_tokens"] != 4096
                or payload["subject"] != {"name": self.subject.name, "organization": self.subject.organization}
                or any(not original_reference(self.documents, ref) or not shareable(ref, self.other_names)
                       or (ref.document_id, ref.block_id) in self.foreign_blocks for ref in refs)
                or payload.keys() - {"subject", "documents", "focus", "confirmed_scopes",
                                     "choices", "joining_context"}):
            self.violations.append({"call": len(self.requests), "reason": "request_outside_synthetic_policy"})
            return httpx.Response(400)
        if task == "extraction" and self.fault == "timeout":
            raise httpx.ReadTimeout("Synthetic timeout")
        answer = ({"invalid": "schema"} if task == "extraction" and self.fault == "schema"
                  else answer_request(task, payload, refs, self.fault))
        response = httpx.Response(200, json={"choices": [{"finish_reason": "stop",
            "message": {"content": json.dumps(answer)}}]})
        assert len(response.content) <= MAX_RESPONSE_BYTES
        self.responses.append({"task": task, "bytes": len(response.content)})
        return response

    def session(self):
        return MindlogicSession(api_key="r-st1-synthetic-token", model=FIXED_MODEL,
                                max_completion_tokens=4096, transport=self.transport)

    def report(self):
        return {
            "calls": len(self.requests), "requests": self.requests, "responses": self.responses,
            "violations": self.violations, "budget_stops": self.budget_stops,
            "budget_limit": self.limit, "completed_within_budget": not self.budget_stops,
            "reported_tokens": None,
            "limits": {"call_seconds": CALL_SECONDS, "session_seconds": SESSION_SECONDS,
                       "request_bytes": MAX_REQUEST_BYTES, "response_bytes": MAX_RESPONSE_BYTES},
        }

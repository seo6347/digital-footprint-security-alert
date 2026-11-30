
"""Produce and validate request-local Exposure evidence in confirmed regions."""

import re
from dataclasses import dataclass
from urllib.parse import urlsplit

from dfsa.contracts.common import ExposureType
from dfsa.contracts.profiling import Exposure, ExposureSource

from ._structure import _normalize
from .identity_v2 import _LAB_LABELS, _ORG_LABELS, _PERSON_STATEMENT, references
from .llm_tasks import Reference, check_reference, normalize_value, valid_email_value

_LABELS = {
    "name": ("identity", "name"), "이름": ("identity", "name"), "성명": ("identity", "name"),
    "role": ("identity", "role"), "title": ("identity", "role"), "직책": ("identity", "role"),
    "email": ("contact", "email"), "e-mail": ("contact", "email"), "이메일": ("contact", "email"),
    "전자 우편": ("contact", "email"),
    **dict.fromkeys(_ORG_LABELS, ("affiliation", "university")),
    **dict.fromkeys(_LAB_LABELS, ("affiliation", "laboratory")),
    "advisor": ("relationship", "advisor"), "지도교수": ("relationship", "advisor"),
    "supervisor": ("relationship", "advisor"),
    "publication": ("activity", None), "paper": ("activity", None),
    "activity": ("activity", None), "project": ("activity", None), "프로젝트": ("activity", None),
    "research interests": ("interest", None), "research interest": ("interest", None),
    "research areas": ("interest", None), "연구 관심 분야": ("interest", None),
    "github": ("account", None), "github account": ("account", None),
    "project period": ("temporal", None), "education period": ("temporal", None),
    "employment period": ("temporal", None), "기간": ("temporal", None),
}
_NARRATIVE = (
    (r"presented|published|participated in|worked on", "activity"),
    (r"studies|researches|is interested in", "interest"),
)
_PERIOD = re.compile(r"(?:19|20)\d{2}(?:[-/.]\d{1,2})?(?:\s*(?:[-–~]|to)\s*(?:(?:19|20)\d{2}(?:[-/.]\d{1,2})?|present))?", re.I)
_HANDLE = re.compile(r"@?[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?")
_GENERIC = {"none", "unknown", "n/a", "-", "없음", "미정"}


@dataclass(frozen=True)
class Fact:
    type: str
    subtype: str | None
    relation: str | None
    value: str
    evidence: tuple[Reference, ...]

    @property
    def key(self):
        return self.type, self.subtype or "", self.value, self.relation or ""


def _value(raw, subtype, quotes):
    value = normalize_value(raw, subtype, quotes)
    if subtype == "email" and not valid_email_value(value):
        value = normalize_value(raw, subtype, quotes, sentence_period=True)
        return value if valid_email_value(value) else ""
    if subtype == "role" and re.fullmatch(r"[A-Za-z]+(?: [A-Za-z]+)+[.]", value):
        return normalize_value(value, subtype, quotes, sentence_period=True)
    return value


def _fact(doc, type_, subtype, raw, indices):
    refs = references(doc, indices)
    if any(not check_reference({doc.source_id: doc}, ref).quote_matches for ref in refs):
        return None
    value = _value(raw, subtype, tuple(ref.quote for ref in refs))
    # A public quote must contain the displayed value in one original unit.
    evidence = tuple(ref for ref in refs if value and value in ref.quote)
    if not evidence or _normalize(value) in _GENERIC:
        return None
    if subtype != "email" and "@" in value and type_ != "account":
        return None
    if type_ == "account" and not _HANDLE.fullmatch(value):
        return None
    if type_ == "temporal" and not _PERIOD.fullmatch(value):
        return None
    return Fact(type_, subtype, "advisor" if subtype == "advisor" else None, value, evidence)


def _account_link_matches(doc, field):
    links = [link for link in doc.links if set(link.text_indices) & set(field.indices)]
    if not links:
        return True  # A platform-labeled visible handle is explicit by itself.
    try:
        return all(
            (parts := urlsplit(link.href)).scheme == "https"
            and parts.netloc.casefold() in {"github.com", "www.github.com"}
            and not parts.query and not parts.fragment
            and parts.path.rstrip("/") == f"/{field.value.removeprefix('@')}"
            for link in links
        )
    except ValueError:
        return False


def statements(doc, region):
    """Supported evidence grammar. Prose is eligible for validated LLM proposals."""
    email_values = {field.value.rstrip(".").casefold() for field in region.fields
                    if _LABELS.get(field.label) == ("contact", "email")}
    for field in region.fields:
        if taxonomy := _LABELS.get(field.label):
            if taxonomy == ("contact", "email") and len(email_values) != 1:
                continue
            if taxonomy[0] == "account" and not _account_link_matches(doc, field):
                continue
            if fact := _fact(doc, *taxonomy, field.value, field.indices):
                yield fact, True
            continue
        if field.label:
            continue
        if field.indices == region.anchor_indices and _normalize(field.value) == region.name:
            if fact := _fact(doc, "identity", "name", field.value, field.indices):
                yield fact, True
        raw = field.value
        if (match := _PERSON_STATEMENT.fullmatch(raw)) and _normalize(match[1]) == region.name:
            subtype = ("laboratory" if re.search(r"\b(?:lab|laboratory)\b|연구실$", match[2], re.I)
                       else "university")
            if fact := _fact(doc, "affiliation", subtype, match[2], field.indices):
                yield fact, False
        for verbs, type_ in _NARRATIVE:
            match = re.fullmatch(rf"(.+?) (?:{verbs}) (.+?)[.]?", raw, re.I)
            if match and _normalize(match[1]) == region.name:
                if fact := _fact(doc, type_, None, match[2], field.indices):
                    yield fact, False


def validate_candidate(candidate, documents, allowed, facts):
    refs = candidate.evidence
    if any(not check_reference(documents, ref).quote_matches for ref in refs):
        return None, "invalid_reference"
    cited = {ref.location for ref in refs}
    if not cited <= allowed:
        return None, "outside_confirmed_scope"
    subtype = "advisor" if candidate.type == ExposureType.RELATIONSHIP and candidate.relation == "advisor" else candidate.subtype
    value = _value(candidate.value, subtype, tuple(ref.quote for ref in refs))
    key = candidate.type.value, subtype or "", value, candidate.relation or ""
    matches = []
    for fact in facts:
        supporting = tuple(ref for ref in fact.evidence if ref.location in cited)
        if fact.key == key and supporting:
            matches.append(Fact(fact.type, fact.subtype, fact.relation, fact.value, supporting))
    if not matches:
        return None, "unsupported_statement"
    # Additional citations can corroborate attribution but cannot invent a value.
    return matches, None


def build_exposures(facts):
    groups = {}
    for fact in facts:
        pairs = groups.setdefault(fact.key, set())
        pairs.update((ref.document_id, ref.quote) for ref in fact.evidence)
    result = []
    for number, key in enumerate(sorted(groups), 1):
        type_, subtype, value, relation = key
        sources = [
            ExposureSource(source_id=source, evidence=quote)
            for source, quote in sorted(groups[key])
        ]
        result.append(Exposure(exposure_id=f"exp_{number:03d}", type=type_, subtype=subtype or None,
                               value=value, relation=relation or None, sources=sources))
    return result

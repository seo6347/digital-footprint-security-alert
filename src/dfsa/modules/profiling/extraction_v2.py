
"""Produce and validate request-local Exposure evidence in confirmed regions."""

import re
from dataclasses import dataclass
from urllib.parse import urlsplit

from dfsa.contracts.common import ExposureType
from dfsa.contracts.profiling import Exposure, ExposureSource

from ._structure import _normalize
from .identity_v2 import _LAB_LABELS, _ORG_LABELS, _PERSON_STATEMENT, organization_subtype, references
from .llm_tasks import Reference, check_reference, normalize_value, valid_email_value

_LABELS = {
    "name": ("identity", "name"), "이름": ("identity", "name"), "성명": ("identity", "name"),
    "role": ("identity", "role"), "title": ("identity", "role"), "직책": ("identity", "role"),
    "email": ("contact", "email"), "e-mail": ("contact", "email"), "이메일": ("contact", "email"),
    "전자 우편": ("contact", "email"),
    "advisor": ("relationship", "advisor"), "지도교수": ("relationship", "advisor"),
    **dict.fromkeys(("academic supervisor", "thesis supervisor", "doctoral supervisor",
                     "논문 지도교수", "박사 지도교수"), ("relationship", "advisor")),
    "publication": ("activity", None), "paper": ("activity", None),
    "activity": ("activity", None), "project": ("activity", None), "프로젝트": ("activity", None),
    "research interests": ("interest", None), "research interest": ("interest", None),
    "research areas": ("interest", None), "연구 관심 분야": ("interest", None),
    "github": ("account", None), "github account": ("account", None),
    "project period": ("temporal", None), "education period": ("temporal", None),
    "employment period": ("temporal", None), "기간": ("temporal", None),
}
# Select subject-owned text without assigning an Exposure type or value.
_OWNED_PROSE = re.compile(
    r"(?P<owner>.+?)(?: (?:presented|published|participated in|worked on|"
    r"studies|researches|is interested in|is affiliated with|is a member of|works at|studies at) .+"
    r"|['’]s (?:research|work) .+|의 (?:주요 )?(?:연구|관심) .+)", re.I,
)
_MIXED_PROSE = re.compile(
    r"\b(?:with|and|by|for|whose|also|alongside|coauthors?|team|office|professor)\b|\bDr\."
    r"|함께|공동|공용|다른 사람|동료|연구팀|연구진|연락처|담당자|에게|및", re.I,
)
_PROSE_EVIDENCE = {
    ExposureType.ACTIVITY: (
        r"(?P<owner>.+?) (?:presented|published|participated in|worked on) (?P<value>.+?)",
    ),
    ExposureType.INTEREST: (
        r"(?P<owner>.+?) (?:studies|researches|is interested in) (?P<value>.+?)",
        r"(?P<owner>.+?)['’]s research (?:centers|focuses) on (?P<value>.+?)",
        r"(?P<owner>.+?)의 (?:주요 )?연구 (?:주제|관심 분야)는 (?P<value>.+?)(?:입니다|이다)",
    ),
}
_QUOTED = {'"': '"', "“": "”", "‘": "’", "「": "」", "『": "』"}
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
    """Generate rule candidates from explicitly labeled fields and the name anchor."""
    email_values = {field.value.rstrip(".").casefold() for field in region.fields
                    if _LABELS.get(field.label) == ("contact", "email")}
    for field in region.fields:
        taxonomy = _LABELS.get(field.label)
        if field.label in _ORG_LABELS | _LAB_LABELS:
            taxonomy = ("affiliation", organization_subtype(field.label, field.value))
        if not taxonomy and field.indices == region.anchor_indices and _normalize(field.value) == region.name:
            taxonomy = ("identity", "name")
        if not taxonomy or (taxonomy == ("contact", "email") and len(email_values) != 1):
            continue
        if taxonomy[0] == "account" and not _account_link_matches(doc, field):
            continue
        if fact := _fact(doc, *taxonomy, field.value, field.indices):
            yield fact


def prose_context(doc, region):
    """Select whole, single-owner text units; keep all original coordinates."""
    for field in region.fields:
        if field.label or len(field.indices) != 1:
            continue
        match = _OWNED_PROSE.fullmatch(field.value)
        if match and _normalize(match["owner"]) == region.name:
            if _MIXED_PROSE.search(field.value[match.end("owner"):]):
                yield None
            else:
                yield references(doc, field.indices)[0]


def _supports(candidate, value, original, owner):
    sentence = original.strip().removesuffix(".")
    if candidate.relation is not None:
        return False
    if candidate.type == ExposureType.AFFILIATION:
        match = _PERSON_STATEMENT.fullmatch(sentence)
        return bool(match and _normalize(match[1]) == owner and match[2] == value
                    and candidate.subtype == organization_subtype("", match[2]))
    if candidate.subtype is not None:
        return False
    for pattern in _PROSE_EVIDENCE.get(candidate.type, ()):
        match = re.fullmatch(pattern, sentence, re.I)
        if match and _normalize(match["owner"]) == owner:
            stated = match["value"]
            if len(stated) > 2 and _QUOTED.get(stated[0]) == stated[-1]:
                stated = stated[1:-1]
            if stated == value and _normalize(stated) not in _GENERIC and not re.match(r"not\b", stated, re.I):
                return True
    return False


def validate_candidate(candidate, documents, owners):
    refs = candidate.evidence
    if any(not check_reference(documents, ref).quote_matches for ref in refs):
        return None, "invalid_reference"
    if any(ref.location not in owners for ref in refs):
        return None, "outside_confirmed_scope"
    value = _value(candidate.value, candidate.subtype, tuple(ref.quote for ref in refs))
    supporting = tuple(ref for ref in refs if _supports(candidate, value, ref.quote, owners[ref.location]))
    if not supporting:
        return None, "unsupported_statement"
    return Fact(candidate.type.value, candidate.subtype, candidate.relation, value, supporting), None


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

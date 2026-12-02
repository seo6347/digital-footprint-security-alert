
"""Produce and validate request-local Exposure evidence in confirmed regions."""

import re
from collections import defaultdict
from dataclasses import dataclass, replace
from urllib.parse import urlsplit

from dfsa.contracts.common import ExposureType
from dfsa.contracts.profiling import Exposure, ExposureSource

from ._provenance import link_has_original_href
from ._structure import _HEADINGS, _normalize
from .identity_v2 import (
    Joining, _LAB_LABELS, _ORG_LABELS, _PERSON_STATEMENT, _TITLE_HEAD, _field, contains_name,
    organization_subtype, references, standalone_profile,
)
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
# Identity keeps the stricter _MIXED_PROSE policy above. Extraction excludes
# actual attribution/contact signals instead of treating generic conjunctions as names.
_SHARED_PROSE = re.compile(
    r"\b(?:alongside|with|coauthors?|coauthored|whose|colleagues?|staff|contact|office|"
    r"address|phone|email|professor)\b|\bDr\.|\b(?:he|she|his|her|their|we|our)\b"
    r"|함께|공동|공용|다른 사람|동료|연구팀|연구진|연락처|담당자|그의|그녀|우리", re.I,
)
_PERSON_REFERENCE = re.compile(
    r"(?i:\bby\s+)[A-Z][a-z]+\s+[A-Z][a-z]+\b|"
    r"(?i:\b(?:and|for)\s+)[A-Z][a-z]+\s+[A-Z][a-z]+(?:['’]s\b|\s+(?i:is|was|has|said)\b)"
)
_FIRST_PERSON = re.compile(
    r"^(?:I\b|My\b|Since\s+\d{4},\s+I\b|저는\s|제\s)|"
    r"^현재 (?![가-힣]{2,}(?:은|는|이|가)\s).+(?:연구하고 있|전공하고 있|관심이 있)습니다[.]?$", re.I,
)
_PROFESSIONAL = re.compile(
    r"\b(?:research\w*|stud\w*|PhD|doctoral|graduate|fellow|engineer|lecturer|"
    r"speciali[sz]\w*|interested|work\w*|develop\w*|publish\w*|present\w*|projects?|enrolled|affiliated|member)\b"
    r"|연구|전공|분야|대학|프로젝트|논문", re.I,
)
_PRIVATE = re.compile(
    r"\b(?:home|born|birth\w*|family|relatives?|children|married|live at|live in|personal)\b"
    r"|주소|거주|가족|출생|생년|주민번호", re.I,
)
_FRAGMENT_VERB = re.compile(
    r"\b(?:is|are|was|were|has|have|says?|said|explains?|teaches?|wrote)\b|합니다|입니다", re.I,
)
_NEGATED = re.compile(
    r"\b(?:not|never|no longer|neither|without|uninterested)\b|n['’]t\b|"
    r"않습니다|않는|아닙니다|아닌|아니다|없습니다|관심 없", re.I,
)
_SECTION_TYPES = {
    "research interests": ExposureType.INTEREST, "research topics": ExposureType.INTEREST,
    "연구 관심 분야": ExposureType.INTEREST, "연구 주제": ExposureType.INTEREST,
    "publications": ExposureType.ACTIVITY, "projects": ExposureType.ACTIVITY,
    "논문": ExposureType.ACTIVITY, "프로젝트": ExposureType.ACTIVITY,
}
_CUES = {
    ExposureType.INTEREST: re.compile(
        r"\b(?:focus(?:es)? on|centers? on|speciali[sz]e in|research(?:es)?|interested in)\s+", re.I,
    ),
    ExposureType.ACTIVITY: re.compile(r"\b(?:published|presented|worked on|participated in|developed)\s+", re.I),
    ExposureType.AFFILIATION: re.compile(
        r"\b(?:enrolled at|studying at|work(?:ing)? at|affiliated with|member of|"
        r"pursuing (?:a )?(?:PhD|doctoral studies) at)\s+", re.I,
    ),
}
_LIST_SEPARATOR = re.compile(r",\s*(?:and\s+)?|\s+(?:and|및)\s+", re.I)
_ROLE = re.compile(
    r"(?:(?:PhD|doctoral|graduate|master['’]s) student|postdoctoral fellow|"
    r"research (?:assistant|fellow|engineer)|software engineer|lecturer)", re.I,
)
_ROLE_MODIFIERS = re.compile(
    r"(?:academic|adjunct|doctoral|graduate|junior|postdoctoral|research|senior|teaching|"
    r"undergrad(?:uate)?|visiting)(?: [a-z]+){0,2} ", re.I,
)
_ROLE_AMBIGUITY = re.compile(
    r"\b(?:and|as|at|by|contact|for|former|future|incoming|of|office|or|other|possible|"
    r"prospective|retired|shared)\b|공용|연락처|담당자", re.I,
)
_ROLE_FIELD_VALUE = re.compile(r"[^\W\d_]+(?:[ &/-][^\W\d_]+){0,7}[.]?")
_INLINE_CLOSERS = r"(?:\s*</(?:span|b|strong|em|i|small|label|code|mark)\s*>)*"
_AFTER_NAME_LINK = re.compile(rf"{_INLINE_CLOSERS}\s*</a\s*>{_INLINE_CLOSERS}\s*", re.I)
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


@dataclass(frozen=True)
class ProseContext:
    body: Reference
    owner: str
    root: int
    implicit: bool
    heading: Reference | None = None
    anchors: tuple[Reference, ...] = ()

    @property
    def refs(self):
        headings = (self.heading,) if self.heading else ()
        return self.anchors + headings + (self.body,)


@dataclass(frozen=True)
class JoiningContext:
    item: tuple[Reference, ...]
    body: Reference
    joining: Joining

    @property
    def refs(self):
        return (*self.item, self.body)


def joining_context(doc, region):
    item = references(doc, region.anchor_indices)
    intro = references(doc, region.joining.intro_indices)
    if item and len(intro) == 1:
        return JoiningContext(item, intro[0], region.joining)
    return None


def _section_heading(tree, region, block_id, headings):
    """Bind a body paragraph to a local typed heading, never across sections."""
    if tree.blocks[block_id].tag != "p":
        return None
    parent = tree.blocks[block_id].parent_id
    if parent is None or tree.blocks[parent].tag != "section" or not tree.inside(parent, region.root):
        return None
    previous = tree.previous_siblings.get(block_id)
    while previous is not None and tree.blocks[previous].tag == "p":
        previous = tree.previous_siblings.get(previous)
    return headings.get(previous)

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
            link_has_original_href(doc, link) and (parts := urlsplit(link.href)).scheme == "https"
            and parts.netloc.casefold() in {"github.com", "www.github.com"}
            and not parts.query and not parts.fragment
            and parts.path.rstrip("/") == f"/{field.value.removeprefix('@')}"
            for link in links
        )
    except ValueError:
        return False


def _directory_role(doc, tree, region, other_names):
    # Discovery already established a repeated, individually owned card.
    links = [link for link in doc.links if tree.inside(link.block_id, region.root)]
    if len(links) != 1 or not link_has_original_href(doc, links[0]):
        return None
    anchors = tuple(ref.text_id for ref in references(doc, links[0].text_indices))
    if not anchors or anchors != region.anchor_indices:
        return None
    if not all(check_reference({doc.source_id: doc}, ref).quote_matches for ref in references(doc, anchors)):
        return None

    units = [unit for unit in tree.units if tree.inside(unit.block_id, region.root)]
    by_block = defaultdict(list)
    for unit in units:
        by_block[unit.block_id].append(unit)
    declared = [(unit, field) for unit in units if (field := _field(tree, unit, by_block))
                and _LABELS.get(field.label) == ("identity", "role")]
    inline = _inline_directory_role(doc, tree, region, units, anchors)
    if declared:
        if len(declared) != 1 or not tree.local(declared[0][0], region.root):
            return None
        _, field = declared[0]
        value, indices = field.value, field.indices
        if inline is not None and _normalize(inline[0]) != _normalize(value):
            return None
    elif inline is not None:
        value, indices = inline
    else:
        return None

    if (not _ROLE_FIELD_VALUE.fullmatch(value) or _ROLE_AMBIGUITY.search(value)
            or _NEGATED.search(value) or _PRIVATE.search(value) or contains_name(value, other_names)):
        return None
    return _fact(doc, "identity", "role", value, indices)


def _inline_directory_role(doc, tree, region, units, anchors):
    unit = next((unit for unit in units if anchors[-1] in unit.indices), None)
    if unit is None or not tree.local(unit, region.root):
        return None
    visible = tuple(i for i in unit.indices if doc.texts[i].raw_text.strip())
    if len(visible) != len(anchors) + 1 or visible[:-1] != anchors:
        return None
    role_index = visible[-1]
    role = doc.texts[role_index]
    value = role.raw_text.strip()
    head = _TITLE_HEAD.search(value)
    if not head or (head.start() and not _ROLE_MODIFIERS.fullmatch(value[:head.start()])):
        return None
    if not _AFTER_NAME_LINK.fullmatch(doc.html_text[doc.texts[anchors[-1]].end:role.start]):
        return None
    return value, (role_index,)


def statements(doc, region, *, tree=None, other_names=()):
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
            if region.joining is not None:
                fact = replace(fact, evidence=references(doc, field.indices))
            yield fact
    if (tree is not None and region.directory_card
            and not any(_LABELS.get(field.label) == ("identity", "role") for field in region.fields)
            and (role := _directory_role(doc, tree, region, other_names)) is not None):
        yield role


def prose_context(doc, tree, region):
    """Choose original units by ownership before assigning an Exposure type."""
    standalone = standalone_profile(tree, region)
    anchors = references(doc, region.anchor_indices) if standalone else ()
    headings = {
        doc.texts[field.indices[0]].block_id: references(doc, field.indices)[0]
        for field in region.fields if not field.label and len(field.indices) == 1
        and _normalize(field.value) in _SECTION_TYPES
        and tree.blocks[doc.texts[field.indices[0]].block_id].tag in _HEADINGS
    } if standalone else {}
    for field in region.fields:
        if field.label or len(field.indices) != 1 or field.indices == region.anchor_indices:
            continue
        ref = references(doc, field.indices)[0]
        match = _OWNED_PROSE.fullmatch(field.value)
        explicit = match is not None and _normalize(match["owner"]) == region.name
        first_person = _FIRST_PERSON.search(field.value) and _PROFESSIONAL.search(field.value)
        if match is not None and not explicit and not first_person:
            continue
        heading = _section_heading(tree, region, ref.block_id, headings)
        fragment = heading and not (
            _FRAGMENT_VERB.search(field.value) or any(cue.search(field.value) for cue in _CUES.values())
        )
        implicit = standalone and bool(first_person or fragment)
        if not explicit and not implicit:
            continue
        content = field.value[match.end("owner"):] if explicit else field.value
        attribution = re.sub(r"\baffiliated with\b", "affiliated", content, flags=re.I)
        if (_SHARED_PROSE.search(attribution) or _PERSON_REFERENCE.search(attribution)
                or _PRIVATE.search(attribution)):
            yield None
        else:
            yield ProseContext(ref, region.name, region.root, implicit, heading, anchors if implicit else ())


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
            values = _literal_items(stated) if candidate.type == ExposureType.INTEREST else {stated}
            if value in values and _normalize(stated) not in _GENERIC and not re.match(r"not\b", stated, re.I):
                return True
    return False


def _literal_items(phrase):
    """Retain whole phrases or explicit list items with original spelling."""
    phrase = phrase.strip().removesuffix(".").strip()
    if len(phrase) > 2 and _QUOTED.get(phrase[0]) == phrase[-1]:
        return {phrase[1:-1]}
    parts = {part.strip() for part in _LIST_SEPARATOR.split(phrase)}
    return {phrase, *parts}


def _implicit_support(candidate, value, context):
    text = context.body.quote.strip().removesuffix(".")
    if candidate.type == ExposureType.IDENTITY:
        lead = re.match(r"I am (?:currently )?(?:an? )?", text, re.I)
        return bool(candidate.subtype == "role" and lead and _ROLE.fullmatch(value)
                    and text[lead.end():] == value)
    if candidate.type == ExposureType.TEMPORAL:
        since = re.match(
            r"Since (\d{4}),\s+I (?:have (?:been )?(?:worked|studied|working|studying)|work|study)\b",
            text, re.I,
        )
        return bool(candidate.subtype is None and since and since[1] == value and _PERIOD.fullmatch(value))
    if candidate.type == ExposureType.AFFILIATION:
        if candidate.subtype != organization_subtype("", value):
            return False
    elif candidate.subtype is not None:
        return False
    cue = _CUES.get(candidate.type)
    if cue:
        for match in cue.finditer(text):
            lead = _normalize(text[:match.start()])
            if re.fullmatch(r"i(?: am| have| currently| am currently)?|my (?:research|work)", lead):
                if value in _literal_items(text[match.end():]):
                    return True
    if candidate.type == ExposureType.INTEREST:
        korean = re.search(r"\s(?:분야를 )?연구하고 있습니다$", text)
        return bool(korean and value in _literal_items(text[:korean.start()].removeprefix("현재 ")))
    return False


def _heading_support(candidate, value, context, cited):
    heading = context.heading
    if (heading is None or heading.location not in cited or candidate.subtype is not None
            or candidate.type != _SECTION_TYPES[_normalize(heading.quote)]):
        return False
    body = context.body.quote.strip().removesuffix(".")
    if candidate.type == ExposureType.ACTIVITY and not (
        len(body) > 2 and _QUOTED.get(body[0]) == body[-1]
    ):
        return False
    # A heading can type a fragment, never override another sentence's attribution.
    return (not _FIRST_PERSON.search(body) and not _CUES[ExposureType.ACTIVITY].search(body)
            and value in _literal_items(body))


def _joining_values(context):
    joining = context.joining
    return {
        (ExposureType.AFFILIATION, "laboratory"): joining.laboratory,
        (ExposureType.ACTIVITY, None): joining.activity,
        (ExposureType.TEMPORAL, None): joining.date,
    }


def validate_candidate(candidate, documents, sent, contexts, *, diagnostic=None):
    refs = candidate.evidence
    references_match = all(check_reference(documents, ref).quote_matches for ref in refs)
    if diagnostic is not None:
        diagnostic.update(reference_count=len(refs), references_match=references_match)
    if not references_match:
        return None, "invalid_reference"
    cited = {ref.location for ref in refs}
    references_were_sent = cited <= sent
    if diagnostic is not None:
        diagnostic["references_were_sent"] = references_were_sent
    if not references_were_sent:
        return None, "outside_confirmed_scope"
    value = _value(candidate.value, candidate.subtype, tuple(ref.quote for ref in refs))
    category = (candidate.type, candidate.subtype)
    unusable_value = not value or _normalize(value) in _GENERIC
    if diagnostic is not None:
        diagnostic.update(relation_present=candidate.relation is not None, usable_value=not unusable_value,
                          value_in_cited_text=bool(value) and any(value in ref.quote for ref in refs))
    if candidate.relation is not None or unusable_value:
        if diagnostic is not None:
            diagnostic["failure_stage"] = "relation_or_value"
        return None, "unsupported_statement"
    if diagnostic is not None:
        diagnostic["joining_checks"] = [
            {"taxonomy_supported": category in allowed, "has_expected_value": allowed.get(category) is not None,
             "value_matches": value == allowed.get(category),
             "item_refs_complete": all(ref.location in cited for ref in context.item),
             "intro_ref_cited": location in cited,
             "extra_refs": len(cited - {ref.location for ref in context.refs}),
             "negated": any(_NEGATED.search(ref.quote) for ref in context.refs)}
            for location, context in contexts.items()
            if location in sent and isinstance(context, JoiningContext)
            for allowed in (_joining_values(context),)
        ]
        diagnostic["prose_checks"] = {}

    def note_prose(code):
        if diagnostic is not None:
            checks = diagnostic["prose_checks"]
            checks[code] = checks.get(code, 0) + 1

    # Shared text supplies a fact only with the complete, individually owned item.
    for location in cited:
        context = contexts.get(location)
        if not isinstance(context, JoiningContext) or not context.item:
            continue
        if value != _joining_values(context).get(category):
            continue
        required = {ref.location for ref in context.refs}
        evidence = cited
        # Repair only a partial citation of the dedicated, already-sent joining bundle.
        if (category in {(ExposureType.AFFILIATION, "laboratory"), (ExposureType.TEMPORAL, None)}
                and required == sent and cited < required
                and any(ref.location in cited for ref in context.item)):
            evidence = required
        if (required == evidence and context.body.location == location
                and all(ref.document_id == context.body.document_id for ref in context.item)
                and all(check_reference(documents, ref).quote_matches for ref in context.refs)
                and not any(_NEGATED.search(ref.quote) for ref in context.refs)):
            if diagnostic is not None:
                diagnostic["completed_reference_count"] = len(evidence - cited)
            return Fact(candidate.type.value, candidate.subtype, None, value, context.refs), None
    supporting = {}
    for ref in refs:
        context = contexts.get(ref.location)
        if not isinstance(context, ProseContext):
            continue
        if value not in ref.quote:
            note_prose("value_not_in_body")
            continue
        if _NEGATED.search(ref.quote):
            note_prose("negated_body")
            continue
        if any(
            isinstance(other, ProseContext) and other.root == context.root and other.body.document_id == ref.document_id
            and _NEGATED.search(other.body.quote)
            and re.search(rf"(?<!\w){re.escape(value)}(?!\w)", other.body.quote, re.I)
            for other in contexts.values()
        ):
            note_prose("contradictory_body")
            continue
        explicit = _supports(candidate, value, ref.quote, context.owner)
        if explicit or (context.implicit and _implicit_support(candidate, value, context)):
            supporting[ref.location] = ref
        elif context.implicit and _heading_support(candidate, value, context, cited):
            supporting[context.heading.location] = context.heading
            supporting[ref.location] = ref
        else:
            note_prose("explicit_unsupported")
            if context.implicit:
                note_prose("implicit_unsupported")
                if context.heading is None or context.heading.location not in cited:
                    note_prose("heading_not_cited")
                else:
                    note_prose("heading_unsupported")
    if not supporting:
        if diagnostic is not None:
            diagnostic["failure_stage"] = "semantic_support"
        return None, "unsupported_statement"
    return Fact(candidate.type.value, candidate.subtype, candidate.relation, value,
                tuple(supporting.values())), None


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

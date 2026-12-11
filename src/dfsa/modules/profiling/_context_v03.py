
"""Prepare current ST4 context and validate proposals before producing public facts."""

from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
import re
from typing import Literal
from unicodedata import normalize
from urllib.parse import unquote

from dfsa.contracts.v03 import EntityKind, ExplorationPurpose, RelationKind, TemporalMeaning
from dfsa.modules.explorer.runner_v03 import LinkRef

from ._evidence_v03 import Span, contains_contact
from ._structure import _HEADINGS, _normalize, _person
from .identity_v2 import _field, _known_display_name, contains_name, index_document, organization_subtype
from .membership_v03 import (
    _LAB_NAME, _PAST, _ROSTER, _Target, _named_anchors, _role, _safe_exact_quote, _scope_headings,
)
from .ownership_v03 import validate_region_evidence


Scope = Literal["personal", "organization"]
Kind = Literal[
    "name", "role", "laboratory", "university", "email", "interest", "activity", "participation",
    "research_field", "lab_lead", "extension",
]
_ORG_LINK = re.compile(
    r"about(?: us| the lab)?|(?:our )?research(?: areas| topics)?|(?:research )?projects?|"
    r"(?:lab |latest )?news|updates|announcements|소개|연구실 소개|연구(?: 분야)?|프로젝트|소식|공지"
)
_ABOUT = re.compile(r"about(?: us| the lab)?|lab overview|연구실 소개|소개")
_RESEARCH = re.compile(
    r"(?:lab |our )?research(?: areas| topics| fields)?|연구 분야|연구실 연구 분야"
)
_PROJECT = re.compile(r"(?:lab |our |research )?(?:projects|activities|news)|프로젝트|연구실 소식")
_LAB_CONTENT_SECTIONS = {"article", "section", "li", "td"}
_INTEREST = re.compile(r"(?:personal |my )?research interests|interests|연구 관심 분야|관심 분야")
_PERSONAL_SECTION = re.compile(
    r"biography|bio|about me|experience|activities|(?:selected )?publications|research|"
    r"education|teaching|약력|경력|개인 활동|논문"
)
_DATE = r"[0-9]{4}(?:-[0-9]{1,2}(?:-[0-9]{1,2})?)?"
_SENTENCE_BREAK = re.compile(r"(?<=[.!?])\s+(?=[A-Z가-힣])")
_ABBREVIATION_END = re.compile(
    r"\b(?:(?:[a-z]\.)+|(?:dr|mrs?|ms|prof|sr|jr|st|vs|etc|fig|no|dept|"
    r"jan|feb|mar|apr|jun|jul|aug|sept?|oct|nov|dec)\.)$", re.I
)
_REPORTED_INTRO_END = re.compile(r"\b(?:as follows|in (?:her|his|their) own words)[.!?]$", re.I)
_LEADING_INITIALISM = re.compile(r"^(?:[A-Z]\.){2,}\s+")
_EXAMPLE_FRAME = re.compile(
    r"^\s*(?:for example|example only|hypothetical|fictional|illustrative|sample (?:biography|profile)|"
    r"quote(?:d)? from)\b", re.I
)
_UNSAFE_CONTEXT = re.compile(
    r"https?[:/]|\b[a-z]{2,20}://|mailto\b|www\.|(?:\b[\w-]+\.)+[a-z]{2,}\b|"
    r"(?<![\w])(?:\.\.?/|/)[\w-]|"
    r"%[0-9a-f]{2}|&(?:#\w+|[a-z][a-z0-9]+);|[<>{}\\]|"
    r"\b(?:e-?mail|phone|mobile|contact|password|credential|secret|api[ -]?key|token|"
    r"bearer|ignore|override|instruction|prompt|execute|system message|tool call|"
    r"ssn|home address|social security|date of birth|born|lives at|married|spouse|children|"
    r"husband|wife|family|friends?|medical|patient|passport|bank account)\b|"
    r"(?:\[|\()(?:at|dot)(?:\]|\))|"
    r"\b(?:with|alongside|by|according to|under|for)\s+(?:dr\.?|prof(?:essor)?\.?)\b|"
    r"\b(?:co-author|coauthored|collaborat\w*|supervis\w*|mentor\w*|advisor|adviser|"
    r"linkedin|github|telegram|discord)\b|"
    r"\b(?:inactive|former|not|never|may|might|could|would|plans? to|hopes? to)\b|"
    r"이메일|연락처|전화번호|비밀번호|주민등록",
    re.I,
)
_THIRD_PARTY_CONTEXT = re.compile(
    r"\b(?:colleagues?|co-?workers?|labmates?|classmates?|teammates?|"
    r"(?:another|other|fellow) (?:members?|students?|researchers?)|"
    r"(?:can|may) be reached|reach (?:him|her|them))\b", re.I
)
_OBFUSCATED_EMAIL = re.compile(
    r"(?<![\w.+-])[\w.+-]+(?:\s+at\s+|\s*(?:\[\s*at\s*\]|\(\s*at\s*\))\s*)[\w-]+"
    r"(?:\s+dot\s+|\s*(?:\[\s*dot\s*\]|\(\s*dot\s*\)|\.)\s*)[\w-]+", re.I
)
_EXCLUDED_TAGS = {"blockquote", "q", "cite", "address", "code", "pre"}
_NONFACT_SECTION = re.compile(
    r"(?:selected )?(?:references|bibliography|citations)|(?:other |external |partner )"
    r"(?:institutions|organizations|research|projects)|visiting speakers|참고 문헌"
)
_PROFESSIONAL_EXTENSION = re.compile(
    r"(?:maintained|public|released|published|open) (?:research )?"
    r"(?:resource|artifact|dataset|toolkit|software|corpus|benchmark)", re.I
)
_PROPER = re.compile(r"\b[A-Z][a-zA-Z]+\b")
_DANGEROUS_TOKEN = re.compile(r"\b[\w+=/-]{24,}\b|\d{5,}")
_ORG_FORBIDDEN = re.compile(
    r"\b(?:university|college|laboratory|lab|department|professor|graduate student)\b|대학교|연구실", re.I
)
_PERSON_NAME = re.compile(r"(?:Dr\. |Prof\. )?(?:[A-Z][a-zA-Z.'’\-]+(?: [A-Z][a-zA-Z.'’\-]+)+|[가-힣]{2,5})")


@dataclass(frozen=True)
class Fact:
    kind: Kind
    value: str = field(repr=False)
    label: str | None = field(default=None, repr=False)
    temporal: tuple[str, str, str | None] | None = None
    relation: RelationKind | None = None


@dataclass(frozen=True)
class Unit:
    scope: Scope
    text: str = field(repr=False)
    refs: tuple[Span, ...]
    support: tuple[Span, ...] = ()
    section: str = ""
    ownership_id: str | None = None
    local: Fact | None = None
    declared: tuple[str, str] | None = field(default=None, repr=False)
    heading: str | None = field(default=None, repr=False)

    @property
    def evidence(self):
        return tuple(dict.fromkeys((*self.refs, *self.support)))


@dataclass(frozen=True)
class Proposal:
    """Rule and Gateway use the same citations and validation path."""

    kind: Kind
    value: str = field(repr=False)
    citations: tuple[Unit, ...]
    label: str | None = field(default=None, repr=False)
    temporal: tuple[str, str, str | None] | None = None


@dataclass
class ContextDiagnostics:
    gateway_calls: int | None = 0
    total_tokens: int | None = None
    request_bytes: int = 0
    scopes: Counter = field(default_factory=Counter)
    omitted: Counter = field(default_factory=Counter)
    rule_candidates: int = 0
    gateway_candidates: int = 0
    hybrid_added: int = 0


@dataclass(frozen=True)
class PreparedContext:
    units: tuple[Unit, ...]
    lab_name: str | None
    subject_name: str = field(repr=False)
    organization: str
    other_names: frozenset[str] = field(repr=False)


def _refs(page, indices):
    return tuple(page.text(index) for index in indices
                 if page.document.texts[index].raw_text.strip())


def _text(page, unit):
    return "".join(page.document.texts[i].raw_text for i in unit.indices)


def _span_valid(pages, span):
    return span.snapshot_id in pages and pages[span.snapshot_id].validate(span)


def _scope_outline(tree, anchor, headings):
    ancestor_headings = [heading for heading in headings if heading.block_id in tree.paths[anchor]]
    return tuple(ancestor_headings + list(_scope_headings(tree, anchor, headings)))


def _segments(page, refs, text, actor):
    """Split only where a separate statement is anchored to the current scope."""
    if _EXAMPLE_FRAME.match(text):
        return ()
    if len(refs) != 1 or refs[0].quote != text:
        return ((text, refs),)
    span, = refs
    if page.document.html_text[span.start:span.end] != text:
        return ((text, refs),)
    independent = re.compile(
        rf"(?:I\b|my\b|we\b|our\b|in addition to my\b|as of [0-9]{{4}}\b|{re.escape(actor)}\b)", re.I
    )
    result, left = [], 0
    for match in _SENTENCE_BREAK.finditer(text):
        right = match.start()
        if (not independent.match(text, match.end()) or _ABBREVIATION_END.search(text, left, right)
                or _REPORTED_INTRO_END.search(text, left, right)):
            continue
        result.append((text[left:right], (replace(span, start=span.start + left, end=span.start + right,
                                                  quote=text[left:right]),)))
        left = match.end()
    if not result:
        return ((text, refs),)
    result.append((text[left:], (replace(span, start=span.start + left, quote=text[left:]),)))
    return tuple(result)


def _exclude_unit(tree, block):
    for parent in tree.paths[block]:
        item = tree.blocks[parent]
        markers = {token for key, value in item.attributes if key in {"class", "role"} and value
                   for token in value.casefold().split()}
        if item.tag in _EXCLUDED_TAGS or markers & {"citation", "bibliography", "reference", "doc-bibliography"}:
            return True
    return False


def _lab_title(page):
    title = " ".join((page.document.title or "").split())
    return title if _LAB_NAME.fullmatch(_normalize(title)) and not _private_text(title) else None


def _lab_headings(page, tree):
    title = _normalize(_lab_title(page) or "")
    for heading in tree.units:
        tag = tree.blocks[heading.block_id].tag
        if tag not in {"h1", "h2"} or any(
            _person(tree.blocks[bid]) or tree.blocks[bid].tag in _LAB_CONTENT_SECTIONS
            for bid in tree.paths[heading.block_id]
        ):
            continue
        name = " ".join(_text(page, heading).split())
        if not _LAB_NAME.fullmatch(_normalize(name)) or _private_text(name):
            continue
        if tag == "h2" and _normalize(name) != title:
            continue
        spans = _refs(page, heading.indices)
        if spans and all(page.validate(span) for span in spans):
            yield name, heading.block_id, spans


def _main_lab(page, tree):
    headings = tuple(_lab_headings(page, tree))
    title = _lab_title(page)
    names = {_normalize(name) for name, _, _ in headings}
    if len(names) == 1 and (title is None or _normalize(title) in names):
        return headings[0]
    return None


def _other_lab_sections(tree, headings, lab_name):
    expected = _normalize(lab_name)
    sections = set()
    for heading in headings:
        if (heading.value == expected or _ABOUT.fullmatch(heading.value)
                or not _LAB_NAME.fullmatch(heading.value)):
            continue
        section = next((bid for bid in tree.paths[heading.block_id]
                        if tree.blocks[bid].tag in _LAB_CONTENT_SECTIONS), None)
        if section is not None:
            sections.add(section)
    return sections


def _organization_links(page, tree, snapshot_id, name_block, lab_name, *, about_only=False):
    headings = [unit for unit in tree.units if tree.blocks[unit.block_id].tag in _HEADINGS]
    other_sections = _other_lab_sections(tree, headings, lab_name)
    for index, link in enumerate(page.document.links):
        label = _normalize(link.text)
        ancestors = [tree.blocks[bid] for bid in tree.paths[link.block_id]]
        if (not (_ABOUT if about_only else _ORG_LINK).fullmatch(label) or index not in page.hrefs
                or any(_person(block) or block.block_id in other_sections for block in ancestors)):
            continue
        if name_block is None and any(block.tag in {"article", "aside", "section", "td", "tr"} for block in ancestors):
            continue
        outline = _scope_outline(tree, link.block_id, headings)
        if any(_ROSTER.fullmatch(item.value) or _NONFACT_SECTION.fullmatch(item.value) for item in outline):
            continue
        in_navigation = any(block.tag == "nav" for block in ancestors)
        if (name_block is not None and not in_navigation and outline and outline[0].block_id != name_block
                and not any(pattern.fullmatch(outline[0].value) for pattern in (_ABOUT, _RESEARCH, _PROJECT))
        ):
            continue
        yield LinkRef(snapshot_id, index)


def _official_pages(pages, trees, main_id, exploration, request):
    """Use a title to look for corroboration. Only verified pages support facts."""
    if main_id not in pages:
        return None, {}, ()
    main = pages[main_id]
    tree = trees[main_id]
    pending = []
    anchor = _main_lab(main, tree)
    if anchor is not None:
        lab_name = anchor[0]
        official = {main_id: anchor}
    else:
        title = _lab_title(main)
        if title is None or any(_lab_headings(main, tree)):
            return None, {}, ()
        official = {}
        for ref in _organization_links(main, tree, main_id, None, title, about_only=True):
            observation = exploration.inspect_link(request, ref)
            if observation is None:
                continue
            if observation.pending:
                pending.append(ref)
            destination = observation.snapshot_id
            if destination in pages and destination != main_id:
                found = _main_lab(pages[destination], trees[destination])
                if found and _normalize(found[0]) == _normalize(title):
                    official[destination] = found
        if not official:
            return None, {}, tuple(pending)
        lab_name = next(iter(official.values()))[0]
    queue = [main_id, *(key for key in official if key != main_id)]
    for snapshot_id in queue:
        name_block = official[snapshot_id][1] if snapshot_id in official else None
        for ref in _organization_links(pages[snapshot_id], trees[snapshot_id], snapshot_id, name_block, lab_name):
            observation = exploration.inspect_link(request, ref)
            if observation is None:
                continue
            destination = observation.snapshot_id
            if observation.pending:
                pending.append(ref)
            if destination in pages and destination not in official:
                found = _main_lab(pages[destination], trees[destination])
                if found and _normalize(found[0]) == _normalize(lab_name):
                    official[destination] = found
                    queue.append(destination)
    return lab_name, official, tuple(dict.fromkeys(pending))


def _document_units(tree):
    headings = [unit for unit in tree.units if tree.blocks[unit.block_id].tag in _HEADINGS]
    groups = defaultdict(list)
    for unit in tree.units:
        groups[unit.block_id].append(unit)
    return headings, groups


def _personal_units(pages, trees, owned, selected, subject_name):
    if selected is None:
        return
    person_anchors = {selected.region.key[0]: selected.region.name_refs}
    target_names = {_normalize(subject_name)}
    for link in selected.profiles:
        destination = link.destination
        person_anchors[destination.key[0]] = destination.name_refs
    for ownership_id, region in owned.items():
        page, tree = pages[region.snapshot_id], trees[region.snapshot_id]
        headings, groups = _document_units(tree)
        anchors = set(person_anchors.get(region.snapshot_id, ()))
        for index in page.hrefs:
            link = page.document.links[index]
            if link.block_id not in region.blocks or _exclude_unit(tree, link.block_id):
                continue
            name = link.text.strip()
            if not _known_display_name(name, target_names):
                continue
            direct = _refs(page, link.text_indices)
            if (direct and set(direct) <= anchors and not _private_text(name)
                    and all(validate_region_evidence(page, region, span) for span in direct)):
                yield Unit("personal", name, direct, ownership_id=ownership_id, local=Fact("name", name))
        for unit in tree.units:
            if unit.block_id not in region.blocks or _exclude_unit(tree, unit.block_id):
                continue
            refs = _refs(page, unit.indices)
            if not refs or not all(validate_region_evidence(page, region, span) for span in refs):
                continue
            text = _text(page, unit)
            if set(refs) <= anchors and not _private_text(text):
                name = text.strip()
                yield Unit("personal", name, refs, ownership_id=ownership_id, local=Fact("name", name))
                continue
            if tree.blocks[unit.block_id].tag in _HEADINGS:
                continue
            outline = _scope_outline(tree, unit.block_id, headings)
            title = next((item for item in outline
                          if _INTEREST.fullmatch(item.value) or _PERSONAL_SECTION.fullmatch(item.value)), None)
            # A heading can prove a separately owned sibling's meaning, but never its ownership.
            support = _refs(page, title.indices) if title else ()
            if support and not all(span.block_id in region.blocks or span in region.ownership_refs
                                   for span in support):
                title, support = None, ()
            statement = _field(tree, unit, groups)
            attribute = None
            if statement and statement.label and statement.indices == unit.indices:
                attribute = statement.label, statement.value
            for sentence, spans in _segments(page, refs, text, subject_name):
                yield Unit("personal", sentence, spans, support, title.value if title else "",
                           ownership_id, declared=attribute if spans == refs else None,
                           heading=_text(page, title) if title else None)
        for address in selected.addresses:
            if (address.exact_eligible and _safe_exact_quote(address, selected.region.names)
                    and all(validate_region_evidence(page, region, span) for span in address.refs)):
                yield Unit("personal", address.address, address.refs,
                           ownership_id=ownership_id, local=Fact("email", address.address))


def _organization_units(pages, trees, official, owned):
    personal_blocks = defaultdict(set)
    for region in owned.values():
        personal_blocks[region.snapshot_id].update(region.blocks)
    for snapshot_id, (lab_name, name_block, proof) in official.items():
        page, tree = pages[snapshot_id], trees[snapshot_id]
        headings, groups = _document_units(tree)
        other_sections = _other_lab_sections(tree, headings, lab_name)
        yield Unit("organization", lab_name, proof, local=Fact("name", lab_name))
        for unit in tree.units:
            if (tree.blocks[unit.block_id].tag in _HEADINGS or unit.block_id in personal_blocks[snapshot_id]
                    or _exclude_unit(tree, unit.block_id)
                    or any(_person(tree.blocks[bid]) or bid in other_sections for bid in tree.paths[unit.block_id])):
                continue
            outline = _scope_outline(tree, unit.block_id, headings)
            if (not outline or not any(item.block_id == name_block for item in outline)
                    or any(_ROSTER.fullmatch(item.value) or _NONFACT_SECTION.fullmatch(item.value)
                           or _PAST.search(item.value)
                           for item in outline)):
                continue
            section = outline[0]
            if section.block_id != name_block and not any(pattern.fullmatch(section.value)
                                                           for pattern in (_ABOUT, _RESEARCH, _PROJECT)):
                continue
            refs = _refs(page, unit.indices)
            if not refs:
                continue
            text = _text(page, unit)
            support = _refs(page, section.indices) if section.block_id != name_block else ()
            statement = _field(tree, unit, groups)
            attribute = None
            if statement and statement.label and statement.indices == unit.indices:
                attribute = statement.label, statement.value
            for sentence, spans in _segments(page, refs, text, lab_name):
                yield Unit("organization", sentence, spans, (*support, *proof),
                           section.value, declared=attribute if spans == refs else None,
                           heading=_text(page, section) if support else None)


def prepare_context(state, pages, owned, selected, *, links_only=False):
    trees = {key: index_document(page.document) for key, page in pages.items()}
    request = state.exploration_request(ExplorationPurpose.ORGANIZATION_CONTEXT)
    lab_name, official, links = _official_pages(pages, trees, state.exploration.main_snapshot_id(),
                                                state.exploration, request)
    if links_only:
        return links
    subject = state._subject
    target = _Target(subject.name, subject.organization)
    names = set()
    for key, tree in trees.items():
        for _, _, aliases, _ in _named_anchors(pages[key], tree, target).values():
            names.update(aliases)
    names.discard(target.normalized)
    if selected:
        names.difference_update(selected.region.names)
    units = tuple(dict.fromkeys((*_personal_units(pages, trees, owned, selected, subject.name),
                                 *_organization_units(pages, trees, official, owned))))
    return PreparedContext(units, lab_name, subject.name, subject.organization, frozenset(names))


def _private_text(value):
    checked = unquote(normalize("NFKC", value))
    return bool(contains_contact(checked) or _UNSAFE_CONTEXT.search(checked)
                or _THIRD_PARTY_CONTEXT.search(checked) or _OBFUSCATED_EMAIL.search(checked)
                or _DANGEROUS_TOKEN.search(checked)
                or any(ord(char) < 32 and char not in "\t\r\n" for char in checked))


def _professional_value(value, context, *, explicit_interest=False):
    """Conservative text slots for topics and open-ended public activities."""
    topic = _LEADING_INITIALISM.sub("", value) if explicit_interest else value
    if (not topic or len(value) > 180 or _private_text(value) or _ORG_FORBIDDEN.search(value)
            or contains_name(value, context.other_names)
            or not re.fullmatch(r"[\w][\w .&+()'’/-]*", value)
            or re.search(r"\b(?:I|we|he|she|they|my|his|her|their|our|no|"
                         r"am|is|are|was|were|says?|states?|research(?:es)?|works?|working|uses?|studies|from|with|"
                         r"join(?:s|ed)?|lead(?:s|ing)?|directs?|advise[sd]?|focus(?:es|ed|ing)?|"
                         r"interested|reported|according)\b", topic, re.I)):
        return False
    # A headline or named person's statement is ambiguous in a free-form slot.
    words = _PROPER.findall(topic)
    return len(words) <= 1 and (not words or topic.startswith(words[0]))


def shareable(unit, context, email):
    """Select safe source text independently of what the Rule generator found."""
    value = unit.text.strip()
    checked = unquote(normalize("NFKC", value))
    if (not value or unit.local is not None or email.casefold() in checked.casefold()
            or (_private_text(value) and _join_event(unit, context, _defined_value(value)) is None)
            or contains_name(value, context.other_names)
            or re.match(r"^(?:lab director|lab lead|principal investigator)\s*[:：]", value, re.I)):
        return False
    if unit.scope == "organization" and re.search(r"\b(?:I|me|my|he|she|his|her|they|their)\b", value, re.I):
        return False
    # Grounded names in the request are local allowlist inputs, not payload metadata.
    unknown = value
    for name in (context.subject_name if unit.scope == "personal" else None,
                 context.lab_name, context.organization):
        if name:
            unknown = re.sub(rf"(?<!\w){re.escape(name)}(?!\w)", "known name", unknown, flags=re.I)
    if re.search(r"[^\x00-\x7f]", normalize("NFKC", unknown).replace("’", "'").replace("–", "-")):
        return False
    if re.search(r"\b(?:mr|ms|mrs|dr|prof)\.?\s|\b(?:named|with|and his|and her)\b", unknown, re.I):
        return False
    if not (unit.heading or _role(_normalize(unknown)) or re.match(
        r"(?:I |my |our |known name\b|role\s*:|affiliation\s*:|research\b|activity\s*:)", unknown, re.I
    )):
        return False
    proper = [match for match in _PROPER.finditer(unknown) if match[0] != "PhD"]
    return all(match.start() == 0 or re.match(r"Research assistant\b", unknown[match.start():])
               for match in proper)


def _date(value):
    parts = value.split("-")
    return "-".join([parts[0], *(part.zfill(2) for part in parts[1:])])


def _time(kind, start, end=None):
    key = kind, _date(start), _date(end) if end else None
    try:
        TemporalMeaning(kind=key[0], start=key[1], end=key[2])
    except ValueError:
        return None
    return key


def _defined_value(value):
    return value.strip().removesuffix(".").strip()


def _institution(value, kind):
    return (kind == organization_subtype("", value) and not _private_text(value)
            and bool(re.fullmatch(r"[\w][\w .&'’()\-]{1,119}", value)))


def _join_event(unit, context, text):
    if unit.scope != "personal":
        return None
    subject = re.escape(context.subject_name)
    lab = re.escape(context.lab_name) if context.lab_name else r"[\w .&'’()-]+ (?:Lab|Laboratory)"
    match = re.fullmatch(rf"(?:I|{subject}) joined ({lab}) in ({_DATE})", text, re.I)
    if match and (temporal := _time("event", match[2])) and not _private_text(text[:match.start(2)]):
        # Only the validated calendar slot is exempt from the contact check.
        return Fact("activity", "Joined " + match[1], temporal=temporal)
    return None


def _rule_facts(unit, context):
    text = _defined_value(unit.text)
    if unit.local is not None:
        yield unit.local
        return
    if event := _join_event(unit, context, text):
        yield event
        return
    if _private_text(text):
        return
    label, separator, value = text.replace("：", ":", 1).partition(":")
    label = _normalize(label) if separator else ""
    value = value.strip()
    if unit.declared:
        label, value = unit.declared[0], _defined_value(unit.declared[1])
    subject = re.escape(context.subject_name)
    lab = re.escape(context.lab_name) if context.lab_name else r"[\w .&'’()-]+ (?:Lab|Laboratory)"
    if unit.scope == "organization":
        if match := re.fullmatch(rf"{lab} (?:is part of|is affiliated with|belongs to) (?P<value>.+)", text, re.I):
            if _institution(match["value"], "university"):
                yield Fact("university", match["value"], relation=RelationKind.PART_OF)
        if _ABOUT.fullmatch(unit.section):
            if label in {"university", "대학교"} and _institution(value, "university"):
                yield Fact("university", value, relation=RelationKind.PART_OF)
            if label in {"lab director", "lab lead", "principal investigator", "연구실 책임자"}:
                leader = unit.text.replace("：", ":", 1).partition(":")[2].strip()
                if _PERSON_NAME.fullmatch(leader):
                    yield Fact("lab_lead", leader, relation=RelationKind.LED_BY)
        if label in {"research field", "research area", "research topic", "연구 분야"}:
            topic = value
        elif match := re.fullmatch(rf"{lab} (?:researches|studies|focuses on) (.+)", text, re.I):
            topic = match[1]
        else:
            topic = text if _RESEARCH.fullmatch(unit.section) else ""
        if _professional_value(topic, context):
            yield Fact("research_field", topic, relation=RelationKind.RESEARCHES)
        if _PROJECT.fullmatch(unit.section) and label in {"project", "activity", "프로젝트", "활동"}:
            if _professional_value(value, context):
                yield Fact("activity", value)
        return

    if label in {"role", "position", "jobtitle", "직책"} and _role(_normalize(value)):
        yield Fact("role", value)
    elif _role(_normalize(text)):
        yield Fact("role", text)
    if label in {"laboratory", "lab", "연구실", "university", "대학교", "affiliation", "소속"}:
        subtype = organization_subtype(label if label != "연구실" else "laboratory", value)
        if subtype in {"laboratory", "university"} and _institution(value, subtype):
            yield Fact(subtype, value)
    if match := re.fullmatch(
        rf"(?:I am|{subject} is) (?:affiliated with|an? (?:member|student|researcher) (?:of|at|in)) (.+)", text, re.I
    ):
        subtype = organization_subtype("", match[1])
        if subtype in {"laboratory", "university"} and _institution(match[1], subtype):
            yield Fact(subtype, match[1])
    interest_label = label in {"research interests", "research interest", "interest", "연구 관심 분야"}
    interest_statement = re.fullmatch(rf"(?:I am|{subject} is) interested in (.+)", text, re.I)
    if interest_label:
        topic = value
    elif interest_statement:
        topic = interest_statement[1]
    else:
        topic = text if _INTEREST.fullmatch(unit.section) else ""
    if _professional_value(topic, context, explicit_interest=interest_label or interest_statement is not None):
        yield Fact("interest", topic, relation=RelationKind.INTERESTED_IN)
    if label in {"activity", "활동"} and _professional_value(value, context):
        yield Fact("activity", value)
    if match := re.fullmatch(rf"(?:I|{subject}) participated in (.+?)(?: in ({_DATE}))?", text, re.I):
        temporal = _time("event", match[2]) if match[2] else None
        if (match[2] is None or temporal is not None) and _professional_value(match[1], context):
            yield Fact("participation", match[1], temporal=temporal, relation=RelationKind.PARTICIPATED_IN)
    if match := re.fullmatch(rf"(?:I|{subject}) was an? (.+?) from ({_DATE}) to ({_DATE})", text, re.I):
        if _role(_normalize(match[1])) and (temporal := _time("period", match[2], match[3])):
            yield Fact("role", match[1], temporal=temporal)
    if match := re.fullmatch(rf"As of ({_DATE}), (?:I am|{subject} is) an? (.+)", text, re.I):
        if _role(_normalize(match[2])) and (temporal := _time("as_of", match[1])):
            yield Fact("role", match[2], temporal=temporal)


def _extension(unit, context):
    text = _defined_value(unit.text)
    if _private_text(text) or unit.local is not None:
        return None
    label, separator, value = text.partition(":")
    if (separator and _PROFESSIONAL_EXTENSION.fullmatch(label) and _professional_value(value.strip(), context)
            and (unit.scope == "personal" or _PROJECT.fullmatch(unit.section))):
        return Fact("extension", value.strip(), label=label)
    # A bounded natural-language frame captures its object, not any substring of the sentence.
    prefix = r"(?:In addition to my [\w -]+ research,\s+)?"
    actor = rf"(?:I maintain|{re.escape(context.subject_name)} maintains)"
    if unit.scope == "personal" and (match := re.fullmatch(
        rf"{prefix}{actor} (?:an? |the )?(.+?)(?: for .+)?", text, re.I
    )):
        if _professional_value(match[1], context):
            return Fact("extension", match[1], label="Maintained resource")
    return None


def rule_proposals(context):
    return tuple(Proposal(fact.kind, fact.value, (unit,), fact.label, fact.temporal)
                 for unit in context.units for fact in _rule_facts(unit, context))


def _match(citation, proposal, context):
    facts = tuple(_rule_facts(citation, context))
    extension = _extension(citation, context)
    if extension is not None:
        facts += (extension,)
    return next((fact for fact in facts if (fact.kind, fact.value, fact.label, fact.temporal) ==
                 (proposal.kind, proposal.value, proposal.label, proposal.temporal)), None)


def _contradictions(context):
    """Explicit scoped denials can suppress a current fact supported elsewhere."""
    subject = re.escape(context.subject_name)
    for unit in context.units:
        text = _defined_value(unit.text)
        if unit.scope == "personal":
            if match := re.fullmatch(rf"(?:I am|{subject} is) not interested in (.+)", text, re.I):
                yield unit.scope, "interest", _normalize(match[1])
            if match := re.fullmatch(rf"(?:I am|{subject} is) (?:not|no longer) an? (.+)", text, re.I):
                if _role(_normalize(match[1])):
                    yield unit.scope, "role", _normalize(match[1])
        elif context.lab_name and (match := re.fullmatch(
            rf"{re.escape(context.lab_name)} does not (?:research|study|focus on) (.+)", text, re.I
        )):
            yield unit.scope, "research_field", _normalize(match[1])


def validate_proposals(context, pages, owned, rules, suggestions, diagnostics):
    scopes = set(context.units)
    grouped = {}
    singular = defaultdict(set)

    def validate(proposals, keys):
        for proposal in proposals:
            citations = proposal.citations
            if not citations or any(unit not in scopes for unit in citations):
                diagnostics.omitted["stale_context"] += 1
                continue
            scope = citations[0].scope
            if any(unit.scope != scope or not all(_span_valid(pages, span) for span in unit.evidence)
                   or (unit.scope == "personal" and (
                       unit.ownership_id not in owned or not all(
                           validate_region_evidence(pages[span.snapshot_id], owned[unit.ownership_id], span)
                           for span in unit.refs)))
                   for unit in citations):
                diagnostics.omitted["invalid_evidence"] += 1
                continue
            facts = tuple(_match(unit, proposal, context) for unit in citations)
            if facts[0] is None or any(fact != facts[0] for fact in facts):
                diagnostics.omitted["unsupported_candidate"] += 1
                continue

            fact = facts[0]
            latest = (fact.temporal[2] or fact.temporal[1]) if fact.temporal else None
            if latest and any(
                (captured_on := pages[span.snapshot_id].captured_on) is not None
                and latest > captured_on.isoformat()[:len(latest)]
                for unit in citations for span in unit.refs
            ):
                diagnostics.omitted["unsupported_temporal"] += 1
                continue
            value = fact.value if fact.kind == "email" else _normalize(fact.value)
            key = (scope, fact.kind, _normalize(fact.label or ""), value, fact.temporal, fact.relation)
            if key not in grouped:
                grouped[key] = (scope, fact, {})
            grouped[key][2].update(dict.fromkeys(citations))
            keys.add(key)
            if fact.kind in {"name", "role", "university", "laboratory", "lab_lead"}:
                # Explicitly dated past roles can coexist with the current role.
                singular[(scope, fact.kind, fact.temporal)].add(value)

    rule_keys, gateway_keys = set(), set()
    validate(rules, rule_keys)
    validate(suggestions, gateway_keys)
    conflicts = {slot for slot, values in singular.items() if len(values) > 1}
    diagnostics.omitted["conflict"] += len(conflicts)
    denied = set(_contradictions(context))
    accepted = []
    for key, (scope, fact, units) in grouped.items():
        if (scope, fact.kind, fact.temporal) in conflicts:
            continue
        if fact.temporal is None and (scope, fact.kind, _normalize(fact.value)) in denied:
            diagnostics.omitted["conflict"] += 1
            continue
        accepted.append((scope, fact, tuple(units)))
        if key in gateway_keys - rule_keys:
            diagnostics.hybrid_added += 1
    return accepted


TAXONOMY = {
    "name": ("identity", "name"), "role": ("identity", "role"),
    "laboratory": ("affiliation", "laboratory"), "university": ("affiliation", "university"),
    "email": ("contact", "email"), "interest": ("interest", None),
    "activity": ("activity", None), "participation": ("activity", None),
    "research_field": ("interest", "research_field"), "lab_lead": ("relationship", "lab_lead"),
}
ENDPOINT_KINDS = {
    RelationKind.PART_OF: EntityKind.UNIVERSITY,
    RelationKind.LED_BY: EntityKind.PERSON,
    RelationKind.RESEARCHES: EntityKind.RESEARCH_TOPIC,
    RelationKind.INTERESTED_IN: EntityKind.RESEARCH_TOPIC,
    RelationKind.PARTICIPATED_IN: EntityKind.ACTIVITY,
}

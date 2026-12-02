
"""Bounded person regions and original-text identity proofs."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field as dataclass_field, replace
from datetime import date, datetime
from urllib.parse import urldefrag, urljoin, urlsplit

from dfsa.contracts.common import IdentityStatus
from dfsa.modules.explorer._types import FetchProblem

from ._provenance import has_original_structure, link_has_original_href, original_link_image_alts
from ._structure import _HEADINGS, _INLINE, _Document, _chrome, _footer, _name, _normalize, _person, _property
from .llm_tasks import ImageAltReference, Reference, check_reference, image_attributes, valid_email_value

_NAME_LABELS = {"name", "이름", "성명"}
_ORG_LABELS = {"affiliation", "organization", "university", "소속", "대학교"}
_LAB_LABELS = {"lab", "laboratory", "연구실"}
_ALIAS_LABELS = {"alias", "english name", "korean name", "영문 이름", "한글 이름"}
_SECTIONS = {"education", "experience", "publications", "research", "research interests",
             "contact", "affiliation", "profile", "연구", "연락처", "연구 관심 분야",
             "research topics", "projects", "연구 주제", "프로젝트", "논문"}
_FIELDS = re.compile(r"\s*([^:：\n]+?)\s*[:：]\s*(.+?)\s*", re.S)
_PERSON_STATEMENT = re.compile(
    r"(.+?) (?:is (?:a member of|affiliated with)|works at|studies at) (.+?)[.]?", re.I
)
_ALIAS_STATEMENT = re.compile(r"(.+?) (?:is also known as|publishes as) (.+?)[.]?", re.I)
_LAB_STATEMENT = re.compile(r"(.+?) (?:is part of|belongs to|is a laboratory at) (.+?)[.]?", re.I)
_HOSTS_LAB_STATEMENT = re.compile(r"(.+?) hosts (.+?)[.]?", re.I)
_FOOTER_LAB_STATEMENT = re.compile(r"(.+?) at (.+?)[.]?", re.I)
_UNIVERSITY_NAME = re.compile(r"(?:[^\W\d_]+(?:[ '-][^\W\d_]+)* (?:University|College)|[가-힣 ]+대학교)", re.I)
_NON_ORGANIZATION = re.compile(
    r"\b(?:and|at|with|for|not|never|without|is|are|runs?|leads?|works?|studies|join\w*|"
    r"student|professor|director|contact|e-?mail|phone|tel|address|room|building|"
    r"street|road|avenue|campus|pi)\b", re.I,
)
_BRAND_CODE = r"[A-Z][A-Z0-9]{1,11}"
_COMPOSITE_BRAND = re.compile(rf"({_BRAND_CODE})-({_BRAND_CODE})")
_FOOTER_BRAND = re.compile(rf"(.+?) @ ({_BRAND_CODE})")
_BRAND_COPYRIGHT = re.compile(rf"©\s+[0-9]{{4}}\s+({_BRAND_CODE})-({_BRAND_CODE})[.]\s+"
                              r"(?i:All rights reserved)[.]")

# Review eligibility is broader than the explicit statements accepted as proof.
_REVIEW_PROSE = re.compile(r"(?P<owner>.+?) (?:is pursuing .+ at .+|is enrolled .+ at .+|is a .+? at .+|of .+ is not the .+ of .+)", re.I)
_STUDENT_AFFILIATION = re.compile(
    r"(?P<owner>.+?) is (?:pursuing (?:a )?(?:PhD|doctoral studies)|"
    r"enrolled as a doctoral student|a doctoral student) at (?P<org>.+?)[.]?", re.I,
)
_DIFFERENT_PERSON = re.compile(
    r"(?P<owner>.+?) of (?P<other_org>.+?) is not the "
    r"(?P<target>.+?) of (?P<org>.+?)[.]?", re.I,
)


_PARENTHETICAL = re.compile(r"([^()（）]+?)\s*[(（]([^()（）]+)[)）]")
_HANGUL_NAME = re.compile(r"[가-힣]{2,8}(?: [가-힣]{1,6})?")
_LATIN_NAME = re.compile(r"[A-Za-z][A-Za-z'’.-]*(?:[ ,]+[A-Za-z][A-Za-z'’.-]*){1,4}")
_TITLE_HEAD = re.compile(
    r"\b(?:intern|student|researcher|fellow|professor|assistant|associate|engineer|"
    r"manager|director|member|candidate|reviewer)\b[.]?$", re.I,
)
_ORG_CODE = re.compile(r"[A-Z][A-Z0-9&.-]{1,11}")
_SHARED_CONTAINER = {"people", "directory", "team", "members", "people-list", "team-list"}
_PROFILE_REVIEW = re.compile(
    r"^(?:I\b|저는\s).*(?:PhD|doctoral|stud\w*|enroll\w*|affiliat\w*|work\w*|소속|재학|박사|연구원)", re.I,
)
_PROFILE_AFFILIATION = re.compile(
    r"I am (?:pursuing a PhD at|a (?:PhD|doctoral) student at|affiliated with) (.+?)[.]?", re.I,
)


def _name_pair(value):
    match = _PARENTHETICAL.fullmatch(value.strip())
    if not match:
        return None
    left, right = (part.strip() for part in match.groups())
    if (_HANGUL_NAME.fullmatch(left) and _LATIN_NAME.fullmatch(right)
            or _LATIN_NAME.fullmatch(left) and _HANGUL_NAME.fullmatch(right)):
        return _normalize(left), _normalize(right)
    return None


def _organization_terms(value):
    match = _PARENTHETICAL.fullmatch(value.strip())
    if match:
        left, right = (part.strip() for part in match.groups())
        if _ORG_CODE.fullmatch(right) and not _ORG_CODE.fullmatch(left):
            return frozenset((_normalize(left),))
        if _ORG_CODE.fullmatch(left) and not _ORG_CODE.fullmatch(right):
            return frozenset((_normalize(right),))
        for korean, english in ((left, right), (right, left)):
            if (re.fullmatch(r"[가-힣 ]+대(?:학교)?", korean)
                    and re.fullmatch(r"[A-Za-z .-]+ (?:University|College)", english, re.I)):
                return frozenset((_normalize(korean), _normalize(english)))
    return frozenset()


def contains_name(text, names):
    normalized = _normalize(text)
    return any(re.search(rf"(?<!\w){re.escape(name)}(?!\w)", normalized) for name in names)


def _shared_container(block):
    classes = (dict(block.attributes).get("class") or "").casefold().split()
    return bool(_SHARED_CONTAINER.intersection(classes))

def organization_subtype(label, value):
    if label in _LAB_LABELS or re.search(r"\b(?:lab|laboratory)\b|연구실$", value, re.I):
        return "laboratory"
    if label in {"university", "대학교"} or re.search(r"\b(?:university|college)\b|대학교$", value, re.I):
        return "university"
    return None


@dataclass(frozen=True)
class Field:
    label: str
    value: str
    indices: tuple[int, ...]


@dataclass(frozen=True)
class Region:
    document_id: str
    anchor: int
    root: int
    name: str
    anchor_indices: tuple[int, ...]
    fields: tuple[Field, ...]
    minimal: bool = False
    joining: Joining | None = None
    directory_card: bool = False


@dataclass(frozen=True)
class Link:
    kind: str
    left: str
    right: str
    refs: frozenset[tuple[str, int, int]]
    variants: frozenset[str] = frozenset()
    lab_variants: frozenset[str] = frozenset()
    footer: bool = False

    def matches_organization(self, organizations):
        return self.right in organizations or not self.variants.isdisjoint(organizations)

    def matches_lab(self, names):
        return self.left in names or not self.lab_variants.isdisjoint(names)


@dataclass(frozen=True)
class CandidateAnchor:
    destination_id: str
    refs: tuple[Reference, ...]
    alias: Link | None


@dataclass(frozen=True)
class OrganizationReview:
    relationship: Link
    copyright: tuple[Reference, ...]
    header_alt: ImageAltReference
    footer_alt: ImageAltReference

    @property
    def attributes(self):
        return self.header_alt, self.footer_alt

    def lab_link(self, lab):
        return replace(self.relationship, refs=self.relationship.refs | {ref.location for ref in self.copyright},
                       lab_variants=self.relationship.lab_variants | {lab})


def references(doc, indices):
    return tuple(Reference(document_id=doc.source_id, block_id=doc.texts[i].block_id,
                           text_id=i, quote=doc.texts[i].raw_text)
                 for i in indices if doc.texts[i].raw_text.strip())


def _field(tree, unit, by_block):
    value = unit.value
    raw = "".join(tree.document.texts[i].raw_text for i in unit.indices).strip()
    match = _FIELDS.fullmatch(raw)
    if match:
        return Field(_normalize(match[1]), match[2], unit.indices)
    block = tree.blocks[unit.block_id]
    if block.tag == "dd" and (label_id := tree.previous_siblings.get(unit.block_id)) is not None:
        following = tree.next_siblings.get(unit.block_id)
        labels = by_block.get(label_id, ())
        if (tree.blocks[label_id].tag == "dt" and len(labels) == 1
                and (following is None or tree.blocks[following].tag == "dt")):
            return Field(labels[0].value.rstrip(":："), raw, labels[0].indices + unit.indices)
    for prop in ("name", "email", "affiliation", "jobTitle"):
        if _property(block, prop):
            return Field({"jobTitle": "role"}.get(prop, prop), raw, unit.indices)
    if valid_email_value(raw.removesuffix(".")):
        return Field("email", raw, unit.indices)
    if value:
        return Field("", raw, unit.indices)
    return None


def index_document(document, *, scope=None):
    tree = _Document(document)
    tree.scope = scope
    return tree



@dataclass
class Discovery:
    name_present: bool = False
    target_anchors: int = 0
    name_units: int = 0
    layouts: Counter = dataclass_field(default_factory=Counter)
    region_events: Counter = dataclass_field(default_factory=Counter)
    unit_decisions: dict[int, str] | None = None
    directory_structure: list[dict] | None = None


# Emit standard tag names only. Custom tags and attributes can contain identifiers.
_DIAGNOSTIC_TAGS = _INLINE | _HEADINGS | {
    "article", "aside", "body", "br", "dd", "div", "dl", "document", "dt", "footer",
    "header", "html", "li", "main", "nav", "ol", "p", "section", "table", "tbody",
    "td", "th", "thead", "tr", "ul",
}


def safe_structure_tag(tag):
    return tag if tag in _DIAGNOSTIC_TAGS else "other"


def _record_name_unit(trace, tree, unit, *, code, linked, bilingual):
    def safe_tag(bid):
        return safe_structure_tag(tree.blocks[bid].tag)

    tags = tuple(safe_tag(bid) for bid in tree.paths[unit.block_id][:8])
    text_tags = tuple(sorted({safe_tag(tree.document.texts[i].block_id) for i in unit.indices
                              if tree.document.texts[i].raw_text.strip()}))
    if trace.unit_decisions is not None:
        trace.unit_decisions[unit.indices[0]] = code
    trace.name_present = True
    trace.name_units += 1
    trace.layouts[(text_tags, tags, len(unit.indices) > 1, linked, bilingual, code)] += 1


def _known_display_name(raw, known_names, preferred=None):
    normalized = _normalize(raw)
    if normalized in known_names:
        return normalized
    pair = _name_pair(raw)
    if pair:
        if preferred in pair and preferred in known_names:
            return preferred
        return next((name for name in pair if name in known_names), None)
    return None

_ROLE_VALUE = re.compile(
    r"(?:(?:undergraduate|graduate|research) intern|intern|(?:PhD|doctoral|graduate|master['’]s) student|"
    r"postdoctoral fellow|research (?:assistant|fellow|engineer)|software engineer|lecturer)", re.I,
)
_PROFILE_JOIN = re.compile(
    r"(?P<owner>.+?)(?: joined |(?: is | am )(?:an? )?(?P<role>.+?) who joined )(?P<lab>[^.?!;]+)[.]?",
    re.I,
)
_JOIN_ITEM = re.compile(
    r"(?P<name>.+?)(?: join(?:ed|s) as |[,:–—-]\s+(?:join(?:ed|s) as )?| as )(?:an? )?(?P<role>.+?)[.]?", re.I,
)
_DATE_VALUE = (r"(?:\d{4}-\d{2}-\d{2}|(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|"
               r"Jul(?:y)?|Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?) "
               r"\d{1,2}, \d{4})")
_JOIN_INTRO = re.compile(
    rf"(?:on (?P<leading_date>{_DATE_VALUE}),\s+)?"
    r"(?:(?P<welcome>we (?:are (?:very )?happy to )?welcome our new (?:lab )?members who )"
    r"|(?:the )?(?P<deictic>following )?(?:new )?(?:members|students|researchers) )"
    rf"(?:have )?(?P<activity>joined (?P<lab>[^:;.!?]+?)(?: on (?P<date>{_DATE_VALUE}))?)"
    r"(?(welcome)[.!]?|[.:]?)",
    re.I,
)



@dataclass(frozen=True)
class Joining:
    intro_indices: tuple[int, ...]
    activity: str
    laboratory: str
    date: str | None


def _valid_join_date(value):
    try:
        if value[0].isdigit():
            date.fromisoformat(value)
        else:
            fmt = "%b %d, %Y" if len(value.split()[0]) == 3 else "%B %d, %Y"
            datetime.strptime(value, fmt)
    except ValueError:
        return False
    return True


def _laboratory_value(value):
    return bool(_ORG_CODE.fullmatch(value) or (
        organization_subtype("", value) == "laboratory"
        and re.fullmatch(r"[\w &'-]+", value)
        and re.search(r"(?:\b(?:lab|laboratory)|연구실)$", value, re.I)
        and not re.search(r"\b(?:with|alongside|joined|never|not)\b", value, re.I)
    ))


def _declared_section(tree, unit, representative):
    """A lower heading needs an actual body boundary or a labelled section."""
    tag = tree.blocks[unit.block_id].tag
    if tag not in _HEADINGS or int(tag[1]) <= int(tree.blocks[representative.block_id].tag[1]):
        return False
    if any(tree.blocks[bid].tag == "header" for bid in tree.paths[unit.block_id][1:]):
        return False
    block = tree.blocks[unit.block_id]
    parent = tree.blocks[block.parent_id]
    if parent.tag == "section" and tree.first_children.get(parent.block_id) == block.block_id:
        return True
    # A flat anchored section must introduce a body block. ID tokens alone
    # never imply ownership of fields in that body.
    marker = (dict(block.attributes).get("id") or "").casefold()
    following = tree.next_siblings.get(block.block_id)
    return bool(marker and marker == "-".join(unit.value.split()) and following is not None
                and tree.blocks[following].tag in {"p", "ul", "ol"})


def _profile_records(tree, subject, known_names, by_block):
    """Read an exact name and individually attributable fields in a local header."""
    doc = tree.document
    expected = _normalize(subject.name)
    sections = set()
    records = {}
    for unit in tree.units:
        if tree.blocks[unit.block_id].tag not in _HEADINGS:
            continue
        name_field = _field(tree, unit, by_block)
        name = _known_display_name(name_field.value, known_names, expected) if name_field else None
        if not name:
            continue
        path = tree.paths[unit.block_id]
        header = next((bid for bid in path if tree.blocks[bid].tag == "header"), None)
        native_header = header is not None
        if header is None:
            # A heading and a role in the first, bounded block can be a
            # profile header even on a page without a semantic header tag.
            header = tree.blocks[unit.block_id].parent_id
            if header is None or tree.blocks[header].tag not in {"div", "section"}:
                continue
            if next((item for item in tree.units if tree.inside(item.block_id, header)), None) != unit:
                continue
        if not any(tree.blocks[bid].tag == "main" for bid in path):
            continue
        root = tree.blocks[header].parent_id
        if root is None or tree.blocks[root].tag not in {"main", "article", "section", "div"}:
            continue
        if any(_shared_container(tree.blocks[bid]) or tree.blocks[bid].tag in {"li", "tr", "ul", "ol"}
               for bid in path):
            continue

        contents = [item for item in tree.units if tree.inside(item.block_id, root)]
        headings = [item for item in contents if tree.blocks[item.block_id].tag in _HEADINGS and item != unit]
        section_ids = {
            item.block_id for item in headings
            if not _known_display_name(item.value, known_names) and _declared_section(tree, item, unit)
        }
        if any(item.block_id not in section_ids for item in headings):
            continue
        if any(item != unit and (field := _field(tree, item, by_block)) and field.label in _NAME_LABELS
               for item in contents):
            continue
        if any(bid not in {root, header} and (_person(tree.blocks[bid]) or _shared_container(tree.blocks[bid]))
               for bid in tree.descendants[root]):
            continue

        roles = []
        for item in contents:
            if item == unit or not tree.inside(item.block_id, header):
                continue
            field = _field(tree, item, by_block)
            if not field:
                continue
            if field.label == "role" and _ROLE_VALUE.fullmatch(field.value):
                roles.append(field)
            elif not field.label and _ROLE_VALUE.fullmatch(field.value) and all(
                tree.blocks[doc.texts[i].block_id].tag in _INLINE
                for i in item.indices if doc.texts[i].raw_text.strip()
            ):
                roles.append(Field("role", field.value, item.indices))
        if not native_header and len(roles) != 1:
            continue
        affiliations = []
        for item in contents:
            if tree.blocks[item.block_id].tag != "p" or tree.inside(item.block_id, header):
                continue
            if len(item.indices) != 1:
                continue
            raw = doc.texts[item.indices[0]].raw_text.strip()
            if not (joined := _PROFILE_JOIN.fullmatch(raw)):
                continue
            owner, role, laboratory = (joined[key] for key in ("owner", "role", "lab"))
            if not _laboratory_value(laboratory) or (role and not _ROLE_VALUE.fullmatch(role)):
                continue
            if _normalize(owner) == "i":
                parent = tree.blocks[item.block_id].parent_id
                preceding = tree.previous_siblings.get(item.block_id)
                heading = tree.first_children.get(parent) if parent != root else preceding
                declared_bio = any(
                    section.block_id == heading
                    and (set(section.value.split()) & {"bio", "biography"})
                    and set(section.value.split()) <= {"short", "brief", "bio", "biography"}
                    for section in headings if section.block_id in section_ids
                )
                if not declared_bio:
                    continue
            elif _known_display_name(owner, known_names, expected) != name:
                continue
            affiliations.append(Field("lab", laboratory, item.indices))

        # A header-only identity mention still needs the ordinary verification path.
        if not affiliations:
            continue
        lab_names = {_normalize(field.value) for field in affiliations}
        local_fields = [_field(tree, item, by_block) for item in contents]
        if any(field and (
            field.label in _LAB_LABELS and _normalize(field.value) not in lab_names
            or (subject.email and field.label in {"email", "e-mail", "이메일", "전자 우편"}
                and valid_email_value(field.value.removesuffix("."))
                and _normalize(field.value.removesuffix(".")) != _normalize(str(subject.email)))
            or (not field.label and contains_name(field.value, lab_names)
                and re.search(r"\b(?:not|never|no longer)\b|n['’]t\b", field.value, re.I)
                and re.search(r"\b(?:join\w*|affiliat\w*)\b", field.value, re.I))
        ) for field in local_fields):
            continue
        fields = (Field("name", name_field.value, unit.indices), *roles[:1], *affiliations)
        sections.update(section_ids)
        if len(roles) > 1:
            fields = tuple(field for field in fields if field.label != "role")
        records[unit.block_id] = Region(doc.source_id, unit.block_id, header, name, unit.indices, fields, minimal=True)
    return records, sections


def _news_record(tree, unit, known_names, expected, by_block):
    """Bind one named item to an immediately preceding, explicitly collective statement."""
    if tree.blocks[unit.block_id].tag != "li":
        return None
    raw_item = "".join(tree.document.texts[i].raw_text for i in unit.indices).strip()
    if not (item := _JOIN_ITEM.fullmatch(raw_item)):
        return None
    owner = _known_display_name(item["name"], known_names, expected)
    if not owner or not _ROLE_VALUE.fullmatch(item["role"]):
        return None
    item_id = unit.block_id
    parent = tree.blocks[item_id].parent_id
    if parent is None or tree.blocks[parent].tag not in {"ul", "ol"}:
        return None
    if any(tree.blocks[bid].tag in {"ul", "ol", "li"} for bid in tree.paths[parent][1:]):
        return None
    if any(other != unit and tree.inside(other.block_id, item_id) for other in tree.units):
        return None
    previous = tree.previous_siblings.get(parent)
    if previous is None or tree.blocks[previous].tag != "p" or len(by_block.get(previous, ())) != 1:
        return None
    intro = by_block[previous][0]
    if len(intro.indices) != 1:
        return None
    raw = tree.document.texts[intro.indices[0]].raw_text.strip()
    if not (shared := _JOIN_INTRO.fullmatch(raw)) or not (
        shared["welcome"] or shared["deictic"] or raw.endswith(":")
    ):
        return None
    dates = [shared[key] for key in ("leading_date", "date") if shared[key]]
    if len(dates) > 1 or any(not _valid_join_date(value) for value in dates) or not _laboratory_value(shared["lab"]):
        return None
    joining = Joining(intro.indices, shared["activity"], shared["lab"], dates[0] if dates else None)
    return Region(tree.document.source_id, item_id, item_id, owner, unit.indices,
                  (Field("role", item["role"], unit.indices),), minimal=True, joining=joining)


def discover(tree, subject, known_names, diagnostic=None, *, acquired_urls=(), final_documents=None):
    by_block = {}
    for unit in tree.units:
        by_block.setdefault(unit.block_id, []).append(unit)
    expected = _normalize(subject.name)
    profiles, sections = _profile_records(tree, subject, known_names, by_block)
    explicit_records = list(profiles.values())
    names = []
    seen_containers = set()
    link_units = {}
    for link in tree.document.links:
        indices = tuple(i for i in link.text_indices if tree.document.texts[i].raw_text.strip())
        if indices and (destination := _link_destination(tree.document, link, scope=tree.scope)):
            link_units.setdefault(indices, set()).add(destination)
    named_link_indices = {
        i for link in tree.document.links
        if diagnostic and _named_link(tree.document, link, known_names)
        for i in link.text_indices
    }
    for unit in tree.units:
        containers = {bid for bid in tree.paths[unit.block_id]
                      if _person(tree.blocks[bid]) or tree.blocks[bid].tag in {"article", "li", "tr"}}
        leading = containers - seen_containers
        seen_containers.update(containers)
        leads_profile = any(_person(tree.blocks[bid]) for bid in leading)
        visible_indices = tuple(i for i in unit.indices if tree.document.texts[i].raw_text.strip())
        destinations = link_units.get(visible_indices, ())
        leads_linked_entry = bool(destinations) and (
            any(tree.blocks[bid].tag == "article" for bid in leading)
            or (any(tree.blocks[bid].tag in {"li", "tr"} for bid in leading)
                and any(url in acquired_urls and url != tree.document.final_url for url in destinations))
        )
        name = _name(unit, tree, expected)
        if name in _SECTIONS or unit.block_id in sections:
            name = None
        field = _field(tree, unit, by_block)
        if not field:
            continue
        if field.label:
            name = (_normalize(field.value) if field.label in _NAME_LABELS | {"author", "speaker"} else None)
        raw_parts = [tree.document.texts[index].raw_text for index in unit.indices]
        joined = " ".join(raw_parts)
        displayed = (_known_display_name(field.value, known_names, expected)
                     or _known_display_name(joined, known_names, expected))
        # A name-only leading unit can be an inline link or a split text run.
        if name or (not field.label and displayed and (leads_profile or leads_linked_entry)):
            name = displayed or name
        elif not field.label:
            match = _PERSON_STATEMENT.fullmatch(field.value) or _ALIAS_STATEMENT.fullmatch(field.value)
            if match and _normalize(match[1]) in known_names:
                name = _normalize(match[1])
        news = _news_record(tree, unit, known_names, expected, by_block)
        if news is not None:
            explicit_records.append(news)
            name = news.name
        elif unit.block_id in profiles:
            name = profiles[unit.block_id].name
        elif name:
            names.append((unit, name))
        if diagnostic and (displayed or contains_name(field.value, known_names)
                           or contains_name(joined, known_names)):
            if name in known_names:
                code = "anchor"
                diagnostic.target_anchors += 1
            elif name:
                code = "different_anchor_name"
            elif field.label:
                code = "not_a_name_field"
            elif displayed and containers and not leading:
                code = "not_leading_in_person_entry"
            elif displayed and destinations and any(tree.blocks[bid].tag in {"li", "tr"} for bid in leading):
                code = "linked_destination_not_acquired"
            elif displayed:
                code = "no_leading_person_or_linked_entry"
            else:
                code = "mention_only"
            _record_name_unit(
                diagnostic, tree, unit, code=code,
                linked=any(i in named_link_indices for i in unit.indices),
                bilingual=bool(_name_pair(field.value) or _name_pair(joined)),
            )

    if diagnostic:
        for record in explicit_records:
            diagnostic.region_events["bounded_joining_item" if record.joining else "bounded_profile_header"] += 1
    regions = explicit_records.copy()
    for anchor, name in names:
        events = diagnostic.region_events if diagnostic and name in known_names else None
        roots = tree.roots(anchor)
        if not roots:
            if events is not None:
                events["no_structural_root"] += 1
            continue
        root = None
        for candidate in roots:
            block = tree.blocks[candidate]
            if _shared_container(block):
                if events is not None:
                    events["shared_container_boundary"] += 1
                break
            descendants = tree.descendants[candidate]
            if (any(other != anchor and other.block_id in descendants for other, _ in names)
                    or any(region.anchor in descendants for region in explicit_records)):
                if events is not None:
                    events["competing_name_boundary"] += 1
                break
            if candidate in tree.ambiguous_lists or any(
                bid != candidate and (
                    _person(tree.blocks[bid]) or _chrome(tree.blocks[bid]) or _shared_container(tree.blocks[bid])
                    or tree.blocks[bid].tag in {"article", "li", "tr"} or bid in tree.named_lists
                ) for bid in descendants
            ):
                if events is not None:
                    events["nested_or_mixed_boundary"] += 1
                break
            if _person(block) or block.tag in {"article", "li", "tr"}:
                root = candidate
                break
            if root is None or root == anchor.block_id:
                root = candidate
        if root is None or (root == anchor.block_id
                            and tree.blocks[root].tag not in {"article", "li", "tr"}
                            and not _person(tree.blocks[root])):
            # Fall back only to the named statement itself, never a rejected container's descendants.
            field = _field(tree, anchor, by_block)
            if not _PERSON_STATEMENT.fullmatch(field.value):
                if events is not None:
                    events["no_bounded_person_region"] += 1
                continue
            regions.append(Region(tree.document.source_id, anchor.block_id, anchor.block_id,
                                  name, anchor.indices, (field,)))
            if events is not None:
                events["bounded_statement_only"] += 1
            continue
        fields = tuple(field for unit in tree.units if unit.block_id in tree.descendants[root]
                       if (field := _field(tree, unit, by_block)) is not None)
        regions.append(Region(tree.document.source_id, anchor.block_id, root, name,
                              anchor.indices, fields))
        if events is not None:
            events["created"] += 1
    if final_documents and not any(region.name in known_names for region in regions):
        regions.extend(_directory_records(tree, known_names, expected, by_block, final_documents, diagnostic))
    return tuple(regions)


def _lab_pair(value):
    if not (pair := _PARENTHETICAL.fullmatch(value.strip())):
        return None
    long, short = (part.strip() for part in pair.groups())
    if _ORG_CODE.fullmatch(long):
        long, short = short, long
    if _ORG_CODE.fullmatch(short) and organization_subtype("", long) == "laboratory":
        return long, short
    return None


def _link(doc, kind, left, right, indices, *, footer=False):
    refs = references(doc, indices)
    if not refs or any(not check_reference({doc.source_id: doc}, ref).quote_matches for ref in refs):
        return None
    variants = _organization_terms(right) if kind in {"person_org", "lab_org"} else frozenset()
    lab_variants = frozenset()
    if kind == "lab_org" and (pair := _lab_pair(left)):
        lab_variants = frozenset(_normalize(name) for name in pair)
        if footer:
            left = pair[0]
    return Link(kind, _normalize(left), _normalize(right), frozenset(ref.location for ref in refs),
                variants, lab_variants, footer)


def _named_laboratory(value):
    return (_laboratory_value(value) and not _NON_ORGANIZATION.search(value)
            and re.search(r"\s(?:lab|laboratory)$|[가-힣]연구실$", value, re.I))


def context_links(tree, stages=None):
    """Only explicit relationships; context alone grants no extraction scope."""
    links = []
    footer_units = tree.footer_units()
    if stages is not None:
        stages["footer_texts"] = sum(len(unit.indices) for unit in footer_units)
    for footer, units in ((False, tree.units), (True, footer_units)):
        links.extend(_context_links(tree, units, footer, stages))
    return links


def _context_links(tree, units, footer, stages):
    for unit in units:
        raw = "".join(tree.document.texts[i].raw_text for i in unit.indices).strip()
        if not footer and (alias := _ALIAS_STATEMENT.fullmatch(raw)):
            if link := _link(tree.document, "alias", *alias.groups(), unit.indices):
                yield link
        relation = _LAB_STATEMENT.fullmatch(raw)
        if relation is None and (reverse := _HOSTS_LAB_STATEMENT.fullmatch(raw)):
            university, lab = reverse.groups()
            if (_named_laboratory(lab) and _UNIVERSITY_NAME.fullmatch(university)
                    and not _NON_ORGANIZATION.search(university)):
                if link := _link(tree.document, "lab_org", lab, university, unit.indices, footer=footer):
                    yield link
        if footer:
            relation = relation or _FOOTER_LAB_STATEMENT.fullmatch(raw)
            if relation:
                lab, university = relation.groups()
                pair = _lab_pair(lab)
                university_names = _organization_terms(university) or {_normalize(university)}
                if (not _named_laboratory(pair[0] if pair else lab)
                        or not all(_UNIVERSITY_NAME.fullmatch(name) and not _NON_ORGANIZATION.search(name)
                                   for name in university_names)):
                    continue
                if stages is not None:
                    stages["footer_lab_org_statements"] += 1
        if relation and (link := _link(tree.document, "lab_org", *relation.groups(), unit.indices, footer=footer)):
            if stages is not None and footer:
                stages["footer_lab_org_original_verified"] += 1
                stages["explicit_lab_aliases"] += bool(link.lab_variants)
            yield link
        if (pair := _lab_pair(raw.removesuffix("."))) and _named_laboratory(pair[0]) and not any(
            _person(tree.blocks[bid]) or tree.blocks[bid].tag in {"li", "tr"}
            for bid in tree.paths[unit.block_id]
        ):
            if link := _link(tree.document, "lab_alias", *pair, unit.indices, footer=footer):
                if stages is not None:
                    stages["explicit_lab_aliases"] += 1
                yield link


def matching_footer_links(context, labs):
    """Require a unique explicit expansion, carrying separate alias citations into the proof."""
    relations = [link for link in context if link.kind == "lab_org" and link.footer]
    aliases = [link for link in context if link.kind == "lab_alias"]
    expansions = {}
    for link in relations:
        for short in link.lab_variants - {link.left}:
            expansions.setdefault(short, set()).add(link.left)
    for alias in aliases:
        expansions.setdefault(alias.right, set()).add(alias.left)
    unambiguous = {short for short in labs if len(expansions.get(short, ())) == 1}
    for link in relations:
        if link.matches_lab(unambiguous | (labs & {link.left})):
            yield link
        else:
            for alias in aliases:
                if alias.left == link.left and alias.right in unambiguous:
                    yield replace(link, refs=link.refs | alias.refs,
                                  lab_variants=link.lab_variants | {alias.right})


def _image_resource(document, src, has_base):
    """Resolve a conservative same-origin resource key without any image request."""
    if (not re.fullmatch(r"[A-Za-z0-9._~:/-]+", src)
            or (has_base and not urlsplit(src).scheme)):
        return None
    try:
        base = urlsplit(document.final_url)
        image = urlsplit(urljoin(document.final_url, src))
        base_port = base.port if base.port is not None else 443
        image_port = image.port if image.port is not None else 443
        if (base.scheme != "https" or not base.hostname or base.username is not None
                or image.scheme != "https" or image.username is not None
                or (image.hostname, image_port) != (base.hostname, base_port)
                or not image.path or "//" in image.path or {".", ".."}.intersection(image.path.split("/"))):
            return None
    except ValueError:
        return None
    return image.hostname, image_port, image.path


def _brand_logos(tree, stages):
    # Organization logos must be in a site-level landmark, outside person content.
    has_base = re.search(r"<base\b", tree.document.html_text, re.I) is not None
    for block in tree.document.blocks:
        if block.tag != "img":
            continue
        path = [tree.blocks[bid] for bid in tree.paths[block.block_id][1:]]
        landmarks = [ancestor for ancestor in path if _footer(ancestor) or ancestor.tag == "header"
                     or "banner" in (dict(ancestor.attributes).get("role") or "").casefold().split()]
        if len(landmarks) != 1 or any(
            _person(ancestor) or ancestor.tag in {"article", "address", "aside"} for ancestor in path
        ):
            continue
        (landmark,) = landmarks
        if any(ancestor.tag in {"section", "main"} or _chrome(ancestor)
               for ancestor in path[path.index(landmark) + 1:]):
            continue
        stages["logo_image_blocks"] += 1
        attributes = image_attributes(tree.document, block.block_id)
        if attributes is None:
            continue
        src, alt = attributes
        stages["logo_attributes_verified"] += 1
        if (resource := _image_resource(tree.document, src, has_base)) is not None:
            yield resource, _footer(landmark), landmark.block_id, ImageAltReference(
                document_id=tree.document.source_id, block_id=block.block_id, attribute="alt", quote=alt,
            )


def _copyright_claims(tree):
    for unit in tree.footer_units():
        raw = "".join(tree.document.texts[i].raw_text for i in unit.indices).strip()
        if (claim := _BRAND_COPYRIGHT.fullmatch(raw)):
            refs = references(tree.document, unit.indices)
            if refs and all(check_reference({tree.document.source_id: tree.document}, ref).quote_matches for ref in refs):
                yield claim.groups(), unit.block_id, refs


def organization_review(trees, source_ids, site_links, lab, organizations, stages=None):
    """Find one coherent, source-backed logo claim for a News lab abbreviation."""
    stages = stages if stages is not None else Counter()
    if any((link.kind == "lab_alias" and link.right == lab)
           or (link.kind == "lab_org" and lab in link.lab_variants) for link in site_links):
        return None
    all_alts = {}
    page_logos = {}
    for sid in source_ids:
        groups = page_logos[sid] = {}
        for resource, footer, root, ref in _brand_logos(trees[sid], stages):
            all_alts.setdefault((resource, footer), set()).add(ref.quote)
            groups.setdefault((resource, footer), []).append((root, ref))

    candidates, interpretations = [], set()
    relationships = [link for link in site_links if link.kind == "lab_org"]
    for sid, groups in page_logos.items():
        tree = trees[sid]
        copyright_claims = tuple(_copyright_claims(tree)) if groups else ()
        for (resource, footer), headers in groups.items():
            if footer or (resource, True) not in groups:
                continue
            for _, header in headers:
                stages["logo_same_image_pairs"] += 1
                short = _COMPOSITE_BRAND.fullmatch(header.quote)
                if short is None or _normalize(short[1]) != lab:
                    continue
                stages["logo_news_code_matches"] += 1
                if any(len(all_alts[resource, role]) != 1 for role in (False, True)):
                    stages["logo_conflicts"] += 1
                    return None
                for root, footer_alt in groups[resource, True]:
                    long = _FOOTER_BRAND.fullmatch(footer_alt.quote)
                    if not long or not _named_laboratory(long[1]):
                        continue
                    full_name = _normalize(long[1])
                    interpretations.add((full_name, short[2], long[2]))
                    if long[2] != short[2]:
                        continue
                    stages["logo_abbreviation_matches"] += 1
                    copyrights = []
                    for codes, block, refs in copyright_claims:
                        if tree.inside(block, root) and codes[0] == short[1]:
                            if codes != short.groups():
                                stages["logo_conflicts"] += 1
                                return None
                            stages["logo_copyright_matches"] += 1
                            copyrights.append(refs)
                    named = [link for link in relationships if link.matches_lab({full_name})]
                    in_footer = [link for link in named if link.footer and all(
                        source == sid and tree.inside(block, root) for source, block, _ in link.refs
                    )]
                    stages["logo_lab_name_matches"] += len(in_footer)
                    if not any(link.matches_organization(organizations) for link in in_footer):
                        continue
                    if any(not link.matches_organization(organizations) for link in named):
                        stages["logo_conflicts"] += 1
                        return None
                    stages["logo_organization_name_matches"] += len(in_footer)
                    candidates.extend(OrganizationReview(link, refs, header, footer_alt)
                                      for refs in copyrights for link in in_footer)
    if len(interpretations) > 1:
        stages["logo_conflicts"] += 1
        return None
    return min(candidates, default=None, key=lambda item: (
        len(item.relationship.refs) + len(item.copyright), item.header_alt.location, item.footer_alt.location,
        sorted(item.relationship.refs),
    ))


def other_joining_names(tree, region):
    """Keep peer names out of organization quotations for the focus item."""
    parent = tree.blocks[region.anchor].parent_id
    names = set()
    for unit in tree.units:
        block = tree.blocks[unit.block_id]
        if block.parent_id != parent or block.tag != "li" or block.block_id == region.anchor:
            continue
        raw = "".join(tree.document.texts[i].raw_text for i in unit.indices).strip()
        if (item := _JOIN_ITEM.fullmatch(raw)) and _ROLE_VALUE.fullmatch(item["role"]):
            name = item["name"]
            names.update(_name_pair(name) or (
                (_normalize(name),) if _LATIN_NAME.fullmatch(name) or _HANGUL_NAME.fullmatch(name) else ()
            ))
    return names


def region_links(doc, region):
    links = []
    if region.joining is not None:
        link = _link(doc, "person_lab", region.name, region.joining.laboratory,
                     region.anchor_indices + region.joining.intro_indices)
        if link:
            links.append(link)
    for field in region.fields:
        if field.indices == region.anchor_indices:
            spaced = " ".join(doc.texts[index].raw_text for index in field.indices)
            pair = _name_pair(field.value) or _name_pair(spaced)
            if region.joining:
                raw_item = "".join(doc.texts[i].raw_text for i in field.indices).strip()
                if item := _JOIN_ITEM.fullmatch(raw_item):
                    pair = _name_pair(item["name"])
            if pair and (link := _link(doc, "alias", pair[0], pair[1], field.indices)):
                links.append(link)
        label, right = field.label, field.value
        subject = region.name
        if label in _ORG_LABELS | _LAB_LABELS:
            kind = "person_lab" if organization_subtype(label, right) == "laboratory" else "person_org"
        elif label in _ALIAS_LABELS:
            kind = "alias"
        elif label in {"email", "e-mail", "이메일", "전자 우편"} and valid_email_value(right.removesuffix(".")):
            kind, right = "email", right.removesuffix(".")
        elif not label and (match := _PERSON_STATEMENT.fullmatch(right)) and _normalize(match[1]) == subject:
            right = match[2]
            kind = "person_lab" if organization_subtype("", right) == "laboratory" else "person_org"
        else:
            continue
        indices = tuple(dict.fromkeys(region.anchor_indices + field.indices))
        if link := _link(doc, kind, subject, right, indices):
            links.append(link)
    return links


def standalone_profile(tree, region):
    """Require an explicit profile and no other substantive document body."""
    if region.minimal:
        return False
    root = tree.blocks[region.root]
    attributes = dict(root.attributes)
    classes = set((attributes.get("class") or "").casefold().split())
    schema_person = (attributes.get("itemtype") or "").rstrip("/") in {
        "https://schema.org/Person", "http://schema.org/Person",
    }
    if not (classes & {"profile", "profile-card", "personal-profile"} or schema_person):
        return False
    for bid in tree.paths[region.root]:
        block = tree.blocks[bid]
        if block.tag in {"ul", "ol", "li", "table", "tbody", "tr"} or _shared_container(block):
            return False
    if any(_person(block) and bid != region.root for bid, block in tree.blocks.items()):
        return False
    return all(tree.inside(unit.block_id, region.root) for unit in tree.units)

def review_context(doc, region, *, standalone=False):
    """Provide bounded, target-attributed identity prose before judging a link."""
    for field in region.fields:
        if field.label or len(field.indices) != 1:
            continue
        match = _REVIEW_PROSE.fullmatch(field.value)
        if (match and _normalize(match["owner"]) == region.name
                or standalone and _PROFILE_REVIEW.search(field.value)):
            yield references(doc, field.indices)[0]


def cited_affiliations(doc, region, citations, *, standalone=False):
    for ref in citations:
        raw = ref.quote.strip()
        match = _STUDENT_AFFILIATION.fullmatch(raw)
        first_person = _PROFILE_AFFILIATION.fullmatch(raw) if standalone else None
        organization = match["org"] if match and _normalize(match["owner"]) == region.name else None
        if organization is None and first_person:
            organization = first_person[1]
        if organization:
            indices = tuple(dict.fromkeys((*region.anchor_indices, ref.text_id)))
            if link := _link(doc, "person_org", region.name, organization, indices):
                yield link


def disambiguates(subject, region, refs, organizations=None):
    organizations = organizations or frozenset({_normalize(subject.organization)})
    name = _normalize(subject.name)
    for ref in refs:
        match = _DIFFERENT_PERSON.fullmatch(ref.quote.strip())
        if match and (
            _normalize(match["owner"]) == region.name and _normalize(match["target"]) == name
            and _normalize(match["org"]) in organizations and _normalize(match["other_org"]) not in organizations
            and organization_subtype("", match["other_org"]) == "university"
        ):
            return True
    return False


def aliases(subject, links):
    name = _normalize(subject.name)
    return {name} | {
        link.right if link.left == name else link.left for link in links
        if link.kind == "alias" and name in (link.left, link.right)
    }


def local_status(subject, region, links, organizations=None):
    organizations = organizations or frozenset({_normalize(subject.organization)})
    name = _normalize(subject.name)
    email = _normalize(str(subject.email)) if subject.email else None
    emails = {link.right for link in links if link.kind == "email"}
    orgs = [link for link in links if link.kind == "person_org"]
    if (email and emails - {email}) or len(emails) > 1 or any(not link.matches_organization(organizations) for link in orgs):
        return IdentityStatus.UNCERTAIN, True
    if region.name == name and (orgs or email in emails):
        return IdentityStatus.CONFIRMED, False
    return IdentityStatus.UNCERTAIN, False


def proof(subject, region, local, context, cited, organizations=None):
    """Accept a cited name plus affiliation chain of at most three explicit edges."""
    organizations = organizations or frozenset({_normalize(subject.organization)})
    context = [link for link in context if link.refs <= cited]
    local = [link for link in local if link.refs <= cited]
    if region.name not in aliases(subject, context + local):
        return False
    labs = {link.right for link in local if link.kind == "person_lab"}
    return any(link.kind == "person_org" and link.matches_organization(organizations) for link in local) or any(
        link.kind == "lab_org" and link.matches_lab(labs) and link.matches_organization(organizations) for link in context
    )


def _link_destination(doc, link, *, scope=None):
    if not link_has_original_href(doc, link):
        return None
    try:
        if not urlsplit(link.href).scheme and re.search(r"<base\b", doc.html_text, re.I):
            return None
        destination = urldefrag(urljoin(doc.final_url, link.href)).url
        if scope is not None:
            return scope.prepare(destination)
        parts = urlsplit(destination)
    except (FetchProblem, ValueError):
        return None
    if parts.scheme == "https" and parts.hostname and parts.username is None and parts.password is None:
        return destination
    return None


def _original_link_labels(doc, link):
    refs = references(doc, link.text_indices)
    raw = "".join(doc.texts[i].raw_text for i in link.text_indices)
    if (not refs or link.text != raw
            or any(not check_reference({doc.source_id: doc}, ref).quote_matches for ref in refs)):
        return ()
    return raw, " ".join(ref.quote for ref in refs)


def _named_link_label(doc, link, names):
    return next((value for value in _original_link_labels(doc, link)
                 if _known_display_name(value, names)), None)


def _named_link(doc, link, names):
    return _named_link_label(doc, link, names) is not None


def _visible_links(tree):
    doc = tree.document
    visible = {i for unit in tree.units for i in unit.indices}
    for link in doc.links:
        destination = _link_destination(doc, link)
        if (destination is None or not set(link.text_indices) <= visible
                or any(_chrome(tree.blocks[bid]) for bid in tree.paths[link.block_id])
                or any(not tree.inside(doc.texts[i].block_id, link.block_id) for i in link.text_indices)):
            continue
        block = tree.blocks[link.block_id]
        if block.tag != "a" or block.attributes == link.attributes:
            yield link, destination


def _acquired_links(tree, destinations):
    if tree.scope is None or not tree.scope.contains(tree.document.final_url):
        return
    for link, _ in _visible_links(tree):
        destination = _link_destination(tree.document, link, scope=tree.scope)
        matches = destinations.get(destination, ())
        if len(matches) == 1 and matches[0] != tree.document.source_id:
            yield link, matches[0]


def _link_owner(labels):
    for label in labels:
        label = " ".join(label.split())
        if (not label or _generic_heading(_normalize(label)) or _ROLE_VALUE.fullmatch(label)
                or re.fullmatch(r"(?:(?:view|read|open|visit) )?(?:profile|bio|biography|details)|"
                                r"(?:read|learn) more|프로필 보기|더 보기", label, re.I)
                or organization_subtype("", label)):
            continue
        if pair := _name_pair(label):
            return frozenset(pair)
        if _LATIN_NAME.fullmatch(label) or _HANGUL_NAME.fullmatch(label):
            return frozenset({_normalize(label)})
    return frozenset()


def _person_links(tree, links):
    for link, destination in links:
        labels = _original_link_labels(tree.document, link)
        if owners := _link_owner(labels):
            yield link, destination, labels, owners


def _image_link_owners(document, link):
    labels = original_link_image_alts(document, link)
    owners = set()
    for values in labels:
        if len(values) > 1:
            return None
        if values and values[0]:
            owners.update(_link_owner(values))
    return frozenset(owners)


def directory_link_owners(tree, destinations):
    """Index verified visible person-like links to distinguish competing owners."""
    for link, destination in _acquired_links(tree, destinations):
        labels = _original_link_labels(tree.document, link)
        image_owners = _image_link_owners(tree.document, link)
        owners = _link_owner(labels) | (image_owners or frozenset())
        if owners:
            yield link, destination, labels, owners


def _directory_nested_boundaries(tree, root):
    for bid in tree.descendants[root]:
        if bid == root:
            continue
        child = tree.blocks[bid]
        for reason, matches in (
            ("nested_chrome", _chrome(child)),
            ("nested_person", _person(child)),
            ("nested_shared", _shared_container(child)),
            ("nested_structural_boundary", child.tag in {"article", "li", "tr", "address"}),
            ("nested_named_list", bid in tree.named_lists),
        ):
            if matches:
                yield reason


@dataclass(frozen=True)
class DirectoryCard:
    anchor: int
    root: int
    name: str
    label: str
    indices: tuple[int, ...]


def _directory_card(tree, names, expected, destinations, events, structure):
    doc = tree.document
    links = tuple(_person_links(tree, _visible_links(tree)))
    named = [(link, url, label) for link, url, labels, _ in links
             if (label := next((value for value in labels if _known_display_name(value, names, expected)), None))]
    if not named:
        return None, None
    allowed = {id(candidate) for candidate, _ in _acquired_links(tree, destinations)}
    targets = [(link, url, label) for link, url, label in named if id(link) in allowed]
    if not targets:
        events["directory_destination_unavailable"] += 1
        return None, None
    if len(targets) != 1:
        events["directory_competing_owner"] += 1
        return None, None
    events["directory_unique_destination"] += 1
    link, _, label = targets[0]
    destination = _link_destination(doc, link, scope=tree.scope)
    display_names = names | set(_name_pair(label) or ())
    if any(peer is not link and (_link_destination(doc, peer, scope=tree.scope) == destination
                                 or not owners.isdisjoint(display_names))
           for peer, _, _, owners in links):
        events["directory_competing_owner"] += 1
        return None, None
    indices = tuple(ref.text_id for ref in references(doc, link.text_indices))
    for root in tree.paths[link.block_id]:
        block = tree.blocks[root]
        if _shared_container(block) or _chrome(block) or block.tag in {"main", "body", "html", "document"}:
            reason = ("shared" if _shared_container(block) else "chrome" if _chrome(block) else "page_root")
            events[f"directory_ancestor_{reason}"] += 1
            break
        family = {"div", "section", "article"} if block.tag in {"div", "section", "article"} else {block.tag}
        if block.tag not in {"div", "section", "article", "li", "tr"} or block.parent_id is None:
            continue
        # Peer cards must be different direct children of this parent. Internal wrappers may differ.
        repeated = False
        for peer, _, _, _ in links:
            path = tree.paths[peer.block_id]
            if peer is link or root in path or block.parent_id not in path:
                continue
            position = path.index(block.parent_id)
            if position and tree.blocks[path[position - 1]].tag in family:
                repeated = True
                break
        if not repeated:
            continue
        events["directory_repeat_found"] += 1
        descendants = tree.descendants[root]
        additional = sum(peer is not link and peer.block_id in descendants for peer, _, _, _ in links)
        nested = tuple(_directory_nested_boundaries(tree, root))
        row = None
        if structure is not None and len(structure) < 12:
            path = tree.paths[link.block_id]
            row = {
                "link_to_card_tags": [safe_structure_tag(tree.blocks[bid].tag)
                                      for bid in path[:min(path.index(root) + 1, 12)]],
                "card_depth": path.index(root),
                "block_tags": dict(Counter(
                    tag if tag == "address" else safe_structure_tag(tag)
                    for tag in (tree.blocks[bid].tag for bid in descendants)
                )),
                "additional_links": sum(other is not link and other.block_id in descendants for other in doc.links),
                "additional_person_links": additional,
                "name_original_verified": True,
                "nested_boundaries": dict(Counter(nested)),
                "accepted_fields": {"name": 1},
                "observations": {},
                "decision": "blocked",
            }
            structure.append(row)
        image_conflict = any(
            (owners := _image_link_owners(doc, peer)) is None or bool(owners - display_names)
            for peer in doc.links
            if peer.block_id in descendants and _link_destination(doc, peer, scope=tree.scope) == destination
        )
        if image_conflict:
            _directory_note(events, row, "competing_image_owner")
            break
        blocked = "nested_person_link" if additional else next(iter(nested), None)
        if blocked:
            _directory_note(events, row, blocked)
            break
        card = DirectoryCard(link.block_id, root, _known_display_name(label, names, expected), label, indices)
        return card, row
    events["directory_boundary_blocked"] += 1
    return None, None


def _directory_note(events, row, reason):
    events[f"directory_{reason}"] += 1
    if row is not None:
        observations = row["observations"]
        observations[reason] = observations.get(reason, 0) + 1


def _directory_fields(tree, card, by_block, events, row):
    """Ignore uninterpreted values; reject separate clues of competing ownership."""
    fields = []
    indices = set(card.indices)
    for unit in tree.units:
        if not tree.inside(unit.block_id, card.root):
            continue
        if indices.intersection(unit.indices):
            remaining = tuple(i for i in unit.indices if i not in indices and tree.document.texts[i].raw_text.strip())
            raw = "".join(tree.document.texts[i].raw_text for i in remaining).strip()
            if _ROLE_VALUE.fullmatch(raw):
                fields.append(Field("role", raw, remaining))
            elif raw:
                _directory_note(events, row, "inline_remainder_role_mismatch")
                owner = _link_owner((raw,))
                # A title-like remainder does not become an Exposure or a second owner.
                if owner and not _TITLE_HEAD.search(raw):
                    return None
            continue
        field = _field(tree, unit, by_block)
        reason = None
        if tree.blocks[unit.block_id].tag in _HEADINGS:
            reason = "heading_present"
        elif field is None:
            continue
        elif field.label in _NAME_LABELS:
            reason = "additional_name"
        elif field.label in _ALIAS_LABELS:
            reason = "additional_alias"
        elif _PERSON_STATEMENT.fullmatch(field.value):
            reason = "person_statement"
        elif field.label in _ORG_LABELS | _LAB_LABELS:
            if field.label in _LAB_LABELS or organization_subtype(field.label, field.value) == "laboratory":
                invalid = ("lab_invalid_format" if not _laboratory_value(field.value)
                           else "lab_disallowed_terms" if _NON_ORGANIZATION.search(field.value) else None)
                if invalid:
                    _directory_note(events, row, invalid)
                    continue
            fields.append(field)
        elif field.label in {"role", "title", ""} and _ROLE_VALUE.fullmatch(field.value):
            fields.append(field if field.label else replace(field, label="role"))
        elif field.label in {"role", "title"}:
            _directory_note(events, row, "role_format_mismatch")
        elif not field.label and _link_owner((field.value,)):
            reason = "unlabeled_person_like"
        if reason:
            _directory_note(events, row, reason)
            return None
    return fields


def _directory_records(tree, names, expected, by_block, destinations, diagnostic):
    events = diagnostic.region_events if diagnostic else Counter()
    card, row = _directory_card(tree, names, expected, destinations, events,
                                diagnostic.directory_structure if diagnostic else None)
    if card is None:
        return
    fields = _directory_fields(tree, card, by_block, events, row)
    if fields is None:
        events["directory_boundary_blocked"] += 1
        return
    if not fields:
        _directory_note(events, row, "no_eligible_person_fields")
    if row is not None:
        row["decision"] = "approved"
        for field in fields:
            kind = organization_subtype(field.label, field.value)
            key = "laboratory" if kind == "laboratory" else "organization" if field.label in _ORG_LABELS else "role"
            row["accepted_fields"][key] = row["accepted_fields"].get(key, 0) + 1
    events["directory_region_created"] += 1
    if diagnostic:
        diagnostic.target_anchors += 1
        diagnostic.name_present = True
    yield Region(tree.document.source_id, card.anchor, card.root, card.name, card.indices,
                 (Field("name", card.label, card.indices), *fields), minimal=True, directory_card=True)


def candidate_anchors(tree, names, destinations):
    doc = tree.document
    for link, destination in _acquired_links(tree, destinations):
        if (label := _named_link_label(doc, link, names)) is not None:
            pair = _name_pair(label)
            alias = None
            if pair:
                alternative = next((name for name in pair if name not in names), None)
                if (alternative is None or len(alternative.split()) > 3 or "," in alternative
                        or {"and", "or", "with"}.intersection(alternative.split())):
                    continue
                alias = _link(doc, "alias", *pair, link.text_indices)
            yield CandidateAnchor(destination, references(doc, link.text_indices), alias)


@dataclass(frozen=True)
class LinkedReview:
    scope: Region
    indices: tuple[int, ...]
    organization: Link | None


def region_origin(tree, region):
    block = tree.blocks[region.anchor]
    if region.directory_card:
        return "person_entry"
    anchor = next((field for field in region.fields if field.indices == region.anchor_indices), None)
    if (anchor and anchor.label in _NAME_LABELS | {"author", "speaker"}) or _property(block, "name"):
        return "explicit_name_field"
    if _person(tree.blocks[region.root]) or tree.blocks[region.root].tag in {"li", "tr", "article"}:
        return "person_entry"
    if block.tag not in _HEADINGS:
        return "named_statement"
    return "heading_only" if _generic_heading(region.name) else "unresolved_heading"


def competing_profile_owner(tree, regions, names):
    return any(region.name not in names and region_origin(tree, region) in {
        "explicit_name_field", "person_entry", "named_statement",
    } for region in regions)


def _generic_heading(title):
    return title in _SECTIONS or bool(re.fullmatch(
        r"(?:(?:academic|member|personal|research) )?profile(?: overview)?|"
        r"(?:academic |research )?biography|(?:프로필|인물 소개|연구자 소개)", title,
    ))


def _linked_heading_conflict(tree, unit, names):
    """An unmatched heading can hide a competing owner even if no Region was created."""
    containers = tree.roots(unit)
    boundary = containers[0] if containers else next(
        (bid for bid in tree.paths[unit.block_id] if tree.blocks[bid].tag in {"main", "body"}),
        tree.paths[unit.block_id][-1],
    )
    return any(
        tree.inside(other.block_id, boundary)
        and tree.blocks[other.block_id].tag in _HEADINGS
        and (containers or tree.blocks[other.block_id].parent_id == boundary)
        and not _generic_heading(other.value)
        and not _known_display_name(other.value, names)
        for other in tree.units
    )


def nameless_profile_review(tree, owner, organizations):
    """Bind one explicit personal record to an independently verified directory owner."""
    doc = tree.document
    roots = []
    for block in doc.blocks:
        attrs = dict(block.attributes)
        if ("itemscope" in attrs and len(attrs) == len(block.attributes)
                and attrs.get("itemtype", "").rstrip("/") in {"https://schema.org/Person", "http://schema.org/Person"}):
            roots.append(block.block_id)
    if len(roots) != 1 or not has_original_structure(doc):
        return None
    root, = roots
    if not _person(tree.blocks[root]) or any(
        _chrome(tree.blocks[bid]) or _shared_container(tree.blocks[bid]) or bid in tree.ambiguous_lists
        for bid in tree.paths[root]
    ) or any(_person(block) and block.block_id != root for block in doc.blocks):
        return None

    by_block = {}
    for unit in tree.units:
        if tree.blocks[unit.block_id].tag in _HEADINGS and _generic_heading(unit.value):
            continue
        if not tree.local(unit, root):
            return None
        by_block.setdefault(unit.block_id, []).append(unit)
    units = [unit for group in by_block.values() for unit in group]
    fields = [field for unit in units if (field := _field(tree, unit, by_block)) is not None]
    affiliations = [field for field in fields if field.label in _ORG_LABELS]
    if len(affiliations) != 1:
        return None
    organization, = affiliations
    allowed = set(organization.indices)
    for field in fields:
        if field.label in {"role", "title"} and _ROLE_VALUE.fullmatch(field.value):
            allowed.update(field.indices)
    if any(set(unit.indices) - allowed for unit in units):
        return None
    link = _link(doc, "person_org", owner, organization.value, organization.indices)
    if not link or not link.matches_organization(organizations):
        return None
    scope = Region(doc.source_id, root, root, owner, (), (organization,), minimal=True)
    return LinkedReview(scope, organization.indices, link)


# A candidate can use explicit fields without requiring an English sentence.
# Unstructured prose still needs an exact name and a bounded education phrase.
_EDUCATION_WORDS = frozenset(
    "a an as at currently degree doctoral enrolled further graduate in is phd postgraduate "
    "program programme pursuing student studies study undergraduate".split()
)


def unscoped_review(tree, names, organizations, regions, reasons):
    doc = tree.document
    by_block = {}
    for unit in tree.units:
        by_block.setdefault(unit.block_id, []).append(unit)
    named = [(unit, field) for unit in tree.units
             if (field := _field(tree, unit, by_block)) and contains_name(field.value, names)]
    for unit, field in named:
        owner = _known_display_name(field.value, names)
        if not owner or field.label not in _NAME_LABELS:
            continue
        # One record with sibling fields. Main, body and arbitrary ancestors
        # cannot turn adjacent text into a person's fields.
        parent = tree.blocks[unit.block_id].parent_id
        if parent is None:
            continue
        container = tree.blocks[parent]
        if container.tag not in {"dl", "li", "tr"} and not _person(container):
            continue
        path = tree.paths[unit.block_id]
        if any(_shared_container(tree.blocks[bid]) or bid in tree.ambiguous_lists for bid in path):
            continue
        if any(not tree.inside(other.block_id, parent) for other, _ in named):
            continue
        if _linked_heading_conflict(tree, unit, names) or any(tree.inside(region.anchor, parent) or (
                region_origin(tree, region) != "heading_only" and tree.inside(parent, region.root))
               for region in regions):
            reasons["linked_context_competing_boundary"] = 1
            continue
        siblings = [item for item in tree.units if tree.inside(item.block_id, parent)]
        record = tuple(_field(tree, item, by_block) for item in siblings)
        if any(item is None or tree.blocks[sibling.block_id].parent_id != parent
               for sibling, item in zip(siblings, record)):
            continue
        affiliations = [item for item in record if item.label in _ORG_LABELS]
        if len(affiliations) != 1 or sum(item.label in _NAME_LABELS for item in record) != 1:
            continue
        org = affiliations[0]
        link = _link(doc, "person_org", owner, org.value, field.indices + org.indices)
        if not link or not link.matches_organization(organizations):
            continue
        yield LinkedReview(Region(doc.source_id, unit.block_id, parent, owner, field.indices,
                                  record, minimal=True), field.indices + org.indices, link)

    if len(named) != 1:
        return
    unit, field = named[0]
    if (field.label or len(field.indices) != 1
            or any(_shared_container(tree.blocks[bid]) for bid in tree.paths[unit.block_id])
            or any(tree.inside(unit.block_id, region.root) and region_origin(tree, region) != "heading_only"
                   for region in regions)):
        return
    if _linked_heading_conflict(tree, unit, names):
        reasons["linked_context_competing_boundary"] = 1
        return
    raw = field.value.strip().removesuffix(".")
    match = _REVIEW_PROSE.fullmatch(raw)
    if not match or (owner := _normalize(match["owner"])) not in names:
        return
    proof = _STUDENT_AFFILIATION.fullmatch(raw)
    tail = raw[len(match["owner"]) + 1:]
    separators = tuple(re.finditer(r" at ", tail, re.I))
    if not separators:
        return
    separator = separators[-1]
    phrase, organization = tail[:separator.start()], tail[separator.end():]
    if not set(_normalize(phrase).split()) <= _EDUCATION_WORDS:
        return
    link = _link(doc, "person_org", owner, organization, field.indices)
    if not link or not link.matches_organization(organizations):
        return
    owned_field = Field("affiliation", organization, field.indices)
    yield LinkedReview(Region(doc.source_id, unit.block_id, unit.block_id, owner, field.indices,
                              (owned_field,), minimal=True), field.indices, link if proof else None)


def document_link_counts(doc, names, document_urls):
    """Count edges to acquired HTTPS documents without exposing their addresses."""
    links, named_links = Counter(), Counter()
    for link in doc.links:
        for sid in document_urls.get(_link_destination(doc, link), ()):
            if sid != doc.source_id:
                links[sid] += 1
                if _named_link(doc, link, names):
                    named_links[sid] += 1
    return links, named_links

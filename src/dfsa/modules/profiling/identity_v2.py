
"""Bounded person regions and original-text identity proofs."""

import re
from collections import Counter
from dataclasses import dataclass, field as dataclass_field
from urllib.parse import urldefrag, urljoin, urlsplit

from dfsa.contracts.common import IdentityStatus

from ._structure import _HEADINGS, _INLINE, _Document, _chrome, _name, _normalize, _person, _property
from .llm_tasks import Reference, check_reference, valid_email_value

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


@dataclass(frozen=True)
class Link:
    kind: str
    left: str
    right: str
    refs: frozenset[tuple[str, int, int]]
    variants: frozenset[str] = frozenset()

    def matches_organization(self, value):
        return self.right == value or value in self.variants


@dataclass(frozen=True)
class CandidateAnchor:
    destination_id: str
    refs: tuple[Reference, ...]
    alias: Link | None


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


def index_document(document):
    return _Document(document)



@dataclass
class Discovery:
    name_present: bool = False
    target_anchors: int = 0
    name_units: int = 0
    layouts: Counter = dataclass_field(default_factory=Counter)
    region_events: Counter = dataclass_field(default_factory=Counter)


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

def discover(tree, subject, known_names, diagnostic=None, *, acquired_urls=()):
    by_block = {}
    for unit in tree.units:
        by_block.setdefault(unit.block_id, []).append(unit)
    expected = _normalize(subject.name)
    names = []
    seen_containers = set()
    link_units = {}
    for link in tree.document.links:
        indices = tuple(i for i in link.text_indices if tree.document.texts[i].raw_text.strip())
        if indices and (destination := _link_destination(tree.document, link)):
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
        if name in _SECTIONS:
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
        if name:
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

    regions = []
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
            if any(other != anchor and other.block_id in descendants for other, _ in names):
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
    return tuple(regions)


def _link(doc, kind, left, right, indices):
    refs = references(doc, indices)
    if not refs or any(not check_reference({doc.source_id: doc}, ref).quote_matches for ref in refs):
        return None
    variants = _organization_terms(right) if kind in {"person_org", "lab_org"} else frozenset()
    return Link(kind, _normalize(left), _normalize(right), frozenset(ref.location for ref in refs), variants)


def context_links(tree):
    """Only explicit relationships; context alone grants no extraction scope."""
    links = []
    for unit in tree.units:
        raw = "".join(tree.document.texts[i].raw_text for i in unit.indices).strip()
        for kind, pattern in (("alias", _ALIAS_STATEMENT), ("lab_org", _LAB_STATEMENT)):
            if (match := pattern.fullmatch(raw)) and (link := _link(
                tree.document, kind, match[1], match[2], unit.indices,
            )):
                links.append(link)
    return links


def region_links(doc, region):
    links = []
    for field in region.fields:
        if field.indices == region.anchor_indices:
            spaced = " ".join(doc.texts[index].raw_text for index in field.indices)
            pair = _name_pair(field.value) or _name_pair(spaced)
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


def disambiguates(subject, region, refs):
    name, org = _normalize(subject.name), _normalize(subject.organization)
    if region.name != name:
        return False
    for ref in refs:
        match = _DIFFERENT_PERSON.fullmatch(ref.quote.strip())
        if match and (
            _normalize(match["owner"]) == _normalize(match["target"]) == name
            and _normalize(match["org"]) == org and _normalize(match["other_org"]) != org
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


def local_status(subject, region, links):
    name, org = _normalize(subject.name), _normalize(subject.organization)
    email = _normalize(str(subject.email)) if subject.email else None
    emails = {link.right for link in links if link.kind == "email"}
    orgs = [link for link in links if link.kind == "person_org"]
    if (email and emails - {email}) or len(emails) > 1 or any(not link.matches_organization(org) for link in orgs):
        return IdentityStatus.UNCERTAIN, True
    if region.name == name and (orgs or email in emails):
        return IdentityStatus.CONFIRMED, False
    return IdentityStatus.UNCERTAIN, False


def proof(subject, region, local, context, cited):
    """Accept a cited name plus affiliation chain of at most three explicit edges."""
    org = _normalize(subject.organization)
    context = [link for link in context if link.refs <= cited]
    local = [link for link in local if link.refs <= cited]
    if region.name not in aliases(subject, context + local):
        return False
    labs = {link.right for link in local if link.kind == "person_lab"}
    return any(link.kind == "person_org" and link.matches_organization(org) for link in local) or any(
        link.kind == "lab_org" and link.left in labs and link.matches_organization(org) for link in context
    )


def _link_destination(doc, link):
    if dict(link.attributes).get("href") != link.href:
        return None
    try:
        destination = urldefrag(urljoin(doc.final_url, link.href)).url
        parts = urlsplit(destination)
    except ValueError:
        return None
    if parts.scheme == "https" and parts.hostname and parts.username is None and parts.password is None:
        return destination
    return None


def _named_link_label(doc, link, names):
    refs = references(doc, link.text_indices)
    raw = "".join(doc.texts[i].raw_text for i in link.text_indices)
    if (not refs or link.text != raw
            or any(not check_reference({doc.source_id: doc}, ref).quote_matches for ref in refs)):
        return None
    return next((value for value in (raw, " ".join(ref.quote for ref in refs))
                 if _known_display_name(value, names)), None)


def _named_link(doc, link, names):
    return _named_link_label(doc, link, names) is not None


def candidate_anchors(tree, names, destinations):
    doc = tree.document
    visible = {i for unit in tree.units for i in unit.indices}
    for link in doc.links:
        matches = destinations.get(_link_destination(doc, link), ())
        if (len(matches) != 1 or matches[0] == doc.source_id
                or not set(link.text_indices) <= visible
                or any(not tree.inside(doc.texts[i].block_id, link.block_id) for i in link.text_indices)):
            continue
        if (label := _named_link_label(doc, link, names)) is not None:
            pair = _name_pair(label)
            alias = None
            if pair:
                alternative = next((name for name in pair if name not in names), None)
                if (alternative is None or len(alternative.split()) > 3 or "," in alternative
                        or {"and", "or", "with"}.intersection(alternative.split())):
                    continue
                alias = _link(doc, "alias", *pair, link.text_indices)
            yield CandidateAnchor(matches[0], references(doc, link.text_indices), alias)


# An unowned block can supply a named education sentence with the supplied
# organization and ordinary education words. Proof accepts fewer phrases.
_EDUCATION_WORDS = frozenset(
    "a an as at currently degree doctoral enrolled further graduate in is phd postgraduate "
    "program programme pursuing student studies study undergraduate".split()
)


def unscoped_review(tree, names, organization):
    """Find individually attributable Identity sentences, without opening a region."""
    org = _normalize(organization)
    named_units = [unit for unit in tree.units if contains_name(unit.value, names)]
    if len(named_units) != 1:
        return None
    refs = references(tree.document, named_units[0].indices)
    if len(refs) != 1:
        return None
    text = _normalize(refs[0].quote.strip().removesuffix("."))
    match = _REVIEW_PROSE.fullmatch(text)
    if not match or match["owner"] not in names or not text.endswith(" at " + org):
        return None
    phrase = text[len(match["owner"]) + 1:-len(org)].split()
    return refs[0] if set(phrase) <= _EDUCATION_WORDS else None


def supports_unscoped_affiliation(reference, names, organization):
    match = _STUDENT_AFFILIATION.fullmatch(reference.quote.strip())
    return bool(match and _normalize(match["owner"]) in names
                and _normalize(match["org"]) == _normalize(organization))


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


def linked_profile(doc, region, confirmed_profiles):
    """A link on the named anchor can bind it to an independently confirmed profile."""
    for link in doc.links:
        if (set(link.text_indices) <= set(region.anchor_indices)
                and (_link_destination(doc, link), region.name) in confirmed_profiles
                and _named_link(doc, link, {region.name})):
            return True
    return False

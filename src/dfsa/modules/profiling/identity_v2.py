
"""Bounded person regions and original-text identity proofs."""

import re
from dataclasses import dataclass
from urllib.parse import urldefrag, urljoin, urlsplit

from dfsa.contracts.common import IdentityStatus

from ._structure import _Document, _chrome, _name, _normalize, _person, _property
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


def references(doc, indices):
    return tuple(Reference(document_id=doc.source_id, block_id=doc.texts[i].block_id,
                           text_id=i, quote=doc.texts[i].raw_text) for i in indices)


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


def discover(tree, subject, known_names):
    by_block = {}
    for unit in tree.units:
        by_block.setdefault(unit.block_id, []).append(unit)
    expected = _normalize(subject.name)
    names = []
    for unit in tree.units:
        name = _name(unit, tree, expected)
        if name in _SECTIONS:
            name = None
        field = _field(tree, unit, by_block)
        if field and field.label:
            name = (_normalize(field.value) if field.label in _NAME_LABELS | {"author", "speaker"} else None)
        if name:
            names.append((unit, name))
        elif field and not field.label:
            match = _PERSON_STATEMENT.fullmatch(field.value) or _ALIAS_STATEMENT.fullmatch(field.value)
            if match and _normalize(match[1]) in known_names:
                names.append((unit, _normalize(match[1])))

    regions = []
    for anchor, name in names:
        roots = tree.roots(anchor)
        if not roots:
            continue
        root = anchor.block_id
        for candidate in roots:
            if (root != anchor.block_id and not _person(tree.blocks[candidate])
                    and tree.blocks[candidate].tag not in {"article", "li", "tr"}):
                break
            descendants = tree.descendants[candidate]
            if any(other != anchor and other.block_id in descendants for other, _ in names):
                break
            if candidate in tree.ambiguous_lists or any(
                bid != candidate and (
                    _person(tree.blocks[bid]) or _chrome(tree.blocks[bid])
                    or tree.blocks[bid].tag in {"article", "li", "tr"} or bid in tree.named_lists
                ) for bid in descendants
            ):
                break
            root = candidate
            if _person(tree.blocks[root]) or tree.blocks[root].tag in {"article", "li", "tr"}:
                break
        if root == anchor.block_id and tree.blocks[root].tag not in {"article", "li", "tr"} and not _person(tree.blocks[root]):
            # A bounded statement can prove a fact without granting neighboring blocks.
            if not _PERSON_STATEMENT.fullmatch(_field(tree, anchor, by_block).value):
                continue
        fields = tuple(field for unit in tree.units if unit.block_id in tree.descendants[root]
                       if (field := _field(tree, unit, by_block)) is not None)
        regions.append(Region(tree.document.source_id, anchor.block_id, root, name,
                              anchor.indices, fields))
    return tuple(regions)


def _link(doc, kind, left, right, indices):
    refs = references(doc, indices)
    if not refs or any(not check_reference({doc.source_id: doc}, ref).quote_matches for ref in refs):
        return None
    return Link(kind, _normalize(left), _normalize(right), frozenset(ref.location for ref in refs))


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


def review_context(doc, region):
    """Provide bounded, target-attributed identity prose before judging a link."""
    for field in region.fields:
        if field.label or len(field.indices) != 1:
            continue
        match = _REVIEW_PROSE.fullmatch(field.value)
        if match and _normalize(match["owner"]) == region.name:
            yield references(doc, field.indices)[0]


def cited_affiliations(doc, region, citations):
    for ref in citations:
        match = _STUDENT_AFFILIATION.fullmatch(ref.quote.strip())
        if match and _normalize(match["owner"]) == region.name:
            indices = tuple(dict.fromkeys((*region.anchor_indices, ref.text_id)))
            if link := _link(doc, "person_org", region.name, match["org"], indices):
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
    orgs = {link.right for link in links if link.kind == "person_org"}
    if (email and emails - {email}) or len(emails) > 1 or orgs - {org}:
        return IdentityStatus.UNCERTAIN, True
    if region.name == name and (org in orgs or email in emails):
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
    return any(link.kind == "person_org" and link.right == org for link in local) or any(
        link.kind == "lab_org" and link.left in labs and link.right == org for link in context
    )



def linked_profile(doc, region, confirmed_profiles):
    """A link on the named anchor can bind it to an independently confirmed profile."""
    for link in doc.links:
        if (not link.text_indices or not set(link.text_indices) <= set(region.anchor_indices)
                or _normalize(link.text) != region.name
                or dict(link.attributes).get("href") != link.href):
            continue
        if any(not check_reference({doc.source_id: doc}, ref).quote_matches
               for ref in references(doc, link.text_indices)):
            continue
        try:
            destination = urldefrag(urljoin(doc.final_url, link.href)).url
            parts = urlsplit(destination)
        except ValueError:
            continue
        if parts.scheme == "https" and not parts.username and (destination, region.name) in confirmed_profiles:
            return True
    return False

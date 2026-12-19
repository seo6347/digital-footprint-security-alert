"""Resolve present laboratory membership from bounded original regions."""

from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
import re
from urllib.parse import unquote, urlsplit

from pydantic import SecretStr

from dfsa.contracts.v03 import MembershipStatus
from dfsa.modules.explorer.runner_v03 import LinkRef, ObservedDestination

from . import identity_v2 as identity
from ._evidence_v03 import _CONTACT_FIELD, _SHARED_CONTACT_FIELD, Address, SnapshotEvidence, Span, contains_contact
from ._structure import _Document, _Unit, _HEADINGS, _NAME, _PAGE, _REGIONS, _chrome, _name, _normalize, _person, _property

_ROSTER = re.compile(r"(?:our |lab |current )?(?:people|members|team|directory)|meet the team|(?:연구실 )?구성원|팀")
_ROLE = re.compile(
    r"(?:(?:current |lab )?member|(?:\w+ )?students?|(?:ph\.?d\.?|doctoral|graduate|master['’]s) students?"
    r"|(?:research|postdoctoral|postdoc|undergraduate|graduate) (?:assistants?|fellows?|interns?|researchers?)"
    r"|(?:assistant |associate )?professors?|staff|faculty|researchers?|학부생|대학원생|박사과정|석사과정|연구원|교수)"
)
_PAST = re.compile(r"\b(?:alumni|alumnae|former|past members|previous members|emeritus)\b|졸업생|이전 구성원")
_SHARED = re.compile(r"(?:lab |laboratory |department |group |team |general |main )(?:e-?mail|contact|office|research|projects|publications)")
_PERSONAL_CONTACT = re.compile(
    r"(?:(?:my )?(?:(?:personal|work|business|professional|academic|university) )?"
    r"(?:e-?mail(?: address)?|contact)(?: is)?|이메일|전자 우편)"
)
_COMMON_MAILBOX = {"admin", "contact", "help", "info", "lab", "office", "support", "team", "webmaster"}
_PROFILE_LINK = re.compile(r"(?:view )?(?:profile|homepage|website|personal page|bio(?:graphy)?|details|프로필|홈페이지)")
_SECTIONS = identity._SECTIONS | {
    "biography", "bio", "about me", "experience", "selected publications", "teaching", "skills", "activities",
    "news", "about", "contact me", "awards", "membership", "membership history", "경력", "약력", "소개",
}
_MEMBER_ROLE = r"(?P<role>member|researcher|student|intern|phd student|research fellow|research assistant)"
_YEAR = r"(?:19|20)\d{2}"
_CURRENT_LAB = re.compile(
    rf"(?P<owner>.+?) (?:is|am) (?:currently )?an? (?:current )?{_MEMBER_ROLE} (?:of|at|in) "
    rf"(?P<lab>.+?)(?: since (?P<year>{_YEAR}))?[.]?"
)
_FORMER_LAB = re.compile(
    rf"(?:(?P<owner>.+?) (?:is|am) )?(?:(?:an? )?former|no longer(?: an?)?|not(?: an?)?) {_MEMBER_ROLE}"
    rf"(?: (?:of|at|in) (?P<lab>.+?))?(?: \((?P<start>{_YEAR})[-–](?P<year>{_YEAR})\))?[.]?"
)
_ENDED_LAB = re.compile(
    rf"(?P<owner>.+?) was an? {_MEMBER_ROLE} (?:of|at|in) (?P<lab>.+?)(?: until (?P<year>{_YEAR}))?[.]?"
)
_ORGANIZATION = re.compile(r"(?:university|affiliation|organization|소속|대학교)\s*[:：]\s*(.+)")
_LAB_NAME = re.compile(r".+\b(?:lab|laboratory)$|.+연구실$")
_INSTITUTION = r"(?:[\w.'’&–-]+ )*(?:lab|laboratory|university|department|group|team)"
_ORG_CONTENT = r"(?:research(?: areas| topics)?|projects|publications|e-?mail|contact)"
_NAMED_INSTITUTION_CONTENT = re.compile(
    rf"(?:{_INSTITUTION} {_ORG_CONTENT}|{_ORG_CONTENT} (?:of|by|from|at|for) (?:the )?{_INSTITUTION})"
)
_NONMEMBER_SECTION = re.compile(r"(?:(?:guest|visiting|invited|seminar|workshop) speakers)")
_SHARED_PROFILE_MARKERS = {"lab-research", "lab-projects", "org-context", "related-people", "other-members"}
_GENERIC_PROFILE_TITLES = {
    "profile", "personal profile", "profile page", "personal homepage", "home page", "member profile",
    "student profile", "people profile", "research profile",
}
_PROFILE_SECTIONS = {
    "bio": {"bio", "biography", "short bio", "brief bio", "short biography", "brief biography",
            "about me", "약력", "자기소개"},
    "education": {"education", "academic background", "학력", "학력 사항"},
    "career": {"experience", "professional experience", "work experience", "career", "경력", "경력 사항"},
    "interest": {"research interests", "research interest", "interests", "연구 관심 분야", "관심 분야"},
    "activity": {"activities", "research activities", "personal activities", "개인 활동", "연구 활동"},
    "publications": {"publications", "selected publications", "논문"},
    "contact": {"contact me", "academic contact", "학술 연락처"},
}
_PROFILE_SECTION_BY_LABEL = {label: section for section, labels in _PROFILE_SECTIONS.items() for label in labels}


def personal_section(label):
    return _PROFILE_SECTION_BY_LABEL.get(label)


def shared_profile_block(block):
    attrs = dict(block.attributes)
    markers = " ".join((attrs.get("id") or "", attrs.get("class") or ""))
    return bool(_SHARED_PROFILE_MARKERS.intersection(markers.casefold().split()))

RegionKey = tuple[str, int]


@dataclass(frozen=True)
class _LabStatement:
    current: bool
    year: int | None
    refs: tuple[Span, ...]


@dataclass(frozen=True)
class PersonRegion:
    key: RegionKey
    name: str
    names: frozenset[str]
    name_refs: tuple[Span, ...]
    affiliation: tuple[Span, ...]
    blocks: frozenset[int]
    role: str | None
    past: bool
    affiliation_conflict: bool
    heading_level: int | None
    lab_statements: tuple[_LabStatement, ...] = ()
    statement_only: bool = False

    @property
    def member_refs(self):
        return tuple(dict.fromkeys((*self.name_refs, *self.affiliation)))


@dataclass(frozen=True)
class ProfileLink:
    origin: PersonRegion
    ref: LinkRef
    href: Span
    destination: PersonRegion | None
    observation: ObservedDestination
    owner_conflict: bool = False
    reviewable_destination: bool = False
    inheritance_snapshots: tuple[str, ...] = ()


@dataclass(frozen=True)
class Candidate:
    region: PersonRegion
    profiles: tuple[ProfileLink, ...]
    addresses: tuple[Address, ...] = field(repr=False)
    evidence: tuple[Span, ...]
    exact: tuple[Address, ...] = field(repr=False)
    contradiction: str | None
    additional_regions: tuple[PersonRegion, ...] = ()

    @property
    def key(self) -> RegionKey:
        return self.region.key


@dataclass(frozen=True)
class MembershipReview:
    status: MembershipStatus
    reason: str
    candidates: tuple[Candidate, ...]
    offer_candidates: tuple[Candidate, ...] = ()
    selected: Candidate | None = None
    evidence: tuple[Span, ...] = ()
    links: tuple[ProfileLink, ...] = ()
    laboratory_name: str | None = None
    foreign_exact: bool = False


def _spans(page, indices):
    return tuple(page.text(index) for index in indices if page.document.texts[index].raw_text.strip())


def _role(value):
    return bool(_ROLE.fullmatch(value))


def _institutional_heading(value):
    return bool(_SHARED.fullmatch(value) or _NAMED_INSTITUTION_CONTENT.fullmatch(value))


def _labeled_institutional_blocks(tree, roots):
    by_id = defaultdict(list)
    for block in tree.blocks.values():
        if value := dict(block.attributes).get("id"):
            by_id[value].append(block.block_id)
    for bid in roots:
        attrs = dict(tree.blocks[bid].attributes)
        if _institutional_heading(_normalize(attrs.get("aria-label") or "")):
            yield bid
            continue
        ids = (attrs.get("aria-labelledby") or "").split()
        if ids and all(len(by_id[value]) == 1 for value in ids):
            label = " ".join(unit.value for value in ids for unit in tree.units
                             if unit.block_id in tree.descendants[by_id[value][0]])
            if _institutional_heading(label):
                yield bid


def _non_person_heading(value):
    return (value in _SECTIONS or personal_section(value) or _role(value) or _ROSTER.fullmatch(value) or _PAST.search(value)
            or _institutional_heading(value) or _LAB_NAME.fullmatch(value) or _NONMEMBER_SECTION.fullmatch(value))


def _scope_headings(tree, anchor, headings):
    """Walk the active outline in each enclosing DOM container."""
    anchor_block = tree.blocks[anchor]
    ceilings = {}
    if anchor_block.tag in _HEADINGS:
        ceilings[anchor_block.parent_id] = int(anchor_block.tag[1])
    for unit in reversed(headings):
        if unit.block_id >= anchor:
            continue
        block = tree.blocks[unit.block_id]
        rank = int(block.tag[1])
        if block.parent_id not in tree.paths[anchor] or rank >= ceilings.get(block.parent_id, 7):
            continue
        ceilings[block.parent_id] = rank
        yield unit


def _lab_statements(page, units, names, lab, *, implicit_owner=False):
    for unit in units:
        match = _CURRENT_LAB.fullmatch(unit.value)
        current = match is not None
        if match is None:
            match = _FORMER_LAB.fullmatch(unit.value) or _ENDED_LAB.fullmatch(unit.value)
        if match is None:
            continue
        owner, institution, year = match["owner"], match["lab"], match["year"]
        if owner not in names and not (implicit_owner and owner in {None, "i"}):
            continue
        if institution is not None and institution != lab:
            continue
        if institution is None and (not implicit_owner or match["role"] != "member"):
            continue
        year = int(year) if year is not None else None
        if year is not None and page.captured_year is not None and year > page.captured_year:
            if current:
                continue
            year = None
        start = match.groupdict().get("start")
        if start is not None and year is not None and int(start) > year:
            year = None
        yield _LabStatement(current, year, _spans(page, unit.indices))


def _organization_conflict(units, organization):
    affiliations = {
        match[1] for unit in units if (match := _ORGANIZATION.fullmatch(unit.value))
        and identity.organization_subtype("", match[1]) == "university"
    }
    return bool(affiliations) and _normalize(organization) not in affiliations


def _membership_contradiction(owners):
    if any(owner.past or owner.affiliation_conflict for owner in owners):
        return True
    statements = tuple(statement for owner in owners for statement in owner.lab_statements)
    latest_start = max((s.year for s in statements if s.current and s.year is not None), default=0)
    return any(not s.current and (s.year is None or s.year >= latest_start) for s in statements)


def _named_anchors(page, tree, target):
    """Use the v0.2 region detector plus roster entries without card markers."""
    with page.bind_original_tags():
        discover = identity.discover(tree, target, {target.normalized})
    regions = {region.anchor_indices: region for region in discover if not region.joining}
    anchors = {}
    for unit in tree.units:
        record = regions.get(unit.indices)
        displayed = " ".join(tree.document.texts[i].raw_text for i in unit.indices)
        known = (identity._known_display_name(unit.value, {target.normalized}, target.normalized)
                 or identity._known_display_name(displayed, {target.normalized}, target.normalized))
        names = identity._name_pair(displayed) or identity._name_pair(unit.value)
        name = known or (record.name if record else None) or _name(unit, tree, target.normalized)
        if name is None and identity._LATIN_NAME.fullmatch(displayed.strip()):
            roots = tree.roots(unit)
            if roots and any(link.text_indices == unit.indices for link in tree.document.links):
                name = unit.value
        if name and not _non_person_heading(name) and (
            name == target.normalized or names or identity._LATIN_NAME.fullmatch(name)
            or identity._HANGUL_NAME.fullmatch(name)
        ):
            if record is None and tree.blocks[unit.block_id].tag not in _HEADINGS and not tree.roots(unit):
                continue
            anchors[unit.block_id] = (unit, name, frozenset(names or (name,)), record)
    # Directory names can be the anchor text inside an otherwise mixed row.
    # Restrict this to original link labels and keep neighbors separate.
    link_anchors = defaultdict(list)
    for index in page.hrefs:
        link = page.document.links[index]
        if not link.text_indices or link.block_id not in tree.blocks:
            continue
        label = link.text.strip()
        name = _normalize(label)
        pair = identity._name_pair(label)
        if (_non_person_heading(name) or not (name == target.normalized or pair
                or identity._LATIN_NAME.fullmatch(label) or identity._HANGUL_NAME.fullmatch(label))):
            continue
        if not any(tree.blocks[bid].tag in _REGIONS or _person(tree.blocks[bid])
                   for bid in tree.paths[link.block_id]):
            continue
        link_anchors[link.block_id].append((_Unit(link.block_id, name, link.text_indices),
                                           name, frozenset(pair or (name,)), None))
    for block_id, options in link_anchors.items():
        if block_id in anchors:
            continue
        if len({item[2] for item in options}) == 1:
            anchors[block_id] = options[0]
    return anchors


@dataclass(frozen=True)
class _Target:
    name: str
    organization: str

    @property
    def normalized(self):
        return _normalize(self.name)


def _person_regions(page, target, lab):
    tree = identity.index_document(page.document)
    anchors = _named_anchors(page, tree, target)
    headings = [unit for unit in tree.units if tree.blocks[unit.block_id].tag in _HEADINGS]
    other_blocks = {unit.block_id for unit in headings if _institutional_heading(unit.value)}
    labeled_institutional = set(_labeled_institutional_blocks(tree, tree.blocks))
    regions = []
    for anchor, (unit, name, names, old) in anchors.items():
        outline = tuple(_scope_headings(tree, anchor, headings))
        past = any(_PAST.search(heading.value) for heading in outline)
        heading = None
        for section in outline:
            if section.value in _SECTIONS or _institutional_heading(section.value):
                break
            if _ROSTER.fullmatch(section.value) or _role(section.value):
                heading = section
                break
        root = old.root if old is not None else anchor
        # Structural heading rows and ordinary sections can carry the same
        # proof as marked cards. Never widen to a shared name container.
        for ancestor in tree.paths[anchor][1:]:
            block = tree.blocks[ancestor]
            if block.tag in _PAGE or identity._shared_container(block):
                break
            if (set(anchors) - {anchor}) & tree.descendants[ancestor]:
                break
            if block.tag in _REGIONS or _person(block):
                root = ancestor
                if block.tag in {"article", "li", "tr", "section"} or _person(block):
                    break
        if root in tree.ambiguous_lists:
            continue
        excluded = set()
        for child in tree.descendants[root] - {root}:
            block = tree.blocks[child]
            if (_chrome(block) or _person(block) and not tree.inside(anchor, child)
                    or child in anchors and child != anchor or child in other_blocks
                    or child in labeled_institutional and not tree.inside(anchor, child)):
                # An institutional heading names its section, not just its text.
                if child in other_blocks:
                    excluded.update(_labeled_heading_section(tree, child, root, anchor))
                    continue
                excluded.update(tree.descendants[child])
        blocks = frozenset(tree.descendants[root] - excluded)
        if anchor not in blocks or any(_chrome(tree.blocks[bid]) for bid in tree.paths[root]):
            continue
        local = [entry for entry in tree.units if entry.block_id in blocks]
        role = next((entry for entry in local if _role(entry.value)), None)
        anchor_refs = _spans(page, unit.indices)
        aliases = set(names)
        for entry in local:
            if entry == unit:
                continue
            declared = identity._ALIAS_STATEMENT.fullmatch(entry.value)
            label, separator, value = entry.value.replace("：", ":").partition(":")
            alias = None
            if declared and _normalize(declared[1]) == name:
                alias = _normalize(declared[2])
            elif separator and label.strip() in identity._ALIAS_LABELS:
                alias = value.strip()
            if alias and (identity._LATIN_NAME.fullmatch(alias) or identity._HANGUL_NAME.fullmatch(alias)):
                aliases.add(alias)
                if alias == target.normalized:
                    anchor_refs += _spans(page, entry.indices)
        affiliation_conflict = _organization_conflict(local, target.organization)
        affiliation = ()
        roster = heading is not None and not any(_NONMEMBER_SECTION.fullmatch(section.value) for section in outline)
        statements = tuple(_lab_statements(page, local, aliases, lab, implicit_owner=roster))
        if roster and not past and (root != anchor or tree.blocks[root].tag in _REGIONS):
            affiliation = _spans(page, heading.indices)
            if role is not None and role != heading:
                affiliation += _spans(page, role.indices)
        if not past:
            affiliation += tuple(ref for statement in statements if statement.current for ref in statement.refs)
        regions.append(PersonRegion(
            (page.snapshot.snapshot_id, root), name, frozenset(aliases), anchor_refs, affiliation, blocks,
            role.value if role else (heading.value if roster else None), past, affiliation_conflict,
            int(tree.blocks[anchor].tag[1]) if tree.blocks[anchor].tag in _HEADINGS else None, statements,
        ))
    # Explicit present-tense statements can carry real membership without a card.
    if lab:
        for unit in tree.units:
            statements = tuple(_lab_statements(page, (unit,), {target.normalized}, lab))
            if not any(statement.current for statement in statements):
                continue
            if any(_PAST.search(section.value) for section in _scope_headings(tree, unit.block_id, headings)):
                continue
            if any(unit.block_id in region.blocks and region.name == target.normalized for region in regions):
                continue
            refs = _spans(page, unit.indices)
            regions.append(PersonRegion((page.snapshot.snapshot_id, unit.block_id), target.normalized,
                                        frozenset({target.normalized}), refs, refs, frozenset({unit.block_id}),
                                        None, False, False, None, statements, statement_only=True))
    return regions


def heading_section(tree, heading):
    """Blocks headed by a heading when its content is laid out as siblings."""
    level = int(tree.blocks[heading].tag[1])
    blocks = set(tree.descendants[heading])
    sibling = tree.next_siblings.get(heading)
    while sibling is not None:
        tag = tree.blocks[sibling].tag
        if tag in _HEADINGS and int(tag[1]) <= level:
            break
        blocks.update(tree.descendants[sibling])
        sibling = tree.next_siblings.get(sibling)
    return blocks


def _labeled_heading_section(tree, heading, scope, owner_block):
    """A leading label can describe its container; a later heading starts a subsection."""
    parent = tree.blocks[heading].parent_id
    if (parent not in {None, scope} and not tree.inside(owner_block, parent)
            and not any(unit.block_id < heading and tree.inside(unit.block_id, parent) for unit in tree.units)):
        return tree.descendants[parent]
    return heading_section(tree, heading)


def _profile_contact_region(page, owner, regions, lab, organization):
    """Review the bounded body of the uniquely linked profile."""
    tree = _Document(page.document)
    name_block = owner.name_refs[0].block_id
    heading = next(bid for bid in tree.paths[name_block] if tree.blocks[bid].tag in _HEADINGS)
    scope = tree.blocks[heading].parent_id
    if tree.blocks[scope].tag == "header":
        scope = tree.blocks[scope].parent_id
    blocks = set(tree.descendants[scope])
    for other in regions:
        if other.key == owner.key or (other.statement_only and owner.names & other.names):
            continue
        blocks.difference_update(other.blocks)
        if other.heading_level is not None:
            anchor = next((bid for bid in tree.paths[other.name_refs[0].block_id]
                           if tree.blocks[bid].tag in _HEADINGS), None)
            if anchor is not None and other.key[1] == anchor and anchor != heading:
                blocks.difference_update(heading_section(tree, anchor))
    for bid in tree.descendants[scope]:
        if _chrome(tree.blocks[bid]) or _person(tree.blocks[bid]) and not tree.inside(name_block, bid):
            blocks.difference_update(tree.descendants[bid])
    for bid in _labeled_institutional_blocks(tree, blocks.copy()):
        if not tree.inside(name_block, bid):
            blocks.difference_update(tree.descendants[bid])
    for unit in tree.units:
        if unit.block_id not in blocks or tree.blocks[unit.block_id].tag not in _HEADINGS:
            continue
        past_section = _PAST.search(unit.value) and not _FORMER_LAB.fullmatch(unit.value)
        if _institutional_heading(unit.value) or _ROSTER.fullmatch(unit.value) or past_section:
            blocks.difference_update(_labeled_heading_section(tree, unit.block_id, scope, name_block))
    local = tuple(unit for unit in tree.units if unit.block_id in blocks)
    return replace(owner, blocks=frozenset(blocks), affiliation_conflict=_organization_conflict(local, organization),
                   lab_statements=tuple(_lab_statements(page, local, owner.names, lab, implicit_owner=True)))


def _contact_prefix(value):
    return _normalize(value.strip(" \t\r\n:：<(["))


def _personal_contact_label(label, names):
    return (label in names or bool(_PERSONAL_CONTACT.fullmatch(label))
            or any(_PERSONAL_CONTACT.fullmatch(label.removeprefix(prefix))
                   for name in names for prefix in (f"{name}'s ", f"{name}’s ") if label.startswith(prefix)))


def _private_contact(address, region):
    if address.shared_field:
        return False
    if any(ref.block_id not in region.blocks or ref.end <= region.name_refs[0].start for ref in address.refs):
        return False
    if address.address.partition("@")[0].casefold() in _COMMON_MAILBOX:
        return False
    prefix = _contact_prefix(address.prefix)
    if address.refs[0].text_id is not None:
        return not prefix or (not _SHARED_CONTACT_FIELD.search(prefix) and _personal_contact_label(prefix, region.names))
    label = _contact_prefix(address.link_text)
    if _SHARED_CONTACT_FIELD.search(label):
        return False
    if _CONTACT_FIELD.search(label) and not _personal_contact_label(label, region.names):
        return False
    return (not address.prefix.rstrip().endswith((":", "："))
            or not prefix or _personal_contact_label(prefix, region.names))


def _publishable(refs):
    return bool(refs) and all(not contains_contact(ref.quote) for ref in refs)


def _profile_hrefs(page, region, has_base):
    for index, href in page.hrefs.items():
        if href.block_id not in region.blocks:
            continue
        link = page.document.links[index]
        if has_base and not re.match(r"https://", link.href, re.I):
            continue
        if contains_contact(unquote(href.quote)):
            continue
        try:
            if urlsplit(link.href).scheme not in {"", "https"}:
                continue
        except ValueError:
            continue
        label = _normalize(link.text)
        if (label in region.names or _PROFILE_LINK.fullmatch(label)
                or (set(link.text_indices) & {ref.text_id for ref in region.name_refs}
                    and identity._name_pair(link.text))):
            yield index, href


def _primary_profile_owners(page, regions):
    tree = identity.index_document(page.document)
    anchors = []
    for entry in regions:
        path = tree.paths[entry.name_refs[0].block_id]
        if any(shared_profile_block(tree.blocks[bid]) for bid in path):
            continue
        displayed = "".join(span.quote for span in entry.name_refs)
        if (entry.heading_level in {1, 2, 3} or _NAME.fullmatch(_normalize(displayed))
                or any(_property(tree.blocks[bid], "name") for bid in path)):
            anchors.append(entry)
    # Prefer page-level anchors over a name in a separate embedded person card.
    primary = [entry for entry in anchors if not any(
        _person(tree.blocks[bid]) for bid in tree.paths[entry.name_refs[0].block_id]
    )]
    primary = primary or anchors
    return [entry for entry in primary if entry.heading_level == 1] or primary


def _profile_title_conflicts(page, names):
    title = _normalize(re.split(r"\s*[|–—]\s*|\s+-\s+", page.document.title or "", maxsplit=1)[0])
    if (title in _GENERIC_PROFILE_TITLES or _non_person_heading(title)
            or identity.organization_subtype("", title) == "university"):
        return False
    aliases = identity._name_pair(title) or ((title,) if identity._LATIN_NAME.fullmatch(title) else ())
    return bool(aliases) and names.isdisjoint(aliases)


def _linked_profiles(pages, targets, regions, inspect, lab, organization, destination_key):
    if inspect is None:
        return ()
    links = []
    incoming = defaultdict(set)
    card_routes = defaultdict(set)
    card_owners = defaultdict(set)
    for page in pages.values():
        if page.snapshot.method != "http_html":
            continue
        sid = page.snapshot.snapshot_id
        has_base = re.search(r"<base\b", page.document.html_text, re.I) is not None
        for region in regions[sid]:
            if destination_key is not None and not region.statement_only:
                for index, href in page.hrefs.items():
                    if href.block_id not in region.blocks or has_base and not re.match(r"https://", href.quote, re.I):
                        continue
                    key = destination_key(LinkRef(sid, index))
                    if key is not None:
                        card_owners[key].add(region.key)
            for index, href in _profile_hrefs(page, region, has_base):
                ref = LinkRef(sid, index)
                key = destination_key(ref) if destination_key is not None else None
                if key is not None:
                    card_routes[region.key].add(key)
                anchor = region.name_refs[0] if len(region.name_refs) == 1 else None
                observation = inspect(ref, anchor)
                if observation is None:
                    continue
                if observation.snapshot_id:
                    incoming[observation.snapshot_id].add(region.key)
                links.append((region, ref, href, observation, key))
    output = []
    for region, ref, href, observation, key in links:
        if region.key not in targets:
            continue
        destinations = []
        owner_conflict = False
        inheritance = ()
        reviewable = bool(observation.snapshot_id and incoming[observation.snapshot_id] == {region.key})
        if reviewable:
            owners = []
            for sid in (observation.snapshot_id, observation.dom_snapshot_id):
                local = [entry for entry in regions.get(sid, ()) if entry.heading_level in {1, 2}]
                local = [entry for entry in local if entry.heading_level == 1] or local
                if len(local) == 1:
                    owners.append(local[0])
            if len(owners) == 2 and not owners[0].names & owners[1].names:
                owner_conflict = any(owner.names & region.names for owner in owners)
            for owner in owners:
                sid = owner.key[0]
                if not owner_conflict and owner.names & region.names:
                    destinations.append(_profile_contact_region(pages[sid], owner, regions[sid], lab, organization))
            if (key is not None and not region.statement_only and not owner_conflict
                    and card_routes[region.key] == {key} and card_owners[key] == {region.key}):
                representations = {sid: _primary_profile_owners(pages[sid], regions[sid])
                                   for sid in (observation.snapshot_id, observation.dom_snapshot_id) if sid in pages}
                if all(len(anchors) <= 1 and all(anchor.names & region.names for anchor in anchors)
                       and not _profile_title_conflicts(pages[sid], region.names)
                       for sid, anchors in representations.items()):
                    inheritance = tuple(sid for sid, anchors in representations.items() if not anchors)
        output.extend(ProfileLink(region, ref, href, destination, observation, owner_conflict, reviewable, inheritance)
                      for destination in destinations or (None,))
    return tuple(output)


def _representation_pairs(pages, regions, targets, links):
    """Bind a visible DOM card to one HTTP card using a unique, shared anchor."""
    observed_hrefs = defaultdict(set)
    for link in links:
        if link.observation.snapshot_id:
            observed_hrefs[link.origin.key].add(link.href.quote)
    paired = {}
    for sid, dom in pages.items():
        parent_id = dom.snapshot.parent_http_snapshot_id
        if parent_id not in pages:
            continue
        http = pages[parent_id]
        http_ids, dom_ids = _unique_ids(http), _unique_ids(dom)
        http_has_base = re.search(r"<base\b", http.document.html_text, re.I) is not None
        dom_has_base = re.search(r"<base\b", dom.document.html_text, re.I) is not None
        dom_candidates = defaultdict(list)
        for candidate in regions[sid]:
            if candidate.affiliation or candidate.past or candidate.affiliation_conflict:
                hrefs = {href.quote for _, href in _profile_hrefs(dom, candidate, dom_has_base)}
                dom_candidates[candidate.names, candidate.role].append((candidate, hrefs))
        options = defaultdict(list)
        for original in regions[parent_id]:
            original_ids = _region_ids(original, http_ids)
            original_hrefs = {href.quote for _, href in _profile_hrefs(http, original, http_has_base)}
            for candidate, dom_hrefs in dom_candidates[original.names, original.role]:
                if original_hrefs and dom_hrefs and original_hrefs.isdisjoint(dom_hrefs):
                    continue
                shared_href = observed_hrefs.get(original.key, set()) & dom_hrefs
                if original_ids & _region_ids(candidate, dom_ids) or shared_href:
                    options[original.key].append(candidate)
        matches = Counter(item.key for group in options.values() for item in group)
        for key, group in options.items():
            if key in targets and len(group) == 1 and matches[group[0].key] == 1:
                paired[key] = group[0]
    return paired


def _unique_ids(page):
    ids = {block.block_id: dict(block.attributes).get("id") for block in page.document.blocks}
    counts = Counter(ids.values())
    return {bid: value for bid, value in ids.items() if value and counts[value] == 1}


def _region_ids(region, ids):
    blocks = (region.key[1], *(ref.block_id for ref in region.name_refs))
    return {ids[bid] for bid in blocks if bid in ids}


def _representation_contact_conflict(pages, addresses):
    by_snapshot = defaultdict(set)
    for address in addresses:
        by_snapshot[address.refs[0].snapshot_id].add(address.address)
    for sid, contacts in by_snapshot.items():
        parent_id = pages[sid].snapshot.parent_http_snapshot_id
        prior = by_snapshot.get(parent_id, set())
        if prior and contacts.isdisjoint(prior):
            return True
    return False


def _safe_exact_quote(address, names):
    if len(address.refs) == 1 and address.refs[0].attribute == "href":
        return address.refs[0].quote[7:] == address.address
    prefix, token, suffix = "".join(ref.quote for ref in address.refs).partition(address.spelling or address.address)
    if not token or suffix.strip(" .;•\t\r\n)>]"):
        return False
    label = _contact_prefix(prefix)
    return not label or _personal_contact_label(label, names)


def review_membership(subject, email: SecretStr, evidence_pages: Iterable[SnapshotEvidence],
                      *, inspect=None, main_snapshot_id=None,
                       rejected=None, destination_key=None, inherited_contacts=None) -> MembershipReview:
    """Return an internal decision and its proof; no responses or network calls."""
    pages = {page.snapshot.snapshot_id: page for page in evidence_pages}
    main = pages.get(main_snapshot_id)
    title = (" ".join(main.document.title.split()) if main and main.document.title else "")
    if main and not title:
        title = next((text.raw_text.strip() for text in main.document.texts
                      if main.document.blocks[text.block_id].tag == "h1"
                      and _LAB_NAME.fullmatch(_normalize(text.raw_text))), "")
    laboratory_name = title if _LAB_NAME.fullmatch(title.casefold()) and not contains_contact(title) else None
    target = _Target(subject.name, subject.organization)
    lab = _normalize(laboratory_name or "")
    regions = {sid: _person_regions(page, target, lab) for sid, page in pages.items()}
    targets = {
        region.key: region for group in regions.values() for region in group
        if pages[region.key[0]].snapshot.method == "http_html"
        and target.normalized in region.names and region.affiliation and not region.past
        and _publishable(region.member_refs)
    }
    links = _linked_profiles(pages, targets, regions, inspect, lab, target.organization, destination_key)
    paired = _representation_pairs(pages, regions, targets, links)
    by_origin = defaultdict(list)
    for link in links:
        if link.destination is not None and not contains_contact(link.href.quote):
            by_origin[link.origin.key].append(link)
    profile_owners = tuple(item.destination for values in by_origin.values() for item in values)
    profile_keys = {owner.key for owner in profile_owners}
    # An explicit sentence inside the already linked owner's body supplies
    # evidence for that person. It cannot start a second confirmation path.
    targets = {
        key: region for key, region in targets.items()
        if not (region.statement_only and any(key[0] == owner.key[0] and key[1] in owner.blocks
                   and region.names & owner.names for owner in profile_owners))
    }
    address = email.get_secret_value()
    observed = {sid: page.addresses(allow_split_text=True) for sid, page in pages.items()}
    contacts = {region.key: tuple(item for item in observed[sid] if _private_contact(item, region))
                for sid, group in regions.items() for region in group}
    for profiles in by_origin.values():
        for link in profiles:
            destination = link.destination
            contacts[destination.key] = tuple(item for item in observed[destination.key[0]]
                                              if _private_contact(item, destination))
    paired_keys = {region.key for region in paired.values()}
    foreign_exact = any(
        item.address == address for group in regions.values() for region in group
        if region.key not in targets and region.key not in profile_keys and region.key not in paired_keys
        and target.normalized not in region.names
        for item in contacts[region.key]
    )
    candidates = []
    identified_exact = 0
    for key, region in targets.items():
        profiles = tuple(by_origin[key])
        additional = (paired[key],) if key in paired else ()
        inherited = {}
        if inherited_contacts is not None:
            for link in links:
                if link.origin.key == key and link.reviewable_destination and not link.owner_conflict:
                    for sid in link.inheritance_snapshots:
                        inherited.update(inherited_contacts(pages[sid], link, laboratory_name, observed[sid]))
        local = tuple(dict.fromkeys((*contacts[key], *(item for mirror in additional for item in contacts[mirror.key]),
                                    *inherited,
                                    *(item for link in profiles
                                                       for item in contacts[link.destination.key]))))
        exact = tuple(item for item in local if item.address == address and item.exact_eligible)
        identified_exact += bool(exact)
        contradiction = None
        if (_membership_contradiction((region, *additional, *(link.destination for link in profiles)))
                or any(link.owner_conflict and link.origin.key == key for link in links)):
            contradiction = "membership_contradiction"
        elif _representation_contact_conflict(pages, local) or (
            not exact and any(item.address != address for item in local)
        ):
            contradiction = "different_public_email"
        proof = list(region.member_refs)
        public_exact = []
        for item in exact:
            link = next((link for link in profiles if all(
                span.snapshot_id == link.destination.key[0] and span.block_id in link.destination.blocks
                for span in item.refs
            )), None)
            if not _safe_exact_quote(item, region.names):
                continue
            proof.extend(inherited.get(item, ()))
            if link is not None:
                proof.extend((link.href, *link.destination.name_refs))
            for mirror in additional:
                if item.refs[0].snapshot_id == mirror.key[0]:
                    proof.extend(mirror.member_refs)
            public_exact.append(item)
            proof.extend(item.refs)
        candidates.append(Candidate(region, profiles, local, tuple(dict.fromkeys(proof)),
                                    tuple(public_exact), contradiction, additional))

    def result(status, reason, *, selected=None, evidence=(), offer=()):
        return MembershipReview(status, reason, tuple(candidates), offer, selected, tuple(evidence), links,
                                laboratory_name, foreign_exact)

    exact = [item for item in candidates if item.exact and not item.contradiction
             and (rejected is None or not rejected(item, True))]
    if len(exact) == 1 and not foreign_exact and identified_exact == 1:
        return result(MembershipStatus.VERIFIED, "exact_public_email", selected=exact[0], evidence=exact[0].evidence)
    if identified_exact > 1 or foreign_exact:
        safe = tuple(dict.fromkeys(ref for item in candidates for ref in item.region.member_refs))
        if safe:
            return result(MembershipStatus.CONFLICT, "competing_email_owner", evidence=safe)
        return result(MembershipStatus.UNVERIFIED, "private_conflict")
    eligible = tuple(item for item in candidates if not item.contradiction
                     and not any(address == other.address and other.exact_eligible for other in item.addresses)
                     and (rejected is None or not rejected(item, False)))
    if eligible and len({item.region.role for item in eligible}) == len(eligible):
        safe = tuple(dict.fromkeys(ref for item in eligible for ref in item.region.member_refs))
        return result(MembershipStatus.NEEDS_CONFIRMATION, "public_email_unavailable", evidence=safe, offer=eligible)
    conflicts = [item for item in candidates if item.contradiction]
    if not eligible and conflicts:
        safe = tuple(dict.fromkeys(ref for item in conflicts for ref in item.region.member_refs))
        reason = ("membership_contradiction" if any(item.contradiction == "membership_contradiction" for item in conflicts)
                  else "different_public_email")
        return result(MembershipStatus.CONFLICT, reason, evidence=safe)
    return result(MembershipStatus.UNVERIFIED, "ambiguous_membership" if eligible else "no_verified_candidate")

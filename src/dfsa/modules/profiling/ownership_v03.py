"""Structural person scopes for ST4. Claim attribution remains separate."""

from collections.abc import Mapping
from dataclasses import dataclass, replace
import re

from ._evidence_v03 import SnapshotEvidence, Span
from ._structure import _Document, _HEADINGS, _PAGE, _chrome, _normalize, _person
from .identity_v2 import index_document
from .membership_v03 import (
    Candidate, _NONMEMBER_SECTION, _PAST, _ROSTER, _Target, _institutional_heading, _lab_statements,
    _labeled_heading_section, _labeled_institutional_blocks, _membership_contradiction, _named_anchors,
    _private_contact, heading_section, personal_section, shared_profile_block,
)

_PERSONAL_SECTION = re.compile(
    r"(?:(?:my |personal |selected )?(?:bio(?:graphy)?|about me|research(?: interests)?|publications|"
    r"experience|education|activities|awards|teaching|skills)|약력|경력|연구 관심 분야|개인 활동|논문)"
)
_INSTITUTIONAL_REGION = re.compile(r"(?:lab |group |team |department )?(?:projects|news|contact)")


@dataclass(frozen=True)
class OwnedRegion:
    snapshot_id: str
    root: int
    blocks: frozenset[int]
    ownership_refs: tuple[Span, ...]
    direct_refs: tuple[Span, ...]
    inherited: bool = False


def _excluded_blocks(tree, roots, owner_block):
    excluded = set()
    labeled = set(_labeled_institutional_blocks(tree, roots))
    for bid in roots:
        block = tree.blocks[bid]
        if (_chrome(block) or bid in labeled or shared_profile_block(block)
                or (_person(block) and not tree.inside(owner_block, bid))):
            excluded.update(tree.descendants[bid])
    for unit in tree.units:
        if unit.block_id not in roots or tree.blocks[unit.block_id].tag not in _HEADINGS:
            continue
        if unit.value == "contact":
            # A generic Contact heading can be the first peer section in an
            # otherwise personal container. Its content is still excluded.
            excluded.update(heading_section(tree, unit.block_id) & roots)
        elif (_institutional_heading(unit.value) or _ROSTER.fullmatch(unit.value) or _PAST.search(unit.value)
                or _NONMEMBER_SECTION.fullmatch(unit.value)
                or _INSTITUTIONAL_REGION.fullmatch(unit.value)):
            excluded.update(_labeled_heading_section(tree, unit.block_id, None, owner_block) & roots)
    return excluded


def _profile_regions(page, link):
    destination = link.destination
    owner = destination.name_refs[0]
    tree = _Document(page.document)
    path = tree.paths[owner.block_id]
    owner_heading = next((bid for bid in path if tree.blocks[bid].tag in _HEADINGS), None)
    if owner_heading is None:
        return ()
    scope = tree.blocks[owner_heading].parent_id
    if scope is None:
        return ()
    if tree.blocks[scope].tag == "header" and tree.blocks[scope].parent_id is not None:
        scope = tree.blocks[scope].parent_id
    roots = tree.descendants[scope]
    excluded = (roots - destination.blocks) | _excluded_blocks(tree, roots, owner.block_id)
    # A published name is local ownership proof. The incoming link is a
    # separate cross-snapshot proof, never direct evidence of a profile claim.
    proof = (link.href, *destination.name_refs)
    output = []

    def add(root, direct, *, heading=()):
        blocks = frozenset(tree.descendants[root])
        local = tuple(ref for ref in direct if ref.block_id in blocks)
        if blocks.isdisjoint(excluded) and (local or heading):
            output.append(OwnedRegion(page.snapshot.snapshot_id, root, blocks, (*proof, *heading), local))

    if (tree.blocks[destination.key[1]].tag not in _PAGE and
            roots == tree.descendants[destination.key[1]] and not excluded
            and roots <= destination.blocks):
        add(destination.key[1], destination.name_refs)
        return tuple(output)

    add(owner_heading, destination.name_refs)
    for unit in tree.units:
        bid = unit.block_id
        if (bid not in roots or bid in excluded or bid <= owner_heading
                or tree.blocks[bid].tag not in _HEADINGS
                or not (personal_section(unit.value) or _PERSONAL_SECTION.fullmatch(unit.value))):
            continue
        direct = tuple(page.text(index) for index in unit.indices
                       if page.document.texts[index].raw_text.strip())
        parent = tree.blocks[bid].parent_id
        if parent is not None and parent != scope and tree.blocks[parent].tag not in _PAGE:
            if tree.descendants[parent].isdisjoint(excluded) and not tree.inside(owner.block_id, parent):
                add(parent, direct)
                continue
        add(bid, direct)
        sibling = tree.next_siblings.get(bid)
        while sibling is not None and tree.blocks[sibling].tag not in _HEADINGS and sibling not in excluded:
            add(sibling, (), heading=direct)
            sibling = tree.next_siblings.get(sibling)
    return tuple(output)


def _inherited_profile_regions(page, link, laboratory_name):
    tree = index_document(page.document)
    mains = [bid for bid, block in tree.blocks.items() if block.tag == "main"]
    if len(mains) > 1:
        return
    scope = mains[0] if mains else next(
        (bid for bid, block in tree.blocks.items() if block.tag == "body"), min(tree.blocks)
    )
    roots = tree.descendants[scope]
    if any(unit.block_id in roots and tree.blocks[unit.block_id].tag == "h1"
           and (_ROSTER.fullmatch(unit.value) or _institutional_heading(unit.value))
           for unit in tree.units):
        return
    excluded = _excluded_blocks(tree, roots, scope)
    # Unmarked person headings and explicit name fields can still start
    # an independent region inside an otherwise personal page.
    for bid, (_, _, names, _) in _named_anchors(page, tree, _Target(link.origin.name, "")).items():
        if bid in roots and names.isdisjoint(link.origin.names):
            if tree.blocks[bid].tag in _HEADINGS:
                excluded.update(_labeled_heading_section(tree, bid, scope, scope))
            else:
                container = next((root for root in tree.paths[bid] if root != scope
                                  and tree.blocks[root].tag in {"article", "section", "li", "tr", "dl"}), bid)
                excluded.update(tree.descendants[container])

    proof = (link.href, *link.origin.member_refs)
    headings = {bid for bid in roots if tree.blocks[bid].tag in _HEADINGS}
    output = []
    for unit in tree.units:
        bid = unit.block_id
        if (bid not in roots or bid in excluded or tree.blocks[bid].tag not in _HEADINGS
                or not personal_section(unit.value) or page.has_inline_exclusions(unit.indices)):
            continue
        heading = tuple(page.text(index) for index in unit.indices if page.document.texts[index].raw_text.strip())
        if not heading or not all(page.validate(span) for span in heading):
            continue
        parent = tree.blocks[bid].parent_id
        if parent is not None and parent != scope and tree.blocks[parent].tag in {"section", "article", "div"}:
            blocks = frozenset(tree.descendants[parent])
            if (blocks.isdisjoint(excluded) and headings & blocks == {bid}
                    and all(item.indices[0] >= unit.indices[0] for item in tree.units if item.block_id in blocks)):
                output.append(OwnedRegion(page.snapshot.snapshot_id, parent, blocks, (*proof, *heading), (), inherited=True))
                continue
        sibling = tree.next_siblings.get(bid)
        while sibling is not None and sibling not in excluded:
            blocks = frozenset(tree.descendants[sibling])
            if headings & blocks:
                break
            if blocks.isdisjoint(excluded) and any(item.block_id in blocks for item in tree.units):
                output.append(OwnedRegion(page.snapshot.snapshot_id, sibling, blocks, (*proof, *heading), (), inherited=True))
            sibling = tree.next_siblings.get(sibling)

    owned_blocks = {bid for region in output for bid in region.blocks}
    first_section = min((bid for bid in headings - excluded if tree.blocks[bid].tag != "h1"), default=len(tree.blocks))
    intro = {bid for bid in roots - excluded if bid < first_section
             and tree.blocks[bid].parent_id == scope and tree.blocks[bid].tag == "p"}
    # The opening can disprove ownership without supplying any publishable facts.
    attributable = owned_blocks | intro
    units = (unit for unit in tree.units
             if unit.block_id in attributable and not page.has_inline_exclusions(unit.indices))
    statements = tuple(statement for statement in _lab_statements(
        page, units, link.origin.names, _normalize(laboratory_name or ""), implicit_owner=True,
    ) if all(page.validate(ref) for ref in statement.refs))
    if not _membership_contradiction((link.origin, replace(link.origin, lab_statements=statements))):
        yield from output


def inherited_contact_proof(page, link, laboratory_name, addresses):
    """Review a contact field without publishing its paragraph as personal context."""
    if page.snapshot.snapshot_id not in link.inheritance_snapshots or not addresses:
        return
    regions = tuple(_inherited_profile_regions(page, link, laboratory_name))
    if not regions:
        return
    tree = index_document(page.document)
    headings = [unit for unit in tree.units if tree.blocks[unit.block_id].tag in _HEADINGS
                and unit.value == "contact"]
    if len(headings) != 1:
        return
    heading, = headings
    bid = heading.block_id
    parent = tree.blocks[bid].parent_id
    paragraph = tree.next_siblings.get(bid)
    if (paragraph is None or tree.blocks[paragraph].tag != "p"
            or page.has_inline_exclusions(heading.indices)
            or any(_labeled_institutional_blocks(tree, tree.paths[bid]))):
        return
    # Generic Contact is excluded from claims. Require a separately proven
    # personal section in this same container, not just a link to a contact page.
    peer = next((ref for region in regions for ref in region.ownership_refs
                 if ref.snapshot_id == page.snapshot.snapshot_id
                 and tree.blocks[ref.block_id].parent_id == parent
                 and personal_section(_normalize(ref.quote)) in {"bio", "interest", "education"}), None)
    if peer is None:
        return
    blocks = frozenset(tree.descendants[paragraph])
    if not blocks.isdisjoint(_excluded_blocks(tree, blocks, paragraph)):
        return
    refs = tuple(page.text(i) for i in heading.indices if page.document.texts[i].raw_text.strip())
    if not refs or not all(page.validate(ref) for ref in (*refs, peer)):
        return
    region = replace(link.origin, blocks=blocks, name_refs=refs)
    section = heading_section(tree, bid)
    local = [item for item in addresses if any(ref.block_id in section for ref in item.refs)]
    if len(local) != 1:
        return
    item, = local
    if (_private_contact(item, region) and all(page.validate(ref) for ref in item.refs)
            and not any(other is not item and other.address == item.address for other in addresses)):
        yield item, (link.href, *refs, peer)


def _card_ownership(card, page):
    sid, root = card.key
    tree = _Document(page.document)
    blocked = _excluded_blocks(tree, card.blocks, card.name_refs[0].block_id)
    usable = card.blocks - blocked
    if root in usable and tree.blocks[root].tag not in _PAGE:
        if usable != tree.descendants[root]:
            owner = card.name_refs[0].block_id
            root = next((bid for bid in tree.paths[owner] if bid in usable
                         and tree.blocks[bid].tag in _HEADINGS), owner)
            usable = frozenset(tree.descendants[root]) & usable
        direct = tuple(ref for ref in card.name_refs if ref.block_id in usable)
        if direct:
            return OwnedRegion(sid, root, usable, card.member_refs, direct)
    return None


def resolve_ownership(candidate: Candidate | None, pages: Mapping[str, SnapshotEvidence], *,
                      profile_links=(), laboratory_name=None) -> tuple[OwnedRegion, ...]:
    """Use the selected candidate's independently checked representations and profile links."""
    if candidate is None:
        return ()
    cards = [
        region for card in (candidate.region, *candidate.additional_regions)
        if (region := _card_ownership(card, pages[card.key[0]])) is not None
    ]
    for link in candidate.profiles:
        if link.destination is not None:
            cards.extend(_profile_regions(pages[link.destination.key[0]], link))
    for link in profile_links:
        if link.origin.key == candidate.key:
            for sid in link.inheritance_snapshots:
                if sid in pages:
                    cards.extend(_inherited_profile_regions(pages[sid], link, laboratory_name))
    unique = {}
    for region in cards:
        key = (region.snapshot_id, region.root)
        if key in unique or any(region.snapshot_id == prior.snapshot_id and region.blocks & prior.blocks
                                for prior in unique.values()):
            continue
        unique[key] = region
    return tuple(unique.values())


def validate_region_evidence(page: SnapshotEvidence, region: OwnedRegion, span: Span) -> bool:
    """Check original text or href and actual structural ownership, without inferring a Claim."""
    if (span.snapshot_id != region.snapshot_id or span.block_id not in region.blocks
            or not 0 <= region.root < len(page.document.blocks)
            or not 0 <= span.block_id < len(page.document.blocks)):
        return False
    block = page.document.blocks[span.block_id]
    while True:
        if _chrome(block):
            return False
        if block.block_id == region.root:
            return page.validate(span)
        if block.parent_id is None:
            return False
        block = page.document.blocks[block.parent_id]

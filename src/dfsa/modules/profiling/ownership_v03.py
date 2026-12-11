"""Structural person scopes for ST4. Claim attribution remains separate."""

from collections.abc import Mapping
from dataclasses import dataclass
import re

from ._evidence_v03 import SnapshotEvidence, Span
from ._structure import _Document, _HEADINGS, _PAGE, _chrome, _person
from .membership_v03 import (
    Candidate, _PAST, _ROSTER, _institutional_heading, _labeled_heading_section, _labeled_institutional_blocks,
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


def _excluded_blocks(tree, roots, owner_block):
    excluded = set()
    labeled = set(_labeled_institutional_blocks(tree, roots))
    for bid in roots:
        block = tree.blocks[bid]
        attrs = dict(block.attributes)
        markers = " ".join((attrs.get("id") or "", attrs.get("class") or ""))
        excluded_markers = {"lab-research", "lab-projects", "org-context", "related-people", "other-members"}
        if (_chrome(block) or bid in labeled or set(markers.casefold().split()) & excluded_markers
                or (_person(block) and not tree.inside(owner_block, bid))):
            excluded.update(tree.descendants[bid])
    for unit in tree.units:
        if unit.block_id not in roots or tree.blocks[unit.block_id].tag not in _HEADINGS:
            continue
        if (_institutional_heading(unit.value) or _ROSTER.fullmatch(unit.value) or _PAST.search(unit.value)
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
                or tree.blocks[bid].tag not in _HEADINGS or not _PERSONAL_SECTION.fullmatch(unit.value)):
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


def resolve_ownership(candidate: Candidate | None, pages: Mapping[str, SnapshotEvidence]) -> tuple[OwnedRegion, ...]:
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

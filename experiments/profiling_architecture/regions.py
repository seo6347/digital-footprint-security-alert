"""Bounded directory candidates prior to any role or affiliation interpretation."""

from collections import defaultdict
from dataclasses import dataclass

from dfsa.modules.profiling import identity_v2 as identity

from common import original_reference, shareable


@dataclass(frozen=True)
class Card:
    root: int
    anchor: int
    name: str
    refs: tuple
    fields: tuple
    unclassified: tuple


def acquired_urls(trees):
    destinations = defaultdict(list)
    for sid, tree in trees.items():
        destinations[tree.document.final_url].append(sid)
    return destinations


def known_owners(trees, names):
    owners = set()
    for tree in trees.values():
        for unit in tree.units:
            tag = tree.blocks[unit.block_id].tag
            if tag in identity._HEADINGS:
                found = identity._link_owner((unit.value,))
                if found.isdisjoint(names):
                    owners.update(found)
        links = identity._person_links(tree, identity._visible_links(tree))
        for _, _, _, link_owners in links:
            if link_owners.isdisjoint(names):
                owners.update(link_owners)
    return owners - names


def loose_card(tree, subject, destinations):
    """Find a single same-origin, single-owner directory card from actual links."""
    doc = tree.document
    person_links = tuple(identity._person_links(tree, identity._visible_links(tree)))
    names = identity.aliases(subject, ())
    named = [(link, url, owners) for link, url, _, owners in person_links if owners & names]
    if len(named) != 1:
        return None
    link, destination, owners = named[0]
    if (len(destinations.get(destination, ())) != 1 or doc.source_id in destinations[destination]
            or any(peer is not link and url == destination for peer, url, _, _ in person_links)):
        return None
    if not destination.startswith("https://lab.example.invalid/"):
        return None
    refs = identity.references(doc, link.text_indices)
    if not refs or not all(original_reference({doc.source_id: doc}, ref) for ref in refs):
        return None

    def path_to_parent(block_id, parent):
        path = tree.paths[block_id]
        if parent in path:
            return tuple(tree.blocks[bid].tag for bid in path[:path.index(parent)])
        return ()

    for root in tree.paths[link.block_id]:
        block = tree.blocks[root]
        if identity._shared_container(block) or identity._chrome(block):
            break
        if block.tag in {"main", "body", "html", "document"}:
            break
        if block.tag != "div":
            continue
        shape = path_to_parent(link.block_id, block.parent_id)
        peers = [(peer, url) for peer, url, _, _ in person_links if peer is not link]
        if not shape or not any(
            shape == path_to_parent(peer.block_id, block.parent_id)
            and not tree.inside(peer.block_id, root)
            and url.startswith("https://lab.example.invalid/") for peer, url in peers
        ):
            continue
        if any(tree.inside(peer.block_id, root) for peer, _ in peers):
            return None
        if any(identity._directory_nested_boundaries(tree, root)):
            return None
        by_block = defaultdict(list)
        for unit in tree.units:
            by_block[unit.block_id].append(unit)
        fields = []
        unclassified = []
        indices = {ref.text_id for ref in refs}
        for unit in tree.units:
            if not tree.inside(unit.block_id, root):
                continue
            if tree.blocks[unit.block_id].tag in identity._HEADINGS:
                return None
            if indices.intersection(unit.indices):
                unclassified.extend(i for i in unit.indices if i not in indices and doc.texts[i].raw_text.strip())
                continue
            field = identity._field(tree, unit, by_block)
            if not field:
                continue
            if field.label not in identity._ORG_LABELS | identity._LAB_LABELS:
                return None
            if (identity.organization_subtype(field.label, field.value) == "laboratory"
                    and not identity._laboratory_value(field.value)):
                return None
            fields.append(field)
        normalized_name, = names
        display = "".join(ref.quote for ref in refs).strip()
        anchor = identity.Field("name", display, tuple(ref.text_id for ref in refs))
        return Card(root, link.block_id, normalized_name, refs, (anchor, *fields), tuple(unclassified))
    return None


def as_region(document, card):
    return identity.Region(document.source_id, card.anchor, card.root, card.name,
                           card.fields[0].indices, card.fields, minimal=True, directory_card=True)


def region_record(region, origin):
    return {"root": region.root, "anchor": region.anchor, "origin": origin,
            "anchor_text_ids": list(region.anchor_indices)}


def verified_region(tree, region, others):
    """Check local owner boundaries before considering any proposed fact."""
    if not region.anchor_indices or region.root not in tree.blocks:
        return False
    doc = tree.document
    anchors = identity.references(doc, region.anchor_indices)
    if not anchors or any(not tree.inside(ref.block_id, region.root) for ref in anchors):
        return False
    return (all(original_reference({doc.source_id: doc}, ref) for ref in anchors)
            and not identity.contains_name(" ".join(ref.quote for ref in anchors), others))


def discovery_payload(subject, tree, card, others):
    if not all(shareable(ref, others) for ref in card.refs):
        return None
    if len(card.refs) != 1:
        return None
    anchor, = card.refs
    path = tree.paths[anchor.block_id]
    boundary = path[:path.index(card.root) + 1]
    return {
        "subject": {"name": subject.name, "organization": subject.organization},
        "documents": [{"document_id": tree.document.source_id,
                       "blocks": [{"block_id": bid, "parent_id": tree.blocks[bid].parent_id,
                                   "tag": identity.safe_structure_tag(tree.blocks[bid].tag)}
                                  for bid in boundary],
                       "texts": [{"text_id": anchor.text_id, "block_id": anchor.block_id, "text": anchor.quote}]}],
        "choices": [{"root": card.root, "anchor": list(anchor.location)}],
    }

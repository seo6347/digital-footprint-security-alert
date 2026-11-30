"""Internal HTML structure and field interpretation shared by profiling versions."""

import re
import unicodedata
from dataclasses import dataclass

from dfsa._documents import ParsedBlock, ParsedDocument

_INLINE = {"span", "a", "b", "strong", "em", "i", "small", "label", "code", "mark"}
_HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
_REGIONS = {"div", "section", "article", "li", "tr"}
_PAGE = {"document", "html", "body", "main"}
_CHROME = {"footer", "nav", "aside", "form", "head"}
_CARDS = {"card", "profile", "profile-card", "person", "person-card", "member",
          "member-card", "faculty", "faculty-card"}
_NAME = re.compile(r"^(?:name|이름|성명)\s*[:：]\s*(.+)$")
_EMAIL_LABEL = re.compile(r"^(?:e-?mail|이메일|전자\s*우편)\s*[:：]\s*")
_ORG_LABEL = re.compile(r"^(?:affiliation|organization|university|소속|대학교)\s*[:：]\s*")
# Match whole visible fields below. No suffix/prefix address matches are used.
_EMAIL = re.compile(r"[\w.!#$%&'*+/=?^`{|}~-]+@[\w-]+(?:\.[\w-]+)+")


def _normalize(value: str) -> str:
    return " ".join(unicodedata.normalize("NFC", value).split()).casefold()


def _person(block: ParsedBlock) -> bool:
    if block.tag in _PAGE:
        return False
    attrs = dict(block.attributes)
    classes = set((attrs.get("class") or "").casefold().split())
    itemtypes = (attrs.get("itemtype") or "").split()
    return bool(classes & _CARDS) or any(
        value.rstrip("/") in {"https://schema.org/Person", "http://schema.org/Person"}
        for value in itemtypes
    )


def _chrome(block: ParsedBlock) -> bool:
    attrs = dict(block.attributes)
    roles = set((attrs.get("role") or "").casefold().split())
    markers = set((attrs.get("class") or "").casefold().split())
    markers.add((attrs.get("id") or "").casefold())
    return (block.tag in _CHROME
            or bool(roles & {"contentinfo", "navigation", "complementary", "banner"})
            or bool(markers & {"footer", "site-footer", "navigation", "navbar", "site-header"}))


def _footer(block: ParsedBlock) -> bool:
    return block.tag == "footer" or "contentinfo" in (dict(block.attributes).get("role") or "").casefold().split()


def _property(block: ParsedBlock, name: str) -> bool:
    return name in (dict(block.attributes).get("itemprop") or "").split()


@dataclass(frozen=True)
class _Unit:
    block_id: int
    value: str
    indices: tuple[int, ...]


class _Document:
    """Index containment once; never join structural siblings into a field."""

    def __init__(self, document: ParsedDocument):
        self.document = document
        self.blocks = {block.block_id: block for block in document.blocks}
        self.first_children = {}
        for block in document.blocks:
            self.first_children.setdefault(block.parent_id, block.block_id)
        self.paths = {}
        for block in document.blocks:
            path = []
            current = block
            while current is not None:
                path.append(current.block_id)
                current = self.blocks.get(current.parent_id)
            self.paths[block.block_id] = tuple(path)
        self.descendants = {bid: set() for bid in self.blocks}
        for bid, path in self.paths.items():
            for parent in path:
                self.descendants[parent].add(bid)
        self.units = self._text_units({bid for bid, path in self.paths.items()
                                      if not any(_chrome(self.blocks[parent]) for parent in path)})
        # A Name dt establishes a separate ownership boundary, including when
        # malformed. Never borrow its dd fields for an enclosing heading.
        self.definition_names = {}
        self.named_lists = set()
        self.ambiguous_lists = set()
        by_block = {}
        for unit in self.units:
            by_block.setdefault(unit.block_id, []).append(unit)
        children = {}
        for block in document.blocks:
            children.setdefault(block.parent_id, []).append(block)
        self.previous_siblings = {}
        self.next_siblings = {}
        for siblings in children.values():
            for left, right in zip(siblings, siblings[1:]):
                self.previous_siblings[right.block_id] = left.block_id
                self.next_siblings[left.block_id] = right.block_id
        for bid, block in self.blocks.items():
            if block.tag != "dl":
                continue
            entries = children.get(bid, [])
            for index, entry in enumerate(entries):
                labels = by_block.get(entry.block_id, [])
                if entry.tag != "dt" or len(labels) != 1:
                    continue
                if labels[0].value.rstrip(":：") not in {"name", "이름", "성명"}:
                    continue
                self.named_lists.add(bid)
                descriptions = []
                for following in entries[index + 1:]:
                    if following.tag == "dt":
                        break
                    descriptions.append(following)
                # Several descriptions may be aliases or several people. P0
                # does not infer that relationship, even for repeated values.
                if len(descriptions) != 1:
                    self.ambiguous_lists.add(bid)
                for description in descriptions:
                    values = by_block.get(description.block_id, [])
                    if description.tag != "dd" or len(values) != 1:
                        self.ambiguous_lists.add(bid)
                        continue
                    self.definition_names[description.block_id] = values[0].value

    def _text_units(self, allowed):
        units, pending = [], []
        owner = None

        def flush():
            if pending:
                value = _normalize("".join(self.document.texts[i].raw_text for i in pending))
                if value:
                    units.append(_Unit(owner, value, tuple(pending)))
                pending.clear()

        for index, text in enumerate(self.document.texts):
            if text.block_id not in allowed:
                flush()
                owner = None
                continue
            flow = next(bid for bid in self.paths[text.block_id] if self.blocks[bid].tag not in _INLINE
                        or _property(self.blocks[bid], "name") or _person(self.blocks[bid]))
            if flow != owner:
                flush()
                owner = flow
            pending.append(index)
        flush()
        return units

    def footer_units(self):
        """Read site footer text separately from the person index."""
        footer_ids = {bid for bid, block in self.blocks.items() if _footer(block)}
        if not footer_ids:
            return []
        allowed = set()
        for bid, path in self.paths.items():
            footers = footer_ids.intersection(path)
            if len(footers) != 1:
                continue
            footer, = footers
            if any(_person(block) or block.tag == "address" or (_chrome(block) and block.block_id != footer)
                   for block in (self.blocks[parent] for parent in path)):
                continue
            if any(self.blocks[parent].tag in {"article", "section", "header"}
                   for parent in path[path.index(footer) + 1:]):
                continue
            allowed.add(bid)
        return self._text_units(allowed)

    def inside(self, child: int, root: int) -> bool:
        return root in self.paths[child]

    def local(self, unit: _Unit, root: int) -> bool:
        """No intervening card/container can donate fields to its ancestor."""
        path = self.paths[unit.block_id]
        return root in path and not any(
            self.blocks[bid].tag in _REGIONS or bid in self.named_lists or _person(self.blocks[bid])
            for bid in path[:path.index(root)]
        )

    def roots(self, unit: _Unit) -> tuple[int, ...]:
        roots = []
        for bid in self.paths[unit.block_id]:
            block = self.blocks[bid]
            if block.tag in _REGIONS or bid in self.named_lists or _person(block):
                roots.append(bid)
            if bid in self.named_lists or _person(block) or block.tag in {"tr", "li", "article"}:
                break
        return tuple(roots)


def _name(unit: _Unit, tree: _Document, expected: str) -> str | None:
    block = tree.blocks[unit.block_id]
    labeled = _NAME.fullmatch(unit.value)
    if labeled:
        return labeled[1]
    if unit.block_id in tree.definition_names:
        return tree.definition_names[unit.block_id]
    if block.tag in _HEADINGS or _property(block, "name"):
        return unit.value
    if block.tag == "td":
        parent = tree.blocks.get(block.parent_id)
        if parent and parent.tag == "tr":
            if tree.first_children[parent.block_id] == block.block_id:
                return unit.value
    # Bare names are supported only at a bounded card/item's own text level.
    if unit.value == expected and (_person(block) or block.tag == "li"):
        return unit.value
    return None


def _email(unit: _Unit) -> str | None:
    value = _EMAIL_LABEL.sub("", unit.value)
    return value if _EMAIL.fullmatch(value) else None


def _organization(unit: _Unit) -> str | None:
    value = _ORG_LABEL.sub("", unit.value)
    if re.search(r"\buniversity\b", value) or value.endswith("대학교"):
        return value
    return None

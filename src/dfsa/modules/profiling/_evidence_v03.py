"""Original locators and published address tokens from one current snapshot."""

from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from functools import cached_property
from html import unescape
import re
from unicodedata import category
from urllib.parse import parse_qsl, unquote
from uuid import uuid4

from email_validator import EmailNotValidError, validate_email

from dfsa._documents import DocumentSnapshot, SnapshotReference
from dfsa.contracts.v03 import Evidence
from dfsa.modules.explorer._state_v03 import CheckedDOMSnapshot
from dfsa.modules.explorer.parsing import _BLOCK, original_evidence_tags
from dfsa.modules.explorer.provenance import _check_text, _has_intact_snapshot

from ._provenance import using_original_tags

# Keep token spelling. The address validator is used for syntax only.
_LOCAL = r"\w\u0300-\u036f.!#$%&'*+/=?^{}|~\x60\-"
_DOMAIN = r"\w\u0300-\u036f.\-"
_ADDRESS = re.compile(rf"(?<![{_LOCAL}@])([{_LOCAL}]+(?:@|_at_)[{_DOMAIN}]+)(?![{_DOMAIN}@])")
_LOCAL_CHAR = re.compile(rf"[{_LOCAL}@]")
_DOMAIN_CHAR = re.compile(rf"[{_DOMAIN}@]")
_TAG_TAIL = r"""(?=[\s/>])(?:[^"'<>]|"[^"]*"|'[^']*')*>"""
_PHRASING = ("a|abbr|b|bdi|bdo|cite|code|data|del|dfn|em|font|i|ins|kbd|label|mark|"
             "s|samp|small|span|strike|strong|sub|sup|time|tt|u|var|wbr")
_INLINE_MARKUP = rf"(?:<!--.*?-->|</?(?:{_PHRASING}){_TAG_TAIL})"
_INLINE_GAP = re.compile(rf"{_INLINE_MARKUP}*", re.I | re.S)
_LINE_BREAK = re.compile(rf"{_INLINE_MARKUP}*<br{_TAG_TAIL}{_INLINE_MARKUP}*", re.I | re.S)
_ATTRIBUTE = re.compile(r"""\s+([^\s"'<>/=]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>]+)))?""")
_PHONE = re.compile(r"(?<!\w)\+?\d(?:[\d ()-]{6,})\d(?!\w)")
_CONTACT_FIELD = re.compile(r"\b(?:e-?mail(?: address)?|contact)$", re.I)
_SHARED_CONTACT_FIELD = re.compile(
    r"\b(?:lab|laboratory|office|department|general|team|group|shared|common|"
    r"organization|institution|university) (?:e-?mail|contact)\b"
    r"|(?:연구실|학과|대학|기관|대표|공용)\s*(?:연락처|이메일|메일)", re.I,
)


def _is_address(token: str) -> bool:
    try:
        validate_email(token, check_deliverability=False, allow_display_name=False)
    except EmailNotValidError:
        return False
    return True


def _tokens(text: str):
    if "@" not in text and "_at_" not in text:
        return
    for match in _ADDRESS.finditer(text):
        token = match[1].rstrip(".")
        start, end = match.span(1)
        # Combining marks outside the address regex's range can still extend
        # a Unicode token. A partial match would not be an exact comparison.
        if ((start > 0 and category(text[start - 1]).startswith("M"))
                or (end < len(text) and category(text[end]).startswith("M"))):
            continue
        # A literal mailbox can contain _at_ in its local part. Only decode
        # one unambiguous separator, keeping offsets in the published text.
        address = token if "@" in token else token.replace("_at_", "@")
        if _is_address(address):
            yield address, start, start + len(token)


def contains_contact(text: str) -> bool:
    return "@" in text or "_at_" in text or "mailto:" in text.casefold() or bool(_PHONE.search(text))


@dataclass(frozen=True)
class Span:
    snapshot_id: str
    block_id: int
    start: int
    end: int
    quote: str = field(repr=False)
    text_id: int | None = None
    attribute: str | None = None

    @classmethod
    def from_evidence(cls, evidence: Evidence):
        return cls(evidence.snapshot_id, evidence.block_id, evidence.start, evidence.end,
                   evidence.quote, evidence.text_id, evidence.attribute)

    def as_reference(self, source_id: str) -> SnapshotReference:
        if self.text_id is None:
            raise ValueError("Expected a text locator")
        return SnapshotReference(self.snapshot_id, source_id, self.block_id, self.text_id,
                                 self.start, self.end, self.quote)


@dataclass(frozen=True)
class Address:
    address: str = field(repr=False)
    refs: tuple[Span, ...]
    exact_eligible: bool
    prefix: str = field(default="", repr=False)
    link_text: str = field(default="", repr=False)
    shared_field: bool = False
    spelling: str = field(default="", repr=False)


class SnapshotEvidence:
    """A checked detached read. Recreate from DocumentStore after exploration."""

    def __init__(self, snapshot: DocumentSnapshot, *, verified=None, captured_on: date | None = None,
                 parent: "SnapshotEvidence | None" = None):
        if not _has_intact_snapshot(snapshot, "v0.3"):
            raise ValueError("Expected an intact v0.3 snapshot")
        capture = snapshot.synthetic_dom
        if snapshot.method == "rendered_dom" and (
            not isinstance(verified, CheckedDOMSnapshot) or verified.snapshot != snapshot or capture is None
            or parent is None or parent.snapshot.method != "http_html"
            or parent.snapshot.snapshot_id != snapshot.parent_http_snapshot_id
            or parent.snapshot.source_id != snapshot.source_id
            or parent.snapshot.final_url != snapshot.final_url
            or parent.document.original_url != snapshot.document.original_url
            or not _has_intact_snapshot(parent.snapshot, "v0.3")
        ):
            raise ValueError("Expected a registered DOM with a current HTTP parent")
        self.snapshot = snapshot
        self.document = snapshot.document
        self.captured_on = captured_on
        self.captured_year = captured_on.year if captured_on is not None else None
        self._verified = verified
        self._original = original_evidence_tags(self.document, visibility=capture.nodes if capture else None)
        if not self._original.structure_matches:
            raise ValueError("Parsed structure disagrees with the snapshot")

    def bind_original_tags(self):
        return using_original_tags(self.document, self._original)

    def has_inline_exclusions(self, indices):
        return not self._original.inline_excluded_texts.isdisjoint(indices)

    def text(self, index: int) -> Span:
        unit = self.document.texts[index]
        return Span(self.snapshot.snapshot_id, unit.block_id, unit.start, unit.end, unit.raw_text, text_id=index)

    def _href(self, index: int) -> Span | None:
        link = self.document.links[index]
        tag = self._original.links.get(id(link))
        if tag is None or [value for key, value in link.attributes if key == "href"] != [link.href]:
            return None
        start, end = tag
        raw = self.document.html_text[start:end]
        tag_name = re.match(r"<a(?=\s|/?>)", raw, re.I)
        if tag_name is None:
            return None
        match_end = tag_name.end()
        href = None
        while match := _ATTRIBUTE.match(raw, match_end):
            match_end = match.end()
            if match[1].lower() != "href":
                continue
            group = next((i for i in (2, 3, 4) if match[i] is not None), None)
            if group is None or href is not None or unescape(match[group]) != link.href:
                return None
            left, right = match.span(group)
            href = Span(self.snapshot.snapshot_id, link.block_id, start + left, start + right,
                        link.href, attribute="href")
        if re.fullmatch(r"\s*/?>", raw[match_end:]) is None:
            return None
        return href

    @cached_property
    def hrefs(self) -> dict[int, Span]:
        return {i: span for i in range(len(self.document.links)) if (span := self._href(i)) is not None}

    def validate(self, span: Span) -> bool:
        if span.snapshot_id != self.snapshot.snapshot_id or not span.quote.strip():
            return False
        if span.text_id is not None and span.attribute is None:
            if type(span.text_id) is not int or not 0 <= span.text_id < len(self.document.texts):
                return False
            whole = self.text(span.text_id)
            if span != whole:
                # A sentence inside an original text unit is citable only when
                # its decoded and source offsets coincide throughout that unit.
                source = self.document.html_text
                if (span.block_id != whole.block_id
                        or not whole.start <= span.start < span.end <= whole.end
                        or source[whole.start:whole.end] != whole.quote
                        or source[span.start:span.end] != span.quote):
                    return False
            ref = whole.as_reference(self.snapshot.source_id)
            if self._verified is not None:
                return self._verified.check_text(ref)
            return _check_text(self.snapshot, ref)
        return span in self.hrefs.values() and (
            self.snapshot.synthetic_dom is None or _has_intact_snapshot(self.snapshot, "v0.3")
        )

    @cached_property
    def _flow_blocks(self) -> dict[int, int]:
        flows = {}
        for block in self.document.blocks:
            flows[block.block_id] = block.block_id if block.tag in _BLOCK else flows.get(block.parent_id, 0)
        return flows

    def _same_flow(self, left: Span, right: Span) -> bool:
        return self._flow_blocks[left.block_id] == self._flow_blocks[right.block_id]

    def _gap(self, left: Span, start: int) -> str:
        return self.document.html_text[left.end:start]

    @cached_property
    def _text_links(self) -> dict[int, int]:
        return {text_id: tag[0] for link in self.document.links
                if (tag := self._original.links.get(id(link))) is not None
                for text_id in link.text_indices}

    def _same_inline_flow(self, left: Span, right: Span) -> bool:
        return self._same_flow(left, right) and bool(_INLINE_GAP.fullmatch(self._gap(left, right.start)))

    @cached_property
    def _text_groups(self) -> tuple[list[Span], ...]:
        groups, group = [], []
        for index in range(len(self.document.texts)):
            part = self.text(index)
            # Formatting can split an address within the same link or in plain
            # text. A different link owns its own display label.
            if group and (self._text_links.get(group[-1].text_id) != self._text_links.get(index)
                          or not self._same_inline_flow(group[-1], part)):
                groups.append(group)
                group = []
            group.append(part)
        if group:
            groups.append(group)
        return tuple(groups)

    @cached_property
    def _text_ends(self) -> tuple[int, ...]:
        return tuple(unit.end for unit in self.document.texts)

    def _href_prefix(self, index: int, ref: Span) -> str:
        link = self.document.links[index]
        start, _ = self._original.links[id(link)]
        offset = bisect_right(self._text_ends, start)
        prefix = []
        while offset:
            part = self.text(offset - 1)
            if not self._same_flow(part, ref) or not _INLINE_GAP.fullmatch(self._gap(part, start)):
                break
            prefix.append(part.quote)
            start = part.start
            offset -= 1
        return "".join(reversed(prefix))

    @cached_property
    def _shared_definition_blocks(self) -> set[int]:
        blocks = {block.block_id: block for block in self.document.blocks}
        term_owner = {}
        for block in self.document.blocks:
            term_owner[block.block_id] = (
                block.block_id if block.tag == "dt" else
                None if block.tag in {"dd", "dl"} else term_owner.get(block.parent_id)
            )
        labels = defaultdict(list)
        for part in self.document.texts:
            if (owner := term_owner[part.block_id]) is not None:
                labels[owner].append(part.raw_text)
        shared_terms = {term for term, parts in labels.items()
                        if _SHARED_CONTACT_FIELD.search(" ".join("".join(parts).split()))}

        previous = {}
        shared_group = {}
        shared_blocks = set()
        for block in self.document.blocks:
            parent = blocks.get(block.parent_id)
            grandparent = blocks.get(parent.parent_id) if parent else None
            if parent and (parent.tag == "dl" or
                           (parent.tag == "div" and grandparent and grandparent.tag == "dl")):
                # A group has consecutive terms followed by consecutive values.
                # A wrapper directly under the list has its own groups.
                if block.tag == "dt":
                    shared_group[parent.block_id] = (
                        (previous.get(parent.block_id) == "dt" and shared_group[parent.block_id])
                        or block.block_id in shared_terms
                    )
                elif block.tag == "dd":
                    if shared_group.get(parent.block_id, False):
                        shared_blocks.add(block.block_id)
                else:
                    shared_group.pop(parent.block_id, None)
                previous[parent.block_id] = block.tag
            if block.parent_id in shared_blocks:
                shared_blocks.add(block.block_id)
        return shared_blocks

    @cached_property
    def _addresses(self) -> tuple[Address, ...]:
        addresses = []
        shared_blocks = self._shared_definition_blocks
        groups = self._text_groups
        context = []
        for position, group in enumerate(groups):
            if position and not self._same_inline_flow(groups[position - 1][-1], group[0]):
                context.clear()
            text = "".join(item.quote for item in group)
            token_end = len(text.rstrip("."))
            for token, left, right in _tokens(text):
                if (left == 0 and position > 0
                        and self._adjacent_token_text(groups[position - 1], group, _LOCAL_CHAR)):
                    continue
                if (right == token_end and position + 1 < len(groups)
                        and self._adjacent_token_text(group, groups[position + 1], _DOMAIN_CHAR)):
                    continue
                offset = 0
                spans = []
                for part in group:
                    end = offset + len(part.quote)
                    if offset < right and left < end:
                        spans.append(part)
                    offset = end
                addresses.append(Address(token, tuple(spans), True, prefix=" ".join((*context, text[:left])),
                                         spelling=text[left:right],
                                         shared_field=any(part.block_id in shared_blocks for part in spans)))
            # Keep surrounding prose and explicit field labels for attribution
            # across link boundaries, without borrowing navigation labels.
            label = " ".join(text.split())
            if (group[0].text_id not in self._text_links or label.endswith((":", "："))
                    or _CONTACT_FIELD.search(label) or _SHARED_CONTACT_FIELD.search(label)):
                context.append(text)
        for index, ref in self.hrefs.items():
            if ref.quote[:7].lower() != "mailto:":
                continue
            prefix = self._href_prefix(index, ref)
            label = self.document.links[index].text
            shared_field = ref.block_id in shared_blocks
            value = ref.quote[7:]
            path, _, query = value.partition("?")
            recipients = path.split("#", 1)[0]
            encoded = bool(re.search(r"%[0-9a-fA-F]{2}", recipients))
            if value == recipients and not encoded and _is_address(value):
                addresses.append(Address(value, (ref,), True, prefix, label, shared_field=shared_field))
                continue
            # Unsupported URI forms never establish an exact match. A clearly
            # published recipient can still refute the target candidate.
            try:
                mailboxes = unquote(recipients, errors="strict").split(",")
            except UnicodeError:
                mailboxes = []
            mailboxes.extend(item for key, value in parse_qsl(query, errors="replace")
                             if key.casefold() == "to" for item in value.split(","))
            addresses.extend(Address(item.strip(), (ref,), False, prefix, label, shared_field=shared_field)
                             for item in mailboxes if _is_address(item.strip()))
        return tuple(addresses)

    def _adjacent_token_text(self, before, after, characters):
        left, right = before[-1], after[0]
        character = left.quote[-1:] if characters is _LOCAL_CHAR else right.quote[:1]
        left_link, right_link = self._text_links.get(left.text_id), self._text_links.get(right.text_id)
        token_link, neighbor_link = (right_link, left_link) if characters is _LOCAL_CHAR else (left_link, right_link)
        if token_link != neighbor_link and self._same_inline_flow(left, right):
            if neighbor_link is not None:
                return False
            # A linked spelling touching plain address characters could still
            # be only part of the displayed token. Permit sentence punctuation.
            if characters is _DOMAIN_CHAR and character == ".":
                character = "".join(part.quote for part in after).lstrip(".")[:1]
        # An opaque gap inside a flow is not proof of a displayed separator.
        return (self._same_flow(left, right) and not _LINE_BREAK.fullmatch(self._gap(left, right.start))
                and bool(character and (characters.fullmatch(character) or category(character).startswith("M"))))

    def addresses(self, *, allow_split_text: bool = False) -> tuple[Address, ...]:
        """Opt in to split tokens when the caller checks ownership of every span."""
        if allow_split_text:
            return self._addresses
        return tuple(address for address in self._addresses if all(
            left.end == right.start and left.block_id == right.block_id
            for left, right in zip(address.refs, address.refs[1:])
        ))


class EvidenceLedger:
    """One public ID per complete original locator within the request."""

    def __init__(self):
        self._ids: dict[Span, str] = {}
        self._spans: dict[str, Span] = {}

    def span(self, evidence_id: str) -> Span | None:
        return self._spans.get(evidence_id)

    def record(self, span: Span) -> Evidence:
        if span not in self._ids:
            evidence_id = f"ev_{uuid4().hex}"
            self._ids[span] = evidence_id
            self._spans[evidence_id] = span
        return Evidence(
            evidence_id=self._ids[span], snapshot_id=span.snapshot_id, block_id=span.block_id,
            start=span.start, end=span.end, quote=span.quote, text_id=span.text_id, attribute=span.attribute,
        )

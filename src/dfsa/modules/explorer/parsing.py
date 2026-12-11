"""Static Phase 2 parsing, without identity/exposure decisions or network access.

Text runs preserve case/whitespace after HTML entity decoding, with offsets into
the retained decoded HTML. Blocks preserve containment, not person ownership.
Never join all document runs into an evidence quote: select a structural scope
and check its original HTML in later phases. Inline text runs remain ordered.

HTTP charset > first HTML meta charset > UTF-8 BOM/default. A declared codec is
decoded strictly; failed declarations do not trigger guesses. Undeclared legacy
bytes fail: EUC-KR/CP949 require a declaration. Supported codecs are UTF-8, ASCII,
EUC-KR, CP949, Latin-1 and Windows-1252 (including Python codec aliases).

HTMLParser is not a browser DOM or CSS engine. Simple omitted list/row/cell/p
ends and head ends before body content are repaired; arbitrary malformed nesting,
CSS visibility, JS, XML charset
declarations and HTML base URLs are not interpreted. Raw hrefs are untrusted
references, never approved URLs; later fetching must use Phase 1 URL policy.
"""

import codecs
import re
from dataclasses import dataclass
from html import unescape
from html.parser import HTMLParser

from dfsa._documents import DOMNode, ParsedBlock, ParsedDocument, ParsedLink, ParsedMetadata, ParsedText, SyntheticDOM
from dfsa.contracts.common import ErrorDetail

from ._types import FetchedHTML, ParseError, ParseFailure

_CODECS = {"utf-8", "utf-8-sig", "ascii", "euc_kr", "cp949", "iso8859-1", "cp1252"}
_VOID = set("area base br col embed hr img input link meta param source track wbr".split())
_SKIP = {"script", "style", "template", "svg", "canvas"}
_DOM_INACTIVE = _SKIP | {
    "head", "iframe", "frame", "frameset", "object", "embed", "noscript", "slot",
    "input", "textarea", "select", "option", "button",
}
_BLOCK = set((
    "html body address article aside blockquote div dl dt dd fieldset figcaption "
    "figure footer form h1 h2 h3 h4 h5 h6 header hr li main nav ol p pre section "
    "table caption colgroup thead tbody tfoot tr td th ul details summary br"
).split())
_P_END = _BLOCK - {"html", "body", "br"}
_HEAD_CONTENT = {"base", "basefont", "bgsound", "link", "meta", "title",
                 "noscript", "noframes", "script", "style", "template"}


def _normalize(text: str) -> str:
    return " ".join(text.split()).casefold()


class _Problem(Exception):
    def __init__(self, kind: ParseError, message: str):
        super().__init__(message)
        self.kind = kind


class _CharsetParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.charset = None
        self.inert = []

    def handle_starttag(self, tag, attrs):
        if tag in _SKIP:
            self.inert.append(tag)
        if self.inert or tag != "meta" or self.charset is not None:
            return
        values = dict(attrs)
        if "charset" in values:
            self.charset = values["charset"] or ""
        elif (values.get("http-equiv") or "").lower() == "content-type":
            match = re.search(r"charset\s*=\s*[\"']?([^\s;\"']*)", values.get("content") or "", re.I)
            if match:
                self.charset = match[1]

    def handle_endtag(self, tag):
        if self.inert and tag == self.inert[-1]:
            self.inert.pop()


def _decode(fetched: FetchedHTML) -> tuple[str, str]:
    label = fetched.charset
    if label is None:
        sniff = _CharsetParser()
        # Latin-1 is a reversible byte view only, not an encoding guess.
        try:
            sniff.feed(fetched.html.decode("latin-1"))
            sniff.close()
        except (ValueError, AssertionError) as exc:
            raise _Problem(ParseError.INVALID_DOCUMENT, "Malformed HTML declaration") from exc
        label = sniff.charset
    if label is None:
        label = "utf-8"
    # codecs.lookup raises ValueError for embedded NUL. Reject that external
    # input explicitly rather than catching unrelated ValueErrors in parsing.
    if "\x00" in label:
        raise _Problem(ParseError.INVALID_CHARSET, "Charset declaration contains NUL")
    try:
        encoding = codecs.lookup(label.strip()).name
    except LookupError as exc:
        raise _Problem(ParseError.INVALID_CHARSET, "Unknown or empty charset declaration") from exc
    if encoding not in _CODECS:
        raise _Problem(ParseError.UNSUPPORTED_CHARSET, "Unsupported charset declaration")
    try:
        text = fetched.html.decode(encoding, errors="strict")
    except UnicodeDecodeError as exc:
        raise _Problem(ParseError.DECODE_ERROR, "HTML bytes do not match the selected charset") from exc
    if text.startswith("\ufeff") and encoding in {"utf-8", "utf-8-sig"}:
        text = text[1:]
    if "\x00" in text or "\ufffd" in text:
        raise _Problem(ParseError.DECODE_ERROR, "HTML contains NUL or replacement characters")
    return text, encoding


class _DocumentParser(HTMLParser):
    def __init__(self, html: str, *, evidence_tags: bool = False, visibility: tuple[DOMNode, ...] | None = None):
        super().__init__(convert_charrefs=False)
        self.html = html
        self.line_starts = [0] + [m.end() for m in re.finditer("\n", html)]
        self.blocks = [ParsedBlock(0, None, "document", ())]
        self.texts = []
        self.metadata = []
        self.links = []
        self.evidence_tags = evidence_tags
        self.link_tags = []
        self.image_tags = {}
        self.link_images = {}
        self.inline_excluded_texts = set()
        # Frames: tag, inherited block id, excluded, title, link draft, element offset.
        self.stack = []
        self.titles = []
        self.visibility = visibility
        self.node_index = 0

    def _visible_node(self, start, end, tag, value, excluded):
        if self.node_index >= len(self.visibility):
            raise ValueError("Missing DOM visibility record")
        record = self.visibility[self.node_index]
        self.node_index += 1
        parent = self.stack[-1][5] if self.stack else None
        if (type(record) is not DOMNode or type(record.visible) is not bool
                or type(record.start) is not int or type(record.end) is not int
                or (record.parent_start is not None and type(record.parent_start) is not int)
                or record != DOMNode(start, end, parent, tag, value, record.visible)
                or (record.visible and excluded)):
            raise ValueError("DOM visibility disagrees with the serialized node")
        return record.visible

    def check_visibility(self):
        if self.visibility is not None and (self.node_index != len(self.visibility) or self.stack):
            raise ValueError("Incomplete or unsupported DOM structure")

    def _close(self, index):
        del self.stack[index:]

    def _implicit_end(self, tag):
        # Only close an exposed head frame. Tags within title/inert subtrees
        # must not be interpreted as the start of body content.
        if self.stack and self.stack[-1][0] == "head" and tag not in _HEAD_CONTENT:
            self._close(-1)
        # Close only within the relevant container, preserving nested lists/tables.
        rules = {
            "li": ({"li"}, {"ul", "ol"}),
            "dt": ({"dt", "dd"}, {"dl"}), "dd": ({"dt", "dd"}, {"dl"}),
            "tr": ({"tr"}, {"table", "thead", "tbody", "tfoot"}),
            "td": ({"td", "th"}, {"tr", "table"}),
            "th": ({"td", "th"}, {"tr", "table"}),
        }
        targets, barriers = rules.get(tag, (set(), set()))
        for i in range(len(self.stack) - 1, -1, -1):
            current = self.stack[i][0]
            if current in targets or (tag in _P_END and current == "p"):
                self._close(i)
                break
            if current in barriers:
                break

    def handle_starttag(self, tag, attrs):
        if len(self.stack) >= 256 or len(self.blocks) >= 100_000:
            raise _Problem(ParseError.STRUCTURE_LIMIT, "HTML structure exceeds parser limits")
        parent = self.stack[-1] if self.stack else None
        excluded = bool(parent and parent[2])
        if not excluded:
            self._implicit_end(tag)
        parent = self.stack[-1] if self.stack else None
        values = dict(attrs)
        excluded = excluded or tag in _SKIP or "hidden" in values or (values.get("aria-hidden") or "").lower() == "true"
        start = None
        if self.visibility is not None:
            start, end = self._tag_span()
            style = re.sub(r"\s+", "", (values.get("style") or "").casefold())
            excluded = (excluded or tag in _DOM_INACTIVE or "inert" in values
                        or (tag == "details" and "open" not in values)
                        or any(part.removesuffix("!important") in {
                            "display:none", "visibility:hidden", "visibility:collapse", "opacity:0",
                            "content-visibility:hidden",
                        } for part in style.split(";")))
            excluded = not self._visible_node(start, end, tag, self.html[start:end], excluded)
        in_title = tag == "title" or bool(parent and parent[3])
        if tag == "title" and not excluded:
            self.titles.append([])
        if tag == "meta" and not excluded:
            self.metadata.append(ParsedMetadata(tuple(attrs)))
        block = parent[1] if parent else 0
        if (tag in _BLOCK or any(key in values for key in ("id", "class", "role", "itemscope", "itemprop"))) and not excluded:
            block = len(self.blocks)
            self.blocks.append(ParsedBlock(block, parent[1] if parent else 0, tag, tuple(attrs)))
            if self.evidence_tags and tag == "img":
                self.image_tags[block] = self._tag_span()
        link = None
        if tag == "a" and not excluded and values.get("href") is not None:
            link = [block, values["href"], [], tuple(attrs)]
            self.links.append(link)
            if self.evidence_tags:
                self.link_tags.append(self._tag_span())
        if tag == "img" and not excluded and self.evidence_tags:
            for frame in self.stack:
                if frame[4] is not None:
                    alts = tuple(value for key, value in attrs if key == "alt")
                    self.link_images.setdefault(id(frame[4]), []).append(alts)
        if tag not in _VOID:
            self.stack.append((tag, block, excluded, in_title, link, start))

    def _tag_span(self):
        line, column = self.getpos()
        start = self.line_starts[line - 1] + column
        return start, start + len(self.get_starttag_text())

    def parsed_links(self):
        for block, href, indices, attrs in self.links:
            text = "".join(self.texts[i].raw_text for i in indices)
            yield ParsedLink(block, href, text, _normalize(text), tuple(indices), attrs)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in _VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, -1, -1):
            if self.visibility is not None and i != len(self.stack) - 1:
                raise ValueError("DOM closing tag does not match the serialized tree")
            # An end tag inside an inert/hidden subtree cannot close its visible
            # ancestor and accidentally expose the remaining excluded content.
            if self.stack[-1][2] and not self.stack[i][2]:
                return
            if self.stack[i][0] == tag:
                self._close(i)
                return
        if self.visibility is not None and tag not in _VOID:
            raise ValueError("Unexpected DOM closing tag")

    def _text(self, source: str, *, reference: bool = False):
        raw = unescape(source) if reference else source
        line, column = self.getpos()
        start = self.line_starts[line - 1] + column
        if self.visibility is not None and not self._visible_node(
            start, start + len(source), None, raw, bool(self.stack and self.stack[-1][2]),
        ):
            return
        if self.stack and self.stack[-1][2]:
            return
        if self.stack and self.stack[-1][3]:
            self.titles[-1].append(raw)
            return
        if self.stack and self.stack[-1][0] == "head" and raw.strip(" \t\r\n\f"):
            self._close(-1)
        if any(frame[0] == "head" for frame in self.stack):
            return
        block = self.stack[-1][1] if self.stack else 0
        index = len(self.texts)
        self.texts.append(ParsedText(block, raw, _normalize(raw), start, start + len(source)))
        for frame in self.stack:
            if self.evidence_tags and frame[0] in {"q", "cite", "code"}:
                self.inline_excluded_texts.add(index)
            if frame[4] is not None:
                frame[4][2].append(index)

    def handle_data(self, data):
        # HTMLParser already leaves literal text unchanged; do not unescape twice.
        self._text(data)

    def handle_entityref(self, name):
        self._reference("&" + name)

    def handle_charref(self, name):
        self._reference("&#" + name)

    def _reference(self, prefix):
        line, column = self.getpos()
        start = self.line_starts[line - 1] + column
        source = prefix + (";" if self.html.startswith(";", start + len(prefix)) else "")
        self._text(source, reference=True)

    def unknown_decl(self, data):
        raise _Problem(ParseError.INVALID_DOCUMENT, "Unsupported HTML declaration")


@dataclass(frozen=True)
class _OriginalEvidenceTags:
    links: dict[int, tuple[int, int]]
    images: dict[int, tuple[int, int]]
    link_alts: dict[int, tuple[tuple[str | None, ...], ...]]
    structure_matches: bool
    inline_excluded_texts: frozenset[int]


def original_evidence_tags(
    document: ParsedDocument, *, visibility: tuple[DOMNode, ...] | None = None,
) -> _OriginalEvidenceTags:
    """Check original anchors, image tags, and block/text structure for Module B."""
    parser = _DocumentParser(document.html_text, evidence_tags=True, visibility=visibility)
    try:
        parser.feed(document.html_text)
        parser.close()
        parser.check_visibility()
    except (_Problem, ValueError, AssertionError):
        return _OriginalEvidenceTags({}, {}, {}, False, frozenset())
    links, images, alts = {}, {}, {}
    for index, (link, parsed) in enumerate(zip(document.links, parser.parsed_links())):
        if (link == parsed and 0 <= link.block_id < len(document.blocks)
                and document.blocks[link.block_id] == parser.blocks[parsed.block_id]
                and all(0 <= i < len(document.texts) and document.texts[i] == parser.texts[i]
                        for i in link.text_indices)):
            links[id(link)] = parser.link_tags[index]
            alts[id(link)] = tuple(parser.link_images.get(id(parser.links[index]), ()))
    for block, span in parser.image_tags.items():
        if block < len(document.blocks) and document.blocks[block] == parser.blocks[block]:
            images[block] = span
    structure_matches = document.blocks == tuple(parser.blocks) and document.texts == tuple(parser.texts)
    if visibility is not None:
        structure_matches = (structure_matches and document.links == tuple(parser.parsed_links())
                             and document.metadata == tuple(parser.metadata)
                             and document.title == ("".join(parser.titles[0]) if parser.titles else None))
    return _OriginalEvidenceTags(links, images, alts, structure_matches,
                                 frozenset(parser.inline_excluded_texts))


def parse_synthetic_dom(capture: SyntheticDOM, parent: ParsedDocument, *, max_bytes: int) -> ParsedDocument:
    """Parse only validated public nodes, using offsets in the unchanged serialization."""
    if (type(capture) is not SyntheticDOM or type(capture.html) is not str or type(capture.nodes) is not tuple
            or len(capture.html) > max_bytes or len(capture.nodes) > 100_000
            or "\x00" in capture.html or "\ufffd" in capture.html or len(capture.html.encode("utf-8")) > max_bytes):
        raise ValueError("Invalid or oversized synthetic DOM")
    parser = _DocumentParser(capture.html, visibility=capture.nodes)
    try:
        parser.feed(capture.html)
        parser.close()
        parser.check_visibility()
    except (_Problem, AssertionError) as exc:
        raise ValueError("Malformed synthetic DOM") from exc
    return ParsedDocument(
        parent.source_id, parent.original_url, parent.final_url, "utf-8", capture.html,
        "".join(parser.titles[0]) if parser.titles else None,
        tuple(parser.metadata), tuple(parser.blocks), tuple(parser.texts), tuple(parser.parsed_links()),
    )


def parse_html(fetched: FetchedHTML) -> ParsedDocument | ParseFailure:
    """Parse one fetched source. Expected input failures are per-source results.

    Empty/title-only documents succeed. Programming errors propagate. Metadata
    attributes and hrefs are entity decoded; original spellings remain in HTML.
    No public processing/identity/module status is assigned here.
    """
    try:
        html, encoding = _decode(fetched)
        parser = _DocumentParser(html)
        try:
            parser.feed(html)
            parser.close()
        except (ValueError, AssertionError) as exc:
            raise _Problem(ParseError.INVALID_DOCUMENT, "Malformed HTML declaration") from exc
        return ParsedDocument(
            fetched.source_id, fetched.original_url, fetched.final_url, encoding,
            html, "".join(parser.titles[0]) if parser.titles else None,
            tuple(parser.metadata), tuple(parser.blocks), tuple(parser.texts), tuple(parser.parsed_links()),
        )
    except _Problem as exc:
        return ParseFailure(
            fetched.source_id, fetched.original_url, fetched.final_url, exc.kind,
            ErrorDetail(code=exc.kind.value, message=str(exc), retryable=False,
                        source_id=fetched.source_id),
        )

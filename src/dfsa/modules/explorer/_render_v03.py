"""Synthetic DOM inputs and request-local rendering diagnostics for ST2B-A."""

from collections.abc import Callable
from dataclasses import dataclass
from html.parser import HTMLParser
import re
from typing import Literal

from dfsa._documents import DocumentSnapshot, ParsedDocument, SyntheticDOM

SyntheticRenderer = Callable[[DocumentSnapshot], SyntheticDOM | None]
RenderRole = Literal["directory", "profile", "organization"]

_MOUNT = re.compile(r"(?:(?:lab|people|team|profile|member|about|main)[-_])?(?:app|root|content)|"
                    r"__next|__nuxt|profile|people|members|directory|about|news|main", re.I)
_TRACKING = re.compile(r"analytics|tracking|tagmanager|gtag|telemetry|pixel", re.I)
_WRITE = re.compile(r"\b(?:textContent|innerHTML|innerText)\s*=|"
                    r"\.(?:append(?:Child)?|replaceChildren|insertAdjacentHTML)\s*\(")
_SELECT = re.compile(r"""\b(?:getElementById|querySelector)\(\s*(['"])(?:#)?([\w-]+)\1\s*\)""")


@dataclass(frozen=True)
class RenderAttempt:
    role: RenderRole
    parent_id: str
    outcome: str
    snapshot_id: str | None = None
    new_public_content: bool = False


class _Scripts(HTMLParser):
    def __init__(self):
        super().__init__()
        self.external = []
        self.scripts = []
        self.inline = None

    def handle_starttag(self, tag, attrs):
        if tag != "script":
            return
        attributes = dict(attrs)
        if (attributes.get("type") or "").casefold() not in {"", "module", "text/javascript", "application/javascript"}:
            return
        if src := attributes.get("src"):
            if not _TRACKING.search(src):
                self.external.append(src)
        else:
            self.inline = ""

    def handle_endtag(self, tag):
        if tag == "script":
            if self.inline:
                self.scripts.append(self.inline)
            self.inline = None

    def handle_data(self, data):
        if self.inline is not None:
            self.inline += data


def has_render_hint(document: ParsedDocument) -> bool:
    """Recognize a body mount and script without evaluating page code."""
    ids = {block.block_id: dict(block.attributes).get("id") for block in document.blocks}
    mounts = {block_id: value for block_id, value in ids.items() if value and _MOUNT.fullmatch(value)}
    if not mounts:
        return False
    populated = {unit.block_id for unit in document.texts if unit.normalized_text}
    for block in reversed(document.blocks):
        if block.block_id in populated and block.parent_id is not None:
            populated.add(block.parent_id)
    parser = _Scripts()
    try:
        parser.feed(document.html_text)
        parser.close()
    except (AssertionError, ValueError):
        return False
    for script in parser.scripts:
        if _WRITE.search(script) and any(name in mounts.values() for _, name in _SELECT.findall(script)):
            return True
    return bool(parser.external and mounts.keys() - populated)


def has_new_public_content(parent: ParsedDocument, dom: ParsedDocument) -> bool:
    text = {unit.normalized_text for unit in parent.texts}
    links = {link.href for link in parent.links}
    return (any(unit.normalized_text and unit.normalized_text not in text for unit in dom.texts)
            or any(link.href not in links for link in dom.links))

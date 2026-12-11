"""Internal document models shared by Page Explorer and profiling."""

from dataclasses import dataclass, field
from typing import Literal


@dataclass(frozen=True)
class ParsedText:
    """Entity-decoded text and its exact slice in ParsedDocument.html_text."""

    block_id: int
    raw_text: str
    normalized_text: str
    start: int
    end: int


@dataclass(frozen=True)
class ParsedBlock:
    """Structural container, never an inferred person or merged evidence quote."""

    block_id: int
    parent_id: int | None
    tag: str
    attributes: tuple[tuple[str, str | None], ...]


@dataclass(frozen=True)
class ParsedLink:
    block_id: int
    href: str
    text: str
    normalized_text: str
    text_indices: tuple[int, ...]
    attributes: tuple[tuple[str, str | None], ...]


@dataclass(frozen=True)
class ParsedMetadata:
    attributes: tuple[tuple[str, str | None], ...]


@dataclass(frozen=True)
class ParsedDocument:
    source_id: str
    original_url: str
    final_url: str
    encoding: str
    html_text: str
    title: str | None
    metadata: tuple[ParsedMetadata, ...]
    blocks: tuple[ParsedBlock, ...]
    texts: tuple[ParsedText, ...]
    links: tuple[ParsedLink, ...]

    @property
    def has_body_text(self) -> bool:
        return any(text.normalized_text for text in self.texts)


AcquisitionMethod = Literal["http_html", "rendered_dom"]


@dataclass(frozen=True)
class DOMNode:
    """A serialized element or text run and its visibility in the capture."""

    start: int
    end: int
    parent_start: int | None
    tag: str | None
    value: str = field(repr=False)
    visible: bool


@dataclass(frozen=True)
class SyntheticDOM:
    """Internal test input, never a browser capture."""

    html: str = field(repr=False)
    nodes: tuple[DOMNode, ...] = field(repr=False)


@dataclass(frozen=True)
class DocumentSnapshot:
    """A request-local view of one parsed representation, outside stage contracts."""

    snapshot_id: str
    method: AcquisitionMethod
    document: ParsedDocument = field(repr=False)
    parent_http_snapshot_id: str | None = None
    synthetic_dom: SyntheticDOM | None = field(default=None, repr=False)

    @property
    def source_id(self) -> str:
        return self.document.source_id

    @property
    def final_url(self) -> str:
        return self.document.final_url


@dataclass(frozen=True)
class SnapshotReference:
    """An entity-decoded quote and its character range within one snapshot."""

    snapshot_id: str
    source_id: str
    block_id: int
    text_id: int
    start: int
    end: int
    quote: str = field(repr=False)

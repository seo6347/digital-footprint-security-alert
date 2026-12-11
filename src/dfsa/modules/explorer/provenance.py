"""Request-local evidence checks for a parsed document representation."""

from dataclasses import dataclass
from hashlib import sha256
from html import unescape
import json
from typing import ClassVar, Literal
from uuid import uuid4

from dfsa._documents import AcquisitionMethod, DocumentSnapshot, ParsedDocument, SnapshotReference, SyntheticDOM

ProvenanceVersion = Literal["v0.2", "v0.3"]


def _snapshot_id(document, method, parent_id, nonce, provenance_version, synthetic_dom=None):
    digest = sha256()

    def add(value):
        digest.update(json.dumps(value, ensure_ascii=True, separators=(",", ":")).encode("ascii"))
        digest.update(b"\n")

    add((document.source_id, document.original_url, document.final_url, document.encoding, method, parent_id))
    if provenance_version == "v0.3":
        add((document.title, tuple(item.attributes for item in document.metadata)))
    elif provenance_version != "v0.2":
        raise ValueError("Unknown snapshot provenance version")
    # Hash the original in chunks without retaining a second copy.
    for start in range(0, len(document.html_text), 65536):
        digest.update(document.html_text[start:start + 65536].encode("utf-8"))
    digest.update(b"\0")
    for block in document.blocks:
        add((block.block_id, block.parent_id, block.tag, block.attributes))
    for unit in document.texts:
        add((unit.block_id, unit.start, unit.end, unit.raw_text, unit.normalized_text))
    for link in document.links:
        add((link.block_id, link.href, link.text, link.normalized_text, link.text_indices, link.attributes))
    if synthetic_dom is not None:
        add("synthetic_dom")
        for node in synthetic_dom.nodes:
            add((node.start, node.end, node.parent_start, node.tag, node.value, node.visible))
    return f"{nonce}.{digest.hexdigest()}"


def _make_snapshot(
    document: ParsedDocument, method: AcquisitionMethod, parent_id: str | None = None, *,
    provenance_version: ProvenanceVersion, synthetic_dom: SyntheticDOM | None = None,
) -> DocumentSnapshot:
    snapshot_id = _snapshot_id(document, method, parent_id, uuid4().hex, provenance_version, synthetic_dom)
    return DocumentSnapshot(snapshot_id, method, document, parent_id, synthetic_dom)


def make_http_snapshot(
    document: ParsedDocument, *, provenance_version: ProvenanceVersion = "v0.2",
) -> DocumentSnapshot:
    """Bind a parsed HTTP response to an independent, request-local ID."""
    return _make_snapshot(document, "http_html", provenance_version=provenance_version)


def _has_intact_snapshot(snapshot: DocumentSnapshot, provenance_version: ProvenanceVersion) -> bool:
    if snapshot.method not in ("http_html", "rendered_dom"):
        return False
    if (snapshot.method == "http_html") != (snapshot.parent_http_snapshot_id is None):
        return False
    capture = snapshot.synthetic_dom
    if capture is not None and (provenance_version != "v0.3" or snapshot.method != "rendered_dom"
                                or capture.html != snapshot.document.html_text):
        return False
    nonce, separator, digest = snapshot.snapshot_id.partition(".")
    return (bool(separator) and len(nonce) == 32 and len(digest) == 64
            and snapshot.snapshot_id == _snapshot_id(
                snapshot.document, snapshot.method, snapshot.parent_http_snapshot_id, nonce, provenance_version,
                capture,
            ))


def make_dom_snapshot(
    parent: DocumentSnapshot, document: ParsedDocument, *, provenance_version: ProvenanceVersion = "v0.2",
    synthetic_dom: SyntheticDOM | None = None,
) -> DocumentSnapshot:
    """Bind a separately supplied DOM representation; this never runs a browser."""
    if parent.method != "http_html" or not _has_intact_snapshot(parent, provenance_version):
        raise ValueError("DOM provenance requires an intact HTTP snapshot")
    http = parent.document
    if (document.source_id, document.original_url, document.final_url) != (
        http.source_id, http.original_url, http.final_url,
    ):
        raise ValueError("DOM representation must belong to the same acquired page")
    if synthetic_dom is not None and (provenance_version != "v0.3" or synthetic_dom.html != document.html_text):
        raise ValueError("Synthetic DOM must match the v0.3 representation")
    return _make_snapshot(document, "rendered_dom", parent.snapshot_id, provenance_version=provenance_version,
                          synthetic_dom=synthetic_dom)


@dataclass(frozen=True)
class VerifiedHTTPSnapshot:
    """An intact HTTP snapshot registered once against immutable parsed data."""

    snapshot: DocumentSnapshot
    _provenance_version: ClassVar[ProvenanceVersion] = "v0.2"

    def __post_init__(self):
        if self.snapshot.method != "http_html" or not _has_intact_snapshot(self.snapshot, self._provenance_version):
            raise ValueError("Expected an intact HTTP snapshot")

    def check_text(self, reference: SnapshotReference) -> bool:
        return _check_text(self.snapshot, reference)


def check_snapshot_reference(
    snapshot: DocumentSnapshot, reference: SnapshotReference, *, provenance_version: ProvenanceVersion = "v0.2",
) -> bool:
    """Check a standalone reference, including the integrity of its snapshot."""
    return _check_text(snapshot, reference) and _has_intact_snapshot(snapshot, provenance_version)


def _check_text(snapshot, reference):
    document = snapshot.document
    if reference.snapshot_id != snapshot.snapshot_id or reference.source_id != snapshot.source_id:
        return False
    if any(type(value) is not int for value in (reference.text_id, reference.block_id,
                                                reference.start, reference.end)):
        return False
    if not (0 <= reference.text_id < len(document.texts)
            and 0 <= reference.block_id < len(document.blocks)
            and 0 <= reference.start < reference.end <= len(document.html_text)):
        return False
    unit = document.texts[reference.text_id]
    if (unit.block_id != reference.block_id
            or document.blocks[reference.block_id].block_id != reference.block_id
            or (reference.start, reference.end) != (unit.start, unit.end)
            or reference.quote != unit.raw_text or not reference.quote.strip()):
        return False
    original = document.html_text[reference.start:reference.end]
    return reference.quote == original or reference.quote == unescape(original)

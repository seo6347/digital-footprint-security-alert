"""Pin the representations and original references used in one Module B run."""

from contextlib import contextmanager
from contextvars import ContextVar

from dfsa._documents import SnapshotReference
from dfsa.modules.explorer.parsing import original_evidence_tags
from dfsa.modules.explorer.provenance import VerifiedHTTPSnapshot, make_http_snapshot


_EVIDENCE = ContextVar("profiling_evidence", default=None)
_ORIGINAL_TAGS = ContextVar("profiling_original_tags", default=None)


class _RequestEvidence:
    def __init__(self, documents):
        self.snapshots = {doc.source_id: VerifiedHTTPSnapshot(make_http_snapshot(doc)) for doc in documents}
        self.tags = {}

    def snapshot_for(self, document):
        verified = self.snapshots.get(document.source_id)
        return verified if verified is not None and verified.snapshot.document is document else None

    def tags_for(self, document):
        if self.snapshot_for(document) is None:
            return None
        if document.source_id not in self.tags:
            self.tags[document.source_id] = original_evidence_tags(document)
        return self.tags[document.source_id]


@contextmanager
def request_evidence(documents):
    evidence = _RequestEvidence(documents)
    if len(evidence.snapshots) != len(documents):
        raise ValueError("Duplicate profiling document source_id")
    token = _EVIDENCE.set(evidence)
    try:
        yield
    finally:
        _EVIDENCE.reset(token)


def check_bound_text(document, reference):
    """Return None for legacy helpers running outside the v0.2 request boundary."""
    evidence = _EVIDENCE.get()
    if evidence is None:
        return None
    verified = evidence.snapshot_for(document)
    if verified is None or not 0 <= reference.text_id < len(document.texts):
        return False, False
    unit = document.texts[reference.text_id]
    original = SnapshotReference(
        verified.snapshot.snapshot_id, reference.document_id, reference.block_id,
        reference.text_id, unit.start, unit.end, unit.raw_text,
    )
    valid = verified.check_text(original)
    return valid, valid and reference.quote == unit.raw_text


@contextmanager
def using_original_tags(document, tags):
    """Reuse tags already checked against the same v0.3 representation."""
    token = _ORIGINAL_TAGS.set((document, tags))
    try:
        yield
    finally:
        _ORIGINAL_TAGS.reset(token)


def _tags(document):
    cached = _ORIGINAL_TAGS.get()
    if cached is not None and cached[0] is document:
        return cached[1]
    evidence = _EVIDENCE.get()
    return original_evidence_tags(document) if evidence is None else evidence.tags_for(document)


def link_has_original_href(document, link):
    tags = _tags(document)
    return (tags is not None and id(link) in tags.links
            and len(dict(link.attributes)) == len(link.attributes)
            and [value for key, value in link.attributes if key == "href"] == [link.href])


def has_original_structure(document):
    tags = _tags(document)
    return tags is not None and tags.structure_matches


def original_link_image_alts(document, link):
    tags = _tags(document)
    return tags.link_alts.get(id(link), ()) if tags is not None else ()


def original_image_span(document, block_id):
    tags = _tags(document)
    return tags.images.get(block_id) if tags is not None else None

"""Static snapshot identity and exact, original text positions."""

from dataclasses import replace
from uuid import UUID

import pytest

from dfsa._documents import ParsedDocument, SnapshotReference
from dfsa.modules.explorer import provenance
from dfsa.modules.explorer._types import FetchedHTML
from dfsa.modules.explorer.parsing import parse_html
from dfsa.modules.explorer.provenance import (
    VerifiedHTTPSnapshot, check_snapshot_reference, make_dom_snapshot, make_http_snapshot,
)


URL = "https://lab.example.invalid/profile"


def parse(html, *, source_id="src_1", url=URL, encoding="utf-8"):
    result = parse_html(FetchedHTML(source_id, URL, url, html.encode(encoding), "text/html", encoding, 200))
    assert isinstance(result, ParsedDocument)
    return result


def cite(snapshot, quote):
    text_id, text = next((i, text) for i, text in enumerate(snapshot.document.texts) if text.raw_text == quote)
    return SnapshotReference(snapshot.snapshot_id, snapshot.source_id, text.block_id, text_id,
                             text.start, text.end, text.raw_text)


def test_snapshot_reuses_document_and_validates_decoded_character_range():
    document = parse("<p>한글 &amp; 민지</p>", encoding="euc-kr")
    snapshot = make_http_snapshot(document)
    ref = cite(snapshot, "&")
    assert snapshot.document is document
    assert snapshot.method == "http_html"
    assert snapshot.parent_http_snapshot_id is None
    assert snapshot.final_url == URL
    assert document.html_text[ref.start:ref.end] == "&amp;"
    assert ref.start == document.html_text.index("&amp;")
    assert check_snapshot_reference(snapshot, ref)
    assert document.html_text not in repr(snapshot)
    assert "민지" not in repr(cite(snapshot, " 민지"))


def test_identical_captures_have_distinct_ids_and_cannot_share_references():
    document = parse("<p>Same quote</p>")
    first, second = make_http_snapshot(document), make_http_snapshot(document)
    ref = cite(first, "Same quote")
    assert first.snapshot_id != second.snapshot_id
    assert check_snapshot_reference(first, ref)
    assert not check_snapshot_reference(second, ref)
    assert not VerifiedHTTPSnapshot(second).check_text(ref)


def test_http_registration_rejects_replaced_link_metadata():
    document = parse('<p><a href="/original">Same quote</a></p>')
    snapshot = make_http_snapshot(document)
    (link,) = document.links
    changed = replace(link, href="/other", attributes=(("href", "/other"),))
    tampered = replace(snapshot, document=replace(document, links=(changed,)))
    with pytest.raises(ValueError, match="intact HTTP"):
        VerifiedHTTPSnapshot(tampered)
    assert not check_snapshot_reference(tampered, cite(snapshot, "Same quote"))


@pytest.mark.parametrize("changes", [
    {"start": -1}, {"start": 0}, {"end": 1000}, {"text_id": -1}, {"text_id": True},
    {"block_id": 0}, {"source_id": "src_2"}, {"quote": "Changed"},
])
def test_rejects_modified_reference(changes):
    snapshot = make_http_snapshot(parse("<p>Original</p>"))
    ref = cite(snapshot, "Original")
    assert check_snapshot_reference(snapshot, ref)
    assert not check_snapshot_reference(snapshot, replace(ref, **changes))


@pytest.mark.parametrize("change", ["html", "final_url", "source", "representation", "offset"])
def test_rejects_a_modified_snapshot_even_when_its_id_is_reused(change):
    snapshot = make_http_snapshot(parse("<p>Same</p><p>Same</p>"))
    ref = cite(snapshot, "Same")
    document = snapshot.document
    if change == "representation":
        tampered = replace(snapshot, method="rendered_dom", parent_http_snapshot_id="parent")
    elif change == "offset":
        first, second = document.texts
        swapped = replace(first, start=second.start, end=second.end)
        tampered = replace(snapshot, document=replace(document, texts=(swapped, second)))
        ref = replace(ref, start=second.start, end=second.end)
    else:
        changes = {"html": {"html_text": document.html_text + "<!--changed-->"},
                   "final_url": {"final_url": URL + "/changed"}, "source": {"source_id": "src_other"}}
        tampered = replace(snapshot, document=replace(document, **changes[change]))
        ref = replace(ref, source_id=tampered.source_id)
    assert not check_snapshot_reference(tampered, ref)


def test_provenance_keeps_freeze_hash_separate_from_v03(monkeypatch):
    nonce = "0123456789abcdef0123456789abcdef"
    monkeypatch.setattr(provenance, "uuid4", lambda: UUID(nonce))
    document = parse('<head><title>Frozen</title><meta name="description" content="Synthetic"></head><p>Original</p>')

    legacy = make_http_snapshot(document)
    # Generated with the pinned v0.2 Freeze implementation and nonce.
    assert legacy.snapshot_id == f"{nonce}.402ae731cb28186f9c904f8309c1c71790aae0aaab8b3b522f4bc4bfed277695"
    legacy_reference = cite(legacy, "Original")
    assert VerifiedHTTPSnapshot(legacy).check_text(legacy_reference)
    assert check_snapshot_reference(legacy, legacy_reference)
    assert not check_snapshot_reference(legacy, legacy_reference, provenance_version="v0.3")

    current = make_http_snapshot(document, provenance_version="v0.3")
    current_reference = cite(current, "Original")
    assert current.snapshot_id != legacy.snapshot_id
    assert check_snapshot_reference(current, current_reference, provenance_version="v0.3")
    assert not check_snapshot_reference(current, current_reference)


def test_v03_dom_requires_v03_parent_and_covers_title_and_metadata():
    document = parse('<head><title>HTTP</title></head><p>Original</p>')
    rendered = parse('<head><title>DOM</title><meta name="description" content="Synthetic"></head><p>Rendered</p>')
    legacy = make_http_snapshot(document)
    parent = make_http_snapshot(document, provenance_version="v0.3")
    with pytest.raises(ValueError, match="intact HTTP snapshot"):
        make_dom_snapshot(legacy, rendered, provenance_version="v0.3")
    with pytest.raises(ValueError, match="intact HTTP snapshot"):
        make_dom_snapshot(parent, rendered)
    dom = make_dom_snapshot(parent, rendered, provenance_version="v0.3")
    reference = cite(dom, "Rendered")
    assert dom.parent_http_snapshot_id == parent.snapshot_id
    assert check_snapshot_reference(dom, reference, provenance_version="v0.3")
    for tampered in (replace(rendered, title="Changed"), replace(rendered, metadata=())):
        assert not check_snapshot_reference(replace(dom, document=tampered), reference, provenance_version="v0.3")

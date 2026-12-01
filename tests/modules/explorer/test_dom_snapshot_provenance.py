"""Synthetic DOM provenance checks. No script or browser is run here."""

from dataclasses import replace

import pytest
from pydantic import ValidationError

from dfsa.contracts.exploration import ExplorationResult, NavigationEntry
from dfsa.contracts.profiling import ExposureSource, ProfilingRequest
from dfsa.modules.explorer.provenance import check_snapshot_reference, make_dom_snapshot, make_http_snapshot

from test_provenance import cite, parse


HTTP = """<p>Directory</p><main id="profile"></main><script>
const entry = document.createElement("article");
const name = document.createElement("h1");
const role = document.createElement("p");
name.textContent = "Mina Example";
role.textContent = "Role: Visiting Fellow";
entry.appendChild(name);
entry.appendChild(role);
document.getElementById("profile").appendChild(entry);
</script>"""

# Authored independently as a representation of the expected post-script DOM.
# This fixture deliberately tests HTML hidden/ARIA markers, not computed CSS.
DOM = """<p>Directory</p><main id="profile"><article>
<h1>Mina Example</h1><p>Role: Visiting Fellow</p>
<p hidden>Hidden role</p><p aria-hidden="true">Hidden name</p></article>
<article><h1>Other Example</h1><p>Role: Archivist</p></article></main>"""


def test_synthetic_dom_resolves_its_own_name_and_role_without_promoting_other_people():
    http = make_http_snapshot(parse(HTTP))
    dom = make_dom_snapshot(http, parse(DOM))
    assert dom.snapshot_id != http.snapshot_id
    assert dom.method == "rendered_dom"
    assert dom.parent_http_snapshot_id == http.snapshot_id
    assert (dom.source_id, dom.final_url) == (http.source_id, http.final_url)

    assert {text.raw_text for text in http.document.texts if text.normalized_text} == {"Directory"}
    visible = {text.raw_text for text in dom.document.texts if text.normalized_text}
    assert {"Mina Example", "Role: Visiting Fellow", "Other Example", "Role: Archivist"} <= visible
    assert visible.isdisjoint({"Hidden role", "Hidden name"})
    # Acquisition retains visible neighbors. No identity or exposure is inferred here.
    for value in ("Mina Example", "Role: Visiting Fellow"):
        ref = cite(dom, value)
        assert dom.document.html_text[ref.start:ref.end] == value
        assert check_snapshot_reference(dom, ref) and not check_snapshot_reference(http, ref)


def test_identical_citation_and_coordinates_do_not_cross_representations():
    http = make_http_snapshot(parse(HTTP))
    dom = make_dom_snapshot(http, parse(DOM))
    from_http = cite(http, "Directory")
    from_dom = cite(dom, "Directory")
    assert replace(from_http, snapshot_id=from_dom.snapshot_id) == from_dom
    assert not check_snapshot_reference(dom, from_http)
    assert not check_snapshot_reference(http, from_dom)
    assert not check_snapshot_reference(replace(dom, parent_http_snapshot_id="another_parent"), from_dom)


@pytest.mark.parametrize("changes", [
    {"source_id": "src_other"},
    {"final_url": "https://lab.example.invalid/other"},
    {"original_url": "https://lab.example.invalid/other"},
])
def test_dom_must_belong_to_the_intact_http_capture(changes):
    http = make_http_snapshot(parse(HTTP))
    document = parse(DOM)
    with pytest.raises(ValueError, match="same acquired page"):
        make_dom_snapshot(http, replace(document, **changes))
    with pytest.raises(ValueError, match="intact HTTP snapshot"):
        make_dom_snapshot(replace(http, document=replace(http.document, html_text=HTTP + "extra")), document)
    with pytest.raises(ValueError, match="intact HTTP snapshot"):
        make_dom_snapshot(make_dom_snapshot(http, document), document)


def test_each_representation_fits_the_existing_single_document_contract():
    http = make_http_snapshot(parse(HTTP))
    dom = make_dom_snapshot(http, parse(DOM))
    navigation = [NavigationEntry(
        navigation_id="nav_001", root_source_id=http.source_id, source_id=http.source_id,
        parent_source_id=None, url=http.document.original_url, final_url=http.final_url,
        depth=0, status="success",
    )]
    common = {"schema_version": "v0.2", "request_id": "req_snapshot"}
    for snapshot in (http, dom):
        result = ExplorationResult(**common, status="success", documents=(snapshot.document,),
                                   navigation_history=navigation, attempted_source_ids=(http.source_id,))
        request = ProfilingRequest(**common, documents=result.documents,
                                   subject={"name": "Mina Example", "organization": "Example University"})
        assert request.documents[0] == snapshot.document
        assert "snapshot_id" not in request.model_dump()["documents"][0]

    with pytest.raises(ValidationError):
        ExplorationResult(**common, status="success", documents=(http.document, dom.document),
                          navigation_history=navigation, attempted_source_ids=(http.source_id,))
    # Identical references in different representations have identical public shape.
    assert ExposureSource(source_id=http.source_id, evidence="Directory") == ExposureSource(
        source_id=dom.source_id, evidence="Directory",
    )

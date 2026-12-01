from dataclasses import replace

import pytest

from dfsa.contracts.common import IdentityStatus, Subject
from dfsa.modules.explorer._types import FetchedHTML
from dfsa.modules.explorer.parsing import parse_html
from dfsa.modules.explorer.transport import SiteScope
from dfsa.modules.profiling.identity_v2 import (
    Discovery, aliases, context_links, discover, index_document, local_status, matching_footer_links, proof,
    references, region_links,
)
from dfsa.modules.profiling.llm_tasks import ImageAltReference, check_image_alt, check_reference, image_attributes

SUBJECT = Subject(name="Example Person", organization="Example University")
SITE_SCOPE = SiteScope("https://example.invalid/")


def document(html, source_id="src_1"):
    url = f"https://example.invalid/{source_id}"
    return parse_html(FetchedHTML(source_id, url, url, html.encode(), "text/html", "utf-8", 200))


@pytest.mark.parametrize(("target_attrs", "peer", "inside", "destinations", "expected"), [
    ('href="/profile"', True, "", ("profile",), "directory_region_created"),
    ('href="/profile"', False, "", ("profile",), "directory_boundary_blocked"),
    ('href="/profile"', True, '<a href="/uncrawled">Other Person</a>', ("profile",), "directory_boundary_blocked"),
    ('href="/profile"', True, '<p>Name: Other Person</p>', ("profile",), "directory_boundary_blocked"),
    ('href="/profile"', True, '<div>Other Person</div>', ("profile",), "directory_boundary_blocked"),
    ('href="/profile"', True, "", ("profile", "duplicate"), "directory_destination_unavailable"),
    ('href="/profile"', True, "", (), "directory_destination_unavailable"),
    ('href="/profile" href="/profile"', True, "", ("profile",), None),
])
def test_directory_card_discovery_checks_exact_boundary_and_unique_acquired_target(
    target_attrs, peer, inside, destinations, expected,
):
    other_card = (
        '<div><div><a class="label" href="/other">Peer Person</a><span>Graduate intern</span>'
        '</div><p>University: Other University</p></div>'
    ) if peer else ""
    doc = document(f"""
        <main><div class="directory"><div><div><a class="label" {target_attrs}>
        <span class="first">Example</span> Person</a><span>Research fellow</span>
        </div><p>University: Example University</p>{inside}</div>{other_card}
        <p>Role: Professor</p></div></main>
    """)
    tree, diagnostic = index_document(doc, scope=SITE_SCOPE), Discovery()
    regions = discover(tree, SUBJECT, aliases(SUBJECT, ()), diagnostic,
                       final_documents={"https://example.invalid/profile": destinations})
    if expected:
        assert diagnostic.region_events[expected] == 1
    if expected != "directory_region_created":
        assert not any(card.directory_card for card in regions) and not diagnostic.target_anchors
        return
    (card,) = regions
    assert card.directory_card and card.minimal and diagnostic.target_anchors == 1
    assert dict(tree.blocks[tree.blocks[card.root].parent_id].attributes)["class"] == "directory"
    assert {(field.label, field.value.strip()) for field in card.fields} == {
        ("name", "Example Person"), ("role", "Research fellow"), ("university", "Example University"),
    }
    assert all(check_reference({doc.source_id: doc}, ref).quote_matches
               for field in card.fields for ref in references(doc, field.indices))


@pytest.mark.parametrize(("inline", "body", "reason", "fallback"), [
    ("", '<a href="/elsewhere">Other Person</a>', "nested_person_link", False),
    ("", '<div class="person"></div>', "nested_person", False),
    ("", '<div role="navigation"></div>', "nested_chrome", False),
    ("", '<div class="team"></div>', "nested_shared", False),
    *[("", f"<{tag}></{tag}>", "nested_structural_boundary", False)
      for tag in ("article", "li", "tr", "address")],
    ("", "<dl><dt>Name</dt><dd>Other Person</dd></dl>", "nested_named_list", False),
    ("Other Person", "", "inline_remainder_role_mismatch", False),
    ("", "<p>Role: Unrecognized</p>", "role_format_mismatch", True),
    ("", "<h3>Research</h3>", "heading_present", False),
    ("", "<p>Name: Other Person</p>", "additional_name", False),
    ("", "<p>Alias: Other Person</p>", "additional_alias", False),
    ("", "<p>Other Person works at Other University.</p>", "person_statement", False),
    ("", "<p>Lab: 12345</p>", "lab_invalid_format", True),
    ("", "<p>Lab: Contact Laboratory</p>", "lab_disallowed_terms", True),
    ("", "<p>Other Person</p>", "unlabeled_person_like", False),
    ("", "", "no_eligible_person_fields", True),
])
def test_directory_structure_reports_the_actual_branch_without_changing_discovery(inline, body, reason, fallback):
    doc = document(f"""
      <main><div class="directory">
      <div><div><a class="label" href="/profile">Example Person</a>{inline}</div>{body}</div>
      <div><div><a class="label" href="/peer">Peer Person</a></div></div>
      </div></main>
    """)
    tree = index_document(doc, scope=SITE_SCOPE)
    ordinary, inspected = Discovery(), Discovery(directory_structure=[])
    options = {"final_documents": {"https://example.invalid/profile": ("profile",)}}
    names = aliases(SUBJECT, ())
    assert discover(tree, SUBJECT, names, ordinary, **options) == discover(tree, SUBJECT, names, inspected, **options)
    assert ordinary.target_anchors == inspected.target_anchors == int(fallback)
    assert ordinary.region_events == inspected.region_events
    assert inspected.region_events[f"directory_{reason}"] == 1
    assert inspected.region_events["directory_boundary_blocked"] == int(not fallback)
    (row,) = inspected.directory_structure
    assert row["link_to_card_tags"] == ["a", "div", "div"]
    assert row["name_original_verified"] and row["accepted_fields"] == {"name": 1}
    assert row["observations"][reason] == 1
    assert row["decision"] == ("approved" if fallback else "blocked")


@pytest.mark.parametrize(("wrap", "reason"), [
    ("", "directory_ancestor_page_root"),
    ('class="directory"', "directory_ancestor_shared"),
])
def test_directory_structure_explains_parent_cutoff_without_a_repeat(wrap, reason):
    tree = index_document(document(
        f'<main><div {wrap}><div><a href="/profile">Example Person</a></div></div></main>',
    ), scope=SITE_SCOPE)
    trace = Discovery(directory_structure=[])
    assert not discover(tree, SUBJECT, aliases(SUBJECT, ()), trace,
                        final_documents={"https://example.invalid/profile": ("profile",)})
    assert trace.region_events[reason] == trace.region_events["directory_boundary_blocked"] == 1
    assert not trace.directory_structure


@pytest.mark.parametrize("role", ["Visiting Methods Fellow", "Visiting Researcher", "Undergrad Intern"])
def test_asymmetric_cards_and_split_bilingual_name_with_an_image_link(role):
    subject = Subject(name="Example Person", organization="Example University")
    doc = document(f"""
        <main><section><header><a href="/profile"><img src="/photo.png" alt=""></a>
        <span><a href="/profile"><span>예시인</span> (<b>Example </b><i>Person</i>)</a>
        {role}</span></header><p>University: Example University</p></section>
        <div><p><strong><a href="/peer">Peer Person</a></strong></p></div></main>
    """)
    options = {"final_documents": {"https://example.invalid/profile": ("profile",)}}
    names = aliases(subject, ())
    (region,) = discover(index_document(doc, scope=SITE_SCOPE), subject, names, **options)
    assert region.directory_card and len(region.anchor_indices) > 1
    assert [field.label for field in region.fields] == ["name", "university"]
    assert not discover(index_document(doc), subject, names, **options)
    other_scope = SiteScope("https://example.invalid/src_1")
    assert not discover(index_document(doc, scope=other_scope), subject, names, **options)


@pytest.mark.parametrize("image", [
    '<img src="/portrait" alt="Other Person">',
    '<img src="/portrait" alt="Example Person" alt="Other Person">',
])
def test_image_link_cannot_supply_a_competing_or_ambiguous_owner(image):
    doc = document(f"""
        <main><section><a href="/profile">{image}</a><a href="/profile">Example Person</a>
        <p>University: Example University</p></section>
        <section><a href="/peer">Peer Person</a></section></main>
    """)
    trace = Discovery()
    assert not discover(index_document(doc, scope=SITE_SCOPE), SUBJECT, aliases(SUBJECT, ()), trace,
                        final_documents={"https://example.invalid/profile": ("profile",)})
    assert trace.region_events["directory_competing_image_owner"] == 1


def test_consistently_forged_link_fields_do_not_replace_the_original_href():
    doc = document('<main><a href="/original">Example Person</a></main>')
    (link,) = doc.links
    forged = replace(link, href="/other", attributes=(("href", "/other"),))
    altered = replace(doc, links=(forged,))
    from dfsa.modules.profiling._provenance import link_has_original_href, request_evidence

    with request_evidence((doc,)):
        assert link_has_original_href(doc, link)
        assert not link_has_original_href(altered, forged)
    with request_evidence((altered,)):
        assert not link_has_original_href(altered, forged)


def test_image_attribute_evidence_checks_document_block_and_original_span():
    doc = document('<header><img class="mark" src="/mark.png" alt="SDL-EU"></header>'
                   '<footer><img class="mark" src="/mark.png" alt="Signal Data Laboratory &#64; EU">'
                   '<img class="mark" src="/mark.png" alt="SDL-EU" alt="Ambiguous"></footer>')
    header, footer, duplicate = (block for block in doc.blocks if block.tag == "img")
    ref = ImageAltReference(document_id=doc.source_id, block_id=footer.block_id, attribute="alt",
                            quote="Signal Data Laboratory @ EU")
    assert check_image_alt({doc.source_id: doc}, ref)
    assert not check_image_alt({"wrong": doc}, ref.model_copy(update={"document_id": "wrong"}))
    assert not check_image_alt({doc.source_id: doc}, ref.model_copy(update={"block_id": header.block_id}))
    assert not check_image_alt({doc.source_id: doc}, ref.model_copy(update={"quote": "different"}))
    assert image_attributes(doc, duplicate.block_id) is None
    for changed in (
        replace(footer, block_id=header.block_id),
        replace(footer, attributes=tuple((key, "/other.png" if key == "src" else value)
                                         for key, value in footer.attributes)),
        replace(footer, tag="div"),
    ):
        blocks = list(doc.blocks)
        blocks[footer.block_id] = changed
        assert not check_image_alt({doc.source_id: replace(doc, blocks=tuple(blocks))}, ref)
    moved = replace(doc, html_text=doc.html_text.replace('Signal Data Laboratory &#64; EU', 'Wrong'))
    assert not check_image_alt({moved.source_id: moved}, ref)


def test_footer_relationship_and_separate_lab_alias_require_both_original_citations():
    doc = document("""
      <main><article><p>Example Data &amp; Systems Lab (EDL)</p>
      <p>The following new members joined EDL:</p><ul><li>Example Person joined as an intern.</li></ul>
      <footer><p>Unrelated Lab at Other University</p></footer></article></main>
      <div role="contentinfo"><p>Example Data &amp; Systems Lab at Example University</p>
      <nav><p>Navigation Lab at Other University</p></nav>
      <div class="person-card"><p>Embedded Lab at Other University</p></div>
      <p>School of Computing, Example University</p><p>PI: private@example.invalid</p></div>
    """)
    tree = index_document(doc)
    context = context_links(tree)
    assert {link.kind for link in context} == {"lab_org", "lab_alias"}
    relation = next(link for link in context if link.kind == "lab_org")
    assert relation.footer and relation.left == "example data & systems lab"
    assert all("at Example University" not in doc.texts[i].raw_text for unit in tree.units for i in unit.indices)
    (region,) = discover(tree, SUBJECT, aliases(SUBJECT, context))
    assert region.minimal and region.joining
    local = region_links(doc, region)
    assert [(link.kind, link.right) for link in local] == [("person_lab", "edl")]
    (linked,) = matching_footer_links(context, {"edl"})
    alias = next(link for link in context if link.kind == "lab_alias")
    assert linked.lab_variants == {"edl"}
    assert linked.refs == relation.refs | alias.refs
    cited = linked.refs | local[0].refs
    assert proof(SUBJECT, region, local, (linked,), cited)
    for required in (relation.refs, alias.refs, local[0].refs):
        assert not proof(SUBJECT, region, local, (linked,), cited - required)
    for _, block_id, text_id in linked.refs:
        (ref,) = references(doc, (text_id,))
        text = doc.texts[text_id]
        assert ref.block_id == block_id and check_reference({doc.source_id: doc}, ref).quote_matches
        assert doc.html_text[text.start:text.end] == ("&amp;" if ref.quote == "&" else ref.quote)


def test_person_anchor_expands_into_owned_sibling_sections_only():
    doc = document("""
      <main><div class="person-card"><div><h2>Example Person</h2></div>
      <section><p>University: Example University</p></section>
      <section><p>Role: Fellow</p></section></div>
      <div class="person-card"><h2>Different Person</h2><p>Role: Manager</p></div></main>
    """)
    tree = index_document(doc)
    target, other = discover(tree, SUBJECT, aliases(SUBJECT, []))
    assert target.anchor != target.root
    assert {field.value for field in target.fields} == {"Example Person", "Example University", "Fellow"}
    assert other.anchor not in tree.descendants[target.root]
    assert local_status(SUBJECT, target, region_links(doc, target)) == (IdentityStatus.CONFIRMED, False)


def test_cited_alias_and_lab_chain_does_not_grant_about_a_person_scope():
    alias_doc = document("<article><p>Example Person is also known as Example Alias.</p></article>", "src_alias")
    about_doc = document("<article><p>Example Lab belongs to Example University.</p></article>", "src_about")
    profile = document("<article><h2>Example Alias</h2><p>Lab: Example Lab</p></article>")
    context = [link for doc in (alias_doc, about_doc)
               for link in context_links(index_document(doc))]
    known = aliases(SUBJECT, context)
    assert not discover(index_document(about_doc), SUBJECT, known)
    (target,) = discover(index_document(profile), SUBJECT, known)
    local = region_links(profile, target)
    cited = frozenset().union(*(link.refs for link in local + context))
    assert proof(SUBJECT, target, local, context, cited)
    assert not proof(SUBJECT, target, local, context, cited - context[-1].refs)


def test_conflicting_affiliation_and_name_only_are_distinct():
    doc = document("<article><h2>Example Person</h2><p>University: Other University</p></article>")
    (target,) = discover(index_document(doc), SUBJECT, aliases(SUBJECT, []))
    assert local_status(SUBJECT, target, region_links(doc, target)) == (IdentityStatus.UNCERTAIN, True)
    assert local_status(SUBJECT, target, []) == (IdentityStatus.UNCERTAIN, False)

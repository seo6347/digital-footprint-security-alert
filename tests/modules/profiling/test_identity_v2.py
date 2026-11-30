
from dfsa.contracts.common import IdentityStatus, Subject
from dfsa.modules.explorer._types import FetchedHTML
from dfsa.modules.explorer.parsing import parse_html
from dfsa.modules.profiling.identity_v2 import (
    aliases, context_links, discover, index_document, local_status, proof, region_links,
)

SUBJECT = Subject(name="Example Person", organization="Example University")


def document(html, source_id="src_1"):
    url = f"https://example.invalid/{source_id}"
    return parse_html(FetchedHTML(source_id, url, url, html.encode(), "text/html", "utf-8", 200))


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

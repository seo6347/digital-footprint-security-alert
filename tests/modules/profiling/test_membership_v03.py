from dataclasses import replace

import pytest

from dfsa.modules.explorer.parsing import parse_html
from dfsa.modules.explorer.provenance import make_http_snapshot
from dfsa.modules.explorer._types import FetchedHTML
from dfsa.modules.profiling._evidence_v03 import SnapshotEvidence


def snapshot(html, url="https://lab.example.org/people"):
    return make_http_snapshot(
        parse_html(FetchedHTML("source", url, url, html.encode(), "text/html", "utf-8", 200)),
        provenance_version="v0.3",
    )


@pytest.mark.parametrize(("html", "expected"), [
    ("<p>Contact: Alice+lab@example.org.</p>", [("Alice+lab@example.org", True)]),
    ("<p>Alice&#64;example.org</p>", [("Alice@example.org", True)]),
    ("<p>researcher_at_example.org</p>", [("researcher@example.org", True)]),
    ("<p>first_at_last@example.org</p>", [("first_at_last@example.org", True)]),
    ("<p>first_at_last_at_example.org</p>", []),
    ("<p>Alice@<b>example.org</b></p>", []),
    ('<a href="mailto:Alice&#64;example.org">Email</a>', [("Alice@example.org", True)]),
    ('<a href="mailto:Other%40example.org?subject=hello">Email</a>', [("Other@example.org", False)]),
    ('<a href="mailto:a@example.org,b@example.org">Email</a>',
     [("a@example.org", False), ("b@example.org", False)]),
    ('<a data-note="href=bad" href="mailto:a@example.org" HREF="mailto:b@example.org">Email</a>', []),
    ('<p hidden>Alice@example.org</p>', []),
])
def test_complete_observed_addresses(html, expected):
    source = SnapshotEvidence(snapshot(html))
    addresses = source.addresses()
    assert [(entry.address, entry.exact_eligible) for entry in addresses] == expected
    assert all(source.validate(ref) for entry in addresses for ref in entry.refs)


def test_href_evidence_has_original_value_offsets():
    source = SnapshotEvidence(snapshot('<div><a title="x > href=y" href="mailto:a&#64;example.org">Email</a></div>'))
    observed, = source.addresses()
    evidence, = observed.refs
    assert source.document.html_text[evidence.start:evidence.end] == "mailto:a&#64;example.org"
    assert evidence.quote == "mailto:a@example.org"
    assert not source.validate(replace(evidence, start=evidence.start - 1))
    assert not source.validate(replace(evidence, block_id=0))


@pytest.mark.parametrize(("body", "expected"), [
    ('<a href="people/alice">Biography</a><a href="mailto:Alice@example.org">Alice@example.org</a>',
     {"Alice@example.org"}),
    ('<span>Alice@example.org</span><a href="people/alice">Details</a>', {"Alice@example.org"}),
    ('<a href="people/alice"><b>Details</b></a><span>Alice@example.org</span>', {"Alice@example.org"}),
    ('<a href="people/alice">Details</a><a href="people/alice">Alice@example.org</a>',
     {"Alice@example.org"}),
    ('<span>Ali</span><strong>ce</strong>&#64;<b>example</b><u>.org</u>', {"Alice@example.org"}),
    ('<a id="contact">Alice</a>&#64;<b>example.org</b>', {"Alice@example.org"}),
    ('<a href="mailto:Alice@example.org"><span>Alice</span>&commat;<b>example.org</b></a>',
     {"Alice@example.org"}),
    ('<a href="mailto:Alice@example.org">Alice@example.org</a>'
     '<a href="mailto:Alice+work@example.org">Alice+work@example.org</a>',
     {"Alice@example.org", "Alice+work@example.org"}),
    ('<a href="contact">Alice@example.org</a>. Open for questions.', {"Alice@example.org"}),
    ('<a href="contact">Alice@example.org</a><b>.</b><span>au</span>', set()),
    ('<a href="contact">Alice@example.org.</a><span>au</span>', set()),
    ('<span>prefix</span><a href="contact">Alice@example.org</a>', set()),
    ('<b>prefix</b><span>Alice@example.org</span>', {"prefixAlice@example.org"}),
    ('<span>Alice@example.org</span><b>.au</b>', {"Alice@example.org.au"}),
    ('<span>Alice</span><br><b>@example.org</b>', set()),
    ('<div>Alice</div><div>@example.org</div>', set()),
])
def test_inline_addresses_respect_link_and_text_boundaries(body, expected):
    source = SnapshotEvidence(snapshot(f"<div>{body}</div>"))
    addresses = source.addresses(allow_split_text=True)
    assert {item.address for item in addresses} == expected
    for item in addresses:
        assert all(source.validate(ref) for ref in item.refs)
        assert "".join(ref.quote for ref in item.refs).removeprefix("mailto:") == item.address


def test_snapshot_title_and_text_tampering_are_rejected():
    original = snapshot("<p>Alice@example.org</p>")
    for changed in (
        replace(original.document, title="Changed"),
        replace(original.document, html_text=original.document.html_text.replace("Alice", "Other")),
    ):
        with pytest.raises(ValueError, match="snapshot"):
            SnapshotEvidence(replace(original, document=changed))


def review(*html):
    from pydantic import SecretStr

    from dfsa.contracts.v03 import SubjectRef
    from dfsa.modules.profiling.membership_v03 import review_membership

    subject = SubjectRef(subject_id="subject", name="Alice Kim", organization="Example University")
    pages = [SnapshotEvidence(snapshot(value)) for value in html]
    return review_membership(subject, SecretStr("Alice@example.org"), pages)


def roster(card, heading="People"):
    return f"<main><h1>{heading}</h1>{card}</main>"


def card(body="", name="Alice Kim", role="PhD student"):
    return f"<section><h2>{name}</h2><p>{role}</p>{body}</section>"


@pytest.mark.parametrize(("body", "status"), [
    ("<p>Alice@example.org</p>", "verified"),
    ('<a href="mailto:Alice@example.org">Email</a>', "verified"),
    ("<p>Alice@example.org</p><p>Other@example.org</p>", "verified"),
    ("<p>alice@example.org</p>", "conflict"),
    ("<p>Alice@example.org.au</p>", "conflict"),
    ("<p>Alice+tag@example.org</p>", "conflict"),
    ("<p>Email: other@example.org</p>", "conflict"),
    ('<a href="mailto:other%40example.org?subject=hi">Email</a>', "conflict"),
    ('<a href="mailto:Alice%40example.org">Email</a>', "needs_confirmation"),
    ("<p>Lab contact: office@example.org</p>", "needs_confirmation"),
    ("<footer>Alice@example.org</footer>", "needs_confirmation"),
    ("", "needs_confirmation"),
])
def test_membership_uses_original_bound_email(body, status):
    result = review(roster(card(body)))
    assert result.status.value == status
    assert all("other@example.org" not in ref.quote.lower() for ref in result.evidence)


@pytest.mark.parametrize(("body", "status"), [
    (card("<p>Email: Alice_at_example.org</p>"), "verified"),
    (card("<p>Other_at_example.org</p>"), "conflict"),
    (card("<p>Lab contact: Alice_at_example.org</p>"), "needs_confirmation"),
    (card() + card("<p>Alice_at_example.org</p>", "Bob Park"), "conflict"),
    (card("<p>Alice@example.org</p>") + card("<p>Alice_at_example.org</p>", "Bob Park"), "conflict"),
    (card("<p>Alice_at_example.org; office@example.org</p>"), "unverified"),
])
def test_obfuscated_address_requires_unique_personal_evidence(body, status):
    result = review(roster(body))
    assert result.status.value == status
    assert any("_at_" in ref.quote for ref in result.evidence) == (status == "verified")


@pytest.mark.parametrize(("body", "status"), [
    ('<p><a href="people/alice">Details</a><b>Alice</b>&#64;<u>example.org</u></p>', "verified"),
    ('<p><b>Alice@example.org</b><a href="people/alice">Details</a></p>', "verified"),
    ('<p><a href="people/alice">Details</a><b>prefix</b><u>Alice@example.org</u></p>', "conflict"),
    ('<p><b>Alice@example.org</b><u>.au</u><a href="people/alice">Details</a></p>', "conflict"),
    ('<p>Lab email: <a href="mailto:Alice@example.org">Alice@example.org</a></p>', "needs_confirmation"),
    ('<p><a href="contact">Lab email:</a><span>Alice@example.org</span></p>', "needs_confirmation"),
    ('<p><a href="contact">Lab email</a><span> Alice@example.org</span></p>', "needs_confirmation"),
    ('<p><a href="contact">Lab email directory</a><span>Alice@example.org</span></p>', "needs_confirmation"),
    ('<p>Bob Park\'s email: <a href="people/bob">Details</a><span>Alice@example.org</span></p>',
     "needs_confirmation"),
])
def test_membership_keeps_exact_matching_and_contact_attribution_at_links(body, status):
    result = review(roster(card(body)))
    assert result.status.value == status
    if status == "needs_confirmation":
        assert result.offer_candidates
        assert all("Alice@example.org" not in ref.quote for ref in result.evidence)


@pytest.mark.parametrize("contact", [
    "<span>Alice_at_example.org</span>",
    "<span>Alice</span>&#64;<strong>example.org</strong>",
    '<a href="mailto:Alice@example.org">Email</a>',
])
def test_definition_list_shared_address_does_not_verify_membership(contact):
    result = review(roster(card(
        "<dl><div><dt><strong>Department</strong> contact</dt><dt>Service desk</dt>"
        f"<dd>By appointment</dd><dd><p>{contact}</p></dd></div></dl>"
    )))
    assert result.status.value == "needs_confirmation"
    assert all("Alice@example.org" not in ref.quote for ref in result.evidence)


def test_definition_list_personal_address_after_shared_group_verifies_membership():
    result = review(roster(card(
        '<dl><dt>Lab contact</dt><dd>helpdesk@example.org</dd>'
        '<dt>Work email</dt><dd><a href="mailto:Alice@example.org">Email</a></dd></dl>'
    )))
    assert result.status.value == "verified"
    assert any(ref.quote == "mailto:Alice@example.org" for ref in result.evidence)
    assert all("helpdesk@example.org" not in ref.quote for ref in result.evidence)


def test_split_name_is_kept_as_separate_original_spans():
    result = review(roster(card("<p>Alice@example.org</p>", "<span>Alice</span> <b>Kim</b>")))
    assert result.status.value == "verified"
    assert {"Alice", "Kim"} <= {ref.quote for ref in result.evidence}


def test_old_and_mentioned_names_never_establish_current_membership():
    assert review(roster(card("<p>Alice@example.org</p>"), "Alumni")).status.value == "unverified"
    assert review("<h1>News</h1><article><p>Alice Kim joined Example Lab in 2021.</p></article>"
                  ).status.value == "unverified"
    assert review("<h1>Research</h1><p>Alice Kim</p><p>Alice@example.org</p>").status.value == "unverified"


def test_repeated_exact_address_belongs_to_competing_owners():
    result = review(roster(card("<p>Alice@example.org</p>") + card(
        "<p>Alice@example.org</p><p>observer@example.org</p>", "Bob Park")))
    assert result.status.value == "conflict"
    assert all("Bob" not in ref.quote and "observer@" not in ref.quote for ref in result.evidence)


def test_clean_exact_candidate_survives_separate_namesake_with_different_address():
    result = review(roster(card("<p>Alice@example.org</p>") + card(
        "<p>other@example.org</p>", role="Research fellow")))
    assert result.status.value == "verified"
    assert len(result.candidates) == 2


def test_indistinguishable_candidates_do_not_get_an_offer():
    assert review(roster(card() + card())).status.value == "unverified"
    result = review(roster(card() + card(role="Research fellow")))
    assert result.status.value == "needs_confirmation"
    assert len(result.offer_candidates) == 2



def test_mismatch_in_unsupported_mailto_is_not_hidden_by_unsupported_exact_form():
    result = review(roster(card('<a href="mailto:Alice%40example.org">Email</a>'
                               '<a href="mailto:other%40example.org?subject=x">Email</a>')))
    assert result.status.value == "conflict"
    assert not result.offer_candidates


def test_exact_mixed_with_foreign_contact_is_not_published():
    result = review(roster(card("<p>Email: Alice@example.org; office@example.org</p>")))
    assert result.status.value == "unverified"
    assert not result.offer_candidates
    assert all("office@example.org" not in ref.quote for ref in result.evidence)


def test_explicit_alias_is_grounded_and_unrelated_labeled_contact_is_excluded():
    alias = roster(card("<p>English name: Alice Kim</p><p>Email: Alice@example.org</p>", name="김앨리스"))
    result = review(alias)
    assert result.status.value == "verified"
    assert "English name: Alice Kim" in {ref.quote for ref in result.evidence}
    foreign = review(roster(card("<p>Bob Park's email: bob@example.org</p>")))
    assert foreign.status.value == "needs_confirmation"


@pytest.mark.parametrize("html", ["<p>prefix<b>Alice@example.org</b></p>",
                                  "<p><b>Alice@example.org</b>.au</p>"])
def test_text_markup_cannot_turn_partial_address_into_exact_token(html):
    assert SnapshotEvidence(snapshot(html)).addresses() == ()


@pytest.mark.parametrize("case_id", ["02-people", "05-cross-doc", "07-same-name", "08-conflict",
                                     "13-injection", "h02-split-bilingual", "h06-conflicting-ownership"])
def test_frozen_v02_documents_do_not_bypass_v03_membership(case_id):
    import json
    from pathlib import Path

    from pydantic import SecretStr

    from dfsa.contracts.v03 import SubjectRef
    from dfsa.modules.profiling.membership_v03 import review_membership

    directory = Path(__file__).parents[3] / "experiments" / "profiling_architecture" / "fixtures"
    filename = "holdout_inputs.json" if case_id.startswith("h") else "inputs.json"
    case = next(item for item in json.loads((directory / filename).read_text(encoding="utf-8"))
                if item["id"] == case_id)
    subject = SubjectRef(subject_id="subject", **case["subject"])
    pages = [SnapshotEvidence(snapshot(item["html"], item["url"])) for item in case["documents"]]
    result = review_membership(subject, SecretStr("test-subject@example.org"), pages)
    assert result.status.value == "unverified"
    assert result.selected is None and not result.offer_candidates
    if case_id == "02-people":
        # Same frozen card HTML under a current, explicit roster heading.
        source = case["documents"][0]
        roster_page = SnapshotEvidence(snapshot("<h1>People</h1>" + source["html"], source["url"]))
        result = review_membership(subject, SecretStr("test-subject@example.org"), [roster_page])
        assert result.status.value == "needs_confirmation"
        assert len(result.offer_candidates) == 1

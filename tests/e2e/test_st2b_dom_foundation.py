"""ST2B-A comparison with equal HTTP fixtures and an explicit synthetic DOM boundary."""

from dataclasses import replace
from datetime import timedelta, timezone
from html import unescape
from html.parser import HTMLParser
import re
from weakref import ref

import pytest

from dfsa._documents import DOMNode, SyntheticDOM
from dfsa.contracts.v03 import ExplorationPurpose, Status
from dfsa.modules.explorer._state_v03 import DocumentStore
from dfsa.modules.explorer.parsing import parse_synthetic_dom
from dfsa.modules.explorer.provenance import _make_snapshot, make_dom_snapshot, make_http_snapshot
from dfsa.modules.explorer.runner_v03 import ExplorationSession, Limits
from dfsa.modules.profiling._evidence_v03 import Span
from dfsa.modules.profiling.pipeline_v03 import run_profiling_v03
from dfsa.service.orchestrator_v03 import SessionError

from test_pipeline_v03_offline import (
    EMAIL, MAIN, OWNER, PEOPLE, PROFILE, SUBJECT, _EXPLORER, _ST3, _ST4, approve, assert_contract, deny_network,
    drive, respond, setup,
)

ABOUT = MAIN + "about"
VOID = {"br", "meta", "img", "input"}


class _FixtureDOM(HTMLParser):
    """Serialize test visibility annotations independently of Explorer's parser."""

    def __init__(self, html):
        super().__init__(convert_charrefs=False)
        self.html = html
        self.lines = [0, *(match.end() for match in re.finditer("\n", html))]
        self.stack = []
        self.nodes = []

    def add(self, spelling, *, tag=None, value=None, hidden=False):
        line, col = self.getpos()
        start = self.lines[line - 1] + col
        parent = self.stack[-1] if self.stack else None
        node = DOMNode(start, start + len(spelling), parent.start if parent else None, tag,
                       spelling if value is None else value, not hidden and (parent is None or parent.visible))
        self.nodes.append(node)
        return node

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        hidden = ("hidden" in attributes or "inert" in attributes or attributes.get("class") == "concealed"
                  or tag in {"iframe", "head", "template", "script", "textarea"}
                  or (tag == "details" and "open" not in attributes))
        node = self.add(self.get_starttag_text(), tag=tag, hidden=hidden)
        if tag not in VOID:
            self.stack.append(node)

    def handle_endtag(self, tag):
        assert self.stack.pop().tag == tag

    def handle_data(self, data):
        self.add(data)

    def handle_entityref(self, name):
        self.add(f"&{name};", value=unescape(f"&{name};"))

    def handle_charref(self, name):
        self.add(f"&#{name};", value=unescape(f"&#{name};"))


def synthetic(html):
    parser = _FixtureDOM(html)
    parser.feed(html)
    parser.close()
    assert not parser.stack
    return SyntheticDOM(html, tuple(parser.nodes))


def shell(name, static=""):
    return (f'<main id="{name}">{static}</main>'
            f'<script>document.getElementById("{name}").textContent = "dynamic";</script>')


def card(content="", *, element_id=' id="alex"'):
    return f"<h1>People</h1><section{element_id}><h2>Alex Kim</h2><p>PhD student</p>{content}</section>"


def site():
    return {
        MAIN: '<title>Example Lab</title><nav><a href="people">People</a><a href="about">About</a></nav>',
        PEOPLE: card('<a href="people/alex">Profile</a>'),
        PROFILE: shell("profile"),
        ABOUT: shell("about", "<h1>About</h1>"),
    }


def run_site(routes, renderer=None, *, limits=None, rules=None):
    kwargs = {} if limits is None else {"limits": limits}
    service, wire, clock = setup(routes, synthetic_renderer=renderer, rules=rules, **kwargs)
    state = service.start(SUBJECT, owner=OWNER, discover=False).state
    state = drive(service, approve(service, state), clock)
    if state.phase == "awaiting_member_confirmation":
        state = drive(service, respond(service, state, "confirm"), clock)
    assert state.phase == "completed"
    result = service.get_result(state.request_id, owner=OWNER)
    assert_contract(result)
    return result, service.get_diagnostics(state.request_id, owner=OWNER), wire.urls


def test_same_http_profile_and_organization_dom_reach_real_module_c():
    routes = site()
    doms = {
        PROFILE: synthetic(
            '<main><h1>Alex Kim</h1><section><h2>Research Interests</h2><p>programming languages</p></section>'
            '<section class="person-card"><h2>Jamie Lee</h2><p>quantum optics</p></section>'
            '<a href="https://outside.example.org/private">About</a>'
            '<a href="not-observed">About</a></main>'
        ),
        ABOUT: synthetic(
            '<main><h1>About</h1><p>Our lab researches compact indexing.</p>'
            '<article><h2>Partner Lab</h2><p>We study borrowed material.</p></article></main>'
        ),
    }
    before, static, before_http = run_site(routes)
    after, rendered, after_http = run_site(routes, lambda parent: doms[parent.final_url])
    assert before_http == after_http
    assert static.http_requests == rendered.http_requests == after.exploration.budget.requests_used
    assert static.acquired_documents == rendered.acquired_documents
    assert static.synthetic_render_attempts == 0
    assert rendered.synthetic_render_needs == 2
    assert rendered.synthetic_render_attempts == rendered.synthetic_dom_with_additions == rendered.synthetic_dom_adopted == 2
    assert rendered.personal_context_units > static.personal_context_units
    assert rendered.organization_context_units > static.organization_context_units
    assert rendered.gateway_eligible_units > static.gateway_eligible_units
    assert rendered.gateway_calls == 0 and rendered.discovery_queries == 0
    assert before.context.membership.method == after.context.membership.method == "user_confirmed"
    assert len(after.context.ownerships) > len(before.context.ownerships)
    assert {item.kind.value for item in after.context.relations} - {
        item.kind.value for item in before.context.relations
    } == {"INTERESTED_IN", "RESEARCHES"}
    assert {item.content.value for item in after.context.claims} - {
        item.content.value for item in before.context.claims
    } == {"programming languages", "compact indexing"}
    refs = {entry.snapshot_id: entry for entry in after.exploration.snapshots}
    dom_ids = {key for key, snapshot in refs.items() if snapshot.method == "rendered_dom"}
    assert {item.snapshot_id for item in after.context.ownerships} & dom_ids
    assert all(refs[refs[sid].parent_snapshot_id].source_id == refs[sid].source_id for sid in dom_ids)
    name, = [item for item in after.context.claims if item.content.value == SUBJECT.name]
    assert {refs[entry.snapshot_id].method for entry in after.context.evidence if entry.evidence_id in name.evidence_ids
            } == {"http_html", "rendered_dom"}
    assert after.analysis.personal_profile and after.analysis.organization_context
    assert set(after.analysis.organization_context.claim_ids) == {
        claim.claim_id for claim in after.context.claims if claim.owner_id == after.approval.laboratory_id
    }
    assert "quantum optics" not in after.model_dump_json() and "borrowed material" not in after.model_dump_json()
    for item in after.context.evidence:
        if item.snapshot_id in dom_ids:
            source = next(src for src in after.exploration.sources if src.source_id == refs[item.snapshot_id].source_id)
            assert unescape(doms[source.final_url].html[item.start:item.end]) == item.quote
    print("ST2B-A comparison", {
        "http": rendered.http_requests, "sources": rendered.acquired_documents,
        "snapshots": (static.acquired_snapshots, rendered.acquired_snapshots),
        "ownerships": (len(before.context.ownerships), len(after.context.ownerships)),
        "personal_units": (static.personal_context_units, rendered.personal_context_units),
        "organization_units": (static.organization_context_units, rendered.organization_context_units),
        "gateway_eligible": (static.gateway_eligible_units, rendered.gateway_eligible_units),
        "claims": (len(before.context.claims), len(after.context.claims)),
        "relations": (static.relations, rendered.relations), "evidence": (static.evidence, rendered.evidence),
    })


@pytest.mark.parametrize("matching_anchor", [True, False])
def test_directory_email_requires_unique_http_counterpart(matching_anchor):
    routes = {MAIN: '<a href="people">People</a>', PEOPLE: card() + shell("members")}
    address = f'<a href="mailto:{EMAIL}">Email</a>'
    dom = synthetic(card(address, element_id=' id="alex"' if matching_anchor else ' id="clone"'))
    result, diagnostics, _ = run_site(routes, lambda _: dom)
    assert result.context.membership.method == ("web_exact_email" if matching_anchor else "user_confirmed")
    assert diagnostics.synthetic_render_attempts == 1
    assert diagnostics.synthetic_dom_adopted == int(matching_anchor)


@pytest.mark.parametrize(("dom_id", "href", "label", "expected"), [
    ("alex", "people/same-name", "Profile", "user_confirmed"),
    ("mirror", "people/alex", "Project", "user_confirmed"),
    ("mirror", "people/alex", "Profile", "web_exact_email"),
])
def test_directory_replay_uses_consistent_profile_anchors(dom_id, href, label, expected):
    routes = {
        MAIN: '<a href="people">People</a>',
        PEOPLE: card('<a href="people/alex">Profile</a>') + shell("members"),
        PROFILE: '<h1>Alex Kim</h1>',
    }
    dom = synthetic(card(f'<a href="{href}">{label}</a><a href="mailto:{EMAIL}">Email</a>',
                         element_id=f' id="{dom_id}"'))
    result, diagnostics, urls = run_site(routes, lambda _: dom)
    assert diagnostics.synthetic_render_attempts == 1
    assert result.context.membership.method == expected
    assert diagnostics.synthetic_dom_adopted == int(expected == "web_exact_email")
    assert MAIN + "people/same-name" not in urls


def test_duplicate_visible_id_cannot_pair_a_same_name_dom_card():
    routes = {MAIN: '<a href="people">People</a>', PEOPLE: card() + shell("members")}
    dom = synthetic(card(f'<a href="mailto:{EMAIL}">Email</a>')
                    + '<section id="alex"><h2>Alex Kim</h2><p>PhD student</p></section>')
    result, diagnostics, _ = run_site(routes, lambda _: dom)
    assert result.context.membership.method == "user_confirmed"
    assert diagnostics.synthetic_render_attempts == 1 and diagnostics.synthetic_dom_adopted == 0


def _register(state, parent, capture, *, captured_at=None, **change):
    dom = parse_synthetic_dom(capture, parent.snapshot.document, max_bytes=2 * 1024 * 1024)
    snapshot = make_dom_snapshot(parent.snapshot, dom, provenance_version="v0.3", synthetic_dom=capture)
    state.exploration.documents._register(replace(snapshot, **change), captured_at or parent.captured_at,
                                          check_deadline=lambda: None)
    return snapshot


@pytest.mark.parametrize(("rendered_email", "alternate", "outcome"), [
    (EMAIL, "", "verified"),
    ("other@example.org", "", "conflict"),
    ("other@example.org", '<p><a href="mailto:alternate@example.org">Email</a></p>', "conflict"),
])
def test_same_source_email_counts_once_but_explicit_conflict_vetoes(rendered_email, alternate, outcome):
    state, _, _ = _ST3["fixture"]({MAIN: card(f'<a href="mailto:{EMAIL}">Email</a>')})
    _ST3["acquire"](state)
    parent, = state.exploration.documents.sources.values()
    snapshot = _register(state, parent, synthetic("\n" + card(f'<a href="mailto:{rendered_email}">Email</a>{alternate}')))
    response = run_profiling_v03(state.request(), state=state)
    assert response.context.membership.status == outcome
    if outcome == "verified":
        refs = [item for item in response.context.evidence if item.quote == "mailto:" + EMAIL]
        assert {item.snapshot_id for item in refs} == {parent.snapshot.snapshot_id, snapshot.snapshot_id}
        assert len([claim for claim in response.context.claims if claim.content.subtype == "email"]) == 1
    else:
        assert response.context.ownerships == []


@pytest.mark.parametrize("action", ["confirm", "reject"])
def test_dom_offset_change_keeps_published_confirmation_identity(action):
    state, _, _ = _ST3["fixture"]({MAIN: card()})
    _ST3["acquire"](state)
    _, posted = _ST3["publish"](state)
    parent, = state.exploration.documents.sources.values()
    _register(state, parent, synthetic("<p>Long offset change</p>" + card()))
    deferred = run_profiling_v03(state.request(_ST3["reply"](posted, "defer")), state=state)
    assert deferred.candidate_offer.candidates == posted.candidates
    assert deferred.candidate_offer.evidence == posted.evidence
    response = run_profiling_v03(state.request(_ST3["reply"](posted, action)), state=state)
    if action == "confirm":
        assert response.context.membership.method == "user_confirmed"
        evidence = {item.evidence_id: item for item in response.context.evidence}
        assert all(evidence[item.evidence_id] == item for item in posted.evidence)
    else:
        response = run_profiling_v03(state.request(), state=state)
        assert response.context.membership.status == "unverified"
        assert response.candidate_offer is None


@pytest.mark.parametrize("attribute", ['hidden', 'inert', 'class="concealed"'])
def test_hidden_dom_cannot_offer_exact_email_conflict_or_context(attribute):
    hidden = (f'<section {attribute}><h2>Former members</h2><p>Alex Kim was a member of Example Lab until 2024.</p>'
              f'<a href="mailto:{EMAIL}">Email</a><h2>Research Interests</h2><p>hidden topic</p></section>')
    routes = {MAIN: '<a href="people">People</a>', PEOPLE: card() + shell("people")}
    result, diagnostics, _ = run_site(routes, lambda _: synthetic(card(hidden)))
    assert result.context.membership.method == "user_confirmed"
    assert diagnostics.synthetic_render_attempts == 1
    assert "hidden topic" not in result.model_dump_json()
    assert all("mailto:" not in item.quote for item in result.context.evidence)


def test_visible_other_email_owner_vetoes_existing_exact_membership():
    state, _, _ = _ST3["fixture"]({MAIN: card(f'<a href="mailto:{EMAIL}">Email</a>')})
    _ST3["acquire"](state)
    parent, = state.exploration.documents.sources.values()
    other = f'<section><h2>Jamie Lee</h2><p>PhD student</p><a href="mailto:{EMAIL}">Email</a></section>'
    _register(state, parent, synthetic(card() + other))
    result = run_profiling_v03(state.request(), state=state)
    assert result.context.membership.reason == "competing_email_owner"
    assert result.context.ownerships == [] and result.context.claims == []


@pytest.mark.parametrize("alter", ["offset", "parent", "value", "visibility", "missing", "duplicate"])
def test_visibility_mismatch_and_forged_hidden_node_rejected(alter):
    state, _, _ = _ST3["fixture"]({MAIN: card()})
    _ST3["acquire"](state)
    parent, = state.exploration.documents.sources.values()
    dom = synthetic("<p hidden>Not public</p>" + card())
    node = dom.nodes[0]
    changes = {
        "offset": (replace(node, start=1), *dom.nodes[1:]),
        "parent": (replace(node, parent_start=7), *dom.nodes[1:]),
        "value": (replace(node, value="<p>"), *dom.nodes[1:]),
        "visibility": (replace(node, visible=True), *dom.nodes[1:]),
        "missing": dom.nodes[1:],
        "duplicate": (node, *dom.nodes),
    }
    with pytest.raises(ValueError, match="DOM"):
        _register(state, parent, replace(dom, nodes=changes[alter]))
    assert len(state.exploration.documents.snapshots) == 1


def test_registered_dom_binds_parent_utc_time_offsets_and_visible_original():
    state, _, _ = _ST3["fixture"]({MAIN: card()})
    _ST3["acquire"](state)
    parent, = state.exploration.documents.sources.values()
    capture = synthetic("<p>연구 &amp; context</p>")
    original = parent.snapshot
    parsed = parse_synthetic_dom(capture, original.document, max_bytes=2048)
    different = make_http_snapshot(original.document, provenance_version="v0.3")
    forged = make_dom_snapshot(different, parsed, provenance_version="v0.3", synthetic_dom=capture)
    store = state.exploration.documents
    with pytest.raises(ValueError, match="current HTTP parent"):
        store._register(forged, parent.captured_at, check_deadline=lambda: None)
    for attr in ("source_id", "original_url", "final_url"):
        mismatch = _make_snapshot(replace(parsed, **{attr: "https://elsewhere.example.org/"}), "rendered_dom",
                                  original.snapshot_id, provenance_version="v0.3", synthetic_dom=capture)
        with pytest.raises(ValueError, match="current HTTP"):
            store._register(mismatch, parent.captured_at, check_deadline=lambda: None)
    earlier = (parent.captured_at - timedelta(microseconds=1)).astimezone(timezone(timedelta(hours=9)))
    with pytest.raises(ValueError, match="capture time"):
        _register(state, parent, capture, captured_at=earlier)
    dom = _register(state, parent, capture,
                    captured_at=parent.captured_at.astimezone(timezone(timedelta(hours=9))))
    verified = state._pages()[dom.snapshot_id]
    quote = next(verified.text(i) for i, unit in enumerate(verified.document.texts) if unit.raw_text == "&")
    assert verified.validate(quote)
    assert verified.document.html_text[quote.start:quote.end] == "&amp;"
    assert not verified.validate(replace(quote, snapshot_id=original.snapshot_id))
    copied = store.snapshots[dom.snapshot_id]
    vars(copied.snapshot.synthetic_dom.nodes[1])["visible"] = False
    assert not copied.verified.check_text(quote.as_reference(dom.source_id))
    assert verified.validate(Span.from_evidence(state._evidence.record(quote)))

    hidden = set()
    independent = DocumentStore(hidden)
    for record in (parent, store.snapshots[dom.snapshot_id]):
        independent._register(record.snapshot, record.captured_at, check_deadline=lambda: None)
    hidden.add(original.source_id)
    assert independent.metadata() == ([], [])
    assert not independent.snapshots and independent.rendered_id(original.source_id) is None
    hidden.clear()
    assert set(independent.snapshots) == {dom.snapshot_id, original.snapshot_id}


def test_failure_falls_back_without_extra_requests_or_retries():
    routes = site()
    calls = []

    def renderer(parent):
        calls.append(parent.final_url)
        raise RuntimeError("private details must not be reported")

    before, _, before_http = run_site(routes)
    after, diagnostics, after_http = run_site(routes, renderer)
    assert calls == [PROFILE, ABOUT]
    assert after_http == before_http
    assert after.status == Status.PARTIAL_SUCCESS
    assert after.context.membership.method == before.context.membership.method
    assert diagnostics.synthetic_render_attempts == 2 and diagnostics.synthetic_dom_adopted == 0
    assert {error.code for error in after.exploration.errors} == {"synthetic_dom_failed"}
    assert "private details" not in after.model_dump_json()


@pytest.mark.parametrize("profile", [
    '<main id="profile"></main><script src="analytics.js"></script>',
    shell("profile", "<h1>Alex Kim</h1><section><h2>Research Interests</h2><p>programming languages</p></section>"),
])
def test_analytics_only_and_sufficient_static_profile_are_not_rendered(profile):
    routes = site()
    del routes[ABOUT]
    routes[MAIN] = '<title>Example Lab</title><a href="people">People</a>'
    routes[PROFILE] = profile

    def unexpected(_):
        pytest.fail("Static context or analytics alone cannot schedule a render")

    _, diagnostics, _ = run_site(routes, unexpected)
    assert diagnostics.synthetic_render_attempts == 0
    assert diagnostics.synthetic_render_needs == 0


@pytest.mark.parametrize("denial", ["robots", "request_budget"])
def test_blocked_or_exhausted_source_cannot_render(denial):
    routes = site()
    del routes[ABOUT]
    routes[MAIN] = '<title>Example Lab</title><a href="people">People</a>'
    limits, rules = Limits(), None
    if denial == "robots":
        rules = _EXPLORER["robots"]("User-agent: DFSA\nDisallow: /group/people/alex\n")
    else:
        limits = Limits(max_requests=4)

    def unexpected(_):
        pytest.fail("Blocked or exhausted acquisition cannot schedule a render")

    result, diagnostics, urls = run_site(routes, unexpected, limits=limits, rules=rules)
    assert diagnostics.synthetic_render_attempts == 0
    assert diagnostics.synthetic_render_needs == (1 if denial == "request_budget" else 0)
    assert (PROFILE in urls) == (denial == "request_budget")
    assert result.exploration.stop_reason == ("policy_blocked" if denial == "robots" else "budget_exhausted")


@pytest.mark.parametrize(("active", "expected"), [(90, "page_time"), (6, "active_time"), (90, "captured")])
def test_replay_shares_active_deadlines_without_spending_request_or_page_budget(active, expected):
    clock = _EXPLORER["Clock"]()

    def http_main():
        clock.wait(4)
        return shell("about")

    def renderer(_):
        clock.wait(2 if expected == "captured" else 7)
        return synthetic("<p>Visible organization statement</p>")

    approved = _EXPLORER["approval"]()
    request = _EXPLORER["request"](approved, ExplorationPurpose.ORGANIZATION_CONTEXT)
    network = _EXPLORER["Network"](clock, _ST3["_RESPONSE"], {MAIN: http_main}, _EXPLORER["robots"]())
    session = ExplorationSession(approved, network=network, clock=clock, wall_clock=clock.utc, wait=clock.wait,
                                 limits=Limits(max_pages=1, active_seconds=active), synthetic_renderer=renderer)
    static = session.run(request)
    clock.wait(500)
    assert session.attempt_synthetic_render(request, "organization", static.snapshots[0].snapshot_id)
    assert not session.attempt_synthetic_render(request, "organization", static.snapshots[0].snapshot_id)
    attempt, = session.render_attempts
    assert attempt.outcome == expected
    assert session.usage.http_requests == len(network.urls) == 2
    assert session.usage.pages == session.usage.documents == 1
    assert session.usage.snapshots == (2 if expected == "captured" else 1)
    assert session.usage.active_seconds < 20


def test_frontier_hiding_a_source_removes_both_representations_from_profiling():
    state, _, _ = _ST3["fixture"]({MAIN: card()})
    _ST3["acquire"](state)
    parent, = state.exploration.documents.sources.values()
    dom = _register(state, parent, synthetic(card()))
    assert dom.snapshot_id in state._pages()
    # Refresh the same restriction set used by Explorer after discovering a private route.
    state.exploration._frontier.hidden_sources.add(parent.snapshot.source_id)
    request = state.request()
    assert request.sources == [] and request.snapshots == []
    assert state._pages() == {}
    response = run_profiling_v03(request, state=state)
    response.validate_against(request)
    assert response.context.evidence == [] and response.candidate_offer is None


def test_organization_dom_loses_attribution_when_http_inheritance_path_is_hidden():
    research = MAIN + "research"
    state, _, clock = _ST4["setup"]({
        MAIN: '<h1>Welcome</h1><nav><a href="about">About</a></nav>',
        ABOUT: '<h1>About</h1><nav><a href="research">Research</a></nav>',
        research: '<h1>Research</h1>',
    })
    _ST3["drive"](state, clock)
    records = {record.snapshot.final_url: record for record in state.exploration.documents.sources.values()}
    dom = _register(state, records[research], synthetic('<h1>Research</h1><p>Our lab studies compact indexing.</p>'))
    before = run_profiling_v03(state.request(), state=state)
    claim, = before.context.claims
    assert claim.content.value == "compact indexing"
    assert any(evidence.snapshot_id == dom.snapshot_id for evidence in before.context.evidence)

    state.exploration._frontier.hidden_sources.add(records[ABOUT].snapshot.source_id)
    assert dom.snapshot_id in state.exploration.documents.snapshots
    after = run_profiling_v03(state.request(), state=state)
    assert after.context.claims == after.context.relations == after.context.evidence == []


def test_organization_dom_field_support_stays_within_its_intro_region():
    routes = {
        MAIN: '<h1>Welcome</h1><nav><a href="about">About</a></nav>',
        ABOUT: shell("about", "<h1>About</h1>"),
    }
    dom = synthetic(
        '<h1>About</h1><div class="intro"><div><p>Our lab studies dependable computing.</p></div>'
        '<div><p>Research field: fault tolerance</p></div></div>'
        '<div><p>Research field: textile systems</p></div>'
    )
    result, diagnostics, _ = run_site(routes, lambda parent: {ABOUT: dom}[parent.final_url])
    assert diagnostics.synthetic_render_attempts == diagnostics.synthetic_dom_adopted == 1
    claims = {claim.content.value: claim for claim in result.context.claims}
    assert set(claims) == {"dependable computing", "fault tolerance"}
    assert set(result.analysis.organization_context.claim_ids) == {claim.claim_id for claim in claims.values()}

    dom_ref, = [snapshot for snapshot in result.exploration.snapshots if snapshot.method == "rendered_dom"]
    evidence = {item.evidence_id: item for item in result.context.evidence}
    citations = [evidence[key] for key in claims["fault tolerance"].evidence_ids]
    assert {item.snapshot_id for item in citations} == {dom_ref.snapshot_id}
    assert {item.quote for item in citations} == {
        "About", "Our lab studies dependable computing.", "Research field: fault tolerance",
    }
    assert all("textile systems" not in item.quote for item in evidence.values())


def test_external_service_inputs_cannot_supply_synthetic_dom():
    service, wire, _ = setup(site())
    injected = {"synthetic_dom": {"html": "<h1>Injected Lab</h1>", "nodes": []}}
    subject = {**SUBJECT.model_dump(), **injected}
    with pytest.raises(SessionError, match="subject input"):
        service.start(subject, owner=OWNER, discover=False)
    state = service.start(SUBJECT, owner=OWNER, discover=False).state
    with pytest.raises(SessionError, match="reviewed laboratory"):
        service.approve(state.request_id, {"origin": "direct_url", "scope_url": MAIN, **injected},
                        owner=OWNER, revision=state.revision)
    assert not wire.urls


@pytest.mark.parametrize("terminal", ["cancelled", "expired", "completed"])
def test_terminal_session_releases_store_with_registered_dom(terminal):
    dom = synthetic('<main><h1>Alex Kim</h1><p>Raw capture marker</p></main>')
    service, _, clock = setup(site(), synthetic_renderer=lambda _: dom)
    started = service.start(SUBJECT, owner=OWNER, discover=False).state
    pending = drive(service, approve(service, started), clock)
    assert pending.phase == "awaiting_member_confirmation"
    assert any(snapshot.method == "rendered_dom" for snapshot in pending.exploration.snapshots)
    store = ref(service._sessions[pending.request_id].profiling.exploration.documents)
    assert store() is not None
    if terminal == "cancelled":
        service.cancel(pending.request_id, owner=OWNER, revision=pending.revision)
    elif terminal == "expired":
        clock.wait(901)
        assert service.expire_due() == 1
    else:
        drive(service, respond(service, pending, "confirm"), clock)
    state = service.get_state(pending.request_id, owner=OWNER).state
    assert state.phase == terminal and store() is None
    assert "Raw capture marker" not in state.model_dump_json()


def test_dom_may_supply_verified_lab_title_on_the_approved_main():
    observed, diagnostics, _ = run_site(
        {MAIN: shell("app")},
        lambda _: synthetic("<main><h1>Example Lab</h1></main>"),
    )
    assert diagnostics.synthetic_render_attempts == diagnostics.synthetic_dom_adopted == 1
    assert [claim.content.value for claim in observed.context.claims] == ["Example Lab"]
    assert [entity.label for entity in observed.context.entities if entity.entity_id == observed.approval.laboratory_id
            ] == ["Example Lab"]

"""ST3's real contracts and Explorer, with synthetic HTML and no external I/O."""

from copy import deepcopy
from pathlib import Path
from runpy import run_path

import pytest

from dfsa.contracts.v03 import ConfirmationRequest, ConfirmationResponse, ExplorationPurpose, SubjectInput
from dfsa.modules.explorer.runner_v03 import ExplorationSession, Limits
from dfsa.modules.profiling.pipeline_v03 import ProfilingState, advance_profiling_v03, run_profiling_v03

_MODULES = Path(__file__).parents[1] / "modules"
_EXPLORER = run_path(str(_MODULES / "explorer" / "test_exploration_v03.py"))
_RESPONSE = run_path(str(_MODULES / "conftest.py"))["FakeResponse"]
MAIN = _EXPLORER["MAIN"]
PEOPLE = MAIN + "people"
PROFILE = PEOPLE + "/alex"
SUBJECT = _EXPLORER["SUBJECT"]
EMAIL = "Alex+lab@example.org"
ROOT = '<title>Example Lab</title><a href="people">People</a>'
ROSTER = '<h1>People</h1><section><h2>Alex Kim</h2><p>PhD student</p>{}</section>'


@pytest.fixture(autouse=True)
def forbid_external_io(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("ST3 fixtures must not send external requests")
    monkeypatch.setattr("socket.getaddrinfo", forbidden)
    monkeypatch.setattr("socket.create_connection", forbidden)
    monkeypatch.setattr("httpx.Client.send", forbidden)
    monkeypatch.setattr("httpx.AsyncClient.send", forbidden)


def fixture(routes=None, *, limits=Limits(), rules=None):
    if routes is None:
        routes = {MAIN: ROSTER.format("")}
    clock = _EXPLORER["Clock"]()
    network = _EXPLORER["Network"](clock, _RESPONSE, routes, rules or _EXPLORER["robots"]())
    approved = _EXPLORER["approval"]()
    session = ExplorationSession(approved, subject=SUBJECT, limits=limits, network=network,
                                 clock=clock, wait=clock.wait, wall_clock=clock.utc)
    subject_input = SubjectInput(name=SUBJECT.name, organization=SUBJECT.organization, email=EMAIL)
    state = ProfilingState(subject_input, SUBJECT, approved, exploration=session)
    return state, network, clock


def acquire(state, purpose=ExplorationPurpose.MEMBERSHIP, **kwargs):
    return state.exploration.run(state.exploration_request(purpose), **kwargs)


def publish(state, revision=4):
    response = run_profiling_v03(state.request(), state=state)
    offer = response.candidate_offer
    assert offer is not None
    published = ConfirmationRequest(revision=revision, **offer.model_dump())
    state.record_publication(response, published)
    return response, published


def reply(published, action="confirm", candidate_id=None):
    return ConfirmationResponse(schema_version="v0.3", request_id=published.request_id,
                                revision=published.revision, action=action,
                                candidate_id=None if action == "defer" else (
                                    candidate_id or published.candidates[0].candidate_id))


def test_confirm_preserves_full_published_evidence_and_no_network():
    state, network, _ = fixture()
    acquire(state)
    pending, published = publish(state)
    request = state.request(reply(published))
    sent = network.urls[:]
    verified = run_profiling_v03(request, state=state)
    verified.validate_against(request)
    assert network.urls == sent
    assert verified.context.membership.method.value == "user_confirmed"
    assert verified.context.membership.evidence_ids == pending.context.membership.evidence_ids
    evidence = {item.evidence_id: item for item in verified.context.evidence}
    assert all(evidence[item.evidence_id] == item for item in published.evidence)
    assert verified.context.relations[0].kind == "MEMBER_OF"
    assert verified.context.claims == []
    assert EMAIL not in request.model_dump_json()


def test_forged_server_offer_is_rejected_even_if_contract_valid():
    state, _, _ = fixture()
    acquire(state)
    _, published = publish(state)
    request = state.request(reply(published))
    data = deepcopy(request.model_dump())
    for key in ("candidate_offer", "confirmation_offer"):
        data[key]["candidates"][0]["label"] = "Fabricated display name"
    forged = type(request).model_validate(data)
    with pytest.raises(ValueError, match="posted|publication"):
        run_profiling_v03(forged, state=state)


@pytest.mark.parametrize("change", [{"revision": 3}, {"request_id": "other"}, {"candidate_id": "unposted"}])
def test_wrong_revision_request_or_candidate_never_resumes(change):
    state, _, _ = fixture()
    acquire(state)
    _, published = publish(state)
    with pytest.raises(ValueError):
        state.request(reply(published).model_copy(update=change))


def test_defer_preserves_and_reject_cannot_offer_the_same_candidate_again():
    state, _, _ = fixture()
    acquire(state)
    pending, published = publish(state)
    deferred = run_profiling_v03(state.request(reply(published, "defer")), state=state)
    assert deferred.candidate_offer == pending.candidate_offer
    rejected = run_profiling_v03(state.request(reply(published, "reject")), state=state)
    assert rejected.context.membership.status.value == "unverified"
    reevaluated = run_profiling_v03(state.request(), state=state)
    assert reevaluated.candidate_offer is None
    assert reevaluated.context.membership.method is None


def test_unpublished_or_stale_response_cannot_record_publication():
    state, _, _ = fixture()
    acquire(state)
    pending, published = publish(state)
    forged = published.model_copy(update={"revision": 2})
    with pytest.raises(ValueError):
        state.record_publication(pending, forged)


def drive(state, clock):
    for _ in range(15):
        step = advance_profiling_v03(state)
        if step.response is not None:
            return step.response
        if step.retry_after_seconds is not None:
            clock.wait(step.retry_after_seconds)
    pytest.fail("ST3 traversal made no terminal progress")


@pytest.mark.parametrize("profile_contact", [True, False])
def test_adaptive_search_checks_observed_profile_before_asking(profile_contact):
    bio = "<h1>Alex Kim</h1><section><h2>Biography</h2><p>I work on systems.</p></section>"
    if profile_contact:
        bio += f'<a href="mailto:{EMAIL}">Email</a>'
    state, network, clock = fixture({
        MAIN: ROOT + '<a href="about">About</a>',
        PEOPLE: ROSTER.format('<a href="people/alex">Profile</a>'),
        PROFILE: bio,
        MAIN + "about": {"body": b"", "code": 404},
    })
    first = advance_profiling_v03(state)
    assert first.response is None
    second = advance_profiling_v03(state)
    assert second.response is None
    assert PROFILE not in network.urls
    response = drive(state, clock)
    assert PROFILE in network.urls
    assert state.exploration.usage.http_requests == len(network.urls)
    if profile_contact:
        assert network.urls[-2:] == [PROFILE, MAIN + "about"]
        assert len(network.urls) == 5
        assert response.candidate_offer is None
        assert response.context.membership.method.value == "web_exact_email"
    else:
        assert MAIN + "about" not in network.urls
        assert len(network.urls) == 4
        assert response.context.membership.status.value == "needs_confirmation"


def test_linked_email_free_profile_keeps_personal_sections_after_confirmation():
    profile = """<main><h1>Alex Kim</h1>
    <section><h2>Biography</h2><p>I work on systems.</p></section>
    <section><h2>Research Interests</h2><p>Programming languages.</p></section>
    <section><h2>Experience</h2><p>Worked on runtime tooling.</p></section>
    <section><h2>Lab Research</h2><p>Institution-only project.</p></section>
    <section class="person-card"><h2>Bob Park</h2><p>bob@example.org</p></section>
    <footer><p>Lab contact.</p></footer></main>"""
    state, network, clock = fixture({MAIN: ROOT, PEOPLE: ROSTER.format('<a href="people/alex">Profile</a>'),
                                     PROFILE: profile})
    pending = drive(state, clock)
    posted = ConfirmationRequest(revision=1, **pending.candidate_offer.model_dump())
    state.record_publication(pending, posted)
    before = network.urls[:]
    deferred = advance_profiling_v03(state, reply=reply(posted, "defer"))
    assert deferred.response.candidate_offer == pending.candidate_offer
    assert network.urls == before
    verified = advance_profiling_v03(state, reply=reply(posted)).response
    assert verified.context.membership.method.value == "user_confirmed"
    assert "bob@" not in verified.model_dump_json()
    from dfsa.modules.profiling._evidence_v03 import SnapshotEvidence

    page = next(SnapshotEvidence(item.snapshot) for item in state.exploration.documents.snapshots.values()
                if item.snapshot.final_url == PROFILE)
    ownerships = state.owned_regions()
    cases = {"I work on systems.": True, "Programming languages.": True, "Worked on runtime tooling.": True,
             "Institution-only project.": False, "bob@example.org": False, "Lab contact.": False}
    for index, text in enumerate(page.document.texts):
        if text.raw_text in cases:
            assert any(state.check_region_evidence(key, page.text(index)) for key in ownerships) == cases.pop(text.raw_text)
    assert not cases


def test_robots_denial_and_exhausted_budget_never_force_the_profile():
    for limits, rules in ((Limits(max_requests=3), None),
                          (Limits(), _EXPLORER["robots"]("User-agent: DFSA\nDisallow: /group/people/alex\n"))):
        state, network, clock = fixture({MAIN: ROOT, PEOPLE: ROSTER.format('<a href="people/alex">Profile</a>')},
                                         limits=limits, rules=rules)
        response = drive(state, clock)
        assert response.candidate_offer is not None
        assert PROFILE not in network.urls
        assert len(network.urls) == 3


def test_normalization_only_and_unsupported_mailto_are_not_confirmation_bypasses():
    state, _, clock = fixture({MAIN: ROOT, PEOPLE: ROSTER.format('<a href="people/alex">Profile</a>'),
                              PROFILE: '<h1>Alex Kim</h1><a href="mailto:other%40example.org?subject=hi">Email</a>'})
    response = drive(state, clock)
    assert response.context.membership.status.value == "conflict"
    assert response.candidate_offer is None
    assert "other%40" not in response.model_dump_json()



@pytest.mark.parametrize("action", ["confirm", "reject"])
def test_later_independent_route_allows_new_exact_evidence_without_rewriting_history(action):
    parent, shortcut = MAIN + "parent", MAIN + "shortcut"
    state, network, clock = fixture({
        MAIN: '<a href="parent">About</a><a href="shortcut">Research</a>',
        parent: '<a href="people">People</a>',
        PEOPLE: ROSTER.format('<a href="people/alex">Profile</a>'),
        shortcut: _EXPLORER["redirect"](PEOPLE),
        PROFILE: f'<h1>Alex Kim</h1><p>{EMAIL}</p>',
    }, limits=Limits(max_depth=2))
    pending = drive(state, clock)
    assert pending.candidate_offer is not None and PROFILE not in network.urls
    posted = ConfirmationRequest(revision=1, **pending.candidate_offer.model_dump())
    state.record_publication(pending, posted)
    resume = run_profiling_v03(state.request(reply(posted, action)), state=state)
    if action == "confirm":
        assert resume.context.membership.method.value == "user_confirmed"
    else:
        assert resume.context.membership.status.value == "unverified"
    acquire(state, ExplorationPurpose.ORGANIZATION_CONTEXT)
    result = drive(state, clock)
    assert network.urls.count(PROFILE) == 1
    assert result.context.membership.method.value == (
        "user_confirmed" if action == "confirm" else "web_exact_email"
    )
    if action == "confirm":
        assert {item.evidence_id for item in posted.evidence} <= set(result.context.membership.evidence_ids)
    assert EMAIL in {item.quote for item in result.context.evidence}


@pytest.mark.parametrize("already_confirmed", [False, True])
def test_later_discovery_cannot_reuse_hidden_confirmation_evidence(already_confirmed):
    about, bio, research = (MAIN + path for path in ("about", "bio", "research"))
    state, _, clock = fixture({
        MAIN: '<a href="about">About</a><a href="research">Research</a>',
        about: _EXPLORER["redirect"](bio),
        bio: ROSTER.format(""),
        research: '<div class="member-card"><h2>Jamie Lee</h2><a href="bio" title="Profile">About</a></div>',
    })
    pending = drive(state, clock)
    posted = ConfirmationRequest(revision=1, **pending.candidate_offer.model_dump())
    state.record_publication(pending, posted)
    if already_confirmed:
        assert run_profiling_v03(state.request(reply(posted)), state=state).context.ownerships
    acquire(state, ExplorationPurpose.ORGANIZATION_CONTEXT)
    current_ids = set(state.exploration.documents.snapshots)
    confirmation_ids = {item.snapshot_id for item in posted.evidence}
    assert current_ids.isdisjoint(confirmation_ids)
    request = state.request(None if already_confirmed else reply(posted))
    assert confirmation_ids <= {item.snapshot_id for item in request.snapshots}
    result = run_profiling_v03(request, state=state)
    assert result.context.membership.status.value == "unverified"
    assert result.context.ownerships == result.context.relations == result.context.evidence == []
    assert state.owned_regions() == {}


def test_latest_profile_contradiction_revokes_accepted_membership():
    parent, shortcut = MAIN + "parent", MAIN + "shortcut"
    state, _, clock = fixture({
        MAIN: '<a href="parent">About</a><a href="shortcut">Research</a>',
        parent: '<a href="people">People</a>',
        PEOPLE: ROSTER.format('<a href="people/alex">Profile</a>'),
        shortcut: _EXPLORER["redirect"](PEOPLE),
        PROFILE: '<h1>Alex Kim</h1><p>different@example.org</p>',
    }, limits=Limits(max_depth=2))
    pending = drive(state, clock)
    posted = ConfirmationRequest(revision=1, **pending.candidate_offer.model_dump())
    state.record_publication(pending, posted)
    accepted = run_profiling_v03(state.request(reply(posted)), state=state)
    assert accepted.context.membership.method.value == "user_confirmed"
    acquire(state, ExplorationPurpose.ORGANIZATION_CONTEXT)
    # In ST3 the verified member may now use Personal Context, on the same session.
    result = drive(state, clock)
    assert result.context.membership.status.value == "conflict"
    assert result.context.ownerships == result.context.relations == []
    assert result.candidate_offer is None
    assert "different@" not in result.model_dump_json()


def test_st2a_single_original_name_quote_is_required_for_suggestions():
    cases = (("Alex Kim", True), ("<span>Alex</span> <b>Kim</b>", False))
    for name, followed in cases:
        roster = ROSTER.replace("Alex Kim", name)
        state, network, clock = fixture({
            MAIN: ROOT,
            PEOPLE: roster.format('<a href="unclassified">Profile</a>'),
            MAIN + "unclassified": "<h1>Alex Kim</h1><p>Biography</p>",
        })
        for _ in range(15):
            step = advance_profiling_v03(state)
            if step.response is not None:
                break
            if step.retry_after_seconds is not None:
                clock.wait(step.retry_after_seconds)
        assert step.response.candidate_offer is not None
        assert (MAIN + "unclassified" in network.urls) == followed
        assert step.profile_link_context_unavailable is not followed


def test_publication_cannot_bypass_a_pending_useful_profile():
    state, _, _ = fixture({MAIN: ROOT, PEOPLE: ROSTER.format('<a href="people/alex">Profile</a>')})
    for _ in range(2):
        advance_profiling_v03(state)
    pending = run_profiling_v03(state.request(), state=state)
    published = ConfirmationRequest(revision=1, **pending.candidate_offer.model_dump())
    with pytest.raises(ValueError, match="relevant exploration"):
        state.record_publication(pending, published)


def test_mock_send_allow_list_is_separate_from_production_adapter():
    from dfsa.modules.profiling.pipeline_v03 import _resolve_membership

    state, _, _ = fixture({MAIN: ROSTER.format(
        f"<p>{EMAIL}</p>") + '<section><h2>Jamie Lee</h2><p>jamie@example.org</p></section>'})
    acquire(state)
    result = _resolve_membership(state.request(), state)
    assert result.context.membership.method.value == "web_exact_email"
    # This selection is test-only and tests the ST3 transition before ST4 enrichment.
    from dfsa.modules.profiling._evidence_v03 import contains_contact
    direct_ids = {item for region in result.context.ownerships for item in region.region_evidence_ids}
    snippets = [item.quote for item in result.context.evidence
                if item.evidence_id in direct_ids and not contains_contact(item.quote)]
    assert snippets == [SUBJECT.name]
    assert EMAIL not in " ".join(snippets) and "Jamie Lee" not in " ".join(snippets)



def test_pacing_wait_is_returned_without_repeated_navigation_attempts():
    state, network, clock = fixture(limits=Limits(page_seconds=1, request_interval=2))
    pending = advance_profiling_v03(state)
    assert pending.retry_after_seconds == 2
    attempts = state.exploration.attempts
    assert advance_profiling_v03(state).retry_after_seconds == 2
    assert state.exploration.attempts == attempts
    assert network.urls == [_EXPLORER["ROBOTS"]]
    clock.wait(2)
    assert drive(state, clock).candidate_offer is not None
    assert network.urls == [_EXPLORER["ROBOTS"], MAIN]


def test_rate_limit_does_not_start_another_purpose_or_send_again():
    state, network, clock = fixture({MAIN: ROOT, PEOPLE: {"body": b"", "code": 429}})
    result = drive(state, clock)
    assert result.context.membership.status.value == "unverified"
    previous = network.urls[:]
    assert advance_profiling_v03(state).response.context.membership.status.value == "unverified"
    assert network.urls == previous


def test_verified_card_does_not_own_profile_with_different_local_owner():
    state, _, clock = fixture({MAIN: ROOT, PEOPLE: ROSTER.format(
        f'<p>{EMAIL}</p><a href="people/alex">Profile</a>'),
        PROFILE: "<h1>Jamie Lee</h1><section><h2>Biography</h2><p>Jamie private context.</p></section>",
    })
    result = drive(state, clock)
    assert result.context.membership.method.value == "web_exact_email"
    assert len(result.context.ownerships) == 1
    assert all("Jamie" not in item.quote for item in result.context.evidence)
    region, = result.context.ownerships
    source = {snapshot.snapshot_id: snapshot.source_id for snapshot in state.request().snapshots}
    url = {item.source_id: item.final_url for item in state.request().sources}
    assert url[source[region.snapshot_id]] == PEOPLE


def test_new_route_to_an_old_exact_snapshot_does_not_override_rejection():
    from dfsa.modules.explorer.runner_v03 import LinkRef

    parent, shortcut, bio = (MAIN + path for path in ("parent", "shortcut", "bio"))
    state, network, clock = fixture({
        MAIN: '<a href="parent">About</a><a href="shortcut">Research</a><a href="bio">News</a>',
        parent: '<a href="people">People</a>',
        PEOPLE: ROSTER.format('<a href="bio">Profile</a>'),
        shortcut: _EXPLORER["redirect"](PEOPLE),
        bio: f"<h1>Alex Kim</h1><p>{EMAIL}</p>",
    }, limits=Limits(max_depth=2))
    advance_profiling_v03(state)
    main_id = state.exploration.main_snapshot_id()
    organization = state.exploration_request(ExplorationPurpose.ORGANIZATION_CONTEXT)
    state.exploration.advance(organization, preferred_links=(LinkRef(main_id, 2),), only_preferred=True)
    assert bio in network.urls
    pending = drive(state, clock)
    posted = ConfirmationRequest(revision=1, **pending.candidate_offer.model_dump())
    state.record_publication(pending, posted)
    rejected = run_profiling_v03(state.request(reply(posted, "reject")), state=state)
    assert rejected.context.membership.status.value == "unverified"
    state.exploration.advance(organization, preferred_links=(LinkRef(main_id, 1),), only_preferred=True)
    result = drive(state, clock)
    assert result.context.membership.status.value == "unverified"
    assert result.candidate_offer is None
    assert network.urls.count(bio) == 1


@pytest.mark.parametrize("roster", [
    f"<main><h1>People</h1><section><h2>Alumni</h2><section><h3>PhD Students</h3>"
    f"<article><h4>Alex Kim</h4><p>{EMAIL}</p></article></section></section></main>",
    f"<main><h1>People</h1><h2>Alumni</h2><h3>PhD Students</h3>"
    f"<article><h4>Alex Kim</h4><p>{EMAIL}</p></article></main>",
    f"<main><h1>People</h1><section><h2>Alumni</h2><section><h2>PhD Students</h2>"
    f"<article><h3>Alex Kim</h3><p>{EMAIL}</p></article></section></section></main>",
])
def test_blocker_f1_parent_alumni_scope_survives_subgroup_heading(roster):
    state, _, clock = fixture({MAIN: roster})
    response = drive(state, clock)
    assert response.context.membership.status.value == "unverified"
    assert response.candidate_offer is None
    assert response.context.ownerships == response.context.relations == []


def test_blocker_f1_alumni_sibling_and_another_employers_old_role_are_separate():
    state, _, clock = fixture({MAIN: '<h1>People</h1><h2>Alumni</h2><article><h3>Jamie Lee</h3></article>'
                               + ROSTER.replace('<h1>People</h1>', '<h2>Current Members</h2>').replace(
                                   '<h2>Alex Kim</h2>', '<h3>Alex Kim</h3>').format(
                                       f'<p>{EMAIL}</p><section><h4>Experience</h4>'
                                       '<p>Former intern at Sample Company.</p></section>')})
    response = drive(state, clock)
    assert response.context.membership.method.value == "web_exact_email"


@pytest.mark.parametrize(("history", "current", "expected"), [
    ("Former member of Example Lab.", None, "conflict"),
    ("Alex Kim was a member of Example Lab until 2020.", None, "conflict"),
    ("Former intern at Sample Company.", None, "verified"),
    ("I am a former member of Another Lab.", None, "verified"),
    ("Former member of Example Lab.", "Alex Kim is a member of Example Lab.", "conflict"),
    ("Former member of Example Lab (2018–2020).", "Alex Kim is a member of Example Lab since 2023.", "verified"),
    ("Former member of Example Lab (2018–2023).", "Alex Kim is a member of Example Lab since 2023.", "conflict"),
    ("Former member of Example Lab (2018–2020).", "Alex Kim is a member of Example Lab since 2099.", "conflict"),
])
def test_blocker_f1_linked_profile_scopes_membership_history(history, current, expected):
    statements = "".join(f"<p>{statement}</p>" for statement in (history, current) if statement is not None)
    profile = f"<main><h1>Alex Kim</h1>{statements}</main>"
    state, _, clock = fixture({MAIN: ROOT, PEOPLE: ROSTER.format(
        f'<p>{EMAIL}</p><a href="people/alex">Profile</a>'), PROFILE: profile})
    response = drive(state, clock)
    assert response.context.membership.status.value == expected
    assert response.candidate_offer is None
    if expected == "conflict":
        assert response.context.ownerships == response.context.relations == []


@pytest.mark.parametrize("body", [f"team<u>{EMAIL}</u>", f"<u>{EMAIL}</u>.au",
                                  f'<span title="x > y">{EMAIL}</span><u>.au</u>'])
def test_blocker_f2_only_the_complete_inline_address_can_match(body):
    state, _, clock = fixture({MAIN: ROSTER.format(f"<p>{body}</p>")})
    response = drive(state, clock)
    assert response.context.membership.status.value == "conflict"
    assert response.candidate_offer is None
    assert response.context.ownerships == response.context.relations == []


@pytest.mark.parametrize("html", [
    '<p><u>Alex+lab</u>&#64;<span class="domain">example.org</span>.</p>',
    '<p>Work <b>email</b>: <u>Alex+lab</u>&#64;example.org</p>',
])
def test_blocker_f2_complete_inline_address_uses_original_locators(html):
    from dfsa.modules.profiling._evidence_v03 import SnapshotEvidence, Span

    state, _, clock = fixture({MAIN: ROSTER.format(html)})
    response = drive(state, clock)
    assert response.context.membership.method.value == "web_exact_email"
    page = SnapshotEvidence(next(iter(state.exploration.documents.snapshots.values())).snapshot)
    evidence = [item for item in response.context.evidence if item.evidence_id in response.context.membership.evidence_ids]
    assert all(page.validate(Span.from_evidence(item)) for item in evidence)
    assert {"Alex+lab", "@"} <= {item.quote for item in evidence}
    assert not any(item.quote == EMAIL for item in evidence)


@pytest.mark.parametrize("html", ["<p>Alex+lab<br>@example.org</p>", "<p>Alex+lab</p><p>@example.org</p>"])
def test_blocker_f2_separate_display_lines_do_not_form_an_address(html):
    state, _, clock = fixture({MAIN: ROSTER.format(html)})
    response = drive(state, clock)
    assert response.context.membership.status.value == "needs_confirmation"


@pytest.mark.parametrize(("contact", "linked"), [
    ("<p>Work email: other@example.org</p>", False),
    ("<p>Work email: other@example.org</p>", True),
    ("<p>Academic email address: <u>other</u>&#64;example.org</p>", True),
])
def test_blocker_f3_attributed_work_email_mismatch_cannot_be_offered(contact, linked):
    routes = ({MAIN: ROOT, PEOPLE: ROSTER.format('<a href="people/alex">Profile</a>'),
               PROFILE: '<h1>Alex Kim</h1>' + contact} if linked else {MAIN: ROSTER.format(contact)})
    state, _, clock = fixture(routes)
    response = drive(state, clock)
    assert response.context.membership.status.value == "conflict"
    assert response.candidate_offer is None
    assert "other" not in response.model_dump_json()


def test_blocker_f3_personal_and_shared_contact_labels_are_distinct():
    shared = ('<p>Lab contact: <a href="mailto:service-desk@example.org">Email</a></p>'
              '<p>Jamie Lee\'s <b>work email</b>: <u>jamie</u>@example.org</p>'
              '<footer>office@example.org</footer>')
    for personal, expected in (("", "needs_confirmation"),
                               ("<p>Work email: other@example.org</p>", "conflict"),
                               (f"<p>Work email: other@example.org</p><p>Personal email: {EMAIL}</p>", "verified")):
        state, _, clock = fixture({MAIN: ROSTER.format(shared + personal)})
        response = drive(state, clock)
        assert response.context.membership.status.value == expected
        assert all(value not in response.model_dump_json() for value in ("jamie@", "office@", "other@", "service-desk@"))


@pytest.mark.parametrize(("profile_text", "confirm_first"), [
    ("Former member of Example Lab.", False),
    ("Former member of Example Lab.", True),
    ("Work email: other@example.org", False),
    ("Work email: other@example.org", True),
])
def test_blocker_f1_f3_current_counterevidence_limits_posted_and_confirmed_results(profile_text, confirm_first):
    parent, shortcut = MAIN + "parent", MAIN + "shortcut"
    state, network, clock = fixture({
        MAIN: '<title>Example Lab</title><a href="parent">About</a><a href="shortcut">Research</a>',
        parent: '<a href="people">People</a>', PEOPLE: ROSTER.format('<a href="people/alex">Profile</a>'),
        shortcut: _EXPLORER["redirect"](PEOPLE), PROFILE: f"<main><h1>Alex Kim</h1><p>{profile_text}</p></main>",
    }, limits=Limits(max_depth=2))
    pending = drive(state, clock)
    posted = ConfirmationRequest(revision=1, **pending.candidate_offer.model_dump())
    state.record_publication(pending, posted)
    if confirm_first:
        assert run_profiling_v03(state.request(reply(posted)), state=state).context.membership.method.value == "user_confirmed"
    acquire(state, ExplorationPurpose.ORGANIZATION_CONTEXT)
    if not confirm_first:
        # The synthetic Explorer discovery occurred before Service consumed the reply.
        from dfsa.modules.explorer.runner_v03 import LinkRef
        from dfsa.modules.profiling._evidence_v03 import SnapshotEvidence

        record = next(item for item in state.exploration.documents.snapshots.values() if item.snapshot.final_url == PEOPLE)
        page = SnapshotEvidence(record.snapshot)
        anchor = next(page.text(i) for i, unit in enumerate(page.document.texts) if unit.raw_text == "Alex Kim")
        ref = LinkRef(record.snapshot.snapshot_id, 0)
        request = state.exploration_request(ExplorationPurpose.MEMBERSHIP)
        observation = state.exploration.inspect_link(request, ref, evidence=anchor.as_reference(record.snapshot.source_id))
        kwargs = {"context_links": (observation.suggestion,)} if observation.suggestion is not None else {}
        state.exploration.advance(request, max_candidates=1, preferred_links=(ref,), only_preferred=True, **kwargs)
        response = advance_profiling_v03(state, reply=reply(posted)).response
    else:
        response = drive(state, clock)
    assert PROFILE in network.urls
    assert response.context.membership.status.value == "conflict"
    assert response.context.ownerships == response.context.relations == []
    assert response.candidate_offer is None
    assert "other@" not in response.model_dump_json()


@pytest.mark.parametrize("institution", [
    '<section><h3>Publications of Example Lab</h3><p>Institution material.</p></section>',
    '<h3>Publications of Example Lab</h3><p>Institution material.</p>',
    '<section aria-label="Lab Projects"><p>Institution material.</p></section>',
    '<section><h3>Lab Projects</h3><p>Institution material.</p></section>',
    '<section aria-labelledby="shared-heading"><p id="shared-heading">Example Lab Research</p>'
    '<p>Institution material.</p></section>',
])
def test_blocker_f4_public_org_subtree_is_outside_current_personal_regions(institution):
    from dfsa.modules.profiling._evidence_v03 import SnapshotEvidence

    profile = ('<main><h1>Alex Kim</h1><section><h2>Biography</h2><p>Personal biography.</p>'
               f'{institution}</section><section><h2>Publications</h2><p>Personal publications.</p></section>'
               '<section><h2>Research</h2><p>Personal research.</p></section>'
               '<section><h2>Research Interests</h2><p>Personal interests.</p></section>'
               '<section><h2>Experience</h2><p>Personal experience.</p></section></main>')
    state, _, clock = fixture({MAIN: ROOT, PEOPLE: ROSTER.format(
        f'<p>{EMAIL}</p><a href="people/alex">Profile</a>'), PROFILE: profile})
    response = drive(state, clock)
    assert response.context.membership.method.value == "web_exact_email"
    page = next(SnapshotEvidence(item.snapshot) for item in state.exploration.documents.snapshots.values()
                if item.snapshot.final_url == PROFILE)
    owned = state.owned_regions()
    expected = {"Institution material.": False, "Personal biography.": True, "Personal publications.": True,
                "Personal interests.": True, "Personal experience.": True, "Personal research.": True}
    for i, unit in enumerate(page.document.texts):
        if unit.raw_text in expected:
            expected_included = expected.pop(unit.raw_text)
            assert any(region.snapshot_id == page.snapshot.snapshot_id and unit.block_id in region.blocks
                       for region in owned.values()) == expected_included
            assert any(state.check_region_evidence(key, page.text(i)) for key in owned) == expected_included
    assert not expected

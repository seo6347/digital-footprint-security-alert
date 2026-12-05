"""Offline v0.3 exploration through the real fetch, parser and public contract."""

from dataclasses import FrozenInstanceError, replace
from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
import socket
import ssl

import pytest

from dfsa._documents import SnapshotReference
from dfsa.contracts.v03 import (
    ExplorationPurpose as Purpose, ExplorationRequest, LaboratoryApproval, ProfilingRequest, Status, SubjectRef,
)
from dfsa.modules.explorer._state_v03 import DocumentStore
from dfsa.modules.explorer.provenance import check_snapshot_reference, make_http_snapshot
from dfsa.modules.explorer.runner_v03 import ContextLinkSuggestion, ExplorationSession, Limits, LinkRef

HOST = "https://lab.example.org"
MAIN = HOST + "/group/"
ROBOTS = HOST + "/robots.txt"
EPOCH = datetime(2026, 12, 3, 1, tzinfo=UTC)
SUBJECT = SubjectRef(subject_id="person", name="Alex Kim", organization="Example University")


class Clock:
    def __init__(self):
        self.value = 0

    def __call__(self):
        return self.value

    def wait(self, seconds):
        self.value += seconds

    def utc(self):
        return EPOCH + timedelta(seconds=self.value)


class Network:
    def __init__(self, clock, reply, routes, robots):
        self.clock = clock
        self.reply = reply
        self.routes = routes
        self.robots = robots
        self.preparations = []
        self.sent = []

    def request(self, url, *, deadline, headers, on_request):
        self.preparations.append(url)
        assert headers["User-Agent"] == "DFSA/0.3"
        assert self.clock() < deadline
        if url == ROBOTS:
            response = self.robots
        else:
            assert url in self.routes, f"Unexpected HTTPS hop: {url}"
            response = self.routes[url]
        if callable(response):
            response = response()
        on_request()
        self.sent.append((url, self.clock(), deadline))
        if isinstance(response, dict):
            return self.reply(**response)
        return self.reply(response.encode())

    @property
    def urls(self):
        return [url for url, _, _ in self.sent]


def redirect(url):
    return {"body": b"", "code": 302, "headers": {"Location": url}}


def robots(text="User-agent: DFSA\nAllow: /\n"):
    return {"body": text.encode(), "headers": {"Content-Type": "text/plain"}}


def approval(name="success"):
    path = Path(__file__).parents[2] / "fixtures" / "v03" / f"{name}.json"
    return LaboratoryApproval.model_validate(json.loads(path.read_text(encoding="utf-8"))["approval"])


def request(approved, purpose):
    return ExplorationRequest(schema_version="v0.3", request_id=approved.request_id, approval=approved, purpose=purpose)


def cite_text(record, quote):
    document = record.snapshot.document
    index, unit = next((i, item) for i, item in enumerate(document.texts) if item.raw_text == quote)
    return SnapshotReference(record.snapshot.snapshot_id, document.source_id, unit.block_id, index,
                             unit.start, unit.end, unit.raw_text)


@pytest.fixture
def setup(response_factory):
    def make(routes, *, limits=Limits(), rules=None, approved=None, subject=SUBJECT, clock=None):
        clock = clock or Clock()
        network = Network(clock, response_factory, routes, rules if rules is not None else robots())
        approved = approved or approval()
        session = ExplorationSession(
            approved, subject=subject, limits=limits, network=network,
            clock=clock, wait=clock.wait, wall_clock=clock.utc,
        )
        return session, network, clock, approved
    return make


def test_phased_exploration_keeps_frontier_budget_and_provenance(setup):
    people, profile, news, project, research = (MAIN + path for path in ("people", "people/alex", "news", "project", "work"))
    session, network, clock, approved = setup({
        MAIN: '<nav><a href="news">News</a><a href="project">Research Projects</a><a href="people">Meet the Team</a>'
              '<a href="work" title="Our Research">What we do</a><a href="https://outside.example.org">About</a></nav>',
        people: '<h1>People</h1><div class="member-card"><h2>Alex Kim</h2><a href="people/alex">Profile</a></div>'
                '<div class="member-card"><h2>Jamie Lee</h2><a href="people/jamie">Profile</a></div>',
        profile: '<p>Research &amp; teaching</p>',
        project: '<h1>Projects</h1><p>Laboratory projects</p>',
        news: '<h1>News</h1><article>Alex Kim joined. <a href="join">Read more</a></article>',
        MAIN + "join": '<p>Alex Kim joined the laboratory</p>',
        research: "<p>Official research topics</p>",
    })
    membership = request(approved, Purpose.MEMBERSHIP)
    progress = session.advance(membership)
    assert progress.report is None and progress.purpose_pending and progress.other_purposes_pending
    assert network.urls == [ROBOTS, MAIN, people]
    first = session.documents.metadata()
    clock.wait(600)
    personal = session.run(request(approved, Purpose.PERSONAL_CONTEXT))
    final = session.run(request(approved, Purpose.ORGANIZATION_CONTEXT))
    assert final.status == Status.SUCCESS
    assert final.budget.requests_used == len(network.urls)
    assert personal.budget.requests_used < final.budget.requests_used
    assert network.urls == [ROBOTS, MAIN, people, profile, project, news, MAIN + "join", research]
    assert final.sources[:2] == first[0] and final.snapshots[:2] == first[1]
    assert final.snapshots[2].captured_at >= EPOCH + timedelta(seconds=600)
    assert session.usage.active_seconds < 10
    assert session.usage.unique_urls == len(network.urls)
    assert session.usage.reused_documents >= 2
    assert sum(item.http_requests for item in session.usage.purposes) == len(network.urls)
    assert session.usage.purposes[0].stop_reason is None
    record = session.documents.snapshots[final.snapshots[2].snapshot_id]
    document = record.snapshot.document
    index = next(i for i, unit in enumerate(document.texts) if unit.raw_text == "&")
    unit = document.texts[index]
    assert record.verified.check_text(SnapshotReference(
        record.snapshot.snapshot_id, document.source_id, unit.block_id, index, unit.start, unit.end, "&",
    ))
    final.validate_against(approved)
    ProfilingRequest(
        schema_version="v0.3", request_id=approved.request_id, subject=SUBJECT,
        approval=approved, sources=final.sources, snapshots=final.snapshots,
    )


def test_approved_redirect_without_observation_and_convergence(setup):
    home, a, b, shared = (MAIN + path for path in ("canonical-home", "about", "news", "overview"))
    session, network, _, approved = setup({
        MAIN: redirect(home),
        home: '<a href="about">About</a><a href="news">News</a>',
        a: redirect(shared), b: redirect(shared), shared: "<p>Laboratory information</p>",
    })
    report = session.run(request(approved, Purpose.ORGANIZATION_CONTEXT))
    assert report.stop_reason == "frontier_exhausted"
    assert network.urls == [ROBOTS, MAIN, home, a, shared, b]
    assert [source.final_url for source in report.sources] == [home, shared]
    assert session.usage.pages == 3
    assert session.usage.duplicates_avoided >= 1
    assert session.run(request(approved, Purpose.ORGANIZATION_CONTEXT)).snapshots == report.snapshots
    assert network.urls.count(shared) == 1


@pytest.mark.parametrize("destination", [
    "/groups/other", "/group/people/jamie", "/group/page?member=jamie",
    "https://elsewhere.example.org/group/a", "https://lab.example.org./group/a",
    "http://lab.example.org/group/a", "/group/forbidden",
])
def test_redirect_hops_stay_in_scope_and_respect_robots_and_personal_routes(setup, destination):
    session, network, _, approved = setup(
        {MAIN: redirect(destination)}, rules=robots("User-agent: DFSA\nDisallow: /group/forbidden\n"),
    )
    report = session.run(request(approved, Purpose.ORGANIZATION_CONTEXT))
    assert report.status == Status.LIMITED and report.stop_reason == "policy_blocked"
    assert network.urls == [ROBOTS, MAIN]
    assert report.errors == [] and report.sources == []


def test_unrelated_person_observed_in_card_is_blocked_in_redirect(setup):
    session, network, _, approved = setup({
        MAIN: '<a href="about">About</a><div class="member-card"><h2>Jamie Lee</h2><a href="opaque">Website</a></div>',
        MAIN + "about": redirect(MAIN + "opaque"),
    })
    result = session.run(request(approved, Purpose.ORGANIZATION_CONTEXT))
    assert result.stop_reason == "policy_blocked" and len(result.sources) == 1
    assert network.urls == [ROBOTS, MAIN, MAIN + "about"]


def test_robots_redirect_never_leaves_control_resource(setup):
    session, network, _, approved = setup({MAIN: "<p>main</p>"}, rules=redirect(MAIN))
    result = session.run(request(approved, Purpose.MEMBERSHIP))
    assert result.stop_reason == "policy_blocked"
    assert network.urls == [ROBOTS]
    assert session.usage.pages == 0


def test_shared_limit_stops_before_an_extra_redirect_hop(setup):
    session, network, _, approved = setup(
        {MAIN: '<a href="other">Research</a>', MAIN + "other": redirect(MAIN + "landing")},
        limits=Limits(max_requests=3),
    )
    first = session.run(request(approved, Purpose.MEMBERSHIP))
    final = session.run(request(approved, Purpose.ORGANIZATION_CONTEXT))
    assert first.budget.requests_used == 2
    assert final.budget.requests_used == 3 and final.stop_reason == "budget_exhausted"
    assert network.urls == [ROBOTS, MAIN, MAIN + "other"]
    assert final.snapshots == first.snapshots and final.errors == []


@pytest.mark.parametrize("error,code", [(socket.gaierror("raw"), "dns_error"), (ssl.SSLError("raw"), "tls_error")])
def test_setup_failure_uses_active_time_before_http_send(setup, error, code):
    clock = Clock()

    def fails():
        clock.wait(2)
        raise error

    session, network, _, approved = setup({MAIN: fails}, clock=clock)
    result = session.run(request(approved, Purpose.MEMBERSHIP))
    assert result.status == Status.FAILED and result.stop_reason == "technical_failure"
    assert result.budget.requests_used == 1
    assert network.preparations == [ROBOTS, MAIN]
    assert session.usage.pages == 0 and session.usage.active_seconds == 3
    assert session.attempts[0].hops == (MAIN,) and session.attempts[0].detail == code
    assert result.errors[0].code == code and result.errors[0].stage == "exploration"
    assert "raw" not in result.errors[0].message
    assert session.run(request(approved, Purpose.ORGANIZATION_CONTEXT)).errors == result.errors
    assert network.preparations == [ROBOTS, MAIN]


@pytest.mark.parametrize("limits,delay,expected", [
    (Limits(page_seconds=2), 1, [ROBOTS, MAIN]),
    (Limits(active_seconds=2), 1, [ROBOTS, MAIN]),
    (Limits(page_seconds=3), 3, [ROBOTS]),
])
def test_robots_spacing_and_deadlines_cover_redirect_chain(setup, limits, delay, expected):
    session, network, _, approved = setup(
        {MAIN: redirect(MAIN + "next")}, limits=limits, rules=robots(f"User-agent: DFSA\nCrawl-delay: {delay}\n"),
    )
    result = session.run(request(approved, Purpose.MEMBERSHIP))
    assert result.stop_reason == "budget_exhausted" and result.errors == []
    assert network.urls == expected
    if len(expected) == 2:
        assert network.sent[1][1] >= delay
        assert network.sent[0][2] == network.sent[1][2]


def test_larger_robots_interval_across_purpose_switch_and_active_clock(setup):
    session, network, clock, approved = setup(
        {MAIN: '<a href="r">Research</a>', MAIN + "r": "<p>research</p>"},
        rules=robots("User-agent: DFSA\nCrawl-delay: 2\n"),
    )
    session.run(request(approved, Purpose.MEMBERSHIP))
    assert [sent for _, sent, _ in network.sent] == [0, 2]
    clock.wait(300)
    session.run(request(approved, Purpose.ORGANIZATION_CONTEXT))
    assert [sent for _, sent, _ in network.sent] == [0, 2, 302]
    assert session.usage.active_seconds == 2


def test_total_active_time_is_not_refilled_after_confirmation_wait(setup):
    session, network, clock, approved = setup({
        MAIN: '<a href="people">People</a><a href="about">About</a>',
        MAIN + "people": "<p>People</p>",
        MAIN + "about": redirect(MAIN + "overview"),
    }, limits=Limits(active_seconds=2.5))
    before = session.advance(request(approved, Purpose.MEMBERSHIP))
    assert before.report is None and before.purpose_pending and before.other_purposes_pending
    _, snapshots = session.documents.metadata()
    assert session.usage.active_seconds == 2
    clock.wait(600)
    after = session.run(request(approved, Purpose.ORGANIZATION_CONTEXT))
    assert after.stop_reason == "budget_exhausted" and after.snapshots == snapshots
    assert network.urls == [ROBOTS, MAIN, MAIN + "people", MAIN + "about"]
    assert session.attempts[-1].detail == "request_interval"


def test_url_keys_merge_fragments_and_default_port_but_preserve_queries(setup):
    first, second = MAIN + "view?lang=ko", MAIN + "view?lang=en"
    session, network, _, approved = setup({
        MAIN: '<a href="view?lang=ko#one">Research</a>'
              '<a href="https://LAB.example.org:443/group/view?lang=ko#two">Research</a>'
              '<a href="view?lang=en">Research</a>',
        first: "<p>Same body</p>", second: "<p>Same body</p>",
    })
    result = session.run(request(approved, Purpose.ORGANIZATION_CONTEXT))
    assert network.urls == [ROBOTS, MAIN, first, second]
    assert [source.final_url for source in result.sources] == [MAIN, first, second]
    assert len({snapshot.snapshot_id for snapshot in result.snapshots}) == 3


def test_public_labels_do_not_authorize_personal_path_or_query(setup):
    shared = MAIN + "people/index.html"
    session, network, _, approved = setup({
        MAIN: '<a href="people/someone">About</a><a href="directory?profile=someone">News</a>'
              '<a href="people/index.html">People</a><a href="https://elsewhere.example.org/">Research</a>',
        shared: '<p>Public directory</p><a href="someone">Jamie Lee with Alex Kim</a>',
    })
    result = session.run(request(approved, Purpose.ORGANIZATION_CONTEXT))
    assert result.stop_reason == "frontier_exhausted" and result.errors == []
    assert session.run(request(approved, Purpose.PERSONAL_CONTEXT)).stop_reason == "frontier_exhausted"
    assert network.urls == [ROBOTS, MAIN, shared]


def test_organization_redirect_does_not_collect_known_personal_route(setup):
    session, network, _, approved = setup({
        MAIN: '<a href="people">People</a><a href="updates">News</a>',
        MAIN + "people": '<a href="opaque">Alex Kim</a>',
        MAIN + "updates": redirect(MAIN + "opaque"),
        MAIN + "opaque": "<p>Target profile</p>",
    })
    session.advance(request(approved, Purpose.MEMBERSHIP))
    result = session.run(request(approved, Purpose.ORGANIZATION_CONTEXT))
    assert result.stop_reason == "policy_blocked"
    assert network.urls == [ROBOTS, MAIN, MAIN + "people", MAIN + "updates"]
    result = session.run(request(approved, Purpose.PERSONAL_CONTEXT))
    assert result.stop_reason == "policy_blocked"
    assert network.urls[-1] == MAIN + "opaque"


def test_redirect_cycle_is_detected_without_an_extra_send(setup):
    second = MAIN + "home"
    session, network, _, approved = setup({MAIN: redirect(second), second: redirect(MAIN)})
    result = session.run(request(approved, Purpose.ORGANIZATION_CONTEXT))
    assert result.stop_reason == "technical_failure"
    assert result.errors[0].code == "redirect_limit"
    assert network.urls == [ROBOTS, MAIN, second]


def test_capture_is_not_registered_after_deadline(setup):
    clock = Clock()

    def expired():
        clock.wait(4)
        return "<p>late</p>"

    session, network, _, approved = setup({MAIN: expired}, clock=clock, limits=Limits(page_seconds=5))
    assert session.run(request(approved, Purpose.MEMBERSHIP)).stop_reason == "budget_exhausted"
    assert network.preparations == [ROBOTS, MAIN]
    assert session.documents.metadata() == ([], [])


def test_new_shorter_observed_path_reuses_document_and_unlocks_child(setup):
    people, students, details, research, topic = (MAIN + path for path in ("people", "students", "details", "research", "topic"))
    session, network, _, approved = setup({
        MAIN: '<a href="people">People</a><a href="research">Research</a>',
        people: '<a href="students">Members</a>',
        students: '<a href="details">About</a>',
        details: '<a href="topic">Research</a>',
        research: '<a href="details">About</a>',
        topic: "<p>Research topic</p>",
    })
    first = session.run(request(approved, Purpose.MEMBERSHIP))
    final = session.run(request(approved, Purpose.ORGANIZATION_CONTEXT))
    assert first.status == Status.SUCCESS
    assert final.status == Status.SUCCESS
    assert network.urls == [ROBOTS, MAIN, people, students, details, research, topic]
    assert final.snapshots[:len(first.snapshots)] == first.snapshots


@pytest.mark.parametrize("limits", [Limits(max_depth=0), Limits(max_pages=1)])
def test_purpose_change_cannot_reset_page_or_depth_limit(setup, limits):
    session, network, _, approved = setup(
        {MAIN: '<a href="p">People</a><a href="r">Research</a>'}, limits=limits,
    )
    for purpose in Purpose:
        result = session.run(request(approved, purpose))
        assert result.stop_reason == "budget_exhausted"
        assert result.budget.requests_used == 2
        assert len(result.snapshots) == 1
    assert network.urls == [ROBOTS, MAIN]


def test_body_cap_preserves_existing_sources_and_404_is_normal_absence(setup):
    session, network, _, approved = setup({
        MAIN: '<a href="too">About</a><a href="missing">News</a>',
        MAIN + "too": "x" * 101, MAIN + "missing": {"code": 404},
    }, limits=Limits(max_html_bytes=100))
    result = session.run(request(approved, Purpose.ORGANIZATION_CONTEXT))
    assert result.stop_reason == "budget_exhausted" and result.errors == []
    assert len(result.sources) == 1
    assert network.urls == [ROBOTS, MAIN, MAIN + "too", MAIN + "missing"]


def test_errors_keep_successful_document_and_cumulative_counts(setup):
    session, network, _, approved = setup({
        MAIN: '<a href="r">Research</a>', MAIN + "r": {"code": 503},
    })
    first = session.run(request(approved, Purpose.MEMBERSHIP))
    final = session.run(request(approved, Purpose.ORGANIZATION_CONTEXT))
    assert first.status == Status.SUCCESS and final.status == Status.PARTIAL_SUCCESS
    assert final.stop_reason == "technical_failure" and final.snapshots == first.snapshots
    assert [error.code for error in final.errors] == ["http_5xx"]
    assert final.budget.requests_used == len(network.urls) == 3


def test_exact_approval_path_and_future_approval_block_preflight(setup):
    payload = approval("direct_organization_only").model_dump()
    payload.update(scope_url=MAIN[:-1], main_url=MAIN[:-1], approved_at=EPOCH + timedelta(seconds=4))
    approved = LaboratoryApproval.model_validate(payload)
    session, network, clock, _ = setup({MAIN[:-1]: redirect(MAIN)}, approved=approved, subject=None)
    query = request(approved, Purpose.ORGANIZATION_CONTEXT)
    assert session.run(query).stop_reason == "policy_blocked"
    assert network.preparations == []
    clock.wait(4)
    assert session.run(query).stop_reason == "policy_blocked"
    assert network.urls == [ROBOTS, MAIN[:-1]]


def test_link_preference_distinguishes_links_in_same_block_and_checks_store(setup):
    routes = {
        MAIN: '<p><a href="one">Research</a><a href="two">Research</a></p>',
        MAIN + "one": "<p>One</p>", MAIN + "two": "<p>Two</p>",
    }
    session, network, _, approved = setup(routes)
    first = session.advance(request(approved, Purpose.MEMBERSHIP), max_candidates=1)
    assert first.report.status == Status.SUCCESS and first.other_purposes_pending
    snapshot_id = first.report.snapshots[0].snapshot_id
    first_link, second_link = (LinkRef(snapshot_id, index) for index in range(2))
    assert session.documents.link(first_link).block_id == session.documents.link(second_link).block_id
    assert session.documents.link(first_link).href != session.documents.link(second_link).href
    result = session.run(request(approved, Purpose.ORGANIZATION_CONTEXT), preferred_links=(second_link,))
    assert network.urls == [ROBOTS, MAIN, MAIN + "two", MAIN + "one"]
    with pytest.raises(TypeError):
        session.documents.snapshots[snapshot_id] = None
    with pytest.raises(FrozenInstanceError):
        session.documents.snapshots[snapshot_id].captured_at = EPOCH
    result.snapshots[0].captured_at = EPOCH - timedelta(days=1)
    assert session.documents.metadata()[1][0].captured_at >= EPOCH

    other, other_network, _, _ = setup(routes)
    with pytest.raises(ValueError, match="Unknown exploration link"):
        other.run(request(approved, Purpose.ORGANIZATION_CONTEXT), preferred_links=(second_link,))
    assert other_network.preparations == []
    with pytest.raises(ValueError, match="Unknown exploration link"):
        session.documents.link(replace(second_link, link_index=-1))


@pytest.mark.parametrize("change", [
    {"request_id": "other_request"}, {"laboratory_id": "other_lab"},
    {"approved_at": EPOCH + timedelta(minutes=1)},
])
def test_session_is_bound_to_one_approval(setup, change):
    session, network, _, approved = setup({MAIN: "<p>main</p>"})
    different = LaboratoryApproval.model_validate(approved.model_dump() | change)
    with pytest.raises(ValueError, match="bound approval"):
        session.run(request(different, Purpose.MEMBERSHIP))
    assert network.preparations == []


def test_private_card_classification_survives_public_label_and_redirect(setup):
    session, network, _, approved = setup({
        MAIN: '<a href="about">About</a><div class="member-card"><h2>Jamie Lee</h2>'
              '<a href="bio" title="Profile">About</a></div>',
        MAIN + "about": redirect(MAIN + "bio"),
        MAIN + "bio": "<p>Synthetic unrelated profile</p>",
    })
    report = session.run(request(approved, Purpose.ORGANIZATION_CONTEXT))
    assert report.stop_reason == "policy_blocked"
    assert network.urls == [ROBOTS, MAIN, MAIN + "about"]
    assert [source.final_url for source in report.sources] == [MAIN]


@pytest.mark.parametrize("field,changed", [
    ("html_text", None),
    ("title", "Changed fixture title"),
    ("metadata", ()),
])
def test_mutating_a_snapshot_lookup_does_not_change_stored_evidence(setup, field, changed):
    html = '<head><title>Original title</title><meta name="description" content="Fixture"></head><p>Original evidence</p>'
    if field == "html_text":
        changed = html + "<!-- changed fixture -->"
    session, _, _, approved = setup({MAIN: html})
    report = session.run(request(approved, Purpose.MEMBERSHIP))
    snapshot_id = report.snapshots[0].snapshot_id
    record = session.documents.snapshots[snapshot_id]
    document = record.snapshot.document
    evidence = cite_text(record, "Original evidence")
    assert record.verified.check_text(evidence)
    assert getattr(document, field) != changed
    vars(document)[field] = changed
    assert not record.verified.check_text(evidence)
    assert not check_snapshot_reference(record.snapshot, evidence, provenance_version="v0.3")
    original = session.documents.sources[document.source_id]
    assert original.snapshot.document.html_text == html and getattr(original.snapshot.document, field) != changed
    assert original.verified.check_text(evidence)


def test_first_page_stays_pending_until_robots_interval_is_met(setup):
    session, network, clock, approved = setup(
        {MAIN: "<p>Public lab overview</p>"}, rules=robots("User-agent: DFSA\nCrawl-delay: 10\n"),
    )
    membership = request(approved, Purpose.MEMBERSHIP)
    start = session.advance(membership)
    assert network.urls == [ROBOTS]
    assert start.retry_after_seconds == 10 and start.report.stop_reason == "budget_exhausted"
    attempts = len(session.attempts)
    clock.wait(4)
    repeated = session.advance(membership)
    assert repeated.purpose_pending and repeated.retry_after_seconds == 6
    assert network.urls == [ROBOTS] and session.usage.pages == 0
    assert len(session.attempts) == attempts
    clock.wait(8)
    resumed = session.advance(membership)
    assert start.purpose_pending and not resumed.purpose_pending
    assert network.urls == [ROBOTS, MAIN]
    assert resumed.report.budget.requests_used == 2
    assert len(resumed.report.sources) == session.usage.pages == 1
    assert resumed.retry_after_seconds is None and session.usage.active_seconds == 0


def test_exhausted_http_budget_reports_no_progress_for_any_purpose(setup):
    session, network, _, approved = setup(
        {MAIN: '<a href="p">People</a><a href="r">Research</a>'}, limits=Limits(max_requests=2),
    )
    for purpose in Purpose:
        progress = session.advance(request(approved, purpose), max_candidates=1)
        assert progress.report.stop_reason == "budget_exhausted"
        assert not progress.purpose_pending and not progress.other_purposes_pending
        assert progress.report.budget.requests_used == 2
    assert network.urls == [ROBOTS, MAIN]


def test_observed_profile_can_be_proposed_with_local_context(setup):
    session, network, _, approved = setup({
        MAIN: '<a href="people">People</a>',
        MAIN + "people": '<h1>People</h1><section><h2>Alex Kim</h2><a href="bio">Profile</a></section>',
        MAIN + "bio": "<p>Synthetic target profile</p>",
    })
    membership = request(approved, Purpose.MEMBERSHIP)
    initial = session.run(membership)
    snapshot_id = initial.snapshots[-1].snapshot_id
    record = session.documents.snapshots[snapshot_id]
    evidence = cite_text(record, "Alex Kim")
    link = LinkRef(snapshot_id, 0)
    assert initial.stop_reason == "frontier_exhausted"
    assert session.run(membership, preferred_links=(link,)).snapshots == initial.snapshots
    vars(session.documents.link(link))["href"] = "not-observed"
    proposal = ContextLinkSuggestion(link, evidence)
    resumed = session.run(membership, context_links=(proposal,))
    assert resumed.snapshots[:-1] == initial.snapshots
    assert resumed.budget.requests_used == initial.budget.requests_used + 1
    assert network.urls == [ROBOTS, MAIN, MAIN + "people", MAIN + "bio"]


@pytest.mark.parametrize("canonical", ["people/students.html", "people/students/index.html", "people/students/"])
def test_public_directory_redirect_accepts_only_local_canonical_forms(setup, canonical):
    directory = MAIN + "people/students"
    session, network, _, approved = setup({
        MAIN: '<a href="people/students">People</a>',
        directory: redirect(MAIN + canonical),
        MAIN + canonical: "<h1>People</h1><p>Public directory</p>",
    })
    report = session.run(request(approved, Purpose.MEMBERSHIP))
    assert report.stop_reason == "frontier_exhausted"
    assert network.urls == [ROBOTS, MAIN, directory, MAIN + canonical]
    assert report.sources[-1].final_url == MAIN + canonical


def test_private_route_stays_excluded_across_normalization_rediscovery_and_context(setup):
    about, people, target = (MAIN + path for path in ("about", "people", "people/alex"))
    session, network, _, approved = setup({
        MAIN: '<a href="about">About</a><a href="people">People</a>'
              '<div class="member-card"><h2>Jamie Lee</h2><a href="bio?view=a" title="Profile">About</a></div>',
        about: redirect(MAIN + "%62io?view=%61"),
        people: '<h1>People</h1><section><h2>Alex Kim</h2><a href="%62io?view=a">Profile</a></section>'
                '<div class="member-card"><h2>Alex Kim</h2><a href="people/alex">Profile</a></div>'
                '<a href="bio?view=%61">Research</a>',
        target: "<p>Target information</p>",
    })
    membership = request(approved, Purpose.MEMBERSHIP)
    initial = session.advance(membership)
    assert network.urls == [ROBOTS, MAIN, people]
    _, snapshots = session.documents.metadata()
    directory = session.documents.snapshots[snapshots[-1].snapshot_id]
    link = LinkRef(directory.snapshot.snapshot_id, 0)
    proposal = ContextLinkSuggestion(link, cite_text(directory, "Alex Kim"))
    assert initial.purpose_pending
    for purpose in (Purpose.MEMBERSHIP, Purpose.PERSONAL_CONTEXT):
        with pytest.raises(ValueError, match="approved exploration policy"):
            session.advance(request(approved, purpose), context_links=(proposal,))
        session.run(request(approved, purpose), preferred_links=(link,))
    session.run(request(approved, Purpose.ORGANIZATION_CONTEXT))
    assert network.urls == [ROBOTS, MAIN, people, target, about]


def test_late_private_classification_restricts_previously_acquired_aliases(setup):
    about, bio, research, news = (MAIN + path for path in ("about", "bio", "research", "news"))
    session, network, _, approved = setup({
        MAIN: '<a href="about">About</a><a href="research">Research</a><a href="news">News</a>',
        about: redirect(bio),
        bio: "<p>Previously unclassified document</p>",
        research: '<div class="member-card"><h2>Jamie Lee</h2>'
                  '<a href="%62io" title="Profile">About</a></div>',
        news: redirect(about),
    })
    initial = session.run(request(approved, Purpose.MEMBERSHIP))
    hidden = initial.snapshots[-1]
    assert initial.sources[-1].final_url == bio
    organization = session.run(request(approved, Purpose.ORGANIZATION_CONTEXT))
    assert organization.stop_reason == "policy_blocked"
    assert hidden not in organization.snapshots
    assert hidden.source_id not in session.documents.sources and hidden.snapshot_id not in session.documents.snapshots
    with pytest.raises(ValueError, match="Unknown exploration link"):
        session.documents.link(LinkRef(hidden.snapshot_id, 0))
    assert session.run(request(approved, Purpose.PERSONAL_CONTEXT)).snapshots == organization.snapshots
    assert network.urls == [ROBOTS, MAIN, about, bio, research, news]


@pytest.mark.parametrize("destination,unrelated", [
    ("people/students.html", True),
    ("people/students-jamie.html", False),
    ("/other/students.html", False),
])
def test_public_directory_redirect_does_not_override_destination_policy(setup, destination, unrelated):
    private_link = ('<div class="member-card"><h2>Jamie Lee</h2>'
                    '<a href="people/students.html" title="Profile">About</a></div>') if unrelated else ""
    session, network, _, approved = setup({
        MAIN: '<a href="people/students">People</a>' + private_link,
        MAIN + "people/students": redirect(destination),
    })
    result = session.run(request(approved, Purpose.MEMBERSHIP))
    assert result.stop_reason == "policy_blocked"
    assert network.urls == [ROBOTS, MAIN, MAIN + "people/students"]


def test_document_registration_and_link_reads_do_not_share_mutable_objects(setup):
    session, _, _, approved = setup({
        MAIN: '<p>Original <a href="about">About</a></p>', MAIN + "about": "<p>Lobby</p>",
    })
    report = session.run(request(approved, Purpose.MEMBERSHIP))
    document = session.documents.snapshots[report.snapshots[0].snapshot_id].snapshot.document
    snapshot = make_http_snapshot(document, provenance_version="v0.3")
    store = DocumentStore(set())
    captured_at = report.snapshots[0].captured_at
    store._register(snapshot, captured_at, check_deadline=lambda: None)
    link = LinkRef(snapshot.snapshot_id, 0)
    captured = store.snapshots[snapshot.snapshot_id]
    quote = cite_text(captured, "About")
    detached_link = store.link(link)
    vars(document)["html_text"] = "Modified input"
    vars(document.links[0])["href"] = "modified-input-link"
    vars(detached_link)["href"] = "modified-link-lookup"
    detached = captured.snapshot.document
    vars(detached.blocks[0])["tag"] = "strong"
    vars(detached.texts[quote.text_id])["raw_text"] = "Modified"
    vars(detached.links[0])["href"] = "modified-nested-link"

    assert not captured.verified.check_text(quote)
    assert store.link(link).href == "about"
    assert store.sources[document.source_id].verified.check_text(quote)
    assert store.metadata()[1][0].captured_at == captured_at
    with pytest.raises(ValueError, match="intact HTTP snapshot"):
        store._register(snapshot, captured_at, check_deadline=lambda: None)
    with pytest.raises(ValueError, match="intact HTTP snapshot"):
        store._register(make_http_snapshot(store.sources[document.source_id].snapshot.document),
                        captured_at, check_deadline=lambda: None)
    with pytest.raises(ValueError, match="already registered"):
        store._register(store.snapshots[snapshot.snapshot_id].snapshot, captured_at, check_deadline=lambda: None)


@pytest.mark.parametrize("case", ["fabricated_url", "foreign_snapshot", "invalid_index", "wrong_region", "tampered_quote"])
def test_context_suggestion_requires_original_link_and_local_evidence(setup, case):
    session, network, _, approved = setup({
        MAIN: '<h1>People</h1><section><h2>Alex Kim</h2><a href="bio">Profile</a></section>'
              '<section><a href="different">Profile</a></section>',
    })
    query = request(approved, Purpose.MEMBERSHIP)
    report = session.run(query)
    original = session.documents.snapshots[report.snapshots[0].snapshot_id]
    snapshot_id = original.snapshot.snapshot_id
    link = LinkRef(snapshot_id, 0)
    evidence = cite_text(original, "Alex Kim")
    if case == "fabricated_url":
        link = MAIN + "never-observed"
    elif case == "foreign_snapshot":
        other, _, _, _ = setup({MAIN: '<section><h2>Alex Kim</h2><a href="bio">Profile</a></section>'})
        foreign = other.run(query).snapshots[0].snapshot_id
        link = LinkRef(foreign, 0)
    elif case == "invalid_index":
        link = LinkRef(snapshot_id, 2)
    elif case == "wrong_region":
        link = LinkRef(snapshot_id, 1)
    else:
        vars(original.snapshot.document.texts[evidence.text_id])["raw_text"] = "A different quote"
        evidence = cite_text(original, "A different quote")
    with pytest.raises(ValueError):
        session.run(query, context_links=(ContextLinkSuggestion(link, evidence),))
    assert network.urls == [ROBOTS, MAIN]


@pytest.mark.parametrize("restriction", ["depth", "budget", "robots", "scope"])
def test_local_context_cannot_change_exploration_limits(setup, restriction):
    href = "https://outside.example.org/bio" if restriction == "scope" else "bio"
    limits = {"depth": Limits(max_depth=1), "budget": Limits(max_requests=3)}.get(restriction, Limits())
    rules = robots("User-agent: DFSA\nDisallow: /group/bio\n") if restriction == "robots" else None
    session, network, _, approved = setup({
        MAIN: '<a href="people">People</a>',
        MAIN + "people": f'<section><h2>Alex Kim</h2><a href="{href}">Profile</a></section>',
    }, limits=limits, rules=rules)
    query = request(approved, Purpose.MEMBERSHIP)
    initial = session.run(query)
    snapshot_id = initial.snapshots[-1].snapshot_id
    evidence = cite_text(session.documents.snapshots[snapshot_id], "Alex Kim")
    proposal = ContextLinkSuggestion(LinkRef(snapshot_id, 0), evidence)
    if restriction == "scope":
        with pytest.raises(ValueError, match="approved exploration policy"):
            session.advance(query, context_links=(proposal,))
    else:
        progress = session.advance(query, context_links=(proposal,))
        assert not progress.purpose_pending
        assert progress.report.snapshots == initial.snapshots
        assert progress.report.stop_reason == ("policy_blocked" if restriction == "robots" else "budget_exhausted")
    assert network.urls == [ROBOTS, MAIN, MAIN + "people"]


@pytest.mark.parametrize("mode", ["rate", "active_time", "pages", "http"])
def test_global_limits_clear_progress_after_a_purpose_switch(setup, mode):
    clock = Clock()

    def expire():
        clock.wait(2)
        return "<p>Late document</p>"

    limit = {"active_time": Limits(active_seconds=2), "pages": Limits(max_pages=1),
             "http": Limits(max_requests=1)}.get(mode, Limits())
    session, network, _, approved = setup({
        MAIN: '<a href="about">About</a><a href="research">Research</a>',
        MAIN + "about": {"code": 429} if mode == "rate" else expire,
    }, limits=limit, clock=clock)
    membership = session.advance(request(approved, Purpose.MEMBERSHIP))
    sent = network.urls[:]
    clock.wait(60)
    for purpose in Purpose:
        progress = session.advance(request(approved, purpose))
        assert not progress.purpose_pending and not progress.other_purposes_pending
        assert progress.retry_after_seconds is None
        assert progress.report.budget == membership.report.budget
    assert network.urls == sent


def test_pacing_resume_uses_the_last_shared_request_without_leaving_pending_work(setup):
    session, network, clock, approved = setup({
        MAIN: '<a href="people">People</a><a href="research">Research</a>',
    }, limits=Limits(max_requests=2), rules=robots("User-agent: DFSA\nCrawl-delay: 10\n"))
    membership = request(approved, Purpose.MEMBERSHIP)
    waiting = session.advance(membership)
    assert waiting.purpose_pending and waiting.other_purposes_pending and waiting.retry_after_seconds == 10
    clock.wait(12)
    resumed = session.advance(membership)
    assert resumed.report.budget.requests_used == 2 and resumed.report.stop_reason == "budget_exhausted"
    assert not resumed.purpose_pending and not resumed.other_purposes_pending and resumed.retry_after_seconds is None
    final = session.run(request(approved, Purpose.ORGANIZATION_CONTEXT))
    assert final.snapshots == resumed.report.snapshots and final.budget == resumed.report.budget
    assert network.urls == [ROBOTS, MAIN]


def test_late_exclusion_prevents_request_from_its_only_observed_route(setup):
    about, profile, research, child = (MAIN + part for part in ("about", "bio", "research", "followup"))
    session, network, _, approved = setup({
        MAIN: '<a href="about">About</a><a href="research">Research</a>',
        about: redirect(profile),
        profile: '<a href="followup">Research</a>',
        research: '<div class="member-card"><h2>Jamie Lee</h2><a href="bio" title="Profile">About</a></div>',
        child: "<p>Synthetic follow-up</p>",
    })
    initial = session.run(request(approved, Purpose.MEMBERSHIP))
    original_attempts = session.attempts
    organization = session.advance(request(approved, Purpose.ORGANIZATION_CONTEXT), max_candidates=1)
    assert not organization.purpose_pending and not organization.other_purposes_pending
    assert initial.budget.requests_used == 4
    assert organization.report.budget.requests_used == session.usage.http_requests == 5
    assert session.attempts[:len(original_attempts)] == original_attempts
    assert session.usage.pages == 3
    assert [source.final_url for source in organization.report.sources] == [MAIN, research]
    assert network.urls == [ROBOTS, MAIN, about, profile, research]


def test_late_exclusion_hides_acquired_descendants_and_revokes_their_context(setup):
    about, profile, activity, detail, research, news, personal = (
        MAIN + part for part in ("about", "bio", "activity", "detail", "research", "news", "people/candidate")
    )
    session, network, _, approved = setup({
        MAIN: '<a href="about">About</a><a href="research">Research</a><a href="news">News</a>',
        about: redirect(profile),
        profile: '<a href="activity">About</a>',
        activity: '<a href="detail">About</a>',
        detail: '<section><h2>Alex Kim</h2><a href="people/candidate">Profile</a></section>'
                '<a href="activity">About</a><a href="followup">Research</a>',
        research: '<div class="member-card"><h2>Jamie Lee</h2><a href="bio" title="Profile">About</a></div>',
        news: redirect(personal),
        personal: "<p>Synthetic contextual page</p>",
    }, limits=Limits(max_depth=4))
    membership = request(approved, Purpose.MEMBERSHIP)
    first = session.run(membership)
    detail_id = first.snapshots[-1].snapshot_id
    link = LinkRef(detail_id, 0)
    proposal = ContextLinkSuggestion(link, cite_text(session.documents.snapshots[detail_id], "Alex Kim"))
    personal_request = request(approved, Purpose.PERSONAL_CONTEXT)
    session.advance(personal_request, max_candidates=1, context_links=(proposal,))
    assert network.urls == [ROBOTS, MAIN, about, profile, activity, detail, personal]
    assert session.documents.link(link).href == "people/candidate"
    hidden = session.documents.metadata()[1][1:]
    past_attempts = session.attempts
    past_usage = session.usage

    session.advance(request(approved, Purpose.ORGANIZATION_CONTEXT), max_candidates=1)
    assert network.urls[-1] == research
    for snapshot in hidden:
        assert snapshot.source_id not in session.documents.sources
        assert snapshot.snapshot_id not in session.documents.snapshots
    with pytest.raises(ValueError, match="Unknown exploration link"):
        session.documents.link(link)
    with pytest.raises(ValueError, match="Unknown exploration link"):
        session.advance(personal_request, context_links=(proposal,))
    with pytest.raises(ValueError, match="Unknown exploration link"):
        session.advance(personal_request, preferred_links=(link,))

    final = session.run(personal_request)
    assert final.stop_reason == "policy_blocked"
    assert [source.final_url for source in final.sources] == [MAIN, research]
    assert network.urls == [ROBOTS, MAIN, about, profile, activity, detail, personal, research, news]
    assert final.budget.requests_used == past_usage.http_requests + 2
    assert session.usage.pages == past_usage.pages + 2
    assert session.usage.active_seconds > past_usage.active_seconds
    assert session.attempts[:len(past_attempts)] == past_attempts


@pytest.mark.parametrize("independent", ["before-exclusion", "after-exclusion"])
@pytest.mark.parametrize("acquired", [False, True])
def test_late_exclusion_keeps_or_restores_an_independent_route(setup, independent, acquired):
    about, profile, research, news, alias, shared = (
        MAIN + part for part in ("about", "bio", "research", "news", "shared-alias", "shared")
    )
    shared_link = '<a href="shared">Research</a>'
    main = '<a href="about">About</a><a href="research">Research</a><a href="news">News</a>'
    if independent == "before-exclusion":
        main += shared_link
    session, network, _, approved = setup({
        MAIN: main,
        about: redirect(profile),
        profile: f'<a href="shared-alias">{"About" if acquired else "Research"}</a>',
        research: '<div class="member-card"><h2>Jamie Lee</h2><a href="bio" title="Profile">About</a></div>',
        news: shared_link + '<a href="bio">Research</a>',
        alias: redirect(shared),
        shared: "<p>Synthetic shared research</p>",
    })
    first = session.run(request(approved, Purpose.MEMBERSHIP))
    old_snapshot = first.snapshots[-1] if acquired else None
    assert (shared in network.urls) == acquired

    organization = request(approved, Purpose.ORGANIZATION_CONTEXT)
    session.advance(organization, max_candidates=1)
    assert network.urls[-1] == research
    sources, _ = session.documents.metadata()
    assert (shared in [source.final_url for source in sources]) == (acquired and independent == "before-exclusion")
    final = session.run(organization)
    assert [source.final_url for source in final.sources].count(shared) == 1
    assert network.urls.count(shared) == 1
    assert network.urls.count(profile) == 1
    assert network.urls.count(alias) == int(acquired)
    if old_snapshot is not None:
        assert old_snapshot in final.snapshots


@pytest.mark.parametrize("acquired", [False, True])
def test_late_exclusion_recomputes_depth_from_the_remaining_route(setup, acquired):
    about, profile, research, branch, shared = (
        MAIN + part for part in ("about", "bio", "research", "branch", "shared")
    )
    session, network, _, approved = setup({
        MAIN: '<a href="about">About</a><a href="research">Research</a>',
        about: redirect(profile),
        profile: f'<a href="shared">{"About" if acquired else "Research"}</a>',
        research: '<div class="member-card"><h2>Jamie Lee</h2><a href="bio" title="Profile">About</a></div>'
                  '<a href="branch">About</a>',
        branch: '<a href="shared">Research</a>',
        shared: "<p>Synthetic shared research</p>",
    }, limits=Limits(max_depth=2))
    session.run(request(approved, Purpose.MEMBERSHIP))
    assert (shared in network.urls) == acquired

    progress = session.advance(request(approved, Purpose.ORGANIZATION_CONTEXT))
    assert not progress.purpose_pending and not progress.other_purposes_pending
    assert progress.report.stop_reason == "budget_exhausted"
    assert network.urls[-2:] == [research, branch]
    assert [source.final_url for source in progress.report.sources] == [MAIN, research, branch]
    assert network.urls.count(shared) == int(acquired)


def test_context_beyond_depth_cannot_use_a_shorter_observation_for_another_purpose(setup):
    people, bio = MAIN + "people", MAIN + "bio"
    session, network, _, approved = setup({
        MAIN: '<a href="bio">Research</a><a href="people">People</a>',
        people: '<section><h2>Alex Kim</h2><a href="bio">Profile</a></section>',
        bio: "<p>Synthetic profile candidate</p>",
    }, limits=Limits(max_depth=1))
    membership = request(approved, Purpose.MEMBERSHIP)
    initial = session.run(membership)
    snapshot_id = initial.snapshots[-1].snapshot_id
    record = session.documents.snapshots[snapshot_id]
    proposal = ContextLinkSuggestion(LinkRef(snapshot_id, 0), cite_text(record, "Alex Kim"))
    progress = session.advance(membership, context_links=(proposal,))
    assert not progress.purpose_pending and progress.other_purposes_pending
    assert progress.report.stop_reason == "budget_exhausted"
    assert network.urls == [ROBOTS, MAIN, people]


@pytest.mark.parametrize("variant", ["people/students/", "people/students.html", "people/students/index.html"])
@pytest.mark.parametrize("query", ["roster", "other"])
def test_directory_redirect_requires_same_query_on_each_canonical_variant(setup, variant, query):
    directory = MAIN + "people/students?view=roster"
    destination = MAIN + f"{variant}?view={query}"
    session, network, _, approved = setup({
        MAIN: '<a href="people/students?view=roster">People</a>',
        directory: redirect(destination),
        destination: "<h1>People</h1>",
    })
    report = session.run(request(approved, Purpose.MEMBERSHIP))
    if query == "roster":
        assert report.stop_reason == "frontier_exhausted"
        assert network.urls == [ROBOTS, MAIN, directory, destination]
    else:
        assert report.stop_reason == "policy_blocked"
        assert network.urls == [ROBOTS, MAIN, directory]


def test_changed_directory_query_can_use_an_independently_observed_public_route(setup):
    directory, destination = (MAIN + part for part in ("people/students?view=roster", "people/students/?view=other"))
    session, network, _, approved = setup({
        MAIN: '<a href="people/students?view=roster">People</a><a href="people/students/?view=other">People</a>',
        directory: redirect(destination),
        destination: "<h1>People</h1>",
    })
    assert session.run(request(approved, Purpose.MEMBERSHIP)).stop_reason == "frontier_exhausted"
    assert network.urls == [ROBOTS, MAIN, directory, destination]


def test_cached_directory_redirect_loses_its_only_independent_destination_evidence(setup):
    about, profile, directory, destination, projects, research = (
        MAIN + part for part in
        ("about", "bio", "people/students?view=roster", "people/students/?view=other", "projects", "research")
    )
    session, network, _, approved = setup({
        MAIN: '<a href="about">About</a><a href="research">Research</a><a href="projects">Projects</a>',
        about: redirect(profile),
        profile: '<a href="people/students/?view=other">People</a>',
        projects: '<a href="people/students?view=roster">People</a>',
        directory: redirect(destination),
        destination: "<h1>People</h1>",
        research: '<div class="member-card"><h2>Jamie Lee</h2><a href="bio" title="Profile">About</a></div>',
    })
    membership = request(approved, Purpose.MEMBERSHIP)
    session.advance(membership, max_candidates=2)
    personal = session.run(request(approved, Purpose.PERSONAL_CONTEXT))
    assert destination in [source.final_url for source in personal.sources]
    assert network.urls == [ROBOTS, MAIN, about, profile, projects, destination, directory]
    final = session.run(request(approved, Purpose.ORGANIZATION_CONTEXT))
    assert network.urls[-1] == research
    assert final.budget.requests_used == personal.budget.requests_used + 1
    assert [source.final_url for source in final.sources] == [MAIN, projects, research]


def test_canonical_directory_redirect_with_same_query_still_checks_robots(setup):
    directory = MAIN + "people/students?view=roster"
    session, network, _, approved = setup({
        MAIN: '<a href="people/students?view=roster">People</a>',
        directory: redirect(MAIN + "people/students.html?view=roster"),
    }, rules=robots("User-agent: DFSA\nDisallow: /group/people/students.html\n"))
    assert session.run(request(approved, Purpose.MEMBERSHIP)).stop_reason == "policy_blocked"
    assert network.urls == [ROBOTS, MAIN, directory]


def test_non_directory_public_redirect_can_change_query(setup):
    about, destination = (MAIN + part for part in ("about?view=short", "about/?view=full"))
    session, network, _, approved = setup({
        MAIN: '<a href="about?view=short">About</a>',
        about: redirect(destination),
        destination: "<p>Synthetic public overview</p>",
    })
    assert session.run(request(approved, Purpose.ORGANIZATION_CONTEXT)).stop_reason == "frontier_exhausted"
    assert network.urls == [ROBOTS, MAIN, about, destination]


@pytest.mark.parametrize("destination_label", ["About", "People"])
def test_multihop_redirect_uses_directory_context_of_the_current_query(setup, destination_label):
    directory = MAIN + "people/students?view=roster"
    destination = MAIN + "people/students/?view=other"
    endpoint = MAIN + "people/students.html?view=other"
    session, network, _, approved = setup({
        MAIN: '<a href="people/students?view=roster">People</a>'
              f'<a href="people/students/?view=other">{destination_label}</a>',
        directory: redirect(destination),
        destination: redirect(endpoint),
        endpoint: "<p>Synthetic shared page</p>",
    })
    report = session.run(request(approved, Purpose.MEMBERSHIP))
    allowed = destination_label == "People"
    assert network.urls == [ROBOTS, MAIN, directory, destination] + ([endpoint] if allowed else [])
    assert report.budget.requests_used == (5 if allowed else 4)
    assert session.usage.pages == 2
    assert report.stop_reason == ("frontier_exhausted" if allowed else "policy_blocked")


def test_multihop_redirect_retains_same_query_directory_context(setup):
    directory, slash, html, index = (
        MAIN + variant + "?view=roster"
        for variant in ("people/students", "people/students/", "people/students.html", "people/students/index.html")
    )
    session, network, _, approved = setup({
        MAIN: '<a href="people/students?view=roster">People</a>',
        directory: redirect(slash),
        slash: redirect(html),
        html: redirect(index),
        index: "<p>Synthetic shared page</p>",
    })
    membership = request(approved, Purpose.MEMBERSHIP)
    report = session.run(membership)
    expected = [ROBOTS, MAIN, directory, slash, html, index]
    assert network.urls == expected and report.budget.requests_used == len(expected)
    assert report.stop_reason == "frontier_exhausted" and report.sources[-1].final_url == index
    assert session.run(membership).snapshots == report.snapshots
    assert network.urls == expected


def test_multihop_redirect_cache_loses_the_new_query_directory_context(setup):
    about, profile, research = (MAIN + path for path in ("about", "bio", "research"))
    directory = MAIN + "people/students?view=roster"
    destination = MAIN + "people/students/?view=other"
    endpoint = MAIN + "people/students.html?view=other"
    session, network, _, approved = setup({
        MAIN: '<a href="about">About</a><a href="people/students?view=roster">People</a>'
              '<a href="people/students/?view=other">About</a><a href="research">Research</a>',
        about: redirect(profile),
        profile: '<a href="people/students/?view=other">People</a>',
        research: '<div class="member-card"><h2>Jamie Lee</h2><a href="bio" title="Profile">About</a></div>',
        directory: redirect(destination),
        destination: redirect(endpoint),
        endpoint: "<p>Synthetic shared page</p>",
    })
    membership = request(approved, Purpose.MEMBERSHIP)
    session.advance(membership, max_candidates=1)
    main_snapshot = next(iter(session.documents.snapshots))
    session.advance(membership, max_candidates=1, preferred_links=(LinkRef(main_snapshot, 0),))
    captured = session.run(membership)
    expected = [ROBOTS, MAIN, about, profile, directory, destination, endpoint]
    assert network.urls == expected
    assert captured.sources[-1].final_url == endpoint
    assert session.run(membership).snapshots == captured.snapshots
    assert network.urls == expected

    final = session.run(request(approved, Purpose.ORGANIZATION_CONTEXT))
    assert network.urls == expected + [research]
    assert final.budget.requests_used == len(expected) + 1
    assert [source.final_url for source in final.sources] == [MAIN, research]
    assert captured.snapshots[-1].snapshot_id not in session.documents.snapshots
    assert session.run(membership).snapshots == final.snapshots
    assert network.urls == expected + [research]


def test_redirect_capture_uses_destination_directory_context(setup):
    directory = MAIN + "people/students?view=roster"
    destination = MAIN + "people/students/?view=other"
    article = MAIN + "article"
    session, network, _, approved = setup({
        MAIN: '<a href="people/students?view=roster">People</a>'
              '<a href="people/students/?view=other">About</a>',
        directory: redirect(destination),
        destination: '<a href="/group/article">Alex Kim</a>',
        article: "<p>Synthetic article</p>",
    })
    report = session.run(request(approved, Purpose.MEMBERSHIP))
    assert network.urls == [ROBOTS, MAIN, directory, destination]
    assert report.stop_reason == "frontier_exhausted"
    assert [source.final_url for source in report.sources] == [MAIN, destination]


@pytest.mark.parametrize("include_excluded_preference", [False, True])
def test_pending_uses_remaining_valid_preferences_after_late_exclusion(setup, include_excluded_preference):
    about, profile, research, contact, followup = (
        MAIN + path for path in ("about", "bio", "research", "contact", "followup")
    )
    session, network, _, approved = setup({
        MAIN: '<a href="about">About</a><a href="research">Research</a><a href="contact">Contact</a>',
        about: redirect(profile),
        profile: '<a href="followup">Contact</a>',
        research: '<div class="member-card"><h2>Jamie Lee</h2><a href="bio" title="Profile">About</a></div>',
        contact: "<p>Synthetic public contact page</p>",
    })
    session.advance(request(approved, Purpose.MEMBERSHIP), max_candidates=2)
    _, (main_snapshot, profile_snapshot) = session.documents.metadata()
    refs = (LinkRef(main_snapshot.snapshot_id, 1), LinkRef(main_snapshot.snapshot_id, 2))
    if include_excluded_preference:
        refs += (LinkRef(profile_snapshot.snapshot_id, 0),)
    personal = request(approved, Purpose.PERSONAL_CONTEXT)
    progress = session.advance(personal, max_candidates=1, preferred_links=refs)
    expected = [ROBOTS, MAIN, about, profile, research]
    assert network.urls == expected
    assert profile_snapshot.snapshot_id not in session.documents.snapshots
    assert progress.purpose_pending and progress.other_purposes_pending
    assert progress.report is None and progress.retry_after_seconds is None

    resumed = session.advance(personal, max_candidates=1, preferred_links=refs[:2])
    assert network.urls == expected + [contact] and followup not in network.urls
    assert not resumed.purpose_pending and not resumed.other_purposes_pending
    assert resumed.report.budget.requests_used == 6


def test_link_inspection_expires_with_its_own_route_even_if_destination_remains(setup):
    about, bio, research, shared = (MAIN + path for path in ("about", "bio", "research", "shared"))
    session, network, _, approved = setup({
        MAIN: '<a href="about">About</a><a href="research">Research</a><a href="shared">Projects</a>',
        about: redirect(bio),
        bio: '<a href="shared">About</a>',
        research: '<div class="member-card"><h2>Jamie Lee</h2><a href="bio" title="Profile">About</a></div>',
        shared: "<h1>Projects</h1>",
    })
    membership = request(approved, Purpose.MEMBERSHIP)
    session.run(membership)
    by_url = {item.snapshot.final_url: item.snapshot.snapshot_id for item in session.documents.sources.values()}
    route = LinkRef(by_url[bio], 0)
    destination = by_url[shared]
    before = network.urls[:]
    assert session.inspect_link(membership, route).snapshot_id == destination
    assert network.urls == before

    organization = request(approved, Purpose.ORGANIZATION_CONTEXT)
    session.advance(organization, max_candidates=1)
    assert destination in session.documents.snapshots
    assert session.inspect_link(membership, route) is None


def test_target_only_advance_does_not_drain_public_frontier_on_reuse(setup):
    about, roster, profile = (MAIN + path for path in ("about", "people", "bio"))
    session, network, _, approved = setup({
        MAIN: '<a href="people">People</a><a href="about">About</a><a href="bio">Projects</a>',
        roster: '<h1>People</h1><section><h2>Alex Kim</h2><a href="bio">Profile</a></section>',
        profile: '<h1>Alex Kim</h1>',
    })
    organization = request(approved, Purpose.ORGANIZATION_CONTEXT)
    session.advance(organization, max_candidates=1)
    main_id = session.main_snapshot_id()
    session.advance(organization, preferred_links=(LinkRef(main_id, 2),), only_preferred=True)
    membership = request(approved, Purpose.MEMBERSHIP)
    session.advance(membership, preferred_links=(LinkRef(main_id, 0),), only_preferred=True)
    roster_record = next(item for item in session.documents.sources.values() if item.snapshot.final_url == roster)
    ref = LinkRef(roster_record.snapshot.snapshot_id, 0)
    observation = session.inspect_link(membership, ref, evidence=cite_text(roster_record, "Alex Kim"))
    sent = network.urls[:]
    progress = session.advance(membership, max_candidates=1, preferred_links=(ref,),
                               context_links=(observation.suggestion,), only_preferred=True)
    assert not progress.purpose_pending and network.urls == sent
    assert session.inspect_link(membership, ref).snapshot_id is not None
    assert about not in network.urls

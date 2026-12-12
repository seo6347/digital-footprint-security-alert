"""Keep the transport, session, and real B-to-C boundary in the recovery comparison."""

from pathlib import Path
from runpy import run_path

import pytest

from dfsa.service import orchestrator_v03


ST5 = run_path(str(Path(__file__).with_name("test_pipeline_v03_offline.py")))
MAIN, PEOPLE, PROFILE, OWNER, SUBJECT = (ST5[key] for key in ("MAIN", "PEOPLE", "PROFILE", "OWNER", "SUBJECT"))
ABOUT, RESEARCH, PROJECTS, NEWS = (MAIN + path for path in ("about", "research", "projects", "news"))


@pytest.fixture(autouse=True)
def deny_network(monkeypatch):
    ST5["deny_network"].__wrapped__(monkeypatch)


def recovery_site():
    return {
        MAIN: ('<h1>Welcome</h1><nav><a href="people">People</a><a href="about">About</a>'
               '<a href="research">Research</a><a href="projects">Projects</a><a href="news">News</a></nav>'),
        PEOPLE: ('<h1>People</h1><h2>Undergraduate Students</h2><ul>'
                 f'<li><a href="{PROFILE}">Alex Kim</a></li>'
                 '<li><h3>Jamie Lee</h3><p>Research Assistant</p></li></ul>'),
        PROFILE: ('<main><h1>Alex Kim</h1><section><h2>Activities</h2>'
                  '<p>Activity: campus workshop</p>'
                  '<p>I was a Research assistant from 2021 to 2022.</p></section></main>'),
        ABOUT: ('<main><h1>About</h1>'
                '<p>Our lab is officially named Civic Systems Lab. Our lab conducts research on '
                '<strong>distributed storage</strong>. 본 연구실은 Example University 소속입니다.</p>'
                '<p>University: Example University</p></main>'),
        RESEARCH: ('<main><h1>Our Research</h1><p>Our lab studies dependable computing.</p>'
                   '<ul><li>database reliability</li><li><p>fault tolerance</p></li></ul>'
                   '<section><h2>Research Areas</h2><ul><li>unattributed materials</li></ul></section>'
                   '<div><h2>Partner Institute</h2><h3>Research Areas</h3>'
                   '<p>Our lab studies borrowed robotics.</p><ul><li>precision machining</li></ul></div>'
                   '<p>Our lab will study automated grading.</p>'
                   '<p>A visitor said: “We study borrowed results.”</p></main>'),
        PROJECTS: ('<main><h1>Projects</h1><p>Our lab develops audit software.</p>'
                   '<dl><dt>Project</dt><dd>replication benchmark</dd></dl>'
                   '<section><h2>Projects</h2><dl><dt>Project</dt><dd>external simulator</dd></dl></section></main>'),
        NEWS: ('<h1>News</h1><article><h2>New members</h2>'
               '<p>Alex Kim joined Civic Systems Lab in 2024.</p><p>Role: Research Intern</p></article>'),
    }


def run_recovery(monkeypatch, routes):
    """Capture C's validated input while still running its product implementation."""
    c_inputs = []
    analyze = orchestrator_v03.run_analysis

    def observe(request):
        c_inputs.append(request)
        return analyze(request)

    with monkeypatch.context() as patch:
        patch.setattr(orchestrator_v03, "run_analysis", observe)
        service, wire, clock = ST5["setup"](routes)
        started = service.start(SUBJECT, owner=OWNER, discover=False).state
        pending = ST5["drive"](service, ST5["approve"](service, started), clock)
        assert pending.phase == "awaiting_member_confirmation"
        result = ST5["drive"](service, ST5["respond"](service, pending, "confirm"), clock).result
        request, = c_inputs
        assert request.context == result.context
        assert request.sources == result.exploration.sources
        assert request.snapshots == result.exploration.snapshots
        ST5["assert_contract"](result)
        diagnostics = service.get_diagnostics(result.request_id, owner=OWNER)
    assert diagnostics.http_requests == len(wire.urls)
    return result, diagnostics, tuple(wire.urls)


def facts(result, scope):
    owner = result.subject.subject_id if scope == "personal" else result.approval.laboratory_id
    return {
        (claim.content.type, claim.content.subtype, claim.content.value,
         (claim.temporal.kind, claim.temporal.start, claim.temporal.end) if claim.temporal else None)
        for claim in result.context.claims if claim.owner_id == owner and claim.content.kind == "taxonomy"
    }


def test_recovery_reaches_real_c_with_distinct_supported_facts(monkeypatch):
    result, diagnostics, urls = run_recovery(monkeypatch, recovery_site())
    assert set(urls) == {ST5["_EXPLORER"]["ROBOTS"], MAIN, PEOPLE, PROFILE, ABOUT, RESEARCH, PROJECTS, NEWS}
    assert result.status == "success"
    assert result.context.membership.method == "user_confirmed"
    assert facts(result, "personal") == {
        ("identity", "name", "Alex Kim", None),
        ("identity", "role", "Undergraduate Student", None),
        ("identity", "role", "Research assistant", ("period", "2021", "2022")),
        ("activity", None, "campus workshop", None),
    }
    assert facts(result, "organization") == {
        ("identity", "name", "Civic Systems Lab", None),
        ("affiliation", "university", "Example University", None),
        ("interest", "research_field", "distributed storage", None),
        ("interest", "research_field", "dependable computing", None),
        ("interest", "research_field", "database reliability", None),
        ("interest", "research_field", "fault tolerance", None),
        ("activity", None, "audit software", None),
        ("activity", None, "replication benchmark", None),
    }
    assert len(result.analysis.relationship_graph.nodes) == 7
    assert len(result.analysis.relationship_graph.edges) == 6
    assert diagnostics.gateway_calls == 0
    reasons = dict(diagnostics.context_omissions)
    assert reasons["organization_list_without_attribution"] >= 1
    assert reasons["organization_attribution_unsupported"] >= 1
    assert reasons.get("acquired_without_context", 0) == 0


@pytest.mark.parametrize(("heading", "body", "expected"), [
    ("People", "", set()),
    ("People", "<p>Undergraduate Student</p>", {None}),
    ("Undergraduate Students", "<p>Undergraduate Student</p>", {None}),
    ("Undergraduate Students", "<p>Role: Undergraduate Students</p>", {None}),
    ("Undergraduate Students", "<p>I was an Undergraduate Student from 2022 to 2024.</p>",
     {None, ("period", "2022", "2024")}),
    ("Undergraduate Students", "<p>I am not an Undergraduate student.</p>", set()),
])
def test_roster_roles_respect_current_conflicts_and_keep_historical_dates(monkeypatch, heading, body, expected):
    routes = {
        MAIN: '<h1>Welcome</h1><a href="people">People</a>',
        PEOPLE: (f'<h1>People</h1><h2>{heading}</h2><ul><li><a href="{PROFILE}">Alex Kim</a></li>'
                 '<li><h3>Jamie Lee</h3><p>Research Assistant</p></li></ul>'),
        PROFILE: f'<main><h1>Alex Kim</h1><section><h2>Biography</h2>{body}</section></main>',
    }
    result, _, _ = run_recovery(monkeypatch, routes)
    roles = [item for item in result.context.claims if item.content.subtype == "role"]
    assert len(roles) == len(expected)
    assert {temporal for kind, subtype, _, temporal in facts(result, "personal") if subtype == "role"} == expected
    assert all(item.content.value == "Undergraduate Student" for item in roles)
    if heading == "Undergraduate Students" and body == "<p>Undergraduate Student</p>":
        evidence = {item.evidence_id: item.quote for item in result.context.evidence}
        assert set(map(evidence.get, roles[0].evidence_ids)) == {
            "Alex Kim", "Undergraduate Students", "Undergraduate Student", "Biography",
        }


def test_unnamed_organization_uses_korean_statements_only_where_attributed(monkeypatch):
    routes = {
        MAIN: ('<h1>Welcome</h1><nav><a href="people">People</a><a href="about">소개</a>'
               '<a href="research">연구 분야</a></nav>'),
        PEOPLE: '<h1>People</h1><section><h2>Alex Kim</h2><p>PhD student</p></section>',
        ABOUT: ('<main><h1>연구실 소개</h1><p>저희 연구실은 예시대학교 소속입니다. '
                '본 연구실은 분산 저장 시스템을 연구합니다.</p>'
                '<p>이 연구실은 초고속 광통신을 연구합니다.</p>'
                '<p>본 연구실은 초고속 광통신을 연구하지 않습니다.</p>'
                '<p>우리 연구실은 정밀 가공을 연구할 계획입니다.</p></main>'),
        RESEARCH: '<main><h1>연구 분야</h1><ul><li>비귀속 주제</li></ul></main>',
    }
    result, diagnostics, _ = run_recovery(monkeypatch, routes)
    assert facts(result, "organization") == {
        ("affiliation", "university", "예시대학교", None),
        ("interest", "research_field", "분산 저장 시스템", None),
    }
    assert dict(diagnostics.context_omissions)["organization_list_without_attribution"] == 1


def test_conflicting_intro_and_nameless_profile_are_diagnosed_without_claims(monkeypatch):
    routes = {
        MAIN: ('<h1>Civic Systems Lab</h1><nav><a href="people">People</a>'
               '<a href="about">About</a></nav>'),
        PEOPLE: ('<h1>People</h1><h2>Current Members</h2>'
                 f'<ul><li><a href="{PROFILE}">Alex Kim</a></li></ul>'),
        PROFILE: '<main><h1>Profile</h1><p>Research Assistant</p></main>',
        ABOUT: ('<main><h1>About</h1><p>Our lab is called Another Lab. '
                'Our lab conducts research on borrowed systems.</p></main>'),
    }
    result, diagnostics, urls = run_recovery(monkeypatch, routes)
    assert PROFILE in urls and ABOUT in urls
    assert facts(result, "organization") == {("identity", "name", "Civic Systems Lab", None)}
    assert facts(result, "personal") == {("identity", "name", "Alex Kim", None)}
    counts = dict(diagnostics.context_omissions)
    assert counts["acquired_without_context"] == counts["personal_ownership_unsupported"] == 1
    assert counts["organization_conflicting_publisher"] == 1


@pytest.mark.parametrize("rendered", [False, True])
def test_recovery_requires_list_attribution_in_both_representations(rendered):
    from dfsa.modules.profiling.pipeline_v03 import run_profiling_v03
    from test_st2b_dom_foundation import _register, synthetic

    body = ("<h1>Our Research</h1><p>본 연구실은 분산 저장을 연구합니다.</p>"
            "<ul><li>network reliability</li></ul>"
            "<section><h2>Research Areas</h2><ul><li>unattributed materials</li></ul></section>")
    state, _, clock = ST5["_ST4"]["setup"]({
        MAIN: '<h1>Welcome</h1><nav><a href="research">Research</a></nav>',
        RESEARCH: "<h1>Our Research</h1>" if rendered else body,
    })
    ST5["_ST3"]["drive"](state, clock)
    record = next(item for item in state.exploration.documents.sources.values()
                  if item.snapshot.final_url == RESEARCH)
    snapshot = _register(state, record, synthetic(body)) if rendered else record.snapshot
    response = run_profiling_v03(state.request(), state=state)
    assert {claim.content.value for claim in response.context.claims} == {"분산 저장", "network reliability"}
    assert {evidence.snapshot_id for evidence in response.context.evidence} == {snapshot.snapshot_id}
    assert state.context_diagnostics.omitted["organization_list_without_attribution"] == 1

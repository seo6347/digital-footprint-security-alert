"""Keep the transport, session, and real B-to-C boundary in the recovery comparison."""

from pathlib import Path
from runpy import run_path
import json

import pytest

from dfsa.service import orchestrator_v03


ST5 = run_path(str(Path(__file__).with_name("test_pipeline_v03_offline.py")))
MAIN, PEOPLE, PROFILE, OWNER, SUBJECT = (ST5[key] for key in ("MAIN", "PEOPLE", "PROFILE", "OWNER", "SUBJECT"))
ABOUT, RESEARCH, PROJECTS, NEWS = (MAIN + path for path in ("about", "research", "projects", "news"))
PUBLICATIONS = MAIN + "publications"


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
                   '<section aria-label="Collaborators"><h2>Research Areas</h2>'
                   '<ul><li>unattributed materials</li></ul></section>'
                   '<div><h2>Partner Institute</h2><h3>Research Areas</h3>'
                   '<p>Our lab studies borrowed robotics.</p><ul><li>precision machining</li></ul></div>'
                   '<p>Our lab will study automated grading.</p>'
                   '<p>A visitor said: “We study borrowed results.”</p></main>'),
        PROJECTS: ('<main><h1>Projects</h1><p>Our lab develops audit software.</p>'
                   '<dl><dt>Project</dt><dd>replication benchmark</dd></dl>'
                   '<section aria-label="Partners"><h2>Projects</h2>'
                   '<dl><dt>Project</dt><dd>external simulator</dd></dl></section></main>'),
        NEWS: ('<h1>News</h1><article><h2>New members</h2>'
               '<p>Alex Kim joined Civic Systems Lab in 2024.</p><p>Role: Research Intern</p></article>'),
    }


def run_recovery(monkeypatch, routes):
    """Capture C's validated input while still running its product implementation."""
    c_inputs = []
    analyze = orchestrator_v03.run_analysis

    def observe(request, *, use_llm):
        c_inputs.append(request)
        return analyze(request, use_llm=use_llm)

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
    assert urls == (ST5["_EXPLORER"]["ROBOTS"], MAIN, PEOPLE, PROFILE, ABOUT, RESEARCH, PROJECTS, NEWS)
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
    assert len(result.context.evidence) == 22
    assert diagnostics.gateway_calls == 0
    reasons = dict(diagnostics.context_omissions)
    assert reasons["organization_heading_or_region"] >= 1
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
    roles = [item for item in result.context.claims if getattr(item.content, "subtype", None) == "role"]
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
        RESEARCH: '<main><h1>연구 분야</h1><ul><li>데이터베이스 관리</li></ul></main>',
    }
    result, diagnostics, _ = run_recovery(monkeypatch, routes)
    assert facts(result, "organization") == {
        ("affiliation", "university", "예시대학교", None),
        ("interest", "research_field", "분산 저장 시스템", None),
        ("interest", "research_field", "데이터베이스 관리", None),
    }
    assert diagnostics.gateway_calls == 0


def test_organization_does_not_join_sentences_or_cross_peer_divisions(monkeypatch):
    routes = recovery_site()
    routes[ABOUT] = (
        '<main><h1>소개</h1>'
        '<p>본 연구실은 분산 저장을 연구합니다. 방문팀은 광통신을 연구합니다.</p>'
        '<p>참고로 연구실은 분석 도구를 개발합니다.</p>'
        '<p>A visitor wrote. Our lab studies borrowed robotics.</p>'
        '<p>Our research is part of Another University.</p>'
        '</main>'
    )
    routes[RESEARCH] = (
        '<main><h1>Research Areas</h1>'
        '<div aria-label="Partner Institute"><h2>Research Areas</h2>'
        '<p>Our lab studies precision machining.</p><ul><li>network tomography</li></ul></div>'
        '<p>Our lab studies dependable computing.</p>'
        '<ul><li>ambiguous robotics<p>visitor presentation</p></li></ul>'
        '</main>'
    )
    routes[PROJECTS] = (
        '<main><h1>Projects</h1><div role="group">'
        '<div><p>Our lab develops audit software.</p><dl><dt>Project</dt><dd>local benchmark</dd></dl></div>'
        '<div><dl><dt>Project</dt><dd>external simulator</dd></dl></div>'
        '</div></main>'
    )
    result, _, _ = run_recovery(monkeypatch, routes)
    assert facts(result, "organization") == {
        ("interest", "research_field", "분산 저장", None),
        ("interest", "research_field", "dependable computing", None),
        ("activity", None, "audit software", None),
        ("activity", None, "local benchmark", None),
    }
    assert not any(
        part in evidence.quote
        for evidence in result.context.evidence
        for part in ("광통신", "borrowed robotics", "precision machining", "network tomography",
                     "external simulator", "Another University", "ambiguous robotics")
    )


def test_conflicting_direct_current_role_suppresses_roster_role(monkeypatch):
    routes = recovery_site()
    routes[PROFILE] = (
        '<main><h1>Alex Kim</h1><section><h2>Biography</h2>'
        '<p>I am a PhD student.</p><p>I was a Research assistant from 2021 to 2022.</p>'
        '</section></main>'
    )
    result, _, _ = run_recovery(monkeypatch, routes)
    assert {value for kind, subtype, value, temporal in facts(result, "personal")
            if subtype == "role" and temporal is None} == set()
    assert ("identity", "role", "Research assistant", ("period", "2021", "2022")) in facts(result, "personal")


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
    assert counts["acquired_without_context"] == 2
    assert counts["personal_ownership_unsupported"] == 1
    assert counts["organization_conflicting_publisher"] == 1


def test_linked_nameless_profile_reaches_service_with_local_evidence(monkeypatch):
    routes = recovery_site()
    routes[PROFILE] = (
        '<main><h1>Profile</h1>'
        '<section><h2>Education</h2><dl><dt>Degree</dt><dd>MSc in computing</dd></dl></section>'
        '<section><h2>Professional Experience</h2><ul>'
        '<li>Data Engineer at Northbridge University from 2021 to 2023</li></ul></section>'
        '<section><h2>Biography</h2><table><tr><th>Position</th><td>Data Scientist</td></tr></table></section>'
        '<section><h2>Research Interests</h2><ul><li>adaptive routing</li></ul></section>'
        '<section><h2>Research Activities</h2><ul><li>campus workshop</li></ul></section>'
        '<section><h2>Academic Contact</h2><a href="mailto:' + SUBJECT.email.get_secret_value() + '">Email</a>'
        '<p>Contact: office@example.org</p></section>'
        '<section class="other-members"><h2>Jamie Lee</h2><h3>Education</h3>'
        '<p>Degree: MSc in botany</p></section></main>'
    )
    result, diagnostics, urls = run_recovery(monkeypatch, routes)
    assert result.context.membership.method == "user_confirmed"
    assert urls.count(PROFILE) == 1 and diagnostics.gateway_calls == 0
    assert facts(result, "personal") >= {
        ("identity", "name", "Alex Kim", None),
        ("interest", None, "adaptive routing", None),
        ("activity", None, "campus workshop", None),
        ("contact", "email", SUBJECT.email.get_secret_value(), None),
    }
    # The confirmed directory role and incompatible undated Position are unresolved.
    assert not {fact for fact in facts(result, "personal") if fact[0:2] == ("identity", "role")}
    personal_ids = set(result.analysis.personal_profile.claim_ids)
    claims = [claim for claim in result.context.claims if claim.claim_id in personal_ids]
    assert {(claim.content.label, claim.content.value) for claim in claims if claim.content.kind == "extension"} == {
        ("Education", "MSc in computing"), ("Career", "Data Engineer at Northbridge University"),
    }
    assert "MSc in botany" not in result.model_dump_json() and "office@example.org" not in result.model_dump_json()
    evidence = {record.evidence_id: record for record in result.context.evidence}
    profile_source, = [item.source_id for item in result.exploration.sources if item.final_url == PROFILE]
    profile_snapshot, = [item.snapshot_id for item in result.exploration.snapshots if item.source_id == profile_source]
    for claim in claims:
        if claim.content.kind == "extension":
            assert any(evidence[ref].snapshot_id == profile_snapshot for ref in claim.evidence_ids)
            assert all(set(claim.evidence_ids).intersection(owner.region_evidence_ids)
                       for owner in result.context.ownerships if owner.ownership_id in claim.ownership_ids)
    career, = [claim for claim in claims if claim.content.kind == "extension" and claim.content.label == "Career"]
    assert (career.temporal.kind, career.temporal.start, career.temporal.end) == ("period", "2021", "2023")


@pytest.mark.parametrize("contradiction", ["heading", "title", "shared", "membership", "membership_intro"])
def test_inheritance_rejects_conflicts_and_shared_profile(monkeypatch, contradiction):
    routes = recovery_site()
    if contradiction == "shared":
        routes[PEOPLE] = routes[PEOPLE].replace(
            '<p>Research Assistant</p>', f'<a href="{PROFILE}">Details</a>'
        )
    heading = "Jamie Lee" if contradiction == "heading" else "Profile"
    title = "<title>Jamie Lee</title>" if contradiction == "title" else ""
    bio = "<p>I am no longer a member.</p>" if contradiction in {"membership", "membership_intro"} else ""
    if contradiction == "membership":
        bio = "<h2>Biography</h2>" + bio
    routes[PROFILE] = f'{title}<main><h1>{heading}</h1>{bio}<h2>Education</h2><p>Degree: MSc in computing</p></main>'
    result, _, _ = run_recovery(monkeypatch, routes)
    assert result.context.membership.method == "user_confirmed"
    assert "MSc in computing" not in result.model_dump_json()


def test_inherited_heading_does_not_own_a_separately_headed_sibling(monkeypatch):
    routes = recovery_site()
    routes[PROFILE] = (
        '<main><h1>Profile</h1><h2>Education</h2><ul><li>MSc in computing</li></ul>'
        '<section><h2>What degrees does the department offer?</h2><p>Degree: MSc in botany</p></section></main>'
    )
    result, _, _ = run_recovery(monkeypatch, routes)
    assert "MSc in computing" in result.model_dump_json()
    assert "MSc in botany" not in result.model_dump_json()


@pytest.mark.parametrize("case", [
    "named", "inherited", "shared", "foreign", "different", "office", "lab", "other-title",
    "contact-only", "footer", "conflict", "institution", "unrelated-link", "duplicate",
    "shared-heading", "multiple", "quoted", "common",
])
def test_generic_contact_requires_a_profile_owner(case, monkeypatch):
    routes = recovery_site()
    subject = (ST5["SubjectInput"](name=SUBJECT.name, organization=SUBJECT.organization, email="team@example.org")
               if case == "common" else SUBJECT)
    spelling = subject.email.get_secret_value().replace("@", "_at_")
    heading = "<h1>Alex Kim</h1>" if case == "named" else ""
    routes[PROFILE] = (
        f'<main>{heading}<div><div><h3>Contact</h3>'
        f'<p><code>{spelling}</code><br>Office hours</p><hr>'
        '<h3>Short Bio</h3><p>I am an undergraduate student at Example University.</p>'
        '<h3>Research Interests</h3><p>distributed storage</p></div></div></main>'
        '<footer><div><p>Contact: office_at_example.org</p></div></footer>'
    )
    if case == "shared":
        routes[PEOPLE] = routes[PEOPLE].replace("Research Assistant", f'<a href="{PROFILE}">Details</a>')
    if case == "foreign":
        routes[PEOPLE] = routes[PEOPLE].replace("Research Assistant", spelling)
    if case == "unrelated-link":
        routes[PEOPLE] = routes[PEOPLE].replace(">Alex Kim</a>", ">Schedule</a> Alex Kim")
    if case in {"lab", "office", "different", "footer"}:
        value = {"lab": "Lab contact: " + spelling, "office": "Office: " + spelling,
                 "different": "other_at_example.org", "footer": ""}[case]
        routes[PROFILE] = routes[PROFILE].replace(spelling, value)
    if case in {"footer", "duplicate"}:
        routes[PROFILE] = routes[PROFILE].replace("office_at_example.org", spelling)
    if case == "multiple":
        routes[PROFILE] = routes[PROFILE].replace("<hr>", "<p>other_at_example.org</p><hr>")
    if case == "quoted":
        routes[PROFILE] = routes[PROFILE].replace("code>", "q>")
    if case == "shared-heading":
        routes[PROFILE] = routes[PROFILE].replace("<h3>Contact", '<h3 aria-label="Lab contact">Contact')
    if case == "other-title":
        routes[PROFILE] = "<title>Jamie Lee</title>" + routes[PROFILE]
    if case == "contact-only":
        routes[PROFILE] = routes[PROFILE].split("<hr>")[0] + "</div></div></main>"
    if case == "conflict":
        routes[PROFILE] = routes[PROFILE].replace("I am an undergraduate student at Example University.",
                                                  "I am no longer a member.")
    if case == "institution":
        routes[PROFILE] = routes[PROFILE].replace("<div>", '<div aria-label="Lab contact">', 1)
    b_calls, c_calls = [], []
    gateway = ST5["_ST4"]["gateway"](lambda _: [], b_calls, monkeypatch)
    ST5["web_factchat"](monkeypatch, c_calls)
    service, wire, clock = ST5["setup"](routes, gateway=gateway)
    started = service.start(subject, owner=OWNER, discover=False, require_public_email=True,
                            use_analysis_llm=True).state
    running = ST5["approve"](service, started, profiling_llm_approved=True, analysis_llm_approved=True)
    pending = ST5["drive"](service, running, clock)
    if case in {"named", "inherited"}:
        assert PROFILE in wire.urls and pending.phase == "completed"
        assert b_calls and c_calls and pending.result.analysis.personal_profile
        assert spelling not in str(b_calls) and spelling not in str(c_calls)
        ST5["assert_contract"](pending.result)
        context = pending.result.context
        assert context.membership.method == "web_exact_email" and context.ownerships
        proof, = [item for item in context.evidence if item.quote == spelling]
        assert proof.evidence_id in context.membership.evidence_ids
        if case == "inherited":
            assert any(owner.snapshot_id == proof.snapshot_id for owner in context.ownerships)
            assert {PROFILE, "Contact", "Short Bio"} <= {
                item.quote for item in context.evidence if item.evidence_id in context.membership.evidence_ids
            }
        assert routes[PROFILE][proof.start:proof.end] == spelling
        assert "office_at_example.org" not in context.model_dump_json()
        return
    if pending.phase == "awaiting_member_confirmation":
        pending = ST5["drive"](service, ST5["respond"](service, pending, "confirm"), clock)
    result = pending.result
    assert result.context.membership.status != "verified"
    assert not b_calls and not c_calls
    assert not result.context.ownerships and not result.context.claims
    assert result.analysis is None


@pytest.mark.parametrize("bio_heading", ["Short Bio", "Jamie Lee"])
def test_profile_peer_sections_recover_only_the_confirmed_person(monkeypatch, bio_heading):
    routes = recovery_site()
    routes[PROFILE] = (
        '<main><div><h3>Contact</h3><p>Office: office@example.org</p><hr>'
        f'<h3>{bio_heading}</h3>'
        '<p>I am an undergraduate student at Example University who joined CSL in 2024.</p><hr>'
        '<h3>Research Interests</h3><p>My research interests center on understanding failures from telemetry data. '
        'I am particularly interested in distributed storage, database reliability, '
        'and access control, especially in secure routing, graph learning.</p></div></main>'
    )
    result, _, _ = run_recovery(monkeypatch, routes)
    personal = facts(result, "personal")
    assert ("identity", "role", "Undergraduate Student", None) in personal
    recovered = {(kind, value) for kind, _, value, _ in personal if kind in {"affiliation", "interest"}}
    expected = {
        ("affiliation", "Example University"), ("interest", "distributed storage"),
        ("interest", "database reliability"), ("interest", "access control"),
        ("interest", "secure routing"), ("interest", "graph learning"),
        ("interest", "understanding failures from telemetry data"),
    }
    assert recovered == (expected if bio_heading == "Short Bio" else set())
    assert "office@example.org" not in result.model_dump_json()
    interests = [edge for edge in result.context.relations if edge.kind == "INTERESTED_IN"]
    assert len(interests) == (6 if recovered else 0)
    assert all(edge.from_id == result.subject.subject_id and edge.ownership_ids for edge in interests)


def test_future_position_does_not_publish_as_current_or_erase_the_roster_role(monkeypatch):
    routes = recovery_site()
    routes[PROFILE] = (
        '<main><h1>Profile</h1><section><h2>Biography</h2>'
        '<p>Position: incoming software engineer</p></section></main>'
    )
    result, _, _ = run_recovery(monkeypatch, routes)
    assert {value for _, subtype, value, _ in facts(result, "personal") if subtype == "role"} == {
        "Undergraduate Student",
    }


@pytest.mark.parametrize("main_intro", [False, True])
def test_official_pi_recovery_uses_direct_role_evidence_without_an_advisor(monkeypatch, main_intro):
    routes = recovery_site()
    routes[MAIN] = (
        '<main><h1>Civic Systems Lab</h1>'
        + ('<p>Led by Professor Mira Vale at Example University.</p>' if main_intro else '')
        + '</main><nav><a href="people">People</a></nav>'
    )
    routes[PEOPLE] += (
        '<section><h2>Principal Investigator</h2><article><h3>Mira Vale</h3><p>Professor</p></article></section>'
        '<section aria-label="Collaborators"><h2>Principal Investigator</h2>'
        '<article><h3>Casey Reed</h3><p>Professor / PI</p></article></section>'
        '<section><h2>Alumni</h2><article><h3>Jordan Moss</h3><p>Professor / PI</p></article></section>'
    )
    result, _, _ = run_recovery(monkeypatch, routes)
    claim, = [item for item in result.context.claims
              if getattr(item.content, "subtype", None) == "lab_lead"]
    assert claim.content.value == "Mira Vale"
    assert claim.claim_id in result.analysis.organization_context.claim_ids
    evidence = {item.evidence_id: item.quote for item in result.context.evidence}
    assert {"Mira Vale", "Principal Investigator"} <= {evidence[key] for key in claim.evidence_ids}
    assert any("Led by Professor Mira Vale" in evidence[key] for key in claim.evidence_ids) == main_intro
    kinds = {edge.kind for edge in result.analysis.relationship_graph.edges}
    assert "LED_BY" in kinds and "ADVISED_BY" not in kinds
    assert {item.content.value for item in result.context.claims
            if item.content.kind == "extension" and item.owner_id == result.approval.laboratory_id} >= {
        "Principal Investigator", "Alumni",
    }
    assert "Casey Reed" not in result.model_dump_json() and "Jordan Moss" not in result.model_dump_json()


@pytest.mark.parametrize("ambiguous", [False, True])
def test_main_intro_and_bilingual_directory_share_one_verified_lab_lead(monkeypatch, ambiguous):
    routes = recovery_site()
    routes[MAIN] = (
        '<nav><a href="people">People</a></nav><main><h1>Civic Systems Lab</h1>'
        '<div><h2>Reliable Data & Applied Computing</h2>'
        '<p>We study distributed systems. Led by Professor Mira Vale at Example University, '
        'our lab studies reliability.</p></div></main>'
    )
    routes[PEOPLE] += (
        '<section><h2>Principal Investigator</h2><article><h3>Mira Vale (박미라)</h3></article>'
        + ('<article><h3>Mira Vale (윤미라)</h3></article>' if ambiguous else '')
        + '</section>'
    )
    result, _, _ = run_recovery(monkeypatch, routes)
    leaders = [claim for claim in result.context.claims if getattr(claim.content, "subtype", None) == "lab_lead"]
    edges = [edge for edge in result.context.relations if edge.kind == "LED_BY"]
    assert len(leaders) == len(edges) == (0 if ambiguous else 1)
    assert all(edge.kind != "ADVISED_BY" for edge in result.context.relations)
    if not ambiguous:
        leader, = leaders
        edge, = edges
        assert leader.content.value == "Mira Vale (박미라)"
        assert edge.from_id == result.approval.laboratory_id
        evidence = {item.evidence_id: item.quote for item in result.context.evidence}
        assert set(edge.evidence_ids) == set(leader.evidence_ids)
        quotes = {evidence[key] for key in leader.evidence_ids}
        assert {"Principal Investigator", "Mira Vale (박미라)"} <= quotes
        assert any(quote.startswith("Led by Professor Mira Vale") for quote in quotes)


@pytest.mark.parametrize("section, expected", [
    ("Principal Investigator", set()),
    ("Co-Principal Investigators", {"Mira Vale", "Robin Moss"}),
    ("Faculty", {"Mira Vale"}),
])
def test_directory_distinguishes_explicit_role_joint_and_conflicting_pi(monkeypatch, section, expected):
    routes = recovery_site()
    routes[PEOPLE] += (
        f'<section><h2>{section}</h2>'
        '<article><h3>Mira Vale</h3><p>Professor / PI</p></article>'
        '<article><h3>Robin Moss</h3><p>Professor</p></article></section>'
    )
    result, _, _ = run_recovery(monkeypatch, routes)
    leaders = {claim.content.value for claim in result.context.claims
               if getattr(claim.content, "subtype", None) == "lab_lead"}
    assert leaders == expected


@pytest.mark.parametrize("gold_scopes", [(), ("personal",), ("organization",), ("personal", "organization"), None],
                         ids=["empty-partial", "personal-only", "organization-only", "both", "review-disabled"])
def test_pr41_replay_scores_personal_gold_and_preserves_original_claim_evidence(
    monkeypatch, tmp_path, capsys, gold_scopes,
):
    import live_context_recovery as observation

    routes = recovery_site()
    routes[PROFILE] = (
        "<main><h1>Profile</h1><h2>Education</h2><ul><li>MSc in computing</li></ul>"
        "<h2>Research Interests</h2><p>adaptive routing</p></main>"
    )
    _, wire, clock = ST5["setup"](routes)

    class OfflineService(orchestrator_v03.OrchestratorV03):
        def __init__(self, **kwargs):
            super().__init__(network_factory=lambda: wire, clock=clock, wall_clock=clock.utc, wait=clock.wait, **kwargs)

    monkeypatch.setattr(observation, "sleep", clock.wait)
    identity = dict(name=SUBJECT.name, organization=SUBJECT.organization, email=SUBJECT.email.get_secret_value())
    captured, result = observation._observe(
        OfflineService, identity, lambda offer: ("confirm", offer.candidates[0].candidate_id), scope=MAIN,
    )
    profile, = [record.snapshot for record in captured["final"]["store"].sources.values()
                if record.snapshot.final_url == PROFILE]
    assert captured["personal_snapshots"] == {profile.snapshot_id}
    refs = {
        text.raw_text.casefold(): index for index, text in enumerate(profile.document.texts)
    }
    gold = {
        ("personal", kind, exposure, None, label, value, None): {
            (profile.snapshot_id, index) for index, text in enumerate(profile.document.texts)
            if text.raw_text.casefold() == value
        }
        for kind, exposure, label, value in (
            ("extension", None, "education", "msc in computing"), ("taxonomy", "interest", "", "adaptive routing"),
        )
    }
    if gold_scopes in {(), ("personal",)}:
        commands = iter(["g", "p"] if gold_scopes else ["p"])
        monkeypatch.setattr("builtins.input", lambda _: next(commands))
        monkeypatch.setattr(observation, "getpass", lambda _: json.dumps(dict(
            scope="personal", category="education", value="MSc in computing",
            page=len(captured["final"]["store"].sources), texts=[refs["msc in computing"]],
            basis="Education heading on the profile linked from the selected card",
        )))
        reviewed, complete = observation._review_snapshots(captured)
        assert "approved target profile" in capsys.readouterr().out
        assert not complete
        assert reviewed == ({key: value for key, value in gold.items() if key[4] == "education"} if gold_scopes else {})
    about, = [record.snapshot for record in captured["final"]["store"].sources.values()
              if record.snapshot.final_url == ABOUT]
    organization_gold = {("organization", "taxonomy", "identity", "name", "", "civic systems lab", None): {
        (about.snapshot_id, index) for index, text in enumerate(about.document.texts)
        if "Civic Systems Lab" in text.raw_text
    }}
    observation._baseline_sources(tmp_path, revision="787bdb0484e1602693cfb9634af3142b6ca8c5d6")
    scopes = gold_scopes or ()
    metrics = observation._compare(
        captured, result, tmp_path / "src", observation.ROOT / "src",
        personal_gold=gold if "personal" in scopes else ({} if gold_scopes is not None else None),
        organization_gold=organization_gold if "organization" in scopes else ({} if gold_scopes is not None else None),
        complete=bool(scopes),
    )
    if "personal" in scopes:
        assert metrics["before"]["personal_gold_matches"] == 0
        assert metrics["before"]["personal_gold_omissions"] == {"C_personal_ownership": 2}
        assert metrics["after"]["personal_gold_matches"] == 2
    if "organization" in scopes:
        assert metrics["after"]["gold_matches"] == 1
    for scope in {"personal", "organization"} - set(scopes):
        assert all(metrics["after"][f"{scope}_{score}"] is None for score in ("precision", "recall", "f1"))
        prefix = "personal_" if scope == "personal" else ""
        assert f"{prefix}gold_omissions" not in metrics["after"]
    assert metrics["added_personal_facts"] == 2
    assert metrics["retained_personal_facts"] == metrics["before"]["personal_claims"] == 2
    assert metrics["lost_personal_claim_evidence"] == metrics["lost_organization_claim_evidence"] == 0
    assert metrics["after"]["unverified_evidence"] == 0
    assert metrics["target_profile_snapshots"] == 1
    assert metrics["both_called_c"]


@pytest.mark.parametrize(("mode", "observed", "acquired", "hold"), [
    ("no-link", False, False, "link_no_recognized_target_card_link"),
    ("missing", True, False, "exploration_snapshot_not_acquired"),
    ("other-owner", True, True, "ownership_direct_or_inherited_proof_missing"),
    ("no-region", True, True, "ownership_no_validated_region"),
])
def test_observation_reports_profile_holds_without_listing_unowned_pages(
    monkeypatch, capsys, mode, observed, acquired, hold,
):
    import live_context_recovery as observation

    routes = recovery_site()
    if mode == "no-link":
        routes[PEOPLE] = routes[PEOPLE].replace(f'<a href="{PROFILE}">Alex Kim</a>', "<h3>Alex Kim</h3>")
    elif mode == "missing":
        routes[PROFILE] = {"code": 404, "body": b"missing"}
    else:
        heading = "Jamie Lee" if mode == "other-owner" else "Profile"
        routes[PROFILE] = f"<main><h1>{heading}</h1><p>unreviewable profile text</p></main>"
    _, wire, clock = ST5["setup"](routes)

    class OfflineService(orchestrator_v03.OrchestratorV03):
        def __init__(self, **kwargs):
            super().__init__(network_factory=lambda: wire, clock=clock, wall_clock=clock.utc, wait=clock.wait, **kwargs)

    monkeypatch.setattr(observation, "sleep", clock.wait)
    identity = dict(name=SUBJECT.name, organization=SUBJECT.organization, email=SUBJECT.email.get_secret_value())
    captured, result = observation._observe(
        OfflineService, identity, lambda offer: ("confirm", offer.candidates[0].candidate_id), scope=MAIN,
    )
    assert result.context.membership.status == "verified"
    assert captured["profile_summary"] == dict(
        target_profile_link_observed=observed, target_profile_link_count=int(observed),
        target_profile_snapshot_acquired=acquired, target_profile_snapshots=int(acquired),
        reviewable_target_profile_snapshots=0, profile_review_holds={hold: 1},
    )
    monkeypatch.setattr("builtins.input", lambda _: "p")
    assert observation._review_snapshots(captured) == ({}, False)
    listing = capsys.readouterr().out
    assert "approved target profile" not in listing
    assert PROFILE not in listing


@pytest.mark.parametrize("rendered", [False, True])
def test_recovery_uses_local_list_attribution_in_both_representations(rendered):
    from dfsa.modules.profiling.pipeline_v03 import run_profiling_v03
    from test_st2b_dom_foundation import _register, synthetic

    body = ("<h1>Our Research</h1><ul><li>Distributed Systems</li></ul>"
            "<section aria-label='External Research'><h2>Research Areas</h2>"
            "<ul><li>unattributed materials</li></ul></section>")
    state, _, clock = ST5["_ST4"]["setup"]({
        MAIN: '<h1>Welcome</h1><nav><a href="research">Research</a></nav>',
        RESEARCH: "<h1>Our Research</h1>" if rendered else body,
    })
    ST5["_ST3"]["drive"](state, clock)
    record = next(item for item in state.exploration.documents.sources.values()
                  if item.snapshot.final_url == RESEARCH)
    snapshot = _register(state, record, synthetic(body)) if rendered else record.snapshot
    response = run_profiling_v03(state.request(), state=state)
    assert {claim.content.value for claim in response.context.claims} == {"Distributed Systems"}
    assert {evidence.snapshot_id for evidence in response.context.evidence} == {snapshot.snapshot_id}


def test_observation_compares_independent_workers_with_fixed_snapshots(monkeypatch, tmp_path):
    import live_context_recovery as observation

    _, network, clock = ST5["setup"](recovery_site())

    class OfflineService(orchestrator_v03.OrchestratorV03):
        def __init__(self, **kwargs):
            super().__init__(network_factory=lambda: network, clock=clock, wall_clock=clock.utc,
                             wait=clock.wait, **kwargs)

    monkeypatch.setattr(observation, "sleep", clock.wait)
    identity = dict(name=SUBJECT.name, organization=SUBJECT.organization, email=SUBJECT.email.get_secret_value())
    captured, result = observation._observe(
        OfflineService, identity, lambda offer: ("confirm", offer.candidates[0].candidate_id), scope=MAIN,
    )
    requests = tuple(network.urls)
    checkpoint, offer, reply = captured["confirmation"]
    changed_quote = offer.evidence[0].model_copy(update={"quote": "unrelated member"})
    changed = offer.model_copy(update={"evidence": [changed_quote, *offer.evidence[1:]]})
    with pytest.raises(ValueError, match="original evidence differ"):
        observation._matching_candidate(offer, changed, reply.candidate_id)

    observation._baseline_sources(tmp_path, revision="8826b1caf2eed4f1d6e594ec69dcd4ad76b3088e")
    metrics = observation._compare(captured, result, tmp_path / "src", observation.ROOT / "src")
    assert tuple(network.urls) == requests
    assert len(requests) == metrics["http_requests"] == 8
    assert metrics["both_called_c"] and metrics["minimum_counts_met"] and metrics["recommended_achieved"]
    assert [metrics[version]["personal_claims"] for version in ("before", "after")] == [3, 4]
    assert [metrics[version]["organization_claims"] for version in ("before", "after")] == [1, 9]
    assert metrics["retained_facts"] == 4
    assert metrics["retained_evidence"] == 9


ORGANIZATION_GOLD = {
    ("affiliation", "university", "Synthetic University", None),
    ("relationship", "lab_lead", "Morgan Park", None),
    ("interest", "research_field", "Distributed Systems", None),
    ("interest", "research_field", "Database Management Systems", None),
    ("interest", "research_field", "Artificial Intelligence", None),
    ("activity", None, "Storage Reliability", None),
    ("activity", None, "parallel processing", None),
    ("activity", None, "Launched an open benchmark", ("event", "2022", None)),
}


def organization_site():
    routes = recovery_site()
    routes[PROFILE] = "<h1>Alex Kim</h1>"
    routes[ABOUT] = (
        "<main><article><h1>About</h1><dl><dt>Affiliation</dt><dd>Synthetic University</dd>"
        "<dt>Principal investigator</dt><dd>Morgan Park</dd></dl></article></main>"
    )
    routes[RESEARCH] = (
        "<main><section><h1>Research Areas</h1><ul><li>Distributed Systems</li>"
        "<li>Database Management Systems</li><li>Artificial Intelligence</li>"
        "<li>Jamie Lee</li><li>Planned robotics</li><li>api key: synthetic-secret</li></ul>"
        "<p>Our lab does not research private computing.</p>"
        "<article><h2>Research Areas</h2><ul><li>private computing</li></ul></article>"
        "<section><h2>Jamie Lee</h2><h3>Research Areas</h3><ul><li>private storage</li></ul></section>"
        "<section aria-label='Partner Institute'><h2>Research Areas</h2><ul><li>borrowed computing</li></ul></section>"
        "<div class='partner-card'><h2>Research Areas</h2><ul><li>borrowed robotics</li></ul></div>"
        "<h2>Visiting Speakers</h2><h3>Research Areas</h3><ul><li>visitor storage</li></ul></section></main>"
    )
    routes[PROJECTS] = (
        "<main><h1>Projects</h1><article class='card project-card'><h2>Storage Reliability</h2></article>"
        "<div><h2>Research Projects</h2><dl><dt>Project</dt><dd>parallel processing</dd></dl></div>"
        "<div><dl><dt>Project</dt><dd>unattributed benchmark</dd></dl></div>"
        "<article class='card project-card profile'><h2>Network Reliability</h2></article></main>"
    )
    routes[NEWS] = (
        "<main><article><h1>News</h1><p>Our lab launched an open benchmark in 2022.</p>"
        "<p>Our lab will launch automated grading.</p>"
        "<p>A visitor said. Our lab develops borrowed software.</p>"
        "<blockquote><p>Our lab runs borrowed analysis.</p></blockquote></article></main>"
    )
    return routes


def test_organization_recovery_compares_pr40_on_identical_snapshots(monkeypatch, tmp_path, capsys):
    import live_context_recovery as observation

    _, wire, clock = ST5["setup"](organization_site())

    class OfflineService(orchestrator_v03.OrchestratorV03):
        def __init__(self, **kwargs):
            super().__init__(network_factory=lambda: wire, clock=clock, wall_clock=clock.utc,
                             wait=clock.wait, **kwargs)

    monkeypatch.setattr(observation, "sleep", clock.wait)
    identity = dict(name=SUBJECT.name, organization=SUBJECT.organization, email=SUBJECT.email.get_secret_value())
    captured, result = observation._observe(
        OfflineService, identity, lambda offer: ("confirm", offer.candidates[0].candidate_id), scope=MAIN,
    )
    requests = tuple(wire.urls)
    assert facts(result, "organization") == ORGANIZATION_GOLD
    assert facts(result, "personal") == {
        ("identity", "name", "Alex Kim", None), ("identity", "role", "Undergraduate Student", None),
    }
    ST5["assert_contract"](result)
    from dfsa.modules.explorer._frontier_v03 import looks_personal

    documents = [record.snapshot.document for record in captured["final"]["store"].sources.values()
                 if not looks_personal(record.snapshot.final_url)]
    categories = {value: key for key, value in observation.GOLD_TYPES.items()}
    gold_inputs = []
    for kind, subtype, value, temporal in sorted(ORGANIZATION_GOLD, key=lambda fact: fact[2]):
        page, index = next((page, index) for page, document in enumerate(documents, 1)
                           for index, text in enumerate(document.texts) if value.casefold() in text.raw_text.casefold())
        row = dict(category=categories[kind, subtype], value=value, page=page, texts=[index], basis="Official section")
        if temporal:
            row["temporal"] = dict(zip(("kind", "start", "end"), temporal, strict=True))
        gold_inputs.append(json.dumps(row))
    page, index = next((page, index) for page, document in enumerate(documents, 1)
                       for index, text in enumerate(document.texts) if text.raw_text == "Undergraduate Students")
    gold_inputs.append(json.dumps(dict(category="roster_role", value="Undergraduate Students",
                                      page=page, texts=[index], basis="Official People role heading")))
    commands = iter([*["g"] * len(gold_inputs), "c"])
    inputs = iter(gold_inputs)
    monkeypatch.setattr("builtins.input", lambda _: next(commands))
    monkeypatch.setattr(observation, "getpass", lambda _: next(inputs))
    gold, complete = observation._review_snapshots(captured)
    assert complete and len(gold) == len(ORGANIZATION_GOLD) + 1
    assert "Recorded local fact 9" in capsys.readouterr().out
    observation._baseline_sources(tmp_path)
    metrics = observation._compare(captured, result, tmp_path / "src", observation.ROOT / "src",
                                   organization_gold=gold)
    assert tuple(wire.urls) == requests
    assert len(requests) == metrics["http_requests"] == 8
    assert metrics["minimum_counts_met"]
    assert metrics["retained_personal_facts"] == 2
    assert metrics["retained_personal_evidence"] == metrics["previous_personal_evidence"] > 0
    assert metrics["before"]["organization_claims"] == 0
    assert metrics["before"]["organization_recall"] == 0
    assert sum(metrics["before"]["gold_omissions"].values()) == 9
    assert set(metrics["before"]["gold_omissions_by_row"]) == set(range(1, 10))
    assert metrics["after"]["gold_omissions"] == {}
    assert metrics["after"]["organization_precision"] == metrics["after"]["organization_recall"] == 1
    assert metrics["after"]["organization_f1"] == 1
    assert metrics["added_organization_facts"] == 9
    assert metrics["organization_facts_with_additional_evidence"] == 0
    assert [metrics[side]["organization_units"] for side in ("before", "after")] == [1, 14]
    assert [metrics[side]["sources"] for side in ("before", "after")] == [7, 7]
    assert [metrics[side]["snapshots"] for side in ("before", "after")] == [7, 7]
    assert [metrics[side]["relations"] for side in ("before", "after")] == [1, 6]
    assert [metrics[side]["organization_relations"] for side in ("before", "after")] == [0, 5]
    assert [metrics[side]["personal_evidence"] for side in ("before", "after")] == [4, 4]
    assert [metrics[side]["evidence"] for side in ("before", "after")] == [4, 20]
    assert metrics["after"]["c_organization_refs"] == [9, 5]
    assert not metrics["security_outputs_changed"]
    assert [metrics["before"][key] for key in ("graph_nodes", "graph_edges")] == [2, 1]
    assert [metrics["after"][key] for key in ("graph_nodes", "graph_edges")] == [7, 6]


def test_structural_organization_context_works_without_membership():
    routes = organization_site()
    routes[MAIN] = routes[MAIN].replace('<a href="people">People</a>', "")
    service, wire, clock = ST5["setup"](routes)
    started = service.start(SUBJECT, owner=OWNER, discover=False).state
    result = ST5["drive"](service, ST5["approve"](service, started), clock).result
    ST5["assert_contract"](result)
    assert PEOPLE not in wire.urls and PROFILE not in wire.urls
    assert result.context.membership.status == "unverified"
    assert facts(result, "personal") == set()
    assert facts(result, "organization") == ORGANIZATION_GOLD
    assert result.analysis.personal_profile is None
    assert {item.kind for item in result.analysis.relationship_graph.edges} == {"PART_OF", "LED_BY", "RESEARCHES"}


@pytest.mark.parametrize(("main_title", "publisher", "accepted"), [
    ("", "<h1>Civic Systems Lab</h1>", True),
    ("<title>Civic Systems Lab</title>", "<h1>Different Lab</h1>", False),
    ("<title>Civic Systems Lab</title>", "<h1>Research</h1><h2>Different Lab</h2>", False),
])
def test_research_publisher_can_be_unknown_but_cannot_conflict(main_title, publisher, accepted):
    routes = {
        MAIN: main_title + '<h1>Welcome</h1><nav><a href="research">Research</a></nav>',
        RESEARCH: publisher + '<section><h3>Research Areas</h3><ul><li>Distributed Systems</li></ul></section>',
    }
    service, _, clock = ST5["setup"](routes)
    started = service.start(SUBJECT, owner=OWNER, discover=False).state
    result = ST5["drive"](service, ST5["approve"](service, started), clock).result
    ST5["assert_contract"](result)
    assert facts(result, "organization") == ({
        ("identity", "name", "Civic Systems Lab", None),
        ("interest", "research_field", "Distributed Systems", None),
    } if accepted else set())


def test_competing_named_publishers_preserve_only_independently_attributed_pages():
    routes = {
        MAIN: ('<h1>Welcome</h1><nav><a href="about">About</a><a href="research">Research</a>'
               '<a href="projects">Projects</a></nav>'),
        ABOUT: ('<h1>About</h1><p>Our lab is called Civic Systems Lab.</p>'
                '<p>University: Synthetic University</p><nav><a href="projects">Projects</a></nav>'),
        RESEARCH: '<h1>Different Lab</h1><h2>Research Areas</h2><ul><li>Distributed Systems</li></ul>',
        PROJECTS: '<h1>Projects</h1><p>Project: storage reliability</p>',
    }
    service, _, clock = ST5["setup"](routes)
    started = service.start(SUBJECT, owner=OWNER, discover=False).state
    result = ST5["drive"](service, ST5["approve"](service, started), clock).result
    ST5["assert_contract"](result)
    assert facts(result, "organization") == {("activity", None, "storage reliability", None)}


def test_partner_heading_cannot_name_the_approved_lab():
    routes = {
        MAIN: ('<h1>Welcome</h1><nav><a href="research">Research</a></nav>'
               '<div class="partner-card"><h1>Partner Systems Lab</h1></div>'),
        RESEARCH: '<h1>Research Areas</h1><ul><li>Distributed Systems</li></ul>',
    }
    service, _, clock = ST5["setup"](routes)
    started = service.start(SUBJECT, owner=OWNER, discover=False).state
    result = ST5["drive"](service, ST5["approve"](service, started), clock).result
    ST5["assert_contract"](result)
    assert facts(result, "organization") == {("interest", "research_field", "Distributed Systems", None)}


def test_closed_project_fields_are_not_published_as_current_activity():
    routes = {
        MAIN: '<h1>Welcome</h1><nav><a href="projects">Projects</a></nav>',
        PROJECTS: ('<h1>Projects</h1><p>Project: storage reliability</p>'
                   '<p>Project: completed fault analysis</p><p>Project: cancelled robotics</p>'
                   '<p>Our lab completed a database benchmark in 2022.</p>'),
    }
    service, _, clock = ST5["setup"](routes)
    started = service.start(SUBJECT, owner=OWNER, discover=False).state
    result = ST5["drive"](service, ST5["approve"](service, started), clock).result
    ST5["assert_contract"](result)
    assert facts(result, "organization") == {
        ("activity", None, "storage reliability", None),
        ("activity", None, "Completed a database benchmark", ("event", "2022", None)),
    }


def research_card_site():
    routes = {
        MAIN: '<h1>Welcome</h1><nav><a href="people">People</a><a href="about">About</a></nav>',
        PEOPLE: recovery_site()[PEOPLE],
        PROFILE: '<h1>Alex Kim</h1>',
    }
    routes[ABOUT] = (
        '<main><div><p>We study freshwater ecosystems. We apply simulation to habitat restoration.</p></div>'
        '<h2>Research Areas</h2><p>We investigate coastal flooding. Our research focuses on sediment transport. '
        'We study watershed dynamics using survey recordings.</p>'
        '<ul><li>soil chemistry</li></ul>'
        '<div><section><div class="card"><h3>Coastal Habitat Patterns</h3>'
        '<p>We examine how coastal habitats change over time.</p></div>'
        '<section><h3>Urban Canopy Dynamics</h3><p>Urban canopy dynamics shape seasonal cooling.</p></section>'
        '<div><h3>Jamie Lee</h3><p>Jamie Lee studies alpine ecology.</p></div>'
        '<div class="card"><h3>Robin Taylor</h3><p>I study tidal cycles. Robin Taylor is a visiting researcher.</p></div>'
        '<div><h3>Dana Morgan</h3><p>We study coastal habitats.</p></div>'
        '<div><h3>Casey Morgan</h3><p>Casey Morgan is a PhD student.</p></div>'
        '<div><h3>Reese Parker</h3><p>Reese Parker received a research award.</p></div>'
        '<div class="profile card"><h3>Marine Habitat Mapping</h3><p>We investigate marine habitat mapping.</p></div>'
        '<div aria-label="External Research"><h3>Coral Reef Adaptation</h3><p>We study coral reef adaptation.</p></div>'
        '<div class="partner-card"><h3>Ocean Nutrient Cycles</h3><p>We study ocean nutrient cycles.</p></div>'
        '<div><h3>River Delta Settlements</h3><p>A visitor said: “We study river delta settlements.”</p></div>'
        '<div><h3>Wetland Habitat Restoration</h3><blockquote><p>We study wetland habitat restoration.</p></blockquote></div>'
        '<div><h3>Forest Edge Dynamics</h3><p>We do not study forest edge dynamics.</p></div>'
        '<div><h3>Planned Riparian Surveys</h3><p>We will study riparian surveys.</p></div>'
        '<div><h3>Snow Melt Patterns</h3></div><div><p>We examine snow melt patterns.</p></div>'
        '<div><h3>Polar Ice Patterns</h3><p>We study polar ice patterns.</p></div>'
        '</section></div><p>We do not investigate polar ice patterns.</p>'
        '<h2>People</h2><div><h3>Mountain Stream Ecology</h3><p>We study mountain stream ecology.</p></div>'
        '<h2>Visitor Remarks</h2><div><h3>Lake Sediment Trends</h3><p>We study lake sediment trends.</p></div></main>'
    )
    return routes


def test_research_cards_reach_c_with_title_and_parent_evidence(monkeypatch):
    result, diagnostics, _ = run_recovery(monkeypatch, research_card_site())
    topics = {
        "Coastal Habitat Patterns", "Urban Canopy Dynamics", "soil chemistry",
        "freshwater ecosystems", "coastal flooding", "sediment transport",
    }
    assert facts(result, "organization") == {("interest", "research_field", topic, None) for topic in topics}
    assert facts(result, "personal") == {
        ("identity", "name", "Alex Kim", None), ("identity", "role", "Undergraduate Student", None),
    }
    assert result.context.membership.method == "user_confirmed"
    assert diagnostics.gateway_calls == 0
    entities = {entity.entity_id: entity.label for entity in result.context.entities}
    edges = [edge for edge in result.analysis.relationship_graph.edges if edge.kind == "RESEARCHES"]
    assert {entities[edge.to_id] for edge in edges} == topics
    assert all(edge.from_id == result.approval.laboratory_id for edge in edges)
    sources = {item.source_id for item in result.exploration.sources if item.final_url == ABOUT}
    snapshots = {item.snapshot_id for item in result.exploration.snapshots if item.source_id in sources}
    evidence = {item.evidence_id: item for item in result.context.evidence}
    descriptions = {
        "Coastal Habitat Patterns": "We examine how coastal habitats change over time.",
        "Urban Canopy Dynamics": "Urban canopy dynamics shape seasonal cooling.",
    }
    for claim in result.context.claims:
        if claim.content.value in descriptions:
            citations = [evidence[key] for key in claim.evidence_ids]
            assert {item.quote for item in citations} == {claim.content.value, "Research Areas", descriptions[claim.content.value]}
            assert {item.snapshot_id for item in citations} == snapshots


TOPIC_DESCRIPTIONS = {
    "Program Analysis": "This line of research examines how runtime traces expose defects.",
    "Software Repository Mining": "This area studies software repository mining across GitHub projects.",
    "Reliable Storage Systems": "Our work explores recovery from interrupted writes.",
    "Automated Test Generation": "We investigate how execution traces reveal untested cases.",
}


def organization_preparation_site():
    """Synthetic site combining branded headings, introductions, topic cards and site chrome."""
    return {
        MAIN: ('<title>Aster Systems Lab at Northbridge University</title>'
               '<h1>Aster Systems Lab @ Northbridge University</h1>'
               '<nav><a href="people">People</a><a href="publications">Publications</a>'
               '<a href="about">About</a><a href="https://outside.example.org/papers">Publications</a></nav>'
               '<footer><p>Aster Systems Lab at Northbridge University</p>'
               '<p>Copyright 2024. All rights reserved.</p><p>Contact admin@example.org</p>'
               '<nav><a href="legal">Legal</a></nav></footer>'),
        PEOPLE: recovery_site()[PEOPLE],
        PROFILE: ('<h1>Alex Kim</h1><section><h2>Activities</h2><p>Activity: campus workshop</p></section>'
                  '<footer><p>Activity: peer mentoring</p><p>Role: Professor</p></footer>'),
        ABOUT: ('<main><h1>About</h1>'
                '<p>Our lab is a research laboratory at Northbridge University and is led by Dr. Mira Vale.</p>'
                '<p>Our lab was previously led by Dr. Pat Moss.</p>'
                '<p>Our lab is advised by Dr. Pat Moss.</p>'
                '<p>Dr. Pat Moss is Alex Kim\'s advisor.</p>'
                '<p>Our lab is a research laboratory at Borrowed University and is led by Dr. Pat Moss '
                'with email pat@example.org.</p>'
                '<p>Professor Jamie Lee teaches at Another University.</p>'
                '<p>Cedar Lab is led by Dr. Blair Olsen.</p>'
                '<section><h2>Research Areas</h2><div>'
                + ''.join(f'<div class="card"><{tag}>{topic}</{tag}><p>{description}'
                          + (' Contact admin@example.org.' if topic == "Automated Test Generation" else '')
                          + '</p></div>' for (topic, description), tag in zip(
                              TOPIC_DESCRIPTIONS.items(), ("h3", "h3", "h4", "h3"), strict=True,
                          ))
                + '<div><h3>Riley Brooks</h3><p>This area examines runtime traces.</p></div>'
                '<div class="partner-card"><h3>Secure Database Engineering</h3>'
                '<p>This area studies query optimization.</p></div>'
                '<div><h3>Defect Prediction Models</h3><p>This area studies work by Jamie Lee.</p></div>'
                '<div><h3>Casey Systems</h3><p>Casey Systems studies Casey systems design.</p></div>'
                '<div><h3>Energy Capacity Modeling</h3><p>This area studies work by Q Doe.</p></div>'
                '<div><h3>Code Review Automation</h3><p>This area studies GitHub @review-owner.</p></div>'
                '<div><h3>Data Processing Systems</h3><p>This area studies GitHub owner/repo.</p></div>'
                '<div><h3>Code Change Classification</h3><p>This area studies GitHub using an API key sample.</p></div>'
                '<div><h3>Empirical Language Models</h3><p>This area will study patch generation.</p></div>'
                '</div></section></main>'),
        PUBLICATIONS: ('<main><h1>Publications</h1><h2>About</h2>'
                       '<p>Our lab is led by Dr. Bailey Park.</p><p>Authors: Riley Brooks, Jamie Lee</p>'
                       '<a href="publication-detail">About</a>'
                       '<a href="https://outside.example.org/paper">Research</a></main>'),
    }


@pytest.mark.parametrize("member", [False, True])
def test_organization_preparation_recovers_seven_facts_with_original_evidence(monkeypatch, member):
    routes = organization_preparation_site()
    if member:
        result, diagnostics, urls = run_recovery(monkeypatch, routes)
        assert result.context.membership.method == "user_confirmed"
        assert facts(result, "personal") == {
            ("identity", "name", "Alex Kim", None), ("identity", "role", "Undergraduate Student", None),
            ("activity", None, "campus workshop", None),
        }
        assert diagnostics.gateway_calls == 0
    else:
        routes[MAIN] = routes[MAIN].replace('<a href="people">People</a>', '')
        service, wire, clock = ST5["setup"](routes)
        started = service.start(SUBJECT, owner=OWNER, discover=False).state
        result = ST5["drive"](service, ST5["approve"](service, started), clock).result
        urls = tuple(wire.urls)
        assert result.context.membership.status == "unverified"
        assert result.analysis.personal_profile is None
        assert facts(result, "personal") == set()
    assert urls == (ST5["_EXPLORER"]["ROBOTS"], MAIN, *((PEOPLE, PROFILE) if member else ()), ABOUT, PUBLICATIONS)
    ST5["assert_contract"](result)
    assert facts(result, "organization") == {
        ("identity", "name", "Aster Systems Lab", None),
        ("affiliation", "university", "Northbridge University", None),
        ("relationship", "lab_lead", "Dr. Mira Vale", None),
        *(("interest", "research_field", title, None) for title in TOPIC_DESCRIPTIONS),
    }
    lab_id = result.approval.laboratory_id
    entities = {entity.entity_id: entity.label for entity in result.context.entities}
    assert entities[lab_id] == "Aster Systems Lab"
    relations = {(edge.kind, edge.from_id, entities[edge.to_id]) for edge in result.context.relations}
    expected_relations = {
        ("PART_OF", lab_id, "Northbridge University"), ("LED_BY", lab_id, "Dr. Mira Vale"),
        *(("RESEARCHES", lab_id, topic) for topic in TOPIC_DESCRIPTIONS),
    }
    if member:
        expected_relations.add(("MEMBER_OF", result.context.membership.subject_id, entities[lab_id]))
    assert relations == expected_relations
    assert {edge.relation_id for edge in result.analysis.relationship_graph.edges} == {
        edge.relation_id for edge in result.context.relations
    }
    evidence = {item.evidence_id: item for item in result.context.evidence}
    sources = {source.source_id: source.final_url for source in result.exploration.sources}
    snapshots = {item.snapshot_id: sources[item.source_id] for item in result.exploration.snapshots}
    for claim in result.context.claims:
        refs = [evidence[key] for key in claim.evidence_ids]
        for ref in refs:
            assert routes[snapshots[ref.snapshot_id]][ref.start:ref.end] == ref.quote
        quotes = {ref.quote for ref in refs}
        value = claim.content.value
        if value in TOPIC_DESCRIPTIONS:
            assert quotes == {value, "Research Areas", TOPIC_DESCRIPTIONS[value]}
        if value == "Northbridge University":
            assert {snapshots[ref.snapshot_id] for ref in refs} == {MAIN, ABOUT}
            assert "Aster Systems Lab @ Northbridge University" in quotes
            assert "Aster Systems Lab at Northbridge University" in quotes
    assert all(address not in item.quote for item in evidence.values()
               for address in ("admin@example.org", "pat@example.org"))
    assert PUBLICATIONS not in {snapshots[item.snapshot_id] for item in evidence.values()}


def test_seven_organization_facts_compare_both_baselines_on_one_capture(monkeypatch, tmp_path, capsys):
    import live_context_recovery as observation

    _, wire, clock = ST5["setup"](organization_preparation_site())

    class OfflineService(orchestrator_v03.OrchestratorV03):
        def __init__(self, **kwargs):
            super().__init__(network_factory=lambda: wire, clock=clock, wall_clock=clock.utc, wait=clock.wait, **kwargs)

    monkeypatch.setattr(observation, "sleep", clock.wait)
    identity = dict(name=SUBJECT.name, organization=SUBJECT.organization, email=SUBJECT.email.get_secret_value())
    captured, result = observation._observe(
        OfflineService, identity, lambda offer: ("confirm", offer.candidates[0].candidate_id), scope=MAIN,
    )
    requests = tuple(wire.urls)
    primary, additional = tmp_path / "pr40", tmp_path / "intermediate"
    observation._baseline_sources(primary)
    observation._baseline_sources(additional, revision="920a44efad9d7b28a52ad56414f28eef13962aa5")
    monkeypatch.setattr("builtins.input", lambda _: "0")
    metrics = observation._compare(captured, result, primary / "src", observation.ROOT / "src",
                                   additional=additional / "src", review_published=observation._review_published)

    assert tuple(wire.urls) == requests == (ST5["_EXPLORER"]["ROBOTS"], MAIN, PEOPLE, PROFILE, ABOUT, PUBLICATIONS)
    assert metrics["after"]["misattributed_organization_claims"] == 0
    assert "Claim 7:" in capsys.readouterr().out
    for comparison in (metrics, metrics["additional_improvement"]):
        assert comparison["http_requests"] == 6
        assert comparison["both_called_c"]
        assert comparison["retained_personal_facts"] == 3
        assert comparison["retained_personal_evidence"] == comparison["previous_personal_evidence"] == 6
        fields = ("organization_claims", "organization_relations", "personal_claims", "personal_evidence",
                  "graph_nodes", "graph_edges", "unverified_evidence")
        assert tuple(comparison["before"][field] for field in fields) == (0, 0, 3, 6, 2, 1, 0)
        assert tuple(comparison["after"][field] for field in fields) == (8, 6, 3, 6, 8, 7, 0)


@pytest.mark.parametrize("forged", [False, True])
def test_official_footer_recovers_only_adjacent_institution_fields(monkeypatch, forged):
    routes = {
        MAIN: ('<main><h1>Welcome</h1></main><footer><div><p>Aster Systems Lab</p>'
               '<p>Department of Computing</p><p>Northbridge University</p></div>'
               '<div class="partner-card"><p>Different Lab at Other University</p></div>'
               '<address><p>Personal Lab at Borrowed University</p></address>'
               '<article><footer><p>Article Lab at Other University</p></footer></article>'
               '<p>Copyright 2024 Aster Systems Lab</p></footer>'
               '<footer aria-label="Partners"><p>Aster Systems Lab at Northbridge University</p>'
               '<p>Department of External Studies</p></footer>'),
    }
    if forged:
        forge_research_card_quote(monkeypatch, "Northbridge University")
    service, _, clock = ST5["setup"](routes)
    started = service.start(SUBJECT, owner=OWNER, discover=False).state
    result = ST5["drive"](service, ST5["approve"](service, started), clock).result
    ST5["assert_contract"](result)
    assert facts(result, "personal") == set()
    assert facts(result, "organization") == (set() if forged else {
        ("identity", "name", "Aster Systems Lab", None),
        ("affiliation", None, "Department of Computing", None),
        ("affiliation", "university", "Northbridge University", None),
    })


def test_verified_main_footer_prevents_other_lab_inheritance(monkeypatch):
    routes = {
        MAIN: ('<main><h1>Welcome</h1><nav><a href="about">About</a></nav></main>'
               '<footer><p>Aster Systems Lab at Northbridge University</p></footer>'),
        ABOUT: ('<title>Cedar Research Lab</title><main><h1>Cedar Research Lab</h1>'
                '<section><h2>Research Areas</h2><ul><li>Distributed Systems</li></ul></section></main>'),
    }
    service, wire, clock = ST5["setup"](routes)
    started = service.start(SUBJECT, owner=OWNER, discover=False).state
    result = ST5["drive"](service, ST5["approve"](service, started), clock).result
    assert wire.urls[-1] == ABOUT
    assert facts(result, "organization") == {
        ("identity", "name", "Aster Systems Lab", None),
        ("affiliation", "university", "Northbridge University", None),
    }
    assert {item.quote for item in result.context.evidence} == {"Aster Systems Lab at Northbridge University"}


@pytest.mark.parametrize(("branding", "university"), [
    ("Aster Systems Lab at Northbridge University", "Northbridge University"),
    ("Aster Systems Lab @ NORTH", None),
])
def test_visible_brand_does_not_infer_university_from_input(branding, university):
    routes = {MAIN: f"<title>{branding}</title><h1>{branding}</h1>"}
    service, _, clock = ST5["setup"](routes)
    started = service.start(SUBJECT, owner=OWNER, discover=False).state
    result = ST5["drive"](service, ST5["approve"](service, started), clock).result
    expected = {("identity", "name", "Aster Systems Lab", None)}
    if university:
        expected.add(("affiliation", "university", university, None))
    assert facts(result, "organization") == expected
    assert {ref.quote for ref in result.context.evidence} == {branding}


def test_live_observation_limits_transport_to_approved_pages(monkeypatch):
    from live_context_recovery import _limited_observation
    from dfsa.modules.explorer.fetch import FetchProblem
    from dfsa.modules.explorer.transport import PinnedHTTPS

    sent = []
    monkeypatch.setattr(PinnedHTTPS, "request", lambda self, url, **kwargs: sent.append(url))
    settings = _limited_observation(MAIN, (ABOUT, PUBLICATIONS))
    transport = settings["network_factory"]()
    approved = [ST5["_EXPLORER"]["ROBOTS"], MAIN, ABOUT, PUBLICATIONS]
    for url in approved:
        transport.request(url)
    for url in (PEOPLE, ABOUT + "?redirect=1", "https://outside.example.org/paper"):
        with pytest.raises(FetchProblem):
            transport.request(url)
    assert sent == approved
    assert settings["limits"].max_requests == 4
    with pytest.raises(ValueError):
        _limited_observation(MAIN, ("https://outside.example.org/papers",))


@pytest.mark.parametrize("forged_statement", [False, True])
def test_research_card_self_statement_can_substitute_for_word_overlap(monkeypatch, forged_statement):
    routes = research_card_site()
    one = "We investigate archive use in volunteer groups."
    zero = "Our research focuses on how sand moves between coastal inlets."
    routes[ABOUT] = (
        '<main><h2>Research Areas</h2><div>'
        f'<div><h3>Participatory Archive Practices</h3><p>{one}</p></div>'
        f'<div><h3>Comparative Estuary Migration</h3><p>{zero}</p></div>'
        '<div><h3>Riley Brooks</h3><p>We study shoreline changes.</p></div>'
        '<div><h3>Remi Lane Ellis</h3><p>Our research focuses on river channels.</p></div>'
        '<div><h3>Frameworks for River Migration</h3><p>We study sediment movement.</p>'
        '<p>Avery Stone contributed field notes.</p></div>'
        '<div><h3>Models of Barrier Growth</h3><p>We study island formation with Parker Owen.</p></div>'
        '<div><h3>Patterns of Marsh Drainage</h3><p>We study marsh drainage with Avery Stone.</p></div>'
        '<div><h3>Models of Lagoon Evaporation</h3><p>We study salt ponds with jamie lee.</p></div>'
        '<div class="partner-card"><h3>Models of Basin Evolution</h3><p>We study sediment movement.</p></div>'
        '<div aria-label="External Research"><h3>Methods for Current Detection</h3>'
        '<p>We study water velocity.</p></div>'
        '<div><h3>Models of Snow Retention</h3></div><div><h4>Field notes</h4><p>We study winter storms.</p></div>'
        '<div><h3>Dynamics of Seasonal Flooding</h3><p>We do not investigate storm frequency.</p></div>'
        '<div><h3>Methods for Soil Remediation</h3><p>We will study groundwater.</p></div>'
        '<div><h3>Models of Forest Cooling</h3><p>We study shade.</p><p>We plan to study forest cooling.</p></div>'
        '<div><h3>Methods for Temperature Mapping</h3><p>A visitor said: “We study ridge temperatures.”</p></div>'
        '<div><h3>Estuary Field Patterns</h3><p>Archive studies track fish abundance.</p></div>'
        '</div></main>'
    )
    if forged_statement:
        forge_research_card_quote(monkeypatch, zero)
    result, diagnostics, _ = run_recovery(monkeypatch, routes)
    expected = {"Participatory Archive Practices": one}
    if not forged_statement:
        expected["Comparative Estuary Migration"] = zero
    assert facts(result, "organization") == {("interest", "research_field", title, None) for title in expected}
    assert facts(result, "personal") == {
        ("identity", "name", "Alex Kim", None), ("identity", "role", "Undergraduate Student", None),
    }
    assert result.context.membership.method == "user_confirmed"
    assert diagnostics.gateway_calls == 0
    edges = result.analysis.relationship_graph.edges
    nodes = result.analysis.relationship_graph.nodes
    assert len(nodes) == 2 + len(expected) and len(edges) == 1 + len(expected)
    assert sum(edge.kind == "RESEARCHES" for edge in edges) == len(expected)
    evidence = {item.evidence_id: item for item in result.context.evidence}
    for claim in result.context.claims:
        if claim.content.value in expected:
            citations = [evidence[key] for key in claim.evidence_ids]
            assert {item.quote for item in citations} == {claim.content.value, "Research Areas", expected[claim.content.value]}
            assert len({item.snapshot_id for item in citations}) == 1


def forge_research_card_quote(monkeypatch, quote):
    from dataclasses import replace

    from dfsa.modules.profiling import _context_v03

    read_refs = _context_v03._refs

    def mismatched_offsets(page, indices):
        return tuple(replace(span, start=span.start + 1) if span.quote == quote else span
                     for span in read_refs(page, indices))

    monkeypatch.setattr(_context_v03, "_refs", mismatched_offsets)


@pytest.mark.parametrize("quote", ["Research Areas", "Coastal Habitat Patterns"])
def test_research_cards_require_original_title_and_section(monkeypatch, quote):
    forge_research_card_quote(monkeypatch, quote)
    result, _, _ = run_recovery(monkeypatch, research_card_site())
    observed = {value for _, _, value, _ in facts(result, "organization")}
    assert "Coastal Habitat Patterns" not in observed
    assert ("Urban Canopy Dynamics" in observed) == (quote != "Research Areas")


@pytest.mark.parametrize("independent_path", [False, True])
def test_nested_conflicting_publisher_cannot_pass_context_to_descendants(independent_path):
    direct = '<a href="research">Research</a>' if independent_path else ''
    routes = {
        MAIN: f'<h1>Civic Systems Lab</h1><nav><a href="about">About</a>{direct}</nav>',
        ABOUT: ('<main><h1>About</h1><div class="intro"><p>Our lab is called Different Lab.</p></div>'
                '<nav><a href="research">Research</a></nav></main>'),
        RESEARCH: '<h1>Research Areas</h1><ul><li>Distributed Systems</li></ul>',
    }
    service, wire, clock = ST5["setup"](routes)
    started = service.start(SUBJECT, owner=OWNER, discover=False).state
    result = ST5["drive"](service, ST5["approve"](service, started), clock).result
    ST5["assert_contract"](result)
    assert (RESEARCH in wire.urls) == independent_path
    expected = {("identity", "name", "Civic Systems Lab", None)}
    if independent_path:
        expected.add(("interest", "research_field", "Distributed Systems", None))
    assert facts(result, "organization") == expected


@pytest.mark.parametrize("independent_path", [False, True])
def test_fixed_snapshot_does_not_inherit_through_a_stale_link(monkeypatch, independent_path):
    import live_context_recovery as observation
    from dfsa.modules.explorer.runner_v03 import LinkRef

    direct = '<a href="research">Research</a>' if independent_path else ''
    routes = {
        MAIN: f'<h1>Welcome</h1><nav><a href="about">About</a>{direct}</nav>',
        ABOUT: '<h1>About</h1><nav><a href="research">Research</a></nav>',
        RESEARCH: ('<main><h2>Research Areas</h2><ul><li>Distributed Systems</li></ul>'
                   '<div><h3>Coastal Habitat Patterns</h3><p>We study how coastal habitats vary seasonally.</p></div></main>'),
    }
    _, wire, clock = ST5["setup"](routes)

    class OfflineService(orchestrator_v03.OrchestratorV03):
        def __init__(self, **kwargs):
            super().__init__(network_factory=lambda: wire, clock=clock, wall_clock=clock.utc,
                             wait=clock.wait, **kwargs)

    monkeypatch.setattr(observation, "sleep", clock.wait)
    identity = dict(name=SUBJECT.name, organization=SUBJECT.organization, email=SUBJECT.email.get_secret_value())
    captured, live = observation._observe(
        OfflineService, identity, lambda _: pytest.fail("Unexpected member confirmation"), scope=MAIN,
    )
    topics = {"Distributed Systems", "Coastal Habitat Patterns"}
    assert facts(live, "organization") == {("interest", "research_field", topic, None) for topic in topics}
    final = captured["final"]
    about_id = next(record.snapshot.snapshot_id for record in final["store"].sources.values()
                    if record.snapshot.final_url == ABOUT)
    del final["frontier"]._classifications[LinkRef(about_id, 0)]
    context, _, _, sources, snapshots, _ = observation._evaluate(captured)
    assert sources == snapshots == 3
    assert {claim.content.value for claim in context.claims} == (topics if independent_path else set())

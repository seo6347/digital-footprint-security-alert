
from unittest.mock import patch

from dfsa.contracts import NavigationEntry
from dfsa.modules.explorer._types import FetchedHTML
from dfsa.modules.explorer.parsing import parse_html
from dfsa.modules.explorer.transport import SiteScope
from dfsa.modules.profiling.pipeline_v2 import profiling_site_scope, run_profiling
from dfsa.modules.risk.analysis import run_analysis
from dfsa.service import orchestrator


def test_orchestrator_uses_real_profiling_and_analysis(v02_fixtures):
    subject = v02_fixtures["SUBJECT"]
    handlers = v02_fixtures["mock_handlers"]()
    mock_explorer = handlers["run_exploration"]
    member_url = "https://lab.example.org/people/member"
    member_id = "nav_src_member"
    handed_off = []

    def explore(request):
        response = mock_explorer(request)
        original = response.documents[0]
        directory_html = (f'<main><div><a href="{member_url}">{subject.name}</a> Junior Design Engineer'
                          f'<p>University: {subject.organization}</p></div>'
                          '<div><a href="/people/peer">Other Person</a> Senior Engineer'
                          '<p>University: Other University</p></div></main>')
        directory = parse_html(FetchedHTML(original.source_id, original.original_url, original.final_url,
                                           directory_html.encode(), "text/html", "utf-8", 200))
        member_html = (f"<article><h2>{subject.name}</h2><p>University: {subject.organization}</p>"
                       "<p>Advisor: Example Mentor</p></article>")
        member = parse_html(FetchedHTML(member_id, member_url, member_url, member_html.encode(),
                                        "text/html", "utf-8", 200))
        navigation = NavigationEntry(navigation_id="nav_member", source_id=member_id,
                                     parent_source_id=original.source_id, root_source_id=original.source_id,
                                     url=member_url, final_url=member_url, depth=1, status="success")
        return response.model_copy(update={"documents": (directory, member),
                                           "navigation_history": [*response.navigation_history, navigation],
                                           "attempted_source_ids": (*response.attempted_source_ids, member_id)})

    def analyze(request):
        handed_off.append(request.exposures)
        return run_analysis(request)

    handlers.update(run_exploration=explore, run_profiling=run_profiling, run_analysis=analyze)
    with profiling_site_scope(SiteScope("https://lab.example.org/people/")), patch.multiple(orchestrator, **handlers):
        result = orchestrator.run_pipeline(subject)
    assert result.status == "success"
    assert handed_off == [result.exposures]
    role, = [exp for exp in result.exposures if exp.subtype == "role"]
    assert role.value == "Junior Design Engineer"
    assert role.sources[0].evidence == " Junior Design Engineer"
    assert result.personal_profile is not None
    assert any(item.exposure_ids == [role.exposure_id] for item in result.personal_profile.role)
    advisor = next(exp for exp in result.exposures if exp.relation == "advisor")
    assert advisor.subtype == "advisor"
    assert any(edge.relation == "ADVISED_BY" and advisor.exposure_id in edge.exposure_ids
               for edge in result.relationship_graph.edges)

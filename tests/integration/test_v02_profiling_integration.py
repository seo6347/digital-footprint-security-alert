
from unittest.mock import patch

from dfsa.modules.explorer._types import FetchedHTML
from dfsa.modules.explorer.parsing import parse_html
from dfsa.modules.profiling.pipeline_v2 import run_profiling
from dfsa.modules.risk.analysis import run_analysis
from dfsa.service import orchestrator


def test_orchestrator_uses_real_profiling_and_analysis(v02_fixtures):
    subject = v02_fixtures["SUBJECT"]
    handlers = v02_fixtures["mock_handlers"]()
    mock_explorer = handlers["run_exploration"]

    def explore(request):
        response = mock_explorer(request)
        original = response.documents[0]
        html = (f"<article><h2>{subject.name}</h2><p>University: {subject.organization}</p>"
                "<p>Advisor: Example Mentor</p></article>")
        document = parse_html(FetchedHTML(original.source_id, original.original_url, original.final_url,
                                          html.encode(), "text/html", "utf-8", 200))
        return response.model_copy(update={"documents": (document,)})

    handlers.update(run_exploration=explore, run_profiling=run_profiling, run_analysis=run_analysis)
    with patch.multiple(orchestrator, **handlers):
        result = orchestrator.run_pipeline(subject)
    assert result.status == "success"
    advisor = next(exp for exp in result.exposures if exp.relation == "advisor")
    assert advisor.subtype == "advisor"
    assert any(edge.relation == "ADVISED_BY" and advisor.exposure_id in edge.exposure_ids
               for edge in result.relationship_graph.edges)

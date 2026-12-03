import json
from datetime import datetime, timedelta, tzinfo
from pathlib import Path

import pytest
from pydantic import TypeAdapter, ValidationError

from dfsa.contracts import Subject as V02Subject
from dfsa.contracts.v03 import (
    AnalysisRequest, ApprovalInput, ApprovedTargetMatch, ConfirmationRequest, ConfirmationResponse, DFSAResult,
    DiscoveryReport, ErrorDetail, ExplorationReport, LaboratoryApproval, MemberConfirmationOffer, Membership, MembershipStatus,
    ProfilingRequest, ProfilingResponse, SessionState, SubjectInput, TemporalMeaning, validate_confirmation,
)


def fixture(name):
    path = Path(__file__).parents[1] / "fixtures" / "v03" / f"{name}.json"
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize(("model", "name"), [
    (AnalysisRequest, "analysis_relations_only"),
    (SessionState, "awaiting_member_confirmation"),
    (ProfilingResponse, "profiling_needs_confirmation"),
    (DFSAResult, "direct_organization_only"),
    (DFSAResult, "success"),
])
def test_public_fixture_round_trip(model, name):
    parsed = model.model_validate(fixture(name))
    assert model.model_validate_json(parsed.model_dump_json()) == parsed


@pytest.mark.parametrize("address", ["Alice@EXAMPLE.ORG", "Cafe\u0301@example.org", "alice+lab@example.org"])
def test_v03_email_is_required_preserved_locally_and_excluded_from_serialization(address):
    subject = SubjectInput(name="Alice Kim", organization="Example University", email=address)
    assert subject.email.get_secret_value() == address
    assert "email" not in subject.model_dump()
    assert address not in repr(subject)
    assert V02Subject(name=subject.name, organization=subject.organization).email is None


@pytest.mark.parametrize("fields", [
    {}, {"email": None}, {"email": ["a@example.org"]}, {"email": "Alice <a@example.org>"},
    {"email": "a@example.org,b@example.org"}, {"email": "not an email"}, {"email": " a@example.org "},
])
def test_invalid_email_inputs(fields):
    with pytest.raises(ValidationError):
        SubjectInput(name="Alice Kim", organization="Example University", **fields)


@pytest.mark.parametrize(("status", "outcome", "match"), [
    ("not_run", "not_run", "not_applicable"),
    ("success", "not_found", "not_matched"),
    ("failed", "indeterminate", "indeterminate"),
    ("partial_success", "indeterminate", "indeterminate"),
])
def test_direct_analysis_is_independent_of_discovery(status, outcome, match):
    payload = fixture("direct_organization_only")
    history = payload["discoverability"]
    history.update(status=status, outcome=outcome, candidates=[], results=[])
    if status == "not_run":
        history["queries"] = []
    if status == "failed":
        history["queries"][0]["status"] = "failed"
    if status == "partial_success":
        history["queries"].append({
            "query_id": "q_02", "variant": "verified_abbreviation", "text": "Alice Kim EU",
            "provider": "serpapi", "status": "failed",
        })
    payload["approved_target_match"] = match
    result = DFSAResult.model_validate(payload)
    assert result.analysis.organization_context
    assert not result.affiliated_laboratory_discovered


def test_approved_target_differs_from_candidate_discovery_and_needs_membership():
    success = DFSAResult.model_validate(fixture("success"))
    elsewhere = DFSAResult.model_validate(fixture("direct_organization_only"))
    assert success.affiliated_laboratory_discovered
    assert elsewhere.discoverability.outcome == "found"
    assert elsewhere.approved_target_match == ApprovedTargetMatch.NOT_MATCHED
    assert not elsewhere.affiliated_laboratory_discovered
    payload = fixture("direct_organization_only")
    payload["discoverability"] = fixture("success")["discoverability"]
    payload["approved_target_match"] = "matched"
    assert not DFSAResult.model_validate(payload).affiliated_laboratory_discovered


@pytest.mark.parametrize("change", ["missing_query", "duplicate_query", "wrong_site", "status"])
def test_discovery_rejects_bad_history(change):
    payload = fixture("success")["discoverability"]
    if change == "missing_query":
        payload["results"][0]["discovered_by"][0]["query_id"] = "q_other"
    elif change == "duplicate_query":
        payload["queries"].append(dict(payload["queries"][0], query_id="q_02", variant="verified_abbreviation"))
    elif change == "wrong_site":
        payload["results"][0]["url"] = "https://other.example.org/group/"
    else:
        payload["outcome"] = "not_found"
    with pytest.raises(ValidationError):
        DiscoveryReport.model_validate(payload)


@pytest.mark.parametrize("scope", [
    "https://lab.example.org/other/", "https://lab.example.org/group", "https://foreign.example.org/group/",
    "https://lab.example.org/group/?token=secret", "https://user@lab.example.org/group/",
    "https://lab.example.org/a/%2f/group/", "http://lab.example.org/group/", "https://127.0.0.1/group/",
])
def test_approval_rejects_out_of_scope_or_unsafe_main_url(scope):
    payload = fixture("success")["approval"]
    payload["scope_url"] = scope
    with pytest.raises(ValidationError):
        LaboratoryApproval.model_validate(payload)


def test_approval_input_scopes_by_origin():
    adapter = TypeAdapter(ApprovalInput)
    base = {"scope_url": "https://lab.example.org/group/"}
    adapter.validate_python(dict(base, origin="direct_url"))
    adapter.validate_python(dict(base, origin="search_candidate", candidate_id="lab_01"))
    with pytest.raises(ValidationError):
        adapter.validate_python(dict(base, origin="direct_url", candidate_id="lab_01"))
    with pytest.raises(ValidationError):
        adapter.validate_python(dict(base, origin="search_candidate"))


def reply(session, action="confirm", **updates):
    payload = dict(schema_version="v0.3", request_id=session.request_id, revision=session.revision,
                   action=action, candidate_id=None if action == "defer" else "member_01")
    return ConfirmationResponse.model_validate(payload | updates)


@pytest.fixture
def pending_membership():
    return Membership.model_validate(confirmation_profiling_payload()["membership"])


@pytest.mark.parametrize("action", ["confirm", "reject", "defer"])
def test_confirmation_represents_distinct_user_actions(action, pending_membership):
    session = SessionState.model_validate(fixture("awaiting_member_confirmation"))
    selected = validate_confirmation(reply(session, action), session.confirmation, pending_membership)
    assert (selected is None) == (action == "defer")
    if selected is not None:
        assert selected.candidate_id == "member_01"


@pytest.mark.parametrize("updates", [
    {"revision": 1}, {"request_id": "req_other"}, {"candidate_id": "lab_01"}, {"candidate_id": "member_other"},
])
def test_confirmation_rejects_foreign_stale_or_unoffered_replies(updates, pending_membership):
    session = SessionState.model_validate(fixture("awaiting_member_confirmation"))
    with pytest.raises(ValueError):
        validate_confirmation(reply(session, **updates), session.confirmation, pending_membership)


def test_confirmation_cannot_override_conflict(pending_membership):
    session = SessionState.model_validate(fixture("awaiting_member_confirmation"))
    conflict = pending_membership.model_copy(update={"status": MembershipStatus.CONFLICT})
    with pytest.raises(ValueError, match="not eligible"):
        validate_confirmation(reply(session), session.confirmation, conflict)


@pytest.mark.parametrize("changes", [
    {"revision": 3}, {"phase": "running"}, {"phase": "completed"},
])
def test_state_rejects_contradictory_confirmation_phase(changes):
    with pytest.raises(ValidationError):
        SessionState.model_validate(fixture("awaiting_member_confirmation") | changes)


def test_b_request_and_response_preserve_confirmation_method_and_evidence(pending_membership):
    session = SessionState.model_validate(fixture("awaiting_member_confirmation"))
    payload = fixture("analysis_relations_only")
    context = payload.pop("context")
    base_request = ProfilingRequest.model_validate(payload)
    response = ProfilingResponse.model_validate({
        "schema_version": "v0.3", "request_id": session.request_id, "status": "success", "context": context,
    })
    with pytest.raises(ValueError, match="accepted confirmation"):
        response.validate_against(base_request)
    for action in ("confirm", "reject", "defer"):
        request = ProfilingRequest.model_validate(dict(
            payload, membership=pending_membership, membership_evidence=session.confirmation.evidence,
            candidate_offer=fixture("profiling_needs_confirmation")["candidate_offer"], confirmation_offer=session.confirmation,
            confirmation_response=reply(session, action),
        ))
        if action == "confirm":
            response.validate_against(request)
            replaced = fixture("analysis_relations_only")["context"]
            replaced["evidence"][0]["quote"] = "A different passage."
            forged = ProfilingResponse.model_validate({
                "schema_version": "v0.3", "request_id": session.request_id,
                "status": "success", "context": replaced,
            })
            with pytest.raises(ValueError, match="same complete record"):
                forged.validate_against(request)
        else:
            with pytest.raises(ValueError, match="accepted confirmation"):
                response.validate_against(request)
    context["membership"]["method"] = "web_exact_email"
    web_response = ProfilingResponse.model_validate({
        "schema_version": "v0.3", "request_id": session.request_id, "status": "success", "context": context,
    })
    web_response.validate_against(base_request)


def test_b_request_checks_existing_membership_evidence_references():
    payload = fixture("analysis_relations_only")
    context = payload.pop("context")
    payload["membership"] = context["membership"]
    with pytest.raises(ValidationError, match="Previous membership"):
        ProfilingRequest.model_validate(payload)
    payload["membership_evidence"] = [context["evidence"][0]]
    request = ProfilingRequest.model_validate(payload)
    response = ProfilingResponse.model_validate({
        "schema_version": "v0.3", "request_id": request.request_id, "status": "success", "context": context,
    })
    response.validate_against(request)

def test_dom_ref_accepts_the_same_source_with_an_http_parent():
    payload = fixture("success")["exploration"]
    payload["snapshots"].append(dict(payload["snapshots"][0], snapshot_id="snap_dom",
                                     method="rendered_dom", parent_snapshot_id="snap_lab"))
    report = ExplorationReport.model_validate(payload)
    report.validate_against(LaboratoryApproval.model_validate(fixture("success")["approval"]))


@pytest.mark.parametrize("change", ["no_parent", "foreign_parent", "wrong_source", "over_budget"])
def test_exploration_rejects_invalid_metadata(change):
    exploration = fixture("success")["exploration"]
    if change == "over_budget":
        exploration["budget"]["requests_used"] = 41
    else:
        dom = dict(exploration["snapshots"][0], snapshot_id="snap_dom", method="rendered_dom")
        if change != "no_parent":
            dom["parent_snapshot_id"] = "snap_other" if change == "foreign_parent" else "snap_lab"
        if change == "wrong_source":
            dom["source_id"] = "src_other"
            exploration["sources"].append(dict(exploration["sources"][0], source_id="src_other"))
        exploration["snapshots"].append(dom)
    with pytest.raises(ValidationError):
        ExplorationReport.model_validate(exploration)


@pytest.mark.parametrize("change", ["snapshot", "location", "evidence", "ownership", "subject", "laboratory",
                                     "scope", "owner", "profile_scope", "relation", "membership",
                                     "graph", "risk", "recommendation", "method", "status"])
def test_final_result_rejects_bad_cross_references(change):
    payload = fixture("success")
    context, analysis = payload["context"], payload["analysis"]
    changes = {
        "snapshot": (context["evidence"][0], "snapshot_id", "snap_other"),
        "location": (context["evidence"][0], "end", 0),
        "evidence": (context["claims"][0], "evidence_ids", ["ev_other"]),
        "ownership": (context["claims"][0], "ownership_ids", []),
        "subject": (payload["subject"], "subject_id", "ent_other"),
        "laboratory": (payload["approval"], "laboratory_id", "ent_other"),
        "scope": (payload["exploration"]["sources"][0], "final_url", "https://lab.example.org/group-other/"),
        "owner": (context["claims"][1], "owner_id", "ent_subject"),
        "profile_scope": (analysis["personal_profile"], "claim_ids", ["claim_field"]),
        "relation": (context["relations"][1], "from_id", "ent_subject"),
        "membership": (context["membership"], "status", "conflict"),
        "graph": (analysis["relationship_graph"]["edges"][1], "kind", "LED_BY"),
        "risk": (analysis["security_risk_awareness"][0], "relation_ids", ["rel_part"]),
        "recommendation": (analysis["security_recommendations"][0], "claim_ids", ["claim_activity"]),
        "method": (analysis["personal_profile"], "membership_method", "web_exact_email"),
        "status": (payload, "status", "limited"),
    }
    target, key, value = changes[change]
    target[key] = value
    with pytest.raises(ValidationError):
        DFSAResult.model_validate(payload)


def test_extension_is_visible_with_evidence_but_not_accepted_for_a_risk_rule():
    payload = fixture("success")
    extension = payload["context"]["claims"][2]
    extension.update(owner_id="ent_subject", ownership_ids=["own_activity"], evidence_ids=["ev_activity"])
    payload["context"]["evidence"] = [
        item for item in payload["context"]["evidence"] if item["evidence_id"] != "ev_extension"
    ]
    payload["analysis"]["organization_context"]["claim_ids"].remove("claim_catalogue")
    payload["analysis"]["personal_profile"]["claim_ids"].append("claim_catalogue")
    DFSAResult.model_validate(payload)
    payload["analysis"]["security_risk_awareness"][0]["claim_ids"] = ["claim_catalogue"]
    with pytest.raises(ValidationError, match="Analysis claim"):
        DFSAResult.model_validate(payload)


@pytest.mark.parametrize("fields", [
    {"content": {"kind": "extension", "label": "Resources", "value": ""}},
    {"content": {"kind": "extension", "label": "Resources", "value": "Catalogue", "type": "unknown"}},
    {"content": {"kind": "taxonomy", "type": "new_type", "value": "Catalogue"}},
    {"evidence_ids": []},
])
def test_extension_requires_closed_schema_and_evidence(fields):
    payload = fixture("success")
    payload["context"]["claims"][2].update(fields)
    with pytest.raises(ValidationError):
        DFSAResult.model_validate(payload)


def test_unverified_membership_cannot_be_published_as_personal_analysis():
    payload = fixture("direct_organization_only")
    payload["analysis"]["personal_profile"] = {"membership_method": "user_confirmed"}
    with pytest.raises(ValidationError, match="membership method"):
        DFSAResult.model_validate(payload)


@pytest.mark.parametrize(("kind", "start", "end", "valid"), [
    ("period", "2023-05", "2023", True), ("as_of", "2024-02-29", None, True),
    ("event", "2023-02-29", None, False), ("period", "2024", "2023-12", False),
    ("event", "2024", "2025", False),
])
def test_temporal_ref_preserves_precision(kind, start, end, valid):
    if valid:
        assert TemporalMeaning(kind=kind, start=start, end=end).start == start
    else:
        with pytest.raises(ValidationError):
            TemporalMeaning(kind=kind, start=start, end=end)


def test_unreferenced_entities_and_evidence_are_not_publishable():
    payload = fixture("success")
    context = payload["context"]
    context["entities"].append({"entity_id": "ent_other", "kind": "person", "label": "Unrelated"})
    with pytest.raises(ValidationError, match="entities must appear"):
        DFSAResult.model_validate(payload)
    context["entities"].pop()
    context["evidence"].append(dict(context["evidence"][0], evidence_id="ev_other"))
    with pytest.raises(ValidationError, match="evidence used"):
        DFSAResult.model_validate(payload)


def confirmation_profiling_payload():
    session = fixture("awaiting_member_confirmation")
    offer = session["confirmation"]
    payload = fixture("analysis_relations_only")
    context = payload.pop("context")
    payload.update(
        membership=dict(context["membership"], status="needs_confirmation", method=None),
        membership_evidence=[offer["evidence"][0].copy()],
        candidate_offer=fixture("profiling_needs_confirmation")["candidate_offer"],
        confirmation_offer=offer,
        confirmation_response={
            "schema_version": session["schema_version"], "request_id": session["request_id"],
            "revision": session["revision"], "action": "confirm", "candidate_id": "member_01",
        },
    )
    return payload


def test_review_regression_f1_rejects_rebound_confirmation_evidence_id():
    payload = confirmation_profiling_payload()
    payload["confirmation_offer"]["evidence"][0]["quote"] = "A different synthetic passage."
    with pytest.raises(ValidationError):
        ProfilingRequest.model_validate(payload)


def test_review_regression_f2_rejects_institutional_evidence_for_personal_claim():
    payload = fixture("success")
    payload["context"]["claims"][0]["evidence_ids"] = ["ev_field"]
    with pytest.raises(ValidationError):
        DFSAResult.model_validate(payload)


@pytest.mark.parametrize(("model", "name"), [
    (AnalysisRequest, "analysis_relations_only"), (DFSAResult, "success"),
])
def test_review_regression_f3_rejects_preapproval_snapshot(model, name):
    payload = fixture(name)
    acquisition = payload["exploration"] if model is DFSAResult else payload
    acquisition["snapshots"][0]["captured_at"] = "2026-12-02T23:59:00Z"
    with pytest.raises(ValidationError):
        model.model_validate(payload)


def test_review_regression_f4_rejects_dangling_membership_in_running_session():
    payload = fixture("awaiting_member_confirmation")
    payload["phase"] = "running"
    payload.pop("confirmation")
    payload.pop("exploration")
    payload["membership"] = {
        "subject_id": payload["subject"]["subject_id"], "laboratory_id": payload["approval"]["laboratory_id"],
        "status": "verified", "method": "user_confirmed", "evidence_ids": ["ev_missing"],
    }
    with pytest.raises(ValidationError):
        SessionState.model_validate(payload)


def test_review_regression_f5_rejects_partial_profiling_without_b_errors():
    payload = fixture("success")
    payload["stages"]["profiling"] = payload["status"] = "partial_success"
    with pytest.raises(ValidationError):
        DFSAResult.model_validate(payload)


@pytest.mark.parametrize("change", [
    {"snapshot_id": "snap_other"}, {"block_id": 99}, {"text_id": 99},
    {"text_id": None, "attribute": "alt"}, {"start": 4, "end": 41},
])
def test_confirmation_rejects_evidence_record_conflicts_beyond_the_quote(change):
    payload = confirmation_profiling_payload()
    payload["snapshots"].append(dict(payload["snapshots"][0], snapshot_id="snap_other"))
    payload["confirmation_offer"]["evidence"][0].update(change)
    with pytest.raises(ValidationError, match="same complete record"):
        ProfilingRequest.model_validate(payload)


def test_confirmation_accepts_the_same_complete_record_in_both_lists():
    request = ProfilingRequest.model_validate(confirmation_profiling_payload())
    assert request.membership_evidence == request.confirmation_offer.evidence
    context = fixture("analysis_relations_only")["context"]
    response = ProfilingResponse(
        schema_version=request.schema_version, request_id=request.request_id, status="success", context=context,
    )
    response.validate_against(request)


def test_confirmation_rejects_substituting_a_new_evidence_id():
    request = ProfilingRequest.model_validate(confirmation_profiling_payload())
    context = fixture("analysis_relations_only")["context"]
    context["evidence"][0]["evidence_id"] = "ev_new"
    context["membership"]["evidence_ids"] = ["ev_new"]
    context["relations"][0]["evidence_ids"] = ["ev_new"]
    response = ProfilingResponse(
        schema_version=request.schema_version, request_id=request.request_id, status="success", context=context,
    )
    with pytest.raises(ValueError, match="retain the accepted confirmation evidence IDs"):
        response.validate_against(request)


def test_resumed_membership_cannot_rebind_evidence_even_after_the_offer_is_gone():
    payload = fixture("analysis_relations_only")
    context = payload.pop("context")
    payload.update(membership=context["membership"], membership_evidence=[context["evidence"][0].copy()])
    request = ProfilingRequest.model_validate(payload)
    context["evidence"][0]["block_id"] += 1
    response = ProfilingResponse(
        schema_version=request.schema_version, request_id=request.request_id, status="success", context=context,
    )
    with pytest.raises(ValueError, match="same complete record"):
        response.validate_against(request)


@pytest.mark.parametrize("evidence_ids", [["ev_other_member"], ["ev_field", "ev_part"]])
def test_personal_claim_requires_evidence_from_its_declared_region(evidence_ids):
    payload = fixture("success")
    context = payload["context"]
    if "ev_other_member" in evidence_ids:
        context["evidence"].append(dict(
            context["evidence"][0], evidence_id="ev_other_member", block_id=10, text_id=12,
            start=300, end=338, quote="Another member presented at a seminar.",
        ))
    context["claims"][0]["evidence_ids"] = evidence_ids
    with pytest.raises(ValidationError, match="from each referenced ownership region"):
        DFSAResult.model_validate(payload)


def test_personal_claim_can_combine_evidence_from_multiple_child_blocks():
    payload = fixture("success")
    context = payload["context"]
    context["evidence"][-1]["block_id"] = 5
    child = dict(context["evidence"][-1], evidence_id="ev_child", block_id=6, text_id=5)
    child.update(start=300, end=332, quote="The seminar took place in April.")
    context["evidence"].append(child)
    context["ownerships"][0]["region_evidence_ids"].append("ev_child")
    context["claims"][0]["evidence_ids"].extend(["ev_child", "ev_field"])
    result = DFSAResult.model_validate(payload)
    assert result.context.claims[0].evidence_ids == ["ev_activity", "ev_child", "ev_field"]


def test_profile_region_cannot_register_evidence_from_a_different_snapshot():
    payload = fixture("success")
    snapshots = payload["exploration"]["snapshots"]
    snapshots.append(dict(snapshots[0], snapshot_id="snap_other"))
    payload["context"]["evidence"][-1]["snapshot_id"] = "snap_other"
    payload["context"]["ownerships"][0]["evidence_ids"] = ["ev_member"]
    with pytest.raises(ValidationError, match="Profile region evidence must belong to the ownership snapshot"):
        DFSAResult.model_validate(payload)


def test_personal_relation_cannot_use_a_different_ownership_region():
    payload = fixture("success")
    context = payload["context"]
    context["entities"].append({"entity_id": "ent_activity", "kind": "activity", "label": "Example seminar"})
    context["evidence"].append(dict(
        context["evidence"][-1], evidence_id="ev_other", block_id=9, text_id=9,
        start=400, end=438, quote="Alice Kim co-organizes a reading group.",
    ))
    context["ownerships"].append(dict(
        context["ownerships"][0], ownership_id="own_other", region_block_id=8,
        evidence_ids=["ev_other"], region_evidence_ids=["ev_other"],
    ))
    relation = {
        "relation_id": "rel_activity", "kind": "PARTICIPATED_IN", "from_id": "ent_subject",
        "to_id": "ent_activity", "evidence_ids": ["ev_activity"], "ownership_ids": ["own_activity"],
    }
    context["relations"].append(relation)
    DFSAResult.model_validate(payload)
    relation["ownership_ids"] = ["own_other"]
    with pytest.raises(ValidationError, match="from each referenced ownership region"):
        DFSAResult.model_validate(payload)


@pytest.mark.parametrize("captured_at", ["2026-12-03T01:00:01Z", "2026-12-03T10:00:00+09:00"])
def test_http_and_dom_acquisition_accept_approval_instant_and_later(captured_at):
    payload = fixture("success")
    exploration = payload["exploration"]
    exploration["snapshots"][0]["captured_at"] = captured_at
    exploration["snapshots"].append(dict(
        exploration["snapshots"][0], snapshot_id="snap_dom", method="rendered_dom", parent_snapshot_id="snap_lab",
    ))
    DFSAResult.model_validate(payload)


def test_dom_cannot_be_captured_before_approval_or_its_http_parent():
    payload = fixture("success")
    exploration = payload["exploration"]
    before = "2026-12-03T09:59:59+09:00"
    exploration["snapshots"].append(dict(
        exploration["snapshots"][0], snapshot_id="snap_dom", method="rendered_dom", parent_snapshot_id="snap_lab",
        captured_at=before,
    ))
    with pytest.raises(ValidationError, match="earlier or simultaneous HTTP snapshot"):
        DFSAResult.model_validate(payload)
    exploration["snapshots"][0]["captured_at"] = before
    with pytest.raises(ValidationError, match="at or after laboratory approval"):
        DFSAResult.model_validate(payload)


def test_profiling_input_also_rejects_preapproval_snapshots():
    payload = confirmation_profiling_payload()
    payload["snapshots"][0]["captured_at"] = "2026-12-03T09:59:59+09:00"
    with pytest.raises(ValidationError, match="at or after laboratory approval"):
        ProfilingRequest.model_validate(payload)


@pytest.mark.parametrize("method", [None, "web_exact_email", "user_confirmed"])
def test_running_session_reports_progress_without_exposing_evidence_refs(method):
    payload = fixture("awaiting_member_confirmation")
    payload["phase"] = "running"
    payload.pop("confirmation")
    payload["membership"] = None if method is None else {"status": "verified", "method": method}
    session = SessionState.model_validate_json(json.dumps(payload))
    expected = None if method is None else {"status": "verified", "method": method}
    assert session.model_dump(mode="json")["membership"] == expected


def test_running_session_cannot_publish_a_membership_that_needs_confirmation():
    payload = fixture("awaiting_member_confirmation")
    payload["phase"] = "running"
    payload.pop("confirmation")
    with pytest.raises(ValidationError, match="corresponding session phase"):
        SessionState.model_validate(payload)


def test_completed_session_summary_must_agree_with_the_complete_membership():
    payload = fixture("awaiting_member_confirmation")
    payload.pop("confirmation")
    payload.update(phase="completed", result=fixture("success"),
                   membership={"status": "verified", "method": "user_confirmed"})
    session = SessionState.model_validate(payload)
    assert session.result.context.membership.evidence_ids == ["ev_member"]
    payload["membership"]["method"] = "web_exact_email"
    with pytest.raises(ValidationError, match="summary disagrees"):
        SessionState.model_validate(payload)


@pytest.mark.parametrize("origin", ["discoverability", "exploration", "analysis", "service"])
def test_other_stage_errors_do_not_count_as_profiling_errors(origin):
    payload = fixture("success")
    payload["stages"]["profiling"] = payload["status"] = "partial_success"
    error = {"stage": "discovery" if origin == "discoverability" else origin,
             "code": "synthetic_timeout", "message": "Stage timed out", "retryable": True}
    if origin == "service":
        payload["errors"] = [error]
    else:
        payload[origin].update(status="partial_success", errors=[error])
        if origin != "discoverability":
            payload["stages"][origin] = "partial_success"
    with pytest.raises(ValidationError, match="Profiling stage status"):
        DFSAResult.model_validate(payload)


@pytest.mark.parametrize(("name", "profiling", "with_error"), [
    ("success", "success", False), ("success", "partial_success", True),
    ("direct_organization_only", "limited", False),
    ("direct_organization_only", "partial_success", True),
    ("direct_organization_only", "failed", True),
])
def test_final_and_b_response_agree_about_profiling_status(name, profiling, with_error):
    payload = fixture(name)
    error = {"stage": "profiling", "code": "b_timeout", "message": "Profiling timed out", "retryable": True}
    errors = [error] if with_error else []
    payload["profiling_errors"] = errors
    payload["stages"]["profiling"] = profiling
    if profiling == "failed":
        payload.update(context=None, analysis=None)
        payload["stages"]["analysis"] = "skipped"
    payload["status"] = profiling
    response = ProfilingResponse(
        schema_version=payload["schema_version"], request_id=payload["request_id"],
        status=profiling, context=payload["context"], errors=errors,
    )
    result = DFSAResult.model_validate(payload)
    assert result.stages.profiling.value == response.status.value
    assert result.profiling_errors == response.errors
    payload["status"] = "success" if with_error else "partial_success"
    with pytest.raises(ValidationError, match="Final status"):
        DFSAResult.model_validate(payload)


@pytest.mark.parametrize("prior_confirmation", [False, True])
def test_fix2_f1_cannot_switch_method_and_replace_confirmed_evidence(prior_confirmation):
    payload = fixture("analysis_relations_only")
    context = payload.pop("context")
    if prior_confirmation:
        payload.update(membership=context["membership"], membership_evidence=[context["evidence"][0].copy()])
    else:
        payload = confirmation_profiling_payload()
    request = ProfilingRequest.model_validate(payload)
    context["membership"].update(method="web_exact_email", evidence_ids=["ev_replacement"])
    context["evidence"][0]["evidence_id"] = "ev_replacement"
    context["relations"][0]["evidence_ids"] = ["ev_replacement"]
    response = ProfilingResponse(
        schema_version=request.schema_version, request_id=request.request_id, status="success", context=context,
    )
    with pytest.raises(ValueError, match="must keep the user_confirmed method"):
        response.validate_against(request)


class FallBackZone(tzinfo):
    """Model the repeated 01:00 hour at the end of daylight saving time."""

    def utcoffset(self, value):
        return timedelta(hours=-5 if value.fold else -4)

    def dst(self, value):
        return timedelta(hours=0 if value.fold else 1)


@pytest.mark.parametrize(("model", "name"), [
    (ProfilingRequest, "analysis_relations_only"),
    (AnalysisRequest, "analysis_relations_only"),
    (DFSAResult, "success"),
])
def test_fix2_f3_compares_fold_by_instant_at_each_boundary(model, name):
    zone = FallBackZone()
    payload = fixture(name)
    if model is ProfilingRequest:
        payload.pop("context")
    acquisition = payload["exploration"] if model is DFSAResult else payload
    payload["approval"]["approved_at"] = datetime(2026, 11, 1, 1, 30, tzinfo=zone, fold=1)
    acquisition["snapshots"][0]["captured_at"] = datetime(2026, 11, 1, 1, 45, tzinfo=zone, fold=0)
    with pytest.raises(ValidationError, match="at or after laboratory approval"):
        model.model_validate(payload)

    payload["approval"]["approved_at"] = datetime(2026, 11, 1, 1, 30, tzinfo=zone, fold=0)
    acquisition["snapshots"][0]["captured_at"] = datetime(2026, 11, 1, 1, 15, tzinfo=zone, fold=1)
    model.model_validate(payload)


def test_fix2_f3_rejects_dom_earlier_than_its_http_parent_by_instant():
    zone = FallBackZone()
    payload = fixture("success")
    payload["approval"]["approved_at"] = "2026-11-01T04:00:00Z"
    snapshots = payload["exploration"]["snapshots"]
    snapshots[0]["captured_at"] = datetime(2026, 11, 1, 1, 30, tzinfo=zone, fold=1)
    snapshots.append(dict(snapshots[0], snapshot_id="snap_dom", method="rendered_dom",
                          parent_snapshot_id="snap_lab",
                          captured_at=datetime(2026, 11, 1, 1, 45, tzinfo=zone, fold=0)))
    with pytest.raises(ValidationError, match="earlier or simultaneous HTTP snapshot"):
        DFSAResult.model_validate(payload)


def test_fix2_f5_cannot_copy_discovery_query_error_into_profiling():
    payload = fixture("success")
    error = {"stage": "discovery", "code": "query_timeout", "message": "Discovery query timed out", "retryable": True,
             "query_id": payload["discoverability"]["queries"][0]["query_id"]}
    payload["discoverability"].update(status="partial_success", errors=[error])
    payload["stages"]["profiling"] = payload["status"] = "partial_success"
    payload["profiling_errors"] = [error]
    with pytest.raises(ValidationError, match="profiling errors must originate"):
        DFSAResult.model_validate(payload)
    payload["profiling_errors"] = [dict(error, stage="profiling")]
    with pytest.raises(ValidationError, match="Only Discovery errors may reference a query"):
        DFSAResult.model_validate(payload)


def test_fix2_f6_can_return_pending_member_candidates():
    payload = fixture("analysis_relations_only")
    payload.pop("context")
    request = ProfilingRequest.model_validate(payload)
    response = ProfilingResponse.model_validate(fixture("profiling_needs_confirmation"))
    response.validate_against(request)
    assert response.candidate_offer.candidates[0].evidence_ids == ["ev_member"]


def test_fix2_f6_connects_offer_publication_and_confirmation_resume():
    session = fixture("awaiting_member_confirmation")
    payload = fixture("analysis_relations_only")
    accepted_context = payload.pop("context")
    request = ProfilingRequest.model_validate(payload)
    pending = ProfilingResponse.model_validate(fixture("profiling_needs_confirmation"))
    pending.validate_against(request)
    published = ConfirmationRequest(revision=session["revision"], **pending.candidate_offer.model_dump())
    published.validate_against(pending.candidate_offer)
    assert published == SessionState.model_validate(session).confirmation
    confirmed = ConfirmationResponse(
        schema_version=published.schema_version, request_id=published.request_id, revision=published.revision,
        action="confirm", candidate_id=published.candidates[0].candidate_id,
    )
    resume = ProfilingRequest(
        **payload, membership=pending.context.membership, membership_evidence=pending.context.evidence,
        candidate_offer=pending.candidate_offer, confirmation_offer=published, confirmation_response=confirmed,
    )
    result = ProfilingResponse(
        schema_version=resume.schema_version, request_id=resume.request_id, status="success", context=accepted_context,
    )
    result.validate_against(resume)
    assert result.context.membership.method.value == "user_confirmed"
    assert result.context.membership.evidence_ids == published.candidates[0].evidence_ids


@pytest.mark.parametrize("prior_confirmation", [False, True])
@pytest.mark.parametrize("outcome", ["additional_evidence", "conflict", "limited"])
def test_fix2_f1_supports_additional_evidence_and_later_contradiction(prior_confirmation, outcome):
    payload = fixture("analysis_relations_only")
    context = payload.pop("context")
    if prior_confirmation:
        payload.update(membership=context["membership"], membership_evidence=[context["evidence"][0].copy()])
    else:
        payload = confirmation_profiling_payload()
    request = ProfilingRequest.model_validate(payload)
    if outcome == "limited":
        status, context = "limited", None
    else:
        evidence = dict(context["evidence"][0], evidence_id="ev_additional", block_id=3, text_id=2,
                        start=0, end=32, quote="Synthetic account decision text.")
        context["evidence"].append(evidence)
        if outcome == "additional_evidence":
            status = "success"
            context["membership"]["evidence_ids"] = ["ev_member", "ev_additional"]
        else:
            status = "limited"
            context["membership"].update(status="conflict", method=None, evidence_ids=["ev_additional"])
            context["relations"].pop(0)
            context["evidence"].pop(0)
    response = ProfilingResponse(
        schema_version=request.schema_version, request_id=request.request_id, status=status, context=context,
    )
    response.validate_against(request)


def test_fix2_f1_allows_independent_automatic_web_verification():
    payload = fixture("analysis_relations_only")
    context = payload.pop("context")
    context["membership"]["method"] = "web_exact_email"
    request = ProfilingRequest.model_validate(dict(
        payload, membership=dict(context["membership"], status="unverified", method=None, evidence_ids=[]),
    ))
    response = ProfilingResponse(
        schema_version=request.schema_version, request_id=request.request_id, status="success", context=context,
    )
    response.validate_against(request)


@pytest.mark.parametrize("value", [datetime(2026, 12, 3, 1), "2026-12-03T01:00:00"])
@pytest.mark.parametrize("field", ["approval", "snapshot"])
def test_fix2_f3_requires_explicit_time_zone(value, field):
    payload = fixture("analysis_relations_only")
    if field == "approval":
        payload["approval"]["approved_at"] = value
    else:
        payload["snapshots"][0]["captured_at"] = value
    with pytest.raises(ValidationError, match="timezone info"):
        AnalysisRequest.model_validate(payload)


def test_fix2_f3_allows_equal_instants_with_different_offsets():
    payload = fixture("success")
    payload["approval"]["approved_at"] = "2026-12-02T20:00:00-05:00"
    http = payload["exploration"]["snapshots"][0]
    http["captured_at"] = "2026-12-03T10:00:00+09:00"
    payload["exploration"]["snapshots"].append(dict(
        http, snapshot_id="snap_dom", method="rendered_dom", parent_snapshot_id="snap_lab",
        captured_at="2026-12-03T01:00:00Z",
    ))
    result = DFSAResult.model_validate_json(json.dumps(payload))
    assert result.model_dump(mode="json")["exploration"]["snapshots"][0]["captured_at"].endswith("+09:00")


def test_fix2_f3_completed_session_cannot_substitute_an_earlier_approval_fold():
    payload = fixture("awaiting_member_confirmation")
    result = fixture("success")
    payload.update(phase="completed", result=result, membership={"status": "verified", "method": "user_confirmed"})
    payload.pop("confirmation")
    payload.pop("exploration")
    zone = FallBackZone()
    payload["approval"]["approved_at"] = datetime(2026, 11, 1, 1, 30, tzinfo=zone, fold=1)
    result["approval"]["approved_at"] = datetime(2026, 11, 1, 1, 30, tzinfo=zone, fold=0)
    result["exploration"]["snapshots"][0]["captured_at"] = "2026-11-01T05:45:00Z"
    with pytest.raises(ValidationError, match="Result disagrees with the completed session"):
        SessionState.model_validate(payload)
    result["approval"]["approved_at"] = "2026-11-01T06:30:00Z"
    result["exploration"]["snapshots"][0]["captured_at"] = "2026-11-01T06:45:00Z"
    SessionState.model_validate(payload)


def test_fix2_f3_completed_session_compares_snapshot_instants():
    payload = fixture("awaiting_member_confirmation")
    result = fixture("success")
    payload.update(phase="completed", result=result, membership={"status": "verified", "method": "user_confirmed"})
    payload.pop("confirmation")
    payload["approval"]["approved_at"] = result["approval"]["approved_at"] = "2026-11-01T04:00:00Z"
    zone = FallBackZone()
    payload["exploration"]["snapshots"][0]["captured_at"] = datetime(2026, 11, 1, 1, 45, tzinfo=zone, fold=1)
    result["exploration"]["snapshots"][0]["captured_at"] = datetime(2026, 11, 1, 1, 45, tzinfo=zone, fold=0)
    with pytest.raises(ValidationError, match="Result disagrees with the completed session"):
        SessionState.model_validate(payload)
    result["exploration"]["snapshots"][0]["captured_at"] = "2026-11-01T06:45:00Z"
    SessionState.model_validate(payload)


def profiling_error(**updates):
    return dict(stage="profiling", code="synthetic_timeout", message="Stage timed out", retryable=True) | updates


@pytest.mark.parametrize("stage", ["exploration", "analysis", "service"])
def test_fix2_f5_both_boundaries_reject_errors_from_other_stages(stage):
    payload = fixture("success")
    error = profiling_error(stage=stage)
    payload["stages"]["profiling"] = payload["status"] = "partial_success"
    payload["profiling_errors"] = [error]
    with pytest.raises(ValidationError, match="profiling errors must originate"):
        DFSAResult.model_validate(payload)
    with pytest.raises(ValidationError, match="profiling errors must originate"):
        ProfilingResponse(schema_version=payload["schema_version"], request_id=payload["request_id"],
                          status="partial_success", context=payload["context"], errors=[error])


def test_fix2_f5_rejects_repeated_b_errors_and_service_copies():
    payload = fixture("success")
    error = profiling_error(source_id=payload["exploration"]["sources"][0]["source_id"])
    payload["stages"]["profiling"] = payload["status"] = "partial_success"
    payload["profiling_errors"] = [error, error]
    with pytest.raises(ValidationError, match="duplicate records"):
        DFSAResult.model_validate(payload)
    with pytest.raises(ValidationError, match="duplicate records"):
        ProfilingResponse(schema_version=payload["schema_version"], request_id=payload["request_id"],
                          status="partial_success", context=payload["context"], errors=[error, error])
    payload["profiling_errors"] = [error]
    payload["errors"] = [error]
    with pytest.raises(ValidationError, match="service errors must originate"):
        DFSAResult.model_validate(payload)
    payload["errors"] = [profiling_error(stage="service")]
    result = DFSAResult.model_validate(payload)
    assert result.profiling_errors == [ErrorDetail.model_validate(error)]
    assert result.errors[0].stage == "service"


def test_fix2_f5_checks_profiling_error_source_against_its_acquisition():
    payload = fixture("success")
    error = profiling_error(source_id="src_unknown")
    payload["stages"]["profiling"] = payload["status"] = "partial_success"
    payload["profiling_errors"] = [error]
    with pytest.raises(ValidationError, match="unknown acquired source"):
        DFSAResult.model_validate(payload)
    request_data = fixture("analysis_relations_only")
    context = request_data.pop("context")
    context["membership"]["method"] = "web_exact_email"
    request = ProfilingRequest.model_validate(request_data)
    response = dict(schema_version=request.schema_version, request_id=request.request_id, status="partial_success",
                    context=context)
    with pytest.raises(ValueError, match="unknown acquired source"):
        ProfilingResponse(**response, errors=[error]).validate_against(request)
    valid_error = dict(error, source_id=request.sources[0].source_id)
    ProfilingResponse(**response, errors=[valid_error]).validate_against(request)


@pytest.mark.parametrize(("change", "reason"), [
    ("missing_offer", "candidate offer exactly"),
    ("missing_evidence", "at least 1 item"),
    ("unknown_evidence", "unknown references"),
    ("unused_evidence", "only publish evidence used"),
    ("duplicate_candidate", "Duplicate"),
    ("different_request", "same request"),
    ("different_subject", "not eligible"),
    ("different_laboratory", "not eligible"),
    ("conflict", "candidate offer exactly"),
    ("already_verified", "candidate offer exactly"),
    ("rebound_evidence", "same complete record"),
])
def test_fix2_f6_rejects_inconsistent_b_candidate_offers(change, reason):
    payload = fixture("profiling_needs_confirmation")
    offer = payload["candidate_offer"]
    if change == "missing_offer":
        payload.pop("candidate_offer")
    elif change == "missing_evidence":
        offer["evidence"] = []
    elif change == "unknown_evidence":
        offer["candidates"][0]["evidence_ids"] = ["ev_unknown"]
    elif change == "unused_evidence":
        offer["evidence"].append(dict(offer["evidence"][0], evidence_id="ev_unused"))
    elif change == "duplicate_candidate":
        offer["candidates"].append(offer["candidates"][0].copy())
    elif change == "different_request":
        offer["request_id"] = "req_unknown"
    elif change == "different_subject":
        offer["subject_id"] = "ent_unknown"
    elif change == "different_laboratory":
        offer["laboratory_id"] = "lab_unknown"
    elif change == "conflict":
        payload["context"]["membership"]["status"] = "conflict"
    elif change == "already_verified":
        payload["context"]["membership"].update(status="verified", method="web_exact_email")
        payload["status"] = "success"
    else:
        offer["evidence"][0]["quote"] = "A different synthetic passage."
    with pytest.raises(ValidationError, match=reason):
        ProfilingResponse.model_validate(payload)


def test_fix2_f6_candidate_evidence_must_belong_to_approved_acquisition():
    request_payload = fixture("analysis_relations_only")
    request_payload.pop("context")
    offer_payload = fixture("profiling_needs_confirmation")
    offer_evidence = offer_payload["candidate_offer"]["evidence"][0]
    offer_evidence.update(evidence_id="ev_foreign", snapshot_id="snap_foreign")
    offer_payload["candidate_offer"]["candidates"][0]["evidence_ids"] = ["ev_foreign"]
    offer = ProfilingResponse.model_validate(offer_payload)
    with pytest.raises(ValueError, match="unknown snapshot"):
        offer.validate_against(ProfilingRequest.model_validate(request_payload))
    request_payload["sources"].append({"source_id": "src_foreign", "final_url": "https://lab.example.org/other/"})
    request_payload["snapshots"].append(dict(request_payload["snapshots"][0], snapshot_id="snap_foreign",
                                             source_id="src_foreign"))
    with pytest.raises(ValidationError, match="outside the approved scope"):
        ProfilingRequest.model_validate(request_payload)


@pytest.mark.parametrize("change", ["no_b_offer", "offer_request", "replace_candidate", "replace_evidence"])
def test_fix2_f6_rejects_resuming_with_replaced_published_offer(change):
    payload = confirmation_profiling_payload()
    published = payload["confirmation_offer"]
    if change == "no_b_offer":
        payload.pop("candidate_offer")
        message = "requires its B candidate offer"
    elif change == "offer_request":
        payload["candidate_offer"]["request_id"] = "req_other"
        message = "same request"
    elif change == "replace_candidate":
        published["candidates"][0].update(candidate_id="member_alternate", label="Alternate Example")
        payload["confirmation_response"]["candidate_id"] = "member_alternate"
        message = "must preserve the B candidate offer"
    else:
        published["evidence"][0]["evidence_id"] = "ev_substituted"
        published["candidates"][0]["evidence_ids"] = ["ev_substituted"]
        message = "must preserve the B candidate offer"
    if change in {"replace_candidate", "replace_evidence"}:
        candidate_offer = MemberConfirmationOffer.model_validate(payload["candidate_offer"])
        with pytest.raises(ValueError, match=message):
            ConfirmationRequest.model_validate(published).validate_against(candidate_offer)
    with pytest.raises(ValidationError, match=message):
        ProfilingRequest.model_validate(payload)


def test_fix2_f6_defer_preserves_candidates_and_prevents_automatic_acceptance():
    payload = confirmation_profiling_payload()
    payload["confirmation_response"].update(action="defer", candidate_id=None)
    request = ProfilingRequest.model_validate(payload)
    pending = fixture("profiling_needs_confirmation")
    ProfilingResponse.model_validate(pending).validate_against(request)
    pending["candidate_offer"]["candidates"][0]["label"] = "Alternate Example"
    with pytest.raises(ValueError, match="deferred reply must preserve"):
        ProfilingResponse.model_validate(pending).validate_against(request)
    context = fixture("analysis_relations_only")["context"]
    context["membership"]["method"] = "web_exact_email"
    response = ProfilingResponse(
        schema_version=request.schema_version, request_id=request.request_id, status="success", context=context,
    )
    with pytest.raises(ValueError, match="deferred reply cannot verify"):
        response.validate_against(request)

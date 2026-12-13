"""Tests for grounded evidence resolution."""

from pathlib import Path

import pytest

from dfsa.contracts.v03.analysis import AnalysisRequest
from dfsa.contracts.v03.result import DFSAResult

from dfsa.modules.risk.evidence_v03 import (
    resolve_evidence,
)


FIXTURES = (
    Path(__file__).resolve().parents[2]
    / "fixtures"
    / "v03"
)


@pytest.fixture
def full_request():
    return AnalysisRequest.model_validate_json(
        (FIXTURES / "st4_analysis_request.json")
        .read_text(encoding="utf-8")
    )


@pytest.fixture
def organization_request():
    result = DFSAResult.model_validate_json(
        (FIXTURES / "direct_organization_only.json")
        .read_text(encoding="utf-8")
    )

    return AnalysisRequest(
        schema_version=result.schema_version,
        request_id=result.request_id,
        subject=result.subject,
        approval=result.approval,
        sources=result.exploration.sources,
        snapshots=result.exploration.snapshots,
        context=result.context,
    )


@pytest.fixture
def personal_claims(full_request):
    context = full_request.context

    return [
        claim
        for claim in context.claims
        if claim.owner_id == context.membership.subject_id
        and claim.content.kind == "taxonomy"
    ]


@pytest.fixture
def personal_relations(full_request):
    context = full_request.context

    return [
        relation
        for relation in context.relations
        if relation.from_id
        == context.membership.subject_id
    ]


def test_empty_references(full_request):

    result = resolve_evidence(full_request)

    assert result.claim_ids == ()
    assert result.relation_ids == ()
    assert result.evidence == ()


def test_resolve_claim(full_request, personal_claims):

    claim = personal_claims[0]

    result = resolve_evidence(
        full_request,
        claim_ids=(claim.claim_id,),
    )

    assert result.claim_ids == (claim.claim_id,)
    assert result.evidence_ids == tuple(
        dict.fromkeys(claim.evidence_ids)
    )


def test_resolve_relation(
    full_request,
    personal_relations,
):

    relation = personal_relations[0]

    result = resolve_evidence(
        full_request,
        relation_ids=(relation.relation_id,),
    )

    assert result.relation_ids == (
        relation.relation_id,
    )

    assert result.evidence_ids == tuple(
        dict.fromkeys(relation.evidence_ids)
    )


def test_resolve_all_personal(
    full_request,
    personal_claims,
    personal_relations,
):

    result = resolve_evidence(
        full_request,
        claim_ids=tuple(
            item.claim_id
            for item in personal_claims
        ),
        relation_ids=tuple(
            item.relation_id
            for item in personal_relations
        ),
    )

    expected = {
        evidence_id
        for item in (
            personal_claims + personal_relations
        )
        for evidence_id in item.evidence_ids
    }

    assert set(result.evidence_ids) == expected


def test_snapshot_mapping(
    full_request,
    personal_claims,
):

    result = resolve_evidence(
        full_request,
        claim_ids=(personal_claims[0].claim_id,),
    )

    evidence_index = {
        item.evidence_id: item
        for item in full_request.context.evidence
    }

    for item in result.evidence:
        assert item.snapshot_id == evidence_index[
            item.evidence_id
        ].snapshot_id


def test_source_mapping(
    full_request,
    personal_claims,
):

    result = resolve_evidence(
        full_request,
        claim_ids=(personal_claims[0].claim_id,),
    )

    snapshots = {
        item.snapshot_id: item
        for item in full_request.snapshots
    }

    for item in result.evidence:
        assert item.source_id == snapshots[
            item.snapshot_id
        ].source_id


def test_duplicate_claim_ids(
    full_request,
    personal_claims,
):

    claim_id = personal_claims[0].claim_id

    result = resolve_evidence(
        full_request,
        claim_ids=(claim_id, claim_id),
    )

    assert result.claim_ids == (claim_id,)


def test_duplicate_relation_ids(
    full_request,
    personal_relations,
):

    relation_id = personal_relations[0].relation_id

    result = resolve_evidence(
        full_request,
        relation_ids=(relation_id, relation_id),
    )

    assert result.relation_ids == (relation_id,)


def test_unique_evidence(
    full_request,
    personal_claims,
    personal_relations,
):

    result = resolve_evidence(
        full_request,
        claim_ids=tuple(
            item.claim_id
            for item in personal_claims
        ),
        relation_ids=tuple(
            item.relation_id
            for item in personal_relations
        ),
    )

    assert len(result.evidence_ids) == len(
        set(result.evidence_ids)
    )

    assert len(result.snapshot_ids) == len(
        set(result.snapshot_ids)
    )

    assert len(result.source_ids) == len(
        set(result.source_ids)
    )


def test_unknown_claim(full_request):

    with pytest.raises(ValueError):
        resolve_evidence(
            full_request,
            claim_ids=("claim_nonexistent",),
        )


def test_unknown_relation(full_request):

    with pytest.raises(ValueError):
        resolve_evidence(
            full_request,
            relation_ids=("relation_nonexistent",),
        )


def test_organization_claim_rejected(full_request):

    context = full_request.context

    claim = next(
        item for item in context.claims
        if item.owner_id
        == context.membership.laboratory_id
    )

    with pytest.raises(ValueError):
        resolve_evidence(
            full_request,
            claim_ids=(claim.claim_id,),
        )


def test_organization_relation_rejected(full_request):

    context = full_request.context

    relation = next(
        item for item in context.relations
        if item.from_id
        == context.membership.laboratory_id
    )

    with pytest.raises(ValueError):
        resolve_evidence(
            full_request,
            relation_ids=(relation.relation_id,),
        )


def test_extension_claim_rejected(full_request):

    context = full_request.context

    claim = next(
        item for item in context.claims
        if item.content.kind == "extension"
        and item.owner_id
        == context.membership.subject_id
    )

    with pytest.raises(ValueError):
        resolve_evidence(
            full_request,
            claim_ids=(claim.claim_id,),
        )


def test_unverified_membership(organization_request):

    with pytest.raises(ValueError):
        resolve_evidence(
            organization_request,
            claim_ids=("claim_example",),
        )


def test_general_output(organization_request):

    result = resolve_evidence(
        organization_request
    )

    assert result.evidence == ()


def test_deterministic_result(
    full_request,
    personal_claims,
):

    ids = (personal_claims[0].claim_id,)

    assert (
        resolve_evidence(
            full_request,
            claim_ids=ids,
        )
        == resolve_evidence(
            full_request,
            claim_ids=ids,
        )
    )


def test_input_not_modified(
    full_request,
    personal_claims,
):

    before = full_request.model_dump()

    resolve_evidence(
        full_request,
        claim_ids=(personal_claims[0].claim_id,),
    )

    assert full_request.model_dump() == before

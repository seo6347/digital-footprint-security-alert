"""Tests for DFSA v0.3 relationship graph generation."""

from pathlib import Path

import pytest

from dfsa.contracts.v03.analysis import AnalysisRequest
from dfsa.contracts.v03.result import DFSAResult
from dfsa.contracts.v03.profiling import (
    ContextBundle,
    RelationKind,
)

from dfsa.modules.risk.graph_v03 import (
    build_relationship_graph,
)


FIXTURES = (
    Path(__file__).resolve().parents[2]
    / "fixtures"
    / "v03"
)


@pytest.fixture
def full_context():
    return AnalysisRequest.model_validate_json(
        (FIXTURES / "st4_analysis_request.json")
        .read_text(encoding="utf-8")
    ).context


@pytest.fixture
def relations_context():
    return AnalysisRequest.model_validate_json(
        (FIXTURES / "analysis_relations_only.json")
        .read_text(encoding="utf-8")
    ).context


@pytest.fixture
def organization_context():
    return DFSAResult.model_validate_json(
        (FIXTURES / "direct_organization_only.json")
        .read_text(encoding="utf-8")
    ).context


def test_graph_size(full_context):
    graph = build_relationship_graph(full_context)

    assert len(graph.nodes) == 7
    assert len(graph.edges) == 6


def test_relations_only_graph(relations_context):
    graph = build_relationship_graph(relations_context)

    assert len(graph.nodes) == 3
    assert len(graph.edges) == 2


def test_unique_nodes(full_context):
    graph = build_relationship_graph(full_context)

    node_ids = [
        node.entity_id
        for node in graph.nodes
    ]

    assert len(node_ids) == len(set(node_ids))


def test_preserve_relation_ids(full_context):
    graph = build_relationship_graph(full_context)

    assert {
        edge.relation_id
        for edge in graph.edges
    } == {
        relation.relation_id
        for relation in full_context.relations
    }


def test_preserve_relation_details(full_context):
    graph = build_relationship_graph(full_context)

    relations = {
        relation.relation_id: relation
        for relation in full_context.relations
    }

    for edge in graph.edges:
        original = relations[edge.relation_id]

        assert edge.kind == original.kind
        assert edge.from_id == original.from_id
        assert edge.to_id == original.to_id


def test_preserve_entity_ids(full_context):
    graph = build_relationship_graph(full_context)

    assert {
        node.entity_id
        for node in graph.nodes
    } == {
        entity.entity_id
        for entity in full_context.entities
    }


def test_organization_only_graph(organization_context):
    graph = build_relationship_graph(
        organization_context
    )

    assert len(graph.nodes) == 2
    assert len(graph.edges) == 1
    assert graph.edges[0].kind == RelationKind.PART_OF


def test_no_unverified_subject_node(organization_context):
    graph = build_relationship_graph(
        organization_context
    )

    subject_id = (
        organization_context.membership.subject_id
    )

    assert subject_id not in {
        node.entity_id
        for node in graph.nodes
    }


def test_no_inferred_edges(relations_context):
    graph = build_relationship_graph(relations_context)

    assert {
        edge.kind
        for edge in graph.edges
    } == {
        RelationKind.MEMBER_OF,
        RelationKind.PART_OF,
    }

    assert len(graph.edges) == 2


def test_empty_graph(relations_context):
    data = relations_context.model_dump(mode="json")

    data["relations"] = []

    data["entities"] = [
        entity
        for entity in data["entities"]
        if entity["kind"] in {
            "subject",
            "laboratory",
        }
    ]

    data["evidence"] = [
        evidence
        for evidence in data["evidence"]
        if evidence["evidence_id"] == "ev_member"
    ]

    context = ContextBundle.model_validate(data)

    graph = build_relationship_graph(context)

    assert graph.nodes == []
    assert graph.edges == []


def test_graph_endpoints(full_context):
    graph = build_relationship_graph(full_context)

    node_ids = {
        node.entity_id
        for node in graph.nodes
    }

    endpoints = {
        endpoint
        for edge in graph.edges
        for endpoint in (
            edge.from_id,
            edge.to_id,
        )
    }

    assert node_ids == endpoints


def test_deterministic_graph(full_context):
    first = build_relationship_graph(full_context)
    second = build_relationship_graph(full_context)

    assert first.model_dump() == second.model_dump()

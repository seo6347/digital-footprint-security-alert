"""Build relationship graphs from verified DFSA v0.3 relations."""

from dfsa.contracts.v03.analysis import (
    GraphNode,
    GraphEdge,
    RelationshipGraph,
)
from dfsa.contracts.v03.profiling import ContextBundle


def build_relationship_graph(
    context: ContextBundle,
) -> RelationshipGraph:

    nodes = []
    edges = []
    seen_nodes = set()

    for relation in context.relations:

        for entity_id in (
            relation.from_id,
            relation.to_id,
        ):
            if entity_id not in seen_nodes:
                nodes.append(
                    GraphNode(
                        entity_id=entity_id,
                    )
                )
                seen_nodes.add(entity_id)

        edges.append(
            GraphEdge(
                relation_id=relation.relation_id,
                kind=relation.kind,
                from_id=relation.from_id,
                to_id=relation.to_id,
            )
        )

    return RelationshipGraph(
        nodes=nodes,
        edges=edges,
    )

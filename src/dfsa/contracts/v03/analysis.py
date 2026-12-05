"""Public Module C input, graph and evidence-linked outputs."""

from typing import Literal, Self

from pydantic import Field, model_validator

from .common import (
    ID, ContractModel, ErrorDetail, RequestContract, Status, SubjectRef, Text,
    require_refs, require_same_request, unique_ids, validate_stage_errors,
)
from .discovery import LaboratoryApproval
from .exploration import SnapshotRef, SourceRef, validate_acquisition
from .profiling import ContextBundle, MembershipMethod, MembershipStatus, RelationKind, TaxonomyContent


class AnalysisRequest(RequestContract):
    subject: SubjectRef
    approval: LaboratoryApproval
    sources: list[SourceRef]
    snapshots: list[SnapshotRef]
    context: ContextBundle

    @model_validator(mode="after")
    def validate_request(self) -> Self:
        require_same_request(self, self.approval)
        validate_acquisition(self.sources, self.snapshots, self.approval)
        self.context.validate_against(self.subject, self.approval, self.snapshots)
        if not self.context.has_context() or self.context.membership.status == MembershipStatus.NEEDS_CONFIRMATION:
            raise ValueError("Analysis requires usable context with no outstanding member confirmation")
        return self


class ContextView(ContractModel):
    claim_ids: list[ID] = Field(default_factory=list)
    relation_ids: list[ID] = Field(default_factory=list)


class PersonalProfile(ContextView):
    membership_method: MembershipMethod


class GraphNode(ContractModel):
    entity_id: ID


class GraphEdge(ContractModel):
    relation_id: ID
    kind: RelationKind
    from_id: ID
    to_id: ID


class RelationshipGraph(ContractModel):
    nodes: list[GraphNode] = Field(default_factory=list)
    edges: list[GraphEdge] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_endpoints(self) -> Self:
        node_ids = unique_ids(self.nodes, "entity_id")
        unique_ids(self.edges, "relation_id")
        used = {endpoint for edge in self.edges for endpoint in (edge.from_id, edge.to_id)}
        if used != node_ids or any(edge.from_id == edge.to_id for edge in self.edges):
            raise ValueError("Graph nodes must be the endpoints of its edges")
        return self


class _SecurityOutput(ContextView):
    audience: Literal["general", "personalized"]
    title: Text

    @model_validator(mode="after")
    def validate_audience(self) -> Self:
        if (self.audience == "personalized") != bool(self.claim_ids or self.relation_ids):
            raise ValueError("Personalized security output requires references. General output has none.")
        return self


class RiskAwareness(_SecurityOutput):
    awareness_id: ID
    explanation: Text
    safety_checks: list[Text] = Field(min_length=1)


class SecurityRecommendation(_SecurityOutput):
    recommendation_id: ID
    description: Text


def _validate_view(view: ContextView, claim_ids: set[str], relation_ids: set[str]):
    require_refs(view.claim_ids, claim_ids, "Analysis claim")
    require_refs(view.relation_ids, relation_ids, "Analysis relation")


class AnalysisResponse(RequestContract):
    status: Status
    personal_profile: PersonalProfile | None = None
    organization_context: ContextView | None = None
    relationship_graph: RelationshipGraph = Field(default_factory=RelationshipGraph)
    security_risk_awareness: list[RiskAwareness] = Field(default_factory=list)
    security_recommendations: list[SecurityRecommendation] = Field(default_factory=list)
    errors: list[ErrorDetail] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_status(self) -> Self:
        validate_stage_errors(self.errors, "analysis")
        unique_ids(self.security_risk_awareness, "awareness_id")
        unique_ids(self.security_recommendations, "recommendation_id")
        organization = self.organization_context
        if organization is not None and not (organization.claim_ids or organization.relation_ids):
            raise ValueError("Organization context requires referenced claims or relations")
        usable = bool(
            self.personal_profile or organization or self.relationship_graph.edges
            or self.security_risk_awareness or self.security_recommendations
        )
        if self.errors:
            expected = Status.PARTIAL_SUCCESS if usable else Status.FAILED
        else:
            expected = Status.SUCCESS if usable else Status.LIMITED
        if self.status != expected:
            raise ValueError("Analysis status does not match its output and errors")
        return self

    def validate_against(self, request: AnalysisRequest):
        require_same_request(self, request)
        validate_stage_errors(self.errors, "analysis", source_ids={source.source_id for source in request.sources})
        context = request.context
        subject_id = request.subject.subject_id
        laboratory_id = request.approval.laboratory_id
        personal_claims = {claim.claim_id for claim in context.claims if claim.owner_id == subject_id}
        risk_claims = {
            claim.claim_id for claim in context.claims
            if claim.owner_id == subject_id and isinstance(claim.content, TaxonomyContent)
        }
        organization_claims = {claim.claim_id for claim in context.claims if claim.owner_id == laboratory_id}
        personal_relations = {relation.relation_id for relation in context.relations if relation.from_id == subject_id}
        organization_relations = {
            relation.relation_id for relation in context.relations if relation.from_id == laboratory_id
        }
        if self.personal_profile is not None:
            if self.personal_profile.membership_method != context.membership.method:
                raise ValueError("Personal profile must preserve the verified membership method")
            _validate_view(self.personal_profile, personal_claims, personal_relations)
        if self.organization_context is not None:
            _validate_view(self.organization_context, organization_claims, organization_relations)
        relations = {relation.relation_id: relation for relation in context.relations}
        for edge in self.relationship_graph.edges:
            relation = relations.get(edge.relation_id)
            if relation is None or (edge.kind, edge.from_id, edge.to_id) != (
                relation.kind, relation.from_id, relation.to_id
            ):
                raise ValueError("Graph edge must preserve a verified relation")
        for output in (*self.security_risk_awareness, *self.security_recommendations):
            _validate_view(output, risk_claims, personal_relations)

"""Serializable exploration metadata. Documents remain in the request store."""

from enum import Enum
from typing import Annotated, Literal, Self

from pydantic import AfterValidator, AwareDatetime, Field, model_validator

from .common import (
    ID, ContractModel, Count, ErrorDetail, RequestContract, Status, Text, require_same_request, unique_ids,
    utc_instant, validate_stage_errors,
)
from .discovery import LaboratoryApproval, scope_contains, validate_source_url


class ExplorationPurpose(str, Enum):
    MEMBERSHIP = "membership"
    PERSONAL_CONTEXT = "personal_context"
    ORGANIZATION_CONTEXT = "organization_context"


class ExplorationRequest(RequestContract):
    approval: LaboratoryApproval
    purpose: ExplorationPurpose

    @model_validator(mode="after")
    def validate_request(self) -> Self:
        require_same_request(self, self.approval)
        return self


class SourceRef(ContractModel):
    source_id: ID
    final_url: Annotated[Text, AfterValidator(validate_source_url)]


class SnapshotRef(ContractModel):
    snapshot_id: ID
    source_id: ID
    method: Literal["http_html", "rendered_dom"]
    captured_at: AwareDatetime
    parent_snapshot_id: ID | None = None

    @model_validator(mode="after")
    def validate_method(self) -> Self:
        if (self.method == "rendered_dom") != (self.parent_snapshot_id is not None):
            raise ValueError("Only a rendered snapshot requires an HTTP parent")
        return self


def _validate_snapshot_sources(sources: list[SourceRef], snapshots: list[SnapshotRef]):
    source_ids = unique_ids(sources, "source_id")
    unique_ids(snapshots, "snapshot_id")
    indexed = {snapshot.snapshot_id: snapshot for snapshot in snapshots}
    if {snapshot.source_id for snapshot in snapshots} != source_ids:
        raise ValueError("Snapshots must correspond to the acquired sources")
    for snapshot in snapshots:
        if snapshot.parent_snapshot_id is None:
            continue
        parent = indexed.get(snapshot.parent_snapshot_id)
        if (parent is None or parent.method != "http_html" or parent.source_id != snapshot.source_id
                or utc_instant(parent.captured_at) > utc_instant(snapshot.captured_at)):
            raise ValueError("DOM requires an earlier or simultaneous HTTP snapshot from the same source")


def validate_acquisition(sources: list[SourceRef], snapshots: list[SnapshotRef], approval: LaboratoryApproval):
    _validate_snapshot_sources(sources, snapshots)
    if any(not scope_contains(approval.scope_url, source.final_url) for source in sources):
        raise ValueError("Acquired source is outside the approved scope")
    approved_at = utc_instant(approval.approved_at)
    if any(utc_instant(snapshot.captured_at) < approved_at for snapshot in snapshots):
        raise ValueError("Snapshot must be captured at or after laboratory approval")


class BudgetUsage(ContractModel):
    request_limit: Annotated[int, Field(strict=True, ge=1)]
    requests_used: Count

    @model_validator(mode="after")
    def validate_usage(self) -> Self:
        if self.requests_used > self.request_limit:
            raise ValueError("Exploration request budget exceeded")
        return self


class ExplorationReport(RequestContract):
    status: Status
    stop_reason: Literal["frontier_exhausted", "budget_exhausted", "policy_blocked", "technical_failure"]
    budget: BudgetUsage
    sources: list[SourceRef] = Field(default_factory=list)
    snapshots: list[SnapshotRef] = Field(default_factory=list)
    errors: list[ErrorDetail] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_status(self) -> Self:
        validate_stage_errors(self.errors, "exploration")
        _validate_snapshot_sources(self.sources, self.snapshots)
        if len(self.sources) > self.budget.requests_used:
            raise ValueError("Acquired sources exceed counted HTTP requests")
        if self.stop_reason == "technical_failure" and not self.errors:
            raise ValueError("Technical failure requires error details")
        if self.errors:
            expected = Status.PARTIAL_SUCCESS if self.sources else Status.FAILED
        elif self.stop_reason == "frontier_exhausted":
            expected = Status.SUCCESS
        else:
            expected = Status.LIMITED
        if self.status != expected:
            raise ValueError("Exploration status does not match its outcome")
        return self

    def validate_against(self, approval: LaboratoryApproval):
        require_same_request(self, approval)
        validate_acquisition(self.sources, self.snapshots, approval)

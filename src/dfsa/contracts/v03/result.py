"""Service state and the terminal v0.3 result."""

from enum import Enum
from typing import Self

from pydantic import Field, model_validator

from .analysis import AnalysisRequest, AnalysisResponse
from .common import (
    ContractModel, Count, ErrorDetail, RequestContract, Status, SubjectRef, require_same_request, utc_instant,
    validate_stage_errors,
)
from .discovery import ApprovedTargetMatch, DiscoveryReport, LaboratoryApproval
from .exploration import ExplorationReport
from .profiling import ConfirmationRequest, ContextBundle, MembershipStatus, MembershipSummary, profiling_status


class StageStatus(str, Enum):
    NOT_STARTED = "not_started"
    SKIPPED = "skipped"
    SUCCESS = "success"
    LIMITED = "limited"
    PARTIAL_SUCCESS = "partial_success"
    FAILED = "failed"


class Stages(ContractModel):
    exploration: StageStatus
    profiling: StageStatus
    analysis: StageStatus


_ABSENT = {StageStatus.NOT_STARTED, StageStatus.SKIPPED}


class DFSAResult(RequestContract):
    status: Status
    subject: SubjectRef
    discoverability: DiscoveryReport
    approved_target_match: ApprovedTargetMatch
    approval: LaboratoryApproval | None = None
    exploration: ExplorationReport | None = None
    context: ContextBundle | None = None
    analysis: AnalysisResponse | None = None
    stages: Stages
    profiling_errors: list[ErrorDetail] = Field(default_factory=list)
    errors: list[ErrorDetail] = Field(default_factory=list)

    @property
    def affiliated_laboratory_discovered(self) -> bool:
        return (
            self.approved_target_match == ApprovedTargetMatch.MATCHED
            and self.context is not None
            and self.context.membership.status == MembershipStatus.VERIFIED
        )

    @model_validator(mode="after")
    def validate_result(self) -> Self:
        validate_stage_errors(self.errors, "service")
        require_same_request(self, self.discoverability)
        if self.approved_target_match != self.discoverability.target_match(self.approval):
            raise ValueError("Approved target match contradicts the discovery history")
        for stage, report in ((self.stages.exploration, self.exploration), (self.stages.analysis, self.analysis)):
            if ((report is None and stage not in _ABSENT)
                    or (report is not None and stage.value != report.status.value)):
                raise ValueError("Stage status does not match its report")
        if self.exploration is not None:
            require_same_request(self, self.exploration)
            if self.approval is None:
                raise ValueError("Exploration requires an approval")
            self.exploration.validate_against(self.approval)
        if self.stages.profiling not in _ABSENT and (self.exploration is None or not self.exploration.snapshots):
            raise ValueError("Profiling requires acquired snapshots")
        if self.context is not None:
            if self.approval is None or self.exploration is None or self.stages.profiling in _ABSENT:
                raise ValueError("Context requires approved exploration and profiling")
            self.context.validate_against(self.subject, self.approval, self.exploration.snapshots)
            if self.context.membership.status == MembershipStatus.NEEDS_CONFIRMATION:
                raise ValueError("An outstanding confirmation cannot be a final result")
        if self.stages.profiling in _ABSENT:
            if self.profiling_errors:
                raise ValueError("An unexecuted profiling stage cannot have profiling errors")
        else:
            validate_stage_errors(
                self.profiling_errors, "profiling", source_ids={source.source_id for source in self.exploration.sources},
            )
            if self.stages.profiling.value != profiling_status(self.context, self.profiling_errors).value:
                raise ValueError("Profiling stage status does not match its context and profiling errors")
        usable = self.context is not None and self.context.has_context()
        if self.analysis is not None:
            if not usable:
                raise ValueError("Analysis requires usable context")
            request = AnalysisRequest(
                schema_version=self.schema_version, request_id=self.request_id, subject=self.subject,
                approval=self.approval, sources=self.exploration.sources, snapshots=self.exploration.snapshots,
                context=self.context,
            )
            self.analysis.validate_against(request)
        statuses = (self.stages.exploration, self.stages.profiling, self.stages.analysis)
        if self.errors or any(status in {StageStatus.FAILED, StageStatus.PARTIAL_SUCCESS} for status in statuses):
            expected = Status.PARTIAL_SUCCESS if usable else Status.FAILED
        elif all(status == StageStatus.SUCCESS for status in statuses):
            expected = Status.SUCCESS
        else:
            expected = Status.LIMITED
        if self.status != expected:
            raise ValueError("Final status contradicts the analysis stages")
        return self


class SessionPhase(str, Enum):
    AWAITING_LABORATORY_APPROVAL = "awaiting_laboratory_approval"
    RUNNING = "running"
    AWAITING_MEMBER_CONFIRMATION = "awaiting_member_confirmation"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    EXPIRED = "expired"


def _approval_at_utc(approval: LaboratoryApproval | None):
    if approval is None:
        return None
    record = approval.model_dump()
    record["approved_at"] = utc_instant(approval.approved_at)
    return record


def _exploration_at_utc(exploration: ExplorationReport | None):
    if exploration is None:
        return None
    record = exploration.model_dump()
    for snapshot in record["snapshots"]:
        snapshot["captured_at"] = utc_instant(snapshot["captured_at"])
    return record


class SessionState(RequestContract):
    revision: Count
    phase: SessionPhase
    subject: SubjectRef
    discoverability: DiscoveryReport
    approval: LaboratoryApproval | None = None
    exploration: ExplorationReport | None = None
    membership: MembershipSummary | None = None
    confirmation: ConfirmationRequest | None = None
    result: DFSAResult | None = None

    @model_validator(mode="after")
    def validate_state(self) -> Self:
        for report in (self.discoverability, self.approval, self.exploration, self.confirmation, self.result):
            if report is not None:
                require_same_request(self, report)
        self.discoverability.target_match(self.approval)
        if self.phase == SessionPhase.AWAITING_LABORATORY_APPROVAL and self.approval is not None:
            raise ValueError("Approval is outstanding in this phase")
        if self.phase in {SessionPhase.RUNNING, SessionPhase.AWAITING_MEMBER_CONFIRMATION} and self.approval is None:
            raise ValueError("Analysis sessions need an approved laboratory")
        if self.exploration is not None:
            if self.approval is None:
                raise ValueError("Exploration requires an approval")
            self.exploration.validate_against(self.approval)
        if self.membership is not None and self.approval is None:
            raise ValueError("Session membership requires an approved laboratory")
        awaiting = self.phase == SessionPhase.AWAITING_MEMBER_CONFIRMATION
        if awaiting != (self.confirmation is not None):
            raise ValueError("Only a confirmation phase can publish an active offer")
        if awaiting != (self.membership is not None and self.membership.status == MembershipStatus.NEEDS_CONFIRMATION):
            raise ValueError("Membership awaiting confirmation requires the corresponding session phase")
        if self.confirmation is not None:
            offer = self.confirmation
            if (offer.revision != self.revision or (offer.subject_id, offer.laboratory_id) !=
                    (self.subject.subject_id, self.approval.laboratory_id)
                    or self.exploration is None):
                raise ValueError("Confirmation offer disagrees with the current session")
            snapshot_ids = {snapshot.snapshot_id for snapshot in self.exploration.snapshots}
            if any(item.snapshot_id not in snapshot_ids for item in offer.evidence):
                raise ValueError("Confirmation offer references an unknown snapshot")
        if (self.phase == SessionPhase.COMPLETED) != (self.result is not None):
            raise ValueError("Only a completed session can publish a final result")
        if self.result is not None and (
            self.result.subject != self.subject or self.result.discoverability != self.discoverability
            or _approval_at_utc(self.result.approval) != _approval_at_utc(self.approval)
            or self.exploration is not None
            and _exploration_at_utc(self.result.exploration) != _exploration_at_utc(self.exploration)
        ):
            raise ValueError("Result disagrees with the completed session")
        if self.result is not None and self.membership is not None:
            final = None if self.result.context is None else self.result.context.membership
            if final is None or (final.status, final.method) != (self.membership.status, self.membership.method):
                raise ValueError("Membership summary disagrees with the completed result")
        return self

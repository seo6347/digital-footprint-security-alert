"""Synchronous, in-memory service for the approved static v0.3 pipeline."""

import logging
from collections.abc import Callable, Iterable
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from threading import Lock
from time import monotonic, sleep
from unicodedata import normalize
from urllib.parse import unquote
from uuid import uuid4

from pydantic import TypeAdapter, ValidationError

from dfsa.contracts.v03 import (
    AnalysisRequest, AnalysisResponse, ApprovalInput, ConfirmationRequest, ConfirmationResponse,
    DFSAResult, Discoverability, DiscoveryReport, DiscoveryRequest, DiscoveryStatus, ErrorDetail,
    ExplorationReport, LaboratoryApproval, MembershipStatus, MembershipSummary, ProfilingResponse,
    SessionPhase, SessionState, StageStatus, Stages, Status, SubjectInput, SubjectRef,
)
from dfsa.contracts.v03.common import validate_stage_errors
from dfsa.contracts.v03.discovery import scope_contains
from dfsa.modules.explorer._render_v03 import SyntheticRenderer
from dfsa.modules.explorer.runner_v03 import ExplorationSession, Limits
from dfsa.modules.explorer.transport import SiteScope
from dfsa.modules.profiling._context_gateway_v03 import ContextGateway
from dfsa.modules.profiling.pipeline_v03 import ProfilingState, advance_profiling_v03
from dfsa.modules.risk.analysis_v03 import run_analysis
from dfsa.modules.risk.hybrid_v03 import HybridDiagnostics, observe_hybrid
from dfsa.modules.search.query_builder_v3 import ORGANIZATION_ABBREVIATIONS
from dfsa.modules.search.runner_v3 import _is_blocked_non_lab_host, run_discovery

_SCHEMA = "v0.3"
logger = logging.getLogger("uvicorn.error.dfsa.discovery.service")
_TTL = 15 * 60
_APPROVAL_INPUT = TypeAdapter(ApprovalInput)
_TERMINAL = {SessionPhase.COMPLETED, SessionPhase.CANCELLED, SessionPhase.EXPIRED}


class SessionError(Exception):
    """Safe error for the API adapter. Only expose these fields."""

    def __init__(self, status_code: int, code: str, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


@dataclass(frozen=True)
class SessionView:
    state: SessionState
    selectable_candidate_ids: tuple[str, ...] = ()
    retry_after_seconds: float | None = None
    web_approvals: tuple[bool, bool] = (False, False)
    module_c_outcome: str = "skipped"


@dataclass(frozen=True)
class RunDiagnostics:
    discovery_queries: int
    discovery_results: int
    discovery_candidates: int
    approved_target_match: str
    membership_status: str | None
    membership_method: str | None
    http_requests: int | None
    acquired_documents: int | None
    acquired_snapshots: int | None
    personal_claims: int | None
    organization_claims: int | None
    relations: int | None
    evidence: int | None
    gateway_calls: int | None
    gateway_total_tokens: int | None
    discovery_seconds: float | None
    exploration_seconds: float | None
    profiling_seconds: float | None
    analysis_seconds: float | None
    elapsed_seconds: float
    approval_wait_seconds: float
    confirmation_wait_seconds: float
    pacing_seconds: float
    risk_awareness: int | None
    recommendations: int | None
    exploration_stop: str | None
    errors: tuple[tuple[str, str], ...]
    personal_context_units: int = 0
    organization_context_units: int = 0
    gateway_eligible_units: int = 0
    synthetic_render_needs: int = 0
    synthetic_render_attempts: int = 0
    synthetic_dom_with_additions: int = 0
    synthetic_dom_adopted: int = 0
    context_omissions: tuple[tuple[str, int], ...] = ()


@dataclass
class _Session:
    state: SessionState
    owner: str = field(repr=False)
    started_at: float
    approval_wait_at: float
    deadline: float
    subject_input: SubjectInput | None = field(repr=False)
    discovery_seconds: float | None
    require_public_email: bool = False
    use_analysis_llm: bool = False
    analysis_llm_approved: bool = False
    web_approvals: tuple[bool, bool] = (False, False)
    profiling_llm_approved: bool = False
    module_c: HybridDiagnostics = field(default_factory=HybridDiagnostics)
    lock: Lock = field(default_factory=Lock, repr=False)
    profiling: ProfilingState | None = field(default=None, repr=False)
    reply: ConfirmationResponse | None = field(default=None, repr=False)
    retry_at: float | None = None
    confirmation_at: float | None = None
    approval_wait_seconds: float = 0
    confirmation_wait_seconds: float = 0
    pacing_seconds: float = 0
    advance_seconds: float | None = None
    analysis_seconds: float | None = None
    diagnostics: RunDiagnostics | None = None


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _error(stage, code, message):
    return ErrorDetail(stage=stage, code=code, message=message, retryable=False)


def _safe_query_field(value: str) -> bool:
    return "@" not in normalize("NFKC", unquote(unquote(value)))


def _same_scope(first: str, second: str) -> bool:
    return scope_contains(first, second) and scope_contains(second, first)


class OrchestratorV03:
    """One service instance per process. The caller supplies a trusted owner."""

    def __init__(
        self, *, approved_scopes: Iterable[str] = ("https://adsl.ssu.ac.kr/",),
        limits: Limits = Limits(), network_factory: Callable[[], object] | None = None,
        gateway: ContextGateway | None = None, clock: Callable[[], float] = monotonic,
        wall_clock: Callable[[], datetime] = _utc_now, wait: Callable[[float], None] = sleep,
        synthetic_renderer: SyntheticRenderer | None = None,
    ):
        self._approved_scopes = tuple(approved_scopes)
        for url in self._approved_scopes:
            scope = SiteScope(url)
            if not scope_contains(url, url) or scope.path == "/robots.txt" or _is_blocked_non_lab_host(scope.host):
                raise ValueError("Expected a reviewed laboratory URL")
        self._limits = limits
        self._network_factory = network_factory
        self._gateway = gateway
        self._synthetic_renderer = synthetic_renderer
        self._clock = clock
        self._wall_clock = wall_clock
        self._wait = wait
        self._sessions: dict[str, _Session] = {}
        self._registry_lock = Lock()

    def start(
        self, subject: SubjectInput, *, owner: str, discover: bool = True, use_analysis_llm: bool = False,
        require_public_email: bool = False,
    ) -> SessionView:
        if not owner:
            raise SessionError(422, "invalid_owner", "A server session owner is required")
        try:
            subject = SubjectInput.model_validate(subject)
        except ValidationError:
            raise SessionError(422, "invalid_subject", "The subject input is invalid") from None
        if not all(_safe_query_field(field) for field in (subject.name, subject.organization)):
            raise SessionError(422, "invalid_subject", "Enter the name and university without an email address")
        started = self._clock()
        request_id = f"req_{uuid4().hex}"
        reference = SubjectRef(
            subject_id=f"subject_{uuid4().hex}", name=subject.name, organization=subject.organization,
        )
        elapsed = None
        if discover:
            official = " ".join(subject.organization.split())
            if official == "숭실대":
                official = "숭실대학교"
            abbreviation = next(iter(ORGANIZATION_ABBREVIATIONS.get(official, ())), None)
            if abbreviation is not None and not _safe_query_field(abbreviation):
                raise SessionError(422, "invalid_organization", "The organization search configuration is invalid")
            search = DiscoveryRequest(
                schema_version=_SCHEMA, request_id=request_id, name=subject.name,
                official_organization=official, verified_abbreviation=abbreviation,
            )
            discovery = self._discover(search)
            elapsed = self._clock() - started
        else:
            discovery = DiscoveryReport(
                schema_version=_SCHEMA, request_id=request_id,
                status=DiscoveryStatus.NOT_RUN, outcome=Discoverability.NOT_RUN,
            )
        state = SessionState(
            schema_version=_SCHEMA, request_id=request_id, revision=0, phase=SessionPhase.AWAITING_LABORATORY_APPROVAL,
            subject=reference, discoverability=discovery,
        )
        now = self._clock()
        entry = _Session(state, owner, started, now, now + _TTL, subject, elapsed,
                         use_analysis_llm=use_analysis_llm is True, require_public_email=require_public_email)
        with self._registry_lock:
            self._sessions[request_id] = entry
        with entry.lock:
            return self._view(entry)

    def get_state(self, request_id: str, *, owner: str) -> SessionView:
        with self._locked(request_id, owner) as entry:
            return self._view(entry)

    def _remember_web_approvals(self, request_id, *, owner, revision, profiling, analysis):
        """Bind verified web consent to this owner and pending selection only."""
        with self._locked(request_id, owner) as entry:
            self._require_phase(entry, revision, SessionPhase.AWAITING_LABORATORY_APPROVAL)
            entry.web_approvals = (profiling is True, analysis is True and entry.use_analysis_llm)

    def approve(
        self, request_id: str, approval: ApprovalInput, *, owner: str, revision: int,
        profiling_llm_approved: bool | None = None, analysis_llm_approved: bool = False,
    ) -> SessionView:
        """Set transfer approvals for this session. None preserves trusted B gateway injection."""
        with self._locked(request_id, owner) as entry:
            self._require_phase(entry, revision, SessionPhase.AWAITING_LABORATORY_APPROVAL)
            try:
                supplied = _APPROVAL_INPUT.validate_python(approval)
                main = supplied.scope_url
                candidate_id = None
                if supplied.origin == "search_candidate":
                    candidate_id = supplied.candidate_id
                    candidate = next(
                        (item for item in entry.state.discoverability.candidates if item.candidate_id == candidate_id),
                        None,
                    )
                    if candidate is None:
                        raise ValueError("Unknown candidate")
                    main = candidate.main_url
                if not self._reviewed(main) or not _same_scope(main, supplied.scope_url):
                    raise ValueError("Unreviewed laboratory scope")
                approved = LaboratoryApproval(
                    schema_version=_SCHEMA, request_id=request_id, laboratory_id=f"lab_{uuid4().hex}",
                    origin=supplied.origin, main_url=main, scope_url=supplied.scope_url,
                    candidate_id=candidate_id, approved_at=self._wall_clock(),
                )
                entry.state.discoverability.target_match(approved)
            except (ValueError, UnicodeError):
                raise SessionError(422, "invalid_approval", "Select a reviewed laboratory URL and scope") from None
            now = self._clock()
            try:
                exploration = ExplorationSession(
                    approved, subject=entry.state.subject, limits=self._limits,
                    network=None if self._network_factory is None else self._network_factory(),
                    clock=self._clock, wall_clock=self._wall_clock, wait=self._wait,
                    synthetic_renderer=self._synthetic_renderer,
                )
                gateway = self._gateway
                if profiling_llm_approved is True and gateway is None:
                    gateway = ContextGateway()
                elif profiling_llm_approved is not None and profiling_llm_approved is not True:
                    gateway = None
                entry.profiling = ProfilingState(
                    entry.subject_input, entry.state.subject, approved, exploration=exploration,
                    gateway=gateway, organization_only_on_reject=True,
                    require_public_email=entry.require_public_email,
                )
            except Exception:
                raise SessionError(500, "setup_failed", "The analysis session could not be initialized") from None
            entry.subject_input = None
            entry.profiling_llm_approved = gateway is not None
            entry.analysis_llm_approved = analysis_llm_approved is True
            entry.approval_wait_seconds = now - entry.approval_wait_at
            entry.deadline = now + _TTL
            self._transition(entry, SessionPhase.RUNNING, approval=approved)
            return self._view(entry)

    def respond_confirmation(
        self, request_id: str, response: ConfirmationResponse, *, owner: str,
    ) -> SessionView:
        with self._locked(request_id, owner) as entry:
            self._ensure_available(entry)
            try:
                response = ConfirmationResponse.model_validate(response)
            except ValidationError:
                raise SessionError(422, "invalid_confirmation", "The confirmation response is invalid") from None
            self._require_phase(entry, response.revision, SessionPhase.AWAITING_MEMBER_CONFIRMATION)
            try:
                entry.profiling.request(response)
            except ValueError:
                raise SessionError(409, "confirmation_mismatch", "The response does not match the current offer") from None
            if response.action != "defer":
                now = self._clock()
                entry.confirmation_wait_seconds += now - entry.confirmation_at
                entry.confirmation_at = None
                entry.reply = response
                entry.deadline = now + _TTL
                self._transition(entry, SessionPhase.RUNNING, confirmation=None, membership=None, exploration=None)
            return self._view(entry)

    def advance(self, request_id: str, *, owner: str, revision: int) -> SessionView:
        with self._locked(request_id, owner) as entry:
            self._require_phase(entry, revision, SessionPhase.RUNNING)
            now = self._clock()
            if entry.retry_at is not None and now < entry.retry_at:
                return self._view(entry)
            entry.retry_at = None
            state = entry.profiling
            reply, entry.reply = entry.reply, None
            try:
                step = advance_profiling_v03(state, reply=reply)
            except Exception:
                entry.advance_seconds = (entry.advance_seconds or 0) + (self._clock() - now)
                self._profiling_failure(entry, state.exploration.report_at_boundary())
                return self._view(entry)
            now_after = self._clock()
            entry.advance_seconds = (entry.advance_seconds or 0) + (now_after - now)
            entry.deadline = now_after + _TTL
            if step.response is None:
                if step.retry_after_seconds is not None:
                    entry.retry_at = now_after + step.retry_after_seconds
                    entry.pacing_seconds += step.retry_after_seconds
                self._transition(entry, SessionPhase.RUNNING)
                return self._view(entry)
            report = None
            try:
                report = state.exploration.report_at_boundary(
                    frontier_resolved=step.frontier_resolved,
                    context_unavailable=step.profile_link_context_unavailable,
                )
                profiling = ProfilingResponse.model_validate(step.response)
                if step.request is None:
                    raise ValueError("Missing the applied profiling request")
                profiling.validate_against(step.request)
                if report is None:
                    raise ValueError("No report for the profiling boundary")
                if profiling.context is not None:
                    profiling.context.validate_against(entry.state.subject, entry.state.approval, report.snapshots)
                validate_stage_errors(
                    profiling.errors, "profiling", source_ids={source.source_id for source in report.sources},
                )
                if profiling.candidate_offer is not None:
                    self._publish(entry, profiling, report)
            except ValueError:
                self._profiling_failure(entry, report)
            else:
                if profiling.candidate_offer is None:
                    self._analyze(entry, profiling, report)
            return self._view(entry)

    def cancel(self, request_id: str, *, owner: str, revision: int) -> SessionView:
        with self._locked(request_id, owner) as entry:
            self._require_phase(
                entry, revision, SessionPhase.AWAITING_LABORATORY_APPROVAL,
                SessionPhase.RUNNING, SessionPhase.AWAITING_MEMBER_CONFIRMATION,
            )
            self._terminate(entry, SessionPhase.CANCELLED, self._clock())
            return self._view(entry)

    def get_result(self, request_id: str, *, owner: str) -> DFSAResult:
        with self._locked(request_id, owner) as entry:
            self._ensure_available(entry)
            if entry.state.phase != SessionPhase.COMPLETED:
                raise SessionError(409, "result_pending", "The session has no final result yet")
            return entry.state.result.model_copy(deep=True)

    def get_diagnostics(self, request_id: str, *, owner: str) -> RunDiagnostics:
        """Counts and timings for the local pilot. Does not expose source data."""
        with self._locked(request_id, owner) as entry:
            self._ensure_available(entry)
            if entry.diagnostics is None:
                raise SessionError(409, "result_pending", "The session has no final diagnostics yet")
            return entry.diagnostics

    def expire_due(self) -> int:
        """Expire or evict idle records without interrupting an active batch."""
        with self._registry_lock:
            entries = tuple(self._sessions.items())
        count = 0
        for request_id, entry in entries:
            if entry.lock.acquire(blocking=False):
                try:
                    count += self._expire(request_id, entry)
                finally:
                    entry.lock.release()
        return count

    @contextmanager
    def _locked(self, request_id, owner):
        with self._registry_lock:
            entry = self._sessions.get(request_id)
        if entry is None or entry.owner != owner:
            raise SessionError(404, "session_not_found", "The session was not found")
        with entry.lock:
            self._expire(request_id, entry)
            with self._registry_lock:
                present = self._sessions.get(request_id) is entry
            if not present:
                raise SessionError(410, "session_gone", "The session is no longer available")
            yield entry

    def _expire(self, request_id, entry):
        now = self._clock()
        if now < entry.deadline:
            return False
        if entry.state.phase in _TERMINAL:
            with self._registry_lock:
                return self._sessions.pop(request_id, None) is not None
        self._terminate(entry, SessionPhase.EXPIRED, now)
        return True

    def _terminate(self, entry, phase, now):
        self._transition(entry, phase, confirmation=None, membership=None, exploration=None)
        self._release(entry, now)

    @staticmethod
    def _release(entry, now):
        entry.subject_input = None
        entry.profiling = None
        entry.reply = None
        entry.retry_at = None
        entry.confirmation_at = None
        entry.deadline = now + _TTL

    @staticmethod
    def _ensure_available(entry):
        if entry.state.phase in {SessionPhase.CANCELLED, SessionPhase.EXPIRED}:
            raise SessionError(410, "session_gone", "The session is no longer available")

    @classmethod
    def _require_phase(cls, entry, revision, *phases):
        cls._ensure_available(entry)
        if type(revision) is not int or revision != entry.state.revision or entry.state.phase not in phases:
            raise SessionError(409, "session_conflict", "Refresh the session before retrying")

    def _reviewed(self, url):
        return any(_same_scope(approved, url) for approved in self._approved_scopes)

    def _view(self, entry):
        state = entry.state.model_copy(deep=True)
        candidates = ()
        if state.phase == SessionPhase.AWAITING_LABORATORY_APPROVAL:
            candidates = tuple(item.candidate_id for item in state.discoverability.candidates if self._reviewed(item.main_url))
        delay = None if entry.retry_at is None else entry.retry_at - self._clock()
        return SessionView(state, candidates, delay if delay is not None and delay > 0 else None,
                           entry.web_approvals, entry.module_c.outcome)

    @staticmethod
    def _next_state(entry, phase, **updates):
        return SessionState.model_validate({
            **entry.state.model_dump(), **updates, "phase": phase, "revision": entry.state.revision + 1,
        })

    def _transition(self, entry, phase, **updates):
        entry.state = self._next_state(entry, phase, **updates)

    @staticmethod
    def _discover(request):
        try:
            report = DiscoveryReport.model_validate(run_discovery(request))
            if report.request_id != request.request_id:
                raise ValueError("Discovery request mismatch")
            return report
        except Exception:
            logger.warning("discovery report_failed code=discovery_execution_failed")
            return DiscoveryReport(
                schema_version=_SCHEMA, request_id=request.request_id,
                status=DiscoveryStatus.FAILED, outcome=Discoverability.INDETERMINATE,
                errors=[_error("discovery", "discovery_execution_failed", "Discovery could not complete")],
            )

    def _publish(self, entry, profiling, report):
        confirmation = ConfirmationRequest(
            **profiling.candidate_offer.model_dump(), revision=entry.state.revision + 1,
        )
        state = self._next_state(
            entry, SessionPhase.AWAITING_MEMBER_CONFIRMATION, exploration=report,
            membership=MembershipSummary(status=MembershipStatus.NEEDS_CONFIRMATION), confirmation=confirmation,
        )
        entry.profiling.record_publication(profiling, confirmation)
        now = self._clock()
        entry.confirmation_at = now
        entry.deadline = now + _TTL
        entry.state = state

    def _profiling_failure(self, entry, report):
        if report is not None and report.snapshots:
            profiling = ProfilingResponse(
                schema_version=_SCHEMA, request_id=entry.state.request_id, status=Status.FAILED,
                errors=[_error("profiling", "profiling_execution_failed", "Profiling could not complete")],
            )
            self._finish(entry, report, profiling)
        else:
            self._finish(entry, report, errors=[
                _error("service", "profiling_boundary_unavailable", "The profiling boundary could not be validated"),
            ])

    def _analyze(self, entry, profiling, report):
        if not report.snapshots:
            self._finish(entry, report)
            return
        context = profiling.context
        analysis = None
        if context is not None and context.has_context():
            started = self._clock()
            try:
                request = AnalysisRequest(
                    schema_version=_SCHEMA, request_id=entry.state.request_id, subject=entry.state.subject,
                    approval=entry.state.approval, sources=report.sources, snapshots=report.snapshots, context=context,
                )
            except ValueError:
                self._finish(entry, report, profiling, errors=[
                    _error("service", "analysis_request_invalid", "The analysis boundary could not be validated"),
                ])
                return
            try:
                enabled = entry.use_analysis_llm and entry.analysis_llm_approved
                entry.module_c.outcome = "rule_no_call" if enabled else (
                    "not_approved" if entry.use_analysis_llm else "disabled"
                )
                with observe_hybrid(entry.module_c):
                    analysis = AnalysisResponse.model_validate(run_analysis(request, use_llm=enabled))
                analysis.validate_against(request)
                if enabled and analysis.errors and not entry.module_c.attempts:
                    entry.module_c.outcome = "rule_fallback"
                    entry.module_c.error_category = "analysis"
            except Exception:
                entry.module_c.outcome = "failed"
                entry.module_c.error_category = "analysis"
                analysis = AnalysisResponse(
                    schema_version=_SCHEMA, request_id=entry.state.request_id, status=Status.FAILED,
                    errors=[_error("analysis", "analysis_execution_failed", "Analysis could not complete")],
                )
            finally:
                entry.analysis_seconds = self._clock() - started
        self._finish(entry, report, profiling, analysis)

    def _finish(self, entry, exploration, profiling=None, analysis=None, *, errors=()):
        state = entry.state
        context = None if profiling is None else profiling.context
        stages = Stages(
            exploration=StageStatus.NOT_STARTED if exploration is None else StageStatus(exploration.status.value),
            profiling=StageStatus.SKIPPED if profiling is None else StageStatus(profiling.status.value),
            analysis=StageStatus.SKIPPED if analysis is None else StageStatus(analysis.status.value),
        )
        statuses = stages.exploration, stages.profiling, stages.analysis
        if errors or any(status in {StageStatus.FAILED, StageStatus.PARTIAL_SUCCESS} for status in statuses):
            status = Status.PARTIAL_SUCCESS if context is not None and context.has_context() else Status.FAILED
        elif all(status == StageStatus.SUCCESS for status in statuses):
            status = Status.SUCCESS
        else:
            status = Status.LIMITED
        result = DFSAResult(
            schema_version=_SCHEMA, request_id=state.request_id, status=status, subject=state.subject,
            discoverability=state.discoverability, approved_target_match=state.discoverability.target_match(state.approval),
            approval=state.approval, exploration=exploration, context=context, analysis=analysis, stages=stages,
            profiling_errors=[] if profiling is None else profiling.errors, errors=list(errors),
        )
        membership = None if context is None else MembershipSummary(
            status=context.membership.status, method=context.membership.method,
        )
        completed = self._next_state(
            entry, SessionPhase.COMPLETED, result=result, exploration=exploration,
            membership=membership, confirmation=None,
        )
        now = self._clock()
        entry.diagnostics = self._diagnostics(entry, result, now)
        if entry.require_public_email:
            c = entry.module_c
            # Only fixed categories, counters and enums. Never log provider messages or identifiers.
            known = {
                "invalid_configuration", "execution_failed", "authentication", "permission", "timeout",
                "network_error", "rate_limit", "server_error", "http_error", "invalid_request",
                "insufficient_credits", "model_unavailable", "invalid_response", "response_too_large",
                "invalid_json", "schema_error", "truncated", "refused", "empty_response",
                "call_limit", "request_too_large", "invalid_schema",
            }
            b_errors = {error.code.removeprefix("gateway_") for error in result.profiling_errors}
            categories = sorted(code if code in known else "other" for code in b_errors)
            logger.info(
                "discovery_status=%s discovery_outcome=%s approval_origin=%s "
                "module_b_approval=%s module_b_gateway_attempts=%s module_b_error_category=%s "
                "module_c_llm_enabled=%s module_c_approval=%s module_c_gateway_attempts=%s "
                "module_c_structured_response=%s module_c_validation_completed=%s "
                "module_c_outcome=%s module_c_error_category=%s "
                "exploration=%s profiling=%s analysis=%s final_result_status=%s",
                result.discoverability.status.value, result.discoverability.outcome.value, result.approval.origin,
                entry.profiling_llm_approved, entry.diagnostics.gateway_calls, ",".join(categories) or "none",
                entry.use_analysis_llm, entry.analysis_llm_approved, c.attempts, c.structured_response,
                c.validation_completed, c.outcome, c.error_category,
                stages.exploration.value, stages.profiling.value, stages.analysis.value, status.value,
            )
        if entry.require_public_email and context is not None and not context.has_context():
            # No context means _analyze never entered Module C. Do not infer calls from HTTP status.
            diag = entry.diagnostics
            reason = context.membership.reason
            safe_reasons = {
                "public_email_required", "user_rejected", "competing_email_owner", "different_public_email",
                "membership_contradiction", "ambiguous_membership", "no_verified_candidate",
                "confirmation_no_longer_supported", "offer_no_longer_supported",
            }
            logger.info(
                "acquired_documents=%s acquired_snapshots=%s membership_status=%s membership_method=%s "
                "membership_hold_reason=%s public_email_candidates_count=%s unique_email_match=%s "
                "ownership_status=%s personal_claims=%s organization_claims=%s evidence_count=%s "
                "module_b_gateway_attempts=%s module_c_gateway_attempts=0 module_c_outcome=%s final_result_status=%s",
                diag.acquired_documents, diag.acquired_snapshots, diag.membership_status, diag.membership_method,
                reason if reason in safe_reasons else "other", entry.profiling.public_email_candidates_count,
                entry.profiling.unique_email_match, "verified" if context.ownerships else "not_established",
                diag.personal_claims, diag.organization_claims, diag.evidence, diag.gateway_calls,
                stages.analysis.value, status.value,
            )
        entry.state = completed
        self._release(entry, now)

    @staticmethod
    def _diagnostics(entry, result, now):
        exploration = entry.profiling.exploration.usage
        render_attempts = entry.profiling.exploration.render_attempts
        profiling = entry.profiling.context_diagnostics
        discovery, context, analysis = result.discoverability, result.context, result.analysis
        membership = None if context is None else context.membership
        reports = (discovery, result.exploration, analysis)
        errors = [error for report in reports if report is not None for error in report.errors]
        errors.extend(result.profiling_errors)
        errors.extend(result.errors)
        return RunDiagnostics(
            discovery_queries=len(discovery.queries), discovery_results=len(discovery.results),
            discovery_candidates=len(discovery.candidates), approved_target_match=result.approved_target_match.value,
            membership_status=None if membership is None else membership.status.value,
            membership_method=None if membership is None or membership.method is None else membership.method.value,
            http_requests=exploration.http_requests, acquired_documents=exploration.documents,
            acquired_snapshots=exploration.snapshots, personal_claims=None if context is None else sum(
                claim.owner_id == result.subject.subject_id for claim in context.claims
            ), organization_claims=None if context is None else sum(
                claim.owner_id == result.approval.laboratory_id for claim in context.claims
            ), relations=None if context is None else len(context.relations),
            evidence=None if context is None else len(context.evidence), gateway_calls=profiling.gateway_calls,
            gateway_total_tokens=profiling.total_tokens, discovery_seconds=entry.discovery_seconds,
            exploration_seconds=exploration.active_seconds if exploration.purposes else None,
            profiling_seconds=None if entry.advance_seconds is None else max(
                0, entry.advance_seconds - exploration.active_seconds,
            ), analysis_seconds=entry.analysis_seconds, elapsed_seconds=now - entry.started_at,
            approval_wait_seconds=entry.approval_wait_seconds,
            confirmation_wait_seconds=entry.confirmation_wait_seconds,
            pacing_seconds=entry.pacing_seconds + exploration.pacing_seconds,
            risk_awareness=None if analysis is None else len(analysis.security_risk_awareness),
            recommendations=None if analysis is None else len(analysis.security_recommendations),
            exploration_stop=None if result.exploration is None else result.exploration.stop_reason,
            errors=tuple((error.stage, error.code) for error in errors),
            personal_context_units=profiling.prepared_units["personal"],
            organization_context_units=profiling.prepared_units["organization"],
            gateway_eligible_units=sum(profiling.gateway_eligible_units.values()),
            synthetic_render_needs=entry.profiling.exploration.render_needs,
            synthetic_render_attempts=len(render_attempts),
            synthetic_dom_with_additions=sum(attempt.new_public_content for attempt in render_attempts),
            synthetic_dom_adopted=profiling.adopted_dom_snapshots,
            context_omissions=tuple(sorted((reason, count) for reason, count in profiling.omitted.items() if count)),
        )

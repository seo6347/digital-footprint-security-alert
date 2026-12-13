"""Bounded, request-local static exploration for the v0.3 contract."""

from collections import defaultdict
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import UTC, datetime
import re
import socket
import ssl
from time import monotonic, sleep
from urllib.parse import urldefrag, urljoin, urlsplit
from uuid import uuid4

from dfsa._display_names import bilingual_name
from dfsa._documents import SnapshotReference
from dfsa.contracts.v03 import (
    BudgetUsage, ErrorDetail, ExplorationPurpose, ExplorationReport, ExplorationRequest, LaboratoryApproval,
    Status, SubjectRef,
)
from dfsa.contracts.v03.common import utc_instant
from dfsa.contracts.v03.discovery import scope_contains

from ._frontier_v03 import (
    PUBLIC_ROLES, Frontier, ObservedLink, RedirectHop, classify_links, looks_personal, supports_redirect,
)
from ._robots import RobotsPolicy
from ._render_v03 import RenderAttempt, RenderRole, SyntheticRenderer, has_new_public_content, has_render_hint
from ._state_v03 import (
    Budget, BudgetLimit, DocumentStore, ExplorationUsage, Limits, LinkRef, NavigationAttempt, PaceDeferred,
    PurposeUsage, StopReason,
)
from ._types import FetchError, FetchFailure, FetchProblem, ParseError, ParseFailure
from .fetch import fetch_html
from .parsing import parse_html, parse_synthetic_dom
from .provenance import make_dom_snapshot, make_http_snapshot
from .runner import _normalize
from .transport import PinnedHTTPS, SiteScope
from .url_policy import check_url_text

_AGENT = "DFSA/0.3"
_POLICY_ERRORS = {
    FetchError.INVALID_URL, FetchError.BLOCKED_URL, FetchError.UNSUPPORTED_CONTENT_TYPE,
    FetchError.UNSUPPORTED_ENCODING,
}


@dataclass(frozen=True)
class ExplorationProgress:
    """Pending flags indicate work this session can still perform.

    A retry delay means every remaining candidate for this purpose is waiting
    for pacing. A batch pause has no report. A pacing pause includes a report.
    """

    purpose: ExplorationPurpose
    purpose_pending: bool
    other_purposes_pending: bool
    report: ExplorationReport | None = None
    retry_after_seconds: float | None = None


@dataclass(frozen=True)
class ContextLinkSuggestion:
    """An observed link and the exact target-name evidence in its local region."""

    link: LinkRef
    evidence: SnapshotReference


@dataclass(frozen=True)
class ObservedDestination:
    """Read-only result for B's particular link, in the current frontier."""

    snapshot_id: str | None = None
    pending: bool = False
    suggestion: ContextLinkSuggestion | None = None
    context_unavailable: bool = False
    dom_snapshot_id: str | None = None


@dataclass(frozen=True)
class _FetchTarget:
    source_id: str
    url: str = field(repr=False)


class _ReusedPage(Exception):
    def __init__(self, source_id):
        self.source_id = source_id


class _VisitedPage(Exception):
    pass


def _now():
    return datetime.now(UTC)


def _standard_path(path):
    return path.removesuffix("/index.html").removesuffix("/") or "/"


def _directory_variant(directory_url, origin, destination):
    path = urlsplit(directory_url).path.rstrip("/")
    stem = path.removesuffix("/index.html") if path.endswith("/index.html") else path.removesuffix(".html")
    variants = {stem, stem + "/", stem + ".html", stem + "/index.html"}
    return bool(stem) and origin.path in variants and destination.path in variants


def _local_region(document, block_id):
    while block_id is not None:
        block = document.blocks[block_id]
        if block.tag in {"article", "div", "li", "section", "td", "tr"}:
            return block_id
        block_id = block.parent_id
    return None


class _Navigation:
    """One page deadline applies to robots and all hops in a navigation."""

    def __init__(self, session, candidate, purpose, deadline):
        self.session = session
        self.candidate = candidate
        self.purpose = purpose
        self.deadline = deadline
        self.started = session._budget.clock()
        self.chain = []
        self.redirects = []
        self.directory_url = candidate.url if "directory" in candidate.roles else None

    def open(self, request, *, timeout):
        session = self.session
        url = session._prepare(request.full_url)
        if session._frontier.blocked(url):
            raise FetchProblem(FetchError.BLOCKED_URL, "Page points to another person's profile")
        session._budget.time_left(self.deadline)
        if self.chain:
            support, self.directory_url = session._check_redirect(
                self.candidate, self.purpose, self.chain[-1], url, self.directory_url,
            )
            self.redirects.append(RedirectHop(url, support))
        self.chain.append(url)
        interval = session._robots.interval(
            url, lambda: self._send(session._scope.robots_url, robots=True, interval=0),
        )
        if (source_id := session._frontier.aliases.get(url)) is not None:
            raise _ReusedPage(source_id)
        if url in session._visited:
            raise _VisitedPage()
        return self._send(url, robots=False, interval=interval)

    def _send(self, url, *, robots, interval):
        session = self.session
        budget = session._budget
        first = not robots and len(self.chain) == 1
        session._check_approval_time()
        budget.require_request(first_page_hop=first)
        budget.pace(self.deadline, interval, first_page_hop=first)
        session._check_approval_time()
        if not robots:
            session._visited.add(url)

        def on_request():
            session._check_approval_time()
            budget.time_left(self.deadline)
            budget.sent(self.purpose, url, robots=robots, first_page_hop=first)

        try:
            return session._network.request(
                url, deadline=self.deadline, on_request=on_request,
                headers={
                    "User-Agent": _AGENT, "Accept-Encoding": "identity",
                    "Accept": "text/plain" if robots else "text/html, application/xhtml+xml",
                },
            )
        except socket.gaierror:
            raise FetchProblem(FetchError.DNS_ERROR, "DNS lookup failed") from None
        except ssl.SSLError:
            raise FetchProblem(FetchError.TLS_ERROR, "TLS negotiation failed") from None


class ExplorationSession:
    """Own one approval, budget and document store for a sequential caller.

    Use advance() for cooperative review and purpose changes. run() explicitly
    drains one purpose and returns a cumulative contract report for that run.
    """

    def __init__(
        self, approval: LaboratoryApproval, *, subject: SubjectRef | None = None,
        limits: Limits = Limits(), network=None, clock=monotonic, wait=sleep, wall_clock=_now,
        synthetic_renderer: SyntheticRenderer | None = None,
    ):
        self._approval = LaboratoryApproval.model_validate(approval)
        self._wall_clock = wall_clock
        self._budget = Budget(limits, clock, wait)
        self._network = PinnedHTTPS(clock=clock) if network is None else network
        self._robots = RobotsPolicy(_AGENT)
        self._synthetic_renderer = synthetic_renderer
        self._render_needs: set[tuple[RenderRole, str]] = set()
        self._render_attempts: list[RenderAttempt] = []
        self._renderable_http: dict[str, float] = {}
        self._subject = SubjectRef.model_validate(subject) if subject is not None else None
        self._has_subject = self._subject is not None
        self._name = re.compile(
            r"(?<!\w)" + re.escape(_normalize(subject.name)) + r"(?!\w)" if subject is not None else r"(?!)"
        )
        self._visited = set()
        self._attempts = []
        self._outcomes = {}
        self._resume_at = None
        self._errors = []
        self._usage = []
        self._recorded_limits = set()
        self._rate_limited = False
        try:
            self._scope = SiteScope(self._approval.scope_url)
            main = self._prepare(self._approval.main_url)
        except (ValueError, FetchProblem):
            main = None
        self._frontier = Frontier(main, limits.max_depth)
        self._store = DocumentStore(self._frontier.hidden_sources, approved_at=self._approval.approved_at)
        self._approved_main = main

    @property
    def documents(self) -> DocumentStore:
        return self._store

    @property
    def attempts(self) -> tuple[NavigationAttempt, ...]:
        return tuple(self._attempts)

    @property
    def render_attempts(self) -> tuple[RenderAttempt, ...]:
        return tuple(self._render_attempts)

    @property
    def render_needs(self) -> int:
        return len(self._render_needs)

    @property
    def synthetic_rendering(self) -> bool:
        return self._synthetic_renderer is not None

    def attempt_synthetic_render(self, request: ExplorationRequest, role: RenderRole, parent_id: str) -> bool:
        """Spend one synthetic attempt against a current HTTP representation."""
        purpose = self._check_request(request)
        allowed = {
            "directory": {ExplorationPurpose.MEMBERSHIP},
            "profile": {ExplorationPurpose.MEMBERSHIP, ExplorationPurpose.PERSONAL_CONTEXT},
            "organization": {ExplorationPurpose.ORGANIZATION_CONTEXT},
        }
        if purpose not in allowed[role]:
            raise ValueError("Render role does not match the exploration purpose")
        if (self._synthetic_renderer is None or self._rate_limited or parent_id not in self._renderable_http
                or len(self._render_attempts) >= 3
                or any(item.role == role or item.parent_id == parent_id for item in self._render_attempts)):
            return False
        record = self.documents.snapshots.get(parent_id)
        if record is None or not has_render_hint(record.snapshot.document):
            return False
        self._render_needs.add((role, parent_id))
        budget = self._budget
        page_left = budget.limits.page_seconds - self._renderable_http[parent_id]
        if (page_left <= 0 or budget.active_seconds >= budget.limits.active_seconds
                or len(budget.transmissions) >= budget.limits.max_requests):
            self._recorded_limits.add("budget_exhausted")
            return False
        parent = record.snapshot
        before = budget.active_seconds
        # Count the attempt before invoking any injected code.
        self._render_attempts.append(RenderAttempt(role, parent_id, "started"))
        attempt = RenderAttempt(role, parent_id, "no_capture")
        reason = "frontier_exhausted"
        with budget.active():
            deadline = min(budget.deadline, budget.clock() + page_left)
            try:
                self._check_approval_time()
                budget.time_left(deadline)
                capture = self._synthetic_renderer(deepcopy(parent))
                budget.time_left(deadline)
                if capture is not None:
                    document = parse_synthetic_dom(capture, parent.document, max_bytes=budget.limits.max_html_bytes)
                    snapshot = make_dom_snapshot(parent, document, provenance_version="v0.3", synthetic_dom=capture)
                    changed = has_new_public_content(parent.document, document)
                    self._store._register(snapshot, self._check_approval_time(),
                                          check_deadline=lambda: budget.time_left(deadline))
                    attempt = RenderAttempt(role, parent_id, "captured", snapshot.snapshot_id, changed)
            except BudgetLimit as exc:
                reason = "budget_exhausted"
                self._recorded_limits.add(reason)
                attempt = RenderAttempt(role, parent_id, str(exc))
            except FetchProblem:
                reason = "policy_blocked"
                self._recorded_limits.add(reason)
                attempt = RenderAttempt(role, parent_id, "policy_blocked")
            except Exception:
                reason = "technical_failure"
                self._add_error("synthetic_dom_failed", parent.source_id, retryable=False)
                attempt = RenderAttempt(role, parent_id, "synthetic_dom_failed")
        self._render_attempts[-1] = attempt
        self._usage.append(PurposeUsage(purpose, 0, 0, 0, 0, budget.active_seconds - before, reason))
        return True

    @property
    def usage(self) -> ExplorationUsage:
        budget = self._budget
        return ExplorationUsage(
            http_requests=len(budget.transmissions), unique_urls=len({item.url for item in budget.transmissions}),
            pages=budget.pages, documents=len(self.documents.sources), snapshots=len(self.documents.snapshots),
            duplicates_avoided=sum(item.duplicates_avoided for item in self._usage),
            reused_documents=sum(item.reused_documents for item in self._usage),
            active_seconds=budget.active_seconds, purposes=tuple(self._usage), pacing_seconds=budget.pacing_seconds,
        )

    def report_at_boundary(
        self, *, frontier_resolved: bool = False, context_unavailable: bool = False,
    ) -> ExplorationReport | None:
        """Describe the acquisition so far at B's evaluated purpose boundary."""
        if self._errors:
            reason = "technical_failure"
        elif "budget_exhausted" in self._recorded_limits or not self._budget.can_start_page():
            reason = "budget_exhausted"
        elif "policy_blocked" in self._recorded_limits or context_unavailable:
            reason = "policy_blocked"
        elif frontier_resolved and self._usage and self.pacing_delay is None:
            reason = "frontier_exhausted"
        else:
            return None
        return self._report(reason)

    def require_profiling_binding(self, request: ExplorationRequest, subject: SubjectRef) -> None:
        self._check_request(request)
        if self._subject != subject:
            raise ValueError("Exploration session does not match the profiling subject")

    def main_snapshot_id(self) -> str | None:
        if self._approved_main is None:
            return None
        source_id = self._frontier.visible_alias(self._approved_main)
        record = self.documents.sources.get(source_id)
        return record.snapshot.snapshot_id if record is not None else None

    @property
    def pacing_delay(self) -> float | None:
        if self._resume_at is None or not self.can_advance:
            return None
        delay = self._resume_at - self._budget.clock()
        return delay if delay > 0 else None

    @property
    def can_advance(self) -> bool:
        if self._approved_main is None or self._rate_limited or not self._budget.can_start_page():
            return False
        try:
            self._check_approval_time()
        except FetchProblem:
            return False
        return True

    def inspect_link(
        self, request: ExplorationRequest, ref: LinkRef, *, evidence: SnapshotReference | None = None,
    ) -> ObservedDestination | None:
        """Read the current path and destination for this exact observation."""
        purpose = self._check_request(request)
        try:
            record, link = self._store._link_record(ref)
        except ValueError:
            return None
        document = record.snapshot.document
        url = self._observed_url(document, link)
        if url is None:
            return None
        classification = self._frontier.observation(ref, document.source_id, url, purpose)
        if classification is None:
            return None
        destination_id = self._frontier.visible_alias(url)
        can_visit = self.can_advance and url not in self._visited and url not in self._outcomes
        if classification == "eligible":
            destination = self.documents.sources.get(destination_id)
            return ObservedDestination(
                destination.snapshot.snapshot_id if destination else None, pending=can_visit and destination is None,
                dom_snapshot_id=self._store.rendered_id(destination_id) if destination is not None else None,
            )
        if not self._has_subject or purpose == ExplorationPurpose.ORGANIZATION_CONTEXT:
            return None
        if evidence is None:
            return ObservedDestination(context_unavailable=True)
        suggestion = ContextLinkSuggestion(ref, evidence)
        try:
            self._context_ref(suggestion)
        except ValueError:
            return ObservedDestination(context_unavailable=True)
        if self.can_advance and (can_visit or destination_id is not None):
            return ObservedDestination(pending=True, suggestion=suggestion)
        return ObservedDestination()

    def run(
        self, request: ExplorationRequest, *, preferred_links: tuple[LinkRef, ...] = (),
        context_links: tuple[ContextLinkSuggestion, ...] = (),
    ) -> ExplorationReport:
        progress = self._advance(request, None, preferred_links, context_links)
        assert progress.report is not None
        return progress.report

    def advance(
        self, request: ExplorationRequest, *, max_candidates: int = 2, preferred_links: tuple[LinkRef, ...] = (),
        context_links: tuple[ContextLinkSuggestion, ...] = (), only_preferred: bool = False,
    ) -> ExplorationProgress:
        if type(max_candidates) is not int or max_candidates < 1:
            raise ValueError("Expected a positive exploration batch size")
        return self._advance(request, max_candidates, preferred_links, context_links, only_preferred=only_preferred)

    def _check_request(self, request):
        request = ExplorationRequest.model_validate(request)
        approval = request.approval
        if (
            approval.model_dump(exclude={"approved_at"}) != self._approval.model_dump(exclude={"approved_at"})
            or utc_instant(approval.approved_at) != utc_instant(self._approval.approved_at)
        ):
            raise ValueError("Exploration request does not match the bound approval")
        return request.purpose

    def _check_approval_time(self):
        instant = self._wall_clock()
        if instant.utcoffset() is None:
            raise ValueError("Exploration requires a timezone-aware UTC clock")
        if utc_instant(instant) < utc_instant(self._approval.approved_at):
            raise FetchProblem(FetchError.BLOCKED_URL, "Approval is in the future")
        return instant

    def _prepare(self, url):
        try:
            check_url_text(url)
            page_url, _ = urldefrag(url)
            if scope_contains(self._approval.scope_url, page_url):
                prepared = self._scope.prepare(page_url)
                if urlsplit(prepared).path != "/robots.txt":
                    return prepared
        except (ValueError, FetchProblem):
            pass
        raise FetchProblem(FetchError.BLOCKED_URL, "Page is outside the approved HTTPS scope")

    def _observed_url(self, document, link):
        try:
            href = link.href.strip(" ")
            check_url_text(href)
            return self._prepare(urljoin(document.final_url, href))
        except (ValueError, FetchProblem):
            return None

    def link_destination_key(self, ref: LinkRef) -> tuple[str, str] | None:
        """Compare observed card links without making them eligible for acquisition."""
        try:
            record, link = self._store._link_record(ref)
        except ValueError:
            return None
        url = self._observed_url(record.snapshot.document, link)
        if url is None:
            return None
        source = self._frontier.visible_alias(url)
        return ("source", source) if source is not None else ("url", url)

    def _check_redirect(self, candidate, purpose, previous, url, directory_url):
        node = self._frontier.nodes.get(url)
        observed = False
        observed_directory = None
        if node is not None and node.depth <= self._budget.limits.max_depth:
            if "directory" in node.roles:
                observed_directory = url
            if "main" in node.roles:
                return None, observed_directory
            observed = supports_redirect(node.roles, node.contexts, purpose)
            if not observed and "profile" in node.roles:
                raise FetchProblem(FetchError.BLOCKED_URL, "Redirect points to a personal route")
        origin, destination = urlsplit(previous), urlsplit(url)
        uncertain = node is not None and node.uncertain
        directory_variant = directory_url is not None and _directory_variant(directory_url, origin, destination)
        same_query = origin.query == destination.query
        same_path = same_query and _standard_path(origin.path) == _standard_path(destination.path)
        personal_origin = (
            "profile" in candidate.roles and not candidate.roles & PUBLIC_ROLES
            or purpose in candidate.contexts
        )
        unconfirmed = looks_personal(url) or looks_personal(previous) or uncertain or personal_origin
        changes_directory_query = directory_variant and not same_query
        if not changes_directory_query:
            inherited = directory_url if directory_variant and not uncertain else None
            next_directory = observed_directory or inherited
            if (same_path and not uncertain) or not unconfirmed:
                return None, next_directory
            if inherited is not None:
                return (inherited, "directory"), next_directory
        if observed:
            return (url, purpose), observed_directory
        message = ("Directory redirect changes the observed query" if changes_directory_query
                   else "Redirect points to an unconfirmed personal route")
        raise FetchProblem(FetchError.BLOCKED_URL, message)

    def _preferred(self, refs):
        sources = defaultdict(set)
        for ref in refs:
            record, link = self._store._link_record(ref)
            document = record.snapshot.document
            if (url := self._observed_url(document, link)) is not None:
                sources[url].add(document.source_id)
        return sources

    def _visible_preferences(self, sources_by_url):
        return {url for url, sources in sources_by_url.items() if sources - self._frontier.hidden_sources}

    def _context_ref(self, suggestion):
        if type(suggestion) is not ContextLinkSuggestion or type(suggestion.evidence) is not SnapshotReference:
            raise ValueError("Expected a link and its target-context evidence")
        record, link = self._store._link_record(suggestion.link)
        document = record.snapshot.document
        url = self._observed_url(document, link)
        if url is None or self._frontier.blocked(url):
            raise ValueError("Link is outside the approved exploration policy")
        evidence = suggestion.evidence
        region = _local_region(document, link.block_id)
        if (not self._frontier.is_uncertain(suggestion.link) or not record.verified.check_text(evidence)
                or region is None or region != _local_region(document, evidence.block_id)):
            raise ValueError("Link requires observed target evidence in its local region")
        if not self._name.fullmatch(_normalize(evidence.quote)):
            pair = bilingual_name(evidence.quote)
            if (pair is None or not any(self._name.fullmatch(_normalize(name)) for name in pair)
                    or evidence.text_id not in link.text_indices or link.text.strip() != evidence.quote.strip()):
                raise ValueError("Link requires a verified target name in its original label")
        return suggestion.link

    def _advance(self, request, max_candidates, preferred_links, context_links, *, only_preferred=False):
        purpose = self._check_request(request)
        preferred = self._preferred(preferred_links)
        if context_links and (not self._has_subject or purpose == ExplorationPurpose.ORGANIZATION_CONTEXT):
            raise ValueError("Target context is allowed only for membership or personal exploration")
        before_http = len(self._budget.transmissions)
        before_time = self._budget.active_seconds
        new_documents = 0
        reused = set()
        checked = set()
        avoided = 0
        remaining_batch = max_candidates
        restrictions = set()
        paused = False
        pacing_pause = False
        approved = self._approved_main is not None
        with self._budget.active():
            if approved:
                try:
                    self._check_approval_time()
                except FetchProblem:
                    approved = False
            policy = not approved or (purpose == ExplorationPurpose.PERSONAL_CONTEXT and not self._has_subject)
            if not policy:
                self._frontier.add_context(purpose, [self._context_ref(suggestion) for suggestion in context_links])
                while True:
                    needs_depth = False
                    preferred_urls = self._visible_preferences(preferred)
                    for node in self._frontier.candidates(purpose, preferred_urls):
                        if only_preferred and node.url not in preferred_urls:
                            continue
                        if node.depth > self._budget.limits.max_depth:
                            needs_depth = True
                            continue
                        if node.url in checked:
                            continue
                        if (source_id := self._frontier.visible_alias(node.url)) is not None:
                            reused.add(source_id)
                        elif node.url in self._outcomes or node.url in self._visited:
                            restrictions.add(self._outcomes.get(node.url))
                        else:
                            break
                        checked.add(node.url)
                        avoided += 1
                    else:
                        if needs_depth:
                            restrictions.add("budget_exhausted")
                        break
                    if self._rate_limited:
                        break
                    try:
                        deadline = self._budget.page_deadline()
                    except BudgetLimit:
                        restrictions.add("budget_exhausted")
                        break
                    if self._resume_at is not None and self._budget.clock() < self._resume_at:
                        pacing_pause = True
                        break
                    if remaining_batch == 0:
                        paused = True
                        break
                    checked.add(node.url)
                    if remaining_batch is not None:
                        remaining_batch -= 1
                    try:
                        self._resume_at = None
                        outcome, reused_id, duplicate = self._acquire(node, purpose, deadline)
                    except PaceDeferred as exc:
                        self._resume_at = exc.ready_at
                        pacing_pause = True
                        break
                    self._outcomes[node.url] = outcome
                    if outcome is None and not duplicate and self._frontier.visible_alias(node.url) is not None:
                        new_documents += 1
                    if reused_id is not None:
                        reused.add(reused_id)
                    avoided += int(duplicate)
                    restrictions.add(outcome)
        self._recorded_limits.update(restrictions & {"budget_exhausted", "policy_blocked"})
        if policy:
            self._recorded_limits.add("policy_blocked")
        can_progress = approved and not self._rate_limited and self._budget.can_start_page()
        pending = can_progress and not policy and self._pending(
            purpose, self._visible_preferences(preferred), only_preferred=only_preferred,
        )
        retry_after = None
        if pending and self._resume_at is not None:
            delay = self._resume_at - self._budget.clock()
            retry_after = delay if delay > 0 else None
        reason: StopReason | None = None
        if not paused:
            if pacing_pause or "budget_exhausted" in restrictions:
                reason = "budget_exhausted"
            elif self._errors:
                reason = "technical_failure"
            elif policy or "policy_blocked" in restrictions:
                reason = "policy_blocked"
            else:
                reason = "frontier_exhausted"
        self._usage.append(PurposeUsage(
            purpose=purpose, http_requests=len(self._budget.transmissions) - before_http,
            new_documents=new_documents, reused_documents=len(reused), duplicates_avoided=avoided,
            active_seconds=self._budget.active_seconds - before_time, stop_reason=None if paused else reason,
        ))
        others = can_progress and any(
            self._pending(other)
            for other in ExplorationPurpose
            if other != purpose and (self._has_subject or other != ExplorationPurpose.PERSONAL_CONTEXT)
        )
        return ExplorationProgress(purpose, pending, others, None if paused else self._report(reason), retry_after)

    def _pending(self, purpose, preferred=(), *, only_preferred=False):
        return any(
            (not only_preferred or node.url in preferred)
            and node.depth <= self._budget.limits.max_depth and self._frontier.visible_alias(node.url) is None
            and node.url not in self._outcomes and node.url not in self._visited
            for node in self._frontier.candidates(purpose, preferred)
        )

    def _acquire(self, node, purpose, deadline):
        target = _FetchTarget(f"src_{uuid4().hex}", node.url)
        navigation = _Navigation(self, node, purpose, deadline)
        outcome, reused, duplicate, detail = self._capture(target, navigation)
        self._attempts.append(NavigationAttempt(
            purpose, target.source_id, node.url, tuple(navigation.chain), outcome, detail,
        ))
        return outcome, reused, duplicate

    def _capture(self, target, navigation):
        deadline = navigation.deadline
        node = navigation.candidate
        try:
            fetched = fetch_html(
                target, timeout=self._budget.limits.page_seconds, max_body_bytes=self._budget.limits.max_html_bytes,
                opener=navigation, prepare_url=self._prepare, user_agent=_AGENT,
            )
            self._budget.time_left(deadline)
            if isinstance(fetched, FetchFailure):
                return self._fetch_failure(fetched), None, False, fetched.kind.value
            captured_at = self._check_approval_time()
            document = parse_html(fetched)
            self._budget.time_left(deadline)
            if isinstance(document, ParseFailure):
                if document.kind == ParseError.STRUCTURE_LIMIT:
                    return "budget_exhausted", None, False, document.kind.value
                self._add_error(document.kind.value, document.source_id, retryable=False)
                return "technical_failure", None, False, document.kind.value
            snapshot = make_http_snapshot(document, provenance_version="v0.3")
            urls = tuple(self._observed_url(document, link) for link in document.links)
            classifications = classify_links(document, urls, self._name, from_directory=navigation.directory_url is not None)
            links = tuple(
                ObservedLink(LinkRef(snapshot.snapshot_id, index), url, evidence)
                for index, (url, evidence) in enumerate(zip(urls, classifications, strict=True))
                if url is not None and (evidence.roles or evidence.uncertain or evidence.unrelated)
            )
            self._budget.time_left(deadline)
            self._store._register(snapshot, captured_at, check_deadline=lambda: self._budget.time_left(deadline))
            self._frontier.attach(navigation.chain, navigation.redirects, document.source_id, links)
            if self._synthetic_renderer is not None and fetched.http_status == 200 and fetched.content_type == "text/html":
                self._renderable_http[snapshot.snapshot_id] = self._budget.clock() - navigation.started
        except _ReusedPage as reused:
            self._frontier.attach(navigation.chain, navigation.redirects, reused.source_id)
            if self._frontier.visible_alias(node.url) is None:
                return "policy_blocked", None, True, "redirect_provenance_unavailable"
            return None, reused.source_id, True, "redirect_reuse"
        except _VisitedPage:
            return None, None, True, "already_visited"
        except BudgetLimit as exc:
            return "budget_exhausted", None, False, str(exc)
        except FetchProblem as exc:
            return "policy_blocked", None, False, exc.kind.value
        return None, None, False, None

    def _fetch_failure(self, fetched):
        if fetched.kind == FetchError.BODY_TOO_LARGE:
            return "budget_exhausted"
        if fetched.kind in _POLICY_ERRORS or fetched.http_status in (401, 403):
            return "policy_blocked"
        if fetched.http_status in (404, 410):
            return None
        if fetched.kind == FetchError.HTTP_RATE_LIMITED:
            self._rate_limited = True
        self._add_error(fetched.kind.value, fetched.source_id, retryable=fetched.error.retryable)
        return "technical_failure"

    def _add_error(self, code, source_id, *, retryable):
        self._errors.append(ErrorDetail(
            stage="exploration", code=code, message="Could not acquire the exploration document",
            source_id=source_id, retryable=retryable,
        ))

    def _report(self, reason):
        sources, snapshots = self.documents.metadata()
        if self._errors:
            status = Status.PARTIAL_SUCCESS if sources else Status.FAILED
        else:
            status = Status.SUCCESS if reason == "frontier_exhausted" else Status.LIMITED
        report = ExplorationReport(
            schema_version="v0.3", request_id=self._approval.request_id, status=status, stop_reason=reason,
            budget=BudgetUsage(
                request_limit=self._budget.limits.max_requests, requests_used=len(self._budget.transmissions),
            ),
            sources=sources, snapshots=snapshots, errors=self._errors,
        )
        report.validate_against(self._approval)
        return report

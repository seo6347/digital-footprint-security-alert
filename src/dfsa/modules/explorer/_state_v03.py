"""Request-local storage and accounting for the v0.3 Explorer."""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime
from math import isfinite
from types import MappingProxyType
from typing import Literal

from dfsa._documents import DocumentSnapshot, ParsedLink, SnapshotReference
from dfsa.contracts.v03 import ExplorationPurpose, SnapshotRef, SourceRef
from dfsa.contracts.v03.common import utc_instant

from .parsing import original_evidence_tags
from .provenance import VerifiedHTTPSnapshot, _has_intact_snapshot, check_snapshot_reference

StopReason = Literal["frontier_exhausted", "budget_exhausted", "policy_blocked", "technical_failure"]


@dataclass(frozen=True)
class Limits:
    max_requests: int = 40
    max_pages: int = 30
    max_depth: int = 3
    page_seconds: float = 10
    active_seconds: float = 90
    max_html_bytes: int = 2 * 1024 * 1024
    request_interval: float = 1

    def __post_init__(self):
        counts = (self.max_requests, self.max_pages, self.max_html_bytes)
        if any(type(value) is not int or value < 1 for value in counts):
            raise ValueError("Expected positive exploration counts")
        if type(self.max_depth) is not int or self.max_depth < 0:
            raise ValueError("Expected a nonnegative exploration depth")
        bounds = (self.page_seconds, self.active_seconds, self.request_interval)
        if any(not isfinite(value) or value <= 0 for value in bounds):
            raise ValueError("Expected finite positive exploration timings")


class BudgetLimit(Exception):
    """The next unit of work would exceed an exploration limit."""


class PaceDeferred(Exception):
    """A first page hop can be attempted after the request interval elapses."""

    def __init__(self, ready_at):
        super().__init__("request_interval")
        self.ready_at = ready_at


@dataclass(frozen=True)
class LinkRef:
    snapshot_id: str
    link_index: int


@dataclass(frozen=True)
class CapturedDocument:
    verified: VerifiedHTTPSnapshot | CheckedDOMSnapshot
    captured_at: datetime

    @property
    def snapshot(self):
        return self.verified.snapshot


class _CheckedSnapshot(VerifiedHTTPSnapshot):
    _provenance_version = "v0.3"

    def check_text(self, reference):
        # A reader can change its detached copy after it left the store.
        return check_snapshot_reference(self.snapshot, reference, provenance_version=self._provenance_version)


@dataclass(frozen=True)
class CheckedDOMSnapshot:
    snapshot: DocumentSnapshot

    def __post_init__(self):
        capture = self.snapshot.synthetic_dom
        if (self.snapshot.method != "rendered_dom" or capture is None
                or not _has_intact_snapshot(self.snapshot, "v0.3")
                or not original_evidence_tags(self.snapshot.document, visibility=capture.nodes).structure_matches):
            raise ValueError("Expected an intact synthetic DOM and visibility record")

    def check_text(self, reference: SnapshotReference) -> bool:
        return check_snapshot_reference(self.snapshot, reference, provenance_version="v0.3")


class _DocumentView(Mapping[str, CapturedDocument]):
    def __init__(self, records, restricted_sources):
        self._records = records
        self._restricted_sources = restricted_sources

    def _lookup(self, key):
        record = self._records[key]
        if record.snapshot.source_id in self._restricted_sources:
            raise KeyError(key)
        return record

    def __getitem__(self, key):
        return deepcopy(self._lookup(key))

    def __iter__(self):
        return (key for key, record in self._records.items()
                if record.snapshot.source_id not in self._restricted_sources)

    def __len__(self):
        return sum(1 for _ in self)

    def _visible(self):
        for key in self:
            yield key, self._records[key]


class DocumentStore:
    """Request-local snapshots with detached reads and a private write boundary."""

    def __init__(self, restricted_sources, *, approved_at=None):
        self._approved_at = approved_at
        self._sources = {}
        self._snapshots = {}
        self._rendered = {}
        self._source_view = _DocumentView(self._sources, restricted_sources)
        self._snapshot_view = _DocumentView(self._snapshots, restricted_sources)

    @property
    def sources(self) -> Mapping[str, CapturedDocument]:
        return MappingProxyType(self._source_view)

    @property
    def snapshots(self) -> Mapping[str, CapturedDocument]:
        return MappingProxyType(self._snapshot_view)

    def _register(self, snapshot: DocumentSnapshot, captured_at: datetime, *, check_deadline):
        if (captured_at.utcoffset() is None or (self._approved_at is not None
                and utc_instant(captured_at) < utc_instant(self._approved_at))):
            raise ValueError("Invalid snapshot capture time")
        stored = deepcopy(snapshot)
        if stored.method == "http_html":
            record = CapturedDocument(_CheckedSnapshot(stored), captured_at)
            if stored.source_id in self._sources:
                raise ValueError("Document source or snapshot is already registered")
        else:
            try:
                parent = self._source_view._lookup(stored.source_id)
            except KeyError:
                raise ValueError("DOM requires a current HTTP source") from None
            if (stored.source_id in self._rendered or stored.parent_http_snapshot_id != parent.snapshot.snapshot_id
                    or stored.document.original_url != parent.snapshot.document.original_url
                    or stored.final_url != parent.snapshot.final_url
                    or not _has_intact_snapshot(parent.snapshot, "v0.3")
                    or utc_instant(captured_at) < utc_instant(parent.captured_at)):
                raise ValueError("DOM must correspond to its current HTTP parent and capture time")
            record = CapturedDocument(CheckedDOMSnapshot(stored), captured_at)
        if snapshot.snapshot_id in self._snapshots:
            raise ValueError("Document source or snapshot is already registered")
        check_deadline()
        if stored.method == "http_html":
            self._sources[stored.source_id] = record
        else:
            self._rendered[stored.source_id] = stored.snapshot_id
        self._snapshots[stored.snapshot_id] = record

    def rendered_id(self, source_id: str) -> str | None:
        snapshot_id = self._rendered.get(source_id)
        return snapshot_id if snapshot_id in self._snapshot_view else None

    def _link_record(self, ref):
        if type(ref) is not LinkRef or not isinstance(ref.snapshot_id, str) or type(ref.link_index) is not int:
            raise ValueError("Unknown exploration link reference")
        try:
            record = self._snapshot_view._lookup(ref.snapshot_id)
        except KeyError:
            raise ValueError("Unknown exploration link reference") from None
        links = record.snapshot.document.links
        if not 0 <= ref.link_index < len(links):
            raise ValueError("Unknown exploration link reference")
        return record, links[ref.link_index]

    def link(self, ref: LinkRef) -> ParsedLink:
        return deepcopy(self._link_record(ref)[1])

    def acquired_snapshot_ids(self) -> frozenset[str]:
        """IDs only, including currently hidden records, for request history."""
        return frozenset(self._snapshots)

    def metadata(self) -> tuple[list[SourceRef], list[SnapshotRef]]:
        return (
            [SourceRef(source_id=key, final_url=record.snapshot.final_url)
             for key, record in self._source_view._visible()],
            [SnapshotRef(
                snapshot_id=key, source_id=record.snapshot.source_id, method=record.snapshot.method,
                captured_at=record.captured_at, parent_snapshot_id=record.snapshot.parent_http_snapshot_id,
            ) for key, record in self._snapshot_view._visible()],
        )


@dataclass(frozen=True)
class HttpTransmission:
    purpose: ExplorationPurpose
    url: str = field(repr=False)
    robots: bool


@dataclass(frozen=True)
class NavigationAttempt:
    purpose: ExplorationPurpose
    source_id: str
    url: str = field(repr=False)
    hops: tuple[str, ...] = field(repr=False)
    outcome: StopReason | None
    detail: str | None


@dataclass(frozen=True)
class PurposeUsage:
    purpose: ExplorationPurpose
    http_requests: int
    new_documents: int
    reused_documents: int
    duplicates_avoided: int
    active_seconds: float
    stop_reason: StopReason | None


@dataclass(frozen=True)
class ExplorationUsage:
    http_requests: int
    unique_urls: int
    pages: int
    documents: int
    snapshots: int
    duplicates_avoided: int
    reused_documents: int
    active_seconds: float
    purposes: tuple[PurposeUsage, ...]
    pacing_seconds: float


class Budget:
    """Charge at the transport's pre-send boundary, across all purposes."""

    def __init__(self, limits, clock, wait):
        self.limits = limits
        self.clock = clock
        self.wait = wait
        self.transmissions: list[HttpTransmission] = []
        self.pages = 0
        self.active_seconds = 0.0
        self.pacing_seconds = 0.0
        self.deadline: float | None = None
        self.last_send: float | None = None

    @contextmanager
    def active(self):
        if self.deadline is not None:
            raise RuntimeError("Exploration is already active")
        start = self.clock()
        self.deadline = start + max(0, self.limits.active_seconds - self.active_seconds)
        try:
            yield
        finally:
            self.active_seconds += self.clock() - start
            self.deadline = None

    def time_left(self, page_deadline):
        now = self.clock()
        left = page_deadline - now
        if left <= 0:
            raise BudgetLimit("active_time" if now >= self.deadline else "page_time")
        return left

    def page_deadline(self):
        self.require_request(first_page_hop=True)
        return min(self.deadline, self.clock() + self.limits.page_seconds)

    def require_request(self, *, first_page_hop=False):
        if len(self.transmissions) >= self.limits.max_requests:
            raise BudgetLimit("http_requests")
        if first_page_hop and self.pages >= self.limits.max_pages:
            raise BudgetLimit("pages")
        self.time_left(self.deadline)

    def can_start_page(self):
        return (len(self.transmissions) < self.limits.max_requests and self.pages < self.limits.max_pages
                and self.active_seconds < self.limits.active_seconds)

    def pace(self, page_deadline, interval, *, first_page_hop):
        if self.last_send is not None:
            ready_at = self.last_send + max(self.limits.request_interval, interval)
            delay = ready_at - self.clock()
            if delay > 0:
                if delay >= self.time_left(page_deadline):
                    if first_page_hop:
                        raise PaceDeferred(ready_at)
                    raise BudgetLimit("request_interval")
                start = self.clock()
                self.wait(delay)
                self.pacing_seconds += self.clock() - start
        self.time_left(page_deadline)

    def sent(self, purpose, url, *, robots, first_page_hop):
        self.require_request(first_page_hop=first_page_hop)
        self.transmissions.append(HttpTransmission(purpose, url, robots))
        self.pages += int(first_page_hop)
        self.last_send = self.clock()

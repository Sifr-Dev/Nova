"""NVIF data model and trace builder.

A trace is a DAG of segments. Three segment kinds exist: ``data``
(holds events, in some scope), ``open`` and ``close`` (scope segments
that push/pop the scope stack). Parents must precede children in the
canonical text order, which is a topological order tie-broken by id.
"""
from __future__ import annotations

import heapq
import re
from dataclasses import dataclass, field

from .errors import NvifError

ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
KIND_RE = re.compile(r"^[a-z][a-z0-9_.-]*$")
_SEGMENT_PART = r"[A-Za-z0-9][A-Za-z0-9_.-]*"
SCOPE_RE = re.compile(rf"^(?:-|{_SEGMENT_PART}(?:/{_SEGMENT_PART})*)$")
PATH_RE = re.compile(rf"^{_SEGMENT_PART}(?:/{_SEGMENT_PART})*$")

ROOT = "-"


def check_id(value: str, what: str = "id") -> str:
    if not ID_RE.match(value):
        raise NvifError("E102", f"invalid {what}: {value!r}")
    return value


def check_kind(value: str) -> str:
    if not KIND_RE.match(value):
        raise NvifError("E102", f"invalid event kind: {value!r}")
    return value


def check_scope(value: str, *, allow_root: bool = True) -> str:
    if value == ROOT and not allow_root:
        raise NvifError("E102", "scope path must not be the root '-'")
    if not SCOPE_RE.match(value):
        raise NvifError("E102", f"invalid scope path: {value!r}")
    return value


@dataclass
class Event:
    ts: int
    kind: str
    value: bytes | str = b""
    seq: int | None = None  # assigned by the writer (0..n-1, file order)
    blob: str | None = None  # parsed traces only: digest of spilled value

    def __post_init__(self):
        if isinstance(self.value, str):
            self.value = self.value.encode("utf-8")
        check_kind(self.kind)
        if not isinstance(self.ts, int) or not -(2**63) <= self.ts < 2**63:
            raise NvifError("E102", f"timestamp out of int64 range: {self.ts!r}")


@dataclass
class Segment:
    id: str
    kind: str  # "data" | "open" | "close"
    scope: str  # data: current scope path or '-'; open/close: path pushed/popped
    parents: tuple[str, ...] = ()
    events: list[Event] = field(default_factory=list)

    def __post_init__(self):
        check_id(self.id, "segment id")
        if self.kind not in ("data", "open", "close"):
            raise NvifError("E102", f"invalid segment kind: {self.kind!r}")
        check_scope(self.scope, allow_root=self.kind == "data")
        if self.kind != "data" and self.events:
            raise NvifError("E102", "scope segments carry no events")
        self.parents = tuple(self.parents)
        for p in self.parents:
            check_id(p, "parent id")


@dataclass
class Trace:
    id: str
    segments: list[Segment] = field(default_factory=list)

    def __post_init__(self):
        check_id(self.id, "trace id")


def canonical_order(segments) -> list:
    """Topological order (parents first), ties broken by segment id."""
    by_id: dict[str, object] = {}
    for seg in segments:
        if seg.id in by_id:
            raise NvifError("E104", f"duplicate segment id: {seg.id}")
        by_id[seg.id] = seg
    indegree = {sid: 0 for sid in by_id}
    children: dict[str, list[str]] = {sid: [] for sid in by_id}
    for seg in segments:
        for p in seg.parents:
            if p not in by_id:
                raise NvifError("E104", f"segment {seg.id} has unknown parent {p}")
            if p == seg.id:
                raise NvifError("E106", f"segment {seg.id} is its own parent")
            indegree[seg.id] += 1
            children[p].append(seg.id)
    ready = [sid for sid, d in indegree.items() if d == 0]
    heapq.heapify(ready)
    order = []
    while ready:
        sid = heapq.heappop(ready)
        order.append(by_id[sid])
        for child in children[sid]:
            indegree[child] -= 1
            if indegree[child] == 0:
                heapq.heappush(ready, child)
    if len(order) != len(segments):
        raise NvifError("E106", "segment graph contains a cycle")
    return order


class Builder:
    """Convenience constructor. ``parents=None`` chains to the last added
    segment (genesis if none); ``parents=()`` starts a new root; a plain
    string is one parent; a tuple/list is an explicit parent set (forks
    and merges)."""

    def __init__(self, trace_id: str):
        check_id(trace_id, "trace id")
        self.trace_id = trace_id
        self._segments: list[Segment] = []

    def _resolve_parents(self, parents) -> tuple[str, ...]:
        if parents is None:
            return (self._segments[-1].id,) if self._segments else ()
        if isinstance(parents, str):
            return (parents,)
        return tuple(parents)

    def _add(self, kind: str, scope: str, parents, events, seg_id) -> str:
        sid = seg_id or f"s{len(self._segments)}"
        evs = []
        for e in events:
            if isinstance(e, Event):
                evs.append(Event(e.ts, e.kind, e.value))
            else:
                ts, k, v = e
                evs.append(Event(ts, k, v))
        self._segments.append(Segment(sid, kind, scope, self._resolve_parents(parents), evs))
        return sid

    def data(self, scope: str = ROOT, parents=None, events=(), seg_id: str | None = None) -> str:
        return self._add("data", scope, parents, events, seg_id)

    def open(self, path: str, parents=None, seg_id: str | None = None) -> str:
        return self._add("open", path, parents, (), seg_id)

    def close(self, path: str, parents=None, seg_id: str | None = None) -> str:
        return self._add("close", path, parents, (), seg_id)

    def build(self) -> Trace:
        return Trace(self.trace_id, list(self._segments))

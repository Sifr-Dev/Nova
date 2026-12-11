"""Canonical text codec for NVIF/1.

The canonical form is UTF-8, LF line endings, one final newline, no
blank lines or trailing whitespace, single-space field separators and
fixed field order. Segment digests chain over parent digests; the
trace digest is SHA-256 of the whole canonical text.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field

from .errors import NvifError
from .model import ROOT, Event, Segment, Trace, canonical_order

BLOB_LIMIT = 16384  # values longer than this spill to blob files
FORMAT_LINE = "NVIF/1"

_LITERAL = frozenset(b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._")
_HEX = frozenset(b"0123456789ABCDEF")

_ID = r"[A-Za-z0-9][A-Za-z0-9_.-]*"
_NUM = r"(?:0|[1-9][0-9]*)"
_TS = r"(?:-?[1-9][0-9]*|0)"
_KIND = r"[a-z][a-z0-9_.-]*"
_SCOPE = rf"(?:-|{_ID}(?:/{_ID})*)"
_PATH = rf"{_ID}(?:/{_ID})*"
_HEX64 = r"[0-9a-f]{64}"

_RE_TRACE = re.compile(rf"^trace id=({_ID})$")
_RE_SEG = re.compile(rf"^seg ({_ID}) scope=({_SCOPE}) parents=(\S+)$")
_RE_SCOPE = re.compile(rf"^scope ({_ID}) (open|close) ({_PATH}) parents=(\S+)$")
_RE_EV = re.compile(rf"^ev ({_NUM}) ({_TS}) ({_KIND}) (\S+)$")
_RE_ENDSEG = re.compile(rf"^endseg ({_ID})$")
_RE_ENDTRACE = re.compile(rf"^endtrace segments=({_NUM}) events=({_NUM})$")
_RE_PARENT = re.compile(rf"^({_ID})@({_HEX64})$")


# ---------------------------------------------------------------- escaping

def escape_value(raw: bytes) -> str:
    """Canonical inline token. '~' alone encodes the empty value; every
    byte outside [A-Za-z0-9-._] becomes %XX (uppercase)."""
    if not raw:
        return "~"
    out = []
    for b in raw:
        out.append(chr(b) if b in _LITERAL else f"%{b:02X}")
    return "".join(out)


def unescape_value(token: str, line: int) -> bytes:
    if token == "~":
        return b""
    raw = bytearray()
    tb = token.encode("utf-8")
    i = 0
    while i < len(tb):
        b = tb[i]
        if b == 0x25:  # '%'
            if i + 2 >= len(tb) or tb[i + 1] not in _HEX or tb[i + 2] not in _HEX:
                raise NvifError("E110", f"invalid percent-escape in {token!r}", line)
            raw.append(int(tb[i + 1 : i + 3], 16))
            i += 3
        elif b in _LITERAL:
            raw.append(b)
            i += 1
        else:
            raise NvifError("E110", f"character must be escaped in {token!r}", line)
    if escape_value(bytes(raw)) != token:
        raise NvifError("E110", f"non-canonical escape in {token!r}", line)
    return bytes(raw)


def _value_token(raw: bytes, blobs: dict[str, bytes]) -> str:
    if len(raw) > BLOB_LIMIT:
        digest = hashlib.sha256(raw).hexdigest()
        blobs[digest] = raw
        return f"blob:{digest}"
    return escape_value(raw)


# ------------------------------------------------------------- scope rules

def _parent_path(path: str) -> str:
    return ROOT if "/" not in path else path.rsplit("/", 1)[0]


def check_scopes(segments) -> dict[str, tuple[str, ...]]:
    """Validate the scope stack along every root-to-segment path.

    Returns {segment id: outgoing stack}. All parents of a segment must
    hand over the identical stack (merge rule). ``segments`` must be in
    an order where parents precede children."""
    out_stack: dict[str, tuple[str, ...]] = {}
    for seg in segments:
        if seg.parents:
            stacks = {out_stack[p] for p in seg.parents}
            if len(stacks) != 1:
                raise NvifError(
                    "E107", f"segment {seg.id} merges parents with different scope stacks")
            stack = stacks.pop()
        else:
            stack = ()
        top = stack[-1] if stack else ROOT
        if seg.kind == "open":
            if _parent_path(seg.scope) != top:
                raise NvifError(
                    "E107", f"scope segment {seg.id} opens {seg.scope!r} from {top!r}")
            out_stack[seg.id] = stack + (seg.scope,)
        elif seg.kind == "close":
            if not stack or stack[-1] != seg.scope:
                raise NvifError(
                    "E107", f"scope segment {seg.id} closes {seg.scope!r} but top is {top!r}")
            out_stack[seg.id] = stack[:-1]
        else:  # data
            if seg.scope != top:
                raise NvifError(
                    "E107", f"segment {seg.id} declares scope {seg.scope!r} but stack top is {top!r}")
            out_stack[seg.id] = stack
    return out_stack


# ------------------------------------------------------------------- parsed

@dataclass
class ParsedEvent:
    seq: int
    ts: int
    kind: str
    value: bytes | None = None  # inline raw bytes; None when spilled
    blob: str | None = None

    def to_model(self) -> Event:
        return Event(self.ts, self.kind, self.value or b"", seq=self.seq, blob=self.blob)


@dataclass
class ParsedSegment:
    id: str
    kind: str
    scope: str
    parents: tuple[str, ...] = ()
    parent_refs: dict[str, str] = field(default_factory=dict)
    events: list[ParsedEvent] = field(default_factory=list)
    offset: int = 0
    length: int = 0
    digest: str = ""

    def block_bytes(self, text: bytes) -> bytes:
        return text[self.offset : self.offset + self.length]


@dataclass
class ParsedTrace:
    id: str
    segments: list[ParsedSegment]
    text: bytes
    digest: str

    @property
    def blob_refs(self) -> set[str]:
        return {e.blob for s in self.segments for e in s.events if e.blob}

    @property
    def event_count(self) -> int:
        return sum(len(s.events) for s in self.segments)

    def by_id(self) -> dict[str, ParsedSegment]:
        return {s.id: s for s in self.segments}


@dataclass
class EncodedTrace:
    text: bytes
    digest: str
    trace_id: str
    segments: list[ParsedSegment]
    blobs: dict[str, bytes]

    @property
    def event_count(self) -> int:
        return sum(len(s.events) for s in self.segments)


def segment_digest(parent_digests: list[str], block: bytes) -> str:
    h = hashlib.sha256()
    for d in parent_digests:  # already sorted by parent id
        h.update(bytes.fromhex(d))
    h.update(block)
    return h.hexdigest()


# -------------------------------------------------------------------- encode

def encode_trace(trace: Trace) -> EncodedTrace:
    ordered = canonical_order(trace.segments)
    check_scopes(ordered)
    blobs: dict[str, bytes] = {}
    lines = [FORMAT_LINE, f"trace id={trace.id}"]
    digests: dict[str, str] = {}
    parsed: list[ParsedSegment] = []
    seq = 0
    offset = sum(len(l) + 1 for l in lines)
    for seg in ordered:
        parents_sorted = sorted(seg.parents)
        plist = "-" if not parents_sorted else ",".join(
            f"{p}@{digests[p]}" for p in parents_sorted)
        if seg.kind == "data":
            header = f"seg {seg.id} scope={seg.scope} parents={plist}"
        else:
            header = f"scope {seg.id} {seg.kind} {seg.scope} parents={plist}"
        block_lines = [header]
        parsed_events: list[ParsedEvent] = []
        for ev in seg.events:
            token = _value_token(ev.value, blobs)
            block_lines.append(f"ev {seq} {ev.ts} {ev.kind} {token}")
            parsed_events.append(ParsedEvent(
                seq=seq, ts=ev.ts, kind=ev.kind,
                value=None if token.startswith("blob:") else ev.value,
                blob=token[5:] if token.startswith("blob:") else None))
            seq += 1
        block_lines.append(f"endseg {seg.id}")
        block = "".join(l + "\n" for l in block_lines).encode("utf-8")
        digest = segment_digest([digests[p] for p in parents_sorted], block)
        digests[seg.id] = digest
        parsed.append(ParsedSegment(
            id=seg.id, kind=seg.kind, scope=seg.scope,
            parents=tuple(parents_sorted),
            parent_refs={p: digests[p] for p in parents_sorted},
            events=parsed_events, offset=offset, length=len(block), digest=digest))
        lines.extend(block_lines)
        offset += len(block)
    lines.append(f"endtrace segments={len(ordered)} events={seq}")
    text = "".join(l + "\n" for l in lines).encode("utf-8")
    return EncodedTrace(text=text, digest=hashlib.sha256(text).hexdigest(),
                        trace_id=trace.id, segments=parsed, blobs=blobs)


# -------------------------------------------------------------------- parse

def _parse_parents(token: str, line: int) -> tuple[tuple[str, ...], dict[str, str]]:
    if token == "-":
        return (), {}
    parents, refs = [], {}
    for entry in token.split(","):
        m = _RE_PARENT.match(entry)
        if not m:
            raise NvifError("E102", f"malformed parent reference {entry!r}", line)
        pid, digest = m.groups()
        if pid in refs:
            raise NvifError("E102", f"duplicate parent {pid}", line)
        parents.append(pid)
        refs[pid] = digest
    if parents != sorted(parents):
        raise NvifError("E103", "parent references are not sorted by segment id", line)
    return tuple(parents), refs


def parse_text(data: bytes) -> ParsedTrace:
    """Level 0 (structure): byte-canonical form, grammar, counts and
    canonical segment order. Does not yet check the hash chain."""
    if data.startswith(b"\xef\xbb\xbf"):
        raise NvifError("E101", "UTF-8 BOM is not allowed")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as e:
        raise NvifError("E101", f"trace is not valid UTF-8: {e}") from e
    if "\r" in text:
        raise NvifError("E101", "CR line endings are not allowed (LF only)")
    if not text.endswith("\n") or text.endswith("\n\n"):
        raise NvifError("E101", "trace must end with exactly one final LF")
    lines = text[:-1].split("\n")
    offsets, off = [], 0
    for l in lines:
        if l == "":
            raise NvifError("E101", "blank lines are not allowed", len(offsets) + 1)
        if l != l.rstrip(" \t"):
            raise NvifError("E101", "trailing whitespace is not allowed", len(offsets) + 1)
        if any(ord(c) < 0x20 for c in l):
            raise NvifError("E101", "control characters are not allowed", len(offsets) + 1)
        offsets.append(off)
        off += len(l.encode("utf-8")) + 1

    def need(idx: int, what: str) -> str:
        if idx >= len(lines):
            raise NvifError("E102", f"unexpected end of trace, expected {what}")
        return lines[idx]

    if need(0, "format line") != FORMAT_LINE:
        raise NvifError("E102", f"first line must be {FORMAT_LINE!r}", 1)
    m = _RE_TRACE.match(need(1, "trace header"))
    if not m:
        raise NvifError("E102", "malformed trace header", 2)
    trace_id = m.group(1)

    segments: list[ParsedSegment] = []
    seen: set[str] = set()
    i = 2
    while True:
        line = need(i, "segment or endtrace")
        m_end = _RE_ENDTRACE.match(line)
        if m_end:
            if i != len(lines) - 1:
                raise NvifError("E102", "content after endtrace", i + 2)
            n_seg, n_ev = int(m_end.group(1)), int(m_end.group(2))
            if n_seg != len(segments):
                raise NvifError("E109", f"endtrace declares {n_seg} segments, found {len(segments)}", i + 1)
            found_ev = sum(len(s.events) for s in segments)
            if n_ev != found_ev:
                raise NvifError("E109", f"endtrace declares {n_ev} events, found {found_ev}", i + 1)
            break
        m_seg = _RE_SEG.match(line)
        m_scope = _RE_SCOPE.match(line)
        if m_seg:
            sid, scope, plist = m_seg.group(1), m_seg.group(2), m_seg.group(3)
            kind = "data"
        elif m_scope:
            sid, kind, scope, plist = m_scope.group(1), m_scope.group(2), m_scope.group(3), m_scope.group(4)
        else:
            raise NvifError("E102", f"unrecognised line: {line!r}", i + 1)
        if sid in seen:
            raise NvifError("E104", f"duplicate segment id: {sid}", i + 1)
        parents, refs = _parse_parents(plist, i + 1)
        for p in parents:
            if p not in seen:
                raise NvifError("E104", f"segment {sid} references unknown or later parent {p}", i + 1)
        start_offset = offsets[i]
        i += 1
        events: list[ParsedEvent] = []
        while True:
            eline = need(i, f"endseg {sid}")
            m_endseg = _RE_ENDSEG.match(eline)
            if m_endseg:
                if m_endseg.group(1) != sid:
                    raise NvifError("E102", f"endseg {m_endseg.group(1)} does not close {sid}", i + 1)
                i += 1
                break
            m_ev = _RE_EV.match(eline)
            if not m_ev or kind != "data":
                raise NvifError("E102", f"unrecognised line in segment {sid}: {eline!r}", i + 1)
            seq_s, ts_s, ekind, token = m_ev.groups()
            pev = ParsedEvent(seq=int(seq_s), ts=int(ts_s), kind=ekind)
            if token.startswith("blob:"):
                ref = token[5:]
                if not re.fullmatch(_HEX64, ref):
                    raise NvifError("E102", f"malformed blob reference {token!r}", i + 1)
                pev.blob = ref
            else:
                pev.value = unescape_value(token, i + 1)
                if len(pev.value) > BLOB_LIMIT:
                    raise NvifError(
                        "E114", f"inline value of {len(pev.value)} bytes exceeds the "
                        f"{BLOB_LIMIT}-byte spill limit", i + 1)
            events.append(pev)
            i += 1
        segments.append(ParsedSegment(
            id=sid, kind=kind, scope=scope, parents=parents, parent_refs=refs,
            events=events, offset=start_offset,
            length=offsets[i - 1] + len(lines[i - 1].encode("utf-8")) + 1 - start_offset))
        seen.add(sid)

    # Canonical segment order: file order must equal the topo order
    # with id tie-breaking (parents are guaranteed to precede here).
    try:
        want = [s.id for s in canonical_order(
            [Segment(s.id, s.kind, s.scope, s.parents) for s in segments])]
    except NvifError:
        raise
    if want != [s.id for s in segments]:
        raise NvifError("E103", "segments are not in canonical topological order")

    for seg in segments:  # provisional digest from header parent refs
        seg.digest = segment_digest(
            [seg.parent_refs[p] for p in seg.parents], seg.block_bytes(data))
    return ParsedTrace(id=trace_id, segments=segments, text=data,
                       digest=hashlib.sha256(data).hexdigest())


# --------------------------------------------------------------- chain check

def check_chain(parsed: ParsedTrace) -> None:
    """Level 1: parent digest references, scope discipline, sequence and
    per-path timestamp monotonicity. Updates segment digests to the
    recomputed (chain) values."""
    computed: dict[str, str] = {}
    for seg in parsed.segments:
        for pid in seg.parents:
            if seg.parent_refs[pid] != computed[pid]:
                raise NvifError(
                    "E105", f"segment {seg.id} cites a wrong digest for parent {pid}")
        seg.digest = segment_digest(
            [computed[p] for p in seg.parents], seg.block_bytes(parsed.text))
        computed[seg.id] = seg.digest
    check_scopes(parsed.segments)
    seq = 0
    eff_ts: dict[str, int | None] = {}
    for seg in parsed.segments:
        known = [eff_ts[p] for p in seg.parents if eff_ts[p] is not None]
        last = max(known) if known else None
        for ev in seg.events:
            if ev.seq != seq:
                raise NvifError("E108", f"event sequence {ev.seq} breaks 0..n-1 order at {ev.seq}")
            if last is not None and ev.ts < last:
                raise NvifError(
                    "E108", f"event {ev.seq} timestamp {ev.ts} goes backwards from {last} on its path")
            last = ev.ts
            seq += 1
        eff_ts[seg.id] = last


def to_model(parsed: ParsedTrace) -> Trace:
    """Rebuild a model trace. Spilled values come back empty (their bytes
    live in the blob store, not the text); re-encoding re-derives the
    same blob references only if the caller restores blob bytes."""
    return Trace(parsed.id, [
        Segment(s.id, s.kind, s.scope, s.parents,
                [Event(e.ts, e.kind, e.value or b"", seq=e.seq, blob=e.blob)
                 for e in s.events])
        for s in parsed.segments])

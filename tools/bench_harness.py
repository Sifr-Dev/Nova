#!/usr/bin/env python3
"""Nova benchmark harness: REF-1 manifest recording, p95 gate, bare-ms lint.

Scope (SPEC-0001 Performance row, spec/SPEC-0001.md:29): performance
budgets are *ceilings on REF-1* named by PERF budget IDs
(``PERF-INC`` / ``PERF-COLD`` / ``PERF-COMP`` / ``PERF-RUN``);
``UnknownHeap=0`` allocation sites+bytes (v1); a claim MUST cite its
budget ID and MUST NEVER be a bare millisecond figure.  This tool
evaluates *supplied* samples against those rules and records a
deterministic REF-1 manifest.  It does not invent timings: wall-clock
measurement, if wanted, goes through :func:`measure_samples` with an
injectable clock (tests inject a fake clock).

What the spec does and does not publish -- an important honesty point:
SPEC-0001 names the four PERF IDs but publishes NO numeric ceiling for
any of them (verified by grep over the whole tree at time of writing).
:const:`BUDGETS` therefore records ``ceiling_ms=None`` /
``"unpublished-in-spec"`` for every ID instead of inventing numbers
that would diverge from the single source of truth.  Consequences:

- a benchmark whose only ceiling is "the spec table" is reported
  ``UNVERIFIED`` (never ``PASS``): the gate statistic is computed and
  recorded, but no spec ceiling exists to pass against;
- a caller may supply an explicit ``ceiling_ms`` per benchmark (e.g.
  a WCET ``Declared`` budget, timers TC-V2/TC-V4).  It is recorded in
  the manifest labelled ``caller-supplied`` -- never presented as a
  spec value -- and the p95 gate is applied against it.

Statistic: p95 by the *nearest-rank* method (no interpolation):
sorted ascending, rank ``ceil(0.95 * n)``, value at that 1-based rank.
The worst (max) sample is also recorded and flagged separately
(``worst_exceeds_ceiling``) so a passing p95 never hides a slow tail.

UnknownHeap gate (SPEC-ALLOCATORS.md AL-A2/AL-A3): at every snapshot
and at exit, ``UnknownHeap sites=0`` AND ``bytes=0`` MUST hold;
otherwise NOVA-A012 (CL-2).  The gate fails closed (AL-A4): a missing
counter is a failure, not a pass -- ``0`` means "classified clean",
absence means "never classified".

REF-1 target (optimizer.md section 6): x86-64 Linux, 128-bit baseline
vector width (SSE2 class), no wider ISA assumed.  A measurement whose
recorded target is not REF-1 cannot cite a PERF budget and fails.

Manifest: deterministic canonical JSON (sorted keys, compact
separators, trailing LF -- same discipline as
``nova_conformance.manifest``), no timestamps, entries sorted by
benchmark id, whole-manifest SHA-256 digest recorded inside.  Fields
mirror the TC-V4 evidence record: target (REF-1 class), budget,
measured worst/p95, corpus identity when supplied.

Bare-ms lint: a numeric millisecond claim on a line that does not cite
a PERF budget ID on the same line is a finding.  Field names such as
``p95_ms`` are not claims (the unit must not be glued to an identifier
with ``_``).  A line may opt out explicitly with the marker
``bench-harness:allow-bare-ms`` (for lint-rule negative examples).

Usage:
    python3 tools/bench_harness.py                 # demo report (fake samples)
    python3 tools/bench_harness.py budgets [--json]
    python3 tools/bench_harness.py report --samples SAMPLES.json [--json]
                                          [--manifest-out PATH] [--lint FILE...]
    python3 tools/bench_harness.py report --demo
    python3 tools/bench_harness.py lint FILE... [--json]

Sample input JSON::

    {"target": {"id": "REF-1", ...},            # optional; default REF-1
     "corpus": {"id": "gate0", "sha256": "..."}, # optional corpus identity
     "benchmarks": [
       {"id": "INC-check", "budget_id": "PERF-INC",
        "samples_ms": [1.0, 1.1, ...],
        "ceiling_ms": 5.0,                       # optional, caller-supplied
        "unknown_heap": {"sites": 0, "bytes": 0}}]}

Flat aliases are accepted: ``name`` for ``id``, ``samples`` for
``samples_ms``, ``unknown_heap_sites``/``unknown_heap_bytes`` flat keys.

Exit status: 0 = PASS / no lint findings, 1 = gate or lint failure,
2 = input or I/O error.  Stdlib only.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Mapping, Sequence

__all__ = [
    "FORMAT", "VERSION", "REF1_TARGET", "REF1_ID", "BUDGETS", "BUDGET_TABLE",
    "PERF_BUDGETS", "PERF_BUDGET_IDS", "UnknownHeapCounter", "GateResult",
    "BenchmarkResult", "LintFinding", "nearest_rank", "percentile_nearest_rank",
    "p95_nearest_rank", "compute_p95", "p95", "unknown_heap_gate",
    "gate_unknown_heap", "format_unknown_heap", "parse_counter",
    "is_ref1_target", "budget_entry", "parse_samples", "evaluate_samples",
    "evaluate", "build_manifest", "record_manifest", "canonical_bytes",
    "manifest_digest", "write_manifest", "lint_bare_ms", "lint_bare_ms_claims",
    "find_bare_ms_claims", "lint_text", "lint_lines", "lint_file",
    "measure_samples", "demo_samples", "FAKE_SAMPLES", "summarize",
    "format_text", "format_json", "main",
]

FORMAT = "nova-bench-manifest/1"
VERSION = 1
REF1_ID = "REF-1"

# REF-1 profile: optimizer.md section 6 (x86-64 Linux, 128-bit SSE2-class
# baseline, no wider ISA / no runtime dispatch in v1).
REF1_TARGET: dict = {
    "id": REF1_ID,
    "arch": "x86-64",
    "os": "linux",
    "vector_width_bits": 128,
    "vector_baseline": "SSE2",
    "static": True,
}


@dataclass(frozen=True)
class PerfBudget:
    """One PERF budget ID row from the SPEC-0001 Performance row."""

    budget_id: str          # full ID, e.g. "PERF-INC"
    short: str              # suffix, e.g. "INC"
    stage: str              # what is timed (category, not a number)
    description: str
    ceiling_ms: float | None = None          # spec publishes none (see module doc)
    ceiling_source: str = "unpublished-in-spec"
    spec_ref: str = "SPEC-0001 Performance row"


# SPEC-0001:29 names exactly these four IDs and no numeric ceilings.
_BUDGET_ROWS = [
    PerfBudget("PERF-INC", "INC", "incremental",
               "incremental rebuild / re-check of unchanged inputs"),
    PerfBudget("PERF-COLD", "COLD", "cold",
               "cold start / cold build with no warm caches"),
    PerfBudget("PERF-COMP", "COMP", "compile",
               "full compilation of a unit/program"),
    PerfBudget("PERF-RUN", "RUN", "runtime",
               "runtime execution of the measured program/benchmark"),
]

#: PERF budget ID table from the spec, keyed by full budget ID.
BUDGETS: dict[str, PerfBudget] = {b.budget_id: b for b in _BUDGET_ROWS}
BUDGET_TABLE = BUDGETS
PERF_BUDGETS = BUDGETS
PERF_BUDGET_IDS: tuple[str, ...] = tuple(BUDGETS.keys())


def budget_entry(budget_id: str) -> PerfBudget | None:
    """Look up a budget by full ID (``PERF-INC``) or suffix (``INC``)."""
    if budget_id in BUDGETS:
        return BUDGETS[budget_id]
    return BUDGETS.get(f"PERF-{budget_id}")


def normalize_budget_id(budget_id: str) -> str:
    """Canonical full ID for ``INC``-style suffixes; unchanged otherwise."""
    entry = budget_entry(budget_id) if isinstance(budget_id, str) else None
    return entry.budget_id if entry else budget_id


# --------------------------------------------------------------------------
# p95 nearest-rank
# --------------------------------------------------------------------------

def nearest_rank(values: Sequence[float], percentile: float = 95.0) -> float:
    """``percentile``-th percentile by nearest-rank (no interpolation).

    Sort ascending; rank = ceil(p/100 * n); return the value at that
    1-based rank.  Raises ValueError on empty input or a percentile
    outside ``(0, 100]``; TypeError/ValueError on non-numeric,
    non-finite, or boolean samples.  The input is not mutated.
    """
    if isinstance(percentile, bool) or not isinstance(percentile, (int, float)):
        raise TypeError("percentile must be a number")
    if not (0 < percentile <= 100):
        raise ValueError(f"percentile must be in (0, 100], got {percentile!r}")
    vals = list(values)
    if not vals:
        raise ValueError("cannot take a percentile of zero samples")
    for v in vals:
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise TypeError(f"sample is not a number: {v!r}")
        if not math.isfinite(v):
            raise ValueError(f"sample is not finite: {v!r}")
    ordered = sorted(vals)
    rank = math.ceil(percentile / 100.0 * len(ordered))
    rank = max(1, min(rank, len(ordered)))
    return ordered[rank - 1]


def percentile_nearest_rank(values: Sequence[float], percentile: float) -> float:
    return nearest_rank(values, percentile)


def p95_nearest_rank(values: Sequence[float]) -> float:
    """95th percentile by nearest-rank: ceil(0.95*n)-th smallest sample."""
    return nearest_rank(values, 95.0)


compute_p95 = p95_nearest_rank
p95 = p95_nearest_rank


def measure_samples(fn: Callable[[], object], iterations: int = 20,
                    *, warmup: int = 0,
                    clock_ns: Callable[[], int] = time.perf_counter_ns
                    ) -> list[float]:
    """Time ``fn`` ``iterations`` times; return durations in ms (floats).

    The clock is injectable so tests (and deterministic replays) can
    supply a fake monotonic clock instead of the wall clock.
    """
    if iterations <= 0:
        raise ValueError("iterations must be positive")
    if warmup < 0:
        raise ValueError("warmup must be >= 0")
    for _ in range(warmup):
        fn()
    out: list[float] = []
    for _ in range(iterations):
        t0 = clock_ns()
        fn()
        out.append((clock_ns() - t0) / 1_000_000.0)
    return out


# --------------------------------------------------------------------------
# UnknownHeap counter gate (AL-A2/A3/A4)
# --------------------------------------------------------------------------

@dataclass
class GateResult:
    ok: bool
    sites: int | None     # None = counter missing (fail-closed, AL-A4)
    bytes: int | None
    reasons: list[str] = field(default_factory=list)

    @property
    def verdict(self) -> str:
        return "PASS" if self.ok else "FAIL"


def format_unknown_heap(sites: int, bytes_: int) -> str:
    """Canonical AL-A3 totals line: ``UnknownHeap sites=<n> bytes=<b>``."""
    return f"UnknownHeap sites={sites} bytes={bytes_}"


def parse_counter(raw) -> tuple[int | None, int | None]:
    """Normalize a counter payload to ``(sites, bytes)``; ``(None, None)``
    when absent/unreadable (the gate then fails closed)."""
    if raw is None:
        return None, None
    if isinstance(raw, UnknownHeapCounter):
        return raw.sites, raw.bytes
    if isinstance(raw, Mapping):
        sites = raw.get("sites", raw.get("unknown_heap_sites"))
        bytes_ = raw.get("bytes", raw.get("unknown_heap_bytes", raw.get("live_bytes")))
        return _as_nonneg_int(sites), _as_nonneg_int(bytes_)
    return None, None


def _as_nonneg_int(v) -> int | None:
    if isinstance(v, bool) or not isinstance(v, int) or v < 0:
        return None
    return v


def unknown_heap_gate(sites, bytes_) -> GateResult:
    """Gate on raw counters.  ``None`` (missing) fails closed (AL-A4)."""
    reasons: list[str] = []
    s, b = _as_nonneg_int(sites), _as_nonneg_int(bytes_)
    if s is None or b is None:
        reasons.append("UnknownHeap counter missing or invalid; failing closed "
                       "(AL-A4: absence of classification is failure)")
        return GateResult(False, s, b, reasons)
    if s != 0:
        reasons.append(f"{format_unknown_heap(s, b)}: sites != 0 (NOVA-A012, AL-A2)")
    if b != 0:
        reasons.append(f"{format_unknown_heap(s, b)}: live bytes != 0 (NOVA-A012, AL-A2)")
    return GateResult(not reasons, s, b, reasons)


def gate_unknown_heap(counter) -> GateResult:
    """Gate on a counter dict, flat mapping, or UnknownHeapCounter."""
    if isinstance(counter, Mapping) and "unknown_heap" in counter:
        counter = counter["unknown_heap"]
    sites, bytes_ = parse_counter(counter)
    # Flat-key mappings: {"unknown_heap_sites":.., "unknown_heap_bytes":..}
    if sites is None and isinstance(counter, Mapping):
        sites, bytes_ = parse_counter({
            "sites": counter.get("unknown_heap_sites"),
            "bytes": counter.get("unknown_heap_bytes")})
    return unknown_heap_gate(sites, bytes_)


class UnknownHeapCounter:
    """Fake/real runtime UnknownHeap counter (AL-A2 model).

    Tagged allocations never touch the UnknownHeap counters.  Untagged
    (``tagged=False``) live allocations count as UnknownHeap sites plus
    live bytes; freeing them returns the counter towards zero.  This is
    the model the gate tests exercise -- it is a harness-side counter,
    not the compiler's audit.
    """

    def __init__(self, sites: int = 0, bytes_: int = 0, **kw):
        if "bytes" in kw:  # tolerate the AL-A3 totals-line spelling
            bytes_ = kw.pop("bytes")
        if kw:
            raise TypeError(f"unexpected counter arguments: {sorted(kw)}")
        if sites < 0 or bytes_ < 0:
            raise ValueError("counters must be >= 0")
        self.sites = sites
        self.bytes = bytes_

    def record_allocation(self, nbytes: int, *, tagged: bool = True) -> None:
        if isinstance(nbytes, bool) or not isinstance(nbytes, int) or nbytes < 0:
            raise ValueError(f"nbytes must be a non-negative int, got {nbytes!r}")
        if tagged:
            return
        if self.bytes == 0:
            self.sites += 1
        self.bytes += nbytes

    # short alias used by fake runtime fixtures
    add_allocation = record_allocation

    def record_free(self, nbytes: int, *, tagged: bool = True) -> None:
        if isinstance(nbytes, bool) or not isinstance(nbytes, int) or nbytes < 0:
            raise ValueError(f"nbytes must be a non-negative int, got {nbytes!r}")
        if tagged or self.bytes == 0:
            return
        self.bytes = max(0, self.bytes - nbytes)
        if self.bytes == 0:
            self.sites = 0

    free = record_free

    def snapshot(self) -> dict:
        return {"sites": self.sites, "bytes": self.bytes}

    def totals_line(self) -> str:
        return format_unknown_heap(self.sites, self.bytes)

    def gate(self) -> GateResult:
        return unknown_heap_gate(self.sites, self.bytes)

    def __bool__(self) -> bool:
        return self.gate().ok

    def __repr__(self) -> str:  # pragma: no cover - cosmetic
        return f"UnknownHeapCounter({self.totals_line()})"


# --------------------------------------------------------------------------
# Sample parsing and evaluation
# --------------------------------------------------------------------------

@dataclass
class BenchmarkSample:
    id: str
    budget_id: str
    samples_ms: list[float]
    ceiling_ms: float | None = None     # caller-supplied only; spec has none
    unknown_heap: object = None          # dict / counter / flat keys resolved below
    unknown_heap_sites: int | None = None
    unknown_heap_bytes: int | None = None


@dataclass
class BenchmarkResult:
    id: str
    budget_id: str
    category: str | None
    verdict: str                      # PASS | FAIL | UNVERIFIED
    n: int
    p95_ms: float
    worst_ms: float                   # max observed sample
    min_ms: float
    mean_ms: float
    ceiling_ms: float | None
    ceiling_source: str               # caller-supplied | unpublished-in-spec
    unknown_heap_sites: int | None
    unknown_heap_bytes: int | None
    worst_exceeds_ceiling: bool | None
    reasons: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.verdict == "PASS"

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "budget_id": self.budget_id,
            "category": self.category,
            "verdict": self.verdict,
            "n": self.n,
            "p95_ms": self.p95_ms,
            "worst_ms": self.worst_ms,
            "min_ms": self.min_ms,
            "mean_ms": self.mean_ms,
            "ceiling_ms": self.ceiling_ms,
            "ceiling_source": self.ceiling_source,
            "unknown_heap": (None if self.unknown_heap_sites is None
                             else {"sites": self.unknown_heap_sites,
                                   "bytes": self.unknown_heap_bytes}),
            "worst_exceeds_ceiling": self.worst_exceeds_ceiling,
            "reasons": list(self.reasons),
        }


def is_ref1_target(target) -> bool:
    """True when ``target`` matches the REF-1 profile on its core fields.

    ``None`` (no target recorded) is *not* REF-1 evidence -- callers that
    default to REF-1 do so explicitly before calling the gate."""
    if not isinstance(target, Mapping):
        return False
    if target.get("id", REF1_ID) != REF1_ID:
        return False
    checks = [("arch", "x86-64"), ("os", "linux"),
              ("vector_width_bits", 128), ("vector_baseline", "SSE2")]
    for key, want in checks:
        if key in target and target[key] != want:
            return False
    return True


def _first(d: Mapping, *keys):
    for k in keys:
        if k in d and d[k] is not None:
            return d[k]
    return None


def _float_or_none(v, what: str) -> float | None:
    if v is None:
        return None
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise ValueError(f"{what} must be a number, got {v!r}")
    if not math.isfinite(v) or v < 0:
        raise ValueError(f"{what} must be finite and >= 0, got {v!r}")
    return float(v)


def parse_samples(payload) -> tuple[list[BenchmarkSample], dict, dict | None]:
    """Parse a samples payload -> ``(samples, target, corpus)``.

    Raises ValueError (input error, CLI exit 2) on structurally invalid
    input.  Semantic gate failures (unknown budget ID, UnknownHeap>0,
    over-ceiling, non-REF-1 target) are *not* parse errors: they are
    reported per-benchmark by :func:`evaluate_samples`.
    """
    corpus = None
    target: dict = dict(REF1_TARGET)
    items = payload
    if isinstance(payload, Mapping):
        corpus = payload.get("corpus")
        if isinstance(payload.get("target"), Mapping):
            target = {**REF1_TARGET, **payload["target"]}
        items = _first(payload, "benchmarks", "samples", "entries")
        if items is None:
            raise ValueError("samples payload has no 'benchmarks' list")
    if not isinstance(items, list):
        raise ValueError("benchmarks must be a list")
    out: list[BenchmarkSample] = []
    seen: set[str] = set()
    for idx, item in enumerate(items):
        if not isinstance(item, Mapping):
            raise ValueError(f"benchmark #{idx} is not an object")
        bid = _first(item, "id", "name")
        if not bid or not isinstance(bid, str):
            raise ValueError(f"benchmark #{idx} has no string 'id'")
        if bid in seen:
            raise ValueError(f"duplicate benchmark id {bid!r}")
        seen.add(bid)
        raw_samples = _first(item, "samples_ms", "samples", "durations_ms",
                             "values_ms", "values")
        if not isinstance(raw_samples, list) or not raw_samples:
            raise ValueError(f"{bid}: samples_ms must be a non-empty list")
        samples = [_float_or_none(v, f"{bid} sample") for v in raw_samples]
        budget_raw = _first(item, "budget_id", "perf_id", "budget")
        if not budget_raw or not isinstance(budget_raw, str):
            raise ValueError(f"{bid}: no string budget_id (PERF-INC/COLD/COMP/RUN)")
        ceiling = _float_or_none(
            _first(item, "ceiling_ms", "budget_ceiling_ms", "limit_ms"),
            f"{bid} ceiling_ms")
        sites = _as_nonneg_int(_first(item, "unknown_heap_sites"))
        bytes_ = _as_nonneg_int(_first(item, "unknown_heap_bytes"))
        out.append(BenchmarkSample(
            id=bid, budget_id=normalize_budget_id(budget_raw),
            samples_ms=samples, ceiling_ms=ceiling,
            unknown_heap=item.get("unknown_heap"),
            unknown_heap_sites=sites, unknown_heap_bytes=bytes_))
    return out, target, corpus


def evaluate_samples(payload, *, target=None) -> dict:
    """Evaluate a samples payload (parsed or raw) -> report dict.

    Report keys: ``target``, ``corpus``, ``results`` (BenchmarkResult
    list, input order), ``overall`` (PASS only if every benchmark
    PASSes and at least one exists), ``counts``.
    """
    if isinstance(payload, Mapping) and "benchmarks" in payload or \
            isinstance(payload, list):
        samples, parsed_target, corpus = parse_samples(payload)
    else:  # already-parsed list of BenchmarkSample
        samples, parsed_target, corpus = list(payload), dict(REF1_TARGET), None
    eff_target = target if target is not None else parsed_target
    if not is_ref1_target(eff_target):
        eff_target = {**REF1_TARGET, **(eff_target or {}), "_ref1": False}
    ref1 = is_ref1_target(eff_target)

    results: list[BenchmarkResult] = []
    for s in samples:
        reasons: list[str] = []
        entry = budget_entry(s.budget_id)
        p95v = p95_nearest_rank(s.samples_ms)
        worst = max(s.samples_ms)
        if entry is None:
            reasons.append(f"unknown PERF budget ID {s.budget_id!r} "
                           f"(expected one of {', '.join(PERF_BUDGET_IDS)})")
        if not ref1:
            reasons.append("target is not REF-1; PERF budgets are ceilings "
                           "on REF-1 only (SPEC-0001 Performance row)")
        sites, bytes_ = s.unknown_heap_sites, s.unknown_heap_bytes
        if sites is None and bytes_ is None:
            sites, bytes_ = parse_counter(s.unknown_heap)
        gate = unknown_heap_gate(sites, bytes_)
        reasons.extend(gate.reasons)

        if s.ceiling_ms is not None:
            ceiling, source = float(s.ceiling_ms), "caller-supplied"
        elif entry is not None:
            ceiling, source = entry.ceiling_ms, entry.ceiling_source
        else:
            ceiling, source = None, "unpublished-in-spec"
        worst_over = None if ceiling is None else worst > ceiling
        if ceiling is not None and p95v > ceiling:
            reasons.append(f"p95 {p95v} exceeds ceiling {ceiling} ({source})")

        if reasons:
            verdict = "FAIL"
        elif ceiling is None:
            verdict = "UNVERIFIED"
            reasons.append("no numeric ceiling published in spec for this "
                           "PERF ID; p95 recorded but cannot PASS "
                           "(supply a caller ceiling to gate)")
        else:
            verdict = "PASS"
        if worst_over and verdict == "PASS":
            reasons.append(f"note: worst sample {worst} exceeds ceiling "
                           f"{ceiling} although p95 passes")
            # informational only: the gate statistic is p95 (nearest-rank)
        results.append(BenchmarkResult(
            id=s.id, budget_id=s.budget_id,
            category=entry.stage if entry else None, verdict=verdict,
            n=len(s.samples_ms), p95_ms=float(p95v), worst_ms=float(worst),
            min_ms=float(min(s.samples_ms)),
            mean_ms=sum(s.samples_ms) / len(s.samples_ms),
            ceiling_ms=ceiling, ceiling_source=source,
            unknown_heap_sites=sites, unknown_heap_bytes=bytes_,
            worst_exceeds_ceiling=worst_over, reasons=reasons))

    overall = "PASS" if results and all(r.ok for r in results) else "FAIL"
    return {"target": eff_target, "corpus": corpus, "results": results,
            "overall": overall,
            "counts": {"benchmarks": len(results),
                       "pass": sum(r.verdict == "PASS" for r in results),
                       "fail": sum(r.verdict == "FAIL" for r in results),
                       "unverified": sum(r.verdict == "UNVERIFIED" for r in results)}}


evaluate = evaluate_samples


# --------------------------------------------------------------------------
# REF-1 manifest recording
# --------------------------------------------------------------------------

def canonical_bytes(obj) -> bytes:
    return (json.dumps(obj, sort_keys=True, separators=(",", ":"),
                       ensure_ascii=False) + "\n").encode("utf-8")


def _results_of(report) -> list[BenchmarkResult]:
    if isinstance(report, Mapping):
        return list(report["results"])
    return list(report)


def build_manifest(report) -> dict:
    """Deterministic bench manifest from an evaluate-report (or results).

    Entries are sorted by benchmark id; the manifest carries the REF-1
    target, corpus identity (TC-V4), each budget ID + ceiling source,
    p95/worst, and the UnknownHeap totals.  ``digest`` is the SHA-256
    of the canonical manifest without the digest field itself.
    """
    if isinstance(report, Mapping):
        target = report.get("target") or dict(REF1_TARGET)
        corpus = report.get("corpus")
        results = _results_of(report)
    else:
        target, corpus, results = dict(REF1_TARGET), None, _results_of(report)
    entries = [r.to_dict() for r in sorted(results, key=lambda r: r.id)]
    manifest = {
        "format": FORMAT,
        "version": VERSION,
        "target": target,
        "corpus": corpus,
        "entries": entries,
        "summary": {
            "benchmarks": len(entries),
            "pass": sum(e["verdict"] == "PASS" for e in entries),
            "fail": sum(e["verdict"] == "FAIL" for e in entries),
            "unverified": sum(e["verdict"] == "UNVERIFIED" for e in entries),
            "overall": "PASS" if entries and all(
                e["verdict"] == "PASS" for e in entries) else "FAIL",
        },
    }
    manifest["digest"] = manifest_digest(manifest)
    return manifest


def manifest_digest(manifest: Mapping) -> str:
    core = {k: v for k, v in manifest.items() if k != "digest"}
    return hashlib.sha256(canonical_bytes(core)).hexdigest()


def record_manifest(report, out_path=None) -> dict:
    """Build the manifest and, when ``out_path`` is given, write it."""
    manifest = build_manifest(report)
    if out_path is not None:
        write_manifest(manifest, out_path)
    return manifest


def write_manifest(manifest: Mapping, out_path) -> Path:
    p = Path(out_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(canonical_bytes(manifest))
    return p


def summarize(report) -> dict:
    manifest = report if (isinstance(report, Mapping)
                          and report.get("format") == FORMAT) \
        else build_manifest(report)
    return {"manifest_format": manifest["format"],
            "manifest_version": manifest["version"],
            "digest": manifest["digest"],
            "summary": manifest["summary"],
            "target": manifest["target"]}


# --------------------------------------------------------------------------
# Fake samples (deterministic fixtures for tests and the demo report)
# --------------------------------------------------------------------------

def _fake_series(base: float, step: float, n: int = 20) -> list[float]:
    return [round(base + step * i, 6) for i in range(n)]


def demo_samples() -> dict:
    """Fake (not measured) samples: one benchmark per PERF ID.

    Ceilings are caller-supplied fake values for gate demonstration;
    they are NOT spec values (the spec publishes none).
    """
    return {
        "target": dict(REF1_TARGET),
        "corpus": {"id": "fake-demo-corpus", "sha256": "0" * 64},
        "benchmarks": [
            {"id": "fake-inc-check", "budget_id": "PERF-INC",
             "samples_ms": _fake_series(1.0, 0.1), "ceiling_ms": 5.0,
             "unknown_heap": {"sites": 0, "bytes": 0}},
            {"id": "fake-cold-build", "budget_id": "PERF-COLD",
             "samples_ms": _fake_series(40.0, 2.0), "ceiling_ms": 200.0,
             "unknown_heap": {"sites": 0, "bytes": 0}},
            {"id": "fake-comp-unit", "budget_id": "PERF-COMP",
             "samples_ms": _fake_series(10.0, 0.5), "ceiling_ms": 50.0,
             "unknown_heap": {"sites": 0, "bytes": 0}},
            {"id": "fake-run-loop", "budget_id": "PERF-RUN",
             "samples_ms": _fake_series(2.0, 0.2), "ceiling_ms": 9.0,
             "unknown_heap": {"sites": 0, "bytes": 0}},
        ],
    }


FAKE_SAMPLES = demo_samples()


# --------------------------------------------------------------------------
# Bare-ms claims lint
# --------------------------------------------------------------------------

#: Explicit per-line opt-out marker (lint-rule negative examples).
ALLOW_MARKER = "bench-harness:allow-bare-ms"

# A numeric duration claim: number + ms/milliseconds, unit NOT glued to
# an identifier (so the field name in "p95_ms" / "ceiling_ms" is exempt:
# there the unit follows "_" and the lookbehind rejects it).
_RE_BARE_MS = re.compile(
    r"(?<![\w.])\d+(?:\.\d+)?\s*(?:ms|milliseconds?)\b", re.IGNORECASE)
_RE_PERF_ID = re.compile(r"\bPERF-(?:INC|COLD|COMP|RUN)\b")


@dataclass
class LintFinding:
    source: str
    line_no: int
    line: str
    match: str
    code: str = "BARE-MS"

    def __str__(self) -> str:
        snippet = self.line.strip()
        if len(snippet) > 120:
            snippet = snippet[:117] + "..."
        return (f"{self.source}:{self.line_no}: {self.code} bare-ms claim "
                f"{self.match!r} without PERF budget ID on the line: {snippet}")

    def to_dict(self) -> dict:
        return {"source": self.source, "line_no": self.line_no,
                "line": self.line, "match": self.match, "code": self.code}


def lint_lines(lines: Iterable[str], source: str = "<text>") -> list[LintFinding]:
    """Flag numeric ms claims on lines with no PERF budget ID citation.

    Compliant: the same line cites a PERF budget ID (that is exactly the
    SPEC-0001 rule -- cite the budget ID, never bare ms), or carries
    :const:`ALLOW_MARKER`, or the ``ms`` is part of an identifier such
    as ``p95_ms``.  Rule statements without a numeric duration
    (``never bare ms``) are not claims and pass.
    """
    findings: list[LintFinding] = []
    for lineno, line in enumerate(lines, start=1):
        if ALLOW_MARKER in line:
            continue
        m = _RE_BARE_MS.search(line)
        if m and not _RE_PERF_ID.search(line):
            findings.append(LintFinding(source, lineno, line.rstrip("\n"),
                                        m.group(0)))
    return findings


def lint_text(text: str, source: str = "<text>") -> list[LintFinding]:
    return lint_lines(text.splitlines(), source)


def lint_bare_ms(text, source: str = "<text>") -> list[LintFinding]:
    """Lint a str (whole text) or an iterable of lines."""
    if isinstance(text, str):
        return lint_text(text, source)
    return lint_lines(text, source)


lint_bare_ms_claims = lint_bare_ms
find_bare_ms_claims = lint_bare_ms


def lint_file(path) -> list[LintFinding]:
    p = Path(path)
    text = p.read_text(encoding="utf-8", errors="replace")
    return lint_text(text, source=str(p))


# --------------------------------------------------------------------------
# Reporting / CLI
# --------------------------------------------------------------------------

def format_text(report, *, manifest: dict | None = None,
                lint_findings: Sequence[LintFinding] = ()) -> str:
    if isinstance(report, Mapping) and "results" in report:
        target, corpus, results = report["target"], report.get("corpus"), report["results"]
        overall = report["overall"]
    else:
        target, corpus, results = dict(REF1_TARGET), None, _results_of(report)
        overall = "PASS" if results and all(r.ok for r in results) else "FAIL"
    if manifest is None:
        manifest = build_manifest(report)
    t = target
    lines = [
        f"format={FORMAT} version={VERSION}",
        (f"target={t.get('id', REF1_ID)} arch={t.get('arch')} os={t.get('os')} "
         f"vector={t.get('vector_baseline')}/{t.get('vector_width_bits')}-bit "
         f"static={t.get('static')} ref1={is_ref1_target(t)}"),
        f"corpus={corpus.get('id') if isinstance(corpus, Mapping) else corpus}",
        "budgets (SPEC-0001 Performance row; ceilings unpublished in spec):",
    ]
    for b in _BUDGET_ROWS:
        lines.append(f"  {b.budget_id} stage={b.stage} ceiling_ms="
                     f"{'unpublished-in-spec' if b.ceiling_ms is None else b.ceiling_ms} "
                     f"desc={b.description}")
    lines.append("results (p95 nearest-rank; UnknownHeap gate AL-A2):")
    for r in results:
        uh = ("missing" if r.unknown_heap_sites is None
              else format_unknown_heap(r.unknown_heap_sites, r.unknown_heap_bytes))
        ceil = "none(spec-unpublished)" if r.ceiling_ms is None else f"{r.ceiling_ms:g}({r.ceiling_source})"
        lines.append(
            f"  {r.id} budget={r.budget_id} n={r.n} p95_ms={r.p95_ms:g} "
            f"worst_ms={r.worst_ms:g} ceiling={ceil} {uh} "
            f"worst_exceeds_ceiling={r.worst_exceeds_ceiling} verdict={r.verdict}")
        for reason in r.reasons:
            lines.append(f"    - {reason}")
    lines.append(f"manifest digest={manifest['digest']}")
    if lint_findings:
        lines.append(f"lint findings={len(lint_findings)}:")
        lines.extend(f"  {f}" for f in lint_findings)
    else:
        lines.append("lint findings=0")
    lines.append(f"overall={overall}")
    return "\n".join(lines) + "\n"


def format_json(report, *, manifest: dict | None = None,
                lint_findings: Sequence[LintFinding] = ()) -> str:
    if manifest is None:
        manifest = build_manifest(report)
    payload = {
        "target": manifest["target"],
        "corpus": manifest.get("corpus"),
        "budgets": {bid: {"stage": b.stage, "description": b.description,
                          "ceiling_ms": b.ceiling_ms,
                          "ceiling_source": b.ceiling_source,
                          "spec_ref": b.spec_ref}
                    for bid, b in BUDGETS.items()},
        "results": [r.to_dict() for r in _results_of(report)],
        "summary": manifest["summary"],
        "manifest": {"format": FORMAT, "version": VERSION,
                     "digest": manifest["digest"]},
        "lint_findings": [f.to_dict() for f in lint_findings],
    }
    return json.dumps(payload, indent=2, sort_keys=True) + "\n"


def _load_samples(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        raise ValueError(f"{path}: cannot load samples JSON: {e}") from e


def _default_root() -> Path:
    here = Path(__file__).resolve().parent.parent
    return here if (here / "spec").is_dir() else Path.cwd().resolve()


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        description="Nova bench harness: REF-1 manifest recording, p95 "
                    "nearest-rank gate, UnknownHeap=0 gate, PERF budget "
                    "IDs, bare-ms claims lint.")
    sub = p.add_subparsers(dest="cmd")

    pr = sub.add_parser("report", help="evaluate samples and emit a report")
    pr.add_argument("--samples", type=Path, default=None,
                    help="samples JSON file (default: fake demo samples)")
    pr.add_argument("--demo", action="store_true",
                    help="use the built-in deterministic fake samples")
    pr.add_argument("--json", action="store_true", help="emit JSON report")
    pr.add_argument("--manifest-out", type=Path, default=None,
                    help="write the canonical bench manifest JSON here")
    pr.add_argument("--lint", type=Path, nargs="*", default=[],
                    help="also lint these files for bare-ms claims")

    pl = sub.add_parser("lint", help="lint files for bare-ms claims")
    pl.add_argument("files", type=Path, nargs="+")
    pl.add_argument("--json", action="store_true")

    pb = sub.add_parser("budgets", help="print the PERF budget ID table")
    pb.add_argument("--json", action="store_true")

    args = p.parse_args(argv)
    cmd = args.cmd or "report"
    try:
        if cmd == "budgets":
            if args.json:
                payload = {bid: {"stage": b.stage, "description": b.description,
                                 "ceiling_ms": b.ceiling_ms,
                                 "ceiling_source": b.ceiling_source,
                                 "spec_ref": b.spec_ref}
                           for bid, b in BUDGETS.items()}
                sys.stdout.write(json.dumps(payload, indent=2, sort_keys=True) + "\n")
            else:
                for b in _BUDGET_ROWS:
                    print(f"{b.budget_id} stage={b.stage} "
                          f"ceiling_ms=unpublished-in-spec "
                          f"spec_ref={b.spec_ref} desc={b.description}")
            return 0

        if cmd == "lint":
            findings: list[LintFinding] = []
            for f in args.files:
                if not f.is_file():
                    print(f"error: no such file: {f}", file=sys.stderr)
                    return 2
                findings.extend(lint_file(f))
            if args.json:
                sys.stdout.write(json.dumps(
                    [f.to_dict() for f in findings], indent=2, sort_keys=True) + "\n")
            else:
                for fnd in findings:
                    print(f"FAIL {fnd}")
                print(f"lint files={len(args.files)} findings={len(findings)}")
            return 1 if findings else 0

        # report (also the default command; use getattr: with no
        # subcommand the report parser's attributes are absent)
        samples_path = getattr(args, "samples", None)
        payload = _load_samples(samples_path) if samples_path else demo_samples()
        report = evaluate_samples(payload)
        manifest = build_manifest(report)
        findings = []
        for f in (getattr(args, "lint", None) or []):
            if not f.is_file():
                print(f"error: no such file: {f}", file=sys.stderr)
                return 2
            findings.extend(lint_file(f))
        if getattr(args, "manifest_out", None) is not None:
            write_manifest(manifest, args.manifest_out)
        sys.stdout.write(format_json(report, manifest=manifest,
                                     lint_findings=findings) if getattr(args, "json", False)
                         else format_text(report, manifest=manifest,
                                          lint_findings=findings))
        return 0 if (report["overall"] == "PASS" and not findings) else 1
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

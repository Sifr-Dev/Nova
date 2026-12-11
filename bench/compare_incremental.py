#!/usr/bin/env python3
"""Honest incremental-checking comparison over a synthetic 100-file corpus.

What is being measured (read this before quoting any number)
------------------------------------------------------------
There is **no daemon** here: no LSP server, no file watcher, no
background process. Everything runs in-process in one CPython
process, timed with ``time.perf_counter_ns``. A "1-file edit" is a
dict-entry replacement / ``IncrementalChecker.set_source`` call made
*before* the timer starts; editor save latency and change detection
are not measured and do not exist in this harness.

Three scenarios were requested, plus one supplementary row:

1. **Checker, no cache ("cold")** -- ``checker.check_source`` (the
   Python skeleton in ``src/checker``: its own lexer + parser +
   type/effect/borrow checker) run independently on every file of
   the corpus. "Cold" here means *no cache*: a fresh parse+check of
   every file on every sample. It does NOT mean a cold process --
   modules are imported and warmups run before sampling, so Python
   startup/imports/OS caches are warm. There is no per-file CLI or
   subprocess row in this script.
2. **Incremental cache, warm** -- if ``src/incremental`` is importable
   (it is, at time of writing), an ``IncrementalChecker`` is primed
   with one untimed ``check_all`` round, then timed on repeated
   ``check_all`` rounds over *unchanged* sources. Per-sample engine
   stats are asserted: ``computed == 0`` (no interface/index/check
   query executes its compute thunk). If the package were absent,
   this row would fall back to running the plain checker again
   ("checker again warm") and would be labelled as such -- that
   fallback is not taken while ``src/incremental`` exists.
3. **1-file edit, naive recheck all** -- the same plain checker over
   the whole corpus after one file's body constant changed
   (signature unchanged).
4. *(Supplementary)* **1-file edit, incremental recheck all** -- a
   second, separately primed ``IncrementalChecker`` receives a
   sequence of *first-seen* body-only edits (a fresh constant per
   sample, never repeated, so no sample can be served from a
   previously stored result for the edited file) and is timed on
   ``check_all`` after each. Per-sample stats are asserted:
   ``computed == 2`` (exactly the edited file's ``interface`` and
   ``check`` queries). This row exists because scenario 3 alone
   cannot show what the cache buys on an edit; it is labelled
   supplementary wherever it appears.

Workload: a synthetic, deterministic corpus of 100 independent
files (no imports, no cross-file references -- the checker skeleton
is single-file and has no module system to exercise). Each file
defines three small ``i64 -> i64 !{}`` functions (arithmetic, a
``let`` + ``if``/``else`` tail, and a caller of the other two within
the same file). The exact template and one full example file are
printed in INCREMENTAL-RESULTS.md. The edit target is ``file050``
(the middle file); only a constant in ``scale50``'s body changes.

What the incremental wall time includes: the ``src/incremental``
skeleton is a single-threaded, in-memory-CAS query-graph engine.
The ``index`` query is built once per corpus revision -- its
executor demands only the interfaces of files changed since the
last indexed revision and reuses cached interface results for the
rest, and a ``check`` executor likewise reuses the index-cached
own-interface result for the identical source text instead of
re-demanding it per file -- repeat demands within a round are
served from a per-round memo instead of re-running executors, and
canonical-input SHA-256 fingerprints / decoded CAS values are
memoized per distinct value (hash/decode once). An unchanged revision is served from the
checker's revision cache with no engine demands. (This replaced an
earlier design in which every ``check`` re-demanded ``index``,
whose executor re-demanded every ``interface``: O(N^2) demands --
10,300 at N=100 -- plus a fingerprint and a JSON decode per
demand, ~15x slower than the naive recheck; see git history.)
ASTs are re-parsed inside compute thunks on cache misses (only
interfaces/diagnostics are cached). The cache is *not* persisted to
disk and does not survive the process. Whether that overhead beats
rechecking 100 tiny files naively is exactly what the numbers below
(whatever they say) measure; nothing here is tuned to force a win.

Statistics: n >= 15 samples per scenario (default 25), warmups
excluded. p50/p95 use the nearest-rank method: sort ascending, the
p-th percentile is the value at 1-based rank ``ceil(p/100 * n)`` (no
interpolation). Every raw sample is written to
INCREMENTAL-RESULTS.md. Verification (empty diagnostics / all-ok /
clean-check equivalence / engine-stat assertions) runs after each
timer stops; a mismatch aborts the run without writing results.

Run:  python3 bench/compare_incremental.py [--samples N] [--warmup W]
      [--files N] [--output PATH] [--no-write]
Default output: bench/INCREMENTAL-RESULTS.md next to this script.
Stdlib only; ``src`` is put on ``sys.path`` by this script.
"""
from __future__ import annotations

import argparse
import math
import os
import platform
import sys
import time
from pathlib import Path

BENCH_DIR = Path(__file__).resolve().parent
NOVA_ROOT = BENCH_DIR.parent
SRC_DIR = NOVA_ROOT / "src"
sys.path.insert(0, str(SRC_DIR))

from checker import check_source  # noqa: E402

try:
    from incremental import CHECKER_VERSION
    from incremental import IncrementalChecker, clean_check

    INCREMENTAL_AVAILABLE = True
    INCREMENTAL_IMPORT_ERROR = None
except Exception as exc:  # recorded in results; checker-again fallback used
    CHECKER_VERSION = None
    IncrementalChecker = None  # type: ignore[assignment]
    clean_check = None  # type: ignore[assignment]
    INCREMENTAL_AVAILABLE = False
    INCREMENTAL_IMPORT_ERROR = f"{type(exc).__name__}: {exc}"

DEFAULT_FILES = 100
EDIT_TARGET_INDEX_FRACTION = 0.5  # middle file (file050 of the default 100)


# --------------------------------------------------------------------------
# Synthetic corpus: 100 independent files, simple fns, no imports
# --------------------------------------------------------------------------

def file_params(i: int) -> dict:
    """Deterministic per-file constants (formula in INCREMENTAL-RESULTS.md)."""
    return {
        "add": (i % 13) + 1,
        "mul": (i % 5) + 2,
        "addc": (i * 7 + 3) % 50 + 3,  # the constant the edit rewrites
        "sub": (i % 11) + 1,
    }


def file_source(i: int) -> str:
    p = file_params(i)
    return (
        f"pub fn add{i}(x: i64) -> i64 !{{}} {{ x + {p['add']} }}\n"
        f"pub fn scale{i}(x: i64) -> i64 !{{}} "
        f"{{ let y: i64 = x * {p['mul']}; if y > 0 {{ y + {p['addc']} }} else {{ y }} }}\n"
        f"pub fn combine{i}(x: i64) -> i64 !{{}} "
        f"{{ let a: i64 = add{i}(x); let b: i64 = scale{i}(a); b - {p['sub']} }}\n"
    )


def make_corpus(nfiles: int) -> dict:
    return {f"file{i:03d}.nova": file_source(i) for i in range(nfiles)}


def edited_source(sources: dict, target_path: str, target_index: int,
                  new_const: int) -> str:
    """Body-only edit: replace scale<target>'s addend. Signature untouched."""
    orig_const = file_params(target_index)["addc"]
    needle = f"y + {orig_const}"
    src = sources[target_path]
    assert src.count(needle) == 1, f"{target_path}: edit needle not unique"
    return src.replace(needle, f"y + {new_const}")


def make_edited_corpus(sources: dict, target_path: str, target_index: int,
                       new_const: int) -> dict:
    out = dict(sources)
    out[target_path] = edited_source(sources, target_path, target_index, new_const)
    return out


# --------------------------------------------------------------------------
# Statistics helpers (nearest-rank, same method as bench/compare.py)
# --------------------------------------------------------------------------

def nearest_rank(values: list[float], pct: float) -> float:
    if not values:
        raise ValueError("percentile of zero samples")
    ordered = sorted(values)
    rank = max(1, min(math.ceil(pct / 100.0 * len(ordered)), len(ordered)))
    return ordered[rank - 1]


def summarize(samples_ns: list[float]) -> dict:
    vals = [float(v) for v in samples_ns]
    return {
        "n": len(vals),
        "p50_ns": nearest_rank(vals, 50.0),
        "p95_ns": nearest_rank(vals, 95.0),
        "min_ns": min(vals),
        "max_ns": max(vals),
        "mean_ns": sum(vals) / len(vals),
        "samples_ns": vals,
    }


def fmt_ms(ns: float) -> str:
    return f"{ns / 1_000_000.0:.4f}"


# --------------------------------------------------------------------------
# Scenario primitives. Each timed call times ONLY the check_all /
# check_source loop; setup (edit application, stats snapshot) and
# verification happen outside the timer.
# --------------------------------------------------------------------------

def naive_all(sources: dict) -> dict:
    """Plain checker over every file. Returns {path: diagnostics-tuple}."""
    out = {}
    for path in sorted(sources):
        diags = check_source(sources[path])
        out[path] = tuple((d.code, d.message, d.line, d.col) for d in diags)
    return out


def verify_naive(result: dict, label: str) -> None:
    bad = {p: d for p, d in result.items() if d}
    if bad:
        raise AssertionError(f"{label}: unexpected diagnostics: {list(bad.items())[:3]}")


def verify_inc_ok(results: dict, label: str) -> None:
    bad = {p: (r.status, r.error) for p, r in results.items()
           if r.status != "ok" or r.diagnostics or r.error is not None}
    if bad:
        raise AssertionError(f"{label}: not all ok: {list(bad.items())[:3]}")


def result_map(results: dict) -> dict:
    return {p: (r.status, r.diagnostics, r.error) for p, r in sorted(results.items())}


def stats_fields(delta) -> dict:
    return {
        "demands": delta.demands,
        "computed": delta.computed,
        "hits": delta.hits,
        "poison_hits": delta.poison_hits,
        "cutoffs": delta.cutoffs,
        "computed_by_kind": dict(delta.computed_by_kind),
    }


def check_warm_delta(delta, label: str) -> None:
    if delta.computed != 0 or delta.poison_hits or delta.poison_stores:
        raise AssertionError(
            f"{label}: warm round computed={delta.computed} "
            f"poison_hits={delta.poison_hits} (expected a pure cache round)")


def check_edit_delta(delta, target_path: str, label: str) -> None:
    expected_keys = {f"interface({target_path})", f"check({target_path})"}
    if delta.computed != 2 or set(delta.computed_keys) != expected_keys:
        raise AssertionError(
            f"{label}: edit round computed={delta.computed} "
            f"keys={sorted(delta.computed_keys)} (expected exactly {sorted(expected_keys)})")


# --------------------------------------------------------------------------
# Machine info (same fields as bench/compare.py, minus Rust)
# --------------------------------------------------------------------------

def machine_info() -> dict:
    cpu_model = "unknown"
    mem_total = None
    cpuinfo = Path("/proc/cpuinfo")
    if cpuinfo.is_file():
        for line in cpuinfo.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("model name") and cpu_model == "unknown":
                cpu_model = line.split(":", 1)[1].strip()
    meminfo = Path("/proc/meminfo")
    if meminfo.is_file():
        for line in meminfo.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("MemTotal:"):
                mem_total = line.split(":", 1)[1].strip()
                break
    uname = os.uname()
    loadavg = None
    try:
        loadavg = [round(v, 2) for v in os.getloadavg()]
    except OSError:
        pass
    return {
        "date_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "hostname": platform.node(),
        "os": f"{uname.sysname} {uname.release} {uname.machine}",
        "arch": platform.machine(),
        "cpu_model": cpu_model,
        "logical_cpus": os.cpu_count(),
        "mem_total": mem_total,
        "loadavg_1_5_15_when_rendered": loadavg,
        "python_version": sys.version.split()[0],
        "python_implementation": platform.python_implementation(),
        "python_executable": sys.executable,
    }


# --------------------------------------------------------------------------
# Timing driver
# --------------------------------------------------------------------------

def rotated(labels: list[str], round_index: int) -> list[str]:
    if not labels:
        return labels
    k = round_index % len(labels)
    return labels[k:] + labels[:k]


def run_benchmarks(args) -> dict:
    nfiles = args.files
    target_index = int(nfiles * EDIT_TARGET_INDEX_FRACTION)
    target_path = f"file{target_index:03d}.nova"
    corpus = make_corpus(nfiles)
    orig_const = file_params(target_index)["addc"]

    timed_consts = [1000 + s for s in range(args.samples)]
    warmup_consts = [9000 + w for w in range(args.warmup)]
    edited_corpora = [
        make_edited_corpus(corpus, target_path, target_index, c)
        for c in timed_consts
    ]
    warmup_edited_corpora = [
        make_edited_corpus(corpus, target_path, target_index, c)
        for c in warmup_consts
    ]

    # ---- Preflight (untimed): corpus is valid for the plain checker and
    # for the incremental adapter's clean reference; priming agrees.
    verify_naive(naive_all(corpus), "preflight naive")
    prime_delta = None
    warm_inc = edit_inc = None
    if INCREMENTAL_AVAILABLE:
        expected_clean = result_map(clean_check(corpus))
        warm_inc = IncrementalChecker(corpus)
        before = warm_inc.engine.stats.snapshot()
        primed = warm_inc.check_all()
        prime_delta = stats_fields(warm_inc.engine.stats.delta(before))
        if result_map(primed) != expected_clean:
            raise AssertionError("preflight: incremental prime != clean_check (original corpus)")
        edit_inc = IncrementalChecker(corpus)
        if result_map(edit_inc.check_all()) != expected_clean:
            raise AssertionError("preflight: second incremental prime != clean_check")

    # ---- Warmups (untimed, verified, excluded). Edited warmups use
    # constants disjoint from every timed sample.
    for _ in range(args.warmup):
        verify_naive(naive_all(corpus), "warmup naive cold")
    if INCREMENTAL_AVAILABLE:
        for _ in range(args.warmup):
            snap = warm_inc.engine.stats.snapshot()
            res = warm_inc.check_all()
            verify_inc_ok(res, "warmup incremental warm")
            check_warm_delta(warm_inc.engine.stats.delta(snap), "warmup incremental warm")
        for c in warmup_consts:
            edit_inc.set_source(
                target_path,
                edited_source(corpus, target_path, target_index, c))
            snap = edit_inc.engine.stats.snapshot()
            res = edit_inc.check_all()
            verify_inc_ok(res, f"warmup incremental edit const={c}")
            check_edit_delta(edit_inc.engine.stats.delta(snap), target_path,
                             f"warmup incremental edit const={c}")
    else:
        for _ in range(args.warmup):
            verify_naive(naive_all(corpus), "warmup checker again warm")
    for wc in warmup_edited_corpora:
        verify_naive(naive_all(wc), "warmup naive edited")

    # ---- Timed rounds. Job order rotates per round to blunt drift.
    # The incremental-edit job applies its (first-seen) edit before
    # the timer; the naive-edit job times a prebuilt edited corpus.
    labels = ["naive_cold", "inc_warm", "naive_edited"]
    if INCREMENTAL_AVAILABLE:
        labels.append("inc_edited")
    times: dict[str, list[int]] = {label: [] for label in labels}
    warm_deltas: list[dict] = []
    edit_deltas: list[dict] = []

    for s in range(args.samples):
        for label in rotated(labels, s):
            if label == "naive_cold":
                t0 = time.perf_counter_ns()
                result = naive_all(corpus)
                elapsed = time.perf_counter_ns() - t0
                verify_naive(result, f"sample {s} naive cold")
            elif label == "inc_warm":
                if INCREMENTAL_AVAILABLE:
                    snap = warm_inc.engine.stats.snapshot()
                    t0 = time.perf_counter_ns()
                    result = warm_inc.check_all()
                    elapsed = time.perf_counter_ns() - t0
                    verify_inc_ok(result, f"sample {s} incremental warm")
                    delta = warm_inc.engine.stats.delta(snap)
                    check_warm_delta(delta, f"sample {s} incremental warm")
                    warm_deltas.append(stats_fields(delta))
                else:  # fallback: checker again, unchanged sources
                    t0 = time.perf_counter_ns()
                    result = naive_all(corpus)
                    elapsed = time.perf_counter_ns() - t0
                    verify_naive(result, f"sample {s} checker again warm")
            elif label == "naive_edited":
                t0 = time.perf_counter_ns()
                result = naive_all(edited_corpora[s])
                elapsed = time.perf_counter_ns() - t0
                verify_naive(result, f"sample {s} naive edited")
            elif label == "inc_edited":
                edited_text = edited_corpora[s][target_path]
                edit_inc.set_source(target_path, edited_text)
                snap = edit_inc.engine.stats.snapshot()
                t0 = time.perf_counter_ns()
                result = edit_inc.check_all()
                elapsed = time.perf_counter_ns() - t0
                verify_inc_ok(result, f"sample {s} incremental edited")
                delta = edit_inc.engine.stats.delta(snap)
                check_edit_delta(delta, target_path, f"sample {s} incremental edited")
                if result_map(result) != result_map(clean_check(edit_inc.sources)):
                    raise AssertionError(
                        f"sample {s} incremental edited != clean_check(edited corpus)")
                edit_deltas.append(stats_fields(delta))
            else:  # pragma: no cover
                raise AssertionError(f"unknown job {label}")
            times[label].append(int(elapsed))

    def uniform(deltas: list[dict], label: str) -> dict | None:
        if not deltas:
            return None
        keys = ("demands", "computed", "hits", "poison_hits", "cutoffs")
        first = {k: deltas[0][k] for k in keys}
        for d in deltas[1:]:
            if {k: d[k] for k in keys} != first:
                raise AssertionError(f"{label}: per-sample engine stats not uniform: {deltas}")
        return {**first, "computed_by_kind_first_sample":
                deltas[0]["computed_by_kind"]}

    return {
        "samples": args.samples,
        "warmup": args.warmup,
        "nfiles": nfiles,
        "target_path": target_path,
        "target_index": target_index,
        "orig_const": orig_const,
        "timed_edit_consts": (min(timed_consts), max(timed_consts)),
        "corpus_bytes": sum(len(v.encode("utf-8")) for v in corpus.values()),
        "corpus_lines": sum(v.count("\n") for v in corpus.values()),
        "fn_count": 3 * nfiles,
        "example_file": corpus["file000.nova"],
        "machine": machine_info(),
        "incremental_available": INCREMENTAL_AVAILABLE,
        "incremental_import_error": INCREMENTAL_IMPORT_ERROR,
        "checker_version": CHECKER_VERSION,
        "rows": {
            "naive_cold": summarize(times["naive_cold"]),
            "inc_warm": summarize(times["inc_warm"]),
            "naive_edited": summarize(times["naive_edited"]),
            "inc_edited": (summarize(times["inc_edited"])
                           if INCREMENTAL_AVAILABLE else None),
        },
        "prime_delta": prime_delta,
        "warm_delta": uniform(warm_deltas, "incremental warm"),
        "edit_delta": uniform(edit_deltas, "incremental edited"),
    }


# --------------------------------------------------------------------------
# INCREMENTAL-RESULTS.md rendering
# --------------------------------------------------------------------------

CAVEATS = """\
## Caveats -- read before quoting any number

- **No daemon, no watcher, no subprocess.** Everything runs
  in-process in one CPython process (`time.perf_counter_ns` around
  the check calls). There is no LSP server, file watcher,
  background daemon or CLI invocation anywhere in this harness. A
  "1-file edit" is a dict/`set_source` replacement applied *before*
  the timer starts, so editor save latency and change detection
  are outside the measurement by construction.
- **"Cold" means no-cache, not cold-process** (PERF-COLD class
  vocabulary, warm process). The naive row re-parses and re-checks
  every file on every sample via fresh `checker.check_source`
  calls, but the interpreter, imported modules and OS caches are
  warm (verified warmups run first and are excluded). Nothing here
  measures process startup, imports, or cold caches.
- **Python checker subset (`src/checker`).** Its own lexer/parser
  plus type/effect/simple-borrow checking on a documented subset
  (single file only -- no `mod`/`use`; all integer widths collapse
  to one i64 kind; diagnostics only, no artifact). The corpus uses
  only: `pub fn name(x: i64) -> i64 !{}`, arithmetic, `let`,
  an `if`/`else` tail expression, and calls between functions in
  the *same* file. **Imports are none and there are no cross-file
  references**, so no module system is exercised by either path.
- **Incremental skeleton (`src/incremental`), not a daemon cache.**
  Single-threaded demand-driven query graph over an *in-memory*
  content-addressed store: nothing persists to disk or survives
  the process. On a cache miss the file is re-parsed and re-checked
  inside the compute thunk (only interface descriptors and
  diagnostic lists are cached). Interface granularity is per-file.
  Timed `check_all` rounds include all engine overhead: the
  `index` query is built once per corpus revision (its executor
  demands only changed files' `interface` queries and reuses the
  cached results for unchanged files, and a `check` executor
  likewise reuses the index-cached own-interface result for the
  identical source text instead of re-demanding it per file),
  repeat demands within a round hit a per-round memo, and input
  fingerprints / decoded CAS values are memoized per distinct
  value (hash/decode once).
  An unchanged, unpoisoned revision is served from the checker's
  revision cache with zero engine demands. (The previous design
  re-demanded the index -- and through it every interface -- from
  every `check`: O(N^2) demands, 10,300 at N=100, plus a SHA-256
  fingerprint and JSON decode per demand; that shape measured
  ~15x slower than the naive recheck on this corpus. The exact
  observed counts are in Engine stats.)
- **Supplementary row disclosure.** The brief asked for three
  scenarios (checker cold; incremental warm; 1-file edit with
  naive recheck-all). The fourth row (1-file edit, incremental
  recheck) is added because without it the effect of an edit on
  the cache is unmeasured. It is labelled supplementary in every
  table. Its edits are first-seen constants (1000..1000+n-1, each
  used exactly once, after disjoint warmup constants), so the
  edited file genuinely recomputes on every sample -- asserted
  via engine stats (`computed == 2`). Repeating one fixed edit
  would instead measure pure cache hits for that already-seen
  version, which would be misleading as an "edit recheck" number.
- Timings are single-machine, single-run microbenchmarks: no CPU
  pinning, no governor/frequency control, no isolation from other
  load (job order rotates per round to blunt drift). Treat small
  differences as noise. Ratios quoted in prose are descriptive
  ratios of the medians in the table on this machine only.
- PERF classes (vocabulary from `../tools/bench_harness.py`): the
  no-cache/checker rows are PERF-COLD class in the no-cache sense
  above (warm process -- see caveat), the incremental rows are
  PERF-INC. The spec publishes no numeric ceilings for those
  budget IDs, so no pass/fail verdict against a ceiling is claimed
  anywhere below.
"""


def rows_table(data: dict) -> list[str]:
    rows = data["rows"]
    inc = data["incremental_available"]
    warm_label = (
        "incremental cache warm, unchanged (src/incremental check_all, PERF-INC)"
        if inc else
        "checker again warm, unchanged (src/checker; src/incremental absent, PERF-COLD class)")
    lines = [
        "| scenario | n | p50_ms | p95_ms | min_ms | max_ms | mean_ms |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]

    def row(label: str, key: str):
        st = rows[key]
        lines.append(
            f"| {label} | {st['n']} | {fmt_ms(st['p50_ns'])} | "
            f"{fmt_ms(st['p95_ns'])} | {fmt_ms(st['min_ns'])} | "
            f"{fmt_ms(st['max_ns'])} | {fmt_ms(st['mean_ns'])} |")

    row("checker check all, cold/no-cache (src/checker check_source xN, PERF-COLD class)",
        "naive_cold")
    row(warm_label, "inc_warm")
    row("1-file edit, naive recheck all (src/checker check_source xN, edited corpus)",
        "naive_edited")
    if rows["inc_edited"] is not None:
        row("1-file edit, incremental recheck all (src/incremental, first-seen edit; "
            "SUPPLEMENTARY row, PERF-INC)", "inc_edited")
    return lines


def _fmt_ratio(r: float) -> str:
    return f"{r:.2f}" if r >= 0.01 else f"{r:.4f}"


def ratio_sentence(data: dict) -> list[str]:
    rows = data["rows"]
    lines = []
    cold = rows["naive_cold"]["p50_ns"]
    warm = rows["inc_warm"]["p50_ns"]
    r = warm / cold
    lines.append("")
    lines.append(f"- Warm-cache p50 / no-cache p50 = {_fmt_ratio(r)}x on this corpus/machine "
                 "(descriptive median ratio).")
    if data["incremental_available"]:
        if r > 1.02:
            lines.append("- The warm incremental round was *slower* than naively "
                         "rechecking every file, despite executing zero checker "
                         "queries (see Engine stats): at 100 tiny files the "
                         "query-graph demand/fingerprint overhead inside "
                         "`check_all` dominates the checker work it saves. "
                         "This is a statement about this skeleton at this "
                         "scale, not about incremental checking in general.")
        elif r < 0.98:
            lines.append("- The warm incremental round was faster than naively "
                         "rechecking every file on this corpus/machine; the "
                         "engine stats below show how many queries it executed.")
        else:
            lines.append("- The warm incremental round and the naive recheck are "
                         "within 2% at the median on this corpus/machine; treat "
                         "the difference as noise (see Engine stats for the "
                         "query counts).")
    r2 = rows["naive_edited"]["p50_ns"] / cold
    lines.append(f"- 1-file-edit naive p50 / no-cache p50 = {_fmt_ratio(r2)}x "
                 "(same total work; one body constant differs -- a ratio near "
                 "1.0 is expected and confirms the edit itself is not timed).")
    if rows["inc_edited"] is not None:
        r3 = rows["inc_edited"]["p50_ns"] / rows["naive_edited"]["p50_ns"]
        lines.append(f"- 1-file-edit incremental p50 / 1-file-edit naive p50 = "
                     f"{_fmt_ratio(r3)}x (supplementary row; descriptive median ratio).")
        if r3 > 1.02:
            lines.append("- After a 1-file edit the incremental `check_all` was "
                         "still slower than the naive recheck-all on this "
                         "corpus, even though only 2 queries recomputed (see "
                         "Engine stats) -- same demand-overhead explanation as "
                         "the warm row.")
        elif r3 < 0.98:
            lines.append("- After a 1-file edit the incremental `check_all` was "
                         "faster than the naive recheck-all on this corpus.")
    return lines


def render_results(data: dict) -> str:
    mi = data["machine"]
    lines: list[str] = []
    lines.append("# Nova incremental checking -- raw results")
    lines.append("")
    lines.append(
        f"Generated by `python3 bench/compare_incremental.py` on {mi['date_utc']} "
        f"(samples per scenario: n={data['samples']}, warmup excluded: "
        f"{data['warmup']}; corpus: {data['nfiles']} files). "
        "PERF-COLD class: no-cache checker rows (warm process, see Caveats); "
        "PERF-INC: incremental rows.")
    lines.append("")
    lines.append(CAVEATS.rstrip())
    lines.append("")
    lines.append("## Machine")
    lines.append("")
    lines.append("| field | value |")
    lines.append("|---|---|")
    for key in ("hostname", "os", "arch", "cpu_model", "logical_cpus",
                "mem_total", "loadavg_1_5_15_when_rendered", "python_version",
                "python_implementation", "python_executable"):
        if mi.get(key):
            lines.append(f"| {key} | {mi[key]} |")
    lines.append(f"| src/incremental available | {data['incremental_available']} |")
    if data["incremental_import_error"]:
        lines.append(f"| incremental import error | `{data['incremental_import_error']}` |")
    if data["checker_version"]:
        lines.append(f"| incremental CHECKER_VERSION | `{data['checker_version']}` |")
    lines.append("")
    lines.append("## Corpus (synthetic, deterministic)")
    lines.append("")
    ti = data["target_index"]
    lines.append(
        f"- {data['nfiles']} files (`file000.nova` .. `file{data['nfiles']-1:03d}.nova`), "
        f"no imports, no cross-file references; {data['fn_count']} functions total "
        f"(3 per file); {data['corpus_lines']} lines, {data['corpus_bytes']} bytes.")
    lines.append("- Per-file constants are formula-derived: "
                 "`add=(i%13)+1`, `mul=(i%5)+2`, `addc=(i*7+3)%50+3`, `sub=(i%11)+1` "
                 "for file index `i`.")
    lines.append(f"- Edit target: `{data['target_path']}` (index {ti}); the edit "
                 f"rewrites only the body constant in `scale{ti}` "
                 f"(`y + {data['orig_const']}` -> `y + <new>`). Signature and all "
                 f"other files are unchanged. Timed edit constants: "
                 f"{data['timed_edit_consts'][0]}..{data['timed_edit_consts'][1]} "
                 "(one first-seen constant per sample).")
    lines.append("")
    lines.append("Example file (`file000.nova`, exactly as generated):")
    lines.append("")
    lines.append("```nova")
    lines.append(data["example_file"].rstrip())
    lines.append("```")
    lines.append("")
    lines.append("## Methodology")
    lines.append("")
    lines.append("- All scenarios are in-process; one sample = one timed "
                 "check-all round (`time.perf_counter_ns`). No daemon, watcher, "
                 "subprocess or file I/O is involved; the corpus lives in dicts.")
    lines.append("- **Checker cold/no-cache:** `checker.check_source` per file "
                 "(fresh lex/parse/check every sample), files in sorted order. "
                 "Warmups (verified, untimed) precede sampling, so this is a "
                 "warm-process/no-cache row, not a process-cold row.")
    if data["incremental_available"]:
        lines.append("- **Incremental warm:** `IncrementalChecker.check_all` on a "
                     "primed instance (one untimed priming round populates the "
                     "in-memory CAS; priming stats in Engine stats). Every timed "
                     "sample asserts engine `computed == 0`, `poison_hits == 0`.")
    else:
        lines.append("- **Checker again warm (fallback):** `src/incremental` was "
                     "not importable, so this row re-runs the plain checker over "
                     "unchanged sources, as briefed.")
    lines.append("- **1-file edit, naive:** the edited corpus is prebuilt; each "
                 "sample times `check_source` over all files of that sample's "
                 "edited corpus (edit application excluded from the timer).")
    if data["rows"]["inc_edited"] is not None:
        lines.append("- **1-file edit, incremental (supplementary):** a second, "
                     "separately primed `IncrementalChecker` receives the edits "
                     "sequentially (`set_source` before the timer). Each timed "
                     "constant is first-seen, and every sample asserts "
                     "`computed == 2` with keys exactly "
                     f"`interface({data['target_path']})` and "
                     f"`check({data['target_path']})`, plus equivalence with "
                     "`clean_check` on the edited corpus (checked after the timer).")
    lines.append("- Verification after every timer stop: naive rows must have "
                 "zero diagnostics on all files; incremental rows must be all-`ok`; "
                 "the incremental priming round was cross-checked against "
                 "`incremental.clean_check`. Any mismatch aborts without writing.")
    lines.append("- Job order rotates per round; warmups are verified but untimed "
                 "and excluded. Percentiles: nearest-rank (sorted ascending; rank "
                 "`ceil(p/100 * n)`, 1-based; no interpolation).")
    lines.append("")
    lines.append("## Results")
    lines.append("")
    lines.extend(rows_table(data))
    lines.extend(ratio_sentence(data))
    lines.append("")
    lines.append("## Engine stats (src/incremental, per timed round)")
    lines.append("")
    if data["incremental_available"]:
        lines.append("Asserted identical on every timed sample (the run aborts "
                     "if any sample differs):")
        lines.append("")
        lines.append("| round | demands | computed | hits | poison_hits | cutoffs |")
        lines.append("|---|---:|---:|---:|---:|---:|")
        w = data["warm_delta"]
        if w:
            lines.append(f"| warm (unchanged) | {w['demands']} | {w['computed']} | "
                         f"{w['hits']} | {w['poison_hits']} | {w['cutoffs']} |")
        e = data["edit_delta"]
        if e:
            lines.append(f"| 1-file edit (supplementary) | {e['demands']} | "
                         f"{e['computed']} | {e['hits']} | {e['poison_hits']} | "
                         f"{e['cutoffs']} |")
        p = data["prime_delta"]
        if p:
            lines.append(f"| priming round (untimed, warm instance) | {p['demands']} | "
                         f"{p['computed']} | {p['hits']} | {p['poison_hits']} | "
                         f"{p['cutoffs']} |")
        lines.append("")
        lines.append("- Demands are linear, not O(N^2): the `index` is built "
                     "once per corpus revision, demanding only changed "
                     "files' `interface` queries (unchanged files reuse "
                     "cached interface results, and a `check` executor "
                     "likewise reuses the index-cached own-interface "
                     "result for the identical source text instead of "
                     "re-demanding it per file), repeat demands within "
                     "a round are served from a per-round memo without "
                     "re-running executors, and input fingerprints / "
                     "decoded CAS values are memoized per distinct value. "
                     f"Observed: {data['warm_delta']['demands'] if data['warm_delta'] else '?'} "
                     "demands on the warm round and "
                     f"{data['edit_delta']['demands'] if data['edit_delta'] else '?'} "
                     "on the 1-file-edit round at N="
                     f"{data['nfiles']}. `computed` counts only queries whose "
                     "compute thunk actually executed -- 0 warm and 2 after a "
                     "body-only edit -- which is the cache working as designed.")
    else:
        lines.append("Not applicable: `src/incremental` was not importable "
                     f"(`{data['incremental_import_error']}`); the fallback "
                     "checker-again row was timed instead.")
    lines.append("")
    lines.append("## Raw samples (ns, in sample order)")
    lines.append("")
    labels = {
        "naive_cold": "checker check all, cold/no-cache",
        "inc_warm": ("incremental cache warm, unchanged" if data["incremental_available"]
                     else "checker again warm, unchanged (fallback)"),
        "naive_edited": "1-file edit, naive recheck all",
        "inc_edited": "1-file edit, incremental recheck all (supplementary)",
    }
    for key in ("naive_cold", "inc_warm", "naive_edited", "inc_edited"):
        st = data["rows"][key]
        if st is None:
            continue
        lines.append(f"### {labels[key]}")
        lines.append("")
        lines.append("```text")
        vals = ", ".join(str(int(round(v))) for v in st["samples_ns"])
        lines.append(f"n={len(st['samples_ns'])} samples_ns=[{vals}]")
        lines.append("```")
        lines.append("")
    lines.append("## Reproduce")
    lines.append("")
    lines.append("```sh")
    lines.append("python3 bench/compare_incremental.py   # defaults: n=25, warmup=3, files=100")
    lines.append("python3 bench/compare_incremental.py --samples 50 --warmup 5")
    lines.append("```")
    lines.append("")
    lines.append("Stdlib only. The incremental rows need `src/incremental` "
                 "importable from `src/` (put on `sys.path` by the script); "
                 "if it is absent the warm row falls back to the plain "
                 "checker and says so in every table. No corpus files are "
                 "written to disk; only this results file is written.")
    lines.append("")
    return "\n".join(lines)


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--samples", type=int, default=25,
                    help="samples per scenario (default 25, minimum 15)")
    ap.add_argument("--warmup", type=int, default=3,
                    help="warmup repetitions excluded from stats (default 3)")
    ap.add_argument("--files", type=int, default=DEFAULT_FILES,
                    help=f"corpus size in files (default {DEFAULT_FILES})")
    ap.add_argument("--output", type=Path, default=BENCH_DIR / "INCREMENTAL-RESULTS.md",
                    help="path for INCREMENTAL-RESULTS.md "
                         "(default: bench/INCREMENTAL-RESULTS.md)")
    ap.add_argument("--no-write", action="store_true",
                    help="print the table to stdout but do not write results")
    args = ap.parse_args(argv)
    if args.samples < 15:
        ap.error("--samples must be >= 15")
    if args.warmup < 0:
        ap.error("--warmup must be >= 0")
    if args.files < 2:
        ap.error("--files must be >= 2")

    data = run_benchmarks(args)
    results_md = render_results(data)

    print("Nova incremental comparison -- in-process only, no daemon (see "
          "bench/INCREMENTAL-RESULTS.md caveats). Python checker subset; "
          "incremental skeleton is an in-memory CAS query graph.")
    print("| scenario | n | p50_ms | p95_ms | min_ms | max_ms | mean_ms |")
    print("|---|---:|---:|---:|---:|---:|---:|")
    for line in rows_table(data)[2:]:
        print(line)
    if data["warm_delta"]:
        w = data["warm_delta"]
        print(f"incremental warm round: computed={w['computed']} hits={w['hits']} "
              f"demands={w['demands']} cutoffs={w['cutoffs']} (asserted every sample)")
    if data["edit_delta"]:
        e = data["edit_delta"]
        print(f"incremental edit round: computed={e['computed']} hits={e['hits']} "
              f"demands={e['demands']} cutoffs={e['cutoffs']} (asserted every sample)")
    if not data["incremental_available"]:
        print(f"WARNING: src/incremental unavailable "
              f"({data['incremental_import_error']}); warm row is checker-again fallback.",
              file=sys.stderr)

    if not args.no_write:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(results_md, encoding="utf-8")
        print(f"wrote {args.output}", file=sys.stderr)
    else:
        print(f"(results not written; --output would be {args.output})", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

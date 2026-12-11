#!/usr/bin/env python3
"""Scaling microbenchmark: parse / check / codegen time vs program size.

What is being measured (read this before quoting any number)
------------------------------------------------------------
Generated Nova programs of nominally 100 / 1,000 / 10,000 lines made of
many small *independent* functions (no calls between them except
``main`` -> ``f0000``), timed through four prototype stages:

* **Rust parser binary** (``src/parser`` ``nova-parser``, subprocess
  only -- there is no in-process Rust row in a Python harness). One
  invocation per sample, timed harness-side around ``subprocess.run``.
  The binary's only output mode is printing the whole CST in pretty
  ``Debug`` format, so this row is parse + lossless-reconstruction
  assert + CST pretty-printing + write to ``/dev/null`` (stdout is
  redirected there during timing; one captured preflight run per size
  records the output byte count). It is *not* a pure parse time. The
  script never builds Rust: it discovers a prebuilt binary (release
  preferred, then debug, but only among binaries at least as new as
  the newest parser source; stale default candidates are skipped and
  listed in the Machine table; override with ``--rust-parser`` or
  ``NOVA_PARSER_BIN``, which are honoured as given and recorded with
  their staleness flag) and records the exact path/profile/sha used
  -- a debug-profile binary is unoptimised, so check the Machine
  table before quoting the row.
* **Python checker** (``src/checker``): ``check_source`` in-process
  (its own lexer+parser, then type/effect/borrow checking on a
  documented subset; diagnostics only, no artifact), plus a separate
  subprocess-wall row via ``python3 -m checker``.
* **Codegen compile** (``src/codegen``): ``compile_source`` in-process
  at default ``opt_level=0`` -- re-parses internally, lowers the i64
  subset (<= 6 params, real calls, no register allocation, no checked
  overflow traps) to direct static ELF bytes. Plus a separate
  subprocess-wall row via ``python3 -m codegen`` (adds interpreter
  startup + file write). Do not add checker and codegen rows: parsing
  would be double-counted.
* **Oracle parse only** (``src/oracle``): ``oracle.parser.parse`` in
  process (types/effects parsed and discarded, no checking, no
  execution). The subprocess-wall row for this stage is a
  ``python3 -c`` snippet that imports and calls only ``parse`` -- it
  is deliberately *not* ``python3 -m oracle``, which would execute
  ``main`` and time interpretation, not parsing.

These are Python/Rust *prototypes*, not a production Nova compiler
(there is none in this repo -- see "Status (honest)" in ../README.md).
Nothing here supports a claim that Nova is faster/slower than anything,
and no row is a pass/fail verdict against a PERF ceiling (the spec
publishes none).

Methodology:

* In-process rows (oracle parse, checker, codegen): modules imported
  once before timing; one sample = one call timed with
  ``time.perf_counter_ns``; verification after the timer stops.
* Subprocess-wall rows: one invocation per sample timed harness-side
  (startup + imports + work [+ output write]); kept in a separate
  table, never merged with in-process rows and never floor-subtracted.
* p50 is the headline statistic (nearest-rank, no interpolation);
  ``n >= 7`` samples per benchmark (default 7), warmups excluded.
  Job order rotates per round to blunt machine drift.
* Preflight per size (untimed, aborts the run on mismatch): checker
  returns ``[]``, oracle returns the expected declaration count,
  codegen is deterministic across two compiles and the resulting ELF
  executes once printing the expected value, and (if present) the
  Rust parser binary exits 0 on the captured run.

Run:  python3 bench/scaling.py [--samples N] [--warmup W]
      [--sizes 100,1000,10000] [--rust-parser PATH] [--output PATH]
Default output: bench/SCALING-RESULTS.md next to this script.
Stdlib only, plus a prebuilt ``nova-parser`` binary if the Rust row
is wanted (``cargo build --release --manifest-path
src/parser/Cargo.toml`` produces the preferred release binary; the
script itself does not invoke cargo).
"""
from __future__ import annotations

import argparse
import hashlib
import math
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

BENCH_DIR = Path(__file__).resolve().parent
NOVA_ROOT = BENCH_DIR.parent
SRC_DIR = NOVA_ROOT / "src"
sys.path.insert(0, str(SRC_DIR))

from checker import check_source  # noqa: E402
from codegen import compile_source  # noqa: E402
from oracle.parser import parse as oracle_parse  # noqa: E402

DEFAULT_SIZES = (100, 1000, 10000)
LINES_PER_FN = 6  # signature, 3 lets, return, closing brace
MAIN_LINES = 3  # signature, print, closing brace (pad lets inserted)
EXPECTED_MAIN_OUTPUT = b"201\n"  # f0000(41, 2): a=42, b=124, c=206, ret 201

# Subprocess oracle row: parse-only snippet (NOT `python -m oracle`,
# which would execute main). argv: -c <path> <expected_decls>
ORACLE_PARSE_SNIPPET = (
    "import sys\n"
    "from oracle.parser import parse\n"
    "src = open(sys.argv[1], encoding='utf-8').read()\n"
    "decls = parse(src)\n"
    "assert len(decls) == int(sys.argv[2]), len(decls)\n"
    "print(len(decls))\n"
)


# --------------------------------------------------------------------------
# Program generation: many independent i64 functions + a tiny main.
# Exact line count is reached by padding main with unused lets
# (0..LINES_PER_FN-1 lines; the nominal sizes need exactly 1).
# --------------------------------------------------------------------------

def generate_program(target_lines: int) -> tuple[str, int, int]:
    """Return (source, n_fns, pad_lines) with exactly `target_lines` lines."""
    if target_lines < MAIN_LINES + LINES_PER_FN:
        raise ValueError(f"target_lines {target_lines} too small for generator")
    n_fns = (target_lines - MAIN_LINES) // LINES_PER_FN
    pad = target_lines - (n_fns * LINES_PER_FN + MAIN_LINES)
    lines: list[str] = []
    for i in range(n_fns):
        lines.append(f"fn f{i:04d}(x: i64, y: i64) -> i64 !{{}} {{")
        lines.append(f"    let a: i64 = x + {i + 1};")
        lines.append("    let b: i64 = a * 3 - y;")
        lines.append("    let c: i64 = b + x * 2;")
        lines.append("    return c - 5;")
        lines.append("}")
    lines.append("fn main() !{IoWrite} {")
    for j in range(pad):
        lines.append(f"    let p{j}: i64 = {j + 1};")
    lines.append("    print(f0000(41, 2));")
    lines.append("}")
    src = "\n".join(lines) + "\n"
    assert len(src.splitlines()) == target_lines, (
        len(src.splitlines()), target_lines)
    return src, n_fns, pad


# --------------------------------------------------------------------------
# Statistics helpers (nearest-rank; same method as bench/compare*.py)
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


def fmt_table_row(label: str, stats: dict) -> str:
    return (
        f"| {label} | {stats['n']} | {fmt_ms(stats['p50_ns'])} | "
        f"{fmt_ms(stats['p95_ns'])} | {fmt_ms(stats['min_ns'])} | "
        f"{fmt_ms(stats['max_ns'])} | {fmt_ms(stats['mean_ns'])} |"
    )


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def rotated(labels: list[str], round_index: int) -> list[str]:
    """Rotate job order per round so drift does not favour one job."""
    if not labels:
        return labels
    k = round_index % len(labels)
    return labels[k:] + labels[:k]


# --------------------------------------------------------------------------
# Timing helpers. In-process and subprocess rows are timed by separate
# functions and reported in separate tables -- never merged.
# --------------------------------------------------------------------------

def time_inprocess_jobs(jobs: dict, samples: int, warmup: int) -> dict:
    """jobs: label -> (fn, verify_fn). verify_fn(result) runs after the
    timer stops. Warmups are verified but untimed. The previous
    sample's result is released (``result = None``) after verification,
    i.e. untimed between samples, so its teardown is not charged to
    the next timed call by the ``result = fn()`` store."""
    labels = list(jobs)
    for w in range(warmup):
        for label in rotated(labels, w):
            fn, verify = jobs[label]
            verify(fn())
    times: dict[str, list[int]] = {label: [] for label in labels}
    for i in range(samples):
        for label in rotated(labels, i):
            fn, verify = jobs[label]
            t0 = time.perf_counter_ns()
            result = fn()
            elapsed_ns = time.perf_counter_ns() - t0
            verify(result)
            result = None
            times[label].append(int(elapsed_ns))
    return times


def time_subprocess_jobs(jobs: dict, samples: int, warmup: int,
                         env: dict | None = None) -> dict:
    """jobs: label -> (argv, verify_fn, devnull_stdout[, prepare_fn]).
    One sample = one subprocess.run timed harness-side; verify_fn(proc)
    runs after the timer stops. prepare_fn (if given) runs untimed
    before each invocation (warmup and timed), e.g. to remove a stale
    output file so verification cannot pass on a previous run's
    artifact. With devnull_stdout, stdout goes to /dev/null (used for
    the Rust parser binary, whose pretty-printed CST output is tens
    of MB at the largest size) and stderr is captured. As in-process,
    the previous CompletedProcess is released untimed after verify."""
    labels = list(jobs)

    def run(argv, devnull):
        if devnull:
            return subprocess.run(argv, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.PIPE, timeout=600, env=env)
        return subprocess.run(argv, capture_output=True, timeout=600, env=env)

    def unpack(job):
        prepare = job[3] if len(job) > 3 else None
        return job[0], job[1], job[2], prepare

    for w in range(warmup):
        for label in rotated(labels, w):
            argv, verify, devnull, prepare = unpack(jobs[label])
            if prepare is not None:
                prepare()
            verify(run(argv, devnull))
    times: dict[str, list[int]] = {label: [] for label in labels}
    for i in range(samples):
        for label in rotated(labels, i):
            argv, verify, devnull, prepare = unpack(jobs[label])
            if prepare is not None:
                prepare()
            t0 = time.perf_counter_ns()
            proc = run(argv, devnull)
            elapsed_ns = time.perf_counter_ns() - t0
            verify(proc)
            proc = None
            times[label].append(int(elapsed_ns))
    return times


# --------------------------------------------------------------------------
# Rust parser binary discovery (prebuilt only; script never runs cargo)
# --------------------------------------------------------------------------

def _fmt_utc(mtime: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(mtime))


def _is_executable_file(p: Path) -> bool:
    return p.is_file() and os.access(p, os.X_OK)


def newest_parser_source_mtime() -> float | None:
    """Newest mtime among parser sources + Cargo.toml/Cargo.lock, or
    None if the parser tree is absent. Used only to gate default
    binary discovery (read-only stat; the script never builds)."""
    parser_dir = SRC_DIR / "parser"
    files: list[Path] = []
    src_dir = parser_dir / "src"
    if src_dir.is_dir():
        files.extend(sorted(src_dir.rglob("*.rs")))
    for name in ("Cargo.toml", "Cargo.lock"):
        cand = parser_dir / name
        if cand.is_file():
            files.append(cand)
    mtimes: list[float] = []
    for f in files:
        try:
            mtimes.append(f.stat().st_mtime)
        except OSError:
            pass
    return max(mtimes) if mtimes else None


def find_rust_parser(explicit: str | None) -> tuple[Path | None, list[str]]:
    """Return (binary, skipped_stale_descriptions).

    An explicit override (``--rust-parser`` / ``NOVA_PARSER_BIN``) is
    honoured exactly as given -- including if it is stale, in which
    case rust_parser_info records the staleness -- but a missing or
    non-executable override is a hard FileNotFoundError, not a silent
    skip/fallback. Default discovery prefers release, then debug,
    but only among binaries at least as new as the newest parser
    source: a default candidate older than the sources it would have
    been built from is stale for the current tree and is skipped
    (and reported), even if it is the release profile."""
    override = explicit or os.environ.get("NOVA_PARSER_BIN")
    if override:
        p = Path(override)
        if not _is_executable_file(p):
            raise FileNotFoundError(
                f"rust parser override {override!r} is not an executable file")
        return p, []
    newest = newest_parser_source_mtime()
    skipped: list[str] = []
    candidates = [
        SRC_DIR / "parser" / "target" / "release" / "nova-parser",
        SRC_DIR / "parser" / "target" / "debug" / "nova-parser",
    ]
    for cand in candidates:
        if not _is_executable_file(cand):
            continue
        if newest is not None and cand.stat().st_mtime < newest:
            skipped.append(
                f"{cand} (mtime {_fmt_utc(cand.stat().st_mtime)} < "
                f"newest parser source {_fmt_utc(newest)})")
            continue
        return cand, skipped
    return None, skipped


def rust_parser_info(binary: Path | None,
                     skipped_stale: list[str] | None = None) -> dict:
    newest = newest_parser_source_mtime()
    base = {
        "newest_source_mtime_utc": (_fmt_utc(newest)
                                    if newest is not None else None),
        "skipped_stale_candidates": ("; ".join(skipped_stale)
                                     if skipped_stale else "none"),
    }
    if binary is None:
        return {"path": None, "profile": None, "size_bytes": None,
                "sha256": None, "mtime_utc": None,
                "stale_vs_sources": None, **base}
    st = binary.stat()
    return {
        "path": str(binary),
        "profile": binary.parent.name,
        "size_bytes": st.st_size,
        "sha256": sha256_hex(binary.read_bytes()),
        "mtime_utc": _fmt_utc(st.st_mtime),
        "stale_vs_sources": (newest is not None and st.st_mtime < newest),
        **base,
    }


# --------------------------------------------------------------------------
# Machine info (same fields as bench/compare_compile.py)
# --------------------------------------------------------------------------

def machine_info(rustc_version: str | None, parser_info: dict) -> dict:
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
        "rustc_version": rustc_version,
        "rust_parser_binary": parser_info["path"],
        "rust_parser_profile": parser_info["profile"],
        "rust_parser_size_bytes": parser_info["size_bytes"],
        "rust_parser_sha256": parser_info["sha256"],
        "rust_parser_mtime_utc": parser_info["mtime_utc"],
        "rust_parser_stale_vs_sources": parser_info["stale_vs_sources"],
        "rust_parser_newest_source_mtime_utc":
            parser_info["newest_source_mtime_utc"],
        "rust_parser_skipped_stale_candidates":
            parser_info["skipped_stale_candidates"],
    }


# --------------------------------------------------------------------------
# SCALING-RESULTS.md rendering
# --------------------------------------------------------------------------

CAVEATS = """\
## Caveats -- read before quoting any number

- **These are Python/Rust prototypes, not a production compiler.**
  There is no production Nova compiler in this repository (see
  "Status (honest)" in `../README.md`). The checker (`src/checker`),
  oracle parser (`src/oracle`) and codegen (`src/codegen`) are Python
  skeletons over documented subsets; the Rust row is the recursive-
  descent CST parser prototype (`src/parser`). Nothing here measures
  compiled Nova performance, and no row supports a claim that Nova is
  faster/slower than anything else.
- **The four stages do different amounts of work.** Oracle parse-only
  discards types/effects and checks nothing. Checker parse+check
  (`check_source`) produces diagnostics only, no artifact. Codegen
  re-parses internally and additionally lowers an i64-only subset to
  ELF bytes (no checker run, no checked-overflow traps, no register
  allocation). Do not sum rows (parsing would be double-counted) and
  do not rank stages by these times as if scopes matched.
- **The Rust row is not pure parse time.** The `nova-parser` binary's
  only output mode prints the entire CST in pretty `Debug` format
  (plus a lossless-reconstruction assert before printing), so the
  subprocess wall includes formatting and writing that output;
  stdout is sent to `/dev/null` during timing to avoid capturing
  tens of MB per sample (one captured preflight run per size records
  the output size -- see Artifacts). The binary profile matters:
  this script discovers a prebuilt release binary if present and at
  least as new as the newest parser source, else a fresh debug
  binary (stale default candidates are skipped and listed in
  Machine), and records the exact path/profile/sha/staleness in
  Machine. Check it before quoting the row; a debug-profile binary
  is unoptimised.
- **In-process and subprocess rows measure different things and are
  kept in separate tables.** In-process rows exclude interpreter
  startup and imports (modules imported once before timing).
  Subprocess-wall rows include fork/exec, startup/imports, the work,
  and (codegen CLI) file write. No startup floor is subtracted
  anywhere. The oracle subprocess row is a `python3 -c` parse-only
  snippet, deliberately not `python3 -m oracle` (which executes).
- **Workload shape limits generalisation.** Programs are many
  independent, identical-shape i64 functions (no cross-function
  calls except `main` -> `f0000`, no generics/structs/strings/
  effects work beyond one `!{IoWrite}` on `main`). Scaling here is
  scaling in declaration count/lines for this shape only; it says
  nothing about deep expressions, name-resolution pressure, types,
  or the full language. Functions are independent by construction,
  so no interprocedural cost is exercised.
- Timings are single-machine, single-run microbenchmarks: no CPU
  pinning, no governor/frequency control, no isolation from other
  load (job order rotates per round to blunt drift). Warm caches:
  verified warmups populate `__pycache__`/OS caches, so subprocess
  rows are warm-start walls. Treat small differences as noise.
  Ratios in prose are descriptive ratios of this run's medians.
  The spec publishes no numeric ceilings for any PERF ID, so no
  pass/fail verdict against a ceiling is claimed.
"""


def tool_labels(mode: str) -> list[tuple[str, str]]:
    """(job key, display label) in report order for one mode."""
    if mode == "inprocess":
        return [
            ("oracle_parse", "oracle parse-only (src/oracle parser.parse, in-process)"),
            ("checker", "Python checker parse+check (src/checker check_source, in-process)"),
            ("codegen", "codegen compile to ELF bytes (src/codegen compile_source -O0, in-process)"),
        ]
    return [
        ("rust_parser", "Rust parser binary wall (nova-parser subprocess, stdout=/dev/null)"),
        ("oracle_parse_cli", "oracle parse-only wall (python3 -c snippet: startup+import+parse)"),
        ("checker_cli", "Python checker CLI wall (python3 -m checker)"),
        ("codegen_cli", "codegen CLI wall (python3 -m codegen, incl. file write)"),
    ]


def scaling_ratios(sizes_data: list[dict], mode: str) -> list[str]:
    """Descriptive consecutive-size p50 ratios per tool for one mode."""
    out: list[str] = []
    if len(sizes_data) < 2:
        return out
    for key, label in tool_labels(mode):
        parts = []
        prev = None
        for sd in sizes_data:
            stats = sd[mode].get(key)
            if stats is None:
                prev = None
                continue
            if prev is not None and prev["p50_ns"] > 0:
                parts.append(
                    f"{prev['label']}->{sd['label']}: "
                    f"{stats['p50_ns'] / prev['p50_ns']:.2f}x")
            prev = {"label": sd["label"], "p50_ns": stats["p50_ns"]}
        if parts:
            short = label.split(" (")[0]
            out.append(f"- {short}: " + ", ".join(parts) + " (p50 ratios).")
    return out


def render_results(data: dict) -> str:
    mi = data["machine"]
    lines: list[str] = []
    lines.append("# Nova scaling results -- parse / check / codegen vs program size")
    lines.append("")
    lines.append(f"Generated by `python3 bench/scaling.py` on {mi['date_utc']} "
                 f"(samples per benchmark: n={data['samples']}, warmup excluded: "
                 f"{data['warmup']}; p50 = nearest-rank median). "
                 "In-process rows exclude startup; subprocess-wall rows are separate.")
    lines.append("")
    lines.append(CAVEATS.rstrip())
    lines.append("")
    lines.append("## Machine")
    lines.append("")
    lines.append("| field | value |")
    lines.append("|---|---|")
    for key in ("hostname", "os", "arch", "cpu_model", "logical_cpus",
                "mem_total", "loadavg_1_5_15_when_rendered", "python_version",
                "python_implementation", "python_executable", "rustc_version",
                "rust_parser_binary", "rust_parser_profile",
                "rust_parser_size_bytes", "rust_parser_sha256",
                "rust_parser_mtime_utc", "rust_parser_stale_vs_sources",
                "rust_parser_newest_source_mtime_utc",
                "rust_parser_skipped_stale_candidates"):
        if key in mi and mi[key] is not None:
            lines.append(f"| {key} | {mi[key]} |")
    if not mi.get("rust_parser_binary"):
        lines.append("| rust_parser_binary | **not found** (Rust subprocess row skipped; "
                     "see Reproduce) |")
    lines.append("")
    lines.append("## Generated programs")
    lines.append("")
    lines.append("Each program is N independent functions "
                 "`fn fNNNN(x: i64, y: i64) -> i64 !{}` (6 lines each: signature, "
                 "3 `let`s, `return`, `}`; bodies differ only in the constant "
                 "added to `x`) plus `fn main() !{IoWrite}` that prints "
                 "`f0000(41, 2)`. The exact line total is reached with "
                 "unused padding `let`s in `main`. No function calls another "
                 "except `main` -> `f0000`. Example (first function, exactly "
                 "as generated):")
    lines.append("")
    lines.append("```nova")
    lines.append("fn f0000(x: i64, y: i64) -> i64 !{} {")
    lines.append("    let a: i64 = x + 1;")
    lines.append("    let b: i64 = a * 3 - y;")
    lines.append("    let c: i64 = b + x * 2;")
    lines.append("    return c - 5;")
    lines.append("}")
    lines.append("fn main() !{IoWrite} {")
    lines.append("    print(f0000(41, 2));")
    lines.append("}")
    lines.append("```")
    lines.append("")
    lines.append("| nominal size | lines (actual) | independent fns | source bytes | "
                 "pad lets in main |")
    lines.append("|---|---:|---:|---:|---:|")
    for sd in data["sizes"]:
        lines.append(
            f"| {sd['label']} | {sd['lines']} | {sd['n_fns']} | "
            f"{sd['source_bytes']} | {sd['pad']} |")
    lines.append("")
    lines.append("## Artifacts (preflight, verified before timing)")
    lines.append("")
    lines.append("Per size: checker returned `[]`; oracle parse returned "
                 "n_fns+1 declarations; codegen `-O0` compiled twice to "
                 "byte-identical ELF and the ELF executed once printing "
                 "`201` (f0000(41, 2)); Rust parser binary (below) exited 0 "
                 "on one captured run per size.")
    lines.append("")
    lines.append("| nominal size | codegen ELF bytes | codegen ELF sha256 | "
                 "Rust parser captured stdout bytes |")
    lines.append("|---|---:|---|---:|")
    for sd in data["sizes"]:
        rust_out = sd["rust_preflight_stdout_bytes"]
        lines.append(
            f"| {sd['label']} | {sd['elf_size']} | `{sd['elf_sha256']}` | "
            f"{rust_out if rust_out is not None else 'n/a (no binary)'} |")
    lines.append("")
    lines.append("## Methodology")
    lines.append("")
    lines.append("- **In-process (startup excluded):** modules imported once "
                 "before timing; each sample times one call with "
                 "`time.perf_counter_ns` -- `oracle.parser.parse` "
                 "(parse-only), `checker.check_source` (parse+check), "
                 "`codegen.compile_source` at default `opt_level=0` "
                 "(standalone: re-parses internally, returns ELF bytes, "
                 "no file I/O). Verification (decl count / `[]` / "
                 "deterministic ELF sha) happens after the timer stops.")
    lines.append("- **Subprocess wall (startup + work, separate table):** "
                 "one invocation per sample around `subprocess.run`: "
                 "`nova-parser <file>` (Rust row; stdout to `/dev/null`, "
                 "stderr captured -- see Caveats), `python3 -c <parse-only "
                 "snippet> <file> <decls>`, `python3 -m checker <file>`, "
                 "`python3 -m codegen <file> -o <out>`, with "
                 "`PYTHONPATH=<Nova>/src` for the Python rows. Verification "
                 "after the timer stops (exit 0; checker `ok:`; codegen ELF "
                 "size+sha256 in written file, output removed untimed "
                 "before each invocation so a stale file cannot pass; "
                 "Rust empty stderr).")
    lines.append("- **Rust binary discovery (freshness-gated):** "
                 "`--rust-parser` / `NOVA_PARSER_BIN` override (honoured "
                 "as given, staleness recorded; a missing/non-executable "
                 "override is a hard error), else the first of "
                 "`src/parser/target/release/nova-parser`, "
                 "`src/parser/target/debug/nova-parser` that is at least "
                 "as new as the newest parser source; older default "
                 "candidates are skipped and listed in Machine. The "
                 "script does not build Rust; the Machine table records "
                 "the binary actually timed.")
    lines.append("- Job order rotates per round within each block; warmups "
                 "are verified but untimed and excluded. Percentiles: "
                 "nearest-rank (sorted ascending; rank `ceil(p/100 * n)`, "
                 "1-based; no interpolation).")
    lines.append("")
    lines.append("## Results -- in-process (PERF-COMP, startup excluded)")
    lines.append("")
    lines.append("| benchmark | n | p50_ms | p95_ms | min_ms | max_ms | mean_ms |")
    lines.append("|---|---:|---:|---:|---:|---:|---:|")
    for sd in data["sizes"]:
        for key, label in tool_labels("inprocess"):
            lines.append(fmt_table_row(f"{sd['label']} ({sd['lines']} lines) - {label}",
                                       sd["inprocess"][key]))
    lines.append("")
    lines.append("## Results -- subprocess wall (PERF-COMP; startup + work)")
    lines.append("")
    if data["machine"].get("rust_parser_binary"):
        lines.append("| benchmark | n | p50_ms | p95_ms | min_ms | max_ms | mean_ms |")
        lines.append("|---|---:|---:|---:|---:|---:|---:|")
        for sd in data["sizes"]:
            for key, label in tool_labels("subprocess"):
                stats = sd["subprocess"].get(key)
                if stats is not None:
                    lines.append(fmt_table_row(
                        f"{sd['label']} ({sd['lines']} lines) - {label}", stats))
    else:
        lines.append("Rust parser binary not found: Rust rows are absent. "
                     "Python subprocess rows:")
        lines.append("")
        lines.append("| benchmark | n | p50_ms | p95_ms | min_ms | max_ms | mean_ms |")
        lines.append("|---|---:|---:|---:|---:|---:|---:|")
        for sd in data["sizes"]:
            for key, label in tool_labels("subprocess"):
                if key == "rust_parser":
                    continue
                stats = sd["subprocess"].get(key)
                if stats is not None:
                    lines.append(fmt_table_row(
                        f"{sd['label']} ({sd['lines']} lines) - {label}", stats))
    lines.append("")
    lines.append("## Scaling ratios (descriptive medians of this run only)")
    lines.append("")
    lines.append("In-process p50 ratios between consecutive sizes:")
    lines.append("")
    lines.extend(scaling_ratios(data["sizes"], "inprocess") or ["- (none)"])
    lines.append("")
    lines.append("Subprocess-wall p50 ratios between consecutive sizes:")
    lines.append("")
    lines.extend(scaling_ratios(data["sizes"], "subprocess") or ["- (none)"])
    lines.append("")
    lines.append("Interpretation is limited to this workload shape "
                 "(independent identical-shape functions; see Caveats). "
                 "Ratios near the line-count ratio indicate roughly linear "
                 "scaling in lines for that stage on this machine; they "
                 "are not complexity guarantees.")
    lines.append("")
    lines.append("## Raw samples (ns, in sample order)")
    lines.append("")
    lines.append("In-process values are one timed call each. Subprocess "
                 "values are one timed `subprocess.run` wall each.")
    lines.append("")

    def raw_block(title: str, samples_ns: list, extra: str = ""):
        lines.append(f"### {title}")
        if extra:
            lines.append("")
            lines.append(extra)
        lines.append("")
        lines.append("```text")
        vals = ", ".join(str(int(round(v))) for v in samples_ns)
        lines.append(f"n={len(samples_ns)} samples_ns=[{vals}]")
        lines.append("```")
        lines.append("")

    for sd in data["sizes"]:
        for key, label in tool_labels("inprocess"):
            raw_block(f"{sd['label']} - {label}", sd["inprocess"][key]["samples_ns"])
        for key, label in tool_labels("subprocess"):
            stats = sd["subprocess"].get(key)
            if stats is not None:
                extra = ""
                if key == "rust_parser":
                    extra = (f"Captured preflight stdout: "
                             f"{sd['rust_preflight_stdout_bytes']} bytes "
                             f"(timed runs send stdout to /dev/null).")
                raw_block(f"{sd['label']} - {label}", stats["samples_ns"], extra)
    lines.append("## Reproduce")
    lines.append("")
    lines.append("```sh")
    lines.append("python3 bench/scaling.py                      # defaults: n=7, warmup=2, sizes 100/1000/10000")
    lines.append("python3 bench/scaling.py --samples 25 --warmup 3")
    lines.append("```")
    lines.append("")
    lines.append("The Rust row needs a prebuilt `nova-parser` binary: "
                 "`cargo build --release --manifest-path "
                 "src/parser/Cargo.toml` (preferred) or a debug build; "
                 "or pass `--rust-parser PATH` / set `NOVA_PARSER_BIN`. "
                 "If no binary is found the Rust row is recorded as "
                 "absent, not fabricated. All generated sources/binaries "
                 "live in a temporary directory; only "
                 "SCALING-RESULTS.md is written.")
    lines.append("")
    return "\n".join(lines)


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------

def parse_sizes(text: str) -> tuple[int, ...]:
    sizes = tuple(sorted(int(p) for p in text.split(",") if p.strip()))
    if not sizes:
        raise argparse.ArgumentTypeError("empty --sizes")
    return sizes


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--samples", type=int, default=7,
                    help="samples per benchmark (default 7, minimum 7)")
    ap.add_argument("--warmup", type=int, default=2,
                    help="warmup repetitions excluded from stats (default 2)")
    ap.add_argument("--sizes", type=parse_sizes, default=DEFAULT_SIZES,
                    help="comma-separated nominal line counts "
                         "(default: 100,1000,10000)")
    ap.add_argument("--rust-parser", type=str, default=None,
                    help="path to prebuilt nova-parser binary "
                         "(default: $NOVA_PARSER_BIN, else release, else debug)")
    ap.add_argument("--output", type=Path, default=BENCH_DIR / "SCALING-RESULTS.md",
                    help="path for SCALING-RESULTS.md "
                         "(default: bench/SCALING-RESULTS.md)")
    ap.add_argument("--no-write", action="store_true",
                    help="print the tables to stdout but do not write the .md")
    args = ap.parse_args(argv)
    if args.samples < 7:
        ap.error("--samples must be >= 7")
    if args.warmup < 0:
        ap.error("--warmup must be >= 0")

    rustc = shutil.which("rustc")
    rustc_version = None
    if rustc:
        rustc_version = subprocess.run(
            [rustc, "--version"], capture_output=True, text=True,
            timeout=60).stdout.strip() or None

    parser_bin = find_rust_parser(args.rust_parser)
    parser_info = rust_parser_info(parser_bin)

    env = dict(os.environ)
    inherited = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = str(SRC_DIR) + (os.pathsep + inherited if inherited else "")

    sizes_data: list[dict] = []
    with tempfile.TemporaryDirectory(prefix="nova-bench-scaling-") as td_text:
        td = Path(td_text)
        for target in args.sizes:
            label = f"{target // 1000}k" if target >= 1000 and target % 1000 == 0 \
                else str(target)
            src, n_fns, pad = generate_program(target)
            decl_count = n_fns + 1  # + main
            src_path = td / f"prog{target}.nova"
            src_path.write_text(src, encoding="utf-8")

            # --- Preflight (untimed; abort on any mismatch) ---
            diags = check_source(src)
            if diags:
                raise AssertionError(f"{label}: checker diagnostics: {diags}")
            decls = oracle_parse(src)
            if len(decls) != decl_count:
                raise AssertionError(
                    f"{label}: oracle parse decls {len(decls)} != {decl_count}")
            elf = compile_source(src)
            elf2 = compile_source(src)
            if bytes(elf) != bytes(elf2):
                raise AssertionError(f"{label}: codegen output not deterministic")
            elf_path = td / f"prog{target}.bin"
            elf_path.write_bytes(elf)
            elf_path.chmod(0o755)
            run = subprocess.run([str(elf_path)], capture_output=True, timeout=60)
            if run.returncode != 0 or run.stdout != EXPECTED_MAIN_OUTPUT:
                raise AssertionError(
                    f"{label}: precompiled ELF rc={run.returncode} "
                    f"stdout={run.stdout!r} (expected {EXPECTED_MAIN_OUTPUT!r})")
            elf_sha = sha256_hex(bytes(elf))
            rust_stdout_bytes = None
            if parser_bin is not None:
                proc = subprocess.run([str(parser_bin), str(src_path)],
                                      capture_output=True, timeout=600)
                if proc.returncode != 0:
                    raise AssertionError(
                        f"{label}: rust parser preflight rc={proc.returncode} "
                        f"stderr={proc.stderr[:500]!r}")
                rust_stdout_bytes = len(proc.stdout)

            # --- In-process timing ---
            def verify_oracle(result, decl_count=decl_count, label=label):
                if not isinstance(result, list) or len(result) != decl_count:
                    raise AssertionError(
                        f"{label}: oracle parse len mismatch: "
                        f"{len(result) if hasattr(result, '__len__') else type(result)}")

            def verify_check(result, label=label):
                if result != []:
                    raise AssertionError(f"{label}: checker diagnostics: {result}")

            def verify_codegen(result, elf_sha=elf_sha, label=label):
                if (not isinstance(result, (bytes, bytearray))
                        or len(result) == 0
                        or sha256_hex(bytes(result)) != elf_sha):
                    raise AssertionError(f"{label}: codegen bytes mismatch")

            ip_jobs = {
                "oracle_parse": (lambda src=src: oracle_parse(src), verify_oracle),
                "checker": (lambda src=src: check_source(src), verify_check),
                "codegen": (lambda src=src: compile_source(src), verify_codegen),
            }
            ip_times = time_inprocess_jobs(ip_jobs, args.samples, args.warmup)
            inprocess = {k: summarize(v) for k, v in ip_times.items()}

            # --- Subprocess-wall timing (separate table) ---
            out_bin = td / f"prog{target}.out-bin"

            def verify_rust(proc, label=label):
                if proc.returncode != 0 or proc.stderr:
                    raise AssertionError(
                        f"{label}: rust parser rc={proc.returncode} "
                        f"stderr={proc.stderr[:500]!r}")

            def verify_oracle_cli(proc, decl_count=decl_count, label=label):
                if proc.returncode != 0 or proc.stdout.strip() != str(decl_count).encode():
                    raise AssertionError(
                        f"{label}: oracle parse CLI rc={proc.returncode} "
                        f"stdout={proc.stdout[:200]!r} stderr={proc.stderr[:500]!r}")

            def verify_checker_cli(proc, label=label):
                if proc.returncode != 0 or not proc.stdout.startswith(b"ok:"):
                    raise AssertionError(
                        f"{label}: checker CLI rc={proc.returncode} "
                        f"stdout={proc.stdout[:200]!r} stderr={proc.stderr[:500]!r}")

            def verify_codegen_cli(proc, label=label):
                if proc.returncode != 0:
                    raise AssertionError(
                        f"{label}: codegen CLI rc={proc.returncode} "
                        f"stderr={proc.stderr[:500]!r}")
                if not out_bin.is_file() or out_bin.read_bytes()[:4] != b"\x7fELF":
                    raise AssertionError(f"{label}: codegen CLI output missing/not ELF")

            sp_jobs: dict = {}
            if parser_bin is not None:
                sp_jobs["rust_parser"] = (
                    [str(parser_bin), str(src_path)], verify_rust, True)
            sp_jobs["oracle_parse_cli"] = (
                [sys.executable, "-c", ORACLE_PARSE_SNIPPET,
                 str(src_path), str(decl_count)],
                verify_oracle_cli, False)
            sp_jobs["checker_cli"] = (
                [sys.executable, "-m", "checker", str(src_path)],
                verify_checker_cli, False)
            sp_jobs["codegen_cli"] = (
                [sys.executable, "-m", "codegen", str(src_path), "-o", str(out_bin)],
                verify_codegen_cli, False)
            sp_times = time_subprocess_jobs(sp_jobs, args.samples, args.warmup, env=env)
            subprocess_stats = {k: summarize(v) for k, v in sp_times.items()}

            sizes_data.append({
                "label": label,
                "lines": target,
                "n_fns": n_fns,
                "pad": pad,
                "source_bytes": len(src.encode("utf-8")),
                "elf_size": len(elf),
                "elf_sha256": elf_sha,
                "rust_preflight_stdout_bytes": rust_stdout_bytes,
                "inprocess": inprocess,
                "subprocess": subprocess_stats,
            })

    data = {
        "samples": args.samples,
        "warmup": args.warmup,
        "machine": machine_info(rustc_version, parser_info),
        "sizes": sizes_data,
    }
    results_md = render_results(data)

    print("Nova scaling: independent-function programs; Python/Rust prototypes, "
          "NOT a production compiler. In-process and subprocess-wall rows are "
          "separate -- see bench/SCALING-RESULTS.md caveats.")
    if parser_info["path"]:
        print(f"Rust parser binary: {parser_info['path']} "
              f"({parser_info['profile']} profile)")
    else:
        print("Rust parser binary: NOT FOUND (Rust row skipped)", file=sys.stderr)
    print("")
    print("In-process (PERF-COMP, startup excluded):")
    print("| benchmark | n | p50_ms | p95_ms | min_ms | max_ms | mean_ms |")
    print("|---|---:|---:|---:|---:|---:|---:|")
    for sd in sizes_data:
        for key, label in tool_labels("inprocess"):
            print(fmt_table_row(f"{sd['label']} ({sd['lines']} lines) - {label}",
                                sd["inprocess"][key]))
    print("")
    print("Subprocess wall (PERF-COMP; startup + work):")
    print("| benchmark | n | p50_ms | p95_ms | min_ms | max_ms | mean_ms |")
    print("|---|---:|---:|---:|---:|---:|---:|")
    for sd in sizes_data:
        for key, label in tool_labels("subprocess"):
            stats = sd["subprocess"].get(key)
            if stats is not None:
                print(fmt_table_row(f"{sd['label']} ({sd['lines']} lines) - {label}",
                                    stats))

    if not args.no_write:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(results_md, encoding="utf-8")
        print(f"wrote {args.output}", file=sys.stderr)
    else:
        print(f"(SCALING-RESULTS.md not written; --output would be {args.output})",
              file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

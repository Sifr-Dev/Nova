#!/usr/bin/env python3
"""Honest microbenchmarks: Nova ``src/codegen`` ELF vs Rust ``-O2``.

What is being measured (read this before quoting any number)
------------------------------------------------------------
* "Nova codegen" is the subset compiler in ``src/codegen``
  (``codegen.compile_source``), general ``MachineProgram`` path:
  the compiled binary is real x86-64 machine code emitted as a
  direct static ELF (no assembler/linker/interpreter).  It is a
  *naive* code generator by design (see ``src/codegen/compiler.py``):
  parameters/locals live in ``[rbp - slot]`` stack slots, every
  binary operation spills its left operand with ``push``/``pop``
  around the right-hand side, results flow through RAX (RCX holds
  the right operand), there is no register allocation, no inlining,
  no optimisation pass of any kind, and ``print`` of an i64 uses a
  runtime itoa over a stack scratch buffer.  It is NOT the S0 seed
  compiler and NOT a production Nova compiler (see "Status
  (honest)" in ../README.md).  No result here is a claim about
  the performance of the Nova language or of a future Nova
  compiler; it measures this one naive subset codegen today.
* "Nova codegen -O1" is the same compiler with ``opt_level=1``
  (``codegen.compile_source(src, opt_level=1)``): constant folding
  of literal expressions plus binary-op peepholes (immediate RHS
  for ``+``/``-``/comparisons, simple RHS loaded straight into RCX
  instead of the ``push``/``pop`` spill; see
  ``src/codegen/OPTIMIZATIONS.md``).  It is still stack-slot based
  with no register allocation, inlining, or loop transforms, and
  the checked-arithmetic traps are preserved.  -O0 and -O1 Nova
  binaries are timed interleaved with Rust in the same run, so
  the -O1 vs -O0 comparison needs no cross-run caveat.
* "Nova codegen -O2" is the same compiler with ``opt_level=2``:
  -O1 plus conservative loop-local register allocation
  (``src/codegen/regalloc.py``): explicitly typed i64/Bool ``let``
  bindings in straight-line/``while``-only functions may stay in
  callee-saved RBX/R12/R13 (saved/restored per allocating
  function); every other function/binding falls back to stack
  slots exactly as at -O1. Still no inlining, no loop transforms,
  no closed-form strength reduction, and checked traps preserved.
  -O2 binaries are timed interleaved with -O0/-O1/Rust in the
  same run, so all Nova comparisons need no cross-run caveat.
* "Rust" is an equivalent Rust program compiled with
  ``rustc -C opt-level=2`` (the ``-O2`` class), a dynamically
  linked PIE executable.  Rust is an optimising-compiler
  reference point only; it is not Nova.
* The two sides therefore differ in optimisation maturity by
  construction: unoptimised stack-machine-style codegen vs an
  optimising compiler.  Any gap below measures that difference
  (plus each side's runtime/startup profile), not an inherent
  language property.

Workloads (identical logical work and expected stdout in both
implementations; exact sources are printed in CODEGEN-RESULTS.md):
  * fib22       naive recursive fib(22) = 17711
  * loopsum50k  sum 1..50000 = 1250025000

Two measurement modes, both timed harness-side around one
``subprocess.run`` per sample with ``time.perf_counter_ns``
(warmups excluded, checksums verified on *every* run, including
warmups; a mismatch aborts the script):

  * Batched (PRIMARY compute rows): each binary loops the
    workload internally -- fib x200, loopsum x1000 (the same
    batch sizes as the Rust rows in bench/compare.py),
    accumulates a checksum and prints it once.  The reported
    per-workload time is wall/reps.  Startup (fork/exec, static
    vs dynamic linking), the single ``print`` and harness
    overhead are included in the wall time but amortised over
    the reps; raw wall samples are kept in the appendix so the
    startup contribution is inspectable.  Rust pins each call
    with ``std::hint::black_box`` so the optimiser cannot
    constant-fold fib(22) or hoist a loop-invariant call out
    of the batch loop; the Nova side needs no such pin: -O0 has
    no optimiser at all, and -O1 folds only literal arithmetic
    (never calls), so it cannot fold ``fib(22)`` /
    ``loopsum(50000)`` or hoist them either.
  * Single-shot (SECONDARY rows): the literal one-workload
    program (``print(fib(22))`` / one 1..50000 loop, one
    ``print``), timed per invocation.  At these sizes raw
    compute (tens to low-hundreds of microseconds) is *smaller* than
    fork/exec + loader + harness overhead (hundreds of
    microseconds), and the Nova ELF is static/interpreter-less
    while the Rust binary is a dynamically linked PIE paying
    dynamic-linker startup.  Single-shot rows therefore
    mostly compare startup profiles, NOT compute speed, and
    must not be quoted as compute ratios.

Samples for the binaries of a workload are interleaved
(the start position rotates each round through Nova -O0,
Nova -O1, Rust) so slow machine drift does not systematically
favour one side.

Other caveats that affect interpretation:
  * At opt-level 2 the Rust compiler may inline, vectorise or
    strength-reduce -- in particular the loopsum loop may be
    replaced by a closed form.  Checksums are verified, but
    the executed instruction stream need not be a literal
    scalar loop, and need not make the same calls.
  * The Nova codegen subset is i64-only (<= 6 params, SysV
    registers), types/effects are parsed and only the i64
    restriction is enforced -- no full type checking.  Its
    arithmetic is hardware arithmetic: no checked-overflow
    traps like the oracle (values here fit in i64, so no
    workload overflows; batched checksums also fit i64).
  * Nova batches are the single programs with the workload
    repeated in a ``main`` loop (for loopsum the loop body is
    extracted into a ``loopsum`` fn so it can be repeated).
    Per-rep overhead of that outer loop/call is negligible
    next to the workload itself.

Statistics: n >= 25 samples per benchmark (default 25),
warmup repetitions excluded.  p50/p95 use the nearest-rank
method: sort ascending, the p-th percentile is the value at
1-based rank ``ceil(p/100 * n)`` (no interpolation).  Every
raw wall sample (ns, sample order) is written to
CODEGEN-RESULTS.md.

Run:  python3 bench/compare_codegen.py [--samples N] [--warmup W]
      [--output PATH] [--no-write]
Default output: bench/CODEGEN-RESULTS.md next to this script.
Stdlib only, plus ``rustc`` on PATH (required) and
``tools/elf_check.py`` for the strict ELF profile check.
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
ELF_CHECK = NOVA_ROOT / "tools" / "elf_check.py"
sys.path.insert(0, str(SRC_DIR))

from codegen import compile_source  # noqa: E402

FIB_N = 22
LOOP_N = 50_000
EXPECTED_FIB = 17711  # fib(22), naive recursion, fib(0)=0 fib(1)=1
EXPECTED_SUM = LOOP_N * (LOOP_N + 1) // 2  # 1250025000

# Batch sizes: identical for both implementations, matching the
# Rust batch sizes used by bench/compare.py.
FIB_REPS = 200
LOOP_REPS = 1000
EXPECTED_FIB_BATCH = FIB_REPS * EXPECTED_FIB  # 3542200 (fits i64)
EXPECTED_LOOP_BATCH = LOOP_REPS * EXPECTED_SUM  # 1250025000000 (fits i64)
assert EXPECTED_FIB_BATCH < 2**63 and EXPECTED_LOOP_BATCH < 2**63

# --------------------------------------------------------------------------
# Workload sources
# --------------------------------------------------------------------------
NOVA_FIB_SRC = f"""\
fn fib(n: i64) -> i64 {{
    if n < 2 {{
        return n;
    }}
    return fib(n - 1) + fib(n - 2);
}}

fn main() {{
    print(fib({FIB_N}));
}}
"""

NOVA_LOOP_SRC = f"""\
fn main() {{
    let mut s: i64 = 0;
    let mut i: i64 = 1;
    while i <= {LOOP_N} {{
        s = s + i;
        i = i + 1;
    }}
    print(s);
}}
"""

NOVA_FIB_BATCH_SRC = f"""\
fn fib(n: i64) -> i64 {{
    if n < 2 {{
        return n;
    }}
    return fib(n - 1) + fib(n - 2);
}}

fn main() {{
    let mut acc: i64 = 0;
    let mut i: i64 = 0;
    while i < {FIB_REPS} {{
        acc = acc + fib({FIB_N});
        i = i + 1;
    }}
    print(acc);
}}
"""

# Note: the batch loopsum condition is parenthesised purely as a
# parser workaround (the checker parser's type-argument lookahead
# currently misparses an unparenthesised `while i <= n`); the AST
# and semantics are identical to the unparenthesised spelling.
NOVA_LOOP_BATCH_SRC = f"""\
fn loopsum(n: i64) -> i64 {{
    let mut s: i64 = 0;
    let mut i: i64 = 1;
    while (i <= n) {{
        s = s + i;
        i = i + 1;
    }}
    return s;
}}

fn main() {{
    let mut acc: i64 = 0;
    let mut i: i64 = 0;
    while i < {LOOP_REPS} {{
        acc = acc + loopsum({LOOP_N});
        i = i + 1;
    }}
    print(acc);
}}
"""

RUST_SRC_TEMPLATE = r"""
use std::hint::black_box;

fn fib(n: i64) -> i64 {
    if n < 2 { n } else { fib(n - 1) + fib(n - 2) }
}

fn loopsum(n: i64) -> i64 {
    let mut s: i64 = 0;
    let mut i: i64 = 1;
    while i <= n {
        s = s.wrapping_add(i);
        i += 1;
    }
    s
}

fn main() {
    let arg = std::env::args().nth(1).unwrap_or_default();
    match arg.as_str() {
        "fib" => {
            println!("{}", black_box(fib(black_box(22))));
        }
        "loop" => {
            println!("{}", black_box(loopsum(black_box(50000))));
        }
        "fibbatch" => {
            let mut acc: i64 = 0;
            for _ in 0..__FIB_REPS__ {
                acc = acc.wrapping_add(black_box(fib(black_box(22))));
            }
            println!("{}", black_box(acc));
        }
        "loopbatch" => {
            let mut acc: i64 = 0;
            for _ in 0..__LOOP_REPS__ {
                acc = acc.wrapping_add(black_box(loopsum(black_box(50000))));
            }
            println!("{}", black_box(acc));
        }
        _ => {
            eprintln!("unknown workload");
            std::process::exit(2);
        }
    }
}
"""

RUST_SRC = (
    RUST_SRC_TEMPLATE
    .replace("__FIB_REPS__", str(FIB_REPS))
    .replace("__LOOP_REPS__", str(LOOP_REPS))
)


# --------------------------------------------------------------------------
# Statistics helpers (nearest-rank percentiles, same method as
# bench/compare.py: no interpolation)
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


# --------------------------------------------------------------------------
# Building binaries
# --------------------------------------------------------------------------

def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def build_nova_binary(name: str, source: str, td: Path,
                      opt_level: int = 0) -> dict:
    """Compile `source` via src/codegen twice (determinism check),
    write+chmod the ELF, verify the strict ELF profile."""
    data = compile_source(source, opt_level=opt_level)
    data2 = compile_source(source, opt_level=opt_level)
    if data != data2:
        raise AssertionError(f"nova {name}: codegen output not deterministic")
    path = td / name
    path.write_bytes(data)
    path.chmod(0o755)
    proc = subprocess.run(
        [sys.executable, str(ELF_CHECK), "--strict", str(path)],
        capture_output=True, text=True, timeout=60)
    if proc.returncode != 0:
        raise RuntimeError(
            f"nova {name}: elf_check --strict failed rc={proc.returncode}: "
            f"{(proc.stdout or '') + (proc.stderr or '')}")
    return {
        "path": path,
        "size_bytes": len(data),
        "sha256": sha256_hex(data),
        "elf_check": (proc.stdout.strip().splitlines() or [""])[0],
        "deterministic": True,
    }


def build_rust_binary(td: Path) -> dict:
    rustc = shutil.which("rustc")
    if not rustc:
        raise RuntimeError("rustc not found on PATH (required for this bench)")
    version = subprocess.run(
        [rustc, "--version"], capture_output=True, text=True).stdout.strip()
    src_file = td / "bench_rust.rs"
    src_file.write_text(RUST_SRC, encoding="utf-8")
    binary = td / "bench_rust"
    cmd = [rustc, "-C", "opt-level=2", "-o", str(binary), str(src_file)]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    if proc.returncode != 0:
        raise RuntimeError(
            f"rustc build failed rc={proc.returncode}: "
            f"{(proc.stderr or proc.stdout)[-2000:]}")
    data = binary.read_bytes()
    return {
        "path": binary,
        "rustc": rustc,
        "rustc_version": version,
        "build_command": " ".join(cmd),
        "size_bytes": len(data),
        "sha256": sha256_hex(data),
    }


# --------------------------------------------------------------------------
# Timing: interleaved paired sampling, checksum verified every run
# --------------------------------------------------------------------------

def run_once(argv: list[str], expected_stdout: bytes, label: str) -> int:
    """One timed invocation; returns wall ns. Verifies rc/stdout
    after the timer stops."""
    t0 = time.perf_counter_ns()
    proc = subprocess.run(argv, capture_output=True, timeout=120)
    elapsed_ns = time.perf_counter_ns() - t0
    if proc.returncode != 0 or proc.stdout != expected_stdout:
        raise AssertionError(
            f"{label}: rc={proc.returncode} stdout={proc.stdout!r} "
            f"stderr={proc.stderr[:500]!r} (expected stdout "
            f"{expected_stdout!r}) -- checksum mismatch")
    return int(elapsed_ns)


def time_pair(jobs: dict, samples: int, warmup: int) -> dict:
    """jobs: label -> (argv, expected_stdout). Returns label ->
    raw wall samples (ns, sample order). Warmups are verified
    but excluded; sampling interleaves the jobs by rotating the
    start position each round (with two jobs this is the original
    Nova-first/Rust-first alternation)."""
    labels = list(jobs)
    if len(labels) < 2:
        raise ValueError("time_pair expects at least two jobs")
    for _ in range(warmup):
        for label in labels:
            argv, expected = jobs[label]
            run_once(argv, expected, label)
    wall: dict[str, list[int]] = {label: [] for label in labels}
    for i in range(samples):
        offset = i % len(labels)
        order = labels[offset:] + labels[:offset]
        for label in order:
            argv, expected = jobs[label]
            wall[label].append(run_once(argv, expected, label))
    return wall


# --------------------------------------------------------------------------
# Machine info (same fields as bench/compare.py)
# --------------------------------------------------------------------------

def machine_info(rust_info: dict) -> dict:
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
        "rustc_version": rust_info.get("rustc_version"),
        "rust_build_command": rust_info.get("build_command"),
    }


# --------------------------------------------------------------------------
# CODEGEN-RESULTS.md rendering
# --------------------------------------------------------------------------

CAVEATS = """\
## Caveats -- read before quoting any number

- **"Nova codegen" (-O0 rows) is a naive subset code generator**
  (`src/codegen`, general `MachineProgram` path), not a production
  Nova compiler and not the S0 seed compiler (see "Status (honest)"
  in `../README.md`). It emits real x86-64 machine code as a direct
  static ELF, but by design: locals/params in `[rbp - slot]` stack
  slots, `push`/`pop` spill around every binary right-hand side,
  results through RAX/RCX, runtime itoa for `print`, **no register
  allocation, no inlining, no optimisation of any kind** (that is
  the -O0 shape; -O1/-O2 rows below differ as described). Comparing
  it against Rust `-O2` compares an unoptimising codegen against an
  optimising compiler; the gap measures current codegen maturity,
  not Nova language performance. No claim of the form "Nova is
  faster/slower than Rust" in general is supported by this file.
- **"Nova codegen -O1" rows** are the same compiler at
  `opt_level=1`: literal constant folding plus binary-op peepholes
  (immediate/simple RHS without the `push`/`pop` spill, overflow
  trap checks preserved; see `../src/codegen/OPTIMIZATIONS.md`).
  Still no register allocation, inlining, loop transforms, or
  closed-form strength reduction, so the -O1 vs Rust gap remains
  a maturity comparison, not a language property.
- **"Nova codegen -O2" rows** are the same compiler at
  `opt_level=2`: -O1 plus conservative loop-local register
  allocation (`src/codegen/regalloc.py`). Only whole functions in
  a straight-line/`while` whitelist over explicitly `i64`/`Bool`
  annotated `let`s (direct scalar-signature calls and scalar
  `print` allowed) may keep at most three bindings in callee-saved
  RBX/R12/R13 for their whole lexical interval (saved/restored in
  each allocating function's prologue/epilogue; no spill at calls
  is needed because callees preserve callee-saved registers and no
  other emitted path touches them). Everything else -- `if`/`for`/
  `match`, composites, address-of, `scope`, unannotated lets, more
  than three live hot bindings -- falls back to stack slots,
  byte-identical to -O1 for that function. No inlining, loop
  transforms or strength reduction, so the -O2 vs Rust gap remains
  a maturity comparison, not a language property. Differential
  tests (-O2 vs -O0/-O1 stdout+exit, traps included) live in
  `TestOptLevel2Run` (`src/codegen/tests/test_codegen.py`).
- The codegen accepts only an i64 subset (functions of <= 6 i64
  params, `let`/`assign`/`while`/`break`/`continue`/`return`,
  i64 arithmetic/comparisons/`&&`/`||`, direct calls, recursion).
  Types/effects are parsed; only the i64 restriction is enforced
  (no full type checking). Its arithmetic is checked like the
  oracle: overflow, division/modulo by zero and `INT64_MIN / -1`
  trap with exit code 101 at every opt level. No workload here
  overflows i64 (batched checksums also fit i64), so checksums
  are unaffected either way.
- **Primary rows are batched** (fib x200, loopsum x1000 per
  invocation, checksum printed once; per-workload time =
  harness wall / reps). Startup, dynamic-vs-static linking and
  the single `print` are included in each wall sample but
  amortised over the reps; raw wall samples are in the appendix.
  Rust uses `black_box` per call so `-O2` cannot constant-fold
  fib(22) or hoist loop-invariant calls out of the batch; the
  Nova side needs no pin (-O0 has no optimiser; -O1/-O2 fold only
  literal arithmetic, never calls, and -O2 does no hoisting).
- **Single-shot rows are startup-dominated.** One fib(22) or one
  50k loop is tens to low-hundreds of microseconds of compute vs hundreds of
  microseconds of fork/exec + loader + Python-harness overhead,
  and the Nova ELF is static/interpreter-less (~0.5 KB) while
  the Rust binary is a dynamically linked PIE (~0.4 MB) paying
  dynamic-linker startup. Single-shot p50 ratios are therefore
  startup comparisons, not compute ratios -- do not quote them
  as such.
- At opt-level 2 Rust may inline/vectorise/strength-reduce; the
  loopsum loop in particular may become a closed form.
  Checksums/stdout are verified on every run, but the executed
  instruction stream need not be a literal scalar loop.
- Timings are single-machine, single-run microbenchmarks: no CPU
  pinning, no governor/frequency control, no isolation from
  other load (samples are interleaved between the binaries
  to blunt drift). Treat small differences as noise. Ratios in
  prose are descriptive ratios of the medians in the table on
  this machine only.
- PERF-RUN budget class for the compute (batched per-workload)
  rows; the spec publishes no numeric ceilings for that ID, so
  no pass/fail verdict against a ceiling is claimed.
"""


def render_results(data: dict) -> str:
    mi = data["machine"]
    lines: list[str] = []
    lines.append("# Nova codegen (src/codegen ELF) vs Rust -O2 -- raw results")
    lines.append("")
    lines.append(f"Generated by `python3 bench/compare_codegen.py` on {mi['date_utc']} "
                 f"(samples per benchmark: n={data['samples']}, warmup excluded: "
                 f"{data['warmup']}). PERF-RUN: batched compute rows.")
    lines.append("")
    lines.append(CAVEATS.rstrip())
    lines.append("")
    lines.append("## Machine")
    lines.append("")
    lines.append("| field | value |")
    lines.append("|---|---|")
    for key in ("hostname", "os", "arch", "cpu_model", "logical_cpus",
                "mem_total", "loadavg_1_5_15_when_rendered", "python_version",
                "python_implementation", "python_executable",
                "rustc_version", "rust_build_command"):
        if key in mi and mi[key]:
            lines.append(f"| {key} | {mi[key]} |")
    lines.append("")
    lines.append("## Binaries")
    lines.append("")
    lines.append("Nova binaries: compiled via `src/codegen` (`compile_source`), "
                 "recompiled once to verify byte-identical output, and checked "
                 "with `tools/elf_check.py --strict` (all passed).")
    lines.append("")
    lines.append("| binary | size_bytes | sha256 |")
    lines.append("|---|---:|---|")
    for name, info in data["nova_binaries"].items():
        lines.append(f"| nova-{name} | {info['size_bytes']} | `{info['sha256']}` |")
    r = data["rust_binary"]
    lines.append(f"| rust -O2 (`{r['build_command']}`) | {r['size_bytes']} | `{r['sha256']}` |")
    lines.append("")
    for name, info in data["nova_binaries"].items():
        lines.append(f"- nova-{name}: deterministic recompile = identical bytes; "
                     f"`elf_check --strict`: `{info['elf_check']}`")
    lines.append("- Rust binary is a dynamically linked PIE (rustc default); "
                 "it intentionally does NOT pass the Nova direct-ELF strict "
                 "profile -- that profile applies only to the Nova artifacts.")
    lines.append("")
    lines.append("## Workloads")
    lines.append("")
    lines.append(f"fib({FIB_N}) = {EXPECTED_FIB}; sum 1..{LOOP_N} = {EXPECTED_SUM}. "
                 f"Batched checksums: fib x{FIB_REPS} = {EXPECTED_FIB_BATCH}; "
                 f"loopsum x{LOOP_REPS} = {EXPECTED_LOOP_BATCH}. "
                 "Stdout (incl. trailing newline) and exit code 0 verified "
                 "on every warmup and every sample; any mismatch aborts the run.")
    lines.append("")
    lines.append("Nova single-shot sources (exactly as compiled):")
    lines.append("")
    lines.append("```nova")
    lines.append(NOVA_FIB_SRC.rstrip())
    lines.append("```")
    lines.append("")
    lines.append("```nova")
    lines.append(NOVA_LOOP_SRC.rstrip())
    lines.append("```")
    lines.append("")
    lines.append("Nova batched sources (exactly as compiled; workload repeated "
                 "in a `main` accumulation loop, loopsum extracted into a fn):")
    lines.append("")
    lines.append("```nova")
    lines.append(NOVA_FIB_BATCH_SRC.rstrip())
    lines.append("```")
    lines.append("")
    lines.append("```nova")
    lines.append(NOVA_LOOP_BATCH_SRC.rstrip())
    lines.append("```")
    lines.append("")
    lines.append("Rust source (exactly as compiled, `rustc -C opt-level=2`):")
    lines.append("")
    lines.append("```rust")
    lines.append(RUST_SRC.strip())
    lines.append("```")
    lines.append("")
    lines.append("## Methodology")
    lines.append("")
    lines.append("- Both binaries are timed identically, harness-side, with "
                 "`time.perf_counter_ns` around `subprocess.run` per sample "
                 "(fork/exec + loader + compute + one `print` + exit + Python "
                 "harness overhead included; stdout captured via pipe).")
    lines.append(f"- Batched: one invocation runs fib x{FIB_REPS} or "
                 f"loopsum x{LOOP_REPS} internally and prints the checksum "
                 "once; table value = wall/reps. Raw wall samples are in the "
                 "appendix, so the amortised startup share is inspectable.")
    lines.append("- Single-shot: one invocation = one workload + one print; "
                 "see Caveats (startup-dominated).")
    lines.append("- The binaries of a workload are interleaved round by "
                 "round (start position rotates each round); warmups "
                 "(verified, untimed) run before sampling.")
    lines.append("- Percentiles: nearest-rank (sorted ascending; rank "
                 "`ceil(p/100 * n)`, 1-based; no interpolation).")
    lines.append("")
    lines.append("## Results -- batched compute (PERF-RUN, primary)")
    lines.append("")
    lines.append("| benchmark | n | p50_ms | p95_ms | min_ms | max_ms | mean_ms |")
    lines.append("|---|---:|---:|---:|---:|---:|---:|")
    for wl in ("fib22", "loopsum50k"):
        b = data["batch"][wl]
        lines.append(fmt_table_row(f"{wl} x{b['reps']} - Nova codegen -O0 (naive ELF, per-workload)",
                                   b["nova_perrep"]))
        lines.append(fmt_table_row(f"{wl} x{b['reps']} - Nova codegen -O1 (fold+peephole, per-workload)",
                                   b["nova_o1_perrep"]))
        lines.append(fmt_table_row(f"{wl} x{b['reps']} - Nova codegen -O2 (fold+peephole+loop-regalloc, per-workload)",
                                   b["nova_o2_perrep"]))
        lines.append(fmt_table_row(f"{wl} x{b['reps']} - Rust -O2 (per-workload, batch-averaged)",
                                   b["rust_perrep"]))
    lines.append("")
    for wl in ("fib22", "loopsum50k"):
        b = data["batch"][wl]
        ratio = b["nova_perrep"]["p50_ns"] / b["rust_perrep"]["p50_ns"]
        lines.append(f"- {wl} batched: Nova codegen -O0 p50 was {ratio:.2f}x the Rust -O2 "
                     "p50 per workload on this machine (descriptive median ratio "
                     "for this naive unoptimised codegen vs `rustc -O2`; not a "
                     "statement about the Nova language or any future compiler).")
        o1_ratio = b["nova_o1_perrep"]["p50_ns"] / b["rust_perrep"]["p50_ns"]
        o1_gain = b["nova_perrep"]["p50_ns"] / b["nova_o1_perrep"]["p50_ns"]
        lines.append(f"- {wl} batched: Nova codegen -O1 p50 was {o1_ratio:.2f}x the Rust -O2 "
                     f"p50 per workload and {o1_gain:.2f}x faster (p50 ratio) than its "
                     "own -O0 in the same interleaved run (descriptive medians on "
                     "this machine; -O1 is constant folding + spill peepholes only).")
        o2_ratio = b["nova_o2_perrep"]["p50_ns"] / b["rust_perrep"]["p50_ns"]
        o2_gain_o0 = b["nova_perrep"]["p50_ns"] / b["nova_o2_perrep"]["p50_ns"]
        o2_gain_o1 = b["nova_o1_perrep"]["p50_ns"] / b["nova_o2_perrep"]["p50_ns"]
        lines.append(f"- {wl} batched: Nova codegen -O2 p50 was {o2_ratio:.2f}x the Rust -O2 "
                     f"p50 per workload, {o2_gain_o0:.2f}x faster (p50 ratio) than its "
                     f"own -O0 and {o2_gain_o1:.2f}x faster (p50 ratio) than its own -O1 "
                     "in the same interleaved run (descriptive medians on this "
                     "machine; -O2 adds conservative loop-local register allocation "
                     "in callee-saved RBX/R12/R13 only -- see Caveats).")
    lines.append("")
    lines.append("Batched invocation wall (for startup inspection; = per-workload x reps):")
    lines.append("")
    lines.append("| benchmark | n | p50_ms | p95_ms | min_ms | max_ms | mean_ms |")
    lines.append("|---|---:|---:|---:|---:|---:|---:|")
    for wl in ("fib22", "loopsum50k"):
        b = data["batch"][wl]
        lines.append(fmt_table_row(f"{wl} batch wall - Nova codegen -O0", b["nova_wall"]))
        lines.append(fmt_table_row(f"{wl} batch wall - Nova codegen -O1", b["nova_o1_wall"]))
        lines.append(fmt_table_row(f"{wl} batch wall - Nova codegen -O2", b["nova_o2_wall"]))
        lines.append(fmt_table_row(f"{wl} batch wall - Rust -O2", b["rust_wall"]))
    lines.append("")
    lines.append("## Results -- single-shot wall (secondary, startup-dominated)")
    lines.append("")
    lines.append("| benchmark | n | p50_ms | p95_ms | min_ms | max_ms | mean_ms |")
    lines.append("|---|---:|---:|---:|---:|---:|---:|")
    for wl in ("fib22", "loopsum50k"):
        s = data["single"][wl]
        lines.append(fmt_table_row(f"{wl} single-shot - Nova codegen -O0 ELF", s["nova"]))
        lines.append(fmt_table_row(f"{wl} single-shot - Nova codegen -O1 ELF", s["nova_o1"]))
        lines.append(fmt_table_row(f"{wl} single-shot - Nova codegen -O2 ELF", s["nova_o2"]))
        lines.append(fmt_table_row(f"{wl} single-shot - Rust -O2", s["rust"]))
    lines.append("")
    lines.append("- Read the Caveats: these rows are dominated by fork/exec + "
                 "loader/harness overhead (static Nova ELF vs dynamically "
                 "linked Rust PIE), especially for loopsum. They are not "
                 "compute-speed ratios.")
    lines.append("")
    lines.append("## Raw samples (ns, in sample order)")
    lines.append("")
    lines.append("Batched per-workload values are exactly wall/reps for each "
                 "sample in the same order; batched wall samples are listed "
                 "so the raw measurements need no reconstruction.")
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

    for wl in ("fib22", "loopsum50k"):
        b = data["batch"][wl]
        raw_block(f"{wl} batch - Nova codegen -O0 wall",
                  b["nova_wall"]["samples_ns"], f"reps_per_invocation={b['reps']}")
        raw_block(f"{wl} batch - Nova codegen -O0 per-workload (wall/reps)",
                  b["nova_perrep"]["samples_ns"])
        raw_block(f"{wl} batch - Nova codegen -O1 wall",
                  b["nova_o1_wall"]["samples_ns"], f"reps_per_invocation={b['reps']}")
        raw_block(f"{wl} batch - Nova codegen -O1 per-workload (wall/reps)",
                  b["nova_o1_perrep"]["samples_ns"])
        raw_block(f"{wl} batch - Nova codegen -O2 wall",
                  b["nova_o2_wall"]["samples_ns"], f"reps_per_invocation={b['reps']}")
        raw_block(f"{wl} batch - Nova codegen -O2 per-workload (wall/reps)",
                  b["nova_o2_perrep"]["samples_ns"])
        raw_block(f"{wl} batch - Rust -O2 wall",
                  b["rust_wall"]["samples_ns"], f"reps_per_invocation={b['reps']}")
        raw_block(f"{wl} batch - Rust -O2 per-workload (wall/reps)",
                  b["rust_perrep"]["samples_ns"])
    for wl in ("fib22", "loopsum50k"):
        s = data["single"][wl]
        raw_block(f"{wl} single-shot - Nova codegen -O0 wall", s["nova"]["samples_ns"])
        raw_block(f"{wl} single-shot - Nova codegen -O1 wall", s["nova_o1"]["samples_ns"])
        raw_block(f"{wl} single-shot - Nova codegen -O2 wall", s["nova_o2"]["samples_ns"])
        raw_block(f"{wl} single-shot - Rust -O2 wall", s["rust"]["samples_ns"])

    lines.append("## Reproduce")
    lines.append("")
    lines.append("```sh")
    lines.append("python3 bench/compare_codegen.py            # defaults: n=25, warmup=3, writes bench/CODEGEN-RESULTS.md")
    lines.append("python3 bench/compare_codegen.py --samples 50 --warmup 5")
    lines.append("```")
    lines.append("")
    lines.append("Requires `rustc` on PATH and `tools/elf_check.py`; the Nova "
                 "side needs only the stdlib (`PYTHONPATH` is set by the "
                 "script itself). Binaries are built in a temporary "
                 "directory and removed afterwards; only this file is written.")
    lines.append("")
    return "\n".join(lines)


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Nova src/codegen ELF vs Rust -O2 microbenchmarks")
    ap.add_argument("--samples", type=int, default=25,
                    help="samples per benchmark (default 25, minimum 25)")
    ap.add_argument("--warmup", type=int, default=3,
                    help="warmup repetitions excluded from stats (default 3)")
    ap.add_argument("--output", type=Path, default=BENCH_DIR / "CODEGEN-RESULTS.md",
                    help="path for CODEGEN-RESULTS.md (default: bench/CODEGEN-RESULTS.md)")
    ap.add_argument("--no-write", action="store_true",
                    help="print the table to stdout but do not write CODEGEN-RESULTS.md")
    args = ap.parse_args(argv)
    if args.samples < 25:
        ap.error("--samples must be >= 25")
    if args.warmup < 0:
        ap.error("--warmup must be >= 0")

    with tempfile.TemporaryDirectory(prefix="nova-bench-codegen-") as td:
        tmp = Path(td)
        nova_info = {
            "fib22": build_nova_binary("nova_fib22", NOVA_FIB_SRC, tmp),
            "loopsum50k": build_nova_binary("nova_loopsum50k", NOVA_LOOP_SRC, tmp),
            "fib22_batch": build_nova_binary("nova_fib22_batch", NOVA_FIB_BATCH_SRC, tmp),
            "loopsum50k_batch": build_nova_binary("nova_loopsum50k_batch", NOVA_LOOP_BATCH_SRC, tmp),
            "fib22_o1": build_nova_binary("nova_fib22_o1", NOVA_FIB_SRC, tmp, opt_level=1),
            "loopsum50k_o1": build_nova_binary("nova_loopsum50k_o1", NOVA_LOOP_SRC, tmp, opt_level=1),
            "fib22_batch_o1": build_nova_binary("nova_fib22_batch_o1", NOVA_FIB_BATCH_SRC, tmp, opt_level=1),
            "loopsum50k_batch_o1": build_nova_binary("nova_loopsum50k_batch_o1", NOVA_LOOP_BATCH_SRC, tmp, opt_level=1),
            "fib22_o2": build_nova_binary("nova_fib22_o2", NOVA_FIB_SRC, tmp, opt_level=2),
            "loopsum50k_o2": build_nova_binary("nova_loopsum50k_o2", NOVA_LOOP_SRC, tmp, opt_level=2),
            "fib22_batch_o2": build_nova_binary("nova_fib22_batch_o2", NOVA_FIB_BATCH_SRC, tmp, opt_level=2),
            "loopsum50k_batch_o2": build_nova_binary("nova_loopsum50k_batch_o2", NOVA_LOOP_BATCH_SRC, tmp, opt_level=2),
        }
        rust_info = build_rust_binary(tmp)
        rust_bin = str(rust_info["path"])

        batch: dict = {}
        single: dict = {}

        # Batched (primary): fib x200 / loopsum x1000 per invocation.
        for wl, nova_key, mode, reps, expected in (
            ("fib22", "fib22_batch", "fibbatch", FIB_REPS, EXPECTED_FIB_BATCH),
            ("loopsum50k", "loopsum50k_batch", "loopbatch", LOOP_REPS, EXPECTED_LOOP_BATCH),
        ):
            jobs = {
                "nova": ([str(nova_info[nova_key]["path"])],
                         f"{expected}\n".encode()),
                "nova_o1": ([str(nova_info[nova_key + "_o1"]["path"])],
                            f"{expected}\n".encode()),
                "nova_o2": ([str(nova_info[nova_key + "_o2"]["path"])],
                            f"{expected}\n".encode()),
                "rust": ([rust_bin, mode], f"{expected}\n".encode()),
            }
            wall = time_pair(jobs, args.samples, args.warmup)
            batch[wl] = {
                "reps": reps,
                "nova_wall": summarize(wall["nova"]),
                "nova_perrep": summarize([w / reps for w in wall["nova"]]),
                "nova_o1_wall": summarize(wall["nova_o1"]),
                "nova_o1_perrep": summarize([w / reps for w in wall["nova_o1"]]),
                "nova_o2_wall": summarize(wall["nova_o2"]),
                "nova_o2_perrep": summarize([w / reps for w in wall["nova_o2"]]),
                "rust_wall": summarize(wall["rust"]),
                "rust_perrep": summarize([w / reps for w in wall["rust"]]),
            }

        # Single-shot (secondary, startup-dominated).
        for wl, nova_key, mode, expected in (
            ("fib22", "fib22", "fib", EXPECTED_FIB),
            ("loopsum50k", "loopsum50k", "loop", EXPECTED_SUM),
        ):
            jobs = {
                "nova": ([str(nova_info[nova_key]["path"])],
                         f"{expected}\n".encode()),
                "nova_o1": ([str(nova_info[nova_key + "_o1"]["path"])],
                            f"{expected}\n".encode()),
                "nova_o2": ([str(nova_info[nova_key + "_o2"]["path"])],
                            f"{expected}\n".encode()),
                "rust": ([rust_bin, mode], f"{expected}\n".encode()),
            }
            wall = time_pair(jobs, args.samples, args.warmup)
            single[wl] = {
                "nova": summarize(wall["nova"]),
                "nova_o1": summarize(wall["nova_o1"]),
                "nova_o2": summarize(wall["nova_o2"]),
                "rust": summarize(wall["rust"]),
            }

    data = {
        "samples": args.samples,
        "warmup": args.warmup,
        "machine": machine_info(rust_info),
        "nova_binaries": {
            k: {kk: vv for kk, vv in v.items() if kk != "path"}
            for k, v in nova_info.items()
        },
        "rust_binary": {k: v for k, v in rust_info.items() if k != "path"},
        "batch": batch,
        "single": single,
    }
    results_md = render_results(data)

    print("Nova codegen (naive src/codegen ELF; -O0 = no optimisation, "
          "-O1 = literal folding + spill peepholes, -O2 = -O1 + "
          "conservative loop-local register allocation) vs Rust -O2 "
          "(rustc -C opt-level=2). Batched per-workload rows are primary; "
          "single-shot rows are startup-dominated. No general "
          "'Nova is faster/slower' claim is made or supported -- see "
          "bench/CODEGEN-RESULTS.md caveats.")
    print("")
    print("Batched per-workload (PERF-RUN primary):")
    print("| benchmark | n | p50_ms | p95_ms | min_ms | max_ms | mean_ms |")
    print("|---|---:|---:|---:|---:|---:|---:|")
    for wl in ("fib22", "loopsum50k"):
        b = batch[wl]
        print(fmt_table_row(f"{wl} x{b['reps']} - Nova codegen -O0", b["nova_perrep"]))
        print(fmt_table_row(f"{wl} x{b['reps']} - Nova codegen -O1", b["nova_o1_perrep"]))
        print(fmt_table_row(f"{wl} x{b['reps']} - Nova codegen -O2", b["nova_o2_perrep"]))
        print(fmt_table_row(f"{wl} x{b['reps']} - Rust -O2 (batch-averaged)", b["rust_perrep"]))
    print("")
    print("Single-shot wall (secondary, startup-dominated):")
    print("| benchmark | n | p50_ms | p95_ms | min_ms | max_ms | mean_ms |")
    print("|---|---:|---:|---:|---:|---:|---:|")
    for wl in ("fib22", "loopsum50k"):
        print(fmt_table_row(f"{wl} single - Nova codegen -O0", single[wl]["nova"]))
        print(fmt_table_row(f"{wl} single - Nova codegen -O1", single[wl]["nova_o1"]))
        print(fmt_table_row(f"{wl} single - Nova codegen -O2", single[wl]["nova_o2"]))
        print(fmt_table_row(f"{wl} single - Rust -O2", single[wl]["rust"]))

    if not args.no_write:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(results_md, encoding="utf-8")
        print(f"wrote {args.output}", file=sys.stderr)
    else:
        print(f"(CODEGEN-RESULTS.md not written; --output would be {args.output})",
              file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

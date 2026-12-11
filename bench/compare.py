#!/usr/bin/env python3
"""Honest microbenchmarks: Nova oracle vs CPython vs compiled Rust.

What is being measured (read this before quoting any number)
------------------------------------------------------------
(a) "Nova oracle" is the Python tree-walk interpreter in ``src/oracle``
    executing a small Nova subset.  It is a semantics reference skeleton,
    NOT a Nova compiler, and its output is not compiled Nova code.
    There is no production Nova compiler in this repository (see the
    "Status (honest)" section of ../README.md), so NOTHING in this
    script measures compiled Nova, and no result here may be stated
    as "Nova is faster than ..." anything.
(b) "Python" is CPython executing algorithmically equivalent functions
    defined in this file.
(c) "Rust" is an equivalent Rust program compiled with Cargo in the
    release profile pinned to ``opt-level = 2`` (rustc's ``-O2`` class;
    Cargo's own release default is 3, so the pin is explicit).  Rust is a
    compiled-language reference point only; it is not Nova.

ELF hello startup is measured on the binary emitted by
``../tools/elf_emitter.py`` -- a tiny hand-assembled, static,
interpreter-less x86-64 syscall stub -- NOT on any Nova-compiled
program.  It shows the fork/exec-to-exit cost floor of a 218-byte
static ELF on this machine, nothing about a future Nova runtime.

Workloads (identical logical work and identical expected results in
all three implementations; sources are printed in RESULTS.md):
  * fib22      naive recursive fib(22) = 17711
  * loopsum50k iterative sum 1..50000 = 1250025000
  * strconcat  ``s = s + "x"`` repeated 10000 times, final length 10000

Timing methodology (differences are intentional and documented):
  * Oracle and Python run in-process.  One sample = one logical
    workload, timed with ``time.perf_counter_ns``.  For the oracle the
    source is parsed ONCE up front (like CPython bytecode already
    existing) and each sample times a fresh ``Interpreter`` load + run
    under ``FakeWorld`` (print captured in memory, no stdout I/O) with
    the oracle's default fuel ``max_steps=1_000_000``; all workloads
    finish well under that fuel.  Verification of results happens
    after the timer stops.
  * Rust cannot be called in-process, so its binary times a fixed
    internal batch with ``std::time::Instant`` and prints the batch
    elapsed time; the reported per-workload time is batch/reps.
    Process startup is therefore excluded from the Rust compute
    numbers (and is separately visible in the raw subprocess wall
    times recorded alongside).  Batch sizes are printed in RESULTS.md.
  * ELF hello startup is timed from the harness side around
    ``subprocess.run`` per sample, so it includes fork/exec and the
    Python harness's own subprocess overhead.  ``/bin/true`` is timed
    the same way as a labelled non-Nova reference (it is dynamically
    linked, so it pays dynamic-linker startup the static ELF does not;
    it is a reference point, not a lower bound).
  * String-growth strategies differ by implementation: Rust
    ``String + &str`` consumes the left string and may reuse its
    allocation (amortized growth), while CPython ``str + str``
    allocates a result string (the oracle delegates to CPython ``+``
    on operands also held by interpreter bindings).  The strconcat
    rows are therefore source-level-equivalent operations whose
    allocation behaviour is not identical -- they conflate execution
    speed with each stdlib's growth strategy.
  * At opt-level 2 the Rust compiler may vectorize or otherwise
    strength-reduce the loop-sum; the returned checksum is verified,
    but the executed instruction stream need not be a scalar loop.

Statistics: n >= 15 samples per benchmark (default 25), warmups
excluded.  p50/p95 use the nearest-rank method: sort ascending, the
p-th percentile is the value at 1-based rank ``ceil(p/100 * n)`` (no
interpolation).  Every raw sample is written to RESULTS.md.

Run:  python3 bench/compare.py [--samples N] [--warmup W]
      [--skip-rust] [--skip-elf] [--output PATH]
Default output: bench/RESULTS.md next to this script.  Stdlib only;
Cargo/Rust are used only if found on PATH.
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
ELF_EMITTER = NOVA_ROOT / "tools" / "elf_emitter.py"
sys.path.insert(0, str(SRC_DIR))

FIB_N = 22
LOOP_N = 50_000
STR_N = 10_000
EXPECTED_FIB = 17711  # fib(22), naive recursion
EXPECTED_SUM = LOOP_N * (LOOP_N + 1) // 2  # 1250025000
EXPECTED_STR_LEN = STR_N

# --------------------------------------------------------------------------
# Workload sources (Nova oracle subset; types/effects parsed & discarded)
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

NOVA_STR_SRC = f"""\
fn main() {{
    let mut s = "";
    let mut i: i64 = 0;
    while i < {STR_N} {{
        s = s + "x";
        i = i + 1;
    }}
    print(s);
}}
"""

# --------------------------------------------------------------------------
# Equivalent Python workloads (same algorithms/results; oracle checks
# each i64 op for overflow, CPython does not -- no workload overflows i64)
# --------------------------------------------------------------------------

def py_fib(n: int) -> int:
    if n < 2:
        return n
    return py_fib(n - 1) + py_fib(n - 2)


def py_loopsum(n: int) -> int:
    s = 0
    i = 1
    while i <= n:
        s = s + i
        i = i + 1
    return s


def py_strconcat(n: int) -> str:
    s = ""
    i = 0
    while i < n:
        s = s + "x"
        i = i + 1
    return s


# --------------------------------------------------------------------------
# Equivalent Rust workload source (built in a temp Cargo project by
# run_rust_benchmarks; release profile pinned to opt-level 2).
# Batches: single Rust workloads take microseconds, below reliable
# single-shot resolution, so each invocation times REPS executions
# internally; per-workload time = batch_elapsed / REPS.
# --------------------------------------------------------------------------
RUST_FIB_REPS = 200
RUST_LOOP_REPS = 1000
RUST_STR_REPS = 400

RUST_SRC = r"""
use std::hint::black_box;

fn fib(n: i64) -> i64 {
    if n < 2 { n } else { fib(n - 1) + fib(n - 2) }
}

fn loopsum(n: i64) -> i64 {
    let mut s: i64 = 0;
    let mut i: i64 = 1;
    while i <= n {
        s = s.wrapping_add(i); // values fit i64; wrapping only avoids debug-overflow checks in the harness itself
        i += 1;
    }
    s
}

fn strconcat(n: i64) -> String {
    let mut s = String::new();
    let mut i: i64 = 0;
    while i < n {
        s = s + "x";
        i += 1;
    }
    s
}

fn run_fib(reps: u64) -> (i64, u128) {
    let start = std::time::Instant::now();
    let mut acc: i64 = 0;
    for _ in 0..reps {
        acc = acc.wrapping_add(black_box(fib(black_box(22))));
    }
    let elapsed = start.elapsed().as_nanos();
    (black_box(acc), elapsed)
}

fn run_loop(reps: u64) -> (i64, u128) {
    let start = std::time::Instant::now();
    let mut acc: i64 = 0;
    for _ in 0..reps {
        acc = acc.wrapping_add(black_box(loopsum(black_box(50000))));
    }
    let elapsed = start.elapsed().as_nanos();
    (black_box(acc), elapsed)
}

fn run_str(reps: u64) -> (i64, u128) {
    let start = std::time::Instant::now();
    let mut acc: i64 = 0;
    for _ in 0..reps {
        let s = strconcat(black_box(10000));
        acc += s.len() as i64;
        black_box(&s);
    }
    let elapsed = start.elapsed().as_nanos();
    (black_box(acc), elapsed)
}

fn main() {
    let arg = std::env::args().nth(1).unwrap_or_default();
    match arg.as_str() {
        "fib" => {
            let (acc, ns) = run_fib(200);
            println!("RESULT workload=fib reps=200 checksum={} elapsed_ns={}", acc, ns);
        }
        "loop" => {
            let (acc, ns) = run_loop(1000);
            println!("RESULT workload=loop reps=1000 checksum={} elapsed_ns={}", acc, ns);
        }
        "str" => {
            let (acc, ns) = run_str(400);
            println!("RESULT workload=str reps=400 checksum={} elapsed_ns={}", acc, ns);
        }
        _ => {
            eprintln!("unknown workload");
            std::process::exit(2);
        }
    }
}
"""

RUST_CARGO_TOML = """\
[package]
name = "nova_bench_rust"
version = "0.1.0"
edition = "2021"

[profile.release]
opt-level = 2
"""


def wrap_i64(v: int) -> int:
    """Truncate to signed i64 (mirrors the Rust wrapping_add checksum)."""
    v &= (1 << 64) - 1
    return v - (1 << 64) if v >= (1 << 63) else v


# --------------------------------------------------------------------------
# Statistics helpers (nearest-rank percentiles, same method as
# tools/bench_harness.py: no interpolation)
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
# In-process timing (oracle + Python): one sample = one logical workload.
# Results are collected and verified AFTER each timer stop.
# --------------------------------------------------------------------------

def time_inprocess(fn, samples: int, warmup: int) -> tuple[list[float], list]:
    for _ in range(warmup):
        fn()
    times_ns: list[float] = []
    results: list = []
    for _ in range(samples):
        t0 = time.perf_counter_ns()
        result = fn()
        times_ns.append(float(time.perf_counter_ns() - t0))
        results.append(result)
    return times_ns, results


def run_oracle_benchmarks(samples: int, warmup: int) -> dict:
    from oracle import FakeWorld
    from oracle.interpreter import Interpreter
    from oracle.parser import parse

    cases = [
        ("fib22", NOVA_FIB_SRC, str(EXPECTED_FIB)),
        ("loopsum50k", NOVA_LOOP_SRC, str(EXPECTED_SUM)),
        (f"strconcat{STR_N}", NOVA_STR_SRC, "x" * STR_N),
    ]
    out: dict = {}
    for name, source, expected in cases:
        decls = parse(source)  # parsed once: parse cost excluded, see docstring

        steps_box: list[int] = []

        def one_run(decls=decls, steps_box=steps_box):
            interp = Interpreter(world=FakeWorld(), max_steps=1_000_000)
            interp.load(decls)
            interp.run_main()
            steps_box.append(interp.steps)
            return interp.world.lines

        times, results = time_inprocess(one_run, samples, warmup)
        for lines in results:
            if lines != [expected]:
                raise AssertionError(
                    f"oracle {name}: result mismatch "
                    f"(got {str(lines)[:80]!r}, expected {expected[:40]!r}...)")
        out[name] = {**summarize(times), "oracle_steps_sample": steps_box[0]}
    return out


def run_python_benchmarks(samples: int, warmup: int) -> dict:
    jobs = [
        ("fib22", lambda: py_fib(FIB_N), EXPECTED_FIB),
        ("loopsum50k", lambda: py_loopsum(LOOP_N), EXPECTED_SUM),
        (f"strconcat{STR_N}", lambda: py_strconcat(STR_N), "x" * STR_N),
    ]
    out: dict = {}
    for name, fn, expected in jobs:
        times, results = time_inprocess(fn, samples, warmup)
        for result in results:
            if result != expected:
                raise AssertionError(f"python {name}: result mismatch")
        out[name] = summarize(times)
    return out


# --------------------------------------------------------------------------
# Rust: build temp Cargo project (opt-level pinned to 2), then per sample
# run the binary once; it internally batches and reports elapsed_ns.
# --------------------------------------------------------------------------

def run_rust_benchmarks(samples: int, warmup: int) -> dict:
    cargo = shutil.which("cargo")
    rustc = shutil.which("rustc")
    info: dict = {
        "cargo": cargo, "rustc": rustc, "method": None,
        "cargo_version": None, "rustc_version": None, "build_command": None,
        "error": None,
    }
    if rustc:
        info["rustc_version"] = subprocess.run(
            [rustc, "--version"], capture_output=True, text=True).stdout.strip()
    if cargo:
        info["cargo_version"] = subprocess.run(
            [cargo, "--version"], capture_output=True, text=True).stdout.strip()

    expected = {
        "fib": wrap_i64(RUST_FIB_REPS * EXPECTED_FIB),
        "loop": wrap_i64(RUST_LOOP_REPS * EXPECTED_SUM),
        "str": RUST_STR_REPS * EXPECTED_STR_LEN,
    }
    reps_map = {"fib": RUST_FIB_REPS, "loop": RUST_LOOP_REPS, "str": RUST_STR_REPS}
    labels = {"fib": "fib22", "loop": "loopsum50k", "str": f"strconcat{STR_N}"}

    with tempfile.TemporaryDirectory(prefix="nova-bench-rust-") as td:
        tmp = Path(td)
        binary: Path | None = None
        try:
            if cargo:
                proj = tmp / "proj"
                (proj / "src").mkdir(parents=True)
                (proj / "Cargo.toml").write_text(RUST_CARGO_TOML, encoding="utf-8")
                (proj / "src" / "main.rs").write_text(RUST_SRC, encoding="utf-8")
                cmd = [cargo, "build", "--release", "--offline"]
                info["build_command"] = " ".join(cmd) + f"  (in temp dir; profile.release opt-level=2)"
                info["method"] = "cargo build --release --offline, [profile.release] opt-level = 2"
                proc = subprocess.run(cmd, cwd=proj, capture_output=True, text=True, timeout=600)
                if proc.returncode != 0:
                    raise RuntimeError(
                        f"cargo build failed rc={proc.returncode}: "
                        f"{(proc.stderr or proc.stdout)[-2000:]}")
                binary = proj / "target" / "release" / "nova_bench_rust"
            elif rustc:
                src_file = tmp / "main.rs"
                src_file.write_text(RUST_SRC, encoding="utf-8")
                binary = tmp / "nova_bench_rust"
                cmd = [rustc, "-C", "opt-level=2", "-o", str(binary), str(src_file)]
                info["build_command"] = " ".join(cmd)
                info["method"] = "rustc -C opt-level=2 (cargo not found)"
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
                if proc.returncode != 0:
                    raise RuntimeError(
                        f"rustc build failed rc={proc.returncode}: "
                        f"{(proc.stderr or proc.stdout)[-2000:]}")
            else:
                info["error"] = "neither cargo nor rustc found on PATH"
                return {"info": info, "results": {}}
            if binary is None or not binary.is_file():
                raise RuntimeError(f"expected binary not produced: {binary}")

            one_run: dict = {}
            for key in ("fib", "loop", "str"):
                def invoke(key=key):
                    proc = subprocess.run([str(binary), key],
                                          capture_output=True, text=True, timeout=120)
                    if proc.returncode != 0:
                        raise RuntimeError(f"rust {key} rc={proc.returncode}: {proc.stderr[-500:]}")
                    fields = {}
                    for token in proc.stdout.strip().split():
                        if "=" in token:
                            k, v = token.split("=", 1)
                            fields[k] = v
                    if fields.get("workload") != key:
                        raise RuntimeError(f"rust {key}: unexpected output {proc.stdout!r}")
                    return int(fields["checksum"]), int(fields["elapsed_ns"])

                for _ in range(warmup):
                    checksum, _ = invoke()
                    if checksum != expected[key]:
                        raise AssertionError(f"rust {key} warmup checksum mismatch")
                per_rep_ns: list[float] = []
                batch_ns: list[float] = []
                wall_ns: list[float] = []
                for _ in range(samples):
                    w0 = time.perf_counter_ns()
                    checksum, elapsed_ns = invoke()
                    wall_ns.append(float(time.perf_counter_ns() - w0))
                    if checksum != expected[key]:
                        raise AssertionError(
                            f"rust {key}: checksum mismatch "
                            f"(got {checksum}, expected {expected[key]})")
                    batch_ns.append(float(elapsed_ns))
                    per_rep_ns.append(elapsed_ns / reps_map[key])
                stats = summarize(per_rep_ns)
                stats.update({
                    "reps_per_invocation": reps_map[key],
                    "batch_elapsed_ns_samples": batch_ns,
                    "subprocess_wall_ns_samples": wall_ns,
                    "subprocess_wall_p50_ns": nearest_rank(wall_ns, 50.0),
                })
                one_run[labels[key]] = stats
            return {"info": info, "results": one_run}
        except Exception as exc:  # recorded in RESULTS.md, not hidden
            info["error"] = f"{type(exc).__name__}: {exc}"
            return {"info": info, "results": {}}


# --------------------------------------------------------------------------
# ELF hello startup: emit with tools/elf_emitter.py, time exec-to-exit.
# --------------------------------------------------------------------------

def run_elf_benchmarks(samples: int, warmup: int) -> dict:
    out: dict = {}
    with tempfile.TemporaryDirectory(prefix="nova-bench-elf-") as td:
        elf = Path(td) / "hello"
        proc = subprocess.run(
            [sys.executable, str(ELF_EMITTER), "-o", str(elf)],
            capture_output=True, text=True, timeout=60)
        if proc.returncode != 0:
            raise RuntimeError(f"elf_emitter failed rc={proc.returncode}: {proc.stderr[-1000:]}")
        data = elf.read_bytes()
        sha = hashlib.sha256(data).hexdigest()

        def time_exec(path: Path, expected_out: bytes):
            def one():
                p = subprocess.run([str(path)], capture_output=True, timeout=60)
                return p.returncode, p.stdout

            for _ in range(warmup):
                rc, stdout = one()
                if rc != 0 or stdout != expected_out:
                    raise AssertionError(f"{path}: warmup rc={rc} stdout={stdout!r}")
            times: list[float] = []
            for _ in range(samples):
                t0 = time.perf_counter_ns()
                rc, stdout = one()
                times.append(float(time.perf_counter_ns() - t0))
                if rc != 0 or stdout != expected_out:
                    raise AssertionError(f"{path}: rc={rc} stdout={stdout!r}")
            return summarize(times)

        elf_stats = time_exec(elf, b"hello\n")
        elf_stats.update({"size_bytes": len(data), "sha256": sha,
                          "emitter": str(ELF_EMITTER.relative_to(NOVA_ROOT))})
        out["elf_hello"] = elf_stats

        true_bin = shutil.which("true")
        if true_bin:
            out["bin_true_floor"] = time_exec(Path(true_bin), b"")
    return out


# --------------------------------------------------------------------------
# Machine info
# --------------------------------------------------------------------------

def machine_info(rust_info: dict | None) -> dict:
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
    info = {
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
    if rust_info:
        info["cargo_version"] = rust_info.get("cargo_version")
        info["rustc_version"] = rust_info.get("rustc_version")
        info["rust_build_method"] = rust_info.get("method")
    return info


# --------------------------------------------------------------------------
# RESULTS.md rendering
# --------------------------------------------------------------------------

CAVEATS = """\
## Caveats -- read before quoting any number

- **The "Nova oracle" column is a Python tree-walk interpreter**
  (`src/oracle`), not compiled Nova. This repository has no production
  Nova compiler (see "Status (honest)" in `../README.md`); there is no
  compiled-Nova artifact to benchmark. Nothing here supports any claim
  that Nova is faster than Python, Rust, or anything else.
- The oracle executes a deliberate Nova *subset* (i64/bool/string,
  `fn`/`if`/`while`/`return`, checked-i64 traps, 1,000,000-step fuel):
  types and effect sets are parsed and discarded. Results therefore
  describe CPython tree-walk overhead, not Nova language performance.
- "ELF hello" is the hand-assembled static ELF emitted by
  `tools/elf_emitter.py` (raw `write`/`exit` syscalls), NOT output of a
  Nova compiler acting on `.nova` source. Its startup time is a
  fork/exec floor for a tiny static binary on this machine.
- Rust numbers are a compiled-language reference, measured with an
  internal batch (see Methodology); they are not Nova numbers and
  must not be presented as such.
- String growth strategies differ: Rust `String + &str` consumes the
  left string and may reuse its allocation (amortized growth), while
  CPython `str + str` allocates a result (the oracle delegates to
  CPython `+` on operands also held by interpreter bindings). The
  strconcat rows are source-level-equivalent operations with
  non-identical allocation behaviour; they conflate execution speed
  with each stdlib's growth strategy.
- At opt-level 2 the Rust compiler may vectorize or strength-reduce
  the loop-sum. Checksums are verified, but the executed instruction
  stream need not be a literal scalar loop. The `/bin/true` reference
  is dynamically linked and pays dynamic-linker startup, so the
  static ELF hello can legitimately start faster than it; it is a
  reference point, not a floor.
- Timings are single-machine, single-run microbenchmarks: no CPU
  pinning, no governor/frequency control, no isolation from other
  load. Treat small differences as noise. Ratios quoted in prose are
  descriptive ratios of the medians in the table on this machine only.
- Timing cells are columns named `p50_ms` / `p95_ms` etc. (PERF-RUN
  runtime budget class for the compute rows, PERF-COLD class for the
  startup rows, per `../tools/bench_harness.py` vocabulary); the spec
  publishes no numeric ceilings for those budget IDs, so no pass/fail
  verdict against a ceiling is claimed anywhere below.
"""


def render_results(data: dict) -> str:
    mi = data["machine"]
    lines: list[str] = []
    lines.append("# Nova bench comparison -- raw results")
    lines.append("")
    lines.append(f"Generated by `python3 bench/compare.py` on {mi['date_utc']} "
                 f"(samples per benchmark: n={data['samples']}, warmup excluded: "
                 f"{data['warmup']}). PERF-RUN: compute rows; PERF-COLD: startup rows.")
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
                "cargo_version", "rustc_version", "rust_build_method"):
        if key in mi and mi[key]:
            lines.append(f"| {key} | {mi[key]} |")
    lines.append("")
    lines.append("## Workloads")
    lines.append("")
    lines.append("Identical logical work and expected results in all three implementations. "
                 f"fib({FIB_N}) = {EXPECTED_FIB}; sum 1..{LOOP_N} = {EXPECTED_SUM}; "
                 f"repeated `s = s + \"x\"` x{STR_N}, final length {EXPECTED_STR_LEN}.")
    lines.append("")
    lines.append("Nova oracle sources (subset syntax exactly as executed):")
    lines.append("")
    lines.append("```nova")
    lines.append(NOVA_FIB_SRC.rstrip())
    lines.append("```")
    lines.append("")
    lines.append("```nova")
    lines.append(NOVA_LOOP_SRC.rstrip())
    lines.append("```")
    lines.append("")
    lines.append("```nova")
    lines.append(NOVA_STR_SRC.rstrip())
    lines.append("```")
    lines.append("")
    lines.append("Python equivalents (defined in `compare.py`): recursive `py_fib`, "
                 "while-loop `py_loopsum` (`s = s + i`), while-loop `py_strconcat` "
                 "(`s = s + \"x\"`). CPython integers are arbitrary precision and "
                 "ops are not overflow-checked; no workload overflows i64.")
    lines.append("")
    lines.append("Rust equivalents (embedded in `compare.py`, built as a temp Cargo "
                 "project, release profile `opt-level = 2`): recursive `fib(i64)`, "
                 "while-loop `loopsum(i64)` with `wrapping_add`, while-loop "
                 "`strconcat` with `s = s + \"x\"`. All checksums verified on every sample.")
    lines.append("")
    lines.append("## Methodology")
    lines.append("")
    lines.append("- Oracle/Python: in-process, `time.perf_counter_ns` around one logical "
                 "workload per sample. Oracle source is parsed once up front (parse cost "
                 "excluded, like already-compiled CPython bytecode); each sample times a "
                 "fresh `Interpreter` `load` + `run_main` under an in-memory `FakeWorld` "
                 "with the oracle's default fuel (`max_steps=1_000_000`). Result "
                 "verification happens after the timer stops.")
    lines.append(f"- Rust: compiled binary, per-sample subprocess invocation that times a "
                 f"fixed internal batch with `std::time::Instant` (fib x{RUST_FIB_REPS}, "
                 f"loop x{RUST_LOOP_REPS}, str x{RUST_STR_REPS}) and prints batch elapsed; "
                 "the table reports batch/reps. Process startup is excluded from Rust "
                 "compute numbers; raw subprocess wall times are in the appendix.")
    if data.get("rust", {}).get("info", {}).get("build_command"):
        lines.append(f"- Rust build command: `{data['rust']['info']['build_command']}`")
    if data.get("rust", {}).get("info", {}).get("error"):
        lines.append(f"- **Rust section failed:** {data['rust']['info']['error']}")
    lines.append("- ELF hello: emitted by `tools/elf_emitter.py` to a temp file, then timed "
                 "from the harness around `subprocess.run` per sample (fork/exec + write + "
                 "exit + Python harness subprocess overhead included). `/bin/true` timed "
                 "identically is a labelled reference, not a Nova artifact and not a lower "
                 "bound: it is dynamically linked and pays dynamic-linker startup that the "
                 "static, interpreter-less ELF does not.")
    lines.append("- Percentiles: nearest-rank (sorted ascending; rank `ceil(p/100 * n)`, "
                 "1-based; no interpolation).")
    lines.append("")

    lines.append("## Results (PERF-RUN compute rows, PERF-COLD startup rows)")
    lines.append("")
    lines.append("| benchmark | n | p50_ms | p95_ms | min_ms | max_ms | mean_ms |")
    lines.append("|---|---:|---:|---:|---:|---:|---:|")
    oracle = data["oracle"]
    python = data["python"]
    rust_results = data.get("rust", {}).get("results", {})
    for name in ("fib22", "loopsum50k", f"strconcat{STR_N}"):
        lines.append(fmt_table_row(f"{name} - Nova oracle (Python tree-walk interpreter)",
                                   oracle[name]))
        lines.append(fmt_table_row(f"{name} - Python (CPython)", python[name]))
        if name in rust_results:
            lines.append(fmt_table_row(f"{name} - Rust (compiled, batch-averaged)",
                                       rust_results[name]))
    lines.append("")
    for name in ("fib22", "loopsum50k", f"strconcat{STR_N}"):
        op = oracle[name]["p50_ns"]
        pp = python[name]["p50_ns"]
        lines.append(f"- {name}: oracle p50 was {op / pp:.1f}x the CPython p50 on this "
                     "machine (descriptive median ratio; expected for a tree-walk "
                     "interpreter, and not a statement about compiled Nova, which "
                     "does not exist in this repo).")
    elf = data.get("elf", {})
    if "elf_hello" in elf:
        st = elf["elf_hello"]
        lines.append("")
        lines.append("### ELF hello startup (PERF-COLD)")
        lines.append("")
        lines.append(f"- Binary: emitted by `{st['emitter']}`, size {st['size_bytes']} bytes, "
                     f"sha256 `{st['sha256']}`, stdout `hello\\n`, exit 0 (verified every sample).")
        lines.append("- This is a hand-assembled syscall stub, not compiled Nova.")
        lines.append("")
        lines.append("| benchmark | n | p50_ms | p95_ms | min_ms | max_ms | mean_ms |")
        lines.append("|---|---:|---:|---:|---:|---:|---:|")
        lines.append(fmt_table_row("ELF hello startup (subprocess wall, harness-side)", st))
        if "bin_true_floor" in elf:
            lines.append(fmt_table_row("/bin/true startup (dynamically-linked reference, non-Nova)",
                                       elf["bin_true_floor"]))
    lines.append("")
    lines.append("## Raw samples (ns, in sample order)")
    lines.append("")
    lines.append("Oracle/Python: one logical workload per value. "
                 "Rust `per_reps` values are batch_elapsed_ns / reps; batch and "
                 "subprocess-wall raw values for Rust follow each workload.")
    lines.append("")

    def raw_block(title: str, samples_ns: list[float], extra: str = ""):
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

    for name in ("fib22", "loopsum50k", f"strconcat{STR_N}"):
        raw_block(f"{name} - Nova oracle",
                  oracle[name]["samples_ns"],
                  f"Oracle steps on first sample: {oracle[name].get('oracle_steps_sample')} "
                  f"(default fuel max_steps=1000000).")
        raw_block(f"{name} - Python", python[name]["samples_ns"])
        if name in rust_results:
            rs = rust_results[name]
            raw_block(f"{name} - Rust (per-logical-workload ns = batch/reps)",
                      rs["samples_ns"],
                      f"reps_per_invocation={rs['reps_per_invocation']}")
            raw_block(f"{name} - Rust batch elapsed_ns (raw, before dividing by reps)",
                      rs["batch_elapsed_ns_samples"])
            raw_block(f"{name} - Rust subprocess wall_ns (raw, includes process startup)",
                      rs["subprocess_wall_ns_samples"])
    if "elf_hello" in elf:
        raw_block("ELF hello startup", elf["elf_hello"]["samples_ns"])
    if "bin_true_floor" in elf:
        raw_block("/bin/true startup (dynamically-linked reference)",
                  elf["bin_true_floor"]["samples_ns"])

    lines.append("## Reproduce")
    lines.append("")
    lines.append("```sh")
    lines.append("python3 bench/compare.py            # defaults: n=25, warmup=3, writes bench/RESULTS.md")
    lines.append("python3 bench/compare.py --skip-rust --skip-elf")
    lines.append("```")
    lines.append("")
    lines.append("Cargo and rustc are optional: if neither is on PATH the Rust section "
                 "is recorded as skipped. The ELF section needs "
                 "`tools/elf_emitter.py` (stdlib only).")
    lines.append("")
    return "\n".join(lines)


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--samples", type=int, default=25,
                    help="samples per benchmark (default 25, minimum 15)")
    ap.add_argument("--warmup", type=int, default=3,
                    help="warmup repetitions excluded from stats (default 3)")
    ap.add_argument("--skip-rust", action="store_true", help="skip the Rust benchmarks")
    ap.add_argument("--skip-elf", action="store_true", help="skip ELF hello startup")
    ap.add_argument("--output", type=Path, default=BENCH_DIR / "RESULTS.md",
                    help="path for RESULTS.md (default: bench/RESULTS.md)")
    ap.add_argument("--no-write", action="store_true",
                    help="print the table to stdout but do not write RESULTS.md")
    args = ap.parse_args(argv)
    if args.samples < 15:
        ap.error("--samples must be >= 15")
    if args.warmup < 0:
        ap.error("--warmup must be >= 0")

    rust_data: dict = {"info": {}, "results": {}}
    elf_data: dict = {}
    # Run Rust build-info discovery lazily inside run_rust_benchmarks;
    # machine_info is filled afterwards so it can include versions.
    rust_data = {"info": {}, "results": {}} if args.skip_rust else run_rust_benchmarks(
        args.samples, args.warmup)
    oracle = run_oracle_benchmarks(args.samples, args.warmup)
    python = run_python_benchmarks(args.samples, args.warmup)
    if not args.skip_elf:
        elf_data = run_elf_benchmarks(args.samples, args.warmup)

    data = {
        "samples": args.samples,
        "warmup": args.warmup,
        "machine": machine_info(rust_data.get("info") or None),
        "oracle": oracle,
        "python": python,
        "rust": rust_data,
        "elf": elf_data,
    }
    results_md = render_results(data)

    # Console table (same numbers as RESULTS.md).
    print("Nova microbenchmarks -- oracle is a Python tree-walk interpreter, "
          "NOT compiled Nova; no 'Nova is faster' claim is made or supported.")
    print("| benchmark | n | p50_ms | p95_ms | min_ms | max_ms | mean_ms |")
    print("|---|---:|---:|---:|---:|---:|---:|")
    for name in ("fib22", "loopsum50k", f"strconcat{STR_N}"):
        print(fmt_table_row(f"{name} - Nova oracle (interpreter)", oracle[name]))
        print(fmt_table_row(f"{name} - Python", python[name]))
        if name in rust_data.get("results", {}):
            print(fmt_table_row(f"{name} - Rust (compiled, batch-averaged)",
                                rust_data["results"][name]))
    if "elf_hello" in elf_data:
        print(fmt_table_row("ELF hello startup (PERF-COLD)", elf_data["elf_hello"]))

    if rust_data.get("info", {}).get("error"):
        print(f"Rust section FAILED: {rust_data['info']['error']}", file=sys.stderr)

    if not args.no_write:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(results_md, encoding="utf-8")
        print(f"wrote {args.output}", file=sys.stderr)
    else:
        print(f"(RESULTS.md not written; --output would be {args.output})", file=sys.stderr)

    failed = bool(rust_data.get("info", {}).get("error"))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())

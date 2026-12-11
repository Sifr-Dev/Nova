#!/usr/bin/env python3
"""Honest compile-time comparison: Nova checker, Nova codegen, Rust ``rustc -O2``.

What is being measured (read this before quoting any number)
------------------------------------------------------------
Three *different amounts of work* are timed on algorithmically
equivalent fib/loopsum programs. They are not three implementations of
one compiler pipeline, and no row here supports a general claim of the
form "Nova compiles faster/slower than Rust":

* **Nova parse+check (``src/checker``)** -- ``checker.check_source``,
  i.e. the checker's own lexer + recursive-descent parser
  (``checker.parser.parse``) followed by ``Checker.check_program``
  (types / effects / simple lexical borrows, on a documented subset).
  This stage produces *diagnostics only*: no object code, no ELF, no
  executable. It stops before any lowering, code emission or linking.
  (The ``src/oracle`` tree-walk interpreter is NOT measured here: its
  parser discards types/effects and it has no check stage at all, so
  substituting it would time different work. The task's parse+check
  stage lives in ``src/checker``.) A decomposition row times
  parse-only (``checker.parser.parse``) so the check cost is visible.
* **Nova codegen to ELF (``src/codegen``)** -- ``codegen.compile_source``
  at the default ``opt_level=0``: it parses the source *again* with
  the checker parser, lowers the i64 subset and emits direct static
  x86-64 ELF bytes in-process (naive codegen: stack slots,
  ``push``/``pop`` spills, runtime itoa, no register allocation, no
  optimisation at ``-O0``). It does **not** run the checker: effects
  are parsed and ignored and only the i64 restriction is enforced, so
  this row is a standalone entry point (its internal parse is included
  in its time), not "checker time + an incremental codegen step".
  Summing the checker and codegen rows would double-count parsing.
* **Rust (``rustc -C opt-level=2``)** -- a full single-file compile:
  rustc front end (lex/parse/type-check/borrow-check), LLVM
  optimisation at the ``-O2`` class, code generation *and linking*
  against std into a dynamically linked PIE (~0.4 MB, vs the ~0.5 KB
  Nova ELF). This is a large superset of the work above.

Workloads (same logical algorithm/constants and verified results;
exact sources are printed in COMPILE-RESULTS.md):
  * fib22       recursive fib(22) = 17711
  * loopsum50k  sum 1..50000 = 1250025000

Startup vs compile work -- measured *separately*, never subtracted:

  * **In-process rows (Nova only, primary compile-work rows):** the
    checker/codegen modules are imported once before timing; each
    sample times one ``parse`` / ``check_source`` / ``compile_source``
    call with ``time.perf_counter_ns``. Python interpreter startup,
    site initialization and module imports are excluded. ``compile_source``
    returns ELF bytes in memory (no file write/chmod).
  * **Subprocess-wall rows (all three toolchains):** one CLI/rustc
    invocation per sample, timed harness-side around
    ``subprocess.run``. For Nova this is ``python3 -m checker`` /
    ``python3 -m codegen`` with ``PYTHONPATH=src``: CPython startup +
    imports + the work above (+ source read, and for codegen the ELF
    file write/chmod). For Rust it is ``rustc -C opt-level=2``:
    driver startup + front end + LLVM + codegen + link. Rust has no
    in-process row in this harness (no rustc library API is bound);
    its startup and compile work are inseparable in the wall number
    and are labelled as such -- no estimate is fabricated.
  * **Startup-floor rows (references only, measured once):**
    ``python3 -c ""``, ``rustc --version`` and a ``rustc -O2``
    compile+link of an empty ``fn main() {}``. These show the fixed
    per-invocation overheads that dominate ~10-line programs. They
    are *not* subtracted from any wall row anywhere in the output:
    an empty/`--version` invocation loads a different (smaller)
    pipeline than a real compile.

Other caveats that affect interpretation:
  * Subsets differ (see COMPILE-RESULTS.md caveats for the full list):
    the checker collapses all integer widths to one i64 kind and has
    no generics/structs/match/closures/channels etc.; the codegen is
    i64-only (<= 6 params) with no full type/effect checking; the
    Rust side is the complete language for these trivial programs.
    The Nova sources declare ``!{IoWrite}`` on ``main`` so the checker
    passes; the codegen ignores that effect set and Rust has no
    equivalent annotation.
  * These are ~10-line programs: every toolchain's time here is
    dominated by fixed overhead (Python imports, rustc driver/LLVM
    initialization, linking), not by per-line scaling. Nothing here
    extrapolates to larger programs.
  * Verification happens after each timer stops (checker: ``[]``
    diagnostics / CLI ``ok:``; codegen: byte-identical deterministic
    ELF of the preflight-recorded size/hash, strict-ELF-checked once
    and executed once per workload in preflight; rustc: exit 0 and a
    non-empty artifact, executed once per workload in preflight).
    A mismatch aborts the run without writing results.
  * Warmups (verified, untimed) populate ``__pycache__`` and OS page
    caches, so subprocess rows are *warm-start* wall times, not
    cold-cache measurements. Samples within a block are interleaved
    across jobs with a rotating order to blunt machine drift.

Statistics: n >= 15 samples per benchmark (default 25), warmups
excluded. p50/p95 use the nearest-rank method: sort ascending, the
p-th percentile is the value at 1-based rank ``ceil(p/100 * n)`` (no
interpolation). Every raw sample is written to COMPILE-RESULTS.md.

Run:  python3 bench/compare_compile.py [--samples N] [--warmup W]
      [--output PATH] [--no-write]
Default output: bench/COMPILE-RESULTS.md next to this script.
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

from checker import check_source  # noqa: E402
from checker.parser import parse as checker_parse  # noqa: E402
from codegen import compile_source  # noqa: E402

FIB_N = 22
LOOP_N = 50_000
EXPECTED_FIB = 17711  # fib(22), naive recursion, fib(0)=0 fib(1)=1
EXPECTED_SUM = LOOP_N * (LOOP_N + 1) // 2  # 1250025000

# --------------------------------------------------------------------------
# Workload sources. The single Nova source per workload is used for BOTH
# the checker rows and the codegen rows: it declares !{IoWrite} on main
# (checker `print` charge) and passes check_source with no diagnostics,
# and codegen accepts it (effects parsed, i64 restriction satisfied).
# --------------------------------------------------------------------------
NOVA_FIB_SRC = f"""\
fn fib(n: i64) -> i64 !{{}} {{
    if n < 2 {{
        return n;
    }}
    return fib(n - 1) + fib(n - 2);
}}

fn main() !{{IoWrite}} {{
    print(fib({FIB_N}));
}}
"""

NOVA_LOOP_SRC = f"""\
fn main() !{{IoWrite}} {{
    let mut s: i64 = 0;
    let mut i: i64 = 1;
    while i <= {LOOP_N} {{
        s = s + i;
        i = i + 1;
    }}
    print(s);
}}
"""

RUST_FIB_SRC = f"""\
fn fib(n: i64) -> i64 {{
    if n < 2 {{ n }} else {{ fib(n - 1) + fib(n - 2) }}
}}

fn main() {{
    println!("{{}}", fib({FIB_N}));
}}
"""

RUST_LOOP_SRC = f"""\
fn main() {{
    let mut s: i64 = 0;
    let mut i: i64 = 1;
    while i <= {LOOP_N} {{
        s = s.wrapping_add(i); // values fit i64; wrapping only mirrors -O2 overflow behaviour
        i += 1;
    }}
    println!("{{}}", s);
}}
"""

RUST_EMPTY_SRC = "fn main() {}\n"

WORKLOADS = [
    {
        "key": "fib22",
        "nova_src": NOVA_FIB_SRC,
        "rust_src": RUST_FIB_SRC,
        "expected_stdout": f"{EXPECTED_FIB}\n".encode(),
        "nova_decl_count": 2,
    },
    {
        "key": "loopsum50k",
        "nova_src": NOVA_LOOP_SRC,
        "rust_src": RUST_LOOP_SRC,
        "expected_stdout": f"{EXPECTED_SUM}\n".encode(),
        "nova_decl_count": 1,
    },
]


# --------------------------------------------------------------------------
# Statistics helpers (nearest-rank percentiles, same method as
# bench/compare.py and bench/compare_codegen.py: no interpolation)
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


def read_prefix(path: Path, n: int = 4) -> bytes:
    with path.open("rb") as fh:
        return fh.read(n)


def rotated(labels: list[str], round_index: int) -> list[str]:
    """Rotate job order per round so drift does not favour one job."""
    if not labels:
        return labels
    k = round_index % len(labels)
    return labels[k:] + labels[:k]


# --------------------------------------------------------------------------
# Preflight verification (untimed; any failure aborts before sampling)
# --------------------------------------------------------------------------

def verify_nova_workload(wl: dict, td: Path) -> dict:
    """Checker must return []; codegen must be deterministic, pass the
    strict ELF profile, and run to the expected stdout."""
    key = wl["key"]
    diags = check_source(wl["nova_src"])
    if diags:
        raise AssertionError(f"nova {key}: checker diagnostics on bench source: {diags}")
    data = compile_source(wl["nova_src"])
    data2 = compile_source(wl["nova_src"])
    if data != data2:
        raise AssertionError(f"nova {key}: codegen output not deterministic")
    path = td / f"{key}.nova-bin"
    path.write_bytes(data)
    path.chmod(0o755)
    proc = subprocess.run(
        [sys.executable, str(ELF_CHECK), "--strict", str(path)],
        capture_output=True, text=True, timeout=60)
    if proc.returncode != 0:
        raise RuntimeError(
            f"nova {key}: elf_check --strict failed rc={proc.returncode}: "
            f"{(proc.stdout or '') + (proc.stderr or '')}")
    elf_line = (proc.stdout.strip().splitlines() or [""])[0].replace(str(path), path.name)
    run = subprocess.run([str(path)], capture_output=True, timeout=60)
    if run.returncode != 0 or run.stdout != wl["expected_stdout"]:
        raise AssertionError(
            f"nova {key}: precompiled binary rc={run.returncode} "
            f"stdout={run.stdout!r} (expected {wl['expected_stdout']!r})")
    return {
        "size_bytes": len(data),
        "sha256": sha256_hex(data),
        "elf_check": elf_line,
    }


def build_rust_artifact(name: str, source: str, td: Path, rustc: str,
                        expected_stdout: bytes) -> dict:
    """Compile one Rust source once (untimed), run it, record size/hash."""
    src_file = td / f"{name}.rs"
    src_file.write_text(source, encoding="utf-8")
    binary = td / f"{name}.preflight-bin"
    cmd = [rustc, "-C", "opt-level=2", "-o", str(binary), str(src_file)]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    if proc.returncode != 0:
        raise RuntimeError(
            f"rust {name}: rustc -O2 build failed rc={proc.returncode}: "
            f"{(proc.stderr or proc.stdout)[-2000:]}")
    run = subprocess.run([str(binary)], capture_output=True, timeout=60)
    if run.returncode != 0 or run.stdout != expected_stdout:
        raise AssertionError(
            f"rust {name}: prebuilt binary rc={run.returncode} "
            f"stdout={run.stdout!r} (expected {expected_stdout!r})")
    data = binary.read_bytes()
    return {
        "size_bytes": len(data),
        "sha256": sha256_hex(data),
        "src_path": src_file,
    }


# --------------------------------------------------------------------------
# Timing: in-process (Nova compile work, startup excluded)
# --------------------------------------------------------------------------

def time_inprocess_jobs(jobs: dict, samples: int, warmup: int) -> dict:
    """jobs: label -> (fn, verify_fn). One sample = one fn() call timed
    with perf_counter_ns; verify_fn(result) runs after the timer stops.
    Warmups are verified but untimed; sampling rotates job order."""
    labels = list(jobs)
    for _ in range(warmup):
        for label in labels:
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
            times[label].append(int(elapsed_ns))
    return times


# --------------------------------------------------------------------------
# Timing: subprocess wall (startup + work, all toolchains)
# --------------------------------------------------------------------------

def time_subprocess_jobs(jobs: dict, samples: int, warmup: int,
                         env: dict | None = None) -> dict:
    """jobs: label -> (argv, verify_fn). One sample = one subprocess.run
    timed harness-side; verify_fn(proc) runs after the timer stops.
    Warmups are verified but untimed; sampling rotates job order."""
    labels = list(jobs)
    for _ in range(warmup):
        for label in labels:
            argv, verify = jobs[label]
            proc = subprocess.run(argv, capture_output=True, timeout=600, env=env)
            verify(proc)
    times: dict[str, list[int]] = {label: [] for label in labels}
    for i in range(samples):
        for label in rotated(labels, i):
            argv, verify = jobs[label]
            t0 = time.perf_counter_ns()
            proc = subprocess.run(argv, capture_output=True, timeout=600, env=env)
            elapsed_ns = time.perf_counter_ns() - t0
            verify(proc)
            times[label].append(int(elapsed_ns))
    return times


# --------------------------------------------------------------------------
# Machine info (same fields as bench/compare_codegen.py)
# --------------------------------------------------------------------------

def machine_info(rustc_version: str) -> dict:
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
    }


# --------------------------------------------------------------------------
# COMPILE-RESULTS.md rendering
# --------------------------------------------------------------------------

CAVEATS = """\
## Caveats -- read before quoting any number

- **The three toolchains do different amounts of work by
  construction.** (1) Nova parse+check (`src/checker`) produces
  diagnostics only -- no lowering, no code emission, no linking, no
  artifact. (2) Nova codegen (`src/codegen`, default `-O0`) parses
  again internally, then lowers an i64 subset to direct static ELF
  bytes; it does not run the checker. (3) `rustc -C opt-level=2`
  runs the full Rust front end, LLVM optimisation, code generation
  and linking against std into a dynamically linked PIE. Comparing
  row times compares those scopes of work; it does not rank "Nova"
  vs "Rust" as languages or as future compilers. There is no
  production Nova compiler in this repository (see "Status (honest)"
  in `../README.md`); both Nova stages are Python skeletons.
- **"Oracle parse+check" here means `src/checker`, not
  `src/oracle`.** The oracle (`src/oracle`) is a tree-walk
  interpreter whose parser discards types/effects; it has no check
  stage and is not measured. `check_source` = the checker's own
  lexer/parser (`checker.parser.parse`, which keeps annotations,
  effects and borrows) + `Checker.check_program`. That parser is
  also not the Rust CST parser in `src/parser/`.
- **Checker subset (`src/checker/README.md`):** its own
  lexer/parser; all integer widths collapse to the one `i64` kind
  (no per-width/range checking); types/effects/borrows only for a
  documented subset -- no generics/traits/structs/enums/match,
  closures/first-class functions, channels/`select`/`shield`
  checking, move/drop analysis, full `Handle<T>` payload tracking,
  or unused-effect warnings. Over-declared effects are allowed.
- **Codegen subset (`src/codegen/compiler.py` docstring):** i64
  only, <= 6 params (SysV registers), `let`/assign/`if`/`while`
  with break/continue/`return`, arithmetic/comparisons/`&&`/`||`,
  direct calls/recursion, computed `print`s. Types/effects are
  parsed; only the i64 restriction is enforced -- `compile_source`
  never calls the checker, so diagnostics the checker would report
  (e.g. `MISSING_EFFECT`) are not part of the codegen row's gate or
  its time. Default `-O0` codegen is naive by design (stack slots,
  `push`/`pop` spills, runtime itoa; no register allocation, no
  inlining, no optimisation). In-process it returns ELF *bytes*;
  only the CLI subprocess row adds file write/chmod.
- **Rust side:** complete compilation of these trivial programs
  including std linking; the binary is a dynamically linked PIE of
  ~0.4 MB vs ~0.5 KB for the Nova ELFs (see Artifacts). At `-O2`
  the optimiser may inline/vectorise/strength-reduce freely --
  irrelevant to correctness here (stdout verified in preflight) but
  part of the compile work being timed. `wrapping_add` in the loop
  source mirrors values fitting i64 (no workload overflows in any
  implementation).
- **Startup is separated by measurement design, not by subtraction.**
  In-process Nova rows exclude interpreter startup/imports (modules
  imported before timing). Subprocess-wall rows include fork/exec,
  loader/interpreter-or-driver startup, imports/initialisation, the
  compile work, and (for codegen/rustc) writing the output file.
  Rust has no in-process row: rustc driver startup, LLVM pipeline
  and linking are inseparable in its wall time in this harness.
  Startup-floor rows (`python3 -c ""`, `rustc --version`, empty-main
  `rustc -O2` compile+link) are references only; **no floor is ever
  subtracted** from a wall row, because a trivial invocation loads a
  different pipeline than a real compile.
- **These are ~10-line programs.** Fixed per-invocation overhead
  (CPython+imports, rustc driver/LLVM init, linker) dominates every
  row; per-line/per-function scaling cannot be inferred. The Nova
  `main`s declare `!{IoWrite}` so the checker passes (`print`
  charge); codegen ignores the effect set; Rust `println!` has no
  equivalent annotation. Logical workload only is shared: same
  recursion/loop bounds and results.
- **Warm caches:** verified warmups populate `__pycache__` and OS
  caches before sampling, so subprocess rows are warm-start wall
  times (PERF-COMP class), not literal cold-cache builds. Startup
  floor rows carry the PERF-COLD class label from
  `../tools/bench_harness.py` vocabulary but are likewise
  warm-cache. The spec publishes no numeric ceilings for any PERF
  ID, so no pass/fail verdict against a ceiling is claimed.
- Timings are single-machine, single-run microbenchmarks: no CPU
  pinning, no governor/frequency control, no isolation from other
  load (job order rotates per round to blunt drift). Treat small
  differences as noise. Ratios in prose are descriptive ratios of
  medians from this run only.
"""


def render_results(data: dict) -> str:
    mi = data["machine"]
    lines: list[str] = []
    lines.append("# Nova compile-time comparison -- raw results (checker / codegen / rustc -O2)")
    lines.append("")
    lines.append(f"Generated by `python3 bench/compare_compile.py` on {mi['date_utc']} "
                 f"(samples per benchmark: n={data['samples']}, warmup excluded: "
                 f"{data['warmup']}). PERF-COMP: in-process compile rows and "
                 f"subprocess compile wall rows; PERF-COLD class: startup-floor rows "
                 f"(warm-cache, see Caveats).")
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
                "rustc_version"):
        if key in mi and mi[key]:
            lines.append(f"| {key} | {mi[key]} |")
    lines.append("")
    lines.append("## Artifacts (preflight builds, verified before timing)")
    lines.append("")
    lines.append("Nova: `check_source` returned `[]` for both sources; `compile_source` "
                 "run twice gave byte-identical ELF; `tools/elf_check.py --strict` "
                 "passed; each ELF was executed once and printed the expected stdout. "
                 "Rust: each `rustc -C opt-level=2` preflight binary was executed once "
                 "and printed the expected stdout (empty-main prints nothing).")
    lines.append("")
    lines.append("| artifact | size_bytes | sha256 |")
    lines.append("|---|---:|---|")
    for wl in ("fib22", "loopsum50k"):
        info = data["nova_artifacts"][wl]
        lines.append(f"| nova-{wl} ELF (src/codegen -O0) | {info['size_bytes']} | `{info['sha256']}` |")
    for wl in ("fib22", "loopsum50k"):
        info = data["rust_artifacts"][wl]
        lines.append(f"| rust-{wl} PIE (`rustc -C opt-level=2`) | {info['size_bytes']} | `{info['sha256']}` |")
    info = data["rust_artifacts"]["empty"]
    lines.append(f"| rust-empty PIE (`rustc -C opt-level=2`, floor) | {info['size_bytes']} | `{info['sha256']}` |")
    lines.append("")
    for wl in ("fib22", "loopsum50k"):
        lines.append(f"- nova-{wl}: deterministic recompile = identical bytes; "
                     f"`elf_check --strict`: `{data['nova_artifacts'][wl]['elf_check']}`")
    lines.append("- Rust binaries are dynamically linked PIEs (rustc default); they "
                 "intentionally do NOT pass the Nova direct-ELF strict profile -- "
                 "that profile applies only to the Nova artifacts.")
    lines.append("")
    lines.append("## Workloads")
    lines.append("")
    lines.append(f"fib({FIB_N}) = {EXPECTED_FIB}; sum 1..{LOOP_N} = {EXPECTED_SUM}. "
                 "Same Nova source per workload feeds both the checker and codegen "
                 "rows (checker passes with `!{IoWrite}` declared; codegen ignores "
                 "effects). Rust sources are the logical equivalents.")
    lines.append("")
    lines.append("Nova fib source (exactly as timed):")
    lines.append("")
    lines.append("```nova")
    lines.append(NOVA_FIB_SRC.rstrip())
    lines.append("```")
    lines.append("")
    lines.append("Nova loopsum source (exactly as timed):")
    lines.append("")
    lines.append("```nova")
    lines.append(NOVA_LOOP_SRC.rstrip())
    lines.append("```")
    lines.append("")
    lines.append("Rust fib source (exactly as compiled, `rustc -C opt-level=2`):")
    lines.append("")
    lines.append("```rust")
    lines.append(RUST_FIB_SRC.rstrip())
    lines.append("```")
    lines.append("")
    lines.append("Rust loopsum source (exactly as compiled):")
    lines.append("")
    lines.append("```rust")
    lines.append(RUST_LOOP_SRC.rstrip())
    lines.append("```")
    lines.append("")
    lines.append("Rust empty-main floor source (exactly as compiled, once per sample):")
    lines.append("")
    lines.append("```rust")
    lines.append(RUST_EMPTY_SRC.rstrip())
    lines.append("```")
    lines.append("")
    lines.append("## Methodology")
    lines.append("")
    lines.append("- **In-process (startup excluded; Nova only):** modules imported once "
                 "before timing; each sample times one call with "
                 "`time.perf_counter_ns` -- `checker.parser.parse` (parse-only "
                 "decomposition), `checker.check_source` (parse+check), "
                 "`codegen.compile_source` at default `opt_level=0` (standalone entry "
                 "point: re-parses internally, returns ELF bytes, no file I/O). "
                 "Result verification (AST length / `[]` diagnostics / deterministic "
                 "ELF size+sha) happens after the timer stops.")
    lines.append("- **Subprocess wall (startup + work):** one invocation per sample, "
                 "timed harness-side around `subprocess.run` (fork/exec + startup + "
                 "work + output handling). Per workload `<wl>`: "
                 "`python3 -m checker <tmp>/<wl>.nova`, "
                 "`python3 -m codegen <tmp>/<wl>.nova -o <tmp>/<wl>.nova-bin`, "
                 "`rustc -C opt-level=2 -o <tmp>/<wl>.rust-bin <tmp>/<wl>.rs`, "
                 "with `PYTHONPATH=<Nova>/src` for the Python CLIs. Verification "
                 "after the timer stops: checker exit 0 + `ok:` stdout; codegen exit "
                 "0 + ELF magic in the written file; rustc exit 0 + ELF magic in the "
                 "written file. Executed-binary stdout was verified in preflight "
                 "(see Artifacts), not per sample.")
    lines.append("- **Rust in-process row: none.** No rustc library API is bound in "
                 "this harness, so rustc's compile time exists only as subprocess "
                 "wall (driver startup + front end + LLVM + codegen + link).")
    lines.append("- **Startup floors (references only, no subtraction anywhere):** "
                 "`python3 -c \"\"` (interpreter+site floor for the Nova CLI rows), "
                 "`rustc --version` (trivial driver invocation), and "
                 "`rustc -C opt-level=2` on the empty-main source (full driver+LLVM+"
                 "link pipeline for a program with no workload code). Each uses the "
                 "same n/warmup/interleaving as the other subprocess rows.")
    lines.append("- Job order rotates per round within each block; warmups are "
                 "verified but untimed and excluded. Percentiles: nearest-rank "
                 "(sorted ascending; rank `ceil(p/100 * n)`, 1-based; no "
                 "interpolation).")
    lines.append("")
    lines.append("## Results -- in-process compile work (PERF-COMP, startup excluded)")
    lines.append("")
    lines.append("Nova only: there is no in-process Rust row (see Methodology). "
                 "The codegen row re-parses internally -- do not add rows together.")
    lines.append("")
    lines.append("| benchmark | n | p50_ms | p95_ms | min_ms | max_ms | mean_ms |")
    lines.append("|---|---:|---:|---:|---:|---:|---:|")
    for wl in ("fib22", "loopsum50k"):
        ip = data["inprocess"][wl]
        lines.append(fmt_table_row(f"{wl} - Nova checker parse-only (src/checker parse, in-process)", ip["parse"]))
        lines.append(fmt_table_row(f"{wl} - Nova checker parse+check (src/checker check_source, in-process)", ip["parsecheck"]))
        lines.append(fmt_table_row(f"{wl} - Nova codegen to ELF bytes (src/codegen compile_source -O0, in-process)", ip["codegen"]))
    lines.append("")
    for wl in ("fib22", "loopsum50k"):
        ip = data["inprocess"][wl]
        lines.append(
            f"- {wl} in-process: parse+check p50 was "
            f"{ip['parsecheck']['p50_ns'] / ip['parse']['p50_ns']:.2f}x parse-only p50, and "
            f"codegen p50 was {ip['codegen']['p50_ns'] / ip['parsecheck']['p50_ns']:.2f}x "
            f"parse+check p50 on this machine (descriptive median ratios; codegen "
            f"re-parses internally and additionally lowers + emits ELF, while "
            f"parse+check produces no artifact -- the scopes of work differ).")
    lines.append("")
    lines.append("## Results -- subprocess wall (PERF-COMP; startup + work)")
    lines.append("")
    lines.append("| benchmark | n | p50_ms | p95_ms | min_ms | max_ms | mean_ms |")
    lines.append("|---|---:|---:|---:|---:|---:|---:|")
    for wl in ("fib22", "loopsum50k"):
        sp = data["subprocess"][wl]
        lines.append(fmt_table_row(f"{wl} - Nova checker CLI wall (python3 -m checker)", sp["checker_cli"]))
        lines.append(fmt_table_row(f"{wl} - Nova codegen CLI wall (python3 -m codegen, incl. file write)", sp["codegen_cli"]))
        lines.append(fmt_table_row(f"{wl} - Rust rustc -O2 wall (compile+link)", sp["rustc"]))
    lines.append("")
    for wl in ("fib22", "loopsum50k"):
        sp = data["subprocess"][wl]
        ip = data["inprocess"][wl]
        lines.append(
            f"- {wl} subprocess: rustc -O2 wall p50 was "
            f"{sp['rustc']['p50_ns'] / sp['codegen_cli']['p50_ns']:.2f}x the Nova codegen "
            f"CLI wall p50 and {sp['rustc']['p50_ns'] / sp['checker_cli']['p50_ns']:.2f}x "
            f"the Nova checker CLI wall p50 (descriptive median ratios; work scopes "
            f"differ -- see Caveats). Nova CLI wall vs in-process p50: checker "
            f"{sp['checker_cli']['p50_ns'] / ip['parsecheck']['p50_ns']:.1f}x, codegen "
            f"{sp['codegen_cli']['p50_ns'] / ip['codegen']['p50_ns']:.1f}x -- i.e. the "
            f"CLI rows are dominated by Python startup/imports (plus file I/O for "
            f"codegen), which is exactly why the in-process rows exist.")
    lines.append("")
    lines.append("## Results -- startup floors (PERF-COLD class, warm-cache references)")
    lines.append("")
    lines.append("| benchmark | n | p50_ms | p95_ms | min_ms | max_ms | mean_ms |")
    lines.append("|---|---:|---:|---:|---:|---:|---:|")
    fl = data["floors"]
    lines.append(fmt_table_row("python3 -c \"\" wall (interpreter floor)", fl["python_empty"]))
    lines.append(fmt_table_row("rustc --version wall (trivial driver invocation)", fl["rustc_version"]))
    lines.append(fmt_table_row("rustc -O2 empty-main compile+link wall (fixed pipeline floor)", fl["rustc_empty"]))
    lines.append("")
    lines.append(
        f"- The empty-main `rustc -O2` floor p50 was "
        f"{fl['rustc_empty']['p50_ns'] / data['subprocess']['fib22']['rustc']['p50_ns']:.2f}x "
        f"the fib22 rustc wall p50 and "
        f"{fl['rustc_empty']['p50_ns'] / data['subprocess']['loopsum50k']['rustc']['p50_ns']:.2f}x "
        f"the loopsum50k rustc wall p50: for ~10-line programs the fixed "
        f"driver/LLVM/link pipeline dominates the Rust rows. No floor is subtracted "
        f"from any row; these ratios are descriptive only.")
    lines.append("")
    lines.append("## Raw samples (ns, in sample order)")
    lines.append("")
    lines.append("In-process values are one timed call each. Subprocess and floor "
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

    for wl in ("fib22", "loopsum50k"):
        ip = data["inprocess"][wl]
        raw_block(f"{wl} - Nova checker parse-only (in-process)", ip["parse"]["samples_ns"])
        raw_block(f"{wl} - Nova checker parse+check (in-process)", ip["parsecheck"]["samples_ns"])
        raw_block(f"{wl} - Nova codegen to ELF bytes (in-process)",
                  ip["codegen"]["samples_ns"],
                  f"Verified every sample against preflight ELF size "
                  f"{data['nova_artifacts'][wl]['size_bytes']} bytes, "
                  f"sha256 `{data['nova_artifacts'][wl]['sha256']}`.")
        sp = data["subprocess"][wl]
        raw_block(f"{wl} - Nova checker CLI wall (subprocess)", sp["checker_cli"]["samples_ns"])
        raw_block(f"{wl} - Nova codegen CLI wall (subprocess)", sp["codegen_cli"]["samples_ns"])
        raw_block(f"{wl} - Rust rustc -O2 wall (subprocess)", sp["rustc"]["samples_ns"])
    raw_block("startup floor - python3 -c \"\" wall", fl["python_empty"]["samples_ns"])
    raw_block("startup floor - rustc --version wall", fl["rustc_version"]["samples_ns"])
    raw_block("startup floor - rustc -O2 empty-main compile+link wall", fl["rustc_empty"]["samples_ns"])

    lines.append("## Reproduce")
    lines.append("")
    lines.append("```sh")
    lines.append("python3 bench/compare_compile.py            # defaults: n=25, warmup=3, writes bench/COMPILE-RESULTS.md")
    lines.append("python3 bench/compare_compile.py --samples 50 --warmup 5")
    lines.append("```")
    lines.append("")
    lines.append("Requires `rustc` on PATH and `tools/elf_check.py`; the Nova side "
                 "needs only the stdlib (`PYTHONPATH` is set by the script itself "
                 "for in-process imports and passed explicitly to subprocesses). "
                 "All sources/binaries are created in a temporary directory and "
                 "removed afterwards; only COMPILE-RESULTS.md is written.")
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
    ap.add_argument("--output", type=Path, default=BENCH_DIR / "COMPILE-RESULTS.md",
                    help="path for COMPILE-RESULTS.md (default: bench/COMPILE-RESULTS.md)")
    ap.add_argument("--no-write", action="store_true",
                    help="print the tables to stdout but do not write COMPILE-RESULTS.md")
    args = ap.parse_args(argv)
    if args.samples < 15:
        ap.error("--samples must be >= 15")
    if args.warmup < 0:
        ap.error("--warmup must be >= 0")

    rustc = shutil.which("rustc")
    if not rustc:
        raise RuntimeError("rustc not found on PATH (required for this bench)")
    rustc_version = subprocess.run(
        [rustc, "--version"], capture_output=True, text=True, timeout=60).stdout.strip()

    # Subprocess env: PYTHONPATH=src (prepended to any inherited value).
    env = dict(os.environ)
    inherited = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = str(SRC_DIR) + (os.pathsep + inherited if inherited else "")

    with tempfile.TemporaryDirectory(prefix="nova-bench-compile-") as td_text:
        td = Path(td_text)

        # Preflight (untimed): Nova checker/codegen/ELF/run + Rust builds.
        nova_artifacts: dict = {}
        rust_artifacts: dict = {}
        nova_files: dict[str, Path] = {}
        rust_files: dict[str, Path] = {}
        for wl in WORKLOADS:
            key = wl["key"]
            nova_artifacts[key] = verify_nova_workload(wl, td)
            nova_path = td / f"{key}.nova"
            nova_path.write_text(wl["nova_src"], encoding="utf-8")
            nova_files[key] = nova_path
            rust_artifacts[key] = build_rust_artifact(
                key, wl["rust_src"], td, rustc, wl["expected_stdout"])
            rust_files[key] = rust_artifacts[key]["src_path"]
        rust_artifacts["empty"] = build_rust_artifact(
            "empty", RUST_EMPTY_SRC, td, rustc, b"")

        inprocess: dict = {}
        subprocess_wall: dict = {}

        for wl in WORKLOADS:
            key = wl["key"]
            expected_size = nova_artifacts[key]["size_bytes"]
            expected_sha = nova_artifacts[key]["sha256"]
            decl_count = wl["nova_decl_count"]
            src = wl["nova_src"]

            def verify_parse(result, decl_count=decl_count, key=key):
                if not isinstance(result, list) or len(result) != decl_count:
                    raise AssertionError(
                        f"nova {key}: parse returned {type(result).__name__} "
                        f"len={len(result) if hasattr(result, '__len__') else '?'}, "
                        f"expected {decl_count} decls")

            def verify_check(result, key=key):
                if result != []:
                    raise AssertionError(f"nova {key}: checker diagnostics: {result}")

            def verify_codegen(result, expected_size=expected_size,
                               expected_sha=expected_sha, key=key):
                if (not isinstance(result, (bytes, bytearray))
                        or len(result) != expected_size
                        or sha256_hex(bytes(result)) != expected_sha):
                    raise AssertionError(
                        f"nova {key}: codegen bytes mismatch "
                        f"(len={len(result) if hasattr(result, '__len__') else '?'}, "
                        f"expected size {expected_size} sha {expected_sha})")

            ip_jobs = {
                "parse": (lambda src=src: checker_parse(src), verify_parse),
                "parsecheck": (lambda src=src: check_source(src), verify_check),
                "codegen": (lambda src=src: compile_source(src), verify_codegen),
            }
            ip_times = time_inprocess_jobs(ip_jobs, args.samples, args.warmup)
            inprocess[key] = {label: summarize(vals) for label, vals in ip_times.items()}

            nova_out = td / f"{key}.nova-bin"
            rust_out = td / f"{key}.rust-bin"

            def verify_checker_cli(proc, key=key):
                if proc.returncode != 0 or not proc.stdout.startswith(b"ok:"):
                    raise AssertionError(
                        f"nova {key}: checker CLI rc={proc.returncode} "
                        f"stdout={proc.stdout[:200]!r} stderr={proc.stderr[:500]!r}")

            def make_elf_verify(out_path: Path, label: str):
                def verify(proc):
                    if proc.returncode != 0:
                        raise AssertionError(
                            f"{label}: rc={proc.returncode} "
                            f"stderr={proc.stderr[:500]!r}")
                    if not out_path.is_file() or read_prefix(out_path) != b"\x7fELF":
                        raise AssertionError(f"{label}: output missing/not ELF: {out_path}")
                return verify

            sp_jobs = {
                "checker_cli": (
                    [sys.executable, "-m", "checker", str(nova_files[key])],
                    verify_checker_cli),
                "codegen_cli": (
                    [sys.executable, "-m", "codegen", str(nova_files[key]),
                     "-o", str(nova_out)],
                    make_elf_verify(nova_out, f"nova {key} codegen CLI")),
                "rustc": (
                    [rustc, "-C", "opt-level=2", "-o", str(rust_out),
                     str(rust_files[key])],
                    make_elf_verify(rust_out, f"rust {key} rustc")),
            }
            sp_times = time_subprocess_jobs(sp_jobs, args.samples, args.warmup, env=env)
            subprocess_wall[key] = {label: summarize(vals) for label, vals in sp_times.items()}

        # Startup floors (once, not per workload).
        empty_out = td / "empty.rust-bin"

        def verify_python_empty(proc):
            if proc.returncode != 0 or proc.stdout != b"":
                raise AssertionError(
                    f"python floor: rc={proc.returncode} stdout={proc.stdout[:200]!r}")

        def verify_rustc_version(proc):
            if proc.returncode != 0 or not proc.stdout.startswith(b"rustc "):
                raise AssertionError(
                    f"rustc --version: rc={proc.returncode} stdout={proc.stdout[:200]!r}")

        def verify_empty_build(proc):
            if proc.returncode != 0:
                raise AssertionError(
                    f"rust empty floor: rc={proc.returncode} stderr={proc.stderr[:500]!r}")
            if not empty_out.is_file() or read_prefix(empty_out) != b"\x7fELF":
                raise AssertionError("rust empty floor: output missing/not ELF")

        floor_jobs = {
            "python_empty": ([sys.executable, "-c", ""], verify_python_empty),
            "rustc_version": ([rustc, "--version"], verify_rustc_version),
            "rustc_empty": (
                [rustc, "-C", "opt-level=2", "-o", str(empty_out),
                 str(rust_artifacts["empty"]["src_path"])],
                verify_empty_build),
        }
        floor_times = time_subprocess_jobs(floor_jobs, args.samples, args.warmup, env=env)
        floors = {label: summarize(vals) for label, vals in floor_times.items()}

    data = {
        "samples": args.samples,
        "warmup": args.warmup,
        "machine": machine_info(rustc_version),
        "nova_artifacts": nova_artifacts,
        "rust_artifacts": {
            k: {kk: vv for kk, vv in v.items() if kk != "src_path"}
            for k, v in rust_artifacts.items()
        },
        "inprocess": inprocess,
        "subprocess": subprocess_wall,
        "floors": floors,
    }
    results_md = render_results(data)

    print("Nova compile-time comparison: src/checker parse+check (no artifact) vs "
          "src/codegen -O0 to ELF bytes vs rustc -O2 full compile+link. Scopes of "
          "work differ -- see bench/COMPILE-RESULTS.md caveats. Rust has no "
          "in-process row; startup floors are never subtracted.")
    print("")
    print("In-process compile work (PERF-COMP, startup excluded; Nova only):")
    print("| benchmark | n | p50_ms | p95_ms | min_ms | max_ms | mean_ms |")
    print("|---|---:|---:|---:|---:|---:|---:|")
    for wl in ("fib22", "loopsum50k"):
        ip = inprocess[wl]
        print(fmt_table_row(f"{wl} - Nova checker parse-only", ip["parse"]))
        print(fmt_table_row(f"{wl} - Nova checker parse+check", ip["parsecheck"]))
        print(fmt_table_row(f"{wl} - Nova codegen to ELF bytes", ip["codegen"]))
    print("")
    print("Subprocess wall (PERF-COMP; startup + work, rustc incl. link):")
    print("| benchmark | n | p50_ms | p95_ms | min_ms | max_ms | mean_ms |")
    print("|---|---:|---:|---:|---:|---:|---:|")
    for wl in ("fib22", "loopsum50k"):
        sp = subprocess_wall[wl]
        print(fmt_table_row(f"{wl} - Nova checker CLI", sp["checker_cli"]))
        print(fmt_table_row(f"{wl} - Nova codegen CLI", sp["codegen_cli"]))
        print(fmt_table_row(f"{wl} - Rust rustc -O2", sp["rustc"]))
    print("")
    print("Startup floors (references only, never subtracted):")
    print("| benchmark | n | p50_ms | p95_ms | min_ms | max_ms | mean_ms |")
    print("|---|---:|---:|---:|---:|---:|---:|")
    print(fmt_table_row("python3 -c \"\" wall", floors["python_empty"]))
    print(fmt_table_row("rustc --version wall", floors["rustc_version"]))
    print(fmt_table_row("rustc -O2 empty-main compile+link wall", floors["rustc_empty"]))

    if not args.no_write:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(results_md, encoding="utf-8")
        print(f"wrote {args.output}", file=sys.stderr)
    else:
        print(f"(COMPILE-RESULTS.md not written; --output would be {args.output})",
              file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

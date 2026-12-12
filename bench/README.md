# Nova benchmarks -- index

> **No file indexed here supports a claim that Nova is faster than
> Python, Rust, or anything else.** There is no production Nova
> compiler in this repo (see "Status (honest)" in `../README.md`).
> The five result files measure five different, narrower things:
> a Python tree-walk oracle, a naive subset codegen against
> `rustc -O2`, the compile-time cost of ~10-line programs where
> startup dominates, parse/check/codegen scaling with program size
> (100 / 1k / 10k lines), and a no-cache checker vs an incremental
> cache over a 100-file corpus. Read the per-file caveats before
> quoting any number; the short version is in
> [Caveats](#caveats) below.

All runs: single machine (`mobilis`, AMD Ryzen 7 7435HS, x86_64,
Linux 7.3.6-zen1-1-zen; details per file), `n=25` samples per
benchmark with 3 warmups excluded in all files except
`SCALING-RESULTS.md` (`n=7`, warmup excluded: 2, per its header),
nearest-rank percentiles, no CPU pinning / governor control.
p50 = median (`p50_ms` column).

## Files

| file | generator | what it actually compares | generated |
|---|---|---|---|
| [`RESULTS.md`](RESULTS.md) | `python3 bench/compare.py` | Nova **oracle** (`src/oracle`, Python tree-walk interpreter) vs CPython vs Rust (compiled, batch-timed internally). Plus hand-assembled ELF hello startup. | 2026-12-11T01:15:34Z |
| [`CODEGEN-RESULTS.md`](CODEGEN-RESULTS.md) | `python3 bench/compare_codegen.py` | Naive subset **codegen** (`src/codegen`, real x86-64 ELF) vs Rust `-O2`, batched compute rows (primary). Single-shot rows are startup-dominated (secondary). | 2026-12-12T05:43:33Z |
| [`COMPILE-RESULTS.md`](COMPILE-RESULTS.md) | `python3 bench/compare_compile.py` | Compile time: Nova checker parse / parse+check / codegen (in-process, startup excluded) and subprocess walls (`python3 -m checker` / `-m codegen` / `rustc -O2`), vs startup floors. | 2026-12-11T03:48:19Z |
| [`SCALING-RESULTS.md`](SCALING-RESULTS.md) | `python3 bench/scaling.py` | Parse / check / codegen vs program size (100 / 1k / 10k lines; in-process and subprocess-wall tables kept separate). | 2026-12-11T06:48:13Z |
| [`INCREMENTAL-RESULTS.md`](INCREMENTAL-RESULTS.md) | `python3 bench/compare_incremental.py` | No-cache checker vs incremental cache (warm, and 1-file edit) over a 100-file corpus, in-process. | 2026-12-11T07:01:54Z |

Reproduce:

```sh
python3 bench/compare.py            # writes bench/RESULTS.md
python3 bench/compare_codegen.py    # writes bench/CODEGEN-RESULTS.md
python3 bench/compare_compile.py    # writes bench/COMPILE-RESULTS.md
python3 bench/scaling.py            # writes bench/SCALING-RESULTS.md
python3 bench/compare_incremental.py # writes bench/INCREMENTAL-RESULTS.md
```

The defaults are `n=25, warmup=3` except for `scaling.py`
(`n=7, warmup=2, sizes 100/1000/10000` -- see its "Reproduce"
section); see the "Reproduce" section of each result file for
options. Rust rows need `rustc` / `cargo` on PATH as noted per
file.

**Cross-file warning:** do not compare p50s across files as if they
shared one methodology. E.g. `RESULTS.md` Rust compute rows exclude
process startup (internal `Instant` batch timing, batch/reps),
while `CODEGEN-RESULTS.md` rows are harness-side subprocess wall
divided by reps (startup amortised, not excluded). The tables below
keep each file's rows under its own heading for that reason.
`SCALING-RESULTS.md` also uses a different sample count (`n=7`,
warmup excluded: 2) from the other four files (`n=25`, warmup
excluded: 3).

## p50 numbers (exact, transcribed from the result files)

### 1. `RESULTS.md` -- oracle vs Python / Rust (PERF-RUN; startup PERF-COLD)

Workloads: `fib(22) = 17711`, sum `1..50000 = 1250025000`,
`s = s + "x"` x10000 (final length 10000). Oracle is CPython
tree-walking a subset (i64/bool/string, checked-i64 traps,
1,000,000-step fuel); it is not compiled Nova.

| benchmark | p50_ms |
|---|---:|
| fib22 - Nova oracle (Python tree-walk interpreter) | 292.1837 |
| fib22 - Python (CPython) | 1.7833 |
| fib22 - Rust (compiled, batch-averaged) | 0.0381 |
| loopsum50k - Nova oracle (Python tree-walk interpreter) | 227.5492 |
| loopsum50k - Python (CPython) | 1.9041 |
| loopsum50k - Rust (compiled, batch-averaged) | 0.0061 |
| strconcat10000 - Nova oracle (Python tree-walk interpreter) | 43.9623 |
| strconcat10000 - Python (CPython) | 0.4346 |
| strconcat10000 - Rust (compiled, batch-averaged) | 0.0107 |
| ELF hello startup (subprocess wall, harness-side) | 0.2163 |
| /bin/true startup (dynamically-linked reference, non-Nova) | 0.5140 |

Descriptive median ratios quoted in the file: oracle was 163.8x
CPython on fib22, 119.5x on loopsum50k, 101.2x on strconcat10000 --
expected for a tree-walk interpreter, and not a statement about
compiled Nova, which does not exist in this repo. The ELF hello
(218 bytes, hand-assembled `write`/`exit` stub from
`tools/elf_emitter.py`) is not compiler output; `/bin/true` is a
dynamically linked reference, not a floor.

### 2. `CODEGEN-RESULTS.md` -- compiled subset vs Rust -O2

Primary rows are **batched** (fib x200, loopsum x1000 per
invocation, one checksum print; p50 = wall/reps per workload).
The codegen is naive by design: locals/params in `[rbp - slot]`
stack slots, `push`/`pop` spill around every binary right-hand
side, results through RAX/RCX, runtime itoa for `print`, no
register allocation, no inlining. The `-O0` rows have no
optimisation at all; the `-O1` rows add literal constant folding
plus binary-op peepholes (immediate/simple RHS without the spill)
only. Rust is `rustc -C opt-level=2` with `black_box` per call.

| benchmark | p50_ms | p95_ms |
|---|---:|---:|
| fib22 x200 - Nova codegen -O0 (naive ELF, per-workload) | 0.1132 | 0.1160 |
| fib22 x200 - Nova codegen -O1 (fold+peephole, per-workload) | 0.1112 | 0.1160 |
| fib22 x200 - Rust -O2 (per-workload, batch-averaged) | 0.0454 | 0.0484 |
| loopsum50k x1000 - Nova codegen -O0 (naive ELF, per-workload) | 0.0589 | 0.0625 |
| loopsum50k x1000 - Nova codegen -O1 (fold+peephole, per-workload) | 0.0457 | 0.0473 |
| loopsum50k x1000 - Rust -O2 (per-workload, batch-averaged) | 0.0067 | 0.0073 |

File-quoted descriptive ratios: fib batched Nova codegen -O0 p50
was **2.49x** the Rust -O2 p50 (shorthand: ~2.5x slower); -O1 was
**2.45x** and 1.02x faster than its own -O0 in the same run.
Loopsum batched -O0 was **8.79x** the Rust -O2 p50 (shorthand:
~8.8x slower); -O1 was **6.81x** and 1.29x faster than its own
-O0. These measure current codegen maturity against an
optimising compiler, not Nova language performance.

Batched invocation walls (startup inspection; p50 = per-workload
x reps): fib22 batch wall - Nova codegen -O0 22.6329 ms, -O1
22.2362 ms, Rust -O2 9.0843 ms; loopsum50k batch wall - Nova
codegen -O0 58.9113 ms, -O1 45.6631 ms, Rust -O2 6.7033 ms.

Single-shot rows exist in the file (fib22: Nova -O0 0.3374 ms,
-O1 0.3484 ms vs Rust 0.8041 ms; loopsum50k: Nova -O0 0.2652 ms,
-O1 0.2419 ms vs Rust 0.7350 ms) but are **startup-dominated**
(static ~0.5 KB Nova ELF vs dynamically linked ~0.4 MB Rust PIE)
and must not be quoted as compute ratios.

### 3. `COMPILE-RESULTS.md` -- compile wall dominated by startup

Three toolchains, three scopes of work: checker parse+check
(diagnostics only, no artifact), codegen `-O0` (re-parses, lowers
i64 subset to static ELF bytes, no checker run), and
`rustc -C opt-level=2` (full front end + LLVM + link to a
dynamically linked PIE). In-process Nova rows exclude startup;
subprocess rows include it. No floor is ever subtracted.

In-process (PERF-COMP, startup excluded; Nova only):

| benchmark | p50_ms |
|---|---:|
| fib22 - Nova checker parse-only (in-process) | 0.1366 |
| fib22 - Nova checker parse+check (in-process) | 0.1759 |
| fib22 - Nova codegen to ELF bytes (src/codegen -O0, in-process) | 0.2573 |
| loopsum50k - Nova checker parse-only (in-process) | 0.1231 |
| loopsum50k - Nova checker parse+check (in-process) | 0.1443 |
| loopsum50k - Nova codegen to ELF bytes (src/codegen -O0, in-process) | 0.2155 |

Subprocess wall (PERF-COMP; startup + work):

| benchmark | p50_ms |
|---|---:|
| fib22 - Nova checker CLI wall (python3 -m checker) | 45.8866 |
| fib22 - Nova codegen CLI wall (python3 -m codegen, incl. file write) | 62.8240 |
| fib22 - Rust rustc -O2 wall (compile+link) | 66.0661 |
| loopsum50k - Nova checker CLI wall (python3 -m checker) | 45.9382 |
| loopsum50k - Nova codegen CLI wall (python3 -m codegen, incl. file write) | 62.4364 |
| loopsum50k - Rust rustc -O2 wall (compile+link) | 63.9087 |

Startup floors (references only):

| benchmark | p50_ms |
|---|---:|
| python3 -c "" wall (interpreter floor) | 11.1390 |
| rustc --version wall (trivial driver invocation) | 12.0810 |
| rustc -O2 empty-main compile+link wall (fixed pipeline floor) | 58.5729 |

Why "dominated by startup": the empty-main `rustc -O2` floor
(58.5729 ms) is 0.89x the fib22 rustc wall and 0.92x the
loopsum50k rustc wall -- the fixed driver/LLVM/link pipeline
floor, on ~10-line programs. Symmetrically, Nova CLI walls were
260.9x / 244.2x (fib) and 318.4x / 289.7x (loopsum) their
in-process counterparts (checker / codegen): Python
startup/imports dominate. Per-line or per-function scaling
cannot be inferred from these programs.

### 4. `SCALING-RESULTS.md` -- parse / check / codegen vs program size

Programs are many independent, identical-shape i64 functions (no
cross-function calls except `main` -> `f0000`), at nominal sizes
100 / 1k / 10k lines. The four stages do different amounts of work
(oracle parse-only discards types/effects; checker parse+check
produces diagnostics only; codegen re-parses and lowers an i64-only
subset to ELF bytes; the Rust row's subprocess wall includes the
`nova-parser` binary printing the entire CST in pretty `Debug`
format, with stdout sent to `/dev/null` during timing -- not pure
parse time). In-process and subprocess-wall rows are separate
tables in the file, and no startup floor is subtracted anywhere.

In-process (PERF-COMP, startup excluded):

| benchmark | p50_ms |
|---|---:|
| 100 (100 lines) - oracle parse-only (in-process) | 2.1782 |
| 100 (100 lines) - Python checker parse+check (in-process) | 3.0842 |
| 100 (100 lines) - codegen compile to ELF bytes (src/codegen -O0, in-process) | 9.0982 |
| 1k (1000 lines) - oracle parse-only (in-process) | 22.7378 |
| 1k (1000 lines) - Python checker parse+check (in-process) | 31.7957 |
| 1k (1000 lines) - codegen compile to ELF bytes (src/codegen -O0, in-process) | 97.4500 |
| 10k (10000 lines) - oracle parse-only (in-process) | 242.9633 |
| 10k (10000 lines) - Python checker parse+check (in-process) | 357.3657 |
| 10k (10000 lines) - codegen compile to ELF bytes (src/codegen -O0, in-process) | 1152.3135 |

Subprocess wall (PERF-COMP; startup + work):

| benchmark | p50_ms |
|---|---:|
| 100 (100 lines) - Rust parser binary wall (stdout=/dev/null) | 14.0207 |
| 100 (100 lines) - oracle parse-only wall (python3 -c snippet) | 54.2552 |
| 100 (100 lines) - Python checker CLI wall (python3 -m checker) | 51.5874 |
| 100 (100 lines) - codegen CLI wall (python3 -m codegen, incl. file write) | 78.7440 |
| 1k (1000 lines) - Rust parser binary wall (stdout=/dev/null) | 127.5341 |
| 1k (1000 lines) - oracle parse-only wall (python3 -c snippet) | 76.6602 |
| 1k (1000 lines) - Python checker CLI wall (python3 -m checker) | 82.7129 |
| 1k (1000 lines) - codegen CLI wall (python3 -m codegen, incl. file write) | 166.9602 |
| 10k (10000 lines) - Rust parser binary wall (stdout=/dev/null) | 1261.1660 |
| 10k (10000 lines) - oracle parse-only wall (python3 -c snippet) | 298.4335 |
| 10k (10000 lines) - Python checker CLI wall (python3 -m checker) | 384.1918 |
| 10k (10000 lines) - codegen CLI wall (python3 -m codegen, incl. file write) | 1167.4501 |

File-quoted in-process p50 scaling ratios (descriptive medians of
this run only): oracle parse-only 100->1k: 10.44x, 1k->10k: 10.69x;
Python checker parse+check 100->1k: 10.31x, 1k->10k: 11.24x;
codegen compile to ELF bytes 100->1k: 10.71x, 1k->10k: 11.82x.
Scaling here is scaling in declaration count/lines for this
workload shape only.

### 5. `INCREMENTAL-RESULTS.md` -- no-cache checker vs incremental cache

In-process over a 100-file corpus, with no daemon, watcher or
subprocess in the harness. "Cold" in the file means no-cache (a
warm process), not cold-process. The incremental rows are the
`src/incremental` skeleton measured in the file (PERF-INC); the
checker rows are PERF-COLD class in the no-cache sense.

| benchmark | p50_ms |
|---|---:|
| checker check all, cold/no-cache | 32.7666 |
| incremental cache warm, unchanged | 0.0340 |
| 1-file edit, naive recheck all | 32.7736 |
| 1-file edit, incremental recheck all (supplementary) | 3.6683 |

File-quoted descriptive median ratios: warm-cache p50 /
no-cache p50 = 0.0010x on this corpus/machine; 1-file-edit naive
p50 / no-cache p50 = 1.00x; 1-file-edit incremental p50 /
1-file-edit naive p50 = 0.11x (supplementary row).

Engine stats in the file: demands are linear, not O(N^2) -- 0
demands on the warm round (`computed` = 0) and 301 on the
1-file-edit round (`computed` = 2, supplementary) at N=100. The
file documents the previous design as the O(N^2) bug: every
`check` re-demanded `index`, which re-demanded every `interface`
(O(N^2) demands, 10,300 at N=100, plus a SHA-256 fingerprint and
JSON decode per demand), and that shape measured ~15x slower
than the naive recheck on this corpus. In the current design
the `index` is built once per corpus revision (demanding only
changed files' `interface` queries, reusing cached results for
unchanged files), repeat demands within a round hit a per-round
memo, and an unchanged, unpoisoned revision is served with zero
engine demands, as the file's caveat describes.

**Check current status by running the tests.** The table above
transcribes `INCREMENTAL-RESULTS.md` as generated
(2026-12-11T07:01:54Z); check `src/incremental`'s current status
by running its tests from the repo root (command per
`../src/incremental/README.md`):

```sh
PYTHONPATH=src python3 -m unittest discover -s src/incremental/tests -v
```

## Caveats

Consolidated from the "Caveats" section of each file -- those
sections are authoritative; this is a summary.

- **Oracle != compiled Nova** (`RESULTS.md`): the oracle is a
  Python tree-walk over a subset; its numbers describe CPython
  tree-walk overhead. Types/effects are parsed and discarded.
  String-concat rows also conflate differing stdlib growth
  strategies (Rust `String + &str` may reuse its allocation;
  CPython `str + str` allocates).
- **Codegen != production compiler** (`CODEGEN-RESULTS.md`):
  naive i64-only subset (<= 6 params, direct calls/recursion),
  stack slots + spill-everywhere, no register allocation, no
  inlining; `-O0` has no optimisation and `-O1` adds only literal
  constant folding + spill peepholes. Its arithmetic has **no
  checked-overflow traps** (unlike oracle/spec), so its numbers
  are optimistic relative to spec semantics; no workload here
  overflows i64, so checksums are unaffected.
- **rustc -O2 may not run a literal scalar loop**: at opt-level 2
  it may inline/vectorise/strength-reduce (loopsum may become a
  closed form). Checksums/stdout are verified on every run, but
  the instruction stream need not match the source loop.
- **Compile rows compare different scopes of work**
  (`COMPILE-RESULTS.md`): diagnostics-only vs ELF emission vs
  full LLVM+link; warm caches (PERF-COMP is warm-start wall, not
  cold-cache); Rust has no in-process row. Startup floors are
  references only -- never subtracted.
- **Scaling covers one workload shape** (`SCALING-RESULTS.md`):
  many independent, identical-shape i64 functions; in-process and
  subprocess-wall rows are kept separate; the Rust row's wall
  includes printing the entire CST (stdout to `/dev/null` during
  timing), so it is not pure parse time. Its ratios are
  descriptive medians of that run only.
- **Incremental file documents a previous O(N^2) demand shape**
  (`INCREMENTAL-RESULTS.md`): in-process only (no daemon, watcher
  or subprocess), "cold" means no-cache in a warm process. The
  previous design (every `check` re-demanding `index`, which
  re-demanded every `interface`) measured ~15x slower than the
  naive recheck on this corpus; the file's current engine stats
  are linear (0 demands warm, 301 on the supplementary 1-file
  edit). Check `src/incremental`'s current status by running its
  tests (see section 5).
- **Single-machine microbenchmarks**: no pinning/governor/
  isolation; treat small differences as noise. All ratios are
  descriptive ratios of this run's medians on this machine.
  No PERF budget ID publishes numeric ceilings, so no pass/fail
  verdict against a ceiling is claimed in any file.

## What would need to happen before any "faster" claim

A claim of the form "Nova (compiled) is faster than X" would
need, at minimum:

1. **A production Nova compiler artifact to benchmark** --
   not the Python oracle and not the naive subset codegen.
2. **Register allocation.** Today every local/param lives in an
   `[rbp - slot]` stack slot and every binary RHS pays a
   `push`/`pop` spill through RAX/RCX. Removing that memory
   traffic is the largest known gap vs `-O2` output; until it
   exists, the 2.49x / 8.79x batched (-O0) gaps above are
   expected, not anomalous.
3. **Inlining (and comparable optimisation).** Rust -O2 inlines
   small callees (e.g. the batched `loopsum` fn) and may
   strength-reduce/vectorise loops. A fair claim needs either
   Nova-side inlining/optimisation of comparable effect, or a
   comparison explicitly restricted to the same optimisation
   level on both sides.
4. **Checked-traps cost paid honestly.** Spec/oracle semantics
   trap on i64 overflow; the current codegen emits raw hardware
   arithmetic. Adding checked arithmetic (compare-and-trap per
   operation, or equivalent) will slow the Nova side. Any
   future number must include that cost -- or compare against a
   Rust baseline with explicitly matching overflow semantics
   (`wrapping_add` vs checked), disclosed either way.
5. **A workload beyond the i64 subset.** Strings, effects,
   borrows, and the full type system are not compiled by
   `src/codegen` today; performance claims for the language
   need compiled implementations of those features, benchmarked
   on representative programs, not only fib/loopsum.
6. **Methodology that can carry the claim:** batched rows as
   primary (single-shot rows are startup/linkage comparisons),
   startup floors reported but never subtracted, semantic parity
   (checksums + overflow behaviour) verified per sample, and
   repetition across machines/runs rather than one
   single-machine microbenchmark session.

Until then the honest summary of this directory is: the oracle
is ~100-160x slower than CPython (it is an interpreter), the
naive codegen -O0 is 2.49x (fib) and 8.79x (loopsum) slower than
Rust -O2 per batched workload (-O1: 2.45x / 6.81x), and compile
walls on trivial programs are dominated by toolchain startup on
both sides. The
scaling file's ratios (section 4) are descriptive medians for its
independent-function workload only, and the incremental file
(section 5) documents a previous O(N^2) demand shape that
measured ~15x slower than the naive recheck, with linear demands
in its current engine stats -- check `src/incremental`'s current
status by running its tests.

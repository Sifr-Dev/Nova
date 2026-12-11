# Nova benchmarks -- index

> **No file indexed here supports a claim that Nova is faster than
> Python, Rust, or anything else.** There is no production Nova
> compiler in this repo (see "Status (honest)" in `../README.md`).
> The three result files measure three different, narrower things:
> a Python tree-walk oracle, a naive subset codegen against
> `rustc -O2`, and the compile-time cost of ~10-line programs where
> startup dominates. Read the per-file caveats before quoting any
> number; the short version is in [Caveats](#caveats) below.

All runs: single machine (`mobilis`, AMD Ryzen 7 7435HS, x86_64,
Linux 7.3.6-zen1-1-zen; details per file), `n=25` samples per
benchmark, 3 warmups excluded, nearest-rank percentiles, no CPU
pinning / governor control. p50 = median (`p50_ms` column).

## Files

| file | generator | what it actually compares | generated |
|---|---|---|---|
| [`RESULTS.md`](RESULTS.md) | `python3 bench/compare.py` | Nova **oracle** (`src/oracle`, Python tree-walk interpreter) vs CPython vs Rust (compiled, batch-timed internally). Plus hand-assembled ELF hello startup. | 2026-12-11T01:15:34Z |
| [`CODEGEN-RESULTS.md`](CODEGEN-RESULTS.md) | `python3 bench/compare_codegen.py` | Naive subset **codegen** (`src/codegen`, real x86-64 ELF) vs Rust `-O2`, batched compute rows (primary). Single-shot rows are startup-dominated (secondary). | 2026-12-11T02:33:58Z |
| [`COMPILE-RESULTS.md`](COMPILE-RESULTS.md) | `python3 bench/compare_compile.py` | Compile time: Nova checker parse / parse+check / codegen (in-process, startup excluded) and subprocess walls (`python3 -m checker` / `-m codegen` / `rustc -O2`), vs startup floors. | 2026-12-11T03:48:19Z |

Reproduce:

```sh
python3 bench/compare.py            # writes bench/RESULTS.md
python3 bench/compare_codegen.py    # writes bench/CODEGEN-RESULTS.md
python3 bench/compare_compile.py    # writes bench/COMPILE-RESULTS.md
```

Each script's defaults are `n=25, warmup=3`; see the "Reproduce"
section of each result file for options. Rust rows need `rustc` /
`cargo` on PATH as noted per file.

**Cross-file warning:** do not compare p50s across files as if they
shared one methodology. E.g. `RESULTS.md` Rust compute rows exclude
process startup (internal `Instant` batch timing, batch/reps),
while `CODEGEN-RESULTS.md` rows are harness-side subprocess wall
divided by reps (startup amortised, not excluded). The tables below
keep each file's rows under its own heading for that reason.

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
register allocation, no inlining, no optimisation. Rust is
`rustc -C opt-level=2` with `black_box` per call.

| benchmark | p50_ms |
|---|---:|
| fib22 x200 - Nova codegen (naive ELF, per-workload) | 0.1181 |
| fib22 x200 - Rust -O2 (per-workload, batch-averaged) | 0.0461 |
| loopsum50k x1000 - Nova codegen (naive ELF, per-workload) | 0.0580 |
| loopsum50k x1000 - Rust -O2 (per-workload, batch-averaged) | 0.0067 |

File-quoted descriptive ratios: fib batched Nova codegen p50 was
**2.56x** the Rust -O2 p50 (shorthand: ~2.6x slower); loopsum
batched was **8.66x** the Rust -O2 p50 (shorthand: ~8.6x slower).
These measure current codegen maturity against an optimising
compiler, not Nova language performance.

Batched invocation walls (startup inspection; p50 = per-workload
x reps): fib22 batch wall - Nova codegen 23.6282 ms, Rust -O2
9.2126 ms; loopsum50k batch wall - Nova codegen 57.9891 ms,
Rust -O2 6.6928 ms.

Single-shot rows exist in the file (fib22: Nova 0.3676 ms vs
Rust 0.8728 ms; loopsum50k: Nova 0.2736 ms vs Rust 0.7778 ms) but
are **startup-dominated** (static ~0.5 KB Nova ELF vs dynamically
linked ~0.4 MB Rust PIE) and must not be quoted as compute ratios.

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
  inlining, no optimisation. Its arithmetic has **no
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
   exists, the 2.56x / 8.66x batched gaps above are expected,
   not anomalous.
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
naive codegen is 2.56x (fib) and 8.66x (loopsum) slower than
Rust -O2 per batched workload, and compile walls on trivial
programs are dominated by toolchain startup on both sides.

# Nova — State Audit (2026-12-12) and Logical Next Steps

Evidence-based snapshot. Claims below were verified by running commands on
2026-12-12 (see "Verify" at the end). Anything not listed as working is
either a subset, a sketch, or not implemented — this file says which.

## 1. What exists (committed, pushed, public)

Remote: `https://github.com/Sifr-Dev/Nova` (**public** — Actions free).
CI: `.github/workflows/conformance.yml` — all 3 jobs green on run
48946707272 (test-and-corpus, python-full 1246 tests, rust-crates).
Local mirror: `python3 tools/ci_gates.py` (10 gates).

| Area | State | Evidence |
|---|---|---|
| Spec | GRAMMAR.md normative-ish; SPEC-0001 is a draft decision log, downgraded honestly in proofs/REVIEW.md | `spec/GRAMMAR.md`, `spec/SPEC-0001.md` |
| Rust lexer | Real Unicode 17.0.0 XID/NFC tables (generated via Perl UCD), lossless CST, 45 tests, `-D warnings` clean | `src/lexer`, `cargo test` |
| Rust parser | CST, traits/impl/mod, dyn, indexed types, fuzz 11,903 cases no panic | `src/parser`, 43 tests |
| Python oracle | Tree-walk interpreter, 210 tests, runs 10/10 first10 programs byte-exact | `src/oracle` |
| Python checker | Types/effects/borrows/structs/traits/exhaustiveness, 151 tests | `src/checker` |
| Python codegen | i64+structs/enums/match/arrays/for to direct ELF, checked traps, `-O1` folding; fib/loopsum within 2.5×/6.8× of Rust `-O2` (batched) | `src/codegen`, `bench/CODEGEN-RESULTS.md` |
| MIR | Lowering+verifier+interp, const-fold/CSE/DCE, LICM/inline (O1 pipeline), 125 tests | `src/mir` |
| S0 seed (Rust) | Narrowed compiler: widths, structs, arrays, strings, enums/match/Result, for/defer, file IO, bump alloc; 33 tests. **Not frozen F0** (no modules/generics/traits/spawn/refs) | `src/s0seed` |
| S1 (Nova source) | Stage-1 asm/elf/buffer modules compile under s0seed; parser/checker/codegen stages not yet ported | `src/s1/` |
| Conformance | 113 fixtures (50 legal/63 illegal), Gate0 signed (Ed25519, public key committed), 250 disguise variants | `conformance/`, `nova_conformance gate` all PASS |
| Scheduler/tools | Deterministic scheduler, race/effect/security audits, LSP, REPL, debugger, formatter (wrap/trailing-comma/import-sort), codemod, pkg validator, NVIF trace codec, site builder, VS Code grammar | `src/runtime`, `tools/` |
| Proofs | Lean 4.36 universal i64 trap characterizations (add/sub/mul/neg/div/mod/shift, kernel-checked); Z3 140/140 unsat rows (derived headlines labelled); Python exhaustive corpus 1232/1232; lexer losslessness + formatter idempotence property tests | `proofs/` |
| Incremental | CAS query cache: warm 0.034ms vs naive 32.8ms (100 files), edit 3.67ms, computed==2 on edit | `src/incremental`, `bench/INCREMENTAL-RESULTS.md` |

Test totals (local, 2026-12-12): Python suite **1246 tests OK** (38 xfailed
engine-consistency pins), Rust lexer 45, parser 47, s0seed 33.

## 2. Honest gaps (the debt swarming created)

1. **Five lexers, three parsers, two codegens.** Rust lexer+parser are the
   only lossless/CST-canonical frontends. Python oracle/checker/codegen each
   re-implement lexing/parsing (lossy, subset). S0seed has its own Rust
   lexer/parser. They agree on the tested subset by differential tests, but
   every language change must be made in 3–5 places. This is the #1 risk.
2. **No single compiler.** The Python codegen is the most complete compiler
   but is a Python prototype (slow oracle, subset checker). S0seed is the
   bootstrap path but narrowed. S1 (Nova rewriting itself) is at stage 1/8.
3. **Checker < oracle/codegen coverage.** Checker rejects/supported subset
   differs (engine-consistency: 9 legal fixtures both-accept today, rest
   pinned mismatches). First10 checker pass rate is low (`docs/CLI-STATUS.md`).
4. **Performance is prototype-grade.** Compiled subset is 2.5–6.8× off Rust
   `-O2` on microbenchmarks; oracle is ~100× off CPython. No register
   allocation in either codegen. Any "fastest" claim today would be false.
5. **Effects/modules/generics are spec-heavy, implementation-light** in the
   Rust track (s0seed parses `!{}` but does not enforce; no generics/traits
   execution). The Python track enforces more but is not the bootstrap.
6. **Proofs are narrow.** Lean/Z3/Python corpora cover i64 numerics
   exhaustively; memory safety/race/effect soundness are proof sketches
   with mechanized tests for subsets (`proofs/SOUNDNESS.md`), not verified.

## 3. Logical next steps (in order — convergence before more breadth)

Swarm rule from now on: parallel agents only for *independent files with
executable tests*. One owner per file. No new parallel re-implementations.

1. **Freeze the frontend contract.** Rust parser CST + GRAMMAR.md is the
   single syntax truth. Python oracle/checker/codegen parsers become
   *consumers* of a shared JSON CST dump (or are deleted once Rust checker
   exists). Immediate: emit CST JSON from Rust parser; make Python checker
   accept it behind a flag; differential-test the two checker paths.
2. **Green-everywhere gate.** Every change lands only if local
   `ci_gates.py` 10/10 AND GitHub Actions green on push. Add the Rust
   crates to the same GH job matrix already present; keep public repo.
3. **S0 → frozen F0.** Close s0seed gaps in BOOTSTRAP order: modules/use,
   refs/borrows, generics-free traits are *not* F0 — F0 needs: multi-file,
   argv/file builtins per BUILTIN-IO, interpolation, char/Bytes distinct,
   effect enforcement. Each feature: e2e test + oracle differential.
4. **S1 port stages 2–5** (lexer→parser→checker→codegen in Nova, per
   `src/s1/README.md`), differential vs s0seed at each stage, then
   fixpoint rehearsal `tools/bootstrap_fixpoint.py` (S1==S2==S3 sha256).
5. **One codegen.** Decide: extend Python codegen (fast to finish, slow
   runtime) vs port its semantics into s0seed/S1 (bootstrap-correct).
   Recommendation: s0seed/S1 track is canonical for shipping; Python
   codegen stays as the differential reference until S1 codegen passes
   the same 154-test suite, then delete the Python one.
6. **Checker convergence.** Port Python checker rules (151 tests are the
   spec) into the Rust/S1 checker incrementally, fixture by fixture,
   using engine-consistency mismatches as the worklist (9 supported →
   50 legal both-accept is the measurable goal).
7. **Performance after correctness.** Register allocation for the S1
   codegen loop path, then re-run `bench/compare_codegen.py`; only then
   may any comparative claim be made, with PERF IDs and REF-1 caveats.
8. **Proofs where they pay.** Extend Lean from numerics to (a) lexer
   losslessness on the Rust token model, (b) formatter idempotence on a
   core subset. Keep Z3/Python corpora as regression nets, not theorems.

Explicit non-goals until 1–4 land: new language features, new tools,
new parallel implementations of existing components.

## Verify

```
PYTHONPATH=src python3 -m unittest discover -s tests   # 1246 OK
cargo test --manifest-path src/lexer/Cargo.toml         # 45 OK
cargo test --manifest-path src/parser/Cargo.toml        # 47 OK
cargo test --manifest-path src/s0seed/Cargo.toml        # 33 OK
python3 tools/ci_gates.py                               # 10/10
gh run list -R Sifr-Dev/Nova -L 1                       # latest: success
```

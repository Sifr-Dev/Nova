<p align="center"><img src="assets/brand/product.svg" alt="Nova" width="64" height="64"></p>

# Nova

**Target:** Nova is designed as a deterministic-by-design systems language:
properties other languages leave to convention are to be decided by the
language itself — a closed effect set, errors as values, structured
concurrency with no detached tasks, checked numerics that trap instead of
wrapping, and a bootstrap that would emit a direct, deterministic ELF instead
of depending on a linker/LLVM artifact chain. The planned endgame is a
self-hosting compiler whose output is a fixpoint: S1 == S2 == S3 by SHA-256
(roadmap target; no generation has been produced — see Status below).

> **Status: bootstrap / design phase — not a language release.** Pieces run
> today (Rust front-end crates, Python oracle/checker/scheduler skeletons,
> NVIF reference, a subset codegen that emits strict-profile
> ELF, and the conformance runner), but there is no production Nova compiler,
> no frozen-F0 S0 seed compiler yet (a pre-freeze, narrowed seed exists at
> [`src/s0seed/`](src/s0seed/README.md)), and no S1 self-hosting yet. See
> [Status](#status-honest) for exactly what passes and what does not,
> verified 2026-12-11.

Canonical decisions live in [`spec/SPEC-0001.md`](spec/SPEC-0001.md), a draft
decision log (not yet a conflict-resolution authority; REVIEW P-01): later
documents should cite its IDs and not restate values divergently. Surface
syntax is [`spec/GRAMMAR.md`](spec/GRAMMAR.md)
(where old slice specs disagree with the grammar, the grammar wins); every
diagnostic code is registered in [`spec/DIAGNOSTICS.md`](spec/DIAGNOSTICS.md).

## Pitch

Most toolchains ask you to trust a long chain — source, assembler, linker,
runtime loader — and then debug whatever nondeterminism falls out. Nova
removes links from that chain by construction:

```nova
pub fn fetch_pair(ch: Chan<i64>) -> Result<i64, str> !{ThreadSpawn, Suspend, sync} {
    scope {
        let handle: Handle<i64> = spawn {
            shield {
                recv(ch)
            }
        };
        let total = select {
            recv(ch) => Ok(handle.join()),
            _ => Err("timeout"),
        }?;
        Ok(total)
    }
}
```

(Grammar-canonical worked example from
[`spec/GRAMMAR.md`](spec/GRAMMAR.md) §10; schematic in its
channel/stdlib details.)

- **Effects are explicit and closed.** A signature ends with a trailing
  `!{...}` set drawn from a fixed atom list. If a function can touch the
  filesystem, the signature says so; subtyping is by subset. No algebraic
  handlers in v1.
- **Errors cannot be ignored or thrown.** Fallible APIs return must-use
  `Result<T, E>`; `?` propagates and `fail e;` produces an error early.
  There is no try/catch/throw/raise.
- **Concurrency is structured (Model B).** Work runs in `scope {}`; the
  only task creation is `spawn { block }` inside a scope, returning a
  scope-bound `Handle<T>` consumed by `handle.join()`. No `async fn`, no
  `await`, no detached tasks. Channels are bounded, `select` is fair, and
  the v1 design specifies a deterministic single-worker cooperative scheduler
  (today only a Python simulator of a subset exists) — work-stealing is
  excluded in v1 pending a replay-determinism proof (unproven either way).
- **Numerics never silently wrap.** Literal overflow is a compile error;
  runtime overflow/division-by-zero/bad shift traps with exit 101.
  Wrapping exists only as explicitly named `wrapping_*` / `checked_*` /
  `saturating_*` operations.
- **Memory is classified, not ambient.** Every allocation site belongs to
  exactly one heap domain (see [`spec/SPEC-ALLOCATORS.md`](spec/SPEC-ALLOCATORS.md));
  the v1 gate requires `UnknownHeap sites=0 bytes=0`. No GC, no FFI in v1.
- **Target: the artifact is a pure function of the source.** The bootstrap
  target is a static x86-64 Linux ELF at base `0x400000`: no interpreter, no
  dynamic linking, no build-id, zero padding — identical input should produce
  identical bytes, which is what would make the S1 fixpoint checkable at all.
  Evidenced today for the tiny hand-assembled ELF emitter/stub and,
  for narrowed subsets only, the Python subset codegen and the Rust
  pre-freeze `s0seed` skeleton at [`src/s0seed/`](src/s0seed/README.md)
  (see Status) — not for any production Nova compiler output.
- **Runs leave hash-chained evidence.** NVIF traces
  ([`spec/NVIF.md`](spec/NVIF.md), guide: [`docs/NVIF.md`](docs/NVIF.md))
  are canonical text whose SHA-256 is the trace digest; the binary form
  is a regenerable cache, never a source of truth.

## Canonical decisions

From [`spec/SPEC-0001.md`](spec/SPEC-0001.md) (DLOG-0001 accepted;
DLOG-0002 tiebreak/provisional rows — the grammar resolves the surface
forms of Model B, the `Suspend` atom, and `pub`-only visibility).

| Topic | Canonical | Rejected |
|---|---|---|
| Errors | `Result<T, E>` with `Ok`/`Err`, postfix `?`, lowercase `fail e;`. `?` converts by direct `From<E1> for E2` only (no transitive conversion). `Result` is must-use (NOVA-E001..E007). No try/catch/throw/raise, no exceptions | Error unions `T !E`, `Try`, `throws`, `raise` |
| Effects `!{}` | Trailing `!{...}` after the return type, before the body. Closed set of 23 atoms: the 18 granular atoms `ClockRead EnvRead EnvWrite FsCreate FsDelete FsMetadata FsRead FsWrite IoRead IoWrite NetConnect NetListen NetRecv NetSend ProcessControl ProcessSpawn RandomRead ThreadSpawn`, plus `Suspend` and the retained `alloc`/`panic`/`sync`/`log`. `spawn` charges `ThreadSpawn`; join/recv/send/select charge `sync` and, where they suspend, `Suspend`. Subtyping by subset: inferred ⊆ declared (over-declaration warns). No handlers/`handle`/`perform` in v1 | `effects {...}`, `effects [...]`, `Cap[...]`, `requires`, algebraic handlers, coarse `io`/`fs`/`net`/`clock`/`env` atoms, `async`/`spawn` atoms |
| Async / concurrency (Model B) | **No `async fn`, no prefix/postfix `await`, no builtin `Task<T>`/`Future`.** Ordinary functions only; suspension is the `Suspend` effect atom. Only task creation: `spawn { block }` inside `scope{}`, returning scope-bound `Handle<T>`; `handle.join() !{Suspend}` returns `T`, or the child error / `Cancelled` / `DeadlockError`. No detached tasks; scope exit auto-joins, first undelivered error in spawn order wins. Bounded `chan<T>(capacity: N>0 const)` only, fair `select` with rotated cursor, cooperative cancellation at join/recv/send/sleep/select/scope-exit checkpoints only (`shield{}` suppresses delivery). Deterministic single-worker cooperative scheduler in v1 | `async fn -> Task[T]`, `await`, `task{}`, detached/unbounded tasks, priority `select`, work-stealing in v1 |
| Numerics | Types `i8 i16 i32 i64 i128 u8 u16 u32 u64 u128 f16 f32 f64`; **no `isize`/`usize`, no literal suffixes** (use ascription `let x: u8 = 255;` or conversion `u8(255)`); unconstrained integer defaults to **`i64`**, float to `f64`. Literal overflow = compile error; runtime overflow/div0/bad shift traps (exit 101), never wraps. `f16` is storage-only; strict IEEE, no FMA invention/reassociation | Suffixes, `i32` default, `isize`/`usize` core types |
| Unicode / text | Target pin **Unicode 17.0.0** (lexer currently uses placeholder XID/NFC tables with known divergences; conformance to 17.0.0 UNVERIFIED), UTF-8 source (BOM strip), `char` = scalar, `str` is valid UTF-8 with no normalization invariant, `len(str)` = byte count, identifiers XID + NFC identity (max 255 bytes). **Grapheme segmentation is stdlib-only**, never in core `len` and never syntax | 16.0.0 pin, in-core grapheme counting |
| Formatter | Indent **4**, width **100** scalars, trailing comma always in multiline lists / never single-line, LF, lossless CST, idempotent `F(F(x)) == F(x)`, sorted grouped imports (requirements; current `nova_fmt` tool checks only a subset — see SPEC-0001 Formatter row) | Indent 2, width 120 |
| Visibility | **Module-boundary `pub` only**: `pub` = exported from the containing module, absence = unexported (reachable only in the defining module subtree); a `pub use` facade is capped by module reach. No `pub(crate)`, no `pub(super)`, no other tier | Tiered visibility |
| Statements & ownership | Braces mandatory on all blocks; `;` required after simple statements, forbidden after block statements, newline insignificant, no ASI, empty `;` invalid (SV201/SV202/SV203). `let` immutable / `let mut` mutable place, `&T`/`&mut T`, no user-facing lifetime syntax (region inference), move semantics for non-`Copy`, unified LIFO drop + `defer` stack per scope | Braceless bodies, optional/newline termination, lifetime annotations, GC |
| Bootstrap / ELF | **Direct deterministic ELF only** (v0/v1 target, planned — not yet built): O0 transient C seed → S0 ELF seed (frozen subset F0) → S1 self-hosted → target fixpoint S1 == S2 == S3 by SHA-256 (planned, not achieved; no generation produced). Static x86-64 Linux ELF at base `0x400000`, no interp/dynamic linking/build-id, zero padding. Evidenced today: direct-ELF emission for literal-print programs and the narrowed i64 subsets (Python codegen general-i64 path; Rust `s0seed` pre-freeze skeleton). LLVM is rejected as an artifact (offline differential use only, never the shipped artifact) | LLVM stage / normative artifact output |
| Stdlib & performance | No FFI in v1 (no `extern`, no raw pointers); every fallible API returns `Result<T, E>` with effects declared per signature. PERF budget IDs are reserved; numeric ceilings are unpublished in spec, so every measurement is UNVERIFIED (cite PERF IDs, never bare ms); `UnknownHeap = 0` allocation sites and bytes is a gate requirement for a future compiler audit, not a measured property of this tree | FFI surface, bare-ms performance claims |

Provisional points still labelled as such in SPEC-0001 DLOG-0002 (the
grammar resolves the effect-atom surface above): effect over-declaration
policy (grammar: inferred ⊆ declared, unused declarations warn) and
exactly where the `alloc` atom is charged for collection operations.

### Slice specifications

| Area | Spec |
|---|---|
| Grammar (canonical surface syntax) | [`spec/GRAMMAR.md`](spec/GRAMMAR.md) |
| Bootstrap O0 → S0 → S1 → fixpoint | [`spec/BOOTSTRAP.md`](spec/BOOTSTRAP.md) |
| Allocators / heap domains | [`spec/SPEC-ALLOCATORS.md`](spec/SPEC-ALLOCATORS.md), index: [`conformance/ALLOC-MANIFEST.md`](conformance/ALLOC-MANIFEST.md) |
| Actors | [`spec/actors.md`](spec/actors.md) |
| Parallel `par_map` / `par_reduce` | [`spec/parallel.md`](spec/parallel.md), index: [`conformance/README-actors-par.md`](conformance/README-actors-par.md) |
| Indexed types (`Array`/`Tensor`/`Bytes[N]`) | [`spec/indexed.md`](spec/indexed.md) |
| Text (`Str`/`String`/`Bytes`/`char`) | [`spec/text.md`](spec/text.md) |
| Timers / deadlines / watchdogs | [`spec/timers.md`](spec/timers.md) |
| Dynamic typing / erasure | [`spec/dynamic.md`](spec/dynamic.md) |
| Flow refinements (`Option<T>`, predicates) | [`spec/flow.md`](spec/flow.md) |
| Scope & cleanup (unified LIFO stack) | [`spec/scope-cleanup.md`](spec/scope-cleanup.md) |
| Data races | [`spec/race.md`](spec/race.md) |
| Optimizer (MIR SSA passes) | [`spec/optimizer.md`](spec/optimizer.md) |
| Conformance runner / manifest chain | [`spec/CONFORMANCE.md`](spec/CONFORMANCE.md) |
| Diagnostics registry | [`spec/DIAGNOSTICS.md`](spec/DIAGNOSTICS.md) |
| NVIF traces | [`spec/NVIF.md`](spec/NVIF.md), consolidated: [`spec/trace.md`](spec/trace.md), guide: [`docs/NVIF.md`](docs/NVIF.md), corpus audit: [`conformance/AUDIT.md`](conformance/AUDIT.md) |

Some slice specs use provisional surface spellings (e.g. square-bracket
generics in older fixtures); where they disagree with
[`spec/GRAMMAR.md`](spec/GRAMMAR.md), the grammar wins and a rename must
not change any conformance verdict.

## Repository layout

```
spec/          Normative specifications (see table above). SPEC-0001.md is the
               decision log; GRAMMAR.md is the canonical surface syntax;
               BOOTSTRAP.md is the O0 -> S0 -> S1 -> fixpoint stage model.
src/
  lexer/       Rust lossless lexer (nova-lexer crate) + tests
               (src/lexer/README.md)
  parser/      Rust recursive-descent CST parser (nova-parser crate) + tests
               (src/parser/README.md)
  oracle/      Python tree-walk interpreter skeleton for a Nova subset —
               executable semantics reference, NOT a checker/compiler
               (src/oracle/README.md)
  checker/     Python type/effect/borrow checker skeleton for a Nova subset
               (src/checker/README.md)
  runtime/     Python deterministic cooperative scheduler simulator (Model B)
  codegen/     Python subset compiler: a literal-print `fn main` path plus
               a general i64 path (functions/calls/recursion, `let`/
               assign, `if`/`while`, arithmetic/logic, computed `print`s;
               e.g. examples/fib.nova) -> direct x86-64 ELF
               (src/codegen/examples/hello.nova etc.). A precursor
               skeleton, NOT the S0 seed compiler.
  s0seed/      Rust pre-freeze seed compiler for a narrowed subset
               (i64/Bool/`fn`/`if`/`while`/`return`/`print`) emitting
               direct strict-profile ELF (src/s0seed/README.md).
               Explicitly NOT frozen F0 and not a BS-G1/BS-G2 pass.
  mir/         MIR data model (src/mir/ir.py; spec/optimizer.md OP-M1..M3)
  nvif/        Python NVIF/1 reference implementation (stdlib only)
  nova_conformance/
               Python conformance runner: manifest hash chain, goldens,
               disguise variants, gates (init/verify/sign/run/gate/list)
conformance/
  legal/       Legal fixtures: *.nova programs (50 .nova files, plus .nvif traces)
  illegal/     Illegal fixtures (63 .nova files; filenames often carry the
               expected code, e.g. crlf.E101.nvif);
               every one MUST be rejected
  golden/      Generated goldens (written by `nova_conformance init`)
  manifest.json
               Generated hash-chain manifest (regenerate with init)
  ALLOC-MANIFEST.md, README-actors-par.md, AUDIT.md
               Human-readable indexes/audit for the allocator, actors/par,
               and NVIF corpora
stdlib/        Signature skeleton only: core/collections/text/numeric/error
               (.md = normative signatures, .nova = legal stubs where a stub
               can exist without lying). See stdlib/README.md.
examples/
  first10/     Ten small concept programs, each with a .out expected output
               (e.g. first10/01-result-propagation.nova)
  actors-counter.nova, par-map-reduce.nova, timers-periodic.nova
  build_nvif_demo.py
tests/         Python unittest suites (nvif, oracle shim, codegen shim,
               elf_check, conformance runner, timers conformance,
               scheduler, formatter, package tool, debugger, LSP, REPL, ...)
tools/         ci_gates.py (local CI gate runner), elf_emitter.py,
               elf_check.py, run_conformance.py, nova_fmt.py,
               migrate_lint.py, nova_pkg.py, bench_harness.py,
               debugger.py, lsp_server.py, repl.py (tooling skeletons)
docs/          User guides: NVIF.md, book.md, reference.md
.github/workflows/conformance.yml
               GitHub Actions conformance workflow (manifest verify +
               corpus/disguise gates; Gate0 report informational until
               signing is provisioned)
```

Build artifacts (`src/lexer/target/`, `src/parser/target/`,
`src/s0seed/target/`, `__pycache__/`) are generated output, not source. The Python parts target
Python 3.11+ with no third-party dependencies (`PYTHONPATH=src` works
with no installation, and `pip install .` provides the `nova` CLI — see
[Install](#install)); the Rust crates have zero dependencies and
`cargo test` works offline.

## Install

Requires Python 3.11+; no third-party dependencies. From a checkout:

```bash
python3 -m pip install .        # installs the `nova` console script
# or, isolated:
python3 -m venv .venv && .venv/bin/pip install .
```

This installs the `nova` console script (`tools/nova_cli.py:main`)
plus the top-level Python packages under `src/` (`checker`, `oracle`,
`codegen`, `mir`, `nvif`, `nova_conformance`, `runtime`) and the
`tools/` modules. Then, from anywhere:

```bash
nova run src/oracle/examples/hello.nova                # prints: hello
nova run examples/first10/01-result-propagation.nova   # prints: 42
nova check path/to/prog.nova
nova --help
```

Notes:

- No-install usage is unchanged: `PYTHONPATH=src python3 -m oracle ...`
  and `python3 tools/nova_cli.py ...` keep working (see Commands).
- `nova test`, `nova conformance`, and `nova gate` operate on a repo
  checkout tree (`tests/`, `conformance/`, and the manifest are not in
  the wheel): pass `--root <checkout>` or set `NOVA_ROOT`.
- `pip install --target DIR .` also works, but a `--target` install is
  not self-contained on `PATH`: run it with `PYTHONPATH=DIR DIR/bin/nova`.
  Prefer a venv or a regular `pip install .` for normal use.

## Commands

Run everything from the repository root.

### Tests

```bash
# Rust front-end crates (lossless lexer; recursive-descent CST parser)
cargo test --manifest-path src/lexer/Cargo.toml
cargo test --manifest-path src/parser/Cargo.toml
# Pre-freeze S0 seed skeleton (narrowed subset; see Status for its state)
cargo test --manifest-path src/s0seed/Cargo.toml

# Full Python suite (637 tests, all passing at the last full run; see Status)
PYTHONPATH=src python3 -m unittest discover -s tests

# Subset suites
python3 -m unittest discover -s src/oracle/tests
python3 -m unittest discover -s src/codegen/tests
PYTHONPATH=src python3 -m unittest discover -s src/checker/tests
```

### Oracle, checker, and subset codegen

```bash
PYTHONPATH=src python3 -m oracle src/oracle/examples/hello.nova   # prints: hello
PYTHONPATH=src python3 -m oracle src/oracle/examples/fib.nova     # prints: 55
PYTHONPATH=src python3 -m oracle src/oracle/examples/div0.nova    # "before", trap div0, exit 101
PYTHONPATH=src python3 -m oracle - < file.nova                    # stdin

PYTHONPATH=src python3 -m checker path/to/prog.nova   # exit 0 ok / 1 diagnostics / 2 parse error

PYTHONPATH=src python3 -m codegen src/codegen/examples/hello.nova -o /tmp/hello-nova
/tmp/hello-nova                                                   # prints: hello
python3 tools/elf_check.py --strict /tmp/hello-nova               # direct-ELF profile check
```

The oracle interprets a deliberate subset (i64/bool/string, `fn`/`if`/
`while`/`return`, left-to-right evaluation, checked traps); types and
effect sets are parsed and discarded. The codegen likewise is
subset-only: a literal-print `fn main` path plus a general i64 path
(any number of i64 functions up to 6 params, recursion, `let`/assign,
`if`/`while` with break/continue, arithmetic/comparison/logic
expressions, and `print` of computed values — see the docstring in
[`src/codegen/compiler.py`](src/codegen/compiler.py)) — it proves the
ELF *profile* for tiny programs, it is not yet a Nova compiler, and it
is not S0 (the pre-freeze seed skeleton is
[`src/s0seed/`](src/s0seed/README.md)). Subset/non-goals:
[`src/oracle/README.md`](src/oracle/README.md).

### Conformance corpus and gates

Conformance levels are cumulative: CL-0 front-end, CL-1 static, CL-2
runtime, CL-3 interop/concurrency. **Gate0** requires at least 50 legal +
50 illegal fixtures plus disguise variants (verdict and primary
diagnostic code invariant under semantics-preserving rewrites), with a
signed manifest chain (SPEC-0001, [`spec/CONFORMANCE.md`](spec/CONFORMANCE.md)).

```bash
# Read-only corpus scan + counts (no writes)
python3 tools/run_conformance.py
python3 tools/run_conformance.py --list

# Validate manifest, hash chain, hashes, goldens (exit 2 = corpus invalid)
PYTHONPATH=src python3 -m nova_conformance verify

# Evaluate gates (exit 0 pass / 1 fail / 2 corpus / 3 signing / 4 usage)
PYTHONPATH=src python3 -m nova_conformance gate
PYTHONPATH=src python3 -m nova_conformance gate --gate gate0

# List entries; run a candidate compiler through the candidate protocol
PYTHONPATH=src python3 -m nova_conformance list
PYTHONPATH=src python3 -m nova_conformance run --candidate '<cmd with {src} {out} {level} {variant}>'

# Regenerate manifest + goldens from the corpus (WRITES conformance/manifest.json)
PYTHONPATH=src python3 -m nova_conformance init --force
```

Runner exit codes: 0 pass, 1 candidate-or-gate failure, 2
corpus/manifest invalid, 3 signing failure, 4 usage/IO. Signing attaches
an HMAC over the chain head (`sign` subcommand; key via `--key-file` or
the `NOVA_CONFORMANCE_KEY` env var — the workflow in
[`conformance.yml`](.github/workflows/conformance.yml) provisions it as
a secret), or an Ed25519 signature over the same head
(`sign --ed25519` / `tools/sign_manifest.py`, private key via
`--key-file` or the `NOVA_SIGN_KEY_FILE` env var — never commit it;
verify with a trusted `--pubkey-file`). If `verify` reports fixtures not in the manifest, the corpus
has grown since the last `init` — regenerate and re-verify, exactly as
the error message instructs.

### CI gates (local runner)

```bash
python3 tools/ci_gates.py                     # all gates
python3 tools/ci_gates.py --only fmt_examples,run_conformance
```

`tools/ci_gates.py` runs five gates and exits 1 if any fails:
`unittest_discover` (full Python suite), `run_conformance` (corpus scan),
`elf_check_bin_true_negative` (inverted: `/bin/true` must be *rejected*
by the direct-ELF profile checker), `fmt_examples`
(`nova_fmt.py --check examples`, check-only), and
`migrate_lint_conformance` (`migrate_lint.py conformance`).

### NVIF traces and the ELF profile tools

```bash
PYTHONPATH=src python3 -m nvif verify conformance/legal/basic.nvif
PYTHONPATH=src python3 -m nvif digest conformance/legal/basic.nvif
python3 examples/build_nvif_demo.py /tmp/nvif-demo-bundle

python3 tools/elf_emitter.py -o /tmp/hello && /tmp/hello
python3 tools/elf_check.py --strict /tmp/hello
python3 tools/elf_check.py --json /tmp/hello
```

Guide and API: [`docs/NVIF.md`](docs/NVIF.md). Emitting twice and
comparing `sha256sum` output is the miniature version of the fixpoint
check.

## Roadmap

1. **Gate0 — corpus, manifest, signing.** The corpus/count/disguise
   parts are met today (see Status); what remains is provisioning the
   signing key (`NOVA_CONFORMANCE_KEY`) and signing the manifest head so
   `verify --require-signature` and `gate --gate gate0` pass. The
   50 legal + 50 illegal minimums (plus disguise variants, verdict +
   primary diagnostic code pinned per fixture) must hold as the corpus
   grows.
2. **Oracle — executable reference semantics.** Grow the Python
   oracle/checker/scheduler/NVIF skeletons from their current subsets
   toward the full v1 semantics (effects enforcement, scheduler/runtime
   behaviour, allocator domains, timers), with the checker skeleton's
   diagnostic codes as the contract the real front-end must match. The
   conformance runner's candidate protocol (`{src} {out} {level}
   {variant}` → JSON result) is the interface a real candidate plugs into.
3. **S0 ELF — frozen-subset seed compiler.** Grow the pre-freeze seed
   skeleton at [`src/s0seed/`](src/s0seed/README.md) (a narrowed
   i64/Bool/`fn`/`if`/`while`/`return`/`print` Rust crate emitting
   strict-profile ELF, explicitly not F0) to the frozen subset F0
   end-to-end (lexer/parser/checker/codegen), validated by
   `tools/elf_check.py --strict`, and freeze it only via the BS-G1/BS-G2
   gates (full §3 surface, signed record, toolchain pin, DDC audit).
   Path: O0 transient C seed → S0 ELF seed (see
   [`spec/BOOTSTRAP.md`](spec/BOOTSTRAP.md)). The Rust lexer/parser
   crates, MIR model, subset codegen/`elf_emitter.py`, and the
   pre-freeze `s0seed` crate are foundations and profile proofs — none
   of them is a frozen S0 yet.
4. **S1 fixpoint — self-hosting.** S1 (compiled by S0) compiles Nova to
   S2; S2 compiles Nova to S3; the stage is accepted only when
   S1 == S2 == S3 by SHA-256 (and each passes the strict ELF profile and
   corpus verdicts). Determinism requirements (zero padding, no
   build-id, no timestamps) exist precisely to make this check
   meaningful. LLVM may be used offline as a differential oracle, never
   as the artifact.

## Status (honest)

Verified 2026-12-11 by running the commands above from the repo root.

**Works today**

- Rust lexer and parser crates: `cargo test` passes offline for both;
  the lexer is lossless (reconstruction is byte-exact) and the parser
  enforces the `;` rules (SV201/SV202/SV203) and the closed effect-atom set.
- Pre-freeze S0 seed skeleton (`src/s0seed/`, narrowed i64/Bool subset):
  `cargo test` passes (11 unit + 7 e2e tests); its `hello`/`fib`
  examples compile to strict-profile ELF matching the oracle
  (`hello` / `55`). This is explicitly not frozen F0 (see Not done).
- Python oracle runs its subset with pinned semantics (checked i64 traps
  at exit 101, left-to-right evaluation); the checker skeleton and the
  scheduler simulator suites pass.
- NVIF/1 reference implementation: canonical-text codec, hash-chained
  verification at levels 0/1/2, blob spill, derived binary, atomic bundles.
- ELF emitter + checker round-trip: emitted binaries run, pass
  `elf_check.py --strict`, and are byte-identical across emissions. The
  subset codegen compiles its four examples (`hello`, `print_int`,
  `return_code`, and the general-i64-path `fib`, which prints 55) to
  strict-profile ELF that runs correctly; its 43 tests pass both
  standalone (`discover -s src/codegen/tests`) and inside the full
  Python suite (637 tests, all passing).
- Conformance runner: `verify` passes (113 entries, chain head
  `222345c589ad75d7090a2edebefebb2d129a4be314777c129b15a85ea681d03c`);
  `gate` passes `corpus`, `count` (legal 50/50, illegal 63/50), and
  `disguise` (the manifest is still unsigned — see Gate0 below).
- `ci_gates.py`: **5/5 gates pass** (`unittest_discover`,
  `run_conformance`, `elf_check_bin_true_negative`, `fmt_examples`,
  and `migrate_lint_conformance` — `migrate_lint.py conformance`
  scans 363 `.nova` files with 0 diagnostics).

**Not done yet (do not mistake the above for a language release)**

- **No production compiler.** There is no general Nova→ELF compiler, no
  *frozen* F0 S0 seed compiler, and no S1 self-hosting/fixpoint.
  `src/codegen/` handles the literal-print path plus a general i64
  subset (see Commands); `src/s0seed/` is a pre-freeze seed skeleton
  for a narrowed i64/Bool subset — its own README states it is not F0,
  not a BS-G1/BS-G2 pass, and not a fixpoint participant; the ELF tools
  handle hand-assembled stubs.
- **Gate0 is not fully met — signing is the open blocker.** The manifest
  head is **unsigned**: `nova_conformance gate` exits 3 (`signed FAIL`)
  and `gate --gate gate0` fails, even though the 50+50 count minimum,
  corpus, and disguise gates pass. Provision `NOVA_CONFORMANCE_KEY` and
  sign (see Commands) to close Gate0; until then the workflow's Gate0
  step stays informational.
- **Subsets, not the language.** Oracle, checker, Rust parser,
  scheduler, codegen, and MIR model each cover a documented subset;
  several slice specs (actors, timers, indexed types, allocators) have
  provisional surface spellings pending reconciliation with
  [`spec/GRAMMAR.md`](spec/GRAMMAR.md).
- **Stdlib is a signature skeleton.** `stdlib/*.md` declares signatures
  for core/collections/text/numeric/error; `stdlib/*.nova` contains only
  stubs that are legal Nova today. Most of the SPEC-0001 module list
  (hash, random, time, fs, process, env, net, console, test, log) is not
  yet declared even as signatures.
- **DLOG-0002 provisional points remain open** in SPEC-0001 (notably
  `alloc`-atom charging for collection operations), even though the
  grammar resolves the Model B / `Suspend` / `pub`-only surface forms.
- **`async`/`await`/`Task` do not exist** — deliberately (Model B).
  Older slice documents that mention them are superseded by
  SPEC-0001/GRAMMAR.md.
- Some `tools/` entries (debugger, LSP server, formatter, package tool,
  bench harness, REPL, migration lint) are skeletons/tooling experiments,
  not finished user-facing tools. A local `pip install .` provides the
  `nova` console script (see [Install](#install)), but there is no
  package-manager release and no published binary.

If a claim anywhere in this repository is not backed by a command in
[Commands](#commands) or a fixture under `conformance/`, treat it as
design intent, not as a shipped feature.

<p align="center"><picture><source media="(prefers-color-scheme: light)" srcset="assets/brand/lockup-horizontal-light.svg"><img src="assets/brand/lockup-horizontal-dark.svg" alt="Sifr" width="240"></picture><br><sub>Part of <a href="https://sifr.is-a.dev">Sifr / صفر</a> · <a href="assets/brand/README.md">Brand assets</a></sub></p>

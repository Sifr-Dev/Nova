# Nova incremental CAS query-graph cache (skeleton)

A content-addressed query cache for compiler queries, demonstrated on
a synthetic multi-file Nova corpus checked with `src/checker`. This
is a skeleton in the same sense as the checker/oracle: the caching
discipline is real and tested, the query set is deliberately tiny.

## Run

```sh
# from the repo root
PYTHONPATH=src python3 -m unittest discover -s src/incremental/tests -v
PYTHONPATH=src python3 -m incremental.demo                 # prints the report
PYTHONPATH=src python3 -m incremental.demo --report src/incremental/REPORT.md
```

`REPORT.md` is the generated demo report (counts per phase, with
single-sample wall seconds cited under the SPEC-0001 budget ID
**PERF-INC** — no numeric ceiling is published for PERF-INC in the
spec, so every timing there is `UNVERIFIED`, never a verdict; no
bare millisecond figures are printed).

## Pieces

| File | Role |
|---|---|
| `cas.py` | Canonical JSON encoding + SHA-256 fingerprints; `ContentAddressedStore` (result blobs by content digest, input-fingerprint → output index, poison map by input fingerprint). |
| `engine.py` | Demand-driven `QueryEngine`: executors demand sub-queries, then `resolve()` keys on `sha256(canonical({kind, args, inputs}))`, serves CAS hits/poison replays, counts computations, hits, cutoffs, poison stores/hits. Repeat demands within a round are served from a per-round memo (executor runs once per key per round). |
| `checker_queries.py` | The Nova layer: `interface(path)`, `index()`, `check(path)` queries over `dict[path, source]`, the stateless `clean_check` reference, the synthetic corpus generator and random-edit helper. The index is built once per corpus revision, demanding only changed files' interfaces. |
| `demo.py` | Six-phase demo (clean build, no-op, body-only edit, signature edit, restore, poison + replay, heal) printing counts and verifying incremental == clean each phase. |
| `tests/test_incremental.py` | 20 tests (also reachable via the `tests/test_incremental.py` shim in the repo-root suite). |

## How the three mechanisms work

* **Content-addressed results.** A query's cache key is the SHA-256
  of its canonical inputs (kind, args, input values). Identical
  inputs hit regardless of query key/memo state — clearing the memo
  still hits the CAS, and reverting an edit to previously-seen text
  is free (see the demo's restore/heal phases: 0 computations).
* **Early cutoff.** `check(F)` inputs are F's source plus its direct
  dependencies' *interface fingerprints* (SHA-256 of the interface
  value: defined/referenced names, per-decl dumps with bodies
  stripped, stub texts) — not their sources. A body-only edit
  recomputes `interface(base)` but reproduces its fingerprint, so
  every dependent's `check` input fingerprint is unchanged and no
  dependent re-executes. Measured on the demo corpus: a 1-file
  body-only edit computes exactly 2 queries
  (`interface(base.nova)`, `check(base.nova)`) out of 17
  (8 interfaces + index + 8 checks). A signature edit busts the
  fingerprint and propagates exactly one hop to direct dependents,
  then cuts off.
* **Poison caching.** A failing computation (parse error, unsupported
  stub, dependency-poisoned) is stored in the CAS under its input
  fingerprint and replayed on re-demand without re-executing. A
  poisoned file's definitions are unknowable that round, so a file
  with references no healthy file defines is itself poison-cached
  (`DependencyPoisoned: unresolved name(s) ... may be defined by
  poisoned file(s) ...`); with nothing poisoned, the same reference
  is an ordinary checker diagnostic. Unrelated files are unaffected.

## Multi-file semantics (checker is single-file upstream)

`src/checker` checks one file. Here, checking file F means checking
the combined text of synthetic *stub declarations* for each foreign
function F references (same signature, trivially valid synthetic
body) followed by F's source. Dependencies are derived from the
parsed AST (called names, type names, struct-literal names defined
in other files). `clean_check` implements the identical semantics
with no cache; the equivalence tests (including randomized edit
sequences: body tweaks, signature flips, effect toggles, callee
renames, parse breaks/heals, file add/remove, restores) assert the
incremental engine agrees with it after every step, and that an
immediate no-op rebuild executes nothing.

## Limits (skeleton scope)

- In-memory CAS only; no persistence, no eviction policy.
- Single-threaded; executors must demand dependencies before
  `resolve()` (dependencies demanded inside a compute thunk are not
  recorded).
- ASTs are re-parsed inside compute thunks: only interface values
  and diagnostics are cached (as canonical values), not ASTs.
- Interface granularity is per-file: any signature change in a file
  busts all direct dependents, even for names they do not use.
- Cross-file stubs cover plain functions whose return type has a
  synthetic literal (ints, Bool, str, Unit, tuples, `Result`/`Option`
  thereof); anything else poisons the dependent check
  (`UnsupportedStub`) rather than checking against a wrong stub.
  Struct/enum/trait cross-file references are recorded as
  dependencies but not stubbed.
- Diagnostics from stub declarations (there are none for supported
  stubs) would be reported verbatim at combined-text line numbers;
  file diagnostics are shifted back to file-local lines.

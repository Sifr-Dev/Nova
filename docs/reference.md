# Nova Reference — spec index, example index, and the extraction gate

Index companion to [`docs/book.md`](book.md). This file is not
normative: the specs below are. Every path linked here was verified
against the tree when this file was written; planned-but-missing
paths are named in backticks under [Missing / planned](#missing--planned),
never linked. The extraction-gate rules themselves live in
[`docs/book.md`](book.md).

## Authority order

1. [`spec/SPEC-0001.md`](../spec/SPEC-0001.md) — decision-log summary;
   conflicts are resolved there.
2. [`spec/GRAMMAR.md`](../spec/GRAMMAR.md) — canonical grammar; wins
   over older slice spellings (e.g. angle generics, §3.3).
3. Slice specs in `spec/` (table below), [`stdlib/`](../stdlib/)
   skeleton signatures, then examples.
4. [`docs/book.md`](book.md) and this file — links and prose only.

## Spec index (`spec/`)

| File | Topic | Local IDs / registry |
|---|---|---|
| [`spec/SPEC-0001.md`](../spec/SPEC-0001.md) | Decision log v1.0.0: braces, termination, errors, effects, async Model B, concurrency, numerics, Unicode, ownership, patterns, bootstrap, stdlib, keywords, comptime, performance; conformance levels CL-0…CL-3 | DLOG-0001, DLOG-0002 |
| [`spec/GRAMMAR.md`](../spec/GRAMMAR.md) | Canonical EBNF grammar: lexical rules, declarations, effect sets, types, statements, expressions, `match`, concurrency constructs, ownership-visible syntax, non-goals | §0–§10 |
| [`spec/DIAGNOSTICS.md`](../spec/DIAGNOSTICS.md) | Single diagnostics registry: code format, spans, JSON schema, dedup/ordering, all `NOVA-*` families | `NOVA-*` (DLOG) |
| [`spec/text.md`](../spec/text.md) | Text types `Str`/`String`/`Bytes`/`char`, byte-length `len`, slicing, conversions, interpolation, `Display` | TX-CHAR, TX-OWN, TX-LEN, TX-SLICE, TX-CONV, TX-INTERP, TX-DISP |
| [`spec/indexed.md`](../spec/indexed.md) | Indexed types `Array[T, N]`, `Tensor[T, S]`, `Bytes[N]`; erasure; construction/indexing/iteration; `reshape`/`reshape_checked` as the only conversion | IX-TYPE, IX-IDX, IX-ERASE, IX-NEG, IX-PAT, IX-OPS, IX-CONV; `NOVA-I*` |
| [`spec/flow.md`](../spec/flow.md) | Flow-sensitive refinements: `Option<T>`, `match`/`isSome`/`isNone` refinements, predicate declarations, joins/invalidation, generics limits, float hazards | FL-OPT, FL-REF, FL-PRED, FL-JOIN, FL-GEN, FL-FLT; `NOVA-FT*` |
| [`spec/scope-cleanup.md`](../spec/scope-cleanup.md) | Unified LIFO drop/`defer` stack per scope; shadowing; loop-iteration frames; exits, trap unwinding, cancellation unwinding; `scope{}`/`nursery{}` join; comptime scope; globals | SC-P, SC-L, SC-SH, SC-LP, SC-R, SC-U, SC-X, SC-J, SC-CT, SC-G; `E-SCOPE-*` |
| [`spec/SPEC-ALLOCATORS.md`](../spec/SPEC-ALLOCATORS.md) | Allocator/heap domains, sharing modes (`SendOwner`/`Shared`/`Sealed`), quiescence and growth, `UnknownHeap=0` audit | AL-D, AL-M, AL-Q, AL-A, AL-P; `NOVA-A*` |
| [`spec/actors.md`](../spec/actors.md) | Bounded-mailbox actors: `post`/`send`/`ask`, mailbox capacity, handler contract, termination, no supervision in v1 | §§1–10 |
| [`spec/parallel.md`](../spec/parallel.md) | `par_map`/`par_reduce`: prefix syntax with `on:`/`budget:`, helping, canonical reduction tree, `ParallelSafe`, lowest-index errors | §§1–10 |
| [`spec/race.md`](../spec/race.md) | Races: terminology reconciliation, happens-before, lock order/ranks, guard confinement, channel wait graph, WFG deadlock detection/abort, theorems | RC-T, RC-HB, RC-LO, RC-GC, RC-CW, RC-WFG, RC-THM; `NOVA-R*` |
| [`spec/timers.md`](../spec/timers.md) | Timers/deadlines: monotonic clock, cancellation, scoped timers + generation guard, timeout scopes, retry budget, periodic tasks, watchdog, WCET tiers | TC-D, TC-C, TC-S, TC-T, TC-R, TC-P, TC-W, TC-V; `NOVA-T*` |
| [`spec/dynamic.md`](../spec/dynamic.md) | Dynamic typing: `Erased` and `dyn Trait` as the only two erasures, casts `is`/`as?`/`as!`, `TypeId`, comptime `reflect<T>` boundary, no `unsafe_cast` | DY-BAN, DY-TWO, DY-ERASED, DY-DYN, DY-CAST, DY-ID, DY-REFL, DY-UNSAFE, DY-FX; `E-DYN*` |
| [`spec/optimizer.md`](../spec/optimizer.md) | Optimizer: MIR SSA model, `-O0`/`-O1`/`-O2` levels, inlining, escape analysis, SRA, vectorization, runtime versioning, strict-FP contract, opt-report | OP-M, OP-L, OP-I, OP-E, OP-S, OP-V, OP-R, OP-F, OP-J; `NOVA-O*` |
| [`spec/NVIF.md`](../spec/NVIF.md) | NVIF/1 trace interchange format: canonical text, digests/hash-chain DAG, segments/scopes, binary layout, error table | §§1–8 |
| [`spec/trace.md`](../spec/trace.md) | NVIF consolidated spec: authority model, canonical text and digest, segments, blob spill, derived binary, bundle manifest, verify/replay levels | §§0–12 |

Usage notes for traces: [`docs/NVIF.md`](NVIF.md) (reference
implementation in [`src/nvif/`](../src/nvif/)).

## First-ten examples (`examples/first10/`)

Single source of truth for example code and expected output — see
[Extraction gate](#extraction-gate) below. Concept lines are verbatim
from each `.nova` file's first line; chapters are in
[`docs/book.md`](book.md).

| # | Example | Expected output | Concept (verbatim) | Primary spec |
|---|---|---|---|---|
| 1 | [`01-result-propagation.nova`](../examples/first10/01-result-propagation.nova) | [`.out`](../examples/first10/01-result-propagation.out) | Result propagation with ? and fail. | [`spec/SPEC-0001.md`](../spec/SPEC-0001.md) (Errors); [`spec/GRAMMAR.md`](../spec/GRAMMAR.md) §5 |
| 2 | [`02-enum-match.nova`](../examples/first10/02-enum-match.nova) | [`.out`](../examples/first10/02-enum-match.out) | enum values matched with dotted ctor patterns. | [`spec/GRAMMAR.md`](../spec/GRAMMAR.md) §5.1 |
| 3 | [`03-loop-mutation.nova`](../examples/first10/03-loop-mutation.nova) | [`.out`](../examples/first10/03-loop-mutation.out) | let mut places updated inside a for loop. | [`spec/GRAMMAR.md`](../spec/GRAMMAR.md) §4, §7 |
| 4 | [`04-text-len-chars.nova`](../examples/first10/04-text-len-chars.nova) | [`.out`](../examples/first10/04-text-len-chars.out) | len counts UTF-8 bytes, chars yields scalars. | [`spec/text.md`](../spec/text.md) TX-LEN, TX-CHAR |
| 5 | [`05-string-interpolation.nova`](../examples/first10/05-string-interpolation.nova) | [`.out`](../examples/first10/05-string-interpolation.out) | interpolation builds an owned String. | [`spec/text.md`](../spec/text.md) TX-INTERP, TX-DISP, TX-OWN |
| 6 | [`06-array-fixed.nova`](../examples/first10/06-array-fixed.nova) | [`.out`](../examples/first10/06-array-fixed.out) | fixed-size Array, len, indexing, mutation. | [`spec/indexed.md`](../spec/indexed.md) IX-TYPE, IX-OPS |
| 7 | [`07-tensor-index.nova`](../examples/first10/07-tensor-index.nova) | [`.out`](../examples/first10/07-tensor-index.out) | Tensor shape, row-major indexing, len as numel. | [`spec/indexed.md`](../spec/indexed.md) IX-TYPE, IX-OPS |
| 8 | [`08-reshape-checked.nova`](../examples/first10/08-reshape-checked.nova) | [`.out`](../examples/first10/08-reshape-checked.out) | reshape_checked crosses dynamic to fixed, or reports mismatch. | [`spec/indexed.md`](../spec/indexed.md) IX-CONV |
| 9 | [`09-option-match.nova`](../examples/first10/09-option-match.nova) | [`.out`](../examples/first10/09-option-match.out) | Option matched with .Some and .None patterns. | [`spec/flow.md`](../spec/flow.md) FL-OPT, FL-REF |
| 10 | [`10-scope-spawn-join.nova`](../examples/first10/10-scope-spawn-join.nova) | [`.out`](../examples/first10/10-scope-spawn-join.out) | structured scope, spawn blocks, joining handles. | [`spec/GRAMMAR.md`](../spec/GRAMMAR.md) §6; [`spec/scope-cleanup.md`](../spec/scope-cleanup.md) SC-J |

## Other examples (`examples/`)

| Example | Governing spec |
|---|---|
| [`examples/actors-counter.nova`](../examples/actors-counter.nova) | [`spec/actors.md`](../spec/actors.md) |
| [`examples/par-map-reduce.nova`](../examples/par-map-reduce.nova) | [`spec/parallel.md`](../spec/parallel.md) |
| [`examples/timers-periodic.nova`](../examples/timers-periodic.nova) | [`spec/timers.md`](../spec/timers.md) |
| [`examples/build_nvif_demo.py`](../examples/build_nvif_demo.py) | [`spec/NVIF.md`](../spec/NVIF.md); [`spec/trace.md`](../spec/trace.md); [`docs/NVIF.md`](NVIF.md) |

Directory: [`examples/`](../examples/) ·
oracle's own examples: [`src/oracle/examples/`](../src/oracle/examples/)
(see [`src/oracle/README.md`](../src/oracle/README.md)).

## Stdlib skeleton (`stdlib/`)

Index: [`stdlib/README.md`](../stdlib/README.md). Signature-skeleton
only; each module pairs an authoritative `.md` with legal-stub `.nova`:

| Module | Doc | Stub |
|---|---|---|
| core | [`stdlib/core.md`](../stdlib/core.md) | [`stdlib/core.nova`](../stdlib/core.nova) |
| collections | [`stdlib/collections.md`](../stdlib/collections.md) | [`stdlib/collections.nova`](../stdlib/collections.nova) |
| text | [`stdlib/text.md`](../stdlib/text.md) | [`stdlib/text.nova`](../stdlib/text.nova) |
| numeric | [`stdlib/numeric.md`](../stdlib/numeric.md) | [`stdlib/numeric.nova`](../stdlib/numeric.nova) |
| error | [`stdlib/error.md`](../stdlib/error.md) | [`stdlib/error.nova`](../stdlib/error.nova) |

## Conformance, tools, tests, sources

- Conformance corpus: [`conformance/`](../conformance/) — indexes at
  [`conformance/README-actors-par.md`](../conformance/README-actors-par.md)
  and [`conformance/ALLOC-MANIFEST.md`](../conformance/ALLOC-MANIFEST.md);
  runner [`tools/run_conformance.py`](../tools/run_conformance.py).
- Tools directory: [`tools/`](../tools/) (includes
  [`tools/elf_check.py`](../tools/elf_check.py),
  [`tools/elf_emitter.py`](../tools/elf_emitter.py),
  [`tools/nova_pkg.py`](../tools/nova_pkg.py),
  [`tools/lsp_server.py`](../tools/lsp_server.py)).
- Tests directory: [`tests/`](../tests/).
- Sources: [`src/oracle/`](../src/oracle/) with
  [`src/oracle/README.md`](../src/oracle/README.md);
  [`src/parser/`](../src/parser/) with
  [`src/parser/README.md`](../src/parser/README.md);
  [`src/nvif/`](../src/nvif/);
  [`src/nova_conformance/`](../src/nova_conformance/);
  [`src/lexer/`](../src/lexer/).

## Extraction gate

Full rules in [`docs/book.md`](book.md), section "Extraction gate:
examples are the single source". Summary:

- **Single source.** `examples/first10/*.nova` and their sibling
  `*.out` files are the only authoritative copies of example code
  and expected output. `docs/book.md` and this file contain **no
  inline copies** of any example (no fenced `nova` block reproducing
  a `.nova` file, no restated expected output) — links only, plus
  the one quoted `// Concept:` line per example.
- **Extraction.** Any inlining must be mechanical extraction under an
  `extract:` marker pair naming the source file, replacing the
  enclosed region with the file's verbatim contents. The renderer is
  [`tools/extract_examples.py`](../tools/extract_examples.py) (check
  mode by default, `--write` to render); no `extract:` markers outside
  fenced examples are used in these two docs today.
- **Drift check.** The gate — implemented in
  [`tools/extract_examples.py`](../tools/extract_examples.py) and
  tested by [`tests/test_docs_extract.py`](../tests/test_docs_extract.py)
  (the planned `tools/check_docs.py` name was never used) — must fail
  with one line per problem when: a
  Markdown link target does not exist; a first-ten `.nova` is not
  linked from both docs or its `.out` is missing/unlinked; a quoted
  concept line differs from the `.nova`'s `// Concept:` line; a
  fenced `nova` block reproduces a `.nova` example; an `extract:`
  region differs from its source file; or a `spec/` file is not
  indexed here (this last step is not yet implemented by the tool).
  It does not compile or run examples.
- **Known runner gaps (not a docs-drift issue).** No current runner
  executes the first-ten examples: the oracle
  ([`src/oracle/README.md`](../src/oracle/README.md)) fails all ten at
  parse time, and the Rust parser
  ([`src/parser/README.md`](../src/parser/README.md)) rejects their
  square-bracket generic spellings, superseded by angle generics in
  [`spec/GRAMMAR.md`](../spec/GRAMMAR.md) §3.3. Fixes land in the
  `.nova` files themselves — never in doc copies.

## Missing / planned

Referenced in backticks only — these paths do **not** exist yet and
must not be linked until they do (the gate's expected-missing set;
full rationale in [`docs/book.md`](book.md)):

Now present (formerly listed here, hence removed): the
[`tools/extract_examples.py`](../tools/extract_examples.py) renderer
and drift-check gate, its tests in
[`tests/test_docs_extract.py`](../tests/test_docs_extract.py)
(superseding the planned `tests/test_docs.py`), and the Nova-root
[`README.md`](../README.md).

- `tools/check_docs.py` — no file at this planned name; the drift-check
  gate described above is implemented in `tools/extract_examples.py`
  instead (only its spec-coverage step remains unimplemented).
- `tests/test_first10.py` — automated first-ten runner.
- `docs/README.md` — no docs index besides `book.md`/`reference.md`.
- `book.toml` — no book build configuration.
- `Makefile` — no Nova-root build entry point.
- `justfile` — no Nova-root task-runner file.

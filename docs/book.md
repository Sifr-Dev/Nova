# Nova Book — ten chapters, one example each

A narrative companion to the Nova specification, built around the ten
examples in [`examples/first10/`](../examples/first10/).
This book is **not normative**. Nothing here restates a spec value:
where this book and a spec disagree, the spec wins (order in
[Authority](#authority) below). The companion index is
[`docs/reference.md`](reference.md).

## Authority

1. [`spec/SPEC-0001.md`](../spec/SPEC-0001.md) — decision log; conflicts
   are resolved there.
2. [`spec/GRAMMAR.md`](../spec/GRAMMAR.md) — canonical surface grammar;
   it wins over older slice spellings.
3. The slice specs in [`spec/`](../spec/) (`text`, `indexed`, `flow`,
   `scope-cleanup`, `timers`, `actors`, `parallel`, `dynamic`, `race`,
   `optimizer`, `SPEC-ALLOCATORS`, `NVIF`/`trace`, `DIAGNOSTICS`).
4. The stdlib skeleton in [`stdlib/`](../stdlib/).
5. The examples in [`examples/`](../examples/) — **the single source
   for all example code** (see [Extraction gate](#extraction-gate-examples-are-the-single-source)).
6. This book and [`docs/reference.md`](reference.md) — prose and links only.

## How to read a chapter

Each chapter has exactly one `.nova` file and one sibling `.out` file.
Read the `.nova` file at the link — this book never copies it inline —
then read the spec section named under it. The concept line under each
heading is copied verbatim from the first line of the `.nova` file
(`// Concept: …`); the drift check in the gate below compares the two.

| # | Chapter | Example | Expected output | Governing spec |
|---|---|---|---|---|
| 1 | Result propagation | [`01-result-propagation.nova`](../examples/first10/01-result-propagation.nova) | [`.out`](../examples/first10/01-result-propagation.out) | [`spec/SPEC-0001.md`](../spec/SPEC-0001.md) (Errors), [`spec/GRAMMAR.md`](../spec/GRAMMAR.md) §5, [`stdlib/error.md`](../stdlib/error.md) |
| 2 | Enum match | [`02-enum-match.nova`](../examples/first10/02-enum-match.nova) | [`.out`](../examples/first10/02-enum-match.out) | [`spec/GRAMMAR.md`](../spec/GRAMMAR.md) §5.1, [`spec/SPEC-0001.md`](../spec/SPEC-0001.md) (Patterns) |
| 3 | Loop mutation | [`03-loop-mutation.nova`](../examples/first10/03-loop-mutation.nova) | [`.out`](../examples/first10/03-loop-mutation.out) | [`spec/GRAMMAR.md`](../spec/GRAMMAR.md) §4, §7 |
| 4 | Text length and chars | [`04-text-len-chars.nova`](../examples/first10/04-text-len-chars.nova) | [`.out`](../examples/first10/04-text-len-chars.out) | [`spec/text.md`](../spec/text.md) TX-LEN, TX-CHAR |
| 5 | String interpolation | [`05-string-interpolation.nova`](../examples/first10/05-string-interpolation.nova) | [`.out`](../examples/first10/05-string-interpolation.out) | [`spec/text.md`](../spec/text.md) TX-INTERP, TX-DISP, TX-OWN |
| 6 | Fixed arrays | [`06-array-fixed.nova`](../examples/first10/06-array-fixed.nova) | [`.out`](../examples/first10/06-array-fixed.out) | [`spec/indexed.md`](../spec/indexed.md) IX-TYPE, IX-OPS |
| 7 | Tensors | [`07-tensor-index.nova`](../examples/first10/07-tensor-index.nova) | [`.out`](../examples/first10/07-tensor-index.out) | [`spec/indexed.md`](../spec/indexed.md) IX-TYPE, IX-OPS |
| 8 | Checked reshape | [`08-reshape-checked.nova`](../examples/first10/08-reshape-checked.nova) | [`.out`](../examples/first10/08-reshape-checked.out) | [`spec/indexed.md`](../spec/indexed.md) IX-CONV |
| 9 | Option match | [`09-option-match.nova`](../examples/first10/09-option-match.nova) | [`.out`](../examples/first10/09-option-match.out) | [`spec/flow.md`](../spec/flow.md) FL-OPT, FL-REF; [`spec/GRAMMAR.md`](../spec/GRAMMAR.md) §5.1 |
| 10 | Scope, spawn, join | [`10-scope-spawn-join.nova`](../examples/first10/10-scope-spawn-join.nova) | [`.out`](../examples/first10/10-scope-spawn-join.out) | [`spec/GRAMMAR.md`](../spec/GRAMMAR.md) §6; [`spec/scope-cleanup.md`](../spec/scope-cleanup.md) SC-J |

## Chapter 1 — Result propagation

> Concept: Result propagation with ? and fail.

Example: [`01-result-propagation.nova`](../examples/first10/01-result-propagation.nova) ·
expected output: [`.out`](../examples/first10/01-result-propagation.out)

Follow the error path, not the success path: one helper fails, the
caller propagates with `?`, and `main` still returns a `Result`.
Governing text: the Errors row of
[`spec/SPEC-0001.md`](../spec/SPEC-0001.md), expressions in
[`spec/GRAMMAR.md`](../spec/GRAMMAR.md) §5, and the cross-cutting error
vocabulary in [`stdlib/error.md`](../stdlib/error.md).

## Chapter 2 — Enum match

> Concept: enum values matched with dotted ctor patterns.

Example: [`02-enum-match.nova`](../examples/first10/02-enum-match.nova) ·
expected output: [`.out`](../examples/first10/02-enum-match.out)

Constructor patterns carry a leading dot, and `match` must cover every
variant. Governing text: [`spec/GRAMMAR.md`](../spec/GRAMMAR.md) §5.1
and the Patterns row of [`spec/SPEC-0001.md`](../spec/SPEC-0001.md).

## Chapter 3 — Loop mutation

> Concept: let mut places updated inside a for loop.

Example: [`03-loop-mutation.nova`](../examples/first10/03-loop-mutation.nova) ·
expected output: [`.out`](../examples/first10/03-loop-mutation.out)

Mutation is a property of the place (`let mut`), not of the loop.
Governing text: statements in [`spec/GRAMMAR.md`](../spec/GRAMMAR.md)
§4 and ownership-visible syntax in §7 of the same file.

## Chapter 4 — Text length and chars

> Concept: len counts UTF-8 bytes, chars yields scalars.

Example: [`04-text-len-chars.nova`](../examples/first10/04-text-len-chars.nova) ·
expected output: [`.out`](../examples/first10/04-text-len-chars.out)

The two numbers differ because byte length and scalar count are
different questions. Governing text: TX-LEN and TX-CHAR in
[`spec/text.md`](../spec/text.md); `len`/`chars` are builtins noted in
[`stdlib/core.md`](../stdlib/core.md), not redeclared there.

## Chapter 5 — String interpolation

> Concept: interpolation builds an owned String.

Example: [`05-string-interpolation.nova`](../examples/first10/05-string-interpolation.nova) ·
expected output: [`.out`](../examples/first10/05-string-interpolation.out)

Interpolation consumes `Display` values and produces owned storage
you can keep mutating. Governing text: TX-INTERP, TX-DISP and TX-OWN
in [`spec/text.md`](../spec/text.md).

## Chapter 6 — Fixed arrays

> Concept: fixed-size Array, len, indexing, mutation.

Example: [`06-array-fixed.nova`](../examples/first10/06-array-fixed.nova) ·
expected output: [`.out`](../examples/first10/06-array-fixed.out)

The length is part of the type; the index is erased at runtime.
Governing text: IX-TYPE and IX-OPS in
[`spec/indexed.md`](../spec/indexed.md). The dynamic sibling `Vec<T>`
lives in [`stdlib/collections.md`](../stdlib/collections.md).

## Chapter 7 — Tensors

> Concept: Tensor shape, row-major indexing, len as numel.

Example: [`07-tensor-index.nova`](../examples/first10/07-tensor-index.nova) ·
expected output: [`.out`](../examples/first10/07-tensor-index.out)

Flat and multi-index access walk the same row-major storage.
Governing text: IX-TYPE and IX-OPS in
[`spec/indexed.md`](../spec/indexed.md).

## Chapter 8 — Checked reshape

> Concept: reshape_checked crosses dynamic to fixed, or reports mismatch.

Example: [`08-reshape-checked.nova`](../examples/first10/08-reshape-checked.nova) ·
expected output: [`.out`](../examples/first10/08-reshape-checked.out)

The dynamic-to-fixed crossing is checked and reports mismatch as a
value instead of trapping. Governing text: IX-CONV in
[`spec/indexed.md`](../spec/indexed.md) ("reshape is the only
conversion").

## Chapter 9 — Option match

> Concept: Option matched with .Some and .None patterns.

Example: [`09-option-match.nova`](../examples/first10/09-option-match.nova) ·
expected output: [`.out`](../examples/first10/09-option-match.out)

Absence is a value to match, not a null to dereference. Governing
text: FL-OPT and FL-REF in [`spec/flow.md`](../spec/flow.md), pattern
syntax in [`spec/GRAMMAR.md`](../spec/GRAMMAR.md) §5.1.

## Chapter 10 — Scope, spawn, join

> Concept: structured scope, spawn blocks, joining handles.

Example: [`10-scope-spawn-join.nova`](../examples/first10/10-scope-spawn-join.nova) ·
expected output: [`.out`](../examples/first10/10-scope-spawn-join.out)

Tasks exist only inside a `scope`, and joining is how their results
come back. Governing text: concurrency constructs in
[`spec/GRAMMAR.md`](../spec/GRAMMAR.md) §6, the join rules (SC-J) in
[`spec/scope-cleanup.md`](../spec/scope-cleanup.md), and the
happens-before rules in [`spec/race.md`](../spec/race.md).

## Beyond the first ten

These examples sit outside the first-ten sequence and follow the same
single-source rule — read them at the link, do not copy them:

- Actors: [`examples/actors-counter.nova`](../examples/actors-counter.nova) —
  governed by [`spec/actors.md`](../spec/actors.md).
- Parallel map/reduce: [`examples/par-map-reduce.nova`](../examples/par-map-reduce.nova) —
  governed by [`spec/parallel.md`](../spec/parallel.md).
- Timers: [`examples/timers-periodic.nova`](../examples/timers-periodic.nova) —
  governed by [`spec/timers.md`](../spec/timers.md).
- NVIF trace demo builder: [`examples/build_nvif_demo.py`](../examples/build_nvif_demo.py) —
  governed by [`spec/NVIF.md`](../spec/NVIF.md) and
  [`spec/trace.md`](../spec/trace.md); usage notes in
  [`docs/NVIF.md`](NVIF.md).

## Extraction gate: examples are the single source

### Rule

`examples/first10/*.nova` (and their sibling `*.out` files) are the
**single source of truth** for example code and expected output.
This book and [`docs/reference.md`](reference.md) hold **no inline
copy** of any example: no fenced `nova` block reproduces a `.nova`
file, and no expected output is restated in prose. Docs link to the
example and its `.out`; a reader (or a renderer) gets the code from
the example file itself, byte for byte. Hand-copying an example into
a doc is exactly the drift this gate exists to catch.

The only example-derived text a doc may carry is the one-line
`// Concept: …` header of each `.nova` file, quoted as a blockquote
under the chapter heading. That line is part of the drift check, so
even it cannot silently diverge. (Chapters above were checked against
the files when this book was written; the automated check is the gate
below.)

### Extraction

If a rendered book inlines code, it must do so by extraction,
never by hand. The convention for that renderer is a marker
pair around the generated region, naming the source file relative to
`docs/`:

```text
<!-- extract: ../examples/first10/01-result-propagation.nova -->
<!-- /extract -->
```

The extractor replaces everything between the markers with the
verbatim contents of the named file. The extractor exists as
[`tools/extract_examples.py`](../tools/extract_examples.py)
(check mode verifies the regions; `--write` renders them in place);
no `extract:` markers outside fenced code blocks are used in these
two docs today (the tool reports `extraction_sites=0`) — links only.

### Drift check (the gate)

The gate is a documentation check, implemented as the check mode of
[`tools/extract_examples.py`](../tools/extract_examples.py) (the
planned name `tools/check_docs.py` was never used; see
[Missing / planned](#missing--planned)) and exercised against these
two real docs by [`tests/test_docs_extract.py`](../tests/test_docs_extract.py)
(`TestRepoDocs`). For `docs/book.md` and `docs/reference.md` it must:

1. **Link existence.** Parse every Markdown link, resolve it relative
   to `docs/`, and fail listing each target that does not exist.
   Anchor-only links (`#…`) are checked against the headings of the
   same file.
2. **Example coverage.** Fail if any `examples/first10/*.nova` file is
   not linked from both this book and `reference.md`, or if its
   sibling `.out` file is missing or not linked from both docs.
3. **Concept drift.** For each first-ten example, compare the quoted
   concept line in this book with the `// Concept:` first line of the
   `.nova` file; fail on any difference.
4. **No inline copies.** Fail if a fenced `nova` block in either doc
   normalizes (trailing-whitespace-insensitive) to the contents — or
   a whole-file prefix — of a `.nova` example. Prose snippets that are
   not whole examples stay legal; whole-file copies do not.
5. **Extraction integrity.** For every `extract:` marker pair, fail
   unless the enclosed text equals the named source file byte for
   byte (modulo one final LF). With no markers present this step is
   vacuously satisfied. Markers shown inside fenced code blocks
   (like the example above) are prose, not extraction sites, and a
   conforming checker must ignore them.
6. **Spec coverage.** Fail if any file in `spec/` is not linked from
   `reference.md`, so a new spec cannot go unindexed. *(Planned —
   not yet implemented by `tools/extract_examples.py`; steps 1–5 are.)*

Exit nonzero with **one line per problem** (`path: problem`), exit
zero with counts (links checked, examples covered, specs covered).
The gate is deliberately documentation-only: it does not compile or
run examples. Whether the examples run is a separate, currently open
question — see the known gaps below.

Run (check mode is the default; `--write` renders `extract:` regions
instead of checking):

```text
python3 tools/extract_examples.py docs/book.md docs/reference.md
python3 -m unittest tests.test_docs_extract
```

The check originally performed for this book by hand — every link
target in both docs resolved against the tree on disk and every
quoted concept line diffed against its `.nova` file — is now automated
by this gate. Re-run it whenever an example, an `.out` file, or a spec
is added, renamed, or edited.

### Known gaps the gate does not hide

- The oracle interpreter (`src/oracle/`, subset skeleton,
  [`src/oracle/README.md`](../src/oracle/README.md)) cannot run any
  first-ten example today: all ten fail at parse time. The `.out`
  files are the expected outputs on record, not oracle-produced
  golden output.
- The Rust parser (`src/parser/`, [`src/parser/README.md`](../src/parser/README.md))
  rejects the first-ten examples' square-bracket generic spellings;
  canonical angle-bracket generics are defined in
  [`spec/GRAMMAR.md`](../spec/GRAMMAR.md) §3.3, which wins over older
  spellings. Reconciling example spelling with the grammar is spec
  work, not something this book may paper over by editing copies —
  under the single-source rule, the fix lands in the `.nova` files.

## Missing / planned

The following paths are **referenced by name only** (in backticks,
never as links) because they do not exist yet. The gate treats this
list as the expected-missing set: a path here that appears must be
removed from this list, and a new missing path must be added here
rather than linked.

Now present (formerly listed here, hence removed): the
[`tools/extract_examples.py`](../tools/extract_examples.py) renderer
and drift-check gate, its tests in
[`tests/test_docs_extract.py`](../tests/test_docs_extract.py)
(superseding the planned `tests/test_docs.py`), and the Nova-root
[`README.md`](../README.md).

- `tools/check_docs.py` — no file at this planned name; the drift-check
  gate described above is implemented in `tools/extract_examples.py`
  instead (only its step 6, spec coverage, remains unimplemented).
- `tests/test_first10.py` — an automated first-ten runner (needs a
  runner backend first; none can execute the examples today).
- `docs/README.md` — no docs index besides this book and `reference.md`.
- `book.toml` — no book build configuration (no mdBook or equivalent exists).
- `Makefile` — no build entry point at the Nova root.
- `justfile` — no task-runner file at the Nova root.

See also [`docs/reference.md`](reference.md) for the full spec index.

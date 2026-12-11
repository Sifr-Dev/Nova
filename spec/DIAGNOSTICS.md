# Nova Diagnostics Registry (DLOG) — DIAGNOSTICS v1.0.0

Single registry for every `NOVA-*` diagnostic code. This file consolidates
the front-end families `LEX PARSE TYPE BORROW EFFECT ERROR RACE SYNC LIN OP
NUM TEXT` (new, §6) with the pre-existing single-letter families preserved
without renumbering: `NOVA-A*` allocators (`spec/SPEC-ALLOCATORS.md` §5),
`NOVA-I*` indexed types (`spec/indexed.md`), `NOVA-T*` timers
(`spec/timers.md` §9). Later sections MUST cite codes from this file and
MUST NOT invent codes locally. The registry is append-only: a code, once
assigned, is never reused for a different meaning; new meanings take the
next free number in their family (§9 script verifies uniqueness).

Status of legacy families: `NOVA-A001..A012`, `NOVA-I001..I012`,
`NOVA-T001..T010` were provisional pending DLOG renumbering. This file is
that renumbering decision: they are **kept verbatim** (§7), because
conformance fixtures and `src/nova_conformance/manifest.py` already pin
them as primary codes. The previously unenumerated range `NOVA-E001..E007`
(`SPEC-0001.md` Errors row, `GRAMMAR.md` §3.3/§8.3) is superseded by the
`ERROR` family (§6.6); checkers MUST emit `NOVA-ERROR*`, never `NOVA-E*`.
Legacy spellings `E2001..E2004`, `SV201..SV203` are aliases only (§7.4).
NVIF trace codes `E100..E114` (`spec/NVIF.md` §8) are a separate
non-`NOVA-` namespace for `.nvif` files and are out of scope here.

Conformance levels (normative, `SPEC-0001.md`): CL-0 front-end,
CL-1 static, CL-2 runtime, CL-3 interop/concurrency (cumulative). A
code's **Stage** is the first level at which its primary code may be
pinned by a fixture; a CL-3 code is still emitted by the static checker.
Gate0 rule (`SPEC-0001.md`): verdict + primary code. Every illegal
fixture names exactly one primary code; emitting a different primary, or
accepting the program, fails that fixture.

## 0. Code format

Canonical new codes are glued, with no second hyphen:

```
NOVA-LEX001  NOVA-PARSE006  NOVA-TYPE001  NOVA-BORROW003
NOVA-EFFECT005  NOVA-ERROR004  NOVA-RACE001  NOVA-SYNC001
NOVA-LIN001  NOVA-OP002  NOVA-NUM005  NOVA-TEXT002
```

Glueing is deliberate: the existing conformance parsers match
`primary=(NOVA-[A-Z0-9]+)` (`src/nova_conformance/manifest.py:37`,
`_RE_PRIMARY`), which would truncate a hyphenated `NOVA-LEX-001` to
`NOVA-LEX`. Glued codes need no parser change and grep cleanly. Legacy
codes `NOVA-A001`, `NOVA-I001`, `NOVA-T001` (letter + 3 digits) are
unchanged. Family prefix ≠ invariant prefix: `TX-*`, `IX-*`, `AL-*`,
`TC-*`, `PI*`, `AI*` are spec/fixture invariant IDs, not diagnostic
codes (§8 maps fixtures to codes).

| Family | Codes | Stage | Owns (one line) |
|---|---|---|---|
| `LEX` | `NOVA-LEX001..010` | CL-0 | Token spelling (chars, literals, escapes, UTF-8) |
| `PARSE` | `NOVA-PARSE001..020` | CL-0 | Grammar productions and rejected surface forms |
| `TYPE` | `NOVA-TYPE001..014` | CL-1 | Types, names, calls, traits, exhaustiveness |
| `BORROW` | `NOVA-BORROW001..006` | CL-1 | Ownership, moves, region-inferred borrows |
| `EFFECT` | `NOVA-EFFECT001..008` | CL-1 | Closed effect atoms, incl. `Suspend` charging |
| `ERROR` | `NOVA-ERROR001..007` | CL-1 | `Result` must-use, `?`, `fail e;` discipline |
| `RACE` | `NOVA-RACE001..006` | CL-1/CL-3 | `ParallelSafe`, actor isolation, shared mutation |
| `SYNC` | `NOVA-SYNC001..006` | CL-1/CL-3 | Structured concurrency form and bounded primitives |
| `LIN` | `NOVA-LIN001..003` | CL-1 | Linear (consume-exactly-once) handles, generic fallback |
| `OP` | `NOVA-OP001..005` | CL-0/CL-1 | Operators, precedence-shaped errors, places |
| `NUM` | `NOVA-NUM001..007` | CL-0/CL-1 | Literal ranges, const validation, `f16` |
| `TEXT` | `NOVA-TEXT001..010` | CL-0/CL-1 | `Str`/`String`/`Bytes`/`char` semantics (`spec/text.md`) |
| legacy `A` | `NOVA-A001..A012` | CL-1/CL-2 | Allocator heap domains (§7.1) |
| legacy `I` | `NOVA-I001..I012` | CL-0/CL-1 | Indexed types (§7.2) |
| legacy `T` | `NOVA-T001..T010` | CL-0/CL-1/CL-2 | Timers/deadlines/WCET (§7.3) |

## 1. Spans: scalar columns

Every diagnostic carries a span. `line`/`column` in candidate JSON (the
`Diagnostic` fields of `src/nova_conformance/runner.py:27`) are the span
start; the extended `span` object (§2) adds the end and byte offsets.

Rules (normative):

1. `start_line`, `end_line` are 1-based. Lines split on LF. A CRLF pair
   is one line break; the CR consumes no column. A final line without LF
   is still a line. A lone CR not part of CRLF is an unexpected
   character (`NOVA-LEX001`), counted as one scalar before rejection.
2. `start_col`, `end_col` are 1-based counts of **Unicode scalar
   values** (code points, Unicode 17.0.0 pin per `SPEC-0001.md` Unicode
   row) — not UTF-8 bytes, not UTF-16 units, not grapheme clusters, not
   display width. A tab is exactly 1 column. A combining mark is 1
   column (`e` + U+0301 = 2 columns). An astral character (e.g. U+1F600)
   is 1 column though it is 4 UTF-8 bytes and 2 terminal cells.
3. `end_col` is **exclusive**: one past the last scalar of the span.
   Zero-width spans (`start == end`) mark insertion points (missing
   token, missing effect, missing arm) and point at the scalar where
   the missing text belongs, or just past the last scalar on that line
   at end of input.
4. A leading U+FEFF BOM is stripped before lexing (`SPEC-0001.md`
   Unicode row: "BOM strip"; oracle lexer strips it) and consumes no
   column. An interior U+FEFF is an ordinary scalar (1 column) and
   normally `NOVA-LEX001`.
5. `start_byte` / `end_byte` (optional, extended object only) are
   0-based UTF-8 byte offsets from file start, BOM bytes included.
   They are derivable from the scalar span and must agree with it;
   validators may check consistency. Byte offsets exist for tools that
   slice files (editors, NVIF-style block spans); they never replace
   scalar columns in primary JSON fields.
6. Unknowable spans are `null`: file-level runtime audits
   (`NOVA-A012`, `NOVA-T010`) and source-less diagnostics carry
   `line: null, column: null` and no `span` (CLI may substitute
   `1:1` for display only, and must not invent a file position in JSON).
7. Disguise invariance covers verdict + primary code only, never the
   span: BOM/CRLF/blank/comment/ws rewrites (`normalize.py` disguise
   variants) legitimately move lines and columns. Spans are checked
   for internal consistency (rule 5), not against the undisguised file.

Worked example. Source line 1 is the scalars `"héllo"` (quote, h, é,
l, l, o, quote) = 7 scalars, 8 UTF-8 bytes (`é` = 2 bytes):

| Position | Scalar col | Byte offset (0-based, BOM absent) |
|---|---|---|
| opening `"` | 1 | 0 |
| `h` | 2 | 1 |
| `é` (U+00E9) | 3 | 2 |
| first `l` | 4 | 4 |
| closing `"` | 7 | 6 |
| end-exclusive after closing quote | 8 | 7 |

A diagnostic on the whole literal is therefore
`line: 1, column: 1, span: {start_line: 1, start_col: 1, end_line: 1, end_col: 8, start_byte: 0, end_byte: 7}`.
`len("héllo")` is still 6 (bytes, `spec/text.md` TX-LEN) — column
counting (scalars) and `len` (bytes) are different measures and MUST
NOT be conflated.

## 2. JSON schema (candidate diagnostics)

Candidate protocol (CR-CAND, `runner.py` module docstring): the
candidate writes a JSON result object with `verdict`, `primary_code`,
`diagnostics[]` (`code`, `severity`, `path`, `line`, `column`,
`message`), `exit_code`, `stdout`, `stderr`. The schema below is
backward compatible with that protocol: core fields are unchanged;
`span`, `invariants`, `related`, `help` are optional extensions.
`additionalProperties` stays open at the top level for forward
compatibility, because the runner ignores unknown fields.

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "nova-diagnostic/1",
  "title": "Nova candidate diagnostic",
  "type": "object",
  "required": ["code", "severity", "path", "line", "column", "message"],
  "additionalProperties": true,
  "properties": {
    "code": {
      "type": "string",
      "pattern": "^NOVA-(LEX|PARSE|TYPE|BORROW|EFFECT|ERROR|RACE|SYNC|LIN|OP|NUM|TEXT)[0-9]{3}$|^NOVA-[AIT][0-9]{3}$",
      "description": "Canonical registry code (section 6 or legacy section 7). A null code is allowed by the runner for code-less errors; registry diagnostics MUST carry one."
    },
    "severity": { "enum": ["error", "warning", "note"] },
    "path": { "type": "string", "description": "Repo-relative or as-reported path; normalization neutralizes roots (normalize.py)." },
    "line": { "type": ["integer", "null"], "minimum": 1 },
    "column": { "type": ["integer", "null"], "minimum": 1, "description": "1-based Unicode scalar column of span start (section 1)." },
    "end_line": { "type": ["integer", "null"], "minimum": 1 },
    "end_column": { "type": ["integer", "null"], "minimum": 1, "description": "Exclusive scalar column of span end." },
    "message": { "type": "string", "minLength": 1 },
    "span": {
      "type": "object",
      "required": ["start_line", "start_col", "end_line", "end_col"],
      "additionalProperties": true,
      "properties": {
        "start_line": { "type": "integer", "minimum": 1 },
        "start_col": { "type": "integer", "minimum": 1 },
        "end_line": { "type": "integer", "minimum": 1 },
        "end_col": { "type": "integer", "minimum": 1 },
        "start_byte": { "type": "integer", "minimum": 0 },
        "end_byte": { "type": "integer", "minimum": 0 }
      }
    },
    "invariants": { "type": "array", "items": { "type": "string" }, "description": "Spec invariant IDs, e.g. TX-SLICE, AL-D6, PI04, AI03 (section 8)." },
    "related": { "type": "array", "items": { "type": "string" }, "description": "Related canonical codes (specificity neighbours, section 3)." },
    "help": { "type": "string", "description": "One-line fix hint, as printed by explain (section 4)." }
  }
}
```

Normative reading of the schema:

- `line`/`column` are the span start, kept flat for compatibility with
  `runner.py:27-45` (`Diagnostic.normalized`); when `span` is present
  it must agree with the flat fields (`line == span.start_line`,
  `column == span.start_col`) — validators check agreement. End
  position lives in `span` (flat `end_line`/`end_column` are accepted
  mirrors, not required).
- `severity: "warning"` is reserved for codes marked warning in §6
  (`NOVA-EFFECT003`, `NOVA-RACE006`); a warning never makes a verdict
  illegal and never becomes `primary_code` of an illegal verdict.
  `NOVA-T010`/`NOVA-A012` audit events use `"note"` when the program
  verdict is legal (`TIMER-legal-08` precedent: legal program, runtime
  `Err`), `"error"` only when the audit itself fails the build.
- `primary_code` at result level (runner `CandidateResult`) must equal
  the `code` of the primary diagnostic selected by §3, or be `null`
  for legal/panic verdicts with no primary.

Example (two diagnostics, primary first after §3 ordering):

```json
{
  "verdict": "illegal",
  "primary_code": "NOVA-EFFECT005",
  "diagnostics": [
    {
      "code": "NOVA-EFFECT005",
      "severity": "error",
      "path": "src/main.nova",
      "line": 4,
      "column": 9,
      "message": "join() suspends: declare Suspend in the effect set",
      "span": { "start_line": 4, "start_col": 9, "end_line": 4, "end_col": 17, "start_byte": 41, "end_byte": 49 },
      "invariants": ["SPEC Concurrency"],
      "related": ["NOVA-EFFECT002", "NOVA-EFFECT007"],
      "help": "Add Suspend to the trailing !{...} set of the enclosing fn."
    }
  ],
  "exit_code": 2,
  "stdout": "",
  "stderr": ""
}
```

## 3. Dedup and ordering

Diagnostics are emitted freely during checking, then normalized once
before reporting. `diagnostics[]` order in JSON is the §3.1 sort;
`primary_code` is selected by §3.2. The two are related but not
identical: the primary is the most specific earliest diagnostic, and
in practice it sorts first.

### 3.1 Sort order for `diagnostics[]`

Sort ascending by `(stage_rank, path, start_line, start_col, code)`
where `stage_rank` is CL-0 = 0, CL-1 = 1, CL-2 = 2, CL-3 = 3 and
`null` line sorts last within its stage. The sort is stable and total:
two diagnostics never compare equal unless they are exact duplicates
(§3.3). Message text never influences order (messages are
normalization-sensitive; codes and spans are not).

### 3.2 Primary-code selection

Apply in order; the first rule that discriminates wins:

1. **Stage.** Lowest stage_rank wins (CL-0 beats CL-1 beats CL-2).
   A front-end error therefore outranks every static error in the
   same file. Front ends MAY stop at the first CL-0 diagnostic per
   file; if they continue, §3.1 order still makes that first error
   primary.
2. **Specificity.** A specific code beats a generic fallback at an
   overlapping span. Fallbacks (suppressed as primary, and normally
   not emitted at all, when a specific code covers the same span):
   `NOVA-PARSE001` (generic expected-token), `NOVA-TYPE001` (generic
   mismatch), `NOVA-EFFECT002` (generic missing effect),
   `NOVA-OP001` (generic operand mismatch), `NOVA-LIN*` (generic
   linear-handle fallback, §6.9). Canonical examples: missing
   `ClockRead` is `NOVA-T008`, not `NOVA-EFFECT002`; missing `Suspend`
   is `NOVA-EFFECT005`, not `NOVA-EFFECT002`; `str[i]` is
   `NOVA-TEXT001`, not `NOVA-TYPE001`; a non-exhaustive index match
   is `NOVA-I011`, not `NOVA-TYPE011`; stale timer use is
   `NOVA-T003`, not `NOVA-LIN001`; `SendOwner` sent with a live alias
   is `NOVA-A010`, not `NOVA-BORROW005`.
3. **Span.** Earliest span by `(start_line, start_col)` wins; ties go
   to the larger span (outermost construct) — e.g. a whole-call
   `NOVA-RACE001` at the `par_map` call site beats an inner generic
   mismatch in an argument.
4. **Code.** Lexicographically smallest code wins. This is a pure
   tiebreak for determinism; it must never be reachable in a
   well-formed checker (rules 1–3 decide all real cases).

Warnings (`NOVA-EFFECT003`, `NOVA-RACE006`) are never primary for an
illegal verdict. If only warnings exist, the verdict is legal and
`primary_code` is `null`.

### 3.3 Deduplication

- **Exact duplicates collapse.** Key: `(code, path, start_line,
  start_col, end_line, end_col)`. Keep the first occurrence (after
  §3.1 sort, keep the one with the longest message — messages carry
  the most context last).
- **Same code + same start, different end:** keep the widest span
  only.
- **Generic subsumed by specific:** drop fallback codes (§3.2 rule 2)
  whose span overlaps a specific code's span. Non-fallback codes at
  the same span are all kept (a site can legitimately be both
  `NOVA-BORROW003` and `NOVA-EFFECT007`).
- **Cascade suppression (optional, primary-safe):** a checker MAY
  suppress secondary errors caused by an already-reported primary in
  the same construct (classic recovery noise). Suppression MUST NOT
  change the primary, and MUST NOT suppress a lower-stage diagnostic
  in favour of a higher-stage one.
- Dedup runs after normalization of paths (`normalize.py` roots), so
  the same error reported via two path spellings collapses.

### 3.4 What must be invariant

Under every disguise variant (§1 rule 7) and across budgets/schedules
where the spec demands it (canonical tree, lowest-index error):
verdict and `primary_code` are invariant; spans and messages are not.
A candidate whose variants disagree on primary fails conformance
(runner disguise check), even if every variant is individually
"well-diagnosed".

## 4. `explain`

`nova explain <CODE>` (proposed CLI surface; no checker CLI exists yet)
prints the registry entry for one code. Contract:

- Accepts a canonical code (`NOVA-EFFECT005`), a legacy alias
  (`E2001`, `SV201`, `NOVA-E001`, `NOVA-A005`), or a fixture pin
  (`PI04`, `AI03`, `TX-SLICE` — §8) and resolves to the canonical code.
  Aliases print a `see:` line naming the canonical form. Unknown
  input prints `unknown diagnostic code: <input>` to stderr, exit 1.
  Missing/extra arguments are a usage error, exit 2.
- Text output is exactly these fields, in this order (absent fields
  omitted): `code`, `title`, `family`, `stage`, `severity`,
  `meaning`, `cause` (trigger conditions), `fix` (the `help` string),
  `invariants`, `related`, `source` (spec file + section).
- `--format json` (default `text`) emits one diagnostic-schema-shaped
  object (§2) minus location fields: `code`, `severity`,
  `message` (= title + meaning), `help`, `invariants`, `related`.
  JSON mode output MUST validate against §2 with `path`, `line`,
  `column` set to `""`, `null`, `null` (schema permits nulls).
- `explain` is read-only and total over the registry: every code in
  §6–§7 MUST resolve, and §9's script checks that every canonical
  code mentioned anywhere in §4-adjacent tooling is registered.

Example:

```
$ nova explain NOVA-EFFECT005
code: NOVA-EFFECT005
title: Suspender used without the Suspend effect
family: EFFECT
stage: CL-1
severity: error
meaning: A suspending operation (Handle.join(), chan send/recv, sleep,
  select, scope exit) occurs in a fn whose declared effect set does
  not contain Suspend (GRAMMAR section 6 charges Suspend at exactly
  checkpoints join/recv/send/sleep/select/scope-exit).
cause: inferred effects are not a subset of declared effects; the
  missing atom is Suspend.
fix: Add Suspend to the trailing !{...} set of the enclosing fn.
related: NOVA-EFFECT002 NOVA-EFFECT007
source: spec/GRAMMAR.md sections 3.2, 6; spec/SPEC-0001.md Async row
```

## 5. Reading the registry tables

Columns: **Code | Stage | Sev | Meaning** (trigger condition). Every
row's Meaning states the rejection condition; the matching fix is the
`explain` `fix`/`help` text (§4), omitted here to keep rows scannable.
`error` is the default severity; only rows marked `warning` differ.
Cross-family precedence is §3.2 rule 2: when a row's trigger also
matches a more specific code in another family, the specific code is
primary and this row is a fallback or not emitted (noted per row where
it matters).

## 6. Registry (new families)

### 6.1 LEX — token-level spelling (CL-0)

| Code | Stage | Sev | Meaning |
|---|---|---|---|
| NOVA-LEX001 | CL-0 | error | Unexpected character with no token (incl. lone CR, interior BOM, control char outside a literal) |
| NOVA-LEX002 | CL-0 | error | Unterminated string, char, or block comment (EOF or LF before close) |
| NOVA-LEX003 | CL-0 | error | Malformed integer-literal spelling: empty digit run after 0x/0o/0b, digit invalid for the base, underscore not between digits (range errors are NOVA-NUM001) |
| NOVA-LEX004 | CL-0 | error | Literal suffix present (e.g. 255u8); use ascription or a conversion call (no suffixes, SPEC Numerics) |
| NOVA-LEX005 | CL-0 | error | Malformed float-literal spelling: no digit on a side of the dot, bad exponent, misplaced underscore |
| NOVA-LEX006 | CL-0 | error | Char literal is not exactly one scalar (empty, or multi-scalar) |
| NOVA-LEX007 | CL-0 | error | Bad escape in string or char literal: unknown escape, malformed hex escape (incl. over 6 hex digits), surrogate or out-of-range code point |
| NOVA-LEX008 | CL-0 | error | Identifier longer than 255 UTF-8 bytes (SPEC Unicode row) |
| NOVA-LEX009 | CL-0 | error | Reserved keyword used where an identifier is required |
| NOVA-LEX010 | CL-0 | error | Source bytes are not valid UTF-8 (BOM prefix is stripped and is not this error) |

### 6.2 PARSE — grammar and rejected forms (CL-0)

| Code | Stage | Sev | Meaning |
|---|---|---|---|
| NOVA-PARSE001 | CL-0 | error | Generic expected-token failure (fallback; every specific code below beats it) |
| NOVA-PARSE002 | CL-0 | error | Missing mandatory braces; braceless or single-statement body form |
| NOVA-PARSE003 | CL-0 | error | Missing semicolon after a simple statement (legacy SV201..SV203 range, superseded) |
| NOVA-PARSE004 | CL-0 | error | Semicolon after a block statement, where termination forbids it |
| NOVA-PARSE005 | CL-0 | error | Empty statement: lone semicolon with no preceding simple statement (legacy SV201..SV203 range, superseded) |
| NOVA-PARSE006 | CL-0 | error | async fn or async block form (Model B rejected; legacy E2001; use spawn/join plus Suspend) |
| NOVA-PARSE007 | CL-0 | error | await in prefix or postfix position (legacy E2002; use Handle.join()) |
| NOVA-PARSE008 | CL-0 | error | Builtin Task or Future type spelling in type position (legacy E2003; use Handle of T) |
| NOVA-PARSE009 | CL-0 | error | Square-bracket generics (Result[T,E] spelling); brackets are index, slice, or list only |
| NOVA-PARSE010 | CL-0 | error | Tiered visibility spelling pub(crate) or pub(super); visibility is module-boundary pub only |
| NOVA-PARSE011 | CL-0 | error | Lifetime syntax (apostrophe name) in type or other non-expression position; borrows are region-inferred, no lifetime production exists |
| NOVA-PARSE012 | CL-0 | error | Macro definition or invocation form (bang-brace or bang-paren after an identifier); bang introduces effect sets only |
| NOVA-PARSE013 | CL-0 | error | if let form (use match with leading-dot constructors and when guards) |
| NOVA-PARSE014 | CL-0 | error | Float literal in pattern position (no float-pattern production) |
| NOVA-PARSE015 | CL-0 | error | Bare enum constructor where a leading-dot constructor is required (pattern or expression position) |
| NOVA-PARSE016 | CL-0 | error | Struct literal as unparenthesised if, while, for, or match condition (ambiguous with the following block) |
| NOVA-PARSE017 | CL-0 | error | Exception construct form: try, catch, throw, or raise used as a construct (words are legal identifiers; forms are diagnosed) |
| NOVA-PARSE018 | CL-0 | error | Non-canonical effect spelling: effects braces or brackets, requires clause, or algebraic handle/perform handlers (trailing bang-brace set only) |
| NOVA-PARSE019 | CL-0 | error | par_map/par_reduce method form (receiver call); prefix form with on: label only (fixture PI07) |
| NOVA-PARSE020 | CL-0 | error | spawn written with call parentheses or as a task block synonym (spawn braces only, inside scope) |

### 6.3 TYPE — names, types, calls, traits (CL-1)

| Code | Stage | Sev | Meaning |
|---|---|---|---|
| NOVA-TYPE001 | CL-1 | error | Type mismatch, generic (fallback; specific TEXT, I, A, T, EFFECT codes beat it). Fixture AI04 (ask message type vs ActorRef message type) pins here |
| NOVA-TYPE002 | CL-1 | error | Unknown or unbound name in name position (incl. supervise/restart vocabulary, fixture AI05; banned lossy-conversion names are NOVA-TEXT006) |
| NOVA-TYPE003 | CL-1 | error | Duplicate definition in one scope, including NFC-equivalent identifier collision |
| NOVA-TYPE004 | CL-1 | error | Arity mismatch at a call (wrong argument count for the callee) |
| NOVA-TYPE005 | CL-1 | error | Argument label mismatch: missing required label, unknown label, or duplicate label at a call (labels are part of the signature) |
| NOVA-TYPE006 | CL-1 | error | Module-boundary visibility violation (unexported name used outside its module subtree, or pub use facade beyond module reach) |
| NOVA-TYPE007 | CL-1 | error | Coherence or orphan-rule violation (trait not local and Self head not local) |
| NOVA-TYPE008 | CL-1 | error | Ambiguous or unresolved associated-type projection (unqualified projection legal only when unambiguous) |
| NOVA-TYPE009 | CL-1 | error | Associated-type default, GAT, or specialisation attempt (no defaults, no GATs, no specialisation in v1) |
| NOVA-TYPE010 | CL-1 | error | Unsatisfied trait or generic bound at an instantiation or call |
| NOVA-TYPE011 | CL-1 | error | Non-exhaustive or redundant match arms over values (index-pattern matches are NOVA-I011) |
| NOVA-TYPE012 | CL-1 | error | Match guard is not Bool-typed (guards are when-expressions of type Bool only) |
| NOVA-TYPE013 | CL-1 | error | reflect of T used at runtime (comptime-only; runtime sees Erased identity only) |
| NOVA-TYPE014 | CL-1 | error | Comptime evaluation limit exceeded (fuel, depth, or allocation cap for one comptime evaluation) |

### 6.4 BORROW — ownership and region-inferred borrows (CL-1)

| Code | Stage | Sev | Meaning |
|---|---|---|---|
| NOVA-BORROW001 | CL-1 | error | Use of a moved non-Copy value (ordinary values; linear handles are NOVA-LIN001) |
| NOVA-BORROW002 | CL-1 | error | Direct assignment to an immutable place (let without mut) |
| NOVA-BORROW003 | CL-1 | error | Conflicting live borrows: mutable borrow while any borrow is live, or mutation of String/Bytes-class storage while a derived view is live (TX-OWN) |
| NOVA-BORROW004 | CL-1 | error | Borrowed value escapes its owner region, generic (ScopeArena escape is NOVA-A004, timer escape is NOVA-T002, Handle escape is NOVA-SYNC002) |
| NOVA-BORROW005 | CL-1 | error | Move while borrowed, generic (SendOwner sent with retained alias is the specific NOVA-A010) |
| NOVA-BORROW006 | CL-1 | error | Mutable borrow taken of an immutable place or through an immutable borrow |

### 6.5 EFFECT — effect atoms and Suspend charging (CL-1)

The atom set is closed (`GRAMMAR.md` §3.2): 18 granular atoms
(`ClockRead EnvRead EnvWrite FsCreate FsDelete FsMetadata FsRead
FsWrite IoRead IoWrite NetConnect NetListen NetRecv NetSend
ProcessControl ProcessSpawn RandomRead ThreadSpawn`) plus retained
`alloc panic sync log Suspend`. The timers slice's lowercase `clock`
spelling is superseded by `ClockRead` (GRAMMAR wins, its §0); a
missing `ClockRead` is still pinned as `NOVA-T008` by timer fixtures.

| Code | Stage | Sev | Meaning |
|---|---|---|---|
| NOVA-EFFECT001 | CL-1 | error | Unknown or illegal atom spelling in an effect set (coarse io/fs/net, lowercase clock/env, async, or spawn as atom spellings; spawn charges ThreadSpawn) |
| NOVA-EFFECT002 | CL-1 | error | Inferred effects not a subset of the declared set, generic (missing Suspend is NOVA-EFFECT005, missing ThreadSpawn is NOVA-EFFECT006, missing sync is NOVA-EFFECT007, missing ClockRead for timer ops is NOVA-T008; fallback) |
| NOVA-EFFECT003 | CL-1 | warning | Declared effect never inferred (over-declaration is permitted; warning only, never an illegal primary) |
| NOVA-EFFECT004 | CL-1 | error | Function-type effect mismatch (fn-type value effects not a subset of the target fn type effect set) |
| NOVA-EFFECT005 | CL-1 | error | Suspending operation (join, chan send/recv, sleep, select, scope exit) in a fn whose declared set lacks Suspend |
| NOVA-EFFECT006 | CL-1 | error | spawn block in a fn whose declared set lacks ThreadSpawn |
| NOVA-EFFECT007 | CL-1 | error | join, recv, send, or select in a fn whose declared set lacks sync (charged in addition to Suspend where the op suspends) |
| NOVA-EFFECT008 | CL-1 | error | Effectful operation inside a comptime fn (comptime evaluation is pure and deterministic) |

### 6.6 ERROR — Result, ?, fail discipline (CL-1)

Supersedes the unenumerated legacy range `NOVA-E001..E007` one-for-one
in count and subject. No conformance fixture used the legacy codes
(grep-verified at registry creation, §9), so nothing is re-pinned.

| Code | Stage | Sev | Meaning |
|---|---|---|---|
| NOVA-ERROR001 | CL-1 | error | Unused Result value as an expression statement without postfix ? (must-use) |
| NOVA-ERROR002 | CL-1 | error | Result value bound and discarded (binding discard of a must-use value) |
| NOVA-ERROR003 | CL-1 | error | Result value in tail position of a Unit block (implicit discard) |
| NOVA-ERROR004 | CL-1 | error | Postfix ? with no direct From impl from the operand error type to the enclosing error type |
| NOVA-ERROR005 | CL-1 | error | Postfix ? whose propagation needs a transitive From chain (direct From only; no closure) |
| NOVA-ERROR006 | CL-1 | error | fail statement outside a Result-returning context |
| NOVA-ERROR007 | CL-1 | error | fail payload type differs from the enclosing declared error type |

### 6.7 RACE — ParallelSafe, actor isolation, shared mutation (CL-1/CL-3)

`BORROW` owns single-thread ownership; `RACE` owns concurrent-use
contracts that only bite at concurrent invocation sites (`par_*`
element functions, actor handlers, spawned tasks). Allocator-shared
specifics (`NOVA-A008`, `NOVA-A010`) beat the generic rows here.

| Code | Stage | Sev | Meaning |
|---|---|---|---|
| NOVA-RACE001 | CL-1 | error | ParallelSafe effect violation: par element function effects outside {alloc, panic} plus nested-join effects (fixture PI03) |
| NOVA-RACE002 | CL-1 | error | ParallelSafe non-join sync: actor post/send/ask/stop or other blocking sync inside a par element function (fixture PI04) |
| NOVA-RACE003 | CL-1 | error | ParallelSafe mutable capture: element closure captures a mutable place or takes a mutable borrow of a capture (fixture PI05) |
| NOVA-RACE004 | CL-3 | error | Actor state or message storage shared mutably outside the handler (state reachable only through messages) |
| NOVA-RACE005 | CL-1 | error | Mutable place captured into a spawned task, generic (Shared-contents mutable escape is NOVA-A008) |
| NOVA-RACE006 | CL-3 | warning | Statically obvious self send/ask deadlock (handler sending to its own full mailbox, or asking itself); checker MAY reject, conformance does not require it, warning only |

### 6.8 SYNC — structured concurrency form (CL-1/CL-3)

| Code | Stage | Sev | Meaning |
|---|---|---|---|
| NOVA-SYNC001 | CL-3 | error | spawn (or spawn_actor) outside a scope block; no detached tasks (legacy E2004-class; fixture AI03) |
| NOVA-SYNC002 | CL-3 | error | Scope-bound handle escapes its scope, generic (Handle or ActorRef returned, stored, or sent past scope exit; arena escape is NOVA-A004, timer escape is NOVA-T002) |
| NOVA-SYNC003 | CL-3 | error | Bounded primitive capacity is a zero or negative constant (chan capacity, actor mailbox capacity; governs constant spellings, fixture AI01) |
| NOVA-SYNC004 | CL-3 | error | Bounded primitive capacity is not a comptime constant (fixture AI02) |
| NOVA-SYNC005 | CL-3 | error | Unbounded or default-capacity spelling of a bounded primitive (chan or mailbox; capacity is required, N greater than 0 const) |
| NOVA-SYNC006 | CL-3 | error | Unsupported select form: no arms, or priority-ordered arms (fair rotation only, no priority production) |

### 6.9 LIN — linear handles, generic fallback (CL-1)

Linear handles (a scope-bound `Handle` consumed by `join()`, timer and
watchdog owner handles) are consumed exactly once. Specific families
win: stale timer/watchdog use is `NOVA-T003`, second watchdog owner is
`NOVA-T006`, aliased `SendOwner` send is `NOVA-A010`. `LIN` is the
fallback for all other linear handles.

| Code | Stage | Sev | Meaning |
|---|---|---|---|
| NOVA-LIN001 | CL-1 | error | Consuming call repeated on an already-consumed handle (join() twice, or join after scope exit), generic |
| NOVA-LIN002 | CL-1 | error | Copy or clone of a move-only linear handle, generic (watchdog sharing is NOVA-T006) |
| NOVA-LIN003 | CL-1 | error | Second consume path created by aliasing a linear handle alongside its owner, generic |

### 6.10 OP — operators and places (CL-0/CL-1)

| Code | Stage | Sev | Meaning |
|---|---|---|---|
| NOVA-OP001 | CL-1 | error | Operand types incompatible with the operator, generic static form (bare Instant arithmetic is the specific CL-0 NOVA-T009; postfix ? misuse is ERROR family, never OP) |
| NOVA-OP002 | CL-0 | error | Chained comparison through a non-associative operator (a == b == c, a < b < c spellings) |
| NOVA-OP003 | CL-0 | error | Chained range operator (ranges are non-associative) |
| NOVA-OP004 | CL-0 | error | Constant shift amount out of range for the operand width (negative constant, or at or beyond bit width; non-constant bad shifts trap at runtime, exit 101, no code) |
| NOVA-OP005 | CL-1 | error | Assignment target is not a place (literal, call result, or other temporary; place-ness is semantic) |

### 6.11 NUM — literal ranges and const validation (CL-0/CL-1)

| Code | Stage | Sev | Meaning |
|---|---|---|---|
| NOVA-NUM001 | CL-0 | error | Integer literal out of range for its target type (unconstrained defaults to i64; overflow is a compile error, never a wrap) |
| NOVA-NUM002 | CL-0 | error | Float literal unrepresentable in its target type (unconstrained defaults to f64) |
| NOVA-NUM003 | CL-1 | error | isize or usize named as a type (no such types; use sized integers) |
| NOVA-NUM004 | CL-1 | error | Arithmetic on f16 (storage only; promote to f32) |
| NOVA-NUM005 | CL-1 | error | Literal budget value invalid for a validated-positive constructor type (par budget 0 or negative, fixtures PI01/PI06; a computed zero fails at Budget construction as a runtime Err, not this code) |
| NOVA-NUM006 | CL-0 | error | Const Duration unrepresentable (millis_const overflow in a const context; runtime constructors return Err(.Overflow) instead) |
| NOVA-NUM007 | CL-0 | error | Comptime-constant arithmetic overflow folded at compile time (runtime overflow traps with exit 101 and carries no code) |

### 6.12 TEXT — Str, String, Bytes, char semantics (CL-0/CL-1)

Pins `spec/text.md` TX-CHAR/TX-LEN/TX-SLICE/TX-CONV/TX-INTERP/TX-DISP.
Char-literal spelling is `NOVA-LEX006`/`NOVA-LEX007`; rows here own
text-value semantics. Runtime mid-scalar slicing panics (exit 101) and
carries no diagnostic code.

| Code | Stage | Sev | Meaning |
|---|---|---|---|
| NOVA-TEXT001 | CL-0 | error | Integer indexing of Str or String (str[i] is ill-typed; use chars iteration) (fixture text_index_by_int) |
| NOVA-TEXT002 | CL-0 | error | Constant slice indices interior to a scalar or out of range on a text value (fixture text_slice_const_mid_scalar) |
| NOVA-TEXT003 | CL-1 | error | Bytes or byte view used where Display is required (interpolation hole or print) (fixture text_bytes_not_display) |
| NOVA-TEXT004 | CL-1 | error | Implicit text conversion beyond the permitted Str and byte-view coercions (Bytes to String; use from_utf8) (fixture text_bytes_to_string_implicit) |
| NOVA-TEXT005 | CL-1 | error | Interpolation or print argument type lacks Display (no Debug fallback, no auto-derive) |
| NOVA-TEXT006 | CL-1 | error | Lossy or unchecked UTF-8 conversion attempted (from_utf8_lossy and unchecked text constructors do not exist in v1) |
| NOVA-TEXT007 | CL-0 | error | Format specifier inside an interpolation hole (reserved in v1; holes are bare expressions) |
| NOVA-TEXT008 | CL-0 | error | Interpolation inside a char or byte literal (interpolation exists in double-quoted strings only) |
| NOVA-TEXT009 | CL-0 | error | Malformed interpolation hole: empty hole or unmatched brace (double braces are literal braces) |
| NOVA-TEXT010 | CL-1 | error | Equality comparison between Bytes and String-class types (such == is a compile error; convert explicitly) |

## 7. Legacy families (preserved verbatim)

Meanings and stages below are copied from their owning sections; codes
are unchanged so existing fixtures and the manifest stage map keep
working. Stage note for `NOVA-A002`: the owning table says CL-0/CL-1;
the manifest maps it CL-1 (`manifest.py._LEVEL_STAGE`). This registry
pins producer stage CL-1 (detection is in type position during
checking) and records CL-0 detection (legacy name at lex/scan time) as
permitted earlier emission; §3.2 stage rule still gives a single
deterministic primary per fixture because detection stage is fixed by
the producing checker and fixtures pin the primary, not the stage.

### 7.1 Allocators `NOVA-A*` (spec/SPEC-ALLOCATORS.md section 5)

| Code | Stage | Sev | Meaning |
|---|---|---|---|
| NOVA-A001 | CL-1 | error | Allocation site classified UnknownHeap (ambiguous or uninferable domain, AL-D6) |
| NOVA-A002 | CL-1 | error | Legacy mode name Transfer or Share in mode position; rename hint SendOwner or Shared |
| NOVA-A003 | CL-1 | error | Domain-by-mode combination rejected by the domain-mode matrix |
| NOVA-A004 | CL-1 | error | ScopeArena or TaskScope escape past scope or join (AL-D1, AL-D2) |
| NOVA-A005 | CL-1 | error | Growth without provable quiescence (AL-Q1, AL-Q3); dynamic form traps |
| NOVA-A006 | CL-1 | error | Illicit free: arena, Sealed, or RuntimeHeap backing, double-free, or free of a borrowed handle; dynamic form traps |
| NOVA-A007 | CL-1 | error | Mutation of Sealed contents (write, mutable borrow, or unseal) (AL-M3) |
| NOVA-A008 | CL-1 | error | Unsynchronised or mutable cross-task access to Shared contents; missing sync (AL-M2) |
| NOVA-A009 | CL-1 | error | User code naming RuntimeHeap at an allocation, growth, or free site (AL-D5, AL-D8) |
| NOVA-A010 | CL-1 | error | SendOwner sent while an alias or borrow is retained (AL-M1) |
| NOVA-A011 | CL-1 | error | ExplicitHeap destroyed or freed before join of tasks holding its handles (AL-D3) |
| NOVA-A012 | CL-2 | error | Runtime audit: UnknownHeap count above zero at a quiescence snapshot or exit (AL-A2) |

### 7.2 Indexed types `NOVA-I*` (spec/indexed.md, Diagnostics)

| Code | Stage | Sev | Meaning |
|---|---|---|---|
| NOVA-I001 | CL-0 | error | Index-kind mismatch: kind-confused position, binder used with two kinds, or kind-annotation conflict |
| NOVA-I002 | CL-0 | error | Symbolic arithmetic in an index term (remedy: literal or Succ of binder) |
| NOVA-I003 | CL-1 | error | User indexed type or GADT: index binder on a user type, struct, or enum; constructor fixing an index |
| NOVA-I004 | CL-1 | error | Dependent runtime use: index as a runtime value, runtime match on an index binder, or index stored in a field or container |
| NOVA-I005 | CL-0 | error | Invalid index term: runtime expression, float, or negative literal in index position |
| NOVA-I006 | CL-1 | error | Static reshape numel mismatch with both indices closed and provably unequal |
| NOVA-I007 | CL-1 | error | Reshape unprovable without a symbolic law or with a binder target |
| NOVA-I008 | CL-1 | error | Implicit indexed conversion without reshape or reshape_checked |
| NOVA-I009 | CL-0 | error | Constant index out of range for a closed index |
| NOVA-I010 | CL-0 | error | Ragged tensor literal, or literal shape differing from the ascribed Shape |
| NOVA-I011 | CL-0 | error | Index pattern match non-exhaustive or redundant |
| NOVA-I012 | CL-1 | error | Reshape element-type change (reshape preserves the element type exactly) |

### 7.3 Timers `NOVA-T*` (spec/timers.md section 9)

| Code | Stage | Sev | Meaning |
|---|---|---|---|
| NOVA-T001 | CL-1 | error | Wall or system time used as a deadline or timer source (no monotonic conversion exists) |
| NOVA-T002 | CL-1 | error | Timer escapes its scope activation (return, store, or send past exit) |
| NOVA-T003 | CL-1 | error | Use of a timer or watchdog handle after consumption, disarm, or activation end, statically provable (dynamic form is runtime Err(.StaleGeneration)) |
| NOVA-T004 | CL-1 | error | Constant-invalid retry budget (attempts 0, window 0, or exponential cap below base) |
| NOVA-T005 | CL-1 | error | Periodic misuse: policy omitted, constant period 0, or CatchUp(0) |
| NOVA-T006 | CL-1 | error | Watchdog single-owner violation, statically provable (second owner, shared handle, or alien feed) |
| NOVA-T007 | CL-1 | error | WCET misuse: cyclic graph, budget at or below resolution or 0, structural bound over budget, Verified subset violation, or periodic Verified budget over period |
| NOVA-T008 | CL-1 | error | Timer, deadline, timeout, or wcet operation without the clock effect |
| NOVA-T009 | CL-0 | error | Bare plus or minus arithmetic on Instant (use checked_add or saturating_add) |
| NOVA-T010 | CL-2 | note | Runtime stale-owner or stale-generation rejection (audit event; verdict is the runtime Err, not program rejection) |

### 7.4 Superseded aliases (explain resolves these; checkers never emit them)

| Alias | Canonical | Note |
|---|---|---|
| NOVA-E001..E007 (range) | NOVA-ERROR001..007 | Range was cited but never enumerated; section 6.6 is the enumeration. explain of any NOVA-E00n prints the section 6.6 table with a see line |
| SV201, SV202, SV203 | NOVA-PARSE003..005 | Sources cite the three IDs collectively for termination; section 6.2 splits them normatively (exact historic 1:1 split is unrecorded) |
| E2001 | NOVA-PARSE006 | async fn migration diagnostic |
| E2002 | NOVA-PARSE007 | await migration diagnostic |
| E2003 | NOVA-PARSE008 | Task/Future migration diagnostic |
| E2004 (class) | NOVA-SYNC001 | GRAMMAR section 8.1 cites an E2004-class scope error for spawn outside scope |
| E100..E114 | (NVIF namespace) | Trace-format codes, spec/NVIF.md section 8; not NOVA codes, listed for explain completeness |

## 8. Fixture pin mapping (consolidation)

Fixtures that already pin a primary (`ALLOC-*`, `indexed_*`,
`TIMER-*`) are unchanged. The fixtures below previously named only an
invariant pin and no `NOVA-*` primary; this table assigns each its
primary under §3.2 (specificity noted where a generic fallback loses):

| Fixture pin | Primary code | Loses to (fallback, not emitted) |
|---|---|---|
| text_index_by_int (TX-SLICE) | NOVA-TEXT001 | NOVA-TYPE001 |
| text_slice_const_mid_scalar (TX-SLICE) | NOVA-TEXT002 | NOVA-TEXT001 (indexing row; slicing row is specific) |
| text_bytes_not_display (TX-DISP) | NOVA-TEXT003 | NOVA-TEXT005 (generic Display row; binary row is specific) |
| text_bytes_to_string_implicit (TX-CONV) | NOVA-TEXT004 | NOVA-TYPE001 |
| AI01 actors-capacity-zero | NOVA-SYNC003 | NOVA-NUM005 (budget const row; bounded-primitive row wins for chan/mailbox) |
| AI02 actors-capacity-nonconst | NOVA-SYNC004 | (none) |
| AI03 actors-spawn-outside-scope | NOVA-SYNC001 | NOVA-PARSE020 (spawn spelling row; form parses, scope rule is semantic) |
| AI04 actors-ask-wrong-message-type | NOVA-TYPE001 | (generic row is primary; no specific message-type code exists) |
| AI05 actors-supervision-v1 | NOVA-TYPE002 | (none) |
| PI01 par-budget-zero | NOVA-NUM005 | NOVA-SYNC003 (capacity row; budget is a numeric validated type, not a bounded primitive) |
| PI02 par-on-not-sequence | NOVA-TYPE001 | (generic row is primary by design) |
| PI03 par-element-effectful-io | NOVA-RACE001 | NOVA-EFFECT002 (generic missing/extra effect; ParallelSafe row is specific) |
| PI04 par-element-asks-actor | NOVA-RACE002 | NOVA-RACE001 (general effect row; non-join sync row is specific) |
| PI05 par-element-mutates-capture | NOVA-RACE003 | NOVA-BORROW003 (borrow conflict; capture row is specific at the par call site) |
| PI06 par-budget-negative | NOVA-NUM005 | (none) |
| PI07 par-method-form | NOVA-PARSE019 | NOVA-TYPE004 (arity; form row is specific and lower stage) |

Runtime-pinned legal programs carry no primary: mid-scalar text
slicing and indexed OOB panic with exit 101; `TIMER-legal-08` stale
feed is the `NOVA-T010` audit note. Legal `par_*` error-selection
fixtures (lowest-index wins) are semantics, not diagnostics.

## 9. Verification (no duplicate codes)

Run from the repo root (or pass the path to `DIAGNOSTICS.md` as the
script argument); the script is self-contained:

```bash
python3 - <<'PY'
import re, sys
from pathlib import Path
root = Path(sys.argv[1] if len(sys.argv) > 1 else "spec/DIAGNOSTICS.md").resolve()
text = root.read_text(encoding="utf-8")
rows = re.findall(r"^\| (NOVA-[A-Z0-9]+) \|", text, re.M)
dups = sorted({c for c in rows if rows.count(c) > 1})
print(f"registry rows={len(rows)} unique={len(set(rows))}")
print("duplicates:", dups or "none")
assert not dups, dups
assert len(rows) == len(set(rows))
# every primary pinned by a conformance fixture must be registered
repo = root.parent.parent
pinned = set(re.findall(r"primary=(NOVA-[A-Z0-9]+)",
                        "\n".join(p.read_text(encoding="utf-8", errors="ignore")
                                  for p in repo.rglob("*.nova"))))
missing = sorted(pinned - set(rows))
print(f"fixture primaries={len(pinned)} unregistered={missing or 'none'}")
assert not missing, missing
print("OK: no duplicate codes; all fixture primaries registered")
PY
```

Expected output at registry creation (counts per §6–§7: new families
LEX 10, PARSE 20, TYPE 14, BORROW 6, EFFECT 8, ERROR 7, RACE 6, SYNC 6,
LIN 3, OP 5, NUM 7, TEXT 10 = 102; legacy A 12, I 12, T 10 = 34;
total 136 rows):

```
registry rows=136 unique=136
duplicates: none
fixture primaries=32 unregistered=none
OK: no duplicate codes; all fixture primaries registered
```

Per-family contiguity (001..max with no gaps) is implied by the counts
above and the ascending tables; an editor adding a code MUST append
the next number and re-run the script, expecting rows and unique to
grow together by exactly one. Inventing a code outside this file, or
reusing a retired alias (§7.4) as an emitted primary, fails the same
check by construction: the alias spellings never appear as leading
table cells in §6, and fixture primaries are validated against the
registry set.

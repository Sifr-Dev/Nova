# Conformance audit — `.nova` fixtures

Snapshot: 2026-12-10T15:47:57+0200 (local time). Scope: all `*.nova` files under `conformance/legal/` and `conformance/illegal/` (`rglob("*.nova")`, sorted). Non-`.nova` corpus files (`.nvif`, golden `.out`, `.md`) are excluded from every count below. Regenerate by re-running the scan; the corpus is live-edited, so counts are a snapshot, not a pinned invariant.

Methods

- EXPECT (strict): first `EXPECT:` line in the leading `//` comment block, classified by the word after `EXPECT:` (`legal` / `illegal` / `panic`). A file with no such line is "missing strict EXPECT" even when `nova_conformance.manifest.parse_expectation` recovers a verdict from a `CL-<n> legal` line, a lowercase `expect:` / `expect-output:` line, or the directory name. Both counts are reported.
- Duplicates: filename stem (= manifest `id`), SHA-256 of raw bytes, comment-stripped whitespace-normalised code text, explicit header IDs (`ALLOC-...` / `TIMER-...`, `ALnn`/`PLnn`/`AI...`/`PI...`), and shared `primary=` diagnostic codes.
- Model B (code only): comments and string/char/byte-string literals are stripped before searching, so prose mentions do not count. Patterns: `\basync\b`, `\bawait\b`, `\bTask\b` (the legal domain name `TaskScope` is not a `Task` word and is excluded), `\beffects\s*\{`, and numeric-literal suffixes (a numeric literal glued directly to an identifier, e.g. `255u8`, `1.0f32`, `0xFFi64`; identifiers merely containing digits such as `Rec2Msg` are not suffix literals). Normative basis: GRAMMAR sections 0/6 and SPEC-0001 Async row — no `async fn`, no `await`, no builtin `Task[T]`/`Future`; tasks are `spawn { ... }` in a `scope{}` returning a handle joined with `.join()`, suspension charged as the `Suspend` atom in trailing `!{...}`; no literal suffixes (GRAMMAR section 2.3); effects are trailing `!{...}`, never `effects{...}`.

## Counts

| Directory | `.nova` files | strict `EXPECT: legal` | strict `EXPECT: illegal` | strict `EXPECT: panic` | missing strict `EXPECT:` |
|---|---:|---:|---:|---:|---:|
| `legal/` | 47 | 33 | 0 | 1 | 13 |
| `illegal/` | 63 | 0 | 63 | 0 | 0 |
| **total** | **110** | **33** | **63** | **1** | **13** |

Parsed verdicts (manifest dialect, `parse_expectation` with directory fallback): legal **44**, illegal **63**, panic **3**. By directory: `legal/` = 44 legal + 3 panic; `illegal/` = 63 illegal.

- EXPECT-vs-directory mismatches: **0**
  (`legal/` + `panic` is the manifest-legal runtime-panic form, not a mismatch.)
- `EXPECT: illegal checker rejection...` prose form (still strict-illegal): 12 files — `illegal/actors-ask-wrong-message-type.nova`, `illegal/actors-capacity-nonconst.nova`, `illegal/actors-capacity-zero.nova`, `illegal/actors-spawn-outside-scope.nova`, `illegal/actors-supervision-v1.nova`, `illegal/par-budget-negative.nova`, `illegal/par-budget-zero.nova`, `illegal/par-element-asks-actor.nova`, `illegal/par-element-effectful-io.nova`, `illegal/par-element-mutates-capture.nova`, `illegal/par-method-form.nova`, `illegal/par-on-not-sequence.nova`.
- Files with more than one `EXPECT:` line: 1
  - `legal/par-reduce-canonical-tree.nova`: `// EXPECT: legal par_reduce(on: [10, 20, 30], init: 100, sub) = Ok(100):` / `// EXPECT: par_reduce(on: [10, 20, 30, 40, 50], init: 0, sub) = Ok(-30):`

## Missing strict `EXPECT:` headers (13)

All 13 are in `legal/` and carry a `// CL-2 legal...` first line; the manifest parser therefore still assigns a verdict. None is missing every header dialect: **truly headerless fixtures (no `EXPECT:`, no lowercase `expect:`, no `CL-<n> legal|illegal`) = 0**. Sub-forms among the 13: lowercase `// expect-output:` (run-output pinned) and lowercase `// expect: panic` (runtime panic, parsed verdict `panic`).

| Fixture | Parsed verdict | Fallback dialect present | First header line |
|---|---|---|---|
| `legal/dynamic_as_bang_panics.nova` | panic | lowercase `// expect: panic` (+ `CL-2 legal` line) | `// CL-2 legal. Pins DY-CAST 4.3: failed as! traps (panic, exit 101), never a wrong-typed value.` |
| `legal/dynamic_comptime_reflect.nova` | legal | lowercase `// expect-output:` (+ `CL-2 legal` line) | `// CL-2 legal. Pins DY-REFL: reflect<T> and type_id<T>() inside comptime fn only.` |
| `legal/dynamic_dyn_trait.nova` | legal | lowercase `// expect-output:` (+ `CL-2 legal` line) | `// CL-2 legal. Pins DY-DYN (dyn Trait dispatch, plain-as upcast), DY-CAST is/as? on dyn.` |
| `legal/dynamic_erased_roundtrip.nova` | legal | lowercase `// expect-output:` (+ `CL-2 legal` line) | `// CL-2 legal. Pins DY-ERASED (.erased() owned+borrowed), DY-CAST is/as?/as!.` |
| `legal/dynamic_typeid.nova` | legal | lowercase `// expect-output:` (+ `CL-2 legal` line) | `// CL-2 legal. Pins DY-ID (type_id<T>() vs value.type_id(), alias identity, distinct types/instantiations).` |
| `legal/indexed_array_literal.nova` | legal | lowercase `// expect-output:` (+ `CL-2 legal` line) | `// CL-2 legal. Pins IX-TYPE (Array), IX-OPS (literal, len, index, mutate, iterate).` |
| `legal/indexed_bytes_fixed.nova` | legal | lowercase `// expect-output:` (+ `CL-2 legal` line) | `// CL-2 legal. Pins IX-TYPE (Bytes[N] vs dynamic Bytes, TX-OWN), IX-CONV (Bytes[N] -> Array[u8,N]).` |
| `legal/indexed_generic_shape.nova` | legal | lowercase `// expect-output:` (+ `CL-2 legal` line) | `// CL-2 legal. Pins IX-CONV binder proof by definitional identity: numel((N)) == N, so (N) <-> N reshapes for every N.` |
| `legal/indexed_oob_panics.nova` | panic | lowercase `// expect: panic` (+ `CL-2 legal` line) | `// CL-2 legal program, runtime panic. Pins IX-OPS: non-constant out-of-range index panics (never a Result).` |
| `legal/indexed_reshape.nova` | legal | lowercase `// expect-output:` (+ `CL-2 legal` line) | `// CL-2 legal. Pins IX-CONV static reshape (closed numel equality), element order preserved.` |
| `legal/indexed_reshape_checked.nova` | legal | lowercase `// expect-output:` (+ `CL-2 legal` line) | `// CL-2 legal. Pins IX-CONV reshape_checked (dynamic -> closed indexed; Ok and LengthMismatch).` |
| `legal/indexed_successor.nova` | legal | lowercase `// expect-output:` (+ `CL-2 legal` line) | `// CL-2 legal. Pins IX-PAT/IX-OPS: Succ(N) signatures, cons/tail, instantiation Succ(N) == 3 => N = 2.` |
| `legal/indexed_tensor_shape.nova` | legal | lowercase `// expect-output:` (+ `CL-2 legal` line) | `// CL-2 legal. Pins IX-TYPE (Tensor/Shape), IX-OPS (nested literal, t[i,j], linear t[k], len=numel).` |

## Duplicates

- Duplicate filename stems (= manifest ids): **0**
- Duplicate raw SHA-256 contents: **0**
- Duplicate comment-stripped, whitespace-normalised code bodies: **0**
- Explicit `ALLOC-...`/`TIMER-...` header IDs: 36 distinct, duplicate IDs **0**.
- `ALnn`/`PLnn`/`AI...`/`PI...` actors/par header IDs: 26 distinct, duplicate IDs **0**.
- Shared `primary=` codes are **not** duplicate fixtures (same diagnostic, distinct constructs): `E-DYN001` x2 (`illegal/dynamic_banned_any.nova`, `illegal/dynamic_banned_dynamic.nova`), `E-DYN005` x2 (`illegal/dynamic_dyn_assoc_trait.nova`, `illegal/dynamic_erased_field.nova`), `NOVA-A002` x2 (`illegal/ALLOC-illegal-02-legacy-transfer.nova`, `illegal/ALLOC-illegal-03-legacy-share.nova`).
- `CL-0`/`CL-1`/`CL-2` are conformance-level tags repeated across fixtures, not fixture IDs; their repetition is not a duplicate.

## Model B violations (code only)

| Pattern | Legal-dir files | Illegal-dir files | Total files |
|---|---:|---:|---:|
| `async` (`\basync\b`) | 7 | 6 | 13 |
| `await` (`\bawait\b`) | 5 | 4 | 9 |
| `Task` (`\bTask\b`, excl. `TaskScope`) | 0 | 0 | 0 |
| literal suffix (numeric literal glued to identifier) | 0 | 0 | 0 |
| `effects{` (`\beffects\s*\{`) | 0 | 0 | 0 |
| **union (any of the above)** | **7** | **6** | **13** |

`Future` (also banned by Model B, checked for completeness): 0 files in code.

Subtypes within the 13 union files: `async fn` declarations in 10 files; `async` as an effect atom (`!{clock, async}`) in 3 files (`legal/TIMER-legal-04-periodic-skip-and-coalesce.nova`, `legal/TIMER-legal-05-periodic-catchup-and-fail.nova`, `illegal/TIMER-illegal-05-periodic-no-policy.nova`); every `await` file also has `async fn`. No file has `Task`, a literal suffix, or `effects{` in code.

| Fixture | Dir / parsed verdict | Violation subtype | Code hits (line: token) |
|---|---|---|---|
| `illegal/ALLOC-illegal-05-taskscope-shared.nova` | illegal / illegal | `async fn` | async: L3 `async` |
| `illegal/ALLOC-illegal-07-grow-not-quiescent.nova` | illegal / illegal | `async fn`, `await` | async: L3 `async`; await: L12 `await` |
| `illegal/ALLOC-illegal-09-sendowner-alias.nova` | illegal / illegal | `async fn`, `await` | async: L3 `async`; await: L12 `await` |
| `illegal/ALLOC-illegal-11-heap-destroyed-before-join.nova` | illegal / illegal | `async fn`, `await` | async: L3 `async`; await: L13 `await` |
| `illegal/ALLOC-illegal-12-shared-mut-escape.nova` | illegal / illegal | `async fn`, `await` | async: L3 `async`; await: L10 `await` |
| `illegal/TIMER-illegal-05-periodic-no-policy.nova` | illegal / illegal | `async` effect atom in `!{...}` | async: L4 `async` |
| `legal/ALLOC-legal-02-task-promote-join.nova` | legal / legal | `async fn`, `await` | async: L3 `async`; await: L13 `await` |
| `legal/ALLOC-legal-04-sealed-publish.nova` | legal / legal | `async fn`, `await` | async: L3 `async`; await: L12 `await` |
| `legal/ALLOC-legal-05-shared-handles.nova` | legal / legal | `async fn`, `await` | async: L3 `async`; await: L13 `await` |
| `legal/ALLOC-legal-06-runtime-sites.nova` | legal / legal | `async fn`, `await` | async: L3 `async`; await: L13 `await` |
| `legal/TIMER-legal-04-periodic-skip-and-coalesce.nova` | legal / legal | `async` effect atom in `!{...}` | async: L13 `async` |
| `legal/TIMER-legal-05-periodic-catchup-and-fail.nova` | legal / legal | `async` effect atom in `!{...}` | async: L14 `async` |
| `legal/TIMER-legal-06-watchdog-single-owner.nova` | legal / legal | `async fn`, `await` | async: L10 `async`; await: L23 `await` |

Severity reading

- The 7 `legal/`-dir files are hard Model B violations: they are marked legal/executable but use rejected `async fn` / `await` / `async`-atom spellings (GRAMMAR diagnostics NOVA-PARSE006/007, NOVA-EFFECT001), so a Model-B checker must reject fixtures the corpus says to accept.
- The 6 `illegal/`-dir files are already expected to be rejected, but for other primary codes (`primary=` in their headers); their `async`/`await` is an incidental second rejection reason. If the checker reports the Model B parse/effect diagnostic first, the pinned primary code will not match — these fixtures should be migrated to `spawn`/`.join()` so each isolates its intended invariant, unless they are deliberately re-purposed as dedicated Model B rejection fixtures (with `EXPECT: illegal primary=NOVA-PARSE006/007`).

Comment/string-only mentions excluded from the violation count

- Suffix-like duration prose in comments (`100ms`, `10ms`, `+25ms`, ...): 7 files — `legal/TIMER-legal-01-min-inheritance.nova`, `legal/TIMER-legal-02-scoped-timer-generation.nova`, `legal/TIMER-legal-03-timeout-retry-budget.nova`, `legal/TIMER-legal-04-periodic-skip-and-coalesce.nova`, `legal/TIMER-legal-05-periodic-catchup-and-fail.nova`, `legal/TIMER-legal-07-wcet-tiers.nova`, `legal/TIMER-legal-08-watchdog-stale-feed.nova`. No suffix literal appears in code in any fixture.
- The bare word `effects` in comments only (no `effects{` anywhere): 2 files — `illegal/par-element-effectful-io.nova`, `legal/par-nested-helping-progress.nova`.
- Substring `Task` inside the legal domain name `TaskScope` in code: 2 files — `illegal/ALLOC-illegal-05-taskscope-shared.nova`, `legal/ALLOC-legal-02-task-promote-join.nova`. Word-`Task` in code: 0 files.

## Conclusions

1. Corpus size at snapshot: 110 `.nova` fixtures (47 legal-dir, 63 illegal-dir); strict EXPECT split 33 legal / 63 illegal / 1 panic, with 13 missing a strict uppercase `EXPECT:` header (all `CL-2 legal` + lowercase `expect:`/`expect-output:` in `legal/`; 0 truly headerless; 0 EXPECT-vs-directory mismatches).
2. Duplicates: none by stem, content hash, normalised code body, or explicit header ID. Shared `primary=` codes (3 codes shared) are distinct fixtures per diagnostic, listed above.
3. Model B: 13 files use `async` in code (13 files; 9 also use `await`); 0 files use word-`Task`, a literal suffix, or `effects{` in code. The 7 legal-dir offenders are the priority fix; the 6 illegal-dir offenders risk primary-code drift.

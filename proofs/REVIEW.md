# Nova — Adversarial Review of `proofs/` and SPEC-0001 "best / fastest / proven" Claims

**Date / snapshot:** 2026-12-11, working tree at `/home/sifr/sifr-dev/Nova`
(`spec/SPEC-0001.md` sha256 prefix `8b720c4279ba…`, 35 lines).
**Scope:** `proofs/` (see §0 — it did not exist before this file) and every
load-bearing claim in `spec/SPEC-0001.md`, plus the slice specs SPEC-0001
incorporates by reference (`SEMANTICS.md`, `race.md`, `parallel.md`,
`optimizer.md`, `timers.md`, `indexed.md`, `SPEC-ALLOCATORS.md`,
`BOOTSTRAP.md`) where they use the words *proof / theorem / guarantee /
verified / deterministic / fixpoint / ceiling*.
**Method:** `grep` inventories over `*.md`/`src/`/`tools/`/`bench/`;
direct reads of the cited sections; live runs of
`tools/run_conformance.py`, `nova_conformance verify`, and
`nova_conformance gate --gate gate0` (§7). The tree was being edited by a
parallel swarm during this review (e.g. `spec/SEMANTICS.md` appeared
mid-review; the manifest head changed between runs) — re-run §7 before
acting on any count.

Severity: **BLOCKER** = false as written today, contradicted by repo state
or by SPEC-0001 itself. **MAJOR** = presented as proven/guaranteed but only
sketched, assumed, or required-of-a-future-implementation. **MINOR** =
wording that invites a stronger reading than the evidence supports.

---

## 0. Headline verdict

1. **`proofs/` contained no proofs because it contained nothing.**
   `ls proofs` → `No such file or directory`; a tree-wide search finds no
   `.lean`/`.v`/`.thy`/`.agda` file and no file with `proof` in its name
   outside this review. Every "proof" in the repo is (a) a prose sketch
   ending in `∎`, (b) a definitional identity checked by a future checker,
   or (c) an empirical gate. None is a mechanised or even fully written
   mathematical proof. → **Required:** create the directory only with
   artefacts that actually discharge the claims in §2–§3, or relabel the
   claims as in §5. This file is a review, not a proof artefact.
2. **No literal "best / fastest / world-class / revolutionary" claim exists
   in any `*.md`.** `grep -rnEi '\b(best|fastest|world.class|revolutionary|unbeatable|state.of.the.art)\b' --include='*.md' .`
   → 0 hits. That part of the marketing surface is clean — and §4 shows the
   only runnable "Nova" artefact is in fact ~100–170× *slower* than CPython,
   so any future superlative would currently be falsified, not merely
   unproven.
3. **The overclaiming is functional, not lexical:** `SPEC-0001.md:3`
   "Single source of truth… Conflicts resolved by this file",
   `SPEC-0001.md:25` fixpoint, `SPEC-0001.md:29` performance "ceilings",
   `spec/SEMANTICS.md:893` "Determinism theorem", `spec/race.md:537`
   "RC-THM1 Race freedom … ∎", `spec/parallel.md:84` "Progress guarantee
   (MUST)", `spec/timers.md:422` tier named `Verified` — all stated in the
   present tense as properties, where the evidence supports at most
   *requirements on a future conforming implementation* (§2–§3).
4. **SPEC-0001 is internally inconsistent on its own headline rows**
   (effects atom set, async tiebreak, Gate0 signing) — §1. A file that
   contradicts itself within 35 lines cannot simultaneously be the
   conflict-resolution authority its line 3 claims.

Credit where due: `README.md:11-17` and `README.md:358-405` ("Status
(honest)"), `bench/compare.py:6-24`, and `bench/RESULTS.md:7-31` are
models of correct scoping and contradict the stronger pitch/spec readings
below. The required fix is mostly to make the *spec* tense match the
*README* tense, not to add new prose.

---

## 1. SPEC-0001.md — false or self-contradictory as written

### P-01 [BLOCKER] "Single source of truth… MUST cite NC/INV IDs" — `spec/SPEC-0001.md:3`

- Claim: later sections MUST cite NC/INV IDs and MUST NOT restate values
  divergently; conflicts are resolved by this file (`spec/SPEC-0001.md:3`).
- Evidence against: the only NC/INV-shaped citations in the file are
  dangling — `(NC-100 old repealed)` at `spec/SPEC-0001.md:12` and
  `(NC-40s)` at `spec/SPEC-0001.md:28`; no NC/INV registry exists in the
  file. Restatement below it diverges immediately: `spec/SPEC-0001.md:12`
  lists retained atom `async`, while `spec/SPEC-0001.md:16` mandates
  `Suspend` and no `async fn` (P-02); `spec/SPEC-0001.md:17` writes
  square-bracket `chan[T](…)` while `spec/GRAMMAR.md:660` rejects
  square-bracket generics. `DLOG-AUDIT.md:96-102` already flagged §1.4 of
  this exact split. Downstream slices restate divergently at scale:
  retained atoms `spawn`/`clock` appear in 34/26 `!{…}` sets across
  `spec/*.md` + `conformance/**/*.nova` (live grep, §7; inventoried at
  `DLOG-AUDIT.md:123-127,136-202`).
- **Downgrade:** `spec/SPEC-0001.md:3` → "Draft decision log. Sections
  SHOULD cite the DLOG/NOVA IDs defined here; where sections conflict,
  GRAMMAR.md §9 / DIAGNOSTICS.md govern until this file is reconciled."
  Delete or define NC-100/NC-40s. Do not claim conflict-resolution until
  P-02/P-03 are fixed.

### P-02 [BLOCKER] Effects row names the wrong closed set — `spec/SPEC-0001.md:12`

- `spec/SPEC-0001.md:12`: 18 granular atoms "plus `alloc`/`panic`/`sync`/
  `async`/`log` retained atoms". `async` is not a canonical atom anywhere
  else: `Suspend` is (`spec/GRAMMAR.md:217-239` per `DLOG-AUDIT.md:100,123`;
  `spec/SPEC-0001.md:16` itself). `README.md:90` correctly says 23 atoms
  including `Suspend` and excluding `async` — so README and SPEC-0001
  disagree on the set's membership while agreeing on the count.
- **Downgrade:** replace retained list with
  "`alloc`/`panic`/`sync`/`log`/`Suspend` (23 atoms total)". Strike every
  `async`-atom mention not inside a rejected-forms list.

### P-03 [BLOCKER] DLOG-0002 is provisional and self-conflicting, inside an "accepted" table — `spec/SPEC-0001.md:14-15`, `:35`, `:1`

- `spec/SPEC-0001.md:14`: "DLOG-0002 (proposed, pending tiebreak
  reconciliation)". `:15` then states three open conflicts (over-declaration
  exactness "CONFLICTS between tiebreak agents"; `alloc` charged "IS in
  others" vs "is NOT"; "Final async tiebreak pending (see swarm)") —
  directly above `:16` "**Model B (tiebreak winner)**". `:35`: "Synthesis
  in progress: sections arriving from 100+ general swarm." Yet `:1`
  titles the file "v1.0.0" and `:3` claims single-source-of-truth status.
- **Downgrade:** retitle to "SPEC-0001 v1.0.0-draft (DLOG-0001 accepted
  rows only)"; move `:15`'s three provisional items into an explicit
  "Open" list with owners; strike the stale conditional in `:15`
  ("if `async fn` adopted…") superseded by `:16` (see `DLOG-AUDIT.md:101`).

### P-04 [MAJOR] Errors row vs Async row: join "throws" — `spec/SPEC-0001.md:11` vs `:16`

- `:11`: "**No try/catch/throw/raise/exceptions**", `Result<T,E>` must-use.
  `:16`: "`handle.join() !{Suspend}` returns `T` or throws child
  error/`Cancelled`/`DeadlockError`". A mechanism cannot both have no
  throw/exceptions and throw. (The semantics slice resolves this by
  flattening/abortive delivery — `spec/SEMANTICS.md:702-725` — but calls
  that resolution itself a DLOG-pending reconciliation at
  `spec/SEMANTICS.md:1033-1039`.)
- Also unimplemented as stated: "`?` direct `From<E1> for E2` only"
  (`spec/SPEC-0001.md:11`) — the only checker implements it "as equality;
  no transitive closure" with no `From` at all (`src/checker/README.md:59-61`),
  and generics/traits are non-goals (`src/checker/README.md:127`).
- **Downgrade:** `:16` → "returns `T`, or delivers the child error /
  `Cancelled` / `DeadlockError` as `Err`/abortive `FailErr` per join
  typing (open, SEMANTICS §11.1)". `:11` `From` clause → "to be implemented;
  skeleton checks equality only".

### P-05 [MAJOR] "Deterministic single-worker scheduler v1 (work-stealing rejected: breaks fixpoint/replay)" — `spec/SPEC-0001.md:17`

- Two claims: (a) a deterministic scheduler exists in v1; (b) work-stealing
  *breaks* fixpoint/replay (causal, universal).
- (a) What exists is a Python *simulator* of a subset
  (`README.md:147`, `src/runtime/scheduler.py`), not a v1 runtime; there
  is no production compiler to schedule (`README.md:360-363`).
  (b) is asserted, never argued: a work-stealing scheduler with a fixed
  deterministic steal/victim policy is replayable in principle, so
  "breaks" needs a proof obligation (e.g. "any scheduler whose choices
  depend on timing cannot satisfy BS-G4") that appears nowhere.
  `spec/SEMANTICS.md:972-977` itself scopes determinism to fixed oracle Ω
  / fixed inputs — under those preconditions a deterministic
  work-stealer is not excluded by anything written.
- **Downgrade:** (a) → "v1 specifies a deterministic single-worker
  cooperative scheduler; the Python simulator implements a subset".
  (b) → "work-stealing is excluded in v1 because its choices would have
  to be proven replay-deterministic before BS-G4 could rely on them
  (unproven either way)".

### P-06 [MAJOR] Numerics absolutes — `spec/SPEC-0001.md:18`

- "Runtime int overflow/div0/bad shift = trap exit 101, never wrap…
  Strict IEEE, no FMA invention/reassociation" for 13 int/float types.
  Implemented: oracle subset is i64-only with checked traps
  (`README.md:344-345`; `README.md:230-235` "types and effect sets are
  parsed and discarded"); the checker skeleton defers all widths
  ("all `i*`/`u*` spellings form the one `i64` kind — width/range checking
  deferred", `src/checker/README.md:29-30`; "integer widths and literal
  ranges per-width" are non-goals, `src/checker/README.md:128`); `f16`
  storage-only promotion, `i128/u128`, and checked `f32/f64` rounding have
  no implementation site found by grep.
- **Downgrade:** keep as normative requirement; add "(implemented today
  only for oracle i64 subset; per-width and float behaviour unimplemented
  and untested)".

### P-07 [MAJOR] "Pin Unicode 17.0.0… identifiers XID + NFC identity" — `spec/SPEC-0001.md:19`

- The lexer implements *placeholders*, by its own documentation:
  `src/lexer/lib.rs:11-16` "# Unicode 17 placeholder", XID via
  `char::is_alphabetic/is_alphanumeric` (`src/lexer/lib.rs:18-24`,
  over- and under-accepting vs real XID), NFC via "a small explicit table
  of Latin base-letter + combining-mark pairs" with "known false
  negatives until generated Unicode 17.0.0 tables replace these functions"
  (`src/lexer/lib.rs:25-32`). The pin exists only as a constant:
  `pub const UNICODE_VERSION: &str = "17.0.0"` (`src/lexer/lib.rs:72-73`).
- **Downgrade:** → "Target pin Unicode 17.0.0; lexer currently uses
  placeholder XID/NFC tables (known divergences documented in
  `src/lexer/lib.rs:11-32`); conformance to 17.0.0 unproven".

### P-08 [MAJOR] Formatter: "lossless CST, idempotent `F(F(x))==F(x)`" — `spec/SPEC-0001.md:20`

- `tools/nova_fmt.py` is a *checker* that "report[s] but never wrap[s]
  (wrapping needs a CST)" and leaves "trailing-comma and sorted-imports
  rules… out of scope" (`tools/nova_fmt.py:57-60`); i.e. two of the row's
  five claims (width-100 wrapping, trailing comma, sorted imports) are
  explicitly not implemented, so `F` in `F(F(x))==F(x)` is not yet the
  formatter SPEC-0001 describes. Idempotence is implemented as a check
  mode (`tools/nova_fmt.py:27,784`) over first-10 examples by default
  (`tools/nova_fmt.py:29-31` in docstring usage) — evidence for the subset
  tool, not for the canonical formatter over the language.
- **Downgrade:** → "formatter requirement: …; current tool checks indent/
  termination/width-without-wrapping and idempotence on examples;
  CST-based wrapping, trailing-comma and import-sorting unimplemented".

### P-09 [BLOCKER] Bootstrap fixpoint presented as the v0/v1 design — `spec/SPEC-0001.md:25`

- "**Direct deterministic ELF only** v0/v1. O0 transient C seed -> S0 ELF
  seed (frozen subset F0) -> S1 self-hosted -> fixpoint S1==S2==S3 SHA256."
  Zero generations exist: "no S0 frozen-subset (F0) seed compiler, and no
  S1 self-hosting/fixpoint" (`README.md:360-362`); the only Nova→ELF path
  accepts literals only (`src/codegen/compiler.py:7-18` subset docstring,
  `:145` "only `fn main()`…", `:180` "print(<literal>); and return
  <int>; only"). `spec/BOOTSTRAP.md` itself defers the decisions that
  make the chain well-defined: S0 language "C xor Rust" unchosen
  (`spec/BOOTSTRAP.md:548-549`), PERF ceilings unpublished (`:550-553`),
  F0 boundary unratified (`:554-557`), and the SPEC-0001 "O0 transient
  C seed" wording unreconciled with its own O0-oracle definition
  (`:567-570`).
- The one part that *is* evidenced is narrow: the hand-assembled emitter
  produces byte-identical strict-profile ELF for tiny programs
  (`README.md:349-352`) — a profile demonstration, explicitly "not yet a
  Nova compiler, and it is not S0" (`README.md:233-235`).
- **Downgrade:** → "Bootstrap roadmap (target): O0 → S0(F0) → S1 →
  fixpoint (unbuilt; no generation has been produced). Evidenced today:
  direct-ELF emission for literal-print programs only."

### P-10 [MAJOR] Comptime caps with dangling citation — `spec/SPEC-0001.md:28`

- "Pure deterministic comptime, fuel 1,000,000, depth 256, alloc
  ≤64MiB/eval (NC-40s)". NC-40s is undefined (P-01). No comptime evaluator
  implementing fuel/depth/alloc caps was found in `src/` (grep: the only
  1,000,000 is the oracle's unrelated step fuel, `src/oracle/interpreter.py:87`);
  `reflect<T>`/ `Erased` have no checker/oracle implementation (checker
  non-goals omit them, `src/checker/README.md:127-131`; semantics excludes
  comptime execution, `spec/SEMANTICS.md:33-36`).
- **Downgrade:** → "Comptime requirements (unimplemented): fuel/depth/
  alloc caps as stated; no evaluator exists to violate or satisfy them".

### P-11 [BLOCKER] Performance "ceilings" that publish no numbers — `spec/SPEC-0001.md:29`

- "`Budgets are ceilings on REF-1 (PERF-INC/COLD/COMP/RUN IDs)`,
  `UnknownHeap=0` … v1. Cite budget ID, never bare ms."
- The spec publishes **no numeric ceiling for any PERF ID**:
  `spec/BOOTSTRAP.md:456-462` ("SPEC-0001 currently publishes no numeric
  ceilings… BS-G5 reports UNVERIFIED (never PASS)"); the harness encodes
  exactly that — `ceiling_ms=None`, `"unpublished-in-spec"`
  (`tools/bench_harness.py:15-23,132-145`) and verdict `UNVERIFIED` when
  no caller ceiling exists (`tools/bench_harness.py:554-558`). The
  provisional numbers at `spec/BOOTSTRAP.md:471-475` (600s/120s/10s) are
  labelled "caller-supplied, provisional" in their own provenance column
  and MUST NOT be quoted as spec ceilings.
- `UnknownHeap=0` as a *current property* is likewise unevidenced: the
  only counters are a harness-side fake ("a harness-side counter, not the
  compiler's audit", `tools/bench_harness.py:304-312`) and a manifest
  regex gate (`src/nova_conformance/manifest.py:43,409`); there is no
  compiler audit to run (`README.md:360-363`). And the manifest those
  gates read currently fails verification (P-12).
- **Downgrade:** → "PERF-INC/COLD/COMP/RUN budget IDs are reserved;
  numeric ceilings unpublished in spec — every measurement is UNVERIFIED
  until a DLOG publishes ceilings. `UnknownHeap=0` is a gate requirement
  for a future compiler audit, not a measured property of this tree."

### P-12 [BLOCKER] Gate0 "signed manifest chain" — `spec/SPEC-0001.md:32`

- "Gate0 = 50 legal + 50 illegal corpus + disguise variants (verdict+
  primary code invariant, signed manifest chain)."
- Counts are met (live run: legal=50, illegal=63 — §7), but signing is
  not: `"signature": null` in `conformance/manifest.json` (top-level key),
  already admitted at `README.md:364-369` ("unsigned… gate exits 3").
  Worse, at review time the corpus and manifest have drifted apart:
  `nova_conformance verify` exits 2 with 32 fixture sha256 mismatches and
  `gate --gate gate0` exits 2 `FAIL` (§7) — so even the corpus half of
  ":353-354 verify passes (113 entries)" in README is currently stale.
- **Downgrade:** → "Gate0 NOT MET: count minimums met; manifest unsigned
  and (at 2026-12-11 snapshot) failing verify due to fixture drift —
  regenerate + sign before any Gate0 claim".

### P-13 [MINOR] Keywords/stdlib/associated-types rows outrun any implementation — `spec/SPEC-0001.md:22,26,27`

- Keywords "Reserved ≤48 (target ≤32 hard)" (`:27`): no counting test or
  registry entry was found to audit either bound; "≤48 (target ≤32 hard)"
  is itself ambiguous (which bound fails a build?).
- Stdlib module list (`:26` core/collections/…/log): "Most of the
  SPEC-0001 module list (hash, random, time, fs, process, env, net,
  console, test, log) is not yet declared even as signatures"
  (`README.md:387-391`); stdlib is a "signature skeleton" (`README.md:167-169`).
- Associated-types/coherence/orphan rules (`:22`): generics/traits/impls
  are checker non-goals (`src/checker/README.md:127`).
- **Downgrade:** mark all three "design intent; no implementation or
  counting/enforcement test exists". For keywords, pick one hard bound
  and add a test that counts the GRAMMAR §2 reserved/contextual lists.

---

## 2. "Theorems" that are sketches over assumed premises

### P-14 [MAJOR] SEMANTICS determinism "theorem" — `spec/SEMANTICS.md:50,891-910,935-970`

- SM-0.1 honestly frames it: "Determinism is a **theorem to keep, not a
  hope**" (`spec/SEMANTICS.md:50-55`). But SM-D1/SM-D2 are then stated as
  results (`:893-910`: "at most one global successor… replay reproduces
  it bit-for-bit"), supported only by a "Proof sketch" (`:935`) whose
  step 7 and closing line admit the gaps: "a mechanisation must
  additionally discharge the decomposition lemma for the full GRAMMAR
  term language and δdrop well-foundedness per type" (`:968-970`).
  Preservation is likewise asserted in one paragraph (`:929-933`)
  without induction. The decomposition lemma itself (`:241-251`) is
  stated, not proved.
- **Downgrade:** rename §9 "Determinism conjecture (sketch)"; SM-D1/D2 →
  "conjectured, conditional on: decomposition lemma for full GRAMMAR,
  δdrop well-foundedness, checker soundness (precondition at `:42-46`
  is itself unproven — see P-15)". Keep the honest non-claims at
  `:972-977` verbatim.

### P-15 [MAJOR] RACE theorems RC-THM1–6 — `spec/race.md:505-579`

- Six theorems with `∎` (`spec/race.md:537-579`), e.g. THM1 race freedom
  (`:537-546`), THM4 "Deadlock becomes abort, **never hang**" (`:558-566`),
  THM5 deterministic victim/replay (`:567-573`), THM6 sequential
  consistency (`:574-579`). Each is "under A1…A7" (`:509-533`) where the
  assumptions are the entire content: A1 assumes ownership/allocator/
  ParallelSafe confinement "enforced" (`:509-512`, `parallel.md` §6
  admits the checker cannot distinguish join-originated `sync` —
  `spec/parallel.md:146-148`); A3 assumes "classification completeness"
  via RC-HB9 (`:518-520`) for which no checker exists (grep over `src/`
  finds no RC-HB9/ParallelSafe/WFG implementation); A7 assumes scheduler
  progress + terminating cleanup (`:529-532`), which makes THM4's
  never-hang close to circular (progress assumed → progress concluded).
  THM1/THM2/THM6 have no sketch at all — just `∎`.
- **Downgrade:** retitle §7 "Conjectures and assumption ledger"; THM1/2/6
  → "stated without proof"; THM3/4/5 → "proof sketches conditional on
  A1–A7, none yet discharged by an implementation". The explicit
  non-theorems list (`:581-586`) is good and should be kept.

### P-16 [MAJOR] Parallel progress guarantee + budget invariance — `spec/parallel.md:84-88,126-128`

- "`Progress guarantee (MUST)`: … a call terminates whenever its
  element/combine functions terminate" (`:84-88`), budget-invariance
  MUST (`:126-128`, `:191-193`). No `par_map`/`par_reduce` implementation
  exists in `src/` (grep: 0 hits); the signatures still use rejected
  atoms `!{alloc, spawn, sync}` (`:38,42`, `DLOG-AUDIT.md:196-198`); and
  §6 concedes the enforcement gap: distinguishing join-originated `sync`
  is "a checker/DLOG matter (§10)" (`:146-148`), violations visible to no
  checker leave "results and error choice unspecified, though memory
  safety still holds" (`:161-165`) — the trailing memory-safety clause is
  itself an unproven guarantee (no checker, no implementation).
- **Downgrade:** → "normative requirements for a future implementation;
  progress/budget-invariance unimplemented and untested; delete or
  evidence 'memory safety still holds'". Fix atoms per
  `DLOG-AUDIT.md:206-213`.

### P-17 [MAJOR] Optimizer "proven" conditions with no optimizer — `spec/optimizer.md:27-33,81-90,409-414`

- OP-0.1 requires every pass to preserve observable behaviour and forbids
  transforms that "cannot prove preservation" (`:27-33`); OP-M3 SSA
  invariants are "(verified, OP-M5)" (`:81-90`); vectorization requires
  pairs "proven disjoint" / "static proof required" (V2, `:409`),
  trap-order and overflow-identical index arithmetic "must be proven"
  (V3/V7, `:410,414`).
- There are no optimisation passes to prove anything about: "no
  optimisation passes live here yet" (`src/mir/__init__.py:7-8`); only
  -O0 lowering + a verifier for SSA shape exist (`src/mir/verify.py:88`,
  `verify_function`). "Proven" throughout §6/§2 therefore describes a
  *future analysis obligation*, and OP-M3's "verified" is verified only
  for the lowering subset the verifier checks.
- **Downgrade:** global replace in `optimizer.md`: "proven" → "required
  to be proven by the (unimplemented) analysis before the transform may
  fire"; OP-M3 "(verified)" → "(verifier-checked for lowered subset;
  checker-guarantee half unimplemented)". Keep OP-0.3 (`:43-46`, no
  timing claims) — it is correctly scoped.

### P-18 [MAJOR] WCET tier literally named `Verified` — `spec/timers.md:413-422,442-459`

- The spec is admirably explicit that this is *not* a proof:
  "A tier annotation is a contract about evidence, **not a compiler proof
  of execution time on arbitrary hardware**" (`spec/timers.md:413-416`).
  Yet the tier is still named `Verified` (`:422`), and its discharge
  (TC-V4) is "measured worst observed over the conformance corpus"
  (`:451-455`) + a structural subset ban-list (`:442-447`) — empirical
  maximum over a corpus is not a worst-case bound, and the structural
  bound deliberately charges 0 for `Unbounded` callees (`:430-432`), so
  the "bound" need not bound the function's actual work. No WCET
  checker/auditor exists in `src/` (grep: 0 hits for `WCET`/`Verified`
  outside fixtures).
- **Downgrade:** rename tier `Verified` → `EvidenceRecorded` (spelling
  change is provisional anyway, `:418`); claim text → "structurally
  restricted + corpus-measured evidence record; **not** a WCET proof".
  Keep `:413-416` and `:454-456` ("statically unproven tiers MUST NOT
  silently pass") — they are the correct standard; apply them to P-14–P-17.

### P-19 [MINOR] Indexed "proof" — mostly sound, scope tiny — `spec/indexed.md:222-239`

- IX-CONV's rule (a) syntactic equality after `Succ`-unfolding genuinely
  discharges the cited cases by definitional identity (`numel((n)) ≡ n`,
  `numel(()) ≡ 1`); the spec is also honest that symbolic laws are
  "not provable in v1" → I007 (`:227-232`), and illegal fixtures pin
  exactly that (`conformance/illegal/indexed_reshape_unprovable.nova:1`).
  This is the one legitimate proof-shaped claim — but it proves a
  2-case syntactic identity, nothing about a `Tensor` implementation,
  and the adjacent "O(1) metadata-only re-tag" (`:235-239`) is a
  representation requirement with no implementation to measure.
- **Downgrade:** keep the definitional-identity claim, scoped verbatim;
  "O(1)" → "required to be O(1) metadata-only in any implementation".

### P-20 [MAJOR] Allocator quiescence "exclusivity is proven" — `spec/SPEC-ALLOCATORS.md:128-138,172-191`

- AL-Q1 defines quiescence as "a point where exclusivity is proven"
  (`:128-134`) with growth-without-proof a compile error (`:135-138`);
  AL-A1/A2 require a static per-site audit and runtime counters with
  `UnknownHeap sites=0 ∧ bytes=0` (`:172-186`). No allocator, audit
  emitter, or runtime counter exists in the compiler path (none exists —
  P-09); the harness counter is explicitly a fake-side model
  (`tools/bench_harness.py:310-311`). "Proven" here is again a future
  checker's obligation.
- **Downgrade:** → "quiescence = a point where the (future) checker must
  prove exclusivity; audit unimplemented; `UnknownHeap=0` currently
  gated only by a manifest regex on paper records".

---

## 3. Performance / "fastest" — the evidence points the other way

### P-21 [BLOCKER for any speed claim] The only measured "Nova" is 100×+ slower than CPython

- `bench/compare.py:6-12`: "'Nova oracle' is the Python tree-walk
  interpreter… NOT a Nova compiler… no result here may be stated as
  'Nova is faster than …' anything"; `:20-24`: ELF hello is a
  "hand-assembled… stub — NOT on any Nova-compiled program".
- Measured p50 (n=25, `bench/RESULTS.md:110-118`): fib22 oracle
  295.87 ms vs CPython 1.78 ms vs Rust 0.038 ms; loopsum50k 229.22 ms vs
  1.91 ms vs 0.006 ms; strconcat 44.47 ms vs 0.43 ms vs 0.011 ms. The
  file's own ratios: oracle "166.3x / 120.0x / 102.5x the CPython p50"
  (`bench/RESULTS.md:120-122`), with the correct gloss "not a statement
  about compiled Nova, which does not exist in this repo".
- ELF-hello startup (0.20 ms p50, `bench/RESULTS.md:129-132`) measures a
  218-byte syscall stub (`:126-127`), not Nova codegen; quoting it as
  Nova cold-start performance would be a category error the file warns
  against (`:16-19`).
- No latency/throughput/speedup claim in `spec/*.md` was found that
  cites a PERF ceiling — consistently with P-11 (there are none to cite).
  `spec/optimizer.md:43-46` OP-0.3 ("-O2 is a transform level, not a
  timing guarantee") is the correct posture and should be cited as such.
- **Required downgrade (pre-emptive):** any future "fastest / faster than
  X / best performance" wording is prohibited until ALL of: (1) a
  compiled-Nova artifact exists (not oracle, not emitter stub); (2)
  PERF ceilings are published in spec for the cited ID (P-11);
  (3) the comparator protocol excludes harness/startup asymmetries
  documented at `bench/compare.py:32-50`. Until then the only honest
  sentence is the one already at `bench/RESULTS.md:10-11`.

### P-22 [MAJOR] README pitch present-tense absolutes — `README.md:3-9,72-75`

- "deterministic-by-construction systems language: properties other
  languages leave to convention are decided by the language itself"
  (`:3-6`); "The artifact is a pure function of the source… identical
  input produces identical bytes" (`:72-75`). As properties of a shipped
  language these are unproven (P-05/P-09/P-14–P-17; no compiler).
  `README.md:11-17` immediately qualifies status, and `:403-405` states
  the correct rule ("treat it as design intent"), but the pitch bullets
  will be quoted without the caveat.
- **Downgrade:** pitch → future tense / target architecture:
  "**Target:** a deterministic-by-design systems language…; the bootstrap
  *aims* at artifacts that are a pure function of source (evidenced today
  only for the tiny ELF emitter, `README.md:349-352`)".

---

## 4. What *is* supported (narrowly scoped — keep, do not generalize)

- Lexer losslessness for the implemented subset: reconstruction is
  byte-exact by construction claim with trivia retention
  (`src/lexer/lib.rs:39-46`) and passing crate tests (`README.md:341-343`).
  Does not extend to Unicode-17 identifier correctness (P-07).
- ELF emitter/checker round-trip byte-identity across emissions for
  hand-assembled stubs and 3 literal-print programs
  (`README.md:349-352`; `bench/RESULTS.md:126` sha256), and strict-profile
  rejection of `/bin/true` (`README.md:283-286`). Does not evidence a
  Nova compiler or S0 (P-09).
- NVIF hash-chain verification levels 0/1/2 in the reference
  implementation (`README.md:347-348`) — a self-consistency check over
  its own canonical text (`spec/trace.md:394` scopes level<2 honestly),
  not a proof about programs.
- Corpus *counts*: 50 legal / 63 illegal on disk at snapshot (§7), meeting
  the numeric half of Gate0 — while verify/signing fail (P-12).
- Bench methodology + disclaimers (`bench/compare.py:32-55`,
  `bench/RESULTS.md:23-31`): nearest-rank p50/p95, raw samples published,
  no pass/fail invented against unpublished ceilings. This is the
  template P-11/P-18 ask the specs to adopt.

---

## 5. Required global downgrades (apply verbatim where cited)

| Current wording (example sites) | Required replacement |
|---|---|
| "theorem … ∎" (`SEMANTICS.md:893`, `race.md:537-579`) | "conjecture / proof sketch (conditional on A-list; mechanisation outstanding)" |
| "proven" (future analysis) (`optimizer.md:409-414`, `SPEC-ALLOCATORS.md:128`) | "required to be proven by the unimplemented analysis before firing" |
| "guarantee (MUST)" as current property (`parallel.md:84`) | "normative requirement on a conforming implementation (unimplemented)" |
| "deterministic-by-construction / pure function" (`README.md:3,72`) | "target property; evidenced only for [scoped artefact]" |
| "fixpoint S1==S2==S3" (present design) (`SPEC-0001.md:25`) | "roadmap target; zero generations produced" |
| perf "ceilings on REF-1" (`SPEC-0001.md:29`) | "budget IDs reserved; ceilings unpublished → UNVERIFIED" |
| WCET `Verified` (`timers.md:422`) | `EvidenceRecorded` — corpus-measured, not a bound |
| "fastest/best/faster than" (any future use) | prohibited until P-21 conditions (1)–(3) all hold |
| "Gate0 / signed manifest chain" (`SPEC-0001.md:32`) | "Gate0 NOT MET (counts met; unsigned; verify failing at snapshot)" |

---

## 6. Evidence index (claim → primary site)

- Absence of `proofs/` + absence across tree: §0; `ls proofs`, `find` for
  `*.lean/*.v/*.thy/*.agda/*proof*` (§7 commands).
- No superlatives: grep in §0.2 / §7.
- SPEC-0001 internal: `spec/SPEC-0001.md:1,3,11-18,22,25-29,32,35`;
  corroborated by `DLOG-AUDIT.md:96-102` (snapshot 2026-12-10 —
  re-verify, swarm active).
- No-compiler facts: `README.md:14-17,233-235,360-363,387-391`;
  `src/codegen/compiler.py:7-18,145,180`; `src/checker/README.md:29-30,59-61,127-131`.
- Placeholder Unicode: `src/lexer/lib.rs:11-32,72-73`.
- Formatter scope: `tools/nova_fmt.py:57-60`.
- Empty PERF ceilings: `spec/BOOTSTRAP.md:456-475,550-553`;
  `tools/bench_harness.py:15-23,132-145,554-558`;
  `bench/RESULTS.md:27-31`.
- Gate0 failure: `conformance/manifest.json` (`"signature": null`);
  `README.md:364-369`; live runs §7.
- Sketches: `spec/SEMANTICS.md:50-55,241-251,891-910,929-970`;
  `spec/race.md:509-533,537-586`; `spec/parallel.md:84-88,146-148,161-165`;
  `spec/optimizer.md:27-33,43-46,81-90,409-414`; `src/mir/__init__.py:7-8`;
  `spec/timers.md:413-422,430-459`; `spec/indexed.md:222-239`;
  `spec/SPEC-ALLOCATORS.md:128-138,172-191`; `tools/bench_harness.py:304-312`;
  `src/nova_conformance/manifest.py:43,409`.
- Performance reality: `bench/compare.py:6-24,32-55`;
  `bench/RESULTS.md:7-31,110-122,126-132`.

## 7. Reproduction (run from `/home/sifr/sifr-dev/Nova`)

```sh
ls proofs                                   # No such file or directory (pre-review)
find . -name '*proof*' -o -name '*.lean' -o -name '*.v' -o -name '*.agda'   # only the proofs/ dir itself
grep -rnEi '\b(best|fastest|world.class|revolutionary|unbeatable|state.of.the.art)\b' --include='*.md' .   # 0 hits
grep -rnE '!\{[^}]*\b(spawn|clock|async|io)\b' spec/*.md conformance/       # non-canonical atoms (P-01)
PYTHONPATH=src python3 tools/run_conformance.py      # exit 0: scanned 113, legal=50 illegal=63 (counts only)
PYTHONPATH=src python3 -m nova_conformance verify    # exit 2 at snapshot: 32 fixture sha256 mismatches (P-12)
PYTHONPATH=src python3 -m nova_conformance gate --gate gate0   # exit 2: GATE gate0 FAIL (P-12)
python3 -c "import json;print(json.load(open('conformance/manifest.json'))['signature'])"  # None (P-12)
python3 bench/compare.py --skip-rust --skip-elf      # oracle timings; see bench/RESULTS.md:110-122 (P-21)
```

**Bottom line:** strip the present-tense proof/guarantee/ceiling/fixpoint
language to the requirement-and-roadmap tense the README already uses,
publish PERF numbers or keep saying UNVERIFIED, sign and regenerate the
manifest or stop saying Gate0 — and until a compiled Nova artifact
exists, the only empirically supported performance statement in this
tree is that the Python oracle is roughly two orders of magnitude
slower than CPython (`bench/RESULTS.md:120-122`).

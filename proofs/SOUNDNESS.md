# Nova soundness — conditional safety theorems (SN-1 … SN-7)

Status of this document: a *conditional, formal-ish* account of Nova's safety
claims, written against the repository as it stands (design phase; see
`README.md` "Status (honest)"). There is **no production Nova compiler**, so
every theorem below is a statement about the language as specified in
`spec/` plus an explicit list of assumptions about a hypothetical full
implementation. Where a claim is only designed, only skeleton-implemented, or
only fixture-pinned, this document says so. Nothing here is a machine-checked
proof: "proof sketch" means the standard induction argument that *would*
close the theorem given the assumptions, with the load-bearing gaps named.

## How to read the evidence labels

For each theorem, "Mechanized evidence" distinguishes four levels. Conflating
them is the main way false soundness claims happen in this repository:

- **SPEC** — normative design text (`spec/*.md`, `stdlib/*.md`). Pinned
  verdicts in fixtures do not execute themselves.
- **SKELETON** — runnable subset code: `src/checker/` (Python type/effect/
  borrow checker, deliberate subset), `src/oracle/` (Python tree-walk
  interpreter, i64-only subset; types/effects parsed and discarded),
  `src/runtime/scheduler.py` (Python-generator *simulator* of Model B, not
  Nova tasks), `src/codegen/` (literal-only `main` → direct ELF),
  `src/mir/ir.py` (schematic MIR data model).
- **FIXTURE** — a `.nova` file under `conformance/{legal,illegal}/` with a
  pinned verdict/output/primary diagnostic. Fixtures pin *intent* for a
  future candidate compiler. The conformance runner
  (`src/nova_conformance/`) validates manifest hashes, headers, goldens, and
  the candidate protocol; its tests use a *fake* candidate
  (`tests/test_conformance_runner.py`). No in-tree candidate compiler runs
  the `.nova` corpus.
- **TEST** — a unit test that actually executes skeleton code today:
  `src/checker/tests/test_checker.py`, `src/oracle/tests/test_oracle.py`,
  `src/oracle/tests/test_stdlib_collections.py`,
  `tests/test_oracle_fuzz.py`, `tests/test_scheduler.py`,
  `tests/test_timers_conformance.py`, `tests/test_conformance_runner.py`,
  etc. A TEST is evidence about the *skeleton subset named*, never about the
  full language, unless stated otherwise.

Corpus state at the time of writing (re-run to confirm; the corpus is live):
`python3 tools/run_conformance.py` scans 113 `.nova` fixtures (50 files in
`legal/` carrying 47 legal + 3 panic verdicts, 63 illegal);
`PYTHONPATH=src python3 -m nova_conformance verify` passes;
`… gate` exits 3 because the manifest head is **unsigned** (`signed FAIL`),
while `corpus`, `count`, and `disguise` pass. Gate0 is therefore **not met**,
and no fixture verdict below should be read as "a compiler accepted/rejected
this today".

## Global assumptions (referenced per theorem)

- **G1 (full checker).** "Checked program" means acceptance by the *full*
  checker of `spec/GRAMMAR.md` §7–§8, `spec/SPEC-ALLOCATORS.md`,
  `spec/text.md`, `spec/race.md`, `spec/DIAGNOSTICS.md` — not acceptance by
  the `src/checker/` skeleton, whose subset and known weakenings are listed
  per theorem. Acceptance by the skeleton implies nothing about G1.
- **G2 (runtime primitives).** Mutex/chan/actor/spawn-join/scope primitives
  are linearizable with the FIFO and wakeup semantics of `spec/race.md`
  RC-HB2…HB8 / RC-LO1 (`race.md` assumption A2). Unimplemented today (§SN-2).
- **G3 (stdlib conformance).** Every stdlib body (currently signatures or
  `fail .Todo;` stubs, `stdlib/README.md`) satisfies its declared signature,
  effects, and text/numeric invariants when implemented.
- **G4 (optimizer).** Mir/optimizer passes preserve traps, effect order,
  drop/defer traces, and store order (`spec/optimizer.md` OP-0.1, §2.5,
  OP-F1…F5). Unimplemented today; only the MIR `checked` flag exists
  (`src/mir/ir.py`, `BinOp.checked`).
- **G5 (codegen).** Lowering emits the spec'd checks (overflow, bounds,
  UTF-8 boundary, domain tags) rather than host-language defaults.
  `src/codegen/` compiles literals only and does no such lowering yet.
- **G6 (environment).** Deterministic single-worker cooperative scheduler
  v1; Unicode tables pinned at 17.0.0; virtual/monotonic clock semantics as
  in `spec/timers.md`. A future multi-worker model needs the theorems
  re-checked, not assumed to carry over.

Outcome vocabulary used below: an execution ends in a **value**, an `Err`
value (ordinary `Result` control flow), or a **trap** (defined panic, exit
101, uncatchable — "trap" is a specified outcome, *not* undefined behavior).
**UB** means: an execution with no outcome the spec assigns — dangling or
aliased-mutable borrow dereference, use-after-free/double-free, forged
`Erased` downcast succeeding, invalid-UTF-8 `Str` observed, silently wrapped
integer, undeclared effect performed. Theorems claim UB-exclusion, never
trap-freedom: traps are part of the semantics.

Typing notation: `Γ ⊢ e : τ !Φ` ("under Γ, `e` has type `τ` and inferred
effect set `Φ`"), `Δ` a declared effect set, `σ` a store/heap state,
`≺_hb` happens-before (`spec/race.md` §2), `ℓ` heap locations.

---

## SN-1 — Memory safety: no UB in safe (checked) code

**Statement.** Let `P` be a program accepted by the full checker (G1) under
G2–G5, in the safe subset (no FFI, no raw pointers, no `unsafe` — none exist
in the v1 grammar, `spec/GRAMMAR.md` §7, §9). Then every execution of `P` is
value-, `Err`-, or trap-terminated per the spec; in particular no step
dereferences a dangling/moved-from place, mutates through aliased `&mut`,
double-frees, escapes a `ScopeArena`/`TaskScope` value past its scope/join,
grows a heap without quiescence, frees `RuntimeHeap`/`Sealed`/arena backing
from user code, or materializes an unclassified (`UnknownHeap`) allocation.
Diagnostics that must fire instead (by construction of the checker rules):
`NOVA-BORROW001..006`, `NOVA-A001..A012` (`spec/DIAGNOSTICS.md` §6.4, §7.1;
`spec/SPEC-ALLOCATORS.md` AL-D/AL-M/AL-Q).

This theorem is *assembled* from the borrow rules, the allocator matrix, and
(scope-cleanup) exit rules; no single spec section states it in this form.

**Proof sketch (typed store invariant, by induction).** Define store
invariant `Inv(σ)`: (i) every live place has exactly one owner (move
semantics for non-`Copy`); (ii) live `&T` borrows coexist only with other
shared borrows, a live `&mut T` excludes all other borrows of its extent
(region inference, no syntax); (iii) every heap backing is tagged with
exactly one domain `ScopeArena|TaskScope|ExplicitHeap|Shared|RuntimeHeap`,
domain×mode is in the AL matrix (`SPEC-ALLOCATORS.md` §2), and arena chunks
are append-only, never moved under live borrows (AL-Q2); (iv) a value of
`ScopeArena`/`TaskScope` domain is reachable only inside its scope/task
extent, borrows handed to siblings end before join. *Preservation:* induction
on the typing derivation, inner induction on evaluation steps in each case —
`let`/borrow creates a borrow only of a mutable place for `&mut`
(BORROW006); assignment evaluates RHS, drops old, moves in, and is rejected
while borrowed (BORROW003); calls move non-`Copy` arguments (source becomes
moved-from, inert); return sealing moves the exit value to the consumer slot
*before* cleanup pops frames, and borrowed exit values are rejected
(SCOPE-004, `spec/scope-cleanup.md` SC-R), so no executed borrow outlives its
frame; `seal`/`promote` allocate fresh in the target domain and release the
source per its rules (AL-P4); `free` is legal only on an owning
`ExplicitHeap` handle (A006/A009); growth requires a quiescence proof kind
(AL-Q1, A005). *Progress-to-defined-outcome:* each step either continues,
returns `Err`, or traps at a spec'd trap site (overflow, bounds, slice
boundary…), by SN-4/SN-5; no case has an "undefined" continuation because
there is no unchecked constructor, raw pointer, or FFI in the grammar.

**Mechanized evidence.**

- SKELETON/TEST (partial): `src/checker/checker.py` implements a lexical,
  block-scoped borrow model over *variables only*: `&mut` of an immutable,
  shared/exclusive conflicts, assign/read while `&mut`-borrowed. Tests:
  `src/checker/tests/test_checker.py` `TestBorrowConflict`
  (`test_shared_after_exclusive_conflicts`,
  `test_exclusive_after_shared_conflicts`,
  `test_assign_while_borrowed_conflicts`,
  `test_two_shared_borrows_are_fine`,
  `test_mut_borrow_of_immutable_is_rejected`,
  `test_assign_to_immutable_let_is_rejected`,
  `test_borrow_released_at_block_end`) and `TestValid.test_valid_program`.
- SPEC/FIXTURE: `conformance/illegal/ALLOC-illegal-01…12-*.nova` (unknown
  site, legacy modes, arena escape, `TaskScope` shared, sealed mutation,
  non-quiescent grow, illicit free, `SendOwner` alias, user `RuntimeHeap`,
  heap-destroyed-before-join, shared-mut escape) pin intended rejections
  A001…A012; `conformance/legal/ALLOC-legal-01…07-*.nova` pin intended
  acceptances. Several ALLOC fixtures use superseded `async`/`await`
  spellings (`conformance/AUDIT.md`), so their *primary* code is at risk of
  drift until migrated — a further reason not to count them as evidence.
- The oracle (`src/oracle/interpreter.py`, Python-object store) provides no
  memory-model evidence: its docstring states statically-invalid programs
  surface as traps there, and `test_assign_to_immutable_traps` pins that
  fallback, not checker rejection.

**Gaps / open assumptions (explicit).**

1. The skeleton borrow checker is strictly weaker than G1: borrows of
   non-variable places are rejected (`NON_PLACE_BORROW`), lifetimes are
   block-end (no last-use shrinking — documented over-approximation, i.e.
   it may reject legal full-Nova), unknown types unify with everything
   (`checker.py` `_unifies`), integer widths collapse to one `i64` kind,
   and there is **no move tracking, no allocator/domain checking, no
   `defer` AST at all**. Skeleton acceptance therefore does not imply SN-1.
2. Region inference is specified only by its *effects* (no lifetime
   syntax); no algorithm is given. `Copy` determination is "semantic"
   (`GRAMMAR.md` §7) with no decision procedure stated. Both are assumed
   (G1), not demonstrated.
3. `Erased` forging: `spec/race.md` A1 states a forged `Erased` alias is a
   contract violation with "outcomes unspecified, memory safety still
   holds". That last conjunct is an *assumption* about runtime `TypeId`
   checks in `as!`/`dyn` dispatch (`spec/dynamic.md` DY-CAST) — there is no
   implementation, and `conformance/legal/dynamic_as_bang_panics.nova` is a
   fixture pin only.
4. No allocator, heap-domain audit (AL-A*), growth/quiescence enforcement,
   or drop glue exists in code. `tests/test_bench_harness.py`
   `TestUnknownHeapGate` mechanizes only the *counter gate* (`UnknownHeap>0`
   fails) on synthetic counters — useful, but it is not allocator evidence.
5. Python/Rust host safety (oracle, checker, simulator, lexer) is assumed,
   not part of the theorem.

## SN-2 — Data-race freedom via `Shared`/`SendOwner` modes and guard confinement

Terminology first, because the prompt's names are retired: legacy `Share[T]`
and `Transfer[T]` in mode position are compile errors (`NOVA-A002`); the
canonical modes are `Shared<T>` (synchronized co-ownership of a handle;
contents still need synchronization) and `SendOwner<T>` (unique ownership;
sending *moves* it, no copy, no retained alias), plus `Sealed<T>`
(immutable-after-publication co-ownership) — `spec/race.md` RC-T1…T5
reconciling `spec/SPEC-ALLOCATORS.md` AL-M1…M4. Guards are the
`Mutex<T>`/`Guard<T>` confinement rules RC-LO/RC-GC.

**Statement.** Under `race.md` assumptions A1 (safe subset, G1), A2 (G2),
A3 (every cross-task mutable access classified per RC-HB9), A5 (guard
confinement RC-GC1…GC7): in every execution, every pair of conflicting
accesses (same/overlapping location, ≥1 write, distinct activations) is
ordered by `≺_hb`; equivalently, no *data race* (RC-T4) occurs. Corollaries:
critical sections of one mutex are totally ordered by unlock→acquire edges
(RC-THM2); race-free executions are sequentially consistent w.r.t. HB
(RC-THM6). **Non-claim:** this does not exclude application-level race
conditions (check-then-act across two critical sections) — RC-T4/RC-THM
"explicit non-theorems".

**Proof sketch (classification case split over HB construction).** Induction
on the HB closure (sequenced-before + edges RC-HB2 spawn/join/scope,
RC-HB3 lock unlock→acquire, RC-HB4 chan send-commit→recv-return (+admission),
RC-HB5 only the committed `select` arm, RC-HB6 actor enqueue→dequeue/reply,
RC-HB7 `par_*` fork/join, RC-HB8 cancel/abort delivery). For any conflicting
pair, RC-HB9 classifies at least one side: (a) *confined* — one activation
at a time by move/`SendOwner`, scope borrow ending before join, or
actor-private state, so the pair cannot both execute; (b) *immutable* —
both reads, or `Sealed` contents after a confined writer phase published by
an HB edge, so no conflict; (c) *guarded* — all accesses through live guards
of the same mutex, totally ordered by the unlock→acquire chain, with guard
confinement (move-only, activation-confined, never stored/sent/cloned,
borrowed values don't escape, no prohibited checkpoint while guarded except
higher-rank acquisition, LIFO exactly-once release — RC-GC1…GC7); (d)
*transferred* — uniqueness re-established in the receiver via an
HB2/HB4/HB6 edge with the source invalidated by the move (RC-T5; a retained
alias instead is A010 and races are the checker's to reject); (e)
*barrier-separated* — join/scope-entry/exit or allocator quiescence edges.
Unclassifiable ⇒ `NOVA-R001` (proposed RACE007-family numbering in
`race.md` §8; more specific A-codes win). Each case yields an HB edge or
non-execution, closing the induction. This is RC-THM1's sketch, restated.

**Mechanized evidence.**

- SPEC only for the theorem itself: `Mutex`/`Guard`/ranks/`Shared`/`Sealed`
  do not exist in `src/checker/`, `src/oracle/`, or `src/runtime/`
  (grep-clean). `race.md` §9's `RACE-legal-01…10` / `RACE-illegal-01…14`
  fixtures are *reserved* — none are on disk
  (`conformance/{legal,illegal}/RACE-*` absent).
- FIXTURE (adjacent pins): `ALLOC-illegal-02-legacy-transfer`,
  `ALLOC-illegal-03-legacy-share`, `ALLOC-illegal-09-sendowner-alias`,
  `ALLOC-illegal-12-shared-mut-escape`; actor/par fixtures under
  `conformance/legal/actors-*.nova`, `par-*.nova` and illegal counterparts
  pin actor isolation / `ParallelSafe` intent (RACE001…005 in
  `DIAGNOSTICS.md` §6.7). None is executed by an in-tree checker.
- SKELETON (linearization points only): `src/runtime/scheduler.py`
  implements FIFO bounded chans, spawn/join, fair `select`, cancellation —
  the operations whose linearization points induce HB edges — as a
  single-threaded Python simulator. `tests/test_scheduler.py`
  (`test_bounded_channel_blocking_handoff`, spawn-order, select fairness)
  mechanizes those mechanics. Python tasks share Python objects freely; the
  simulator enforces no classification, so it cannot exhibit or refute a
  data race in Nova terms.

**Gaps / open assumptions.**

1. The whole `std.sync` surface (`Mutex`, `Guard`, `rank:`, lock errors) and
   codes `NOVA-R001…R012` in `race.md` §8 are *proposals* (§10 DLOG items),
   leaning on actor semantics from `spec/actors.md` whose surface is
   provisional. Theorem SN-2 is conditional on those being adopted as
   written (G1/G2).
2. Registration completeness (A6): WFG/provider sets must over-approximate
   enablers; endpoint confinement (RC-CW4/`NOVA-R010`) is undesigned at the
   checker level.
3. `ParallelSafe` enforcement (`par_*` captures/effects) is a checker
   obligation with no implementation; the parallel spec itself defers the
   join-originated-`sync` distinction to a DLOG.
4. Immutability publication for `Sealed` relies on the sealing transition
   being a confined write followed by an HB edge (via handle clone/send);
   the exact edge for bare `Shared` handle *cloning* is defined as
   non-user-visible (RC-HB10) — sound only if stdlib handles implement
   counting internally as specified (G3).

## SN-3 — Deadlock: managed scopes never hang (abort/progress), par progress, no lock-only cycles

Headline correction: Nova does **not** claim general deadlock *freedom*
(successful completion). `spec/race.md` RC-0.1: "deadlock freedom is not
promised in general." What is claimed is narrower, in three parts.

**SN-3a (no hang; deadlock becomes abort).** Under G2, A6 (registration
completeness), A7 (runnable steps eventually run; abort cleanup terminates
and does not trap — a trap supersedes with exit 101): if a managed
`scope{}` component reaches no-runnable with blocked activations and no
pending external wakeup (timer/cancel/stop), wait-for-graph detection aborts
the youngest member (largest `spawn_seq`, RC-WFG1/2), unwinding its guards/
defers LIFO and delivering `Err(DeadlockError.Cycle)` at its join/scope
(RC-WFG3/4, pinned as runtime outcome `NOVA-R011`). *Proof sketch:* measure
= live activations in the closed component; each abort round removes the
victim (its blocked op commits nothing; committed messages stay committed),
strictly decreasing the measure, so finitely many rounds empty the component
or free a member to run — induction on the measure. This is RC-THM4.

**SN-3b (no lock-only deadlock).** Under A4 (rank discipline: static, or the
RC-LO6 runtime backstop returning `Err(.LockOrder)`/`Err(.AlreadyHeld)`),
A5: no wait cycle consists solely of lock hold-and-wait edges. *Proof:*
ranks strictly increase along every hold-and-wait edge (RC-LO3); a cycle
needs `r < r`. (RC-THM3.) Guard confinement additionally forbids holding a
guard across chan/join/actor checkpoints (RC-GC2), which is what keeps
*mixed* cycles from being lock cycles in disguise — statically rejected
(`NOVA-R005`), dynamically WFG territory.

**SN-3c (`par_*` progress / deadlock-freedom for that fragment).** For
`budget ≥ 1`, pool ≥ 1, finite input, nested calls of finite depth: a
`par_map`/`par_reduce` call terminates whenever its element/combine
functions terminate (`spec/parallel.md` §4 helping MUST), including
`budget: 1` with nesting. *Proof sketch:* induction on the segment tree and
nesting depth; at any join point a participant with pending segments inside
budget helps instead of idling, so some pending segment is always runnable
until the tree is exhausted. Condition: elements are `ParallelSafe` (§6 —
no actor `ask`/`send` blocking inside elements; that blocking is expressly
outside the guarantee).

**Mechanized evidence.**

- SKELETON/TEST (different mechanism, weaker): `src/runtime/scheduler.py`
  `_loop` detects "all blocked, no timer" and calls `_abort_all(
  DeadlockError(...))`; a cyclic join is flagged at block time
  (`_handle_op` `_JoinOp` cycle walk). `tests/test_scheduler.py`
  `TestDeadlockAndChannels`: `test_join_cycle_is_deadlock_not_hang`,
  `test_blocked_recv_with_no_sender_deadlocks` (both accept
  `(DeadlockError, TaskFailed)` — they pin *not-hanging*, not victim
  choice), `test_channel_capacity_must_be_positive`. The simulator aborts
  **all** tasks, has no `spawn_seq`/youngest-victim selection, no mutexes,
  and no WFG — SN-3a's victim/resume-survivors behaviour is unimplemented.
- SPEC/FIXTURE: `race.md` §9 `RACE-legal-10-wfg-youngest-abort` is reserved,
  not on disk. `par-*` legal fixtures (incl.
  `par-nested-helping-progress`) pin SN-3c intent; helping is unimplemented
  (no `par_*` code in `src/`).
- Actor slices conflict: `spec/actors.md` §7 says self-`send` (full
  mailbox) and self-`ask` *deadlock* and "the runtime is **not** required to
  detect either in v1". `race.md` §10(2) proposes superseding this with
  WFG abort + checker error for provably-closed cycles. **Unresolved** —
  SN-3a does not currently cover actor self-deadlock until that DLOG lands.

**Gaps / open assumptions.** A6/A7 are substantial: provider registration
completeness, cleanup termination, scheduler fairness for runnable tasks,
and the timer-pending exclusion (clock advances instead of aborting) are all
assumed. Livelock, starvation, and nonterminating computation are explicitly
outside SN-3 (RC-CW2/RC-WFG5). `NOVA-RACE006` (obvious self-deadlock) is a
*warning*, not a rejection, in `DIAGNOSTICS.md` §6.7.

## SN-4 — Numerics total: bare operations trap, never wrap

**Statement (integer fragment).** For every integer width
`i8…i128`/`u8…u128` (`f16` storage-only, arithmetic promotes to `f32`) and
every bare integer operation (`+ - * / %`, unary `-`, `<<`/`>>`, compound
assignment sugar for the same): evaluation on in-range operands yields the
exact mathematical result if it is in range, and otherwise **traps**
(exit 101, `panic` effect) — overflow, division/remainder by zero,
`MIN / -1` (and symmetrically `MIN % -1` in the oracle, below), bad shift
(negative or ≥ width). It never stores a wrapped/truncated result. Integer
literals out of range for their target type are *compile errors*
(`NOVA-NUM001`; unconstrained literals default to `i64`/`f64`; no suffixes,
no `isize`/`usize`). Explicitly named `wrapping_*`/`saturating_*` and
`checked_*` (→ `Result<_, OverflowError>`) are the only operations licensed
to wrap/clamp/report respectively; they are exceptions *by name*, outside
the bare-op claim. Floats are excluded from "trap on overflow": strict IEEE
(`inf`/NaN propagation, no FMA invention/reassociation) per SPEC-0001
Numerics row and `stdlib/numeric.md`.

**Proof sketch (induction on eval, case split per operator).** Invariant:
by typing, every integer place holds a value in its width's range (literals
range-checked at parse/typing; bare-op results re-enter a place only via the
case analysis; `checked_*`/`wrapping_*` results carry their own contract).
Per operator: compute in unbounded integers, then decide — `/`/`%` with
`b = 0` ⇒ `Trap(div0)`; `MIN / -1` ⇒ `Trap(overflow)` (result `2^(w-1)`
unrepresentable); shift amount outside `[0, width)` ⇒ const ⇒ CL-0 error
(`NOVA-OP004`), non-const ⇒ trap; `+ - *`, unary `-` on `MIN` ⇒ range test
on the exact result, trap instead of store. Preservation through the
optimizer requires OP-F5 (checks are part of op semantics; reassociation
only with overflow-freedom proofs) — assumption G4.

**Mechanized evidence (strongest of SN-1…SN-7, still i64-only).**

- SKELETON: `src/oracle/interpreter.py` `_checked` (range test →
  `Trap("overflow")`, exit 101) and `_eval_binary` (`+ - *` via `_checked`;
  `/`/`%`: div0 trap, `I64_MIN / -1` overflow trap, truncating division);
  unary `-` via `_checked`. Literal overflow is a `ParseError` in
  `src/oracle/parser.py` / `src/checker/parser.py` (i64 bound only).
- TEST: `src/oracle/tests/test_oracle.py` —
  `test_overflow_traps_101` (incl. `i64_min / -1`), `test_mod_by_zero_traps`,
  `test_literal_overflow_is_parse_error_not_trap`, `test_div0_traps_101…`,
  `test_truncating_division`, `test_short_circuit_skips_div0`.
  `tests/test_oracle_fuzz.py`: 240 seeded programs, double-run through the
  oracle CLI asserting no host crash, exits only 0/101, trap stderr exactly
  `trap: div0|overflow: …`, byte-identical reruns — real (if narrow)
  mechanized evidence for i64 `+ - * / %` and unary `-`.
- Checker: `src/checker/checker.py` collapses **all** widths to one `i64`
  kind (`_INT_NAMES`, `_ty_of`) with no range checking beyond the parser's
  i64 literal bound — per-width behaviour is unmechanized.
  `src/mir/ir.py` carries only the `checked` flag; `src/codegen/` emits
  literals, never arithmetic.

**Gaps / open assumptions.**

1. Everything except i64 runtime arithmetic is SPEC-only: other widths,
   shifts (absent from oracle/checker/codegen parsers), compound assignment,
   `f16` promotion, float formatting/rounding. `stdlib/numeric.nova`
   `checked_*` are `fail .Todo;` stubs; `wrapping_*`/`saturating_*` are
   `.md`-only by design (`stdlib/numeric.md`).
2. Fallible conversions (`u8(255)` when unprovable) have **no settled
   semantics** — DLOG open (`stdlib/numeric.md` final paragraph). SN-4
   excludes conversions until then.
3. `MIN % -1`: the oracle traps (its `left == I64_MIN and right == -1` guard
   covers both `/` and `%`); whether the full spec intends trap vs `0` for
   `%` alone is not separately pinned in `spec/` text found — treat the
   oracle behaviour as skeleton-pinned, spec-pending.
4. Comptime-folded overflow (`NOVA-NUM007`, compile error) and optimizer
   trap preservation are spec-only (G4).

## SN-5 — Text validity invariant: `Str`/`String`/`char` are always valid UTF-8 scalars

**Statement.** Every value of type `Str`, `String`, `&Str`/`&String` views,
and `char` denotes a well-formed UTF-8 scalar sequence (Unicode 17.0.0;
`char` ∈ U+0000…U+10FFFF excluding surrogates; no normalization ever). `len`
counts bytes. There is no unchecked constructor and no `from_utf8_lossy` in
v1; `Bytes`/`[u8]` carry *no* such invariant and are a distinct type
(no implicit conversion, no `Display`). (`spec/text.md` TX-CHAR/TX-OWN/
TX-LEN/TX-SLICE/TX-CONV/TX-DISP; `DIAGNOSTICS.md` §6.12 TEXT001…010.)

**Proof sketch (induction over constructors/mutators, the only ways to make
text).** Base: string literals (static storage, decoded as UTF-8 source —
BOM stripped), `char` literals (surrogate/out-of-range/multi-scalar ⇒
compile error), `b"..."` byte literals yield `Bytes`, not text. Step cases:
`to_owned` copies invariant input; `String::push(char)`/`push_str(Str)`
append already-valid pieces (and failure is `Err(AllocError)` *before*
mutation — a failed push must leave the buffer valid, part of G3);
`from_char` UTF-8-encodes one valid scalar; `from_utf8(&Bytes)` validates
and returns `Err(Utf8Error)` on invalid input, never a lossy string;
interpolation concatenates literal `Str` segments with `Display` outputs
(each built-in `Display` is valid UTF-8; user `Display` impls are a G3
contract); slicing `s[a..b]` checks `a ≤ b ≤ len` and scalar-boundary
placement — const violations are compile errors (TEXT002), runtime
violations trap 101 — so a slice view of a valid buffer is valid; `s[i]`
(int-indexing text) is ill-typed (TEXT001), forcing `chars(s)` iteration,
whose yields are scalars by construction. Mutation of `String` while a
derived view is live is rejected (BORROW003/TX-OWN), closing the
intermediate-invalid-state hole. No other producers exist (grammar §9:
no lossy/unchecked forms), so the invariant is inductive over the program.

**Mechanized evidence.**

- SPEC/FIXTURE only, for the language invariant: `spec/text.md` conformance
  table ↔ `conformance/legal/text_{len_slice,owned_borrowed,
  interpolation_display,bytes,slice_mid_scalar_panics}.nova` +
  `conformance/illegal/text_{index_by_int,slice_const_mid_scalar,
  bytes_not_display,bytes_to_string_implicit}.nova`, goldens in
  `conformance/golden/text_*.out`; `examples/first10/04-text-len-chars.nova`,
  `05-string-interpolation.nova` (+`.out`). No candidate executes them.
- SKELETON: essentially none. `src/checker/` has a single `str` kind (no
  `Str`/`String`/`Bytes`/`char` distinction, no slicing/indexing checks);
  `src/oracle/lexer.py` lists char/byte literals and interpolation holes as
  non-goals; the oracle's Python `str` host type is *incidental* — Python
  strings are not Nova text and host behaviour proves nothing about SN-5.
  Nearest mechanized neighbours: `tools/nova_fmt.py` rejects non-UTF-8
  *files* (`tests/test_nova_fmt.py::test_non_utf8`) — formatter input
  hygiene, not the language invariant; `src/oracle/tests/
  test_stdlib_collections.py` exercises Python-str keys in collections.

**Gaps / open assumptions.**

1. `stdlib/text.nova` is stubs + provisional signatures; `push`/`push_str`/
   `bytes_of` homes and `Result`-vs-statement forms are open DLOGs
   (`stdlib/text.md` "Open reconciliations"). Grapheme segmentation
   (`std.text`) has no signature at all — correctly excluded from core
   `len`, but also unmechanized.
2. Unicode version pinning is an assumption (G6): host tables (Python,
   Rust lexer) are not 17.0.0-checked anywhere in tree.
3. Source decoding: invalid-UTF-8 *source files* must be rejected before
   lexing; the formatter does this, the oracle/checker paths rely on
   Python text decoding — a full-front-end obligation, currently partial.
4. User `Display` impls: invariant preservation for interpolation depends
   on implementor contract (G3), unavoidably — the trait is marker-output
   with no machine-checked body discipline specified.

## SN-6 — Effect soundness: inferred ⊆ declared

**Statement.** For every function declaration `fn f(…) -> τ !{Δ}`, let
`Φ(f)` be the inferred effect set computed by the checker rules (callee
charges its *declared* set; inherent operations charge per the operation
table — `spawn` ⇒ `ThreadSpawn`, `join` ⇒ `{Suspend, sync}`, scope exit ⇒
`Suspend`, chan `send`/`recv` ⇒ `{Suspend, sync}`, `sleep` ⇒ `Suspend`,
`print` ⇒ `IoWrite` in the skeleton table). Then acceptance requires
`Φ(f) ⊆ Δ` (`NOVA-EFFECT002` generic; `EFFECT005` missing `Suspend`,
`EFFECT006` missing `ThreadSpawn`, `EFFECT007` missing `sync` are the
specific rows; unknown atoms are `EFFECT001`). Over-declaration
(`Φ ⊊ Δ`) is permitted with unused-effect warnings (`EFFECT003`).
Operationally (the intended semantics): every effectful step performed
while executing `f` is in `Δ`. (GRAMMAR §3.2 closed atom set: 18 granular
atoms + `alloc panic sync log Suspend`.)

**Proof sketch (induction on typing/eval).** Per function, induction on the
typing derivation of the body: expression cases add exactly their row of
the charge table; a call to `g` adds `Δ_g`, and by IH `g`'s steps perform
only effects in `Δ_g ⊆ Φ(f)`; blocks/`if`/loops take unions; `spawn`
contributes `ThreadSpawn` to the *spawner* (the child body is checked
against its own effects); `scope{}` contributes `Suspend` for auto-join.
Hence performed effects ⊆ `Φ(f) ⊆ Δ` — *provided* the charge table is
complete (every effectful primitive anywhere — stdlib bodies, drop glue,
comptime — appears with its true effects) and every callee in the program,
including stdlib/trait/`dyn` dispatch targets, was itself checked against
its declared set. SC-L5 (drop/defer cleanup effects charged at binding
registration; deferred bodies inherit the enclosing set) is the spec's
closure of the drop-glue hole.

**Mechanized evidence.**

- SKELETON/TEST (real but small): `src/checker/checker.py` —
  `KNOWN_EFFECTS` (closed set), `INHERENT_EFFECTS = {sleep, suspend, recv,
  send, print}`, `JOIN/SPAWN/SCOPE_EFFECTS`, calls union the callee's
  declared set, `_check_fn` emits `MISSING_EFFECT` for each atom in
  `Φ − Δ`. Tests in `src/checker/tests/test_checker.py` `TestEffects`:
  `test_missing_suspend_sleep`, `test_missing_suspend_join`,
  `test_suspend_declared_is_fine`, `test_callee_effects_propagate`,
  `test_unknown_effect_atom`, `test_spawn_charges_thread_spawn`;
  `TestValid.test_overdeclared_effect_is_allowed`.
- The oracle explicitly *discards* effects (`src/oracle/README.md`,
  interpreter docstring) and the scheduler simulator tracks none — so
  operational effect containment has no mechanized evidence; only the
  static subset check in the checker subset does.
- FIXTURE: timer/actor/par illegal fixtures pin specific rows (e.g.
  `TIMER-illegal-08-missing-clock-effect`, `par-element-effectful-io`,
  `par-element-asks-actor`) — header pins, unexecuted.

**Gaps / open assumptions.**

1. Charge-table completeness is the whole ballgame and it is open:
   `alloc` charging is *provisional and mutually inconsistent across
   slices* (SPEC-0001 DLOG-0002 prose: some sections charge `alloc` for
   collection ops, others don't); drop-glue/defer charging (SC-L5) has no
   checker support (skeleton has no `defer`, no drop effects, and never
   charges `alloc`); most stdlib signatures don't exist yet (G3).
2. Policy status conflicts: GRAMMAR §3.2/§8 and DIAGNOSTICS state
   inferred ⊆ declared (over-declaration allowed) normatively, while
   SPEC-0001's DLOG-0002 labels the over-declaration rule *provisional,
   pending tiebreak*. This document follows GRAMMAR (the README agrees
   grammar wins on spelling), but the settlement is not final.
3. Skeleton blind spots: closures/fn-type effects (`EFFECT004`),
   trait/`dyn`/`Erased` dispatch, comptime purity (`EFFECT008`), and
   method calls other than `.join()`/inherent names (rejected as unknown —
   conservative in the skeleton, but means large programs can't be checked)
   are unmodeled. A callee trusted via its declared signature is sound
   only if *every* fn in the build was checked (G1/G3).

## SN-7 — Linear exactly-once: consumption, moves, and drops

Scope, because "linear" in Nova is not a general linear type system: it
covers (a) **linear handles** — scope-bound `Handle<T>` (consumed by
`join()`), timer/watchdog owner handles (consumed by `disarm`/`wait`/
feed semantics per `spec/timers.md`), `Guard<T>` (consumed by
release/drop), `SendOwner<T>` (consumed by sending), and user move-only
consuming methods exemplified by `CommitToken::commit(self)` in
`conformance/legal/linear_token_commit.nova` (LIN-COMMIT/LIN-ONCE) — with
diagnostics `NOVA-LIN001..003` as generic fallback (`DIAGNOSTICS.md` §6.9;
specific families win: stale timer `NOVA-T003`, watchdog sharing
`NOVA-T006`, aliased `SendOwner` send `NOVA-A010`, guard escape
`NOVA-R006`); and (b) **exactly-once drop** of owned values on the unified
LIFO drop+`defer` stack (`spec/scope-cleanup.md` SC-P3/SC-L*), which is the
form the claim takes for ordinary owned values.

**Statement.** (i) *At-most-once consumption:* a linear handle is consumed
by exactly the one consuming operation its type specifies; after a
move/consume it is unusable (use ⇒ LIN001/BORROW001), it cannot be
`Copy`/`clone`d (LIN002), and no alias creates a second consume path
(LIN003/A010). (ii) *Exactly-once drop (with named exceptions):* each owned
value that materializes (initializer completed, SC-L1) is dropped exactly
once — by its stack entry, or never by that entry if moved (entry disarmed,
new owner pushes its own) — on every exit path (fallthrough, `return`,
`fail`, `?`, `break`/`continue`, cancellation propagation, single-trap
unwind). (iii) Auto-join at scope exit counts as the *one* `join()`
consumption of an unjoined `Handle` (SC-J1.4); explicit `join()` twice is
LIN001.

**Proof sketch (induction over places × cleanup-stack height).** Checker
side: state per place `Live --move/consume--> Consumed`; typing propagates
`Consumed` to all later uses (rejected), `Copy` types are the only
duplication rule, and linear handles are never `Copy`. Runtime side:
induction on stack height — entries register only after materialization
(SC-L1), are *removed before running* (pop-then-run, SC-L4.2, so a trap
inside cannot re-run them), moves disarm the source entry (SC-L4.4 inert),
return-sealing moves exit values out before frames pop (SC-R, so they drop
once, in the consumer), and every exit path unwinds frames innermost-first
to the root (SC-P2). LIFO order itself is observable and must not be
reordered/elided (SC-P7, G4).

**Exceptions — where "exactly once" is false by design (these bound the
theorem; do not quote SN-7 without them):**

- *Double-panic abort* (SC-U2): a second trap during a `Trap` unwind aborts
  the process immediately; remaining entries in all tasks never run.
- *Watchdog abandonment* (SC-X4): a task that never reaches a checkpoint
  may be abandoned without per-value drops (wholesale arena release) —
  "the sole exception to SC-P3", audit-recorded.
- *Globals on trap paths* (SC-G3): surviving globals are **not** dropped on
  trap/double-panic/abandonment exits (`GlobalsDropped=0`); reverse-init
  drop happens only on orderly completion (SC-G2/G4).
- *Unfinished initializers* (SC-L1): no entry exists, nothing drops.
- *Tentative scope slot* (SC-J3): a sealed tail value replaced by a child
  error drops at the replacement point — still once, but at the join, not
  at its frame pop.

**Mechanized evidence.**

- SKELETON/TEST (partial, simulator-side): `src/runtime/scheduler.py`
  `_complete` pops each registered defer exactly once (`while task.defers:
  pop()`, with SC-U1/SC-U2 trap handling); `tests/test_scheduler.py`
  `test_cancel_cleanup_shield_and_lifo_defers` (exact LIFO trace incl.
  shield completion before defers) and `test_first_error_cancels_siblings`
  (sibling cleanup runs once, survivor marker absent). Timer staleness is
  generation-guarded (`Timer._check_fresh`, disarm/rearm bump generation);
  `Scope.finish` refuses a second call.
- FIXTURE: `conformance/legal/linear_token_commit.nova` (LIN-ONCE pin);
  `TIMER-illegal-03-use-after-disarm`, `TIMER-illegal-06-watchdog-shared`,
  `ALLOC-illegal-09-sendowner-alias` pin specific consume-once rows.
- **Not mechanized at all:** the checker skeleton has no move tracking, no
  consumed state, no `defer`/drop stack — `join()`ing a handle twice
  typechecks there. The `SCOPE-*` fixture family in `scope-cleanup.md` §11
  (the SCOPE-legal/illegal tables, incl. exactly-once traces) is reserved
  text: no `SCOPE-*` files exist on disk.

**Gaps / open assumptions.**

1. There is no grammar-level `linear` qualifier or typeclass; *which* types
   are linear vs plain move/`Copy` is determined per builtin handle and by
   "semantic `Copy` determination" — no algorithm specified (shared gap
   with SN-1). The `CommitToken` fixture assumes consuming-`self` methods
   generally get LIN treatment; DIAGNOSTICS §6.9 asserts the fallback
   family, but the checker rule deriving it is undesigned.
2. The scheduler simulator does **not** enforce join-once: after completion
   `ctx.join(handle)` returns the stored outcome again (`_delivered` only
   steers `finish`), and `Timer.wait` on an already-fired timer returns
   immediately rather than reporting consumption. Simulator behaviour here
   is evidence *against* over-claiming, not for SN-7.
3. Cleanup-effect charging, comptime cleanup stacks (SC-CT), and global
   init/drop order (SC-G) are spec-only; drop glue in real stdlib types
   (G3) can violate SC-P5 (cleanup changing outcomes) if mis-implemented.

---

## Summary table

| Thm | Claim (one line) | Spec source | Mechanized today | Biggest open gap |
|---|---|---|---|---|
| SN-1 | Checked code has no UB (traps/`Err` are defined) | GRAMMAR §7, ALLOCATORS, DIAGNOSTICS §6.4 | Checker borrow conflicts (Var-only); ALLOC fixtures pin A-codes | Region inference + `Copy` algorithms unspecified; no allocator/move checker; `Erased` forgery assumption |
| SN-2 | Conflicting accesses HB-ordered (no data race) | race.md RC-THM1/2 | Scheduler linearization points (`test_scheduler.py`); Mutex/Guard absent | Whole `std.sync`/RACE surface is proposed; fixtures reserved, not on disk |
| SN-3 | Managed scopes never hang; no lock-only cycles; `par_*` progress | race.md RC-THM3/4, parallel.md §4 | Simulator abort-all on deadlock (join cycle, blocked recv tests) | WFG/youngest-victim unimplemented; actor self-deadlock DLOG conflict; A6/A7 assumed |
| SN-4 | Bare integer ops trap, never wrap | SPEC-0001 Numerics, DIAGNOSTICS NUM/OP | Oracle i64 `_checked`/div0 + 240-seed fuzz (`test_oracle_fuzz.py`) | All other widths, shifts, conversions (DLOG open), floats unimplemented |
| SN-5 | `Str`/`String`/`char` always valid UTF-8 | text.md TX-* | Fixture pins only; formatter rejects non-UTF-8 files | No text types in checker/oracle; Unicode-17 host tables unverified; stdlib DLOGs open |
| SN-6 | Inferred effects ⊆ declared | GRAMMAR §3.2, DIAGNOSTICS §6.5 | Checker subset (`TestEffects`, 6 tests) | Charge table incomplete (`alloc`, drop glue); over-declaration policy provisional in DLOG-0002 |
| SN-7 | Linear consumed once; owned dropped once* | DIAGNOSTICS §6.9, scope-cleanup SC-P3 | Simulator LIFO defers (`test_scheduler.py`); LIN fixture pin | No move/consume checker; SCOPE fixtures absent; simulator doesn't enforce join-once |

\* with the five named exceptions in SN-7 (double-panic abort, watchdog
abandonment, globals on trap paths, unfinished initializers, tentative-slot
replacement timing).

## Suggested hardening (in order)

1. Land the DLOGs these theorems lean on (effect over-declaration/`alloc`
   charging, `std.sync` + RACE codes, actor/WFG reconciliation, conversion
   semantics, `Copy`/region algorithms) — several theorems are quantifier-
   blocked on *decisions*, not code.
2. Migrate the ALLOC/TIMER fixtures off `async`/`await` spellings
   (`conformance/AUDIT.md`) and sign the manifest (Gate0 `signed` is the
   current gate failure), so fixture pins become trustworthy.
3. Grow the checker skeleton toward G1 in theorem order: move/consume state
   (SN-7, SN-1), then domain/mode matrix (SN-1/SN-2), then text types
   (SN-5) — each with rejecting *and* accepting tests, since today only
   borrow conflicts and a small effect table are mechanized.
4. Replace the simulator's abort-all with RC-WFG youngest-victim semantics
   (SN-3a) and pin victim identity in tests (current deadlock tests accept
   either exception type).
5. Extend the oracle (or a successor) beyond i64 to mechanize SN-4 shifts/
   widths, and add a text-type interpreter slice for SN-5 — currently the
   two most-tested-by-spec areas have the least executable backing.

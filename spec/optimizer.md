# Nova Optimizer — MIR SSA Passes (text-only section, v1)

Status: section text for SPEC-0001 synthesis. Cites SPEC-0001 (Numerics row:
strict IEEE, no FMA invention/reassociation, checked traps exit 101; Errors
row: `Result<T,E>`, `?`, `fail e;`; Effects row: closed atom set, inferred ⊆
declared; Ownership row: `&T`/`&mut T`, region inference, unified LIFO
drop+`defer` stack; Bootstrap row: direct deterministic ELF, no LLVM
normative artifact; Performance row: PERF budget IDs reserved on REF-1,
ceilings unpublished (UNVERIFIED), cite
budget IDs, never bare ms), `spec/GRAMMAR.md` (angle generics, `spawn { }`
inside `scope{}`), `spec/SPEC-ALLOCATORS.md` (`AL-*`: heap domains,
`UnknownHeap=0` audit, `alloc` effect), `spec/indexed.md` (`IX-*`:
`Array<T,N>`/`Tensor<T,S>`/`Bytes[N]`), and `spec/timers.md` (`TC-V*` WCET
tiers). This section does NOT restate their values divergently. Local IDs
`OP-*` (`OP-M` MIR, `OP-L` levels, `OP-I` inline, `OP-E` escape, `OP-S`
SRA, `OP-V` vectorize, `OP-R` runtime versioning, `OP-F` strict FP,
`OP-J` opt-report); diagnostics `NOVA-O001..O007` are provisional pending
DLOG renumbering into the NC/INV registry. Surface spellings `inline[...]`
hints (§3), `-O<level>` / `--opt-report` (§9) are provisional grammar/CLI;
semantics, verdicts, budgets, and remark codes are normative regardless of
spelling. The optimizer is a whole-program, deterministic pass pipeline
over MIR SSA (§1) below the typed/checker layers and above codegen: it
never runs before effect/ownership checking, and no pass may change any
verdict the checker produced.

**Downgrade note (REVIEW P-17):** there are no optimisation passes in
this tree yet (`src/mir/` has only -O0 lowering plus an SSA-shape
verifier). Every "proven" / "verified" / "checker guarantee" below is
therefore a requirement on a future, unimplemented analysis that must
be proven before the transform may fire — UNVERIFIED today — except
where a line explicitly says "verifier-checked for the lowered subset".

## 0. Principles (`OP-0*`)

- OP-0.1 Observational equivalence. Every pass preserves, for every
  program: stdout/console output order, `Result`/`Err` values delivered,
  effect order, trap behaviour (overflow/div0/bad shift/bounds panic =
  exit 101, SPEC-0001 Numerics/Errors), drop/`defer` LIFO order per scope,
  scope join-before-cleanup order, and the `UnknownHeap=0` allocation
  audit (§4/§5, allocator `AL-A*`). A transformation that cannot be
  proven by the (unimplemented) analysis to preserve behaviour on the
  evidence available at its level must not be applied at that level;
  there is no "optimistic on unknown" mode anywhere in v1.
- OP-0.2 Levels are the only knob. Exactly `-O0`, `-O1`, `-O2` exist
  (§2). There is no `-O3`, `-Os`, `-Og`, `-Oz`, no pass-list override, and
  no fast-math flag in v1; requesting one is NOVA-O001/O005. The same
  source + target + level MUST produce byte-identical artifact and
  byte-identical opt-report (§9). No timestamps, host paths (relative
  source paths only), or hash-iteration order enter any artifact: every
  iteration in every pass is over IDs sorted by `(module path, item,
  block, instruction)` (OP-M2).
- OP-0.3 No timing claims. Opt-report numbers are MIR cost units (§3),
  never milliseconds. Performance claims cite PERF budget IDs on REF-1
  (SPEC-0001 Performance row); `-O2` is a transform level, not a timing
  guarantee.
- OP-0.4 Optimizer verdicts are not source errors. A refused inline,
  SRA, or vectorization is a missed-optimization remark in the opt-report
  (§9), never a compile error. Only hint syntax/budget misuse and
  FP-relaxation requests are diagnostics (§9).

## 1. MIR SSA model (`OP-M*`)

MIR (mid-level IR) is the optimizer's input and output. It is SSA form
from construction; there is no separate non-SSA "pre-MIR" stage exposed
to passes.

- OP-M1 Instructions. Closed instruction set (names schematic): `const`,
  `copy`, `phi`, `binop` (integer ops carry their trap check as an
  attached `checked` flag or an immediately preceding `check` op),
  `fbinop`, `cast`, `load`/`store` (explicit memory ops on heap objects
  and on locals whose address escapes, §4), `alloc`/`free`/`grow`/
  `promote` with the allocator domain tag of the site (`AL-D*`), `call`
  (direct or indirect), effect ops (one MIR op per non-call effect atom,
  tagged with the atom), `chan`/`spawn`/`join`/`select` ops,
  `scope-enter`/`scope-exit`, `drop`/`defer` cleanup ops, `return`,
  `fail` (raise `Err` along the `?`/`fail` edge), `branch`, and the
  trap terminators emitted by `check` ops (bounds, overflow, div0,
  shift range; all exit 101). Comptime evaluation (SPEC-0001 Comptime
  row) happens before MIR lowering except const fn calls the checker
  folded; `reflect<T>` never appears in runtime MIR.
- OP-M2 IDs and order. Every function, block, instruction, allocation
  site, loop, and SLP group has a deterministic ID: `(ordinal)` assigned
  in sorted-source order at lowering (module path, then item order,
  then block BFS order from entry following successors in terminator
  order, then instruction order within the block). Passes MUST NOT
  renumber IDs except by appending fresh IDs above the current maximum
  in the order transformations are applied; the opt-report records the
  pre-pass ID of every site it mentions (§9). Two builds of the same
  source at the same level produce identical ID assignment.
- OP-M3 SSA invariants (verifier-checked for the lowered subset, OP-M5;
  the checker-guarantee half is unimplemented, REVIEW P-17). Each SSA value is defined
  exactly once and dominates all its uses; `phi` operands come one per
  predecessor edge in predecessor order; a moved non-`Copy` value has
  exactly one use on every path after the move (checker requirement,
  unimplemented — not a current guarantee); every `return`/`fail` edge carries the full LIFO cleanup
  sequence for its scope (drop+`defer` stack is materialised in MIR,
  never left implicit); each allocation op carries a domain tag ≠
  `UnknownHeap` (allocator `AL-A1`; an untagged site is an internal
  error, OP-M5); each effect op's atom is in the enclosing function's
  declared effect set (inferred ⊆ declared, SPEC-0001 Effects).
- OP-M4 Locals vs memory. A `let`/`&mut` local whose address is never
  taken in MIR (no escape, §4) is a pure SSA value: assignments are new
  versions, reads are uses. A local whose address escapes (stored,
  passed by `&`/`&mut` to a call that may retain or write through it,
  returned) becomes a memory object: accesses are `load`/`store` ops
  with an alias class. This split is computed by escape analysis (§4)
  even at `-O0` (for MIR shape), but no pass at `-O0` exploits it beyond
  verification.
- OP-M5 Verification. The MIR verifier runs after lowering and after
  every pass in every build (v1; cost is accepted). A violation is
  NOVA-O006: an internal compiler error that aborts the build with the
  offending function/instruction IDs in the opt-report. It is never
  attributed to the user program and never downgraded to a remark.

Schematic MIR (names/numbering illustrative, invariants normative):

```
fn add_pos(a: i64, b: i64) -> i64:
  bb0:
    %0 = check.not_overflowing_add a, b   ;; trap 101 on overflow
    %1 = add.checked a, b
    return %1
```

## 2. Levels `-O0` / `-O1` / `-O2` (`OP-L*`)

Common front pipeline (all levels): parse → check (CL-0/CL-1) → comptime
folding of checker-folded constants → MIR lowering (OP-M1) → verify.
Codegen then consumes final MIR on every level (register allocation is
not an optimizer pass and is level-independent).

### 2.1 `-O0` — faithful MIR, no transforms

Runs: MIR verify only. No inlining (per-callsite budget 0), no DCE/DSE/
CSE/const-folding beyond the lowering constants the checker already
folded, no SRA, no vectorization, no loop transforms. Source trap order,
effect order, and store order are preserved 1:1 in the emitted code
sequence. `-O0` is the differential reference every other level is
tested against (§10). `-O0` still parses and diagnoses inline hints
(OP-I1) and budget flags (NOVA-O002..O005 apply at all levels).

### 2.2 `-O1` — local cleanup + small inlining

Passes, in this fixed order (each pass runs once, then §2.4 fixpoint):

1. `ssa-cleanup`: copy propagation, `phi` simplification (trivial phis,
   identical-operand phis).
2. `const-fold`: folding of literal-literal operations only, under the
   strict-FP rules (OP-F). No algebraic identities on non-constant
   operands except the trap/NaN-safe set of OP-F4.
3. `cse`: common-subexpression elimination within a block and across
   dominator-dominated blocks only (no speculative hoisting of a
   trapping op above the branch that guards it). Reusing a trapping
   op's first evaluation for a dominated second evaluation is sound:
   if the first traps, the second is unreachable.
4. `dce`: dead pure ops with no trap, no effect, and previously
   required-to-be-proven non-trapping by the unimplemented analysis
   (divisor/shift/overflow must be proven safe, OP-F4/§2.5, before
   removal). A pure op whose result is unused but which may trap is NOT removed.
5. `dse`: dead stores overwritten on all paths by a later store to the
   same location proven same by the unimplemented analysis, with no intervening read, call, effect op, or
   checkpoint.
6. `cfg-simplify`: unreachable-block removal, empty-block bypass,
   branch-to-branch threading where the target block's phis are
   rewritten consistently.
7. `sccp` (sparse conditional constant propagation): constants and
   edges proven unreachable by the unimplemented analysis only; an edge is removed only when the
   condition must be proven constant under OP-F4 (FP comparisons fold only
   for literal operands, OP-F3).
8. `inline` with the `-O1` budgets (OP-I2), then one re-run of steps
   1–6 on inlined bodies (`ssa-cleanup`…`cfg-simplify`).
9. `escape` analysis (OP-E): summaries are computed before step 5
   (feeding `dse` via the OP-M4 alias classes) and finalized after
   step 8's inlining, then applied in one final `dse`/`ssa-cleanup`
   sweep; recorded in the report. At `-O1` there is no allocation
   elimination and no SRA — escape is analysis-only.

### 2.3 `-O2` — full pipeline

All of `-O1`, plus, in this fixed order after step 8 of §2.2:

10. `sra` (OP-S2) on aggregates required to be proven non-escaping by the unimplemented OP-E analysis.
11. `licm`: loop-invariant pure non-trapping ops hoisted to the
    preheader. A potentially-trapping invariant op may be hoisted only
    if the hoisted point dominates the loop exit on every path that
    would have executed the op (≥1 execution must be proven by the
    unimplemented analysis) — otherwise it stays in the loop.
12. `loop-simplify`: induction-variable strengthening only where the
    rewrite is overflow-identical (OP-F5: integer reassociation only
    with a range proof, from the unimplemented analysis, that no intermediate can overflow); const-trip
    loops with trip count ≤ 8 fully unrolled in original order (§2.5).
13. `slp-vectorize` (OP-V), then `loop-vectorize` with runtime
    versioning where needed (OP-V, OP-R). FP reductions are never
    vectorized (OP-F2, predicate V6).
14. Final `dce`/`dse`/`cfg-simplify`/`ssa-cleanup` sweep, then verify.

### 2.4 Fixpoint and determinism

The inline+cleanup cycle (§2.2 steps 8 / 2.3 step 14) iterates to a
fixpoint with a hard cap of 4 rounds at `-O2` (2 at `-O1`); each round
verifies MIR, and non-convergence at the cap is not an error — the
current verifier-checked MIR (lowered subset only) is emitted and the report records
`"fixpoint_rounds": <n>`. Pass order is never permuted by flags,
heuristics, or module order; modules are processed in sorted path
order, functions in ID order (OP-M2).

### 2.5 Traps, order, and what no level may do

At every level: a trapping op is never deleted, hoisted speculatively,
duplicated onto a path where the source would not execute it, or
reordered across an effect op, another trap, a store to a potentially
aliased location, or a checkpoint (`join`/`recv`/`send`/`select`/
`sleep`/scope-exit). Loop unrolling replicates the original sequential
order of operations including checks. `par_reduce`'s canonical tree
shape (parallel spec §5) is a source-level grouping: no pass may
re-group it into a fold or vice versa, at any level, because grouping
is observable for non-associative combines.

| Dimension | `-O0` | `-O1` | `-O2` |
|---|---|---|---|
| inline per-callsite max cost | 0 | 40 | 120 |
| inline per-caller growth budget | 0 | 400 | 2,000 |
| inline per-unit growth budget | 0 | 4,000 | 20,000 |
| inline logical depth cap | 0 | 3 | 6 |
| SRA | never | never | §5 limits |
| SLP / loop vectorize | never | never | §6 predicates |
| runtime versioning | never | never | §7 |
| LICM / unroll | never | never | §2.3 steps 11–12 |

## 3. Inlining: cost, budgets, barriers (`OP-I*`)

### 3.1 Hints (provisional spelling)

A function may carry one contextual qualifier before `fn`:
`inline[Always]`, `inline[Never]`, or `inline[Hint]`
(`inline[Hint]` = the default policy, stated explicitly).
`inline[Always]` requests inlining at every eligible callsite;
`inline[Never]` forbids it at every level. Both on one function is
NOVA-O002 (CL-1). Hints never change semantics: an `[Always]` function
with at least one callsite whose every callsite is hard-barriered
(§3.4) is NOVA-O003 (CL-1); an `[Always]` function with no callsites
at all is simply dead code and is not diagnosed;
otherwise `[Always]` exceeding a soft budget is still inlined (§3.3)
and reported, never silently dropped without a remark.

### 3.2 Cost model (integer units, deterministic)

Callee cost = Σ over MIR instructions (after `-O1` cleanup of the
callee body at the current level) of:

| Instruction class | Cost |
|---|---|
| `const`, `copy`, `phi` | 0 |
| arithmetic/logical/compare/cast (int or FP), `load`, `store`, index/field address op | 1 each |
| standalone `check` op | 1 |
| `call` (direct or indirect) | 10 |
| `alloc`/`free`/`grow`/`promote` | 8 each |
| effect op (non-call atom) | 15 |
| `branch`/`condbr`/`return`/`fail` | 1 each |
| `spawn`/`scope-enter`/`join`/`select`/`chan` op | 40 each |
| `drop`/`defer` cleanup instance | 2 (counted once per return/`fail` edge it is duplicated onto) |
| loop backedge in callee | +2 per backedge header |

A callsite's loop depth (static nesting of loops enclosing it in the
caller) gives `loop_factor = 2` if depth ≥ 1 else `1`. Cold blocks do
not change the model in v1 (no profile data exists; PGO is out of scope).

### 3.3 Budgets and the decision rule

Budgets are cumulative MIR-cost budgets (table §2.5). Processing order
is deterministic (OP-M2): callsites in `(caller id, block id,
instruction id)` order, each considered once per fixpoint round, and
reconsidered in later rounds only if its callee cost changed.
A callsite is inlined iff all of:

1. no hard barrier (§3.4) applies;
2. `callee_cost ≤ per_callsite_max × loop_factor`;
3. `caller_growth_so_far + callee_cost ≤ per_caller_budget`;
4. `unit_growth_so_far + callee_cost ≤ per_unit_budget`;
5. resulting logical inline depth ≤ depth cap.

`inline[Always]` waives rules 2–5 (soft budgets, including the level
depth cap) up to hard caps: depth ≤ 8 and unit growth ≤ 2× the level's
per-unit budget; it never waives rule 1 (hard barriers) or the hard
caps. If a function with ≥1 callsite still inlines at zero of them,
NOVA-O003. Indirect calls (through a function value or
closure variable) are never inlined in v1 — no const-propagation
target-guessing — except a call whose target is a literal function
item required to be proven by the unimplemented `ssa-cleanup` at `-O2`, reported as `OP-INL-02` with
`"reason":"indirect"` otherwise. Recursion: a call edge inside a
strongly-connected component of the call graph is not inlined at
`-O1`; at `-O2` an SCC edge may be inlined once per dynamic nesting
level up to the hard depth cap 8, then barriered (`OP-INL-02`,
`"reason":"recursive-depth"`). Every decision emits exactly one
opt-report remark (§9).

### 3.4 Hard barriers (never inline, any hint except the `[Always]`→O003 path)

- B1: the callee contains `spawn`/`scope`/`select`/`shield` ops, or the
  callsite sits inside a `shield{}` while the callee contains a
  checkpoint op (`join`/`recv`/`send`/`select`/`sleep`). Inlining
  would re-parent tasks or move a checkpoint across a
  cancellation-suppression boundary (SPEC-0001 Concurrency; timers
  `TC-C3`).
- B2: the callee is a compiler/runtime intrinsic, allocator primitive
  (`RuntimeHeap` internals, `AL-D5`), trap handler, or comptime-only
  function (`reflect<T>`; comptime fns are evaluated, not inlined into
  runtime MIR).
- B3: the callee is `inline[Never]` (this is a hint barrier, not a
  semantic one; waived by nothing, including `[Always]` on the caller
  side — the callee's own hint governs the callee).
- B4: recursion beyond the depth caps of §3.3.
- B5: the callsite is inside a `comptime` evaluation context (comptime
  bodies are the checker's, fuel-charged per SPEC-0001 Comptime; the
  optimizer never expands them).

Effectful callees are not barriered per se: inlining preserves effect
order (§2.5) and the callee's effects already subset the caller's
declared set by checking; their cost (15/effect op + 10/call) usually
exceeds budgets on its own. Callee `defer`/drops splice by redirecting
each callee `return`/`fail` edge to the callsite continuation with
that edge's cleanup sequence emitted inline (OP-M3); the duplicated
cleanup cost is charged per §3.2, so multi-exit callees price
themselves honestly.

## 4. Escape analysis (`OP-E*`)

Escape is computed bottom-up over the call-graph SCC DAG, per function
summary, then applied intraprocedurally.

- OP-E1 Lattice. Each allocation site and each by-reference parameter
  gets a class: `non-escaping` (never leaves the activation),
  `borrowed` (passed by `&`/`&mut` to callees whose summaries must prove
  no retention past the call and no store into a longer-lived object; summaries unimplemented),
  or `escaping` (returned, stored into a heap object or another
  aggregate that itself escapes, sent on a `chan`, captured by a
  `spawn` block, `seal`ed/`promote`d across a domain boundary
  (`AL-M4`, `AL-P4`), passed to an effectful op that may read it after
  the call, or compared for identity and the comparison result
  escapes). Anything not proven by the unimplemented analysis is `escaping`.
- OP-E2 Summaries and fixpoint. A function summary records, per
  parameter: may-escape (y/n), may-be-written-through-`&mut` (y/n);
  and for the return: aliases-parameter-k, fresh, or scalar. Summaries
  start pessimistic (everything escapes / is written) and are refined
  monotonically (classes only move down the lattice, at most the
  lattice height times per SCC); recursive SCCs iterate to the same
  fixpoint. Because v1 has no FFI/raw pointers (SPEC-0001 Stdlib row:
  no `extern`), every callee is summarizable: there is no unknown
  external callee forcing escape, except runtime intrinsics (B2),
  which are summarised as escaping+written.
- OP-E3 Uses. (a) `OP-M4` local-vs-memory split; (b) `dse` legality
  (§2.2 step 5); (c) SRA eligibility (§5); (d) vectorization alias
  proofs (§6 V2). Escape results are recorded per allocation site in
  the opt-report (`OP-ESC-01`/`OP-ESC-02`, §9). Escape never upgrades
  a heap site across a domain boundary and never deletes an `alloc`
  effect a caller declared (over-declaration is legal per SPEC-0001;
  the checker, not the optimizer, owns effect verdicts).

## 5. SRA — scalar replacement of aggregates (`OP-S*`)

Applied only at `-O2` (§2.3 step 10). SRA replaces a non-escaping
heap/stack aggregate with one SSA slot per field/element.

- OP-S1 Eligibility (all required). (a) The aggregate's allocation
  site is OP-E `non-escaping`; all fields/elements are themselves
  `non-escaping` or scalar `Copy`. (b) Every access is a static field
  or constant index (for `Array<T,N>`/`Tensor<T,S>`/`Bytes[N]`, `IX-*`:
  closed `N`/`S` only; any runtime-index access disqualifies the
  whole aggregate — v1 SRA is all-or-nothing, no partial SRA).
  (c) No address-of the whole aggregate, no identity comparison on it,
  no passing it (even by `&`) to any callee. (d) Definite assignment:
  every slot is written before read on all paths (MIR check, OP-M3).
  (e) Slot budget: ≤ 16 slots total, each slot ≤ 16 bytes, aggregate
  ≤ 64 bytes (recursive struct fields flattened depth-first in
  declaration order).
- OP-S2 Rewrite. Each field store becomes an SSA definition, each
  field load a use of the reaching definition (SSA construction over
  the original CFG, phis at joins). Field drops (owning handles,
  `AL-M*`) become per-slot cleanup ops emitted at exactly the original
  drop points in the original LIFO order — SRA never reorders,
  merges, or elides a field drop. The backing `alloc` op and its
  wholesale free are removed; the site is reclassified `nonheap`
  (allocator `AL-D7`) in the final build audit, with an `OP-SRA-01`
  remark recording old domain → `nonheap`. The site must never become
  `UnknownHeap` (that remains NOVA-A001, allocator `AL-A1`); a site
  that cannot be classified post-SRA blocks SRA instead (OP-S1a fails).
- OP-S3 Rejection. Any OP-S1 failure ⇒ aggregate unchanged, one
  `OP-SRA-02` remark naming the first failed predicate
  (`"reason":"escaping"|"runtime-index"|"address-taken"|"slot-budget"|"uninitialised-field"`).
  SRA has no separate profitability heuristic in v1: eligible and
  within OP-S1e is enough, because the slots
  feed `ssa-cleanup`/`cse` which price themselves out downstream.

## 6. SLP + loop vectorization (`OP-V*`)

Applies only at `-O2`. Target REF-1 is x86-64 Linux with a 128-bit
baseline vector width (SSE2 class); no wider ISA is assumed and there
is no runtime CPU dispatch in v1 (§7 is alias/trip versioning, not ISA
dispatch). Vector factor `VF` by element type: `u8/i8/bool`-lanes 16,
`u16/i16` 8, `u32/i32/f32` 4, `u64/i64/f64` 2; `i128/u128`, `f16`
(storage-only, SPEC-0001 Numerics), references, and any type > 8 bytes
are scalar-only (predicate V1 fails). Elementwise FP ops are
lane-identical; horizontal/reduction vector forms do not exist in v1
(OP-F2).

### 6.1 Candidates

- Loop vectorization: a canonical counted loop (MIR `for` lowering with
  a single induction variable, identifiable preheader/header/latch/
  exits) whose body is straight-line MIR between header and latch.
- SLP: a maximal isomorphic tree of scalar ops on a vector of lanes
  (same opcode tree, lane-wise operands), straight-line, no branches
  inside the tree. SLP never runtime-versions (§7, OP-R3).

### 6.2 Predicates `V` (legality — all must hold)

| ID | Predicate |
|---|---|
| V1 | Element type in the VF table above; all lane ops have bit-identical packed semantics on REF-1, including checked-int behaviour and FP NaN/signed-zero results (OP-F6). `i128`/`f16`-arithmetic ⇒ fail. |
| V2 | No aliasing hazard: every load/store pair in the body/group must be proven disjoint by the unimplemented analysis (distinct allocation sites, OP-E summaries, or `&` vs `&mut` region proof), OR the hazard is runtime-checkable and §7 versioning is emitted. SLP: static proof required (unimplemented analysis), no versioning. |
| V3 | No trap-order change: per chunk/group, all checks (overflow, div0, shift, bounds) for the whole chunk are emitted before any store of that chunk; a trapping lane therefore traps before any store of its chunk commits. Bounds for the main chunk must be proven (static analysis, unimplemented, or §7 guard); the scalar remainder re-checks per iteration exactly as source. |
| V4 | Body/group contains no calls (except whitelisted pure intrinsics with packed forms: `abs`, min/max on ints), no effect ops, no allocation ops, no checkpoints, no `spawn`/`select`/`scope`. Any `Result`/`?`/`fail` edge inside ⇒ fail (control flow is not straight-line). |
| V5 | Structure: loop is canonical counted with unit or const stride; SLP tree is isomorphic with identical operand order per lane. Divergent opcodes/branches ⇒ fail for that group (smaller subtrees may still vectorize). |
| V6 | Strict FP: elementwise `fbinop`s only, tree shape per lane identical to scalar (OP-F2). Any loop-carried reduction (FP or integer add/mul accumulation, horizontal combine) ⇒ fail: re-grouping changes FP results and checked-int trap points, and source trees are never re-grouped (§2.5). In v1, loop-carried reductions are not vectorized at all. |
| V7 | Induction/index arithmetic is overflow-identical: index computations widened for addressing must be proven non-overflowing by the unimplemented analysis in the widened form whenever the scalar form is proven (or version-guarded, §7); the scalar remainder uses the original index type and checks. |
| V8 | Memory ops are unit-stride (loop) or unit/contiguous lane loads (SLP); gathers/scatters do not exist in v1 ⇒ fail. Alignment is never assumed (unaligned forms only). |
| V9 | No store in the chunk aliases a load in the same chunk (V2) and no iteration reads a location written by the same loop at a distance < VF (loop-carried dependence distance ≥ VF is required for stores); distance-0/1 dependences ⇒ scalar. |

### 6.3 Predicates `S` (profitability — all must hold, evaluated after `V`)

| ID | Predicate |
|---|---|
| S1 | Trip count (loop, static or §7-guarded minimum) ≥ VF; SLP group size ≥ 2 lanes. Shorter ⇒ scalar remainder only, no vector body emitted. |
| S2 | Estimated packed cost < scalar cost: packed op cost = 1 per VF-lane op (loop) using §3.2 weights, plus (if versioned) §7 guard cost, plus remainder-loop cost counted once. Ties ⇒ scalar. |
| S3 | If runtime versioning is required (§7), its guard is ≤ 8 comparisons and the loop body is large enough that guard cost < (VF−1) × body scalar ops. |
| S4 | Code-size: the vector body + scalar clone (versioned) or vector body + remainder (unversioned) fits the remaining per-unit inline growth budget (§2.5) — vectorization may not blow the unit budget to do profitable work. |
| S5 | No `wcet[Verified]` function (timers `TC-V3`) contains the candidate — packed forms are excluded from `Verified` bases in v1 because their evidence accounting (timers `TC-V4`) covers scalar MIR cost; `Declared` bases are remark-only and may vectorize. |

Outcome per candidate is exactly one of `vectorized`,
`vectorized-versioned`, or `scalar`, with the first failed predicate
named (`"reason":"V2"|"V6"|"S2"|…`, §9). A scalar outcome is the
original loop/group unchanged — never a partially vectorized variant
outside the SLP subtree rule (V5).

### 6.4 Vector-form construction rules

The emitted vector loop is: [§7 guards] → main loop over full chunks
(`i = 0; i + VF ≤ trip; i += VF`) with per-chunk checks-before-stores
(V3) → scalar remainder loop with the original body verbatim (checks,
traps, order). The remainder loop is omitted only when the trip count
is a compile-time constant multiple of VF (provably zero remainder
iterations); a runtime trip count never omits it. SLP emits one packed op per isomorphic tree level, lane stores in
scalar source order. Stores from a trapping chunk are never committed
(V3), which is the only observable-safety requirement: a trap exits
101 before any other task, checkpoint, or effect op can observe a
partial chunk, because V4 forbids all of those inside the body.

## 7. Runtime versioning (`OP-R*`)

- OP-R1 When. Only where a `V` failure is runtime-decidable: V2
  (range disjointness), V7 (index range), and the S1 trip minimum.
  All other `V` failures are static and scalar-fallback immediately.
- OP-R2 Guard form. At the preheader, before any store of the loop:
  a fixed sequence of pure comparisons — base-pointer inequality or
  symbolic range-disjointness `[base, base + len×elem_size)` for each
  load/store pair the static proof could not discharge, plus for each
  accessed container a bounds comparison proving the greatest index
  touched by any main-chunk iteration is `< len(container)`, plus
  `trip ≥ VF` (checked arithmetic; on overflow of any guard
  computation — range end, last index, chunk end — the guard takes
  the scalar branch, never traps: the guard itself must not introduce
  a trap the scalar loop would not have taken).
  Guard evaluation order is ID-sorted (OP-M2); the first failing
  comparison decides. One guard set per loop maximum; nested versioned
  loops each carry their own.
- OP-R3 Shape. `if guard { vector_main; scalar_remainder } else {
  original_loop_verbatim }`. The scalar clone is the pre-vectorization
  body, byte-for-byte at MIR level (same checks, same order). Exactly
  one version executes; no version partially executes before fallback.
  SLP candidates never version.
- OP-R4 Limits. ≤ 4 disjointness pairs and ≤ 8 guard comparisons per
  loop (S3); guard cost charged in S2/S3. Beyond limits ⇒ scalar with
  `"reason":"V2"` and `OP-VER-02`. Versioning is never applied to
  loops whose body contains an FP reduction (V6 already failed) or an
  effect/call (V4 already failed).

## 8. Strict FP contract (`OP-F*`)

Applies at every level, including `-O0` const lowering. There is no
flag, hint, or level that relaxes it; requests are NOVA-O005 (§9).

- OP-F1 No FMA invention/contraction. `a * b + c` stays `mul` then
  `add`. The target may possess an FMA instruction; the compiler MUST
  NOT emit it for a source mul+add pair. An explicit user-written
  fused operation (a stdlib/numeric intrinsic named as such in source)
  is a single source operation and is preserved as-is — that is
  authoring, not invention. SLP/loop packing never fuses either.
- OP-F2 No reassociation (FP or unproven int). FP `+`/`*` tree shape
  is semantic: `(a + b) + c` is not interchangeable with
  `a + (b + c)`, and no
  pass regroups, distributes (`a*(b+c)` ⇸ `a*b + a*c`), or converts a
  fold to a tree / tree to a fold (§2.5). Integer reassociation is
  allowed only with a range proof that every intermediate ordering is
  overflow-free (OP-F5); FP reassociation is allowed never, range
  proofs notwithstanding (NaN payloads and signed zeros make the
  identity false in general).
- OP-F3 Constant folding. Literal-literal FP ops fold only when the
  compile-time evaluation is the correctly-rounded IEEE result for
  `f32`/`f64` (round-to-nearest-even, including subnormal/overflow/
  NaN generation rules of the target format). `f16` has no arithmetic
  to fold (promotion to `f32`, SPEC-0001 Numerics). Folding never
  manufactures an FMA (OP-F1) for a mul+add literal pair.
- OP-F4 Banned identities (non-constant FP operands). None of
  `x+0.0`, `x-0.0`, `x*1.0`, `x*0.0`, `0.0/x`, `x/x→1`, `x-x→0`,
  `0.0-x→-x` as rewrites: each is false for some of
  {NaN payload, ±0, ±∞} under bit-identical semantics. Division by a
  constant is never replaced by multiplication by its reciprocal.
  Integer identities are permitted only where no trap is added or
  removed (`x+0`, `x*1`, `x*0` for pure int `x` are trap-free and
  exact; `x*0` still requires `x`'s own evaluation traps/effects to
  be preserved by DCE rules §2.2 step 4).
- OP-F5 Integer checked arithmetic. Overflow checks are part of the
  op's semantics: reassociation, strength reduction (`x*2→x+x`),
  and LICM/unroll must preserve which intermediate traps. Strength
  reduction is legal only when the replacement's overflow condition
  is identical (same operands, same check). Range proofs use
  checked-interval arithmetic; a proof that cannot exclude overflow
  does not license the rewrite.
- OP-F6 Bit-identical requirement. For every FP operation the emitted
  instruction(s) must produce the identical bit pattern as the scalar
  source operation for all inputs, including NaN payload propagation
  (operand order of packed vs scalar forms must match the scalar
  form's propagation rule) and signed zeros. If the REF-1 packed form
  for an op does not match, V1 fails for that op (scalar fallback) —
  the contract is never weakened to make a candidate vectorizable.
- OP-F7 Opt-report attestation. The report's `fp` object (§9) is
  `{"contract":"strict","fma":"source_only","reassociation":false,
  "reductions":"scalar"}` on every successful build, at every level.
  A build that would need anything else fails with NOVA-O005 before
  codegen, never emitting relaxed code.

## 9. Opt-report (`OP-J*`) and diagnostics (`NOVA-O*`)

### 9.1 Invocation and schema

`nova build -O<0|1|2> --opt-report <path> [--emit-mir <path>] [--inline-budget <n>]`
(spellings provisional). `--inline-budget=<n>` (positive integer)
provisionally overrides only the per-unit growth budget (§2.5) for
that build; it may not exceed 2× the level's per-unit budget (the
§3.3 hard cap), and a non-positive, non-integer, or over-cap value is
NOVA-O004. There is no override for per-callsite/caller/depth budgets
in v1. `--opt-report` is optional; when present the
file is written on success and on NOVA-O006 aborts. Schema (version 1,
closed key set — unknown keys are a report-format error in tests,
§10):

```json
{
  "schema": 1,
  "opt_level": 2,
  "target": "ref1-x86_64-linux",
  "fp": {"contract": "strict", "fma": "source_only",
         "reassociation": false, "reductions": "scalar"},
  "fixpoint_rounds": 2,
  "functions": [
    {"id": "mod::f", "cost_before": 41, "cost_after": 37,
     "inline_growth": 12}
  ],
  "remarks": [
    {"code": "OP-INL-01", "applied": true, "pass": "inline",
     "function": "mod::caller", "site": "mod::caller#bb3.i7",
     "callee": "mod::callee", "cost": 25, "budget_remaining": 1975},
    {"code": "OP-VEC-02", "applied": false, "pass": "loop-vectorize",
     "loop": "mod::f#loop1", "reason": "V6"},
    {"code": "OP-VEC-01", "applied": true, "pass": "loop-vectorize",
     "loop": "mod::f#loop2", "vf": 4},
    {"code": "OP-VER-01", "applied": true, "pass": "versioning",
     "loop": "mod::f#loop2", "guards": 3}
  ],
  "allocations": [
    {"site": "mod::g#alloc2", "domain_before": "ScopeArena",
     "status": "heap", "escape": "escaping"},
    {"site": "mod::g#alloc3", "domain_before": "ScopeArena",
     "status": "nonheap-sra", "escape": "non-escaping"}
  ],
  "summary": {"inlined": 1, "not_inlined": 0, "sra_eliminated": 1,
              "sra_rejected": 0, "vectorized_loops": 1,
              "scalar_loops": 1, "slp_groups": 0,
              "runtime_versioned": 1, "unknown_heap_sites": 0}
}
```

Determinism (OP-0.2): object keys emitted in the schema order shown
above, arrays sorted by their natural keys (functions by id; remarks
by `(function, site, code)`; allocations by site), integers only (no
floats anywhere), UTF-8,
LF line endings, trailing newline, LF-terminated final `}`. Identical
inputs ⇒ identical bytes, to be verified by re-running the (planned) build (§10) — unverified today, no optimizer exists.
`summary.unknown_heap_sites` must equal the allocator audit's count
(0 to pass, allocator `AL-A2`); a nonzero value fails the build via the
allocator gate, with the optimizer report still recording the sites.
Summary counts are derived from the remarks: `inlined`/`not_inlined`
count `OP-INL-01`/`OP-INL-02`, `vectorized_loops` counts `OP-VEC-01`
(versioned loops included), `runtime_versioned` counts `OP-VER-01` as
a subset of those, `scalar_loops` counts `OP-VEC-02`, `slp_groups`
counts `OP-VEC-03`+`OP-VEC-04`, `sra_eliminated`/`sra_rejected` count
`OP-SRA-01`/`OP-SRA-02`.

### 9.2 Remark code registry (closed set)

| Code | Meaning | `applied` |
|---|---|---|
| OP-INL-01 | Inlined at callsite | true |
| OP-INL-02 | Not inlined (field `reason`: `cost`/`barrier-B1..B5`/`indirect`/`recursive-depth`/`budget-caller`/`budget-unit`) | false |
| OP-ESC-01 | Site/parameter classified `escaping` | false (informational) |
| OP-ESC-02 | Site/parameter proven `non-escaping` (or `borrowed`) by the unimplemented analysis | false (informational) |
| OP-SRA-01 | Aggregate scalar-replaced, site → `nonheap` | true |
| OP-SRA-02 | SRA rejected (field `reason`, OP-S3) | false |
| OP-VEC-01 | Loop vectorized (`vf` recorded) | true |
| OP-VEC-02 | Loop kept scalar (field `reason`: first failed `V*`/`S*`) | false |
| OP-VEC-03 | SLP group packed (`vf`, group size recorded) | true |
| OP-VEC-04 | SLP group rejected (field `reason`) | false |
| OP-VER-01 | Runtime versioning emitted (`guards` count) | true |
| OP-VER-02 | Versioning rejected / exceeded (field `reason`) | false |
| OP-FP-01 | Strict-FP blocked a would-be transform at a candidate site (field `reason`: `fma`/`reassociation`/`reduction`/`identity`); emitted only where a pass attempted the transform, never per-op | false |

DCE/DSE/CSE/LICM remarks are not emitted in v1 (they are visible only
as changed `cost_after`); emitting any other code is a report error.
`--opt-remark=<code>` filter (provisional) with an unknown code is
NOVA-O007 (CL-1).

### 9.3 Diagnostics (`NOVA-O*`)

| Code | Meaning | Stage |
|---|---|---|
| NOVA-O001 | Unknown/invalid opt level or flag combination (`-O3`, `-Os`, pass override, repeated contradictory `-O` spellings in one invocation) | CLI/CL-1 |
| NOVA-O002 | Contradictory inline hints on one function (`inline[Always]` + `inline[Never]`) | CL-1 |
| NOVA-O003 | `inline[Always]` function (≥1 callsite) inlined at zero callsites due to hard barrier/hard cap (OP-I1/§3.4) | CL-1 |
| NOVA-O004 | Invalid budget override (non-positive, non-integer, or above the §3.3 hard caps) via CLI | CLI/CL-1 |
| NOVA-O005 | Strict-FP relaxation requested (fast-math flag/spelling, contract/reassociation pragma) — banned in v1 (OP-F) | CL-1 |
| NOVA-O006 | MIR verification failure — internal compiler error, not a user-program verdict (OP-M5) | CL-1 (internal) |
| NOVA-O007 | Unknown opt-remark filter code in `--opt-remark` | CLI/CL-1 |

Verdict rule (SPEC-0001 Gate0: verdict + primary code): illegal
fixtures (§10) name exactly one primary code; emitting a different
primary code, or accepting, fails the fixture. Missed optimizations
are never diagnostics (OP-0.4).

## 10. Tests

### 10.1 Conformance fixtures (`conformance/`)

Legal fixtures pin both runtime output and the opt-report fields shown;
each is run at `-O0`, `-O1`, and `-O2` with identical stdout/exit code
(differential rule, §10.2 T1). Illegal fixtures pin one `NOVA-O*` code.

| File | Level | Pins |
|---|---|---|
| `legal/OPT-legal-01-inline-small.nova` | CL-2 | OP-I: cost-1 getter inlined at `-O1`/`-O2` (`OP-INL-01`), never at `-O0` |
| `legal/OPT-legal-02-inline-budget-boundary.nova` | CL-2/CL-3 | OP-I2/§3.3: callee cost == per-callsite max inlines; cost max+1 does not (`OP-INL-02`, `"reason":"cost"`) |
| `legal/OPT-legal-03-inline-never.nova` | CL-2 | OP-I1/B3: `inline[Never]` callee called, never inlined, at `-O2` too |
| `legal/OPT-legal-04-escape-return.nova` | CL-2 | OP-E1/OP-S3: returned aggregate `escaping`; no SRA; heap site stays in audit |
| `legal/OPT-legal-05-sra-local-struct.nova` | CL-2 | OP-S: local struct → slots, site `nonheap-sra`, field-drop LIFO order preserved in output |
| `legal/OPT-legal-06-vector-disjoint.nova` | CL-2 | OP-V: `Array<i32,N>` loop whose disjointness must be proven by the unimplemented analysis before vectorizing (`OP-VEC-01`, `vf=4`), no versioning |
| `legal/OPT-legal-07-vector-runtime-versioned.nova` | CL-2 | OP-R: overlapping slices of one buffer; guard picks scalar clone when ranges overlap, vector when disjoint; both outputs correct |
| `legal/OPT-legal-08-slp-isomorphic.nova` | CL-2 | OP-V5: isomorphic lane tree packed (`OP-VEC-03`); a non-isomorphic sibling tree in the same fn stays scalar |
| `legal/OPT-legal-09-fp-strict-novec-reduction.nova` | CL-2 | OP-F2/V6: sequential FP sum loop NOT vectorized (`OP-VEC-02`, `"reason":"V6"`), bit-exact result |
| `legal/OPT-legal-10-fp-no-fma.nova` | CL-2 | OP-F1: `a*b+c` with FMA-differing inputs produces mul-then-add bits at all levels |
| `legal/OPT-legal-11-trap-preservation.nova` | CL-2 | §2.5/V3: div0 and checked-overflow traps (exit 101) identical at `-O0`/`-O1`/`-O2`, including inside a vectorized loop's remainder |
| `illegal/OPT-illegal-01-unknown-level.nova` | CL-1 | NOVA-O001 (`-O3` invocation, header comment) |
| `illegal/OPT-illegal-02-inline-contradictory.nova` | CL-1 | NOVA-O002 |
| `illegal/OPT-illegal-03-inline-always-barriered.nova` | CL-1 | NOVA-O003 (`inline[Always]` fn containing `spawn`) |
| `illegal/OPT-illegal-04-fast-math.nova` | CL-1 | NOVA-O005 (relaxation pragma spelling in header) |

One example program: `examples/optimizer-vector-add.nova` (elementwise
`Array<f64,N>`/`Array<i64,N>` loops, disjoint ⇒ vectorized; aliased
slices ⇒ versioned; comments give expected `OP-VEC-*`/`OP-VER-*`
outcomes per level).

### 10.2 Required test suites (beyond fixtures)

- T1 Differential levels. Every legal fixture and the Gate0 legal
  corpus: stdout bytes, exit code (including 101 trap cases with
  output-before-trap), and final heap-audit totals are identical at
  `-O0`/`-O1`/`-O2`. Opt-reports differ only in level/cost/remark
  fields, never in `summary.unknown_heap_sites` (= 0 required).
- T2 Strict FP bit-exactness. Table-driven vectors over
  {NaN payloads (multiple payloads, both operand positions), ±0,
  ±∞, subnormals, max-normal} for `+ - * /` scalar and packed forms:
  results bit-identical to the scalar reference; `a*b+c` cases where
  FMA differs pin OP-F1; `(a+b)+c` vs `a+(b+c)` differing cases pin
  OP-F2 including inside vectorized elementwise loops (lane-local
  shape unchanged).
- T3 Inline boundaries. Costs at exactly budget, budget+1, cumulative
  caller/unit exhaustion mid-order (deterministic first-come by
  OP-M2 order), loop-depth factor 2, `[Always]` over soft budget,
  `[Never]` under `[Always]` caller, SCC recursion depth cap.
- T4 Escape/SRA. Escape via return, heap store, `chan` send, `spawn`
  capture, `Sealed` publication ⇒ no SRA. Non-escaping struct/tuple/
  closed `Array` ⇒ SRA + audit `nonheap`; drop-order side-effect log
  (explicit drop fns at `-O0`) matches `-O2` exactly. Runtime-indexed
  array access ⇒ `OP-SRA-02`.
- T5 Vector predicates. One fixture per `V`/`S` failure reason above
  (alias-static, V3 trap-in-chunk, V4 call-in-body,
  V6 FP reduction, V8 stride-2 gather, V9 distance-1 dependence,
  S1 short trip, S2 tie⇒scalar), asserting `reason` in the report and
  scalar-identical output.
- T6 Versioning. Overlapping-range case executes scalar clone;
  disjoint case executes vector main + remainder; range-end overflow
  in guard computation falls back to scalar without trapping; guard
  comparison count and budget charge appear in `OP-VER-01`.
- T7 Opt-report format. Report parses as JSON; schema keys exactly
  the §9.1 set; every `code` ∈ §9.2 registry; arrays sorted; summary
  counts recomputed from `remarks`/`allocations` match; rebuild is
  byte-identical; no float tokens, timestamps, or absolute paths.
- T8 MIR verifier (internal unit tests). Hand-corrupted MIR dumps
  (use before def, phi arity ≠ predecessors, unbalanced cleanup,
  untagged allocation domain, effect atom ⊄ declared) each rejected
  with NOVA-O006 and the offending IDs; these are compiler tests, not
  user conformance fixtures.

## 11. DLOG proposals raised by this slice (not edited here)

1. Register `NOVA-O001..O007` and the `OP-*` remark codes; confirm the
   errors-vs-remarks split (OP-0.4) against the diagnostic registry.
2. Grammar-home for `inline[Always|Never|Hint]` qualifiers: GRAMMAR v1
   has no attribute/qualifier production before `fn`; spelling here is
   provisional (timers `wcet[...]` precedent), semantics are not.
3. Confirm CLI spellings `-O<level>`, `--opt-report`, `--emit-mir`,
   `--opt-remark`, and whether the opt-report joins the signed
   conformance manifest chain (allocator `AL-A3` precedent) or stays a
   build artifact.
4. Confirm REF-1 vector baseline (128-bit, VF table §6) against the
   target spec; AVX-class widths and any ISA runtime dispatch are
   explicitly out of v1.
5. Confirm `-O1` carries no allocation elimination (escape is
   analysis-only there, §2.2 step 9) — heap-to-stack promotion without
   full SRA was considered and deferred to keep `-O1` predictable.
6. Confirm the `Verified`-WCET exclusion from vectorization (S5)
   against timers `TC-V3/V4` evidence requirements.

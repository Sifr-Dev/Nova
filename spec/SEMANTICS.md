# Nova Core Operational Semantics — Small-Step (v1)

Status: semantics section for SPEC-0001 synthesis. This file defines the
small-step operational semantics of the **core subset** (§0) only. It
restates no values divergently from `SPEC-0001.md` and `GRAMMAR.md`;
where older slices conflict with those two, GRAMMAR/SPEC-0001 win
(angle generics, `Suspend` not `async`, Model B `scope`/`spawn`/`join`).
Normative neighbours cited: `scope-cleanup.md` (`SC-*`, unified LIFO
stack — semantics adopted, its provisional `E-SCOPE-*` codes NOT
adopted; diagnostic codes here are the canonical `DIAGNOSTICS.md`
codes), `race.md` (`RC-*`, channel/select/WFG semantics), `timers.md`
(`TC-C*`, cancellation precedence — timers/watchdog constructs
themselves are outside the core subset), `text.md`/`indexed.md`
(boundaries), `flow.md` (`Option` only as noted). Local IDs `SM-*`.

No implementation code is specified here. Scheduler, drop glue, and
primitive step functions are mathematical functions over
configurations.

## 0. Core subset and exclusions

Included (GRAMMAR productions named):

| Area | Included forms |
|---|---|
| Values/exprs | literals (§2.3), paths/places, tuples, list literals, struct literals, closures, calls, method calls, field/index/slice, interpolation holes, `?` postfix (§5) |
| Control | blocks, `let`, assignment, `if`/`while`/`for`, `match`+`when` (§5.1), `return`, `break`, `continue`, `defer` expr/block (§4) |
| Errors | `Result<T,E>`, `Ok`/`Err`, postfix `?`, `fail e;` (§5, §8) |
| Cleanup | unified LIFO drop+`defer` stack, sealing (`SC-L/R/LP/U/X`) |
| Concurrency | `scope{}`/`spawn{}`/`Handle<T>.join()`, bounded `Chan<T>`, `select{}`, `shield{}` (§6); cooperative cancellation; WFG deadlock abort (`RC-WFG`) |
| Numerics | checked integer ops, strict-IEEE float ops, traps exit 101 (§5, SPEC-0001 Numerics) |

Excluded (semantics reserved to their slices; §10 classifies their
boundary cases): traits/generics/monomorphisation details, `comptime`
execution (fuel-bounded, §10), actors, `Mutex`/guards, `par_*`,
timers/timeout/watchdog/WCET constructs, allocators beyond
drop-exactly-once, indexed types beyond plain indexing/slicing,
FFI/raw pointers (none in v1). `nursery{}` is **excluded**: it has no
GRAMMAR production (`scope-cleanup.md` SC-J0 is a DLOG proposal);
if ratified as an alias it inherits `scope` rules verbatim.

**Precondition.** The step relation is defined on configurations
reachable from a checker-accepted (CL-0+CL-1 clean, incl. effects
inferred ⊆ declared) closed program. Ill-formed programs have **no**
semantics (§10, class ILL): they are compile errors, not stuck
configurations of this semantics.

## 1. Principles (`SM-0*`)

- SM-0.1 Determinism is a conjecture/sketch to keep, not a hope (§9, REVIEW P-14): every
  rule below is a function — primitive ops (§4), scheduler (§7.1),
  scope-join selection (§7.3), `select` cursor (§7.5), cleanup pops
  (§5), WFG victim (§7.6) are all total deterministic functions of
  the configuration (partial only where §4 says *trap*, which is
  itself one deterministic transition).
- SM-0.2 No undefined behaviour in the core subset. Every dynamic
  partiality is exactly one of: **trap 101** (§4, §8), **ordinary
  `Err` value** (`Cancelled`/`DeadlockError`, §6–§7), **block**
  (§7), or **diverge**. There is no "unspecified result" outcome
  for well-typed core programs (the only unspecified zone is
  contract violation invisible to the checker, §10 last rows).
- SM-0.3 Observable order is semantic: evaluation order (§3), FIFO
  channel admission (§7.4), spawn-order error selection (§7.3),
  LIFO cleanup (§5), and trap/cleanup interleaving (§8) MUST NOT be
  reordered, elided, reassociated (floats: no FMA invention,
  SPEC-0001 Numerics), or speculated past a trap/effect by an
  optimizer (SC-P7).
- SM-0.4 Effects are static. A step never consults a declared effect
  set; missing atoms are CL-1 errors (`NOVA-EFFECT005..007` etc.)
  and such programs never reach this semantics. Runtime charging
  (`ThreadSpawn`, `Suspend`, `sync`) is recorded only as audit
  metadata on the corresponding transition.

## 2. Abstract syntax, values, places (`SM-V*`)

Terms are GRAMMAR terms modulo spans and type ascriptions (types are
checker facts, erased here except that every integer/float value
carries its static width/type tag for §4 range checks). Core terms
`e`, statements `s`, blocks `B ::= { s* [e] }`, patterns `p`
(GRAMMAR §4–§6) are used as-is. Two syntactic categories matter
dynamically:

- **places** `π` (rvalue/lvalue positions, GRAMMAR §4 `place`):
  `ℓ` (binding root), `π.f` (field), `π[i]` (element),
  `*r` (deref of a reference value). Index subexpressions inside a
  place are ordinary exprs, evaluated per §3/§5 before addressing.
- **checkpoint ops** (§7): `send(ch, v)`, `recv(ch)`, `handle.join()`,
  `select{…}`, `sleep`-family (excluded constructs; the checkpoint
  class is closed, GRAMMAR §6), and scope exit itself.

### SM-V1 Values

```
v ::= ()                      Unit
    | true | false            Bool
    | n : τi                  integer, τi ∈ {i8..i128,u8..u128}, in range
    | f : τf                  IEEE bits, τf ∈ {f16(storage),f32,f64}
    | c                       char (one Unicode scalar)
    | s                       str/String: valid-UTF-8 byte sequence
    | b                       Bytes: byte sequence
    | (v1,…,vk)               tuple        | [v1,…,vk]   list
    | .Ctor(v1,…,vk)          enum value   | Ctor{fi=vi} struct value
    | Ok(v) | Err(v)          Result (ordinary enum values)
    | .Some(v) | .None        Option (flow.md; ? does NOT apply)
    | ⟨λ(ps, body), κenv⟩     closure: κenv maps captured names to
                              place ids (shared/mut borrow) or to
                              owned values (move captures, source
                              disarmed at capture, SM-V3)
    | &⟨π, sh⟩ | &mut⟨π, mut⟩ reference (region erased, no lifetimes)
    | chan c                  channel handle (identity c)
    | h                       Handle identity (linear, scope-bound)
    | ⊥moved                  moved-from subtree marker (never a value
                              a well-typed read can obtain, SM-V3)
```

Float values are bit patterns. Core float ops (§4) are specified on
classes (finite, ±0, ±∞, NaN); NaN sign/payload of a *produced* NaN
is unobservable in the core subset (no float-to-bits op, no
payload-sensitive pattern — float patterns do not exist,
GRAMMAR §5.1) and is quotiented away in §9. `+0.0 == -0.0` is
`true`; every comparison with NaN is `false` (FL-FLT).

### SM-V2 Store

`σ : ℓ ⇀ v` maps place-root locations to value trees (subtrees
addressed by `π`). Fresh `ℓ` come from a global counter in Σ (§7.1),
allocated in step order — ids are unobservable (no address
arithmetic, no FFI), so configurations are read up to α-renaming of
ℓ/c/h/task ids.

### SM-V3 Move/copy/borrow (dynamic shadow of static rules)

Static move/borrow legality is the checker's (SPEC-0001 Ownership;
`NOVA-BORROW001..006`). Dynamically, for well-typed terms:

- Reading a `Copy` place (`τ` ∈ ints, floats, Bool, char, Unit, `&T`)
  copies the subtree; source unchanged.
- Reading a non-`Copy` place in value position **moves** it: the
  subtree is transferred and the source path becomes `⊥moved`.
  A second read is statically impossible (BORROW001); if a forged
  configuration reads `⊥moved` the config is ILL (§10), not a trap.
- `&π`/`&mut π` produces a reference to the *same path* π; no copy,
  no move. Deref reads/writes go through π. Region inference only
  ever restricts which π a reference may denote when (checker);
  the step relation does not re-check regions.
- Assignment to a moved-from `let mut` place reinitialises that
  path (the path's drop entry, if any, is the one popped at the
  assignment-commit point, SM-R5 — never a fresh entry).

### SM-V4 Aggregates

Tuple/list/struct/enum values are trees (SM-V2). Field/element
subtrees are places `π.f`/`π[i]`. A field moved out leaves
`⊥moved` at that path; the remaining fields drop with the aggregate
(SC-L1). Drop glue (§5) traverses a value's components in reverse
declaration order (fields), reverse index order (tuple/list
elements) — the LIFO-consistent order, fixed here for determinism.

## 3. Configurations and evaluation order (`SM-E*`)

### SM-E1 Configurations

A **task** `A` (one logical activation thread, incl. the host task
and each spawned child) is

```
A = ⟨ id, spawnSeq, Ξ, Λ, ρ, κ, shieldN, latch, trapMode, status ⟩
```

- `Ξ` — control stack (continuation frames, §3.3) of the task's
  currently evaluating term, innermost frame on top.
- `Λ` — cleanup stack (§5): entries
  `Drop(π)` / `Defer(e, ρcap)` interleaved with marks
  `BlockM | StmtM | LoopM | ScopeM | ShieldM | FnM | TaskM`.
- `ρ : name ⇀ ℓ` — current lexical environment (name → place root;
  shadowing creates a *fresh* ℓ, SM-R2; `ρcap` snapshots in Defer
  entries bind names to place *identities*, SC-L2, immune to later
  shadowing).
- `κ` — select cursors for this task: `siteId ⇀ ℕ` (SM-R9).
- `shieldN : ℕ` — nested `shield{}` depth in *this* task.
- `latch : Bool` — cancellation latched for this task (TC-C3;
  sticky, cleared only by task end).
- `trapMode : Normal | Trap(site)` — SC-U state machine (§8).
- `status` — `Ready(stamp) | Blocked(desc) | JoinWait(scope) |
  Done(outcome)` (§7.1).

A **global configuration** is
`Σ = ⟨ tasks, σ, χ, scopes, Σsel-independent counters, Ω ⟩`
where `χ : chanId ⇀ ChanState` (§7.4), `scopes : scopeId ⇀ ScopeState`
(§7.3), counters allocate ℓ/chan/task/handle/scope ids and
`spawnSeq`/`stamp` (§7.1) deterministically, and `Ω` is the
environment oracle (sequence of effect results / timer wakeups;
empty for pure-core programs; §9). A **task step** is
`(Σ, A) → (Σ', A')`; a **global step** additionally includes the
scheduler choice, scope-protocol steps, and oracle steps (§7.1).

### SM-E2 Evaluation order (normative)

Within a task, evaluation is **left-to-right, depth-first**, exactly
the term's syntactic order:

| Construct | Order |
|---|---|
| statement sequence; block tail | in order; tail last |
| call `f(a1…an)` / method `r.m(args)` | callee expr (`r` incl. receiver place-address subexprs), then arguments in **source order** (labels never reorder, GRAMMAR §5), then param places created/moved left-to-right, then body |
| binary op `a ⊕ b` | `a`, then `b`, then δ⊕ (§4) |
| `a && b` / `a \|\| b` | `a`; `b` iff not short-circuited; result is the deciding Bool (operands are Bool-typed, checker) |
| unary `-a`, `!a`, `&a` | `a`, then δ |
| tuple/list/struct literal; field inits | components/fields in source order; value materialises after the last |
| string interpolation holes | segments/holes left-to-right (TX-INTERP) |
| index/slice `a[i]`, `a[lo..hi]` | base place/value, then index expr(s) L-to-R, then bounds δ (§4) |
| assignment `π = e` (+/−=… family) | place-address subexprs L-to-R, then `e`, then commit: drop old subtree, move-in (SM-R5; note SC-L3's "RHS first" is relative to the *commit/drop*, place addressing precedes it) |
| `let p = e;` | `e` first — with any shadowed `p` still denoting the *previous* place (SC-SH2) — then pattern binding L-to-R |
| `if`/`while` | condition, then chosen body; `while` re-evaluates per iteration |
| `for p in e {B}` | `e` once (iterable temp lives across iterations, SC-L1), then per iteration: step, bind `p`, body |
| `match e {arms}` | `e` once; arms top-to-bottom: pattern test (pure, SM-R7), bindings L-to-R in pattern-traversal order, guard `when` (only on test success); first arm with test+guard true commits; guards/arms after it never evaluate |
| `return e` / `fail e` / postfix `e?` | `e` (for `fail`/`?`: payload), then conversion δFrom if any, then sealing, then unwind (§5–§6) |
| `defer e;` / `defer {B}` | **nothing evaluates** at the `defer` statement; body evaluates at pop time with captured place identities (SM-R4) |
| `chan` ops, `join`, `select` arms | per §7 (descriptor operands L-to-R at op entry, before any block/commit test) |

An optimizer MUST preserve SM-E2 observably: no reordering across
side effects/traps, no float reassociation/FMA (SM-0.3).

### SM-E3 Evaluation contexts and decomposition

Expression evaluation is presented with contexts `E[·]` (hole is the
next subterm to evaluate, per SM-E2):

```
E ::= □ | E ⊕ e | v ⊕ E | (E, e*) | (v*, E, e*) | [E, e*] | [v*, E, e*]
    | Ctor(E, e*) | Ctor{v*, f:(E=e), …} | f(E, e*) args… | v(E, e*)
    | E.f | E[i] | v[E] | E[lo..hi] | v[E..hi] | v[lo..E]
    | !E | -E | &π[E]… | "…{E}…" holes | E?  (postfix, SM-R6)
    | if E {B} else {B'} | while E {B} | match E {arms}
    | let p = E; ss | π[E]… = e | π = E | return E | fail E
    | E; ss  (statement continuation, inside the current block frame)
    | { ss* E }  (block-as-expression: hole in tail position)
    | scope{E} | spawn{E} | shield{E} | select-arms[E]…   (§7)
```

**Decomposition lemma (determinism workhorse).** For any
well-typed non-value term `e` in a task, exactly one holds:
(i) `e = E[r]` for a unique context `E` and redex `r` from the
rule table §3.4 (the SM-E2-leftmost innermost), (ii) `e` is a
checkpoint op whose descriptor is fully evaluated and which must
block/commit per §7, or (iii) `e` is an abrupt form
(`return`/`fail`/`break`/`continue`/`e?`-on-`Err`/trap) whose
payload is a value, handled by the unwind rules (§5–§6). Rules
§3.4 are ordered so redexes never overlap; trap δ (§4) is checked
**before** any commit in the same redex (a trapping op commits
nothing: no store write, no queue change, no cursor advance).

### SM-E4 Representative local rules

Notation: `⟨e, σ, A⟩ → ⟨e', σ', A'⟩` for one task (σ global);
`[...]` in a rule denotes the `E[·]` frame being pushed/popped.
Only rules the later sections rely on are spelled out; the rest are
the standard congruence closure of SM-E2/EC-0 with δ from §4.

- EC-0 (congruence). If `⟨r,σ,A⟩ → ⟨r',σ',A'⟩` then
  `⟨E[r],σ,A⟩ → ⟨E[r'],σ',A'⟩`, frames/Λ unchanged except as the
  redex rule states. Abrupt-completion propagation is NOT EC-0;
  it is §5/SM-R8 (it must pop Λ).
- EC-1 (lit/path). Literal → itself. Path `x` → read π=ρ(x) per
  SM-V3 (copy or move; move sets π:=⊥moved). `&π`, `&mut π` →
  reference value (no σ change). Field/index places resolve to
  paths in σ-tree; value-position reads per SM-V3, address-position
  reads keep the path symbolic for SM-R5.
- EC-2 (binop/logic). `v1 ⊕ v2 → δ⊕(v1,v2)`; `δ⊕` is a partial
  function: `Some(v)` value step, or `Trap(site)` §4 — never both,
  never neither (totality of the *classification*). `&&`: LHS
  `false` → `false` (RHS unevaluated); `true` → evaluate RHS.
  `||` dual. Unary `δ-`, `δ!` likewise (`-INT_MIN : τi` traps).
- EC-3 (call). `f(v1…vn)` with `f=⟨λ(ps,body),κ⟩` or a named fn:
  push `FnM` mark + return frame on Ξ; create param places for
  `ps` left-to-right (move `vi` in, source temp disarmed),
  registering `Drop` entries in that order (popped in reverse,
  SC-L1); bind receiver (`self` by-value → entry; `&self`/`&mut
  self` → reference param, no entry). Evaluate body =
  block (SM-R2 frame). On body completion §5 SM-R1 seals the
  result and pops to `FnM`, delivering the value to Ξ's caller
  frame. A call whose callee/args trap/fail never creates param
  places for the unfinished prefix (SC-L1: no entry for an
  unfinished binding); already-materialised argument temps pop
  with the unwind (SM-R8).
- EC-4 (closure creation). `|ps| body` → closure value capturing
  per the checker-resolved κenv (SM-V1); evaluates no body, moves
  only move-captured places (disarm at creation, in capture order
  = first-use/pattern order fixed statically).
- EC-5 (aggregate). Components eval L-to-R (SM-E2); the aggregate
  value materialises as a fresh temp loc with a `Drop` entry
  pushed **at materialisation**, above the current `StmtM`.
  Moved into an assignable destination, the temp entry is disarmed
  and the destination's own entry owns the value (SM-R5).

## 4. Primitive operations and traps 101 (`SM-T*`)

Trap = the ONLY runtime-abort outcome. A trap transition sets the
task's `trapMode := Trap(site)` (site = static op site + task id,
audit only), discards the current Ξ down to the task root, and
switches the task to the §8 unwind; the trapping redex commits
nothing (SM-E3). Exit code on process trap completion is **101**
(SPEC-0001 Numerics; GRAMMAR §5). Traps are never returned as
`Err`, never caught, never converted by `join`/scope/`?` (SC-U3,
SC-P6). `shield{}` never suppresses a trap (GRAMMAR §6).

Partial primitives δ (single result or `Trap`; checker already
guaranteed operand *types* compatible, else `NOVA-OP001`):

| δ | Defined (`Some`) iff | `Trap(site)` iff |
|---|---|---|
| `δ+(a,b)`, `δ-(a,b)`, `δ*(a,b)` (`τi`) | exact result in `τi` range | overflow — **never wraps** (explicit `wrapping_/checked_/saturating_` stdlib forms are total and outside core δ) |
| `δ-(a)` unary | `a ≠ MIN(τi)` | `a = MIN(τi)` |
| `δ/(a,b)`, `δ%(a,b)` | `b ≠ 0` and quotient representable (truncating division; `%` follows quotient, so `MIN/-1` traps on both) | `b = 0` or `a/b` overflows |
| `δ<<(a,s)`, `δ>>(a,s)` | `0 ≤ s < width(τi(a))`; logical/arithmetic per signedness; result in width | bad shift — dynamic form traps; **constant** bad shift is CL-0 `NOVA-OP004`, never reaches δ |
| `δ& δ\| δ^` (ints/Bool) | always | — (total) |
| `δcmp` (`== != < <= > >=`) | always on typed operands; ints total order; floats IEEE (NaN ⇒ all `false` except `!=`; `+0==-0`); `str` byte-lexicographic; equality structural on aggregates/`Result`/`Option` | — (total) |
| `δfop` (`+ - * / %` floats) | always, strict IEEE-754 double-single rules: `x/0.0 → ±∞`, `0.0/0.0 → NaN`, no trap, no FMA, no reassociation. `f16` operands promote to `f32` for arithmetic (storage-only, SPEC Numerics); arithmetic *on* `f16` places is `NOVA-NUM004` (compile) | never |
| `δidx(a, i)` index read/write | `0 ≤ i < len(a)` (elements; tensor row-major flat index per IX-OPS) | OOB — dynamic traps; constant provably-OOB on closed index is CL-0 (`NOVA-I009`), never reaches δ |
| `δslice(a, lo, hi)` | `0 ≤ lo ≤ hi ≤ len`, and for text every bound on a scalar boundary; empty `lo=hi` on boundary ok | bounds/order violation or mid-scalar (text) — dynamic traps; constant statically-bad is CL-0 (`NOVA-TEXT002`) |
| `δlen(a)` | always (O(1) stored length) | — |
| `δunwrap(.Some v)` | `v` | `.None` **unreachable** in well-typed programs (FT002 static); the defensive runtime step on a forged `.None` is `Trap` (panic atom was charged conservatively, FL-OPT) — classified ILL-adjacent, §10 |
| `δunreach` (`panic`-effect `unreachable`) | — | always `Trap` |

Literal range is static: out-of-range literal is CL-0
(`NOVA-NUM001/002`), it is not a δ case. `str[i]` is ill-typed
(`NOVA-TEXT001`), not a trap. Non-δ total ops: `chars` iteration
order (scalar order), byte-len `len(str)` = byte count, string
`==`/ordering by bytes (TX-LEN/SLICE).

Trap precedence *within a redex*: operand evaluation (which may
itself trap/fail/block, in SM-E2 order) strictly precedes δ;
δ-trap strictly precedes commit. Two traps "at once" cannot
occur in one task step; cross-task, the scheduler serialises
(§7.1) so exactly one trap linearises first (§8).

## 5. Blocks, LIFO cleanup, sealing (`SM-R*`)

### SM-R1 Frames, registration, sealing

- Every block (fn/task body, bare block, `if`/`while`/`for` body,
  match arm, `scope`/`shield`/`spawn` body, closure body, defer
  body as a sub-frame) pushes a `BlockM` mark on Λ at entry.
  **Registration (SC-L1):** entries push at materialisation, never
  before completion of the initializer/binding: by-value params
  L-to-R at fn entry; `let`/pattern bindings on placement
  (pattern traversal L-to-R); scrutinee/aggregate remainders at
  arm/iteration entry **before** bindings (bindings drop first);
  temps at materialisation; `for` iterable temp once before the
  first iteration; `Copy`/borrow/`Unit` bindings: no entry.
- **Sealing (SC-R1):** at every value exit the exit value is fully
  evaluated innermost, then moved into the destination slot
  (origin places/temps disarmed — for path tails this is already
  the SM-V3 move). Only then do Λ entries of exiting frames pop.
  Cleanup can neither observe, mutate, nor drop the sealed value.
  The slot is consumer-owned (SC-R4); the consumer registers it
  as its own temp/binding (exactly one eventual drop, SC-P3).
  Sealing also applies to error exits (SC-R5: `fail`/`?` payload
  seals before unwinding; defers during that unwind cannot read
  it). An exit value borrowing a place an exiting frame will drop
  is statically rejected (`E-SCOPE-004` in scope-cleanup numbering;
  borrow-escape family `NOVA-BORROW004`).
- **Pop discipline (SC-L4):** one entry at a time, strict Λ LIFO
  across the whole activation (drops and defers interleaved by
  registration, never grouped). An entry is **removed before it
  runs** (pop-then-run): a trap inside it never re-runs it.
  Moved-from/sealed places pop as no-ops. `Drop(π)` running means:
  run drop glue δdrop(σ(π)) as a sub-computation whose own frames
  sit above the popped frame (its locals push/pop a sub-frame;
  it may call fns, spawn its own nested `scope{}`), then continue
  popping. Field traversal reverse per SM-V4.

### SM-R2 Blocks, statements, temporaries, shadowing

- Block step: push `BlockM`; execute statements in order, each
  simple statement under a fresh `StmtM` mark (statement temps,
  SC-L3). After a simple statement's value is consumed (committed
  to its destination), pop entries down to its `StmtM` (temps
  LIFO) before the next statement. Tail expression (if present)
  evaluates last, seals (SM-R1) into the block-as-expression slot,
  pops the block frame, delivers value to Ξ.
- `let p = e;`: evaluate `e` under current ρ (shadowed name =
  previous place, SC-SH2; `let x = x` with no prior `x` is
  ill-formed), then bind pattern (SM-R7 binding phase): fresh ℓ
  per binding, σ:= component, push `Drop` for non-`Copy`, ρ
  updated (shadow: old ℓ stays on Λ below, drops at its LIFO
  point, NOT at the shadowing statement, SC-SH1).
- Assignment commit (SC-L3): after place-address + RHS steps
  (SM-E2), (1) execute drop glue for the old subtree at π
  **at the commit point** (its `Drop` entry is disarmed by this
  execution — one drop, at commit, not at frame pop), (2) write
  new subtree at π. If RHS traps/fails/blocks-then-cancels, π is
  unchanged and its entry remains for the unwind. Assignment
  never shadows (SC-SH3) and never creates an entry.
- Evaluation of a block-headed statement (`if`/`scope`/…) pops its
  own frames on completion; a simple statement containing blocks
  (`let h = spawn {…};`) still ends at its `;`/StmtM pop.

### SM-R3 Loops

- `while c {B}`: evaluate `c` (cond temps pop after each
  evaluation, before body); `true` → push fresh iteration frame
  (new `BlockM`+`LoopM`) and run `B`; `false` → loop value `()`.
  Per iteration entries (locals, pattern binds, temps, defers)
  pop LIFO at iteration end, before re-evaluating `c` (SC-LP1/4).
  Stack depth is iteration-count independent.
- `for p in e {B}`: `e` evaluates once into iterable temp ℓit
  (entry below all iteration frames, SC-LP2). Each iteration:
  element temp materialises, pattern binds (element entry pushed
  **before** body entries ⇒ element/remainder drops last in the
  iteration), body frame runs; iteration-end pop as above;
  step iterator in index order.
- `break`: seal nothing; pop iteration frame entries LIFO, then
  exit loop (for-`for`: ℓit drops after the final iteration
  frame, SC-LP5); loop statement/expr completes `()`. `continue`:
  pop iteration frame, step/re-evaluate. `return`/`fail`/`?`/trap/
  cancel-propagation inside a body unwinds iteration frame first,
  then enclosing frames (SC-LP6, SM-R8).

### SM-R4 `defer`

`defer e;` / `defer {B}`: push `Defer(e|B, ρcap)` where ρcap =
current ρ restricted to names the body references — mapping to
place identities (ℓ), NOT values (SC-L2; Go-style immediate arg
evaluation is rejected: `defer f(x);` evaluates neither `f` nor
`x` at registration). Nothing else happens at the statement.
At pop: remove entry, evaluate body as inline sub-frame under
ρcap (its own locals sub-frame above; effects charged to the
enclosing fn, SC-L5). The body MUST NOT exit the enclosing
activation (`return`/`fail`/`break`/`continue`/`?`-out is
ill-formed, SC-P5). A trap inside defers follows §8; ordinary
`Err` produced inside cleanup never replaces the primary outcome
already selected (SC-X5/TC-C5). Captured-place discipline between
registration and pop (no move/move-assign/incompatible `&mut`
elsewhere) is static (SC-L2); a move *by* the defer body disarms
the place's drop entry when (and only when) the defer runs.

### SM-R5/SM-R6 Result: `?` and `fail`

Enclosing error type `Efn` = the declared error type of the
innermost enclosing `Result<_,Efn>` fn (or task, SM-R6b). Direct
`From<E1> for E2` conversion function `φ` is fixed statically
(direct only, no transitive closure; missing/transitive =
`NOVA-ERROR004/005`, compile). `φ` is an ordinary function step
sequence and may itself trap/diverge/block like any call.

- SM-R6a (`e?`): evaluate `e`. `Ok(v)` → continue with `v` (the
  `Ok` wrapper temp drops at its statement pop). `Err(e1)` →
  step `φ(e1) → e2` (or trap if φ traps), seal `Err(e2)` into the
  fn result slot, then unwind exactly as `fail` (SM-R6b) with
  payload `e2`. `?` on non-`Result` is ill-formed.
- SM-R6b (`fail e;`, `fail e` arm): evaluate `e`, seal
  `Err(e)` (payload type must be `Efn`, else `NOVA-ERROR007`;
  outside a `Result` context `NOVA-ERROR006`), unwind to the
  innermost `FnM`/`TaskM` boundary (crossing `ScopeM`s per §7.3,
  `ShieldM`/`LoopM`/`BlockM` by popping, SM-R8). In a task,
  `fail`/`?` targets the **task** outcome (Failed, §7.2) — never
  the enclosing fn directly; control crossing a task boundary
  (`return`/`break`/`continue` inside `spawn{}` targeting the
  parent) is ill-formed (SC-J5).
- Must-use is static (`NOVA-ERROR001..003`): an unused `Result`
  never reaches these rules. `?` does not apply to `Option`.

### SM-R7 `match`

Evaluate scrutinee → temp ℓscr; push remainder `Drop(ℓscr)`
(SC-L1) at arm entry, before bindings. For each arm in order:
**test phase** is pure (discriminant/literal equality/structure;
float patterns don't exist; `@` records ℓscr-rooted path, binds
nothing yet), alternatives L-to-R. On test success: **bind
phase** moves/borrows per pattern mode (`&`/`inout`/`move`,
GRAMMAR §5.1) L-to-R, pushing Drops; a moved component disarms
its path in ℓscr. Then guard `when g`: evaluate g (temps pop at
arm-statement StmtM); `false` → pop this arm's binding entries
LIFO (scrutinee remainder entry stays positioned below, popped
at arm/commit end), restore nothing else (test phase moved
nothing — binding only happened on the success path being
abandoned; components moved into discarded bindings drop with
those entries), try next arm. `true` (or no guard) → commit arm:
evaluate arm-result (`fail e` arm = SM-R6b; block arm = its own
frame; expr arm = value), seal result per SM-R1 (arm bindings
move into it if so used), pop arm entries (scrutinee remainder
last within the arm frame), deliver. No arm matches:
unreachable in well-typed programs (exhaustiveness is static,
`NOVA-TYPE011`; §10).

### SM-R8 Abrupt completion and unwinding (structured exits)

Completion values propagating through Ξ/Λ:

```
ω ::= Val(v) | Ret(v) | FailErr(e) | Brk | Cont
    | Trap(site)              -- §8, sticky, see below
```

`Val` is delivered frame-by-frame normally. Any other ω is
**abrupt**: discard Ξ frames *without* evaluating their remaining
terms (no commit), and pop Λ entries one at a time (SM-R1 pop
discipline; each popped `Defer`/`Drop` runs to completion as a
sub-computation — its own internal `Val` is discarded, it cannot
change ω, SC-P5) until the nearest handler mark:

- `Brk`/`Cont` → nearest `LoopM` (SM-R3). Crossing a `ScopeM`
  first (§7.3 join, then continue). Crossing a defer-pop in
  progress: impossible, defers cannot harbour `Brk` targeting
  outside (ill-formed if attempted).
- `Ret(v)`/`FailErr(e)` → nearest `FnM` (deliver: `Ret(v)` where
  fn return type is `Result` delivers `v` *as the return value* —
  returning `Err(e2)` is a normal `Val` at the fn boundary, not
  an unwind in the caller; `FailErr` likewise delivers
  `Err(e)` as the fn's return value). For tasks: deliver to the
  task-outcome slot (§7.2). A `Ret` already sealed before any
  pop (SM-R1) is immune to cleanup.
- `Trap(site)` → every mark in the task (§8); `ScopeM`s are
  intercepted by the join protocol before frames below them pop
  (children quiesce first); `FnM`/`TaskM` do not stop it.

Values delivered to a caller resume the caller's Ξ frame with
`Val` (EC-3). A `FailErr` delivered at a fn boundary whose return
type is **not** `Result` cannot occur well-typed (R6b static
check). Handler search is a function of (ω, Λ) — topmost matching
mark — hence deterministic.

## 6. Cancellation delivery (values, not unwinds) (`SM-X*`)

- SM-X1 Cancellation is a latched **request** per task
  (`latch`, set by scope protocol §7.3, timeout-family excluded
  constructs, or watchdog — the latter two outside core; TC-C2).
  Delivery happens **only at checkpoints**: `join`, chan
  `send`/`recv`, `select`, `sleep`-family, scope exit
  (GRAMMAR §6 closed set). Pure computation never observes it.
- SM-X2 At a checkpoint, linearisation order is fixed: (1) if the
  op is already satisfiable (ready arm/message/free slot/finished
  child, §7 rules) it **commits** — completion processed first
  wins, cancellation is not delivered for that op; (2) else if
  `latch ∧ shieldN = 0 ∧ trapMode = Normal`, the op returns
  `Err(.Cancelled)` **as an ordinary value** (recv/send/select-
  Result/join-Result forms, §7.2 flattening) committing nothing
  (no dequeue/enqueue/no handle consumption beyond the op's own
  step); the task's Ξ/Λ are untouched until the program itself
  propagates the `Err` (`?`/`fail`/branch → SM-R8). Exactly one
  outcome per op, linearised by the scheduler's serialisation of
  Σ steps (TC-C2). (3) else block per §7.
  Latch is sticky: once set, rule (2) fires at every later
  checkpoint (subject to the same ready-first order), until the
  task ends (TC-C3). A task that never reaches a checkpoint is
  never cooperatively cancelled (diverges or runs to completion).
- SM-X3 `shield{}`: entering pushes `ShieldM`, `shieldN++`;
  leaving (any path, incl. abrupt/trap pops) `shieldN--`. Inside,
  checkpoints commit/block normally; delivery is suspended but
  the latch persists; delivery resumes at the first checkpoint
  after exit (SM-X2 rule 2 with `shieldN` now 0). `shield` does
  not suppress traps, `fail`/`?` propagation, or deadlock abort
  (§7.6). Blocking attempts during a *deadlock-abort unwind*
  return `Err(.Cycle)` immediately instead of blocking (RC-GC7,
  §7.6) — a distinct step, not SM-X2.
- SM-X4 During a `Trap` unwind, cancellation delivery is
  suppressed for the rest of the unwind (as if shielded, SC-U1);
  a pending latch never replaces/masks the trap (TC-C5).

## 7. Concurrency: scheduler, spawn/join/scope, chan, select (`SM-C*`)

Model B throughout (SPEC-0001 Async/Concurrency; GRAMMAR §6):
no `async`/`await`/`Task`/`Future`; only `spawn{}` inside
`scope{}`, scope-bound `Handle<T>`, bounded `Chan<T>` (capacity
`N>0` comptime const, `chan<T>(capacity: N)`), fair `select`,
`shield{}`. Effect charges (`ThreadSpawn` on spawn; `sync`+
`Suspend` on suspending join/send/recv/select) are audit metadata
on the transitions below (SM-0.4).

### SM-C1 Scheduler (deterministic single worker)

The ready tasks are totally ordered by `(stamp, spawnSeq)`:
`stamp` = global counter value when the task became ready
(initial host task stamp 0; spawn/wake stamps assigned at that
transition, increasing). One global step:

1. **Oracle step** (only if Ω's next event is due before any task
   step — harness-fixed fake-clock/external schedule, TC-0.3):
   deliver the event (timer wakeup / effect result) to its
   registered waiter (waiter becomes ready, new stamp), or record
   an effect result for the head task's pending effect op.
2. Else if ready ≠ ∅: let A = head task. Execute exactly one
   task micro-step of A (EC/SM rules). Retain-head discipline:
   A's stamp is unchanged while it stays ready, so A runs until
   it blocks/finishes/joins-waits — cooperative run-to-checkpoint
   (a task in pure computation is never preempted). If the step
   spawns/wakes tasks, they append with fresh larger stamps.
3. Else if blocked ≠ ∅ and no oracle wakeup pending: WFG step
   (§7.6) or, if Σ is quiescent-terminal, halt (outcome §9).
4. Scope-protocol steps (§7.3) are *global* steps taken atomically
   inside the triggering task step (host exit / child finish /
   explicit join), never interleaved inside another task's step.

`spawnSeq`: root task 0; each `spawn` takes the next counter value
at its linearisation (the spawn step). Unique, increasing, gives
the WFG victim order (§7.6) and spawn-order lists (§7.3).

### SM-C2 `spawn` and task outcomes

`spawn { B }` as an expr (only inside a `scope{}` activation —
lexically, GRAMMAR §8 / `NOVA-SYNC001`; the dynamic enclosing
scope is the topmost `ScopeM` in the *current task's* Λ belonging
to the same task activation chain): step sequence, in order:
(1) evaluate captures per checker κenv (move-captures disarm
sources in the parent, EC-4 style); (2) allocate task id +
`spawnSeq`, handle id h; (3) create child task (status Ready,
fresh stamp) with its own Λ seeded `TaskM`, ρ = captures + Efn
of the spawn block's expected type T; (4) append h to the scope's
handle list **in spawn order**; (5) deliver `h : Handle<T>`
(T = B's tail type) as the expr value to the parent (parent keeps
the head — the child does not run until the parent blocks/
finishes, SM-C1). No detached tasks exist: every task's handles
sit in exactly one ScopeState.

Child outcome (stored in Σ, crossing to parent only at join):

```
o ::= Done(v)        -- body tail/return sealed, v : T
    | Failed(e)      -- fail/? propagation reached TaskM (SM-R6b)
    | Cancelled      -- task ended by propagating Err(.Cancelled)
    | Deadlocked     -- WFG victim (§7.6)
    | Trapped(site)  -- §8 reached TaskM
```

`Done(Err(e))` (T = `Result<_,E>`) is a legitimate `Done`, distinct
from `Failed(e)`: an explicit join flattens both to the same
`Err(e)` value (§7.3), but auto-join counts both as undelivered
child errors (SC trace §7.3 of scope-cleanup uses `Err` tails).

### SM-C3 `scope{}` and `join()` — join protocol

`scope { B }` pushes `ScopeM(sid)` (+ `BlockM` frame for B's own
entries) and a fresh ScopeState `⟨handles=[], phase=Body⟩`.
Children spawned in nested fns called from B register in this
same state (topmost ScopeM search, SM-C2); nested `scope{}`s
nest states; a child task's own `scope{}`s are its own.

**Scope exit** (B completes `Val(v)`, or abrupt ω crosses
ScopeM — `Ret`/`FailErr`/`Brk`/`Cont`/`Trap`; on `Trap` see §8):
atomically, in this order (SC-J1/J2/J3):

1. Close: phase := Joining. Seal the pending outcome into the
   scope slot: `Tentative(v)` for `Val`/`Ret(v)` (origins disarmed,
   SM-R1), or `InMotion(ω)` for `FailErr`/`Brk`/`Cont`. For `Trap`,
   record `Trapping(site)`; sibling cancellation is initiated
   (step 3) and the trap resumes popping below ScopeM only after
   the join completes.
2. Primary selection (function of slot + stored child outcomes):
   - `Trapping` → primary = trap (highest; §8).
   - `InMotion(FailErr e)` → primary = `FailErr e`; child errors
     suppressed (audit only), never replace it (SC-J2).
   - `Tentative(v)`/`InMotion(Ret v)` → scan handles **in spawn
     order** for the first *undelivered* error: `Failed(e)`,
     `Done(Err(e))` with T=`Result<_,E>`, `Deadlocked` (as
     `.Cycle`), in that scan. First found (if any) ⇒ primary =
     that error; the tentative value (if a slot) is dropped at
     the replacement point — after all sibling cleanup, before
     host-frame entries pop (SC-J3) — and the error is sealed
     instead. No undelivered error ⇒ primary = tentative/`Ret`.
     `Cancelled` outcomes rank below non-cancellation child
     errors and below `InMotion` (they arise only after a primary
     already triggered cancellation; if somehow sole, they are
     the primary).
   - `InMotion(Brk/Cont)` → join completes first (children
     quiesce, errors per Tentative rule replace?) — `Brk`/`Cont`
     carry no value slot to deliver into a `Result` fn, so an
     undelivered child error under `Brk`/`Cont` is the
     delivery-channel error below (statically, `E-SCOPE-013`
     analogue) unless the enclosing context is a `Result` fn, in
     which case it converts to `FailErr` at the loop's `FnM`.
     (Simplification recorded in §11.)
3. If primary is an error/trap, or `InMotion(FailErr)`: latch
   cancellation on every unfinished child (SM-X1) — each observes
   `Err(.Cancelled)` at its next checkpoint (or is woken from its
   blocked op with the SM-X2 outcome), unwinds its own Λ fully
   (shielded sections finish first, SM-X3), and finishes.
   Additional sibling errors during this wind-down are suppressed
   (recorded in audit).
4. Auto-join: every not-yet-joined handle is consumed in spawn
   order for step 2's scan (explicitly joined ⇒ already delivered
   at its call site, never re-scanned, SC-J2). The host task
   becomes `JoinWait(sid)` — not ready — until *all* children are
   `Done*` (finished, stacks fully unwound; a `Trapped` child's
   Λ finished via §8.1 before it counts finished).
5. Join completion (one global step in the last child's finish
   transition): run replacement drop if step 2 replaced the slot
   (in the host task as a JoinWait-cleanup sub-computation);
   pop the scope's host `BlockM` entries LIFO; remove ScopeM;
   deliver primary: `Val(v)` resumes Ξ normally; `Ret(v)` continues
   SM-R8 unwinding with `Ret(v)`; `FailErr(e)`/`Err`-primary
   continues with `FailErr(e)` (at the enclosing `FnM` it becomes
   the fn's `Err` return value iff the fn type is
   `Result<_,Efn>` with `e : Efn` — delivery channel, static:
   `NOVA-SYNC002`-family/E-SCOPE-013 analogue; programs without a
   channel are ill-formed). `Brk`/`Cont` resume SM-R8.
   `Trapping` resumes trap unwinding below ScopeM (§8).

Host-frame cleanup therefore observes a quiesced scope (SC-J1.6);
children's Λs never pop parent entries (SC-J4).

**Explicit `handle.join()`** (a checkpoint, SM-X2): first check
SM-X2 linearisation (finished-child commit vs cancellation):
- Child `Done(v)`, T = `Result<T',E>`: consume h; value = `v`
  (flattening: `Done(Err e)` yields ordinary `Err(e)` — the caller's
  `?` decides propagation). Child `Done(v)`, T other: value = `v`.
- Child `Failed(e)` / `Cancelled` / `Deadlocked`: consume h;
  if T = `Result<T',E>`: value = `Err(e)` ordinary (for
  `Cancelled`, `Err(.Cancelled)`; for `Deadlocked`,
  `Err(.Cycle)`). If T is not a `Result`: **abortive delivery** —
  the join step completes with `FailErr(e)` in the joiner
  (conversion to joiner's `Efn` must exist statically, else
  ill-formed/no-channel). This is the reconciliation in §11:
  T-non-Result has no `Err` slot, so delivery *is* propagation.
- Child `Trapped(site)`: consume h; joiner enters trap mode
  `Trap(site)` (§8) — traps are never flattened to `Err`.
- Child unfinished: block on AND-edge to that child (status
  `Blocked(Join(h))`); wake (fresh stamp) iff child finishes,
  latch fires (SM-X2: value `Err(.Cancelled)` per above form,
  nothing consumed from the child — h remains for auto-join if
  the joiner unwinds abortively; if it resumes normally with the
  `Err` value, h is consumed), or WFG aborts either side (§7.6).
- Join charged `Suspend` (+`sync`) statically; a second `join`
  /use-after-scope-exit is ill-formed (`NOVA-LIN001`,
  `NOVA-SYNC002`), never a runtime step.

### SM-C4 Bounded channels

`ChanState = ⟨cap N, buf : queue(v), sendQ : queue((task, payload)),
recvQ : queue(task)⟩`, FIFO everywhere (RC-HB4). Invariants:
`buf` nonempty ⇒ `recvQ` empty; `sendQ` nonempty ⇒ `buf` full;
payloads in `sendQ` are moved (sender place disarmed at enqueue/
registration). Steps (after SM-X2 test, descriptors evaluated
SM-E2):

- `send(ch, v)`: if `recvQ` nonempty: hand `v` to head receiver
  (its pending recv returns `Ok(v)` value-step; receiver ready,
  fresh stamp; no barging — queue order head only), sender
  returns `Ok(())`. Else if `|buf| < N ∧ sendQ empty`: enqueue,
  return `Ok(())` (buffered send does NOT order later sender
  accesses, RC-HB4 — payload visibility is via the recv dequeue).
  Else block: append `(task, v)` to `sendQ`, status Blocked.
  Cancellation while blocked (SM-X2): dequeue self from `sendQ`,
  **payload dropped with the descriptor** (abortive-drop step:
  run its drop glue as the task unwinds; the value never enqueues
  — no half-commit). Deadlock victim: same removal (RC-WFG3).
- `recv(ch)`: if `buf` nonempty: pop head `v`; then if `sendQ`
  nonempty admit its head: enqueue its payload (its send returns
  `Ok(())`, sender ready) — admission edge to the woken sender.
  Return `Ok(v)`. Else if `sendQ` nonempty (matched-pair form:
  reachable when buf empty + sender registered by a `select`,
  §7.5): take head sender's payload directly, sender ready with
  `Ok(())`, return `Ok(v)`. Else block on `recvQ`.
  Cancellation while blocked: leave `recvQ`, dequeue nothing.
- No close/EOF op exists in the core: recv on empty with no live
  sender blocks; if the wait closes, §7.6 aborts (it does not
  return `None`/`Err(Closed)`).

### SM-C5 `select` — fair commit

`select { op1 => r1, …, opn => rn [, _ => rd] }` (opᵢ a
`send`/`recv` descriptor expr; siteId static per GRAMMAR site).
State: per-(task, siteId) cursor `κ` (SM-E1), initially 0.

1. **Entry (poll):** evaluate descriptors L-to-R (channel exprs;
   for `send`, payload expr — moved into the descriptor, OC:
   source place disarmed). Compute ready set
   `R = { i | opᵢ ready }` where ready = recv: `buf` nonempty or
   a sender is registered/waiting for that chan; send: slot free
   (`|buf| < N`, and no earlier FIFO send-waiter ahead) or a
   receiver waiting. (Only *currently* ready arms count; polling
   creates no access/HB edge for losers, RC-HB5.)
2. **Commit choice:** if `R ≠ ∅`: order R by rotation starting at
   `κ` (κ, κ+1, …, wrapping). Choose the first ready arm in that
   order, `i*`. **Tie rule (SPEC-0001/GRAMMAR §6):**
   `κ := i*+1 mod n` iff `|R| ≥ 2`; else κ unchanged. Commit
   `opᵢ*` atomically as one SM-C4 step *for the chosen arm only*
   (matched waiter woken, payload transferred/enqueued, queues
   updated), deregistering all other arms (they create nothing).
   Losing `send` payloads: dropped now, in reverse arm order
   (their descriptor temps pop — deterministic tie to §5 temps),
   **before** the chosen arm's result evaluates. Then evaluate
   `rᵢ*` (arm-result: expr/block/`fail` per GRAMMAR §5.1) with
   the committed op's result value bound (recv value / `Ok(())`
   send); the select expr's value is that result's, sealed per
   SM-R1. Cursor is sequenced in the selecting task only, no HB
   edge (RC-HB5).
3. **Default:** if `R = ∅` and a `_` arm exists: commit default
   immediately (never blocks, cursor unchanged), evaluate its
   arm-result. Ready arms are polled *before* the default and
   before the SM-X2 cancellation test (TC-D5 order).
4. **Block:** if `R = ∅`, no default: first SM-X2 test (latch ∧
   unshielded ⇒ `Err(.Cancelled)` outcome form per §7.3 join
   flattening rule applied to the select's result type: value if
   `Result`, else abortive `FailErr(.Cancelled)`; losing payloads
   drop in reverse arm order at this delivery). Else register
   the task on all armed chans (status `Blocked(Select(descs))`);
   registrations are atomic with the block step. When any armed
   chan's state change makes ≥1 arm ready, the task becomes ready
   (fresh stamp); on resume re-run steps 1–2 over the *frozen*
   descriptors (no re-evaluation), deregistering losers
   atomically with the commit. A readiness wakeup that loses the
   SM-X2 race to a cancellation processed first: exactly one
   outcome (scheduler serialisation, SM-X2).
5. **Fairness lemma (from tie-only rotation):** if arm i is ready
   at every poll of this site in this task, i is bypassed at most
   (number of arms − 1) *tie-commits* before being chosen; sole-
   ready commits never advance κ and never count against i
   (i was not ready, or was the sole ready). There is no priority
   production (GRAMMAR §6; priority/no-arm select is
   `NOVA-SYNC006`, compile).

### SM-C6 `shield`, cancellation sources, deadlock abort

- `shield { B }`: push `ShieldM`, `shieldN++`; B is a block frame
  (SM-R2); on exit (any ω) pop entries, `shieldN--`, continue ω.
  Scoped `defer`s inside run at shield-block exit regardless
  (SC-X3). Cancellation *requests* accumulate (latch set) but are
  not delivered while `shieldN > 0`.
- Who latches: scope protocol step 3 (SM-C3); a host task whose
  scope is aborted; the timers slice's cooperative sources
  (outside core). Tasks cannot latch each other directly.
- **WFG deadlock abort (runtime step, RC-WFG):** when SM-C1
  reaches rule 3 (no ready task, blocked tasks remain, no pending
  oracle wakeup — a pending timer counts as wakeup: the oracle
  step advances first, never abort). Compute closed set S by
  least-fixed-point removal (RC-CW2/WFG1): start blocked tasks;
  repeatedly remove any task with a live provider outside S, a
  buffered satisfying state, or pending wakeup (terminated
  providers count as closed). S ≠ ∅ is closed. Victim = member
  with **largest `spawnSeq`** (unique, RC-WFG2). Abort step
  (atomic, before any other step): (1) remove victim's
  registrations (chan queues/select sets/join wait); its pending
  op commits nothing (blocked send payload drops with it, recv
  dequeues nothing, join consumes nothing); (2) victim status :=
  Aborting — it becomes ready-head-eligible with pending
  `Deadlocked` outcome: it unwinds its Λ LIFO (guards/defers/
  drops; `shield` does not prevent this, RC-GC7), any blocking
  attempt during this unwind immediately returns `Err(.Cycle)`
  as a value to that cleanup computation (never blocks, never
  re-registers); (3) its final outcome is `Deadlocked` (§7.3:
  delivered as `.Cycle` child error / `Err(.Cycle)`); a trap in
  its cleanup supersedes → trap path §8. Scheduler then runs
  newly-ready tasks; WFG re-runs if it closes again (each abort
  strictly reduces live tasks, RC-WFG4).

## 8. Trap unwinding and double-panic abort (`SM-U*`)

Task trap state machine (SC-U), driven by Λ pops:

| Current | Event | Transition |
|---|---|---|
| any ω (incl. Normal/Val-in-flight) | trap in ordinary code, or in a cleanup entry during a structured unwind | reason := `Trap(site)`; trapping entry (if in cleanup) already consumed (SM-R1 pop-then-run); **continue popping all remaining Λ entries** in this task (discard Ξ; sealed values already outside Λ unaffected) |
| `Trap` | trap in a cleanup entry (defer/drop/nested call) during the unwind | **double-panic abort** (below) |
| `Trap` | a *different* task traps (incl. during a scope join) | that task's own first trap; handled by its join (SM-C3 step "Trapping" / explicit-join trap delivery) — NOT a double panic |

- SM-U1 (single-trap unwind): every remaining entry in every
  frame of the trapped task runs LIFO to completion (defers DO
  run: flush/release), but cannot recover/substitute/resume
  (SC-P5). Cancellation delivery suppressed (SM-X4). No value is
  delivered to any caller frame in this task.
- SM-U2 (double-panic abort): a second trap in the same task
  while `trapMode = Trap` aborts the **whole process
  immediately**: no further entry runs in any task, no sibling
  cleanup is scheduled, committed chan messages stand (never
  retracted), audit record `DoublePanicAbort` names both sites.
  Exit code is still **101** — indistinguishable from single
  trap except in the audit record (SC-U2).
- SM-U3 (trap completion): Λ exhausted at `TaskM` →
  - child task: outcome `Trapped(site)`; enclosing scope join
    (when host reaches scope exit, or an explicit join consumes
    it) takes the trap primary (SM-C3 step 2 first bullet):
    siblings cancelled+cleaned, scopes unwound, parent task
    enters `Trap(site)` unwinding, process exits 101 after the
    root task's Λ empties. A trap is never converted to `Err`
    by join/scope/`?`/`par_*`.
  - host/main task: Λ empties → process exit 101.
  - Globals are NOT dropped on trap paths (SC-G3, outside core
    globals: recorded `GlobalsDropped=0`); activation
    defers/drops DO run (SM-U1).
- SM-U4 Cleanup outcome precedence: ordinary `Err` from cleanup
  never replaces the primary reason (SM-R4); a trap in cleanup
  converts `Normal→Trap` (SM-U1 first row) or aborts if already
  `Trap` (SM-U2). Comptime evaluation traps are compile-time
  only (SC-U4, §10), never this machine at runtime.

Observable consequence: trap *traces* are exact — the sequence of
defer/drop effects during unwinding is fixed by Λ order and the
scheduler head discipline once the trapping step linearises.

## 9. Determinism conjecture — proof sketch only (`SM-D*`, REVIEW P-14)

Not a mechanised or fully written proof: the sketch below is conditional on the decomposition lemma for the full GRAMMAR term language, δdrop well-foundedness per type, and checker soundness (§0 precondition, itself unproven). SM-D1/SM-D2 are conjectured, not established.

**SM-D1 (Step functionality — conjectured, conditional on the above).** For well-typed Σ (§0 precondition)
there is at most one global successor: if `Σ → Σ₁` and `Σ → Σ₂`
then `Σ₁ ≡α Σ₂` (α = fresh-id renaming, SM-V2; float NaN payloads
quotiented, SM-V1). Hence the maximal trace (observable events:
effect results as consumed from Ω, drop/defer effects, trap site
class, final outcome/exit) is unique, and replay reproduces it
bit-for-bit on observables.

**SM-D2 (Outcome determinism — conjectured, conditional on SM-D1 and the above).** For closed well-typed core Σ₀ and
fixed oracle Ω (empty for pure-core Σ₀), exactly one of: diverges;
terminates `Done/Val(v)`; terminates via delivered `Err(e)`
(main returning `Err` is orderly completion, exit 0 — `Err` is a
value); exits 101 single-trap; exits 101 double-panic abort;
halts with root outcome determined by the unique trace above.
Blocked-forever is not an outcome: a closed blocked set with no
ready task and no pending Ω is WFG-aborted (§7.6) into the
`Deadlocked` arm; an open blocked set has a ready provider or a
pending Ω event by construction of SM-C1.

*Preconditions made explicit:* same Σ₀, same Ω (effect oracle,
incl. fake-clock schedule in conformance, TC-0.3), same static
site numbering for select cursors, same checker-resolved capture/
conversion choices (`φ`, κenv). Wall-clock, hash iteration order,
address values, and OS scheduling are not Σ/Ω inputs in the core
subset (no source for them: SPEC-0001 forbids wall-clock deadlines,
fixpoint/replay requires the deterministic scheduler).

**Progress (corollary sketch).** A well-typed non-terminal task
in the head is either (a) steppable by exactly one SM-E4/§4 rule
(δ total as a classification: value or trap), (b) at a checkpoint
descriptor — commits, delivers `Cancelled`, or blocks (SM-X2/
C4/C5), (c) in Λ-pop/unwind (SM-R8/SM-U1 — always steppable: the
top entry runs), or (d) `JoinWait` with a §7.3 protocol step
available when children finish. No well-typed config is stuck on:
moved-place reads (checker invariant: every readable path is
live, SM-V3), match exhaustion (static), missing `From`
(static), handle reuse (static linear). Preservation is by
induction on steps: rules only create places/entries per SM-R1,
only disarm on move/commit/seal, and Λ marks always match the
dynamic block/scope/loop nesting of Ξ — so registrations and
handler marks stay paired.

**Proof sketch of SM-D1.** By induction on the (unique) global
step derivation, case analysis on the rule that fires; every
choice point is a named function:
1. *Scheduler*: SM-C1 picks the unique head `(stamp, spawnSeq)`
   minimum; stamps/spawnSeqs are counter outputs, never ties.
2. *Local redex*: decomposition lemma (SM-E3) gives a unique
   redex or a unique descriptor-block; SM-E2 order removes
   operand-order freedom; δ (§4) are partial functions with a
   single trap alternative; trap-before-commit priority (SM-E3)
   removes value/trap overlap. State updates (σ writes, moves,
   disarms) are functions of (redex, σ, ρ).
3. *Cleanup/unwind*: Λ is a literal stack — push on entry/
   materialisation, pop-then-run top entry, handler = topmost
   matching mark (SM-R8) are all functions; §8's 3-row machine
   has disjoint triggers (trapMode is part of the state).
4. *Channels/select*: queue heads are unique (FIFO append/pop
   functions, SM-C4); ready-set computation is a function of χ;
   SM-C5 rotation + tie rule is a function of (κ, R); cursor
   update fires iff `|R|≥2` — one branch. Cancellation-vs-commit
   is decided by SM-X2's fixed order at the serialised step.
5. *Scope/join*: handle list order = spawnSeq order (append at
   spawn linearisation); primary selection (SM-C3 step 2) is a
   function of (slot, outcome list); replacement-drop and frame
   pops follow (§5 functions). Explicit-join flattening/abortive
   delivery (§7.3) branches on (T shape, outcome) — both static/
   stored facts.
6. *WFG*: closed set = least fixed point of a monotone removal
   over a finite set (unique); victim = unique max `spawnSeq`.
7. *Freshness*: counters increment in step order; two
   derivations allocating differently would differ at some first
   step, contradicting 1–6. Ω consumption is in step order.

Each case's successor is therefore unique up to the unobservable
quotients (α-ids, NaN payload) — sketch only, no `∎` claimed (a
mechanisation must additionally discharge the decomposition lemma
for the full GRAMMAR term language and δdrop well-foundedness per
type; neither is discharged today).

*Non-claims:* determinism ≠ termination (a pure loop under the
head task starves others cooperatively — SM-C1, defined
divergence, not a stuck state); determinism is per-Ω for
effectful programs (two different Ω may give two outcomes — that
is environment nondeterminism, excluded from this conjecture, and is
why conformance pins Ω via fake clock/seeded oracles).

## 10. Classification: trap vs compile error vs `Err` vs undefined (`SM-K*`)

Classes: **CE** compile error (no execution, verdict illegal);
**TRAP** exit 101 (§4/§8, never `Err`); **ERRV** ordinary `Err`
value (program may handle it); **DIV/BLK** diverges / blocks
(then commits, `Cancelled`, or WFG-aborts — never a hang outcome,
SM-D2); **ILL** ill-formed — *undefined*: no semantics assigned,
checker MUST reject (this is the only "undefined behaviour" zone
for core, plus the two contract rows at the end).

| Situation | Class | When / diagnostic |
|---|---|---|
| Integer `+ - *`, unary `-`, `/`-quotient overflow | TRAP | dynamic (any const-foldable instance: CE `NOVA-NUM007` at compile time instead) |
| Division/remainder by zero | TRAP | dynamic; constant zero divisor: CE (const eval) |
| Bad shift | TRAP dynamic / CE constant | `NOVA-OP004` (CL-0) for constants |
| Float `/0`, `0/0`, overflow to ∞ | defined value | strict IEEE, no trap, no `Err` |
| `f16` arithmetic | CE | `NOVA-NUM004` (promote to `f32`) |
| Index OOB (runtime index) | TRAP | constant-on-closed: CE `NOVA-I009` |
| Slice OOB / `lo>hi` / mid-scalar (text) | TRAP | constant statically bad: CE `NOVA-TEXT002`; `str[i]`: CE `NOVA-TEXT001` |
| `Option.unwrap()` on `.None` | unreachable (CE-guarded) | `NOVA-FT002` statically; forged runtime `.None`: TRAP (defensive panic path) |
| `unreachable`/panic-effect op | TRAP | `panic` atom is static charging only |
| Trap in defer/drop during structured unwind | TRAP | becomes the reason; remaining entries still run (SM-U1) |
| Trap in cleanup during trap-unwind | TRAP (abort) | double-panic abort, immediate, exit 101 (SM-U2) |
| Trap in spawned child | TRAP (process) | via join/scope primary; never `Err` (SM-U3); explicit `join()` on trapped child: joiner traps |
| `?` with no direct `From` / needing transitive chain | CE | `NOVA-ERROR004` / `NOVA-ERROR005` |
| `fail` outside `Result` ctx / payload type ≠ `Efn` | CE | `NOVA-ERROR006` / `NOVA-ERROR007` |
| Unused/discarded `Result` | CE | `NOVA-ERROR001..003` (must-use) |
| `Err(.Cancelled)` at checkpoint (scope latching, shield expired) | ERRV | ordinary value; unwinds only if propagated (SM-X2); shielded: deferred to first post-shield checkpoint |
| Deadlock (closed wait set) | ERRV `.Cycle` to victim outcome | dynamic cycles: WFG abort (§7.6), `NOVA-R011` runtime pin; provably closed statically: CE `NOVA-RACE008` (proposed, race.md) |
| `spawn` outside `scope`; handle escape/double-join/join-after-exit | CE | `NOVA-SYNC001/002`, `NOVA-LIN001` |
| `chan` capacity 0/non-const/missing | CE | `NOVA-SYNC003/004/005` |
| `select` no arms / priority arms | CE | `NOVA-SYNC006` |
| Scope child error with no delivery channel | CE | E-SCOPE-013 analogue (scope-cleanup provisional; registry: SYNC family) |
| Non-exhaustive/redundant `match`; float pattern | CE | `NOVA-TYPE011`, `NOVA-PARSE014` |
| Read of moved/uninitialised place; use-after-move | ILL (CE) | `NOVA-BORROW001..006` — semantics assigns no step; a runtime reading `⊥moved` is a checker soundness bug, not a trap |
| Borrow escapes region; `return &local` | CE/ILL | `NOVA-BORROW004` — no dangling-read semantics exists |
| Captured place moved under live `defer` | CE | SC-L2/E-SCOPE-002 (provisional numbering) |
| Effect not declared (missing `Suspend`/`ThreadSpawn`/`sync`/…) | CE | `NOVA-EFFECT002/005/006/007` — runtime never reached |
| Comptime fuel/depth/alloc exceeded; trap at comptime; comptime `defer` traps | CE (compile-time) | `NOVA-TYPE014`, E-SCOPE-010 (provisional); never runtime 101 (SC-CT4) |
| Literal out of range | CE | `NOVA-NUM001/002` — never a wrap, never TRAP |
| Allocation failure | ERRV | `Err(AllocError)` at the allocating op (RC-GC2 precedent); not TRAP (allocator slice owns the exact surface) |
| Pure infinite loop; task never checkpoints under cancel | DIV | defined non-termination; not TRAP, not ILL |
| Blocked on chan/join/select with live provider | BLK→commit/`Cancelled` | progress via SM-C1 head discipline |
| Global drops skipped after trap | defined | activation cleanup runs; globals abandoned, `GlobalsDropped=0` audit (SC-G3) — not UB |
| `ParallelSafe` violated invisibly (checker-invisible aliasing); forged `Erased` alias | **UNSPEC** | results/error choice unspecified, memory safety still holds (parallel.md §6, race.md A1) — the sole unspecified zone; a contract violation, excluded from SM-D1's precondition |
| NaN payload/sign of produced NaN | defined quotient | unobservable in core (SM-V1); relying on it via non-core bit ops is outside this semantics |

Reading of the table for implementers: if a dynamic situation is
not TRAP/ERRV above, it is either statically excluded (CE/ILL) or
must not arise; inventing a wrap, a default value, a caught trap,
or a `None`-on-closed-channel at runtime is non-conforming.

## 11. Reconciliations and DLOG proposals (not edited here)

1. **Join typing (resolved as in SM-C3, ratify):** sources say both
   "`join()` returns task's `T`; errors delivered as `Err`" and
   "`Err(.Cancelled)` returned as ordinary value at checkpoints".
   These coincide iff `T = Result<T',E>` (flattening). SM-C3
   adopts: Result-T → flatten to value; other T → abortive
   `FailErr` delivery. Needs DLOG confirmation against
   `Handle<T>.join()` signature in a future stdlib surface.
2. **`scope`-exit under `Brk`/`Cont` with undelivered child error**
   (SM-C3 step 2 note): pin channel (static CE vs convert at
   `FnM`) by DLOG; current text errs CE unless enclosing fn is a
   `Result` fn.
3. **Assignment address order (SM-E2):** place-address subexprs
   before RHS (syntactic L-to-R) with SC-L3 commit-drop after RHS.
   Confirm against any future "RHS wholly first" reading.
4. **`%` at `(MIN, -1)`** traps with `/` (SM §4): confirm `δ%`
   definition (truncating, quotient-based) in the numerics slice.
5. **Select losing-send payload drop point** (SM-C5 step 2: at
   commit, reverse arm order, before arm-result): no source pins
   it; confirm, incl. whether payload operands evaluate at entry
   (adopted here, Go-style) vs at commit.
6. **`nursery{}` alias** (SC-J0): add GRAMMAR production or drop
   the proposal; semantics identical to `scope` either way.
7. Register `SM-*` IDs into the NC/INV registry; ratify
   E-SCOPE-013's canonical code (used here only as analogue).

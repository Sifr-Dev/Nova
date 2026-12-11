# Nova Scope & Cleanup — Unified LIFO Drop/`defer` Stack (v1)

Status: section text for SPEC-0001 synthesis. Cites SPEC-0001 (Ownership row:
unified LIFO drop+`defer` stack per scope, `finally` rejected,
`scope{}`/`nursery{}` join before cleanup; Errors row: `Result<T,E>`, `?`,
`fail e;`, no try/catch; Numerics row: traps exit 101; Concurrency row:
structured `scope{}`, cooperative cancellation at join/recv/send/sleep/select/
scope-exit only, `shield{}` suppresses delivery; Comptime row: fuel
1,000,000, depth 256, alloc ≤64MiB/eval), GRAMMAR §4 (`defer` statements,
`;` rules), §6 (`scope`/`spawn`/`shield`/`select`, `Handle<T>.join()`), §7
(unified stack, no lifetime syntax), SPEC-ALLOCATORS AL-D1/AL-D2 (join before
wholesale arena release), and timers TC-C5 (join-outcome precedence). It
does NOT restate those values divergently. Local IDs `SC-*`; diagnostics
`E-SCOPE-001..014` are provisional pending DLOG renumbering into the
NC/INV registry (cf. `NOVA-A*`, `NOVA-I*`, `NOVA-T*` in sibling slices).
Surface spellings `nursery{}`, top-level owned globals, and the test-only
`trace(...)` sink are provisional grammar; semantics, trace orders, and
verdicts are normative regardless of spelling.

## 0. Principles (`SC-P*`)

- SC-P1 One stack, two entry kinds. Every runtime activation (function call,
  spawned task, comptime evaluation, startup) owns ONE logical cleanup
  stack. Automatic drops of owned values and explicit `defer` entries are
  entries on the SAME stack, popped in strict LIFO order. There is no
  second "finally" mechanism (`finally` is rejected, SPEC-0001 Ownership).
- SC-P2 Cleanup is block-scoped. Every block `{}` — fn body, bare block,
  `if`/`while`/`for` body, `match` arm, `scope{}`/`nursery{}` body,
  `shield{}` body, `spawn{}` body, closure body — is one stack FRAME.
  Leaving the block pops its frame completely, on every exit path
  (fallthrough, tail value, `return`, `fail`, `?`, `break`, `continue`,
  cancellation propagation, trap).
- SC-P3 Exactly once. Each owned value is dropped exactly once, by exactly
  one entry, unless it is moved (ownership transferred: the source entry
  becomes moved-from and pops as a no-op). Cleanup never resurrects,
  retries, or re-enters a popped entry (pop-then-run, SC-L4).
- SC-P4 Join before cleanup at concurrency scopes. A `scope{}`/`nursery{}`
  frame pops its task joins BEFORE its own entries (SC-J0); child tasks'
  own stacks are fully unwound by the join before the parent scope frame
  is touched (AL-D1: arena freed after join).
- SC-P5 Cleanup cannot change the outcome. `defer` bodies and drop glue
  cannot `return`/`fail`/`break`/`continue`/`?`-propagate out of the
  enclosing activation (E-SCOPE-003), cannot observe a sealed exit value
  (SC-R), and cannot recover a trap or a cancellation. A trap inside
  cleanup follows SC-U (convert, or abort on double panic); it never
  resumes the interrupted computation.
- SC-P6 No catch. There is no try/catch/throw/rescue syntax (SPEC-0001
  Errors). Traps unwind to process exit 101 (SC-U); cancellation is an
  ordinary `Err(.Cancelled)` value delivered at checkpoints, which unwinds
  only if the program propagates it (SC-X).
- SC-P7 Determinism. Cleanup order is fully determined by registration
  order and exit path: no hash order, no unspecified destructor order, no
  dependence on scheduling beyond the linearized checkpoint order the
  concurrency spec already pins. Observable cleanup MUST NOT be reordered
  or elided by the optimizer.

## 1. The unified stack (`SC-L*`)

### SC-L1 Registration — what pushes an entry, and when

An entry is pushed at the moment the value/statement materializes, never
before its initializer has completed:

| Source | Entry | Registered |
|---|---|---|
| By-value parameter / by-value `self` receiver | drop | at fn/task entry, left-to-right in declaration order (popped in reverse) |
| `let`/`let mut` binding of a non-`Copy` type, after initializer completes and value is placed | drop | on placement |
| Each pattern binding of a non-`Copy` moved/borrowed component (`match`, `for`, fn params, closure params) | drop if owned | left-to-right in pattern traversal order |
| Anonymous scrutinee/aggregate remainder after pattern moves some fields out | drop | at arm/iteration entry, BEFORE its bindings (so bindings drop first) |
| Temporary owning value (call result, aggregate under construction, iterator element before pattern move) | drop | when the temporary materializes |
| `for` iterable expression temporary | drop | once, before the first iteration; lives across iterations |
| `defer expr;` / `defer { block }` | defer | at the `defer` statement (SC-L2) |
| `Copy` bindings, `&T`/`&mut T` borrow bindings, `Unit` | none | — |

Field drops inside one aggregate value are part of that value's single
drop entry and run in reverse field-declaration order. A field moved out
of an aggregate (by pattern, assignment RHS, or sealing) is marked
moved-from inside the entry and is skipped by the aggregate's drop.

If an initializer traps or propagates (`?`/`fail`) mid-evaluation, no
entry exists for the unfinished binding; temporaries already materialized
on the stack are dropped (LIFO) by the unwind (SC-U/SC-R). Uninitialized
slots are never dropped.

### SC-L2 `defer` semantics

- `defer expr;` and `defer { block }` (GRAMMAR §4) register a defer entry
  and execute NOTHING at registration. In particular `defer f(x);` does
  NOT evaluate `f` or `x` at the `defer` statement (Go-style immediate
  argument evaluation is rejected); the body is evaluated when the entry
  pops, as if written at the pop point.
- The deferred body is bound to PLACE IDENTITIES existing at registration,
  not to names. Later shadowing (SC-SH) does not retarget it: a `defer`
  registered before `let x = ...` (shadowing) still reads/writes the
  earlier `x` place, whose drop entry sits BELOW the defer entry and
  therefore runs after it. Referencing a name with no binding declared at
  the registration point is E-SCOPE-007.
- Captured places are deferred uses for move/borrow checking: between
  registration and pop a captured place MUST NOT be moved, move-assigned
  over, or incompatibly mutably borrowed (E-SCOPE-002). A move performed
  BY the deferred body itself (e.g. `defer { consume(x); }`) disarms `x`'s
  drop entry only when the defer actually runs; any other use of `x`
  after registration is then E-SCOPE-002.
- The deferred body runs like an inline block at the pop point: its own
  locals push/pop a sub-frame above the popping frame, its effects are
  charged to the enclosing fn (SC-L5), and it may trap (SC-U). It may NOT
  exit the enclosing activation (E-SCOPE-003).
- `defer` inside a loop body registers per-iteration entries that pop at
  iteration end (SC-LP) — never deferred to fn exit.

### SC-L3 Statement temporaries and assignment commit

- Temporaries created while evaluating a simple statement are popped at
  that statement's checkpoint (after the statement's value is consumed),
  in LIFO order interleaved strictly by registration. A temporary that is
  moved into a binding, returned, or assigned is disarmed at the move;
  a temporary consumed as a by-value argument lives until the call
  returns, then drops.
- Assignment `place = rhs;`: `rhs` is evaluated first (its temporaries
  push/pop during evaluation); then the old owned value in `place` is
  dropped (its entry executes at the commit point, not at frame pop);
  then the new value moves in. If `rhs` traps/propagates, `place` is
  unchanged and its entry remains for the unwind. Assignment is never
  shadowing (SC-SH3).

### SC-L4 Execution invariants

1. Entries pop one at a time, strictly LIFO within the activation.
2. An entry is REMOVED from the stack before it runs. A trap inside it
   therefore never re-runs it (contrast SC-U double panic).
3. Cleanup code may allocate, call fns, spawn inside its own nested
   `scope{}`, and register its own defers — always on sub-frames that
   complete before the cleanup entry completes. Cleanup may access the
   popping frame ONLY through its captured places (SC-L2).
4. Moved-from and sealed (SC-R) places are inert: popping their entry is
   a no-op inspection with no observable effect.

### SC-L5 Effects of cleanup

Deferred bodies inherit the enclosing fn's effect set; the checker
requires their inferred effects ⊆ declared. Compiler/stdlib drop glue
for a type carries that type's declared cleanup effects (e.g. a file
type's drop does `IoWrite`-family work and may require `panic`); owning
such a value charges those effects at the binding's registration point.
Cleanup during trap unwinding keeps the same effect charge and never
widens it.

Worked order (trace tokens are drop/defer side effects):

```nova
fn demo() -> Result<Unit, str> !{alloc, panic, log} {
    let a = Resource("a");
    defer { trace("defer-a"); }
    let b = Resource("b");
    consume(make_temp());          // temp drops at this statement
    Ok(())
}
```

Trace on fallthrough: `temp.drop, b.drop, defer-a, a.drop` — the temp
first (statement checkpoint), then the block frame strictly LIFO with
`defer` interleaved by registration, not grouped apart from drops.

## 2. Shadowing (`SC-SH*`)

- SC-SH1 Same-block shadowing does not drop. `let x = ...; let x = ...;`
  in one block creates a second place; name resolution after the second
  `let` sees only the new place. The old place stays on the stack below
  newer entries and drops at the normal LIFO point (block exit, or an
  unwind crossing it) — NOT at the shadowing statement. It remains
  observable exactly through defer entries captured before the shadow
  (SC-L2) and through nothing else.
- SC-SH2 Initializer sees the old binding. In `let x = e;` where an `x`
  is already visible, `e` resolves `x` to the PREVIOUS binding (same
  block or outer); the new binding exists only after `e` completes and
  is placed. `let x = x;` with no previous `x` is E-SCOPE-007. If `e`
  moves the previous `x`, the old entry is disarmed and the new place is
  the sole owner.
- SC-SH3 Assignment is not shadowing. `x = e;` on a `let mut x` writes
  the SAME place (SC-L3 commit: RHS, drop old, move in). It creates no
  new entry and is unaffected by SC-SH1.
- SC-SH4 Nested-block shadowing is scoped. An inner block's `x` shadows
  the outer `x` only inside the block; the inner frame (including its
  drops/defers) pops at block exit, after which the outer `x` is visible
  again, untouched unless the inner code legally mutated it through a
  borrow.
- SC-SH5 Pattern shadowing follows the arm/iteration frame. Bindings in a
  `match` arm or loop pattern shadow outer names for that arm/iteration
  only; their entries pop with that frame (SC-L1, SC-LP2).

Shadow trace (SC-SH1+SC-L2 combined):

```nova
{
    let x = Resource("old");
    defer { trace(x.label()); }
    let x = Resource("new");
    trace(x.label());
}
```

Trace: `new` (the print), then at block exit `new.drop`, then the defer
prints `old`, then `old.drop`. The defer was bound to the first place.

## 3. Loop iteration scope (`SC-LP*`)

- SC-LP1 Fresh frame per iteration. `while` and `for` bodies push a NEW
  frame each iteration. All entries registered in the body (locals,
  pattern bindings, temporaries, defers) pop LIFO at iteration end,
  before the next condition/iterator step. Stack depth therefore does
  not grow with iteration count; observable cleanup repeats per
  iteration.
- SC-LP2 The loop variable is per-iteration. In `for p in xs { ... }`
  the pattern places are fresh each iteration; the current element
  temporary moves into them (or is borrowed, per pattern mode). Element
  drop entries register before body entries, so within an iteration the
  body locals drop first and the element (or its unmoved parts) drops
  last, at iteration end. Using a borrowed loop element after the
  iteration — capturing it in a closure/`spawn` that outlives the
  iteration — is E-SCOPE-008; MOVING it out (e.g. into an outer
  collection) disarms its entry and is legal.
- SC-LP3 Cross-iteration state lives outside. Locals declared before the
  loop keep their outer-frame entries across all iterations; per-iteration
  frames never pop them. Only `let mut` assignment (SC-SH3) updates them.
- SC-LP4 `continue` unwinds the iteration frame (defers+drops LIFO),
  disarms/drops the iteration places per SC-LP2, then steps the iterator
  / re-evaluates the condition. Condition temporaries pop after each
  condition evaluation, before the body runs.
- SC-LP5 `break` unwinds the iteration frame as `continue` does, then
  exits the loop; the `for` iterable temporary (SC-L1) drops after the
  final iteration frame, before code following the loop.
- SC-LP6 Exits crossing a loop. `return`/`fail`/`?`/trap/cancel-
  propagation inside a body unwind the iteration frame first, then each
  enclosing frame in turn (SC-R/SC-U). No exit path skips a frame.

## 4. Exits and return sealing (`SC-R*`)

"Return sealing" (exit sealing) is the move of an exit value into its
destination slot BEFORE any cleanup of the frames being exited runs. It
is unrelated to the allocator slice's `Sealed<T>` mode (SPEC-ALLOCATORS
AL-M3): sealing here changes cleanup-stack membership, not heap mode.

- SC-R1 Seal-before-cleanup. At every value exit — fn tail/`return`,
  `fail e;`, `?` error conversion, block tail expression, `match` arm
  result, `scope{}`/`spawn{}`/`shield{}` tail — the value is fully
  evaluated in the innermost context, then MOVED into the destination
  slot. Every origin place/temp it was moved from is disarmed. Only then
  do defer/drop entries of exiting frames pop. Cleanup therefore can
  neither drop, mutate, nor observe the exit value.
- SC-R2 Sealed places are nameless. After sealing, no name in the exiting
  frames denotes the exit value. A `defer` that captured a place the exit
  value moved from conflicts exactly as E-SCOPE-002 (captured place moved
  before the defer pops); a `defer` may not name the return slot.
- SC-R3 Borrowed exit values are illegal. An exit value containing a
  borrow of a place that any exiting frame will drop (e.g.
  `return &local;`, tail `&item`) is E-SCOPE-004: the borrow would dangle
  once sealing is followed by cleanup. Moving the owned place itself
  (SC-R1) is the legal form.
- SC-R4 The slot belongs to the consumer. The sealed slot is not an entry
  on the exiting activation's stack. Ownership passes to the consumer
  (caller, enclosing block, `let` initializer), which registers it there
  as its own temporary/binding (exactly one eventual drop, SC-P3). If a
  join error replaces a tentative slot (SC-J3), the slot's value is
  dropped at the replacement point.
- SC-R5 Error exits seal symmetrically. `fail e;` and `?` convert/seal the
  error payload as the destination slot before unwinding. Defers running
  during that unwind cannot read the error value.

General exit algorithm (value exits):

1. Evaluate the exit value in the innermost frame present.
2. Seal it into the destination slot (SC-R1) — moves only, no drops run.
3. Walk frames innermost→outermost: at a `scope{}`/`nursery{}` frame run
   its join action first (SC-J0; may replace the sealed value, SC-J3),
   then pop that frame's entries LIFO; at other frames pop entries LIFO.
4. Deliver the slot to the consumer / caller.

Fallthrough block exit is step 3–4 for that block only (tail sealing per
SC-R1 into the block-expression slot, which the consumer then places or
moves onward, SC-R4).

Sealing trace:

```nova
fn make() -> Result<Pair, str> !{alloc, panic, log} {
    let guard = Resource("guard");
    defer { trace("cleanup"); }
    let x = Resource("x");
    let y = Resource("y");
    return Ok(Pair(x, y));
}
```

Trace inside `make`: `cleanup, guard.drop` — `x`/`y` were moved into the
sealed `Pair` and do NOT drop here; they drop exactly once, in the caller,
whenever the caller drops the returned `Pair`.

## 5. Panic/trap unwinding and double-panic abort (`SC-U*`)

A trap is a runtime failure that must exit 101 (SPEC-0001 Numerics:
overflow/div0/bad shift; also `panic`-effect operations such as
unreachable). Normal exits carry a structured reason; traps carry
`Trap(site)`. The per-task unwind state machine:

| Current state | Event | Transition |
|---|---|---|
| any structured exit (fallthrough/return/fail/`?`/break/continue/cancel-propagated) | trap in ordinary code or in a cleanup entry | reason becomes `Trap(site)`; the trapping entry is consumed (SC-L4.2); remaining entries in all frames continue popping (SC-R algorithm step 3, no value delivered) |
| `Trap` | trap in a cleanup entry (defer body, drop glue, nested call from either) during the unwind | **double-panic abort** (SC-U2) |
| `Trap` reached task/fn root | unwind complete | process trap exit 101 (SC-U3) |

Rules:

- SC-U1 Single-panic unwind. The first trap converts the unwind reason
  to `Trap` and unwinding CONTINUES: every remaining defer/drop entry in
  every frame of that task runs LIFO. Defers therefore DO run on panic
  (flush logs, release locks) — but they run to completion only; they
  cannot recover, substitute a value, or resume (SC-P5). Cancellation
  delivery is suppressed for the rest of a `Trap` unwind (as in
  `shield{}`), and a pending cancellation never replaces or masks the
  trap (timers TC-C5 precedence: trap outranks cancellation).
- SC-U2 Double-panic abort. A second trap in the SAME task while its
  reason is `Trap` — necessarily inside cleanup, since ordinary code is
  no longer running — aborts the whole process IMMEDIATELY: no further
  defer/drop entry runs in any task, no sibling cleanup is scheduled,
  globals are not dropped (SC-G3), and the process exits 101 with a
  runtime audit record `DoublePanicAbort` naming both trap sites. The
  abort is distinguishable from single-trap exit 101 ONLY in the audit
  record, never in the exit code. (A trap in a DIFFERENT task's stack
  during a scope join is that task's first trap, not a double panic;
  the join records it under SC-J precedence.)
- SC-U3 Trap completion. After a single-panic unwind reaches the task
  root: if the task is a spawned child, its `Trap` is reported to the
  enclosing scope join as the highest-precedence outcome (SC-J2) and
  siblings are cancelled+cleaned, after which the trap unwinds the
  parent activation chain and the process exits 101. A trap is never
  converted to `Err` by `join`, `par_*`, or scope exit. Globals are not
  dropped on this path (SC-G3).
- SC-U4 Comptime exception. A trap during comptime evaluation unwinds
  comptime frames at compile time and is a compile error
  (E-SCOPE-010), never a runtime abort (SC-CT).

## 6. Cancellation unwinding (`SC-X*`)

- SC-X1 Delivery is a value, not an unwind. Cancellation (scope abort,
  sibling-winner cancellation, deadline/watchdog cooperative rung —
  timers TC-C2) latches per activation and is delivered ONLY at
  checkpoints (join/recv/send/sleep/select/scope-exit, GRAMMAR §6). At a
  checkpoint the blocked operation returns `Err(.Cancelled)` as an
  ordinary `Result` value; the task's stack is untouched until the
  program propagates that value (`?`, `fail`, explicit branch). There is
  no implicit stack unwinding on delivery.
- SC-X2 Propagation unwinds structurally. Propagated `Err(.Cancelled)`
  exits exactly like any `fail`/`?` (SC-R5): the error seals, frames pop
  LIFO per task, and the task finishes with the cancelled outcome for
  its scope join (SC-J). Cleanup during a cancellation unwind is normal
  cleanup; a trap inside it converts the reason to `Trap` (§5 table,
  row 1) — cancellation never causes a double panic by itself.
- SC-X3 `shield{}` interaction. Inside `shield{}` (cleanup code),
  cancellation DELIVERY is suspended: checkpoints run normally, the
  latch persists, and delivery resumes at the first checkpoint after the
  shield exits (SPEC-0001 Concurrency; timers TC-C3). Shield frames pop
  their own entries at shield exit regardless of reason. `shield` never
  suppresses traps (GRAMMAR §6) — a trap inside shield converts per SC-U.
- SC-X4 Scope-driven cancellation. When a scope cancels siblings
  (SC-J1), each sibling observes `Err(.Cancelled)` at its next
  checkpoint — or immediately, if it is the currently blocked operation
  being woken — then unwinds its own stack (SC-X2) BEFORE the scope join
  completes. A task that never reaches a checkpoint cannot be cancelled
  cooperatively; the watchdog rung abandons it without per-value drops
  (timers TC-W4) — the sole exception to SC-P3's exactly-once, recorded
  in the audit manifest as wholesale arena release (AL-D1).
- SC-X5 Cleanup failures vs primary outcome. Ordinary `Err` results
  produced inside cleanup code never replace the primary outcome already
  selected (timers TC-C5); a TRAP inside cleanup converts to `Trap`
  (SC-U1) and outranks all non-trap outcomes.

## 7. `scope{}` / `nursery{}` join (`SC-J*`)

- SC-J0 Nursery is scope. `nursery { block }` is an exact alias of
  `scope { block }` (SPEC-0001 Ownership: "`scope{}`/`nursery{}` join
  before cleanup"): identical join protocol, auto-join, spawn-order error
  selection, handle binding, and arena lifetime. Spelling decides
  nothing (both spellings are accepted in v1; the formatter canonicalizes
  to `scope`). A `nursery` carries no separate semantics; it is the
  same construct (grammar production and canonical spelling are DLOG
  items, §12). Nesting either spelling inside the other nests two
  ordinary structured scopes.
- SC-J1 Join protocol (normative order at any scope exit):
  1. Close the scope: no new `spawn` may register after host-body exit
     begins (a spawn racing exit is impossible in the cooperative model;
     statically, spawns are lexical inside the body).
  2. Determine the primary outcome candidates: host-body outcome
     (sealed tail, or its `fail`/`?`/`return` error), trap/watchdog
     outcomes of any child, and undelivered child errors.
  3. If a primary error/trap already exists (body error, or the first
     undelivered child error found by joining in spawn order), cancel
     every not-yet-finished sibling; each cancelled sibling unwinds its
     own stack (SC-X4) and is joined for cleanup. Their additional
     errors are suppressed but audit-recorded.
  4. Auto-join every unjoined handle. Handles join in SPAWN ORDER for
     error selection: the first undelivered child `Err` in spawn order
     wins (SPEC-0001 Async); completion order is irrelevant.
  5. Only after ALL children have finished (each child's stack fully
     unwound by its own join/return): handle tentative-slot replacement
     (SC-J3), then pop the scope HOST frame's entries LIFO.
  6. Deliver the scope outcome. Host-frame cleanup therefore observes a
     quiesced scope: no task can reach host locals any more (cf.
     allocator AL-Q1 `ScopeJoin`).
- SC-J2 Outcome precedence at join (adapted from timers TC-C5):
  trap > watchdog abort > first undelivered child `Err` (spawn order,
  when the host outcome is a success/tentative seal) > host-body `Err`
  already in motion (`fail`/`?`/return-`Err` — it seals before the join
  and is never replaced by an undelivered child error) > cancelled >
  success tail. Explicitly joined child errors are host-delivered at
  their `join()` call sites and never re-selected here. A deadlock
  outcome from a join (concurrency spec) occupies the child-`Err` rank
  of its handle.
- SC-J3 Tentative seals at scope fallthrough. The host tail value is
  sealed into a tentative slot before the join (its origin entries are
  disarmed, SC-R1). If step J1.4 selects a child error, the tentative
  value's drop runs at the replacement point — after all sibling cleanup,
  before host-frame entries — and the child error is sealed instead. On
  success, the slot survives host-frame cleanup untouched (SC-R1) and is
  delivered after the frame pops. The same replacement applies to a
  `return Ok(v)` sealed from inside the scope (SC-R algorithm step 3):
  the sealed return is dropped at replacement and the fn receives the
  child error.
- SC-J4 Handles. `Handle<T>` values are bound to the scope activation
  that owns the spawn: they MUST NOT escape the scope (returned, stored
  into a longer-lived place, sent out), be joined twice, or be used after
  scope exit (E-SCOPE-006). `spawn` with no enclosing
  `scope{}`/`nursery{}` activation is E-SCOPE-005. A spawned task's own
  stack is independent: its frames, defers, and traps never pop parent
  entries directly; only its sealed outcome crosses the join (SC-R4,
  allocator AL-D2).
- SC-J5 Control crossing a scope. `return`/`fail`/`?`/`break`/`continue`
  inside a scope body targeting an enclosing fn/loop are legal: the exit
  seals (SC-R), then each crossed scope joins (J1) before its frame pops,
  innermost scope first. The same statements inside a `spawn{}` task
  body target only the task's tail value — `return` there does not exit
  the enclosing fn and is E-SCOPE-014 (use the tail expression).
  `break`/`continue` inside `spawn{}` targeting a parent loop are
  likewise E-SCOPE-014.
- SC-J6 `shield{}` inside tasks. A task in `shield{}` is not cancelled
  mid-shield (SC-X3); the scope join waits for the shield to exit and
  its checkpoint to deliver cancellation. Join-before-cleanup (J1.5)
  is unaffected: host cleanup still runs only after the shielded
  sibling finishes.

Trace shape for J1 (spawn order beats completion):

```
scope {                       // host frame: defer "host-defer"
    defer { trace("host-defer"); }
    let h1 = spawn { Err("e1") };
    let h2 = spawn { Err("e2") };
    Ok(())
}
```

Outcome: `Err("e1")` (first in spawn order); both children fully
cleaned; then `host-defer` runs. If the host body instead ends
`fail "host"`, the outcome is `Err("host")` and `e1`/`e2` are suppressed
(audit-recorded only).

## 8. Comptime scope (`SC-CT*`)

- SC-CT1 Same stack, compile-time clock. A `comptime fn` activation,
  const-decl initializer evaluation, and const-argument evaluation run
  on a comptime cleanup stack with identical rules: block frames,
  shadowing (SC-SH), per-iteration loop frames (SC-LP), LIFO interleaved
  drops/defers (SC-L), sealing into the evaluated result (SC-R). Drops
  and defers execute at COMPILE time, in the same trace order they would
  at runtime; they emit no runtime code.
- SC-CT2 Materialization is the only escape. A comptime value crosses to
  runtime ONLY by materialization as a constant (const type argument,
  `const` initializer result, comptime-evaluated array shape/length):
  the value seals into the constant, the comptime frames then pop
  (dropping comptime copies), and runtime code sees only the materialized
  representation — no runtime drop entry is created for the comptime
  original. A comptime value stored into a runtime place, or a comptime
  fn invoked with runtime arguments, is E-SCOPE-009.
- SC-CT3 Purity. Comptime evaluation may call only comptime-callable fns
  and may not use runtime effects (`Suspend`, `ThreadSpawn`, IO/clock/
  env atoms, channel ops) or reference runtime places; violations are
  E-SCOPE-009. Cleanup entries in comptime code obey the same restriction
  (a comptime `defer` may not capture a runtime place).
- SC-CT4 Limits unwind cleanly. Fuel (1,000,000), depth (256), and alloc
  (≤64MiB/eval) limits (SPEC-0001 Comptime) are charged to the comptime
  stack; hitting any limit — or trapping in comptime code or in a
  comptime defer/drop during its unwind — aborts evaluation with the
  partially built constant discarded and all comptime frames unwound
  LIFO (entries run where safe; a trap inside comptime cleanup is
  reported as the same E-SCOPE-010 diagnostic naming the first trap
  site, never a runtime double panic). No code is emitted for the failed
  evaluation.
- SC-CT5 Nested comptime inside runtime. A const argument evaluated
  inside a runtime fn (e.g. `chan<T>(capacity: N)`) runs its comptime
  stack to completion (cleanup included) before the runtime operation
  executes; comptime cleanup side effects are compile-time only and
  never interleaved with runtime traces.

## 9. Globals: reverse-init drop, orderly paths only (`SC-G*`)

A global is a top-level owned initializer (canonical surface TBD, §12;
`const`-decl form in GRAMMAR §3.4) whose sealed value lives in program
static storage. All globals together form the single global stack,
bottomed at program startup.

- SC-G1 Initialization order. Globals initialize in deterministic order:
  module dependency (topological) order, then declaration order within a
  module. Each initializer runs to completion and seals into its slot;
  the global's drop entry pushes in COMPLETION order. An initializer may
  read only globals already sealed (earlier in this order); reading a
  later/unsealed global or an initialization cycle is E-SCOPE-011.
  Initializers run in the startup scope: comptime-pure code plus earlier
  globals plus declared startup-safe constructors; general runtime-
  effect calls are E-SCOPE-012.
- SC-G2 Reverse-init drop on orderly exit. On ORDERLY program completion
  — `main` returning any value (`Ok`, `Unit`, or `Err`) after its
  activation (and therefore every structured scope/task) has fully
  unwound — the global stack pops in strict REVERSE initialization
  order (last sealed, first dropped), each entry exactly once, before
  process exit. This is the only path that drops globals at shutdown,
  and it runs single-threaded at quiescence (allocator AL-Q1d) with no
  task able to reach global storage.
- SC-G3 NO global drops on non-orderly paths. On trap exit 101 after
  startup (including single-panic unwind of `main`), on double-panic
  abort (SC-U2), on watchdog abandonment of the root activation, and on
  external termination, surviving globals are NOT dropped: activation
  defers/drops may have run (SC-U1), but the global stack is abandoned
  to the OS and the audit manifest records `GlobalsDropped=0` with the
  reason. Rationale: global drop glue may assume a live scheduler and
  fully-initialized statics; failure teardown must not re-enter it.
- SC-G4 Startup failure is orderly for the initialized prefix. If a
  global initializer traps/fails during startup, already-sealed globals
  drop in reverse order (SC-G2 order over the prefix), uninitialized
  globals get no entry, `main` never runs, and the process exits 101.
  A trap inside a global drop at SC-G2/G4 teardown stops the remaining
  global drops (first trap wins; exit 101, audit `GlobalDropTrap`) —
  continuing could cascade through statics whose invariants the trapping
  drop may have broken.
- SC-G5 Comptime constants are not globals. A `const` whose value fully
  materializes at compile time (SC-CT2) and owns no startup backing
  creates no global-stack entry and no shutdown drop. Only globals with
  runtime-sealed backings participate in SC-G1..G4.

Order trace (SC-G2): init `g1, g2, g3` → `main` runs, `main`'s own
defers/drops complete → shutdown drops `g3, g2, g1`.

## 10. Diagnostics (`E-SCOPE-*`)

| Code | Meaning | Stage |
|---|---|---|
| E-SCOPE-001 | Borrowed capture escapes its block: closure/task/store retains `&local` past the defining block frame (SC-P2) | CL-1 |
| E-SCOPE-002 | Pending-`defer` capture invalidated: captured place moved, move-assigned over, or incompatibly mutably borrowed between registration and pop; includes moving a captured place into a sealed exit value under a live defer (SC-L2, SC-R2) | CL-1 |
| E-SCOPE-003 | Control exits a `defer` body: `return`/`fail`/`break`/`continue` or `?`-propagation targeting outside the defer (SC-P5) | CL-1 |
| E-SCOPE-004 | Exit value borrows a place dropped during unwind (`return &local`, tail borrow), or names the sealed slot from cleanup (SC-R3) | CL-1 |
| E-SCOPE-005 | `spawn{}` with no enclosing `scope{}`/`nursery{}` activation (SC-J4; GRAMMAR §8 E2004-class) | CL-1 |
| E-SCOPE-006 | `Handle<T>` escapes its scope (return/store/send out), is joined twice, or is used after scope exit (SC-J4) | CL-1 |
| E-SCOPE-007 | Forward/self capture: `defer`/closure/init references a name with no binding declared at that point (`defer` before `let`, `let x = x` with no prior `x`) (SC-L2, SC-SH2) | CL-1 |
| E-SCOPE-008 | Loop binding borrowed past its iteration: closure/`spawn` retains `&` of the loop variable/element beyond iteration end (SC-LP2). Legal form: move the element out before iteration end | CL-1 |
| E-SCOPE-009 | Comptime violation: runtime effect/call or runtime place used in comptime evaluation; comptime value escapes except by materialization (SC-CT2/CT3) | CL-1 |
| E-SCOPE-010 | Comptime evaluation exceeds fuel/depth/alloc, or traps (incl. in comptime cleanup); partial constant discarded (SC-CT4) | CL-0 |
| E-SCOPE-011 | Global read before sealing: forward reference to a later global or an initialization cycle (SC-G1) | CL-1 |
| E-SCOPE-012 | Global initializer uses a non-startup-safe runtime effect/call (SC-G1) | CL-1 |
| E-SCOPE-013 | Scope-join error has no delivery channel: an unjoined child `Err` reaches scope exit where the enclosing outcome type cannot carry it (SC-J2) | CL-1 |
| E-SCOPE-014 | Control crosses a task boundary: `return`/`break`/`continue`/`fail` inside `spawn{}` targeting the enclosing fn/loop (SC-J5) | CL-1 |

Verdict rule for the Gate0 corpus (SPEC-0001: verdict + primary code):
illegal fixtures name exactly one primary `E-SCOPE-*` code; a checker
emitting a different primary code, or accepting the program, fails that
fixture. Runtime-outcome fixtures (traps, double panic, global-drop
skipping) are LEGAL programs with pinned `// expect:` exit/trace lines,
in the timers NOVA-T010 precedent.

## 11. Conformance fixtures (in `conformance/`)

Harness: fixture programs emit observable tokens via test-only
`trace("tok")` and fixture-local `Resource(label)` drop glue
(`"<label>.drop"`); headers pin `// expect-trace: a, b, ...` (exact
sequence) and `// expect-exit: 0 | 101`. Single-worker cooperative
scheduling is assumed (SPEC-0001), so traces are exact, never set-equal.

Legal:

| File | Level | Pins |
|---|---|---|
| `legal/SCOPE-legal-01-unified-lifo.nova` | CL-2 | SC-L1/L2/L4: temp, drops, defer interleaved LIFO (§1 example trace) |
| `legal/SCOPE-legal-02-shadowing.nova` | CL-2 | SC-SH1/SH2 + SC-L2: shadowed `old` read by pre-shadow defer, drops after `new` |
| `legal/SCOPE-legal-03-loop-iteration.nova` | CL-2 | SC-LP1/LP2/LP3: per-iteration defer/drop repetition, outer accumulator persists |
| `legal/SCOPE-legal-04-loop-break-continue.nova` | CL-2 | SC-LP4/LP5: iteration frame unwinds on `continue`/`break`, iterable temp drops last |
| `legal/SCOPE-legal-05-return-sealing.nova` | CL-2 | SC-R1/R4: moved locals not dropped in callee; cleanup traces `cleanup, guard.drop`; caller drops returned value once |
| `legal/SCOPE-legal-06-fail-question-unwind.nova` | CL-2 | SC-R5/SC-L: `fail` and `?` exits seal error, frames pop LIFO with defers interleaved |
| `legal/SCOPE-legal-07-return-inside-scope.nova` | CL-2 | SC-J5/SC-R step 3: seal, join innermost scope, host cleanup, then outer frames |
| `legal/SCOPE-legal-08-cancel-shield.nova` | CL-2/CL-3 | SC-X1/X3/X4, SC-J6: `Err(.Cancelled)` at checkpoint, shield cleanup completes before delivery resumes |
| `legal/SCOPE-legal-09-panic-unwind.nova` | CL-2 | SC-U1: single trap runs all remaining defers/drops LIFO, `// expect-exit: 101`, globals untouched |
| `legal/SCOPE-legal-10-double-panic-abort.nova` | CL-2 | SC-U2: trap in defer during panic unwind → abort, remaining entries absent from trace, exit 101, audit `DoublePanicAbort` |
| `legal/SCOPE-legal-11-nursery-join-order.nova` | CL-2/CL-3 | SC-J0/J1/J2: `nursery` ≡ `scope`; first spawn-order error wins over earlier-finishing sibling; host defer after all joins |
| `legal/SCOPE-legal-12-comptime-scope.nova` | CL-1/CL-2 | SC-CT1/CT2/CT5: comptime loop+defer drops at compile time only; materialized const used at runtime with no runtime drops |
| `legal/SCOPE-legal-13-globals-orderly.nova` | CL-2 | SC-G1/G2: init `g1,g2,g3`, main normal exit, drops `g3,g2,g1` after main cleanup |
| `legal/SCOPE-legal-14-globals-skipped-on-trap.nova` | CL-2 | SC-G3/SC-U3: main traps, activation defers run, zero global drop tokens, exit 101 |

Illegal:

| File | Level | Primary code |
|---|---|---|
| `illegal/SCOPE-illegal-01-closure-borrow-escape.nova` | CL-1 | E-SCOPE-001, SC-P2 |
| `illegal/SCOPE-illegal-02-defer-capture-moved.nova` | CL-1 | E-SCOPE-002, SC-L2 |
| `illegal/SCOPE-illegal-03-return-in-defer.nova` | CL-1 | E-SCOPE-003, SC-P5 |
| `illegal/SCOPE-illegal-04-return-borrowed-local.nova` | CL-1 | E-SCOPE-004, SC-R3 |
| `illegal/SCOPE-illegal-05-spawn-outside-scope.nova` | CL-1 | E-SCOPE-005, SC-J4 |
| `illegal/SCOPE-illegal-06-handle-escape.nova` | CL-1 | E-SCOPE-006, SC-J4 |
| `illegal/SCOPE-illegal-07-handle-double-join.nova` | CL-1 | E-SCOPE-006, SC-J4 |
| `illegal/SCOPE-illegal-08-defer-forward-reference.nova` | CL-1 | E-SCOPE-007, SC-L2 |
| `illegal/SCOPE-illegal-09-loop-var-borrowed-by-spawn.nova` | CL-1 | E-SCOPE-008, SC-LP2 |
| `illegal/SCOPE-illegal-10-comptime-runtime-effect.nova` | CL-1 | E-SCOPE-009, SC-CT3 |
| `illegal/SCOPE-illegal-11-comptime-fuel.nova` | CL-0 | E-SCOPE-010, SC-CT4 |
| `illegal/SCOPE-illegal-12-global-forward-reference.nova` | CL-1 | E-SCOPE-011, SC-G1 |
| `illegal/SCOPE-illegal-13-global-runtime-initializer.nova` | CL-1 | E-SCOPE-012, SC-G1 |
| `illegal/SCOPE-illegal-14-join-error-no-channel.nova` | CL-1 | E-SCOPE-013, SC-J2 |
| `illegal/SCOPE-illegal-15-return-inside-spawn.nova` | CL-1 | E-SCOPE-014, SC-J5 |

## 12. DLOG proposals raised by this slice (not edited here)

1. Add `nursery-expr = "nursery" block` to the grammar as an exact alias
   of `scope-expr`, with formatter canonicalization to `scope` (SC-J0);
   reconcile with GRAMMAR §6/§9, which currently has no `nursery`
   production. Removing the alias later is a spelling-only change.
2. Add the global surface syntax (runtime-initialized top-level owned
   values beyond GRAMMAR §3.4 `const-decl`) and the startup-safe
   constructor set for SC-G1; confirm interaction with §3.4 `const`
   (SC-G5 split: comptime-materialized vs runtime-sealed).
3. Ratify `E-SCOPE-001..014` into the NC/INV registry, and the
   `DoublePanicAbort` / `GlobalDropTrap` / `GlobalsDropped=0` audit
   tokens into the runtime manifest schema (SPEC-ALLOCATORS AL-A3 style).
4. Confirm E-SCOPE-013's delivery-channel typing against the concurrency
   slice: which enclosing outcome types (`Result` tail, `Result` fn
   return, explicit `join()` handling) count as a channel for a child
   `Err` at scope exit (SC-J2).
5. Confirm drop-glue effect charging (SC-L5) against the effects slice:
   per-type cleanup effect sets for stdlib types, and whether owning a
   trapping-drop type requires the `panic` atom at the binding site.

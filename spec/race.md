# Nova Concurrency — Races, Happens-Before, Lock Order, Channel Waits, Guard Confinement, WFG Deadlock Abort (v1)

Status: section text for SPEC-0001 synthesis. Cites SPEC-0001 (Async Model B,
Concurrency, Ownership, Effects, Errors rows), `spec/GRAMMAR.md` §3.2/§6,
`spec/SPEC-ALLOCATORS.md` (`AL-D*`/`AL-M*`/`AL-Q*`), `spec/actors.md`,
`spec/parallel.md`, and `spec/timers.md`; does NOT restate their values
divergently. Local IDs `RC-T*` (terminology), `RC-HB*` (happens-before),
`RC-LO*` (lock order), `RC-GC*` (guard confinement), `RC-CW*` (channel waits),
`RC-WFG*` (runtime deadlock abort), `RC-THM*` (theorems). Diagnostics cite
the single registry `spec/DIAGNOSTICS.md` (which later sections MUST NOT
restate divergently): registered codes used here are `NOVA-RACE001..006`
(ParallelSafe, actor isolation, self-deadlock warning), `NOVA-SYNC002`,
`NOVA-EFFECT005/007`, `NOVA-BORROW*`, and allocator `NOVA-A*`; the lock-rank /
guard / WFG meanings in §8 are **proposed append-only additions
`NOVA-RACE007..016`** (next-free numbers per the registry's append rule),
pending the registry amendment in §10. Surface spellings for the synchronized-lock API
(`Mutex<T>`, `Guard<T>`, `rank:`), lock/channel error variants, and the actor
surface are provisional grammar; semantics and diagnostics are normative
regardless of spelling (a grammar rename is mechanical and MUST NOT change
verdicts).

Reconciliation of earlier slices (normative for this section):

- SPEC-0001/GRAMMAR Model B wins over older slice spellings: no `async fn`,
  no `await`, no builtin `Task[T]`/`Future`; tasks are created only by
  `spawn { block }` inside structured `scope{}`, returning a scope-bound
  `Handle<T>` consumed by `handle.join()`. Generics are angle-bracketed
  (`Chan<T>`, `Handle<T>`, `SendOwner<T>`, `Shared<T>`, `Sealed<T>`) per
  GRAMMAR §3.3; square-bracket spellings in `actors.md`/`parallel.md`/
  allocator fixtures are provisional and rename mechanically.
- Effect atoms are the GRAMMAR §3.2 closed set. `spawn {}` charges
  `ThreadSpawn` (there is no `spawn` atom); `join()`/chan send/recv/`select`
  and lock acquisition charge `sync`, plus `Suspend` where the operation
  actually suspends. Older slices' `spawn`/`async`-atom spellings map to
  `ThreadSpawn`/`Suspend` mechanically.
- Scheduling is the SPEC-0001 deterministic single-worker cooperative
  scheduler v1. Words like "thread"/"worker" in older slices (e.g.
  `parallel.md` helping) denote *logical task activations* under that
  scheduler, not OS threads. Happens-before below is a property of logical
  activations and runtime primitive linearizations, independent of which
  physical worker (if any) executes a step.

## 0. Principles (`RC-0*`)

- RC-0.1 Race freedom is a safety property; deadlock freedom is not promised
  in general. §7 states conjectures/proof sketches (conditional on the A-list,
  none discharged by an implementation today; REVIEW P-15) for race freedom
  for conforming programs and for the weaker liveness property that a
  genuinely deadlocked scope is aborted with `DeadlockError` instead of
  hanging (RC-WFG).
- RC-0.2 There are no atomics, no lock-free shared mutable access, no FFI and
  no raw pointers in v1 (SPEC-0001 Stdlib row). Every cross-task mutable
  access is mediated by one of the classifications in RC-HB6: confinement,
  immutable/sealed sharing, a live mutex guard, an ownership transfer over a
  happens-before edge, or a join/quiescence barrier. A future atomic type
  would require a DLOG revising RC-HB before any conjecture here applies to it.
- RC-0.3 Holding a handle is not holding a lock. `Shared<T>`, `ActorRef`
  (§2 of `actors.md`), and `Chan<T>` handles may be used from many
  activations at once; that grants no access to contents/state except through
  the synchronized operations defined below.
- RC-0.4 Effects are the authority boundary. Cross-task synchronized access
  requires `sync` in the acquiring/performing function; a blocking
  synchronization operation additionally requires `Suspend` (RC-LO5, RC-HB9).
  Traps (`panic`) exit 101 regardless of task and are outside every result
  rule below (SPEC-0001 Errors/Numerics).

## 1. Terminology: `Share`/`Transfer` reconciled with `SendOwner`/`Shared` (`RC-T*`)

Canonical allocator modes (SPEC-ALLOCATORS §2): `SendOwner<T>`, `Shared<T>`,
`Sealed<T>`. The legacy spellings are retired in mode position:

| Legacy spelling | Canonical | Semantics (why the legacy name is rejected) |
|---|---|---|
| `Transfer[T]` | `SendOwner<T>` | "Transfer" implies a copy/serialization operation. The semantics are a **move** of unique ownership: no copy, no retained alias (AL-M1). The name ties the mode to the send/move rule. |
| `Share[T]` | `Shared<T>` | "Share" as an imperative implies unrestricted aliasing, including `&mut`. The semantics are synchronized co-ownership only (AL-M2); mutable escape across tasks stays illegal. |
| — (no legacy alias) | `Sealed<T>` | Immutable-after-publication co-ownership (AL-M3). No alias MUST be added. |

- RC-T1 Legacy `Transfer`/`Share` in mode (handle-wrapper) position is
  compile error **NOVA-A002** with a rename hint (SPEC-ALLOCATORS §2). That
  allocator code, not a RACE code, is the primary code for such fixtures.
  The words remain ordinary contextual identifiers elsewhere; only
  mode-position use is diagnosed. Lowercase prose "share"/"transfer"/"send"
  in this section is English: *share* = "make accessible to multiple
  activations" (only via `Shared<T>`/`Sealed<T>`/synchronized types, never via
  a bare `Share` type), *transfer* = "move a `SendOwner<T>`", *send* is always
  qualified by its object (`SendOwner` move, `Chan` send, actor `send`).
- RC-T2 Mode answers "who may hold/access"; domain answers "where the backing
  lives". `Shared` is both (domain AL-D4 in `alloc[Shared]` position, mode in
  `Shared<T>` position); position disambiguates and the namespaces MUST NOT be
  unified (SPEC-ALLOCATORS §2). The domain×mode matrix and its code NOVA-A003
  are unchanged by this section.
- RC-T3 Mode semantics relied on below (restated only as race preconditions):
  - `SendOwner<T>` — exactly one owner. Sending it (spawn argument, chan send,
    return, cross-boundary assignment) **moves** it: source invalidated, no
    copy, no alias/borrow retained (retention = NOVA-A010, which takes
    precedence over generic RACE code R001). Receiver is sole owner and may
    `&`/`&mut` freely.
  - `Shared<T>` — multiple co-owners of one backing; handles are cloned
    explicitly, counts adjust deterministically, last drop frees (AL-D4) or
    is bounded by `ExplicitHeap` destruction (AL-D3). A `Shared<T>` handle
    synchronizes **nothing by itself**: cross-task mutable access to contents
    only through synchronized stdlib types in `!{sync}` functions; sending
    `&mut` into `Shared` contents across a task boundary, or unsynchronized
    mutable access, is **NOVA-A008** (precedence over R001).
  - `Sealed<T>` — immutable after `seal(x)` consumes a `SendOwner<T>`.
    Freely `&`-readable/clonable across tasks with no `sync` requirement;
    mutation/unseal is NOVA-A007, illicit free NOVA-A006. Sealing does not
    change domain (AL-M3): a sealed `ScopeArena` value still cannot escape.
  - Transitions: `SendOwner --seal--> Sealed`; `SendOwner --clone-handle-->
    Shared` (AL-D4/AL-D3 only); `Shared --> Sealed` is NOT a v1 transition;
    `Sealed` clones as `Sealed`; `Shared` clones as `Shared` (AL-M4). No
    transition resurrects a dropped handle or reopens a sealed value.
- RC-T4 Race vocabulary (distinct from the broader "race condition"):
  - *Access*: a read, write, or mutation operation on a place/location,
    including destructor/drop, `free`, `grow`, and the sealing transition
    (mode/state write). A *location* is an abstract object/place/field/byte
    range; accesses to disjoint locations never conflict.
  - *Conflicting accesses*: same/overlapping location, at least one a write.
    Two reads never conflict. Creation of `&mut T` counts as a write access
    to the borrow's extent for the region it is live.
  - *Concurrent*: neither access happens-before the other (RC-HB).
  - *Data race*: conflicting concurrent accesses by distinct activations.
    A *potential* race is a pair the checker cannot prove ordered/classified
    (RC-HB6); an *actual* race is an executed pair that is concurrent.
  - *Race condition* (application-level, e.g. check-then-act) is NOT a data
    race and is NOT excluded by this section: two HB-ordered accesses can
    still compose wrongly. Atomicity of a compound operation requires
    confinement in one activation (actor handler) or one guard critical
    section spanning it (RC-GC).
- RC-T5 A message's mode is its payload's mode. Sending a `SendOwner<T>`
  payload over a chan/spawn/actor moves it (RC-T3); sending a `Shared<T>` or
  `Sealed<T>` payload moves/clones the handle per AL-M4; sending `&mut T` is
  a move of the mutable borrow (sender place invalidated, RC-HB4) and sending
  `&T` publishes read-only access for the borrow's region. There is no
  copying send in v1.

## 2. Happens-before (`RC-HB*`)

Events are executed steps of activations: reads/writes, `spawn`, join return,
chan send-enqueue/recv-dequeue, `select` commit, lock acquire-return/unlock,
actor enqueue/dequeue/reply, scope entry/exit, `par_*` fork/join, cancellation
or deadlock-abort delivery. *Sequenced-before* is program order within one
activation. Happens-before (`HB`) is the least transitive closure of
sequenced-before and the synchronization edges RC-HB2..RC-HB8. HB is acyclic:
every edge goes from an earlier runtime linearization point to a later one.

- RC-HB1 Publication rule. A write sequenced before a synchronization edge is
  visible to accesses sequenced after the edge's receiving end. A write
  *after* the sender's send/spawn/unlock has no such guarantee (RC-HB4 is the
  sharp case). If write W HB read R, and no other write to that location is
  HB-between them, R observes W (per-location coherence in race-free
  executions, RC-THM6).
- RC-HB2 Spawn/join/scope edges.
  - `spawn{}` event HB first event of the child activation; pre-spawn writes
    to values moved/borrowed into the child are visible to the child.
  - Child's last event (completion linearization) HB events after the
    successful/failed `join()` return consuming it. A cancelled/aborted
    child's events up to its abort linearization HB the join outcome and all
    scope-exit processing that observes it (RC-WFG4).
  - `scope{}` entry HB every spawn inside it; completion of the join (or
    auto-join) of *all* tasks in the scope HB events after scope exit. Scope
    exit is therefore a quiescence barrier (allocator AL-Q1b `ScopeJoin`):
    growth/accesses after it are ordered after every in-scope task's
    accesses to joined handles.
- RC-HB3 Lock edges. Guard *unlock* (drop/release linearization, after all
  critical-section accesses) HB the return of the next successful acquire of
  the same mutex, and HB the critical-section events of every later
  acquisition in unlock-to-acquire chain order. Mutex creation HB the first
  acquire. A failed `try_lock` creates no edge to the holder's accesses.
  (Read-write locks, if ever adopted, must declare the analogous edges by
  DLOG; v1's canonical primitive is the exclusive `Mutex<T>` of RC-LO.)
- RC-HB4 Channel edges (bounded `Chan<T>(capacity: N>0 const)` only).
  - The sender's send-commit (enqueue linearization) HB the matching
    receiver's recv-return for that message, and HB the receiver's subsequent
    accesses to the payload. This is the *only* payload-publication edge.
  - Admission edge: a dequeue that frees the slot admitting a blocked send
    HB that send's commit/return. Symmetrically a matched send HB the
    blocked recv it satisfies (covered by the matched-pair edge).
  - Buffered sends do NOT order later sender accesses: after a send returns
    into a free slot the sender may run before the receiver receives. If the
    sender retained any alias to the payload, that program races — which is
    why RC-T5 makes payload sending a move. Receivers' later accesses never
    HB the sender's post-send accesses.
  - Per-channel FIFO: messages dequeue in enqueue order; blocked senders are
    admitted FIFO as slots free; blocked receivers are matched FIFO. FIFO by
    one sender is subsumed by sequenced-before + matched edges.
- RC-HB5 `select` edges. Only the committed arm's operation creates edges
  (RC-HB4 for a chan arm; a lock/actor arm, if adopted, follows RC-HB3/:actor
  edges). Losing arms create no access and no edge; polling readiness is not a
  commit. The fair rotated cursor (SPEC-0001: per-task/site, tie-only
  increment) is sequenced in the selecting task only and creates no HB edge
  to any other task. A `select` with a `_` default where no arm is ready
  commits the default immediately and never blocks (RC-CW3).
- RC-HB6 Actor edges (`actors.md`, stdlib adoption by DLOG). Enqueue
  linearization of `post`/`send`/`ask` HB handler dequeue of *that* message;
  handler completion/reply HB the matching `ask` return; handler failure HB
  every woken asker (`.Failed`/`.Stopped`). A handler dequeue that frees a
  mailbox slot HB the blocked `send`/`ask` it admits. `stop` linearization HB
  every operation woken with `.Stopped`. Per-sender FIFO and per-actor
  sequential handler execution are as in `actors.md` §3/§5.
- RC-HB7 `par_*` edges (`parallel.md`). Events sequenced before the `par_*`
  call HB each element/combine invocation start; each invocation's completion
  linearization HB events after the join return. Helping/cooperation (which
  activation physically runs a segment) is unobservable and creates/removes
  no edges. Nested calls compose transitively.
- RC-HB8 Cancellation/abort edges. A cancellation request HB the
  `Err(.Cancelled)` delivery at the victim's next checkpoint (timers TC-C2);
  delivery is the sole linearization of the aborted operation (value XOR
  cancellation, never both). `shield{}` suppresses *delivery*, never creates
  an edge, and never suppresses traps. Deadlock abort (RC-WFG) edges are
  RC-WFG4.
- RC-HB9 Classification duty (the static race obligation). For every pair of
  potentially conflicting accesses the checker MUST classify at least one of:
  (a) *confined* — one activation at a time by move/`SendOwner`, scope-local
  borrow ending before join, or actor-private state;
  (b) *immutable* — both reads, or contents `Sealed` after a confined writer
  phase published by any HB edge;
  (c) *guarded* — all accesses through live guards of the same mutex
  (RC-LO/RC-GC), giving the unlock→acquire chain of RC-HB3;
  (d) *transferred* — uniqueness re-established in the receiver by an RC-HB2/4/6
  edge with the source invalidated (RC-T5);
  (e) *barrier-separated* — ordered by join/scope-exit/entry or allocator
  quiescence (AL-Q1).
  Unclassifiable cross-task mutable aliasing is **NOVA-RACE007** (proposed,
  §8), unless a more specific code applies first (`DIAGNOSTICS.md` §3.2):
  allocator A002/A007/A008/A010 (RC-T3 precedence), `NOVA-RACE004` (actor
  state shared outside handler), `NOVA-RACE005` (mutable place captured into
  a spawned task), or a `NOVA-BORROW*` row. Immutable captures in `par_*`
  follow `parallel.md` §6 (`ParallelSafe`, `NOVA-RACE001..003`); a mutable
  capture there is
  `NOVA-RACE003` (fixture PI05).
- RC-HB10 `Shared<T>` handle operations themselves (clone/drop counting,
  AL-D4) are runtime-synchronized internal steps, not user accesses to
  contents; they create no user-visible HB edge between holders. Sole-owner
  phases (`LocalOwnership`, AL-Q1a) are classified by (a)/(e), not by the
  handle count reaching one at runtime — growth still needs AL-Q1 proof.

## 3. Locks, guards, and lock-order ranks (`RC-LO*`)

Canonical representative (provisional `std.sync` surface, DLOG-adopted;
semantics normative for *any* synchronized type claiming RC-HB3 edges):

```nova
pub struct Mutex<T> { /* opaque; rank fixed at construction */ }
pub fn Mutex::new(rank: u64 const, value: T) -> Result<Mutex<T>, LockError> !{alloc};
pub fn lock(m: &Mutex<T>) -> Result<Guard<T>, LockError> !{sync, Suspend};
pub fn try_lock(m: &Mutex<T>) -> Result<Option<Guard<T>>, LockError> !{sync};
pub fn Guard::get(g: &Guard<T>) -> &T !{};
pub fn Guard::get_mut(g: &mut Guard<T>) -> &mut T !{};
pub fn release(g: Guard<T>) -> Unit !{};   // consumes guard; drop also releases

enum LockError { .LockOrder, .AlreadyHeld, .Cancelled, .Deadlock(DeadlockError) }
```

- RC-LO1 Exclusivity. A mutex has at most one live guard. Waiters queue FIFO;
  `try_lock` succeeds only if the mutex is free *and* the queue is empty
  (no barging past FIFO waiters), else returns `Ok(None)` and never blocks.
  Guard drop/release is the unlock linearization (RC-HB3), exactly once.
- RC-LO2 Ranks. Every user mutex instance carries one rank: a comptime
  constant positive integer fixed at construction, before publication, and
  immutable thereafter (cloning a `Shared<Mutex<T>>` handle copies the rank
  reference, never changes it). Rank `0` is reserved/invalid. Distinct mutex
  objects that can be held simultaneously MUST have distinct ranks; equal
  ranks are legal only for the same object (which RC-LO4 then forbids
  re-entering). A rank that is a runtime expression, input-dependent, or
  ambiguous between distinct instances is **NOVA-R003**. Internal runtime
  locks (chan buffers, mailboxes, allocator counters, scheduler state) are
  reserved-rank leaf locks: the runtime MUST NOT block on a user resource
  while holding one, and user code cannot acquire them (cf. AL-D5).
- RC-LO3 Increasing acquisition. A task holding guards of ranks
  r1 < r2 < … < rk may acquire only a mutex of rank > rk. Acquiring rank
  ≤ current maximum held rank (including a *different* mutex of equal rank)
  is **NOVA-R002** when provable statically. `try_lock` is exempt from
  *blocking*, not from this rule. Release order is unconstrained by rank
  (guards are released LIFO by the drop stack in practice, RC-GC3), but
  re-acquisition after release is a fresh acquisition judged against the
  then-held set.
- RC-LO4 Non-reentrancy. Acquiring a mutex already guarded by the *same*
  activation (directly or through an aliased handle) is **NOVA-R004** when
  provable; dynamically it returns `Err(.AlreadyHeld)` (RC-LO6) and never
  self-blocks. Contention by a *different* activation is ordinary FIFO wait.
- RC-LO5 Effects and checkpoints. `lock` requires `sync` in the acquiring
  function, plus `Suspend` (it may block; it is a cancellation checkpoint).
  Accesses through a live guard require no per-access `sync`: the
  acquisition charged it. Passing `&Guard<T>`/`&mut Guard<T>` to a same-
  activation helper does not re-charge acquisition, but an exported helper
  that itself acquires must declare `sync`/`Suspend` (missing `sync` =
  `NOVA-EFFECT007`, missing `Suspend` = `NOVA-EFFECT005`; extending those
  rows' operation lists to lock acquisition is §10(1)).
- RC-LO6 Runtime backstop. If rank/reentrancy cannot be proved statically
  (dynamic instance aliasing), `lock` MUST check before blocking and return
  `Err(.LockOrder)`/`Err(.AlreadyHeld)` — primary codes R002/R004 at stage
  CL-2 — rather than block into an order violation. The check is on the
  activation's held-rank set, consulted under the RC-LO2 leaf discipline.
- RC-LO7 What ranks do not do. Ranks order *lock* waits only. A task holding
  a guard and then waiting on a chan/join/actor cycle is prevented
  statically by RC-GC2, and dynamically caught by RC-WFG; ranks alone do not
  prevent channel-only cycles (RC-CW), and no rank discipline makes a
  compound check-then-act across two critical sections atomic (RC-T4).

## 4. Guard confinement (`RC-GC*`)

A `Guard<T>` is the sole capability to access `Mutex<T>` contents. It is
move-only, never `Copy`, never cloneable, and activation-confined:

- RC-GC1 Acquisition confinement. A guard may be returned/moved between
  locals, parameters, and return values *of the same activation* (including
  same-activation helper calls passing `&Guard`/`&mut Guard`), and must be
  dropped/released before that activation crosses a task boundary, suspends
  at a prohibited checkpoint (RC-GC2), returns across a spawn/join boundary,
  or terminates. Task identity never changes hands: a guard is not a
  `SendOwner` (it cannot be sent), not `Shared` (it cannot be cloned), and
  never `Sealed`.
- RC-GC2 No prohibited checkpoint while guarded. While any guard is live in
  an activation, the only permitted blocking operation is acquiring a
  strictly higher-ranked mutex (RC-LO3) or `try_lock`. Prohibited while any
  guard is live: chan send/recv, `select`, `Handle::join()`, actor
  `send`/`ask`/`post`, `sleep`, `par_*` (its join), scope exit — i.e. every
  `Suspend` checkpoint except higher-rank lock acquisition, and every
  `sync` operation that can enqueue-and-wait on another activation. Pure
  computation, `alloc` (failure is `Err(AllocError)`, never a suspension),
  spawning a child (creation is `ThreadSpawn`, not a suspension of the
  parent), and copy-out of values through the guard are permitted. Copy
  values out, release, *then* communicate. Violation is **NOVA-R005**.
  Rationale: a guard held across a chan/join wait makes the holder a
  provider in someone else's wait cycle (RC-CW); forbidding it keeps every
  lock-wait cycle rank-ordered (RC-THM3).
- RC-GC3 Lifetime and release. Guards drop LIFO with the unified drop stack
  (SPEC-0001 Ownership); `release(g)`/`drop` consumes exactly once and is
  the unlock linearization. Use after move/drop/release, double release, or
  releasing on behalf of another activation is **NOVA-R006**. `fail e;`,
  scope unwinding, cancellation delivery, and deadlock abort all drop live
  guards LIFO before the activation's outcome is published (RC-HB2/8).
- RC-GC4 No storage, no escape. A guard MUST NOT be stored in any heap
  container, `Shared`/`Sealed` value, struct field reachable across tasks,
  actor state/message, chan payload, spawn/`par_*` capture, or task result.
  Violation is **NOVA-R006**. Whether a purely local aggregate field counts
  as storage is a checker confinement proof; unprovable = stored = R006.
- RC-GC5 Borrow confinement. `&T`/`&mut T` obtained from a guard must not
  outlive the guard, be stored into heap/shared locations, or be sent across
  a task boundary; the underlying borrow region ends at guard drop
  (region inference, no lifetime syntax). Escaping guard-derived borrows are
  **NOVA-R007**. Copying/cloning the *values* out through the guard before
  release is sequenced-before unlock and is the legal publication path
  (combined with an RC-HB4/6 edge for cross-task visibility).
- RC-GC6 Mutex handles vs guards. `Mutex<T>` itself is ordinarily held as
  `Shared<Mutex<T>>` (or `&Mutex<T>` within a scope) and cloned freely;
  contents `T` are accessed only via guards, or in sole-owner phases behind
  RC-HB9(a)/(e) proof before first publication/after quiescence. Direct
  unsynchronized `&mut` access to guarded contents outside a guard is
  **NOVA-R001** (or NOVA-A008 when the backing is raw `Shared<T>` contents,
  RC-T3). Sealing contents under a guard is not a transition: copy/move the
  value out as `SendOwner<T>`, release, then `seal` (AL-M4).
- RC-GC7 `shield{}` interaction. `shield` suppresses cancellation *delivery*
  only; it neither extends guard confinement nor permits a prohibited
  checkpoint while guarded inside the shield. A deadlock abort interrupts a
  blocked operation even inside `shield` (RC-WFG3), then the remaining
  cleanup runs with blocking attempts failing immediately.
- RC-GC8 Pattern guards (`when`). A `match ... when guard` expression is
  confined to its pattern access: it MUST be pure and non-suspending — no
  lock acquisition, chan/actor/join activity, mutation of captured state,
  or escape of a pattern borrow. Reading `Mutex<T>` contents in a `when`
  guard requires an already-live guard (or a sealed/immutable snapshot);
  the guard expression creates no lock acquisition and no HB edge, and a
  pattern `&mut`/`inout` borrow ends with the arm. Violations of the purity
  part are classified with their operative code (a `NOVA-RACE*` row,
  `NOVA-BORROW003/006`, or `NOVA-EFFECT*` as applicable); the guard keyword
  itself introduces no new primitive.

## 5. Channel wait graph (`RC-CW*`)

Model (bounded chans only, GRAMMAR §6; actor mailboxes are the isomorphic
case per RC-HB6). Runtime state per chan: buffer occupancy `0..N`, FIFO
send-wait queue, FIFO recv-wait queue, `select` registrations. A task is
*blocked* only at a checkpoint (GRAMMAR §6 set plus lock acquire): chan
send on full, chan recv on empty, `select` with no ready arm and no default,
lock acquire on a held mutex, `join()` on an unfinished child, actor
`send`/`ask` on a full mailbox or awaiting reply, `sleep` until deadline.

- RC-CW1 Wait edges (task → task, via a resource):
  - *AND edges* (exactly one enabler): `join` → the child activation; lock
    acquire → the current guard holder; actor `ask` → the actor's handler
    activation; actor `send` slot-wait → the actor.
  - *OR edges* (any one enabler suffices): recv blocked on chan c → every
    live activation registered as a potential sender of c in this scope
    tree; send blocked on full c → every live potential receiver of c;
    `select` → the union over armed arms of their providers (any ready arm
    commits). A task blocked in `select` is therefore an OR-wait over arms;
    a `_` default arm removes the wait entirely (RC-CW3).
  - Provider sets are runtime-maintained registrations (chan endpoint
    holders in the scope component) and statically over-approximated where
    the checker can; both MUST over-approximate the true enablers or RC-WFG
    may false-positive. Hence RC-CW4 confinement.
- RC-CW2 Closed sets and deadlock. A nonempty set S of blocked activations
  is *closed* iff for every task in S: every AND provider is in S (or
  terminated), and every OR wait has all providers in S (or terminated), no
  buffered message/slot satisfies a waiter in S, and no waiter in S has a
  pending external wakeup (timer deadline, requested cancellation, actor
  stop, scope abort). A closed S with no member runnable is a *deadlock*:
  no member can ever execute another step. A cycle in AND edges is closed
  iff additionally no OR alternative leaves S. Transient wait snapshots with
  a runnable provider are not deadlocks (single-worker scheduler will run
  the provider); livelock (runnable but no progress) is not deadlock and is
  outside RC-WFG (watchdog/TC-W territory).
- RC-CW3 `select` discipline. Poll-arms-then-commit: if any arm is ready
  (recv buffer nonempty / send slot free / matched waiter present) the
  rotated-cursor order chooses among ready arms only. `_` default commits
  when nothing is ready. A blocking `select` registers on all armed chans;
  the first committing operation deregisters the others atomically with the
  commit linearization (no half-committed arm, no lost wakeup). Losing arms
  that became ready meanwhile simply remain ready for their next waiters.
- RC-CW4 Endpoint confinement. `Chan<T>` handles and `ActorRef`s are
  exchanged only between activations of one structured scope tree (GRAMMAR
  §6; `actors.md` §2 scope-bound refs), and `Mutex<T>` handles form one
  scheduler-known component per shared instance. Storing a chan/actor
  endpoint in a heap/`Shared` location reachable by unregistered external
  activations, or otherwise creating a potential provider/waiter the runtime
  cannot register, is **NOVA-SYNC002** (registry: scope-bound handle escapes
  its scope; theorems RC-THM4/5 assume registration completeness, A6).
- RC-CW5 Static closed cycles. Two tiers, per the registry:
  - *Obvious self-deadlock* (handler `send` to its own full mailbox, or
    `ask` to itself; `actors.md` §7) is **NOVA-RACE006**, a CL-3 *warning*
    (registry §6.7): the program verdict stays legal, `primary_code` is
    null (`DIAGNOSTICS.md` §3.2), and if it closes at runtime RC-WFG aborts.
  - *Provably closed general cycles* — the checker proves a wait closed
    with no provider outside the cycle and no buffer/state that can open it
    (e.g. two confined tasks, each blocked receiving on the other's chan,
    buffers provably empty, no other registered sender) — MUST be rejected
    with **NOVA-RACE008** (proposed, §8). A merely *potential* cycle (buffer
    may be nonempty, another provider may exist) is admitted and, if it
    closes at runtime, RC-WFG aborts it. Upgrading the self cases from
    RACE006-warning to RACE008-error needs a registry severity amendment
    (§10(2)); until then RACE006 governs them.

## 6. Runtime WFG deadlock detection and youngest-victim abort (`RC-WFG*`)

The runtime maintains the RC-CW wait-for graph (WFG) as part of scheduler
state; every block/wake transition updates it at the operation's
linearization point. Detection is scheduler-serialized, so the graph is
always a consistent snapshot.

- RC-WFG1 Trigger. Run closed-set detection whenever a transition leaves a
  scope component with **no runnable activation and no pending external
  wakeup** (nearest timer expiry counts as pending: advance time to it, do
  not abort). If blocked activations remain and none is runnable, a closed
  set exists iff every blocked activation's providers are blocked/terminated
  (RC-CW2); compute the closed set S (least fixed point: start from blocked
  tasks, iteratively remove any task with a *live* provider outside S, a
  buffered state satisfying it, or a pending wakeup — terminated providers
  count as closed, since no enabler remains; the remainder is closed).
- RC-WFG2 Victim choice. Each activation carries a unique, monotonically
  increasing `spawn_seq` assigned at its creation linearization (root = 0;
  scope children, actor tasks, and logical `par_*` element activations in
  canonical creation order). The victim is the activation in S with the
  **largest `spawn_seq`** — the youngest. Ties are impossible. With several
  disjoint closed sets, the globally youngest member of any closed set is
  aborted first; choice is deterministic under the deterministic scheduler.
- RC-WFG3 Abort linearization. Aborting the victim is atomic w.r.t.
  scheduler state and happens *before* any other step:
  1. its pending registration (lock queue, chan wait/select registration,
     mailbox wait, join wait) is removed; the blocked operation commits
     nothing — a blocked send has not enqueued (payload dropped with the
     activation), a blocked recv/select has dequeued nothing, a blocked
     lock was not acquired, a blocked join consumed no result;
  2. the activation unwinds: live guards drop LIFO (unlock edges RC-HB3 to
     FIFO waiters), `defer`/drops and `shield{}` cleanup run, and any
     blocking attempt during abort-unwind returns `Err(DeadlockError.Cycle)`
     immediately instead of blocking (RC-GC7);
  3. the victim's outcome is `Err(DeadlockError.Cycle)` delivered through
     its `join()`/scope outcome (below); a trapped cleanup supersedes it
     with exit 101 (timers TC-C5 precedence still applies).
  Messages already committed (buffered chan sends, completed actor replies)
  remain committed; abort never retracts an HB-published message.
- RC-WFG4 Outcome propagation.
  - The victim cannot catch-and-retry the aborted operation: its activation
    is terminated, not merely woken. Its joiner (if blocked on it, an AND
    edge) becomes runnable and receives the `Err`; other waiters are
    admitted by the released guards/slots in FIFO order.
  - If the victim is an actor handler activation, the actor terminates as
    in handler failure (`actors.md` §5/6): the current asker and standing
    queued askers receive `Err(.Failed(DeadlockError.Cycle))`, queued
    `post`/`send` drop, space-waiters wake `.Stopped`, later ops `.Stopped`.
  - At scope join, deadlock outcomes are non-cancellation child errors for
    primary-outcome selection (SPEC-0001: first undelivered error in spawn
    order wins among child errors; all victim payloads are the same
    `.Cycle`, so the choice is unobservable). Cancellation requested before
    the abort linearization wins for that activation instead (it was
    excluded from S by RC-WFG1) — exactly one outcome per operation.
  - After the abort, the scheduler runs newly runnable activations; if it
    again reaches no-runnable/no-wakeup with a closed set, RC-WFG1/2 repeat
    (next youngest). Each abort strictly reduces live activations in the
    component, so the scope empties or makes progress in finitely many
    aborts (assuming cleanup terminates, A7).
- RC-WFG5 Non-goals of detection. WFG never aborts a task with a runnable
  or timer/cancellation-pending provider set (no false positives under A6);
  it does not detect livelock, starvation/priority inversion (FIFO queues
  bound lock wait by queue length when holders progress), or nonterminating
  computation. `DeadlockError.Cycle` occurrence in a conformance run is
  pinned as **NOVA-R011** (§8); it is a runtime outcome of a checker-accepted
  program, not a compile verdict.
- RC-WFG6 HB of abort. Victim events up to abort HB its joiner/scope-exit
  observers; guard unlocks during unwind HB admitted waiters' acquires; the
  deregistration/abort linearization HB later detection rounds, whose
  remaining members are then admitted via other providers or aborted in a
  subsequent RC-WFG round.

## 7. Conjectures and assumption ledger (`RC-THM*` IDs retained; proof sketches only, REVIEW P-15)

None of A1–A7 is currently discharged by an implementation (no RC-HB9/`ParallelSafe`/WFG checker exists in `src/`), and THM4's never-hang close to assumed progress (A7) → progress concluded. Read every statement below as a conjecture conditional on its listed assumptions, not as a proven theorem. THM1/THM2/THM6 are stated without a completed proof; THM3/THM4/THM5 are proof sketches conditional on A1–A7.

Assumptions (each conjecture lists the ones it consumes):

- A1 *Safe subset.* No FFI/raw pointers/unsafe; ownership/borrow/move,
  allocator matrix, `ParallelSafe`, and actor-confinement rules enforced;
  no checker-invisible aliasing (a `Erased`-forged alias is a contract
  violation: outcomes unspecified; memory safety is a requirement on a
  future checker, not an established property — no checker exists (REVIEW P-15)).
- A2 *Primitive correctness.* Mutex exclusion + FIFO queues (RC-LO1); chan
  matched-pair commit + FIFO admission (RC-HB4); actor sequential handler +
  mailbox linearization (`actors.md`); spawn/join/scope semantics
  (SPEC-0001); guard drop unlocks exactly once. Scheduler serializes all
  primitive state transitions (single logical linearization order).
- A3 *Classification completeness.* Every cross-task mutable access is
  classified per RC-HB9; every `Mutex<T>` content access is via a live guard
  or a proved sole-owner phase (RC-GC6).
- A4 *Rank discipline.* Ranks satisfy RC-LO2/3 for every acquisition
  (statically, or by the RC-LO6 backstop check); internal locks are
  reserved leaf locks (RC-LO2).
- A5 *Guard confinement.* RC-GC1..GC7 hold; in particular no prohibited
  checkpoint while guarded except higher-rank acquisition.
- A6 *Registration completeness.* Every potential provider/waiter of every
  chan/actor/lock in a component is registered (RC-CW1/4); no detached
  tasks; pending timer/cancellation/stop wakeups are scheduler-visible.
- A7 *Progress of the runnable.* The scheduler eventually steps every
  runnable activation; non-blocked steps and abort cleanup terminate
  (no infinite compute, no trap in cleanup); `spawn_seq` is unique and
  increasing (RC-WFG2). (For `par_*`, helping per `parallel.md` §4 is the
  progress mechanism.)

Conjectures / sketches:

- RC-THM1 *Race freedom (conjecture, stated without completed proof).* Under A1, A2, A3 (and A5 for guarded accesses):
  in every execution, every pair of conflicting accesses is HB-ordered;
  hence no data race (RC-T4) occurs. *Sketch:* induction over HB
  construction (RC-HB2..8) and classification cases (RC-HB9): same-activation
  pairs are sequenced; confined pairs cannot both execute (move invalidates
  the source/alternate); immutable pairs do not conflict; guarded pairs lie
  in different critical sections, chained by unlock→acquire edges (or the
  same section, sequenced); transferred pairs are ordered by their
  publication edge with the writer invalidated thereafter; barrier pairs are
  ordered by join/entry edges. (sketch only — no proof claimed)
- RC-THM2 *Guard exclusion (conjecture, stated without completed proof).* Under A2, A3, A5: critical sections of one
  mutex are totally ordered by the unlock→acquire HB chain, and no access to
  the guarded contents occurs outside a live guard except in proved
  sole-owner phases. Corollary: read-modify-write inside one guard is
  atomic w.r.t. the same mutex (application atomicity across *different*
  mutexes/chans is not implied, RC-T4). (sketch only — no proof claimed)
- RC-THM3 *No lock-only deadlock.* Under A2, A4, A5: no deadlock cycle
  consists solely of (holder → higher-rank waiter) lock edges. *Sketch:*
  ranks strictly increase along every hold-and-wait lock edge (RC-LO3); a
  cycle would require r < r. Mixed lock+channel/join/actor cycles remain
  possible dynamically and are RC-WFG's remit. (sketch only — no proof claimed)
- RC-THM4 *Deadlock becomes abort, never hang.* Under A2, A6, A7: if a
  scope component reaches no-runnable with blocked activations and no
  pending external wakeup, RC-WFG aborts the youngest member of the closed
  set; repeating strictly decreases live activations, so the component
  eventually empties or a member runs. A conforming execution therefore
  never hangs in a closed wait; it either progresses or delivers
  `DeadlockError.Cycle` to the victim's join/scope (§RC-WFG4). This is a
  liveness-of-the-runtime property, not a proof that user programs avoid
  deadlock. (sketch only — no proof claimed)
- RC-THM5 *Deterministic victim.* Under A2, A6, A7 (deterministic scheduler):
  `spawn_seq` total-orders activations, detection runs on serialized
  scheduler states, so the victim at each round (RC-WFG2) and hence the
  sequence of aborts is a function of the program and inputs only — replay
  reproduces the same victim and the same `DeadlockError` scope outcome.
  (Which *survivor* succeeds next may depend on A7 scheduling choices in a
  hypothetical multi-worker model; the aborted outcome does not.) (sketch only — no proof claimed)
- RC-THM6 *HB coherence (conjecture, stated without completed proof).* Under A1, A2: HB is acyclic, each primitive
  (mutex/chan/actor/join) is linearizable in its operations, and in a
  race-free execution every read observes the latest HB-preceding write to
  its location consistent with a single interleaving respecting HB and all
  primitive linearizations (sequential-consistency for race-free programs).
  (sketch only — no proof claimed)

Explicit non-theorems (common misreadings this section rejects):
race freedom ≠ absence of application race conditions (RC-T4); lock ranks ≠
channel-deadlock freedom (RC-THM3 scope); `Shared<T>`/`Sealed<T>` handles ≠
synchronization of contents (RC-T3); WFG abort ≠ successful completion
(RC-THM4 gives `DeadlockError`, possibly repeatedly); FIFO ≠ bounded wait
under nonterminating holders (A7).

## 8. Diagnostics — RACE codes (`NOVA-R*`)

| Code | Meaning | Stage |
|---|---|---|
| NOVA-R001 | Potential data race: cross-task conflicting access the checker cannot classify per RC-HB9 (no more-specific A-code applies) | CL-1 |
| NOVA-R002 | Lock-rank inversion: acquiring rank ≤ max held rank (distinct locks, equal rank included) | CL-1 (CL-2 `Err(.LockOrder)` if dynamic, RC-LO6) |
| NOVA-R003 | Missing/ambiguous/dynamic lock rank; rank not a comptime constant fixed before publication, or shared by distinct simultaneously-holdable locks (RC-LO2) | CL-1 |
| NOVA-R004 | Reentrant acquisition of a mutex already guarded by the same activation (provable self-deadlock) | CL-1 (CL-2 `Err(.AlreadyHeld)`) |
| NOVA-R005 | Guard held across a prohibited checkpoint (chan/select/join/actor/sleep/`par_*` while any guard live; RC-GC2) | CL-1 |
| NOVA-R006 | Guard escape: guard sent/stored in heap/shared/message/capture/result, cloned/copied, transferred across activations, or used after drop/release (RC-GC1/3/4) | CL-1 |
| NOVA-R007 | Guard-derived borrow escapes guard lifetime: `&`/`&mut` from a guard stored, sent, or used after unlock (RC-GC5) | CL-1 |
| NOVA-R008 | Statically closed wait cycle: channel/actor/join/lock wait provably closed with no provider outside the cycle (RC-CW5) | CL-1 |
| NOVA-R009 | Missing `sync` (or `Suspend` where blocking) effect for a lock/chan/join/actor synchronized access in this section's operations (RC-LO5/RC-HB9) | CL-1 |
| NOVA-R010 | Unconfined synchronization endpoint: chan/actor/mutex handle escapes its structured scope component so provider/waiter registration is incomplete (RC-CW4) | CL-1 |
| NOVA-R011 | WFG deadlock abort: youngest victim of a closed wait set aborted, `Err(DeadlockError.Cycle)` delivered (RC-WFG); runtime outcome pin, not a compile rejection | CL-2/CL-3 |
| NOVA-R012 | Instrumented race-detector/audit failure: executed conflicting concurrent accesses, or HB/WFG audit inconsistency (contract violation; cf. NOVA-A012) | CL-2 (conformance failure) |

Precedence (exactly one primary code per fixture): allocator-specific codes
win over generic RACE codes for their constructs — legacy mode spelling
NOVA-A002, domain×mode NOVA-A003, arena escape NOVA-A004, non-quiescent
growth NOVA-A005, illicit free NOVA-A006, sealed mutation NOVA-A007, raw
`&mut` escape/unsynchronized `Shared<T>` contents NOVA-A008, user
`RuntimeHeap` NOVA-A009, retained-alias `SendOwner` send NOVA-A010. Within
RACE codes the most specific applies (a guard stored in a message is R006,
not R001; a rank violation is R002 even when the lock is also unranked
statically unprovable — R003 is for the rank's existence/provenance).
Verdict rule (SPEC-0001 Gate0: verdict + primary code): a checker emitting a
different primary code, or accepting an R001..R010 program, fails the fixture;
R011 fixtures are checker-accepted and pin the runtime `DeadlockError` outcome.

## 9. Conformance tests

### 9.1 Fixtures (reserved corpus; headers name verdict + primary code)

Legal (checker-accepted; runtime expectations pinned where shown):

| Fixture | Pins |
|---|---|
| `legal/RACE-legal-01-sendowner-chan-hb.nova` | RC-T3/T5, RC-HB4: parent writes `SendOwner<T>`, sends on chan, receiver mutates; sender invalidated, no retained borrow |
| `legal/RACE-legal-02-sealed-readers.nova` | RC-T3, RC-HB9(b): `Sealed<T>` cloned by two tasks, concurrent reads, no `sync` needed |
| `legal/RACE-legal-03-mutex-leaf-guards.nova` | RC-LO1, RC-GC, RC-THM2: two tasks increment `Shared<Mutex<i64>>` under guards; final value exact under every interleaving |
| `legal/RACE-legal-04-ranked-lock-pair.nova` | RC-LO2/3: ranks 10 then 20 nested in both tasks, leaf critical sections, no checkpoint while guarded |
| `legal/RACE-legal-05-try-lock-fails.nova` | RC-LO1: contended `try_lock` = `Ok(None)`, no wait edge, no spurious `DeadlockError` |
| `legal/RACE-legal-06-scope-join-barrier.nova` | RC-HB2, RC-HB9(e): children read scope borrows; parent mutates/grows only after join (allocator AL-Q1b) |
| `legal/RACE-legal-07-buffered-send-handoff.nova` | RC-HB4: capacity-2 chan, sender continues on independent locals after send returns; receiver observes pre-send writes |
| `legal/RACE-legal-08-actor-ask-hb.nova` | RC-HB6: handler reply HB `ask` return (pins `actors.md` semantics under race HB) |
| `legal/RACE-legal-09-par-immutable-hb.nova` | RC-HB7: `par_map` over immutable captures, element writes HB-visible after join at every budget |
| `legal/RACE-legal-10-wfg-youngest-abort.nova` | RC-WFG, R011: dynamic 3-cycle (endpoints via handles, not statically closed); expect runtime `Err(DeadlockError.Cycle)` to youngest victim's scope, others complete (CL-3) |

Illegal (CL-1 checker MUST reject with exactly the primary code shown;
last row is the CL-2 runtime backstop, accepted statically):

| Fixture | Primary | Pins |
|---|---|---|
| `illegal/RACE-illegal-01-legacy-share.nova` | NOVA-A002 | RC-T1: `Share<T>` in mode position (cf. existing `ALLOC-illegal-03`) |
| `illegal/RACE-illegal-02-legacy-transfer.nova` | NOVA-A002 | RC-T1: `Transfer<T>` in mode position (cf. existing `ALLOC-illegal-02`) |
| `illegal/RACE-illegal-03-shared-mut-escape.nova` | NOVA-A008 | RC-T3 precedence: `&mut` into `Shared<T>` contents sent across task boundary |
| `illegal/RACE-illegal-04-unclassified-mut-capture.nova` | NOVA-R001 | RC-HB9: cross-task `&mut` capture with no classification (spawn and parent both reach the place) |
| `illegal/RACE-illegal-05-rank-inversion.nova` | NOVA-R002 | RC-LO3: acquire rank 10 while holding rank 20 |
| `illegal/RACE-illegal-06-dynamic-rank.nova` | NOVA-R003 | RC-LO2: rank taken from a runtime input |
| `illegal/RACE-illegal-07-reentrant-lock.nova` | NOVA-R004 | RC-LO4: same activation locks one mutex twice |
| `illegal/RACE-illegal-08-guard-across-recv.nova` | NOVA-R005 | RC-GC2: chan recv while a guard is live |
| `illegal/RACE-illegal-09-guard-sent-on-chan.nova` | NOVA-R006 | RC-GC1/4: guard as chan payload |
| `illegal/RACE-illegal-10-guard-borrow-escapes.nova` | NOVA-R007 | RC-GC5: `&mut T` from guard stored in a shared struct |
| `illegal/RACE-illegal-11-self-ask-cycle.nova` | NOVA-R008 | RC-CW5: actor handler `ask`s itself (statically closed) |
| `illegal/RACE-illegal-12-missing-sync-effect.nova` | NOVA-R009 | RC-LO5: `lock` in a fn without `sync`/`Suspend` |
| `illegal/RACE-illegal-13-chan-escapes-scope.nova` | NOVA-R010 | RC-CW4: chan stored in `Shared` heap reachable outside the scope tree |
| `illegal/RACE-illegal-14-dynamic-rank-runtime.nova` | NOVA-R002 (CL-2) | RC-LO6: checker-open dynamic aliasing; expect runtime `Err(.LockOrder)` (header pins stage CL-2) |

Runtime/audit pins (no additional `.nova` verdict): RACE-legal-10 pins
NOVA-R011; instrumented builds run the legal corpus under the CL-2 race
detector expecting no R012 report (an R012 report on any checker-accepted
fixture fails A1/A3 implementation conformance, not the fixture).

### 9.2 Algorithmic test obligations (checker/runtime unit level)

- HB closure: transitivity through spawn→chan→join→lock chains; losing
  `select` arms contribute no edge (RT-HB-select); buffered sender's
  post-send accesses are NOT HB-after receiver's accesses (RT-HB-buffered —
  the pair must be classified by move-invalidation, not by the chan edge).
- Rank checker: equal-rank distinct locks held together ⇒ R002; same lock
  ⇒ R004; runtime rank expression ⇒ R003; rank order respected after an
  intermediate release ⇒ legal.
- WFG: AND-cycle aborts youngest only; OR-wait with one runnable provider
  never aborts; `select` with one runnable arm-provider never aborts;
  timer-pending waiter never aborts (clock advances); cancellation-pending
  waiter excluded from S; two disjoint cycles abort global-youngest first
  and recompute; self-loop (single closed task) aborts itself; after abort,
  FIFO waiter admitted before any new `try_lock` barges (RC-LO1).
- Replay: RACE-legal-10 run twice under the deterministic scheduler yields
  identical victim `spawn_seq` and identical `DeadlockError` outcome
  (RC-THM5).

## 10. DLOG proposals raised by this slice (for SPEC-0001 amendment, not edited here)

1. Register `NOVA-R001..R012`, adopt a `std.sync` module exporting
   `Mutex<T>`/`Guard<T>`/`LockError`/`DeadlockError` with RC-LO/RC-GC
   semantics, and confirm the `rank:` construction surface and the
   op-specific `Result` wrappers delivering `Cancelled`/`DeadlockError`.
2. Amend `actors.md` §7: provably closed self-waits are checker errors
   (R008) and dynamically closed wait cycles are WFG-aborted (RC-WFG),
   replacing "runtime not required to detect".
3. Confirm endpoint confinement (RC-CW4, R010) for `Chan<T>`/`ActorRef` and
   its interaction with `ExplicitHeap`/`Shared` storage of endpoints.
4. Confirm FIFO admission for mutex wait queues and chan send/recv queues
   (RC-LO1/RC-HB4), and that internal runtime locks are reserved leaf locks
   outside the user rank order (RC-LO2).
5. Confirm the precedence table of §8 (allocator A-codes over generic
   RACE codes) when the NC/INV registry renumbers both families.

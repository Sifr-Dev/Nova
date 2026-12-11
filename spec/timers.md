# Nova Timers / Cancellation / Deadlines (text-only section, v1)

Status: section text for SPEC-0001 synthesis. Cites SPEC-0001 (Concurrency row:
structured `scope{}`, bounded `chan`, fair `select`, cooperative cancellation at
join/recv/send/sleep/select/scope-exit only (`Suspend` checkpoints), `shield{}`
cleanup; Effects row: `ClockRead` atom; Errors row;
Numerics row: checked overflow, never wrap; Ownership row: LIFO drop stack) and
does NOT restate its values divergently. Local IDs `TC-D*` (deadlines), `TC-C*`
(cancellation), `TC-S*` (scoped timers), `TC-T*` (timeout scopes), `TC-R*`
(retry budget), `TC-P*` (periodic), `TC-W*` (watchdog), `TC-V*` (WCET tiers);
diagnostics `NOVA-T001..T010` are provisional pending DLOG renumbering into the
NC/INV registry. Surface spellings (`timeout(d) { }`, `retry(budget:) { }`,
`every(period:, policy:) { }`, `Timer`, `Watchdog`, `wcet[...]` annotations) are
provisional grammar; semantics and diagnostics are normative regardless of
spelling (a grammar rename is mechanical and MUST NOT change verdicts).

## 0. Principles

- TC-0.1 Monotonic only. Every deadline, timer, timeout, periodic tick, retry
  window, and watchdog expiry in v1 is driven by the monotonic clock
  (`std.time`). Wall/system time MUST NOT drive any of them (NOVA-T001); it may
  be read for display/logging only. The monotonic clock never decreases;
  adjustment of the wall clock cannot extend, shorten, or resurrect a deadline.
  Firing is **at-or-after**: a timer/deadline never fires before its instant and
  may fire late (scheduling latency is unbounded in Tier Unbounded, TC-V).
  Resolution is target-defined and queryable: `Instant::resolution()`.
- TC-0.2 Cooperative checkpoint model (SPEC-0001 Concurrency). Cancellation is
  delivered only at checkpoints (TC-C1). Pure computation observes nothing; a
  task that never reaches a checkpoint is never cancelled cooperatively — that
  case belongs to the watchdog (TC-W), not to deadlines.
- TC-0.3 Determinism under test. CL-2 conformance runs under an injected fake
  monotonic clock (`ManualClock`, test harness / `std.test` only): `advance(d)`
  moves monotonic time forward by `d` and fires due timers in
  `(deadline, registration sequence)` order. Conformance asserts tick counts,
  attempt counts, and event order — never wall-clock milliseconds (SPEC-0001
  Performance row: cite budget IDs, never bare ms).
- TC-0.4 Effects. Reading the clock, arming/waiting on timers, timeout/retry/
  periodic constructs, and feeding a watchdog require the `ClockRead` effect;
  spawning the tasks they govern additionally requires `ThreadSpawn` (SPEC-0001
  Effects row). A fn using them without `ClockRead` is NOVA-T008. There is no
  un-effected ambient authority to read time.

## 1. Clock, durations, deadlines (`TC-D*`)

Types (provisional spellings, shapes normative):

```nova
pub struct Duration { /* non-negative span, opaque */ }
pub struct Instant  { /* monotonic point, opaque, Copy */ }
pub struct Deadline { /* wrapper over Instant, Copy */ }

pub fn now() -> Instant !{ClockRead};
pub fn Instant::resolution() -> Duration !{ClockRead};
pub fn Duration::from_nanos(n: u64) -> Result<Duration, TimeError> !{};
pub fn Duration::from_millis(n: u64) -> Result<Duration, TimeError> !{};
pub const fn Duration::millis_const(n: u64) -> Duration; // const contexts only; overflow = CL-0 error
pub fn Instant::checked_add(self, d: Duration) -> Result<Instant, TimeError> !{};
pub fn Instant::saturating_add(self, d: Duration) -> Instant !{};
```

Errors: `enum TimeError { .Overflow }`. `enum CancelError { .Cancelled,
.DeadlineExceeded, .WatchdogExpired }` (shared vocabulary of TC-T/R/P/W
outcomes; `.WatchdogExpired` is raised only by TC-W4).

- TC-D0 Constant durations. Where a `Duration` is required in a const
  context (WCET budgets, const retry/periodic parameters), use
  `Duration::millis_const(n)`: unrepresentable values are a CL-0 compile
  error, never a runtime `Err` and never a wrap. Runtime construction uses
  the checked `Result` constructors above.
- TC-D1 No bare arithmetic on `Instant`. `Instant + Duration` is ill-formed
  (NOVA-T009): overflow behaviour must be chosen explicitly via `checked_add`
  (Err on overflow, never wrap — SPEC-0001 Numerics) or `saturating_add`
  (clamps to the maximum representable instant; the caller asked for clamping).
  Duration construction from components is checked (`Result`, `.Overflow`
  when the nanosecond count is unrepresentable).
- TC-D2 A `Deadline` is an `Instant` with intent. Only monotonic sources
  produce one: `now().checked_add(d)?`, timer/periodic tick instants,
  effective-deadline queries. There is no conversion from wall time to
  `Deadline`/`Instant` in v1 (NOVA-T001 is precisely this attempt).
- TC-D3 **Min-inheritance (core rule).** Each task execution path carries a
  stack of installed deadlines. The **effective deadline** at any point is
  `min` over the whole stack (absent entry = unbounded, represented `None`):

  ```
  effective = min(ambient_stack..., own_install)
  ```

  Installing a deadline can only tighten, never extend: installing a *later*
  deadline than an ancestor is legal but has no effect on the effective value
  (observable only via `effective_deadline()`). There is no API to remove,
  clear, or override an ancestor deadline from inside; leaving the installing
  construct pops its entry and restores the outer value (lexical-dynamic
  extent, LIFO like the drop stack).
- TC-D4 Inheritance points.
  - `spawn`: the child's initial stack is `[parent_effective_at_spawn]` —
    a snapshot of the *value* at the spawn instant. Later pushes by the
    parent do not change the child's value; a tighter ancestor *construct*
    (timeout scope, TC-T) still cancels the child through the cancellation
    signal (TC-C2), which is distinct from the deadline value.
  - Nested `timeout`/`retry`/`periodic`/`watchdog` installs push one entry
    each (TC-T1/R/P/W); the effective value is the min of all of them.
  - `handle.join()` (a `Suspend` checkpoint): the joiner's effective deadline
    governs the *join suspension*, not the joined task. If the child's earlier
    deadline fires first, the child finishes with its own
    `Err(.DeadlineExceeded)` and `join()` yields that; if the joiner's fires
    first, `join()` yields `Err(.DeadlineExceeded)` for the joiner (the child
    is cancelled via its scope, TC-C2). Timer `wait()` suspensions follow the
    same rule (TC-C1, TC-S3/S4).
  - `chan` send/recv and `select`: the blocking operation's deadline is the
    effective deadline at operation entry, rechecked at wakeup (TC-C3).
    `remaining()` returns `Option<Duration>`: `None` if unbounded,
    `Some(0)` once passed. `effective_deadline()` returns
    `Option<Deadline>` similarly. Both are pure queries, not checkpoints.
- TC-D5 Already-passed deadlines. If the effective deadline is at-or-before
  `now()` when a checkpoint (or a timeout/retry/periodic construct, TC-T2) is
  entered, the operation fails immediately with `Err(.DeadlineExceeded)`
  (`.Timeout` outcomes are spelled `.DeadlineExceeded` in `CancelError`)
  without blocking. A `select` first polls already-ready branches in rotated
  cursor order (SPEC-0001 fair select); only if none is ready does the
  passed-deadline check fire. The outcome is deterministic, never a spurious
  block, never a busy return of a not-ready branch.

## 2. Cancellation model (`TC-C*`)

- TC-C1 Checkpoints (`Suspend` checkpoints) — the only points where
  cancellation/deadline expiry is delivered: `handle.join()` (task) and timer
  `wait()`, `sleep`/`sleep_until`, blocking `chan` send/recv, `select`,
  periodic wait-for-tick, retry backoff. NOT checkpoints:
  pure computation, `effective_deadline()`/`remaining()`/`is_cancelled()`
  queries, timer arm/disarm/rearm (TC-S), watchdog `feed` (TC-W).
- TC-C2 Sources and propagation. Cancellation is requested by: (a) expiry of
  a timeout/retry window (TC-T/R) — scoped to that construct's tasks only;
  (b) abort of an enclosing `scope{}`; (c) watchdog expiry (TC-W4 — rung
  above this model). Requesting cancellation of a scope requests it of every
  task spawned in it and, transitively, of tasks those tasks spawned (the
  structured tree, SPEC-0001: no detached tasks). Parents and siblings
  outside the aborted scope are unaffected. Delivery at a checkpoint of an
  affected task wakes the blocked operation with `Err(.Cancelled)` promptly;
  exactly one outcome per operation (value or cancellation), linearized by
  the runtime at delivery — a completion processed first wins, a cancellation
  processed first wins, never both.
- TC-C3 Stickiness. Once cancellation is requested for an activation, it
  latches: every later checkpoint in that activation returns
  `Err(.Cancelled)` immediately (deadline expiry likewise latches for the
  construct that owns the expired entry). The latch clears only by unwinding
  out of the cancelled activation. `shield { }` (SPEC-0001 cleanup) suspends
  *delivery*: the latch is recorded, checkpoints inside the shield body run
  normally (inner timeout scopes of its own still expire for themselves),
  and delivery resumes at the first checkpoint after the shield exits.
- TC-C4 Tokens. A scope exposes a read-only `CancelToken` borrowable by its
  tasks: `token.is_cancelled() -> bool` (a query, TC-C1). Only the owning
  runtime construct can trigger it; tasks cannot cancel each other, extend
  their own deadline, or forge a token. A token is bound to one scope
  *activation* (generation-guarded, TC-S2): after the activation ends,
  `is_cancelled()` still answers, latched to its final state, and can never
  observe a later activation reusing the storage.
- TC-C5 Join precedence. When a structured construct (timeout scope, retry
  window, `scope{}`) joins its tasks, the primary outcome is selected by
  this order, highest first: **trap (exit 101) > watchdog expiry >
  deadline/timeout expiry > body/child non-cancellation `Err` > cancelled**.
  Cleanup (`defer`/drops, `shield{}`) runs during the join unwind in LIFO
  order (SPEC-0001 Ownership); cleanup failures do not replace a primary
  outcome already selected above them. Cancellation never converts a trap
  or an `Err` into `Ok`, and never manufactures a value.

## 3. Scoped timers + generation guard (`TC-S*`)

A timer is a one-shot registration in the runtime timer queue. Runtime timer
slots are pooled and reused; the guard below is what makes reuse safe.

```nova
pub struct Timer { /* move-only handle, bound to one scope activation */ }
pub fn Timer::after(d: Duration) -> Result<Timer, TimerError> !{ClockRead};
pub fn Timer::disarm(self) -> Unit !{ClockRead};          // consumes handle
pub fn Timer::rearm(self, d: Duration) -> Result<Timer, TimerError> !{ClockRead};
pub fn Timer::wait(self) -> Result<Unit, CancelError> !{ClockRead, Suspend}; // consumed on fire/cancel
enum TimerError { .Capacity, .StaleGeneration, .InvalidDuration }
```

- TC-S1 Scoped lifetime. A `Timer` is bound to the `scope{}` activation (or
  fn activation) that created it. It MUST NOT escape: returned, stored into
  a longer-lived heap, or sent past scope exit/join (NOVA-T002; the timer
  analogue of allocator AL-D1). Dropping the handle without `disarm` disarms
  implicitly (unified LIFO drop stack); leaving the scope disarms every
  surviving timer of that activation after join.
- TC-S2 Generation guard (normative mechanism). Each pooled slot carries
  `(slot_id, generation: u64, activation_id)`. Every arm, rearm, disarm, and
  scope-exit invalidation increments the generation; on generation overflow
  the slot is retired permanently (never reused — fail closed, never wrap
  into a colliding value). Every scheduled wakeup and every handle operation
  carries the generation it was issued under, checked **at delivery/use
  time** against the slot's current generation. A mismatch is a stale wakeup:
  silently dropped by the runtime queue; a stale handle operation returns
  `Err(.StaleGeneration)` and has no effect. Consequence (the ABA pin): a
  timer fired at tick *t*, disarmed, slot reused and rearmed by a new timer,
  can never deliver the *t* wakeup to the new occupant, and a handle from
  the previous occupant can never disarm/fire the new one. Statically
  provable stale uses (use after consuming `disarm`/`wait`) are rejected at
  CL-1 (move rules, NOVA-T003); dynamic staleness (races, activation reuse)
  is the runtime `Err` above.
- TC-S3 Linearization. Arm/disarm/rearm/wait/expiry are linearized by the
  runtime queue. If expiry and disarm race, exactly one is processed first:
  expiry-first ⇒ `wait` returns `Ok(())`; disarm-first ⇒ the wakeup is
  dropped (generation mismatch) and the waiter, if any, is woken with
  `Err(.Cancelled)` by the disarm itself — never a hang, never an `Ok` from
  a disarmed timer. Expiry batching at one tick is ordered by
  `(deadline, registration sequence)` (TC-0.3).
- TC-S4 Capacity. Timer slots for a scope are reserved at `scope{}` entry
  (runtime sites, allocator AL-Q4): arming beyond capacity fails
  `Err(.Capacity)` and never grows the queue mid-scope. `wait` is a
  checkpoint (TC-C1): scope cancellation wakes it with `Err(.Cancelled)`.

## 4. Timeout scopes (`TC-T*`)

```nova
timeout(d: Duration) { body /* -> Result<T, E> */ }
// whole construct: Result<T, TimeoutError<E>> !{ClockRead, ...body effects}
enum TimeoutError<E> { .Overflow, .DeadlineExceeded, .Cancelled, .Failed(E) }
```

- TC-T1 Effect. Entering pushes `min(now + d, ambient)` (TC-D3) for the
  body's dynamic extent, including tasks spawned inside it (their spawn
  snapshot, TC-D4, therefore includes it). `d` may be `0` (TC-T2). The
  entry instant is computed with `checked_add` (TC-D1): on overflow the
  construct returns `Err(.Overflow)` before the body is entered — never a
  silent clamp to "never", never a wrap. Callers who want clamping opt in
  explicitly with `saturating_add` when computing their own deadline.
- TC-T2 Expiry. If the effective deadline is already passed at entry
  (including `d == 0` after min-inheritance against a passed ancestor), the
  body is not entered and the construct returns `Err(.DeadlineExceeded)`.
  Otherwise expiry requests cancellation (TC-C2) of the construct's scope
  only, joins its tasks (cleanup runs, TC-C5), and returns
  `Err(.DeadlineExceeded)` regardless of what cancelled children report.
  If the body completes (`Ok`/`Err`) before expiry is processed at the
  join, that outcome wins (`.Failed(e)` for `Err(e)`); the race is
  linearized once (TC-C2). Outer scope/parent is never cancelled by an inner
  timeout; an inner timeout's `Err` is an ordinary value the outer body may
  handle and continue (subject to the outer's own min-inherited deadline).
- TC-T3 Nesting. Inner timeouts tighten (min) and expire independently:
  inner expiry does not consume or reset the outer deadline, and handling
  an inner `.DeadlineExceeded` does not clear outer cancellation latch
  state (TC-C3) if the outer has also expired.

## 5. Timeout scopes with retry budget (`TC-R*`)

```nova
pub struct RetryBudget { /* validated */ }
pub fn RetryBudget::new(max_attempts: u32, window: Duration, backoff: Backoff)
    -> Result<RetryBudget, RetryError<Unit>> !{};
pub enum Backoff { .Fixed(Duration), .Exponential(base: Duration, cap: Duration) }
retry(budget: RetryBudget) { attempt /* -> Result<T, E> */ }
// whole construct: Result<T, RetryError<E>>
enum RetryError<E> { .Failed(E), .DeadlineExceeded, .Cancelled, .InvalidBudget, .Overflow }
```

- TC-R1 Validation. `max_attempts >= 1` (it counts the first attempt),
  `window > 0`, exponential `cap >= base`. Constant violations are compile
  errors (NOVA-T004); dynamic violations make the constructor (or construct
  entry) return `Err(.InvalidBudget)` before any attempt runs. Backoff base
  or fixed delay larger than the window is NOT invalid — it is clamped by
  TC-R3 to the remaining window.
- TC-R2 One window deadline. The whole sequence — all attempts **and** all
  backoffs — shares a single deadline `min(start + window, ambient)`
  installed at construct entry (TC-D3). There is no per-attempt fresh
  window: a retry can never extend the total bound (entry overflow of
  `start + window` is `Err(.Overflow)` before any attempt, TC-T1). Each attempt's effective
  deadline is the min of window, ambient, and any timeout scope inside the
  attempt.
- TC-R3 Attempt loop (normative order). For attempt `k = 1, 2, ...`:
  1. Entry check: if the window deadline has passed, stop with
     `Err(.DeadlineExceeded)`; attempt `k` is not started and not counted.
  2. Run the attempt. `Ok(v)` ⇒ return `Ok(v)` immediately.
  3. `Err(e)` (via `Err` or `fail e;`): if `k == max_attempts`, return
     `Err(.Failed(e))` (the last error, verbatim). Else if the window has
     now passed, return `Err(.DeadlineExceeded)`. Else sleep the backoff
     delay `min(backoff_k, remaining_window)` via a scoped timer (TC-S);
     `backoff_k` is `Fixed(d)` ⇒ `d`; `Exponential` ⇒
     `min(cap, base * 2^(k-1))`, computed checked/saturating at `cap`.
     Expiry during backoff ⇒ `Err(.DeadlineExceeded)`, no further attempt.
  4. Outer cancellation (TC-C2) during an attempt or backoff stops the loop
     with `Err(.Cancelled)`, superseding `.Failed`. A deadline expiry *of
     the window itself* during an attempt surfaces as `.DeadlineExceeded`
     (the attempt's internal `.Cancelled` is swallowed, not retried, not
     reported as `.Failed`).
- TC-R4 What retries. Only `Err` returns retry. `Ok` returns. Traps
  (overflow/div0/bad shift, exit 101) are never retried and never converted.
  The runtime cannot know whether re-running an attempt is safe (e.g.
  non-idempotent side effects already performed): that judgement is the
  programmer's, and `retry` over a non-idempotent attempt is a programmer
  error, not a runtime fault. v1 has **no jitter** (jitter would require
  the `RandomRead` effect and make traces non-deterministic, TC-0.3): backoff is
  a pure, deterministic function of `(k, budget)`.

## 6. Periodic tasks: absolute schedule + overrun policies (`TC-P*`)

```nova
every(start: Instant, period: Duration, policy: OverrunPolicy) { |tick| body }
// body: tick -> Result<Unit, E>; construct runs until cancelled / body Err / .Fail overrun
enum OverrunPolicy { .SkipMissed, .Coalesce, .CatchUp(max_burst: u64), .Fail }
struct Tick { index: u64, scheduled: Instant, missed_before: u64 }
enum PeriodicError<E> { .InvalidPeriod, .Overflow, .Overrun(first_missed: u64, missed: u64),
                        .Body(E), .Cancelled, .DeadlineExceeded }
```

- TC-P1 Absolute schedule. Tick `k` (k = 0, 1, 2, …) is scheduled at
  `anchor + k * period`, computed from the anchor each time (checked
  multiplication/addition; overflow of a tick instant stops the schedule
  with the TC-D1 error path, never wraps). The next tick is **never**
  `body_end + period`: completion time does not drift the schedule. Waiting
  is `sleep_until(tick_instant)` (a TC-C1 checkpoint) under the ambient
  effective deadline (min-inherited, TC-D3). `period == 0` is
  `Err(.InvalidPeriod)` at entry (constant zero: NOVA-T005). A `start` in
  the past is legal: already-due ticks are counted initially missed and
  handled by the policy at the first scheduling decision (no unbounded
  burst-fire of history, ever).
- TC-P2 Overrun definition. The schedule overruns when a body (or a blocked
  start) ends strictly after one or more not-yet-run tick instants:
  `missed = #{ j : scheduled_j < body_end, j not yet run }` (a tick exactly
  at `body_end` is on time, not missed). The body is never interrupted
  mid-run by overrun (checkpoints only, TC-C1/TC-C2).
- TC-P3 Policies (exactly one, REQUIRED — no default in v1; omission is
  NOVA-T005). After a body completes at `body_end` with `missed > 0`:
  - `.SkipMissed` — run none of the missed ticks; next run is the first
    tick with `scheduled >= body_end`. Missed ticks are counted (`skipped`)
    and never replayed.
  - `.CatchUp(n)` (`n >= 1`, validated at entry; `n == 0` is
    `Err(.InvalidPeriod)`-family entry failure / NOVA-T005 if constant) —
    run up to `n` of the missed ticks immediately, in tick order (the
    earliest missed first, each invoked with its own original `Tick`),
    back-to-back; any remaining missed ticks beyond `n` are dropped and
    counted skipped. Cancellation/deadline is rechecked at the checkpoint
    between burst invocations (TC-C1), so a burst cannot outlive its
    ambient deadline.
  - `.Coalesce` — collapse all missed ticks into ONE invocation carrying
    the *latest* missed tick's `Tick` (freshest sample wins); the other
    `missed - 1` are counted skipped. For sampling/state-tracking bodies.
  - `.Fail` — run no missed tick; terminate the schedule after the
    completing body with `Err(.Overrun{first_missed, missed})`. For bodies
    whose contract is "every tick, on time, or not at all".
  With `missed == 0` all policies behave identically: wait for the next tick.
- TC-P4 Termination and accounting. The schedule ends by: cancellation or
  ambient deadline during a wait (no body runs for that tick;
  `Err(.Cancelled)`/`.DeadlineExceeded`); body `Err(e)` (`.Body(e)`, policy
  does not apply to errors, only to time); `.Fail` overrun (TC-P3); trap
  (exit 101, never converted). Every invocation receives `Tick{index,
  scheduled, missed_before}` where `missed_before` is the cumulative count
  skipped by the policy up to that invocation — accounting is observable in
  the body, not only at termination. Periodic wakeups are scoped timers
  (TC-S): stopping the construct generation-invalidates the pending tick
  registration, so a stale tick wakeup can never invoke a body after the
  construct has ended or after a restart with a new anchor.

## 7. Watchdog: single owner (`TC-W*`)

The watchdog is the non-cooperative rung of TC-C2(c): it exists for tasks
that never reach a checkpoint. It is deliberately *not* a timeout scope.

```nova
pub struct Watchdog { /* move-only owner handle, non-Copy */ }
pub fn watchdog(slot: WatchdogSlot const, timeout: Duration)
    -> Result<Watchdog, WatchdogError> !{ClockRead};
pub fn Watchdog::feed(self: &mut Watchdog) -> Result<Unit, WatchdogError> !{ClockRead};
pub fn Watchdog::disarm(self) -> Unit !{ClockRead};
enum WatchdogError { .AlreadyOwned, .NotOwner, .StaleGeneration, .InvalidTimeout }
```

- TC-W1 Single owner. Each watchdog slot (a const identity, v1 scope:
  process-wide) has at most one armed owner at any instant. `watchdog(slot:
  s, ..)` while `s` is armed returns `Err(.AlreadyOwned)`. The handle is
  move-only and non-Copy: ownership transfers only by move (spawn argument,
  return, assignment — allocator AL-M1 `SendOwner` discipline); the source
  is statically unusable after a move. Cloning, `Shared<Watchdog>`, or
  feeding through a shared/borrowed alias in another task is rejected
  (statically where provable, NOVA-T006; dynamically the runtime token check
  of TC-W2). Two different slots may be armed concurrently.
- TC-W2 Owner token + generation. Creation issues the slot's current
  `(owner_token, generation)` (TC-S2 mechanism). `feed(&mut self)` succeeds
  only if the handle's token is the slot's current owner token; a stale
  handle (previous owner, post-disarm, post-expiry) gets
  `Err(.NotOwner)`/`Err(.StaleGeneration)`, the armed deadline is **not**
  extended, and the rejection is audit-logged (TC-W5). Feeding requires
  `&mut` exclusive access in the owning task; `feed` is O(1) and is not a
  checkpoint (TC-C1).
- TC-W3 Feed semantics. Successful feed sets the expiry to
  `min(now + timeout, ambient_effective_at_feed)` (TC-D3): feeding can
  never extend a watchdog beyond the feeder's own inherited deadline.
  `timeout == 0` is `Err(.InvalidTimeout)` at creation. The feeder is
  expected to feed from a point that proves progress (a checkpoint reached,
  a tick completed), not from a detached timer — a watchdog fed by an
  independent ticker proves nothing about the watched work; runtimes MAY
  audit but cannot prove intent.
- TC-W4 Expiry — scope abort (normative exception to TC-C1). On expiry the
  runtime aborts the owning scope: its tasks are no longer scheduled
  (including inside `shield{}` — shield suspends cooperative delivery,
  TC-C3, not the watchdog), drops/LIFO cleanup run only for tasks that
  reach checkpoints during unwind if the implementation can schedule them;
  a task hung in pure computation is simply never scheduled again and its
  `scope{}`-arena backing is freed wholesale at teardown (allocator
  AL-D1/D6 — classified, not leaked). The joining parent observes
  `Err(.WatchdogExpired)` as the scope's primary outcome (variant defined
  in §1; precedence TC-C5). Expiry never delivers a catchable `Err` into the hung task, never
  resumes it, and fires exactly once per arming.
- TC-W5 Lifetime and audit. Disarm (explicit or by handle drop) releases the
  slot and bumps its generation before the slot can be re-acquired; at owner
  scope exit an armed watchdog auto-disarms after join, so a later
  incarnation always starts from a provable quiescence (allocator AL-Q1).
  Creation, successful feeds (counted, not per-feed logged), rejections,
  expiries, and disarms are events in the runtime audit manifest (allocator
  AL-A2/A3 style) under the fake clock in CL-2 (TC-0.3).

## 8. WCET tiers (`TC-V*`)

WCET claims are tiered by *what is checked and what is guaranteed*. A tier
annotation is a contract about evidence, not a compiler proof of execution
time on arbitrary hardware; budgets cite REF-1/PERF IDs (SPEC-0001
Performance row), never bare milliseconds as a claim.

| Tier | Spelling (provisional) | Contract |
|---|---|---|
| WCET-0 `Unbounded` | (absent — default) | No timing claim. TC-D/S/T/R/P/W semantics still hold functionally; firing may be arbitrarily late. |
| WCET-1 `Declared` | `wcet[Declared(budget: Duration const)]` | Author-stated active-execution budget, structurally checked (TC-V1) and measured in CL-2 audit (TC-V2). Exceedance does **not** alter control flow (enforcement, if wanted, is a `timeout` scope). |
| WCET-2 `Verified` (provisional spelling; semantics = `EvidenceRecorded`, REVIEW P-18) | `wcet[Verified(budget: Duration const)]` | Declared checks + restricted subset (TC-V3) + attached evidence record (TC-V4). This is structurally restricted + corpus-measured evidence, **not** a WCET proof and not a worst-case bound; as a bound it is UNVERIFIED (empirical corpus maximum, structural sum charges 0 for `Unbounded` callees). Exceedance at runtime is a trap, exit 101 (fail-stop, like overflow), in a conforming implementation — no WCET checker/auditor exists in `src/` today. |

- TC-V1 Structural check (CL-1, both annotated tiers). The budget is a
  const `Duration > 0` and `>= Instant::resolution()` for the target. The
  annotated call graph MUST be acyclic (recursion, direct or mutual, is
  NOVA-T007 in either annotated tier, v1). For a `Declared`/`Verified` fn,
  the checker computes a structural bound over its static call graph:
  sequential calls sum, branches take the max; a call to an annotated callee
  charges that callee's whole budget; a call to an `Unbounded` callee
  charges 0 to the *structural* sum but is recorded — annotation users are
  warned that the structural bound then covers only the annotated subgraph.
  If the structural bound exceeds the fn's own budget: NOVA-T007.
- TC-V2 Declared runtime accounting (CL-2). Instrumented builds measure
  *active* monotonic execution per annotated activation, excluding time
  blocked at `Suspend` checkpoints (`join`/`recv`/`send`/`sleep`/`select`,
  timer `wait`) (waiting is not executing).
  Exceedance is recorded in the conformance/audit manifest with site and
  measured value; it changes no return value. A `Declared` budget is a
  measuring stick, a `timeout(d)` is the enforcer — conflating them is a
  category error this section exists to prevent.
- TC-V3 Verified subset (CL-1). In addition to TC-V1: no `spawn` (scheduling
  latency is not in the model), no blocking `Suspend`-checkpoint waits
  (`join`/`recv`/`send`/`sleep`/`select`, timer `wait`) (timer
  arm/disarm/rearm and watchdog `feed` are permitted — O(1) runtime ops,
  TC-S4/TC-W2), no `alloc` effect (only already-reserved capacity, allocator
  AL-Q4), every loop statically const-bounded, no unbounded `while` on
  runtime data. A `Verified` fn used as a periodic body MUST have
  `budget <= period` (else NOVA-T007: the schedule cannot be honoured at
  the claimed tier — TC-P policies still apply functionally at lower tiers).
- TC-V4 Evidence. A `Verified` (EvidenceRecorded) annotation is complete only with an evidence
  record in the build manifest: target (REF-1 class), budget, measured
  worst observed over the conformance corpus, and corpus identity. Checker
  (CL-1) enforces TC-V1/V3 shape; the auditor (CL-2) fails the build if the
  record is missing or its recorded worst exceeds budget — statically
  unproven tiers MUST NOT silently pass as `Verified`. "Worst observed over
  the corpus" is an empirical maximum, not a worst-case bound, and no
  checker/auditor implementing TC-V1–TC-V4 exists today, so the tier is
  UNVERIFIED as a bound (REVIEW P-18). Runtime exceedance
  of a `Verified` budget on a conforming REF-1-class target is a trap
  (exit 101): the tier's contract was violated, fail-stop over corrupt
  timing assumptions.
- TC-V5 Timer operations' own cost class. Arm/disarm/rearm/feed and the
  runtime's expiry processing are O(1) bounded operations in every tier
  (fixed-size slot ops, TC-S4) and are charged to the calling activation's
  budget. *Wakeup latency* after expiry is scheduler latency and is charged
  to no tier — tiers bound execution, not the scheduler (that distinction
  is exactly WCET-0 vs WCET-1/2).

## 9. Diagnostics (`NOVA-T*`)

| Code | Meaning | Stage |
|---|---|---|
| NOVA-T001 | Wall/system time used as a deadline/timer source (no monotonic conversion exists) (TC-0.1, TC-D2) | CL-1 |
| NOVA-T002 | Timer escapes its scope activation (return/store/send past exit) (TC-S1) | CL-1 |
| NOVA-T003 | Use of a timer/watchdog handle after consumption, disarm, or activation end where statically provable; dynamic form is runtime `Err(.StaleGeneration)` (TC-S2, TC-W2) | CL-1 (CL-2 if dynamic) |
| NOVA-T004 | Constant-invalid retry budget (attempts = 0, window = 0, exponential cap < base) (TC-R1) | CL-1 |
| NOVA-T005 | Periodic misuse: policy omitted, constant period = 0, `CatchUp(0)` (TC-P1/P3) | CL-1 |
| NOVA-T006 | Watchdog single-owner violation: statically provable second owner / shared handle / alien feed (TC-W1) | CL-1 |
| NOVA-T007 | WCET misuse: cyclic graph, budget < resolution or ≤ 0, structural bound over budget, `Verified` subset violation, periodic `Verified` budget > period (TC-V1/V3) | CL-1 |
| NOVA-T008 | Timer/deadline/timeout/wc* operation used without the `ClockRead` effect (TC-0.4) | CL-1 |
| NOVA-T009 | Bare `+`/`-` arithmetic on `Instant` (must use `checked_add`/`saturating_add`) (TC-D1) | CL-0 |
| NOVA-T010 | Runtime stale-owner/stale-generation rejection (watchdog feed after disarm/expiry; timer op on superseded generation) — audit event, verdict is the `Err` outcome, not rejection of the program (TC-S2, TC-W2) | CL-2 |

Verdict rule for the Gate0 corpus (SPEC-0001: verdict + primary code): illegal
fixtures below name exactly one primary code; a checker emitting a different
primary code, or accepting the program, fails that fixture. NOVA-T010 fixtures
are *legal programs with a pinned runtime `Err`* (the text-slice-panic
precedent), in `legal/` with `// expect:` lines.

## 10. Conformance fixtures (in `conformance/`)

Fake-clock traces are normative (TC-0.3); the clock is advanced explicitly by
the fixture harness between steps, so every `expect-output` line is exact.

| File | Level | Pins |
|---|---|---|
| `legal/TIMER-legal-01-min-inheritance.nova` | CL-2 | TC-D3/D4/D5, TC-T2/T3 (inner 500 ms cannot extend outer 100 ms) |
| `legal/TIMER-legal-02-scoped-timer-generation.nova` | CL-2 | TC-S1/S2/S3 (disarm/rearm, stale wakeup dropped, slot reuse) |
| `legal/TIMER-legal-03-timeout-retry-budget.nova` | CL-2 | TC-R1/R2/R3 (one window, attempts incl. first, backoff clamped) |
| `legal/TIMER-legal-04-periodic-skip-and-coalesce.nova` | CL-2 | TC-P1/P2/P3 `.SkipMissed`, `.Coalesce` |
| `legal/TIMER-legal-05-periodic-catchup-and-fail.nova` | CL-2 | TC-P2/P3 `.CatchUp(n)`, `.Fail`, TC-P4 accounting |
| `legal/TIMER-legal-06-watchdog-single-owner.nova` | CL-2 | TC-W1/W2/W3/W5 (move transfer, owner feeds, disarm) |
| `legal/TIMER-legal-07-wcet-tiers.nova` | CL-1/CL-2 | TC-V1/V2/V3 annotation shapes, periodic budget ≤ period |
| `legal/TIMER-legal-08-watchdog-stale-feed.nova` | CL-2 | TC-W2, NOVA-T010 (`// expect: runtime Err(.NotOwner)`) |
| `illegal/TIMER-illegal-01-wall-clock-deadline.nova` | CL-1 | NOVA-T001, TC-D2 |
| `illegal/TIMER-illegal-02-timer-escape.nova` | CL-1 | NOVA-T002, TC-S1 |
| `illegal/TIMER-illegal-03-use-after-disarm.nova` | CL-1 | NOVA-T003, TC-S2 |
| `illegal/TIMER-illegal-04-retry-zero-attempts.nova` | CL-1 | NOVA-T004, TC-R1 |
| `illegal/TIMER-illegal-05-periodic-no-policy.nova` | CL-1 | NOVA-T005, TC-P3 |
| `illegal/TIMER-illegal-06-watchdog-shared.nova` | CL-1 | NOVA-T006, TC-W1 |
| `illegal/TIMER-illegal-07-wcet-verified-recursion.nova` | CL-1 | NOVA-T007, TC-V1/V3 |
| `illegal/TIMER-illegal-08-missing-clock-effect.nova` | CL-1 | NOVA-T008, TC-0.4 |
| `illegal/TIMER-illegal-09-instant-plus.nova` | CL-0 | NOVA-T009, TC-D1 |

One example program: `examples/timers-periodic.nova` (absolute periodic
sampling with `.SkipMissed` under an outer timeout and a watchdog fed by the
tick body).

## 11. DLOG proposals raised by this slice (not edited here)

1. Add stdlib `time` surface from §1/§3 (`Duration`/`Instant`/`Deadline`,
   `Timer`, `CancelError`, `TimeError`) and confirm constructor spellings
   against the numerics literal rules (no suffix literals, SPEC-0001).
2. Confirm `timeout(d) { }` / `retry(budget:) { }` / `every(...) { }` block
   forms vs. combinator calls taking a closure; semantics here are
   form-independent.
3. Confirm the `CancelToken` read-only borrow (TC-C4) and `shield{}`
   delivery-suspension interaction (TC-C3) against the concurrency slice.
4. Confirm watchdog slot identity (`WatchdogSlot` const) and scope-abort
   outcome spelling `Err(.WatchdogExpired)` (TC-W4) against the runtime
   slice; the abort-above-cooperative ruling needs explicit DLOG cover
   since SPEC-0001 states cooperative cancellation only.
5. Confirm `wcet[...]` annotation placement (TC-V) against the effects
   trailing-annotation convention; tiers are evidence contracts, and the
   CL-2 "exceedance is audit-only at Declared, trap at Verified" split
   (TC-V2/V4) wants explicit ratification.

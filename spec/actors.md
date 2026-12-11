# Nova stdlib — Actors (v1)

Slice spec: bounded-mailbox actors `post` / `send` / `ask`, no supervision in v1.
Normative language follows SPEC-0001 (cited as `S1`): `Result<T,E>` with `Ok`/`Err`,
postfix `?`, `fail e;`, trailing `!{...}` effect sets, structured `scope{}` lifetimes,
bounded `chan<T>(capacity: N>0 const)` precedent, traps exit 101.

Surface syntax below (`spawn_actor(...) { handler }`, imports) is provisional pending
core-slice reconciliation; the *semantics* are normative. Entry point, import spelling,
and lambda spelling are core-slice territory and are not fixed here.

## 1. Model

An actor is an isolated unit consisting of:

- private **state**, owned solely by the actor, never reachable except through messages;
- a **bounded FIFO mailbox** of pending messages;
- one **handler** function, executed by the actor one message at a time, in mailbox
  order, to completion, before the next message is dequeued.

Consequences (normative):

- Messages to one actor are handled strictly sequentially; a handler is never invoked
  concurrently with itself and never re-entered.
- Handlers of *different* actors may run concurrently, subject to the runtime and to
  the `budget` of any `par_*` call they make (see `spec/parallel.md`).
- Message values are **moved** into the mailbox; state and messages are never shared
  mutably between threads. An `ActorRef` is a thread-safe handle: operations take
  `&ActorRef`, so one ref may be borrowed and used from many threads/actors at once.
  Borrowing a ref grants no access to state — state changes only via the handler.
- A message accepted by `post`/`send`/`ask` is consumed by that call even if it is
  later dropped undelivered (mailbox-full `post` never accepts it; queued messages
  discarded by stop/failure are dropped). On `Err`, the message is dropped, not returned.

## 2. API ( proposed stdlib `actor` module )

SPEC-0001 S1 stdlib module list has no actor module; adding one is a DLOG proposal
(§10). All fallible operations return must-use `Result<T,E>` per S1.

```nova
pub fn spawn_actor[S, M, R, E](capacity: u64 const, init: S, handler: H)
    -> Result<ActorRef<M, R, E>, SpawnError> !{ThreadSpawn}
    where H: Fn(S, M) -> Result<(S, Option<R>), E>;

pub fn post[M, R, E](ref: &ActorRef<M, R, E>, msg: M)
    -> Result<Unit, PostError> !{sync};

pub fn send[M, R, E](ref: &ActorRef<M, R, E>, msg: M)
    -> Result<Unit, SendError> !{sync};

pub fn ask[M, R, E](ref: &ActorRef<M, R, E>, msg: M)
    -> Result<R, AskError<E>> !{sync};

pub fn stop[M, R, E](ref: &ActorRef<M, R, E>) -> Unit !{sync};
```

Error types (variants provisional names, shapes normative):

```nova
enum SpawnError { .Unavailable }
enum PostError  { .MailboxFull, .Stopped }
enum SendError  { .Stopped }
enum AskError<E> { .Stopped, .Failed(E), .NoReply }
```

Rules:

- `spawn_actor` MUST be called inside a `scope{}` (mirrors the S1 `spawn` construct:
  no detached tasks). The returned ref is bound to that scope and MUST NOT escape it.
  On scope exit, every actor spawned in the scope is stopped (§6) *before* the scope
  joins its tasks, so a task blocked in `ask`/`send` to a dying actor wakes with
  `Stopped` instead of deadlocking the join.
- `post`/`send`/`ask`/`stop` are blocking operations of the calling thread; they are
  not `async fn`s and take no `await`. Calling them from async code requires the
  `sync` effect and blocks an executor thread for `send`/`ask` — permitted in v1.
- The handler runs on the actor's own task. Its declared effect set is the handler's
  own; e.g. a handler that calls `par_reduce` declares `!{alloc, ThreadSpawn, sync}`.
  Handlers are plain functions executed to completion per message; there is no
  `await` inside a v1 handler.

## 3. Mailbox

- Capacity is **required** at spawn (`capacity:` label) and MUST be a comptime-constant
  positive integer, mirroring `chan<T>(capacity: N>0 const)` (S1 Concurrency).
  There is no unbounded mailbox and no default capacity in v1. A literal `0`, a
  negative literal, or a non-constant capacity expression MUST be rejected by the checker.
- Capacity bounds messages **pending** in the queue (enqueued, not yet dequeued).
  The message currently being handled does not count. Every `post`/`send`/`ask`
  occupies exactly one slot until dequeued; an `ask` reply is delivered out-of-band
  and occupies no mailbox slot.
- The mailbox is FIFO by enqueue linearization point. Messages from one sender are
  enqueued in that sender's program order (each successful call enqueues before the
  next call of that sender begins), so per-sender order is preserved. Order between
  different senders is by linearization and is otherwise unspecified.

## 4. `post` / `send` / `ask`

| op | mailbox full | reply | blocks waiting for slot | on actor dead |
|---|---|---|---|---|
| `post(ref, msg)` | immediate `Err(.MailboxFull)`, message dropped | none | never | `Err(.Stopped)` |
| `send(ref, msg)` | blocks caller until a slot frees (backpressure) | none | yes | `Err(.Stopped)`, incl. waking a blocked sender |
| `ask(ref, msg)` | blocks caller until a slot frees (backpressure), then until reply/failure | required | yes | `Err(.Stopped)` |

- `Ok` from `post`/`send` means only **enqueued**, not processed. Delivery is
  at-most-once: an accepted message is handled exactly once unless the actor stops
  or fails before dequeuing it (§6), in which case it is dropped silently for
  `post`/`send` (the sender already returned `Ok`).
- `ask` additionally waits for the handler's reply or failure (§5). A blocked `send`
  or `ask` waiting for a slot wakes with `Err(.Stopped)` if the actor stops first;
  if the actor *fails* (§5) while an `ask` waits for a slot, that `ask` gets
  `Err(.Failed(e))` (it has standing, like a queued ask), while a space-waiting
  `send` gets `Err(.Stopped)`.
- All three operations are linearizable with respect to enqueue and stop: an enqueue
  either linearizes before stop (message accepted, then handled or dropped per §6)
  or after it (immediate `Err(.Stopped)`), never partially.

## 5. Handler contract

Handler signature: `Fn(S, M) -> Result<(S, Option<R>), E>`. Per dequeued message,
exactly one handler invocation occurs, with the current state and the owned message.
Completion:

- `Ok((new_state, reply))` — state is replaced atomically; `reply` is delivered to
  the asker of an `ask` message. For `post`/`send` messages any reply is discarded.
- `Ok((new_state, None))` in response to an `ask` — that `ask` returns
  `Err(.NoReply)`; the actor continues with `new_state` (not a failure; actor stays alive).
- `Err(e)` (via `Err(e)` or `fail e;`) — **handler failure**: the state replacement
  does not happen, the asker of the failing message (if any) gets `Err(.Failed(e))`,
  every asker whose message is still queued gets `Err(.Failed(e))`, queued
  `post`/`send` messages are dropped, space-waiting senders get `Err(.Stopped)`,
  and the actor terminates permanently (§6). Callers who start an operation *after*
  the failure was processed get `Err(.Stopped)` — `.Failed(e)` is delivered only to
  asks already standing at failure time.
- A **trap** in the handler (overflow, div-by-zero, bad shift — S1 Numerics) is not
  converted to `.Failed`: traps terminate the process with exit 101 per S1, in an
  actor as anywhere else. Only `Err` returns are actor failures.

## 6. Termination — and no supervision in v1

An actor becomes permanently stopped by exactly:

1. explicit `stop(ref)` — idempotent, returns `Unit`; queued unstarted messages are
   dropped, their askers get `Err(.Stopped)`; the in-flight handler (if any) runs to
   completion and its `ask` reply (if any) is still delivered; all blocked
   space-waiters wake with `Err(.Stopped)`. Every later operation gets `Err(.Stopped)`
   immediately (`send`/`ask` do not block).
2. handler failure (§5);
3. exit of the spawning `scope{}` (§2), processed before joining scope tasks.

**No supervision in v1 (normative).** There is no supervisor, no restart, no
link/monitor, no escalation, and no notification vocabulary in the stdlib actor API.
A stopped actor stays stopped; a ref to it is thereafter useful only to observe
`Err(.Stopped)`. Restarting behaviour is the application spawning a **new** actor
explicitly via `spawn_actor`, with fresh `init` state — old state is never resumed.
Any `supervise`-like identifier is undefined in v1 and MUST be rejected as unknown
(conformance AI05).

`stop` does not interrupt a running handler mid-message (no preemption); stopping
takes effect at message boundaries: queued messages are dropped, the in-flight
message completes. A handler blocked in `ask` to an actor that stops is woken with
`Err(.Stopped)` in the handler and proceeds accordingly.

## 7. Self-messaging and deadlock (v1 warnings)

- `post` to self is legal and useful (defer work to the tail of the mailbox).
- `send` to self while the mailbox is full deadlocks: the handler is the only
  drainer and it is blocked waiting for a slot. `ask` to self always deadlocks (the
  only thread that can reply is waiting). The runtime is **not** required to detect
  either in v1 (refs can alias), so self-`send`/`ask` from a handler are programmer
  errors; checker MAY reject statically obvious cases but conformance does not require it.

## 8. Interaction with `par_*`

- A handler MAY call `par_map`/`par_reduce` (declaring `!{alloc, ThreadSpawn, sync}`); the
  actor still processes one message at a time — the next message waits for the join.
  See AL06.
- `post`/`send`/`ask` have effect `sync`, hence are excluded inside `par_*` element
  functions by the `ParallelSafe` bound (`spec/parallel.md` §6, PI04). An actor may
  *receive* an `ActorRef` (in `init` or as a message) and use it outside `par_*` calls.

## 9. Examples

- `examples/actors-counter.nova` — `post`/`send`/`ask` against one counter actor.

## 10. Conformance fixtures and DLOG proposals

Legal: `conformance/legal/actors-*.nova` AL01..AL07. Illegal: `conformance/illegal/actors-*.nova` AI01..AI05.
Index with expected outcomes: `conformance/README-actors-par.md`.

DLOG proposals raised by this slice (for SPEC-0001 amendment, not edited here):

1. Add stdlib module `actor` exporting `spawn_actor`, `post`, `send`, `ask`, `stop`,
   `ActorRef`, `SpawnError`, `PostError`, `SendError`, `AskError`.
2. `spawn_actor` confined to `scope{}` with scope-bound refs (§2) — confirm or relax.
3. Mailbox `capacity:` constant-positive bound mirroring `chan` (§3) — confirm label.
4. Handler result shape `Result<(S, Option<R>), E>` (§5) — confirm against core fn-type conventions.

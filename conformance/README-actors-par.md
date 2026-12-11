# Conformance index — actors & par_map/par_reduce slice

Text fixtures for Gate0 corpus contribution (SPEC-0001). No harness exists yet;
each fixture header states its `EXPECT` and governing spec section. Specs:
`spec/actors.md`, `spec/parallel.md`. Examples: `examples/actors-counter.nova`,
`examples/par-map-reduce.nova`.

## Legal (`conformance/legal/`)

| ID | File | Expected outcome |
|---|---|---|
| AL01 | actors-post-send-ask-order.nova | `ask(Get) = Ok("ab")`; per-sender FIFO |
| AL02 | actors-mailbox-full-post.nova | full `post` = `Err(.MailboxFull)`, dropped, never handled |
| AL03 | actors-send-blocks-backpressure.nova | blocked `send` returns `Ok` after slot frees; order preserved, total 3 |
| AL04 | actors-ask-failure-pending.nova | failing asker + standing queued ask = `Err(.Failed("kaboom"))`; later ops `Err(.Stopped)` |
| AL05 | actors-stop-semantics.nova | `stop` idempotent; queued ask wakes `.Stopped`; post-stop ops all `Err(.Stopped)` |
| AL06 | actors-handler-uses-par-map.nova | handler `par_reduce` sum 1..10, `ask = Ok(55)` |
| AL07 | actors-ask-no-reply.nova | missing reply = `Err(.NoReply)`; actor stays alive |
| PL01 | par-map-budget-order.nova | budgets 1/2/3/64/omitted all `Ok([1,4,9,16,25,36])` |
| PL02 | par-map-lowest-index-error.nova | `Err("e3")` (index 2) beats `Err("e6")` (index 5), all budgets |
| PL03 | par-reduce-canonical-tree.nova | subtraction: `Ok(100)` and `Ok(-30)` per canonical tree (fold gives 40 / other) |
| PL04 | par-reduce-init-empty.nova | empty map `Ok([])`, empty reduce `Ok(42)`, fn never invoked |
| PL05 | par-reduce-lowest-index-error.nova | `Err(5)` (attribution leaf 0) beats `Err(3009)` (leaf 2), all budgets |
| PL06 | par-nested-helping-progress.nova | nested `par_map` at budget 1 = `Ok([[10,20],[20,40]])`, terminates via helping |
| PL07 | par-trailing-closure-form.nova | closure form = fn-item form; immutable capture ok (`Ok([11,12,13])`) |

## Illegal (`conformance/illegal/`) — all MUST be rejected by the checker

| ID | File | Rejection reason |
|---|---|---|
| AI01 | actors-capacity-zero.nova | mailbox `capacity: 0` (const must be > 0) |
| AI02 | actors-capacity-nonconst.nova | non-constant capacity |
| AI03 | actors-spawn-outside-scope.nova | `spawn_actor` outside `scope{}` |
| AI04 | actors-ask-wrong-message-type.nova | message type mismatch against `ActorRef[M, R, E]` |
| AI05 | actors-supervision-v1.nova | `supervise`/`restart` undefined in v1 |
| PI01 | par-budget-zero.nova | literal `budget: 0` |
| PI02 | par-on-not-sequence.nova | `on:` is not an indexed sequence |
| PI03 | par-element-effectful-io.nova | element fn effect `IoWrite` ∉ ParallelSafe set |
| PI04 | par-element-asks-actor.nova | element fn performs `ask` (non-join `sync`) |
| PI05 | par-element-mutates-capture.nova | element fn mutates captured place |
| PI06 | par-budget-negative.nova | literal `budget: -1` |
| PI07 | par-method-form.nova | method form `xs.par_map(f)` (prefix only) |

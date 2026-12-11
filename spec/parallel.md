# Nova stdlib — `par_map` / `par_reduce` (v1)

Slice spec: prefix-syntax parallel map/reduce with `budget:` and `on:` labels,
helping execution, canonical reduction tree, `ParallelSafe` element functions,
lowest-index error reporting. Normative language follows SPEC-0001 (cited as `S1`):
`Result<T,E>` with `Ok`/`Err`, postfix `?`, `fail e;`, trailing `!{...}` effects,
structured `scope{}` fork–join, traps exit 101.

Surface syntax below (trailing closure block, imports, entry point) is provisional
pending core-slice reconciliation; the *semantics* are normative.

## 1. Forms — prefix syntax, `on:` and `budget:` labels

Both combinators are **prefix** calls: the function name comes first, the input is the
`on:` labelled argument, never a receiver. Method form (`xs.par_map(f)`) is illegal (PI07).

```nova
par_map(on: xs, budget: 4) { |x| f(x) }        // trailing closure block
par_map(on: xs, budget: 4, f)                  // function item as last argument
par_map(on: xs) { |x| f(x) }                   // budget omitted = runtime default

par_reduce(on: xs, init: z, budget: 4) { |a, b| combine(a, b) }
par_reduce(on: xs, init: z, combine)           // function item form
```

- `on:` (required) is the finite indexed sequence (list) to map/reduce over, indices
  `0 .. n-1` in list order. A non-sequence `on:` is a type error (PI02). The input
  is not mutated; `par_map` returns a fresh list.
- `budget:` (optional) is a `Budget` value, a positive integer `>= 1` (§3).
- The element/combine function is either a function item passed as the last argument
  or a trailing closure block after the closing paren. The two forms are equivalent.
- There is no positional-collection form and no method form in v1.

## 2. Signatures (proposed stdlib, `core` or `actor`-adjacent `parallel` home TBD by DLOG)

```nova
pub fn par_map[A, B, E, F](on: List<A>, budget: Budget, f: F)
    -> Result<List<B>, E> !{alloc, ThreadSpawn, sync}
    where F: ParallelSafe, F: Fn(A) -> Result<B, E>;

pub fn par_reduce[B, E, G](on: List<B>, init: B, budget: Budget, combine: G)
    -> Result<B, E> !{alloc, ThreadSpawn, sync}
    where G: ParallelSafe, G: Fn(B, B) -> Result<B, E>;
```

- `par_reduce` is homogeneous: elements, `init`, and combine results share type `B`.
  (Mixing types is done by `par_map` first, then `par_reduce`.)
- Callers must hold the `ThreadSpawn` and `sync` effects: fork–join inside the call is
  structured (workers exist only for the call, joined before return; no detached
  tasks escape, per S1 Concurrency).
- Element/combine functions return `Result<_, E>`; `fail e;` inside one is an
  element failure (§7), never a trap. Traps (overflow/div-by-zero/bad shift, S1
  Numerics) are **not** caught by `par_map`/`par_reduce`: they exit 101 as usual.

## 3. `budget:`

- `budget:` bounds **concurrent executions attributable to this call**: for `par_map`,
  element-function invocations running at any instant; for `par_reduce`, combine
  invocations running at any instant (leaf reads are not executions). Helping
  executions (§4) count toward the budget — the budget caps executions, not threads.
- `budget: 1` executes element/combine functions one at a time (observationally
  sequential; the calling/helping thread may still run them). `budget > n` is legal;
  effective concurrency is then bounded by `n` and the runtime pool.
- Omitted budget: the runtime chooses a default `>= 1`. Conformance MUST NOT assert
  a specific default value; it may assert budget-invariance (§5, §7) across budgets.
- `Budget` is a validated positive-integer type (DLOG proposal, §10): an integer
  literal coerces to `Budget` and a literal `0` or negative is rejected by the checker
  (PI01, PI06). A computed value is validated by the `Budget(n)` constructor returning
  `Result<Budget, InvalidBudget>`, so a dynamic zero never reaches `par_map`. This
  keeps `par_map`/`par_reduce` result errors purely element errors (§7).
- Budgets are **per call** and do not compose: nested `par_*` inside an element
  function has its own budget, and total concurrency may exceed an outer budget.
  The runtime pool is the only global limit in v1.

## 4. Helping — required progress behaviour

Execution is task-based over segments of the index range. Normative requirements:

- When a thread participating in a call (caller or worker) reaches a join point
  while segments of that call are still pending, it MUST NOT idle-block if a pending
  segment can run within budget: it **helps** by executing pending segments itself.
  The caller thread helps like any worker; a thread is never admitted to execute this
  call's work beyond what the budget allows.
- Progress requirement (normative requirement on a conforming future implementation; UNVERIFIED — no `par_map`/`par_reduce` implementation exists in `src/` today, REVIEW P-16): for every `budget >= 1`, every pool-thread count `>= 1`,
  every finite input, and nested `par_*` calls of finite depth, a conforming call must terminate
  whenever its element/combine functions terminate. In particular, `budget: 1` with
  nested `par_*` inside elements must complete (PL06) — implementations that merely
  block workers at joins would be non-conforming.
- Cross-worker work stealing MAY be implemented; it is unobservable. Helping is
  observable only through progress (no deadlock), never through results (§5, §7).

## 5. Canonical tree — `par_reduce` grouping is fixed by `n` alone

`par_reduce` does **not** left-fold. Leaves are, in order,

```
L[0] = init,  L[1..=n] = on[0..n-1]        // n+1 leaves, indices 0..=n
```

and the combine tree over a leaf range `[lo, hi)` is defined recursively:

```
tree(lo, hi):
    if hi - lo == 1: return L[lo]
    mid = lo + (hi - lo) / 2               // integer floor division
    return combine(tree(lo, mid), tree(mid, hi))
result = tree(0, n + 1)
```

Normative consequences:

- The tree shape depends only on `n`. It MUST NOT depend on budget, pool size,
  scheduling, helping, or stealing. `combine` always receives
  `(lower-segment result, higher-segment result)` — argument order is never swapped.
- `combine` need NOT be associative or commutative: non-associative combines are
  legal and deterministic under the canonical tree (PL03 distinguishes the tree from
  a sequential fold, which would give a different value for subtraction).
- Grain-size task pruning MAY stop *task* splitting early, but a sequentially
  evaluated segment MUST still be combined by the same canonical recursion inside
  the segment. A left-fold inside a segment changes grouping and is non-conforming.
  The exact canonical tree applies at every `n`, including during pruning.
- Empty input: the tree is the single `init` leaf; `combine` is never invoked and
  the result is `Ok(init)` (PL04). One element: `combine(init, on[0])`, one call.
- On the success path `combine` is invoked exactly `n` times (once per internal node).

**Budget-invariance (normative requirement on a future implementation; unimplemented and UNVERIFIED, REVIEW P-16):** for fixed `on`, `init`, and `combine`, every legal
budget (including omitted, and `1`) must yield the identical `Ok` value or the identical
lowest-index `Err` (§7). This applies to `par_map` equally (§7).

## 6. `ParallelSafe`

`par_map`/`par_reduce` require their function to be **`ParallelSafe`**: it may be
invoked concurrently, in any order, on any participating thread (including the
caller, via helping), exactly once per element (map) / per internal tree node
(reduce success path; no speculation or retry in v1).

A function is `ParallelSafe` iff all of the following hold (checked statically where
the effect system can see it; see below):

1. **Effects:** its effect set is a subset of `{alloc, panic}` **plus** the
   `ThreadSpawn`/`sync` effects incurred *solely* by nested `par_map`/`par_reduce` calls
   inside it (structured fork–join; §8, PL06). Any other effect disqualifies: `Suspend,
   ClockRead, EnvRead, EnvWrite, FsCreate, FsDelete, FsMetadata, FsRead, FsWrite,
   IoRead, IoWrite, log, NetConnect, NetListen, NetRecv, NetSend, ProcessControl,
   ProcessSpawn, RandomRead` outright (e.g. `IoWrite`/`log`, PI03), and
   `ThreadSpawn`/`sync` arising from anything but a nested `par_*` join — in particular
   actor `post`/`send`/`ask`/`stop` (PI04). `panic` is allowed because traps exit
   101 regardless of thread (S1). Distinguishing join-originated `sync` from
   call-originated `sync` is a checker/DLOG matter (§10); semantically the rule is:
   no effects beyond allocation, traps, and nested structured joins.
2. **Captures:** a closure's captures are immutable borrows or values owned by the
   closure and never mutated; capturing `&mut` / a mutable place disqualifies (PI05).
   Reading shared immutable data is allowed.
3. **No observable shared-state effects:** no I/O, no actor messaging, no mutation of
   anything reachable from more than one invocation, no dependence on invocation
   order or on which thread runs. Outputs depend only on the argument(s) and on
   immutable captures.

Enforcement: the checker MUST reject a visibly non-`ParallelSafe` function at the
`par_map`/`par_reduce` call (declared effect set outside rule 1, mutable capture,
effectful call in the body). `ParallelSafe` is proposed as a builtin trait
bound in the signatures (§2), blanket-satisfied by functions meeting 1–3 (DLOG, §10).
A violation invisible to the checker (e.g. via unsound aliasing outside the safe
subset — v1 has no FFI/unsafe per S1) is a contract violation: results and error
choice are unspecified; claiming memory safety still holds is itself UNVERIFIED
(no checker or implementation exists to establish it, REVIEW P-16). Element functions MUST NOT
block on `ask`/`send` (excluded by rule 1): such blocking is outside the helping
progress requirement (§4; unimplemented, UNVERIFIED), which covers only `par_*` joins.

Actor handlers are not required to be `ParallelSafe` (they run sequentially, §8 of
`spec/actors.md`); only functions passed to `par_map`/`par_reduce` are.

## 7. Errors — lowest index wins

Element/combine functions fail by returning `Err(e)` / `fail e;`. Reporting is
deterministic and scheduling-independent:

- **`par_map`:** if any element fails, the result is `Err(e)` where `e` is the error
  of the **lowest-indexed** failing element — not the first to finish in time.
  `output[i] = f(on[i])` on success, in index order regardless of completion order.
- **`par_reduce`:** a `combine` failure at internal node `[lo, hi)` is attributed
  index `lo` (lowest leaf index of its segment, leaf space §5). Among all failures,
  the one with the smallest attributed index wins; its error value is returned bare
  as `Err(e)`. Distinct concurrent failures always have distinct attributed indices
  (disjoint segments; an ancestor combine never runs once a descendant failed), so
  the winner is unique (PL05).
- Error values are returned verbatim (no index wrapper in v1; the winning *value* is
  what callers observe).
- **Cancellation constraint:** an implementation MAY abandon not-yet-started work
  only in ways that cannot change the reported winner: a failure at index/attribution
  `i` may be reported early only once every index `< i` is known successful. Running
  everything to completion is always conforming; `ParallelSafe` purity (§6) makes
  extra invocations unobservable, and exactly-once (§6) bounds them.
- Successful-path determinism plus this rule give §5's budget-invariance: same input
  and functions ⇒ identical `Ok` value or identical lowest-index `Err`, for every
  budget, pool size, and schedule. Traps (§2) are outside this rule (exit 101).

Edge cases: empty `par_map` ⇒ `Ok([])`, element fn never invoked. `budget` validated
before any invocation (§3), so an invalid budget has zero element invocations.

## 8. Nesting and actor interaction

- `par_*` inside an element function is legal if the inner function is itself
  `ParallelSafe`; the inner call's `ThreadSpawn`/`sync` effects do not disqualify the outer
  element function (§6 rule 1). Budgets are independent (§3) and helping guarantees
  progress (§4, PL06). Depth is bounded only by the program; no runtime depth limit
  is imposed in v1.
- A `par_*` call inside an actor handler runs to its join before the handler returns;
  the actor meanwhile processes no other message (`spec/actors.md` §8, AL06).
- Conversely, actor `post`/`send`/`ask` inside an element function is prohibited by
  `ParallelSafe` (§6 rule 1) — in v1, fan-out to actors is done by the caller after
  the join returns.

## 9. Examples

- `examples/par-map-reduce.nova` — budgeted `par_map`, canonical-tree subtraction
  reduce, lowest-index error case, each with expected outcomes in comments.

## 10. Conformance fixtures and DLOG proposals

Legal: `conformance/legal/par-*.nova` PL01..PL07. Illegal: `conformance/illegal/par-*.nova` PI01..PI07.
Index with expected outcomes: `conformance/README-actors-par.md`.

DLOG proposals raised by this slice (for SPEC-0001 amendment, not edited here):

1. `on:` denotes the input sequence and `budget:` a `Budget` (§1, §3) — if `on:` was
   intended as an executor/pool label instead, swap §1 accordingly; semantics here
   are executor-agnostic. Runtime pool handles are out of v1 either way.
2. `Budget` validated type with literal coercion and `Budget(n)` constructor (§3).
3. `ParallelSafe` builtin trait bound, effect subset `{alloc, panic}` (§6).
4. Stdlib home module for `par_map`/`par_reduce` (proposed alongside `actor`).

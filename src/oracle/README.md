# Nova oracle (tree-walk interpreter skeleton)

Minimal, dependency-free Python tree-walk interpreter for a Nova subset.
Role: executable reference ("oracle") for later compiler work — NOT a
compiler, NOT a type checker. Static errors of real Nova surface here as
traps; see Non-goals.

## Run

```sh
PYTHONPATH=src python3 -m oracle src/oracle/examples/hello.nova   # hello, exit 0
PYTHONPATH=src python3 -m oracle src/oracle/examples/fib.nova     # 55,    exit 0
PYTHONPATH=src python3 -m oracle src/oracle/examples/div0.nova    # prints "before", trap: div0, exit 101
PYTHONPATH=src python3 -m oracle src/oracle/examples/modelb.nova  # 42, 0 (scope/spawn/chan/shield/join)
PYTHONPATH=src python3 -m oracle src/oracle/examples/traits.nova  # rect, 12 (Display-ish trait + inherent area())
PYTHONPATH=src python3 -m oracle examples/first10/02-enum-match.nova        # 12, 75
PYTHONPATH=src python3 -m oracle examples/first10/03-loop-mutation.nova     # 15
PYTHONPATH=src python3 -m oracle examples/first10/04-text-len-chars.nova     # 6, 5
PYTHONPATH=src python3 -m oracle examples/first10/05-string-interpolation.nova # hello Nova!
PYTHONPATH=src python3 -m oracle examples/first10/07-tensor-index.nova      # 6, 5, 6
PYTHONPATH=src python3 -m oracle examples/first10/08-reshape-checked.nova   # 9, -1
PYTHONPATH=src python3 -m oracle examples/first10/09-option-match.nova      # 42, -1
PYTHONPATH=src python3 -m oracle - < file.nova                    # stdin
python3 -m unittest discover -s src/oracle/tests -v               # tests
python3 -m unittest discover -s tests -v                          # (includes oracle via shim)
```

Programmatic: `from oracle import run_source, FakeWorld, Trap`;
`run_source(src, world=FakeWorld())` returns `RunResult(value, world, 0)`
or raises `Trap` / `ParseError`. A trapping run keeps everything the
world already printed.

## Subset

- Values: `i64` int (default), `bool` (`true`/`false`), string (`Str`,
  and owned `String` -- both are plain strs here; the distinction is
  only which mutators a `let mut` String admits, see below).
  String literals: `\"...\"` with `\n \r \t \\ \" \0 \' \u{...}` escapes
  plus interpolation holes `{expr}` (TX-INTERP: holes evaluate
  left-to-right and format with `Display` -- ints/strings/bools print,
  aggregates trap `type`; `{{`/`}}` are literal braces, `{}` and a lone
  `}`/`{` are parse errors, format specifiers are rejected). A
  char literal `'x'` is a one-scalar string value. `len(s)` counts
  UTF-8 bytes (TX-LEN); `chars(s)` yields the scalars as 1-codepoint
  strs (an `Array` value, so `len(chars(s))` counts scalars) and
  `s.chars()` is the method spelling. Mutable strings: `push_str(Str)`
  and `push(char)` on a `let mut` String binding (or a field/element
  place under one) grow it in place and trap `immutable` otherwise;
  `s.to_owned()` and the `to_string(x)` builtin return the Display text.
  Slices `x[a..b]` / `x[a..]` / `x[..b]` / `x[..]` / inclusive `..=`
  (TX-SLICE): byte indices -- Str slices must land on scalar boundaries
  (`slice-boundary` trap), Bytes slices may split scalars; Array/Vec/
  Tensor(1-D)/tuple slice to fresh containers of the same kind.  `Bytes`
  values come from `b"..."` literals (ASCII + `\xNN` escapes only),
  `bytes_of(s)`, and slices; `b[i]`/`b[i] = v`/`b.push(u8)` are byte
  indexed; `from_utf8(b)` returns `Result` (never traps on bad UTF-8).
- `fn name(p: T, ...) -> T !{...} { ... }` — types and effect sets are
  parsed and discarded. Recursion and forward references work.
- Statements: `let (mut)? x (: T)? = e;`, `x = e;` / `p.f = e;` / `a[i] = e;`
  (field/index places need a mutable root binding), `if e {..} (else if|else {..})?`,
  `while e {..}`, `for pat in e {..}` (collections -- Array/Tensor/Vec/
  tuple/`chars(..)` -- snapshot at the loop head; ranges `a..b`/`a..=b`
  iterate by counter with endpoints evaluated once, test-before-step so
  `..=i64::MAX` terminates; a fresh immutable pattern binding per
  iteration, `for mut x` makes it mutable; direct `for c in s` over a
  string traps `type` -- use `chars(s)`), `return e?;`, `break;`, `continue;`,
  `fail e;`, expression statements, bare blocks.
  A trailing expression without `;` is the block's value (implicit return).
  `;` after simple statements is tolerated, not required (lenient skeleton;
  real Nova requires it — SPEC-0001 DLOG-0001).
- Expressions, loosest first: `||  &&  == !=  < <= > >=  << >>  + -  * / %`
  (bitwise `| ^ &` of GRAMMAR.md §5 are outside this subset),
  unary `- ! &` (borrow `&place`/`&mut place` evaluates to the operand;
  an `ActorRef` keeps its shared identity), calls `f(args)`, literals,
  `(e)`, slices `x[a..b]`, and path expressions `Type::assoc(..)` /
  `Type::CONST` -- builtin `Duration::millis_const/from_millis/from_nanos`
  (Result) and `Duration::ZERO`, `i64::MAX`/`i64::MIN`, declared-enum
  qualified ctors (`Backoff::Fixed(d)`, `Type.Variant`), user inherent
  impl associated fns (`UserId::mint(..)`), and `a::b::f(..)` module
  paths to a user fn of the last segment.  Casts (DY-CAST): `e as T`
  (upcast to `dyn Trait`, identity, or numeric conversion trapping
  `overflow` out of range), `e as? T` -> `Option`, `e as! T` (traps
  `cast-error`, 101, on mismatch), `e is T` (bool); `is`/`as?`/`as!`
  require an erased source, plain `as` never downcasts, and
  `unsafe_cast<...>(..)` traps `cast-error` (no unchecked cast in v1).
  Pipe closures `|x, y| body` are callable values capturing their
  defining env.  `timeout(d) { }` trailing calls parse but trap `type`;
  `retry(budget:) { }` and `every(...) { |tick| }` run sequentially on
  the host fake clock (TC-P policies, `Cell`/`now()`/`advance_fake_clock()`),
  and `par_map`/`par_reduce` take trailing `{ |x| .. }` closures.
  `Duration` is a distinct checked-nanoseconds value: `as_millis()` /
  `as_nanos()` / `as_secs()` / `is_zero()`; `sleep(Duration)` takes
  millis as scheduler units.  Int literals: decimal, `0x 0o 0b`, `_`
  between digits only. No suffixes (use ascription).
- Identifiers: Unicode 17.0.0 XID (`unicode17_ranges.py`, generated by
  `tools/gen_unicode17_xid_ranges.pl` from Perl's 17.0.0 UCD), Nova
  leading-`_` extension, ≤255 UTF-8 bytes, NFC-folded token text
  (`unicodedata.normalize`, Unicode 16 — divergences from NFC(17) are
  confined to 17.0-new characters, none of which decomposes; see
  `lexer.py`).
- Builtins: `print(x)` — Display with no quotes; bool prints `true`/`false`.
  Aggregates (struct/enum/Array/Tensor/tuple/Vec) have no builtin Display
  and trap — unless the type has a user `to_display(self) -> Str` method
  (see Traits/impls below), which `print`/`to_string`/interpolation
  consult by name.
  `len(x)` (Str = UTF-8 bytes, Tensor = numel), `chars(s)`, `to_string(x)`.
- Structs/enums/match (GRAMMAR.md §3.4/§5.1 subset): `struct S { f: T, .. }`
  decls (generic params/`where` parsed & dropped), struct literals
  `S { f: e, g }` (bare `g` is shorthand) and field reads/writes;
  `enum E { .A(T), .B { f: T }, .C }` decls and dotted `.Ctor(..)` /
  `.Ctor { .. }` / `.Ctor` construction (unknown dotted ctors are leniently
  inferred by variant name — no expected-type tracking); `match e { ... }`
  with literal/binding/`_`/ctor/struct/tuple patterns, `|` alternatives
  (arm-level and nested), `name @ pattern` whole binds, `when` guards,
  block/expr/`fail e` arm results, and pattern modes `&`/`move`/`inout`
  parsed & dropped. `()` is Unit; `(a, b)` tuples exist as values/patterns.
  Bare builtin `Ok`/`Err`/`Some`/`None` (the first10 spelling) construct
  `Result`/`Option` enum values alongside the dotted forms; postfix `?`
  unwraps `Ok` and unwinds `Err` to the fn/task boundary as `Err(e)`
  (identity `From` conversion only). Minimal sequences so all of
  first10 runs: list literals (flat → `Array`, uniform
  nested → row-major `Tensor`), index read/write (`t[1, 2]` per-dimension,
  `t[4]` flat), `len(x)` (Str = UTF-8 bytes, Tensor = numel), iteration
  (`for` over Array/Tensor/Vec/tuple snapshots, `a..b`/`a..=b` ranges,
  `chars(s)` scalars), oracle-host
  `Vec<T>(capacity: N)` with `push`/`pop`/`get`/`len`/`is_empty`, and
  `reshape`/`reshape_checked[Target]` for closed `Array`/`Tensor`/`Bytes`
  targets (generic call captures are mined for the length; binder targets
  trap).
- Traits/impls (GRAMMAR §3.5 subset, generic-free): `trait T { fn m(&self)
  -> R; type Item; const C: T = e; }` decls (supertrait `: Bound + ..`,
  generic params, and `where` clauses parsed & dropped; associated-type
  decls and trait consts recorded by name, values ignored);
  `impl Trait for Type { .. }` and inherent `impl Type { .. }` (generic
  params, trait-ref type args, and `where` parsed & dropped — `Self` is
  keyed by its nominal head name only; `type Item = T;` bindings parsed
  & ignored). Impl methods are `pub fn name([&[mut]]self, args) -> R
  !{..} { body }`; the receiver binds as `self` (`&mut self` is the only
  mutable form — field writes through `&self`/`self` trap `immutable`,
  and an `&mut self` call on an immutable place traps before entry;
  whole-`self` reassignment writes back on normal/return exit). Method
  calls `p.m(args)` dispatch on the receiver's concrete/nominal type
  after evaluating receiver then args left-to-right (arity traps after
  the args, like free calls); explicit args and results clone as usual
  (the receiver itself binds live so `&mut self` writes land). Duplicate
  method, duplicate `(trait, type)` impl, and trait/type name collisions
  trap at load. `Self`/`Self::Item`/`<T as Trait>::Item` parse as types
  (dropped). No conformance checking: an impl registers its methods
  whether or not the trait was declared or declares them, trait fn-heads
  have no bodies to call, and builtin methods (`Vec.push`, String
  mutators, `Handle.join`, `Chan.send/recv`, generic `.len()`/`.is_empty()`)
  win name ties over user methods on the same receiver type.
- Model B concurrency (GRAMMAR §6 subset, driven by
  `src/runtime/scheduler.py` through an adapter in `interpreter.py`;
  every task runs as one deterministic scheduler task):
  `scope { ... }` (auto-join on exit), `spawn { ... }` (scope-only,
  returns a scope-bound `Handle`), `h.join()` / `join(h)`,
  `select { recv(ch) => r, send(ch, v) => r, h.join() => r, _ => r, }`
  (fair rotated cursor; the winning operation's value is bound to `it`
  in the arm — an oracle host choice, the grammar fixes no binding),
  `shield { ... }` (suspends cancellation delivery until the next
  checkpoint after the block), `chan<T>(capacity: N)` (bounded, `N > 0`
  required), `send(ch, v)` / `ch.send(v)`, `recv(ch)` / `ch.recv()`,
  `sleep(n)` (virtual-time units), and `defer expr;` / `defer { ... }`.
  Effect sets `!{...}` (incl. `Suspend`/`ThreadSpawn`) are parsed and
  dropped — the oracle enforces no effects. `pub` prefixes,
  angle/square generic type args, and labelled call args
  (`capacity:`) are likewise parsed (labels only honoured by `chan`/`Vec`);
  `mut` params are honoured (the param binding is mutable, so e.g.
  `push_str` on a `mut` String param works; other params trap on assign).
- Actors (spec/actors.md v1 slice, scope tasks on the same scheduler):
  `spawn_actor(capacity: N, init: S, handler)` inside `scope{}`, spelled
  with labelled `capacity:`/`init:` (positional tolerated) and a handler
  function item, returns `Ok(ActorRef)` (`Err` shapes below are `Result`
  values; capacity `<= 0` traps `capacity`, outside-scope traps
  `actor-outside-scope`).  `post(&ref, m)` never blocks: `Err(.MailboxFull)`
  when pending == capacity (message dropped), `Err(.Stopped)` when dead.
  `send(&ref, m)` blocks for a slot (backpressure, FIFO transfer on
  dequeue) and wakes `Err(.Stopped)` on stop/failure.  `ask(&ref, m)`
  blocks for the handler reply on a per-ask reply chan: `Ok(reply)`,
  `Err(.NoReply)` for `Ok((s, None))` (actor stays alive), terminal
  `Err(.Failed(e))` to standing askers on handler `Err(e)`/`fail e`
  (later callers get `Err(.Stopped)`), `Err(.Stopped)` on stop; a handler
  trap exits 101 and re-traps in standing askers instead of `.Failed`.
  `stop(&ref)` is idempotent `Unit`: queued messages drop (askers
  Stopped), space-waiters wake Stopped, an in-flight handler completes
  and still delivers its reply.  Scope exit stops its actors before the
  auto-join.  Method spellings `ref.post/send/ask/stop(..)` also work.
- `par_map(on:, budget:, f)` / `par_reduce(on:, init:, budget:, combine)`
  run *sequentially* in the caller (function-item, pipe-closure, and
  trailing `{ |x| .. }` forms; budgets are validated `>= 1` before any
  element invocation, concurrency is not simulated) but return the spec
  results: index-ordered `Ok` lists, the canonical reduction tree of
  parallel.md §5 (not a fold), and lowest-index `Err` on element/combine
  failure. Nested `par_*` at budget 1 completes (sequential helping).
- Dynamic erasure (dynamic.md DY-*): `x.erased()` (owned; `(&x).erased()`
  borrowed) creates an `Erased` with no fields/methods beyond `type_id()`
  and the checked casts; `x as dyn Trait` creates a single-trait `dyn`
  value whose calls dispatch to the concrete impl through that trait's
  method surface only. `type_id<T>()` / `e.type_id()` give nominal
  `TypeId` identity (top-level `type A = B;` aliases resolve; distinct
  generic instantiations differ). `reflect<T>()` yields static info
  (`.name`) inside `comptime fn` bodies only and traps at run time.
  `wcet[...]` fn attributes parse and drop. `cons(x, xs)` / `tail(xs)`
  and `Succ(N)` type terms cover the indexed-successor surface.

## Semantics pinned

- Left-to-right, always: binary operands, call arguments, let/assign RHS.
  `&&`/`||` short-circuit (right side unevaluated once decided).
- Checked i64 arithmetic (SPEC-0001 Numerics): overflow, division/modulo
  by zero, and `i64_min / -1` are traps, exit code **101**, never wrap.
  Division truncates toward zero; `%` takes the dividend's sign.
- Shifts (SEMANTICS.md §4): amount `< 0` or `>= 64` traps `bad-shift`
  (101); `<<` is exact `a * 2**s` via `_checked` (out-of-range result
  traps `overflow` -- §4's "result in width" with the never-wrap rule;
  see the flagged interpretation in `proofs/NUMERIC-TRAPS.md`); `>>` is
  arithmetic/sign-extending. No constant folding in this skeleton, so a
  literal bad amount traps here rather than the full-spec CL-0
  `NOVA-OP004` compile error.
  Literal overflow is a compile error (`ParseError`, CLI exit 2), e.g.
  `9223372036854775808` — except as `-9223372036854775808` (i64 min).
- `str + str` concatenates; ordering on strings is lexicographic.
  Mixed-type operands are a type trap. `==` requires matching types
  (bool is not int). Conditions of `if`/`while` must be bool.
- Assigning an immutable `let`, unbound names, wrong arity, calling a
  non-function: traps (exit 101) — a real checker rejects these statically.
- Aggregates are trees (SM-V2): struct/enum/Array/Tensor/tuple values are
  cloned on let/assign/call/return/match-bind, so field writes through one
  binding never alias another (host Vec containers stay shared, per the
  stdlib_collections precedent). Equality is structural and type-strict
  (bool is not int; different struct types are unequal). Struct literal
  field inits evaluate in source order, then duplicate/unknown/missing
  fields trap (`duplicate-field`/`no-field`/`missing-field`); field/index
  writes to an immutable root binding trap `immutable`. `match` evaluates
  its scrutinee once, tries arms top-to-bottom (patterns are pure; a
  failed `when` guard discards the arm's bindings and tries the next
  arm), and traps `match-non-exhaustive` when nothing matches — the real
  checker proves exhaustiveness statically. Binding the same name twice
  in one pattern traps `duplicate-binding`; a ctor/tuple pattern whose
  arity disagrees with a matched variant/value traps `pattern-arity`.
  Conditions/scrutinees must not be brace-headed: parenthesise a struct
  literal there (`match (P { .. }) { .. }`).
- Fuel: 1,000,000 steps max (`max_steps=`), then a `step-limit` trap,
  so a diverging `while` cannot hang the oracle.
- Concurrency (Model B subset): single-worker deterministic scheduling —
  same source, same interleaving every run. Cancellation is delivered
  only at checkpoints (`join`, chan send/recv, `select`, `sleep`,
  scope-exit auto-join); `shield{}` suspends delivery (never traps).
  Scope exit auto-joins in spawn order: the first undelivered child error
  in spawn order wins (completion order is irrelevant), siblings are
  cancelled and cleaned up first, and a host trap/cancel seals before
  child outcomes (a child error replaces a sealed `return` crossing the
  scope). `join()` consumes its handle exactly once. Child traps surface
  with their original trap kind (e.g. `div0`); other child failures are
  `task-failed` traps, cyclic/permanent blocks are `deadlock` traps.
  `defer` entries are per-block-frame LIFO on every exit path, bound to
  the binding places visible at registration; a trap inside cleanup
  converts the outcome and remaining defers still run (a second trap
  aborts remaining cleanup).

## Non-goals / TODO

Compound assignment (`+=` ...), bitwise `| ^ &` as operators,
floats, `if` as an expression value,
static checking, effects enforcement, timers/deadline constructs at run
time beyond the sequential host simulation (`timeout`/`Timer`/watchdog
trap `type`; `retry`/`every` run on the host fake clock — see above;
`sleep(n)`/`sleep(Duration)` host inherited), handle escape/move checking
(spawn captures binding places; double-join / join-after-scope-exit /
spawn-outside-scope trap). Decl-level non-goals: top-level `type`
aliases, top-level `const`, `use`/`mod`, `let` destructuring patterns,
and tuple field access (`.0`) are parse errors. Trait/impl limits:
generics are nominal-head-only (impl/trait/method type args, bounds,
and `where` clauses parse & drop — no monomorphisation, no bound or
conformance checking, `Fn(..)` trait-refs unsupported; generic *fn*
instantiations bind type args only for `type_id<T>()`/`reflect<T>()`);
`dyn Trait` values are host wrappers (no vtable — dispatch checks the
single trait's surface then the concrete impl; a `dyn Trait` type
*annotation* alone still does not convert, casts do); associated
types/consts are name-only
(no projection resolution, `Self::Item` is just a dropped type).
Honest leniencies of the
new subset: generic bounds/`where` clauses and value-pattern modes are
parsed & dropped (a `where` bound containing `{` ends the clause early);
`..` in struct patterns is parsed but not enforced; or-patterns are not
required to bind identical name sets (duplicate binds within one
alternative trap); same-named variants of different enums match by
variant name alone; bare `Some`/`None`/`Ok`/`Err` are accepted though
GRAMMAR.md §3.4 wants dotted ctors everywhere (the first10 examples use
the bare spellings); `?`/`fail` use identity `From` only and return
`Err` from any fn regardless of its declared type; list-literal
Array-vs-Tensor shape is inferred from nesting (no expected-type
elaboration), and field writes through a temporary place
(`make().x = 1`) are allowed but discarded.

## Layout

| File | Role |
|---|---|
| `lexer.py` | tokens (ints, strings+escapes, idents, comments) |
| `ast_nodes.py` | one dataclass per AST node |
| `parser.py` | recursive descent; types/effects parsed & dropped |
| `interpreter.py` | generator tree-walk eval + Model B scheduler adapter, `Trap` (101), `FakeWorld`, `run_source` |
| `__main__.py` | CLI; exit 0 ok / 101 trap / 2 parse error; streams print |
| `examples/*.nova` | hello, fib, div0, modelb fixtures |
| `tests/test_oracle.py` | unittest: hello/fib/div0, overflow, while, L-to-R, CLI |
| `tests/test_modelb.py` | unittest: spawn order, join errors, select ABAB, chan capacity, shield-cancel LIFO defer, Suspend parse-drop |
| `tests/test_struct_enum_match.py` | unittest: struct/enum/match semantics, first10 01/02/06/07/08/09/10 files, Vec/reshape_checked |
| `tests/test_first10_loops_text.py` | unittest: `for`/ranges, `chars`, interpolation, String `push_str`/`push` (first10 03/04/05 semantics) |
| `tests/test_actors_paths_slices.py` | unittest: actor mailbox semantics (post/send/ask/stop, failure, scope-exit), `::` paths + Duration, slices/Bytes vs text goldens, sequential-canonical par_map/par_reduce, conformance actors-* fixture runs |
| `tests/test_dynamic_closures_timers.py` | unittest: DY-* erasure/casts/TypeId/comptime reflect, pipe closures + trailing par/retry/every, numeric `as`, Succ/square generics, wcet[...], dynamic/TIMER/indexed/par conformance fixture runs |

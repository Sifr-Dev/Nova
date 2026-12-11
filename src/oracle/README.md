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
PYTHONPATH=src python3 -m oracle - < file.nova                    # stdin
python3 -m unittest discover -s src/oracle/tests -v               # tests
python3 -m unittest discover -s tests -v                          # (includes oracle via shim)
```

Programmatic: `from oracle import run_source, FakeWorld, Trap`;
`run_source(src, world=FakeWorld())` returns `RunResult(value, world, 0)`
or raises `Trap` / `ParseError`. A trapping run keeps everything the
world already printed.

## Subset

- Values: `i64` int (default), `bool` (`true`/`false`), string (`Str`).
  String literals: `\"...\"` with `\n \r \t \\ \" \0 \u{...}` escapes.
  No interpolation holes yet (text.md TX-INTERP is a TODO below).
- `fn name(p: T, ...) -> T !{...} { ... }` — types and effect sets are
  parsed and discarded. Recursion and forward references work.
- Statements: `let (mut)? x (: T)? = e;`, `x = e;`, `if e {..} (else if|else {..})?`,
  `while e {..}`, `return e?;`, `break;`, `continue;`, expression statements.
  A trailing expression without `;` is the block's value (implicit return).
  `;` after simple statements is tolerated, not required (lenient skeleton;
  real Nova requires it — SPEC-0001 DLOG-0001).
- Expressions, loosest first: `||  &&  == !=  < <= > >=  + -  * / %`,
  unary `- !`, calls `f(args)`, literals, `(e)`. Int literals: decimal,
  `0x 0o 0b`, `_` between digits only. No suffixes (use ascription).
- Builtin: `print(x)` — Display with no quotes; bool prints `true`/`false`.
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
  dropped — the oracle enforces no effects. `pub` prefixes, `mut`
  params, angle/square generic type args, and labelled call args
  (`capacity:`) are likewise parsed (labels only honoured by `chan`).

## Semantics pinned

- Left-to-right, always: binary operands, call arguments, let/assign RHS.
  `&&`/`||` short-circuit (right side unevaluated once decided).
- Checked i64 arithmetic (SPEC-0001 Numerics): overflow, division/modulo
  by zero, and `i64_min / -1` are traps, exit code **101**, never wrap.
  Division truncates toward zero; `%` takes the dividend's sign.
  Literal overflow is a compile error (`ParseError`, CLI exit 2), e.g.
  `9223372036854775808` — except as `-9223372036854775808` (i64 min).
- `str + str` concatenates; ordering on strings is lexicographic.
  Mixed-type operands are a type trap. `==` requires matching types
  (bool is not int). Conditions of `if`/`while` must be bool.
- Assigning an immutable `let`, unbound names, wrong arity, calling a
  non-function: traps (exit 101) — a real checker rejects these statically.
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

Interpolation `{e}` in strings, `Result`/`Ok`/`Err`/`?`/`fail`,
`match`, collections, closures/first-class fns, char/bytes/floats,
`if` as an expression value, static checking, effects enforcement,
timers/deadline surface syntax (`sleep(n)` host builtin only), actor
ops, handle escape/move checking (spawn captures binding places;
double-join / join-after-scope-exit / spawn-outside-scope trap).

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

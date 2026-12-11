# Nova checker (minimal type/effect/borrow skeleton, Python)

Dependency-free static checker for a Nova subset, sitting next to the
oracle interpreter (`src/oracle/`, which *discards* types/effects) and
the Rust CST parser (`src/parser/`). This package has its own tiny
lexer/parser that *keeps* annotations, effect sets, `?`, `fail`, and
borrows, because a checker cannot work on nodes that threw them away.
Porting these three passes onto the Rust CST is future work — the
diagnostic codes below are the contract to port.

## Run

```sh
PYTHONPATH=src python3 -m unittest discover -s src/checker/tests -v
PYTHONPATH=src python3 -m checker path/to/prog.nova   # or `-` for stdin
```

CLI exit codes: `0` valid (prints `ok: <file>`), `1` checker
diagnostics on stderr, `2` parse error.

Programmatic: `from checker import check_source, ParseError`;
`check_source(src)` returns `list[Diagnostic]` (`[]` iff valid) and
raises `ParseError` for inputs that never reach the checker.

## Subset

- Declarations: `fn name([mut] p: T, ...) [-> T] [!{atoms}] { block }`
  (no generics/traits/structs/receivers in this skeleton).
- Types: integers (all `i*`/`u*` spellings form the one `i64` kind —
  width/range checking deferred), `Bool`, `str`, `Unit`, tuples,
  `Result<T,E>`, `&T` / `&mut T`, `Handle<T>`. Unknown/error recovery
  uses a wildcard type that unifies with anything, so one bad node
  yields one diagnostic, not a cascade.
- Expressions: literals, vars, `+ - * / %`, comparisons, `&&`/`||`,
  unary `- ! *`, borrows `&x`/`&mut x`, calls, `Ok(..)`/`Err(..)`,
  postfix `?`, `.join()`, `if`/`while`, bare blocks, `scope {}` /
  `spawn {}`.
- Statements: `let [mut] x [: T] = e;`, `x = e;`, `*r = e;`, expression
  statements, `return [e];`, `fail e;`, `break;`, `continue;`, plus a
  block tail expression (no `;`) as the block value.

## Missing `;` is a parse-level concern (not a checker diagnostic)

Per `spec/GRAMMAR.md` §4 (no ASI, SV201/SV202/SV203), the parser in
`parser.py` **requires** `;` after every simple statement and **forbids**
it after block statements. Violations raise `ParseError` with code
`SV201` (missing `;`) / `SV203` (forbidden `;`) / `SV202` (empty `;`)
*before* any AST reaches the checker — `check_source()` propagates it
and the CLI exits `2`. So `fn main() -> i64 !{} { let x: i64 = 1 0 }`
is a parse error, never a `TYPE_MISMATCH`/`MISSING_EFFECT` diagnostic.
The checker proper assumes a well-terminated AST.

## Types, `Result`, `?`, `fail`

- Binary/unary operand kinds, `let` annotations, call arity and
  argument types, `if`/`while` conditions (`Bool`), branch agreement.
- `Ok(e)` : `Result<type(e), _>`, `Err(e)` : `Result<_, type(e)>`
  (`_` unifies with any component).
- `e?`: `e` must be `Result<T,E1>`, the enclosing fn must return
  `Result<T,E1>` (error types must match — the skeleton implements the
  direct-`From` rule as equality; no transitive closure), result is `T`.
- `fail e;`: enclosing fn must return `Result<_,E>` and `e : E`.
- Discarding a `Result` as an expression statement is `MUST_USE_RESULT`.

## Effects (`!{...}`, closed atom set — GRAMMAR.md §3.2)

Inferred ⊆ declared is required; over-declaration is allowed
(unused-effect warnings are deferred). Unknown atoms are
`UNKNOWN_EFFECT`. Charges:

| construct | charged atoms |
|---|---|
| call to user fn | that fn's *declared* set |
| `sleep(..)` / `suspend(..)` | `Suspend` |
| `recv(..)` / `send(..)` | `Suspend`, `sync` |
| `h.join()` | `Suspend`, `sync` |
| `spawn { .. }` | `ThreadSpawn` |
| `scope { .. }` | `Suspend` (exit auto-joins) |
| `print(..)` | `IoWrite` |

Missing atoms produce one `MISSING_EFFECT` diagnostic per atom naming
the atom to add (e.g. a `sleep` call in a `!{}` fn → add `Suspend`).

## Borrows (simple lexical model)

No lifetimes (Nova has none user-facing), no last-use/NLL shrinking —
a documented over-approximation:

- `let r = &x;` / `let r = &mut x;` register a borrow of `x` held by
  `r` until the end of the enclosing block. Borrows written inline
  (`f(&mut x)`, `print(&x)`) are temporaries living to the end of the
  enclosing statement.
- `&mut` conflicts with *any* active borrow of the same variable;
  `&` conflicts only with an active `&mut`; any number of shared
  borrows coexist. Assignment to, or reading, a variable while it is
  `&mut`-borrowed conflicts; assignment while `&`-borrowed conflicts.
- `&mut x` and `x = e` require `x` to be `let mut` (params: `mut p: T`);
  `*r = e` requires `r : &mut T`. Assigning `*r` uses the borrow, it
  does not conflict with it.
- Places are only `x` and `*r` — field/index places are outside the subset.

## Diagnostic codes

`TYPE_MISMATCH`, `UNKNOWN_TYPE`, `UNKNOWN_NAME`, `ARITY`,
`RETURN_MISMATCH`, `MUST_USE_RESULT`, `TRY_NOT_RESULT`,
`TRY_NOT_RESULT_FN`, `TRY_ERROR_MISMATCH`, `FAIL_NOT_RESULT`,
`FAIL_TYPE_MISMATCH`, `MISSING_EFFECT`, `UNKNOWN_EFFECT`,
`BORROW_CONFLICT`, `IMMUTABLE_ASSIGN`, `NON_PLACE_BORROW`,
`BREAK_OUTSIDE_LOOP`, `CONTINUE_OUTSIDE_LOOP`, `DUPLICATE_FN`.

Parse-level (raised, not returned): `SV201` missing `;`, `SV202` empty
`;`, `SV203` forbidden `;`, `SV205` other expectation/subset errors.

## Layout

| File | Role |
|---|---|
| `lexer.py` | tokens; `ParseError` with SV codes |
| `ast_nodes.py` | typed AST (types/effects/borrows kept) |
| `parser.py` | recursive descent; strict `;` (SV201/SV202/SV203) |
| `checker.py` | types + effects + borrows; `Diagnostic`, `Ty` |
| `__main__.py` | CLI; exit 0 ok / 1 diagnostics / 2 parse error |
| `tests/test_checker.py` | valid, borrow conflict, missing Suspend, SV201, CLI |

## Non-goals

Generics/traits/impls, structs/enums/match, closures/first-class fns,
integer widths and literal ranges per-width, full `Handle<T>` payload
tracking through `spawn` (its result type is `unknown`; `.join()`
unwraps a declared `Handle<T>`), channels/`select`/`shield`,
move/drop analysis, and unused-effect warnings.

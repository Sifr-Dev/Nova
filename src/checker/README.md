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

Optional Rust-CST path (roadmap step 1): `check_source_json(json_text)`
(alongside `cst_json_to_ast`) converts lossless CST JSON from
`nova-parser --json` (`src/parser/src/json_cst.rs`) into this checker's
AST and checks it, for the subset listed in `cst_json.py` (fn/struct/
enum/trait/impl/type-alias decls, basic types plus `dyn Trait`, lets,
exprs, blocks, patterns, slices/ranges, path expressions, casts, pipe
closures incl. trailing `par_map`/`par_reduce`).
Nodes outside that subset raise `UnsupportedCstNodeError` (a
`ParseError` naming the CST kind) rather than being silently dropped.
The direct Python parser above is unchanged and remains the default;
`tests/test_frontend_json.py` differentially pins where the two paths
agree and the known gaps (`alloc[...]`, `wcet[...]`, square fn generic
params, `*r` dereference -- all Rust-parser-side rejections).

## Subset

- Declarations: `fn name([mut] p: T, ...) [-> T] [!{atoms}] { block }`
  (plain fns may carry simple `<T, ...>` or square `[T, N: Nat]` params;
  bounds parsed, see Limits), `comptime fn name(...) ...` (DY-REFL
  context), `wcet[Tier(budget: ...)]` fn attributes (TC-V: tier/budget
  carried, annotated call graph must be acyclic), `struct Name { f: T, ... }`,
  `enum Name { .Variant(T, ...), .Pair { f: T }, .Unit }`,
  `trait Name { type Assoc; fn m(&self) -> T; }`,
  `impl [Trait<Args> for] Type { items }` (inherent and trait impls;
  methods take `self` / `&self` / `&mut self` receivers), and top-level
  `type Name[<params>] = Target;` aliases (DY-ID identity).
- Types: integers (all `i*`/`u*` spellings form the one `i64` kind —
  width/range checking deferred), `Bool`, `str`/`Str`/`String` (one
  `str` kind), `char`, floats (names
  only), `Unit`, tuples, `Result<T,E>`, `Option<T>`, `&T` / `&mut T`,
  `Handle<T>`, `Chan<T>` (name only), user struct/enum types with type
  arguments, generic parameters, and associated-type projections
  `<T as Trait<Args>>::Assoc` / `T::Assoc` / `Self::Assoc`, and the
  indexed square-bracket builtins `Array[T, N]` / `Tensor[T, S]` /
  `Bytes[N]` (angle spelling tolerated, `Succ(N)` index terms included)
  plus `Vec<T>`/`Cell<T>` and the heap wrappers
  `Shared<T>`/`Sealed<T>`/`SendOwner<T>`/`AllocError`, the erasure
  builtins `Erased` (named) and `TypeId` (non-generic), and single-trait
  `dyn Trait` (optionally `&dyn Trait`/`&mut dyn Trait`).
  Unknown/error recovery uses a wildcard type that unifies with anything,
  so one bad node yields one diagnostic, not a cascade.
- Expressions: literals (incl. char literals `'x'` (one scalar or
  escape) and list literals `[..]` and byte strings
  `b".."`, heterogeneous/ragged literals diagnosed), vars,
  `+ - * / % << >>`, comparisons, `&&`/`||`, unary `- ! *`, borrows
  `&x`/`&mut x`/`&x.f`, calls and method calls `v.m(..)` — call arguments
  may be labelled (`capacity: n`, `on: xs`, `budget: n`, `init: v`,
  `slot:`/`timeout:`/`policy:`; user fns match labels to parameter
  names), `Ok(..)`/`Err(..)`/`Some(..)`/`None`, `.Ctor(..)` enum
  construction, struct literals `Name { f: e }` (shorthand `{ f }` too),
  field access `v.f`, indexing `a[i]`/`t[i, j]` (constant out-of-range
  diagnosed), slices `x[a..b]`/`x[a..]`/`x[..b]`/`x[..]`/`..=` and
  ranges `a..b` in `for` (text slice -> `str`, Bytes slice -> `Bytes`,
  constant interior slice endpoints diagnosed, integer indexing of
  `str` ill-typed), `alloc[Domain] T(..)` / `promote[Domain](x)` (basic domain
  check: canonical domains or a bound heap handle; user
  `alloc[RuntimeHeap]` is `UNKNOWN_ALLOC_DOMAIN`), generic calls
  `reshape[Target](x)`, postfix `?`, `.join()`, `if`/`while`/`for x in e`,
  `match`, bare blocks, `scope {}` / `spawn {}`, `a::b::f(..)` path
  calls (builtin `Duration`/`Timer`/`RetryBudget`/`Instant`
  associations, inherent-impl associated fns, qualified enum ctors,
  module-path fns; path values `i64::MAX`/`Duration::ZERO`/enum units),
  casts `e is T` / `e as T` / `e as? T` / `e as! T` (DY-CAST: plain `as`
  is numeric conversion or a `dyn` upcast only; `is`/`as?`/`as!` need an
  `Erased`/`dyn` source; `unsafe_cast` is E-DYN011), `.erased()` /
  `.type_id()` / `type_id<T>()` and comptime-only `reflect<T>()`
  (`.name` descriptor field), pipe closures `|x| body` as fn values
  (standalone, and trailing `par_map`/`par_reduce`/`retry` forms --
  element closures must stay ParallelSafe and may not mutate captures),
  `cons(x, xs)` / `tail(xs)` (IX-OPS successor surface), and
  trailing-block `timeout(d) { }` / `retry(budget:) { }` /
  `every(...) { |tick| }` calls (body checked with its own return
  type; effects propagate). Builtin methods/fns in
  this subset: `Option.isSome/isNone/unwrap` (panic-charged)`/unwrap_or`,
  `Vec.push/pop/get/len`, `Cell.get/set/add`, `len(..)`, `Vec/Cell(..)`,
  `chan<T>(capacity:)` (positive const), `par_map`/`par_reduce`
  (`on:`/`init:`/`budget:` >= 1, element fn must be ParallelSafe-basic),
  `reshape`/`reshape_checked`, `clone_handle`, `seal`, `free`/`grow`,
  text `chars(..)`/`from_utf8(..)`/`bytes_of(..)`/`to_string(..)` and
  `str.to_owned/push_str/push/chars`, `Bytes.to_owned/push`, timers
  `now()`/`remaining()`/`advance_fake_clock(..)`/`Duration.as_*`/
  `Timer::after` + `rearm/wait/disarm` (consuming)/
  `RetryBudget::new`/`watchdog(slot:, timeout:)` + `feed/disarm`, and
  actors `spawn_actor(capacity:, init:, handler)` (positive const
  capacity, inside `scope{}`, handler-derived `ActorRef<M, R, E>`) /
  `post`/`send`/`ask`/`stop` (function and method forms; `send` stays
  the chan op unless its first argument is an `ActorRef`).
- Statements: `let [mut] pattern [: T] = e;` (patterns: binding, tuple,
  struct), `x = e;`, `x.f = e;`, `a[i] = e;`, `*r = e;`, expression statements,
  `return [e];`, `fail e;`, `break;`, `continue;`, plus a block tail
  expression (no `;`) as the block value. `match` is a block statement
  (a following `;` is SV203).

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
- Shifts `<<`/`>>` need i64 operands and yield i64. A literal-constant
  amount outside `[0, 64)` is `BAD_SHIFT` (skeleton alias for spec
  `NOVA-OP004`; SEMANTICS.md §4 -- constant bad shifts never reach the
  runtime operator). The skeleton only const-evaluates literal amounts
  (literals, unary `-`, `+ - * << >>` over literals; widths all collapse
  to i64): a dynamic amount is type-checked only and traps `bad-shift`
  (exit 101) in the oracle when out of range. `<<` value overflow
  (e.g. `1 << 63`) is a runtime trap, not diagnosed here.
- String interpolation holes `{expr}` are re-parsed with this package's
  own parser and type-checked in the enclosing scope (TX-INTERP subset);
  a `Bytes` hole -- or a direct `print(b)` of `Bytes`/`&Bytes` -- is
  `TX-DISP` (`Bytes` has no `Display`; spec/text.md TX-DISP). Holes
  outside the subset (e.g. slices) are skipped, not fatal.
- Reserved erasure names (spec/dynamic.md DY-BAN): `dynamic`/`Any`/`any`
  in type position is `E-DYN001`; a user `struct`/`enum`/`trait`/`type`
  named `Any`/`dynamic`/`Erased`/`TypeId` is `E-DYN002` (other builtin
  type names redeclared are `DUPLICATE_DECL`). The words as variable
  names are fine. The rest of DY-*: implicit erasure to `Erased` /
  implicit `dyn` creation are `E-DYN003`/`E-DYN006`, malformed `dyn`
  forms `E-DYN004`, erased-surface misuse (field/method/`==` on
  `Erased`, field/other-trait method on `dyn`, dyn-ineligible trait)
  `E-DYN005`, plain-`as` downcast/cross-cast `E-DYN007`, invalid cast
  form (concrete source, `Erased` target, chaining) `E-DYN008`, owned
  erasure of a borrowed-region struct `E-DYN009`, runtime `reflect<T>`
  `E-DYN010`, `unsafe_cast` `E-DYN011`, and `TypeId<T>` / value-form
  `type_id` misuse `E-DYN012`. `dyn Trait` method calls dispatch on the
  trait's declared methods (single trait only, effects charged);
  plain-`as` upcasts require the concrete impl (or a declared
  supertrait chain for `dyn Sub as dyn Super`).
- `Ok(e)` : `Result<type(e), _>`, `Err(e)` : `Result<_, type(e)>`
  (`_` unifies with any component).
- `e?`: `e` must be `Result<T,E1>`, the enclosing fn must return
  `Result<T,E1>` (error types must match — the skeleton implements the
  direct-`From` rule as equality; no transitive closure), result is `T`.
  Stdlib actor/timer error enums (`SpawnError`/`PostError`/`SendError`/
  `AskError`/`CancelError`/`TimeoutError`/`RetryError`/`TimerError`/
  `WatchdogError`/`TimeError`/`PeriodicError`) are exempt from the
  mismatch diagnostic at this basic level (no `From` conversions are
  modelled for them yet); their precise `Result` payloads still pin.
- `fail e;`: enclosing fn must return `Result<_,E>` and `e : E`.
- A `Result<Unit, E>` fn whose body has no tail value (fall-off-end),
  a `()` tail, or a bare `return;` is an implicit `Ok(())`.
- Discarding a `Result` as an expression statement is `MUST_USE_RESULT`.

## Structs, enums, `match` (GRAMMAR.md §3.4/§5.1)

- Struct literals require exactly the declared fields (`MISSING_FIELD`,
  `UNKNOWN_FIELD`, `DUPLICATE_FIELD`, value types checked); field access
  on structs (through `&T` too) yields the declared type with generic
  substitution. Enum construction is `.Variant(..)` / `.Variant { .. }`
  resolved against the *expected* type (threaded through `let`
  annotations, `return`, call arguments, struct fields, match arms,
  assignments); with no expected type a uniquely-named variant resolves,
  an ambiguous one is `UNKNOWN_VARIANT`.
- `match` pattern forms: `.Ctor(..)`, `.Ctor { f: p, .. }`, `Name { .. }`
  (struct), tuples/`()`, literals (int/str/bool), `_`, bindings,
  `|` alternatives (arm level), `name @ pattern`, and `&`/`inout`/`move`
  mode prefixes (only `&` has an effect here: it dereferences).
  Alternatives must bind the same names at the same types.
- Exhaustiveness is a real pattern-matrix check (specialization/default
  matrices). Finite constructors (user enums — nested payloads included,
  `Result`, `Option`, `Bool`, tuples, structs) plus literal defaults for
  `int`/`str` are covered; a missing case is `NON_EXHAUSTIVE_MATCH` whose
  message carries one concrete witness pattern (e.g. `` `.Rect(_, _)` ``,
  `` `.Wrap(.B)` ``, `` `P { .. }` ``). `when` guards are `Bool`-checked
  (`GUARD_NOT_BOOL`) and **never** count toward coverage. An arm whose
  patterns are all covered by earlier *unguarded* arms is
  `REDUNDANT_MATCH_ARM` (spec `NOVA-TYPE011` for both codes). `fail e`
  arms diverge like `fail` statements.

## Traits and impls — basic coherence (GRAMMAR.md §3.5)

- Every associated type declared in a trait (`type Item;`) must be bound
  by a trait impl: missing bindings are `MISSING_ASSOC_TYPE`, bindings
  the trait does not declare are `UNKNOWN_ASSOC_TYPE`. Associated-type
  defaults (`type Item = T;`) are `ASSOC_DEFAULT_NOT_ALLOWED` and GATs
  (generic parameters on the declaration/binding) are `GAT_NOT_ALLOWED`
  (spec `NOVA-TYPE009`) — neither exists in v1.
- Trait methods must all be implemented (`MISSING_TRAIT_METHOD`), impl
  methods the trait does not declare are `UNKNOWN_TRAIT_METHOD`, and an
  impl method whose parameters/return type differ from the trait head
  (after `Self`/trait-argument substitution) is
  `METHOD_SIGNATURE_MISMATCH`. Duplicate `(Trait, Self)` impls are
  `DUPLICATE_IMPL` (coherence; spec `NOVA-TYPE007`).
- Orphan rule: a trait impl is legal only when the trait is local **or**
  the `Self` head is a local struct/enum (`ORPHAN_RULE`, spec
  `NOVA-TYPE007`). This is a single-file checker: items declared in the
  file are local, so `impl LocalTrait for i64` passes, while
  `impl ExternalTrait for i64` fails with `ORPHAN_RULE` and
  `impl ExternalTrait for LocalStruct` fails with `UNKNOWN_TRAIT`
  (no external-trait registry exists here — see Limits). Inherent impls
  require a local head.
- Method bodies (trait and inherent) are checked like `fn` bodies against
  their own effect sets, with `self` bound per the receiver spelling.
  Calls `v.m(..)` dispatch on the receiver's static head type and charge
  the method's declared effects; projections `<T as Trait>::Assoc` and
  unambiguous `T::Assoc`/`Self::Assoc` resolve against impl bindings.

## Effects (`!{...}`, closed atom set — GRAMMAR.md §3.2)

Inferred ⊆ declared is required when a `!{...}` set is written;
over-declaration is allowed (unused-effect warnings are deferred). A fn
with **no** effect set written has effects=None (as in `mir/lower.py`):
inferred effects are not enforced for it. Unknown atoms are
`UNKNOWN_EFFECT`. Charges:

| construct | charged atoms |
|---|---|
| call to user fn | that fn's *declared* set |
| method call `v.m(..)` (trait/inherent impl) | that method's *declared* set |
| `sleep(..)` / `suspend(..)` | `Suspend` (`sleep(Duration)` also `ClockRead`) |
| `recv(..)` / chan `send(..)` | `Suspend`, `sync` |
| `h.join()` | `Suspend`, `sync` |
| `spawn { .. }` | `ThreadSpawn` |
| `scope { .. }` | `Suspend` (exit auto-joins) |
| `print(..)` | `IoWrite` |
| `spawn_actor(..)` | `ThreadSpawn` |
| actor `post`/`send`/`ask`/`stop` | `sync` |
| `now`/`remaining`/`Timer`/`watchdog`/`timeout`/`retry`/`every` timer ops | `ClockRead` (`Timer.wait` and `every` also `Suspend`) |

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
- Places are `x`, field chains `x.f.g`, and `*r` (index places are
  outside the subset). `&x.f` / `&mut x.f` register a borrow of the root
  `x` (conservative); field assignment through a `let mut` root or an
  `&mut` holder is allowed, otherwise `IMMUTABLE_ASSIGN`.

## Diagnostic codes

`TYPE_MISMATCH`, `UNKNOWN_TYPE`, `UNKNOWN_NAME`, `ARITY`,
`RETURN_MISMATCH`, `MUST_USE_RESULT`, `TRY_NOT_RESULT`,
`TRY_NOT_RESULT_FN`, `TRY_ERROR_MISMATCH`, `FAIL_NOT_RESULT`,
`FAIL_TYPE_MISMATCH`, `MISSING_EFFECT`, `UNKNOWN_EFFECT`,
`BORROW_CONFLICT`, `IMMUTABLE_ASSIGN`, `NON_PLACE_BORROW`,
`BREAK_OUTSIDE_LOOP`, `CONTINUE_OUTSIDE_LOOP`, `DUPLICATE_FN`,
`BAD_SHIFT` (literal-constant shift amount outside `[0, 64)`;
spec `NOVA-OP004`), `E-DYN001`..`E-DYN012` (spec/dynamic.md DY-*;
see the DY-BAN bullet above), `WCET_CYCLE` (recursive `wcet[...]`
annotated call graph; timers.md TC-V1 / NOVA-T007), `TX-DISP`
(`Bytes` has no `Display` in interpolation/`print`; spec/text.md
TX-DISP),
struct/enum/match: `DUPLICATE_DECL`, `DUPLICATE_FIELD`,
`DUPLICATE_VARIANT`, `UNKNOWN_FIELD`, `MISSING_FIELD`,
`UNKNOWN_VARIANT`, `NON_EXHAUSTIVE_MATCH` (message carries the missing
witness pattern; spec `NOVA-TYPE011`), `REDUNDANT_MATCH_ARM` (spec
`NOVA-TYPE011`), `GUARD_NOT_BOOL` (spec `NOVA-TYPE012`),
`PATTERN_BINDING_MISMATCH`,
trait/impl: `DUPLICATE_ASSOC_TYPE`, `MISSING_ASSOC_TYPE`,
`UNKNOWN_ASSOC_TYPE`, `ASSOC_DEFAULT_NOT_ALLOWED`, `GAT_NOT_ALLOWED`
(spec `NOVA-TYPE009`), `UNKNOWN_TRAIT`, `MISSING_TRAIT_METHOD`,
`UNKNOWN_TRAIT_METHOD`, `METHOD_SIGNATURE_MISMATCH`, `DUPLICATE_METHOD`,
`DUPLICATE_IMPL`, `ORPHAN_RULE` (spec `NOVA-TYPE007`),
`AMBIGUOUS_PROJECTION` (spec `NOVA-TYPE008`).

Parse-level (raised, not returned): `SV201` missing `;`, `SV202` empty
`;`, `SV203` forbidden `;`, `SV205` other expectation/subset errors.

## Layout

| File | Role |
|---|---|
| `lexer.py` | tokens; `ParseError` with SV codes |
| `ast_nodes.py` | typed AST (types/effects/borrows kept) |
| `parser.py` | recursive descent; strict `;` (SV201/SV202/SV203) |
| `cst_json.py` | Rust CST JSON (`nova-parser --json`) -> AST; `check_source_json` |
| `checker.py` | types + effects + borrows + structs/enums/match + trait/impl coherence; `Diagnostic`, `Ty` |
| `__main__.py` | CLI; exit 0 ok / 1 diagnostics / 2 parse error |
| `tests/test_checker.py` | valid, borrow conflict, missing Suspend, shifts, SV201, CLI |
| `tests/test_checker_structs_traits.py` | structs/enums/match witness, trait/impl coherence legal+illegal, first10 enum/option examples |
| `tests/test_checker_extensions.py` | labelled args, indexed/alloc, Option/Vec/Cell/par/reshape builtins |
| `tests/test_checker_oracle_constructs.py` | path calls, trailing timeout/retry/every, slices/ranges, actor stdlib, timer/text builtins |
| `tests/test_checker_dynamic.py` | DY-* casts/erasure/dyn/TypeId/reflect, pipe closures + ParallelSafe, square generics/Succ, wcet tiers, spawn borrow capture |

## Subset limits (structs/enums/match/traits)

- **Single file only.** No `mod`/`use`/top-level `const`
  (parser `SV205`); top-level `type` aliases convert (DY-ID) but carry
  no generic-index binders; `pub` is parsed and dropped (no visibility
  checks).
  Every top-level item in the file counts as *local* for the orphan
  rule, and there is no external/prelude trait registry — a foreign
  trait on a local `Self` is therefore `UNKNOWN_TRAIT`, not legal.
- **Generics are shallow.** `<T>` params on fn/struct/enum/trait/impl
  parse and capture at calls/constructions (a repeated `T` is enforced
  there), and named types check argument *count*; but bounds
  (`T: Trait`), `where` clauses, and supertraits are parsed and **not
  enforced** (no unsatisfied-bound checking, spec `NOVA-TYPE010`).
  Const type arguments (`Array<T, 4>`, `Succ(N)`) convert to shape
  terms with structural (no-solver) unification; square generic
  parameter lists parse on fn heads only. Unbound parameters degrade
  to the wildcard type.
- **Traits:** `dyn Trait` values dispatch on the trait's methods, but a
  `T: Trait` generic parameter still has no methods this checker can
  dispatch on (bounds are parsed, not enforced), no default
  method bodies (a trait `fn` with a body is a parse error, SV201),
  trait `const` values are type-converted but not value-checked, and
  impl-vs-trait *effect* compatibility is not enforced (each impl body
  is checked against its own declared set). Method dispatch keys on the
  dereferenced head name, so an `impl Tr for &T` conflates with `T`, and
  receiver borrow modes (`&self` vs `&mut self`) are not enforced at
  call sites. Orphan locality of the `Self` head means a *bare* local
  struct/enum name; `&Local`, tuple, and projection heads are non-local.
- **Match:** `|` alternatives only at arm level (nested or-patterns in
  payloads are a parse error), no range patterns, float literal
  patterns unsupported (no lexer literal for them), `inout`/`move`
  modes parsed but semantically ignored, coverage skipped for
  `unknown`/generic-parameter scrutinees, and the witness names one
  missing pattern, not every missing case.
- **Ctors:** `.Ctor` with no expected type falls back to a unique
  variant by name (grammar says expected-type resolution — the lenient
  fallback is a subset convenience). No tuple/unit structs, no
  per-field visibility, no move/`Copy`/drop field semantics.

## Non-goals

Integer widths and literal ranges per-width,
full WCET structural budgets (only the acyclic-graph rule is enforced),
`Copy`/move analysis for cast extraction ownership (borrowed-source
`as? T` shapes are not distinguished),
channels/`select`/`shield`, move/drop analysis, and unused-effect
warnings.

# Nova Flow-Sensitive Refinements — `Option<T>`, Predicates, Joins (text-only section, v1)

Status: section text for SPEC-0001 synthesis. Cites SPEC-0001 (Errors, Patterns,
Ownership, Numerics, Associated types, Comptime, Concurrency, Effects, Keywords,
Visibility, Stdlib rows) and `spec/GRAMMAR.md` (canonical spellings: angle
generics, leading-dot constructors, `match`, no `if let`, no float patterns);
does NOT restate their values divergently. Older slices spelling `Option[T]`
are superseded by GRAMMAR's angle form `Option<T>`. Surface spellings
`isSome()` / `isNone()` / `unwrap()`, the `pred` declaration, and float query
names are provisional grammar; semantics, verdicts, and diagnostics are
normative regardless of spelling (a grammar rename is mechanical and MUST NOT
change verdicts). Local IDs `FL-*`; diagnostics `NOVA-FT001..FT012` are
provisional pending DLOG renumbering into the NC/INV registry (cf. `NOVA-I*`
in `spec/indexed.md`, `NOVA-T*` in `spec/timers.md`). `FT` = flow typing.

## 0. Principles

- FL-0.1 Flow facts are checker-local, not types. A refinement is a compile-time
  proposition about one place at one program point (`x` is `.Some`, `p(x)` held).
  It never appears in a type, signature, field, or storage (FL-GEN), has no
  runtime representation, and is erased exactly like an index kind in
  `spec/indexed.md` (IX-ERASE). Two places of type `Option<T>` differ only in
  what the checker currently knows about them.
- FL-0.2 Soundness over cleverness. The checker derives a fact only from the
  recognized forms in FL-REF/FL-PRED. There is no arithmetic solver, no
  interprocedural inference through ordinary functions, and no unfolding of
  arbitrary function bodies: an unrecognized form yields a plain `Bool` value
  and no refinement — not a checker-specific guess. (Same "no solver" stance as
  IX-IDX equality / IX-CONV provability.)
- FL-0.3 Facts attach to places, snapshotted at evaluation time. A fact is
  about the value a place held when the recognizing test ran. Anything that can
  change that value invalidates the fact (FL-JOIN).
- FL-0.4 Absence has exactly one representation (FL-OPT). Flow refinement
  exists to make that representation usable without null checks scattered by
  hand — there is no second, unchecked absence channel for it to miss.

## FL-OPT `Option<T>`: some/none is the only absence

`Option<T>` is a core builtin sum type (SPEC-0001 Stdlib row: modules
core/collections/...; `Option` home is DLOG proposal 1) with exactly two
variants, written with GRAMMAR's leading-dot constructors:

| Variant | Spelling | Payload |
|---|---|---|
| some | `.Some(v)` | one `v : T` |
| none | `.None` | none — absence of a `T` |

- Generic over any `T` with angle brackets everywhere: `Option<T>`, nestable
  (`Option<Option<T>>` — inner and outer absence are independent facts, FL-REF).
  Square brackets `Option[T]` are not type syntax (GRAMMAR §3.3, §9).
- Copy/move follows `T`: `Option<T>` is `Copy` iff `T` is; otherwise it moves
  (SPEC-0001 Ownership row). A move to a new simple place in the *same*
  activation carries the fact snapshot (`let y = x;`, FL-REF); crossing any
  function/closure/task/channel boundary resets it to `⊤` (FT008, FL-JOIN).
- **No null. Ever.** Every value of every type `T` is a real `T`; `null`, `nil`,
  `undefined`, a zero pointer, an empty-string sentinel, or a default `T` used
  as "absent" do not exist in v1. Assigning `.None` to a non-`Option` type,
  assigning an `Option<T>` where `T` is expected, a nullable spelling (`T?`,
  `Option` of pointer), and `null`/`nil` literals in any position are all
  NOVA-FT001. There is no FFI/raw-pointer surface in v1 (SPEC-0001 Stdlib row)
  that could smuggle a null in from outside, so this is closed: the only ways
  to obtain absence are `.None` and APIs returning `Option<T>` (e.g.
  `remaining()`/`effective_deadline()` returning `Option[Duration]` in
  `spec/timers.md` TC-D5, in pre-GRAMMAR spelling).
- Discriminant partition is total: every `Option<T>` value is `.Some` xor
  `.None`, with no third state (no null, no uninitialized, no indeterminate).
  Hence — uniquely, cf. FL-FLT — `!x.isSome()` and `x.isNone()` are equivalent
  refinements, and the complement of a some-test is a usable none-test.

### API (proposed stdlib `core` signatures; effects normative)

```nova
pub fn Option<T>::isSome(&self) -> Bool !{};
pub fn Option<T>::isNone(&self) -> Bool !{};
pub fn Option<T>::unwrap(self) -> T !{panic};
pub fn Option<T>::unwrap_or(self, fallback: T) -> T !{};
```

- `isSome()` / `isNone()` are pure discriminant queries: no effects, O(1), no
  bound on `T` required (discriminant check, not equality — FL-GEN). They do
  not consume or invalidate their receiver (FL-JOIN).
- `unwrap()` is the consuming payload extraction. It is legal **only** on a
  place the checker currently refines as `.Some` (FT002 otherwise — the
  unchecked form does not exist in v1; the runtime panic path is unreachable on
  a conforming program and the `panic` atom is charged conservatively).
  Extracting from a borrow (`&opt`) yields `&T` via `match` with a `&` pattern
  (GRAMMAR §5.1 pattern modes), not via `unwrap()`.
- `unwrap_or(fallback)` is the total, unrefined extraction: legal anywhere,
  yields `fallback` on `.None`. Fallible APIs still return `Result<T,E>` with
  must-use checking (SPEC-0001 Errors row, NOVA-E001..E007); `Option` is for
  absence of a value, not a second error channel, and `?` does not apply to it.
- `match` extraction is the canonical form and needs no API call:

```nova
fn show(x: Option<i64>) -> i64 !{} {
    match x {
        .Some(v) => v,
        .None => 0,
    }
}
```

## FL-REF Refinements: `isSome` / `isNone` / `match`

Fact states per place: `Some`, `None`, or unknown (`⊤`, no fact). Recognized
triggers, and only these, produce or consume facts:

| Form | True branch / arm | False branch / continuation |
|---|---|---|
| `x.isSome()` | `x : Some` | `x : None` |
| `x.isNone()` | `x : None` | `x : Some` |
| `!x.isSome()`, `x.isSome() == false`, `x.isNone() != true` | `x : None` | `x : Some` |
| `!x.isNone()` (and symmetric spellings) | `x : Some` | `x : None` |
| `p(x) && q(x)` where `p`, `q` are recognized tests | both facts (left-to-right; both are pure, so order is unobservable) | no fact (either operand may have failed) |
| `p(x) \|\| q(x)` | no individual fact (disjunction only) | both negations (`x : None` if both tests are `x.isSome()`) |
| `match x { .Some(v) => …, .None => … }` | arm-local: scrutinee refined, `v` bound to payload (`T`, `&T`, or `inout T` per pattern mode) | exhaustiveness required (FT004); no `if let` (SPEC-0001 Patterns row) |
| `x = .Some(v);` / `x = .None;` | assignment *creates* the fact for `x` from this point | any other assignment sets `⊤` (FL-JOIN) |
| `let y = x;` (copy or move) | `y` starts with `x`'s current fact | source fact dies with a move |

Rules:

- Payload access (`x.unwrap()`, `.Some(v)` binding used as `T`) requires the
  `Some` fact on that exact place at that point; using it under `⊤`/`None` is
  FT002. In the `None` arm the payload simply does not exist — referring to it
  is FT002, not a runtime case.
- Guards (`when`, GRAMMAR §5.1) add facts only from recognized tests in the
  guard expression, within that arm. A guard on a `.None` arm cannot conjure a
  payload.
- `while x.isSome() { … }`: the `Some` fact holds in the body (re-established
  by the condition each iteration); the loop-exit continuation holds `None`
  only if every exit path agrees (FL-JOIN `break` rule).
- Early exit strengthens the continuation: `if x.isNone() { return …; }` (or
  `fail e;` in a `Result` fn) leaves `x : Some` afterwards, because the `None`
  path never reaches the continuation. This is the normal idiom; the `else`
  branch is not needed to obtain the fact.
- Tests on non-places (`f().isSome()`, `a[i].isSome()` with runtime `i`) refine
  only the temporary within that expression. The checker MUST NOT transfer the
  fact to `a[i]` or to any callee's view afterwards.

## FL-PRED Predicate declarations

A `pred` declaration gives one named, pure `Bool` function refinement power.
It is the *only* way a user-written test refines; calling an ordinary `Bool`
function — however obvious its body — refines nothing (FL-0.2). This keeps
refinement modular: a callee's signature, not its body text, is the contract.

```nova
pub pred positive(x: i64) -> Bool !{} {
    return x > 0;
}

pub pred inBounds<T>(s: &[T], i: i64) -> Bool !{} {
    return i >= 0 && i < len(s);
}
```

- Form (provisional): top-level item `[visibility] pred name<generics>(params)
  -> Bool !{} { body }` (angle generics per GRAMMAR §3.3). `pred` is a proposed
  contextual keyword (SPEC-0001
  Keywords row budget; DLOG proposal 2), module-boundary `pub` only (Visibility
  row). A `pred` is not a macro (Comptime row: no macros v1): no expansion, no
  `!{…}`-invocation syntax; it is an ordinary pure function whose *call* the
  checker recognizes.
- The body *defines* the proposition. The checker does not trust the name: the
  fact gained at `positive(n)` true is exactly "the body, evaluated on `n` at
  this point, returned `true`". Author intent beyond the body has no standing —
  `pred positive(x: i64) -> Bool !{} { return true; }` gains the trivial fact
  and nothing else.
- Purity and totality of shape: a `pred` MUST declare `!{}`, MUST NOT call
  effectful functions, take `&mut` parameters, or mutate anything reachable;
  recursion (direct or mutual) between preds is banned (FT005), since facts
  must be acyclic snapshots. A trap inside the body (div-by-zero, SPEC-0001
  Numerics exit 101) traps *before* any refinement applies; refinements are
  only gained on a normal `true` return. `fail e;` in a `pred` body is ill-formed
  (it returns `Bool`, not `Result` — GRAMMAR §8 rule 3).
- Parameters are places. A by-value formal copies for `Copy` types; to
  refine a caller's non-`Copy` place the formal is `&T` (never `&mut T`), the
  call `inBounds(s, i)` borrows the argument place for the call, and the fact
  attaches to the caller's place (not the temporary borrow). `&mut` formals are
  FT005: a test that may mutate its subject cannot define a fact about it.
  Preds are not overloaded: a float variant needs its own name (FL-FLT).
- Use is exactly like the builtin tests: true branch gains `name(args…)`,
  false branch gains its formal negation (FL-FLT for why formal negation is
  weaker than complement arithmetic on floats). Composition follows FL-REF
  logic over the named propositions (`p(x) && q(x)`, `!p(x)`), and the checker
  may additionally decompose a pred body only along those same Boolean
  connectives over recognized component tests (`i >= 0 && i < len(s)` gains
  both conjunct facts in the true branch). No other unfolding: `positive(n)`
  does NOT license `n + 1 > 0`, `positive(n) && positive(m)` does NOT license
  `positive(n + m)` — there is no solver (FL-0.2).
- What a fact buys, concretely: in the true branch of `positive(n)`, the
  div-by-zero trap check for `x / n` is statically discharged (runtime
  semantics unchanged); in the true branch of `inBounds(s, i)`, indexing
  `s[i]` cannot panic (runtime check may be elided; semantics unchanged —
  the pred returned `true` on these very values). Outside the true branch
  (or after invalidation) both are ordinary trapping operations.

## FL-JOIN Joins and invalidation

Facts are a forward dataflow over the control-flow graph. The join rule is
**meet**: at any merge point a fact holds only if it holds on *every* incoming
path; conflicting facts join to `⊤` (unknown). A use requiring `Some` under
`⊤` is FT002/FT007 (the distinction: FT007 = the fact never held on all paths,
e.g. established inside one branch only).

| Merge point | Resulting fact |
|---|---|
| after `if` with test on both arms (no early exit) | meet(then-fact, else-fact) — typically `⊤` |
| after `if` where one arm exits (`return`/`fail`/`break`/`continue`) | the surviving arm's fact |
| after `match` | meet over arms that fall through |
| loop head | meet(entry fact, back-edge fact); if the body may mutate the place, the back-edge fact is `⊤`, so nothing survives the iteration boundary |
| `while` exit | condition-false fact, met with facts at every `break` site |
| `a && b` / `a \|\| b` short-circuit joins | per FL-REF table (true branch of `\|\|` and false branch of `&&` gain nothing) |

Invalidation — a fact on place `x` dies (becomes `⊤`) at:

- assignment to `x` or any subplace of `x` (`x = …`, `x.f = …`, `x[i] = …`,
  `x += …`), unless the assigned value is a `.Some`/`.None` constructor, which
  replaces the fact with the new one (FL-REF);
- any call receiving `&mut x`, a mutable closure capture of `x`, or an
  `&mut self` method call on `x` — invalidated *before* the call (the callee
  may change it); the fact after return is `⊤` until re-tested;
- moving `x` across an activation boundary — by-value argument, closure
  capture by move, `spawn` capture, channel send, or return: the source place
  is gone and the destination place starts at `⊤` (FT008), even for a closure
  or task created in the same activation/thread. (A move to a fresh simple
  place in the same activation, `let y = x;`, is the exception: `y` inherits
  the fact, FL-REF.);
- capture of `x` by a closure that mutates it, or any `&mut` derived from `x`
  while the fact is live (ownership makes most of these unrepresentable, which
  is the point — SPEC-0001 Ownership row, region inference, no lifetime syntax);
- a `defer` block: a deferred expression evaluates at scope exit (unified LIFO
  drop/`defer` stack), not at the `defer` statement, so facts at the `defer`
  point do NOT apply inside it. It sees `⊤` for every place it touches.

Non-invalidating: `isSome()`/`isNone()`/`pred` calls on `&x`; passing `&x` or a
`Copy` value; reading `x.f`; re-testing. Passing `&x` to an ordinary function
cannot invalidate: `&T` grants no mutation through that borrow, and no `&mut`
alias to `x` can coexist while the borrow is live (Ownership row).

Place discipline: facts attach only to simple places — a local/`let mut`
binding, a parameter, or a field path (`x.f.g`) rooted in one, with no index,
call, or dereference-of-computed-pointer step. Dereferencing an `&mut T`
parameter is a place inside that activation and may carry facts locally; they
never flow back to the caller's place (FT008 — the only interprocedural path
is the caller deriving a fact from its own `pred` call on its own place,
FL-PRED).

## FL-GEN Generics limits

- `isSome`/`isNone`/`unwrap`/`match` on `Option<T>` require **no bound on `T`**:
  discriminant inspection and payload projection are bound-free. A pred over
  `T`, by contrast, may use in its body only operations the declared bounds
  justify (`x < y` needs an ordering bound — provisional trait name `Ord`,
  DLOG proposal 4). Using an unjustified operation at declaration is FT009, at the
  pred declaration, never deferred to instantiation.
- No specialization (SPEC-0001 Associated types row: no defaults, no GATs, no
  specialization; coherence on `(Trait, Self)`). A generic body — `fn`, `pred`,
  or `match` over `Option<T>` — is checked once against declared bounds. A test
  that is true at `T = i64` but not provable under the bounds gains nothing at
  `T = f64`, and no instantiation gets a stronger fact than the generic check
  established. Refinement through a projection `<T as Trait>::Assoc` is
  discrimination on the projected `Option` only, never a fact about which impl
  is present.
- No refined types. There is no `Some<T>` type, no subtype per pred, no
  refinement parameters, and a fact cannot be stored in a field, returned as
  part of a signature, or used to equate two instantiations (FT009). A function
  whose contract is "requires `positive(x)`" must re-test its own parameter
  with that `pred` (FL-PRED) or receive the already-extracted payload — it
  cannot name a refined parameter type.
- Type parameters themselves are never refined: `if positive(t)` for `t : T`
  gains the proposition about *the value* `t`, not a narrowing of `T` to a
  subtype (there is no subtyping between instantiations in v1).
- `reflect<T>` is comptime-only and observes no runtime value or fact
  (Comptime row); `Erased` identity carries no `Some`/`None` information.
  Facts never cross a comptime boundary in either direction.
- Nested generics compose pointwise: `Option<Option<T>>` needs both layers
  tested before the inner payload is reachable — idiomatically by nested
  `match` (`match x { .Some(inner) => match inner { .Some(v) => …, .None => … }, … }`)
  or by binding the outer payload to a simple place first
  (`let inner = x.unwrap(); if inner.isSome() { … }`). Testing
  `x.unwrap().isSome()` refines only the temporary that call returns (FL-REF
  place discipline), not a place reachable from `x`. Each layer is an
  independent fact with its own invalidation.

## FL-FLT Float negation hazards

Floats (`f16 f32 f64`, SPEC-0001 Numerics row: strict IEEE, no FMA invention,
no reassociation; `f16` storage-only, arithmetic promotes to `f32`) break the
complement reasoning that is sound for integers and for `Option`. The checker
MUST NOT derive an ordered-comparison fact from the negation of a float
comparison, must not rewrite between negation spellings, and must not treat
float equality as reflexive — each is a distinct diagnostic below. These are
*checker* prohibitions: the runtime semantics are ordinary strict IEEE; what
is banned is claiming a static fact the runtime values do not support.

| Hazard | Fact that does NOT hold | Why | Code |
|---|---|---|---|
| NaN complement | `!(x > 0.0)` ⇒ `x <= 0.0`; else-branch of `x < 0.0` ⇒ `x >= 0.0`; `x >= 0.0 \|\| x < 0.0` exhaustive | every comparison with NaN is `false`, so both `x > 0.0` and `x <= 0.0` are false at NaN — the "complement" has a hole | FT010 |
| Signed zero | `x == 0.0` ⇒ sign of `x`, sign of `1.0 / x`, or `x < 0.0` | `+0.0 == -0.0` is `true`, but `1.0 / (+0.0) = +∞` and `1.0 / (-0.0) = -∞`; `-0.0 < 0.0` is `false` | FT011 |
| Negation spelling | `-x` ≡ `0.0 - x` ≡ `x * -1.0` (for refinement or sign purposes) | at `x = +0.0`: `-x = -0.0` but `0.0 - x = +0.0`; at NaN all three are NaN with unspecified sign/payload for flow purposes. Rewriting any pair changes the sign of a zero result | FT011 |
| Equality/reflexivity | `x == x` always true; `x` refined to a literal by `x == c`; float literal `match` patterns classify by value | `NaN == NaN` is `false`; `-0.0 == +0.0` conflates the two zeros. No float pattern production exists (GRAMMAR §5.1) | FT012 |

Normative consequences:

- `if positiveF(x) { … } else { … }` for a float pred declared separately
  (preds are not overloaded, FL-PRED), e.g.
  `pred positiveF(x: f64) -> Bool !{} { return x > 0.0; }`, gains, in the else
  branch, only the formal negation `¬positiveF(x)` — never `x <= 0.0`. Guards of
  the form `when !(x > 0.0)` likewise refine nothing ordered. Deriving the
  ordered fact anyway is FT010, CL-1. (For integers the complement IS sound —
  total order, no NaN — `!(n > 0)` ⇒ `n <= 0` may be derived; the ban is
  float-specific.)
- `-NaN` is NaN; its sign bit and payload MUST NOT be relied on by refinement
  (FT011). A pred or test may classify NaN (`isNaN`), but may not use the sign
  of a NaN as a fact channel.
- The one sound ordered complement for floats: under an established
  non-NaN fact. `if !isNaN(x) { if !(x > 0.0) { /* x <= 0.0 here */ } }` is
  legal, because the NaN hole is closed by the outer fact. Outside such a
  guard the same derivation is FT010. Float query names (`isNaN`, `isFinite`)
  are provisional stdlib/numeric spellings (DLOG proposal 5); semantics per this
  section regardless of name.
- Negating an `f16` place promotes to `f32` (Numerics row): `-x` for `x : f16`
  has type `f32`, refines nothing about the `f16` place, and converting back
  is an explicit conversion that may round or overflow to ±∞ — never a
  refinement-preserving rewrite (FT011).
- Integer contrast (no FT code — runtime semantics, SPEC-0001 Numerics):
  `-x` on `i64::MIN` traps exit 101, never wraps. In a pred body the trap
  precedes any fact; integer comparison complements remain sound because the
  order is total, but the negation *expression* is not total.

## Diagnostics (`NOVA-FT*`)

| Code | Meaning | Stage |
|---|---|---|
| NOVA-FT001 | Absence not via `Option<T>`: `null`/`nil` literal, `.None` assigned to non-`Option`, `Option<T>` where `T` expected, nullable spelling | CL-1 (CL-0 for the literal) |
| NOVA-FT002 | Payload access (`unwrap()`, `.Some(v)` use) without a current `Some` fact on that place; payload referenced in a `.None` arm | CL-1 |
| NOVA-FT003 | `isSome()`/`isNone()` (or `unwrap`) receiver is not `Option<T>` | CL-0 |
| NOVA-FT004 | `Option` `match` non-exhaustive (missing `.Some`/`.None`, no catch-all) or redundant arm | CL-0 |
| NOVA-FT005 | Illegal `pred`: effectful/impure body, `&mut` formal, non-`Bool` result, direct/mutual pred recursion, `fail` in body | CL-1 |
| NOVA-FT006 | Stale refinement: fact used after assignment, `&mut` pass, move, or inside `defer` (FL-JOIN invalidation) | CL-1 |
| NOVA-FT007 | Fact used at a join where it did not hold on all incoming paths (one-arm test, short-circuit disjunction, unguarded loop exit) | CL-1 |
| NOVA-FT008 | Refinement assumed across a boundary: callee assuming caller's test, facts carried through `spawn`/`join`, channel send/recv, or return | CL-1 |
| NOVA-FT009 | Generics violation: operand unjustified by bounds in a generic `pred`/body, refining a type parameter, storing/naming a refined type, specialization assumption | CL-1 |
| NOVA-FT010 | Float complement refinement: ordered fact derived from negated/else float comparison without an established non-NaN fact (NaN hole) | CL-1 |
| NOVA-FT011 | Float negation conflation: `-x`/`0.0 - x`/`x * -1.0` treated as interchangeable, sign of zero inferred from `== 0.0`, NaN sign relied on, `f16` negation treated as place-preserving | CL-1 |
| NOVA-FT012 | Float equality refinement: `x == x` assumed true, equality guard refining to a value/type, float literal (incl. `-0.0`) used as a `match` pattern | CL-0 (pattern) / CL-1 (guard) |

Verdict rule (SPEC-0001 Gate0: verdict + primary code): each illegal fixture
below names exactly one primary code; a checker emitting a different primary
code, or accepting the program, fails that fixture. Runtime traps reachable
only outside refined branches (unrefined division/indexing) are not
diagnostics: they are ordinary traps exit 101 (SPEC-0001 Numerics/Errors),
pinned separately.

## Conformance (fixtures in `conformance/`)

| File | Level | Pins |
|---|---|---|
| `legal/flow_option_match.nova` | CL-2 | FL-OPT, FL-REF match extraction both arms |
| `legal/flow_option_guards.nova` | CL-2 | FL-REF `isSome`/`isNone`, early-exit continuation fact, `unwrap_or` unrefined |
| `legal/flow_logic_and_join.nova` | CL-2 | FL-REF `&&` both-facts, FL-JOIN early-exit join, disjunction gains nothing |
| `legal/flow_pred_bounds.nova` | CL-2 | FL-PRED `positive`/`inBounds`, trap discharge in true branch only |
| `legal/flow_assignment_narrows.nova` | CL-2 | FL-REF constructor assignment re-narrows, `let` copy carries fact |
| `legal/flow_generic_option.nova` | CL-2 | FL-GEN bound-free `Option<T>` discriminant + payload, nested `Option<Option<T>>` |
| `legal/flow_float_nonan_complement.nova` | CL-2 | FL-FLT ordered complement under established `!isNaN` fact |
| `illegal/flow_null_literal.nova` | CL-1 | NOVA-FT001 |
| `illegal/flow_unwrap_unchecked.nova` | CL-1 | NOVA-FT002 |
| `illegal/flow_is_some_on_int.nova` | CL-0 | NOVA-FT003 |
| `illegal/flow_match_nonexhaustive_option.nova` | CL-0 | NOVA-FT004 |
| `illegal/flow_pred_impure.nova` | CL-1 | NOVA-FT005 |
| `illegal/flow_stale_after_mutation.nova` | CL-1 | NOVA-FT006 |
| `illegal/flow_join_one_path.nova` | CL-1 | NOVA-FT007 |
| `illegal/flow_refinement_across_spawn.nova` | CL-1 | NOVA-FT008 |
| `illegal/flow_generic_bound_missing.nova` | CL-1 | NOVA-FT009 |
| `illegal/flow_float_complement_nan.nova` | CL-1 | NOVA-FT010 |
| `illegal/flow_float_neg_zero_rewrite.nova` | CL-1 | NOVA-FT011 |
| `illegal/flow_float_pattern.nova` | CL-0 | NOVA-FT012 |

Fixtures use schematic entry (`fn main()`) and `print(...)` (console);
verdicts and payload semantics are normative, console spelling is not
(matching `spec/text.md` / `spec/indexed.md`). Each illegal fixture's header
names its primary `NOVA-FT*` code. Canonical-spelling examples (angle
generics, mandatory braces/`;`, `match` arms, trailing `!{…}`) follow
GRAMMAR; illegal fixtures are illegal exactly at their named code, not at
spelling.

## DLOG proposals raised by this slice (for SPEC-0001 amendment, not edited here)

1. Register `NOVA-FT001..FT012`, the `FL-*` IDs, and `Option<T>` (`.Some`/
   `.None`, `isSome`/`isNone`/`unwrap`/`unwrap_or`) in stdlib `core` —
   confirming angle-bracket spelling over squared `Option[T]` in older slices.
2. Add the `pred` top-level item (provisional form in FL-PRED) to GRAMMAR §3
   as a contextual keyword within the Keywords-row budget, with the
   ordinary-`Bool`-fn-refines-nothing rule (FL-0.2) ratified.
3. Confirm refined-only `unwrap()` (FT002 as a compile error, no runtime
   unchecked form) against the Errors row's trap discipline.
4. Confirm provisional bound-trait names (e.g. `Ord` in FL-GEN) for generic
   pred declarations.
5. Confirm stdlib float-query spellings (`isNaN`, `isFinite`) and home
   (`numeric` vs `core`) for the FL-FLT non-NaN guard idiom.
6. Confirm that cross-task/channel refinement transfer (FT008) stays banned
   in v1 even where a scoped borrow would make it sound, rather than relaxing
   per-borrow-kind.

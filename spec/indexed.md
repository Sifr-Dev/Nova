# Nova Indexed Types (Array / Tensor / Bytes[N]) — text-only section, v1

Status: section text for SPEC-0001 synthesis. Cites SPEC-0001 (Patterns,
Ownership, Errors, Numerics, Comptime, Concurrency rows) and `spec/text.md`
(TX-OWN/TX-DISP dynamic `Bytes`); does NOT restate their values divergently.
Surface spellings `Array[T, N]`, `Tensor[T, S]`, `Bytes[N]`, `Succ(n)`,
`reshape[...]`, `reshape_checked[...]`, `head`/`tail`/`cons`, and binder
kind annotations `N: Nat` are provisional grammar; semantics, verdicts, and
diagnostics are normative regardless of spelling (a grammar rename is
mechanical and MUST NOT change verdicts).
Documented exception to the GRAMMAR angle-generics rule: the square
brackets in `Array[T, N]` / `Tensor[T, S]` / `Bytes[N]` (and in
`reshape[...]` / `reshape_checked[...]`) are intentional and MUST NOT be
converted to angle brackets when non-indexed generics (`Result<..>`,
`Vec<..>`, ...) are converted per `spec/GRAMMAR.md` §3.3. Local IDs `IX-*`; diagnostics
`NOVA-I001..I012` are provisional pending DLOG renumbering into the NC/INV
registry (cf. `NOVA-A*` in `spec/SPEC-ALLOCATORS.md`).

## IX-TYPE The closed list: three indexed types, no others

Exactly three built-in indexed types exist in v1:

| Type | Index | Meaning | Runtime layout (index erased, IX-ERASE) |
|---|---|---|---|
| `Array[T, N]` | `N : Nat` | 1-D contiguous, exactly `N` elements of `T` in order | ptr + runtime len (+ elements) |
| `Tensor[T, S]` | `S : Shape` | multi-D contiguous, row-major; dims are the `Nat`s of `S`; `numel(S)` elements in row-major order | ptr + runtime len (= numel) + runtime dim sizes |
| `Bytes[N]` | `N : Nat` | 1-D contiguous, exactly `N` bytes (`u8` elements) | ptr + runtime len |

- `T` is an ordinary type (may itself be indexed: `Array[Tensor[T, S], N]`
  is legal; the index recursions must terminate, which finiteness of the
  written type guarantees).
- `Bytes[N]` is the fixed-length sibling of dynamic `Bytes` in
  `spec/text.md` (TX-OWN). Unindexed `Bytes` keeps its text.md meaning
  (owned, runtime length, `push`); the bracketed form is a distinct type.
  A byte literal `b"..."` unascribed has type dynamic `Bytes` (TX-OWN);
  ascribed/elaborated against `Bytes[N]` it must contain exactly `N` bytes
  (IX-OPS). `Bytes[N]` does not implement `Display` (TX-DISP, same as
  dynamic `Bytes`); neither do `Array`/`Tensor` in v1 — print elements or
  `len`, never the container.
- Dynamic siblings are not indexed types: `Vec<T>` (collections; the
  `Vec<i64>(capacity: n)` + `push` precedent in the allocator fixtures),
  dynamic `Bytes`, and slice views `[T]`/`[u8]` (TX-OWN). Conversion
  between indexed and dynamic is IX-CONV only.

## IX-IDX Index kinds and index terms

Four index kinds exist. Kinds are not types: no value can be stored in a
variable, field, or container with kind `Nat`/`Shape`/index-`Bool`/index-enum
(NOVA-I004).

| Kind | Terms | Notes |
|---|---|---|
| `Nat` | decimal literal `0,1,2,…`; binder `N`; `Succ(x)` | literal `k` is notation for `Succ^k(Zero)`; `Zero` is writable only via pattern (IX-PAT) / ascription against a literal |
| `Shape` | `()`; `(n1)`; `(n1, n2, …)`; binder `S`; `(h, t)` cons of `Nat` × `Shape` (pattern form IX-PAT) | rank = number of dims; `numel(()) = 1`, `numel((n)) = n`, `numel((a,b,…))` = product (closed shapes only, see IX-CONV) |
| `Bool` | `true`, `false`; binder `B` | erased; selects nothing at runtime in v1 (IX-PAT/IX-NEG) |
| enum | `.Ctor` of a declared enum; binder `M: SomeEnum` | erased; same restriction as `Bool` |

Rules:

- **No arithmetic in index terms (IX-NEG/I002).** The index-term grammar
  has no infix operators at any level: `N + 1`, `N - 1`, `N + M`, `N * M`,
  `2 * N`, `N / 2` are all ill-formed in type position, closed or open.
  Write `3` for a closed `1 + 2`, and `Succ(N)` for the one permitted step.
  The checker evaluating `2 * 3 = 6` while verifying a closed reshape
  (IX-CONV) is not user symbolic arithmetic and is not affected.
- **Non-constant terms are ill-formed (I005).** Anything that is not a
  literal, binder, or `Succ`/tuple construction — a runtime expression
  (`len(v)`, a variable, a call), a float, a negative literal — is rejected
  where an index is expected. Indices are comptime-known by construction.
- **Equality is structural, no solver.** Two `Nat` terms are equal iff
  equal after unfolding `Succ` chains to literals (binder `N` equals only
  binder `N` itself — same declaration). Two `Shape` terms are equal iff
  same rank and elementwise-equal `Nat`s. Unification at an instantiation
  may decompose: `Succ(N)` ≡ `3` solves `N := 2`. There is no equation
  solving, no `where`-clause index equations, and no search beyond this
  decomposition. Kind-confused positions (`Array[T, (2,3)]`,
  `Tensor[T, 3]`, a binder used as both `Nat` and `Shape`) are I001.
  A binder's kind may be inferred from a builtin index position
  (`Array[T, X]` forces `X : Nat`); an explicit `: Nat` / `: Shape`
  annotation always wins and conflicts are I001.
- **No user indexed types, no GADTs (I003).** Index binders may appear
  only in function type-parameter lists and in the three builtins above.
  A `type`/`struct`/`enum` declaration taking an index binder, a
  constructor that fixes or refines an index, and a pattern that refines
  an index through a user constructor are all rejected. (Builtin
  precedent unaffected: `chan<T>(capacity: N>0 const)` in SPEC-0001
  Concurrency is a builtin const parameter, not a user indexed type.)
  Generic functions may of course be generic over `Nat`/`Shape`/`Bool`/
  enum binders and instantiate the three builtins with them — that is the
  only extension mechanism v1 allows. Indexed types may appear as
  trait associated-type values (SPEC-0001 Associated types row) with no
  new mechanism.

## IX-ERASE Erasure

Indices are erased. Concretely:

- No index value is stored, boxed, passed, or reflected at runtime. The
  runtime length/dims of a value are ordinary runtime data (as in dynamic
  `Vec`/`Bytes`); they are what bounds checks and iteration use. They are
  not `Nat`/`Shape` values and cannot be matched, returned, or stored as
  indices (I004/I005) — feeding a runtime length back into a type requires
  IX-CONV (`reshape_checked` into a closed index).
- `Array[T, N]`, `Tensor[T, S]`, `Bytes[N]` have the same representation
  for equal element layouts regardless of index; the index is not part of
  runtime type identity, ABI, or layout. Two indexed types differing only
  in index have identical runtime representations and differ only at
  compile time — which is why IX-CONV reshape is metadata-only.
- `Bool`/enum indices are fully erased (no runtime slot exists at all).
  `reflect<T>` (SPEC-0001 Comptime row) is comptime-only and observes no
  runtime index: there is none to observe.

## IX-NEG No dependent runtime

- Case-splitting on an index (IX-PAT) is a compile-time operation, fixed
  before code generation per instantiation. There is no runtime dispatch
  on indices: an ordinary (non-`comptime`) function body MUST NOT match
  on an index binder to select behavior or result type (I004), even when
  all arms happen to typecheck. Analysis of a `Bool`/enum-indexed generic
  body is therefore index-independent in v1: such binders parameterize
  the API surface but confer no behavior and select no types. Using one
  to choose between e.g. `Array[T, 1]` and `Array[T, 2]` results is I004.
- Runtime `match` on values never refines indices. A pattern over an
  `enum`/`struct` value binds fields; it does not equate or refine any
  `Nat`/`Shape` binder (that would be a GADT, I003). The sole refinement
  mechanism is the IX-PAT index pattern, in comptime/type contexts only.
- No dependent pairs/functions-as-types: a runtime function's result type
  may mention its index binders only through the binders themselves and
  `Succ`/tuple constructions applied to them (e.g.
  `Array[T, Succ(N)]`), never through runtime values or arithmetic.

## IX-PAT Successor patterns (index patterns, comptime only)

Patterns over indices exist for exactly one purpose: decomposing `Succ`
(taking one element/dimension off the front) and the analogous closed
kinds, at compile time.

- `Nat`: `.Zero` and `.Succ(prev)` — `prev : Nat` is pattern-bound. There
  is no `pred(N)` term and no `N - 1` expression; the pattern binding is
  the only predecessor access (IX-IDX). In the `.Succ(prev)` arm the
  matched binder is refined to `Succ(prev)` for checking that arm only.
- `Shape`: `.Nil` (the `()` shape) and `.Cons(head, tail)` —
  `head : Nat`, `tail : Shape`; cons in term position writes the shape
  tuple directly, e.g. `(N, S)` heads a `Shape` binder's tail.
- `Bool`: `true` / `false` arms. Enum index: one `.Ctor` arm per variant.
- Exhaustiveness (SPEC-0001 Patterns row) applies: a `Nat` index match
  must cover `.Zero` and `.Succ(_)` (or a catch-all binder); redundant
  arms are diagnosed. Violations are I011.
- Legal contexts: `comptime` functions (fuel/depth charged per SPEC-0001
  Comptime row), and signature-level decomposition achieved by simply
  writing `Succ(N)` / `(h, t)` in a binder position. Ordinary function
  bodies: I004. Matching a runtime container value with `.Succ(...)`
  is ill-typed (I004): index patterns match binders, not values.

Example — the one useful generic shape, head/tail decomposition through
`Succ`, with body operations from IX-OPS:

```nova
fn first[T, N: Nat](a: &Array[T, Succ(N)]) -> T { return a[0]; }
fn skip_first[T, N: Nat](a: Array[T, Succ(N)]) -> Array[T, N] { return tail(a); }
comptime fn is_zero[N: Nat]() -> Bool {
    match N { .Zero => true, .Succ(_) => false, }
}
```

## IX-OPS Construction, indexing, iteration

- **Literals.** `Array` literal `[e1, …, eN]` infers `N` from the element
  count when unascribed-at-indexed-type, or checks the count against the
  ascribed `N`. `Tensor` literal is nested arrays, rectangular only:
  `[[1, 2], [3, 4]] : Tensor[i64, (2, 2)]`; innermost depth and every
  row length must agree with `S` (ragged literal = I010). A 1-D tensor
  literal is a flat `[...]` elaborated against `Tensor[T, (n)]`.
  `Bytes[N]` elaborates a byte literal of exactly `N` bytes. Element
  expressions are ordinary expressions of `T`; construction effects
  (`alloc`, per the allocator audit classification) are the caller's to
  declare (SPEC-0001 Effects row).
- **Indexing.** `a[i]` (`Array`/`Bytes[N]`, `i` a runtime integer, `i64`
  default per SPEC-0001 Numerics) yields `T` (`u8` for `Bytes[N]`);
  `t[i, j, …]` on `Tensor` uses one runtime index per dim, row-major;
  linear `t[k]` is also legal and indexes the row-major flattening.
  Out-of-range at runtime is a **panic** (trap, effect `panic`; SPEC-0001
  Errors — never a `Result`). A compile-time-constant index provably out
  of range for a closed index (`a[3]` on `Array[T, 3]`) is a compile
  error instead (I009), mirroring the constant-slice rule in
  `spec/text.md` TX-SLICE. For binder indices there is no static proof
  either way: the runtime check is always emitted.
- **Slicing yields dynamic views, never indexed types.** `a[i..j]` on
  `Array[T, N]` (resp. `Bytes[N]`, `Tensor` viewed linearly) has a slice
  view type (`[T]` / `[u8]`, borrowed, region-inferred per SPEC-0001
  Ownership) whose length is runtime data. An indexed slice type would
  require the symbolic term `j - i`; since IX-IDX bans symbolic
  arithmetic, slice results are dynamic by construction. Ascribing a
  slice to an indexed type is an implicit conversion: I008 (use
  IX-CONV). `String`/`Str` slicing is unchanged (TX-SLICE).
- **`len`** returns the runtime element count as `i64` (numel for
  `Tensor`): O(1), stored. It returns a runtime integer, not a `Nat`
  index (IX-ERASE).
- **Iteration** is in index/row-major order over elements.
- **Mutation** `let mut a`; `a[i] = v` with the same bounds rule as
  indexing; borrow discipline per SPEC-0001 Ownership (TX-OWN rule for
  views derived from the container).
- **Successor primitives** (builtins, provisional spellings): `cons(x, a)`
  with `x : T`, `a : Array[T, N]` gives owned `Array[T, Succ(N)]`
  (copying; effect `alloc`); `tail(a)` with `a : Array[T, Succ(N)]` gives
  owned `Array[T, N]` (copying; effect `alloc`); `head` is just `a[0]`
  under a `Succ(N)` binder (no separate operation). These are the only
  operations whose signatures mention `Succ` of a binder — they exist
  because `Succ` is the sole index constructor, not as a general
  peano-arithmetic API. `Tensor` analogues (`prepend_dim` etc.) are not
  in v1; reshape to `Array` first where IX-CONV proves it (IX-CONV).

## IX-CONV Conversions: reshape is the only conversion

Explicit only. There are no implicit conversions between indexed types,
nor between indexed and dynamic types, in assignment, ascription,
argument, or return position (I008). The single conversion mechanism is
**reshape**: re-tagging the same elements (same `T`, same row-major
linear order) under a different index. Reshape never converts elements:
`Array[i64, N]` → `Tensor[f64, S]` is not a reshape (I012; map it
yourself, out of scope).

### Static reshape — `reshape[Target](x)`

- `Target` is `Array[T, N']`, `Tensor[T, S']`, or `Bytes[N']` with `T`
  identical to the source element type (`u8` ≡ `Bytes` elements).
- **Provability rule (the whole rule).** `numel(source index) ≡
  numel(Target index)` must hold by (a) syntactic index equality after
  `Succ`-unfolding (IX-IDX), or (b) both indices closed, evaluated to
  concrete numbers by the checker. The definitional cases are instances
  of (a): `numel((n)) ≡ n`, so `Array[T, N] ↔ Tensor[T, (N)]` always
  reshapes; `numel(()) ≡ 1`. Anything whose proof needs a symbolic law —
  `numel((2, N)) = 2 * N ≡ N`, `numel((N, 1)) ≡ N` by a `×1` law,
  `Succ(N) ≡ N + 1` as an arithmetic identity — is **not provable** in
  v1: I007, with remedy "instantiate the binder to a closed index, or
  reshape between identical indices". (At a closed instantiation the
  same source text is checked by rule (b) and may pass.)
- Both closed and provably unequal is a static mismatch: I006 (not a
  runtime error — the checker knows).
- Semantics: required to be O(1) metadata-only re-tag in any implementation
  (same backing, same elements, same linear order; tensor runtime dims
  updated) — a representation requirement, unimplemented and unmeasured
  (REVIEW P-19; the definitional-identity cases above are the only
  discharged part). Owned→owned moves
  (no copy, no `alloc`); borrowed→borrowed view re-tag. Effect `!{}`
  beyond the source's own evaluation. Never panics — provability was
  discharged statically for the definitional/closed cases only.

### Runtime-checked reshape — `reshape_checked[Target](x) -> Result<Target, ReshapeError>`

For dynamic→indexed (and dynamic→dynamic-adjacent) crossings only:

- `Target` index MUST be closed (literals). A binder target would make
  the check `len(x) =?= <erased binder>` — a dependent-runtime proof
  obligation, banned (I004/I007 as applicable). Remedy: instantiate the
  generic at a closed index.
- Source is dynamic: `Vec<T>`, dynamic `Bytes`, or a slice view. An
  indexed source always takes the static route above (closed indices
  discharge or fail I006; binder indices fail I007 unless identical) —
  `reshape_checked` exists only for crossings the checker cannot decide.
- Checks `len(x) == numel(Target)` at runtime: success re-tags/moves as
  above; failure is `Err(.LengthMismatch(expected, actual))` — a
  `Result` (SPEC-0001 Errors), never a panic, never a truncating copy.
  Effect `!{}` (error payload is two `i64`s, non-allocating).
- Indexed→dynamic owned is the cheap direction and needs no check
  (length is already known): move re-tag `Array[T, N] → Vec<T>`,
  `Bytes[N] → Bytes`, `Tensor[T, S] → Vec<T>` (provisional spellings
  `to_vec`/`to_bytes`); borrowed indexed → dynamic view is full-range
  slicing (IX-OPS). Dynamic→indexed always goes through
  `reshape_checked` — there is no unchecked dynamic→indexed path in v1.

## Diagnostics (`NOVA-I*`)

| Code | Meaning | Stage |
|---|---|---|
| NOVA-I001 | Index-kind mismatch: kind-confused position (`Tensor[T, 3]`, `Array[T, (2,3)]`), binder used with two kinds, kind-annotation conflict | CL-0 |
| NOVA-I002 | Symbolic arithmetic in an index term (`N + 1`, `2 * N`, any infix index operator; remedy: literal or `Succ(N)`) | CL-0 |
| NOVA-I003 | User indexed type / GADT: index binder on a user `type`/`struct`/`enum`, constructor fixing/refining an index | CL-1 |
| NOVA-I004 | Dependent runtime: index used as a runtime value, runtime match on an index binder, index-based type/behavior selection in ordinary code, index stored in a field/container | CL-1 |
| NOVA-I005 | Invalid index term: runtime expression, float, or negative literal in index position (must be literal/binder/`Succ`/tuple) | CL-0 |
| NOVA-I006 | Static reshape numel mismatch: both indices closed/provable and unequal (`Array[i64, 6]` → `(2, 2)`) | CL-1 |
| NOVA-I007 | Reshape unprovable: equality needs a symbolic law or a binder target (`(2, N)` → `N`); remedy: closed instantiation or identical indices | CL-1 |
| NOVA-I008 | Implicit indexed conversion: ascription/argument/return crossing indexed↔indexed or indexed↔dynamic without `reshape`/`reshape_checked`; slice ascribed to an indexed type | CL-1 |
| NOVA-I009 | Constant index out of range for a closed index (`a[3]` on `Array[T, 3]`, constant tensor coordinate OOB) | CL-0 |
| NOVA-I010 | Ragged tensor literal: nested rows of unequal length, or literal shape ≠ ascribed `Shape` | CL-0 |
| NOVA-I011 | Index pattern match non-exhaustive or redundant (missing `.Zero`/`.Succ(_)`, missing enum-index variant) | CL-0 |
| NOVA-I012 | Reshape element-type change (`Array[i64, 3]` → `Tensor[f64, (3,)]`); reshape preserves `T` exactly | CL-1 |

Verdict rule (SPEC-0001 Gate0: verdict + primary code): each illegal
fixture below names exactly one primary code; a checker emitting a
different primary code, or accepting the program, fails that fixture.
Runtime out-of-bounds indexing is not a diagnostic: it is a panic
(IX-OPS), pinned separately.

## Conformance (fixtures in `conformance/`)

| File | Level | Pins |
|---|---|---|
| `legal/indexed_array_literal.nova` | CL-2 | IX-TYPE (`Array`), IX-OPS literal inference, `len`, indexing, mutation, iteration |
| `legal/indexed_tensor_shape.nova` | CL-2 | IX-TYPE (`Tensor`, `Shape`), nested literal, row-major `t[i, j]` and linear `t[k]`, numel `len` |
| `legal/indexed_bytes_fixed.nova` | CL-2 | IX-TYPE (`Bytes[N]` vs dynamic `Bytes`, TX-OWN), byte-literal elaboration, reshape to `Array[u8, N]` |
| `legal/indexed_reshape.nova` | CL-2 | IX-CONV static reshape closed↔closed, element order preserved across shape changes |
| `legal/indexed_reshape_checked.nova` | CL-2 | IX-CONV `reshape_checked` dynamic→closed-indexed, `Ok` and `.LengthMismatch` paths |
| `legal/indexed_successor.nova` | CL-2 | IX-PAT/IX-OPS `Succ(N)` signatures, head/tail/`cons` round-trip |
| `legal/indexed_generic_shape.nova` | CL-2 | IX-CONV binder proof by identical definitional index (`Tensor[T, (N)]` ↔ `Array[T, N]`) |
| `legal/indexed_oob_panics.nova` | CL-2 | IX-OPS runtime bounds panic on non-constant index (`// expect: panic`) |
| `illegal/indexed_kind_mismatch.nova` | CL-0 | NOVA-I001 |
| `illegal/indexed_symbolic_arith.nova` | CL-0 | NOVA-I002 |
| `illegal/indexed_nonconst_index.nova` | CL-0 | NOVA-I005 |
| `illegal/indexed_const_oob.nova` | CL-0 | NOVA-I009 |
| `illegal/indexed_ragged_tensor.nova` | CL-0 | NOVA-I010 |
| `illegal/indexed_nonexhaustive_succ.nova` | CL-0 | NOVA-I011 |
| `illegal/indexed_gadt.nova` | CL-1 | NOVA-I003 |
| `illegal/indexed_dependent_runtime.nova` | CL-1 | NOVA-I004 |
| `illegal/indexed_reshape_mismatch.nova` | CL-1 | NOVA-I006 |
| `illegal/indexed_reshape_unprovable.nova` | CL-1 | NOVA-I007 |
| `illegal/indexed_implicit_conversion.nova` | CL-1 | NOVA-I008 |
| `illegal/indexed_reshape_elem_type.nova` | CL-1 | NOVA-I012 |

Fixtures use schematic entry (`fn main()`) and `print(...)` (console);
verdicts and element semantics are normative, console spelling is not
(matching `spec/text.md`). Each illegal fixture's header names its
primary `NOVA-I*` code.

## DLOG proposals raised by this slice (for SPEC-0001 amendment, not edited here)

1. Register `NOVA-I001..I012` and the `Nat`/`Shape` index kinds; confirm
   that `Nat`/`Shape` are kinds, not runtime types (no `usize`/`isize`
   revival, SPEC-0001 Numerics).
2. Confirm coexistence of fixed `Bytes[N]` with dynamic `Bytes`
   (`spec/text.md` TX-OWN) — two `Bytes` spellings distinguished by the
   bracket, conversions only via IX-CONV.
3. Confirm slice view types `[T]` (generic form of text.md's `[u8]`) as
   the forced result of slicing indexed containers (IX-OPS).
4. Spellings/home for `reshape`, `reshape_checked`, `cons`, `tail`,
   `to_vec`/`to_bytes`, and binder kind annotations (`core` vs
   `collections`/`numeric` stdlib home) — semantics here are
   spelling-independent.
5. Confirm `Bool`/enum index binders are permitted but inert in v1
   (erased, no dependent selection, IX-NEG) rather than banned outright.

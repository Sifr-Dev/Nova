# Nova Dynamic Typing: Erasure, `dyn Trait`, Casts, `TypeId` — v1

Slice spec: the *only* two forms of type erasure in v1, the cast forms
over them, runtime type identity, and the comptime/runtime reflection
boundary. Normative language follows SPEC-0001 (cited as `S1`): angle
generics, braces mandatory, `;` after simple statements, `Result<T,E>`
with `Ok`/`Err` and postfix `?`, trailing `!{...}` effects, ownership
`let`/`let mut`/`&T`/`&mut T` with region inference (no lifetime syntax),
and traps (exit 101) for unrecoverable runtime failures (`S1` Errors,
Numerics, Ownership rows; `spec/GRAMMAR.md` surface syntax).

Status: surface spellings below (`dyn`, cast operators `is`/`as?`/`as!`,
`.erased()`, `type_id<T>()`) are the proposed GRAMMAR delta in §8;
semantics, verdicts, and diagnostics are normative regardless of a
mechanical rename. Local section IDs `DY-*`; diagnostics `E-DYN001..012`
provisional pending DLOG registration (cf. `NOVA-I*` in
`spec/indexed.md`, `NOVA-A*` in `spec/SPEC-ALLOCATORS.md`). The decisions
here restate, for this slice, the `S1` Comptime row: "`reflect<T>`
comptime-only; runtime `Erased` identity only, no structural reflection,
`unsafe_cast` unavailable".

## DY-BAN No `dynamic` type, no `Any` type

There is no dynamically-typed value type in Nova v1:

- No `dynamic` type, no `Any` type, no `any`/`object`-style catch-all in
  type position: `let x: Any`, `fn f(v: dynamic)`, `List<Any>` are all
  compile errors, **E-DYN001**, with remedy "use `Erased`, `dyn Trait`,
  a generic parameter, or an `enum`". A bare `dyn` with no trait is
  likewise E-DYN001 (§3).
- The words are not keywords: `dynamic`/`Any` as ordinary *identifiers*
  (a variable or field name) are unaffected — only their use as a type
  name is diagnosed. The adjective "dynamic" in prose ("dynamic
  dispatch", dynamically-sized `Vec`/`Bytes`/slices) names no type.
- Every value has a fully static type at every point. Erasure (§2)
  does not create a typeless value; it creates a statically-typed
  opaque container (`Erased` or `dyn Trait`) whose *contents* are
  hidden. No operation, cast, or defaulting recovers a type silently.
- The builtin erasure names are reserved in type position: a user
  `struct`/`enum`/`trait`/`type` declaration named `Any`, `dynamic`,
  `Erased`, or `TypeId` is **E-DYN002**. (Module-qualified user types
  with the same leaf name are a DLOG question, §10; unqualified
  shadowing in type position is E-DYN002 regardless.)

Choosing between mechanisms (informative): a closed set of alternatives
is an `enum` (exhaustive `match`, `S1` Patterns row) — preferred over
`Erased` + casts. A single known type is a generic parameter —
preferred for homogeneous code. `Erased` is for genuinely heterogeneous
or open-world storage; `dyn Trait` is for calling one trait's methods
on values of unknown concrete type.

## DY-TWO The only two erasures

Exactly two erasure types exist in v1. No other spelling erases,
boxes-opaquely, or existential-quantifies a type (`dyn Trait + Other`,
`Any`, `Box<dyn Trait>` sugar, and function-type existentials are not
additional erasures; see §3, §8).

| | `Erased` | `dyn Trait` |
|---|---|---|
| Hides | the concrete type and value layout entirely | the concrete type; exposes exactly `Trait`'s methods |
| Callable surface | none on the value itself (§2) | `Trait`'s object-safe methods only (§3) |
| Recover concrete | `is` / `as?` / `as!` to a concrete type (§4) | same (§4) |
| Runtime identity | stored `TypeId` of the concrete type (§6) | stored `TypeId` of the concrete type (§6) |
| Drop on last owner | concrete `drop` runs exactly once | concrete `drop` runs exactly once |
| Copy value | no (owned `Erased` is move-only even for `Copy` contents) | no (owned `dyn Trait` is move-only) |
| Borrowed form | `&Erased`, `&mut Erased` | `&dyn Trait`, `&mut dyn Trait` |

Common rules for both:

- Erasure is **explicit**. No implicit conversion to `Erased` or to
  `dyn Trait` exists in ascription, argument, return, assignment, or
  field-initialisation position; each crossing is either `.erased()`
  (§2) or a plain-`as` upcast (§4). An implicit crossing is **E-DYN003**
  (for `Erased`) or **E-DYN006** (missing `as dyn Trait`).
- Erasure never launders regions or effects: a borrowed erasure
  (`&Erased`, `&dyn Trait`) carries the source's inferred region and
  cannot outlive it; moving an owned erasure follows ordinary move
  rules. Erasure into a `scope{}` task is subject to the `S1`
  Concurrency scope rules like any other value.
- Owned erasure of a value whose type contains borrowed fields
  (a `&U`, slice view, or borrowed `Str` reachable in the type) is
  **E-DYN009** unless region inference proves the region static:
  an owned erased box must not dangle. Remedy: erase the borrowed form
  (`(&x).erased()`, `&x as dyn Trait`) or own the data (`String`
  instead of `Str`). Borrowed erasure of any type is always allowed.
- Erasure allocation, where it boxes, is a *known* allocation site
  charged `alloc` to the caller (§7) — never an unclassifiable site
  (`spec/SPEC-ALLOCATORS.md` fail-closed rule).

## DY-ERASED `Erased` and `.erased()`

`Erased` is the opaque-value erasure: a sealed container holding one
value of a statically unknown concrete type, its `TypeId` (§6), and the
glue needed to drop it and to extract it under a checked cast. It has
no fields, no methods, and no operations of its own.

Creating an `Erased` — the *only* way — is the explicit postfix method
`.erased()`:

```nova
let rect = Rect { w: 3, h: 4 };
let e: Erased = rect.erased();        // owned: moves `rect`, boxes it
let view: &Erased = (&rect).erased(); // borrowed: no move, no alloc
```

Normative rules:

- `expr.erased()` where `expr: T` (any concrete `T`, including generic
  instantiations and `dyn Trait` values) yields owned `Erased`,
  *moving* `expr` if `T` is non-`Copy`, copying the contents if `T` is
  `Copy`. The receiver type `Erased` itself is refused: `e.erased()` on
  an `Erased`/`&Erased` is **E-DYN003** (already erased; there is no
  re-erasure, no nesting, no `Erased<Erased>`).
- `(&expr).erased()` yields `&Erased`; `(&mut expr).erased()` yields
  `&mut Erased` — borrowed views, no copy, no allocation, region tied
  to the source exactly as `&T` is. These are the normal forms for
  inspecting a value you do not own.
- Plain `as` does **not** create an `Erased`: `rect as Erased` is
  E-DYN003. Nor does ascription/argument/return (`let e: Erased = rect;`,
  `take(rect)` where `take` wants `Erased`): E-DYN003, remedy
  `rect.erased()`. There is exactly one spelling, so every erased
  value in a program is visibly erased at its creation site.
- An owned `.erased()` charges `alloc` when the implementation boxes
  (borrowed `.erased()` never allocates). Whether a given `T` is
  boxed, stored inline, or small-value optimised is unspecified;
  conformance MUST NOT assert storage representation, only the
  `alloc` effect charge in the calling function's signature (§7).
- Operations on `Erased` values: field access, method calls,
  arithmetic, `Display`/interpolation, and `==` between `Erased`
  values are all **E-DYN005**. The complete permitted surface is:
  `type_id()` (§6), the casts of §4, being dropped, and being moved
  or passed by value/reference as an `Erased`. (Comparing identity is
  done on `TypeId`s, never on `Erased` values themselves — content
  equality does not exist at this type.)

## DY-DYN `dyn Trait` trait objects

`dyn Trait` is the trait-object erasure: a value (or borrow) whose
concrete type is hidden behind one trait's dispatch table. The type
names *exactly one* trait, fully applied:

```nova
trait Shape { fn area(&self) -> i64; }

let d: dyn Shape = Rect { w: 3, h: 4 } as dyn Shape;  // owned upcast (§4)
let b: &dyn Shape = &rect as dyn Shape;               // borrowed upcast
print(d.area());                                        // trait method: ok
```

Form rules (**E-DYN004** for the type form itself):

- `dyn` MUST be followed by exactly one trait reference. Bare `dyn`,
  and multi-trait forms (`dyn Shape + Named`), are E-DYN004: there is
  no intersection trait object in v1. To expose two traits, declare a
  supertrait (`trait Both: Shape + Named { ... }` per `S1` Associated
  types coherence rules) and erase to `dyn Both`, or keep `Erased`
  and cast to each `dyn Trait` on demand (§4).
- No associated-type bindings appear in a `dyn` type (there is no
  `dyn Trait<Item = X>` spelling), and a trait *with* associated types
  cannot be used with `dyn` at all (**E-DYN005**, below): the concrete
  associated type is exactly what erasure hides, and v1 has no
  default associated types to fall back on (`S1` Associated types row).
- Generic traits are permitted only fully applied with concrete type
  arguments (`dyn Store<i64>`); an unapplied or inferred trait argument
  in `dyn` position is E-DYN004.
- `dyn Trait` as a `type_id<T>()` argument or cast *target* is legal
  and means the wrapper type itself (§6, §4); it never denotes the
  hidden concrete type.

A trait is **dyn-eligible** iff every method is callable through a
trait-object pointer of unknown size. A trait is ineligible —
**E-DYN005** at every `dyn ThatTrait` use — if it declares any of:

- an associated type,
- a generic method (type parameters on a method),
- a method with a by-value `self` receiver (consuming the unknown-sized
  `Self`), or a method returning/accepting `Self` by value.

Receivers `&self`/`&mut self` (and `&Self`/`&mut Self` spellings) are
the callable forms. Plain (non-method) trait functions and trait
constants are not reachable through a `dyn` value at all.

Using a `dyn Trait` value:

- Only `Trait`'s methods (with its declared effects, §7) are callable
  on it. Calling a concrete type's own method, another trait's method,
  or accessing a field through `dyn Trait` is **E-DYN005** — remedy:
  downcast first (§4), which is checked, or add the operation to
  `Trait`.
- Creating `dyn Trait` from a value whose type does not implement
  `Trait` is an ordinary impl-resolution error (no `E-DYN` code, as
  for any missing bound). Creating it *implicitly* — ascription,
  argument, or return crossing from a concrete type to `dyn Trait`
  without the cast — is **E-DYN006**: the upcast spelling
  `x as dyn Trait` (§4) is the only owned/borrowed creation form
  besides passing an existing `dyn Trait` (or an `as?`/`as!` result,
  §4) onward.
- A `dyn Trait` value carries its concrete `TypeId` (§6) in addition
  to the trait's table; that identity is what `is`/`as?`/`as!` test.

## DY-CAST Casts: `is`, `as?`, `as!`, and plain `as`

Four cast forms exist. All take an erased source — `Erased`,
`&Erased`, `&mut Erased`, `dyn Trait`, `&dyn Trait`, `&mut dyn Trait`
— except plain `as` used as an *upcast* (§4.4). A cast whose source is
an ordinary concrete value (no erasure to undo) is **E-DYN008**:
erase explicitly first (`.erased()` / `as dyn Trait`), then cast.
Casts do not chain: `e as? Rect as i64`, `(e as? Rect) as? _` need
intermediate bindings; a chained second cast in one expression is
E-DYN008. Target `Erased` under `as?`/`as!` is likewise E-DYN008
(meaningless: the value is already erased; use `.erased()` on a
concrete value). `as?`/`as!` targets may be a concrete type `T`, a
borrow of one (`&T`, `&mut T`), or a trait-object type `dyn U`.

### 4.1 `is` — type test

`expr is T -> Bool`. Pure, never traps, allocates nothing.

- `e is Rect`: true iff the concrete type inside `e` is exactly `Rect`
  (nominal identity, §6 — a `Rect` alias of the same declaration
  counts; a structurally identical different declaration does not).
- `e is dyn Shape` / `d is dyn Other`: true iff the concrete type
  implements that trait (for `Erased` sources this is a runtime query
  against the concrete type's identity). `d is dyn Shape` where `d`
  is already a `dyn Shape` (or `dyn Sub` with `Sub: Shape`) is
  statically true; the compiler may fold it.
- `e is Erased` is statically true. `is` performs no refinement: after
  `if e is Rect { ... }` the static type of `e` is still `Erased`
  inside the branch. Extract with `as?`/`as!`; there is no flow typing
  of erased values in v1.

### 4.2 `as?` — checked cast

`expr as? T -> Option<T>`. The safe downcast: `Some` on exact type
match (for a `dyn U` target: on the concrete type implementing `U`),
`None` otherwise. Never traps; effect `!{}` beyond evaluating `expr`.

Ownership of the result follows the source form, exactly:

| Source | Target written | `Some` payload |
|---|---|---|
| `e: Erased` (owned place) | `Rect` | owned `Rect`, moved out of `e`; `e` is consumed |
| `e: Erased`, `Rect: Copy` | `Rect` | copied `Rect`; `e` remains usable |
| `v: &Erased` | `&Rect` | `&Rect` reborrow of the contents |
| `v: &mut Erased` | `&mut Rect` | `&mut Rect` reborrow of the contents |
| `d: dyn Shape` (owned place) | `Rect` | owned `Rect`, moved out of the box; `d` consumed |
| `d: &dyn Shape` | `&Rect` | `&Rect` reborrow |
| `d: &mut dyn Shape` | `&mut Rect` | `&mut Rect` reborrow |
| any erased source | `dyn U` | owned `dyn U` (moved/reboxed from owned source) or `&dyn U` / `&mut dyn U` borrowed view per source mutability |

Extracting an owned non-`Copy` `T` from a borrowed source requires
writing the borrowed target (`&T`); writing `as? T` against `&Erased`
for non-`Copy` `T` is a type error (there is no way to move out of a
borrow — obtain the owned `Erased` first).

### 4.3 `as!` — checked cast that traps

`expr as! T -> T` (payload ownership as in §4.2). `as!` performs the
*same real check* as `as?`; on mismatch it **traps** (panic, effect
`panic`, exit 101, `S1` Errors — never a `Result`, never catchable).
On success it is indistinguishable from unwrapping `as?`.

`as!` is **not** an unchecked cast and is not `unsafe_cast`: it cannot
produce a wrongly-typed value, and no undefined behaviour follows from
a failed `as!` — only the uniform trap. It exists for code that has
already established the type by other means (registry invariants,
`is` tests above) and prefers one checked form over `Option` plumbing.
A function using `as!` must declare `panic` (§7).

### 4.4 Plain `as` — upcast only, never a downcast

`expr as T -> T` exists only for moves *up* the erasure/visibility
lattice, where the target hides strictly more (or the same) than the
source:

- concrete `T` → `dyn Trait` (owned box, or `&T`/`&mut T` → borrowed
  `dyn Trait`): the `dyn` creation form of §3. Requires `T: Trait`.
- `dyn Sub` → `dyn Super` where `Sub: Super` is a declared supertrait:
  table narrowing, no copy of the contents when borrowed; owned may
  rebox. Identity `as` (target = source type, incl. `dyn Trait` →
  `dyn Trait`) is a no-op move/borrow and is permitted.
- `&T` → `&dyn Trait`, `&mut T` → `&mut dyn Trait`: borrowed upcasts,
  no allocation.

Plain `as` **never downcasts**. Each of these is **E-DYN007**:

- `Erased`/`dyn Trait` (any mutability) `as ConcreteType` — use
  `as?` (yielding `Option`) or `as!`;
- `dyn A as dyn B` where `B` is not `A` nor a supertrait of `A`
  (cross-cast) — use `as?`/`as!` to `dyn B`, which check whether the
  concrete type implements `B`;
- any `as` whose source is erased and target is a concrete type,
  however certain the programmer is.

Numeric conversion is not governed here: `as` between numeric types
is not introduced by this slice (conversion calls such as `u8(x)`
remain the `S1` Numerics mechanism), and no future numeric `as` may
accept an erased source (E-DYN007 still applies).

Cast precedence (proposed grammar, §8): a cast binds looser than
call/index/field/`?` postfixes and is non-associative; `e as? Rect`
is one expression, and `x.field as? Rect` casts the field. Parenthesise
where ambiguity with `&` targets could arise (`d as? &Rect`).

## DY-ID `TypeId`: runtime identity

`TypeId` is an opaque, `Copy`, hashable identity token: one distinct
value per distinct nominal type in the program. It is the *entire*
runtime reflection surface (§5).

Acquisition — two forms, both returning the `TypeId` of a type
argument or of a value's concrete contents:

```nova
let id_r = type_id<Rect>();        // TypeId of Rect (this instantiation)
let id_e = e.type_id();            // TypeId of the concrete type inside e
let id_d = d.type_id();            // TypeId of the concrete type inside d
```

- `type_id<T>() -> TypeId` is a builtin generic function (`!{}` pure).
  Its result is a compile-time constant per instantiation but may be
  stored, passed, and compared at runtime like any `TypeId`.
- `value.type_id()` on an `Erased`/`dyn Trait` value (any mutability)
  returns the stored concrete `TypeId`; `!{}` pure.
- `TypeId` is **not generic**: `TypeId<Rect>` is **E-DYN012** (write
  `type_id<Rect>()`), as is passing a value to the builtin
  (`type_id(rect)`). `type_id<Erased>()` and `type_id<dyn Shape>()`
  denote the wrapper types themselves and equal no concrete type's id
  — in particular `e.type_id() == type_id<Erased>()` is false for
  every erased content type. Use `e.type_id()`, not the wrapper id.
- Equality is nominal: `type_id<Rect>() == type_id<RectAlias>()` when
  `RectAlias` is a transparent `type` alias of the same declaration;
  distinct declarations never share an id, even with identical fields
  or layout; distinct generic instantiations
  (`Result<i64, str>` vs `Result<u8, str>`) never share an id.
  `TypeId` supports `==`/`!=`, hashing (for use as a collection key),
  and `Display` in interpolation/`print`. It exposes no fields, no
  name, no structure, and no ordering.
- Opacity across builds: the numeric/hash value of a `TypeId` is
  unspecified and MUST NOT be persisted, serialised, or asserted
  literally in tests. Identity relations are per-program
  (same compilation): equality/inequality *within one run* is
  normative; values across runs or builds are not.

## DY-REFL Comptime `reflect<T>` vs runtime reflection

The boundary is absolute (`S1` Comptime row: pure deterministic
comptime, fuel 1,000,000, depth 256, alloc ≤64 MiB/eval):

| | comptime `reflect<T>()` | runtime |
|---|---|---|
| Where | inside `comptime fn` bodies and other comptime-evaluated contexts only | ordinary code |
| Sees | the full static structure of `T` as written at that instantiation (fields, variants, signatures — descriptor surface owned by the comptime spec, §10) | exactly one thing: `TypeId` identity (§6), plus trait-object dispatch through `dyn Trait` (§3) |
| Can inspect `Erased`/`dyn` contents? | No: `reflect<Erased>()` / `reflect<dyn Shape>()` describe the wrapper types only; the hidden concrete type is not known at comptime | No: only its `TypeId` (§6) and, for `dyn`, `Trait`'s methods |
| Result may be stored in a value/field/`Erased`? | No — a `reflect` result is a compile-time artefact, not a runtime value | n/a |

Normative consequences:

- `reflect<T>` in a non-`comptime` context, storing/returning its
  result as runtime data, or any runtime structural query (field
  enumeration by name, construction by name, method discovery beyond
  the erased trait's own) is **E-DYN010**.
- `type_id<T>()` is *not* `reflect<T>`: taking `type_id<T>()` inside a
  `comptime fn` is ordinary comptime use of a pure builtin, and taking
  it at runtime is §6. Comptime code may branch on `TypeId` equality
  and on `reflect<T>()` descriptors; runtime code may only compare
  `TypeId` data and dispatch `dyn` methods.
- Because `reflect` sees a *static* `T`, erased contents can never be
  reflected into existence at runtime: there is no path from an
  `Erased` value to a `reflect` descriptor of its contents, and no
  path from a descriptor to a runtime value. Reflection *generates*
  checked code at compile time; it does not *operate* at runtime.

Example (descriptor field spelling schematic, §10 — the *context* rule
is normative):

```nova
comptime fn is_rect[T]() -> Bool {
    return type_id<T>() == type_id<Rect>();   // comptime use of TypeId
}
comptime fn rect_name() -> Str {
    return reflect<Rect>().name;              // comptime-only reflect<T>
}
```

## DY-UNSAFE `unsafe_cast` is unavailable in v1

There is no unchecked cast in Nova v1, of any spelling:

- `unsafe_cast<T>(x)`, `x unsafe_cast T`, and any equivalent
  transmute-style builtin are unavailable: a call/cast use is
  **E-DYN011** (the name is not a keyword — the *form* is diagnosed, as
  with the `S1` Keywords-row banned constructs). There is no `unsafe`
  block, allowance, or pragma that enables it.
- Consequently every downcast is checked: `as?` (missing → `None`),
  `as!` (missing → trap with `panic` effect, §4.3), `is` (missing →
  `false`). None of them can manufacture a wrongly-typed value, and
  plain `as` cannot be used to bypass the check (E-DYN007). Memory
  safety does not depend on programmer casts anywhere in v1 — matching
  `S1` Stdlib row (no FFI/raw pointers v1): there is no escape hatch
  to audit.
- If a future version introduces unchecked casts, it requires a DLOG
  decision amending this section; until then the spelling is reserved
  for the diagnostic.

## DY-FX Effects and allocation

Effect charges at cast/erasure sites (the rest of each operation's
effects are the evaluated source expression's own, per `S1` Effects row;
inferred ⊆ declared):

| Operation | Extra effect beyond source | Notes |
|---|---|---|
| `x.erased()` owned | `alloc` if boxing occurs | borrowed form: none |
| `x as dyn Trait` | `alloc` if boxing occurs (owned source) | borrowed source: none |
| `dyn Sub as dyn Super` | none (borrowed) / at most the move (owned) | |
| `e is T`, `e as? T` | none (`!{}`) | compare/unbox only |
| `e as! T` | `panic` | trap on mismatch; a function using `as!` without `panic` in its declared set is an effect error (ordinary `S1` effect checking) |
| `e.type_id()`, `type_id<T>()` | none (`!{}`) | pure queries |
| `d.method(...)` on `dyn Trait` | that method's declared effects | including `Suspend`/`sync` where the method declares them |

Dropping an owned `Erased`/`dyn Trait` runs the concrete destructor
exactly once (its effects are `S1` drop/defer-stack effects); a
successful extraction (§4.2) moves the contents out so no drop runs
for the container. `UnknownHeap` accounting (`S1` Performance row) must
classify the `.erased()`/`as dyn` boxing site: an erased value whose
site cannot be classified is the allocator spec's fail-closed case,
not a silent default.

## DY-GRAMMAR Proposed grammar delta

Semantics above are normative; these productions are the proposed
GRAMMAR additions (pending DLOG, §10). `dyn` and `is` are contextual
keywords recognised only in the positions shown; `as` is already
reserved (`spec/GRAMMAR.md` §2.2).

```ebnf
type          = (* existing forms *) | dyn-type ;
dyn-type      = "dyn" trait-ref ;
erased-type   = "Erased" ;               (* builtin type name *)
cast-expr     = postfix-expr [ cast-op type ] ;
cast-op       = "is" | "as" | "as?" | "as!" ;
erasure-call  = postfix-expr ".erased" "(" ")" ;
typeid-call   = "type_id" "<" type ">" "(" ")"
              | postfix-expr ".type_id" "(" ")" ;
```

`TypeId` and `Erased` are builtin type names with no declaration
production. There is no production for `dynamic`, `Any` as a type, a
multi-trait `dyn`, or `unsafe_cast`; the front end diagnoses those
forms with the codes below rather than accepting-and-rejecting in the
checker where possible (CL-0 vs CL-1 in the table).

## DY-DIAG Diagnostics (`E-DYN*`)

| Code | Meaning | Stage |
|---|---|---|
| E-DYN001 | Banned erasure type name in type position: `dynamic`, `Any` (`any`), or bare `dyn`; remedy: `Erased`, `dyn Trait`, generic, or `enum` | CL-0 |
| E-DYN002 | Reserved builtin type name redeclared by a user type (`Any`/`dynamic`/`Erased`/`TypeId`) | CL-0 |
| E-DYN003 | Implicit or wrong erasure to `Erased`: ascription/argument/return crossing without `.erased()`; `as Erased`; `.erased()` on an already-erased value | CL-1 |
| E-DYN004 | Malformed `dyn` type: no trait, multi-trait `dyn A + B`, associated-type binding in `dyn`, unapplied trait arguments | CL-0 |
| E-DYN005 | Erased-surface misuse: `dyn`-ineligible trait used with `dyn` (associated type, generic method, by-value `Self`), or field/method/arithmetic/`Display`/`==` operation on an erased value beyond §2/§3's permitted surface | CL-1 |
| E-DYN006 | Implicit creation of `dyn Trait`: ascription/argument/return crossing from a concrete type to `dyn Trait` without `as dyn Trait` | CL-1 |
| E-DYN007 | Plain `as` downcast or cross-cast: erased source → concrete target, or `dyn A` → `dyn B` with `B` neither `A` nor a supertrait of `A` | CL-1 |
| E-DYN008 | Cast form invalid: `is`/`as?`/`as!` on a non-erased (concrete) source; `as?`/`as!` target `Erased`; chained casts in one expression | CL-1 |
| E-DYN009 | Owned erasure (`.erased()` / owned `as dyn`) of a type with borrowed fields whose region is not provably static | CL-1 |
| E-DYN010 | Runtime reflection: `reflect<T>` outside a comptime context, a `reflect` result stored as runtime data, or structural query on an erased value | CL-1 |
| E-DYN011 | `unsafe_cast` (any unchecked-cast spelling) — unavailable in v1 | CL-0 |
| E-DYN012 | `TypeId` form misuse: `TypeId<T>` generic spelling, or `type_id(value)` instead of `type_id<T>()` / `value.type_id()` | CL-0 |

Verdict rule (`S1` Gate0: verdict + primary code): each illegal fixture
below names exactly one primary code; a checker emitting a different
primary code, or accepting the program, fails that fixture. A *failed*
`as!` at runtime is not a diagnostic: it is a trap (§4.3), pinned by
the `// expect: panic` fixture convention.

## DY-TEST Conformance (fixtures in `conformance/`)

Legal fixtures use schematic entry (`fn main()`) and `print(...)`
(console), matching `spec/indexed.md`/`spec/text.md` precedent; verdicts
and printed values are normative, console spelling is not. Illegal
fixture headers name the primary `E-DYN*` code.

| File | Level | Pins |
|---|---|---|
| `legal/dynamic_erased_roundtrip.nova` | CL-2 | DY-ERASED `.erased()` owned+borrowed, DY-CAST `is` true/false, `as?` `Some`/`None`, `as!` success, consumed-source move |
| `legal/dynamic_dyn_trait.nova` | CL-2 | DY-DYN owned+`&` `dyn Shape` dispatch, DY-CAST plain-`as` upcast, `is` on `dyn`, `as? &T` and owned `as? T` extraction from `dyn` |
| `legal/dynamic_typeid.nova` | CL-2 | DY-ID `type_id<T>()` vs `e.type_id()`, alias identity, distinct-declaration and distinct-instantiation inequality |
| `legal/dynamic_comptime_reflect.nova` | CL-2 | DY-REFL `reflect<T>` and `type_id<T>()` inside `comptime fn` (descriptor `.name` schematic, §5) |
| `legal/dynamic_as_bang_panics.nova` | CL-2 | DY-CAST §4.3 failed `as!` traps (`// expect: panic`, exit 101) |
| `illegal/dynamic_banned_any.nova` | CL-0 | E-DYN001 (`Any` as a type) |
| `illegal/dynamic_banned_dynamic.nova` | CL-0 | E-DYN001 (`dynamic` as a type) |
| `illegal/dynamic_redeclare_erased.nova` | CL-0 | E-DYN002 (user `struct Erased`) |
| `illegal/dynamic_implicit_erasure.nova` | CL-1 | E-DYN003 (`let e: Erased = rect;` without `.erased()`) |
| `illegal/dynamic_dyn_multi_trait.nova` | CL-0 | E-DYN004 (`dyn Shape + Named`) |
| `illegal/dynamic_dyn_assoc_trait.nova` | CL-1 | E-DYN005 (trait with associated type used as `dyn`) |
| `illegal/dynamic_erased_field.nova` | CL-1 | E-DYN005 (field access on `Erased`) |
| `illegal/dynamic_implicit_dyn.nova` | CL-1 | E-DYN006 (concrete → `dyn Shape` ascription without `as`) |
| `illegal/dynamic_plain_as_downcast.nova` | CL-1 | E-DYN007 (`e as Rect`) |
| `illegal/dynamic_cast_concrete_source.nova` | CL-1 | E-DYN008 (`rect is Rect` on a concrete value) |
| `illegal/dynamic_owned_erasure_borrowed.nova` | CL-1 | E-DYN009 (owned `.erased()` of struct holding borrowed `Str`) |
| `illegal/dynamic_runtime_reflect.nova` | CL-1 | E-DYN010 (`reflect<Rect>()` in ordinary `fn`) |
| `illegal/dynamic_unsafe_cast.nova` | CL-0 | E-DYN011 (`unsafe_cast<Rect>(e)`) |
| `illegal/dynamic_typeid_generic.nova` | CL-0 | E-DYN012 (`TypeId<Rect>`) |

## DY-DLOG DLOG proposals raised by this slice (for SPEC-0001 amendment, not edited here)

1. Register `E-DYN001..012` into the NC/INV registry; confirm
   CL-0/CL-1 staging.
2. Confirm the GRAMMAR delta (§8): `dyn` type form, contextual `is`,
   tokens `as?`/`as!`, `.erased()`/`.type_id()` method forms, builtin
   `type_id<T>()`. Confirm `as` remains upcast-only for erasure and
   that numeric conversions stay call-form (`S1` Numerics).
3. Confirm the builtin names `Erased`, `TypeId`, `type_id` and their
   stdlib home (`core`), and whether module-qualified user types named
   `Any`/`Erased`/`TypeId` are permitted (DY-BAN).
4. Confirm the comptime `reflect<T>` descriptor surface (`DY-REFL`):
   this slice pins only the context boundary; field/variant/method
   descriptor fields belong to the comptime section.
5. Confirm dyn-eligibility details (§3): associated-type traits wholly
   ineligible, no multi-trait `dyn`, fully-applied generic traits only.
6. Confirm whether `unsafe_cast`'s reserved spelling (E-DYN011) also
   covers any future `unsafe`-block syntax, or stays cast-only.

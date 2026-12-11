# Nova Cheat Sheet — one-page syntax reference

Non-normative. Where this page and a spec disagree, the spec wins ([`spec/GRAMMAR.md`](../spec/GRAMMAR.md) first, then [`spec/SPEC-0001.md`](../spec/SPEC-0001.md)). Every `nova` fence is ≤3 lines and was checked against the Rust parser binary (`src/parser/target/debug/nova-parser`); names like `checked()`, `cleanup()`, `Shape` are schematic — syntax only, semantics per the linked section.

**Always.** Braces mandatory on every block · `;` required after simple statements (`let`, assignment, `return`, `fail`, `defer expr`), forbidden after block statements (`if`/`while`/`for`/`match`/…), no ASI, lone `;` invalid (SV201–SV203) · angle generics everywhere, `Result<T,E>` `Handle<T>` `Chan<T>` (indexed exception: `Array[T, N]` `Tensor[T, S]` `Bytes[N]`, [`spec/indexed.md`](../spec/indexed.md)) — [GRAMMAR §4](../spec/GRAMMAR.md#4-statements-blocks-and-termination), [§0 checklist](../spec/GRAMMAR.md#0-decision-checklist-normative-summary).

## 1. `fn` + effects `!{}`

```nova
pub fn add(x: i64, y: i64) -> i64 !{} {
    x + y
}
```

- Omitted `-> Type` returns `Unit`; body block mandatory; no `;` after the closing `}`. `pub` is module-boundary only (no tiers).
- Effects sit after the return type (or params), before the body; `!{}` = pure, may be written explicitly. Closed atom set: `alloc panic sync log Suspend` + `ClockRead EnvRead EnvWrite FsCreate FsDelete FsMetadata FsRead FsWrite IoRead IoWrite NetConnect NetListen NetRecv NetSend ProcessControl ProcessSpawn RandomRead ThreadSpawn`. Inferred ⊆ declared (over-declare warns). Suspension is charged as `Suspend` — there is no `async` atom. [GRAMMAR §3.1–§3.2](../spec/GRAMMAR.md#31-functions), [SPEC Effects/Async](../spec/SPEC-0001.md).

## 2. `let` / `mut`, references

```nova
fn bump(x: &mut i64) -> i64 !{} {
    let mut y: i64 = 1; x += y; y
}
```

- `let` immutable, `let mut` mutable place; parameters follow the same rule; `&mut self` receivers allowed. `&T` / `&mut T` are the whole reference surface: **no lifetime syntax anywhere** (region inference is invisible). Non-`Copy` values move on assignment, argument pass, and return. [GRAMMAR §7](../spec/GRAMMAR.md#7-ownership-visible-syntax), [§3.1](../spec/GRAMMAR.md#31-functions).

## 3. `Result<T,E>`: `?` and `fail`

```nova
fn f() -> Result<i64, str> !{} {
    Ok(checked()? + 1)
}
```

```nova
fn f() -> Result<i64, str> !{} {
    if true { fail "bad"; } Ok(0)
}
```

- `Ok(...)` / `Err(...)` are ordinary constructors. Postfix `?` propagates `Err` via a direct `From<E1> for E2` only (no transitive closure). `fail e;` is a statement (in a match arm: `fail e,`); legal only in a `Result`-returning context. `Result` is must-use: discarding one is an error (NOVA-E001..E007). No try/catch/throw/raise. [GRAMMAR §5](../spec/GRAMMAR.md#5-expressions), [§8.3](../spec/GRAMMAR.md#8-semantic-constraints-stated-at-syntax-level).

## 4. `match`: `.Ctor`, `when`

```nova
fn f(s: Shape) -> i64 !{} {
    match s { .Circle(r) when r > 0 => r, .Rect(w, _) | .Circle(_) => w, }
}
```

- Constructors require the leading dot at declaration and every use site; a bare name in pattern position binds a variable. `when` is the only guard; `|` joins alternatives; `name @ pattern` binds the whole match; `&`/`inout`/`move` prefix a pattern. Every arm ends with `,` (including `fail e,` arms). Exhaustiveness is semantic (witness error, never defaulted); no float patterns, no `if let`. [GRAMMAR §5.1](../spec/GRAMMAR.md#51-match-expressions-and-patterns).

## 5. `scope` / `spawn {}` / `join` / `select` / `shield`

```nova
fn f() -> i64 !{ThreadSpawn, Suspend, sync} {
    scope { let h = spawn { 1 }; h.join() }
}
```

```nova
fn f(ch: Chan<i64>) -> i64 !{Suspend, sync} {
    select { recv(ch) => 1, _ => 0, }
}
```

```nova
fn f() !{} {
    shield { cleanup() }
}
```

- `spawn { block }` (braces, no call parens) only inside `scope {}`; returns scope-bound `Handle<T>` (tail type), which must not escape. `handle.join()` consumes the handle, returns `T` (`Err` / `Cancelled` / `DeadlockError` on failure), charged `!{Suspend, sync}`. Scope exit auto-joins unjoined handles: first undelivered error in spawn order wins, siblings cancelled+cleaned. Cancellation checkpoints only: `join`/`recv`/`send`/`sleep`/`select`/scope exit.
- `select {}` waits on send/recv arms, optional `_` default arm; fair via per-task/site rotated cursor (ties only), no priority.
- `shield {}` suppresses cooperative cancellation inside (cleanup); delivery resumes after it; traps are never suppressed. [GRAMMAR §6](../spec/GRAMMAR.md#6-concurrency-constructs-model-b).

## 6. `chan` capacity

```nova
fn f() -> Chan<i64> !{alloc} {
    chan<i64>(capacity: 8)
}
```

```nova
fn f(ch: Chan<i64>) -> i64 !{Suspend, sync} {
    send(ch, 1); recv(ch)
}
```

- `chan` is a builtin constructor, not a keyword: `chan<T>(capacity: N)` with **required** comptime-constant `N > 0` under the `capacity:` label. Bounded `Chan<T>` only — no unbounded/default-capacity spelling. `send`/`recv` charge `sync` (+`Suspend` when suspending) and are cancellation checkpoints; channels stay within one scope. [GRAMMAR §6](../spec/GRAMMAR.md#6-concurrency-constructs-model-b).

## 7. `struct` / `enum`

```nova
struct Point { x: i64, y: i64 }
enum Shape { .Circle(i64), .Rect(i64, i64) }
```

```nova
fn f() !{} {
    let p = Point { x: 1, y: 2 }; let s: Shape = .Rect(p.x, 4);
}
```

- Fields `name: Type`, comma-separated, trailing comma allowed; `[pub] struct/enum Name<generics> [where …] { … }`, no `;` after `}`. Variants carry a leading dot in the declaration **and** at every use site (`.Rect(3, 4)`); payloads are `(Type, …)` or a struct body `{ field: Type, … }`. Angle generics (indexed exception above). [GRAMMAR §3.4](../spec/GRAMMAR.md#34-composite-types-and-constants).

## 8. Traits + associated-type projection

```nova
trait Getter<T> { type Item; fn get(&self) -> Self::Item; }
impl Getter<i64> for Vec<i64> { type Item = i64; }
```

```nova
fn f<G: Getter<i64>>(g: G) -> <G as Getter<i64>>::Item !{} { g.get() }
```

- Associated types are the sole mechanism for impl-determined outputs: general spelling `<T as Trait<Args>>::Assoc`; shorthand `T::Assoc` only when unambiguous. Trait generic params are independent inputs only. Trait items are body-less `fn …;` / `type Name;` / `const` (no defaults); impls bind `type Name = Type;`. No GATs, no specialisation; coherence/orphan rule is semantic. Bounds: `T: A + B`, or a `where T: A` clause. [GRAMMAR §3.3](../spec/GRAMMAR.md#33-types), [§3.5](../spec/GRAMMAR.md#35-traits-and-implementations).

## 9. Numerics: no suffixes

```nova
fn f() -> u8 !{} {
    let x: u8 = 255; let y = 0xFF; u8(x) + u8(y)
}
```

- Types `i8 i16 i32 i64 i128 u8 u16 u32 u64 u128 f16 f32 f64` — no `isize`/`usize`, no literal suffixes: ascribe (`let x: u8 = 255;`) or convert (`u8(255)`). Bases lowercase `0x`/`0o`/`0b`, `_` only between digits. Unconstrained int defaults `i64`, float `f64`; out-of-range literal = compile error. Runtime overflow/div-by-zero/bad shift traps (exit 101), never wraps (`f16` storage-only, promotes to `f32`). [GRAMMAR §2.3](../spec/GRAMMAR.md#23-literals), [SPEC Numerics](../spec/SPEC-0001.md).

## 10. Text: `len` counts bytes

```nova
fn f(s: Str) -> i64 !{} {
    len(s)
}
```

```nova
fn f(s: Str) -> i64 !{} {
    let mut n: i64 = 0; for c in chars(s) { n += 1; } n
}
```

```nova
fn f(b: Bytes) -> u8 !{panic} { b[0] }
```

- `len` on `Str`/`String`/`Bytes`/`[u8]` = **byte** count, O(1), stored — never scalars, never graphemes (`"héllo"` → 6 bytes, 5 scalars; `chars(s)` iterates scalars; graphemes are `std.text` only). String literals are `Str` (borrowed, `Copy`); `String`/`Bytes` are owned, move-non-`Copy`; byte literals `b"…"` are `Bytes`. `Str[i]` is ill-typed — slice `s[a..b]` on scalar boundaries (interior = panic); `Bytes`/`[u8]` index `b[i]` → `u8`. [text.md TX-LEN](../spec/text.md#tx-len-len-counts-bytes), [TX-OWN/TX-SLICE](../spec/text.md#tx-own-owned-vs-borrowed).

## 11. Formatter rules

- Indent **4**, width **100** scalars, LF line endings.
- Trailing comma: always in multiline lists, never in single-line lists (the grammar accepts either; the formatter decides).
- Lossless CST round-trip; idempotent: `F(F(x)) == F(x)`.
- Imports sorted and grouped.
- Spec requirement; today `nova_fmt` checks only indent/termination/width-without-wrapping and idempotence on examples — CST wrapping, trailing-comma, and sorted-import rules are unimplemented (P-08). [SPEC Formatter](../spec/SPEC-0001.md), [GRAMMAR §1](../spec/GRAMMAR.md#1-notation).

## Rejected forms (✗ — no production, diagnosed)

`async fn` / `await` / `Task[T]` / `Future` / `task{}` · square-bracket generics `Result[T,E]` (indexed names excepted) · braceless bodies, newline termination, empty `;` · `pub(crate)` tiers · lifetimes (`'a` in type position) · macros `ident!{…}` (the `!` introduces effects only) · `try`/`catch`/`throw`/`raise`, algebraic handlers · `if let`, `if`-guards · coarse atoms `io` `fs` `net` `clock` `env` `async` `spawn` · suffix literals such as `255u8` · `finally` · `isize`/`usize` · float patterns. Full table: [GRAMMAR §9](../spec/GRAMMAR.md#9-non-goals-forms-this-grammar-does-not-contain).

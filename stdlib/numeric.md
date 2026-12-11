# Nova stdlib — `numeric` (skeleton)

Signatures only; semantics are the SPEC-0001 Numerics row. Types
`i8 i16 i32 i64 i128 u8 u16 u32 u64 u128 f16 f32 f64` are builtin
(GRAMMAR §2.3): no `isize`/`usize`, no literal suffixes (ascription
`let x: u8 = 255;` or conversion call `u8(255)`). Unconstrained int
literals default `i64`, floats `f64`; literal overflow is a compile
error. `f16` is storage-only — arithmetic promotes to `f32`. Strict
IEEE, no FMA invention/reassociation.

## Overflow discipline

Bare operators trap on overflow/div-by-zero/bad shift (exit 101, `panic`
effect) — they never wrap and are never `Result`s. Overflow behaviour is
therefore chosen explicitly per operation (SPEC-0001: "explicit
wrapping_/checked_/saturating_"):

- `checked_*` → `Result<T, OverflowError> !{}` (stubbed below for `i64`);
- `wrapping_*` / `saturating_*` → `T !{}` (`.md`-only: non-`Result`, a
  stub would have to lie about wrap/clamp semantics).

## Types

```nova
pub enum OverflowError {
    .Overflow,
    .DivisionByZero,
}

pub enum ParseIntError {
    .Empty,
    .InvalidDigit,
    .Overflow,
}
```

(Each carries a provisional `.Todo` in `numeric.nova`; removed at promotion.)

## Signatures

Stubbed in `numeric.nova` (`fail .Todo;`, pure `!{}`):

```nova
pub fn checked_add(a: i64, b: i64) -> Result<i64, OverflowError> !{};
pub fn checked_sub(a: i64, b: i64) -> Result<i64, OverflowError> !{};
pub fn checked_mul(a: i64, b: i64) -> Result<i64, OverflowError> !{};
pub fn checked_div(a: i64, b: i64) -> Result<i64, OverflowError> !{};  // .DivisionByZero on b == 0
pub fn checked_rem(a: i64, b: i64) -> Result<i64, OverflowError> !{};  // .DivisionByZero on b == 0
pub fn parse_i64(s: &Str) -> Result<i64, ParseIntError> !{};
pub fn parse_u64(s: &Str) -> Result<u64, ParseIntError> !{};
pub fn parse_f64(s: &Str) -> Result<f64, ParseIntError> !{};
```

`i64`/`u64`/`f64` are the exemplar instantiations. The per-type sets
are mechanical expansions at implementation time — Nova v1 has **no
macros** (GRAMMAR §9), so no macro-generating stub is declared:

- `checked_add/sub/mul/div/rem` for every integer type above
  (`div`/`rem` only there; float overflow is IEEE `inf`, not `Err`);
- `parse_<T>` for every int type, plus `parse_f32`/`parse_f64`
  (`parse_f16` excluded: storage-only). Parse error variants reuse
  `ParseIntError`; a distinct float error is a DLOG question.

`.md`-only (per-type pattern shown for `i64`; expand mechanically):

```nova
pub fn wrapping_add(a: i64, b: i64) -> i64 !{};
pub fn saturating_add(a: i64, b: i64) -> i64 !{};
// wrapping_/saturating_ sub/mul/div/rem likewise; checked_abs(a: i64) -> Result<i64, OverflowError> !{};
```

`Display` instances for numeric types and `bool` (TX-DISP) and the
conversion call `u8(255)` (infallible only where the checker proves the
range; otherwise `checked_*`-style conversion needs a DLOG) are prose
here — no conversion signature is asserted until that DLOG settles
whether fallible conversions return `Result` or trap.

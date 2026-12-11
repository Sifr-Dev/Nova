# Nova Text Types (Str / String / Bytes / char)

Cites SPEC-0001: Unicode row (pin 17.0.0, UTF-8, no normalization),
Ownership row (`&T`/`&mut T`, region inference, no lifetime syntax),
Errors row (`Result<T,E>`, `?`, no exceptions), Numerics row (no
`isize`/`usize`). SPEC-0001 writes `str`; canonical spelling here is
`Str`. All four are core types; grapheme segmentation is `std.text`
only, never core.

## TX-CHAR `char`

A single Unicode scalar value (U+0000..U+10FFFF excluding surrogates
U+D800..U+DFFF). Copy (4 bytes conceptually, by value). Literal:
`'a'`, `'\n'`, `'\u{1F600}'` (1..6 hex digits). Empty `''`, multi-scalar
`'ab'`, surrogate or out-of-range `\u{...}`, and unknown escapes are
compile errors. A `char` is one scalar: not a byte, not a UTF-16-style
unit, not a grapheme (combining sequences are two or more `char`s).
`char` equality/order is by scalar value. No `len(char)`.

## TX-OWN Owned vs borrowed

| Type | Owns? | Mutable? | Invariant |
|---|---|---|---|
| `Str` | No — borrowed view (ptr+byte len over valid UTF-8) | Read-only through the view | Bytes are valid UTF-8, always |
| `String` | Yes — owned UTF-8 buffer | Yes (`let mut`; `push(char)`, `push_str(Str)`) | Bytes are valid UTF-8, always |
| `Bytes` | Yes — owned byte buffer | Yes (`let mut`; `push(u8)`, `b[i] = v`) | None — arbitrary bytes |
| `[u8]` | No — borrowed byte view (result of slicing `Bytes`) | Read-only through the view | None |

- `Str` is Copy (it is a view). `String`/`Bytes` are move-non-Copy.
- String literals have type `Str` (static storage). Byte literals
  `b"hi"` (ASCII + `\xNN` escapes only) have type `Bytes`.
- Slicing never copies: text slice -> `Str`, byte slice -> `[u8]`,
  both borrowing the base with region-inferred lifetime.
- `String`/`&String`/slices coerce to `Str` in argument/ascription
  position (no copy, cannot outlive the base); `Bytes` likewise to
  `[u8]`. No other implicit conversions between these types.
- Mutating a `String`/`Bytes` while a `Str`/`[u8]` view or iterator
  derived from it is live is rejected (region inference, SPEC-0001
  Ownership). Mutation after the view's last use is fine.
- Invalid UTF-8 in `Str`/`String` is unrepresentable: every
  constructor validates. There is no unchecked text constructor v1.

## TX-LEN `len` counts bytes

`len(x)` for `Str`, `String`, `Bytes`, `[u8]` returns the **byte**
count — O(1), stored, never scalars, never graphemes.

- `len("héllo")` = 6 (h=1, é=2, l+l+o=3), scalars = 5.
- `len("😀")` = 4, scalars = 1. `len("e\u0301")` = 3, scalars = 2.
- Scalar count is obtained by iterating `chars(s)` (core iterator of
  `char`, in scalar order); grapheme count is `std.text` only.

## TX-SLICE Slicing

Range syntax `s[a..b]`, `s[a..]`, `s[..b]`, `s[..]`; indices are byte
indices (integer expressions, i64 default).

- Text (`Str`/`String`): `a` and `b` MUST lie on scalar boundaries.
  Interior to a multi-byte scalar, `a > b`, or `b > len(s)` is a
  runtime **panic** (trap, effect `panic`; never a `Result`, never
  catchable — SPEC-0001 Errors). If the indices are compile-time
  constants and statically interior/out-of-range, it is a compile
  error instead. Empty range `[k..k]` on a boundary is valid.
- `Bytes`/`[u8]`: any byte indices in range; only `a > b` / OOB panic.
- Single-integer indexing `s[i]` is ill-typed for `Str`/`String`
  (SPEC-0001: `str[i]` ill-typed). For `Bytes`/`[u8]`, `b[i]` yields
  `u8`. To get the n-th scalar use `chars(s)` iteration.
- Iterating a text value with `chars(s)` yields `char`s; iterating
  its byte view yields `u8`s. No normalization is ever applied:
  `"é"` (U+00E9) != `"e\u0301"` by byte equality.

## TX-CONV Conversions

Explicit only; no implicit copy, no implicit UTF-8 validation bypass.

| From | To | Operation | Copies? Effect |
|---|---|---|---|
| `Str` | `String` | `s.to_owned()` | Yes, alloc; `!{alloc}` |
| `[u8]` | `Bytes` | `b.to_owned()` | Yes, alloc; `!{alloc}` |
| `String`/`Bytes` | `Str`/`[u8]` | slice / coercion | No |
| `Bytes` | `String` | `from_utf8(b) -> Result<String, Utf8Error>` | Yes, alloc; Err on invalid UTF-8, never panic/lossy |
| `Str`/`String` | `[u8]` | `bytes_of(s)` view | No |
| `char` | `String` | `from_char(c)` | Yes (UTF-8 encode), alloc |
| `Str` | `char` | via `chars(s)` only | No direct conversion |

`from_utf8_lossy` is NOT in v1. `Bytes` != `String` (`==` is a compile
error); convert explicitly. `Str` == `String` compares by byte
content across the two types; ordering is lexicographic by bytes
(= scalar order for valid UTF-8).

## TX-INTERP Interpolation

Inside a double-quoted string literal only (no prefix):

```
"hello {name}, len={len(name)}, {{literal}}"
```

- `{expr}` — any Nova expression, evaluated left-to-right, formatted
  with `Display` (TX-DISP). Braces nest: the closing `}` is the match
  at depth 0, respecting nested string/`char` literals.
- `{{` and `}}` produce literal `{` / `}`. A lone unmatched `{` or
  `}` is a compile error. `{}` is a compile error.
- No format specifiers v1: `{expr:...}` is ill-formed (reserved).
- Result type is owned `String` (effect `alloc`, plus effects of the
  interpolated expressions). A literal with no holes stays `Str`.
- Interpolation is illegal in `char` and byte literals.

## TX-DISP `Display`

`Display` is a marker-output trait with no type parameters and no
associated type. The implementor supplies the user-visible text
representation. Required by interpolation holes and by `print`;
a hole/`print` argument whose type lacks `Display` is a compile error
(no `Debug` fallback, no auto-derive). `Display` never adds quotes.

- `Str`/`String`: contents verbatim.
- `char`: the scalar itself, unquoted/unescaped (`'\n'` prints a
  newline).
- `Bytes`/`[u8]`: do **not** implement `Display` (binary data;
  interpolating them is a compile error — encode explicitly first).
- Numeric/`bool` `Display` is defined by the numerics section.
- Every `Display` value converts to an owned copy via `to_string(x)`
  (effect `alloc`); interpolation is equivalent to concatenation of
  `to_string` results with the literal `Str` segments.

## Conformance (fixtures in `conformance/`)

| File | Level | Pins |
|---|---|---|
| `legal/text_len_slice.nova` | CL-2 | TX-LEN, TX-SLICE, TX-CHAR |
| `legal/text_owned_borrowed.nova` | CL-2 | TX-OWN, TX-CONV |
| `legal/text_interpolation_display.nova` | CL-2 | TX-INTERP, TX-DISP |
| `legal/text_bytes.nova` | CL-2 | TX-OWN (`Bytes`/`[u8]`), TX-CONV (`from_utf8`) |
| `legal/text_slice_mid_scalar_panics.nova` | CL-2 | TX-SLICE (`// expect: panic`) |
| `illegal/text_index_by_int.nova` | CL-0 | TX-SLICE (`str[i]`) |
| `illegal/text_slice_const_mid_scalar.nova` | CL-0 | TX-SLICE const boundary |
| `illegal/text_bytes_not_display.nova` | CL-1 | TX-DISP |
| `illegal/text_bytes_to_string_implicit.nova` | CL-1 | TX-CONV |

Fixtures use schematic entry (`fn main()`) and `print(...)` (console);
verdicts and text semantics are normative, console spelling is not.

# Nova stdlib — `text` (skeleton)

Signatures only; **semantics are `spec/text.md`** (cited as TX-* below)
and are not restated divergently. Types `char` (scalar, Copy), `Str`
(borrowed UTF-8 view, Copy), `String` (owned UTF-8 buffer), `Bytes`
(owned bytes), `[u8]` (borrowed byte view) are core types (TX-OWN) and
are **not redeclared** in `text.nova`. Grapheme segmentation lives here
(`std.text` in SPEC-0001 Unicode row), never in core `len`.

## Types

```nova
pub enum Utf8Error {
    .InvalidUtf8,
}
```

Declared in `text.nova` (plus provisional `.Todo`, removed at promotion).
Invalid UTF-8 is unrepresentable in `Str`/`String`: every constructor
validates; there is no unchecked constructor and no `from_utf8_lossy` (v1).

## Signatures

Stubbed in `text.nova` (`fail .Todo;`, concrete `E`):

```nova
pub fn from_utf8(b: &Bytes) -> Result<String, Utf8Error> !{alloc};
pub fn from_char(c: char) -> Result<String, AllocError> !{alloc};
pub fn str_to_owned(s: &Str) -> Result<String, AllocError> !{alloc};
pub fn to_string<T>(x: &T) -> Result<String, AllocError> !{alloc} where T: Display;
```

TX-CONV rows: `from_utf8` copies, `Err` on invalid UTF-8, never
panics/lossy. `from_char` UTF-8-encodes one scalar. `str_to_owned` is
TX-CONV's `Str -> String` (`s.to_owned()`) as a free function; the
method spelling is the fixture form (see DLOG-2). `to_string` is TX-DISP:
every `Display` value converts to an owned copy, effect `alloc` (here
plus `AllocError` per SPEC-ALLOCATORS; see README promotion note).

`.md`-only (no legal stub; see README policy):

```nova
pub fn bytes_of(s: &Str) -> [u8] !{};                       // TX-CONV view, non-Result
pub fn String::push(&mut self, c: char) -> Result<Unit, AllocError> !{alloc};
pub fn String::push_str(&mut self, s: Str) -> Result<Unit, AllocError> !{alloc};
pub fn Bytes::push(&mut self, b: u8) -> Result<Unit, AllocError> !{alloc};
pub fn bytes_to_owned(b: &[u8]) -> Result<Bytes, AllocError> !{alloc};
```

`push`/`push_str` are TX-OWN mutators; as `Result` they are stubbable in
principle, but they are methods on builtin types whose impl-block home is
unreconciled (DLOG-2), so the skeleton asserts signatures only rather
than inventing free-function names. `bytes_of`/`[u8]` involving the slice
view type is likewise provisional-spelling (IX-OPS slice views) plus
non-`Result`.

Never-`Result` operations (signatures are prose in TX-*; traps, `panic`
effect): byte-count `len` (core), scalar-boundary slicing `s[a..b]`
(mid-scalar/OOB = trap, TX-SLICE; `s[i]` ill-typed for text), `chars(s)`
scalar iteration (core.md), interpolation (syntax, TX-INTERP; `Display`
holes only, `Bytes`/`[u8]` excluded).

## Open reconciliations (DLOG proposals)

1. Method (`s.to_owned()`, `s.push_str(..)`) vs free-function (`to_string`,
   `from_utf8`) surface for conversions/mutators — fixtures use both.
2. `push`/`push_str` `Result` + `?` vs fixture statement form
   (same must-use question as `collections.md` DLOG-1).
3. Grapheme API (`std.text`): no signature asserted until segmentation
   semantics exist; explicitly not in `core`.

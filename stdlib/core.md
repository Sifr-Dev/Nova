# Nova stdlib — `core` (skeleton)

Foundation traits and builtin notes. Semantics cite SPEC-0001 and
`spec/GRAMMAR.md`; `Display` semantics are owned by `spec/text.md` TX-DISP.

## Traits (`core.nova` — the one legal body-less form, GRAMMAR §3.5)

```nova
pub trait Display {
    fn to_display(self) -> Str !{};
}

pub trait ParallelSafe {
}
```

- `Display` (TX-DISP): marker-output trait, no type parameters, no
  associated type; `Display` never adds quotes. Required by string
  interpolation holes and `print`; a hole whose type lacks `Display` is
  a compile error (no `Debug` fallback, no auto-derive). `Bytes`/`[u8]`
  and the indexed containers do **not** implement it. Numeric/`bool`
  `Display` instances are defined by the numerics rules (`numeric.md`).
  Home (`core` vs `text`) is provisional.
- `ParallelSafe` (`spec/parallel.md` §6, DLOG proposal): a function is
  `ParallelSafe` iff its effects are a subset of `{alloc, panic}` plus
  nested `par_*` joins, it mutably captures nothing, and it has no
  observable shared-state effects. Declared here as an empty marker
  trait; enforcement is a checker/DLOG matter (§6), not a method.

Both are stubbed in their final form in `core.nova` — trait items are
the only body-less signatures Nova permits, so nothing is lost.

## Builtins: referenced, never redeclared

These exist per GRAMMAR and must not be redeclared by the skeleton:

- `Result<T,E>`, `Option<T>`, `Handle<T>`, `Chan<T>(capacity: N>0 const)`
  (§3.3, §6); primitive types `i8..i128 u8..u128 f16 f32 f64 char Str
  Bool Unit` — `Str` is the canonical spelling (text.md TX-OWN; GRAMMAR
  §2.3 lists lowercase `str` — spelling reconciliation is a DLOG, no
  second type exists).
- `len(x) -> i64 !{}` — byte count for `Str`/`String`/`Bytes`/`[u8]`
  (TX-LEN, O(1) stored), element count for containers (IX-OPS). Pure,
  non-`Result`: **`.md`-only in every module** (`len` generic over its
  argument cannot be `fail`-stubbed).
- `chars(s) -> <scalar iterator> !{}` — iterates `char` scalars in
  order (TX-LEN/TX-SLICE). The iterator protocol/type name is not yet
  specified anywhere; grapheme iteration is `text` only, never here.
  **`.md`-only until an iterator trait is designed.**
- `print(x)` — console output; spelling provisional (text.md conformance
  note), charged `IoWrite` in examples. Surface belongs to the future
  `console` module, not `core`; not declared here.

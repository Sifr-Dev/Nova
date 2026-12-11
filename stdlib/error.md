# Nova stdlib — `error` (skeleton)

Home of the cross-cutting error vocabulary. Module-specific errors stay
with their owning module: `Utf8Error` (`text`), `OverflowError` /
`ParseIntError` (`numeric`), `ReshapeError` (`spec/indexed.md` IX-CONV).
Cites SPEC-0001 Errors row and GRAMMAR §5, §8.3 (NOVA-E001..E007).

## Rules restated (normative in SPEC-0001/GRAMMAR, not here)

- The one error channel is `Result<T,E>` with `Ok`/`Err`, postfix `?`,
  and `fail e;`. No try/catch/throw/raise/exceptions.
- `?` converts by a **direct** `From<E1> for E2` only — no transitive
  closure. `Result` is must-use (an unused `Result` is an error).
- `fail e;` is legal only inside a `Result<_,E>`-returning function
  with `e : E` (GRAMMAR §8.3). Traps (int overflow, div-by-zero, bad
  shift, OOB index, mid-scalar slice) are **never** `Result`s and never
  catchable: they exit 101, charged the `panic` effect.

## Types

```nova
pub enum AllocError {
    .OutOfMemory,
}
```

Allocation failure is `Err(AllocError)` (SPEC-ALLOCATORS AL-P3), never a
silent null or wrap. Whether *every* allocating API surfaces `AllocError`
as a `Result` (vs trap) is the open reconciliation flagged in
`collections.md`; the skeleton declares allocating constructors/mutators
as `Result<_, AllocError> !{alloc}` uniformly.

```nova
pub enum IndexError {
    .OutOfBounds(i64, i64),   // (index attempted, length)
}
```

For checked accessors only (`Vec.get`). Bare indexing `v[i]` is not this
error: it traps (SPEC-0001 Numerics/IX-OPS), like text slicing (TX-SLICE).

## Not declared here (open DLOG)

`From<E1> for E2` as a trait: `?` needs it, but its `Self`/associated-type
spelling against SPEC-0001 Associated-types row (projection
`<T as Trait<Args>>::Assoc`, no defaults/GATs) is not yet reconciled, so
no trait skeleton is asserted in `error.nova`. Proposal to settle:
`trait From<E> { fn from(value: E) -> Self !{}; }` with the conversion
itself pure (`!{}`); coherence per `(Trait<Args>, Self)`. Until the DLOG
lands, `error.nova` declares only the two enums above (its legal content).

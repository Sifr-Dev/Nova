# Nova stdlib — `collections` (skeleton)

Dynamic containers. Cites `spec/indexed.md` IX-TYPE (dynamic siblings:
`Vec<T>`, dynamic `Bytes`, slice views `[T]`/`[u8]`) and
SPEC-ALLOCATORS (allocation failure = `Err(AllocError)`). Angle generics
per GRAMMAR §3.3 (older ALLOC fixtures' `Vec[T]` spellings are superseded).

## Types

```nova
pub struct Vec<T> {
    // opaque: owned contiguous storage, no public fields
}
```

Declared in `collections.nova` as an empty (field-less) struct per the
timers.md opaque precedent. `Vec` is move-non-Copy; iteration is in
index order (`for x in v`, IX-OPS). Indexed builtins `Array<T,N>` /
`Tensor<T,S>` / `Bytes[N]`, slice views, and `reshape` /
`reshape_checked` (`Result<_, ReshapeError>`, never panics) are defined
by `spec/indexed.md` and only cross-referenced here.

## Signatures

Stubbed in `collections.nova` (`fail .Todo;`, concrete `E`):

```nova
pub fn vec_with_capacity<T>(capacity: i64) -> Result<Vec<T>, AllocError> !{alloc};
pub fn Vec::push<T>(&mut self, x: T) -> Result<Unit, AllocError> !{alloc};
pub fn Vec::get<T>(&self, i: i64) -> Result<T, IndexError> !{};
```

(`Vec::push`/`Vec::get` are written as methods — fixture form
`buf.push(3)`; the `Type::name(...)` spelling is the timers.md signature
convention, pending method-form reconciliation with GRAMMAR §3.1
receivers. The `.nova` impl block uses the same `&mut self`/`&self`
receivers, without the `Vec::` prefix.)

`.md`-only (no legal stub; see README policy):

```nova
pub fn len<T>(v: &Vec<T>) -> i64 !{};                 // non-Result
pub fn Vec::pop<T>(&mut self) -> Option<T> !{};  // non-Result
pub fn Vec::clear<T>(&mut self) -> Unit !{};     // non-Result
```

Bare indexing `v[i]` traps out-of-range (IX-OPS, `panic` effect) — it is
never `IndexError`; `get` is the checked alternative. Likewise
out-of-range mutation via slice assignment is textual (`spec/text.md`).

## Open reconciliations (DLOG proposals)

1. **`push` must-use vs ALLOC fixtures:** fixtures write `buf.push(3);`
   as a statement, but a `Result` return is must-use (NOVA-E001..E007),
   so either fixtures gain `?` or `push` returns `Unit` and allocation
   failure traps. Skeleton declares the `Result` form (SPEC-ALLOCATORS);
   fixtures are provisional.
2. `Vec<T>(capacity: n)` constructor-call spelling (fixtures) vs the
   free `vec_with_capacity(capacity:)` stub name here: pick one at
   implementation; `capacity:` label binding per GRAMMAR §5.
3. Deferred to the future `hash` module (SPEC-0001 lists it separately):
   `HashMap`/`HashSet`, and any ordered maps. **No signatures proposed**
   here, to avoid pre-empting that DLOG.

# Nova stdlib — skeleton (`core` / `collections` / `text` / `numeric` / `error`)

Status: **signature skeleton only**. No implementations, no FFI (SPEC-0001
Stdlib row: no `extern`, no raw pointers in v1). Every fallible signature
below returns `Result<T,E>` (angle generics, GRAMMAR §3.3) with a trailing
effect set `!{...}` (GRAMMAR §3.2 closed atom set; `!{}` = pure). Effects
named only from the closed set: `alloc panic sync log Suspend ClockRead
EnvRead EnvWrite FsCreate FsDelete FsMetadata FsRead FsWrite IoRead IoWrite
NetConnect NetListen NetRecv NetSend ProcessControl ProcessSpawn RandomRead
ThreadSpawn`. There is no coarse `io`/`fs`/`net`/`clock`/`spawn`/`async`
atom, and none is used here.

Canonical spellings follow `spec/GRAMMAR.md` (it wins over older slice
spellings such as square-bracket generics). Semantics cite their owning
spec section; this directory restates no value divergently.

## Modules

| Module | `.md` (authoritative signatures) | `.nova` (legal stubs only) | Owns (provisional home) |
|---|---|---|---|
| `core` | `core.md` | `core.nova` | `Display`, `ParallelSafe` trait decls; builtin-type notes (`Result`, `Option`, `Handle`, `Chan`, `len`, `chars`) |
| `collections` | `collections.md` | `collections.nova` | `Vec<T>` (opaque struct + stub methods) |
| `text` | `text.md` | `text.nova` | `Utf8Error`; UTF-8 conversion stubs. Type semantics: `spec/text.md` (TX-*) |
| `numeric` | `numeric.md` | `numeric.nova` | `OverflowError`, `ParseIntError`; `checked_*`/`parse_*` stubs for `i64`/`u64`/`f64` exemplars |
| `error` | `error.md` | `error.nova` | Cross-cutting `AllocError`, `IndexError` |

Out of scope here (SPEC-0001 list is longer): `hash random time fs process
env net console test log`, plus `actor`/`parallel`/timers/allocators, which
have their own spec sections. Indexed builtins `Array`/`Tensor`/`Bytes[N]`
and `reshape`/`reshape_checked` are defined by `spec/indexed.md`; the home
module for their spellings is an open DLOG (IX-CONV §DLOG-4) and they are
only cross-referenced here, not redeclared.

## Stub policy — why `.nova` is deliberately incomplete

A signature-only skeleton cannot be written as body-less free functions:
GRAMMAR §3.1 makes the body block mandatory ("no body-less `fn` outside a
trait declaration"), §3.5 makes trait methods the one body-less form, and
§5/§9 have **no `panic`/`todo` expression production** — `panic` exists
only as an effect atom (§3.2). Inventing `panic(...);` or `todo!()`
placeholders would be ill-formed Nova, and returning a dummy value
(`return 0;`, `Ok(0)`) would be a *lying* implementation. So:

1. **Signatures live in the `.md` files** (timers.md style: `!{...};`).
   The `.md` is the normative skeleton; a signature there is not a
   promise that a stub exists.
2. **`.nova` contains a stub iff it is legal Nova today**, i.e.:
   - a trait declaration (body-less trait items, GRAMMAR §3.5; e.g. `core`), or
   - a `Result<T,E>` function whose `E` is a *concrete* enum declared in
     the skeleton, so the body can be the single legal stub statement
     `fail .Todo;` (GRAMMAR §4 `fail e;`, §8.3: `fail` only in a
     `Result` context, `e : E`). Each such enum carries a provisional
     `.Todo` variant that **must be removed when the real implementation
     lands**; the `.md` variant lists exclude `.Todo`.
3. **Not stubbed** (`.md` only, reason recorded per signature):
   - generic-`E` fallible functions — no value of abstract `E` can be
     constructed for `fail`;
   - non-`Result` functions (`len`, `pop`, `push_str`, `wrapping_*`, …)
     — `fail` is illegal outside `Result`, and a dummy return lies;
   - trapping operations (indexing, text slicing, bare arithmetic) —
     traps are exit 101 (`panic` effect), never a `Result`, and there is
     no trap-expression to stub with.

Cross-module names (`AllocError` in `text`, `Display` in `text`) are
referenced bare with header comments; import/`use` spelling for stdlib
files is not yet fixed (same abbreviation as `examples/actors-counter.nova`).

## Promotion checklist (per signature, when implementing)

1. Replace the `fail .Todo;` stub (or add the body) for real.
2. Delete `.Todo` from the error enum; update the `.md` variant list.
3. Add conformance fixtures (legal/illegal) citing the owning spec IDs.
4. Keep the signature byte-identical unless a DLOG amends it; effects
   obey inferred ⊆ declared (over-declaration warns, GRAMMAR §3.2).

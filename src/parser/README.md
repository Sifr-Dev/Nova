# nova-parser — minimal recursive-descent parser + CST (Rust)

Implements the subset of `spec/GRAMMAR.md` needed to exercise the
normative surface rules, as a recursive-descent parser producing a
span-annotated CST (tokens with leading trivia are retained on
`SourceFile`, so the source round-trips losslessly).

## Covered

- Declarations (§3): `pub`, `use ... [as x];`, `[comptime] fn` with
  generics, receiver/named params, `-> Type`, trailing `!{effects}`
  (closed atom set §3.2), `where`; `struct`/`enum` (leading-dot
  variants) with braces; `type` alias and `const` ending in `;`.
- Traits/impls/modules (§3.5/§3): `trait` with generics, `: supertrait`
  bound-list and `where`; body-less `fn ...;` items, associated
  `type Name;` (no `= Type` default — SV205), and trait `const` items.
  `impl [generics] [Trait for] Type [where ...]` (inherent when no
  `for`) with `[pub] [comptime] fn` items and `type Name = Type;`
  bindings. `mod name { ... }` bodies hold declarations recursively
  (nested `mod`/`trait`/`impl` included). All three are block-bodied
  items ending at `}` (no trailing `;`); missing braces are SV204.
- Types (§3.3): path types with angle args (`Result<T,E>`, `Handle<T>`;
  `>>` splits into two `>`), projection types `<T as Trait<Args>>::Assoc`
  (including an `Fn(...)` trait-ref qualifier and pending `>>>` closes),
  `&T`/`&mut T`, tuples/unit, fn types. Bounds, supertraits and `where`
  bounds are trait refs (path or capital-`Fn(...)`), kept distinct from
  types as `TraitRef`; the shorthand `T::Assoc`/`Self::Assoc` parses as
  a path type (unambiguity is semantic). No lifetimes exist anywhere.
  Indexed exception (§3.3, `spec/indexed.md`): the closed builtins
  `Array[T, N]`, `Tensor[T, S]`, `Bytes[N]` take square-bracket args in
  type position (a `TypeExpr::Path` whose later args are `TypeArg::Index`
  terms: literals, binders, `Succ(..)`, shapes `(2, 3)`/`()`/`[2, 3]`);
  bare `Bytes` and every other generic (`Vec<T>`, ...) stay angle-only,
  and square args on other path types are rejected. Kind/arity checks
  on index terms are semantic (NOVA-I001...), not parse errors.
- `dyn` trait types + casts (spec/dynamic.md DY-DYN/DY-CAST/DY-GRAMMAR):
  `dyn Trait` (exactly one trait reference, fully applied generics) as a
  `TypeExpr::Dyn` in any type position, incl. under `&`/`&mut`; casts
  `e is T` / `e as T` / `e as? T` / `e as! T` (`Expr::Cast`, `as?`/`as!`
  single lexer tokens, `dyn`/`is` contextual identifiers). Malformed
  `dyn` forms (bare `dyn`, multi-trait `dyn A + B`, associated-type
  bindings) are `E-DYN004`; chained casts are `E-DYN008`. Cast-source
  and dyn-eligibility rules are semantic (CL-1), not parser errors.
- Statements/blocks (§4): braces mandatory everywhere; `let [mut]`,
  assignment, `return`, `fail e`, `break`, `continue`, `defer expr`
  and `defer { }`; tail expression without `;`.
- Expressions (§5): precedence chain (range, `||`, `&&`, comparison
  non-associative, bitwise, shift, additive, multiplicative, cast
  (`is`/`as`/`as?`/`as!`, dynamic.md), unary,
  postfix call/index/field/`?`); tuples, lists, struct literals,
  closures, and trailing blocks after a call (`Expr::TrailingCall`:
  `f(args) { ... }`, optionally `f(args) { |x| ... }`; only after
  call-args, and never eating the body block of an
  `if`/`while`/`for`/`match` condition), `if`/`while`/`for`.
  Indexed additions: multi-dimensional
  index `t[i, j]` (`Expr::MultiIndex`; single index stays `Expr::Index`)
  and the square-bracket generic calls `reshape[Target](x)` /
  `reshape_checked[Target](x)` (target kept in `PathExpr::type_args`,
  speculatively parsed so indexing on other bases is unaffected).
- `match` (§5.1): `.Ctor(..)` patterns (leading dot mandatory),
  alternatives `|`, `@` binds, `&`/`inout`/`move` modes, literal and
  tuple/struct patterns, `when guard`, `fail e` arms, every arm
  terminated by `,`. Float patterns rejected.
- Concurrency (§6): `scope { }`, `spawn { }` (braces mandatory, no
  parens), `shield { }`, `select { expr => result, _ => ... }`.
  Scope-ownership of `spawn`/`Handle<T>` is semantic (§8), not parsed.
- Errors (§5): postfix `?` wraps [`Expr::Try`]; `fail e;` statement
  and `fail e` match/select arm.

## `;` termination rule → error codes (§4, no ASI)

| Code | Meaning |
|---|---|
| `SV201` | missing `;` after a simple statement (`let`, assignment, expr stmt, `return`, `fail`, `break`, `continue`, `defer expr`, top-level `use`/`type`/`const`) |
| `SV202` | empty statement (lone `;`) |
| `SV203` | forbidden `;` after a block statement (`if`/`while`/`for`/`match`/`scope`/`spawn`/`shield`/`select`/`defer {}`/bare block) |
| `SV204` | braces mandatory: expected `{` (e.g. braceless `if`/`spawn`/fn body) |
| `SV205` | other expected-token errors (incl. unknown effect atom, float pattern) |
| `E-DYN004` | malformed `dyn` type (dynamic.md): bare `dyn`, `dyn A + B`, associated binding in `dyn` |
| `E-DYN008` | chained casts in one expression (dynamic.md; non-associative casts) |
| `SV200`/`SV100` | construct outside this subset (reserved; no longer emitted for `trait`/`impl`/`mod`/projections) / lexical error |

Newlines are insignificant: the same statement split across lines
still needs exactly one `;`, and two statements on one line need
their `;` separators.

## Identifiers: Unicode 17.0.0 XID

Identifiers use strict Unicode 17.0.0 XID_Start/XID_Continue
(generated `unicode17_tables.rs`; regenerate with
`perl tools/gen_unicode17_xid_ranges.pl src/oracle/unicode17_ranges.py src/parser/src/unicode17_tables.rs`),
plus the Nova leading-`_` extension, capped at 255 bytes. NFC is not
checked here (Rust std has no normalization; the CST preserves source
text verbatim): nova-lexer rejects non-NFC identifiers (LEX004) and
the Python oracle folds them to NFC, so parser/oracle/nova-lexer
diverge on decomposed spellings by design.

## Not covered (minimal subset, rejected with SV200/SV205)

string-interpolation hole
sub-parsing (holes stay inside the string token), macro forms, and
`async`/`await` (diagnosed elsewhere as E2001–E2003). The rest of
dynamic.md (`Erased`/`.erased()`, `TypeId`/`type_id<T>()`, `reflect<T>`,
dyn-eligibility and cast checking) is semantic and not parsed here.

## Use

```bash
cargo test            # in this directory
cargo run -- <file.nova>   # prints CST (Debug), exit 2 on parse error
cargo run -- --json <file.nova>  # prints lossless CST JSON (see below)
```

## CST JSON (`--json`)

`nova-parser --json [<file>|-]` emits the full CST as JSON
(`src/json_cst.rs`, format `nova-cst-json` version 1, no dependencies):
a wrapper with `source`, the lossless `tokens` stream
(`leading_trivia + text` reconstructs the source exactly) and a `root`
`SourceFile` node. Every node carries `kind`, `span` (byte `start`/`end`),
`children`, and variant-specific fields; token nodes carry `token_kind`,
`text`, `line`/`col`, and `leading_trivia`. `FnDecl`/`FnHead` nodes also
carry `has_effect_set` (true even for `!{}`, distinguishing it from no
effect set written). The Python checker consumes this format via
`checker.check_source_json` (`src/checker/cst_json.py`); see
`tests/test_frontend_json.py` for the differential coverage and pinned
gaps.

```rust
let file = nova_parser::parse(source)?;
let slice = span.slice(source); // original text for any CST node
```

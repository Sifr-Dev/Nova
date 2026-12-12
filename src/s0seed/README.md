# S0 seed (pre-freeze, narrowed subset)

Rust **std-only** seed compiler: Nova source in a deliberately small
subset → direct strict-profile x86-64 Linux ELF (no assembler/linker
stage; ELF layout and assembler encodings ported from
`tools/elf_emitter.py`, which itself satisfies
`tools/elf_check.py --strict`).

**Honest scope — this is not F0.** `spec/BOOTSTRAP.md` §3 defines the
frozen subset F0 (structs, enums, `match`, `Result`/`?`, strings,
collections surface, effects, comptime, …). This crate implements
the narrowed core below — `i64`/`Bool` functions plus **structs,
enums/`match`, builtin `Result`/`Option` with `?`/`fail`, arrays,
string values with interpolation, `char`, distinct `Bytes`,
multi-file modules with `pub`/`use`,
integer widths `i8`–`u64`, `for` over arrays/ranges,
`defer`, file write/read intrinsics, `argv_len`/`argv_get`
argv intrinsics (BUILTIN-IO §3), and a bump
allocator** — chosen stepwise so each added feature is exercised
end-to-end against oracle-pinned or spec-pinned expected output
(see `tests/e2e.rs` header for which expectations the O0 oracle
actually covers). Everything else is rejected fail-closed with an
error naming the missing feature — never silently miscompiled. Do
not cite this crate as "S0 frozen", a BS-G1/BS-G2 pass, or a
fixpoint participant; freezing (BS-G2) additionally requires the
signed record, toolchain pin, DDC audit and the full §3.1 surface
(BS §6).

## Included (the whole language of this seed)

- Declarations: `[pub] fn name(p: T, ...) [-> T] [!{atoms}] { body }`,
  `[pub] struct Name { f: T, ... }` (named fields, at least one, no
  generics), and `[pub] enum Name { .Ctor[(T, ...)], .Ctor { f: T, ... },
  .Unit }` (leading-dot variants: tuple payloads, struct payloads,
  and unit variants; no generic user enums). `pub` is module-boundary
  visibility only (no `pub(crate)` etc.).
- Multi-file compilation (one translation unit): the CLI accepts
  multiple `.nova` files as an explicit list, sorted bytewise before
  use (listing order never affects the artifact; a duplicate input
  path is a usage error), and `s0seed::compile_sources` /
  `compile_files` do the same for library callers. Each file is a
  module: its dotted name is its path relative to the common root
  (the longest common directory prefix of all inputs, lexical — no
  canonicalisation) without `.nova`, `/` → `.` (other
  non-identifier characters → `_`), e.g. `src/main.nova` +
  `src/util/math.nova` → modules `main` and `util.math`
  (`s0seed::modules_for_paths`). All files merge into one namespace
  (a duplicate `fn`/`struct`/`enum` or module name anywhere is a
  compile error naming the item and modules) with forward
  references — including cross-file mutual recursion — legal.
  `use a.b;` / `use a.b::item;` / `use a.b as x;` /
  `use a.b::item as y;` (dotted and `::` spellings are equivalent)
  must resolve to a module or module+item in the unit;
  `use a.b;` imports `a.b`'s `pub` items bare into the importing
  file, an `as` alias binds a module (qualified `x::item`) or item
  name, and `[pub] use` is accepted as a plain `use` (no re-export
  facade in this seed). Qualified references `a.b::item(...)`,
  `helper::Point { .. }` / `helper::Point` types, and dotted
  call/type spellings (`helper.add_one(x)`) are supported.
  Visibility is basic `pub` enforcement: a non-`pub` item may only
  be referenced from its own module — a cross-module reference
  (bare, qualified, in a type, an enum constructor, or via `use`)
  is rejected with an SV205-style codegen error naming the item
  (`codegen error: SV205: fn 'secret' is private to module
  'helper' ...`). `pub` items are reachable cross-module bare or
  qualified, with or without a `use` (narrowed merged-unit rule).
  Types `i8`/`i16`/`i32`/`i64`/`u8`/`u16`/`u32`/`u64` (no
  `i128`/`u128`/`isize`/`usize`), `Bool` (`bool` also accepted),
  `()`/unit (`Unit`
  also accepted as a type name; `()` literal expression),
  `str` (spelled `str`, `String`, or `Str` (BUILTIN-IO BIO-T3) —
  one type in this subset),
  `char` (one Unicode scalar), `Bytes` (distinct owned byte buffer),
  `Array[T]` / `Array[T, N]` (indexed square spelling per GRAMMAR
  §3.3 exception; `N` length is enforced for `let`-bound array
  literals), declared struct/enum names, and the builtin angle
  generics `Result<T, E>` / `Option<T>`. At most 6 parameters (SysV
  registers); recursion and forward references work. Effect atoms
  are validated against the closed GRAMMAR §3.2 atom set (23 atoms)
  and **enforced only when a `!{...}` clause is written**: a fn
  whose clause is present must declare every inferred effect
  (inferred ⊆ declared; over-declaration permitted), while an
  omitted clause is unchecked (checker `has_effect_set=False`
  parity). Charges in this subset: `print`→`IoWrite`,
  `read_file`→`FsRead`+`alloc`, `write_file`→`FsWrite`+`alloc`,
  `bump_alloc`→`alloc`, `spawn`→`ThreadSpawn` if present
  (currently rejected as outside-subset), explicit `panic(...)`→
  `panic`; user-fn calls propagate callees' inferred effects
  transitively (plus their declared set when annotated). Implicit
  trap paths (arithmetic overflow/div-by-zero, index/slice bounds,
  conversion range) do **not** charge `panic` (DLOG-FREEZE Q8).
- Statements: `let [mut] x [: T] = e;`, `fail e;` (only inside a
  `Result`-returning fn, see below), assignment and compound
  assignment to variables, struct fields (`p.x = e;`, `p.x += e;`)
  and array indices (`a[i] = e;`); `if`/`else` (statement,
  expression, `else if`); `while` with `break`/`continue`;
  `for x in <Array|range> { ... }` with an immutable plain-identifier
  loop variable (ranges require explicit bounds: `lo..hi` /
  `lo..=hi`); `defer <expr>;` / `defer { ... }` (LIFO per block
  frame on every structured exit — fallthrough, `break`,
  `continue`, `return`, `fail`, `?` — capturing places, not
  values; a trap exits 101 without running defers, a narrowed
  divergence from SM-U1);
  `return [e];` (lightly type-checked when the value type is
  inferable); expression statements; bare blocks. `let` binds
  immutably by default: assigning to (or through) an immutable
  `let` is a compile error.
- Expressions: integer literals (decimal/`0x`/`0o`/`0b`, `_` between
  digits, no suffixes, magnitude `<= u64::MAX`; magnitudes above
  `i64::MAX` are valid only in `u64`-typed positions;
  `-9223372036854775808` via unary minus), checked conversion
  calls `i8(x)`/`u16(x)`/`u64(x)`/... (runtime range trap 101),
  ranges `lo..hi`/`lo..=hi` (only as a `for` iterable),
  `true`/`false`, string literals with interpolation holes
  (`"{expr}"`, TX-INTERP: holes evaluate left-to-right, formatted
  with Display for integer widths/`Bool`/`str`/`char`; `{{`/`}}`
  are literal braces; a lone `}`/`{}`/format specifier is a
  compile error; a hole-free string stays a plain `str`),
  `b"..."` byte-string literals (distinct `Bytes` values, never
  interpolate; escapes as below plus `\xNN` raw bytes), and
  `'x'` char literals (exactly one Unicode scalar; `''` and
  multi-scalar literals are compile errors; escapes also include
  `\'`),
  variables, calls to named functions, struct literals
  (`Point { x: 1, y: 2 }`, shorthand `Point { x }` supported, field
  set must match the declaration exactly), array literals
  (`[1, 2, 3]`, homogeneous element types, `[]` allowed),
  field access (`p.x`), checked indexing/slicing (`a[i]`,
  `a[lo..hi]`, `a[lo..]`, `a[..hi]`, `a[..]`; `..=` rejected),
  `+ - * / %` (checked per operand width, signed or unsigned,
  truncating), `== != < <= > >=`,
  short-circuit `&&`/`||`, unary `-`/`!`, parentheses, blocks.
  Left-to-right evaluation throughout (matching the oracle).
  String operators: `str + str` concatenates (oracle semantics);
  `str == str` / `str != str` compare contents; other string
  operators are rejected. Indexing a `str` yields its byte value
  (i64 0..=255); strings are immutable (index assignment rejected).
  `char` supports only comparisons (`== != < <= > >=` by scalar
  value; arithmetic and mixing with `str`/`i64` are compile
  errors). `Bytes` indexing yields `u8`, slicing yields `Bytes`
  (any byte boundary), and `Bytes == Bytes`/`!=` compare contents
  (ordering/concat/index-assignment rejected; `Bytes[N]` and
  str/`Bytes` mixing are compile errors).
  Enum values: dotted constructors `.Ctor(args)`, `.Ctor { f: e }`,
  `.Ctor`, plus the bare builtin spellings `Ok(e)`/`Err(e)`/
  `Some(e)`/`None`. Postfix `e?` unwraps a `Result<T, E>` value
  (variable types included): on `Err` it unwinds to the enclosing
  fn boundary returning that same `Err` record (identity `From`
  only — the error type must match the enclosing fn's exactly);
  on `Option`/non-`Result` it is a compile error. `fail e;` /
  `fail e` arm results likewise build `Err(e)` in a
  `Result`-returning fn (compile error otherwise).
  `match scrut { pat [| pat]* [when guard] => result, ... }` as a
  statement or expression: scrutinee evaluated once; patterns are
  `_`, bindings, `i64`/`Bool`/`str`/`char`/`()` literals, `.Ctor` /
  `.Ctor(pats)` / `.Ctor { field: pat, .. }` constructor patterns
  (nested allowed), struct patterns `Name { f: pat, .. }`, and
  `name @ pat`. Arm-level `|` alternatives only (nested `|` is
  rejected); all alternatives of an arm must bind the same names
  with the same types; `when` guards must be `Bool` and a false
  guard falls through to the next arm. Arm results are
  expressions, blocks, `print(..)` statements, or `fail e`.
  **Exhaustiveness is checked statically and non-exhaustive
  matches are compile errors** (guarded arms never count toward
  coverage; `i64`/`str` scrutinees need a catch-all).
- `print(e);` as a statement only: any integer width (mathematical
  decimal + `\n` via a runtime itoa; `u64` prints unsigned),
  `Bool` (`true`/`false` + `\n`, oracle Display),
  a `str` value (bytes + `\n`), or a `char` value (the scalar
  itself, unquoted/unescaped + `\n`). Printing a `Bytes` value is
  a compile error (no Display, TX-DISP); printing an
  `Array`/struct is a compile error.
- Intrinsics (value expressions; these names are reserved and may
  not be defined as `fn`s):

  | Intrinsic | Signature | Semantics (narrowed) |
  |---|---|---|
  | `len(x)` | `str`/`Bytes`/`Array` → `i64` | Header length: byte count for `str`/`Bytes` (TX-LEN), element count for `Array`; `len(char)` is a compile error. |
  | `bump_alloc(n)` | `i64` → `i64` (pointer) | 8-aligned bump allocation of `n` bytes from the arena below; never freed; traps 101 if `n < 0` or the arena is exhausted. |
  | `read_file(path)` | `str` → `str` | `openat(O_RDONLY)` + `fstat` sizing + read loop into a fresh bump buffer; content capped at 4194304 bytes (4 MiB); traps 101 on open/read/close error or oversize. Regular files allocate their exact rounded size (`len + 16`, aligned to 8 by the allocator — never a fixed 4194313-byte charge per read); non-regular/zero-size files read into a max buffer (`READ_CAP + 9` = 4194313 bytes, limit `buf + 8 + READ_CAP`, so the fallback also covers files up to the full cap) whose bump cursor is rewound to that exact size afterwards. |
  | `write_file(path, data)` | `str, str` → `i64` | `openat(O_WRONLY|O_CREAT|O_TRUNC, 0644)` + write-all + close; returns bytes written; traps 101 on any IO error. |
  | `argv_len()` | `() !{}` → `i64` | OS argument count parked at entry (BUILTIN-IO BIO-ARGV1; index 0 is the program name as invoked). Pure (`!{}` per BIO-E2): no effects charged. |
  | `argv_get(i)` | `i64 !{}` → `Result<Str, ArgvError>` | Checked accessor (BIO-ARGV2): out-of-range (incl. negative) is `Err(.OutOfBounds(i, argv_len()))`, invalid-UTF-8 OS bytes at index `i` are `Err(.InvalidUtf8(i))` — both plain `Err` values, never traps, validated lazily per accessed index. `ArgvError` is a builtin enum (tags `OutOfBounds=0`, `InvalidUtf8=1`); a program may instead declare `enum ArgvError { .OutOfBounds(i64, i64), .InvalidUtf8(i64) }` at exactly that shape (any other shape is rejected). Narrowed divergence from BIO-ARGV3: the seed's header-prefixed `str` cannot view OS bytes in place, so a successful call copies into the arena — arena exhaustion there (or on the `Result` record) traps 101, like `read_file`. |

- Checked arithmetic and bounds (SPEC-0001 Numerics / BOOTSTRAP
  BS-O3): overflow at the operand width, `x / 0`, `x % 0`,
  `MIN_w / -1`, `-(MIN_w)` (and any nonzero unsigned negation),
  out-of-range conversion calls, out-of-bounds index/slice
  (including negative indices), non-scalar-boundary string
  slices, and IO failures trap to exit code **101** at runtime;
  never wrap. Literal range failures in typed positions
  (`let x: u8 = 256;`) and mixed-width operations are compile
  errors; unconstrained literals default to `i64`.
- Lexical: `//` and non-nested `/* */` comments, BOM strip,
  identifiers ≤ 255 bytes. `;` termination per GRAMMAR §4 (SV201):
  simple statements require `;`, a final expression before `}` is
  the block tail.
- `fn main()` (no parameters) is the entry point; its return value
  becomes the process exit code (low 8 bits by OS convention).
  `main` may instead return `Result<i64/Bool/Unit, E>`: `Ok(v)`
  exits with `v` (unit → 0), `Err(..)` exits 1 (mirroring the
  Python `src/codegen/compiler.py` main-`Result` mapping; the
  oracle discards main's value, so the `Ok` payload exit is not
  oracle-pinned).

## Runtime representation (narrowed — read this before relying on it)

Every value occupies one 8-byte slot. Integer widths are stored
canonicalised in that slot — sign-extended (signed) or
zero-extended (unsigned) from the width's top bit — so the slot
ABI and the `Array`/struct/enum layouts below are
width-independent; every producer (literal, operation, call,
store, conversion) normalises. Extended values are pointers
into a 16 MiB bump arena `mmap`ed at process entry (a virtual
reservation — anonymous pages commit only as touched)
(`PROT_READ|PROT_WRITE`, `MAP_PRIVATE|MAP_ANONYMOUS`), except
string literals, which point into read-only data. The arena's
first 16 bytes are reserved at entry for the parked OS argv pair
(`[base+0]` = `argc`, `[base+8]` = `&argv[0]`, captured from the
initial stack before they were discarded; the bump cursor starts
at `base+16`, and the base is recoverable as arena-end − 16 MiB
because the end register is invariant):

- `str`: `[+0]=byte_len, [+8..]=bytes, NUL after` (NUL not counted).
  Interpolated strings build the same layout in the arena (the
  seed's one `str` type stands in for spec `Str`/`String`).
- `Bytes`: identical `[+0]=byte_len, [+8..]=bytes, NUL after`
  layout, but a distinct type (no Display, no implicit conversion
  to/from `str`); literal buffers live in read-only data like
  string literals and are immutable here (no index assignment).
- `char`: the scalar's codepoint value (`0..=0x10FFFF`) in the
  single 8-byte slot; printing/interpolation UTF-8-encode it into
  a fresh arena buffer at runtime.
- `Array[T]`: `[+0]=elem_count, [+8+8*i]=element slot`.
- `struct`: field `i` at `[+8*i]`, no header.
- `enum`/`Result`/`Option`: `[+0]=tag (variant index in
  declaration order), [+8+8*i]=payload slot i` (tuple payloads in
  order; struct-payload fields in declaration order). Records are
  sized to the largest variant (minimum one tag slot). Builtin
  tags: `Result`: `Ok=0`, `Err=1`; `Option`: `Some=0`, `None=1`.
  Same pointer-aliasing rules as structs.

Assignment/passing of structs, enums, arrays and strings copies the
pointer (**aliasing**, not deep value copy); mutation through one
binding is visible through others. There is no move/drop
discipline and no freeing: the arena only grows, so long-running
programs that allocate in loops eventually trap 101 on exhaustion.
`defer` bodies are inlined at structured exits (LIFO per block
frame); a trap does not run pending defers (narrowed divergence
from SM-U1, pinned in `tests/e2e.rs`).
Emitted programs use only BOOT-tier syscalls (BOOTSTRAP §8.1):
`mmap` (9) at entry, plus `write` (1), `read` (0), `openat` (257),
`close` (3), `fstat` (5, `read_file` sizing) and `exit` (60) as needed. The ELF layout is unchanged
(single R+X `PT_LOAD` + `PT_GNU_STACK`, no sections/notes), so
`tools/elf_check.py --strict` still passes on emitted programs.

## Excluded (rejected fail-closed; future F0/F1 work)

Everything in BOOTSTRAP §3.3 plus, within §3.1, everything not
listed above, e.g.: inline `mod name {}` submodules, glob
imports (`use a::*;`), `pub use` re-export facades,
`type` aliases, `const` declarations, comptime,
generic user structs/enums/fns (`enum E<T>`, `Wrap<i64>`
user types), traits/impls, closures,
`scope`/`spawn`/`select`/`chan`, references
(`&T`), tuples beyond `()`, integer widths `i128`/`u128` and
`isize`/`usize`, floats,
bitwise/shift
operators, string ordering comparisons, string interpolation
format specifiers (`{expr:...}`), `Bytes[N]`/`[u8]` view types and
`Bytes` mutation/conversions (`from_utf8`, `push`, index
assignment), the rest of the BUILTIN-IO surface (`fs_*` file
handles/`FsError`, `print_str`/`eprint_str`, the `Arena` builtins
— the seed's trapping `read_file`/`write_file`/`bump_alloc`
intrinsics remain its narrowed file/allocation spellings;
`argv_get` copies instead of viewing OS bytes in place),
method calls (`x.len()` — use `len(x)`), labelled
arguments, `mut` parameters, destructuring `let` patterns,
enum/`Result`/`Option` equality or ordering, nested `|`
alternatives inside patterns, pattern modes (`&`/`move`/`inout`),
`for` destructuring patterns, omitted range bounds (`lo..`/`..hi`
as a `for` iterable — slices still allow them), ranges as values,
`for` over `str`/`chars(...)`, `defer` bodies containing
`return`/`break`/`continue`/`fail`/`?` out of the body, and
trap-unwind `defer` execution,
tuple patterns/expressions beyond `()`, redundant-arm analysis,
and `From` conversions for `?` beyond identity.
Type checking is minimal (subset validation plus the light
inference documented in `src/codegen.rs`): conditions are tested
for non-zero rather than proven `Bool`, `!{...}` effects are
enforced only on fns that write the clause (omitted = unchecked),
and `print` of a unit value is rejected instead of typed.

## F0 coverage checklist (BOOTSTRAP §3.1 vs this seed)

| F0 area (§3.1) | Seed status |
|---|---|
| Lexical: comments, BOM, int literals, escapes | Implemented |
| Char literals; distinct byte-string/`Bytes` | Implemented narrowed (`'x'` scalar literals incl. escapes/`'\n'`/`'\u{...}'`, codepoint slot, print/interp unquoted, comparisons by scalar, `char` patterns; `len(char)`/arithmetic/str-mixing rejected, `chars(...)` iteration still rejected. `b"..."` is a distinct `Bytes` (index→`u8`, `len`=bytes, slice→`Bytes`, `==`/`!=` by contents; plain `Bytes` only — no `Bytes[N]`/`[u8]` view, no Display, no mutation/conversions) |
| String interpolation execution | Implemented narrowed (`{expr}` holes in `str` literals only, Display for integer widths/`Bool`/`str`/`char`, strictly left-to-right, `{{`/`}}` escapes; lone `}`/`{}`/format specifiers are compile errors, `Bytes`/aggregate/`Unit` holes rejected) |
| `pub`/`use`/multi-file, `type` alias, `const`, comptime | `pub`/`use`/multi-file implemented narrowed (multiple `.nova` inputs = one sorted translation unit; module = file path relative to the common root, dotted; `use a.b;`/item/alias forms validated and imported; `pub` items reachable cross-module bare or qualified, non-`pub` cross-module references rejected SV205-style naming the item; forward refs and cross-file mutual recursion work; duplicate declarations/modules rejected); `type` alias, `const`, comptime still rejected |
| Non-generic `fn` | Implemented (no `mut`/receiver params, no `comptime`) |
| `struct` named fields | Implemented (no generics; aliasing records) |
| `enum` leading-dot variants | Implemented narrowed (tuple/struct/unit payloads; no generic user enums; variant names unique at each use site; `Ok`/`Err`/`Some`/`None` reserved for builtins) |
| Integer widths beyond `i64`; `char` | Widths `i8`–`u64` implemented narrowed (checked ops trap 101, checked conversions, canonical 8-byte slots; literal range errors are compile errors); `char` implemented narrowed (see above); `i128`/`u128`/`isize`/`usize` rejected |
| `Bool`, `Unit`, tuples beyond `()` | Bool/Unit implemented; tuples rejected |
| `str` borrowed view / owned `String`/`Bytes` | One narrowed `str` type (header buffer; `Str`/`String` conflated as before) plus a distinct `Bytes` type (same layout, no Display/conversions) |
| `&T`/`&mut T` references | Rejected |
| `Result`/`Ok`/`Err`/`?`/`fail` | Implemented narrowed (identity `From` only; `fail`/`?` rejected outside `Result`-returning fns; builtin `Option`/`Some`/`None` likewise) |
| `let` patterns beyond plain identifiers | Rejected for `let` (plain idents only); richer patterns exist inside `match` only |
| Assignment/compound, field/index assignment | Implemented |
| `if`/`else`, `while`, `return`, `break`, `continue` | Implemented |
| `for ... in`, `defer` | Implemented narrowed (`for` over arrays/ranges with explicit bounds, immutable loop var, `continue` steps; `defer` LIFO on structured exits only — traps do not unwind defers) |
| `;` SV201/SV202/SV203 | SV201 implemented; empty-`;` forms rejected as parse errors |
| Calls, field access, struct literals | Implemented |
| Index/slice with checked bounds (trap 101) | Implemented (incl. str scalar-boundary check; `..=` rejected; `Bytes` index→`u8` and slices split at any byte) |
| List literals (u8 byte buffers) | Implemented for homogeneous slots; distinct `Bytes` via `b"..."` (not a list literal) |
| `match` (alternatives/guards/@/fail arms) | Implemented narrowed (`.Ctor`/literal incl. `char`/bind/`_`/`@`/struct patterns, arm-level `\|` only, `when` guards, `fail` arms; **static exhaustiveness required**, guarded arms do not count; interpolated-string and byte-string patterns rejected) |
| Effects `!{...}` ⊆ declared | Implemented narrowed (closed GRAMMAR §3.2 atoms validated; inferred ⊆ declared enforced only when `!{...}` is written, omitted clause unchecked; `print`→`IoWrite`, `read_file`→`FsRead`+`alloc`, `write_file`→`FsWrite`+`alloc`, `bump_alloc`→`alloc`, `spawn`→`ThreadSpawn` if present, explicit `panic`→`panic`; implicit traps charge no `panic` per DLOG-FREEZE Q8; transitive through user-fn calls) |
| Checked numerics, literal range errors, default `i64` | Implemented per width (`i8`–`u64`; literal/mixed-width errors are compile errors, runtime overflow/div0 traps 101) |
| Concurrency spellings rejected | Implemented (rejected as outside subset) |
| Runtime: bump allocation, UTF-8 len/slice, file+stdout, exit 0/1/101 | Implemented narrowed (16 MiB arena, 64 KiB read cap, exact-size `read_file` charge; exit 1 is `main -> Result` `Err`, 101 is trap; see above) |
| BUILTIN-IO argv (`argv_len`/`argv_get`, `ArgvError`) | Implemented narrowed (BIO-ARGV1/2 as written: bounds/UTF-8 are `Err` values, never traps, lazy per index; BIO-ARGV3 no-copy view narrowed to an arena copy for the header-prefixed `str`, trapping 101 only on arena exhaustion; `ArgvError` builtin enum, or user-declared at the exact §1 shape) |

## Layout

| File | Role |
|---|---|
| `src/lexer.rs` | tokens, literals, comments, escapes |
| `src/parser.rs` | recursive-descent parser + AST (subset grammar) |
| `src/asm.rs` | tiny x86-64 assembler (port of `tools/elf_emitter.Assembler`) |
| `src/elf.rs` | strict-profile ELF wrap + BS-E10 self-check of own output |
| `src/codegen.rs` | naive stack-machine codegen over `[rbp-slot]` locals + arena intrinsics |
| `src/lib.rs` | `compile_source(&str)`, `compile_sources(&[SourceFile])`, `compile_files(&[(PathBuf, String)])`, `modules_for_paths(...) -> Result<Vec<u8>, CompileError>` (multi-file merge + module mapping) |
| `src/main.rs` | CLI `s0seed [INPUT.nova ...\|-] [-o OUTPUT]` (inputs sorted; exit 0/2) |
| `examples/*.nova` | oracle fixtures (`hello`, `fib`) + `structs`/`arrays`/`strings` + `enum_match`/`option_match`/`result` (mirrors of first10 02/09/01) + `for_defer_widths` + `multi/{main,helper}` (two-file `pub`/`use` example) |
| `tests/e2e.rs` | ELF-header, run-vs-oracle/expected, trap-101, file-IO, rejection tests |

## Build, test, run

```sh
cargo test                                        # in src/s0seed/
cargo run -- examples/hello.nova -o /tmp/hello    # prints "hello"
cargo run -- examples/fib.nova   -o /tmp/fib      # prints "55"
cargo run -- examples/structs.nova -o /tmp/structs # 3 7 8 34
cargo run -- examples/arrays.nova  -o /tmp/arrays  # 3 60 139 2 99
cargo run -- examples/strings.nova -o /tmp/strings # hi hiab 2 true 105 h
cargo run -- examples/enum_match.nova -o /tmp/enum_match # 12 75 (first10/02)
cargo run -- examples/result.nova -o /tmp/result # 42 (first10/01)
cargo run -- examples/option_match.nova -o /tmp/option_match # 42 -1 (first10/09)
cargo run -- examples/for_defer_widths.nova -o /tmp/for_defer_widths # 10 200 55 2 1 3 999
cargo run -- examples/multi/main.nova examples/multi/helper.nova -o /tmp/multi # 42 2 198 (multi-file; any listing order)
python3 ../../tools/elf_check.py --strict /tmp/fib
```

Provisional bootstrap binary (gitignored, never committed):
`cargo build --release` then copy `target/release/s0seed` to
`../../build/bootstrap/s0` (Nova-root `build/`, covered by the
repo `.gitignore` `build/` rule) for the downstream S1 bootstrap
chain; rebuild-and-recopy after any seed change.

Milestone status: `hello` and `fib` (oracle-pinned), the
struct/array/string examples, the first10 enum/`Option`/`Result`
programs (oracle-pinned via `examples/first10` 02/09/01 and their
`.out` files), the integer-width/`for`/`defer` cases (pinned from
SPEC-0001 Numerics, GRAMMAR §4 and SEMANTICS SM-R3/SM-R4; traps
pin exit 101, `main` `Err` pins exit 1), and the
checked-arithmetic, bounds, bump-allocation and file-IO cases in
`tests/e2e.rs` compile and run with matching stdout/exit codes.
Multi-file compilation is pinned there too (two-file `pub` helper
program via library and CLI, private-rejection SV205 cases,
duplicate-declaration rejection, module-path mapping, shuffled-argv
determinism, ELF-strict on multi-file output).
String interpolation, `char`, and distinct `Bytes` are pinned in
`tests/e2e.rs`: interpolation/`char`-print cases against the O0
oracle (first10/05 adapted only by replacing the outside-subset
`push_str` method with `+`; oracle `char` is a 1-codepoint `str`,
so `char`/`str` mixing is a deliberate spec-text divergence), and
`Bytes` against GRAMMAR §2.3/text.md (the oracle has no `b"..."`).
The BUILTIN-IO argv surface is pinned in `tests/e2e.rs` against
§3.0/BIO-ARGV* (argc/argv[1] printing, `OutOfBounds` payloads for
too-large and negative indices, lazy `InvalidUtf8` for raw
non-UTF-8/truncated/surrogate argument bytes, `?` propagation
under `Result<Str, ArgvError>`, and a user-declared exact-shape
`enum ArgvError`); the oracle has no argv surface. Differential testing over
the F0 corpus (BS-G1), full checker-parity effect enforcement
beyond the narrowed charge table above, and any fixpoint
statement (BS-G3/G4) remain future work; this crate is still
**not** frozen F0 (see the checklist above).

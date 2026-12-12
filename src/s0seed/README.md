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
string values, integer widths `i8`–`u64`, `for` over arrays/ranges,
`defer`, file write/read intrinsics, and a bump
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

- Declarations: `fn name(p: T, ...) [-> T] [!{atoms}] { body }`,
  `struct Name { f: T, ... }` (named fields, at least one, no
  generics), and `enum Name { .Ctor[(T, ...)], .Ctor { f: T, ... },
  .Unit }` (leading-dot variants: tuple payloads, struct payloads,
  and unit variants; no generic user enums).
  Types `i8`/`i16`/`i32`/`i64`/`u8`/`u16`/`u32`/`u64` (no
  `i128`/`u128`/`isize`/`usize`), `Bool` (`bool` also accepted),
  `()`/unit (`Unit`
  also accepted as a type name; `()` literal expression),
  `str` (spelled `str` or `String` — one type in this subset),
  `Array[T]` / `Array[T, N]` (indexed square spelling per GRAMMAR
  §3.3 exception; `N` length is enforced for `let`-bound array
  literals), declared struct/enum names, and the builtin angle
  generics `Result<T, E>` / `Option<T>`. At most 6 parameters (SysV
  registers); recursion and forward references work. Effect atoms
  are parsed and checked against the BOOTSTRAP §3.1 list (`alloc
  panic sync log Suspend IoRead IoWrite FsRead FsWrite FsMetadata`)
  but **not enforced** (no checker yet): declaring `FsWrite` is
  permitted, omitting it does not stop `write_file`.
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
  `true`/`false`, string literals and `b"..."` byte-string literals
  (both produce `str` values here; escapes `\n \r \t \\ \" \0
  \u{...}`; **no interpolation holes** — `{` in a string is a
  literal character, a documented divergence from GRAMMAR §2.3),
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
  `_`, bindings, `i64`/`Bool`/`str`/`()` literals, `.Ctor` /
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
  or a `str` value (bytes + `\n`). Printing an `Array`/struct is
  a compile error.
- Intrinsics (value expressions; these names are reserved and may
  not be defined as `fn`s):

  | Intrinsic | Signature | Semantics (narrowed) |
  |---|---|---|
  | `len(x)` | `str`/`Array` → `i64` | Header length: byte count for `str` (TX-LEN), element count for `Array`. |
  | `bump_alloc(n)` | `i64` → `i64` (pointer) | 8-aligned bump allocation of `n` bytes from the arena below; never freed; traps 101 if `n < 0` or the arena is exhausted. |
  | `read_file(path)` | `str` → `str` | `openat(O_RDONLY)` + read loop into a fresh bump buffer; content capped at 65536 bytes; traps 101 on open/read/close error or oversize. |
  | `write_file(path, data)` | `str, str` → `i64` | `openat(O_WRONLY|O_CREAT|O_TRUNC, 0644)` + write-all + close; returns bytes written; traps 101 on any IO error. |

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
into a 256 KiB bump arena `mmap`ed at process entry
(`PROT_READ|PROT_WRITE`, `MAP_PRIVATE|MAP_ANONYMOUS`), except
string literals, which point into read-only data:

- `str`: `[+0]=byte_len, [+8..]=bytes, NUL after` (NUL not counted).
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
`close` (3) and `exit` (60) as needed. The ELF layout is unchanged
(single R+X `PT_LOAD` + `PT_GNU_STACK`, no sections/notes), so
`tools/elf_check.py --strict` still passes on emitted programs.

## Excluded (rejected fail-closed; future F0/F1 work)

Everything in BOOTSTRAP §3.3 plus, within §3.1, everything not
listed above, e.g.: `use`/`pub`/modules, multiple files,
`type` aliases, `const` declarations, comptime,
generic user structs/enums/fns (`enum E<T>`, `Wrap<i64>`
user types), traits/impls, closures,
`scope`/`spawn`/`select`/`chan`, references
(`&T`), tuples beyond `()`, integer widths `i128`/`u128` and
`isize`/`usize`, `char` literals, a distinct `Bytes` type, floats,
bitwise/shift
operators, string ordering comparisons, string interpolation
execution, method calls (`x.len()` — use `len(x)`), labelled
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
for non-zero rather than proven `Bool`, effects are
declared-but-unenforced, and `print` of a unit value is rejected
instead of typed.

## F0 coverage checklist (BOOTSTRAP §3.1 vs this seed)

| F0 area (§3.1) | Seed status |
|---|---|
| Lexical: comments, BOM, int literals, escapes | Implemented |
| Char literals; distinct byte-string/`Bytes` | Rejected / conflated to `str` |
| String interpolation execution | Rejected (literal `{` divergence, documented above) |
| `pub`/`use`/multi-file, `type` alias, `const`, comptime | Rejected |
| Non-generic `fn` | Implemented (no `mut`/receiver params, no `comptime`) |
| `struct` named fields | Implemented (no generics; aliasing records) |
| `enum` leading-dot variants | Implemented narrowed (tuple/struct/unit payloads; no generic user enums; variant names unique at each use site; `Ok`/`Err`/`Some`/`None` reserved for builtins) |
| Integer widths beyond `i64`; `char` | Widths `i8`–`u64` implemented narrowed (checked ops trap 101, checked conversions, canonical 8-byte slots; literal range errors are compile errors); `i128`/`u128`/`isize`/`usize`/`char` rejected |
| `Bool`, `Unit`, tuples beyond `()` | Bool/Unit implemented; tuples rejected |
| `str` borrowed view / owned `String`/`Bytes` | One narrowed `str` type (header buffer) |
| `&T`/`&mut T` references | Rejected |
| `Result`/`Ok`/`Err`/`?`/`fail` | Implemented narrowed (identity `From` only; `fail`/`?` rejected outside `Result`-returning fns; builtin `Option`/`Some`/`None` likewise) |
| `let` patterns beyond plain identifiers | Rejected for `let` (plain idents only); richer patterns exist inside `match` only |
| Assignment/compound, field/index assignment | Implemented |
| `if`/`else`, `while`, `return`, `break`, `continue` | Implemented |
| `for ... in`, `defer` | Implemented narrowed (`for` over arrays/ranges with explicit bounds, immutable loop var, `continue` steps; `defer` LIFO on structured exits only — traps do not unwind defers) |
| `;` SV201/SV202/SV203 | SV201 implemented; empty-`;` forms rejected as parse errors |
| Calls, field access, struct literals | Implemented |
| Index/slice with checked bounds (trap 101) | Implemented (incl. str scalar-boundary check; `..=` rejected) |
| List literals (u8 byte buffers) | Implemented for homogeneous slots; no distinct `Bytes` |
| `match` (alternatives/guards/@/fail arms) | Implemented narrowed (`.Ctor`/literal/bind/`_`/`@`/struct patterns, arm-level `\|` only, `when` guards, `fail` arms; **static exhaustiveness required**, guarded arms do not count) |
| Effects `!{...}` ⊆ declared | Parsed/validated, **not enforced** |
| Checked numerics, literal range errors, default `i64` | Implemented per width (`i8`–`u64`; literal/mixed-width errors are compile errors, runtime overflow/div0 traps 101) |
| Concurrency spellings rejected | Implemented (rejected as outside subset) |
| Runtime: bump allocation, UTF-8 len/slice, file+stdout, exit 0/1/101 | Implemented narrowed (256 KiB arena, 64 KiB read cap; exit 1 is `main -> Result` `Err`, 101 is trap; see above) |

## Layout

| File | Role |
|---|---|
| `src/lexer.rs` | tokens, literals, comments, escapes |
| `src/parser.rs` | recursive-descent parser + AST (subset grammar) |
| `src/asm.rs` | tiny x86-64 assembler (port of `tools/elf_emitter.Assembler`) |
| `src/elf.rs` | strict-profile ELF wrap + BS-E10 self-check of own output |
| `src/codegen.rs` | naive stack-machine codegen over `[rbp-slot]` locals + arena intrinsics |
| `src/lib.rs` | `compile_source(&str) -> Result<Vec<u8>, CompileError>` |
| `src/main.rs` | CLI `s0seed [INPUT.nova\|-] [-o OUTPUT]` (exit 0/2) |
| `examples/*.nova` | oracle fixtures (`hello`, `fib`) + `structs`/`arrays`/`strings` + `enum_match`/`option_match`/`result` (mirrors of first10 02/09/01) + `for_defer_widths` |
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
python3 ../../tools/elf_check.py --strict /tmp/fib
```

Milestone status: `hello` and `fib` (oracle-pinned), the
struct/array/string examples, the first10 enum/`Option`/`Result`
programs (oracle-pinned via `examples/first10` 02/09/01 and their
`.out` files), the integer-width/`for`/`defer` cases (pinned from
SPEC-0001 Numerics, GRAMMAR §4 and SEMANTICS SM-R3/SM-R4; traps
pin exit 101, `main` `Err` pins exit 1), and the
checked-arithmetic, bounds, bump-allocation and file-IO cases in
`tests/e2e.rs` compile and run with matching stdout/exit codes. Differential testing over
the F0 corpus (BS-G1), effect enforcement, and any fixpoint
statement (BS-G3/G4) remain future work; this crate is still
**not** frozen F0 (see the checklist above).

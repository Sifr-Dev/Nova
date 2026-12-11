# S0 seed (pre-freeze, narrowed subset)

Rust **std-only** seed compiler: Nova source in a deliberately small
subset → direct strict-profile x86-64 Linux ELF (no assembler/linker
stage; ELF layout and assembler encodings ported from
`tools/elf_emitter.py`, which itself satisfies
`tools/elf_check.py --strict`).

**Honest scope — this is not F0.** `spec/BOOTSTRAP.md` §3 defines the
frozen subset F0 (structs, enums, `match`, `Result`/`?`, strings,
collections surface, effects, comptime, …). This crate implements
only the narrowed core below, chosen so the milestone programs
(oracle `hello`/`fib`) compile and run identically. Everything else
is rejected fail-closed with an error naming the missing feature —
never silently miscompiled. Do not cite this crate as "S0 frozen",
a BS-G1/BS-G2 pass, or a fixpoint participant; freezing (BS-G2)
additionally requires the signed record, toolchain pin, DDC audit
and the full §3.1 surface (BS §6).

## Included (the whole language of this seed)

- Declarations: `fn name(p: T, ...) [-> T] [!{atoms}] { body }` only.
  Types `i64`, `Bool` (`bool` also accepted), `()`/unit return.
  At most 6 parameters (SysV registers); recursion and forward
  references work. Effect atoms are parsed and checked against the
  BOOTSTRAP §3.1 list (`alloc panic sync log Suspend IoRead IoWrite
  FsRead FsWrite FsMetadata`) but **not enforced** (no checker yet).
- Statements: `let [mut] x [: T] = e;`, `x = e;` and compound
  `+= -= *= /= %=`; `if`/`else` (statement, expression, `else if`);
  `while` with `break`/`continue`; `return [e];`; expression
  statements; bare blocks. `let` binds immutably by default:
  assigning to an immutable `let` is a compile error.
- Expressions: i64 literals (decimal/`0x`/`0o`/`0b`, `_` between
  digits, no suffixes; `-9223372036854775808` via unary minus),
  `true`/`false`, variables, calls to named functions,
  `+ - * / %` (signed, truncating), `== != < <= > >=`,
  short-circuit `&&`/`||`, unary `-`/`!`, parentheses, blocks.
  Left-to-right evaluation throughout (matching the oracle).
- `print(e);` as a statement only: `i64` (decimal + `\n` via a
  runtime itoa), `Bool` (`true`/`false` + `\n`, oracle Display),
  or a string literal (plain, `\n`-terminated; escapes
  `\n \r \t \\ \" \0 \u{...}`; **no interpolation holes** — `{` in a
  string is a literal character in this subset).
- Checked arithmetic (SPEC-0001 Numerics / BOOTSTRAP BS-O3):
  overflow, `x / 0`, `x % 0`, `i64::MIN / -1`, `-(i64::MIN)` trap to
  exit code **101** at runtime; never wrap. (Diverges on purpose
  from the Python general codegen, which checks nothing but `#DE`.)
- Lexical: `//` and non-nested `/* */` comments, BOM strip,
  identifiers ≤ 255 bytes. `;` termination per GRAMMAR §4 (SV201):
  simple statements require `;`, a final expression before `}` is
  the block tail.
- `fn main()` (no parameters) is the entry point; its return value
  becomes the process exit code (low 8 bits by OS convention).

## Excluded (rejected fail-closed; future F0/F1 work)

Everything in BOOTSTRAP §3.3 plus, within §3.1, everything not
listed above, e.g.: `use`/`pub`/modules, `struct`/`enum`/`type`/
`const`, generics, traits/impls, closures, `match`, `Result`/`Ok`/
`Err`/`?`/`fail`, `for ... in`, `scope`/`spawn`/`select`/`chan`,
`defer`, records/fields/indexing/slicing, tuples beyond `()`,
references, `str`/`String` values (string literals only as a
`print` argument), interpolation, floats, chars/bytes, comptime,
multiple files. Type checking is minimal (subset validation plus
the light inference documented in `src/codegen.rs`): conditions
are tested for non-zero rather than proven `Bool`, effects are
declared-but-unenforced, and `print` of a unit value is rejected
instead of typed.

## Layout

| File | Role |
|---|---|
| `src/lexer.rs` | tokens, literals, comments, escapes |
| `src/parser.rs` | recursive-descent parser + AST (subset grammar) |
| `src/asm.rs` | tiny x86-64 assembler (port of `tools/elf_emitter.Assembler`) |
| `src/elf.rs` | strict-profile ELF wrap + BS-E10 self-check of own output |
| `src/codegen.rs` | naive stack-machine codegen over `[rbp-slot]` locals |
| `src/lib.rs` | `compile_source(&str) -> Result<Vec<u8>, CompileError>` |
| `src/main.rs` | CLI `s0seed [INPUT.nova\|-] [-o OUTPUT]` (exit 0/2) |
| `examples/hello.nova`, `examples/fib.nova` | oracle fixtures (copied) |
| `tests/e2e.rs` | ELF-header, run-vs-oracle, trap-101, rejection tests |

## Build, test, run

```sh
cargo test                                        # in src/s0seed/
cargo run -- examples/hello.nova -o /tmp/hello    # prints "hello"
cargo run -- examples/fib.nova   -o /tmp/fib      # prints "55"
/tmp/fib                                          # 55, exit 0
python3 ../../tools/elf_check.py --strict /tmp/fib
```

Milestone status: `hello` and `fib` (plus the while/bool/checked-
arithmetic cases in `tests/e2e.rs`) compile and run with stdout and
exit code matching the O0 oracle. That is the **entire** claim.
Differential testing over the F0 corpus (BS-G1), the strict-profile
self-check beyond this emitter's fixed layout, and any fixpoint
statement (BS-G3/G4) remain future work.

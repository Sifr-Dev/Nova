# S1 — self-hosted compiler (plan; Stage 1 + Stage 2 + Stage 3 checker + Stage 5a codegen skeleton fragments, B3 driver built, no S2 yet)

**Status update 2026-12-12 (B3 driver):** `main.nova` is now a real
compiler driver (argv via `argv_len`/`argv_get`, `-o OUTPUT`,
sorted-deduped inputs, read → lex/parse/check/codegen → ELF file;
exits 0/1/2, IO traps 101 under the seed — see its header for the
exit map and the byte-encoding stopgap). Built by `build/bootstrap/s0`
it produces a 321,012 B strict-clean S1 binary that compiles the fib
snippet to a byte-identical 925 B ELF (runs `55`); it rejects its own
sources (1,024 B skeleton lexer arena first), so S2/S3 still do not
exist and no fixpoint is claimed — full evidence in
`docs/BOOTSTRAP-STATUS.md` §0. Everything below predates the driver
except where noted; "no S1 binary / no file-argv driver (B3)" claims
are superseded by this note.

**Status update 2026-12-12 (front-end widening, blockers 1–2):**
`lexer.nova`/`parser.nova` (and `buffer.nova`'s arena layer) now
accept S1's own source *forms*: packed growable arenas replace the
fixed 1,024 B / 128-token / 85-node literals (input-sized
`buf_packed` factories; explicit caps with errors 20/30 — see the
file headers and §3 probe note), int magnitudes to u64::MAX, and
the parser accepts top-level `use`/`pub`/`struct`/`enum`/`type`/
`const` declarations (arena records: names, field/variant records
in the shared record arena), struct literals, leading-dot ctors,
tuples, `match` (patterns/guards/`@`/`fail` arms), `?`, `for`,
`defer`, bitwise/shift operators, `&`/`&mut`/`*` unary and ref
types, dotted calls, and labelled arguments. Lexparse/check
drivers are unchanged (`0/91/0/46`, `0/103/101`); asm/codegen
drivers and the B3 fib ELF (925 B, sha256 `6ab5daa8…69d`) are
byte-identical; all binaries `elf_check.py --strict` clean under
both `src/s0seed/target/debug/s0seed` and `build/bootstrap/s0`.
The new `tests/selfparse_main.nova` probe (lex+parse only) parses
every top-level declaration of all eight `src/s1/*.nova` with
lexer/parser errors 0 (per-declaration chunks in separate
processes; seed 256 KiB bump arena bounds single-process
whole-file parses — `buffer.nova`/`elf.nova` also pass whole-file
in one process with identical counts; table in §3). The checker/
codegen are untouched and still reject these forms (observed:
checker 105 on a combined snippet, codegen 201 on a match-only
snippet) and the B3 driver's own combined-source cap is now
49,152 B, so S2/S3 still do not exist and no fixpoint is claimed.
Evidence and remaining blockers: `docs/BOOTSTRAP-STATUS.md` §0.

**Status update 2026-12-12 (checker widening, blocker 3a):**
`checker.nova` (now 62,493 B / 2,000 lines) registers the parser's
struct/enum/type/const/use declaration records (names, field and
variant record heads in the shared record arena; duplicate
type/const names are error 103 like fns), types struct literals
and field access (a struct/enum `aux` identity channel beside the
flat type codes; custom-annotated params with aux 0 fall back to
global field-name search), enum ctors (`.Ctor`, dotted
`Enum.Ctor(..)` — parser Call name spans cover the whole dotted
path, the checker resolves by last segment), `match` (bind/`@`/
literal/ctor alternatives, `when` guards must be Bool, basic
exhaustiveness: error 109 for Bool/Result/known-enum scrutinees
only, other scrutinees Unknown), `for` over ranges/Bytes/str,
`defer` (walked, Unit result, no type effect), `?`/`fail`,
bitwise/shift operators, `&`/`&mut`/`*` (reference 21; deref
Unknown since the parser discards ref payloads), Result/Option
annotations at flat-code level (payload types are discarded by
the parser), labelled args (already values-only), and the seed
intrinsics own sources call (`argv_len`/`argv_get`/`read_file`/
`write_file`/`bump_alloc`). New error codes: 109 non-exhaustive
match (basic cases), 110 unknown struct/enum/ctor or missing
field on a known custom type. Two narrow own-source exceptions
are documented in the checker header: Array-vs-i64 `if` branches
accept as Array (the seed reinterpret idiom in `buffer.nova` —
a frozen F0 checker must reject it), and Index-place assignments
are exempt from the immutability check (element stores through
params). Evidence: the new `tests/selfcheck_main.nova` probe
(lex+parse+`check_program_chunk`) checks every top-level
declaration chunk of all eight `src/s1/*.nova` (243,377 B total)
with lexer/parser/checker errors 0 — 312 chunks in separate
processes (asm 55, buffer 23, checker 66, codegen 38, elf 5,
lexer 36, main 12, parser 77; baseline with the old checker:
214 of 282 chunks failed, all first-error 102). Whole-file
selfcheck passes only for `elf.nova`; the other seven trap 101
on the seed arena in one process (read charge + input-sized
packed arenas + checker arenas — see probe note in §3).
Chunk mode (`tol`, only via `check_program_chunk`) relaxes
exactly the cross-chunk resolution the chunk cannot see
(101/102/110 become Unknown); strict `check_program` — the B3
driver's path — keeps them and gains the new checks. The new
`tests/checkwide_main.nova` driver pins 17 strict-mode snippet
verdicts (one case per process, same arena ceiling), including
109/110/102/105/103 negatives; expected sequence is in its
header and was observed exactly. Existing drivers are
unchanged: check `0/103/101`, lexparse `0/91/0/46` (binary
byte-identical), asm and codegen driver stdout byte-identical,
B3 fib ELF still 925 B sha256 `6ab5daa8…69d` and strict-clean
under both seed binaries. Rebuilt S1 is 244,529 B, sha256
`f646f302…713`, strict-clean; the canonical fixpoint tool still
reports FAIL (exit 1): the B3 driver's combined-source cap
rejects all eight files after three reads (85,935 cumulative
bytes printed) before lexing, and on a match snippet that fits
the cap the checker now passes and codegen rejects with 201 —
codegen widening is the next stage, S2/S3 still do not exist,
no fixpoint is claimed. Evidence: `docs/BOOTSTRAP-STATUS.md` §0.

**Status update 2026-12-12 (codegen widening, blocker 3b):**
`codegen.nova` (now 135,948 B / 3,858 lines) emits the forms the
checker accepts: struct decls via literals/field load+store
(incl. compound)/params/returns, enums (leading-dot, dotted,
unit ctors; tag+payload records `[tag][payloads]` zero-filled
to the enum max payload, seed-shaped), `match` (bind/`@`/int/
char/bool/str/ctor/tuple patterns, alternatives, guards),
Result/Option records with `?` (identity-From: the Err/None
record is returned as-is) and `fail`, Result-`main` (Ok payload
= exit code, Err = exit 1), `for` over ranges (`..`/`..=`),
arrays, Bytes and str (UTF-8 scalar decode), `defer` LIFO on
structured exits (block fallthrough, return, break/continue,
`?`, `fail`; bodies are internal subroutines; trap 101 does not
unwind), str values (static `[len][bytes][NUL]` layout, concat,
`==`/`!=`, `len`, index, slice, print), char (literal/compare/
print/str-iteration), Bytes basics (literal/`len`/index/slice/
for/`==`; no print/concat), arrays/tuples, bitwise `|`/`&`/`^`
and shifts (bad count traps 101), int-width conversions plus
param/return/let normalisation (8/16/32-bit canonical; i128/
u128 compute in 64 bits, documented), `&`/`&mut`/`*`, const
inits re-emitted per use, and intrinsics `len`/`argv_len`/
`argv_get`/`read_file`/`write_file`/`bump_alloc` (argv_get Err
payload is the index). >6 args use the SysV stack convention
(reversal of the stacked args into place). Allocation needs a
256 KiB mmap bump arena (RBX/R12), set up in the entry stub
only when the program allocates; the entry stub is emitted
into a separate Asm after the bodies and merged in front
(scan decides the temp-slot frame extension), so Stage-5a-only
programs are byte-identical: fib ELF still 925 B / sha256
`6ab5daa8…69d` via both drivers, codegen-driver and asm-test
stdout byte-identical, lexparse and check stdout/driver
binaries unchanged on their drivers (check binary changed
only by the checker slice-bound fix below; stdout identical).
One small checker fix rode along: slice bounds now require
int types (`ck_whint`; they were wrongly `ck_whcond`-checked
as Bool, rejecting every literal bound with 105) — checkwide's
17 pinned verdicts are unchanged. New probe
`tests/codegenwide_main.nova` (13 snippets, one per process,
same seed-arena reason) pins runtime behaviour: all 13 emit
strict-clean ELF and run exactly as documented in its header
(enum match 75/12, structs 3/7/8/34, Result exit 0/1, for/defer
orderings, bitwise, 8-arg calls 36/15, tuple/char/Bytes,
widths incl. multibyte str iteration, bad-shift trap 101) —
under BOTH seed binaries. Extra B3-driver spot checks
(defer-in-loop break, `fail`+defer, match alternatives/`@`/
guards, nested struct field assign, Option `?`, `&mut`/`*`)
also pass. Known residual gaps, honestly: interpolation holes
still die in the lexer (err 11; concat is the emitting form),
`.Some`/`.None` match patterns are checker-rejected 110 in
strict mode (codegen handles them; checker gap), parser
compound assign (`+=` on any place) is still err 8 upstream
(codegen implements it; plain assign used in tests), trap 101
skips defer unwinding, struct-payload ctors zero-fill (parser
drops payloads), and field access on aux-unknown bases uses
the checker's global field-name search. Self-compile: the
canonical fixpoint tool still FAILs exit 1 — S1 rebuilt by S0
(352,550 B, sha256 `3b100d34…669`, strict-clean), S2 rejected
by the driver's 49,152 B combined-source cap (cumulative
86,150 after three reads, as before); chunked B3 attempts
(single-file buffer+elf+stub concatenations of 8–29 KB) trap
101 inside the S1 process on the seed 256 KiB arena
(65,545 B/read charge + input-sized packed arenas), and
codegen's fixed buffers (16 KiB code, 512-entry label/fixup
tables, checker arena caps) are orders of magnitude below a
whole-TU self-compile. **No fixpoint claim:** S2/S3 still do
not exist; next blockers are seed-arena/driver-cap relief
and codegen/checker arena growth, not form acceptance.
Evidence: `docs/BOOTSTRAP-STATUS.md` §0.

**Status: plan + hello/Stage 1/Stage 2/Stage 3-checker/Stage 5a codegen skeleton fragments. There is no S1 compiler.**
`main.nova` in this directory began as the full extent of S1 code: the
hello program of the oracle/Python-codegen/pre-freeze seed
(`src/s0seed/examples/hello.nova`), plus the explicit `!{IoWrite}` the
checker requires for `print` (its absence is `MISSING_EFFECT`). It
compiles and checks under all four current references — narrowed seed,
oracle, Python codegen, Python checker — runs identically, and passes
the strict ELF profile (verified at creation; see §8).

Stage 1 (`buffer.nova`/`asm.nova`/`elf.nova`), a Stage 2 skeleton
(`lexer.nova` + `parser.nova` + `tests/lexparse_main.nova`, 2026-12-12),
and a Stage 3 checker skeleton (`checker.nova` +
`tests/check_main.nova`, 2026-12-12) now exist as multi-file
modules in the s0seed subset (migrated from the earlier
concatenation recipes on 2026-12-12; module map, `pub` rule and
build recipes in §3's build section): the Stage 2 driver lexes and parses
an embedded snippet (91 tokens incl. EOF, 46 AST nodes, both errors
0), and the Stage 3 driver lexes/parses/checks three embedded
snippets (valid → checker err 0, duplicate fn → 103, undefined name
→ 101; see `checker.nova` header for codes 101–108 and limits);
both emitted binaries pass `elf_check.py --strict` (Stage 3 driver
re-verified multi-file 2026-12-12, 250972 B). A Stage 5a codegen skeleton
(`codegen.nova` + `tests/codegen_main.nova`, 2026-12-12) now walks
the checker/parser arena and emits seed-shaped x86-64 (entry/trap
stubs, `[rbp-slot]` locals, checked i64 arithmetic trapping 101,
one shared print-int subroutine, string-literal `print` via data
appended after the code) into a 1024-byte `buf_big()` code arena;
`asm.nova` gained the Stage 5 encodings (cmp/test, imul/div, mem
load/store/lea, jmp/jcc/lea-label rel32, setcc, byte stores) and
`elf_wrap` now allocates its output from `buf_big()` too. The
driver lexes/parses/checks/codegens an embedded fib snippet to a
925 B ELF in-arena (checker/codegen/elf errs 0, `elf_validate` 0,
magic `127 69 76 70`), which passes `elf_check.py --strict` and
when run prints `fib:` / `55` / `true` / `1` / `5`, exit 0;
temporary one-snippet driver variants (not checked in as fixtures)
also verified div/mod, negative print, `&&`, break/continue, and
overflow/div-by-zero/`INT64_MIN/-1` traps exiting 101 after any
prior stdout. This is **not** a Stage 5 exit: str *values* (beyond
a direct `print` literal), other widths, >6 args, field/index/
slice/array/struct/enum/match/for/defer, and >35 asm labels/fixups
are diagnosed limits (codegen errs 201/205/208–212, see its
header), the emitted code must fit the 1024-slot buffers
(ELF ≤1024 B ⇒ code ≤848 B), and there is still no file/argv
driver (B3 — the test driver prints ELF bytes to stdout for the
harness to materialise). Compound assign (`+=` etc.) is handled
in `codegen.nova` but unreachable today: the parser skeleton
rejects those forms itself (err 8, verified), a pre-existing
parser gap. The parser now also retains fn
parameter records and flat type codes (let annotations, param and
return types) in its arena records so the checker can resolve
names — node counts are unchanged. This is **not** a Stage 2,
Stage 3, or Stage 5 exit and not an S1 binary: there is no
file/argv driver (B3), codegen covers only the 5a subset above,
the seven library modules compile multi-file under s0seed
(`pub`/`use` migration, 2026-12-12 — §3 build section: every
driver reproduces its pre-migration stdout exactly, lexparse
`0/91/0/46`, check `0/103/101`, asm-test and codegen-driver
stdout byte-identical, the materialised 925 B fib ELF
sha-identical, all strict-ELF clean, no s0seed multi-file limit
hit) (front-end widening 2026-12-12 supersedes the arena sizes
in the next clause: lexer/parser arenas are packed input-sized
`buf_packed` arenas with explicit overflow errors 20/30 — toks
7*src+4096 logical bytes, pool src+16, nodes src*10+4096,
record arena src/2+2048; checker/codegen arenas unchanged apart
from `buf_new`/`buf_big` growing to 4096/16384 packed bytes and,
since the checker widening, four further `buf_new` checker
arenas (structs/enums/consts/aliases) beside fns/locals),
and the lexer/parser/checker gaps are listed in their
file headers (interpolation holes, ASCII idents, >255-byte
idents rejected; let patterns/closures unsupported, types kept
as flat codes; checker has no effects/borrows and only basic
exhaustiveness, with several permissive Unknown-typed corners
documented in its header). Everything else
in this document is the staged plan for growing
it into `S1` per `spec/BOOTSTRAP.md` §5 — a compiler written in the Nova
F0 subset, compiled by S0, which then compiles itself:

```
S1_bin := S0(src(S1))        # BS-G3 build
S2_bin := S1_bin(src(S1))    # S1 compiles its own source
S3_bin := S2_bin(src(S1))    # confirmation generation
PASS iff SHA-256(S1_bin) == SHA-256(S2_bin) == SHA-256(S3_bin),
     each strict-ELF clean, syscall-audit clean, corpus-identical
     (BOOTSTRAP §5.3, BS-P4, BS-G4)
```

Normative sources (this plan restates no value divergently):
`spec/BOOTSTRAP.md` (stages, F0, gates BS-G0..G6, ELF BS-E, syscalls
BS-S, budgets BS-B, Thompson BS-T/M), `spec/GRAMMAR.md` (canonical
surface; wins over older slices), `spec/DIAGNOSTICS.md` (`NOVA-*`
registry), `spec/CONFORMANCE.md` (candidate protocol, manifest chain),
`spec/SPEC-0001.md` (decision log). Honesty rules that bind this work:

- **No frozen S0 exists.** `src/s0seed/` is a *pre-freeze, narrowed*
  crate (`src/s0seed/README.md:9-18`): not F0, not a BS-G1/BS-G2 pass,
  not a fixpoint participant. S1 work below is staged so each step is
  judgeable before the freeze, but no stage may be reported as a gate
  PASS until its gate's artifact exists (BOOTSTRAP §6 preamble).
- **Ports are rewrites, not copies.** "O0 code MUST NOT be copied into
  S0's trusted path or S1's source tree as compiler implementation;
  ports are rewrites judged by corpus verdicts, not by code identity"
  (BS-O5, `spec/BOOTSTRAP.md:140-144`). "Port `s0seed` module X first"
  below means *reimplement X's behaviour in idiomatic F0 Nova*, using
  the Rust/Python code and tests as the differential reference — never
  transliteration presented as a port.
- **S1 source stays in F0 forever** (BS §5.1): even after S1-the-compiler
  accepts full GRAMMAR v1 (F1), its own source must remain compilable
  by S0 from F0 alone, or the chain needs a second seed. Any source
  edit restarts BS-G3. The signed record lists every S1 source file
  with its SHA-256 (`spec/BOOTSTRAP.md:283-287`).
- **Snapshot note (2026-12-11):** the seed/checker/codegen tree is
  actively being widened in parallel (seed parser now *parses*
  struct/array/index/slice spellings ahead of emission; checker AST
  has struct/enum/match nodes its parser does not yet reach;
  `src/codegen/examples/{structs,enum_match,for_array}.nova` currently
  fail SV205 in oracle/checker/Python-codegen and parse only in the
  Rust CST parser). Capability claims below track *executed / checked /
  emitted* behaviour per the subset READMEs, not node definitions —
  re-verify every row at Stage 0 exit.
- Milestone labels must not overclaim (the s0seed README is the model):
  an **F0-fixpoint rehearsal** (S1==S2==S3 over the F0 subset) is *not*
  BS-G4 complete until F1 acceptance (§5 below, Stage 7) and the
  F0+F1 corpus pass. Call it "S1a" in reports until then.

## 1. What S1 needs, in one page

S1 is three things wearing one binary, and the plan keeps them separate
because they grow at different rates:

1. **A compiler process** (the S1 binary itself): reads argv + source
   files, lexes/parses/checks F0 (later F1) Nova, emits strict-profile
   ELF. Deterministic-by-design inputs only: sorted explicit file list,
   no filesystem enumeration order, no env/clock/randomness in artifacts
   (`spec/BOOTSTRAP.md:269-277`, BS-P7).
2. **A Nova-visible F0 library it is written in** (its own source):
   concrete — *not generic* — containers and text helpers. F0 has no
   generics, no traits/impls, no closures (§3.3), so there is no
   `Vec<T>` to lean on in S1's own source; `stdlib/*.nova` are
   `fail .Todo;` stubs whose generic forms are F1 surface
   (`stdlib/README.md:34-63`), unusable as F0 library code even where
   the stub body is legal syntax. S1 therefore carries its own
   monomorphic machinery (§3).
3. **A target runtime S1 emits into every program it compiles**:
   checked-arithmetic trap paths, buffer allocation (`String`/`Bytes`
   growth), UTF-8 validation/scalar iteration, `write`-loop helpers,
   exit paths — all inside the emitted ELF, effect-gated, BOOT/USER
   syscall tiers only (`spec/BOOTSTRAP.md:176-191,392-451`). Layers 2
   and 3 are both ultimately Nova-level code, but with different
   effect sets, different syscalls, and different trust: layer 3 is
   emitted *bytes* chosen by S1's codegen; it must never silently widen
   an output program's declared effects.

Around those three: a checker that emits registered `NOVA-*` primary
codes (`spec/DIAGNOSTICS.md:53-67`), self-check of every emitted ELF
before publishing anything (BS-E10), atomic publish (temp + rename,
BOOT `renameat`), and the gate evidence (BS-G3/G4/G6) assembled outside
the binary by the conformance runner and audit tooling.

## 2. The F0 target: what "S0 must accept" vs "S1 source may use"

BOOTSTRAP §3.1 (`spec/BOOTSTRAP.md:160-172`) + §3.2 (runtime,
`:174-191`) define F0. Two different consumers read that list, and
conflating them is the main planning trap:

- **Compiler-F0** = the input language S0 (frozen) accepts and
  S1-the-compiler must accept+check+emit. This is the *full* §3.1
  list. BS-G1 differentially runs the whole F0 corpus against frozen
  S0; BS-G2 additionally requires S0 to *reject* every §3.3 probe and
  every GRAMMAR §9 rejected form (`spec/BOOTSTRAP.md:341-342`).
- **Source-F0** = the subset S1's *own source* actually uses. It may
  be strictly narrower than Compiler-F0 for a long time (hello today
  uses `fn`/`print`/string-literal only). Widening Source-F0 is a
  choice made per stage below, never a prerequisite wholesale.

| F0 area (BOOT §3.1) | Compiler-F0 needs (S1 must emit) | Source-F0 needs (to write S1 itself) | S0 narrowed seed today |
|---|---|---|---|
| Lexical: comments, XID/NFC idents ≤255 B, Unicode 17 pin + BOM strip, int literals `0x/0o/0b`, `_` between digits, no suffixes; char/string/byte-string literals + escapes; interpolation holes *may be lexed, must be rejected if evaluated* | Lex all; execute char/str/byte literals; reject evaluated holes | Byte/string handling + escapes for file input | Comments/BOM/int/str only; no char/byte/float tokens, no holes (`src/s0seed/README.md:48-51`); `{` in a string is a *literal* — diverges from GRAMMAR (§5 B14) |
| Declarations: `pub` (module-boundary only), `use …;`, non-generic `fn` (+`comptime` only as const-folded pure calls), `struct` named fields, `enum` leading-dot variants, `type` alias, `const T = …;`; one module per CU + explicit `use` file list, no directory discovery | All of it, incl. pub-reach checking | Multiple files + `pub`/`use` disciplined like a real program | `fn`/`struct`/`enum` (+ struct decls parse in the widening tree); multi-file `pub`/`use` implemented narrowed (one sorted TU, file→dotted module by common-root-relative path, private cross-refs SV205 — `src/s0seed/README.md` multi-file section; all s1 library modules migrated to it 2026-12-12, §3 build section); `type`/`const`/… still rejected/outside-subset |
| Types: `i8..i128/u8..u128`, `Bool`, `Unit`, `char`, `str`, owned `String`/`Bytes` (minimal compiler-I/O slice), tuples, `&T`/`&mut T` (no lifetime syntax), `Result<T,E>`+`Ok/Err`+`?`+`fail`; **no fn types** | All widths checked; layout for every type | `i64`, `u8`, `Bool`, `str`/`Bytes` slices, `Result` for fallible helpers, structs for records | Emitted subset: `i64`/`Bool`/`()` only (`ty_kind` rejects the rest, `src/s0seed/src/codegen.rs:53-72`); `str`/`Array[…]` spellings parse in the widening parser (`src/s0seed/src/parser.rs:32-63`) with no emission yet |
| Statements: blocks/mandatory braces; `let`/`let mut` (+patterns); assign + compound; `if/else`, `while`, `for…in`, `return`, `break`, `continue`, `defer expr`/`defer {}` (unified LIFO drop+defer per scope); `;` = SV201/202/203 | All, incl. `for` and `defer` execution | `while`/`if`/`let mut` suffice early; `for` over ranges only if desugaring is pinned (B10) | `let`/assign/`if`/`while`/`return`/break/continue only; no `for`, no `defer` (`src/s0seed/README.md:60-62`) |
| Expressions: full §5 precedence for included ops; named-fn calls; field access; index/slice on compiler-owned byte/text buffers (checked, trap 101); `u8` list literals; struct literals; `match` (`.Ctor`, `\|`, `when`, `@`, `fail e` arms, exhaustiveness witness); no float patterns | All of it | Index/field/match once buffers exist; avoid `when`/`@` in own source unless needed | Emitted subset: int/Bool/str-literal/var/call/unary/binary/`if`/block. The widening seed parser now *parses* `Field`/`Index`/`Slice`/`ArrayLit`/`StructLit` (`src/s0seed/src/parser.rs:149-200`) but codegen emits none of them; no `match`/`?`/borrow/bitwise/shift/range anywhere in seed emission |
| Effects: trailing `!{…}`, closed atom set; F0 programs may declare only `alloc panic sync log Suspend IoRead IoWrite FsRead FsWrite FsMetadata`; inferred ⊆ declared | Enforce subsetting + charges; §9/E2001–E2003 diagnostics | Declare exactly what helpers charge; compiler process needs `IoRead/IoWrite/FsRead/FsWrite/FsMetadata/alloc/panic/log` | Atoms *parsed + whitelist-checked, not enforced* (`src/s0seed/src/codegen.rs:33-44,195-201`) |
| Numerics: checked everywhere (overflow/div0/bad-shift trap 101, never wrap); literal-range = compile error; default int `i64` | Per-width checked ops + range checks | `i64`-centric; `u8` byte ops via explicit ops | Checked **i64 only** — and better than the Python codegen here (see §4) |
| Concurrency: **none executed** — `scope/spawn/select/shield/chan` spellings must be *rejected* by S0 as outside F0 | Reject in F0 mode; execute only in F1 (Stage 7) | Never used | Rejected (in the outside-subset ident list) ✓ shape already correct |
| Comptime: const evaluation for `const` decls (+ cap-style const params in F1-bound sources), fuel 1M/depth 256/≤64 MiB; `reflect<T>` rejected in F0 runtime code | Const-fold `const` initialisers + pure `comptime fn` calls | Normal `const` decls only | No `const`/comptime at all |

§3.2 runtime surface both consumers depend on (`spec/BOOTSTRAP.md:176-191`):
explicit (bump/arena-style) buffer ownership with every allocation site
domain-classified (`UnknownHeap=0` audits bind S1+ builds, BS-G3);
UTF-8 validation + scalar iteration (`len` = bytes, slicing on scalar
boundaries — `spec/text.md` TX-CHAR/TX-OWN/TX-LEN/TX-SLICE); checked-int
trap helpers; file read/write and stdout/stderr via the
BOOT syscall tier; exits 0 / 101 (trap) / 1 (compiler rejection, `BS-*`
on stderr — driver-level, distinct from trap 101). No FFI, no threads,
no sockets, no process spawn inside F0 programs.

Outside F0 — deferred to F1/S1-compiler surface, must be *parsed and
diagnosed, never silently accepted or miscompiled* (§3.3,
`spec/BOOTSTRAP.md:193-213`): generics+bounds+projections, traits/impls,
associated types, closures/trailing closures, `dyn`/`Erased`, indexed
generality beyond F0 buffers (`Array[T,N]` etc.), float arithmetic
(F0 lexes float literals only to diagnose them), full stdlib, Model B
execution, timers, actors/`par_*`, interpolation execution.

## 3. S1's own source architecture (proposed; files created per stage)

```
src/s1/
  README.md        this plan (signed-record member once S1 exists)
  main.nova        driver: argv, file list, stage pipeline, exit codes   [hello today;
                   standalone single file, no library deps -- see build section]
  buffer.nova      concrete byte buffer + arena record helpers           [Stage 1; module buffer, no deps]
  asm.nova         x86-64 emitter over Buffer (labels/fixups)            [Stage 1; module asm, use buffer]
  elf.nova         strict-profile wrap + self-check (BS-E10)             [Stage 1; module elf, use buffer]
  lexer.nova       bytes -> tokens + LEX diagnostics                     [Stage 2 skeleton; module lexer, use buffer]
  parser.nova      tokens -> arena AST + SV/PARSE diagnostics            [Stage 2/3 skeleton; module parser, use buffer+lexer]
  checker.nova     name resolution + simple types (skeleton)        [Stage 3 skeleton; module checker, use buffer+parser;
                   full types/effects/borrows Stage 4]
  codegen.nova     AST -> asm bytes; target-runtime emission             [Stage 5a skeleton; module codegen,
                   use buffer+lexer+parser+checker+asm]
  diag.nova        diagnostic record + rendering (stderr, BS-*/NOVA-*)   [Stage 2+]
  tests/           driver mains (modules tests.asm_test_main /
                   tests.lexparse_main / tests.check_main /
                   tests.checkwide_main / tests.codegen_main /
                    tests.codegenwide_main /
                   tests.selfparse_main / tests.selfcheck_main), each compiled multi-file
                   with its library subset; harness spec §7       [per stage]
```

Design decisions baked into this layout, each forced by §2's right column:

- **Free functions, no methods.** Impl/trait declarations are F1 (§3.3),
  so S1's own code cannot write `buf.push(x)` as a user method even
  though `spec/text.md` TX-OWN describes `Bytes.push(u8)` as a builtin
  type operation. Internal APIs are `fn buf_push(b: &mut Buffer, x: u8)
  !{alloc} -> …`-shaped free functions over concrete structs. (Builtin
  type operations `len(...)`, indexing, `chars(...)` are compiler-known
  surface, not impls — Stage 0 must pin exactly which spellings frozen
  S0 treats as builtins; see B3/B4.)
- **One concrete byte-arena container, records by offset.** With no
  generic `Vec<T>`, no closures, and enum/struct payloads still frozen
  only at S0-freeze time, dynamic sequences (tokens, AST nodes, fn
  tables, fixups) are stored as typed records serialised into a single
  growable `Buffer` (`Bytes` + len/cap), addressed by `i64` offsets with
  checked get/set helpers (`put_i64_at`, `get_u8_at`, …). This is
  deterministic (linear scans, sorted insertion where order matters —
  never hash-iteration, BS §4.3), drop-trivial (one owned buffer per
  arena; no per-node move/drop choreography), and expressible in F0
  today. Recursive enum-tree ASTs are the alternative; they make
  `?`/`defer`/move semantics load-bearing in S1's own source before
  those semantics are frozen — arena-first avoids that dependency.
  The AST *node kind* set still mirrors `src/checker/ast_nodes.py` /
  `src/s0seed/src/parser.rs:99-155` so differential dumps compare.
- **`str` values are views into a source `Bytes` arena** (ptr+len is
  the compiler's own encoding problem to solve in F0 records: offset+
  byte-len pairs, slices never copied — TX-SLICE). Identifiers compare
  by byte equality unless/until real NFC identity lands (B18).
- **No `Option`, no combinators in own source**: absence is `i64 = -1`
  sentinels / `Bool` flags in records; iteration is `while` + index.
  `Result<_, _>` *is* used for fallible helpers once S0-frozen supports
  it (Stage 4/5), because `?`/`fail` are F0 and diagnostics must flow.
- **Text output is byte writes, not interpolation**: S1's own
  diagnostics/reporting avoid interpolation holes (F1 execution) and
  use explicit `Bytes` assembly + a write-loop helper (B3).

### Build recipes (multi-file, migrated 2026-12-12)

The seven library modules compile as a multi-file set under
`s0seed` — the earlier `cat`-concatenation recipes are retired
(no driver remains concat-only). `s0seed` is the pre-freeze seed
binary (`cargo build` in `src/s0seed/` →
`src/s0seed/target/debug/s0seed`; listing order on the command
line never affects the artifact — inputs are sorted by module
before use, verified shuffled). Modules are file paths relative
to the common root of the inputs, so compiling from `src/s1/`
with `tests/` drivers gives modules `buffer`, `asm`, `elf`,
`lexer`, `parser`, `checker`, `codegen` and
`tests.<asm_test_main|lexparse_main|check_main|codegen_main>`.
`s0seed` requires exactly one `fn main`, so a driver file is
always part of the set (the library alone does not link);
`main.nova` is the B3 driver (since 2026-12-12; formerly the
standalone hello file): it is compiled with the full seven-module
library set as `src(S1)` (canonical fixpoint source list, §0 status
note above), and the `tests/` drivers are never compiled together
with it or each other (duplicate `main`/`print_bytes`).

`pub` rule (mechanical, per module): an item is `pub` iff it is
referenced from another module in a current build set above
(library modules or drivers); everything else stays
module-private (s0seed rejects private cross-module references
SV205-style). Concretely: `buffer` exports `Buffer`, all `buf_*`
helpers and `byte_mod` (used by `asm` for byte normalisation;
only `shr8_floor` is private); `asm` exports `Asm`, `name_hash`
and the emitter fns used by `codegen`/drivers (encoding helpers
such as `asm_alu2_r64_r64`, `asm_mem`, `rex_*`, `modrm_*` stay
private); `elf` exports `elf_wrap_checked`/`elf_validate`
(`elf_wrap`/`elf_base` private behind them); `lexer` exports
`Lexed`, `arena_new`/`arena_in`, `tok_*` and `lex_text`
(`TokTag`/`EscOut`/`lex_bytes` and `lx_*` private — token tags
travel as numeric ordinals, the enums document them);
`parser` exports `Parser`, `node_*`/`param_*` accessors
(except the parser-internal `node_u32`/`node_span_e`/
`param_total`), `ty_code_of`, `ast_count`, `parse_lexed`
(`AstTag`, `ps_new`/`parse_program` behind `parse_lexed`, and
`ps_*`/`parse_*` private); `checker` exports `Checked`,
`check_program`, `check_program_chunk` (the per-declaration
chunk-mode entry the selfcheck probe uses) and the helpers
codegen reuses over `Checked`
(`ck_idx`, `ck_buf_trunc`, `ck_name_eq`, `ck_word_eq`,
`ck_suffix_start` — exported rather than duplicated in
codegen); `codegen` exports `Codegen` and `cg_compile`.
Each file's `use` lines name exactly its cross-module
dependencies (see the §3 tree); a `use` of a module not in the
input set is an error, so recipes must list the full subset.

Recipes (run from `src/s1/`; `s0seed` = the binary above):

```sh
s0seed buffer.nova asm.nova elf.nova tests/asm_test_main.nova -o /tmp/s1_test && /tmp/s1_test
s0seed buffer.nova lexer.nova parser.nova tests/lexparse_main.nova -o /tmp/s1stage2 && /tmp/s1stage2   # 0 91 0 46
s0seed buffer.nova lexer.nova parser.nova checker.nova tests/check_main.nova -o /tmp/s1stage3 && /tmp/s1stage3  # 0 103 101
s0seed buffer.nova lexer.nova parser.nova checker.nova codegen.nova asm.nova elf.nova tests/codegen_main.nova -o /tmp/s1stage5 && /tmp/s1stage5
s0seed buffer.nova lexer.nova parser.nova checker.nova codegen.nova asm.nova elf.nova main.nova -o /tmp/s1 && /tmp/s1 -o /tmp/fibelf fib.nova   # B3 driver (2026-12-12): exits 0, /tmp/fibelf strict-clean, chmod +x to run
s0seed buffer.nova lexer.nova parser.nova tests/selfparse_main.nova -o /tmp/s1selfparse && /tmp/s1selfparse elf.nova   # front-end probe (2026-12-12): path / 0 / 1206 / 0 / 732
s0seed buffer.nova lexer.nova parser.nova checker.nova tests/selfcheck_main.nova -o /tmp/s1selfcheck && /tmp/s1selfcheck elf.nova   # checker probe: path / 0 / 0 / 0 / 0 for elf.nova whole-file
s0seed buffer.nova lexer.nova parser.nova checker.nova tests/checkwide_main.nova -o /tmp/s1checkwide && for i in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17; do /tmp/s1checkwide $i; done   # 0 0 0 109 109 0 0 0 0 0 110 110 110 109 102 105 103
s0seed buffer.nova lexer.nova parser.nova checker.nova codegen.nova asm.nova elf.nova tests/codegenwide_main.nova -o /tmp/s1cgwide && for i in 1 2 3 4 5 6 7 8 9 10 11 12 13; do /tmp/s1cgwide $i; done   # 13 snippets: errs 0/0, strict ELF, exact runtime output (header)
```

**Front-end probe (2026-12-12, widening evidence).** The probe
driver lexes+parses argv files (no checker/codegen). One process
= one or more whole files under the seed's never-freed 256 KiB
bump arena (`read_file` alone charges 65,545 B/read, plus packed
src/toks/pool/nodes/record arenas sized from the input), so a
single-process whole-file run passes today only for
`buffer.nova` (1395 tokens / 666 nodes) and `elf.nova`
(1206 / 732); the other six files trap 101 on arena exhaustion
mid-parse (not a lexer/parser error). The all-files probe
therefore splits each file at top-level declaration boundaries
(comment/string/brace-aware) and runs the probe once per
declaration chunk in a separate process, aggregating
tokens = Σchunk − (chunks−1) [extra EOFs] and
nodes = Σchunk − (chunks−1) [extra Program nodes] (formula
cross-checked against the two whole-file passes above, which
match exactly). Every chunk of every file: lexer err 0,
parser err 0. Aggregated counts (2026-12-12, both seed
binaries): asm 3578 tok / 1589 nodes (55 chunks), buffer
1395 / 666 (23), checker 5814 / 3158 (36), codegen 8680 / 4531
(38), elf 1206 / 732 (5), lexer 5411 / 2983 (36), main
1741 / 943 (12), parser 16533 / 8952 (77); total 207,950 B
source. A hand-written snippet exercising use/const/type/
struct/enum decls, match+patterns+guard+`@`+`fail`, struct
literals, leading-dot ctors, tuples, `for`/`defer`, `?`,
bitwise/shift, and `&mut`/`*` also parses err 0 (388 tokens /
141 nodes) through the same driver; through the B3 driver it
is rejected by the checker (105) and a match-only snippet by
codegen (201) — checker/codegen widening is the next stage.

**Checker probe (2026-12-12, blocker 3a evidence).** The
selfcheck driver lexes+parses+checks argv files with
`check_program_chunk` (chunk mode, checker.nova header: only
cross-chunk resolution — 101 undefined var, 102 undefined call,
110 unknown struct/enum/ctor/missing field — is relaxed to
Unknown; everything chunk-local is checked normally, and
strict `check_program` keeps all of it). Same chunking as the
front-end probe (per-declaration chunks, separate processes;
the checker's own arenas — six `buf_new` buffers per check —
plus the read charge and the input-sized packed lex/parse
arenas put the single-process ceiling at roughly 6–7 KB of
source, which is also why `checker.nova`'s header is kept short
like `parser.nova`'s): every chunk of every file checks err 0
— 312 chunks total (asm 55, buffer 23, checker 66, codegen 38,
elf 5, lexer 36, main 12, parser 77), 243,377 B of source.
Baseline (pre-widening checker, same probe in strict mode):
214 of 282 chunks failed, every one first-error 102 (the next
layers — 105s on the seed reinterpret idiom and on `str +
index-result`, 106 on indexed stores through params — surfaced
only after unknown-call tolerance, and are the widened rules
documented in the checker header). Whole-file selfcheck in one
process: `elf.nova` (5,792 B) passes err 0; the other seven
files trap 101 on arena exhaustion mid-lex/parse/check — an
arena trap, not a checker error. A single-process combined
strict check of all eight files remains impossible under the
seed runtime (eight 65,545 B read charges alone exceed the
256 KiB arena, before any packed arenas); the B3 driver
therefore still rejects the combined set at its 49,152 B cap
(exit 1 after three reads, cumulative 85,935 printed) and
chunk-mode acceptance must not be read as combined-TU proof.
Strict-mode behaviour on the new forms is pinned separately by
`tests/checkwide_main.nova` (17 snippets, one per process for
the same arena reason; codes `0 0 0 109 109 0 0 0 0 0 110 110
110 109 102 105 103` — observed exactly, including preserved
102 for unknown calls and 105 for bitwise-on-Bool). Through
the rebuilt B3 driver (244,529 B, sha256 `f646f302…713`,
strict-clean under both seed binaries, byte-identical to each
other): the canonical fib snippet still yields the 925 B ELF
sha256 `6ab5daa8…69d` (strict-clean, runs `fib:`/`55`/`true`/
`1`/`5`); a match snippet passes the checker and is rejected
by codegen (201, as expected — codegen widening is next); an
unknown-struct snippet is rejected by the checker (110).
Driver outputs unchanged: lexparse `0/91/0/46` (binary
byte-identical sha256 `585bcd0e…08b5`), check `0/103/101`,
asm-test and codegen-driver stdout byte-identical (codegen
stdout sha256 `a0f9b3ff…`), asm-test binary byte-identical.
Updated selfparse aggregation for the grown `checker.nova`
(66 chunks): checker 13215 tok / 7105 nodes (was 5814/3158 at
36 chunks); all other files' counts unchanged; totals
51,759 tokens / 27,501 nodes over 243,377 B.

The codegen recipe's driver set is the full seven-module library set.
Verified 2026-12-12 against the pre-migration concatenation
baselines run the same day: lexparse stdout `0/91/0/46`, check
stdout `0/103/101`, asm-test stdout byte-identical, codegen
driver stdout byte-identical, and its materialised 925 B fib
ELF byte-identical (sha256 `6ab5daa8…69d`; runs
`fib:`/`55`/`true`/`1`/`5`, exit 0); driver binaries are
221530 B (lexparse), 250972 B (check), 307385 B (codegen) and
pass `elf_check.py --strict`. Driver artifact bytes differ
from the old concatenation builds (module-sorted fn order) —
behaviour does not. **No s0seed multi-file limit was hit.**
Known narrowed-seed properties the migration relies on (and
that Stage 0 must not silently assume away): one merged
namespace (a duplicate declaration anywhere is an error),
forward/cross-file mutual references are legal, struct fields
of a `pub` struct are reachable cross-module (visibility is
checked on the type/ctor/call names, not per-field), and
`use a.b;` without alias also imports that module's `pub`
items bare — the `pub` sets above are pairwise disjoint, so
no import collisions arise.

## 4. Which s0seed modules port first, and why

`s0seed` today: six Rust modules + host CLI
(`src/s0seed/src/lib.rs:51` pipeline `lex -> parse -> codegen`; exact
line counts move as the widening lands — do not cite them).
Port order follows *dependency of the emitted artifact*, not
file size: the ELF/asm layer freezes the byte format everything else
must match; the lexer/parser/checker/codegen then grow on top of it.
The Python codegen/oracle/checker and the two Rust O0 crates are
*differential references* at every step (§7), not port sources —
BS-O5 applies to them equally. At `-O0` the seed and the Python
general codegen now agree with the oracle on checked `i64` arithmetic
(trap 101, never wrap — `src/codegen/compiler.py:39-41`,
`src/s0seed/src/codegen.rs:9-17`) and `Bool` print (`true`/`false`);
the remaining divergence is Python `-O1` constant folding, which
wraps literal arithmetic (`src/codegen/folding.py:12-15`) — do not
import that semantics (§5 B23). (The seed README's older "diverges
from Python codegen" note predates the Python checked-arithmetic fix.)

| # | Module (today) | Port as | Why this order | First differential proof |
|---|---|---|---|---|
| 1 | `elf.rs` (`wrap`/`validate_strict`/`emit_code_checked`, `src/s0seed/src/elf.rs:40,111,170`) | `elf.nova` | Smallest trusted surface; BS-E10 self-check duty (`spec/BOOTSTRAP.md:370`) and the fixed-layout format must be byte-identical before anything emits through it. Stage 1a replicates the current single R+X `PT_LOAD` + `PT_GNU_STACK` layout exactly; the multi-load/RW+BSS generalisation (B17) is Stage 1b, gated by `tools/elf_check.py --strict`, not by the seed's fixed-layout validator. | Same code blob ⇒ same bytes as seed `emit_code_checked` (sha256); `elf_check.py --strict` PASS; corrupted-byte probes rejected by self-check (seed tests, `src/s0seed/src/elf.rs:180-197`) |
| 2 | `asm.rs` (`Assembler`, `src/s0seed/src/asm.rs:61-440`) | `asm.nova` over `buffer.nova` | Pure byte emission — no Nova type system needed beyond the buffer. Everything downstream (codegen, runtime templates) is written against this. Opcode inventory must be audited and *extended deliberately* (B12): today there are no register-count shifts (`shl/shr/sar` by `CL`), no `and/or/xor` reg-reg beyond `xor`, no sub-64-bit loads/stores beyond `movzx_r64_r32`/`movzx_r64_load_byte`/`store_byte`, no SSE at all — each addition is a fixture, not an accident. | Byte-vector parity vs `tools/elf_emitter.py Assembler` (the seed's provenance) + seed unit vectors (`answer_42_encodings`, `src/s0seed/src/asm.rs:452-480`); label/fixup error cases |
| 3 | `lexer.rs` (`src/s0seed/src/lexer.rs:17-54,347`) | `lexer.nova` (Stage 2) | First module that must consume *real bytes* (file/stdin), so it forces the driver+builtin-I/O question (B3) to be answered. Behavioural reference is the Rust `nova-lexer` crate (lossless, full §2 token set, `src/lexer/README.md:51-95`), with the seed lexer as the narrowed-subset oracle; S1 lexer is an owned-token rewrite, *not* a lossless-trivia CST carrier (trivia retention is formatter surface, F1). | Token-stream parity vs `nova-lexer` over the repo `.nova` sweep + conformance corpus; LEX-code mapping table (B19) |
| 4 | `parser.rs` (`src/s0seed/src/parser.rs:32-206,710`) | `parser.nova` (Stage 3) | Largest surface growth: seed AST knows 5 type forms, 13 binops, name-only lets/calls (field/index/slice/list/struct-lit now parse; nothing emits them). Reference for *surface* is the Rust CST parser (`src/parser/README.md:8-44`, already covers traits/impls/mod/match/projections — parser-only, useful as an acceptance oracle); reference for *typed AST shape* is `src/checker/{ast_nodes,parser}.py` (keeps types/effects/`?`/borrows the seed throws away beyond `Ty::Other(String)`). | Parse verdict + SV-code parity vs `nova-parser` and checker parser on legal/illegal corpora; canonical AST-dump comparison (§7) |
| 5 | `codegen.rs` (`validate_program`/`compile_program`, `src/s0seed/src/codegen.rs:141,778`; light `infer` at `:629`, single-syscall `gen_write_payload` at `:715`) | `codegen.nova` (Stage 5, in slices 5a–5e) | Last, because it needs every layout/ABI decision frozen (B5–B9, B11, B16, B17). Its current shape — `[rbp-slot]` locals, RAX/RCX stack machine, ≤6 SysV reg args, frame-scratch itoa, immediate trap-101 stub — is the correct *starting* shape for 5a and explicitly wrong/temporary for defer-traps (B9), >6 args, multi-slot values, and writable buffers. | Seed e2e suite ported 1:1 first (hello/fib/while/bool/short-circuit/trap-101/return-code cases in `src/s0seed/tests/e2e.rs`), then corpus differentials (§7) |
| — | `lib.rs`/`main.rs` (55/115 l.; `compile_source(&str)`, host stdio CLI, exit 2) | *Not ported* — replaced by the Stage-2 driver design | A Rust `&str` pipeline and host-libc CLI have no Nova counterpart; their *behaviour contract* (single input or stdin, `-o`, no publish on error) is input to the Q3 exit-code reconciliation, nothing more. | — |
| ref | `checker.py`, `oracle/` (interpreter + stdlib helpers), `codegen/compiler.py`, `mir/{ir,lower,verify,optimizer}.py`, Rust `lexer`/`parser` crates | Differential oracles + design input only (BS-O5) | The checker is the only component that *keeps* types/effects/borrows (`src/checker/README.md:114-123` layout note); the oracle is the only executable semantics for its subset incl. Model B + defer (`src/oracle/README.md:41-56,74-88`); Python codegen is a second emitter for i64 programs. MIR is deferred: `lower.py` raises on tuples/borrows/deref/field/method/spawn and `optimizer.py` rewrites nothing (`src/mir/README.md:14-21`), so an S1 MIR buys nothing before direct codegen works (§6 Stage 5 note). | §7 matrix |

## 5. Missing-feature blockers (BOOTSTRAP F0 vs current state)

Severity: **P0** = blocks even Stage 1/2; **P1** = blocks the stage named;
**F1** = blocks only the full-GRAMMAR claim (Stage 7), must meanwhile be
*diagnosed-not-miscompiled*. "Current" = seed / oracle / checker /
Python codegen / Rust O0 crates, per their READMEs.

| ID | Blocker (anchor) | Current gap | Blocks | Resolution path |
|---|---|---|---|---|
| B1 | Gate0 signing + freeze DLOGs (BS-G0/G2; `spec/BOOTSTRAP.md:340-342,550-574`): manifest is **unsigned** (`signed FAIL` — `README.md:407-412`); S0 language/toolchain pin, PERF ceilings, F0 boundary ratification all still open DLOG proposals | Gate0 cannot PASS; no artifact may be called frozen | P0 for any PASS claim; Stage 0 exit | Provision `NOVA_CONFORMANCE_KEY`, sign head; DLOG: Rust-as-S0-language + pin, F0 boundary incl. B3/B14 shapes. Rehearsals may proceed labelled as such |
| B2 | Multi-file modules: `pub`/`use`, per-file module mapping, pub-reach, explicit sorted file list (BOOT §3.1 decls; §4.3) | Seed (widened): multi-file `pub`/`use` implemented narrowed — explicit sorted file list = one TU, module = common-root-relative dotted path, merged namespace, cross-file forward/mutual refs legal, non-`pub` cross-module refs rejected SV205 (s1's seven library modules + all test drivers migrated and verified 2026-12-12, §3 build section). Checker/oracle (Python): still no modules. Rust parser: parses `mod`/`use` syntax only. Still open: pub-reach *re-export* semantics, cycle errors beyond duplicate-decl, and the S1 driver's own argv file-list handling | P1 Stage 3+ dossier closed for the seed subset; remains open Stage 6+ (S1-as-compiler multi-file input, B3) | Stage-0 design: file→module mapping + resolution order + cycle/pub errors (Q2), now with the seed's narrowed rules as the rehearsal reference; S1 driver takes the explicit list on argv (sorted before use) |
| B3 | **Builtin I/O surface does not exist as a spec**: argv access, stdin/file read into `Bytes`, stderr write, stdout write-loop, temp+rename atomic publish, executable-bit creation (BOOT §3.2 names the syscall tier; no Nova-visible signatures anywhere in tree — grep: only host Rust/Python IO) | Seed/oracle/checker/codegen CLIs are host-language; emitted programs have `print` (stdout, single `write`, unchecked return — `src/s0seed/src/codegen.rs:715-723,773-776`) and `exit` only. BOOT tier has **no `chmod`** (§8.1) — mode must come from `openat` creation | **P0 Stage 2** (a compiler that cannot read its input cannot start) — but Stage 1 (asm/elf over in-memory buffers) does not need it | Stage-0 freeze of names/signatures/effects/exits (Q1): e.g. argv slice access, `read_all`/`write_all` builtins over `Bytes`, `eprint`→stderr, `print` kept for target compatibility. Until frozen S0 emits that runtime, Stage-2 code cannot be compiled by anything — sequence Stage 0 accordingly |
| B4 | `Bytes`/`String`/`str`/`char`/`[u8]` operations: `push`, `b[i]=v`, `len` (bytes), slicing on scalar boundaries (trap), `chars()` iteration, UTF-8 validate/encode, `to_owned`/`from_utf8`/`bytes_of` (TX-OWN/LEN/SLICE/CONV, `spec/text.md:24-88`) | Seed emission: string *literals* as `print` args only (`str`/`Array` spellings parse in the widening parser, nothing emits). Oracle: `str+str` concat only; `src/oracle/stdlib.py` text helpers are Python-side, not language ops. Checker: `str` type tag, no ops/places | P1 Stages 1 (buffer growth), 5c | Frozen-S0 runtime implements builtin type ops; S1 codegen emits checked helpers. Grow-by-`brk`/`mmap` (BOOT tier 9/12) with domain-classified alloc sites |
| B5 | Composite layouts: struct field offsets/alignment, enum tag+payload, tuple slots, multi-slot ABI for params/returns/fields/`Result` | Nothing anywhere lays out a struct/enum/tuple; seed/codegen/oracle values are single-word `i64`/`Bool`/str | P1 Stage 4 (checker types) / 5b (emission) | Freeze one layout scheme in Stage 0 (Q4): sizes/alignments, tag placement, return convention (RAX+… vs sret slot — consumer-sealed per SC-R4), field-place addressing. Checker and codegen consume the same table |
| B6 | `match` execution + exhaustiveness: leading-dot ctors, `\|` alternatives, `when` guards (evaluation order), `@` binds, `fail e` arms, witness errors (GRAMMAR §5.1) | Rust parser parses it; **no executor/checker/codegen implements it** (oracle/checker/codegen non-goals list `match` explicitly) | P1 Stages 4/5b | Checker: exhaustiveness over enum/Bool/tuple shapes with witness diagnostic. Codegen: ordered chain of tag/literal tests; guards after pattern binds, left-to-right. New fixtures required — no oracle to diff against, so goldens are hand-pinned per §7 |
| B7 | `Result<T,E>` machinery: `Ok/Err` layout, `?` early-exit edge, `fail e;`, must-use (NOVA-ERROR001..007), *direct-only* `From<E1> for E2` (no transitive closure) | Checker implements `?`/`fail` with equality-as-`From` (`src/checker/README.md:59-63`); oracle does **not execute** any of it; seed/codegen reject | P1 Stages 4/5b | Layout from B5; `?` lowers to test+seal+unwind (B9 interaction); `From` resolution is F1 (traits) — F0: identity only, mismatch = diagnostic. Fixtures pin code+exit for each form |
| B8 | References/places: `&T`/`&mut T`, `*r` deref/assign, field & index places, borrow regions, moves | Checker borrows are lexical-to-block-end over-approximations over `x`/`*r` places only (`src/checker/README.md:84-100,125-131`); oracle traps immutable-assign at runtime; codegen has no refs | P1 Stages 4/5d | Checker places grammar: var/deref/field/index chains; region inference stays invisible. S1 source uses `&mut` params heavily (buffer API) — frozen S0 must have this before Stage 1 buffer code compiles for real (Stage-1 rehearsal may use the narrowed subset's `let mut` locals only) |
| B9 | `defer` + unified LIFO drop/defer stack incl. **trap unwinding** (SC-P2/P6, SC-U1/U2/U3: defers run on trap, double-trap aborts immediately, exit 101 only after unwind — `spec/scope-cleanup.md:298-338`) and seal-before-cleanup for `return`/`fail`/`?` values (SC-R1..R5) | Oracle implements per-frame LIFO defer incl. trap conversion (`src/oracle/README.md:85-88`) — the only reference. Seed/Python codegen: **no defer; trap stub exits immediately** — observationally wrong once any defer/drop is observable | P1 Stage 5e (Result `?` in 5b must be limited to defer-free programs until then) | Codegen: per-frame cleanup entry chains + structured trap unwind (not a bare exit stub); checker: captured-place conflicts E-SCOPE-002… (registry mapping Q6). Probe fixtures: defer order on fallthrough/return/`?`/trap/double-trap, loop-iteration frames (SC-LP1..6) |
| B10 | `for…in` + ranges `..`/`..=`: iterable set, per-iteration frame/place semantics (SC-LP2) | **No implementation anywhere executes `for`** (absent from oracle/checker/seed/codegen ASTs); grammar defines syntax only | P1 Stage 5a (if S1 source wants `for`; avoidable — `while`+index works) | Pin F0 desugar before use: integer ranges (and `Bytes`/`chars` iteration?) as counter loops with per-iteration cleanup frame; everything else = unsupported-diagnosed until F1 (Q5) |
| B11 | Integer widths `i8..u128`/`f16` storage: per-width literal ranges, checked ops, promotions/conversions (`u8(255)` call form), `char` as scalar | Checker **collapses all `i*/u*` spellings to one `i64` kind** (`src/checker/README.md:29-33`); seed rejects non-i64 types; asm has no sub-64/shift/128-bit ops; Rust lexer carries `u128` magnitudes (`src/lexer/README.md:53-59`) | P1 Stages 4/5d; i128/u128 codegen F1-acceptable if checker diagnoses range/type correctly in F0 | Checker gains real width lattice first (diagnostics don't need emission); codegen adds widths in order `u8,i32,u64` → rest; 128-bit via multi-reg helpers (asm inventory grows); float ops F1 only (SSE) |
| B12 | Bitwise/shift/range operators + bad-shift trap (GRAMMAR §5 precedence; check `shift ≥ width` ⇒ 101) | Seed parser BinOp has no `& \| ^ << >> ..` (`src/s0seed/src/parser.rs:99-114`); asm lacks the instructions | P1 Stage 3 (parse) / 5d (emit) | Add ops to parser+checker+asm as one slice with trap fixtures (negative/huge shift, precedence probes incl. `>>` type-arg split, `src/lexer/README.md:83-94`) |
| B13 | Char/byte/float literals: lexing, escapes (`\xHH`, `\u{…}` scalar checks), byte-string ASCII-only, float-literal *diagnosis* in F0 (LEX005–009-class, NOVA-NUM) | Rust lexer implements all (`src/lexer/README.md:61-81`); seed lexer rejects `.` after int digits and has no char/byte/float forms | P1 Stage 2 | Port lexer-crate behaviour; float *values* never emitted in F0 mode (rewrite as diagnosed-unsupported with pinned code) |
| B14 | String interpolation: holes lexed (Rust lexer `StrPart::Hole`, parser does not sub-parse — `src/parser/README.md:63-66`); execution = owned `String` + Display + hole effects | Seed lexer treats `{` as literal text — **silently wrong** vs GRAMMAR; oracle: TODO non-goal | P1 Stage 2 (must stop mislexing) / F1 Stage 7 (execution) | F0: lex holes, reject-if-evaluated with pinned diagnostic (BOOT §3.1 lexical row). Divergence fixture: `"a {x} b"` differs seed-vs-grammar today — tracked as known-delta until Stage 2 lands |
| B15 | `comptime`/`const`: const decls, const-folded pure calls, fuel/depth/alloc caps, `reflect<T>` reject (SPEC-0001 Comptime row) | Nowhere implemented (oracle/checker/seed/codegen); Rust parser parses the qualifier | P1 Stage 4 (checker const-eval for literal ranges/channel caps later) | Minimal evaluator: literals + pure calls over consts, caps enforced; used first for literal-range diagnostics (B11), not for general comptime programs |
| B16 | ABI edges: >6 params (SysV stack args), multi-slot returns, deep recursion/parser depth cap, mutual recursion across files | Seed/codegen/oracle: ≤6 reg args (`src/s0seed/src/codegen.rs:184-190`), flat per-fn scope, main-return = exit code | P1 Stage 5a (>6 args appears as soon as real compiler fns need it — design fns ≤6 params or land stack args in 5a) | SysV stack-arg convention + documented internal ABI (Q4); parser recursion depth: pin a cap + diagnostic (stack overflow must be a trap/diagnostic, never segfault — currently unpinned everywhere) |
| B17 | ELF/memory reality: writable data, zero-fill (BSS), heap growth, partial-write loops; validator generality (BS-E1..E10, multi-load conforming) | Seed emitter: one R+X load `filesz==memsz==whole file`, data appended after code, literals read-only OK but **no writable statics/heap**; `validate_strict` accepts only its own fixed layout (`src/s0seed/src/elf.rs:111-168`); writes are single unlooped syscalls | P1 Stage 1b/5c | Multi-load emitter (R+X code, RW data/BSS with `memsz>filesz`, zero padding BS-E9) + brk/mmap heap runtime; normative validator remains `tools/elf_check.py --strict`. `UnknownHeap=0` audit record per artifact (BS-G3) |
| B18 | Unicode 17.0.0 XID/NFC: real tables | All crates use documented placeholders with known over/under-acceptance (`src/lexer/README.md:96-115`; README status UNVERIFIED vs 17.0.0). Seed lexer uses `char::is_alphanumeric` — a third, different approximation | P1 Stage 2 (identifiers in compiler-relevant corpora are ASCII today) / never silently "fixed" | Start from Rust-crate placeholder semantics (one approximation, documented deltas); generated-table swap is a pre-freeze decision with size-cap impact (BS-B3: S0 source ≤15k lines, binary ≤4 MiB provisional) — Q7 |
| B19 | Diagnostic registry mapping: checker-local strings (`TYPE_MISMATCH`, `MISSING_EFFECT`, … `src/checker/checker.py`), seed free-text errors, Rust `LEX00x`/`SV20x`, legacy `E2001–E2003` ⇒ `NOVA-LEX/PARSE/TYPE/BORROW/EFFECT/ERROR/NUM/TEXT…` primary codes (`spec/DIAGNOSTICS.md:53-67`, glued-code form) | **No mapping exists**; illegal fixtures pin primary `NOVA-*` codes the Python checker never emits | P1 Stages 2–4 (each stage's diagnostics) | One mapping table, per illegal fixture, owned in `diag.nova` + a checked-in conformance test; BS-G1 requires primary-code equality on pinned fixtures, unlisted delta = FAIL |
| B20 | Effect *enforcement* + `alloc` charging for collections (open DLOG-0002 point, `README.md:423-425`); unused-effect warnings; charges for `Fs*`/file builtins, `len`/index/push, `print` of each type | Seed: whitelist only. Checker: partial charge table (`src/checker/README.md:71-82`), over-declaration allowed silently, `Handle` payload untracked | P1 Stage 4 | Freeze charge table with B3 signatures (Q8); S1 source declares `!{…}` honestly from day one so its own checker (Stage 4 dogfood) has no surprises |
| B21 | Deterministic internal containers without generics/hashmaps (sorted linear structures; §4.3 iteration discipline) | Stdlib `Vec<T>` is a generic F1 stub (B-list §2); oracle `stdlib_collections.py` is Python, not Nova | P1 Stage 1 (`buffer.nova` is the seed of the solution) | §3 arena design. Sorting: insertion/merge over records with bytewise key compare — needed for fn/module order determinism; write once, test vs Python `sorted` on fixtures |
| B22 | Model B runtime (F1): `scope/spawn/select/shield/chan`, single-worker cooperative scheduler, no `clone`/`futex` (BOOT §8.2 deliberate absence) | Oracle+`src/runtime/` simulate it; **no emitter exists** | F1 Stage 7 | Parser/checker accept + charge `ThreadSpawn`/`Suspend`/`sync` from Stage 4 onward (diagnose execution-unsupported honestly); emitted scheduler runtime is a Stage-7 increment with oracle-differential fixtures (`src/oracle/examples/modelb.nova` → `42`) |
| B23 | Optimizer/MIR for `-O1/-O2` + OP-F strict FP (BS-G4 optimizer differential: identical stdout/exit at all levels) | Python codegen has a wrapping-fold `-O1` (semantics-divergent, rejected above); MIR optimizer is analysis-only | F1 Stage 7 | S1-direct-codegen ships `-O0`-faithful only (cf. S0's single level, BOOT §4.2). Any `-O1+` in S1 must re-prove checked-op semantics; do not port Python folds |
| B24 | Generics/traits/impls/assoc-types/projections, closures, `dyn`, indexed types, floats, timers, actors/`par_*`, full stdlib (BOOT §3.3 list) | Rust parser parses most surface; checker/codegen/oracle none execute/check them | F1 Stage 7 | Each gets the §5.2 increment treatment: legal+illegal fixtures, differential vs oracle where it exists, "unsupported-but-diagnosed" registered in gate report until emitted. Silence/miscompile = stage failure |

## 6. Staged port order with differential tests

Exit criteria are written so a stage can be *rehearsed* pre-freeze
(labelled rehearsal, known-delta allowlist §7) and *re-run as a gate*
post-freeze with the allowlist empty for its corpus slice. "Compile
src/s1 with X" always means the full current `src/s1/*.nova` set.

**Stage 0 — prerequisites and interface freeze (no new S1 code).**
Sign Gate0 (B1). Land DLOGs: S0 language+toolchain pin; B3 builtin
I/O signatures+effects+exit mapping (Q1/Q3); module/file mapping (Q2);
layout+ABI freeze (Q4); ELF multi-load version decision; Unicode
placeholder acceptance (Q7/Q8). Grow the seed *in Rust* from narrowed
subset to full F0 (§2 table becomes its acceptance checklist, one probe
fixture per row + per §3.3 rejection). Build the §7 harness (script +
`src/s1/tests/` fixture layout). *Exit:* BS-G0 PASS; frozen-S0
candidate passes BS-G1 (F0 differential vs oracle/manifest) and BS-G2
(strict ELF, byte-identical rebuild, non-F0 probes rejected);
`main.nova` hello still compiles under both seed generations.
*Until Stage 0 exits, Stages 1+ are rehearsals against the widened
seed, and every source file added stays inside the intersection subset
so both compilers accept it.*

**Stage 1 — buffer, asm, elf (modules #1–2 of §4).**
1a: `buffer.nova` minimal (fixed logical contents, `push`/get/set over
`Bytes` via B4 builtins), `asm.nova` opcode inventory = seed's current
set, `elf.nova` fixed-layout replica + self-check. A test-main fixture
program assembles the seed's answer-42/hello blobs and prints sha256/
lengths. *Differential:* byte-parity vs seed emitter + `elf_emitter.py`
vectors; `elf_check.py --strict`. 1b (before any target program beyond
hello/fib): generalise to multi-load RW+BSS (B17), heap-backed buffer
growth, write-loop helper. *Differential:* strict-check PASS on
multi-load probes (writable static mutated at runtime, BSS zero-fill,
heap buffer > file size), padding-zero violations rejected.
*Exit:* emitted bytes for the probe corpus sha-equal across
S1-emitted, seed-emitted, and Python-emitted where shapes coincide;
multi-load layout documented as the S1 ELF version.

**Stage 2 — driver + lexer (module #3).** Freeze B3 in code: argv
parse (`s1 [INPUT…] [-o OUT]`, `-`/stdin form, usage→stderr), explicit
file list read as bytes (sorted copy for module order; argv order = use
order per Q2 ruling), UTF-8 validation, temp+rename publish, exit-code
map (Q3). `lexer.nova`: full §2 tokens — all 31 reserved words
(`src/lexer/README.md:38-41`), int `u128` magnitudes, char/byte/float
forms (B13), string escapes + hole lexing with reject-if-evaluated
(B14), `>>` handling per lexer-crate ruling, ident byte-length + NFC
placeholder parity (B18). Test fixture main prints token kind+payload
digest per input file. *Differential:* per-file token parity vs
`nova-lexer` over `conformance/**` + all repo `.nova` (363-file sweep
the migrate-lint gate uses); seed-lexer parity on the narrowed subset;
LEX→NOVA-LEX mapping fixtures (B19) incl. one probe per code.
*Exit:* zero unlisted deltas on the sweep; hello driver end-to-end
(`s1 hello.nova -o out`, run ⇒ `hello`, strict PASS) — now reading the
file itself, not an embedded literal.

**Stage 3 — parser + arena AST (module #4).** Recursive descent over
the full F0 surface of §2 (decls incl. `struct`/`enum`/`type`/`const`/
`use`/`pub`, types incl. tuples/refs/`Result<_,_>`, statements incl.
`for`/`fail`/`defer`/places, expressions incl. bitwise/shift/range/
field/index/slice/list/struct-literal/`match`/`?`/borrow/deref/tuple,
Model B spellings *parsed*). AST as §3 arena records with a canonical
dump printer (test fixtures). SV201–205 termination discipline with
NOVA-PARSE mapping; §9/E2001–E2003 forms diagnosed here (parser layer)
or checker layer per registry — one ruling, fixtures either way.
*Differential:* verdict+primary-code parity vs `nova-parser` (acceptance
surface), seed parser (narrowed subset must agree), checker parser
(SV codes); dump-text comparison after normalisation on the legal
corpus; every GRAMMAR §9 row has a reject fixture. *Exit:* legal corpus
(47 legal + 3 panic-verdict files) parses; illegal corpus (63) rejects
with pinned primary codes or allowlisted deltas (shrinking list).
*Status 2026-12-12 (skeleton fragment only, not this exit):*
`checker.nova` walks the parser arena — fn registration with
duplicate-fn detection (103), sequential let/param binding with
shadowing (undefined name 101 / fn 102), duplicate params (104),
annotation/param/return type assignment for i64/Bool/str/Bytes/
char/Unit and int widths incl. literal ranges (105), immutable
assignment (106), arity (107) — driven by `tests/check_main.nova`
(valid 0 / duplicate fn 103 / undefined name 101, strict-ELF clean).
The parser was extended to retain parameter records and flat type
codes for this (node counts unchanged). Front-end widening
(2026-12-12, see status note at the top and §3 probe note): the
parser now also retains struct-field/enum-variant/struct-lit-field
records and accepts the own-source surface (decls, match, struct
literals, `for`/`defer`/`fail`/`?`, tuples, bitwise/shift, ref
types) with packed input-sized arenas — the selfparse probe
parses every declaration of all eight `src/s1/*.nova` err 0
(chunked across processes; single-process whole-file bounded by
the seed arena). Still open for the Stage 3 exit: let
patterns/closures, the canonical dump printer, the
SV/NOVA-PARSE code mapping, and all corpus differentials; checker
effects/borrows/exhaustiveness remain Stage 4.

**Stage 4 — checker (port of `src/checker/checker.py` behaviour, Nova).**
4a: narrowed-core parity — fn/call arity, `let` mutability, i64/Bool/
Unit, effect whitelist+subset, `print` typing — such that the checker
*accepts all current `src/s1/*.nova`* and rejects the seed e2e
negative cases. 4b: width lattice + literal ranges (NOVA-NUM), tuples/
structs/enums/`Result`/`?`/`fail`/must-use (NOVA-ERROR), refs/borrows
over field/index/deref places, pub-reach, `match` exhaustiveness (B6),
const evaluation v1 (B15), full charge table (B20) incl. Model B
*charges* with execution diagnosed-unsupported (B22). Dogfood rule from
here on: every stage's S1 source must pass S1's own checker.
*Differential:* verdict+primary-code vs manifest illegal fixtures
(CL-0/CL-1 slice) and vs Python checker under the B19 mapping table;
valid-program corpus must have zero false rejects.
*Exit:* allowlist empty for the F0 CL-0/CL-1 fixture slice.

**Stage 5 — codegen (module #5, five slices).**
5a: seed-shape core — i64/Bool control flow, recursion, `for`-range
desugar (B10 ruling), >6-arg stack ABI (B16), checked i64 (seed
semantics), `print` i64/Bool/str-literal, hello/fib byte-behaviour.
5b: structs/enums/tuples/`Result`/`?`/`fail`/`match` (B5–B7 layouts;
`?` limited to defer-free frames until 5e). 5c: `Bytes`/`String`/`str`/
`char` target runtime (B4): len/slice/index checked traps, push/grow,
UTF-8 validation, `chars()` iteration, scalar-boundary traps.
5d: remaining widths + bitwise/shift/range + refs/field/index places
(B8/B11/B12). 5e: cleanup machinery (B9): defer/drop LIFO stacks,
seal-before-cleanup, trap unwind + double-trap abort, loop frames.
*Differential (every slice):* ported seed e2e cases; oracle run-vs-run
(stdout+exit, incl. partial stdout before trap 101) on the oracle
subset; Python-codegen comparison on general-i64 programs at `-O0`
only (its `-O1` fold-wrap divergence is a documented delta, B23); manifest
CL-2 goldens; double-emission sha determinism; `elf_check --strict` on
every artifact; trap fixtures for each checked op (overflow, div0,
bad shift, OOB index, non-boundary slice). *Exit (5e):* defer/drop
probe corpus (SC-L/SC-R/SC-U traces pinned as stdout) passes; no
program with observable cleanup exits via the old immediate trap stub.
*Status 2026-12-12 (5a skeleton fragment only, not this exit):*
`codegen.nova` walks the checker/parser arena records (fn decls
with i64/Bool params ≤6 and i64/Bool/Unit returns, `let`/assign,
checked i64 arithmetic/comparison/logic, if/else, while with
break/continue, calls/recursion, return, tail blocks, and
`print` of int/Bool/string-literal) emitting seed-shaped x86-64
into `Asm.code` (a `buf_big()` arena), with entry/trap-101 stubs,
`[rbp-slot]` locals, one shared print-int subroutine, and literal
data appended after the code — driven by `tests/codegen_main.nova`
(multi-file set buffer+lexer+parser+checker+codegen+asm+elf +
driver, §3 build section — driver stdout and the materialised
fib ELF byte-identical to the retired concatenation build,
re-verified 2026-12-12;
fib snippet → 925 B ELF, all pipeline errs 0, `elf_check --strict`
PASS, emitted program prints `fib:`/55/`true`/1/5 exit 0).
`asm.nova` gained the needed encodings and `elf_wrap` grew via
`buf_big()` (1024 slots; Stage 1/3 drivers re-verified green
multi-file).
Still open for the Stage 5 exits: everything in 5b–5e above,
plus the 5a limits in the `codegen.nova` header (no str values
beyond a direct print literal, no other widths, no >6-arg stack
ABI, 35-entry asm label/fixup tables, code ≤848 B for the ELF
buffer, uniform-frame slot accounting, immediate trap stub with
no defer unwinding, and compound assign unreachable until the
parser accepts it — its forms fail parser err 8 today).

**Stage 6 — self-compile rehearsal, then F0 fixpoint (S1a).**
`S0(src/s1) → S1_bin`; run S1_bin over (a) its own source, (b) Stages
2–5 fixture corpora, (c) the conformance candidate protocol
(`nova_conformance run --candidate`, `README.md:278-286`); compare
S2_bin bytes + verdicts generation-by-generation (first divergence
diagnosed by generation, never voted — BS-G4 table). Frozen-S0 present
⇒ this is BS-G3/BS-G4 evidence for the F0 slice; absent ⇒ labelled
rehearsal. `UnknownHeap=0` audit record + syscall audit (strace-class
observation, BOOT §8.3) attached. *Exit:* three-way sha equality on the
F0 slice with identical corpus verdicts; any source change restarts
the stage.

**Stage 7 — F1 widening (each row = one §5.2 increment, fixpoint re-run
per batch).** In dependency order: interpolation execution (B14);
generics+monomorphisation, traits/impls/associated types/projections
(B24 — largest; checker first, codegen per feature); closures +
trailing closures (call ABI + env capture; needed by `par_*`); indexed
types; float arithmetic (SSE asm inventory, OP-F strict IEEE, `f16`
storage-only); Model B execution + emitted scheduler (B22);
timers/actors; `dyn`/`Erased`; stdlib promotion (replace each
`fail .Todo;` per `stdlib/README.md:70-76` checklist, delete `.Todo`
variants); optimizer `-O1/-O2` only with B23 semantics proof (MIR
decision Q9). *Exit per increment:* legal+illegal fixtures with pinned
verdict+primary code, differential vs oracle/scheduler where covered,
unsupported-registry entry removed only when emitted behaviour passes.
Stage 7 complete + Stage 6 re-run on the full corpus ⇒ BS-G4 claimable.

**Stage 8 — promotion evidence (BS-G5/G6).** Signed record assembly
(source shas, toolchain pin, ELF-validator version, syscall-audit
digest, budget records — PERF-BS-* provisional ceilings cited by ID,
reported UNVERIFIED until SPEC-0001 publishes numbers, BOOT §9);
diverse double-compilation with an independently-sourced compiler for
the seed language (BS-M2) and independent-host rebuild (BS-M3). No code
gate substitutes for these; a Stage-6 PASS without them is
"self-consistent", never "trusted" (BS-R).

## 7. Differential test methodology (applies to every stage)

- **Comparison matrix** per fixture: {verdict (legal/illegal/panic),
  primary `NOVA-*` code, stdout (CR-8-normalised), exit code, artifact
  sha256, strict-ELF verdict}. Runners already in tree, used as-is:
  oracle (`PYTHONPATH=src python3 -m oracle`, `src/oracle/README.md:10-16`),
  seed binary (`cargo run --manifest-path src/s0seed/Cargo.toml`),
  Python codegen (`python3 -m codegen`), checkers
  (`python3 -m checker`, Rust crates' CLIs), conformance candidate
  protocol (`nova_conformance run --candidate '<cmd {src} {out}
  {level} {variant}>'`, JSON result — `src/nova_conformance/runner.py:7-11`),
  `tools/elf_check.py --strict`, `tools/run_conformance.py` scan.
- **Corpora:** `conformance/legal` (50 files; verdicts 47 legal + 3
  panic) + `conformance/illegal` (63), disguise variants (verdict+code
  invariant); `examples/first10`; seed e2e inline cases ported to
  `src/s1/tests/` fixtures (same stdout/exit expectations); Stage 5/6
  probe fixtures authored per blocker row. Corpus counts per the
  current gate (`legal=50/50 illegal=63/50`, `README.md:389-392`) —
  recount at each stage exit, never hardcode stale numbers in harness
  output (print counts, compare to manifest).
- **Known-delta rule:** BS-G1 fails on any *unlisted* delta
  (`spec/BOOTSTRAP.md:341`). Pre-freeze stages therefore keep an
  explicit allowlist (file in `src/s1/tests/` when the harness lands) —
  B14 seed-interpolation, Python-codegen overflow, checker width
  collapse, Unicode placeholders, etc. Each entry names the fixture,
  the two behaviours, and the stage that removes it. An allowlist
  entry without a removing stage is a spec bug to DLOG, not a waiver.
- **Fail-closed checks:** illegal fixtures must produce *no published
  artifact* (temp+rename discipline makes this observable: output path
  absent/unchanged on rejection); trap fixtures must preserve stdout
  emitted before the trap and exit exactly 101; compiler-rejection
  exits follow the Q3 map, never 101.
- **Determinism checks:** every compile run twice ⇒ identical sha;
  file-list order shuffled on argv ⇒ identical artifact (sorted-use
  ruling); `env`/cwd variation ⇒ identical artifact.
- **Self-hosting checks (Stage 6+):** S1/S2/S3 sha triad, per-generation
  corpus verdict identity, disguise invariance per generation, syscall
  audit per generation, optimizer-level identity once `-O1/-O2` exist.
- **Budgets:** cite `PERF-BS-O0DIFF/S0COLD/S1COLD/FIX/INC` IDs
  (provisional, caller-supplied — `spec/BOOTSTRAP.md:471-477`); report
  p95 + worst sample; never bare milliseconds as a claim.

## 8. Immediate next steps (Stage 0 checklist, in order)

1. Sign the conformance manifest so BS-G0 `signed` passes; re-run
   `nova_conformance verify` + `gate` and record the head.
2. DLOG the Stage-0 interface freezes: Q1 builtin I/O surface
   (names, types, effects, failure modes for argv/read/write/stderr/
   publish), Q2 module/file mapping, Q3 exit-code reconciliation
   (BOOT §3.2 exit-1-vs-seed exit-2-vs-CR-9 0/1/2/3/4 — pick one map
   for the S1 *process*; compiled-program trap stays 101), Q4 layout/ABI,
   Q5 `for` desugar set, Q6 E-SCOPE→registry mapping, Q7 Unicode-table
   strategy + size caps, Q8 effect charge table incl. `alloc` points,
   Q9 MIR yes/no for S1, Q10 signed-record home (manifest entry kind vs
   sibling chain, BOOT §11 item 6).
3. Widen `src/s0seed` (Rust, separate workstream) narrowed→F0 against
   the §2 checklist; each §3.1 row gets a compile+run or reject probe;
   keep its e2e suite green throughout.
4. Land the §7 harness + fixture layout under `src/s1/tests/` (harness
   code is tooling, not S1 source — it does not enter the signed
   source list).
5. Keep `main.nova` hello green under seed + oracle + Python codegen
   after every seed change (it is the Stage-0 smoke test). Current
   verification (2026-12-11, prebuilt seed binary — seed source was
   mid-widening at snapshot, so rebuild-and-reverify belongs to
   Stage 0 item 5 above): seed binary ⇒ `hello`, exit 0,
   `elf_check --strict` OK (262 B, sha256
   `204d89c9…a6c7` — byte-identical to the seed's own hello output,
   since neither narrowed emitter encodes effect sets); oracle ⇒
   `hello`; Python codegen ⇒ `hello`, strict OK (218 B, sha256
   `76b84901…ca9` — different emitter shape, same behaviour; byte
   parity between emitters is Stage 1's concern, not hello's);
   Python checker ⇒ `ok` (exit 0).
6. Only then start Stage 1 (`buffer.nova`/`asm.nova`/`elf.nova`) —
   each new file must first compile under the widened seed, and the
   signed source list grows file-by-file with Stage 6 re-runs.

## 9. Open questions owned by Stage 0 DLOG entries

Q1 builtin surface · Q2 modules/files · Q3 exit mapping · Q4
layout/ABI · Q5 `for` iterable set · Q6 diagnostic home for
scope/cleanup codes · Q7 Unicode tables vs placeholder + seed size
caps · Q8 effect charges (`alloc` especially) · Q9 MIR in S1 or
direct codegen forever · Q10 signed-record chain home. Plus BOOT §11's
standing proposals 1–8 (toolchain pin format, PERF ceilings publication,
F0 ratification details, syscall split confirmation, BS-* registry,
record home) — Stage 0 ratifies or explicitly defers each with a
rehearsal label; none may be silently assumed inside S1 code.

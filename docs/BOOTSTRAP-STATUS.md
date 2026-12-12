# Bootstrap status — fixpoint audit (2026-12-12, updated for the B3 driver)

**Verdict (latest run): NO-FIXPOINT, exit 1 — provisional S0 at
`build/bootstrap/s0` unchanged (SHA-256 `7223ed76…0f9cb3`, fresh
release rebuild in a temp cargo target byte-identical), S1 built
by it from the current eight sources and strict-clean (SHA-256
`6489eab3…6a0b`, 387,579 B). The struct-field-offset fix below
closes the aux-unknown divergence: S2 now builds (strict-clean,
SHA-256 `562df1a0…7f53`, 333,144 B), S3 builds, and
`SHA256(S2)==SHA256(S3)` — S1 (seed-emitted) and S2 (S1-emitted)
still differ, so there is no fixpoint. No fixpoint claim**
(`SHA256(S1)!=SHA256(S2)==SHA256(S3)`; first divergence at S2).
Detail in the
last update of §0 below; the original audit that follows it
(verdict then: NOT-READY, exit 2) is kept as history and is
superseded by §0.

**Original verdict: NOT-READY** (canonical `tools/bootstrap_fixpoint.py` run, exit 2).
No S1/S2/S3 binary exists at the canonical locations, so no SHA-256
fixpoint (`SHA256(S1)==SHA256(S2)==SHA256(S3)`) was or could be checked.
Supplying sources moves the verdict only to **FAIL** (exit 1) for two
exact, distinct reasons (SV205 multi-file, and a test-driver S1 that
produces no `-o` output — §3 probes A/B). This is a rehearsal audit
against the pre-freeze seed, not a BS-G3/BS-G4 result: there is still
no frozen S0 (`src/s0seed` is the narrowed, pre-freeze crate,
`src/s0seed/README.md:9-18`; Gate0 signing is blocker B1 in
`src/s1/README.md` §5).

## 0. Update 2026-12-12 — B3 driver implemented; S1 built, S2 rejected

`src/s1/main.nova` (12,181 B, SHA-256
`9bd7d9e276f08ce95428af543fe8d53a647224711b268017bc87f6c225668d85`)
is now a real compiler driver (it replaces the 3-line hello stub):
argv via `argv_len`/`argv_get`, `-o OUTPUT` plus input `.nova`
paths in any order (`--` stops flag parsing), bytewise sort +
dedup of inputs, read each input, reject if the combined source
exceeds the skeleton lexer arena (1,024 B, checked per read —
see below), then lex → parse → check → codegen →
`elf_wrap_checked` + `elf_validate`, then write the ELF file.
Build (from `src/s1/`, producer is the installed S0):

```sh
../../build/bootstrap/s0 buffer.nova lexer.nova parser.nova \
  checker.nova codegen.nova asm.nova elf.nova main.nova -o s1
```

Canonical fixpoint run (all eight `src/s1/*.nova` as `src(S1)`):

```sh
python3 tools/bootstrap_fixpoint.py --s0 build/bootstrap/s0 \
  --source src/s1/asm.nova --source src/s1/buffer.nova \
  --source src/s1/checker.nova --source src/s1/codegen.nova \
  --source src/s1/elf.nova --source src/s1/lexer.nova \
  --source src/s1/main.nova --source src/s1/parser.nova
# bootstrap-fixpoint: FAIL (mode=orchestrate), exit 1
# stage S0: PRESENT  build/bootstrap/s0      sha256=88cd130b…d83592 (1,256,344 B)
# stage S1: PRESENT  build/bootstrap/fixpoint/s1 sha256=c0f463f2…23f0 (321,012 B, built by S0, exit 0)
# stage S2: NOT-READY  S1 exited 1 building S2
# stage S3: NOT-BUILT  blocked by failed generation S2
# failure: S1 exited 1 building S2
```

Manual S2-generation run (same command the tool executes) shows the
driver diagnostic (on stdout — the seed has no stderr builtin, so
the tool's stderr tail in its `failure:` line is empty):

```text
$ s1 -o s2 src/s1/*.nova (sorted)
s1: rejected: source exceeds skeleton lexer arena
15375
exit 1
```

(15,375 = first sorted input `asm.nova` 15,374 B + 1 separator.)
Iteration note: the first driver version read all inputs before
the size check and trapped 101 building S2 — each seed `read_file`
bump-allocates READ_CAP+9 = 65,545 B (HEAD `gen_read_file`,
`src/s0seed/src/codegen.rs:5719`), so >3 reads exhaust the 256 KiB
arena. The driver now cap-checks after each read (documented
deviation from BUILTIN-IO §7.3 read-all-first: a missing file
sorted after the cap-crossing file is masked by the rejection);
the rerun above exits 1 cleanly.

Stage/evidence table for this run:

| Stage | Status | Evidence |
|---|---|---|
| S0 `build/bootstrap/s0` | PRESENT | 1,256,344 B, SHA-256 `88cd130b83efcb3914b57bcda71832826900b43902262a416655b7cd2db83592`. Host Rust PIE (fails `elf_check --strict` as a dynamic executable — expected; it is not a Nova-emitted ELF). Pre-freeze seed, not frozen S0 (B1). |
| S1 `build/bootstrap/fixpoint/s1` | PRESENT | 321,012 B, SHA-256 `c0f463f23492c5223ec7540779fb3618c353a57d7498644ea39d5153d5b823f0`, `elf_check.py --strict` PASS. Built by S0 from the 8-file `src(S1)` (190,244 B total). |
| S2 | NOT-READY | S1 exits 1 building it (rejection above). No file, no hash. |
| S3 | NOT-BUILT | Blocked by failed generation S2. |

Driver verification (S1 binary built by `build/bootstrap/s0`):

| Case | Result |
|---|---|
| fib snippet (`fib`+`sign`+`main`, 285 B file) → ELF file | exit 0; file 925 B, SHA-256 `6ab5daa8df372d39d3cc7d4d6564d59a1ae2b84676f32e56d69c9edeb122869d` — byte-identical to the Stage-5a test-driver materialised ELF; `elf_check.py --strict` PASS; `chmod +x` then run prints `fib:` / `55` / `true` / `1` / `5`, exit 0 |
| two-file TU (fib in `a_fib.nova`, main in `b_main.nova`), shuffled argv + duplicated input | exit 0, both artifacts SHA-256 `705a7ada…` (sort+dedup works); run prints `55` |
| usage: no args / `-o` without value / no `-o` / duplicate `-o` / unknown `-z` / bare `-` | exit 2, one usage line, no file read or written (all six probed) |
| rejection: undefined name (checker 101) / parse error (parser 2) / >1,024 B source (arena) | exit 1 with stage+code+position line; pre-existing output file byte-unchanged, absent output stays absent (probed) |
| missing input file | **exit 101 trap, not spec exit 4** — seed `read_file` traps on any IO error with no `Result` channel (HEAD `gen_read_file`, `src/s0seed/src/codegen.rs:5719`); canonical BUILTIN-IO §7.1 exit 4 needs the `fs_read_all` surface (absent, `src/s0seed/README.md:271-275`) |
| diagnostics channel | stdout via `print` — seed has no stderr builtin, so BIO-OUT3 (empty compiler stdout) cannot be honoured yet |
| output mode | 0644 (`write_file` O_CREAT 0644, HEAD `gen_write_file` codegen.rs:5784-5795); no temp+rename/chmod intrinsic exists — `chmod +x` by the caller (the fixpoint tool does this itself) |

Byte-encoding blocker + stopgap (documented in `src/s1/main.nova`
header): the seed `write_file` accepts only `str` data (HEAD
`src/s0seed/src/codegen.rs:5348-5366` rejects `Array`/`Bytes`), and
a seed `str` is always valid UTF-8 (`\xNN` decodes to scalar
U+00NN then UTF-8-encodes, HEAD `src/s0seed/src/lexer.rs:574`), so
bytes 0xC0/0xC1/0xF5–0xFF are unreachable — the 925 B fib ELF
contains 0xC0, 0xC1, 0xF7, 0xF8, 0xFD, 0xFE, 0xFF (measured). The
driver packs ELF bytes into `Array[u64]` slots and reinterprets
the array as `str` via an `if`-expression branch-type mismatch the
seed infer never checks (HEAD `src/s0seed/src/codegen.rs:6331-6342`:
result type = then-branch type, else-type uncompared). A frozen F0
checker must reject this; it is isolated in
`drv_str_view`/`drv_write_elf` (`src/s1/main.nova`) as a pre-freeze
stopgap to be replaced by BUILTIN-IO `fs_write_file(Bytes)` or a
slot-packing `write_file` writer in the seed. (The working tree's
uncommitted seed change relaxing `write_file` to accept
`Array[i64]` is not in `build/bootstrap/s0`, and its writer emits
raw slot memory — header count bytes from element 0 — not packed
bytes; probe-verified, not relied on.)

Update 2026-12-12 (front-end widening; blockers 1–2 below):
lexer/parser arenas are now packed input-sized `buf_packed`
arenas (7 logical bytes per i64 slot via `bump_alloc`; caps:
src = input length, toks `7*len+4096`, pool `len+16`, nodes
`10*len+4096`, record arena `len/2+2048` logical bytes, errors
20/30 on overflow; int literals to u64::MAX) and the parser
accepts `use`/`pub`/`struct`/`enum`/`type`/`const` declarations
(names + field/variant records retained), struct literals,
leading-dot ctors, tuples, `match` (patterns/guards/`@`/`fail`
arms), `?`, `for`, `defer`, bitwise/shift ops, `&`/`&mut`/`*`,
dotted calls, labelled args (`src/s1/parser.nova` header).
Evidence (both `src/s0seed/target/debug/s0seed` and
`build/bootstrap/s0`, all binaries `elf_check.py --strict`
clean): lexparse/check drivers unchanged (`0/91/0/46`,
`0/103/101`); asm/codegen drivers byte-identical incl. the
925 B fib ELF sha256 `6ab5daa8…69d`; new probe driver
`src/s1/tests/selfparse_main.nova` (lex+parse only) parses
every top-level declaration of all eight `src/s1/*.nova`
(207,950 B total) with lexer/parser errors 0 — aggregated
tokens/nodes: asm 3578/1589, buffer 1395/666, checker
5814/3158, codegen 8680/4531, elf 1206/732, lexer 5411/2983,
main 1741/943, parser 16533/8952 (per-declaration chunks in
separate processes, aggregation cross-checked against the two
files that also pass whole-file in one process, buffer/elf
counts identical; the other six trap 101 single-process on
the seed's never-freed 256 KiB bump arena — an arena-exhaustion
trap, not a lexer/parser error). A snippet exercising all the
new forms parses err 0 (388/141) through the probe; through the
B3 driver the checker rejects a combined snippet (105) and
codegen a match-only snippet (201, observed).

Why S2 still cannot be built, in the order the driver/back-end
will hit them: (1) seed-runtime arena budget — single-process
whole-TU lex+parse of the six larger files exceeds 256 KiB
(read charge 65,545 B/file + packed src/toks/pool/nodes), and
the B3 driver's combined-source cap is now 49,152 B
(rejects the 8-file set cleanly, exit 1, after 3 reads — no
trap); the lexer's own 1,024 B/128-token/85-node caps are gone;
(2) ~~skeleton parser accepts only `fn` decls~~ — done for
lex/parse (probe above; checker/codegen untouched, next stage);
(3) skeleton checker/codegen reject struct/enum/`match`/
`Result`/`for`/str values and >6 args (codegen errs 201–212;
checker 105 observed) — the driver itself sticks out of the
skeleton subset on all of these; (4) seed runtime limits above
(64 KiB read cap, 65,545 B per-read arena charge, 0644/
no-rename publish, no stderr, byte-encoding stopgap).
**No fixpoint claim:** S1 exists and is strict-clean; S2/S3 do
not exist, so `SHA256(S1)==SHA256(S2)==SHA256(S3)` is
unverified and currently false-by-absence. Next unblock is
checker/codegen widening (Stage 4/5 per `src/s1/README.md` §6)
plus seed-arena/driver-cap relief for single-process
whole-TU compilation, not front-end acceptance.

Update 2026-12-12 (checker widening; blocker 3a below):
`src/s1/checker.nova` (62,493 B / 2,000 lines, was 27,066 B)
now registers struct/enum/type/const/use declarations from the
parser record arena, types struct literals/field access (aux
struct/enum identity beside flat codes; global field-name
fallback when identity is unknown), enum ctors (leading-dot,
dotted `Enum.Ctor(..)` resolved by last name segment), `match`
(bind/`@`/literal/ctor patterns, `when` guards Bool, basic
exhaustiveness only), `for`/range iteration, `defer` (no type
effect), `?`/`fail`, bitwise/shift ops, `&`/`&mut`/`*` (basic),
Result/Option annotations at flat-code level (parser discards
payloads), and labelled args. New checker codes: 109
non-exhaustive match (Bool/Result/known-enum only), 110 unknown
struct/enum/ctor or missing field on a known custom type; 103
extends to duplicate type/const declarations. Two documented
own-source exceptions: Array-vs-i64 `if` branches accept as
Array (seed reinterpret idiom — a frozen F0 checker must reject
it) and Index-assign places skip the immutability check.
Evidence (both `src/s0seed/target/debug/s0seed` and
`build/bootstrap/s0`; all binaries `elf_check.py --strict`
clean): check driver unchanged `0/103/101`; lexparse unchanged
`0/91/0/46` (binary byte-identical); asm-test binary
byte-identical; codegen-driver stdout byte-identical (incl.
925 B fib ELF, sha256 `6ab5daa8…69d`, via the B3 driver);
new probe `src/s1/tests/selfcheck_main.nova`
(lex+parse+`check_program_chunk`) checks all eight
`src/s1/*.nova` (243,377 B) with lexer/parser/checker errors 0
over 312 per-declaration chunks in separate processes (asm 55,
buffer 23, checker 66, codegen 38, elf 5, lexer 36, main 12,
parser 77 — baseline pre-widening: 214/282 chunks failed, all
first-error 102); whole-file selfcheck passes only `elf.nova`
(err 0), the other seven trap 101 on the seed arena. Chunk
mode relaxes only cross-chunk resolution (101/102/110 →
Unknown); strict `check_program` (the B3 path) keeps them —
pinned by the new `tests/checkwide_main.nova` (17 snippets,
one process each: `0 0 0 109 109 0 0 0 0 0 110 110 110 109 102
105 103`, observed exactly). Through the rebuilt B3 driver
(S1 now 244,529 B, sha256 `f646f302…713`, strict-clean, both
seeds byte-identical): fib snippet exit 0 as above; a match
snippet passes checker, codegen rejects 201 (next stage); an
unknown-struct snippet is checker-rejected 110. Canonical
fixpoint tool rerun: still FAIL exit 1 — S1 rebuilt by S0
(sha256 `f646f302…713`), S2 NOT-READY because the driver's
49,152 B combined-source cap rejects the eight files after
three reads (cumulative 85,935 printed) before lexing; a
single-process combined strict check of all eight files is
arena-impossible under the seed (8×65,545 B read charges +
input-sized packed arenas + checker arenas vs 256 KiB), so
chunk-mode acceptance is not combined-TU proof. **No fixpoint
claim:** S2/S3 still do not exist; next blockers in driver
order are (1) seed-arena/driver-cap relief, (2) codegen
widening (201 on match etc.), not checker acceptance of forms.

Update 2026-12-12 (codegen widening; blocker 3b below):
`src/s1/codegen.nova` (135,948 B / 3,858 lines) now emits struct
decls via literals/field access+assign (incl. compound), enum
ctors (leading-dot/dotted/unit; records `[tag][payloads]`
zero-filled to enum max payload) and `match` (bind/`@`/literal/
ctor/tuple patterns, alternatives, guards), Result/Option
records with `?` (identity-From only) and `fail`, main returning
Result (Ok payload = exit code, Err = exit 1), `for` over
ranges (`..`/`..=`) and arrays/Bytes/str (UTF-8 scalar decode),
`defer` LIFO on structured exits (block fallthrough, return,
break/continue crossing the block, `?`, `fail`; trap 101 does
not unwind), str values + concat/`==`/`!=`/`len`/index/slice/
print (static `[len][bytes][NUL]` layout), char and Bytes basics
where cheap (no Bytes print/concat), array/tuple literals,
bitwise `|`/`&`/`^` and checked shifts, int-width conversions
and param/return/let normalisation (128-bit in 64 bits,
documented), `&`/`*`, const inits, and the seed intrinsics
`len`/`argv_len`/`argv_get`/`read_file`/`write_file`/
`bump_alloc`. Heap values bump-allocate from a 256 KiB mmap
arena (RBX/R12) installed in the entry stub only when the
program allocates; bodies are emitted first and the entry stub
merged in front, with a scan deciding the temp-slot frame
extension — Stage-5a programs stay byte-identical. One narrow
checker fix rode along: slice bounds are int-checked
(`ck_whint`) instead of Bool-checked (`ck_whcond` rejected
every literal bound, 105); checkwide's 17 pinned verdicts are
unchanged. Evidence (both `src/s0seed/target/debug/s0seed`
and `build/bootstrap/s0`, all artifacts `elf_check.py
--strict` clean): fib ELF still 925 B sha256 `6ab5daa8…69d`
via codegen driver AND B3 driver, codegen/asm/lexparse/check
driver stdout byte-identical (lexparse/asm-test binaries
byte-identical; check binary differs only by the slice fix);
new probe `tests/codegenwide_main.nova` (13 snippets, one
process each) emits strict ELF whose runs match exactly —
match snippet (was codegen 201) 75/12, struct/enum snippet
3/7/8/34 and 0/5/5/5, Result `?`/`fail` exit 0 (42) and exit 1
after printing 1, for/defer snippet 6/10/2 and defer order
3/2/4/1/5/6/100, str/array 60/3/abcd/98/2/true, bitwise
8/32/16/7/6/-4/13, 8-arg calls 36/15, tuple/char/Bytes
7/200/A/2/104/104/105/true, widths+multibyte str iteration
44/4294967295/4464/-56/a/é, bad-shift trap 101. Extra B3 spot
checks pass (defer-in-loop across break, `fail`+defer,
alternatives/`@`/guards, nested-field assign, Option `?`,
`&mut`/`*`). Front-end probes re-run: selfparse whole-file
counts unchanged for elf (1206/732) and buffer (1395/666);
chunked aggregates over the grown tree (342,693 B): asm
3578/1589, buffer 1395/666, checker 13262/7127, codegen
33913/18080 (97 chunks, one chunk — the large
`cg_for_str_elem` fn — excluded: lexer arena err 20 in
chunk isolation), elf 1206/732, lexer 5411/2983, main
1741/943 (effects-brace split merged), parser 16533/8952;
selfcheck chunked: 355/360 chunks err 0, 5 splitter
artifacts (effects-brace splits in main ×2, the same lexer
arena chunk, one chunk-mode 106 across a split boundary,
one arena-trap chunk in parser). Canonical fixpoint tool
rerun: still FAIL exit 1 — S1 rebuilt by S0 (352,550 B,
sha256 `3b100d34…669`, strict-clean), S2 NOT-READY because
the B3 driver's 49,152 B cap rejects the eight files after
three reads (cumulative 86,150) before lexing; chunked B3
attempts (single-file concatenations, buffer+stub 8 KB
through buffer+asm+elf+stub 29 KB) all trap 101 inside the
S1 process on the seed 256 KiB arena (65,545 B read charge
per read + input-sized packed lex/parse arenas + checker/
codegen arenas), before any codegen verdict. Residual
codegen gaps: interpolation holes never reach codegen
(lexer err 11; concat emits instead), `.Some`/`.None`
patterns are checker-rejected 110 strict (codegen handles
them), parser compound assign is still err 8 (codegen
implements it, unreachable today), trap 101 skips defer
unwinding, struct-payload ctors zero-fill (parser drops
payloads), aux-unknown field access uses global field-name
search. **No fixpoint claim:** S2/S3 still do not exist;
blocker 3b (codegen form acceptance) is closed — remaining
order is (1) seed-arena/driver-cap relief for single-process
whole-TU compilation, (2) codegen/checker arena growth
(16 KiB code buffer, 512-entry label/fixup tables, checker
caps) toward whole-program emission sizes.

Update 2026-12-12 (cap raise; seed arena relief checked and absent):
s0seed's entry arena is still `ARENA_SIZE = 262144`
(`src/s0seed/src/codegen.rs:80`, mmap at `:3116`) with
`READ_CAP = 65536` (`:84`) — no arena relief is present, so per the
brief the cap raise below is in place and S2 remains arena-blocked
(manual S2 generation traps 101 with no output, at the 4th sorted
read: three read charges of 65,545 B = 196,635 B, the fourth exceeds
262,144 B; `codegen.nova` 136,726 B and `parser.nova` 76,758 B also
each exceed the 65,536 B per-file read cap, which traps
independently). Changes (all in `src/s1/`, explicit overflow errors
kept): driver combined-source cap 49,152 → 1,048,576 (1 MiB, fits the
8-file set at 345,141 B; message now "source exceeds driver cap";
the clean exit-1 path is reachable only once seed reads succeed).
Checker: `fns` arena is now input-sized packed
`buf_packed(src.len/2 + 4096)` (348 own fns × 20 B = 6,960 B exceeded
the old 4,096 B / 204-record cap; overflow still 108); `locals` stays
`buf_new()` (live-only, truncated per fn; own fns peak ~35 lets),
structs/enums/consts/aliases stay `buf_new()` (own counts 9/2/0/18,
all far below 256 records). Codegen: whole-program buffers are now
input-sized packed buffers with the old caps as floors —
code `2*src.len + 16384` (was the 16 KiB `buf_big()` cap; own emitted
code is ~352 KiB: the S1 ELF below is 352,023 B incl. 176 B header),
labs/fixes `src.len/4 + 4096` each, lits `src.len/16 + 4096`, data
`src.len/8 + 4096`, applied to both the body Asm and the merged entry
Asm (overflow still asm err 10 → codegen 209 for code/labs/fixes and
lit/data err → 210; per-fn locals/loops/defers keep old caps). Elf:
output is exact-sized `buf_packed(176 + len(code))` (was `buf_big()`,
16,384 B cap; overflow still Buffer err 2/3). Driver write path:
`drv_write_elf` bump-allocates exact slots `ceil(total/8)` (was a
128-slot literal = 1,024 B) and `drv_str_view`'s branch flag is now
size-independent (`len(a) < 0`; the old `len > 2048` test would have
selected the `"x"` branch for any ELF over 16 KiB). Evidence (fresh
S0 built in a temp cargo target: 9,725,640 B, SHA-256
`ce7602bf…5220`, byte-identical to in-tree
`src/s0seed/target/debug/s0seed`; `build/bootstrap/s0` `88cd130b…` is
an older build and was not used): S1 rebuilt by S0 (352,023 B,
SHA-256 `852e7d9d…1cf5`, `elf_check.py --strict` PASS); fib snippet
via the B3 driver byte-identical (925 B, SHA-256 `6ab5daa8…69d`, runs
`fib:`/`55`/`true`/`1`/`5`); pinned drivers unchanged (asm 274 lines
…`3 4 1 0 2`, lexparse `0/91/0/46`, check `0/103/101`, codegen 935
lines with extracted ELF == fib ELF, checkwide 17-case sequence
exact, codegenwide 13 cases strict-clean with runs matching,
case 13 trap 101). Canonical fixpoint rerun
(`tools/bootstrap_fixpoint.py --s0 <fresh s0seed>` + all eight
`src/s1/*.nova`): **FAIL, exit 1** — S0 PRESENT (`ce7602bf…5220`),
S1 PRESENT (`852e7d9d…1cf5`, 352,023 B), S2 NOT-READY (S1 exited 101
building S2), S3 NOT-BUILT. **No fixpoint claim:**
`SHA256(S1)==SHA256(S2)==SHA256(S3)` is unverified and
false-by-absence (S2/S3 do not exist). Remaining lockstep sites for
when seed relief lands (values must match the seed exactly or
S1≠S2): s0seed `ARENA_SIZE`/`READ_CAP` and the mirror constants in
`src/s1/codegen.nova` (read_file subroutine caps 65545/65536 at
`:1708/:1727`, bump-base `sub 262144` at `:1943/:2084`, entry-stub
mmap `262144` at `:3815/:3829`); whole-TU lex/parse/check/codegen
bump needs are multi-MB (input-sized packed arenas alone:
toks ~2.8 MB, nodes ~3.9 MB at 345 KiB source).

Update 2026-12-12 (arena lockstep mirrored; S2 read-cap-blocked):
the seed relief above is now mirrored exactly in
`src/s1/codegen.nova` (140,514 B). Seed constants:
`ARENA_SIZE = 16 * 1024 * 1024` (`src/s0seed/src/codegen.rs:88`),
`READ_CAP = 65_536` (`:90`), exact-charge `gen_read_file`
(`:5752`, oversize `cmp R8, READ_CAP` at `:5786-5787`).
Mirror sites: entry-stub mmap length and arena-end add
262144 → 16777216 (`codegen.nova:3903`, `:3917`; seed
`:3124`, `:3138`); bump-base recovery `sub …, 16777216` in
`cg_argv_get` (`:2031`) and the `argv_len` arm (`:2172`; seed
`emit_arena_base` `R12 − ARENA_SIZE`, `:3201`); and
`cg_readfile_sub` (`:1711`) rewritten to the seed logic in
subroutine shape (R9 path/fd, R13 buf, R14 cursor, R15 limit,
R8 `st_size`): openat, `fstat` into a 144 B stack buffer
(`st_mode`+24 masked `0xF000` vs `0x8000`, `st_size`+48),
negative size traps, zero-size/non-regular/`fstat`-failure
fall back to a 65545 B buffer (`:1778`) with limit
`buf + 65544` (`:1785`), regular files over 65536 trap before
allocating (`:1753-1754`), exact files allocate `size + 16`
with limit `buf + align8(size+16) − 1`, a 1-byte probe at the
limit (EOF done, else trap 101), checked close, then RBX
rewound to `buf + align8(len + 16)`. `cargo build --release`
of s0seed copied to `build/bootstrap/s0` (1,258,760 B,
SHA-256 `e07545cf73e03c455ff0a2544ba550a6e32b37b35fd4cb365e3ef824430dc3ff`,
byte-identical to `src/s0seed/target/release/s0seed`); S1
rebuilt by it from all eight `src/s1/*.nova` (348,929 B total)
is 354,846 B, SHA-256
`aa2500d4d1237f046813b79a365e22cac0869b5acc717b43ff8c656efc38e20f`,
`elf_check.py --strict` PASS (the manual rebuild and the
tool-built S1 below have this identical hash). Parity probes
(programs compiled by the new S0 vs by the new S1, run
behaviour compared): 200 B file → len 200; 1000 repeats of
that file → total 200000 (exact charge; the old fixed
65545 B/read charge would exhaust even 16 MiB); exactly
65536 B → len 65536; 65537 B and 70000 B → trap 101; empty
file → len 0; `/proc/version` (zero-size fallback) → len 168
both; missing file → trap 101 both. One pre-existing
divergence is untouched by this change: `read_file(empty) ==
""` is false under both old and new S1 (`cg_streq_sub`
empty-string compare, also false for a literal empty `str`
under S1) while S0 prints true; lengths all match. Fib via
the new S1 driver: 925 B, SHA-256
`6ab5daa8df372d39d3cc7d4d6564d59a1ae2b84676f32e56d69c9edeb122869d`
— byte-identical to the old S1's fib emission,
`elf_check.py --strict` PASS, runs
`fib:`/`55`/`true`/`1`/`5`, exit 0. Canonical fixpoint rerun
(`python3 tools/bootstrap_fixpoint.py --s0 build/bootstrap/s0`
plus all eight `--source src/s1/*.nova`): **FAIL, exit 1** —
S0 PRESENT (`e07545cf…dc3ff`), S1 PRESENT (`aa2500d4…e20f`,
354,846 B), S2 NOT-READY (S1 exited 101 building S2), S3
NOT-BUILT; there are no S2/S3 hashes. First blocker,
isolated by subset runs of the tool-built S1: the
asm+buffer+checker subset (each ≤ 65,536 B) gets past the
reads and is cleanly checker-rejected (exit 1, err 110),
while adding `codegen.nova` — or `codegen.nova` /
`parser.nova` (76,758 B) alone — traps 101 with no output
and no diagnostic, i.e. during the driver's read loop
(`src/s1/main.nova:285`, `read_file(inputs[k])`) at the
fourth sorted input, `src/s1/codegen.nova` (140,514 B >
READ_CAP 65,536), at the seed's oversize trap
(`src/s0seed/src/codegen.rs:5786-5787`; `READ_CAP` at
`:90`) inside the S0-emitted S1 process, before any lexing.
**No fixpoint claim:** `SHA256(S1)==SHA256(S2)==SHA256(S3)`
is unverified and false-by-absence (S2/S3 do not exist).
Next unblock (outside this mirror): the driver must obtain
inputs over the per-file READ_CAP (chunked/streamed reads,
or a lockstep READ_CAP relief in both compilers with
another mirror round); whether whole-TU
lex/parse/check/codegen then fits the 16 MiB arena was not
reached and is unknown from this run.

Update 2026-12-12 (READ_CAP 65,536 → 4,194,304 lockstep; reads
unblocked, checker 106 next): `READ_CAP` is now
`4_194_304` (`src/s0seed/src/codegen.rs:94`; oversize compare
`:5796`), mirrored in `cg_readfile_sub`
(`src/s1/codegen.nova:1757` cmp 4194304). The fallback for
non-regular/zero-size/`fstat`-failure files scales with the
constant on both sides — buffer `READ_CAP + 9` = 4194313
(seed `:5816`; S1 `:1782`) and limit `buf + 8 + READ_CAP` =
`buf + 4194312` (seed `:5822`; S1 `:1789`) — so it covers
files up to the full cap (the allocation's spare bytes take
the 1-byte limit probe and the NUL), with the transient
`READ_CAP + 9` bump charge rewound to `align8(len + 16)` after
close (documented at seed `:5745-5750` / S1 header `:1702-1709`).
The unrelated `65536` compare at `codegen.nova:1593` (UTF-8
scalar-width threshold in `cg_printchar_sub`) is unchanged.
`src/s1/main.nova` header/inline comments were updated to the
new regime (no behaviour change; the driver combined-source
cap stays 1,048,576 B). Boundary/parity tests: seed e2e
exactly-cap/cap+1 updated to 4194304/4194305
(`src/s0seed/tests/e2e.rs:604`); new
`tests/test_s1_readfile_parity.py` builds S1 fresh from the
current sources, compiles one `len(read_file(...))` snippet
with both seed and S1, and pins parity for a regular file at
exactly the cap (succeeds, prints `4194304`) and cap+1 (traps
101, no stdout), a FIFO at exactly the cap and cap+1
(non-regular: exercises the fallback buffer end-to-end), and
`/proc/version` length parity (zero-size fallback). Results:
`cargo test --manifest-path src/s0seed/Cargo.toml` PASS
(52 tests: 12 unit + 40 e2e, 0 failed); parity suite PASS
(3 tests, 10 subtests). Rebuilds: `cargo build --release` of
s0seed copied to `build/bootstrap/s0` (1,258,760 B, SHA-256
`7223ed76d501bc55e6fc657cd368668ce01b3da37e01fcc8b899e1c0050f9cb3`,
byte-identical to `src/s0seed/target/release/s0seed`); S1
rebuilt by it from all eight `src/s1/*.nova` (348,864 B total;
`codegen.nova` now 140,719 B, `main.nova` 13,269 B — comment
edits only) is 354,846 B, SHA-256
`1ea6b905a41250f03a36c9198b9f0518033e1bc727c4885cb636995151a92e70`,
`elf_check.py --strict` PASS. Size is unchanged from the
previous S1 (`aa2500d4…e20f`, also 354,846 B): all three
changed immediates were imm32-form before and remain
imm32-form, so no encoding length moves; the hash changes
because the new immediates sit inside S1's own
`cg_readfile_sub` emission code (and the seed's `READ_CAP`).
Fib check: the 285 B fib snippet compiled by the new S1
driver is still 925 B, SHA-256
`6ab5daa8df372d39d3cc7d4d6564d59a1ae2b84676f32e56d69c9edeb122869d`
— byte-identical to before, `elf_check.py --strict` PASS,
runs `fib:`/`55`/`true`/`1`/`5`, exit 0. That is expected:
the fib snippet never calls `read_file`, so
`cg_readfile_sub` is not emitted into its ELF at all
(`want_readfile = 0`); the cap change alters only programs
that read files. (The seed-emitted fib ELF is a different
artifact, 1,271 B / `9fb77f7e…b834b`, as before.) Canonical
fixpoint rerun (`python3 tools/bootstrap_fixpoint.py
--s0 build/bootstrap/s0` plus all eight
`--source src/s1/*.nova`): **FAIL, exit 1** — S0 PRESENT
(`7223ed76…0f9cb3`), S1 PRESENT (`1ea6b905…a92e70`,
354,846 B), S2 NOT-READY (S1 exited 1 building S2), S3
NOT-BUILT; there are no S2/S3 hashes. Manual S2-generation
run shows the rejection the tool does not surface (driver
diagnostics go to stdout): `s1: rejected: checker err` /
`106` / `103810`, exit 1, no output file. Joined-source
offset 103,810 is `codegen.nova` offset 17,372 =
`cg.tmp_hash = pos;` at `src/s1/codegen.nova:521`, inside
`cg_field_in_struct(cg: Codegen, ...)` (`:514`), whose `cg`
parameter is not `mut`: checker 106 is "assign to immutable
(Field roots included)" (`src/s1/checker.nova:39-40`). This
is pre-existing and untouched by this change (neither
`checker.nova` nor that line changed; the seed accepts the
assignment, chunk-mode selfcheck did not surface it) — it
was simply masked before, when the run died at the fourth
read. Progress honestly stated: the lockstep cap raise
unblocks all eight reads, and whole-TU lex+parse of the
348,864 B joined source now completes inside the S1 process
(the checker runs only after a successful parse) — the run
stops at the first strict-checker rejection in codegen
pass 2, before any codegen/arena question is reached.
**No fixpoint claim:** `SHA256(S1)==SHA256(S2)==SHA256(S3)`
is unverified and false-by-absence (S2/S3 do not exist).
Next blocker: checker 106 own-source acceptance (immutable
param field assignment in `cg_field_in_struct`, and any
further 106s behind it), not the read cap.

Update 2026-12-12 (own-source checker 106 closed; codegen
201 next): exactly one 106 site existed in the eight joined
sources — `cg.tmp_hash = pos;` in
`cg_field_in_struct(cg: Codegen, ...)` (`src/s1/codegen.nova`,
then `:521`). Callers checked: `cg_field_rec` (`:548`, two
direct `return cg_field_in_struct(...)` calls) and its sole
caller at `:988`, which does not read `tmp_hash` afterwards
(the side effect is dead today; the duplicated
`cg_field_pos_of` returns the position directly) — preserved
anyway so seed/S1-compiled behaviour is unchanged. Fix form:
a literal `mut cg: Codegen` parameter cannot be used in
`src(S1)` yet — the seed rejects `mut` parameters outright
(probe-verified: "expected identifier, found `mut`";
`s0seed/README.md:278` lists `mut` parameters as absent from
the seed subset, `src/s0seed/src/parser.rs:652` reads the
name first), and S1's own parser discards `mut` in params
(`src/s1/parser.nova:2252` tag-8 skip; the 16-byte param
record has no mut slot) while its checker binds every param
immutable (`src/s1/checker.nova:1999`). The spec-legal,
seed-subset spelling used instead is the codebase's existing
shadow idiom, one added line at the body top
(`src/s1/codegen.nova:515`): `let mut cg: Codegen = cg;`.
The field write goes through the shared record pointer, so
seed- and S1-compiled semantics are identical (probe: seed
prints 42/42 for both direct-param and shadow mutation of a
caller struct; the oracle's value semantics print 42/41 and
trap on the direct form, and accept the shadow form). The
S1 checker is untouched — immutable scalar- and field-param
assignment probes are still rejected 106 by the rebuilt S1.
With that one line the strict checker passes the whole
joined eight-file TU (the driver now reaches the codegen
stage; checker pass 2 is first-error over all fns, so no
further 106 hides behind it). Evidence (seed-built test
drivers before vs after, all outputs byte-identical:
asm-test, lexparse `0/91/0/46`, check `0/103/101`, codegen
935 lines, checkwide 17-case sequence, codegenwide 13 cases,
selfparse/selfcheck on elf+buffer; driver binaries identical
except codegen/codegenwide, which embed `codegen.nova`): fib
via the rebuilt S1 driver is still 925 B / SHA-256
`6ab5daa8…69d`, strict-clean, runs `fib:`/`55`/`true`/`1`/`5`.
Next blocker is codegen 201 at `src/s1/main.nova:216`
(joined-source offset 268,225; the `s` of `s == "-o"`, where
`s` is the `.Ok(s)` match bind from `argv_get(i)` at
`:210-211`): minimal probes through the rebuilt S1 pass for
`let`-bound and parameter `str` equality and for match-bound
`print(s)`/`len(s)`/`let t: str = s; t == "-o"`, and fail
201 only for direct equality on the match-bound `s` —
consistent with the binop gate at `src/s1/codegen.nova:1242`
requiring `cg_ty` 12/13 on both operands while pattern-bind
locals carry no `str` type (the driver's rejection is the
evidence; the gate reading is the consistent explanation).
Canonical fixpoint rerun (`python3
tools/bootstrap_fixpoint.py --s0 build/bootstrap/s0` plus all
eight `--source src/s1/*.nova`): **FAIL, exit 1** — S0
PRESENT (`7223ed76…0f9cb3`, 1,258,760 B), S1 PRESENT
(`8d23aad0…77b`, 354,854 B, `elf_check.py --strict` PASS),
S2 NOT-READY (S1 exited 1 building S2: the codegen-201
rejection above, confirmed by a manual S2-generation run),
S3 NOT-BUILT; there are no S2/S3 hashes. **No fixpoint
claim:** `SHA256(S1)==SHA256(S2)==SHA256(S3)` is unverified
and false-by-absence (S2/S3 do not exist). Next blocker:
codegen 201 on match-bound `str` equality in the driver
(`main.nova:216`), not checker acceptance.

Update 2026-12-12 (match-bind payload types; codegen 201 at
`main.nova:216` closed, 201 at `main.nova:294` next):
`src/s1/codegen.nova` (151,001 B) now propagates payload types
to pattern binds instead of pushing every nested bind at type
0. `cg_pat_collect` (`:3032`) and `cg_pat_test` (`:3092`, level
type/aux packed as `saux*64+sty` to stay within the seed's
6-arg limit) take the scrutinee expr alongside ty/aux and, per
ctor payload / tuple-struct-array element, install
`cg_payload_ty`/`cg_payload_aux` (`:2939`/`:2960`, over
`cg_ctor_arg` `:2900`) resp. `cg_elem_ty`/`cg_elem_aux`
(`:2994`/`:3016`, over `cg_elem_expr` `:2973`) on the bind
local. Sources, in order: a visible ctor construction
(leading-dot tag 33 or non-fn call-form tag 11; payload =
`cg_ty`/`cg_aux` of the matching arg expr, `Ok`/`Some`/`Err`
and user enums alike), a visible tuple/array literal
(element exprs), a known struct aux (declared field type
`param_ty` at the pattern position, for Var and literal
scrutinees alike), and the `argv_get` intrinsic
(`cg_is_argv_get` `:2882`: Ok payload str 12, Err payload i64
4 — the index shape `cg_argv_get` itself emits). Scrutinee
Vars additionally resolve through `cg_unwrap_scrut` (`:2850`)
to the expr stored at locals `+20` (`cg_local_init` `:462`):
immutable lets store their init in `cg_let`, match binds store
their level expr in `cg_pat_collect` (mutable lets store
nothing, so reassignment cannot stale the source; depth-capped
at 64). `cg_ty` tag 34 (`?`) likewise returns the operand's
Ok/Some payload type when known. Unknown payloads still
install type 0 — the fallthrough is unchanged, never guessed:
inner generic types are discarded by the parser (Result/
Option/Array flat codes only; enum variant records carry
payload counts, not types), so payloads of param-, fn-return-
and field-scrutineed Result/Option/enum values whose
construction is not visible remain unknown (probed:
`fn f(r: Result<str,str>)` and `fn f(e: E)` with a str enum
payload still reject 201), and `.Some`/`.None` patterns remain
checker-rejected 110 in strict mode before codegen (the
pre-existing documented gap; codegen-side Some propagation is
implemented but unreachable there). Evidence, probes compiled
and run through the rebuilt S1 driver binary (seed-built, then
the fixpoint tool's S1 — identical SHA-256): let-bound and
parameter `str` equality pass before and after (unchanged);
direct `match argv_get(1) { .Ok(s) => s == "-o" }` was codegen
201 at joined offset 50 before and now compiles and runs
`true`/`false` for `==`/`!=`, `print(s)` now prints `-o` (was
the raw pointer word treated as int), `len(s)`, `s + "!"`,
a `when s == "-o"` guard, and `let t: str = s; t == "-o"` all
run correctly; `Ok("-o")`/enum `.A("-o")`/tuple/struct-field
ctor and Var scrutinees (incl. `let r = argv_get(1); match r`,
`let e = .A("-o"); match e`, `let t = ("-o", 3); match t`,
direct struct literal) now compile and run `true`; mismatches
still reject codegen 201 — argv Ok bind `s == 42` (was silently
accepted as a pointer/int compare before), `Ok(42)` bind
`s == "-o"`, tuple/struct str field `s == 3`, and let-tuple
`s == 3`. One gate-semantics note, pre-existing and untouched:
mixed str/Bytes equality (`Ok(b"hi")` bind `== "hi"`) is
accepted by the `cg_binop` gate (`:1277`, either operand
12/13 on both sides) and runs the streq subroutine. Regression
evidence: fib snippet via the rebuilt S1 driver is still
925 B, SHA-256 `6ab5daa8df372d39d3cc7d4d6564d59a1ae2b84676f32e56d69c9edeb122869d`
— byte-identical, `elf_check.py --strict` PASS, runs
`fib:`/`55`/`true`/`1`/`5`; seed-built codegen driver stdout
unchanged (935 lines, extracted ELF = the same fib hash) and
all 13 codegenwide cases strict-clean with runs matching
expectations exactly (case 5 exit 1 after printing `1`, case 13
trap 101 after printing `1`); `pytest tests/test_s1_readfile_parity.py
tests/test_bootstrap_fixpoint.py` PASS (19 tests, 10 subtests).
Canonical fixpoint rerun (`python3 tools/bootstrap_fixpoint.py
--s0 build/bootstrap/s0` plus all eight
`--source src/s1/*.nova`): **FAIL, exit 1** — S0 PRESENT
(`7223ed76…0f9cb3`, 1,258,760 B), S1 PRESENT
(`1113a4c1…c30f`, 362,978 B, `elf_check.py --strict` PASS,
byte-identical to the manual seed rebuild), S2 NOT-READY
(S1 exited 1 building S2), S3 NOT-BUILT; there are no S2/S3
hashes. Manual S2-generation run shows the rejection the tool
does not surface (driver diagnostics go to stdout):
`s1: rejected: codegen err` / `201` / `281129`, exit 1, no
output file. Joined-source offset 281,129 is `main.nova:294`
col 15, `src = src + chunks[k];` in the driver's join loop:
`chunks` is `Array[str]` (flat code 16, inner discarded) and
`cg_ty` types every Index (tag 22) as i64 (`:1018`), so the
binop gate at `:1277` sees str + i64 and rejects the concat
before any codegen/arena question is reached. **No fixpoint
claim:** `SHA256(S1)==SHA256(S2)==SHA256(S3)` is unverified
and false-by-absence (S2/S3 do not exist). Next blocker:
codegen 201 on str concat with an Array-index operand
(`main.nova:294`), not match-bind typing.

Update 2026-12-13 (Index element types; codegen 201 at
`main.nova:294` closed, S2 builds, S3 blocked by S2 lexer err 20):
`src/s1/codegen.nova` (151,001 → 157,540 B) now types Index
(tag 22) by the base's element type instead of always i64
(`cg_ty`, was `:1018`), mirroring the seed's `infer`
(`src/s0seed/src/codegen.rs:6102-6115`): `Array(e) -> e`,
`Str -> i64` (legacy byte value — `w[1]` prints 98, not char),
`Bytes -> u8` (6). The parser discards `Array<...>` inners
(flat 16 only; `src/s1/parser.nova:508-527`, checker Index
results are Unknown, `src/s1/checker.nova:1095-1111`), so the
element type is recovered where visible by the new
`cg_array_aux_of` (encoding `4000000 + elem_ty*3000000 +
elem_aux` in a let's locals `+16` aux slot, sentinel `4000000`
= captured-unknown; `cg_aux` hides encodings on Var reads,
`cg_aux`(Index) decodes the element aux). Sources: an Array
let's initializer (captured in `cg_let` and mirrored in the
`cg_scan_walk` temp-slot scan — this is what types the mut
`chunks` in `main.nova:198,294`), a visible array literal
(first element with known `cg_ty`), a struct-field value of a
visible struct literal (`obj.items[k]`), and paren/block/slice
of those; whole-variable assignment invalidates the captured
encoding to the sentinel (`cg_invalidate_elem` in `cg_assign`;
element stores keep it). Unknown elements (Array params,
callee results, array fields without a visible literal) type
as 0 — the `cg_payload_ty` precedent — while non-Array bases
keep the legacy i64 result so unknown-base arithmetic is
unchanged. `cg_for_coll` now also takes its loop-var type/aux
from the same encoding (was 0 for arrays). Field `cg_ty` needed
no change: it already returns the declared `param_ty` via
`cg_field_rec` (`codegen.nova:1049-1056`; probes
`p.name + "!"`, `p.n + 1`, nested `o.inner.name + "!"` and
`arr[i].name` passed before and after — the remaining Field
gap is the pre-existing aux-unknown offset fallback, below).
Evidence, probes compiled and run through the rebuilt S1
binary (seed-built): mut-let `src + chunks[k]` concat prints
`abcd` (was 201), immutable `a[1] + "!"` / `a[0] == "x"`, direct
literal `["a","b"][1] + "!"`, field `p.items[1] + "!"` and
`for v in ["a","b"]` str concat all pass (were 201); i64 index
arithmetic (`a[1]+1`, `a[2]*2`, param `Array[i64]`), str-byte
(`w[1]` = 98, `+1`) and Bytes index arithmetic unchanged;
mismatches still reject 201 — `Array[str]` index `+ 1` (before:
silently accepted, printed a pointer+1), `Array[i64]` index
`+ "x"`, str-byte `+ "x"`, Bytes index `+ "x"`. Documented
limitations, all still 201 by design: Array-typed params and
struct params' array fields (inner discarded by the parser),
and a mut array after whole-variable reassignment (encoding
invalidated rather than trusted stale). Regression evidence:
fib snippet via the rebuilt S1 driver is still 925 B / SHA-256
`6ab5daa8…69d` byte-identical, `elf_check.py --strict` PASS,
runs `fib:`/`55`/`true`/`1`/`5`; seed-built drivers unchanged
(asm 274 lines …`3 4 1 0 2`, lexparse `0/91/0/46`, check
`0/103/101`, codegen 935 lines with extracted ELF = the fib
hash, checkwide 17-case sequence exact); all 13 codegenwide
case outputs byte-identical to before the fix;
`pytest tests/test_s1_readfile_parity.py
tests/test_bootstrap_fixpoint.py` PASS (19 tests, 10 subtests).
Canonical fixpoint rerun (`python3 tools/bootstrap_fixpoint.py
--s0 build/bootstrap/s0` plus all eight
`--source src/s1/*.nova`; the S0 release was rebuilt fresh in
a temp cargo target and is byte-identical to
`build/bootstrap/s0`): **FAIL, exit 1** — S0 PRESENT
(`7223ed76…0f9cb3`, 1,258,760 B), S1 PRESENT (`767a3ac9…af3`,
368,209 B, `elf_check.py --strict` PASS, byte-identical to the
manual seed rebuild), **S2 PRESENT** (`2a951778…891b`, 317,078 B,
strict-clean, built by S1 — the first S2 file to exist),
S3 NOT-READY (S2 exited 1 building S3). `SHA256(S1) !=
SHA256(S2)`, so there is no fixpoint regardless of S3.
**No fixpoint claim.** Next blocker: S2 (S1-emitted code)
rejects every input including the fib snippet with
`s1: rejected: lexer err / 20 / 0`, exit 1, no output —
`lex_text`'s packed-src `buf_push` overflow
(`src/s1/lexer.nova:776-785`). Isolation: S1-built lexparse/
check drivers print raw `0x7f…` arena addresses instead of
`0/91/0/46` / `0/103/101`, while tiny S1-built struct-field
(5-field) and packed-buffer probes print correctly; and a
minimal reproducer proves the mechanism — with
`struct A { x, v }` before `struct B { v, y }`,
`fn getv(b: B) { return b.v; }` compiled by S1 prints `5`
(A's `v` position) where the seed prints `77` (B's). Root
class (pre-existing, untouched here): field access on
aux-unknown bases (params and call results whose custom type
name the parser discards) resolves name *and offset* by global
first-match (`cg_field_rec`/`cg_field_offset`,
`src/s1/codegen.nova:597-622`; checker `ck_field` fallback
`src/s1/checker.nova:1250-1254`), which is unsound when
same-named fields sit at different positions — in S2 that is
`Buffer.len`/`err` reached through params/returns inside
`buf_push`/`lex_text`. Own sources contain no `for` loops and
no Bytes indexing, so neither the `cg_for_coll` nor the
Bytes-u8 change can be the cause. Next unblock: struct
identity for param/return-typed values (or a position-safe
fallback) in checker/codegen, then re-measure S1 vs S2.

Update 2026-12-13 (struct identity recovered; S2==S3, S1!=S2):
`src/s1/codegen.nova` (157,540 → 173,042 B) now resolves field
offsets from the receiver struct's own field list only.
`cg_field_rec`/`cg_field_offset` no longer fall back to global
first-match field-name search (`cg_field_anywhere_si` deleted):
an aux-unknown base yields -1 and its callers reject codegen
201 explicitly, never a guessed offset. Identity is propagated
through params/returns/locals/fields the way the Index fix
propagates element types: the parser discards custom type names
(flat code 19 only), so codegen recovers the declared spelling
from the lexer source arena (`cg_aux_at_ty` /
`cg_aux_after_colon` / `cg_ret_ty_pos`, bounded comment-aware
scans from the param/field/let-annotation name end or the fn
signature's `->`), stored in the locals `+16` aux slot at param
push (`cg_fn`, `cg_scan_extra`), annotated lets (`cg_let`,
`cg_scan_walk`), and whole-variable assignment (new
`cg_set_local_aux` in `cg_assign`, mirroring `cg_invalidate_elem`
for Array locals); `cg_aux` gained call results (callee return
spelling), nested fields (`cg_field_ty_aux` over the declared
field type, `*r` deref, const annotations), and Array-of-struct
element aux from declared `Array[Elem]` spellings
(`cg_array_enc_at_ty` in `cg_array_aux_of` for field/param/call
bases). Checker untouched: its `ck_field` global fallback
(`checker.nova:1250-1254`) remains (same Nova source compiled
into both S1 and S2; codegen is now the strict layer). Three
further S1-vs-seed emission bugs surfaced behind the first and
were fixed in the same file to reach S3 generation: (1) labs/
fixes caps `src.len/4+4096` → `src.len/2+16384` (asm err 10 →
codegen 209 on the whole TU once the new helpers grew emission);
(2) u64/u128 semantics in `cg_alu` — add/sub/mul wrap instead
of the signed-overflow trap (seed traps only past 2^64; the
signed trap rejected legitimate high-bit lanes in
`drv_write_elf` packing / `buf_u64_le`), unsigned `div`/`mod`
(`div` instruction, RDX zeroed) and unsigned comparison cc
(B/AE/A/BE) for ty 9/10 (seed traps true u64 overflow; S1 wraps
— documented, same class as i128/u128 in 64 bits); (3)
`cg_writefile_sub` returned the total loaded into RCX *before*
the close syscall (Linux syscalls clobber RCX — 4522956, a
return address, instead of the byte count); the load now
follows the syscall (seed keeps the total in R9). Plus IntLit
emission: magnitudes >= 2^63 saturated through `node_value`
(`buf_u64_le` readback -1, parser lo/hi split truncated the
high half — u64::MAX emitted as 4294967295, which made S2's
own lexer reject literals >= 4294967296 with err 5); tag 4 now
emits the exact imm64 from the token bytes (REX.W + B8 +
lo/hi u32s; small literals keep the imm32 C7 form). Evidence,
probes compiled by seed, S1 and S2 alike (S1/S2 runs identical
in every row): STATUS reproducer (`struct A{x,v}` before
`struct B{v,y}`, `getv(b:B)->b.v`) prints 77 (was 1 under the
old S1; seed 77); Buffer-shaped param/return/assign probe
(`len`/`err` on `Buf{data,len,err,packed}` with a decoy struct
holding `err`/`len` first): seed/S1/S2 all print
42/7/7/42/343/9/7/7 (old S1 printed arena pointers for `err`);
nested probe (`o.inner.v/w`, `makeo().inner.w`, field assign
through a mut let): all 55/66/55/66/66/99/99 (old S1 segfaulted);
array-of-struct probes (`o.items[1].w` via param field,
`xs: Array[Inner]` param / call result / `for`): seed/S1/S2
10/40 and 40/10/30/20/40; unknown-identity probe (struct
payload field access on a `Result<Buf,i64>` param bind, whose
payload type the parser discards): seed compiles (31), S1/S2
reject codegen 201 at the field — the documented
payload-identity limitation, now a rejection instead of a
guess; u64 probes (`(maxu-2)/10`, `maxu`, packing lane 200 at
byte 7, `write_file` return): seed/S1/S2 identical
(1844674407370955161/false/18446744073709551615/4,
14411518807585587200, 5). Regressions (seed-built drivers):
asm-test 274 lines …`3 4 1 0 2`, lexparse `0/91/0/46`, check
`0/103/101`, checkwide 17-case sequence exact, codegen driver
935 lines with extracted ELF = fib hash, codegenwide all 13
cases strict-clean with runs matching STATUS expectations
exactly; `pytest tests/test_s1_readfile_parity.py
tests/test_bootstrap_fixpoint.py` PASS (19 tests, 10 subtests).
Fib via S1 and via S2 both byte-identical (925 B, SHA-256
`6ab5daa8…69d`, strict PASS, runs `fib:`/`55`/`true`/`1`/`5`).
Canonical fixpoint rerun (`python3 tools/bootstrap_fixpoint.py
--s0 build/bootstrap/s0` plus all eight `--source
src/s1/*.nova`; S0 fresh release rebuild byte-identical):
**NO-FIXPOINT, exit 1** — S0 PRESENT (`7223ed76…0f9cb3`),
S1 PRESENT (`6489eab3…6a0b`, 387,579 B, strict PASS),
**S2 PRESENT** (`562df1a0…7f53`, 333,144 B, strict PASS,
built by S1), **S3 PRESENT** (`562df1a0…7f53`, 333,144 B,
strict PASS, built by S2); `SHA256(S2)==SHA256(S3)` but
`SHA256(S1)!=SHA256(S2)` (first divergence at S2). **No fixpoint
claim.** Next blocker: seed-emission vs S1-emission byte
equivalence — S1 (seed-emitted, 387,579 B) vs S2 (S1-emitted,
333,144 B) differ by 54,435 B of emission style for the same
source, while S1-the-compiler is now self-stable (S2==S3).
Closing the fixpoint requires byte-identical seed-shaped
emission in `codegen.nova` (or a frozen S0 whose emission the
S1 codegen replicates), not further front-end acceptance.

Scope honesty (tool note, `tools/bootstrap_fixpoint.py:89-93`): the
driver checks only the SHA-256 conjunct of BS-G4. A full BS-G4 PASS
additionally requires the strict ELF profile (BS-E), the syscall
audit, and corpus-verdict equality — none checked by this tool.

## 1. Commands run

All in `/home/sifr/sifr-dev/Nova`. Audit scratch (concat inputs,
binaries, logs) under `/tmp/opencode/nova-bootstrap-audit/`; nothing
in the repo was changed except this file (`git status` clean
otherwise; `build/bootstrap/` still does not exist).

```sh
cargo build --manifest-path src/s0seed/Cargo.toml
CARGO_TARGET_DIR=/tmp/opencode/nova-bootstrap-audit/cargo-target \
  cargo build --manifest-path src/s0seed/Cargo.toml
python3 tools/bootstrap_fixpoint.py                                # exit 2
python3 tools/bootstrap_fixpoint.py --json                         # exit 2
python3 tools/bootstrap_fixpoint.py \
  --s0 /tmp/opencode/nova-bootstrap-audit/cargo-target/debug/s0seed  # exit 2
PYTHONPATH=src python3 -m oracle src/oracle/examples/hello.nova    # sanity
# §4 concat recipes, each: cat <order> > <tmp>.nova &&
#   <fresh s0seed> <tmp>.nova -o <tmp-bin> && <tmp-bin>
# §3 probes A/B: bootstrap_fixpoint.py --s0 <fresh s0seed> --source ... \
#   --workdir /tmp/opencode/nova-bootstrap-audit/fixpoint-{multi,concat}
```

Fresh S0 = `…/cargo-target/debug/s0seed`, 9,645,360 B,
SHA-256 `e7f8899e1f0e9d0ec16c18c4ae13ab6402b7503f69154b90ac4164d6d4adc2a2`
— byte-identical to the in-tree `src/s0seed/target/debug/s0seed`
build (clean temp-target compile, `Finished dev profile in 2.80s`;
exit 0 both ways). Buildable: **yes** (debug profile, std-only crate,
no dependencies).

## 2. Stage inventory

| Stage | Path (tool default) | Status | Evidence |
|---|---|---|---|
| O0 | `src/oracle` | **PRESENT** | Directory exists (9 Python modules; tool counts existence, BS-O1, excluded from hash BS-O2). Sanity: oracle runs `src/oracle/examples/hello.nova` → `hello`, exit 0. Oracle is an interpreter, not a compiler. |
| S0 | `build/bootstrap/s0` | **MISSING at default path** | `build/bootstrap/` does not exist. Fresh-built `s0seed` exists (above) and is accepted via `--s0` (stage PRESENT, same SHA-256 in run 2) — but it is the pre-freeze seed, not a frozen/BS-G1/BS-G2 S0. |
| S1 | `build/bootstrap/fixpoint/s1` | NOT-BUILT | Blocked by missing S0 (default path) and S1-source. A stage5a-concat candidate binary was built only in `/tmp` audit scratch (307,365 B, §3 probe B) — not canonical `src(S1)`, not a compiler CLI. |
| S2 | `build/bootstrap/fixpoint/s2` | NOT-BUILT | Blocked as S1; in probe B, blocked by failed S2 generation. |
| S3 | `build/bootstrap/fixpoint/s3` | NOT-BUILT | Blocked as S1; in probe B, blocked by failed generation S2. |

### S1 sources per module (`src/s1/*.nova`, 175,958 B / 5,209 lines total)

| Module | File | Present? | Bytes / lines | SHA-256 | State in one line |
|---|---|---|---|---|---|
| buffer | `src/s1/buffer.nova` | yes | 8,625 / 240 | `76d1308ebdd99970e9a38a859b61a338b11276bbcfef69842a1217485fa198bb` | Stage 1a; fixed-capacity only (`buf_new` 282 slots, `buf_big` 1024 slots), no growable allocation. |
| asm | `src/s1/asm.nova` | yes | 14,810 / 540 | `6d6419fc1fc04b259e8890bc84429badee2f0cc1118dd88b0d071008607506fa` | Stage 1a + Stage 5a encodings; label/fixup tables 35 entries (codegen header). |
| elf | `src/s1/elf.nova` | yes | 5,572 / 220 | `2bbb65931fc8e0c8f4506b20667de0e3db3a9ddd32581c8025aac5dc5a180f66` | Fixed-layout strict wrap; output allocated from `buf_big()` (1024 B cap). |
| lexer | `src/s1/lexer.nova` | yes | 44,799 / 1,059 | `e380fbb63ef8cedf63db758e59af58708e65c384fc7a319c25fb3948bf7f2946` | Stage 2 **skeleton**: ASCII idents only, int magnitudes capped at u32::MAX, fixed arenas (src 1024 slots, toks 3072 slots = 128 tokens). |
| parser | `src/s1/parser.nova` | yes | 38,825 / 1,211 | `c181e8fe52d8db199ca3002a8fbb86f3c1f9ddb2d7b667716e09c4665d62f869` | Stage 2/3 **skeleton**: `program := fn_decl*` only; struct/enum/use/type/const decls are errors (1/12); nodes arena 4096 slots = 85 nodes (err 30); params ≤17. |
| checker | `src/s1/checker.nova` | yes | 26,625 / 900 | `994914756f5d9d30e08167ba697769c5a2262420357aac4fead65a555cebcf95` | Stage 3 **skeleton** (codes 101–108); no effects/borrows/exhaustiveness, no struct/enum/use resolution (parser rejects those decls). |
| codegen | `src/s1/codegen.nova` | yes | 36,657 / 1,036 | `5a829c417665a70183da2534725e623377d5d7f46e90822175e68ae73f16bf61` | Stage 5a **skeleton**: i64/Bool core only; ≤6 SysV args; errs 201/205/208–212 (no str values beyond direct print literal, no struct/enum/match/array/widths/>6 args/defer); code arena 1024 B ⇒ code ≤848 B. |
| driver | `src/s1/main.nova` | file yes; **driver no** | 45 / 3 | `66dd8c967ce6eed4f6d777b00c4be3a3e70113f7718dd4e1d806074287b4af92` | Whole contents: `fn main() !{IoWrite} { print("hello"); }`. No argv, no file read, no `-o` publish (blocker B3). The test drivers under `src/s1/tests/` each carry their own `main` and are not `src(S1)`. |

Not present: `src/s1/diag.nova` (planned in `src/s1/README.md` §3
layout, Stage 2+; diagnostics today live in fragment headers).
Module glue: **zero** `pub` lines and zero `use` lines in all
`src/s1/*.nova` (grep-verified) — the root cause of probe A below.
Function/struct/enum counts in the fragments (17–53 `fn` per file,
one `struct` per file, `enum` in lexer/parser) are far beyond the
skeleton parser/checker/codegen capacities above.

## 3. Fixpoint runs — exact NOT-READY / FAIL reasons

**Run 1 (default, also `--json`): exit 2, `NOT-READY`** (mode=orchestrate)

```text
stage O0: PRESENT  path=src/oracle
stage S0: MISSING  path=build/bootstrap/s0  seed compiler binary (BS-S0); none exists yet
stage S1: NOT-BUILT  not built (blocked by missing: S0, S1-source)
stage S2: NOT-BUILT  not built (blocked by missing: S0, S1-source)
stage S3: NOT-BUILT  not built (blocked by missing: S0, S1-source)
missing:
  - S0: build/bootstrap/s0 (S0 seed-compiler binary not found (override with --s0))
  - S1-source: (no path supplied) (no S1 source supplied (pass --source FILE for src(S1), BS-5.1))
```

**Run 2 (`--s0 <fresh s0seed>`, no `--source`): exit 2, `NOT-READY`** —
S0 PRESENT (SHA-256 `e7f8899e…a2a2`, 9,645,360 B); sole missing entry
is `S1-source` (same reason text as run 1). I.e. supplying a buildable
seed alone does not unblock anything: there is no canonical `src(S1)`
invocation yet.

**Probe A (supplementary: `--s0 <fresh>` + `--source` ×8 `src/s1/*.nova`
incl. `main.nova`): exit 1, `FAIL` at generation S1**

```text
S0 exited 2 building S1: codegen error: SV205: fn `buf_new` is private
to module `buffer` (declare it `pub fn buf_new ...`) but is referenced
from module `asm` as `buf_new`
```

First-error only; every cross-fragment reference is behind it (no
`pub` anywhere, §2). S2/S3 NOT-BUILT (blocked by failed generation S1).

**Probe B (supplementary: `--s0 <fresh>` + `--source <stage5a concat>`,
single file): exit 1, `FAIL` at generation S2**

```text
build S1: producer=S0 exit=0 sha256=95a6f9675fdcf89080158411d21f65db19ba1ac915349524050c53e82d740160 (S0 built S1)
build S2: producer=S1 exit=0 (S1 exited 0 but produced no output file for S2)
sha256 S1=95a6f9675fdcf89080158411d21f65db19ba1ac915349524050c53e82d740160
failure: S1 exited 0 but produced no output file for S2
```

The S1 candidate here is the stage5a *test driver* binary (§4): its
`main()` takes no parameters, ignores `-o`/argv entirely, and prints
the embedded-snippet ELF bytes to stdout — so `S1_bin(src(S1))` writes
no artifact. S3 NOT-BUILT (blocked by failed generation S2). Probe B's
S1 SHA-256 equals the §4 stage5a recipe binary SHA-256 (same bytes
under `-o`-first spelling), i.e. s0seed output is argument-order
stable for a single input.

No prebuilt `--s1/--s2/--s3` exist to hash (none supplied; canonical
paths absent), so prebuilt-verify mode was not applicable.

**Canonical NOT-READY reasons, consolidated:** (1) no S0 at the
default path `build/bootstrap/s0`, and the available fresh `s0seed`
is pre-freeze, not a frozen S0; (2) no canonical `src(S1)` list —
the multi-file form fails SV205 (probe A) and only per-test
concatenations compile (§4), with conflicting `main`s (`main.nova`
hello vs four test-driver mains); (3) no S1 compiler binary — the
closest artifact ignores argv/`-o` (probe B, blocker B3); (4) S1
cannot yet compile its own source even if driven: its parser rejects
the struct/enum/use/type/const declarations its own fragments start
with, and its fixed snippet-sized arenas/code caps (§2) are orders of
magnitude below the 175,958 B source tree.

## 4. Concat-recipe compiles (fresh s0seed) — all PASS

Recipes are the header concatenations in `src/s1/tests/*.nova`
(same orders restated in `src/s1/README.md` §6 Stage 5 status),
invoked in the header spelling `s0seed <concat> -o <out>`. Every
driver binary also passes `python3 tools/elf_check.py --strict`
(exit 0). `main-alone` is a supplementary inventory check, not a
concat recipe.

| Recipe | Concat order (after `src/s1/`) | Concat B / SHA-256[:16] | Compile | Binary B / SHA-256[:16] | Run verification |
|---|---|---|---|---|---|
| stage1-asm | `buffer + asm + elf + tests/asm_test_main` | 31,968 / `83325dc34ff381a6` | **PASS** exit 0 | 48,579 / `4f3ebcbd38980c3f` | exit 0, 274 lines; first `0, 25, CODE, …`; last five `3, 4, 1, 0, 2` — matches header expectations (dup-label 3, undefined-label 4, bad-register 1, bad-immediate 0, code-len-after-bad-register 2). |
| stage2-lexparse | `buffer + lexer + parser + tests/lexparse_main` | 93,737 / `ccd894117b64fe96` | **PASS** exit 0 | 221,510 / `be128bae20c9966b` | exit 0; stdout exactly `0 / 91 / 0 / 46` (lexer err, token count incl. EOF, parser err, node count) — header-exact. |
| stage3-check | `buffer + lexer + parser + checker + tests/check_main` | 120,689 / `4fc60e724a339ee5` | **PASS** exit 0 | 250,952 / `b291c43a170b169e` | exit 0; stdout exactly `0 / 103 / 101` (valid / duplicate fn / undefined name) — header-exact. |
| stage5a-codegen | `buffer + lexer + parser + checker + codegen + asm + elf + tests/codegen_main` | 178,607 / `8277ad0b406c1042` | **PASS** exit 0 | 307,365 / `95a6f9675fdcf890` | exit 0, 935 lines; header lines `0,0,0,0,925,127,69,76,70,ELF,…`. Extracted emitted ELF: 925 B / `6ab5daa8df372d39…`, `elf_check --strict` PASS, and running it prints `fib: / 55 / true / 1 / 5`, exit 0 (header-exact). |
| main-alone (suppl.) | `main` only | 45 / `66dd8c967ce6eed4` | **PASS** exit 0 | 358 / `09963a8cb9e38079` | exit 0; stdout `hello`. Proves only that the hello stub compiles — it is not a driver. |

These passes show each fragment *as concatenated by s0seed* is
healthy today. They do not show multi-file `src(S1)` compilation
(probe A), a compiler CLI (probe B), or self-compilation (§2 caps).

## 5. Next concrete unblock steps (ordered)

1. **Install the provisional S0 at the canonical path.** Copy the
   fresh build to `build/bootstrap/s0` (record SHA-256
   `e7f8899e…a2a2`) so default runs find S0-stage PRESENT; keep
   labelling it pre-freeze s0seed, not frozen S0. Exit check:
   `python3 tools/bootstrap_fixpoint.py` then reports NOT-READY
   with `S1-source` as the *only* missing entry (as in run 2).
2. **Canonical `src(S1)`: multi-file `pub`/`use` migration (B2).**
   Add `pub` to every cross-module item in
   `buffer/asm/elf/lexer/parser/checker/codegen.nova` (structs,
   enums, fns referenced from other fragments), add the `use` lines
   the seed's module rules require, keep exactly one `main` (in the
   driver file), and exclude `src/s1/tests/*` mains from `src(S1)`.
   Decide `diag.nova`: create it or drop it from the layout.
   Exit check: `s0seed -o <tmp> src/s1/*.nova` (8 files) exits 0 —
   iterate past probe A's first SV205 (`buf_new`/`buffer`→`asm`)
   until clean; then probe A as written reaches generation S2.
3. **Real file/argv driver in `src/s1/main.nova` (B3, the Stage 2
   exit).** Replace the 3-line hello `main` with the bootstrap
   contract CLI `<s1> -o OUT SRC…`: parse argv, read each named
   input file, run lex→parse→check→codegen→`elf_wrap_checked`,
   publish atomically (temp+rename) with the exec bit, diagnostics
   to stderr, compiler-rejection exit ≠ 101 (pin the Q3 exit map).
   Seed-runtime prerequisites to land in `src/s0seed` first/alongside,
   since emitted Nova programs today have none of this surface:
   an argv intrinsic (`fn main()` takes no parameters; no
   argc/argv intrinsic exists in `src/s0seed/src/codegen.rs` —
   intrinsics are only `len`/`bump_alloc`/`read_file`/`write_file`);
   note `read_file(path)->str` (64 KiB cap/file) and
   `write_file(path,data)` (0644, truncate-in-place — no temp+rename,
   no exec bit) exist but are insufficient alone for atomic publish.
   Exit check: `<S1-candidate> hello.nova -o out && ./out` → `hello`,
   `elf_check --strict` PASS, and probe B's S2 step produces a file.
4. **Front-end widening so S1 accepts its own source (Stage 3 exit).**
   In `parser.nova`: struct/enum/use/type/const declarations (today
   errors 1/12 at the very first decl of every fragment), struct
   literals, `for`/`defer`/`match`/`fail`/`?` as needed by own
   source. In `lexer.nova`/`parser.nova`/`checker.nova`: replace
   snippet-sized fixed arenas (src 1024 slots, toks 128 tokens,
   nodes 85, params 17, checker 282-slot fn/local arenas,
   pool 282 B) with source-sized arenas (seed `bump_alloc` is the
   available mechanism) and pin a recursion-depth cap (B16).
   Dogfood exit check: an S1-front-end driver lexes/parses/checks
   all of `src/s1/*.nova` with err 0 (today the drivers only ever
   process ≤128-token embedded snippets).
   *Status 2026-12-12: lex/parse half done — packed input-sized
   lexer/parser arenas + struct/enum/use/type/const/struct-lit/
   match/for/defer/fail/`?` parsing (probe evidence in §0 above:
   all eight files err 0 chunked across processes; buffer/elf
   also whole-file). Still open in this step: checker arenas and
   checker acceptance (step 5), single-process whole-TU parses
   under the seed arena, and the recursion-depth cap (B16).*
5. **Checker completion (Stage 4).** Effects/borrows/exhaustiveness
   and struct/enum/use resolution (all listed as absent in the
   `checker.nova` header), width lattice (lexer now accepts
   u64 magnitudes; readback saturates ≥2^63).
   Exit check: S1's own checker accepts all of `src/s1/*.nova`
   (dogfood rule) and rejects the seed e2e negative cases.
   *Status 2026-12-12: own-source forms accepted — all eight
   files check err 0 per-declaration-chunked (312 chunks,
   §0 update; strict whole-program mode retained via
   `check_program`, chunk tolerance only in
   `check_program_chunk`). Still open in this step: effects,
   borrows, full exhaustiveness (109 is basic-only), width
   lattice beyond flat codes, and the seed-e2e negative corpus
   — plus single-process combined-TU checking, which the seed
   arena makes impossible today.*
6. **Codegen completion (Stages 5b–5e).** Emit own source:
   struct/enum layouts, `match`, `Result`/`?`/`fail`, array and
   `str`/`Bytes` *values* (today only direct print literals),
   remaining widths, >6-arg stack ABI, defer/drop trap unwinding;
   and lift the hard caps — 1024 B code arena / ≤848 B code in
   `buffer.nova`+`codegen.nova`, 35-entry asm label/fixup tables in
   `asm.nova`, compound assign (unreachable today: parser err 8).
   Per-slice exit checks as in `src/s1/README.md` §6 Stage 5
   (seed e2e ports, oracle differentials, trap fixtures,
   `elf_check --strict` on every artifact).
   *Status 2026-12-12: form acceptance done — struct/enum/
   match/Result/`?`/`fail`/`for`/defer/str values/bitwise/
   shifts/>6-arg stack ABI/char+Bytes basics emit and run
   correctly on 13 pinned snippets (§0 codegen update) plus
   B3 spot checks, fib byte-identical. Still open in this
   step: the hard caps (16 KiB code buffer in `buffer.nova`+
   `codegen.nova`, 512-entry asm label/fixup tables, checker
   arena caps), trap-unwinding of defers, interpolation
   execution (lexer err 11 today), seed-e2e/oracle-diff
   corpus ports, and single-process whole-TU emission sizes.*
7. **Canonical fixpoint rehearsal (Stage 6, labelled S1a).**
   `python3 tools/bootstrap_fixpoint.py --source src/s1/buffer.nova
   … (all 8, sorted)` with S0 installed per step 1: S1:=S0(src),
   S2:=S1(src), S3:=S2(src); iterate on first divergence by
   generation (never vote). Attach the evidence the tool does not
   check: strict-ELF verdicts, syscall audit, corpus equality.
   Any `src(S1)` edit restarts this stage.
8. **Freeze for a PASS claim (B1/B24, parallelisable with 2–6,
   mandatory before claiming BS-G3/G4).** Sign Gate0
   (`NOVA_CONFORMANCE_KEY`, signed manifest), pin S0
   language/toolchain, widen s0seed from narrowed subset to full F0
   with BS-G1/BS-G2 differentials; F1 widening (Stage 7) before any
   full-GRAMMAR BS-G4 claim per `src/s1/README.md` §6 — until then
   report "S1a rehearsal", never "fixpoint PASS".

Reproduce §4 quickly (fresh s0seed from step 1):
`cat src/s1/{buffer,lexer,parser,checker,codegen,asm,elf}.nova src/s1/tests/codegen_main.nova | <s0> - -o <tmp-bin>` equivalently via a temp file, run it, and compare against the table (binary SHA-256 `95a6f967…0160` at audit time).

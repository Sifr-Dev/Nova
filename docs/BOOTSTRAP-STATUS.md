# Bootstrap status — fixpoint audit (2026-12-12)

**Verdict: NOT-READY** (canonical `tools/bootstrap_fixpoint.py` run, exit 2).
No S1/S2/S3 binary exists at the canonical locations, so no SHA-256
fixpoint (`SHA256(S1)==SHA256(S2)==SHA256(S3)`) was or could be checked.
Supplying sources moves the verdict only to **FAIL** (exit 1) for two
exact, distinct reasons (SV205 multi-file, and a test-driver S1 that
produces no `-o` output — §3 probes A/B). This is a rehearsal audit
against the pre-freeze seed, not a BS-G3/BS-G4 result: there is still
no frozen S0 (`src/s0seed` is the narrowed, pre-freeze crate,
`src/s0seed/README.md:9-18`; Gate0 signing is blocker B1 in
`src/s1/README.md` §5).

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
5. **Checker completion (Stage 4).** Effects/borrows/exhaustiveness
   and struct/enum/use resolution (all listed as absent in the
   `checker.nova` header), width lattice beyond the lexer's u32 cap.
   Exit check: S1's own checker accepts all of `src/s1/*.nova`
   (dogfood rule) and rejects the seed e2e negative cases.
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

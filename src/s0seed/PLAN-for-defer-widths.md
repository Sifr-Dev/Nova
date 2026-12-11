# Plan (blocked, not implemented): s0seed `for`/`defer`/integer widths

Status: **PLAN ONLY — no code changed by this document's author.**
Reason: WAIT-coordination blocker (section 1). Implement only after
the enum/`Result` agent's s0seed edits have landed and been
re-verified against the hashes in section 1. This is second
priority after enum/`Result` by instruction.

Scope when unblocked: expand `src/s0seed/` with

1. `for x in <array|range> { ... }` (incl. `lo..hi` and `lo..=hi`),
2. `defer <expr>;` and `defer { ... }`, LIFO per block frame,
   including documented trap-unwind semantics, and
3. integer widths `i8 i16 i32 u8 u16 u32 u64` (plus existing `i64`)
   with checked operations (trap exit 101, never wrap),

each covered by E2E tests in `tests/e2e.rs` style
(`compile_source` -> run ELF -> exact stdout/exit, trap cases pin
exit 101).

Normative sources (verified 2026-12-11): `spec/GRAMMAR.md` §2.3/§4/§5,
`spec/SEMANTICS.md` SM-E2/SM-R3/SM-R4/SM-U1..U4/§4 δ-table/§10,
`spec/BOOTSTRAP.md` §3.1 (rows: Types, Statements),
`spec/SPEC-0001.md` Numerics row, oracle
`src/oracle/interpreter.py` `_exec_block`/`_run_frame_defers`,
Python codegen `src/codegen/compiler.py` `_gen_for`/`_analyze_for`
(for/range only; it has no widths and no defer — see §5.4).

---

## 1. Coordination evidence (why this is a plan, not code)

Observation window 2026-12-11 07:14–07:20 EET (`/home/sifr/sifr-dev/Nova`,
branch `main`, HEAD `97dd353`):

| Fact | Evidence |
|---|---|
| s0seed files not mid-write at check time | Newest s0seed mtimes: `tests/e2e.rs` 07:01:54, `src/codegen.rs` 06:59:35, `Cargo.toml` 06:56:52, `src/lib.rs` 06:54:47, `README.md` 06:53:32. Sizes/mtimes + sha256 identical across snapshots taken ~07:14, ~07:15, 07:20 (1139-case `find -printf` diff empty). No `cargo`/`rustc` s0seed process; no open fds (`lsof` empty). |
| enum/`Result` have **not** landed in s0seed | Working-tree `README.md:117-124,141-150` still lists `enum`/`match`/`Result`/`Ok`/`Err`/`?`/`fail`, `for ... in`, `defer`, widths-other-than-`i64` as **Rejected**. `src/parser.rs:213-217` `OUTSIDE_SUBSET_IDENTS` still rejects `for`, `in`, `match`, `enum`, `defer`. No `EnumDecl`/`Result` in `src/parser.rs` `Ty`/`Program` (parser.rs:34-48, 205-208) or `TyKind` (codegen.rs:81-88). |
| Same files required by both workstreams | This plan touches `src/parser.rs` (`Ty`, `Stmt`, `count_lets_*` consumers), `src/codegen.rs` (`TyKind`, `FnCtx`, `gen_function`/`gen_block`/`gen_stmt`/`gen_binary`/`gen_alu`/`infer`/`gen_print`), `src/lexer.rs` (keywords), `tests/e2e.rs`, `README.md` — exactly the enum/`Result` agent's files. |
| Tree otherwise active | Non-s0seed Nova files changed throughout the window (e.g. `src/checker/__init__.py` 07:14, `src/oracle/ast_nodes.py` 07:20). s0seed quietness therefore does not prove the enum agent finished; it may be in its research phase before first write. |

Hashes at block time (re-verify before implementing; any change =
enum agent landed, rebase this plan onto its `Ty`/`TyKind`):

```
24d48971ffedad7dff2c2c88e12f1417d934b6bf1f0ddb25b0d48b12bb1db81b  src/asm.rs
a2cedec35d90a78ab6b6837aa62a4c0c25a873529b5403b1e521fdcb88867d7f  src/codegen.rs
d0fb8c1dfde0944ee5bedc26605ba0756cf82c54fa906402a0051830d8a3b15e  src/elf.rs
349a577bcd10792f9292b3f3a3d55ddcef24b57744c385e4443fa4dabdaef12e  src/lexer.rs
c621f7cfbdb1c8691ca47d262baf6e795b91026d8dd14e0da10f46b4ed259ce1  src/lib.rs
49d32089781e80c3ce19691af359a3ed71c1c9f39fc39f15b9c7e1ef2f5d2f5b  src/main.rs
2c1364401b790413de1454e2451bbe0f52d9ef0bb95b12765d2b5308cebc07a6  src/parser.rs
85e97b4fff4bd40e8a8298aa39adda4a7523724a0c810456786085a857d45fc7  tests/e2e.rs
```

Unblock condition: enum/`Result` s0seed edits committed/landed
(`git status -- src/s0seed` understood, hashes above superseded by
enum agent's), then implement §3–§5 in order widths -> for -> defer
(smallest blast radius first; defer last because it changes every
exit path, including the ones enum/`?`/`fail` will add).

## 2. Current s0seed architecture (anchors for the implementer)

- `src/lexer.rs:17-62` `Kind`: no `For`/`In`/`Defer` tokens
  (`for`/`in`/`defer` lex as `Ident`, rejected in parser).
  `DotDot`/`DotDotEq` already tokenised (slices). Int magnitude cap
  `MAX_MAGNITUDE = 2^63` (lexer.rs:123); suffixes already rejected.
- `src/parser.rs:34-48` `Ty::{I64,Bool,Unit,Str,Array,Other}`;
  `:97-119` `Stmt::{Let,Assign,Return,While,Break,Continue,ExprStmt}`;
  `:151-202` `Expr` (no `Range`). Block dispatch `parse_block`
  `:422-486`; `parse_while` `:535-540`; `parse_ty` `:369-420`;
  `-9223372036854775808` fold `:658-676`; slice `..=` rejected
  `:725-728` (must **not** break when adding range `..=` — slices
  stay rejected, ranges in `for` accept it; different productions).
- `src/codegen.rs:81-88` `TyKind::{I64,Bool,Unit,Str,Array,Struct}`;
  `resolve_ty` `:90-111`; `VarInfo`/`FnCtx` `:167-182`
  (`loops: Vec<(break,continue)>`, single `ret_label`);
  frame sizing by `count_lets_block` `:209-260` +
  `gen_function` `:476-515` (`scratch_end = total_slots*8`, slots
  monotonic — `next_slot` never decreases, `gen_block` `:517-532`
  only truncates `vars`); `gen_stmt` `:534-662` (`Return` jmps
  `ret_label` directly `:619-621`, `While` `:623-636`,
  `Break`/`Continue` jmp `loops.last()` `:637-652`);
  `gen_binary`/`gen_alu` `:1161-1285` (checked i64: `jo`->trap,
  div0, `MIN/-1`); `infer` `:1717+`, `block_tail_ty` `:1920+`
  (simulated ctx — must learn any new binding forms);
  `gen_print`/`gen_print_int` `:1612-1708` (signed itoa, unsigned
  `div_r64` loop — `i64::MIN` handled by neg-then-unsigned-divide).
- Trap path today: every check `jcc`/`jmp TRAP_LABEL` -> stub at
  `compile()` `:418-422` exits 101 immediately. **No unwinding
  exists.** This is the central defer constraint (§4.3).
- Runtime representation (README.md:91-106, codegen.rs:7-25):
  every value one 8-byte slot; `str`/`Array[T]`/struct are arena
  pointers (aliasing); `Array` header `[+0]=count`, elements at
  `[+8+8*i]`; RBX=arena cursor, R12=arena end, R13-R15 scratch.
- `src/asm.rs` inventory: only 64-bit ops plus
  `movzx_r64_r32` `:347`, byte load/store `:356-399`,
  `shl_r64_imm` `:288`, `div_r64` (unsigned) `:307`,
  `idiv_r64` `:310`, `cqo` `:321`, `setcc` `:337`.
  **No** `movsx`, no 8/16/32-bit ALU, no rotate, no user `call`
  of data pointers. Widths must be emulated in 64-bit (§3.3).
- Tests: `tests/e2e.rs` `run_source`/`assert_run` `:32-72`,
  trap pinning in `checked_arithmetic_traps_101` `:196`,
  rejections in `rejects_outside_subset` `:442`.
  Examples: `examples/{hello,fib,structs,arrays,strings}.nova`.

## 3. Integer widths `i8 i16 i32 u8 u16 u32 u64` (implement first)

### 3.1 Types and representation invariant

Add `Ty::Int { signed: bool, width: u8 }` (widths 8/16/32/64;
keep `Ty::I64` as alias/no-op or migrate it — prefer
`Ty::Int{signed:true,width:64}` internally once enum agent's `Ty`
changes are known) and `TyKind::Int { signed, width }` replacing
plain `I64` in codegen. Reject `i128`/`u128` fail-closed
(outside task scope; SPEC-0001 lists them, seed stays narrowed).

**Invariant (the whole design):** a value of width `w` in any
slot/register/element/field is stored canonicalised in 8 bytes:
signed widths sign-extended from bit `w-1`, unsigned zero-extended
from bit `w-1`. Every producer (literal, op result, call arg/ret,
array/struct element load+store, conversion) normalises; every
consumer may assume canonical form. This keeps the 8-byte slot ABI
and SysV register passing unchanged — no ABI break, no per-width
slot sizes, struct/array layout `[+8*i]` unchanged.

Ranges: `i8 -128..=127`, `i16`, `i32`, `u8 0..=255`, `u16`, `u32`,
`u64 0..=2^64-1`, `i64` as today. `u64` canonical bits may exceed
`i64::MAX`; signed `idiv` must never touch unsigned operands (§3.3).

### 3.2 Syntax and typing (light, seed-style)

- Grammar: type names are ordinary identifiers (GRAMMAR §2.3);
  add to `parse_ty` (parser.rs:413-419) and reserved struct-name
  list (codegen.rs:125-129). No literal suffixes (already lexed
  away/rejected). No `isize`/`usize` (reject as `Other`).
- Literal typing by expected type (SPEC-0001 Numerics,
  GRAMMAR §2.3): unconstrained literal defaults `i64`; a literal
  in an annotated position (`let x: u8 = 255`, param/return/
  field/array-elem of known type) must fit that type else
  **compile error** (not trap). Implementation: thread an
  expected `TyKind` into the existing checks — `Stmt::Let`
  annotation check (codegen.rs:568-579), arg check (`gen_call`
  `:1474-1490`), return check (`:598-607`), array-literal homogeneity
  (`gen_array_lit` `:1072+`, `infer` ArrayLit). Special-case
  `Expr::Int` against expected width instead of the current
  `inf != vty` rejection (today `let x: u8 = 1` would fail both
  parse (`Other`) and check; after change it must pass if in range).
  `-128` for `i8`: parser unary-minus fold (parser.rs:658-676)
  produces `Int(-128)` i64 — range-check that folded value against
  target width at the same sites; bare `128` into `i8` is a compile
  error even though it fits i64.
- Conversion call `u8(255)` / `i32(x)` (GRAMMAR §2.3): support as
  checked conversion in `gen_call`/`infer` only for the 7 new
  widths + `i64`: evaluate operand, range-check to target
  (trap 101 if out of range — it is a runtime conversion, cf.
  oracle `reshape_checked` precedent), normalise, result type =
  target. Reject conversion calls on aggregates/`Bool`/`str`.
  Decide vs enum agent: if enum lands `Ty::Enum` payloads first,
  conversions of enum payloads normalise on construction (below).
- Binary ops: both operands must infer to the **same** `Int`
  width/signedness (seed light-typing: when both inferable and
  unequal -> compile error; an `Int` literal operand adapts to the
  other operand's width if in range, else compile error);
  result type = operand type. `Bool` arithmetic stays rejected
  (codegen.rs:1217-1223). Comparisons: signed compare if signed,
  unsigned (`CC_B/CC_AE/CC_BE/CC_A`) if unsigned — one place that
  must know signedness is `gen_alu` comparisons `:1260-1279`.
  Compound assignment (`+=` etc.) follows the place's type.
- Defaults: `infer(Expr::Int(_)) -> i64` unchanged;
  `let x = 5;` stays `i64`. `print` of any width prints its
  mathematical value (§3.4).

### 3.3 Checked operations (never wrap; trap 101)

All arithmetic in 64-bit registers with canonical inputs, then
range-check, then normalise. Per op (`gen_alu` `:1229-1285`
becomes width-aware; add helpers `gen_range_check_int(ty)`,
`gen_normalize_int(ty)` in codegen.rs, using existing
`cmp_r64_imm`/`jcc`/`TRAP_LABEL`; add `movsx` equivalents by
shift-pair: sign-extend = `shl x,(64-w); sar` — needs
`sar_r64_imm` in asm.rs (only `shl` exists) — or `movzx`+fixup;
zero-extend = `and_r64_imm` mask, `w=64` is no-op):

- `+`/`-`: 64-bit op + `jo` trap catches i64 overflow; then check
  result in `[MIN_w, MAX_w]` (signed) / `[0, MAX_w]` (unsigned)
  via `cmp`+`jcc` to trap. For `w<=32` the i64 `jo` never fires
  spuriously because canonical inputs are small — correct.
  `u64`: unsigned overflow = carry/borrow — asm has no `adc`/`sbb`;
  emulate: `a > MAX-b` check before add (or test result < a).
- `*`: for `w<=32` signed/unsigned, product of canonical inputs
  fits i64/u64 exactly (`(2^32-1)^2 < 2^64`); range-check then
  normalise. For `i64` keep `imul`+`jo`. For `u64`, check
  `a != 0 && (a*b)/a != b` using unsigned `div_r64` (zero RDX
  first) or `high reg != 0` via mul widening — needs new asm
  helper (`mul_r64` -> RDX:RAX); pick check-before-multiply to
  avoid new asm: `a > u64::MAX / b` (b!=0) with one `div_r64`.
- `/`/`%`: divisor 0 -> trap. Signed: `MIN_w / -1` -> trap
  (generalise current i64 check `:1247-1252` per width).
  Truncating (`cqo`+`idiv_r64` signed; `xor RDX`+`div_r64`
  unsigned for `u*`, **mandatory for `u64`** since values may set
  bit 63). Quotient range-checks itself except `MIN/-1` (trapped);
  remainder sign follows dividend (SEMANTICS δ table).
- Unary `-`: operand `MIN_w` -> trap (generalise; also currently
  only i64 `-(MIN)` traps via `jo` after `neg`? verify — gen via
  `infer` Unary path); unsigned negation: `0-x` then range-check
  traps for any `x != 0` (correct: `-x` unrepresentable in `u*`).
  `!` stays Bool-only.
- Shifts/bitwise: **out of scope** — s0seed lexer/parser has no
  `<<`/`>>`/`&`/`|`/`^` operators at all today; do not add here.
  (If enum agent adds them, apply SEMANTICS δ<< : shift amount
  `0 <= s < width` else trap 101.)
- Stores: normalise before store in `gen_assign` (var `:672+`,
  field, index), struct-lit fields, array-lit elements, call
  args, returns, loop-var binding (§4), enum payload construction
  (post-enum). Loads need no normalise if invariant holds, but
  array/struct element loads through `bump_alloc` raw memory must
  trust producers only — document invariant in codegen header.

### 3.4 `print`, limits, tests

- `gen_print_int`: signed widths reuse it (canonical sign-extended
  value, existing neg+unsigned-div works). `u64` (only width whose
  canonical form can be negative as i64): branch to unsigned itoa
  (skip sign handling, `div_r64` loop already unsigned — parameterise
  `gen_print_int(ctx, signed: bool)`). `u8..u32` zero-extended
  print correctly via signed path.
- Compile-reject tests: `let x: i8 = 128;`, `let x: u8 = -1;`,
  `struct S { f: i128 }`, mixed-width `i32 + i64` (both annotated),
  `u8(256)` is **runtime trap**, not compile error — pin distinction.
- E2E run tests (new `widths_match_expected` + trap cases):
  boundary prints (`i8 -128/127`, `u8 255`, `u64::MAX` via
  `u64(18446744073709551615)`? — literal magnitude cap is 2^63 in
  lexer; `u64` max needs hex literal `0xffffffffffffffff` which
  exceeds cap -> either raise lexer cap to `u64::MAX` with parser
  range-check per target (preferred: lex `u64`, check at typing
  sites; `-2^63` fold remains special) or construct via arithmetic
  `u64(0) - u64(1)` wraps-check -> traps, so use hex. Decide and
  pin), overflow traps per width (`i8 127+1`, `u8 255+1`,
  `u32` mul, `u64` add, `i16 -128 / -1`... via vars to avoid
  const-fold), div0 trap, `MIN/-1` trap, division truncation signs,
  comparisons signed vs unsigned (`u64` value > i64::MAX compares
  greater than `u64(0)`), array/struct fields of width types,
  conversion-call success+trap, default-i64 literals unchanged.

## 4. `for x in e { B }` (implement second)

### 4.1 Syntax

`for-stmt = "for" pattern "in" expression block` (GRAMMAR §4),
block-statement (no `;` after). Seed narrowing: pattern is a
plain identifier only (no destructuring — consistent with `let`).
Lexer: add `For`/`In` keywords to `Kind` + `describe()`
(lexer.rs:73-121) and keyword table; remove `"for"`,`"in"` from
`OUTSIDE_SUBSET_IDENTS` (parser.rs:213-217). Parser: dispatch in
`parse_block` match (parser.rs:434 alongside `While`), new
`Stmt::For { var: String, iterable: Expr, body: Block }`;
`parse_for` mirrors `parse_while` (`:535-540`) plus `in`.
Iterable expression must not be brace-headed at outermost level
(GRAMMAR §4 note) — existing `parse_expr` naturally stops at the
body `{` for ident/array/map forms; reject `Expr::Block`/
struct-lit outermost explicitly to keep errors clear.

Ranges: add `Expr::Range { lo: Box<Expr>, hi: Box<Expr>,
inclusive: bool }` parsed **only** as the for-iterable (and
rejected elsewhere at codegen, like a slice in value position):
in `parse_for`, parse `parse_or`-level bound, if `..`/`..=` then
bound, else whole expr is the iterable. Do not add range to
general `parse_expr` precedence (would break slice parsing
`:697-736` and block-tail parsing). Bounds are required in seed
(`..hi`/`lo..` with missing bound rejected in `for`, unlike
slices) — document divergence; full GRAMMAR allows omitted bound
(meaning depends on type) — narrowed to explicit-both.

### 4.2 Semantics (seed-narrowed from SM-R3 / Python `_gen_for`)

- Iterable evaluates **once**, left-to-right, before iteration 1
  (SM-E2 `for p in e`): array pointer cached in hidden slot; array
  length cached in hidden slot at evaluation (mutations of the
  array through the alias are visible element-wise; header-length
  mutation is impossible in seed since length is not assignable —
  caching is therefore observationally safe). Range bounds
  evaluate once (lo then hi) into hidden slots; `..` empty iff
  `lo >= hi`, `..=` empty iff `lo > hi`; no step, no descending.
- Loop variable: fresh binding per iteration (seed: one fixed
  slot re-bound each iteration, `vars` pushed per body block via
  `gen_block` truncate — slot reuse across iterations is safe
  because seed slots are never reused within a frame, §2).
  Type: element type for arrays (infer via `infer(iterable)` ->
  `TyKind::Array(e)`), `i64` for ranges (bounds must infer `i64`
  or literal-adaptable Int; width-typed bounds: loop var takes
  bound type if both bounds share it — defer to widths §3:
  implement range over any single Int type, var = that type,
  increment checked in that type per §3.3 except the inclusive-
  max termination rule below). Immutable binding
  (`mutable: false`, like `let`) — pin in tests (assign to loop
  var = compile error). Shadowing an outer name works via
  `vars` rev-lookup (codegen.rs:184-196); restore after loop.
- `break`/`continue`: push `(break_label, inc_label)` on
  `loops` (codegen.rs:181) — **continue targets inc, not cond**
  (unlike `while` `:630`). Body is a block frame: per-iteration
  locals/defers pop at iteration end (§5), stack depth constant.
- Increment: array `idx += 1` unchecked-64 is safe (idx < len <=
  arena bound, cannot overflow i64 in practice — still use plain
  `add_r64_imm`+`cmp` vs cached len, mirror Python `_gen_for`).
  Range counter increment: **checked in loop-var type** with the
  termination exception — for `..=hi` where the counter reaches
  `hi` (incl. type MAX), exit **before** incrementing; for `..hi`
  the counter `== hi` exits at cond, so increment only runs when
  `cur < hi <= MAX`, but `cur+1` can still overflow narrower
  types when `hi == MAX_w` and `cur == MAX_w-... ` — precisely:
  run cond check, body, then if `inclusive && cur == hi` jump end,
  else checked-inc (trap only on genuine overflow, unreachable
  given cond+exception guard for `..`, reachable-never for `..=`).
  Python `_gen_for` incs unchecked (wraps at i64::MAX) — do not
  copy that bug; pin `for i in 9223372036854775805..=9223372036854775807`
  terminates printing all three.
- Reject fail-closed: iterable not array/range (e.g. `str` —
  chars iteration is stdlib, not seed; `Bool`, struct, call
  returning non-array per `infer`), range bound aggregate/Bool,
  range used as value anywhere else, `for` var named as struct
  (same check as `let` `:542-546`).

### 4.3 Codegen and frame accounting

Hidden slots (array ptr, len/idx, range end) must be counted by
`count_lets_*` (codegen.rs:209-260) — add `Stmt::For` arm:
`+3` array form (ptr+idx+len) or `+2` range form (counter is the
loop-var slot, +end) plus loop-var `+1`, plus body lets. Getting
this wrong overflows `scratch_end` (print-int buffer at
`-scratch_end` `:1673`) into live slots — add a test with
`print` inside `for` after many lets. Implementation following
Python `_gen_for` shape but in seed conventions (labels via
`new_label("__s0_L")`, header load at `[ptr+0]`, element load
`[ptr+8+8*idx]`, range compare `CC_GE` exclusive / `CC_G`
inclusive — signed; unsigned variant jumps per §3 signedness).
`block_tail_ty` sim-ctx (`:1920+`) and `count_lets_expr` need
`Range` arms (0 lets in bounds counted via subexprs).

### 4.4 Tests (new `for_matches_expected`)

Array sum/max, empty array, nested `for`, `break`/`continue`,
range `0..5` sum=10, empty ranges both forms, `..=` inclusive
boundaries incl. i64::MAX case above, loop-var shadow+restore,
assign-to-loop-var rejected, non-iterable rejected, range-as-value
rejected, mutation of array elements during iteration visible via
alias, `print` inside loop (frame-accounting pin), `for` inside
`fn` called recursively (slots are frame-local — trivially true,
pin anyway).

## 5. `defer` (implement last; hardest)

### 5.1 Syntax and registration semantics

`defer expr;` (simple statement, `;` required) and
`defer { block }` (block statement, no `;`) — GRAMMAR §4.
Parser: `Stmt::Defer(DeferBody)` where body is `Expr` or `Block`;
dispatch in `parse_block` before generic-expr arm; remove
`"defer"` from `OUTSIDE_SUBSET_IDENTS`. `defer` as a value
identifier elsewhere stays rejected.

Semantics (SM-R4, oracle `_exec_block`/`_run_frame_defers`):
nothing evaluates at the `defer` statement; the body evaluates at
pop time, LIFO per block frame, on **every** exit from that frame
(fallthrough, tail, `break`, `continue`, `return`, and trap —
§5.3). Captures are place identities, not values: in seed,
places are fixed `[rbp-slot]` slots allocated monotonically
(§2), so capture-by-slot is exact — a deferred body reading
`x` observes mutations after registration, and assignment to `x`
inside the body writes the same slot. Name resolution must be
the registration-time binding: with the inline design (§5.2) the
compiler must snapshot the `vars` mapping (name -> slot/type/
mutable) at registration and use it when emitting the body at
exit, because by exit time inner bindings may shadow. (Seed
slots are never reused, so a stale snapshot can never alias a
different variable — the snapshot is sound.)

Restrictions (compile errors, SC-P5): defer body must not contain
`return`/`break`/`continue` targeting outside the defer body
(loops wholly inside the defer body are fine), nor (post-enum)
`fail`/`?` escaping. Effect atoms of the body charge to the
enclosing fn (seed effects are unenforced — note only).
A `let` inside a defer block is scoped to that block.

### 5.2 Normal-exit implementation: inline-at-exit

Recommended seed design (no runtime stack needed for structured
exits): `FnCtx` gains `defer_frames: Vec<Vec<DeferEntry>>`
(parallel to blocks; entry = body AST + vars snapshot).
`gen_block` pushes a frame on entry, pops on exit — after all
exit paths pass through it. Emission points, innermost-first:

- Fallthrough/tail: after stmts (+ tail expr, §5.4 sealing), emit
  frame bodies in reverse order, then truncate `vars`.
- `return e`: evaluate `e`, store to a hidden return-value slot
  (one per fn, counted in frame size), emit all live frames'
  defers innermost->outermost LIFO, load slot to RAX, jmp
  `ret_label`. (Today `Return` jmps directly `:619-621`.)
- `break`/`continue`: emit defers of frames inside the target
  loop iteration (frames pushed since that loop's
  `loops` entry — track frame depth alongside `loops`), then jmp.
- Loop iteration end (`while`/`for` bodies are blocks): handled
  by `gen_block` fallthrough; `continue` handled above; body
  locals' defers run before next cond evaluation (SM-R3).

All jumps that today bypass `gen_block` epilogues must be routed
through a helper `gen_unwind_to(ctx, frame_depth)` emitting the
intervening defer bodies. `gen_block`'s tail handling
(`want_tail`) composes: defers registered in the tail's inner
blocks belong to those blocks and run inside them.

### 5.3 Trap unwind (documented semantics + seed decision)

Full semantics (SEMANTICS SM-U1..U4, oracle `_run_frame_defers`):
on trap, remaining defers run LIFO to completion, cannot
recover/resume/substitute the outcome; a trap inside a defer
during a *normal* unwind converts the outcome to trap and the
**remaining** defers still run; a second trap during a trap
unwind is double-panic abort (process exits 101 immediately, no
further entries run — oracle simplifies: clears the frame).

Seed reality: traps are direct jumps to a global stub
(codegen.rs:418-422 `__s0_trap`); there is no frame chain to walk
and RBP chains are not maintained for unwinding. Two honest
options — pick (a) for this expansion, document (b) as deferred:

(a) **Narrowed (recommended now):** inline defers run on all
structured exits (§5.2); a hardware-style trap (overflow, bounds,
IO) exits 101 **without** running pending defers. Document in
README as a narrowed divergence from SM-U1 (same pattern as
existing documented divergences, e.g. `{` literal in strings).
Trap *inside* a defer body on a structured exit likewise exits
101 immediately, skipping later defers — document as divergence
from SM-U1-co
...[truncated 7370 chars]
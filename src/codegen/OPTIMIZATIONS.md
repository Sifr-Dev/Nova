# Codegen optimisation levels (-O0 / -O1) and cost model

This note documents the two optimisation levels of `src/codegen`
(`compiler.py`), what -O1 does and deliberately does not do, the
cost model behind the choices, and the measured effect. Numbers
come from `bench/compare_codegen.py` (regenerating
`bench/CODEGEN-RESULTS.md`); see that file for methodology,
caveats, and raw samples.

## Enabling

```python
from codegen import compile_source
elf_o0 = compile_source(src)                  # historical naive codegen
elf_o1 = compile_source(src, opt_level=1)     # folding + peepholes
```

```sh
python3 -m codegen prog.nova -o prog          # -O0 (default)
python3 -m codegen prog.nova -O1 -o prog      # -O1
```

`-O0` is the default and produces the historical naive emission
(stack slots, `push`/`pop` spills), with two corrections that are
also in effect at -O0 (see "Bugfix" below). The legacy literal
path (`CompiledProgram`) ignores the level: its output payload is
already exact.

## What -O1 does

Two local, semantics-preserving rewrites, applied in
`_GeneralCompiler` (`compiler.py: _gen_expr`, `_gen_binary`):

1. **Constant folding** (`folding.py: fold_expr`, pure AST -> AST),
   applied to every expression as it is generated:
   * literal arithmetic/comparison/logic/unary folds
     (`(1 + 2) * (3 + 4)` -> `21`), with *checked* i64 semantics:
     only in-range results fold; division truncates toward zero
     (like `idiv`, not Python floor division); overflowing
     `+`/`-`/`*`, `/`/`%` by zero, `INT64_MIN / -1`, and
     `-INT64_MIN` are **left unfolded**, so the emitted runtime
     trap (exit 101) fires exactly as at -O0;
   * algebraic identities that keep the non-literal operand
     evaluated exactly once: `x + 0`, `0 + x`, `x - 0`, `x * 1`,
     `1 * x`, `x / 1` -> `x` (none of these can overflow, so no
     trap is created or removed); `x * 0` / `0 * x` -> `0` only
     when `x` is pure (variable/literal) -- a call is never
     dropped, so `f() * 0` still calls `f()`;
   * short-circuit folds only where runtime semantics already
     skip evaluation: `false && rhs` -> `false`,
     `true || rhs` -> `true`; `true && rhs` -> `rhs` only when
     `rhs` is already 0/1-valued (otherwise the result would lose
     boolean normalisation, e.g. `1 && 5` is `true`, not `5`);
   * `if` with a literal condition selects the taken branch
     (as a block expression, so block statements/effects and
     `let` scoping are preserved).
2. **Binary-op peepholes** (left operand still generated first):
   * immediate RHS for `+`/`-` (imm32 range) uses `add`/`sub`
     immediate forms; comparisons use `cmp` immediate;
   * simple RHS (literal, variable, `-var`, `-literal`) is loaded
     straight into RCX after the left operand instead of spilling
     the left value with `push`/`mov`/`pop`;
   * every peephole preserves the overflow-trap check (`jo` to the
     shared exit-101 block) that the register-register forms emit.

Everything else is unchanged: locals stay in `[rbp - slot]` stack
slots, results flow through RAX/RCX, no inlining, no loop
transforms, no strength reduction (the loopsum loop is *not*
turned into a closed form; it still executes per iteration).

## Cost model

The MIR-side inline cost model lives in `src/mir/optimizer.py`
(`binop` = 1, `call` = 10, `effect` = 15, ...; thresholds 25 at
-O1 / 75 at -O2). That module is analysis-only by design and the
ELF codegen consumes the checker AST, not MIR, so the codegen
cost model here is stated in emitted instructions, per binary
operation (excluding generation of the operands themselves):

| shape | extra instructions beyond operands + op | notes |
|---|---|---|
| -O0 (all ops) | `push`, `mov rcx,rax`, `pop` (+ `mov rcx,imm` for a literal RHS) | left spilled while RHS evaluates (RHS may call) |
| -O1 imm `+`/`-`/cmp | `jo` trap check for `+`/`-`, none for cmp | ALU-immediate, no RCX round-trip |
| -O1 simple RHS | 1 load into RCX | no spill; load happens after the left operand, so a left-side call cannot have changed the value (callees cannot mutate this frame's slots) |
| -O1 folded | 0 (a single `mov` for the literal result) | the whole operation disappears |
| -O1 identity (`x + 0` etc.) | 0 | operation disappears, `x` generated once |

For the loopsum inner loop (`s = s + i; i = i + 1;` plus the
`i <= n` test), -O1 removes, per iteration: the `push`/`pop` pair
and RCX copy for `s + i` (simple RHS `i`), the `push`/`pop`, RCX
copy and immediate load for `i + 1` (immediate form), and the
`push`/`pop` pair for the loop test when its RHS is simple. The
loads/stores of `s` and `i` in their stack slots remain.

## Rejected / deferred alternatives

* **Register-resident loop variables** (e.g. keep `i`/`s` in a
  register across the loop): rejected as too risky for this
  codegen's shape. Caller-saved registers are clobbered by every
  call and by the `print` itoa sequence; callee-saved registers
  (RBX, R12-R15) would require save/restore in every prologue/
  epilogue plus a whole-program guarantee that no emitted path
  (including future extended-subset code) clobbers them, correct
  handling of shadowed `let`s, recursion activations, and
  break/continue edges. The expected win is also bounded: the
  slots are L1-resident and the dominant remaining costs are the
  per-operation trap checks and branches, not the loads. Left as
  future work behind a register allocator, not a peephole.
* **`setcc` for comparisons**: the assembler's `setcc_r64` zeroes
  its target with `xor` *before* `setcc`, which destroys the
  comparison flags it would read. The branch-pair sequence
  (`mov` does not affect flags) is therefore retained.
* **Call arguments loaded directly into SysV argument registers**:
  only safe for a suffix of simple arguments; an earlier argument
  register would be clobbered by a later argument's call. Not
  worth the partial pattern for loop-dominated code.
* **Swapping evaluation order** (simple left, complex right):
  needs a swap back for non-commutative ops; no instruction-count
  gain over the spill.
* **Wiring a MIR optimisation pass into codegen**: there is no
  MIR->ELF path today and `src/mir/optimizer.py` is explicitly
  analysis-only; the AST-level fold in `folding.py` is the honest
  wiring point. MIR constant folding can be added there when/if
  codegen consumes MIR.

## Bugfix found while implementing -O1

At -O0, `||` with a truthy left operand evaluated to `0` (the
shared `&&`/`||` emission jumped to the load-0 label); the truth
table was `1||0=0, 0||1=1, 1||1=0, 0||0=0`. The oracle-correct
fold (`true || rhs` -> `true`) disagreed with -O0, exposing the
bug. `||` now branches to a load-1 label on either truthy side
(`&&` emission is unchanged), at both levels. Pinned by
`TestOptLevelRun.test_or_short_circuit_matches_oracle_at_both_levels`.

## Measured effect

From the latest `bench/compare_codegen.py` run (n=25, interleaved
-O0/-O1/Rust, batched per-workload p50; see
`bench/CODEGEN-RESULTS.md` for the full tables, single-shot rows,
and raw samples):

| workload (batched, per-workload p50) | Nova -O0 | Nova -O1 | Rust -O2 |
|---|---:|---:|---:|
| fib22 x200 | 0.1132 ms | 0.1125 ms | 0.0455 ms |
| loopsum50k x1000 | 0.0598 ms | 0.0465 ms | 0.0068 ms |

Single-shot rows are startup-dominated and are not quoted here
(see the results file). Binary sizes (same run): fib22 533 -> 500
bytes (-O0 -> -O1), fib22_batch 668 -> 616, loopsum50k 473 -> 449,
loopsum50k_batch 645 -> 605.

Interpretation of the two rows: loopsum gains ~1.29x (p50) from
spill removal in its inner loop. fib22 gains nothing measurable
(1.01x, within noise): its hot operations are calls with complex
operands (`fib(n-1) + fib(n-2)`), where only the constant
subtractions peephole and call/return overhead dominates.

Reading: -O1 is a small, constant-factor win on spill-heavy
straight-line/loop code (it removes spill instructions and folds
literal work) and does not change the complexity class of any
workload. The remaining gap to Rust `-O2` is dominated by things
-O1 does not attempt: register allocation, the per-operation
checked-overflow trap branches, and optimiser transformations
up to closed-form strength reduction. No general "Nova is
faster/slower than Rust" claim is made.

## Tests

`src/codegen/tests/test_codegen.py`:

* `TestConstantFolding` -- pure `fold_expr` unit tests, including
  the must-not-fold traps (overflow, `/0`, `INT64_MIN / -1`,
  `-INT64_MIN`, no `-(-x)`), must-not-drop cases (`f() * 0`,
  `true && x` normalisation), and identity folds.
* `TestOptLevelRun` -- end-to-end at both levels: loopsum/fib
  correctness, literal folding, truncating division, wrapping
  boundaries, traps still trapping (no stdout, non-zero exit) at
  both levels, `||`/`&&` truth tables, short-circuit skipping a
  trapping RHS, `* 0` keeping call side effects, operand order,
  complex-left/simple-right calls, literal-`if` block effects,
  determinism, fallback-assembler byte equality at -O1, strict
  ELF profile, CLI `-O1`, and invalid-level rejection.

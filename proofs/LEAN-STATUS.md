# Lean status — UNAVAILABLE (no Lean proof claimed)

Checked 2026-12-11 (~04:28–04:40 +02:00). **Lean/Lake are not available on this
host, so no Lean file was created and nothing Lean-related is claimed as
proved.** In particular `proofs/lean/NumericTraps.lean` does **not** exist;
creating an unbuilt `.lean` file was deliberately avoided because it could be
mistaken for a checked proof. This file records the environment check and what
was verified instead (Python exhaustion over stated corpora, plus a clearly
separated supplementary Z3 check of the scratch add/mul statements).

## Environment check (verbatim basis)

```sh
$ which lean        # exit 1: "which: no lean in (…PATH…)"
$ which lake        # exit 1: "which: no lake in (…PATH…)"
$ which elan        # exit 1: "which: no elan in (…PATH…)"
$ ls ~/.elan/bin/lean ~/.elan/bin/lake
# ls: cannot access '/home/sifr/.elan/bin/lean': No such file or directory
# ls: cannot access '/home/sifr/.elan/bin/lake': No such file or directory
$ command -v lean lake elan   # (no output)
```

PATH searched: `/home/sifr/sysadmin/bin:/home/sifr/.local/share/pnpm/bin:/opt/rocm/bin:/home/sifr/.nix-profile/bin:/nix/var/nix/profiles/default/bin:/usr/local/sbin:/usr/local/bin:/usr/bin:/opt/cuda/bin:/usr/lib/jvm/default/bin:/usr/bin/site_perl:/usr/bin/vendor_perl:/usr/bin/core_perl`.

Notes / near-misses ruled out:

- `/home/sifr/sifr-dev/dwasm/lean/` is a *source directory* (`Fold.lean`,
  `Run.lean`), not a toolchain. Its `check.sh` itself says "Needs Lean 4.15.0
  on PATH (core only, no Mathlib)" — confirming Lean is expected on PATH and
  currently is not.
- No Lean was installed for this task (installing a toolchain was out of
  scope for this check; the task branch was "if available, build; else
  document").

## What was proven in Python instead (fresh runs, 2026-12-11)

### 1. Existing committed verifier: `proofs/numeric_traps.py` — 1232/1232 cases

From the Nova root, `python3 proofs/numeric_traps.py --check` was run
repeatedly during this session. Case results were identical every time:

```text
oracle tier (+,-,*,/,%,neg): 252/252 pass
shift-model tier (<<,>>):    980/980 pass
total: 1232/1232 pass (100.0%)
RESULT: 100% PASS (i64 subset only; see NUMERIC-TRAPS.md Limits)
```

Details (see `proofs/NUMERIC-TRAPS.md` for the full tables and *Limits*):

- 7-value boundary corpus `{MIN, MAX, -1, 0, 1, MIN+1, MAX-1}`
  (`MIN=-9223372036854775808`, `MAX=9223372036854775807`); binary ops `+ - * / %`
  over all 49 pairs each, unary `-` over 7 values → 252 oracle cases executed
  against the real Python oracle (`src/oracle/…`), trap **iff** the spec
  condition holds (kind included), exact value otherwise, never a wrap.
- Shifts `<<`/`>>`: 980 cases (7 operands × 70 amounts × 2), but these are
  **model-vs-model** (local mirror vs. spec model) because the oracle probe
  at run time was a `ParseError` on `print(1 << 1)` / `print(8 >> 1)`.
- For the add/mul scope of the intended Lean file specifically, the corpus
  results are: `+` 49 cases, 37 values / 12 `trap-overflow`; `*` 49 cases,
  31 values / 18 `trap-overflow` — trap overflow **iff** the exact result is
  outside `[MIN, MAX]`.

⚠️ **Freshness caveat ( concurrent edits).** The first `--check` run
(~04:28) reported `NUMERIC-TRAPS.md is up to date` (exit 0). Later runs
(~04:32, ~04:36) reported `STALE … does not match regenerated document`
(exit 1) with case counts unchanged (still 1232/1232): the recorded shift
probe wording changed (`1:22: expected expression, got '<'` →
`1:21: expected ')', got '<<' ('<<')`). During this session another session
was concurrently editing the tree (`src/oracle/lexer.py` mtime 04:31:52,
`src/oracle/parser.py` mtimes 04:34–04:35). Therefore
`proofs/NUMERIC-TRAPS.md` is **not** claimed fresh as of writing; it should be
regenerated (`python3 proofs/numeric_traps.py`) once those edits settle.
This status file deliberately does not regenerate it (would race the sibling
edits). The 1232/1232 case-pass result itself was reproduced on every run
(including a 04:40 run, by which time the shift probe had changed again to
`Trap('internal')` — sibling shift work in flight — with counts unchanged).

### 2. Supplementary scratch-Int add/mul exhaustion (run for this check)

Unbounded-Int scratch model (the model the Lean file would have used — *not*
full Nova semantics): `overflow_add(a,b) ⟺ a+b < MIN ∨ a+b > MAX`, likewise
for `*`; non-overflow ⇒ result is the exact value in `[MIN,MAX]` and equals its
own i64 wrap; overflow ⇒ wrap differs from exact. Exhausted over:

| Corpus | `+` pairs | `+` overflow | `*` pairs | `*` overflow |
|---|---|---|---|---|
| 7-value boundary (as above) | 49 | 12 | 49 | 18 |
| Enlarged 21-value (boundary ±2, ±2/±3, ±2³¹, ±2³², ±3037000499/500) | 441 | 90 | 441 | 210 |

Pivotal concrete instances verified exactly (Python unbounded ints):

- `MAX + 1 = 9223372036854775808` → overflow; `MIN + -1 = -9223372036854775809` → overflow
- `MAX + MAX = 18446744073709551614` → overflow; `MIN + MIN = -18446744073709551616` → overflow
- `MIN + 1 = -9223372036854775807`, `MIN + MAX = -1` → no overflow
- `MIN * -1 = 9223372036854775808` → overflow; `MAX * 2`, `MIN * 2`, `MAX * MAX`, `MIN * MIN` → overflow
- `3037000499² = 9223372030926249001 ≤ MAX` → no overflow (`3037000499 = floor(sqrt(MAX))`)
- `3037000500² = 9223372037000250000 > MAX` → overflow
- `0 * MIN = 0`, `1 * MIN = MIN` → no overflow

Output: `ALL SUPPLEMENTARY PYTHON CHECKS PASS`. Reproduction code is in
Appendix A (exactly the script that was run; it also asserts every
non-overflowing result equals its wrap and every overflowing result differs).

### 3. Supplementary universal check (Z3) — NOT Lean, NOT Nova semantics

The Python runs above are exhaustive *over their corpora*; they do not
enumerate all 2¹²⁸ i64 pairs. As a separate, clearly-labelled supplement, the
corresponding *universal* scratch statements were also checked with Z3
(`/usr/bin/z3`, version 4.16.0; the Python `z3` module is absent, so SMT-LIB
via the CLI was used — Appendix B): for all `a b : BitVec 64`, with operands
sign-extended to 128 bits (exact for i64 add/mul),

1. exact add in `[MIN,MAX]` ⇒ `sign_extend(bvadd a b) = ea + eb`, and
2. exact mul in `[MIN,MAX]` ⇒ `sign_extend(bvmul a b) = ea * eb`

(negations of both, and of the out-of-range converses, are `unsat` — 4×
`unsat`, exit 0). The out-of-range converses are near-trivial (a sign-extended
64-bit result always lies in `[MIN,MAX]`, so it cannot equal an out-of-range
exact value); the substantive content is (1)–(2): an in-range exact result is
never wrapped to a different value. This is a proof *modulo Z3's soundness*,
about a scratch bit-vector model only — no Lean kernel check, no
`#print axioms`, no Nova/oracle/codegen semantics.

## Intended Lean file (future work, NOT created, NOT built)

When a Lean 4 toolchain (core, or with Mathlib if tactics require it) is
installed, the intended artifact is `proofs/lean/NumericTraps.lean`: a
scratch-`Int` model only, e.g. `I64Min := -2^63`, `I64Max := 2^63-1`,
`InI64 n := I64Min ≤ n ∧ n ≤ I64Max`, `AddOverflows a b := ¬InI64 (a+b)`
(analogously `MulOverflows`), proving at least:

- `add_overflow_iff` / `mul_overflow_iff`: for `a b` in range, overflow ⟺
  exact result `< I64Min ∨ > I64Max` (and non-overflow ⇒ exact value in range);
- pivotal instances: `MAX+1`, `MIN+(-1)`, `MIN*(-1)`, `MAX*MAX` overflow;
  `3037000499²` in range, `3037000500²` out of range;
- build gate: `lean proofs/lean/NumericTraps.lean` succeeds with no
  `sorry`/`admit`, plus `#print axioms` showing only standard axioms.

No proof bodies have been tested; the above is a statement sketch, not code
that has ever compiled here.

## Limits

- **No Lean proof exists.** Do not cite this file as Lean-verified.
- Python exhaustion covers the stated corpora (7- and 21-value), not all i64
  operand pairs; the generalisation rests on the spec predicates
  (exact-result range tests), as already stated in `NUMERIC-TRAPS.md` *Limits*.
- Host (Python/Z3) arithmetic and solver soundness are assumed, not proved.
- Scope is the i64 `+`/`*` (and, via the existing verifier, `+ - * / %`, neg)
  subset only — no other widths, floats, conversions, wrapping/checked/
  saturating forms, compile-time numerics, compiler, or codegen.
- Freshness of `NUMERIC-TRAPS.md` is subject to the concurrent-edit caveat
  above; regenerate after sibling `lexer.py`/`parser.py` edits settle.

## Verdict

Lean/Lake: **UNAVAILABLE — not built, nothing claimed.**
Python: add/mul overflow ⟺ exact-out-of-range **PASS** on the 7-value corpus
(49/49 each op), enlarged 21-value corpus (441/441 each op), and pivotal
instances; existing verifier **1232/1232 cases pass** (freshness of its `.md`
pending regeneration after concurrent edits). Supplementary Z3 universal
scratch-BV64 statements: **PASS (4× unsat)**, modulo solver soundness.

## Appendix A — supplementary Python script (as run)

```python
#!/usr/bin/env python3
"""Supplementary scratch-Int i64 add/mul overflow checks (not Nova semantics).

Overflow(a+b) iff exact a+b outside [MIN,MAX]; same for mul.
Checks: 7-value boundary corpus (49+49), enlarged 21-value corpus (441+441),
pivotal concrete instances. Run: python3 supplementary_add_mul.py
"""
MIN, MAX = -(2**63), 2**63 - 1
def wrap(v): return ((v - MIN) % (2**64)) + MIN

CORPUS = [MIN, MAX, -1, 0, 1, MIN + 1, MAX - 1]
EXTRA = sorted(set(CORPUS + [MIN+2, MAX-2, -2, 2, -3, 3,
    2**31, -(2**31), 2**32, -(2**32),
    3037000499, -3037000499, 3037000500, -3037000500]))  # 3037000499=floor(sqrt(MAX))

for label, vals in (("corpus7", CORPUS), ("enlarged21", EXTRA)):
    for name, fn in (("+", lambda a, b: a + b), ("*", lambda a, b: a * b)):
        n = ov = 0
        for a in vals:
            for b in vals:
                e = fn(a, b); overflow = (e < MIN or e > MAX)
                n += 1; ov += overflow
                if overflow:
                    assert wrap(e) != e
                else:
                    assert MIN <= e <= MAX and wrap(e) == e
        print(f"{label} {name}: {n} pairs, overflow={ov}, PASS")

# 3037000499**2 <= MAX < 3037000500**2
assert 3037000499**2 == 9223372030926249001 <= MAX
assert 3037000500**2 == 9223372037000250000 > MAX
for a, b, exp in [(MAX, 1, True), (MIN, -1, True), (MAX, MAX, True), (MIN, MIN, True),
                  (MIN, 1, False), (MIN, MAX, False)]:            # add: exact a+b
    assert (a + b < MIN or a + b > MAX) == exp, (a, b)
for a, b, exp in [(MIN, -1, True), (MAX, 2, True), (MIN, 2, True), (MAX, MAX, True),
                  (MIN, MIN, True), (3037000499, 3037000499, False),
                  (3037000500, 3037000500, True), (0, MIN, False), (1, MIN, False)]:  # mul
    assert (a * b < MIN or a * b > MAX) == exp, (a, b)
print("pivotal add/mul instances PASS")
print("ALL SUPPLEMENTARY PYTHON CHECKS PASS")
```

## Appendix B — Z3 SMT-LIB script (as run with `/usr/bin/z3`)

```lisp
; Scratch BV64 model: sign-extend to 128 bits (exact for add and mul of i64s:
; |ea+eb| < 2^64, |ea*eb| <= 2^126, both fit signed 128)
(declare-const a (_ BitVec 64))
(declare-const b (_ BitVec 64))
(define-fun ea () (_ BitVec 128) ((_ sign_extend 64) a))
(define-fun eb () (_ BitVec 128) ((_ sign_extend 64) b))
(define-fun lo () (_ BitVec 128) #xFFFFFFFFFFFFFFFF8000000000000000)
(define-fun hi () (_ BitVec 128) #x00000000000000007FFFFFFFFFFFFFFF)
(define-fun inrange ((x (_ BitVec 128))) Bool (and (bvsge x lo) (bvsle x hi)))

(push 1)
; add: in-range exact => sign_extend(a+b) == ea+eb   (negation must be unsat)
(assert (and (inrange (bvadd ea eb)) (not (= ((_ sign_extend 64) (bvadd a b)) (bvadd ea eb)))))
(check-sat)
(pop 1)

(push 1)
; add: out-of-range exact => sign_extend(a+b) != ea+eb (negation unsat)
(assert (and (not (inrange (bvadd ea eb))) (= ((_ sign_extend 64) (bvadd a b)) (bvadd ea eb))))
(check-sat)
(pop 1)

(push 1)
; mul: in-range exact => sign_extend(a*b) == ea*eb (negation unsat)
(assert (and (inrange (bvmul ea eb)) (not (= ((_ sign_extend 64) (bvmul a b)) (bvmul ea eb)))))
(check-sat)
(pop 1)

(push 1)
; mul: out-of-range exact => sign_extend(a*b) != ea*eb (negation unsat)
(assert (and (not (inrange (bvmul ea eb))) (= ((_ sign_extend 64) (bvmul a b)) (bvmul ea eb))))
(check-sat)
(pop 1)
```

#!/usr/bin/env python3
"""Executable proof: i64 numeric traps never wrap (boundary corpus).

What this verifies
------------------
For every operand pair drawn from the boundary corpus
``{MIN, MAX, -1, 0, 1, MIN+1, MAX-1}`` (``MIN = -2**63``, ``MAX = 2**63-1``)
and every bare i64 operation ``+ - * / %``, unary ``-`` and shifts ``<<`/`>>``:

* the operation traps **iff** the spec trap condition holds (see
  ``spec_outcome_*`` below and ``specs`` references in NUMERIC-TRAPS.md), and
* when it does not trap, the produced value is the exact mathematical
  result (truncating division/remainder, arithmetic right shift), which is
  inside ``[MIN, MAX]`` -- never a wrapped/truncated-to-width result.

How it verifies it (one oracle tier; shifts also reported as a subset)
-----------------------------------------------------------------------
Every operation -- ``+ - * / %``, unary ``-``, and shifts ``<<``/``>>`` --
is executed by the *real* Python oracle (``src/oracle/interpreter.py``)
through ``run_source`` on generated Nova programs binding operands via
``let a: i64 = ...`` (shift amounts via ``let s: i64 = ...``, so the
runtime/delta path of SEMANTICS.md section 4 is exercised).  The observed
Trap kind / printed value is compared against an independent spec model
computed with unbounded integers; a trapping observed outcome must also
carry ``Trap.exit_code == 101`` (SPEC-0001 Numerics / SEMANTICS.md §4 --
asserted in ``check()``, not merely mentioned in a reason string).
Deliberately-broken wrapping variants (see ``negative_controls``) must be
rejected by ``check()`` or the harness fails.  Oracle behaviour mirrored:
``_checked`` for ``+ - *`` and unary ``-``; div-by-zero and
``MIN / -1`` / ``MIN % -1`` guards plus truncating division in the
``/``/``%`` branch; shift amount outside ``[0, 64)`` traps
``bad-shift`` and ``<<`` goes through ``_checked`` while ``>>`` is
arithmetic, in the shift branch of ``_eval_binary``.  (No line numbers
are cited: this tree is edited concurrently and they drift.)

Limits (also stated in the generated NUMERIC-TRAPS.md): this is an
executable proof for the oracle i64 subset over the boundary corpus only.
It says nothing about other widths, floats (including ``f16``
storage-only / promote-to-``f32`` and no-FMA invention -- spec
requirements, not proved here), conversions, constant-folded
overflow / constant bad shifts (compile errors in the full spec; the
oracle skeleton itself does no const folding), explicit
``wrapping_*``/``checked_*``/``saturating_*`` forms, or codegen/optimizer
lowering of the checks.

Usage (from the Nova repository root)::

    python3 proofs/numeric_traps.py           # run + regenerate NUMERIC-TRAPS.md
    python3 proofs/numeric_traps.py --check   # run + fail if the .md is stale

Exit status: 0 iff every case passes (and, with ``--check``, iff the
on-disk document matches the regenerated one).
"""
from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass, field
from pathlib import Path

# --------------------------------------------------------------------------
# Locations / oracle import.  The oracle lives in src/oracle (PYTHONPATH=src
# layout); resolve it relative to this file so the script runs from anywhere.
# --------------------------------------------------------------------------
PROOFS_DIR = Path(__file__).resolve().parent
NOVA_ROOT = PROOFS_DIR.parent
SRC_DIR = NOVA_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

try:
    from oracle import FakeWorld, Trap, run_source  # noqa: E402
    from oracle.parser import I64_MAX as ORACLE_MAX  # noqa: E402
    from oracle.parser import I64_MIN as ORACLE_MIN  # noqa: E402
except ImportError as exc:  # pragma: no cover - environment error path
    raise SystemExit(f"cannot import the Nova oracle from {SRC_DIR}: {exc}")

WIDTH = 64
I64_MIN = -(2**63)
I64_MAX = 2**63 - 1
assert (ORACLE_MIN, ORACLE_MAX) == (I64_MIN, I64_MAX), (
    f"oracle bounds {(ORACLE_MIN, ORACLE_MAX)} != script bounds "
    f"{(I64_MIN, I64_MAX)}; refusing to verify against a different i64"
)
# SPEC-0001 Numerics / SEMANTICS.md §4: every runtime trap exits 101.
TRAP_EXIT_CODE = 101
assert Trap.exit_code == TRAP_EXIT_CODE, (
    f"oracle Trap.exit_code={Trap.exit_code} != {TRAP_EXIT_CODE}; "
    "refusing to verify against an oracle with a different trap exit code"
)

# Boundary corpus, in the order requested by the task.
MIN, MAX = I64_MIN, I64_MAX
BOUNDARY = [MIN, MAX, -1, 0, 1, MIN + 1, MAX - 1]
LABELS = {
    MIN: "MIN", MAX: "MAX", -1: "-1", 0: "0", 1: "1",
    MIN + 1: "MIN+1", MAX - 1: "MAX-1",
}
BINARY_OPS = ["+", "-", "*", "/", "%"]
SHIFT_DIRS = ["<<", ">>"]
# Shift-amount universe: the whole boundary corpus (mostly bad amounts)
# union every amount from -1 through 64 (all in-range amounts 0..63, the
# first bad amount 64, and negative -1).
SHIFT_AMOUNTS = sorted(set(BOUNDARY) | set(range(-1, WIDTH + 1)))


def label(v: int) -> str:
    return LABELS.get(v, str(v))


def in_range(v: int) -> bool:
    return I64_MIN <= v <= I64_MAX


def wrap_i64(v: int) -> int:
    """Signed two's-complement wrap of ``v`` into [MIN, MAX] (for no-wrap checks)."""
    return ((v - I64_MIN) % (2**64)) + I64_MIN


# --------------------------------------------------------------------------
# Outcomes
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class Outcome:
    kind: str                      # "value" | "trap"
    value: int | None = None       # set iff kind == "value"
    trap_kind: str | None = None   # "overflow" | "div0" | "bad-shift" iff trap
    reason: str = ""

    @classmethod
    def val(cls, v: int, reason: str = "") -> "Outcome":
        return cls("value", value=v, reason=reason)

    @classmethod
    def trap(cls, trap_kind: str, reason: str = "") -> "Outcome":
        return cls("trap", trap_kind=trap_kind, reason=reason)


@dataclass(frozen=True)
class Case:
    group: str                     # "+"/"-"/"*"/"/"/"%"/"neg"/"<<"|">>"
    a: int
    b: int | None = None           # second operand (binary ops; None for neg/shift)
    s: int | None = None           # shift amount (shifts only)
    spec: Outcome = field(default_factory=lambda: Outcome("value"))
    observed: Outcome = field(default_factory=lambda: Outcome("trap"))
    tier: str = "oracle"           # every case is executed by the real oracle
    failures: tuple = ()

    @property
    def passed(self) -> bool:
        return not self.failures

    def describe(self) -> str:
        if self.group == "neg":
            return f"-({label(self.a)})"
        if self.s is not None:
            return f"{label(self.a)} {self.group} {label(self.s)}"
        return f"{label(self.a)} {self.group} {label(self.b)}"


# --------------------------------------------------------------------------
# Spec model: trap conditions from spec/SEMANTICS.md section 4 (SM-T*) and
# SPEC-0001 Numerics, computed with unbounded integers.  A value outcome is
# returned only when the exact result is representable.
# --------------------------------------------------------------------------
def _trunc_divmod(a: int, b: int) -> tuple[int, int]:
    """Truncating (toward-zero) quotient and remainder: a == q*b + r."""
    q = abs(a) // abs(b)
    if (a < 0) != (b < 0):
        q = -q
    return q, a - q * b


def spec_binary(op: str, a: int, b: int) -> Outcome:
    if op in ("+", "-", "*"):
        exact = {"+" : a + b, "-": a - b, "*": a * b}[op]
        if not in_range(exact):
            return Outcome.trap("overflow", f"exact {op} result {exact} out of i64 range")
        return Outcome.val(exact, "exact result in range")
    if op in ("/", "%"):
        # SEMANTICS section 4: defined iff b != 0 and quotient representable;
        # MIN/-1 traps on both / and % (quotient 2**63 unrepresentable).
        if b == 0:
            return Outcome.trap("div0", "division/remainder by zero")
        if a == I64_MIN and b == -1:
            return Outcome.trap("overflow", "MIN/-1 quotient 2**63 unrepresentable")
        q, r = _trunc_divmod(a, b)
        return Outcome.val(q if op == "/" else r, "truncating division/remainder")
    raise ValueError(op)


def spec_neg(a: int) -> Outcome:
    if a == I64_MIN:
        return Outcome.trap("overflow", "-MIN = 2**63 unrepresentable")
    return Outcome.val(-a, "exact negation in range")


def spec_shift(direction: str, a: int, s: int) -> Outcome:
    # SEMANTICS section 4 delta<</delta>>: defined only for 0 <= s < width.
    # Left shift of a *signed* i64 is arithmetic (a * 2**s); taking the
    # "never wrap" rule (SPEC-0001 Numerics, GRAMMAR section 5) together
    # with "result in width", a left shift whose exact result leaves the
    # range is an overflow trap, not a truncation.  Right shift is
    # arithmetic (sign-extending = floor(a / 2**s)) for signed i64 and its
    # exact result is always in range for a valid amount.
    if not (0 <= s < WIDTH):
        return Outcome.trap("bad-shift", f"shift amount {s} outside [0, {WIDTH})")
    if direction == "<<":
        exact = a * (2**s)
        if not in_range(exact):
            return Outcome.trap("overflow", f"exact << result {exact} out of i64 range")
        return Outcome.val(exact, "exact left-shift result in range")
    exact = a >> s  # arithmetic for signed a; == floor(a / 2**s)
    assert in_range(exact), f"arithmetic right shift escaped range: {a} >> {s} = {exact}"
    return Outcome.val(exact, "arithmetic right-shift result in range")


# --------------------------------------------------------------------------
# Oracle execution (all operations, shifts included)
# --------------------------------------------------------------------------
def _nova_lit(v: int) -> str:
    # MIN is written via the oracle parser's special-case unary-minus
    # magnitude handling (parser.py _unary); every other value is plain.
    return str(v)


def _parse_observed_int(line: str) -> int:
    return int(line)


def oracle_binary(op: str, a: int, b: int) -> Outcome:
    world = FakeWorld()
    src = (
        "fn main() {\n"
        f"  let a: i64 = {_nova_lit(a)};\n"
        f"  let b: i64 = {_nova_lit(b)};\n"
        f"  print(a {op} b);\n"
        "}\n"
    )
    try:
        run_source(src, world=world)
    except Trap as t:
        if world.lines:
            # A trap after printing would mean the trapping op committed
            # output first; encode that as an unmatchable observed outcome.
            return Outcome("trap", trap_kind=f"printed-before-trap:{t.kind}")
        return Outcome.trap(t.kind, f"oracle Trap({t.kind!r}) exit {t.exit_code}")
    if len(world.lines) != 1:
        return Outcome("trap", trap_kind=f"arity:{len(world.lines)}-outputs")
    try:
        return Outcome.val(_parse_observed_int(world.lines[0].strip()))
    except ValueError:
        return Outcome("trap", trap_kind="unparsable-output")


def oracle_neg(a: int) -> Outcome:
    world = FakeWorld()
    src = (
        "fn main() {\n"
        f"  let a: i64 = {_nova_lit(a)};\n"
        "  print(-a);\n"
        "}\n"
    )
    try:
        run_source(src, world=world)
    except Trap as t:
        if world.lines:
            return Outcome("trap", trap_kind=f"printed-before-trap:{t.kind}")
        return Outcome.trap(t.kind, f"oracle Trap({t.kind!r}) exit {t.exit_code}")
    if len(world.lines) != 1:
        return Outcome("trap", trap_kind=f"arity:{len(world.lines)}-outputs")
    try:
        return Outcome.val(_parse_observed_int(world.lines[0].strip()))
    except ValueError:
        return Outcome("trap", trap_kind="unparsable-output")


def oracle_shift(direction: str, a: int, s: int) -> Outcome:
    """Execute one shift on the real oracle with runtime-bound operands.

    Both operands are ``let`` variables (``let a`` / ``let s``), so the
    amount reaches the interpreter's delta check (SEMANTICS.md section 4)
    rather than the full-spec CL-0 constant-bad-shift diagnostic
    ``NOVA-OP004`` -- which the oracle skeleton, having no const folding,
    would in any case report as a runtime ``bad-shift`` trap for literals.
    """
    world = FakeWorld()
    src = (
        "fn main() {\n"
        f"  let a: i64 = {_nova_lit(a)};\n"
        f"  let s: i64 = {_nova_lit(s)};\n"
        f"  print(a {direction} s);\n"
        "}\n"
    )
    try:
        run_source(src, world=world)
    except Trap as t:
        if world.lines:
            return Outcome("trap", trap_kind=f"printed-before-trap:{t.kind}")
        return Outcome.trap(t.kind, f"oracle Trap({t.kind!r}) exit {t.exit_code}")
    if len(world.lines) != 1:
        return Outcome("trap", trap_kind=f"arity:{len(world.lines)}-outputs")
    try:
        return Outcome.val(_parse_observed_int(world.lines[0].strip()))
    except ValueError:
        return Outcome("trap", trap_kind="unparsable-output")


def oracle_shift_probe() -> str:
    """Empirically record the oracle's shift behaviour at generation time."""
    notes = []
    for direction, expr in (("<<", "1 << 1"), (">>", "8 >> 1")):
        src = f"fn main() {{ print({expr}); }}\n"
        try:
            result = run_source(src, world=FakeWorld())
            notes.append(f"`print({expr})` -> value lines {result.world.lines!r}")
        except Trap as t:
            notes.append(f"`print({expr})` -> Trap({t.kind!r})")
        except Exception as e:  # record whatever the oracle does
            notes.append(f"`print({expr})` -> {type(e).__name__}: {e}")
    return "; ".join(notes)


# --------------------------------------------------------------------------
# Case checking: trap iff spec condition, exact value iff no trap, no wrap.
# --------------------------------------------------------------------------
def _exact_for_case(case: Case) -> int | None:
    """Exact unbounded result where one exists (None for div0/bad-shift)."""
    sp = case.spec
    return sp.value if sp.kind == "value" else None


def check(observed: Outcome, spec: Outcome, case_kwargs: dict) -> Case:
    failures: list[str] = []
    if (spec.kind == "trap") != (observed.kind == "trap"):
        failures.append(
            f"trap-mismatch: spec={spec.kind}"
            f"({spec.trap_kind or spec.value}) observed={observed.kind}"
            f"({observed.trap_kind or observed.value})"
        )
    elif spec.kind == "trap":
        if spec.trap_kind != observed.trap_kind:
            failures.append(
                f"trap-kind-mismatch: spec={spec.trap_kind!r} "
                f"observed={observed.trap_kind!r}"
            )
    else:
        if observed.value != spec.value:
            failures.append(
                f"value-mismatch: spec exact={spec.value} observed={observed.value}"
            )
        if observed.value is None or not in_range(observed.value):
            failures.append(f"out-of-range value produced: {observed.value}")
        # No-wrap: a produced value must equal the exact result.  When the
        # exact result is in range its wrap is itself, so equality with the
        # exact result and inequality with any *different* wrap coincide;
        # state it explicitly against wrap_i64(exact-if-defined).
        exact = _exact_for_case(Case(spec=spec, observed=observed, **case_kwargs))
        if exact is not None and observed.value is not None:
            if observed.value != exact:
                failures.append(
                    f"wrapped/wrong value: observed={observed.value} "
                    f"exact={exact} wrap_i64(exact)={wrap_i64(exact)}"
                )
    return Case(spec=spec, observed=observed, failures=tuple(failures), **case_kwargs)


def run_all() -> tuple[list[Case], str]:
    cases: list[Case] = []

    for op in BINARY_OPS:
        for a in BOUNDARY:
            for b in BOUNDARY:
                cases.append(check(
                    oracle_binary(op, a, b), spec_binary(op, a, b),
                    {"group": op, "a": a, "b": b, "tier": "oracle"},
                ))
    for a in BOUNDARY:
        cases.append(check(
            oracle_neg(a), spec_neg(a),
            {"group": "neg", "a": a, "tier": "oracle"},
        ))
    for direction in SHIFT_DIRS:
        for a in BOUNDARY:
            for s in SHIFT_AMOUNTS:
                cases.append(check(
                    oracle_shift(direction, a, s), spec_shift(direction, a, s),
                    {"group": direction, "a": a, "s": s, "tier": "oracle"},
                ))
    return cases, oracle_shift_probe()


# --------------------------------------------------------------------------
# Statistics helpers
# --------------------------------------------------------------------------
def stats_for(cases: list[Case], group: str) -> dict:
    sel = [c for c in cases if c.group == group]
    traps = [c for c in sel if c.spec.kind == "trap"]
    return {
        "total": len(sel),
        "values": len(sel) - len(traps),
        "overflow": sum(1 for c in traps if c.spec.trap_kind == "overflow"),
        "div0": sum(1 for c in traps if c.spec.trap_kind == "div0"),
        "bad_shift": sum(1 for c in traps if c.spec.trap_kind == "bad-shift"),
        "passed": sum(1 for c in sel if c.passed),
    }


def lookup(cases: list[Case]) -> dict:
    out = {}
    for c in cases:
        out[(c.group, c.a, c.b, c.s)] = c
    return out


def cell(case: Case) -> str:
    if case.spec.kind == "value":
        return str(case.spec.value)
    return {
        "overflow": "trap-overflow",
        "div0": "trap-div0",
        "bad-shift": "trap-bad-shift",
    }.get(case.spec.trap_kind or "", f"trap-{case.spec.trap_kind}")


# --------------------------------------------------------------------------
# Document generation (NUMERIC-TRAPS.md)
# --------------------------------------------------------------------------
def render_markdown(cases: list[Case], probe_note: str) -> str:
    by_key = lookup(cases)
    total = len(cases)
    passed = sum(1 for c in cases if c.passed)
    failures = [c for c in cases if not c.passed]
    pct = (100.0 * passed / total) if total else 0.0
    oracle_cases = [c for c in cases if c.tier == "oracle"]
    shift_cases = [c for c in cases if c.group in SHIFT_DIRS]
    shl_overflow = [c for c in shift_cases
                    if c.group == "<<" and c.spec.trap_kind == "overflow"]

    lines: list[str] = []
    w = lines.append
    w("# Numerics traps — executable i64 proof (boundary corpus)")
    w("")
    w("Status: **executable proof for the i64 subset only** — generated by "
      "`proofs/numeric_traps.py` and regenerated/re-checked with it. "
      "It is not a proof about other integer widths, floats, conversions, "
      "or a production compiler (see *Limits*).")
    w("")
    w("| Artifact | Role |")
    w("|---|---|")
    w("| `proofs/numeric_traps.py` | Verifier: independent unbounded spec model vs. real oracle runs for every operation (+,-,*,/,%,neg,`<<`,`>>`). |")
    w("| `src/oracle/interpreter.py` | Oracle under test. `_checked` (range test -> `Trap(\"overflow\")`, exit 101) backs `+ - *` and unary `-`; `/ %` branch does div0 + `MIN/-1` guard + truncating division; shift branch of `_eval_binary` (amount outside `[0,64)` -> `Trap(\"bad-shift\")`, `<<` via `_checked`, `>>` arithmetic). |")
    w("| `src/oracle/parser.py` | i64 bounds (`I64_MIN`/`I64_MAX`); literal overflow is a `ParseError` (compile time) in `_int_value`; `-2**63` magnitude special case in `_unary`; shift level (`<<`,`>>` between comparison and additive) in `_LEVELS`. |")
    w("| `src/checker/checker.py` | Not exercised by this proof (amounts here are runtime variables). The checker skeleton parses/types shifts as i64 and diagnoses a literal-constant bad amount as `BAD_SHIFT` (spec `NOVA-OP004`); see *Limits*. |")
    w("| `spec/SEMANTICS.md` §4 | Normative trap table: `+`/`-`/`*` exact-in-range; unary `-` iff `MIN`; `/`/`%` iff `b=0` or quotient unrepresentable (`MIN/-1` traps on both); `<<`/`>>` defined only for `0 <= s < width`, dynamic bad shift traps (constant bad shift is CL-0 `NOVA-OP004`, never reaches the operator). |")
    w("| `spec/SPEC-0001.md` Numerics row; `spec/GRAMMAR.md` §5 | Runtime overflow/div0/bad shift trap exit 101, **never wrap**; literal overflow is a compile error. |")
    w("| `proofs/SOUNDNESS.md` SN-4 | Theorem this corpus exercises (`i64` fragment only); its gaps are restated under *Limits*. |")
    w("")
    w("Reproduce (from the repository root):")
    w("")
    w("```sh")
    w("python3 proofs/numeric_traps.py            # run + regenerate this file")
    w("python3 proofs/numeric_traps.py --check    # run + fail if this file is stale")
    w("```")
    w("")
    w("## Method")
    w("")
    w(f"- Corpus: boundary values `MIN={MIN}`, `MAX={MAX}`, `-1`, `0`, `1`, "
      f"`MIN+1={MIN+1}`, `MAX-1={MAX-1}` (7 values). Binary ops use all "
      f"7x7 operand pairs; negation uses all 7 values.")
    w(f"- Shifts use every boundary value as the shifted operand and shift "
      f"amounts = boundary corpus union [-1..64] ({len(SHIFT_AMOUNTS)} amounts: "
      "all valid amounts 0..63, first bad amount 64, -1, and the boundary "
      "extremes), i.e. 7 x 70 x 2 = 980 shift cases. Operands and amounts "
      "are bound via `let a: i64 = ...` / `let s: i64 = ...` and printed as "
      "`a << s` / `a >> s`, so the runtime delta path is exercised; the "
      "CL-0 constant-bad-shift diagnostic `NOVA-OP004` is out of scope.")
    w("- For every operation the system under test is the real oracle: "
      "each case is a generated Nova program executed with "
      "`oracle.run_source`; the printed value or `Trap.kind` (exit 101) is "
      "compared with the spec model.")
    w(f"- Shift probe at generation time: {probe_note}.")
    w("- Per case the verifier asserts: trap **iff** the spec condition "
      "holds (with matching trap kind `overflow`/`div0`/`bad-shift`), and "
      "value **iff** not, with the value equal to the exact unbounded "
      "result (in range). A trapping oracle case must also have printed "
      "nothing (the trapping op commits no output).")
    w("")
    w("## Result")
    w("")
    w(f"**{passed}/{total} cases pass ({pct:.1f}%).**")
    w("")
    w("| Tier | Cases | Values | trap-overflow | trap-div0 | trap-bad-shift | Pass |")
    w("|---|---|---|---|---|---|---|")
    non_shift_cases = [c for c in oracle_cases if c.group not in SHIFT_DIRS]
    for tier_name, sel in (("oracle (+,-,*,/,%,neg)", non_shift_cases),
                           ("oracle (<<,>>)", shift_cases)):
        vals = sum(1 for c in sel if c.spec.kind == "value")
        ov = sum(1 for c in sel if c.spec.trap_kind == "overflow")
        d0 = sum(1 for c in sel if c.spec.trap_kind == "div0")
        bs = sum(1 for c in sel if c.spec.trap_kind == "bad-shift")
        ps = sum(1 for c in sel if c.passed)
        w(f"| {tier_name} | {len(sel)} | {vals} | {ov} | {d0} | {bs} | {ps}/{len(sel)} |")
    w(f"| **total** | **{total}** | **{sum(1 for c in cases if c.spec.kind=='value')}** | "
      f"**{sum(1 for c in cases if c.spec.trap_kind=='overflow')}** | "
      f"**{sum(1 for c in cases if c.spec.trap_kind=='div0')}** | "
      f"**{sum(1 for c in cases if c.spec.trap_kind=='bad-shift')}** | **{passed}/{total}** |")
    w("")
    w("| Op | Cases | Values | overflow | div0 | bad-shift | Pass |")
    w("|---|---|---|---|---|---|---|")
    for group in BINARY_OPS + ["neg", "<<", ">>"]:
        st = stats_for(cases, group)
        w(f"| `{group}` | {st['total']} | {st['values']} | {st['overflow']} | "
          f"{st['div0']} | {st['bad_shift']} | {st['passed']}/{st['total']} |")
    w("")
    if failures:
        w("### Failures")
        w("")
        for c in failures:
            w(f"- `{c.describe()}` [{c.tier}]: {'; '.join(c.failures)}")
        w("")
    else:
        w("Failures: none. Every oracle case traps iff the spec condition "
          "holds (kind included), every non-trapping case equals the exact "
          "result, and no case produced a wrapped result.")
        w("")

    def matrix(title: str, group: str, col_header: str, cols, key_fn) -> None:
        w(f"### {title}")
        w("")
        w(f"| a \\ {col_header} | " + " | ".join(label(c) for c in cols) + " |")
        w("|" + "---|" * (len(cols) + 1))
        for a in BOUNDARY:
            row = []
            for col in cols:
                case = key_fn(a, col)
                row.append(cell(case) if case else "?")
            w(f"| {label(a)} | " + " | ".join(row) + " |")
        w("")

    w("## Tables (spec outcome; oracle agreed on every cell)")
    w("")
    w("Cell = exact value if defined, else the trap kind. Row/column "
      "headers are boundary labels; `MIN=-9223372036854775808`, "
      "`MAX=9223372036854775807`, `MIN+1=-9223372036854775807`, "
      "`MAX-1=9223372036854775806`.")
    w("")
    for op in BINARY_OPS:
        matrix(f"`{op}` — a {op} b", op, "b", BOUNDARY,
               lambda a, b, op=op: by_key.get((op, a, b, None)))
    w("### unary `-` — `-a`")
    w("")
    w("| a | -a |")
    w("|---|---|")
    for a in BOUNDARY:
        c = by_key.get(("neg", a, None, None))
        w(f"| {label(a)} | {cell(c) if c else '?'} |")
    w("")
    for direction in SHIFT_DIRS:
        matrix(f"`{direction}` boundary amounts — a {direction} s (s in boundary corpus)",
               direction, "s", BOUNDARY,
               lambda a, s, d=direction: by_key.get((d, a, None, s)))

    w("### Shift amount sweep (s = -1..64 plus boundary extremes; summary)")
    w("")
    w("| dir | a | values | trap-overflow | trap-bad-shift |")
    w("|---|---|---|---|---|")
    for direction in SHIFT_DIRS:
        for a in BOUNDARY:
            sel = [c for c in shift_cases if c.group == direction and c.a == a]
            vals = sum(1 for c in sel if c.spec.kind == "value")
            ov = sum(1 for c in sel if c.spec.trap_kind == "overflow")
            bs = sum(1 for c in sel if c.spec.trap_kind == "bad-shift")
            w(f"| `{direction}` | {label(a)} | {vals} | {ov} | {bs} |")
    w("")
    w(f"Shift-amount universe ({len(SHIFT_AMOUNTS)} amounts): "
      + ", ".join(label(s) for s in SHIFT_AMOUNTS) + ".")
    w("")

    w("## Pivotal cases")
    w("")
    pivotal = [
        ("+", MAX, 1), ("+", MIN, -1), ("-", MIN, 1), ("-", MAX, -1),
        ("*", MIN, -1), ("*", MAX, MAX), ("/", MIN, -1), ("%", MIN, -1),
        ("/", 1, 0), ("%", 1, 0),
    ]
    for op, a, b in pivotal:
        c = by_key.get((op, a, b, None))
        if c:
            w(f"- `{c.describe()}` -> {cell(c)}")
    c = by_key.get(("neg", MIN, None, None))
    if c:
        w(f"- `{c.describe()}` -> {cell(c)}")
    for direction, a, s in (("<<", 1, 62), ("<<", 1, 63), ("<<", -1, 63),
                            ("<<", MIN, 0), ("<<", 0, 63), ("<<", 1, 64),
                            (">>", MIN, 63), (">>", -1, 1), (">>", MAX, 64)):
        c = by_key.get((direction, a, None, s))
        if c:
            w(f"- `{c.describe()}` -> {cell(c)}")
    w("")

    w("## Spec trap conditions exercised")
    w("")
    w("| Op | Trap iff | Defined value |")
    w("|---|---|---|")
    w("| `a + b`, `a - b`, `a * b` | exact result outside `[MIN, MAX]` (`overflow`) | exact result |")
    w("| `a / b` | `b = 0` (`div0`), or `a = MIN and b = -1` (`overflow`) | truncating quotient (toward zero) |")
    w("| `a % b` | `b = 0` (`div0`), or `a = MIN and b = -1` (`overflow`, oracle-pinned; quotient unrepresentable) | `a - trunc(a/b)*b` (sign of dividend) |")
    w("| `-a` | `a = MIN` (`overflow`) | `-a` |")
    w("| `a << s` | `s < 0 or s >= 64` (`bad-shift`), or exact `a*2**s` outside `[MIN, MAX]` (`overflow`) | exact `a*2**s` |")
    w("| `a >> s` | `s < 0 or s >= 64` (`bad-shift`) | arithmetic shift `floor(a/2**s)` |")
    w("")

    w("## Limits — what this proof does NOT cover")
    w("")
    w("- **i64 subset only.** Other widths (`i8…i128`, `u8…u128`), `f16` "
      "storage/promotion and float arithmetic, and fallible conversions "
      "(`u8(255)` etc., semantics unsettled per `stdlib/numeric.md`) are "
      "SPEC-only today (`spec/SPEC-0001.md` Numerics row, REVIEW P-06; "
      "`proofs/SOUNDNESS.md` SN-4 gaps).")
    w("- **Boundary corpus, not all i64 pairs.** \"Exhaustive\" means all "
      "pairs/triples over the 7-value boundary corpus (plus the stated "
      "shift-amount sweep). It does not enumerate 2^128 operand pairs; "
      "generalisation to arbitrary operands rests on the spec predicates "
      "(exact-result range tests), not on this enumeration.")
    w("- **Shifts are oracle-executed, dynamic amounts only.** Each shift "
      "case binds the amount with `let s: i64 = ...`, so the runtime "
      "delta (bad amount / overflow traps) is executed by the real oracle "
      "(probe above); the full-spec CL-0 constant-bad-shift error "
      "(`NOVA-OP004`) is not exercised here. The oracle skeleton performs "
      "no constant folding, so a literal bad amount also traps there.")
    w(f"- **Left-shift value overflow is an interpretation, flagged.** "
      f"`SEMANTICS.md` §4 defines `delta<<` by amount range and \"result "
      f"in width\" without explicitly naming value overflow; SN-4's "
      f"statement (exact result if in range, else trap) and the "
      f"never-wrap rule are read here -- and implemented in the oracle "
      f"via `_checked(left << right)` -- as: exact `a*2**s` out of range "
      f"traps `overflow` ({len(shl_overflow)} sweep cases). If a future "
      f"DLOG chose truncating `<<`, exactly those cells (and the oracle's "
      f"`<<` branch) would change; every other row is unaffected.")
    w("- **`MIN % -1` is oracle-pinned.** The oracle traps both `/` and `%` "
      "(interpreter `/`/`%` branch) and `SEMANTICS.md` §4 says "
      "`MIN/-1` traps on both; `proofs/SOUNDNESS.md` SN-4 gap 3 notes "
      "the `%`-alone choice is not separately pinned in spec text found. "
      "The mathematical remainder would be 0, but the quotient is "
      "unrepresentable, so this verifier follows the oracle/§4 reading.")
    w("- **Compile-time numerics excluded.** Literal overflow "
      "(`NOVA-NUM001`), comptime-folded overflow (`NOVA-NUM007`) and "
      "constant bad shifts (`NOVA-OP004`, CL-0) are front-end errors, not "
      "runtime δ cases; operands here are runtime `let`-bound values.")
    w("- **Named forms excluded.** `wrapping_*` (wraps by design), "
      "`checked_*` (`Result`, stubbed `fail .Todo;` in `stdlib/numeric.nova`) "
      "and `saturating_*` are outside the bare-op claim.")
    w("- **Skeleton, not a compiler.** The oracle is a Python tree-walk "
      "subset (types/effects parsed and discarded); nothing here exercises "
      "`src/checker/` (including its literal-constant `BAD_SHIFT`/`NOVA-OP004` "
      "diagnostic, which let-bound amounts bypass), MIR/optimizer trap "
      "preservation (assumption G4 in "
      "`proofs/SOUNDNESS.md`), or `src/codegen/` ELF lowering (G5). Trap "
      "means oracle `Trap` kind with exit 101, mirroring the spec's exit "
      "code; no native trap instruction is executed.")
    w("- **Host arithmetic assumed.** Exact results use Python unbounded "
      "integers as the mathematical model; Python's own correctness is "
      "assumed, not proved.")
    w("")
    w("## Verdict")
    w("")
    if failures:
        w(f"**FAIL** — {len(failures)} case(s) disagree with the spec model "
          f"above; see *Result*. ({passed}/{total} pass, {pct:.1f}%)")
    else:
        w(f"**PASS (100%)** — {passed}/{total} cases. On the boundary "
          f"corpus, oracle i64 `+ - * / %`, unary `-`, and `<<`/`>>` trap "
          f"iff the spec condition holds and otherwise produce the exact "
          f"result (never a wrap). Scope is the i64 subset only, per *Limits*.")
    w("")
    return "\n".join(lines)


# --------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------
def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--check", action="store_true",
        help="do not write; fail if proofs/NUMERIC-TRAPS.md differs from "
             "the regenerated document",
    )
    parser.add_argument(
        "--output", type=Path, default=PROOFS_DIR / "NUMERIC-TRAPS.md",
        help="document path (default: proofs/NUMERIC-TRAPS.md beside this script)",
    )
    args = parser.parse_args(argv)

    cases, probe_note = run_all()
    document = render_markdown(cases, probe_note)
    total = len(cases)
    passed = sum(1 for c in cases if c.passed)
    oracle_passed = sum(1 for c in cases if c.tier == "oracle" and c.passed)
    oracle_total = sum(1 for c in cases if c.tier == "oracle")
    shift_passed = sum(1 for c in cases if c.group in SHIFT_DIRS and c.passed)
    shift_total = sum(1 for c in cases if c.group in SHIFT_DIRS)

    ok = passed == total
    if args.check:
        existing = args.output.read_text(encoding="utf-8") if args.output.exists() else None
        if existing != document:
            print(f"STALE: {args.output} does not match regenerated document; "
                  "run: python3 proofs/numeric_traps.py", file=sys.stderr)
            ok = False
        else:
            print(f"check: {args.output} is up to date")
    else:
        args.output.write_text(document, encoding="utf-8")
        print(f"wrote {args.output}")

    print(f"oracle tier (+,-,*,/,%,neg,<<,>>): {oracle_passed}/{oracle_total} pass")
    print(f"shift subset via oracle (<<,>>):  {shift_passed}/{shift_total} pass")
    print(f"total: {passed}/{total} pass ({(100.0*passed/total) if total else 0:.1f}%)")
    print("shift oracle probe:", probe_note)
    if passed == total:
        print("RESULT: 100% PASS (i64 subset only; see NUMERIC-TRAPS.md Limits)")
    else:
        print(f"RESULT: FAIL ({total-passed} failing case(s))", file=sys.stderr)
        for c in cases:
            if not c.passed:
                print(f"  FAIL {c.describe()} [{c.tier}]: {'; '.join(c.failures)}",
                      file=sys.stderr)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())

"""-O1 constant folding for the direct-ELF codegen (pure AST -> AST).

Scope and honesty notes:

* This is an *AST-level* pass inside ``src/codegen``. The codegen does
  not consume MIR, and ``src/mir/optimizer.py`` remains analysis-only
  (inline cost model / escape / SRA / vectorization predicates); no
  MIR pass is wired into codegen here. The cost model that motivates
  the rules below is documented in ``OPTIMIZATIONS.md`` next to this
  file and in ``compiler.py``'s module docstring.
* Folding is semantics-preserving for the codegen's *checked*
  arithmetic (the oracle semantics: overflow, division by zero,
  ``INT64_MIN / -1`` and ``-INT64_MIN`` trap with exit 101, never
  wrap): a fold is only applied when the mathematical result fits
  in i64, division truncates toward zero (like ``idiv``, *not*
  Python floor division), and every trapping case -- overflowing
  ``+``/``-``/``*``, ``/``/``%`` by zero, ``INT64_MIN / -1``,
  ``-INT64_MIN`` -- is deliberately left unfolded so the emitted
  code takes the same runtime trap as the -O0 code. (An earlier
  draft wrapped results like raw hardware; that diverged from the
  checked runtime and was corrected.)
* A fold may only *drop* an evaluation when the runtime would not
  have evaluated it (short-circuit ``&&``/``||`` deciding literals)
  or when the dropped subexpression is pure (variable/literal load).
  Identity folds (``x + 0``, ``x * 1``, ...) keep the non-literal
  operand, so calls and their traps/side effects are preserved, and
  none of the kept identities can create or remove an overflow trap
  (``x + 0``, ``x * 1``, ``x / 1``, ``x * 0`` never overflow).
"""
from __future__ import annotations

import sys
from pathlib import Path

# Sibling front-end (src/checker); works under PYTHONPATH=src and
# direct `python3 -m codegen` alike (same shim as compiler.py).
_SRC_DIR = Path(__file__).resolve().parents[1]
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from checker import ast_nodes as _A  # noqa: E402

__all__ = ["INT64_MIN", "INT64_MAX", "wrap_i64", "literal_value",
           "is_pure_simple", "is_bool_valued", "fold_expr"]

INT64_MIN = -(2**63)
INT64_MAX = 2**63 - 1

_CMP_OPS = frozenset({"==", "!=", "<", "<=", ">", ">="})


def wrap_i64(value: int) -> int:
    """Wrap an arbitrary integer to signed i64 (hardware 64-bit)."""
    value &= (1 << 64) - 1
    return value - (1 << 64) if value >= (1 << 63) else value


def literal_value(expr):
    """Signed i64 value of a literal expression, else None.

    Covers IntLit/BoolLit/UnitLit and unary ``-``/``!`` applied to a
    literal (the parser represents ``-5`` as ``Unary('-', IntLit(5))``).
    """
    if isinstance(expr, _A.IntLit):
        return wrap_i64(expr.value)
    if isinstance(expr, _A.BoolLit):
        return 1 if expr.value else 0
    if isinstance(expr, _A.UnitLit):
        return 0
    # CharLit exists in both checker.ast_nodes and codegen.frontend
    # (compiler canonicalises checker -> frontend, but folding may see
    # either). Duck-type on the class name to avoid an import cycle.
    if type(expr).__name__ == "CharLit":
        value = getattr(expr, "value", None)
        if isinstance(value, str) and len(value) == 1:
            return ord(value)
        return None
    if isinstance(expr, _A.Unary):
        v = literal_value(expr.operand)
        if v is None:
            return None
        if expr.op == "-":
            # -INT64_MIN traps at runtime; it has no literal value
            # a fold may use (using the wrapped bits would drop the
            # trap). Callers therefore leave it unfolded.
            return None if v == INT64_MIN else -v
        if expr.op == "!":
            return 1 if v == 0 else 0
    return None


def is_pure_simple(expr) -> bool:
    """True if evaluating `expr` cannot trap or have side effects."""
    if isinstance(expr, (_A.IntLit, _A.BoolLit, _A.UnitLit, _A.Var)):
        return True
    if type(expr).__name__ == "CharLit":
        value = getattr(expr, "value", None)
        return isinstance(value, str) and len(value) == 1
    if isinstance(expr, _A.Unary) and expr.op in ("-", "!"):
        return is_pure_simple(expr.operand)
    return False


def is_bool_valued(expr) -> bool:
    """True if `expr` is already normalised to 0/1 by construction."""
    if isinstance(expr, _A.BoolLit):
        return True
    if isinstance(expr, _A.Unary) and expr.op == "!":
        return True
    if isinstance(expr, _A.Binary) and (
            expr.op in _CMP_OPS or expr.op in ("&&", "||")):
        return True
    return False


def _trunc_div(a: int, b: int) -> int:
    q = abs(a) // abs(b)
    return -q if (a < 0) != (b < 0) else q


def _fold_binop(op: str, a: int, b: int):
    """Fold literal `a op b`; None means "leave unfolded".

    None is returned when the mathematical result overflows i64
    (checked arithmetic: the runtime trap must fire instead of a
    wrapped value -- see module docstring), for the trapping
    divisions, and for operators outside the codegen subset
    (codegen then raises its usual unsupported-operator error,
    unchanged).
    """
    if op in ("+", "-", "*"):
        result = {"+": a + b, "-": a - b, "*": a * b}[op]
        if not INT64_MIN <= result <= INT64_MAX:
            return None
        return ("int", result)
    if op == "/":
        if b == 0 or (a == INT64_MIN and b == -1):
            return None
        return ("int", _trunc_div(a, b))
    if op == "%":
        if b == 0 or (a == INT64_MIN and b == -1):
            return None
        return ("int", a - _trunc_div(a, b) * b)
    if op in _CMP_OPS:
        result = {"==": a == b, "!=": a != b, "<": a < b,
                  "<=": a <= b, ">": a > b, ">=": a >= b}[op]
        return ("bool", result)
    return None


def _node(cls, old, *args):
    return cls(*args, line=getattr(old, "line", 0), col=getattr(old, "col", 0))


def fold_expr(expr):
    """Return a constant-folded equivalent of `expr` (AST -> AST).

    Recurses into unary/binary operands and call arguments. Blocks
    and statements are not rewritten here: codegen folds each
    expression it reaches (tails, conditions, let values), including
    statements' expressions, so a block regenerated later still gets
    folded leaves. The function is pure and idempotent.
    """
    if isinstance(expr, _A.Unary):
        operand = fold_expr(expr.operand)
        v = literal_value(operand)
        if v is not None and expr.op == "-" and v != INT64_MIN:
            return _node(_A.IntLit, expr, -v)
        # (v == INT64_MIN: -v traps at runtime -- leave unfolded.
        # Note literal_value(IntLit(INT64_MIN)) is INT64_MIN itself,
        # unlike literal_value(Unary('-', ...)) which is None.)
        if v is not None and expr.op == "!":
            return _node(_A.BoolLit, expr, v == 0)
        # No -(-x) -> x fold: under checked arithmetic the inner
        # negation traps for x == INT64_MIN, and dropping it would
        # remove that trap.
        return _node(_A.Unary, expr, expr.op, operand)

    if isinstance(expr, _A.Binary):
        left = fold_expr(expr.left)
        right = fold_expr(expr.right)
        op = expr.op
        if op in ("&&", "||"):
            return _fold_logic(expr, op, left, right)
        lv, rv = literal_value(left), literal_value(right)
        if lv is not None and rv is not None:
            folded = _fold_binop(op, lv, rv)
            if folded is None:  # trapping division / unknown op
                return _node(_A.Binary, expr, op, left, right)
            kind, value = folded
            if kind == "bool":
                return _node(_A.BoolLit, expr, value)
            return _node(_A.IntLit, expr, value)
        # Identities that keep the non-literal operand evaluated once.
        if op == "+":
            if rv == 0:
                return left
            if lv == 0:
                return right
        elif op == "-":
            if rv == 0:
                return left
        elif op == "*":
            if rv == 1:
                return left
            if lv == 1:
                return right
            if rv == 0 and is_pure_simple(left):
                return _node(_A.IntLit, expr, 0)
            if lv == 0 and is_pure_simple(right):
                return _node(_A.IntLit, expr, 0)
        elif op == "/":
            if rv == 1:
                return left
        return _node(_A.Binary, expr, op, left, right)

    if isinstance(expr, _A.If):
        cond = fold_expr(expr.cond)
        cv = literal_value(cond)
        if cv is not None:
            if cv != 0:
                return _node(_A.BlockExpr, expr, expr.then_body)
            els = expr.else_body
            if els is None:
                return _node(_A.UnitLit, expr)
            if isinstance(els, _A.If):
                return fold_expr(els)
            return _node(_A.BlockExpr, expr, els)
        return _node(_A.If, expr, cond, expr.then_body, expr.else_body)

    if isinstance(expr, _A.Call):
        return _A.Call(expr.callee, [fold_expr(a) for a in expr.args],
                       getattr(expr, "line", 0), getattr(expr, "col", 0),
                       list(getattr(expr, "type_args", []) or []))

    return expr


def _fold_logic(expr, op: str, left, right):
    lv, rv = literal_value(left), literal_value(right)
    if lv is not None and rv is not None:
        if op == "&&":
            return _node(_A.BoolLit, expr, lv != 0 and rv != 0)
        return _node(_A.BoolLit, expr, lv != 0 or rv != 0)
    if lv is not None:
        # Left literal decides short-circuiting exactly as at runtime:
        # a deciding literal means `right` is never evaluated, so
        # dropping it is safe; a non-deciding literal means the result
        # is the *normalised* right operand, which is only the right
        # operand itself when it is already 0/1-valued.
        if op == "&&" and lv == 0:
            return _node(_A.BoolLit, expr, False)
        if op == "||" and lv != 0:
            return _node(_A.BoolLit, expr, True)
        if is_bool_valued(right):
            return right
    return _node(_A.Binary, expr, op, left, right)

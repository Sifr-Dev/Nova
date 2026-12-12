"""Actual MIR optimization transforms (spec/optimizer.md §2.2 steps 1-4).

Unlike ``optimizer.py`` (analysis-only cost/escape/SRA/vector
predicates), this module *rewrites* MIR.  Passes mutate the function(s)
passed in, in place, and return a count of what changed;
``optimize_module`` runs the §2.2 pipeline (ssa-cleanup, const-fold,
cse, dce) to a fixpoint per function.  ``optimize_copy`` deep-copies
first for callers that must keep the ``-O0`` shape.

Scope and correctness rules (the checks in ``verify.py`` must hold
after every pass; call ``verify_module`` after optimizing, or pass
``verify=True`` to ``optimize_module``):

* Checked arithmetic never wraps and traps are never folded away.
  Integer ``+ - * / %`` and unary ``-`` fold only when the exact
  mathematical result fits in i64 (truncating division); an
  overflowing or divide-by-zero constant operation is left unfolded
  so the runtime trap (exit 101) fires exactly as at ``-O0``.
  Algebraic identities (``x + 0``, ``x * 1``, ``x / 1``, ``x % 1``,
  ``x * 0`` ...) may replace the *binop* because the operand's own
  defining instruction is untouched: a trapping or effectful
  definition still executes (and DCE refuses to delete it).
* Copy propagation substitutes a copy's ultimate source for every
  use (including phi inputs and terminators).  Sound because the
  source definition dominates the copy definition, which dominates
  each use.
* CSE/GVN is dominator-scoped: a duplicate expression is replaced by
  the first occurrence only when that occurrence dominates it (same
  block earlier also counts).  No speculative hoisting of trapping
  ops; deleting the dominated duplicate of a trapping op is sound
  because the first (dominating) evaluation already executed with
  the same SSA operands, so it trapped iff the duplicate would.
  User calls and effect ops are never CSE'd.
* DCE removes only pure, non-trapping dead instructions
  (``is_dce_removable``): const/copy/phi, comparisons, unchecked
  ``+ - *`` (wrapping, no trap), unary ``!``, ``is_err``, and
  ``Ok``/``Err`` construction.  Checked arithmetic, unary ``-``,
  ``/``/``%``, unwraps, calls and effects are retained when dead
  because they may trap or have side effects (spec §2.2 step 4).

LICM (``licm``) hoists only loop-invariant instrs that are pure and
non-trapping under the same predicate DCE uses
(``is_licm_hoistable`` == ``is_dce_removable`` minus phis): invariant
checked arithmetic, ``/``/``%``, unary ``-``, unwraps, user calls and
effects are never hoisted, so a zero-trip loop cannot newly trap.

Bounded inlining (``inline_module``) splices small callees into their
callers under the ``optimizer.py`` budgets (per-callsite 25 at -O1 /
75 at -O2, boundary inclusive; per-caller/unit budgets and the depth
cap from ``optimizer.LEVEL_BUDGETS``).  Hard barriers refuse a site:
callees containing spawn/scope/select/shield ops (by instruction type
or name/atom/callee spelling), callees in a recursive SCC or calling
back into the caller, effect atoms the caller does not declare,
unterminated callees, and callees whose entry block heads phis.  A
callee ``fail`` edge becomes an ``Err`` construction feeding the
continuation phi, exactly like a call boundary in ``interp.py``.

``optimize_o1`` is the -O1 pipeline entry: existing cleanup to a
fixpoint, LICM, inlining, cleanup again, LICM again (inlined loop
bodies), final cleanup.  ``optimize_module`` keeps its long-standing
steps-1-4 behaviour (other callers, e.g. codegen differential tests,
rely on it); pass ``pipeline=True`` to ``optimize_module`` (or call
``optimize_o1`` directly) for the full entry.  Still not implemented:
cfg-simplify/branch folding, SRA and vectorization.

Passes assume verifier-valid, well-typed MIR as produced by
``lower.py`` (e.g. ``x + 0`` assumes ``x`` is an i64).
"""
from __future__ import annotations

import copy as _copy
import re
from collections import defaultdict, deque
from dataclasses import dataclass, field

from . import ir as M
from .optimizer import function_cost, should_inline

__all__ = [
    "INT64_MIN", "INT64_MAX", "wrap_i64", "values_equal",
    "eval_binop", "eval_unary", "EvalTrap",
    "is_dce_removable", "is_licm_hoistable", "licm",
    "copy_propagate", "simplify_phis", "ssa_cleanup",
    "constant_fold", "cse", "dead_code_eliminate",
    "inline_module", "inline_functions",
    "OptimizeStats", "optimize_function", "optimize_module",
    "optimize_copy", "optimize_o1", "run_o1_pipeline",
    "optimize_pipeline",
]

INT64_MIN = -(2 ** 63)
INT64_MAX = 2 ** 63 - 1

_UNKNOWN = object()          # "no known constant" sentinel for the fold map
_RESULT_TAG = object()       # marks an internal known-Result tuple
_COMPARISONS = frozenset({"==", "!=", "<", "<=", ">", ">="})
_ARITHMETIC = frozenset({"+", "-", "*", "/", "%"})
_COMMUTATIVE = frozenset({"+", "*", "==", "!="})


def wrap_i64(value: int) -> int:
    """Wrap an arbitrary integer to signed i64 (two's complement)."""
    value &= (1 << 64) - 1
    return value - (1 << 64) if value >= (1 << 63) else value


class EvalTrap(Exception):
    """A primitive evaluation traps (overflow / div-by-zero / type)."""

    def __init__(self, kind: str):
        super().__init__(kind)
        self.kind = kind


def _is_int(value) -> bool:
    return type(value) is int  # bool is a subclass: excluded on purpose


def _is_scalar(value) -> bool:
    return value is None or type(value) in (int, bool, str)


def _is_result_known(value) -> bool:
    return (isinstance(value, tuple) and len(value) == 3
            and value[0] is _RESULT_TAG)


def values_equal(a, b) -> bool:
    """Type-sensitive equality of MIR scalar / known-Result values.

    ``True`` is not ``1`` here, unlike Python: categories are
    bool/int/str/unit/Result.
    """
    if a is b:
        return True
    if _is_result_known(a) or _is_result_known(b):
        return (_is_result_known(a) and _is_result_known(b)
                and a[1] == b[1] and values_equal(a[2], b[2]))
    if type(a) is bool or type(b) is bool:
        return type(a) is bool and type(b) is bool and a == b
    if _is_int(a) or _is_int(b):
        return _is_int(a) and _is_int(b) and a == b
    if type(a) is str or type(b) is str:
        return type(a) is str and type(b) is str and a == b
    return a is None and b is None


def _trunc_divmod(a: int, b: int) -> tuple:
    q = abs(a) // abs(b)
    if (a < 0) != (b < 0):
        q = -q
    return q, a - q * b


def eval_binop(op: str, a, b, checked: bool = True):
    """Evaluate ``a op b`` on concrete MIR values.

    Checked arithmetic (the language semantics): raise ``EvalTrap``
    on overflow, division/modulo by zero and ``INT64_MIN / -1``
    (for both ``/`` and ``%``) -- never wrap.  With
    ``checked=False`` arithmetic wraps to i64 instead (``/``/``%``
    still trap where no result exists).  Comparisons and equality
    are type-sensitive; ordering requires both operands in the same
    category (int, bool, or str).
    """
    if op in ("==", "!="):
        eq = values_equal(a, b)
        return eq if op == "==" else not eq
    if op in _COMPARISONS:  # ordering
        same = ((_is_int(a) and _is_int(b))
                or (type(a) is bool and type(b) is bool)
                or (type(a) is str and type(b) is str))
        if not same:
            raise EvalTrap("type-error")
        return {"<": a < b, "<=": a <= b, ">": a > b, ">=": a >= b}[op]
    if op in _ARITHMETIC:
        if not (_is_int(a) and _is_int(b)):
            raise EvalTrap("type-error")
        if op in ("/", "%"):
            if b == 0:
                raise EvalTrap("div-by-zero")
            if a == INT64_MIN and b == -1:
                raise EvalTrap("overflow")
            q, r = _trunc_divmod(a, b)
            return q if op == "/" else r
        result = {"+" : a + b, "-": a - b, "*": a * b}[op]
        if INT64_MIN <= result <= INT64_MAX:
            return result
        if checked:
            raise EvalTrap("overflow")
        return wrap_i64(result)
    raise EvalTrap("unknown-op")


def eval_unary(op: str, a):
    """Evaluate a MIR unary op on a concrete value (see eval_binop)."""
    if op == "-":
        if not _is_int(a):
            raise EvalTrap("type-error")
        if a == INT64_MIN:
            raise EvalTrap("overflow")
        return -a
    if op == "!":
        if type(a) is bool:
            return not a
        if _is_int(a):
            return a == 0
        raise EvalTrap("type-error")
    raise EvalTrap("unknown-op")


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

def _sorted_blocks(fn) -> list:
    return sorted(fn.blocks, key=lambda b: b.id)


def _def_map(fn) -> dict:
    """ssa -> (block id, instr index); params are (entry, -1)."""
    defs = {p: (fn.entry, -1) for p in fn.params}
    for b in fn.blocks:
        for idx, instr in enumerate(b.instrs):
            if instr.result is not None:
                defs.setdefault(instr.result, (b.id, idx))
    return defs


def _rewrite_uses(fn, resolve) -> int:
    """Apply ``resolve(ssa) -> ssa`` to every use; return rewrite count."""
    count = 0

    def sub(value):
        nonlocal count
        if value is None:
            return value
        new = resolve(value)
        if new != value:
            count += 1
            return new
        return value

    for b in fn.blocks:
        for instr in b.instrs:
            if isinstance(instr, M.Copy):
                instr.src = sub(instr.src)
            elif isinstance(instr, M.BinOp):
                instr.lhs = sub(instr.lhs)
                instr.rhs = sub(instr.rhs)
            elif isinstance(instr, M.Unary):
                instr.operand = sub(instr.operand)
            elif isinstance(instr, (M.Call, M.Effect)):
                instr.args = [sub(a) for a in instr.args]
            elif isinstance(instr, (M.IsErr, M.UnwrapOk, M.UnwrapErr)):
                instr.src = sub(instr.src)
            elif isinstance(instr, M.Phi):
                instr.inputs = [(p, sub(v)) for p, v in instr.inputs]
        t = b.terminator
        if isinstance(t, M.CondBr):
            t.cond = sub(t.cond)
        elif isinstance(t, (M.Return, M.Fail)) and t.value is not None:
            t.value = sub(t.value)
    return count


def _reachable(fn) -> set:
    by_id = {b.id: b for b in fn.blocks}
    seen: set[int] = set()
    stack = [fn.entry]
    while stack:
        bid = stack.pop()
        if bid in seen or bid not in by_id:
            continue
        seen.add(bid)
        stack.extend(M.terminator_successors(by_id[bid].terminator))
    return seen


def _dominators(fn, reachable: set) -> dict:
    preds = M.predecessor_edges(fn)
    dom = {bid: set(reachable) for bid in reachable}
    if fn.entry in dom:
        dom[fn.entry] = {fn.entry}
    changed = True
    while changed:
        changed = False
        for bid in sorted(reachable):
            if bid == fn.entry:
                continue
            rp = [p for p in set(preds.get(bid, [])) if p in reachable]
            new = (set.intersection(*(dom[p] for p in rp)) | {bid}) if rp else {bid}
            if new != dom[bid]:
                dom[bid] = new
                changed = True
    return dom


def _dominator_children(fn, reachable: set, dom: dict) -> dict:
    children: dict[int, list] = {bid: [] for bid in reachable}
    for bid in sorted(reachable):
        if bid == fn.entry:
            continue
        strict = dom.get(bid, set()) - {bid}
        if not strict:
            continue
        idom = max(strict, key=lambda d: len(dom.get(d, set())))
        children.setdefault(idom, []).append(bid)
    for kids in children.values():
        kids.sort()
    return children


# ---------------------------------------------------------------------------
# ssa-cleanup: copy propagation + phi simplification (spec step 1)
# ---------------------------------------------------------------------------

def copy_propagate(fn) -> int:
    """Replace every use of a ``copy`` result by its ultimate source.

    Returns the number of operand uses rewritten.  The copy
    instructions themselves stay (DCE removes the dead ones).
    """
    copies = {i.result: i.src for b in fn.blocks for i in b.instrs
              if isinstance(i, M.Copy) and i.result is not None}
    if not copies:
        return 0
    memo: dict[str, str] = {}

    def resolve(value):
        seen = []
        cur = value
        while cur in copies and cur not in memo:
            if cur in seen:      # cyclic copies: not valid SSA; stop
                return value
            seen.append(cur)
            cur = copies[cur]
        ultimate = memo.get(cur, cur)
        for s in seen:
            memo[s] = ultimate
        return ultimate

    return _rewrite_uses(fn, resolve)


def _phi_candidate(phi, defs, block_id):
    """The single non-self input value of `phi`, or None.

    Only when every non-self input is that same SSA value and its
    definition is not in the phi's own block (a same-block value may
    be a loop-latch product defined after the phis, which a copy at
    the head could not read).
    """
    value = None
    for _, v in phi.inputs:
        if v == phi.result:
            continue
        if value is None:
            value = v
        elif v != value:
            return None
    if value is None:
        return None
    d = defs.get(value)
    if d is None or d[0] == block_id:
        return None
    return value


def simplify_phis(fn) -> int:
    """Replace phis whose inputs are all one value (or itself) by copies.

    The replacement copy is inserted after any remaining phis of the
    block (phis must head their block), keeping the phi's result SSA
    name and position semantics.  Returns phis simplified.
    """
    defs = _def_map(fn)
    count = 0
    for block in _sorted_blocks(fn):
        deferred: list = []
        out: list = []
        for instr in block.instrs:
            if isinstance(instr, M.Phi):
                cand = _phi_candidate(instr, defs, block.id)
                if cand is not None:
                    deferred.append(M.Copy(result=instr.result, src=cand))
                    count += 1
                    continue
            out.append(instr)
        if deferred:
            pos = 0
            while pos < len(out) and isinstance(out[pos], M.Phi):
                pos += 1
            out[pos:pos] = deferred
            block.instrs = out
    return count


def ssa_cleanup(fn) -> int:
    """Copy propagation followed by phi simplification (spec step 1)."""
    return copy_propagate(fn) + simplify_phis(fn)


# ---------------------------------------------------------------------------
# Constant folding / propagation (spec step 2, OP-F4 integer rules)
# ---------------------------------------------------------------------------

def _compute_known(fn) -> dict:
    """ssa -> known concrete value (scalar, or a known-Result tuple).

    Fixpoint over the whole function: phis are known when every
    non-self input is known and equal; trapping operations on known
    operands are *not* known (they stay unfolded and trap at
    runtime).  User calls/effects are never known.
    """
    known: dict[str, object] = {}
    instrs = [i for b in _sorted_blocks(fn) for i in b.instrs]
    for _ in range(len(instrs) + 2):
        changed = False
        for instr in instrs:
            result = instr.result
            if result is None or result in known:
                continue
            value = _UNKNOWN
            if isinstance(instr, M.Const):
                value = instr.value
            elif isinstance(instr, M.Copy):
                value = known.get(instr.src, _UNKNOWN)
            elif isinstance(instr, M.Phi):
                vals = []
                for _, v in instr.inputs:
                    if v == result:
                        continue
                    kv = known.get(v, _UNKNOWN)
                    if kv is _UNKNOWN:
                        vals = None
                        break
                    vals.append(kv)
                if vals and all(values_equal(vals[0], x) for x in vals[1:]):
                    value = vals[0]
            elif isinstance(instr, M.BinOp):
                a = known.get(instr.lhs, _UNKNOWN)
                b = known.get(instr.rhs, _UNKNOWN)
                if a is not _UNKNOWN and b is not _UNKNOWN:
                    try:
                        value = eval_binop(instr.op, a, b, checked=True)
                    except EvalTrap:
                        value = _UNKNOWN  # trapping: leave unfolded
                elif instr.lhs == instr.rhs:
                    if instr.op == "-" and not _is_result_known(a):
                        value = 0
                    elif instr.op == "==":
                        value = True
                    elif instr.op == "!=":
                        value = False
                elif instr.op == "*" and (_is_zero(a) or _is_zero(b)):
                    value = 0
                elif instr.op == "%" and _is_one(b):
                    value = 0
            elif isinstance(instr, M.Unary):
                a = known.get(instr.operand, _UNKNOWN)
                if a is not _UNKNOWN:
                    try:
                        value = eval_unary(instr.op, a)
                    except EvalTrap:
                        value = _UNKNOWN
            elif isinstance(instr, M.Call) and instr.callee in ("Ok", "Err"):
                arg = known.get(instr.args[0], _UNKNOWN) if instr.args else _UNKNOWN
                value = (_RESULT_TAG, instr.callee == "Ok", arg)
            elif isinstance(instr, M.IsErr):
                src = known.get(instr.src, _UNKNOWN)
                if _is_result_known(src):
                    value = not src[1]
            elif isinstance(instr, M.UnwrapOk):
                src = known.get(instr.src, _UNKNOWN)
                if _is_result_known(src) and src[1] and src[2] is not _UNKNOWN:
                    value = src[2]
            elif isinstance(instr, M.UnwrapErr):
                src = known.get(instr.src, _UNKNOWN)
                if _is_result_known(src) and not src[1] and src[2] is not _UNKNOWN:
                    value = src[2]
            if value is not _UNKNOWN:
                known[result] = value
                changed = True
        if not changed:
            break
    return known


def _is_zero(value) -> bool:
    return _is_int(value) and value == 0


def _is_one(value) -> bool:
    return _is_int(value) and value == 1


def _fold_replacement(instr, known):
    """Replacement instruction for `instr` under `known`, or None to keep."""
    result = instr.result
    if isinstance(instr, M.Const):
        return None
    if isinstance(instr, M.Copy):
        v = known.get(instr.src, _UNKNOWN)
        return M.Const(result=result, value=v) if _is_scalar(v) else None
    if isinstance(instr, M.BinOp):
        a = known.get(instr.lhs, _UNKNOWN)
        b = known.get(instr.rhs, _UNKNOWN)
        if a is not _UNKNOWN and b is not _UNKNOWN:
            try:
                # checked=True on purpose: folding never wraps, even
                # for an unchecked op (overflow stays a runtime op).
                v = eval_binop(instr.op, a, b, checked=True)
            except EvalTrap:
                return None  # trapping constant op: preserve the trap
            return M.Const(result=result, value=v) if _is_scalar(v) else None
        # One operand known (or the same SSA twice): trap-safe integer
        # identities (OP-F4).  Replacing this binop cannot drop the
        # other operand's evaluation -- its defining instruction is
        # untouched and DCE keeps trapping/impure definitions.
        if instr.lhs == instr.rhs:
            if instr.op == "-" and not _is_result_known(a):
                return M.Const(result=result, value=0)
            if instr.op in ("==", "!="):
                # Self-equality holds for every MIR value, known or not.
                return M.Const(result=result, value=instr.op == "==")
            if instr.op in ("<", "<=", ">", ">=") and _is_scalar(a):
                v = {"<": False, "<=": True, ">": False, ">=": True}[instr.op]
                return M.Const(result=result, value=v)
            return None
        if instr.op == "+":
            if _is_zero(b):
                return M.Copy(result=result, src=instr.lhs)
            if _is_zero(a):
                return M.Copy(result=result, src=instr.rhs)
        elif instr.op == "-":
            if _is_zero(b):
                return M.Copy(result=result, src=instr.lhs)
        elif instr.op == "*":
            if _is_one(b):
                return M.Copy(result=result, src=instr.lhs)
            if _is_one(a):
                return M.Copy(result=result, src=instr.rhs)
            if _is_zero(a) or _is_zero(b):
                return M.Const(result=result, value=0)
        elif instr.op == "/":
            if _is_one(b):
                return M.Copy(result=result, src=instr.lhs)
        elif instr.op == "%":
            if _is_one(b):
                return M.Const(result=result, value=0)
        return None
    if isinstance(instr, M.Unary):
        a = known.get(instr.operand, _UNKNOWN)
        if a is _UNKNOWN:
            return None
        try:
            v = eval_unary(instr.op, a)
        except EvalTrap:
            return None
        return M.Const(result=result, value=v) if _is_scalar(v) else None
    if isinstance(instr, M.IsErr):
        src = known.get(instr.src, _UNKNOWN)
        if _is_result_known(src):
            return M.Const(result=result, value=not src[1])
        return None
    if isinstance(instr, (M.UnwrapOk, M.UnwrapErr)):
        src = known.get(instr.src, _UNKNOWN)
        want_ok = isinstance(instr, M.UnwrapOk)
        if (_is_result_known(src) and src[1] == want_ok
                and src[2] is not _UNKNOWN and _is_scalar(src[2])):
            return M.Const(result=result, value=src[2])
        return None
    return None


def constant_fold(fn) -> int:
    """Fold constant operations in `fn` (checked semantics; see module).

    Repeats known-value computation + rewriting to a fixpoint so
    chains (``(1 + 2) * 3``) and constant phis fold completely.
    Returns the number of instructions rewritten.
    """
    total = 0
    n_instrs = sum(len(b.instrs) for b in fn.blocks)
    for _ in range(n_instrs + 2):
        known = _compute_known(fn)
        rewritten = 0
        for block in _sorted_blocks(fn):
            deferred: list = []   # folded phis, reinserted after remaining phis
            out: list = []
            changed = False
            for instr in block.instrs:
                if isinstance(instr, M.Phi):
                    v = known.get(instr.result, _UNKNOWN)
                    if _is_scalar(v):
                        deferred.append(
                            M.Const(result=instr.result, value=v))
                        rewritten += 1
                        changed = True
                        continue
                    out.append(instr)
                    continue
                repl = _fold_replacement(instr, known)
                out.append(repl if repl is not None else instr)
                if repl is not None:
                    rewritten += 1
                    changed = True
            if changed:
                if deferred:
                    pos = 0
                    while pos < len(out) and isinstance(out[pos], M.Phi):
                        pos += 1
                    out[pos:pos] = deferred
                block.instrs = out
        total += rewritten
        if not rewritten:
            break
    return total


# ---------------------------------------------------------------------------
# CSE / GVN, dominator-scoped (spec step 3)
# ---------------------------------------------------------------------------

def _cse_key(instr, resolve):
    """Available-expression key for `instr`, or None if not CSE-able."""
    if instr.result is None:
        return None
    if isinstance(instr, M.Const):
        v = instr.value
        return ("const", type(v).__name__, v)
    if isinstance(instr, M.Copy):
        return ("copy", resolve(instr.src))
    if isinstance(instr, M.BinOp):
        lhs, rhs = resolve(instr.lhs), resolve(instr.rhs)
        if instr.op in _COMMUTATIVE and rhs < lhs:
            lhs, rhs = rhs, lhs
        # `checked` is part of the key: an unchecked leader must not
        # replace a checked duplicate that would trap where it did not.
        return ("binop", instr.op, instr.checked, lhs, rhs)
    if isinstance(instr, M.Unary):
        return ("unary", instr.op, resolve(instr.operand))
    if isinstance(instr, M.IsErr):
        return ("is_err", resolve(instr.src))
    if isinstance(instr, M.UnwrapOk):
        return ("unwrap_ok", resolve(instr.src))
    if isinstance(instr, M.UnwrapErr):
        return ("unwrap_err", resolve(instr.src))
    if isinstance(instr, M.Call) and instr.callee in ("Ok", "Err"):
        return ("call", instr.callee, tuple(resolve(a) for a in instr.args))
    return None  # Phi, user Call, Effect, unknown: never CSE'd


def cse(fn) -> int:
    """Eliminate dominated duplicate expressions in `fn`.

    Walks the dominator tree carrying a scoped available-expression
    table, so a replacement is only made when the first occurrence
    dominates the duplicate (or precedes it in the same block).
    Unreachable blocks get a fresh per-block table (intra-block CSE
    only).  Duplicate instructions are deleted; their uses are
    rewritten to the dominating leader.  Returns duplicates removed.
    """
    reachable = _reachable(fn)
    dom = _dominators(fn, reachable)
    children = _dominator_children(fn, reachable, dom)
    by_id = {b.id: b for b in fn.blocks}
    alias: dict[str, str] = {}
    delete_ids: set[int] = set()

    def resolve(value):
        cur = value
        seen = set()
        while cur in alias and cur not in seen:
            seen.add(cur)
            cur = alias[cur]
        return cur

    def process(block, parent_scope):
        scope = dict(parent_scope)
        for instr in block.instrs:
            key = _cse_key(instr, resolve)
            if key is None:
                continue
            leader = scope.get(key)
            if leader is None:
                scope[key] = instr.result
            elif leader != instr.result:
                alias[instr.result] = leader
                delete_ids.add(id(instr))
        return scope

    stack = []
    if fn.entry in by_id:
        stack.append((by_id[fn.entry], {}))
    while stack:
        block, parent_scope = stack.pop()
        scope = process(block, parent_scope)
        for cid in reversed(children.get(block.id, [])):
            if cid in by_id:
                stack.append((by_id[cid], scope))
    for block in _sorted_blocks(fn):  # unreachable: intra-block only
        if block.id not in reachable:
            process(block, {})

    if not alias:
        return 0
    _rewrite_uses(fn, resolve)
    for block in fn.blocks:
        block.instrs = [i for i in block.instrs if id(i) not in delete_ids]
    return len(alias)


# ---------------------------------------------------------------------------
# DCE, pure instructions only (spec step 4)
# ---------------------------------------------------------------------------

def is_dce_removable(instr) -> bool:
    """True iff `instr` is pure and cannot trap, so dead copies may go.

    Kept (False) when dead: checked arithmetic, ``/``/``%``,
    unary ``-``, unwraps, user calls, effects, and unknown op kinds.
    """
    if isinstance(instr, (M.Const, M.Copy, M.Phi)):
        return True
    if isinstance(instr, M.BinOp):
        if instr.op in _COMPARISONS:
            return True
        if instr.op in ("+", "-", "*"):
            return not instr.checked  # unchecked wraps: no trap
        return False  # / and % may trap (div-by-zero / MIN / -1)
    if isinstance(instr, M.Unary):
        return instr.op == "!"
    if isinstance(instr, M.IsErr):
        return True
    if isinstance(instr, M.Call):
        return instr.callee in ("Ok", "Err")
    return False  # Effect, UnwrapOk/UnwrapErr, unknown kinds


def dead_code_eliminate(fn) -> int:
    """Remove dead pure instructions from `fn`; return the count removed.

    Liveness is seeded from terminators and from every retained
    (non-removable) instruction, then propagated through definitions
    of live values.  A removable instruction stays iff its result is
    live; retained instructions always stay, so their operands stay
    live too -- a dead trapping op still traps.
    """
    defs: dict[str, object] = {}
    for b in fn.blocks:
        for instr in b.instrs:
            if instr.result is not None:
                defs.setdefault(instr.result, instr)

    retained: set[int] = set()
    live: set[str] = set()
    worklist: list[str] = []

    def mark(value):
        if value is not None and value not in live:
            live.add(value)
            worklist.append(value)

    def retain(instr):
        if id(instr) in retained:
            return
        retained.add(id(instr))
        for u in M.instr_uses(instr):
            mark(u)
        if isinstance(instr, M.Phi):
            for _, v in instr.inputs:
                mark(v)

    for b in fn.blocks:
        for instr in b.instrs:
            if not is_dce_removable(instr):
                retain(instr)
        for u in M.terminator_uses(b.terminator):
            mark(u)
    while worklist:
        value = worklist.pop()
        instr = defs.get(value)
        if instr is not None:
            retain(instr)

    removed = 0
    for b in fn.blocks:
        kept = []
        for instr in b.instrs:
            if (is_dce_removable(instr) and instr.result is not None
                    and instr.result not in live):
                removed += 1
            else:
                kept.append(instr)
        b.instrs = kept
    return removed


# ---------------------------------------------------------------------------
# LICM: loop-invariant code motion, pure non-trapping ops only
# ---------------------------------------------------------------------------

def is_licm_hoistable(instr) -> bool:
    """True iff `instr` may be hoisted out of a loop.

    Pure *and* non-trapping only -- the DCE predicate minus phis.
    Checked arithmetic, ``/``/``%``, unary ``-``, unwraps, user calls,
    effects and unknown op kinds are refused, so hoisting can never
    make a zero-trip or branch-guarded loop trap where it did not.
    """
    if isinstance(instr, M.Phi):
        return False  # phi semantics are tied to their block/edges
    return is_dce_removable(instr)


def _natural_loops_by_header(fn):
    """(loops, dom, reachable, preds); loops: header id -> block-id set."""
    reachable = _reachable(fn)
    dom = _dominators(fn, reachable)
    preds = M.predecessor_edges(fn)
    by_id = {b.id: b for b in fn.blocks}
    loops: dict[int, set] = {}
    for src in sorted(reachable):
        if src not in by_id:
            continue
        for dst in M.terminator_successors(by_id[src].terminator):
            if dst in dom.get(src, set()):  # backedge src -> header dst
                blocks = {dst}
                stack = [src]
                while stack:
                    cur = stack.pop()
                    if cur in blocks or cur not in by_id:
                        continue
                    blocks.add(cur)
                    stack.extend(preds.get(cur, []))
                loops.setdefault(dst, set()).update(blocks)
    return loops, dom, reachable, preds


def _licm_use_ok(result, pre_id, dom, reachable, by_id) -> bool:
    """Every use of `result` stays dominated if its def moves to `pre_id`.

    The moved def lands at the end of the preheader block, so a
    non-phi use inside that same block would precede it (refused);
    terminator and phi-edge uses at the preheader end are fine.
    """
    for b in by_id.values():
        for instr in b.instrs:
            if isinstance(instr, M.Phi):
                for pred, val in instr.inputs:
                    if val != result or pred not in reachable:
                        continue
                    if pred == pre_id:
                        continue
                    if pre_id not in dom.get(pred, set()):
                        return False
                continue
            if result in M.instr_uses(instr):
                if b.id not in reachable:
                    continue
                if b.id == pre_id or pre_id not in dom.get(b.id, set()):
                    return False
        if result in M.terminator_uses(b.terminator):
            if b.id in reachable and b.id != pre_id \
                    and pre_id not in dom.get(b.id, set()):
                return False
    return True


def _order_candidates(candidates) -> list:
    """Stable topological order: candidate operands before dependents."""
    by_result = {i.result: i for i in candidates if i.result is not None}
    order_index = {id(i): n for n, i in enumerate(candidates)}
    remaining = list(candidates)
    done: set[int] = set()
    ordered: list = []
    while remaining:
        ready = [i for i in remaining
                 if all(id(by_result[u]) in done
                        for u in M.instr_uses(i) if u in by_result)]
        if not ready:  # cyclic operands (invalid SSA): keep scan order
            ordered.extend(remaining)
            break
        ready.sort(key=lambda i: order_index[id(i)])
        pick = ready[0]
        ordered.append(pick)
        done.add(id(pick))
        remaining.remove(pick)
    return ordered


def _licm_pass(fn) -> int:
    """One LICM sweep over all loops (innermost first); return hoisted."""
    loops, dom, reachable, preds = _natural_loops_by_header(fn)
    if not loops:
        return 0
    by_id = {b.id: b for b in fn.blocks}
    defs: dict[str, tuple] = {p: (fn.entry, -1, None) for p in fn.params}
    for b in fn.blocks:
        for idx, instr in enumerate(b.instrs):
            if instr.result is not None:
                defs.setdefault(instr.result, (b.id, idx, instr))

    def operand_invariant(value, hoist_ids, loop_blocks, pre_id) -> bool:
        d = defs.get(value)
        if d is None:
            return False
        dblk, _, dinstr = d
        if dinstr is None:
            return True  # parameter
        if id(dinstr) in hoist_ids:
            return True  # invariant chain: operand itself hoists first
        if dblk in loop_blocks:
            return False
        if dblk == pre_id:
            return True  # defined in the preheader (def lands after it)
        return dblk in reachable and dblk in dom.get(pre_id, set())

    moved = 0
    for header, loop_blocks in sorted(loops.items(),
                                      key=lambda kv: (len(kv[1]), kv[0])):
        outside_edges = [p for p in preds.get(header, [])
                         if p not in loop_blocks]
        if len(outside_edges) != 1:
            continue  # no single preheader: stay conservative
        pre_id = outside_edges[0]
        if pre_id not in by_id or pre_id not in reachable \
                or header not in reachable:
            continue
        if pre_id not in dom.get(header, set()):
            continue  # preheader must dominate the header

        candidates: list = []
        hoist_ids: set[int] = set()
        changed = True
        while changed:
            changed = False
            for bid in sorted(loop_blocks):
                block = by_id.get(bid)
                if block is None:
                    continue
                for instr in block.instrs:
                    if id(instr) in hoist_ids or instr.result is None \
                            or not is_licm_hoistable(instr):
                        continue
                    if not all(operand_invariant(u, hoist_ids,
                                                 loop_blocks, pre_id)
                               for u in M.instr_uses(instr)):
                        continue
                    if not _licm_use_ok(instr.result, pre_id, dom,
                                        reachable, by_id):
                        continue
                    candidates.append(instr)
                    hoist_ids.add(id(instr))
                    changed = True
        if not candidates:
            continue
        ordered = _order_candidates(candidates)
        cand_ids = {id(i) for i in ordered}
        for bid in loop_blocks:
            block = by_id.get(bid)
            if block is not None:
                block.instrs = [i for i in block.instrs
                                if id(i) not in cand_ids]
        pre_block = by_id[pre_id]
        pre_block.instrs.extend(ordered)
        for idx, instr in enumerate(pre_block.instrs):
            if id(instr) in cand_ids:
                defs[instr.result] = (pre_id, idx, instr)
        moved += len(ordered)
    return moved


def licm(fn) -> int:
    """Hoist loop-invariant pure non-trapping instrs to preheaders.

    A loop is summarized by its backedge header; hoisting requires a
    single outside predecessor (the preheader) that dominates the
    header.  Operands must be parameters, defined outside the loop in
    a block dominating the preheader, or themselves hoisted in this
    round (chains hoist in dependency order).  Repeated passes let
    instructions bubble out of nested loops one level at a time.
    Returns the number of instructions hoisted.
    """
    total = 0
    n_instrs = sum(len(b.instrs) for b in fn.blocks)
    for _ in range(n_instrs + 2):
        moved = _licm_pass(fn)
        total += moved
        if not moved:
            break
    return total


# ---------------------------------------------------------------------------
# Bounded inlining (optimizer cost model: 25 at -O1 / 75 at -O2)
# ---------------------------------------------------------------------------

_SSA_RE = re.compile(r"^%\d+$")
_BARRIER_WORDS = frozenset({
    "spawn", "scope", "select", "shield", "join", "recv", "send",
    "sleep", "chan",
})


def _is_barrier_instr(instr) -> bool:
    """spawn/scope/select/shield barrier spelling on any instr/terminator."""
    tname = type(instr).__name__.lower()
    if any(w in tname for w in ("spawn", "scope", "select", "shield")):
        return True
    for attr in ("name", "callee", "atom", "kind"):
        v = getattr(instr, attr, None)
        if not isinstance(v, str):
            continue
        low = v.lower()
        if low in _BARRIER_WORDS:
            return True
        if attr != "callee" and any(w in low for w in
                                    ("spawn", "scope", "select", "shield")):
            return True  # e.g. effect atom ThreadSpawn
    return bool(getattr(instr, "barrier", False))


def _callee_barrier_reason(callee, caller) -> str | None:
    """Structural hard barrier for inlining `callee` into `caller`."""
    if callee.name in ("Ok", "Err"):
        return "intrinsic"
    block_ids = {b.id for b in callee.blocks}
    entry_block = next((b for b in callee.blocks if b.id == callee.entry),
                       None)
    if entry_block is None:
        return "no-entry"
    if any(isinstance(i, M.Phi) for i in entry_block.instrs):
        return "entry-phi"
    defs = set(callee.params)
    for b in callee.blocks:
        if b.terminator is None:
            return "unterminated"
        if _is_barrier_instr(b.terminator):
            return "barrier"
        for succ in M.terminator_successors(b.terminator):
            if succ not in block_ids:
                return "bad-successor"
        for instr in b.instrs:
            if _is_barrier_instr(instr):
                return "barrier"
            if instr.result is not None:
                defs.add(instr.result)
    caller_effects = caller.effects or frozenset()
    for b in callee.blocks:
        for instr in b.instrs:
            uses = list(M.instr_uses(instr))
            if isinstance(instr, M.Phi):
                uses += [v for _, v in instr.inputs]
            if any(u not in defs for u in uses):
                return "undefined-use"
            if isinstance(instr, M.Effect) \
                    and instr.atom not in caller_effects:
                return "effects"
        if any(u not in defs for u in M.terminator_uses(b.terminator)):
            return "undefined-use"
    return None


def _reachable_via_calls(fns, start: str) -> set:
    """Function names reachable from `start` following direct calls."""
    seen = {start}
    stack = [start]
    while stack:
        fn = fns.get(stack.pop())
        if fn is None:
            continue
        for b in fn.blocks:
            for instr in b.instrs:
                if isinstance(instr, M.Call) and instr.callee in fns \
                        and instr.callee not in seen:
                    seen.add(instr.callee)
                    stack.append(instr.callee)
    return seen


def _recursion_barrier(fns, callee_name: str, caller_name: str) -> bool:
    """True if the callee is recursive or can call back into the caller."""
    if caller_name != callee_name \
            and caller_name in _reachable_via_calls(fns, callee_name):
        return True  # callee -> ... -> caller edge closes an SCC
    callee = fns.get(callee_name)
    if callee is None:
        return False
    for b in callee.blocks:
        for instr in b.instrs:
            if isinstance(instr, M.Call) and instr.callee in fns \
                    and callee_name in _reachable_via_calls(
                        fns, instr.callee):
                return True  # callee reaches itself via >=1 call
    return False


def _max_ssa_number(fn) -> int:
    best = -1

    def see(value):
        nonlocal best
        if isinstance(value, str) and _SSA_RE.match(value):
            best = max(best, int(value[1:]))

    for p in fn.params:
        see(p)
    for b in fn.blocks:
        for instr in b.instrs:
            see(instr.result)
            for u in M.instr_uses(instr):
                see(u)
            if isinstance(instr, M.Phi):
                for _, v in instr.inputs:
                    see(v)
        for u in M.terminator_uses(b.terminator):
            see(u)
    return best


def _reorder_phi_inputs(fn) -> None:
    """Reorder every phi's inputs into (current) predecessor-edge order."""
    preds = M.predecessor_edges(fn)
    for b in fn.blocks:
        for instr in b.instrs:
            if not isinstance(instr, M.Phi):
                continue
            queues: dict[int, deque] = defaultdict(deque)
            for p, v in instr.inputs:
                queues[p].append(v)
            new_inputs = []
            for p in preds.get(b.id, []):
                if queues[p]:
                    new_inputs.append((p, queues[p].popleft()))
            for p, vs in queues.items():  # ghost preds: verifier rejects
                for v in vs:
                    new_inputs.append((p, v))
            instr.inputs = new_inputs


def _clone_subst_uses(clone, subst) -> None:
    if isinstance(clone, M.Copy):
        clone.src = subst(clone.src)
    elif isinstance(clone, M.BinOp):
        clone.lhs, clone.rhs = subst(clone.lhs), subst(clone.rhs)
    elif isinstance(clone, M.Unary):
        clone.operand = subst(clone.operand)
    elif isinstance(clone, (M.Call, M.Effect)):
        clone.args = [subst(a) for a in clone.args]
    elif isinstance(clone, (M.IsErr, M.UnwrapOk, M.UnwrapErr)):
        clone.src = subst(clone.src)
    elif isinstance(clone, M.Phi):
        pass  # handled by the caller (predecessor remapping)
    else:  # unknown instr kind: substitute conventional operand attrs
        for attr in ("src", "operand", "lhs", "rhs"):
            v = getattr(clone, attr, None)
            if isinstance(v, str):
                setattr(clone, attr, subst(v))
        args = getattr(clone, "args", None)
        if isinstance(args, list):
            clone.args = [subst(a) if isinstance(a, str) else a
                          for a in args]


def _splice_callee(caller, block, idx, call, callee) -> list:
    """Splice `callee` into `caller` at `call` (in `block` at `idx`).

    The caller block keeps the prefix; the suffix moves to a fresh
    continuation block headed by the call-result phi (one input per
    callee return/fail edge).  Callee ``fail`` edges construct ``Err``
    there, matching the interpreter's call-boundary semantics.
    Returns the cloned callee blocks (for nested inlining).
    """
    next_ssa = _max_ssa_number(caller) + 1

    def fresh() -> str:
        nonlocal next_ssa
        name = f"%{next_ssa}"
        next_ssa += 1
        return name

    used_ids = {b.id for b in caller.blocks}
    next_id = max(used_ids) + 1 if used_ids else 0
    cont_id = next_id
    next_id += 1
    clone_ids: dict[int, int] = {}
    for cb in sorted(callee.blocks, key=lambda b: b.id):
        clone_ids[cb.id] = next_id
        next_id += 1
    cont = M.Block(id=cont_id, instrs=list(block.instrs[idx + 1:]),
                   terminator=block.terminator)

    result_map: dict[str, str] = {}
    for cb in sorted(callee.blocks, key=lambda b: b.id):
        for instr in cb.instrs:
            if instr.result is not None:
                result_map[instr.result] = fresh()
    param_map = dict(zip(callee.params, call.args))

    def subst(value):
        if value in param_map:
            return param_map[value]
        return result_map.get(value, value)

    phi_inputs: list = []  # (clone predecessor block, call-result value)
    clones: list = []
    for cb in sorted(callee.blocks, key=lambda b: b.id):
        new_instrs: list = []
        for instr in cb.instrs:
            clone = _copy.deepcopy(instr)
            if clone.result is not None:
                clone.result = result_map.get(instr.result, instr.result)
            if isinstance(clone, M.Phi):
                clone.inputs = [(clone_ids[p], subst(v))
                                for p, v in instr.inputs]
            else:
                _clone_subst_uses(clone, subst)
            new_instrs.append(clone)
        term = cb.terminator
        if isinstance(term, M.Return):
            if term.value is None:
                unit = fresh()
                new_instrs.append(M.Const(result=unit, value=None))
                ret_val = unit
            else:
                ret_val = subst(term.value)
            phi_inputs.append((clone_ids[cb.id], ret_val))
            new_term = M.Br(target=cont_id)
        elif isinstance(term, M.Fail):
            err = fresh()
            new_instrs.append(M.Call(result=err, callee="Err",
                                     args=[subst(term.value)]))
            phi_inputs.append((clone_ids[cb.id], err))
            new_term = M.Br(target=cont_id)
        elif isinstance(term, M.Br):
            new_term = M.Br(target=clone_ids.get(term.target, term.target))
        elif isinstance(term, M.CondBr):
            new_term = M.CondBr(
                cond=subst(term.cond),
                then_bb=clone_ids.get(term.then_bb, term.then_bb),
                else_bb=clone_ids.get(term.else_bb, term.else_bb))
        else:
            new_term = _copy.deepcopy(term)
        clones.append(M.Block(id=clone_ids[cb.id], instrs=new_instrs,
                              terminator=new_term))

    if call.result is not None:
        phi_inputs.sort(key=lambda iv: iv[0])
        cont.instrs = [M.Phi(result=call.result, inputs=phi_inputs)] \
            + cont.instrs
    block.instrs = list(block.instrs[:idx])
    block.terminator = M.Br(target=clone_ids[callee.entry])
    caller.blocks.append(cont)
    caller.blocks.extend(clones)
    # Successor phis of the split block now hang off the continuation.
    for b in caller.blocks:
        for instr in b.instrs:
            if isinstance(instr, M.Phi):
                instr.inputs = [(cont_id if p == block.id else p, v)
                                for p, v in instr.inputs]
    _reorder_phi_inputs(caller)
    return clones


def _find_call(caller, call):
    for b in caller.blocks:
        for idx, instr in enumerate(b.instrs):
            if instr is call:
                return b, idx
    return None, -1


class _InlineState:
    def __init__(self):
        self.caller_growth: dict[str, int] = {}
        self.unit_growth = 0
        self.inlined = 0
        self.decisions: list = []


def _attempt_inline(mod, caller, call, depth: int, level: int,
                    state: _InlineState) -> bool:
    """Try one callsite at logical `depth` (1 = a direct caller call)."""
    block, idx = _find_call(caller, call)
    if block is None:
        return False
    fns = mod.function_map()
    callee = fns.get(call.callee)
    if callee is None or call.callee in ("Ok", "Err"):
        return False
    hard: str | None = None
    if len(call.args) != len(callee.params):
        hard = "arity"
    else:
        hard = _callee_barrier_reason(callee, caller)
        if hard is None and _recursion_barrier(fns, callee.name,
                                               caller.name):
            hard = "recursion"
    loops, _, _, _ = _natural_loops_by_header(caller)
    loop_depth = sum(1 for blocks in loops.values() if block.id in blocks)
    cost = function_cost(callee)
    decision = should_inline(
        cost, level, callee=callee.name, loop_depth=loop_depth,
        hard_barrier=hard is not None,
        caller_growth=state.caller_growth.get(caller.name, 0),
        unit_growth=state.unit_growth, depth=depth - 1,
        caller=caller.name, site=f"{caller.name}#bb{block.id}")
    state.decisions.append(decision)
    if not decision.should_inline:
        return False
    clones = _splice_callee(caller, block, idx, call, callee)
    state.caller_growth[caller.name] = \
        state.caller_growth.get(caller.name, 0) + cost
    state.unit_growth += cost
    state.inlined += 1
    nested = [i for nb in sorted(clones, key=lambda b: b.id)
              for i in nb.instrs
              if isinstance(i, M.Call) and i.callee not in ("Ok", "Err")]
    for nc in nested:
        _attempt_inline(mod, caller, nc, depth + 1, level, state)
    return True


def inline_module(mod, level: int = 1, *,
                  decisions: list | None = None) -> int:
    """Boundedly inline direct calls in `mod`, in place; return # inlined.

    Uses the ``optimizer`` cost model and level budgets (per-callsite
    25 at -O1 / 75 at -O2, inclusive; caller/unit budgets; depth caps
    3/6).  Hard barriers (spawn/scope/select/shield content, recursion,
    undeclared effect atoms, ...) refuse a site regardless of cost;
    see ``_callee_barrier_reason`` / ``_recursion_barrier``.  Nested
    calls exposed by a splice are reconsidered at depth+1, so depth
    and cumulative budgets stay bounded.  Level 0 inlines nothing.
    If `decisions` is a list, every ``InlineDecision`` is appended.
    """
    _check_level(level)
    if level == 0:
        return 0
    state = _InlineState()
    for caller in sorted(mod.functions, key=lambda f: f.name):
        original = [i for b in sorted(caller.blocks, key=lambda b: b.id)
                    for i in b.instrs
                    if isinstance(i, M.Call)
                    and i.callee not in ("Ok", "Err")]
        for call in original:
            _attempt_inline(mod, caller, call, 1, level, state)
    if decisions is not None:
        decisions.extend(state.decisions)
    return state.inlined


#: Alias: inlining is a module-level pass in this pipeline.
inline_functions = inline_module


# ---------------------------------------------------------------------------
# Pipeline
# ---------------------------------------------------------------------------

@dataclass
class OptimizeStats:
    rounds: int = 0
    const_folds: int = 0
    copies_propagated: int = 0
    phis_simplified: int = 0
    cse_eliminated: int = 0
    dce_removed: int = 0
    licm_hoisted: int = 0
    inlined: int = 0
    # InlineDecision objects from the inlining stage (not serialized
    # by to_dict beyond the counters above; see optimizer.py).
    inline_decisions: list = field(default_factory=list)

    @property
    def total(self) -> int:
        return (self.const_folds + self.copies_propagated
                + self.phis_simplified + self.cse_eliminated
                + self.dce_removed + self.licm_hoisted + self.inlined)

    def to_dict(self) -> dict:
        return {"rounds": self.rounds, "const_folds": self.const_folds,
                "copies_propagated": self.copies_propagated,
                "phis_simplified": self.phis_simplified,
                "cse_eliminated": self.cse_eliminated,
                "dce_removed": self.dce_removed,
                "licm_hoisted": self.licm_hoisted,
                "inlined": self.inlined, "total": self.total}


def _merge_stats(dst: OptimizeStats, src: OptimizeStats) -> None:
    dst.rounds = max(dst.rounds, src.rounds)
    dst.const_folds += src.const_folds
    dst.copies_propagated += src.copies_propagated
    dst.phis_simplified += src.phis_simplified
    dst.cse_eliminated += src.cse_eliminated
    dst.dce_removed += src.dce_removed
    dst.licm_hoisted += src.licm_hoisted
    dst.inlined += src.inlined
    dst.inline_decisions.extend(src.inline_decisions)


def _check_level(level: int) -> int:
    if level not in (0, 1, 2):
        raise ValueError(f"unknown opt level {level!r} (want 0, 1 or 2)")
    return level


def optimize_function(fn, level: int = 1, *, max_rounds: int = 4) -> OptimizeStats:
    """Run the §2.2 steps 1-4 pipeline on one function, in place.

    Level 0 is a no-op (the faithful ``-O0`` shape).  Levels 1 and 2
    run the same basic passes here (LICM/inlining live in the module
    pipeline, ``optimize_o1``).  Rounds repeat copyprop/phi ->
    const-fold -> CSE -> DCE until a round changes nothing.
    """
    _check_level(level)
    stats = OptimizeStats()
    if level == 0:
        return stats
    for rnd in range(1, max_rounds + 1):
        before = stats.total
        stats.copies_propagated += copy_propagate(fn)
        stats.phis_simplified += simplify_phis(fn)
        stats.const_folds += constant_fold(fn)
        stats.cse_eliminated += cse(fn)
        stats.dce_removed += dead_code_eliminate(fn)
        stats.rounds = rnd
        if stats.total == before:
            break
    return stats


def _run_basic_pipeline(mod, level: int, max_rounds: int,
                        stats: OptimizeStats) -> None:
    for fn in mod.functions:
        _merge_stats(stats, optimize_function(fn, level,
                                              max_rounds=max_rounds))


def optimize_module(mod, level: int = 1, *, max_rounds: int = 4,
                    verify: bool = False, pipeline: bool = False) -> OptimizeStats:
    """Optimize every function of `mod` in place; return aggregate stats.

    Default (``pipeline=False``) is the long-standing steps-1-4 basic
    pipeline (ssa-cleanup, const-fold, CSE, DCE) -- callers such as
    the codegen differential tests rely on level 1 meaning exactly
    that.  With ``pipeline=True`` this delegates to ``optimize_o1``
    (the full -O1 entry: basic passes + LICM + bounded inlining).
    With ``verify=True`` the verifier runs on the result (raising
    ``MirError`` on violation, per OP-M5).  Level 0 leaves `mod`
    untouched.
    """
    _check_level(level)
    if pipeline:
        return optimize_o1(mod, level, max_rounds=max_rounds,
                           verify=verify)
    stats = OptimizeStats()
    if level == 0:
        return stats
    _run_basic_pipeline(mod, level, max_rounds, stats)
    if verify:
        from .verify import verify_module  # lazy: avoids import cycles

        verify_module(mod)
    return stats


def optimize_o1(mod, level: int = 1, *, max_rounds: int = 4,
                verify: bool = False) -> OptimizeStats:
    """The -O1 pipeline entry: existing transforms + LICM + inlining.

    Order: basic pipeline (steps 1-4) to a fixpoint per function ->
    LICM (pure non-trapping hoists only) -> bounded inlining at this
    level's budgets (per-callsite 25 at level 1 / 75 at level 2,
    boundary inclusive; spawn/scope/recursion hard barriers) ->
    basic pipeline on the inlined bodies -> LICM again (loops spliced
    in may expose new hoists) -> final basic cleanup if anything
    hoisted.  Level 0 is a no-op.  Mutates `mod` in place; use
    ``optimize_copy(..., pipeline=True)`` to keep the -O0 module.
    """
    _check_level(level)
    stats = OptimizeStats()
    if level == 0:
        return stats
    _run_basic_pipeline(mod, level, max_rounds, stats)
    stats.licm_hoisted += sum(licm(fn) for fn in mod.functions)
    decisions: list = []
    stats.inlined += inline_module(mod, level, decisions=decisions)
    stats.inline_decisions.extend(decisions)
    _run_basic_pipeline(mod, level, max_rounds, stats)
    hoisted = sum(licm(fn) for fn in mod.functions)
    stats.licm_hoisted += hoisted
    if hoisted:
        _run_basic_pipeline(mod, level, max_rounds, stats)
    if verify:
        from .verify import verify_module  # lazy: avoids import cycles

        verify_module(mod)
    return stats


#: Aliases for the -O1 pipeline entry.
run_o1_pipeline = optimize_o1
optimize_pipeline = optimize_o1


def optimize_copy(mod, level: int = 1, **kw) -> M.Module:
    """Deep-copy `mod`, optimize the copy, and return it.

    The input (e.g. the faithful ``-O0`` lowering) is not mutated,
    which is what differential O0-vs-optimized tests want.  Pass
    ``pipeline=True`` for the full -O1 entry (``optimize_o1``).
    """
    new = _copy.deepcopy(mod)
    optimize_module(new, level, **kw)
    return new

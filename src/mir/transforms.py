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

Not implemented here (unchanged from the analysis-only module):
inlining, cfg-simplify/branch folding, LICM, SRA and vectorization.
Passes assume verifier-valid, well-typed MIR as produced by
``lower.py`` (e.g. ``x + 0`` assumes ``x`` is an i64).
"""
from __future__ import annotations

import copy as _copy
from dataclasses import dataclass

from . import ir as M

__all__ = [
    "INT64_MIN", "INT64_MAX", "wrap_i64", "values_equal",
    "eval_binop", "eval_unary", "EvalTrap",
    "is_dce_removable",
    "copy_propagate", "simplify_phis", "ssa_cleanup",
    "constant_fold", "cse", "dead_code_eliminate",
    "OptimizeStats", "optimize_function", "optimize_module",
    "optimize_copy",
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

    @property
    def total(self) -> int:
        return (self.const_folds + self.copies_propagated
                + self.phis_simplified + self.cse_eliminated
                + self.dce_removed)

    def to_dict(self) -> dict:
        return {"rounds": self.rounds, "const_folds": self.const_folds,
                "copies_propagated": self.copies_propagated,
                "phis_simplified": self.phis_simplified,
                "cse_eliminated": self.cse_eliminated,
                "dce_removed": self.dce_removed, "total": self.total}


def _check_level(level: int) -> int:
    if level not in (0, 1, 2):
        raise ValueError(f"unknown opt level {level!r} (want 0, 1 or 2)")
    return level


def optimize_function(fn, level: int = 1, *, max_rounds: int = 4) -> OptimizeStats:
    """Run the §2.2 steps 1-4 pipeline on one function, in place.

    Level 0 is a no-op (the faithful ``-O0`` shape).  Levels 1 and 2
    run the same basic passes (inlining/LICM/vectorization are not
    implemented in this module).  Rounds repeat copyprop/phi ->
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


def optimize_module(mod, level: int = 1, *, max_rounds: int = 4,
                    verify: bool = False) -> OptimizeStats:
    """Optimize every function of `mod` in place; return aggregate stats.

    With ``verify=True`` the verifier runs on the result (raising
    ``MirError`` on violation, per OP-M5).  Level 0 leaves `mod`
    untouched.
    """
    _check_level(level)
    stats = OptimizeStats()
    if level == 0:
        return stats
    for fn in mod.functions:
        fs = optimize_function(fn, level, max_rounds=max_rounds)
        stats.rounds = max(stats.rounds, fs.rounds)
        stats.const_folds += fs.const_folds
        stats.copies_propagated += fs.copies_propagated
        stats.phis_simplified += fs.phis_simplified
        stats.cse_eliminated += fs.cse_eliminated
        stats.dce_removed += fs.dce_removed
    if verify:
        from .verify import verify_module  # lazy: avoids import cycles

        verify_module(mod)
    return stats


def optimize_copy(mod, level: int = 1, **kw) -> M.Module:
    """Deep-copy `mod`, optimize the copy, and return it.

    The input (e.g. the faithful ``-O0`` lowering) is not mutated,
    which is what differential O0-vs-optimized tests want.
    """
    new = _copy.deepcopy(mod)
    optimize_module(new, level, **kw)
    return new

"""MIR verifier (spec/optimizer.md OP-M3/OP-M5, test T8).

Runs after lowering and after every pass. A violation is NOVA-O006 --
an internal compiler error naming the offending function/block -- never
a user-program diagnostic. Checked invariants (OP-M3):

  * block ids unique, entry exists, every block terminated, all
    terminator successors exist;
  * each SSA value defined exactly once (params in the entry block);
  * every use is defined, and (in reachable blocks) its definition
    dominates the use -- phi inputs are checked at the end of the
    named predecessor edge;
  * `phi`s head their block and carry exactly one input per
    predecessor edge, in predecessor order;
  * effect atoms are in the function's declared effect set;
  * direct callees exist in the module (or are Ok/Err) with matching
    arity; binop/unary spellings are in the closed OP-M1 set.
"""
from __future__ import annotations

import re

from . import ir as M

__all__ = ["MirError", "VerificationError", "verify_function",
           "verify_module"]

_SSA_RE = re.compile(r"^%\d+$")
_TERMINATORS = (M.Br, M.CondBr, M.Return, M.Fail, M.Trap)
_RESULT_REQUIRED = (M.Const, M.Copy, M.Phi, M.BinOp, M.Unary, M.Call,
                    M.IsErr, M.UnwrapOk, M.UnwrapErr)
_BINOPS = frozenset({"+", "-", "*", "/", "%", "==", "!=", "<", "<=", ">", ">="})
_UNOPS = frozenset({"-", "!"})


class MirError(Exception):
    """NOVA-O006 MIR verification failure (internal compiler error)."""

    code = "NOVA-O006"

    def __init__(self, message: str, fn: str = "", block: int | None = None):
        self.fn_name = fn
        self.block_id = block
        loc = f"fn {fn!r}" if fn else "module"
        if block is not None:
            loc += f" bb{block}"
        super().__init__(f"{self.code}: {loc}: {message}")


VerificationError = MirError  # alias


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
            rp = [p for p in preds.get(bid, []) if p in reachable]
            if not rp:
                new = {bid}
            else:
                new = set.intersection(*(dom[p] for p in set(rp))) | {bid}
            if new != dom[bid]:
                dom[bid] = new
                changed = True
    return dom


def verify_function(fn, module=None) -> bool:
    """Verify one function. `module` (optional) enables callee checks."""
    fname = fn.name or "?"
    fns = module.function_map() if module is not None else None

    def err(msg, block=None):
        raise MirError(msg, fn=fname, block=block)

    if not fn.blocks:
        err("function has no blocks")
    ids = [b.id for b in fn.blocks]
    if len(set(ids)) != len(ids):
        err(f"duplicate block ids {sorted(ids)}")
    by_id = {b.id: b for b in fn.blocks}
    if fn.entry not in by_id:
        err(f"entry block bb{fn.entry} does not exist")
    if fn.param_names and len(fn.param_names) != len(fn.params):
        err(f"param_names {fn.param_names} out of sync with params {fn.params}")
    if len(set(fn.params)) != len(fn.params):
        err(f"duplicate parameter SSA values {fn.params}")

    # --- definitions: SSA defined exactly once ---
    defs: dict[str, tuple[int, int]] = {}  # ssa -> (block, instr index)
    for p in fn.params:
        if not _SSA_RE.match(p or ""):
            err(f"parameter {p!r} is not an SSA value (%<n>)")
        defs[p] = (fn.entry, -1)
    for b in fn.blocks:
        for idx, instr in enumerate(b.instrs):
            if isinstance(instr, _RESULT_REQUIRED) and instr.result is None:
                err(f"{type(instr).__name__} at instr {idx} has no result SSA",
                    b.id)
            r = instr.result
            if r is not None:
                if not _SSA_RE.match(r or ""):
                    err(f"result {r!r} at instr {idx} is not an SSA value (%<n>)",
                        b.id)
                if r in defs:
                    err(f"SSA value {r} defined more than once "
                        f"(bb{defs[r][0]} and bb{b.id})", b.id)
                defs[r] = (b.id, idx)

    # --- terminators / successors ---
    for b in fn.blocks:
        if b.terminator is None:
            err("block has no terminator", b.id)
        if not isinstance(b.terminator, _TERMINATORS):
            err(f"unknown terminator {type(b.terminator).__name__}", b.id)
        for s in M.terminator_successors(b.terminator):
            if s not in by_id:
                err(f"terminator successor bb{s} does not exist", b.id)

    preds = M.predecessor_edges(fn)
    reachable = _reachable(fn)
    dom = _dominators(fn, reachable)

    def dominates(def_block, def_idx, use_block, use_idx, phi_use=False):
        if use_block not in reachable:
            return True  # unreachable code: dominance is vacuous
        if def_block == use_block:
            return phi_use or def_idx < use_idx
        return def_block in dom.get(use_block, set())

    def check_use(ssa, use_block, use_idx, phi_use=False, what="use"):
        if ssa not in defs:
            err(f"{what} of undefined SSA value {ssa!r}", use_block)
        dblk, didx = defs[ssa]
        if not dominates(dblk, didx, use_block, use_idx, phi_use):
            err(f"{what} of {ssa} (defined in bb{dblk}) does not dominate "
                f"bb{use_block}", use_block)

    callees = fns or {}
    for b in fn.blocks:
        seen_non_phi = False
        for idx, instr in enumerate(b.instrs):
            if isinstance(instr, M.Phi):
                if seen_non_phi:
                    err(f"phi {instr.result} does not head its block", b.id)
                want = preds.get(b.id, [])
                got = [p for p, _ in instr.inputs]
                if got != want:
                    err(f"phi {instr.result} inputs {got} != predecessor "
                        f"edges {want} (one per edge, predecessor order)", b.id)
                for pred, val in instr.inputs:
                    check_use(val, pred, len(by_id[pred].instrs)
                              if pred in by_id else 0,
                              phi_use=True, what=f"phi {instr.result} input")
                continue
            seen_non_phi = True
            # instruction-local shape checks
            if isinstance(instr, M.Const):
                if not isinstance(instr.value, (int, str, bool, type(None))):
                    err(f"const value {instr.value!r} is not int/bool/str/unit",
                        b.id)
            elif isinstance(instr, M.BinOp):
                if instr.op not in _BINOPS:
                    err(f"unknown binop {instr.op!r}", b.id)
                if not isinstance(instr.checked, bool):
                    err(f"binop {instr.op!r} checked flag is not a bool", b.id)
            elif isinstance(instr, M.Unary):
                if instr.op not in _UNOPS:
                    err(f"unknown unary op {instr.op!r}", b.id)
            elif isinstance(instr, M.Effect):
                if fn.effects is None:
                    err(f"effect {instr.atom!r} in function with undeclared "
                        f"effect set", b.id)
                if instr.atom not in fn.effects:
                    err(f"effect atom {instr.atom!r} not in declared set "
                        f"{{{', '.join(sorted(fn.effects))}}}", b.id)
            elif isinstance(instr, M.Call):
                if module is not None:
                    if instr.callee in ("Ok", "Err"):
                        if len(instr.args) != 1:
                            err(f"{instr.callee} takes 1 argument, got "
                                f"{len(instr.args)}", b.id)
                    elif instr.callee not in callees:
                        err(f"call to unknown function {instr.callee!r}", b.id)
                    elif len(instr.args) != len(callees[instr.callee].params):
                        err(f"call to {instr.callee!r} takes "
                            f"{len(callees[instr.callee].params)} argument(s), "
                            f"got {len(instr.args)}", b.id)
            for u in M.instr_uses(instr):
                check_use(u, b.id, idx)
        t = b.terminator
        for u in M.terminator_uses(t):
            check_use(u, b.id, len(b.instrs))
    return True


def verify_module(mod) -> bool:
    """Verify a whole MIR module (unique fn names + per-function checks)."""
    names = [f.name for f in mod.functions]
    if len(set(names)) != len(names):
        dup = sorted({n for n in names if names.count(n) > 1})
        raise MirError(f"duplicate function name(s) {dup}", fn=dup[0] if dup else "")
    for f in mod.functions:
        verify_function(f, module=mod)
    return True

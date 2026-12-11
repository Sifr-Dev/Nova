"""Checker AST -> MIR lowering (spec/optimizer.md OP-M1/M2, -O0 shape).

Input is the *checker* AST (`src/checker/ast_nodes.py`): types, effect
sets, `?`/`fail`, `let mut`/assignment, `if`, `while`, `break`/`continue`
are all present. Output is SSA MIR (`mir/ir.py`) from construction --
there is no non-SSA pre-MIR. A `let` binding is just the SSA value of
its initializer; a `let mut` reassignment versions the name, and joins
(`if` merges, loop headers/exits) materialise `phi`s (OP-M3). No
optimisation happens here: this is the faithful `-O0` shape (§2.1).

Subset (everything else raises ``LowerError``, never silent wrong MIR)::

    literals, variables, unary -/!, binary + - * / % == != < <= > >= && ||
    (&&/|| short-circuit), calls to print(!{IoWrite})/Ok/Err/user fns,
    postfix `?` (is_err/unwrap_ok/unwrap_err + fail edge), if/else as
    expression or statement, while (+break/continue), let/let mut/assign
    (place must be a variable), return, fail, scoped blocks as expressions

    tuples, borrows/deref, field access/method calls, spawn/scope bodies
    carrying values, and method-style callees are rejected.

`print(x)` lowers to one ``effect print !IoWrite(x)`` op; the enclosing
function's declared effect set comes from the source `!{...}` (or
``None`` when undeclared, which the verifier then rejects if any effect
op is present -- checker-clean programs always declare it).
Integer `+ - * / %` carry ``checked=True`` (trap on overflow/div0,
OP-M1); comparisons are unchecked. Block ids are assigned by
`_renumber` in BFS order from the entry (OP-M2); phi inputs are then
reordered into predecessor order.
"""
from __future__ import annotations

import sys
from collections import defaultdict, deque
from dataclasses import fields, is_dataclass
from pathlib import Path

_SRC_DIR = Path(__file__).resolve().parents[1]  # src/
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from checker import ast_nodes as A  # noqa: E402
from checker.parser import parse as _parse  # noqa: E402  (checker parser)
from checker.lexer import ParseError  # noqa: E402,F401  (re-exported)

from . import ir as M  # noqa: E402

__all__ = ["LowerError", "ParseError", "lower_function", "lower_program",
           "lower_source"]


class LowerError(Exception):
    """Checker AST outside the MIR lowering subset (or unbound name)."""


def _render_type(ty) -> str:
    if ty is None:
        return "()"
    if isinstance(ty, A.PathType):
        if ty.args:
            return f"{ty.name}<{', '.join(_render_type(a) for a in ty.args)}>"
        return ty.name
    if isinstance(ty, A.RefType):
        return f"&{'mut ' if ty.mutable else ''}{_render_type(ty.inner)}"
    if isinstance(ty, A.TupleType):
        if not ty.elems:
            return "()"
        return "(" + ", ".join(_render_type(e) for e in ty.elems) + ")"
    return "()"


_CHECKED_BINOPS = frozenset({"+", "-", "*", "/", "%"})
_BINOPS = _CHECKED_BINOPS | {"==", "!=", "<", "<=", ">", ">="}


def _collect_assigned(node, out: set) -> None:
    """All `name = ...` assignment targets anywhere under `node`."""
    if isinstance(node, A.Assign):
        if isinstance(node.place, A.Var):
            out.add(node.place.name)
        _collect_assigned(node.value, out)
        return
    if isinstance(node, (list, tuple)):
        for c in node:
            _collect_assigned(c, out)
        return
    if is_dataclass(node):
        for f in fields(node):
            _collect_assigned(getattr(node, f.name), out)


class _Builder:
    def __init__(self):
        self.blocks: list[M.Block] = []          # creation order, temp ids
        self.cur: M.Block | None = None
        self.counter = 0                          # SSA names %0, %1, ...
        self.scopes: list[dict[str, str]] = [{}]  # params scope first
        self.loops: list[tuple[int, int]] = []    # (continue_bb, break_bb)
        # (from_bb, to_bb) -> [flattened env per edge, in emission order]
        self.edge_envs: dict[tuple[int, int], list[dict]] = {}

    # -- basics --
    def fresh(self) -> str:
        s = f"%{self.counter}"
        self.counter += 1
        return s

    def new_block(self) -> M.Block:
        b = M.Block(id=len(self.blocks))
        self.blocks.append(b)
        return b

    def block(self, bid: int) -> M.Block:
        return self.blocks[bid]  # temp ids are creation indices

    def emit(self, instr) -> str:
        if self.cur is None or self.cur.terminator is not None:
            raise LowerError("internal: emit into terminated/no block")
        if instr.result is None:
            instr.result = self.fresh()
        self.cur.instrs.append(instr)
        return instr.result

    def _unit(self) -> str:
        return self.emit(M.Const(value=None))

    def _flatten(self) -> dict:
        out: dict[str, str] = {}
        for s in self.scopes:
            out.update(s)
        return out

    def _snapshot(self):
        return [dict(s) for s in self.scopes]

    def _restore(self, snap) -> None:
        self.scopes = [dict(s) for s in snap]

    @staticmethod
    def _version_in(snap, name):
        for s in reversed(snap):
            if name in s:
                return s[name]
        return None

    def _lookup(self, name) -> str | None:
        for s in reversed(self.scopes):
            if name in s:
                return s[name]
        return None

    def _bind(self, name, ssa) -> None:
        self.scopes[-1][name] = ssa

    def _assign_existing(self, name, ssa) -> bool:
        for s in reversed(self.scopes):
            if name in s:
                s[name] = ssa
                return True
        return False

    def _set_in_snapshot(self, snap, name, ssa) -> None:
        for s in reversed(snap):
            if name in s:
                s[name] = ssa
                return
        snap[-1][name] = ssa

    def terminate(self, term) -> None:
        if self.cur is None or self.cur.terminator is not None:
            raise LowerError("internal: double terminator")
        self.cur.terminator = term
        flat = self._flatten()
        for succ in M.terminator_successors(term):
            self.edge_envs.setdefault((self.cur.id, succ), []).append(flat)

    @property
    def fell_through(self) -> bool:
        return self.cur is not None and self.cur.terminator is None

    # -- branch merging: insert var phis in current block, apply env --
    def _merge_envs(self, preds) -> None:
        """preds: [(pred_bb, snapshot)] of fall-through predecessors.

        Current block must be the (empty) merge block. For every name
        visible before, if versions differ across preds a phi is
        inserted at the head; scopes are restored to the merged env.
        """
        assert preds
        if len(preds) == 1:
            self._restore(preds[0][1])
            return
        base = [dict(s) for s in preds[0][1]]
        names = sorted({n for s in base for n in s})
        phis = []
        for name in names:
            vers = [self._version_in(snap, name) for _, snap in preds]
            if len(set(vers)) == 1:
                if vers[0] is not None:
                    self._set_in_snapshot(base, name, vers[0])
                continue
            ssa = self.fresh()
            phis.append(M.Phi(result=ssa,
                              inputs=[(bb, v) for (bb, _), v in zip(preds, vers)
                                      if v is not None]))
            self._set_in_snapshot(base, name, ssa)
        self.cur.instrs = phis + self.cur.instrs
        self._restore(base)

    def _value_phi(self, preds) -> str:
        """preds: [(pred_bb, value_ssa)]; phi (or lone value) for merge."""
        vals = [v for _, v in preds]
        if len(set(vals)) == 1:
            return vals[0]
        ssa = self.fresh()
        phi = M.Phi(result=ssa, inputs=list(preds))
        self.cur.instrs.insert(0, phi)
        return ssa

    # -- statements / blocks --
    def lower_block(self, block) -> tuple[str | None, bool]:
        """Lower a BlockStmt. Returns (tail value or None, fell-through)."""
        self.scopes.append({})
        try:
            for stmt in (block.stmts if block else []):
                if not self.fell_through:
                    break  # unreachable remainder of this block
                self.lower_stmt(stmt)
            if not self.fell_through:
                return None, False
            if block is not None and block.tail is not None:
                val = self.lower_expr(block.tail)
                if not self.fell_through:
                    return None, False
                return val, True
            return self._unit(), True
        finally:
            self.scopes.pop()

    def lower_stmt(self, stmt) -> None:
        if isinstance(stmt, A.Let):
            self._bind(stmt.name, self.lower_expr(stmt.value))
        elif isinstance(stmt, A.Assign):
            if not isinstance(stmt.place, A.Var):
                raise LowerError(
                    "assignment place must be a variable in the MIR subset "
                    f"(got {type(stmt.place).__name__})")
            val = self.lower_expr(stmt.value)
            if not self._assign_existing(stmt.place.name, val):
                raise LowerError(f"assignment to unbound name {stmt.place.name!r}")
        elif isinstance(stmt, A.ExprStmt):
            self.lower_expr(stmt.expr)
        elif isinstance(stmt, A.Return):
            val = self._unit() if stmt.value is None else self.lower_expr(stmt.value)
            if self.fell_through:
                self.terminate(M.Return(value=val))
        elif isinstance(stmt, A.Fail):
            val = self.lower_expr(stmt.value)
            if self.fell_through:
                self.terminate(M.Fail(value=val))
        elif isinstance(stmt, A.While):
            self._lower_while(stmt)
        elif isinstance(stmt, A.Break):
            if not self.loops:
                raise LowerError("`break` outside a loop")
            self.terminate(M.Br(target=self.loops[-1][1]))
        elif isinstance(stmt, A.Continue):
            if not self.loops:
                raise LowerError("`continue` outside a loop")
            self.terminate(M.Br(target=self.loops[-1][0]))
        elif isinstance(stmt, A.BlockStmt):
            self.lower_block(stmt)
        else:
            raise LowerError(
                f"unsupported statement {type(stmt).__name__} in MIR subset")

    def _lower_while(self, stmt) -> None:
        header = self.new_block()
        body_bb = self.new_block()
        exit_bb = self.new_block()
        pre_id = self.cur.id
        snap_before = self._snapshot()
        flat_before = self._flatten()

        assigned: set = set()
        _collect_assigned(stmt.body, assigned)
        loop_names = sorted(n for n in assigned if n in flat_before)

        # Header phis (inputs patched once all incoming edges exist).
        phi_of = {}
        for name in loop_names:
            ssa = self.fresh()
            header.instrs.append(M.Phi(result=ssa, inputs=[]))
            phi_of[name] = ssa

        self.terminate(M.Br(target=header.id))  # edge: pre -> header
        self.cur = header
        for name, ssa in phi_of.items():
            self._assign_existing(name, ssa)
        cond = self.lower_expr(stmt.cond)
        cond_end = self.cur.id
        self.terminate(M.CondBr(cond=cond, then_bb=body_bb.id,
                                else_bb=exit_bb.id))

        self.cur = body_bb
        self.loops.append((header.id, exit_bb.id))
        try:
            self.lower_block(stmt.body)
        finally:
            self.loops.pop()
        if self.fell_through:
            self.terminate(M.Br(target=header.id))

        # Patch loop-carried phis from every recorded header edge.
        for name, ssa in phi_of.items():
            phi = header.instrs[[i.result for i in header.instrs].index(ssa)]
            inputs = []
            for (frm, to), envs in self.edge_envs.items():
                if to != header.id:
                    continue
                for env in envs:
                    inputs.append((frm, env.get(name, flat_before[name])))
            phi.inputs = inputs

        # Exit: merge the cond-false edge with any `break` edges.
        self.cur = exit_bb
        exit_preds = [(frm, env) for (frm, to), envs in self.edge_envs.items()
                      if to == exit_bb.id for env in envs]
        if not exit_preds:  # pragma: no cover - cond edge always exists
            exit_preds = [(cond_end, flat_before)]
        # _merge_envs wants snapshots; rebuild a snapshot-like env map by
        # applying each edge env onto snap_before.
        def _snap_of(env):
            snap = [dict(s) for s in snap_before]
            for n, v in env.items():
                if n in flat_before:
                    self._set_in_snapshot(snap, n, v)
            return snap
        # Group phi inputs per predecessor block occurrence already handled
        # by _merge_envs only when versions are per-pred snapshots; for
        # duplicate edges from one block the env is identical, so collapse.
        seen: dict[int, list] = {}
        for frm, env in exit_preds:
            seen.setdefault(frm, []).append(env)
        preds = [(frm, _snap_of(envs[0])) for frm, envs in seen.items()]
        self._merge_envs(preds)

    # -- expressions --
    def lower_expr(self, expr) -> str:
        if isinstance(expr, A.IntLit):
            return self.emit(M.Const(value=expr.value))
        if isinstance(expr, A.StrLit):
            return self.emit(M.Const(value=expr.value))
        if isinstance(expr, A.BoolLit):
            return self.emit(M.Const(value=expr.value))
        if isinstance(expr, A.UnitLit):
            return self._unit()
        if isinstance(expr, A.Var):
            ssa = self._lookup(expr.name)
            if ssa is None:
                raise LowerError(f"unbound name {expr.name!r}")
            return ssa
        if isinstance(expr, A.Unary):
            if expr.op not in ("-", "!"):
                raise LowerError(
                    f"unsupported unary {expr.op!r} in MIR subset (deref?)")
            return self.emit(M.Unary(op=expr.op,
                                     operand=self.lower_expr(expr.operand)))
        if isinstance(expr, A.Binary):
            return self._lower_binary(expr)
        if isinstance(expr, A.Call):
            return self._lower_call(expr)
        if isinstance(expr, A.Try):
            src = self.lower_expr(expr.expr)
            err_bb = self.new_block()
            cont_bb = self.new_block()
            is_err = self.emit(M.IsErr(src=src))
            self.terminate(M.CondBr(cond=is_err, then_bb=err_bb.id,
                                    else_bb=cont_bb.id))
            self.cur = err_bb
            err_val = self.emit(M.UnwrapErr(src=src))
            self.terminate(M.Fail(value=err_val))
            self.cur = cont_bb
            return self.emit(M.UnwrapOk(src=src))
        if isinstance(expr, A.If):
            return self._lower_if(expr)
        if isinstance(expr, A.BlockExpr):
            val, fell = self.lower_block(expr.block)
            if not fell:
                # Block diverged (return/fail): no reachable value.
                return self._dead_unit_value()
            return val
        if isinstance(expr, A.Scope):
            val, fell = self.lower_block(expr.body)
            if not fell:
                return self._dead_unit_value()
            return val
        raise LowerError(
            f"unsupported expression {type(expr).__name__} in MIR subset")

    def _dead_unit_value(self) -> str:
        """Value placeholder when the current path already terminated.

        Only reachable as a phi-less dummy: callers on a diverged path
        never fall through, but expression lowering must return an SSA
        name. Use a fresh name defined by an unreachable const block is
        overkill; reuse a name that the verifier will only see on an
        unreachable use is not acceptable, so create a new block (it
        stays unreachable and its const dominates its own uses there).
        """
        b = self.new_block()
        self.cur = b
        return self._unit()

    def _lower_binary(self, expr) -> str:
        if expr.op in ("&&", "||"):
            return self._lower_andor(expr)
        if expr.op not in _BINOPS:
            raise LowerError(f"unsupported binary op {expr.op!r}")
        lhs = self.lower_expr(expr.left)
        rhs = self.lower_expr(expr.right)
        return self.emit(M.BinOp(op=expr.op, lhs=lhs, rhs=rhs,
                                 checked=expr.op in _CHECKED_BINOPS))

    def _lower_andor(self, expr) -> str:
        lhs = self.lower_expr(expr.left)
        snap_before = self._snapshot()
        flat_before = self._flatten()
        rhs_bb = self.new_block()
        merge_bb = self.new_block()
        shortcut = self._unit() if expr.op == "&&" else None
        if expr.op == "||":
            shortcut = self.emit(M.Const(value=True))
        else:
            # _unit emitted None; need Bool false instead.
            self.cur.instrs[-1].value = False
            shortcut = self.cur.instrs[-1].result
        pre_id = self.cur.id
        if expr.op == "&&":
            self.terminate(M.CondBr(cond=lhs, then_bb=rhs_bb.id,
                                    else_bb=merge_bb.id))
        else:
            self.terminate(M.CondBr(cond=lhs, then_bb=merge_bb.id,
                                    else_bb=rhs_bb.id))
        self.cur = rhs_bb
        rhs = self.lower_expr(expr.right)
        preds_env = [(pre_id, snap_before)]
        preds_val = [(pre_id, shortcut)]
        if self.fell_through:
            preds_env.append((self.cur.id, self._snapshot()))
            preds_val.append((self.cur.id, rhs))
            self.terminate(M.Br(target=merge_bb.id))
        self.cur = merge_bb
        self._merge_envs(preds_env)
        return self._value_phi(preds_val)

    def _lower_call(self, expr) -> str:
        callee = expr.callee
        if isinstance(callee, A.Field):
            raise LowerError(
                f"method call .{callee.name}() unsupported in MIR subset")
        if not isinstance(callee, A.Var):
            raise LowerError("only named functions can be called in MIR subset")
        name = callee.name
        if name == "print":
            if len(expr.args) != 1:
                raise LowerError(f"print takes 1 argument, got {len(expr.args)}")
            arg = self.lower_expr(expr.args[0])
            if not self.fell_through:
                return self._dead_unit_value()
            return self.emit(M.Effect(name="print", atom="IoWrite", args=[arg]))
        args = [self.lower_expr(a) for a in expr.args]
        if not self.fell_through:
            return self._dead_unit_value()
        return self.emit(M.Call(callee=name, args=args))

    def _lower_if(self, expr) -> str:
        cond = self.lower_expr(expr.cond)
        pre_id = self.cur.id
        snap_before = self._snapshot()
        then_bb = self.new_block()
        merge_bb = self.new_block()
        else_bb = self.new_block() if expr.else_body is not None else None
        shortcut_val = None
        if else_bb is None:
            shortcut_val = self._unit()  # defined in pre block
        self.terminate(M.CondBr(cond=cond, then_bb=then_bb.id,
                                else_bb=(else_bb or merge_bb).id))
        preds_val: list[tuple[int, str]] = []
        preds_env: list[tuple[int, list]] = []

        self.cur = then_bb
        then_val, then_fell = self.lower_block(expr.then_body)
        if then_fell:
            preds_val.append((self.cur.id, then_val))
            preds_env.append((self.cur.id, self._snapshot()))
            self.terminate(M.Br(target=merge_bb.id))

        self._restore(snap_before)
        if else_bb is not None:
            self.cur = else_bb
            if isinstance(expr.else_body, A.If):
                else_val = self.lower_expr(expr.else_body)
                else_fell = self.fell_through
            else:
                else_val, else_fell = self.lower_block(expr.else_body)
            if else_fell:
                preds_val.append((self.cur.id, else_val))
                preds_env.append((self.cur.id, self._snapshot()))
                self.terminate(M.Br(target=merge_bb.id))
        else:
            preds_val.append((pre_id, shortcut_val))
            preds_env.append((pre_id, snap_before))

        self.cur = merge_bb
        if not preds_val:
            # Both branches diverge: merge is unreachable; terminate it
            # so the block is well-formed for later code/verifier.
            u = self._unit()
            self.terminate(M.Return(value=u))
            return u
        self._merge_envs(preds_env)
        return self._value_phi(preds_val)


def _renumber(fn: M.Function) -> None:
    """OP-M2: BFS from entry over terminator successors; remap ids.

    Unreachable blocks are appended afterwards in creation order.
    Phi inputs are reordered into (renumbered) predecessor order.
    """
    by_id = {b.id: b for b in fn.blocks}
    order: list[int] = []
    remap: dict[int, int] = {}
    queue = deque([fn.entry])
    seen = {fn.entry}
    while queue:
        old = queue.popleft()
        remap[old] = len(order)
        order.append(old)
        for s in M.terminator_successors(by_id[old].terminator) if old in by_id else []:
            if s in by_id and s not in seen:
                seen.add(s)
                queue.append(s)
    for b in fn.blocks:  # unreachable tail, creation order
        if b.id not in remap:
            remap[b.id] = len(order)
            order.append(b.id)

    for b in fn.blocks:
        t = b.terminator
        if isinstance(t, M.Br):
            t.target = remap.get(t.target, t.target)
        elif isinstance(t, M.CondBr):
            t.then_bb = remap.get(t.then_bb, t.then_bb)
            t.else_bb = remap.get(t.else_bb, t.else_bb)
        b.id = remap[b.id]
        for instr in b.instrs:
            if isinstance(instr, M.Phi):
                instr.inputs = [(remap.get(p, p), v) for p, v in instr.inputs]
    fn.entry = remap.get(fn.entry, fn.entry)
    fn.blocks.sort(key=lambda b: b.id)

    preds = M.predecessor_edges(fn)
    for b in fn.blocks:
        for instr in b.instrs:
            if not isinstance(instr, M.Phi):
                continue
            q: dict[int, deque] = defaultdict(deque)
            for p, v in instr.inputs:
                q[p].append(v)
            new_inputs = []
            for p in preds.get(b.id, []):
                if q[p]:
                    new_inputs.append((p, q[p].popleft()))
            for p, vs in q.items():  # ghost preds: keep for verifier to reject
                for v in vs:
                    new_inputs.append((p, v))
            instr.inputs = new_inputs


def lower_function(decl) -> M.Function:
    """Lower one checker ``FnDecl`` to a MIR function (renumbered)."""
    b = _Builder()
    entry = b.new_block()
    b.cur = entry
    params = [b.fresh() for _ in decl.params]
    b.scopes = [{p.name: s for p, s in zip(decl.params, params)}]
    value, fell = b.lower_block(decl.body)
    if fell and b.fell_through:
        b.terminate(M.Return(value=value))
    for blk in b.blocks:  # safety: well-formed terminators everywhere
        if blk.terminator is None:
            blk.terminator = M.Return(value=None)
    fn = M.Function(
        name=decl.name,
        param_names=[p.name for p in decl.params],
        params=params,
        ret=_render_type(decl.ret),
        effects=frozenset(decl.effects) if decl.has_effect_set else None,
        blocks=b.blocks,
        entry=entry.id,
    )
    _renumber(fn)
    return fn


def lower_program(decls, name: str = "main") -> M.Module:
    """Lower a checker program (list of FnDecl) to a MIR module."""
    seen: set[str] = set()
    fns = []
    for d in decls:
        if d.name in seen:
            raise LowerError(f"duplicate fn {d.name!r}")
        seen.add(d.name)
        fns.append(lower_function(d))
    return M.Module(name=name, functions=fns)


def lower_source(source: str, name: str = "main") -> M.Module:
    """Parse (checker parser; ParseError propagates) + lower to MIR."""
    return lower_program(_parse(source), name=name)

"""Conservative loop-local register planning for the direct-ELF codegen.

This is deliberately not a general register allocator.  It accepts only a
small scalar AST (straight-line statements and ``while`` loops), computes
lexical live intervals for explicitly typed i64/Bool ``let`` bindings, and
uses whole-interval linear scan with at most three register indices.  Every
binding keeps its stack slot; an unassigned binding therefore needs no
special lowering.  Intervals are never split.

The caller supplies the names of direct functions whose parameters and
result are all scalar/unit.  Calls to anything else, and every construct
outside the whitelist below, disable allocation for the whole function.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import NamedTuple

from checker import ast_nodes as _A

SCALAR_TYPE_NAMES = frozenset(("i64", "Bool", "bool"))
UNIT_TYPE_NAMES = frozenset(("Unit",))
BINARY_OPS = frozenset(
    ("+", "-", "*", "/", "%", "==", "!=", "<", "<=", ">", ">=", "&&", "||"))


@dataclass
class _Interval:
    node: _A.Let
    name: str
    order: int
    start: int
    end: int = 0
    score: int = 0
    hot_score: int = 0
    reg: int | None = None


class _Allocated(NamedTuple):
    interval: _Interval
    reg: int


def _is_scalar_type(ty) -> bool:
    return (isinstance(ty, _A.PathType) and ty.name in SCALAR_TYPE_NAMES
            and not ty.args and not getattr(ty, "square_args", []))


def _is_unit_type(ty) -> bool:
    return ((ty is None)
            or (isinstance(ty, _A.TupleType) and not ty.elems)
            or (isinstance(ty, _A.PathType) and ty.name in UNIT_TYPE_NAMES
                and not ty.args and not getattr(ty, "square_args", [])))


class _Planner:
    def __init__(self, fn, safe_calls):
        self.fn = fn
        self.safe_calls = safe_calls
        self.intervals: list[_Interval] = []
        self.scopes: list[dict[str, _Interval | None]] = []
        self.scope_lets: list[list[_Interval]] = []
        self.pos = 0
        self.has_loop = False
        self.eligible = True
        self.scopes.append({p.name: None for p in fn.params})
        self.scope_lets.append([])

    def reject(self):
        self.eligible = False

    def binding(self, name):
        for scope in reversed(self.scopes):
            if name in scope:
                return scope[name]
        return None

    def use(self, name, depth):
        interval = self.binding(name)
        if interval is None:
            return
        weight = 32 ** min(depth, 3)
        interval.score += weight
        if depth:
            interval.hot_score += weight

    def expr(self, node, depth):
        if not self.eligible:
            return
        self.pos += 1
        if isinstance(node, (_A.IntLit, _A.BoolLit, _A.UnitLit)):
            return
        if isinstance(node, _A.Var):
            self.use(node.name, depth)
            return
        if isinstance(node, _A.Unary) and node.op in ("-", "!"):
            self.expr(node.operand, depth)
            return
        if isinstance(node, _A.Binary) and node.op in BINARY_OPS:
            self.expr(node.left, depth)
            self.expr(node.right, depth)
            return
        if (isinstance(node, _A.Call) and isinstance(node.callee, _A.Var)
                and node.callee.name in self.safe_calls
                and not getattr(node, "type_args", [])):
            for arg in node.args:
                self.expr(arg, depth)
            return
        # In particular this rejects Field/Index, references/address-of,
        # composite constructors, if/block expressions, match, try and text.
        self.reject()

    def push_scope(self):
        self.scopes.append({})
        self.scope_lets.append([])

    def pop_scope(self):
        self.pos += 1
        for interval in self.scope_lets[-1]:
            interval.end = self.pos
        self.scopes.pop()
        self.scope_lets.pop()

    def block(self, block, depth, *, nested=True):
        if nested:
            self.push_scope()
        for stmt in block.stmts:
            self.stmt(stmt, depth)
        if block.tail is not None:
            self.expr(block.tail, depth)
        if nested:
            self.pop_scope()

    def stmt(self, stmt, depth):
        if not self.eligible:
            return
        self.pos += 1
        if isinstance(stmt, _A.Let):
            pattern = stmt.pattern
            if not (pattern is None or isinstance(pattern, _A.BindingPat)):
                self.reject()
                return
            if not _is_scalar_type(stmt.ty):
                self.reject()
                return
            # The initializer cannot see the new binding (important for
            # shadowing), so publish the interval only after walking it.
            self.expr(stmt.value, depth)
            self.pos += 1
            interval = _Interval(stmt, stmt.name, len(self.intervals), self.pos)
            self.intervals.append(interval)
            self.scopes[-1][stmt.name] = interval
            self.scope_lets[-1].append(interval)
            return
        if isinstance(stmt, _A.Assign):
            if not isinstance(stmt.place, _A.Var):
                self.reject()
                return
            self.use(stmt.place.name, depth)
            self.expr(stmt.value, depth)
            return
        if isinstance(stmt, _A.Return):
            if stmt.value is not None:
                self.expr(stmt.value, depth)
            return
        if isinstance(stmt, _A.While):
            self.has_loop = True
            # Condition and body accesses are the hot uses that drive the
            # priority when more than three lexical intervals overlap.
            self.expr(stmt.cond, depth + 1)
            self.block(stmt.body, depth + 1)
            return
        if isinstance(stmt, (_A.Break, _A.Continue)):
            return
        if isinstance(stmt, _A.BlockStmt):
            self.block(stmt, depth)
            return
        if isinstance(stmt, _A.ExprStmt):
            expr = stmt.expr
            if (isinstance(expr, _A.Call) and isinstance(expr.callee, _A.Var)
                    and expr.callee.name == "print" and len(expr.args) == 1):
                arg = expr.args[0]
                if isinstance(arg, _A.StrLit):
                    return
                self.expr(arg, depth)
                return
            self.expr(expr, depth)
            return
        # For/scope/spawn/fail and all unsupported statement forms disable
        # allocation rather than trying to reason about their hidden slots.
        self.reject()

    def run(self):
        if not all(_is_scalar_type(p.ty) for p in self.fn.params):
            return {}
        if not (_is_unit_type(self.fn.ret) or _is_scalar_type(self.fn.ret)):
            return {}
        self.block(self.fn.body, 0, nested=False)
        self.pos += 1
        for interval in self.scope_lets[0]:
            interval.end = self.pos
        if not self.eligible or not self.has_loop:
            return {}
        if not any(interval.hot_score for interval in self.intervals):
            return {}
        return _linear_scan(self.intervals)


def _linear_scan(intervals):
    """Whole-interval linear scan, with hot loop uses as spill priority.

    The usual earliest-start/next-free-register scan is retained.  Under
    pressure, the lowest-priority active interval is put on the stack for its
    entire life; ties spill the interval with the latest end.  This bounded
    priority rule keeps hot accumulators/counters in registers without ever
    requiring a split or a CFG-dependent repair.
    """
    active: list[_Allocated] = []
    assigned: dict[int, int] = {}
    for current in sorted(intervals, key=lambda it: (it.start, it.order)):
        active = [a for a in active if a.interval.end > current.start]
        used = {a.reg for a in active}
        free = next((reg for reg in range(3) if reg not in used), None)
        if free is None:
            choices = active + [_Allocated(current, -1)]
            spill = min(
                choices,
                key=lambda a: (a.interval.hot_score, a.interval.score,
                               -a.interval.end, a.interval.order))
            if spill.interval is current:
                continue
            active.remove(spill)
            assigned.pop(id(spill.interval.node), None)
            free = spill.reg
        current.reg = free
        active.append(_Allocated(current, free))
        assigned[id(current.node)] = free
    return assigned


def plan_loop_registers(fn, safe_calls) -> dict[int, int]:
    """Return ``id(Let) -> register index 0..2`` for one safe function.

    An empty mapping means full stack-slot fallback.  ``safe_calls`` must be
    an iterable of direct function names whose complete signature is scalar
    (or unit-returning); ``print`` statements are handled separately.
    """
    return _Planner(fn, frozenset(safe_calls)).run()

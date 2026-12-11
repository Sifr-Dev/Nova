"""A simple MIR interpreter, for differential equivalence testing.

Executes ``lower.py`` output (and optimized variants from
``transforms.py``) directly on ``ir.py`` structures so tests can
compare O0 vs optimized *semantics* -- return/fail values, trap
kinds, and everything printed before a trap -- instead of only
comparing dumps.  This is a test/debug tool, not a backend.

Semantics mirror the language/codegen checked arithmetic: integer
``+ - * / %`` and unary ``-`` trap (never wrap) on overflow,
division/modulo by zero and ``INT64_MIN / -1`` when the binop is
``checked`` (everything ``lower.py`` emits); truncating division.
An unchecked arithmetic binop wraps instead (``/``/``%`` still trap
where no result exists), matching ``transforms.eval_binop``.
``print`` effects append the oracle Display text to the output;
``Ok``/``Err`` calls build :class:`MirResult`; a callee that ends in
``fail`` returns ``MirResult(ok=False, ...)`` to its caller, so ``?``
lowerings behave as in compiled code.
"""
from __future__ import annotations

from dataclasses import dataclass

from . import ir as M
from .transforms import EvalTrap, eval_binop, eval_unary, values_equal

__all__ = ["MirResult", "ExecResult", "run_module", "run_function",
           "display_value"]

_MISSING = object()


@dataclass(frozen=True)
class MirResult:
    """Runtime ``Result`` value built by an ``Ok``/``Err`` call."""
    ok: bool
    value: object = None


@dataclass(frozen=True)
class ExecResult:
    """Outcome of a whole-program run.

    ``kind`` is ``'return'``, ``'fail'`` (the entry function raised
    via ``fail``; ``value`` is the error payload) or ``'trap'``
    (``trap`` names the kind, e.g. ``'overflow'``, ``'div-by-zero'``,
    ``'step-limit'``).  ``output`` holds every printed line (Display
    text, no newline) in order, including lines printed before a
    trap -- prints already executed stand.
    """
    kind: str
    value: object = None
    output: tuple = ()
    trap: str | None = None


class _TrapSignal(Exception):
    def __init__(self, kind: str):
        super().__init__(kind)
        self.kind = kind


def display_value(value) -> str:
    """Oracle Display text for a printable MIR value."""
    if type(value) is bool:
        return "true" if value else "false"
    if type(value) is int:
        return str(value)
    if type(value) is str:
        return value
    if value is None:
        return "()"
    raise _TrapSignal("type-error")


def _mir_equal(a, b) -> bool:
    if isinstance(a, MirResult) or isinstance(b, MirResult):
        return (isinstance(a, MirResult) and isinstance(b, MirResult)
                and a.ok == b.ok and _mir_equal(a.value, b.value))
    return values_equal(a, b)


class _Interpreter:
    def __init__(self, module, max_steps: int):
        self.fns = module.function_map()
        self.output: list[str] = []
        self.steps = 0
        self.max_steps = max_steps

    def _step(self):
        self.steps += 1
        if self.steps > self.max_steps:
            raise _TrapSignal("step-limit")

    def _lookup(self, frame, ssa):
        value = frame.get(ssa, _MISSING)
        if value is _MISSING:
            raise _TrapSignal("undefined-value")
        return value

    def run(self, name: str, args) -> ExecResult:
        fn = self.fns.get(name)
        if fn is None:
            raise ValueError(f"unknown function {name!r}")
        if len(args) != len(fn.params):
            raise ValueError(
                f"fn {name!r} takes {len(fn.params)} argument(s), "
                f"got {len(args)}")
        try:
            kind, value = self._execute(fn, list(args))
        except _TrapSignal as t:
            return ExecResult("trap", None, tuple(self.output), t.kind)
        except RecursionError:
            return ExecResult("trap", None, tuple(self.output),
                              "step-limit")
        return ExecResult(kind, value, tuple(self.output), None)

    def _execute(self, fn, args):
        """Execute one activation; returns ('return'|'fail', value)."""
        by_id = {b.id: b for b in fn.blocks}
        frame = dict(zip(fn.params, args))
        block = by_id[fn.entry]
        prev_block = None
        prev_edge = 0
        while True:
            self._step()
            # Phis execute simultaneously on the incoming edge: read
            # every input from the pre-phi frame, then assign.
            pending = {}
            for instr in block.instrs:
                if not isinstance(instr, M.Phi):
                    break
                if prev_block is None:
                    continue
                entries = [v for p, v in instr.inputs if p == prev_block]
                if not entries:
                    raise _TrapSignal("phi")
                chosen = (entries[prev_edge] if prev_edge < len(entries)
                          else entries[0])
                pending[instr.result] = self._lookup(frame, chosen)
            frame.update(pending)
            for instr in block.instrs:
                if isinstance(instr, M.Phi):
                    continue
                self._step()
                value = self._eval_instr(instr, frame, fn)
                if instr.result is not None:
                    frame[instr.result] = value
            term = block.terminator
            self._step()
            if isinstance(term, M.Br):
                prev_block, prev_edge, block = block.id, 0, by_id[term.target]
            elif isinstance(term, M.CondBr):
                cond = self._cond(frame, term.cond)
                prev_block = block.id
                if cond:
                    prev_edge, block = 0, by_id[term.then_bb]
                else:
                    prev_edge, block = 1, by_id[term.else_bb]
            elif isinstance(term, M.Return):
                value = (None if term.value is None
                         else self._lookup(frame, term.value))
                return "return", value
            elif isinstance(term, M.Fail):
                return "fail", self._lookup(frame, term.value)
            elif isinstance(term, M.Trap):
                raise _TrapSignal(term.kind)
            else:
                raise _TrapSignal("terminator")

    def _cond(self, frame, ssa) -> bool:
        value = self._lookup(frame, ssa)
        if type(value) is bool:
            return value
        if type(value) is int:
            return value != 0
        raise _TrapSignal("type-error")

    def _eval_instr(self, instr, frame, fn):
        if isinstance(instr, M.Const):
            return instr.value
        if isinstance(instr, M.Copy):
            return self._lookup(frame, instr.src)
        if isinstance(instr, M.BinOp):
            a = self._lookup(frame, instr.lhs)
            b = self._lookup(frame, instr.rhs)
            if instr.op in ("==", "!="):
                eq = _mir_equal(a, b)
                return eq if instr.op == "==" else not eq
            try:
                return eval_binop(instr.op, a, b, checked=instr.checked)
            except EvalTrap as t:
                raise _TrapSignal(t.kind) from None
        if isinstance(instr, M.Unary):
            try:
                return eval_unary(instr.op, self._lookup(frame, instr.operand))
            except EvalTrap as t:
                raise _TrapSignal(t.kind) from None
        if isinstance(instr, M.Call):
            args = [self._lookup(frame, a) for a in instr.args]
            if instr.callee == "Ok":
                return MirResult(True, args[0] if args else None)
            if instr.callee == "Err":
                return MirResult(False, args[0] if args else None)
            callee = self.fns.get(instr.callee)
            if callee is None:
                raise _TrapSignal("unknown-callee")
            if len(args) != len(callee.params):
                raise _TrapSignal("arity")
            kind, value = self._execute(callee, args)
            if kind == "fail":
                return MirResult(False, value)
            return value
        if isinstance(instr, M.Effect):
            if instr.name != "print" or len(instr.args) != 1:
                raise _TrapSignal("effect")
            self.output.append(display_value(self._lookup(frame, instr.args[0])))
            return None
        if isinstance(instr, M.IsErr):
            src = self._lookup(frame, instr.src)
            if not isinstance(src, MirResult):
                raise _TrapSignal("type-error")
            return not src.ok
        if isinstance(instr, M.UnwrapOk):
            src = self._lookup(frame, instr.src)
            if not isinstance(src, MirResult) or not src.ok:
                raise _TrapSignal("unwrap")
            return src.value
        if isinstance(instr, M.UnwrapErr):
            src = self._lookup(frame, instr.src)
            if not isinstance(src, MirResult) or src.ok:
                raise _TrapSignal("unwrap")
            return src.value
        raise _TrapSignal("instruction")


def run_module(mod, entry: str = "main", args=(), *,
               max_steps: int = 1_000_000) -> ExecResult:
    """Run `entry` (default ``main``) of a MIR module to completion."""
    return _Interpreter(mod, max_steps).run(entry, tuple(args))


def run_function(mod, name: str, args=(), *,
                 max_steps: int = 1_000_000) -> ExecResult:
    """Run one named function of a MIR module with `args`."""
    return _Interpreter(mod, max_steps).run(name, tuple(args))

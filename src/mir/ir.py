"""MIR data model (spec/optimizer.md §1, OP-M1/M2/M3).

Closed, schematic instruction set for the lowering skeleton:
`const`, `copy`, `phi`, `binop` (carrying a `checked` flag, OP-M1),
`unary`, `call`, effect ops (`effect`), and the `Result` probes
`is_err` / `unwrap_ok` / `unwrap_err` used to lower postfix `?`.
Terminators: `br`, `condbr`, `return`, `fail`, `trap`.

Blocks are the only CFG nodes; a function is an entry block plus a
list of blocks with deterministic ordinal IDs (OP-M2, assigned by
`lower._renumber` in BFS order from the entry). SSA values are named
`%0`, `%1`, ... in definition order; parameters are SSA values too
(defined by the entry block, before any instruction).
"""
from __future__ import annotations
from dataclasses import dataclass, field


# --- instructions ---
@dataclass(kw_only=True)
class Instr:
    result: str | None = None  # SSA value defined by this instruction


@dataclass(kw_only=True)
class Const(Instr):
    value: object = None  # int | bool | str | None (unit)


@dataclass(kw_only=True)
class Copy(Instr):
    src: str = ""


@dataclass(kw_only=True)
class Phi(Instr):
    # One (predecessor block id, value) pair per predecessor edge, in
    # predecessor order (OP-M3). Phis must head their block.
    inputs: list = field(default_factory=list)


@dataclass(kw_only=True)
class BinOp(Instr):
    op: str = ""  # + - * / % == != < <= > >=
    lhs: str = ""
    rhs: str = ""
    checked: bool = False  # integer ops trap (exit 101) on overflow/div0


@dataclass(kw_only=True)
class Unary(Instr):
    op: str = ""  # '-' (checked negation) | '!'
    operand: str = ""


@dataclass(kw_only=True)
class Call(Instr):
    callee: str = ""  # direct callee name (user fn, or Ok/Err)
    args: list = field(default_factory=list)


@dataclass(kw_only=True)
class Effect(Instr):
    name: str = ""   # e.g. 'print'
    atom: str = ""   # effect atom, must be in the fn's declared set (OP-M3)
    args: list = field(default_factory=list)


@dataclass(kw_only=True)
class IsErr(Instr):
    src: str = ""


@dataclass(kw_only=True)
class UnwrapOk(Instr):
    src: str = ""


@dataclass(kw_only=True)
class UnwrapErr(Instr):
    src: str = ""


def instr_uses(instr) -> list:
    """Non-phi SSA operands read by `instr` (phi inputs handled elsewhere)."""
    if isinstance(instr, Copy):
        return [instr.src]
    if isinstance(instr, BinOp):
        return [instr.lhs, instr.rhs]
    if isinstance(instr, Unary):
        return [instr.operand]
    if isinstance(instr, (Call, Effect)):
        return list(instr.args)
    if isinstance(instr, (IsErr, UnwrapOk, UnwrapErr)):
        return [instr.src]
    return []  # Const, Phi


# --- terminators ---
@dataclass(kw_only=True)
class Terminator:
    pass


@dataclass(kw_only=True)
class Br(Terminator):
    target: int = 0


@dataclass(kw_only=True)
class CondBr(Terminator):
    cond: str = ""
    then_bb: int = 0
    else_bb: int = 0


@dataclass(kw_only=True)
class Return(Terminator):
    value: str | None = None


@dataclass(kw_only=True)
class Fail(Terminator):
    """Raise `Err(value)` along the `?`/`fail` edge (OP-M1)."""
    value: str = ""


@dataclass(kw_only=True)
class Trap(Terminator):
    kind: str = "unreachable"


def terminator_successors(term) -> list:
    if isinstance(term, Br):
        return [term.target]
    if isinstance(term, CondBr):
        return [term.then_bb, term.else_bb]
    return []


def terminator_uses(term) -> list:
    if isinstance(term, CondBr):
        return [term.cond]
    if isinstance(term, (Return, Fail)):
        return [term.value] if term.value is not None else []
    return []


# --- blocks / functions / module ---
@dataclass(kw_only=True)
class Block:
    id: int = 0
    instrs: list = field(default_factory=list)
    terminator: object = None  # Terminator | None (None only mid-lowering)


@dataclass(kw_only=True)
class Function:
    name: str = ""
    param_names: list = field(default_factory=list)  # source names, parallel to `params`
    params: list = field(default_factory=list)       # SSA values %0.. defined by entry
    ret: str = "()"                                  # rendered return type (debug only)
    effects: object = None                           # frozenset[str] | None (None = undeclared)
    blocks: list = field(default_factory=list)
    entry: int = 0

    @property
    def block_map(self) -> dict:
        return {b.id: b for b in self.blocks}


@dataclass(kw_only=True)
class Module:
    name: str = "main"
    functions: list = field(default_factory=list)

    def function_map(self) -> dict:
        return {f.name: f for f in self.functions}


def predecessor_edges(fn) -> dict:
    """block id -> list of predecessor block ids, one per incoming edge
    (a CondBr naming the same successor twice contributes two edges)."""
    preds = {b.id: [] for b in fn.blocks}
    for b in sorted(fn.blocks, key=lambda b: b.id):
        for s in terminator_successors(b.terminator):
            if s in preds:
                preds[s].append(b.id)
    return preds


# --- deterministic text rendering (debug / tests; not a serialization) ---
def _fmt_instr(instr) -> str:
    r = f"{instr.result} = " if instr.result else ""
    if isinstance(instr, Const):
        return f"{r}const {instr.value!r}"
    if isinstance(instr, Copy):
        return f"{r}copy {instr.src}"
    if isinstance(instr, Phi):
        ins = ", ".join(f"[{p}: {v}]" for p, v in instr.inputs)
        return f"{r}phi {ins}"
    if isinstance(instr, BinOp):
        chk = " checked" if instr.checked else ""
        return f"{r}binop{chk} {instr.op} {instr.lhs}, {instr.rhs}"
    if isinstance(instr, Unary):
        return f"{r}unary {instr.op} {instr.operand}"
    if isinstance(instr, Call):
        return f"{r}call {instr.callee}({', '.join(instr.args)})"
    if isinstance(instr, Effect):
        return f"{r}effect {instr.name} !{instr.atom}({', '.join(instr.args)})"
    if isinstance(instr, IsErr):
        return f"{r}is_err {instr.src}"
    if isinstance(instr, UnwrapOk):
        return f"{r}unwrap_ok {instr.src}"
    if isinstance(instr, UnwrapErr):
        return f"{r}unwrap_err {instr.src}"
    return f"{r}{instr!r}"


def _fmt_term(term) -> str:
    if isinstance(term, Br):
        return f"br bb{term.target}"
    if isinstance(term, CondBr):
        return f"condbr {term.cond}, bb{term.then_bb}, bb{term.else_bb}"
    if isinstance(term, Return):
        return f"return {term.value}" if term.value is not None else "return"
    if isinstance(term, Fail):
        return f"fail {term.value}"
    if isinstance(term, Trap):
        return f"trap {term.kind}"
    return repr(term)


def format_function(fn) -> str:
    """Deterministic schematic text for a MIR function (OP-M2 order)."""
    head = f"fn {fn.name}({', '.join(fn.params)}) -> {fn.ret}"
    if fn.effects is not None:
        head += f" !{{{', '.join(sorted(fn.effects))}}}"
    lines = [head + ":"]
    for b in sorted(fn.blocks, key=lambda b: b.id):
        lines.append(f"  bb{b.id}:")
        lines += [f"    {_fmt_instr(i)}" for i in b.instrs]
        if b.terminator is not None:
            lines.append(f"    {_fmt_term(b.terminator)}")
    return "\n".join(lines)


def format_module(mod) -> str:
    return "\n".join(format_function(f) for f in mod.functions)

"""Typed AST for the checker subset. Unlike oracle.ast_nodes, type
annotations, effect sets, `?`, `fail`, borrows and scope/spawn are kept --
the checker cannot work on nodes that discarded them.

Every node carries (line, col) of its first token (0 if synthetic) so
Diagnostics can point at it. Dataclass field order puts payload first.
"""
from __future__ import annotations
from dataclasses import dataclass, field


# --- type syntax (parser output; checker.py converts to its Ty) ---
@dataclass
class PathType:
    name: str                       # 'i64', 'Bool', 'Result', 'Handle', ...
    args: list = field(default_factory=list)
    line: int = 0
    col: int = 0


@dataclass
class RefType:
    mutable: bool                   # &mut T vs &T
    inner: object = None
    line: int = 0
    col: int = 0


@dataclass
class TupleType:
    elems: list = field(default_factory=list)   # [] == Unit
    line: int = 0
    col: int = 0


# --- expressions ---
@dataclass
class IntLit:
    value: int
    line: int = 0
    col: int = 0


@dataclass
class StrLit:
    value: str
    line: int = 0
    col: int = 0


@dataclass
class BoolLit:
    value: bool
    line: int = 0
    col: int = 0


@dataclass
class UnitLit:
    line: int = 0
    col: int = 0


@dataclass
class TupleExpr:
    elems: list = field(default_factory=list)
    line: int = 0
    col: int = 0


@dataclass
class Var:
    name: str
    line: int = 0
    col: int = 0


@dataclass
class Unary:
    op: str                         # '-' | '!' | '*' (deref)
    operand: object = None
    line: int = 0
    col: int = 0


@dataclass
class Borrow:
    mutable: bool                   # &mut x vs &x
    operand: object = None
    line: int = 0
    col: int = 0


@dataclass
class Binary:
    op: str                         # + - * / % == != < <= > >= && ||
    left: object = None
    right: object = None
    line: int = 0
    col: int = 0


@dataclass
class Field:
    base: object = None
    name: str = ""
    line: int = 0
    col: int = 0


@dataclass
class Call:
    callee: object = None           # Var (f/Ok/Err/print/...) or Field (h.join)
    args: list = field(default_factory=list)
    line: int = 0
    col: int = 0


@dataclass
class Try:
    expr: object = None             # postfix `?`
    line: int = 0
    col: int = 0


@dataclass
class If:
    cond: object = None
    then_body: object = None        # Block
    else_body: object = None        # Block | If | None
    line: int = 0
    col: int = 0

    def is_block_headed(self) -> bool:
        return True


@dataclass
class Scope:
    body: object = None             # Block
    line: int = 0
    col: int = 0

    def is_block_headed(self) -> bool:
        return True


@dataclass
class Spawn:
    body: object = None             # Block
    line: int = 0
    col: int = 0

    def is_block_headed(self) -> bool:
        return True


@dataclass
class BlockExpr:
    block: object = None
    line: int = 0
    col: int = 0

    def is_block_headed(self) -> bool:
        return True


def _is_block_headed(expr) -> bool:
    return isinstance(expr, (If, Scope, Spawn, BlockExpr))


# --- statements ---
@dataclass
class Let:
    name: str
    mutable: bool
    value: object = None
    ty: object = None               # TypeExpr | None
    line: int = 0
    col: int = 0


@dataclass
class Assign:
    place: object = None            # Var | Unary('*', Var)
    value: object = None
    line: int = 0
    col: int = 0


@dataclass
class ExprStmt:
    expr: object = None
    line: int = 0
    col: int = 0


@dataclass
class BlockStmt:                    # a Block used as a statement body container
    stmts: list = field(default_factory=list)
    tail: object = None             # final expression without ';', or None
    line: int = 0
    col: int = 0


@dataclass
class While:
    cond: object = None
    body: object = None             # BlockStmt
    line: int = 0
    col: int = 0


@dataclass
class Break:
    line: int = 0
    col: int = 0


@dataclass
class Continue:
    line: int = 0
    col: int = 0


@dataclass
class Return:
    value: object = None            # None => bare `return;`
    line: int = 0
    col: int = 0


@dataclass
class Fail:
    value: object = None            # `fail e;`
    line: int = 0
    col: int = 0


# --- declarations ---
@dataclass
class Param:
    name: str
    mutable: bool = False
    ty: object = None               # TypeExpr (required in this subset)
    line: int = 0
    col: int = 0


@dataclass
class FnDecl:
    name: str
    params: list = field(default_factory=list)   # list[Param]
    ret: object = None              # TypeExpr | None (None => Unit)
    effects: list = field(default_factory=list)  # list[str] atom spellings
    has_effect_set: bool = False
    body: object = None             # BlockStmt
    line: int = 0
    col: int = 0

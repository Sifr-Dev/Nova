"""AST for the Nova oracle subset. Deliberately tiny: one dataclass per node."""
from __future__ import annotations
from dataclasses import dataclass, field

# --- expressions ---
@dataclass
class IntLit:
    value: int  # already range-checked by parser (see parser._int_value)
@dataclass
class StrLit:
    value: str
@dataclass
class BoolLit:
    value: bool
@dataclass
class Var:
    name: str
@dataclass
class Unary:
    op: str  # '-' | '!'
    operand: object
@dataclass
class Binary:
    op: str  # + - * / % << >> == != < <= > >= && ||
    left: object
    right: object
@dataclass
class Call:
    callee: object  # Var in the subset; evaluated generically
    args: list = field(default_factory=list)  # exprs, optionally Labelled
@dataclass
class Labelled:
    label: str
    expr: object
@dataclass
class MethodCall:
    obj: object
    name: str
    args: list = field(default_factory=list)  # exprs, optionally Labelled
@dataclass
class Field:
    obj: object
    name: str
@dataclass
class Scope:
    body: object = None  # Block
@dataclass
class Shield:
    body: object = None  # Block
@dataclass
class Spawn:
    body: object = None  # Block
@dataclass
class SelectArm:
    guard: object = None   # None => the `_` default arm
    result: object = None  # expr | Block
@dataclass
class Select:
    arms: list = field(default_factory=list)  # list[SelectArm]
@dataclass
class Defer:
    body: object = None  # expr | Block

# --- statements ---
@dataclass
class Let:
    name: str
    mutable: bool
    value: object
@dataclass
class Assign:
    name: str
    value: object
@dataclass
class ExprStmt:
    expr: object
@dataclass
class BlockStmt:
    stmts: list = field(default_factory=list)  # Block node reused as if/while body
@dataclass
class If:
    cond: object
    then_body: object  # Block
    else_body: object = None  # Block | If | None
@dataclass
class While:
    cond: object
    body: object  # Block
@dataclass
class Break:
    pass
@dataclass
class Continue:
    pass
@dataclass
class Return:
    value: object = None  # None => bare `return;`
@dataclass
class FnDecl:
    name: str
    params: list = field(default_factory=list)  # list[str]; types parsed & dropped
    body: object = None  # Block

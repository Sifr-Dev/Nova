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
class InterpStr:
    # String literal with `{expr}` holes (TX-INTERP): parts are StrLit
    # segments alternating with hole expressions, evaluated L-to-R.
    parts: list = field(default_factory=list)
@dataclass
class BytesLit:
    value: bytes = b""  # `b"hi"` byte-string literal (TX-OWN)
@dataclass
class Range:
    # `a..b` / `a..=b` (open ends are None; only closed ranges evaluate
    # as values -- open ends are slice-index positions, see parser).
    start: object = None
    end: object = None
    inclusive: bool = False
@dataclass
class PathExpr:
    # `a::b[::c]` path expression (associated fn call / const / qualified
    # ctor). `parts` are the identifier segments in source order.
    parts: list = field(default_factory=list)
@dataclass
class Borrow:
    # `&place` / `&mut place` borrow expression (no checker: evaluates to
    # the operand value; an ActorRef borrow keeps the shared ref identity).
    operand: object = None
    mutable: bool = False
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
class UnitLit:
    pass
@dataclass
class CtorExpr:
    variant: str  # leading-dot constructor: .Circle(5), .None, .Move { .. }
    args: object = None  # None => no parens written; else list of exprs/labels
    struct_inits: object = None  # None => tuple/unpayload ctor; else [(field, expr)]
@dataclass
class StructLit:
    name: str
    inits: list = field(default_factory=list)  # [(field, expr)] in source order
@dataclass
class ListLit:
    items: list = field(default_factory=list)
@dataclass
class TupleLit:
    items: list = field(default_factory=list)
@dataclass
class Index:
    obj: object = None
    indices: list = field(default_factory=list)
@dataclass
class Try:
    expr: object = None  # postfix `?` on a Result value
@dataclass
class Fail:
    value: object = None  # `fail e;` statement, or a match `fail e` arm result
@dataclass
class Call:
    callee: object  # Var in the subset; evaluated generically
    args: list = field(default_factory=list)  # exprs, optionally Labelled
    # Captured generic type arguments (mostly dropped; consts kept for the
    # indexed builtins, e.g. reshape_checked[Array[i64, 3]] -> 3).
    type_args: list = field(default_factory=list)
@dataclass
class Labelled:
    label: str
    expr: object
@dataclass
class TrailingCall:
    # `timeout(d) { body }` / `retry(budget: b) { body }` / `every(...) { }`
    # trailing-block construct calls (timers.md surface).  Parsed so the
    # fixtures parse; evaluation traps (constructs unsupported, see README).
    name: str = ""
    args: list = field(default_factory=list)
    body: object = None  # Block
    type_args: list = field(default_factory=list)
@dataclass
class MethodCall:
    obj: object
    name: str
    args: list = field(default_factory=list)  # exprs, optionally Labelled
    type_args: list = field(default_factory=list)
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
@dataclass
class Cast:
    # Checked dynamic cast / numeric conversion (spec/dynamic.md DY-CAST):
    # op 'is' | 'as' | 'as?' | 'as!'; target is a capture-form type
    # descriptor (same shapes _capture_type_arg returns, plus
    # ('dyn', trait_capture) and ('&'|'&mut', inner)).
    expr: object = None
    op: str = "as"
    target: object = None
@dataclass
class Closure:
    # Pipe closure `|x, y| body` (spec/parallel.md trailing-closure form;
    # also the trailing-block body of retry/every). body is an expr or a
    # BlockStmt. Captures are taken at evaluation time (interpreter).
    params: list = field(default_factory=list)
    body: object = None

# --- match expressions + patterns (GRAMMAR.md section 5.1) ---
@dataclass
class WildcardPat:
    pass
@dataclass
class BindPat:
    name: str
@dataclass
class LitPat:
    value: object = None  # int | str | bool | None (`()` unit pattern)
@dataclass
class CtorPat:
    variant: str
    subpatterns: object = None  # None => `.Ctor`; else [pattern]
    struct_fields: object = None  # None => tuple/unit ctor; else [(field, pattern)]
    rest: bool = False  # `..` present in a struct pattern
@dataclass
class StructPat:
    type_name: str
    fields: list = field(default_factory=list)  # [(field, pattern)]
    rest: bool = False
@dataclass
class TuplePat:
    subpatterns: list = field(default_factory=list)
@dataclass
class OrPat:
    alternatives: list = field(default_factory=list)
@dataclass
class AtPat:
    name: str
    subpattern: object = None
@dataclass
class ModePat:
    mode: str  # '&' | 'move' | 'inout' (parsed, dropped -- no borrow checker)
    subpattern: object = None
@dataclass
class MatchArm:
    alternatives: list = field(default_factory=list)  # [pattern] (`|`-joined flat)
    guard: object = None  # `when` expr or None
    result: object = None  # expr | Block | Fail
@dataclass
class Match:
    scrutinee: object = None
    arms: list = field(default_factory=list)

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
class FieldAssign:
    obj: object
    name: str
    value: object
@dataclass
class IndexAssign:
    obj: object
    indices: list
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
class For:
    pattern: object = None
    iterable: object = None
    body: object = None  # Block
    mutable: bool = False  # `for mut x in ...` (off by default: SC-LP)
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
    body: object = None  # Block (None for a trait fn-head declaration)
    param_mutable: list = field(default_factory=list)  # parallel `mut` flags
    # Impl/trait methods: params[0] is then the `self` receiver (its mut
    # flag is param_mutable[0]: true only for `&mut self`).
    has_receiver: bool = False
    generic_params: list = field(default_factory=list)  # nominal binder names (`<T, N: Nat>` / `[T, N]`)
    comptime: bool = False  # `comptime fn` (DY-REFL: reflect<T> allowed inside)
    wcet: list = field(default_factory=list)  # `wcet[...]` attr tokens, parsed & dropped
@dataclass
class StructDecl:
    name: str
    fields: list = field(default_factory=list)  # list[str]; types parsed & dropped
@dataclass
class EnumVariant:
    name: str
    arity: object = 0  # None => struct-body variant (struct_fields set)
    struct_fields: object = None  # None => tuple/unit variant; else list[str]
@dataclass
class EnumDecl:
    name: str
    variants: list = field(default_factory=list)  # list[EnumVariant]
@dataclass
class TraitDecl:
    name: str
    methods: list = field(default_factory=list)  # list[FnDecl] fn-heads (body None)
    assoc_types: list = field(default_factory=list)  # list[str] (`type Item;`, values n/a)
    consts: list = field(default_factory=list)  # list[str] (`const C: T = e;`, values ignored)
    supertraits: list = field(default_factory=list)  # list[str] head names (parsed & dropped)
@dataclass
class TypeAliasDecl:
    # Top-level `type Name[<params>] = <type>;` (DY-ID alias identity:
    # `type RectAlias = Rect;` makes type_id<RectAlias>() == type_id<Rect>()).
    # target is a capture-form type descriptor (see Cast.target).
    name: str = ""
    target: object = None
@dataclass
class ImplDecl:
    trait_name: object = None  # str for `impl T for S`, None for inherent `impl S`
    type_name: str = ""  # nominal head of the Self type (type args dropped)
    methods: list = field(default_factory=list)  # list[FnDecl] with bodies
    assoc_types: list = field(default_factory=list)  # list[str] (`type Item = T;`, values ignored)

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
    segments: tuple = ()            # full `a::b::Name` path; () == bare name
    square_args: list = field(default_factory=list)  # `Array[T, N]` indexed form


@dataclass
class ConstTypeArg:
    """A const-expr type argument (`Array[i64, 3]`, `Tensor<T, (2, N)>`):
    an integer literal, or a bare identifier naming a const binder."""
    value: object = 0               # int, or str (const-binder name)
    line: int = 0
    col: int = 0


@dataclass
class ProjectionType:
    self_ty: object = None          # TypeExpr being projected from
    trait_ref: object = None        # PathType of the trait (may carry args)
    assoc: str = ""                 # associated type name after `>::`
    line: int = 0
    col: int = 0


@dataclass
class RefType:
    mutable: bool                   # &mut T vs &T
    inner: object = None
    line: int = 0
    col: int = 0


@dataclass
class DynType:
    """`dyn Trait` (spec/dynamic.md DY-DYN): exactly one trait ref.
    `extra_traits` collects a multi-trait spelling (`dyn A + B`) so the
    checker can diagnose it E-DYN004 instead of failing to parse."""
    trait_ref: object = None        # PathType | None (bare `dyn`)
    extra_traits: list = field(default_factory=list)
    line: int = 0
    col: int = 0


@dataclass
class SuccTypeArg:
    """`Succ(N)` / `Succ(3)` const index term (spec/indexed.md IX-OPS)."""
    inner: object = None            # ConstTypeArg | PathType | SuccTypeArg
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
class CharLit:
    value: str                    # exactly one Unicode scalar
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
class ListLit:
    elems: list = field(default_factory=list)   # list[expr]; nested lists = tensors
    line: int = 0
    col: int = 0


@dataclass
class BytesLit:
    value: str = ""                 # decoded byte-string contents (`b"hi"`)
    line: int = 0
    col: int = 0


@dataclass
class Var:
    name: str
    line: int = 0
    col: int = 0
    segments: tuple = ()            # full `a::b::name` path when written so
    type_args: list = field(default_factory=list)  # turbofish args (calls/ctors)


@dataclass
class FieldInit:
    name: str = ""
    value: object = None            # None => shorthand `{ name }`
    line: int = 0
    col: int = 0


@dataclass
class StructLit:
    name: str = ""                  # last path segment
    fields: list = field(default_factory=list)   # list[FieldInit]
    type_args: list = field(default_factory=list)
    segments: tuple = ()
    line: int = 0
    col: int = 0


@dataclass
class CtorExpr:
    name: str = ""                  # variant name, without the leading dot
    args: object = None             # list[expr] for `.Ctor(..)`, None = unit
    fields: object = None           # list[FieldInit] for `.Ctor { .. }`
    dotted: bool = True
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
    op: str                         # + - * / % << >> == != < <= > >= && ||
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
class LabelledArg:
    """One labelled call argument (`capacity: 4`, `on: xs`, `budget: 2`)."""
    label: str = ""
    expr: object = None
    line: int = 0
    col: int = 0


@dataclass
class Call:
    callee: object = None           # Var (f/Ok/Err/print/...) or Field (h.join)
    args: list = field(default_factory=list)  # expr | LabelledArg, source order
    line: int = 0
    col: int = 0
    type_args: list = field(default_factory=list)  # `f[T](..)` / `Vec<T>(..)` args


@dataclass
class Index:
    obj: object = None
    indices: list = field(default_factory=list)
    line: int = 0
    col: int = 0


@dataclass
class RangeExpr:
    """`a..b` / `a..=b` / `a..` / `..b` / `..` (open ends are None):
    a slice index position (`s[a..b]`) or a `for` range value."""
    start: object = None
    end: object = None
    inclusive: bool = False
    line: int = 0
    col: int = 0


@dataclass
class Cast:
    """`e is T` / `e as T` / `e as? T` / `e as! T` (spec/dynamic.md
    DY-CAST) and the infix `e unsafe_cast T` spelling (checker: E-DYN011)."""
    expr: object = None
    op: str = "as"                  # 'is' | 'as' | 'as?' | 'as!' | 'unsafe_cast'
    target: object = None           # TypeExpr
    line: int = 0
    col: int = 0


@dataclass
class Closure:
    """Pipe closure `|x, y| body` as a first-class fn value
    (spec/parallel.md trailing-closure form; also standalone values).
    `body` is an expr or a BlockStmt; `param_tys` parallels `params`
    (None == unannotated, inferred by context)."""
    params: list = field(default_factory=list)       # list[str]
    body: object = None
    line: int = 0
    col: int = 0
    param_tys: list = field(default_factory=list)    # list[TypeExpr | None]
    param_mutable: list = field(default_factory=list)


@dataclass
class TrailingCall:
    """`timeout(d) { body }` / `retry(budget: b) { body }` /
    `every(...) { body }` trailing-block construct calls (spec/timers.md).
    `params` holds the optional `|tick|` pipe names of an `every` body."""
    name: str = ""
    args: list = field(default_factory=list)  # expr | LabelledArg
    body: object = None                       # BlockStmt
    line: int = 0
    col: int = 0
    params: list = field(default_factory=list)

    def is_block_headed(self) -> bool:
        return True


@dataclass
class AllocExpr:
    """`alloc[Domain] T(...)`: fallible allocation in a named heap domain
    (SPEC-ALLOCATORS.md); `domain` is the bracket spelling (a canonical
    domain name, or a heap-handle variable such as `h`)."""
    domain: str = ""
    inner: object = None
    line: int = 0
    col: int = 0


@dataclass
class PromoteExpr:
    """`promote[Domain](x)`: move/copy a value into another heap domain."""
    domain: str = ""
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


# --- patterns (GRAMMAR.md §5.1) ---
@dataclass
class WildcardPat:
    line: int = 0
    col: int = 0


@dataclass
class BindingPat:
    name: str = ""
    line: int = 0
    col: int = 0


@dataclass
class LiteralPat:
    kind: str = ""                  # 'int' | 'str' | 'char' | 'bool'
    value: object = None
    line: int = 0
    col: int = 0


@dataclass
class TuplePat:
    elems: list = field(default_factory=list)
    line: int = 0
    col: int = 0


@dataclass
class CtorPat:
    name: str = ""
    args: object = None             # list[Pattern] for `.Ctor(..)`, None = unit
    fields: object = None           # list[(name, Pattern)] for `.Ctor { .. }`
    dotted: bool = True
    line: int = 0
    col: int = 0
    rest: bool = False              # trailing `..` in a struct-variant pattern


@dataclass
class StructPat:
    name: str = ""
    fields: list = field(default_factory=list)   # list[(name, Pattern)]
    rest: bool = False              # trailing `..` present
    segments: tuple = ()
    line: int = 0
    col: int = 0


@dataclass
class AtPat:
    name: str = ""
    inner: object = None            # Pattern bound alongside `name`
    line: int = 0
    col: int = 0


@dataclass
class ModePat:
    mode: str = ""                  # '&' | 'inout' | 'move' (checker: see README)
    inner: object = None
    line: int = 0
    col: int = 0


# --- match (GRAMMAR.md §5.1) ---
@dataclass
class FailArm:
    value: object = None            # `fail e` arm result (no ';', arm ',' follows)
    line: int = 0
    col: int = 0


@dataclass
class MatchArm:
    patterns: list = field(default_factory=list)  # alternatives; [] = guard-only
    guard: object = None
    result: object = None           # expr | BlockStmt | FailArm
    line: int = 0
    col: int = 0


@dataclass
class MatchExpr:
    scrutinee: object = None
    arms: list = field(default_factory=list)      # list[MatchArm]
    line: int = 0
    col: int = 0

    def is_block_headed(self) -> bool:
        return True


def _is_block_headed(expr) -> bool:
    return isinstance(expr, (If, Scope, Spawn, BlockExpr, MatchExpr,
                             TrailingCall))


# --- statements ---
@dataclass
class Let:
    name: str
    mutable: bool
    value: object = None
    ty: object = None               # TypeExpr | None
    line: int = 0
    col: int = 0
    pattern: object = None          # Pattern | None (None == simple `name` binding)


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
class For:
    pattern: object = None          # Pattern (usually BindingPat)
    iter: object = None             # iterated expression
    body: object = None             # BlockStmt
    line: int = 0
    col: int = 0

    def is_block_headed(self) -> bool:
        return True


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
    params: list = field(default_factory=list)   # list[Param] (receiver excluded)
    ret: object = None              # TypeExpr | None (None => Unit)
    effects: list = field(default_factory=list)  # list[str] atom spellings
    has_effect_set: bool = False
    body: object = None             # BlockStmt (None in trait heads)
    line: int = 0
    col: int = 0
    generics: list = field(default_factory=list)  # generic param names (bounds parsed, dropped)
    has_receiver: bool = False
    receiver_ref: bool = False      # `&self` / `&mut self`
    receiver_mut: bool = False      # `&mut self`
    comptime: bool = False          # `comptime fn` (DY-REFL context)
    wcet: object = None             # (tier, budget_ms|None) from `wcet[...]`


# --- composite declarations (GRAMMAR.md §3.4/§3.5) ---
@dataclass
class FieldDecl:
    name: str = ""
    ty: object = None               # TypeExpr
    line: int = 0
    col: int = 0


@dataclass
class VariantDecl:
    name: str = ""                  # without the leading dot
    payload_kind: str = "unit"      # 'unit' | 'tuple' | 'struct'
    payload: list = field(default_factory=list)  # list[TypeExpr] | list[FieldDecl]
    line: int = 0
    col: int = 0


@dataclass
class StructDecl:
    name: str = ""
    fields: list = field(default_factory=list)   # list[FieldDecl]
    generics: list = field(default_factory=list)
    line: int = 0
    col: int = 0


@dataclass
class EnumDecl:
    name: str = ""
    variants: list = field(default_factory=list)  # list[VariantDecl]
    generics: list = field(default_factory=list)
    line: int = 0
    col: int = 0


@dataclass
class AssocTypeDecl:
    name: str = ""
    generics: list = field(default_factory=list)  # non-empty == GAT (illegal v1)
    default_ty: object = None       # TypeExpr if `= T` written (illegal v1)
    line: int = 0
    col: int = 0


@dataclass
class AssocBinding:
    name: str = ""
    ty: object = None               # TypeExpr bound to the associated type
    generics: list = field(default_factory=list)  # non-empty == GAT (illegal v1)
    line: int = 0
    col: int = 0


@dataclass
class TraitConst:
    name: str = ""
    ty: object = None
    value: object = None
    line: int = 0
    col: int = 0


@dataclass
class TraitDecl:
    name: str = ""
    methods: list = field(default_factory=list)   # list[FnDecl] heads (body None)
    assoc_types: list = field(default_factory=list)  # list[AssocTypeDecl]
    generics: list = field(default_factory=list)
    supertraits: list = field(default_factory=list)  # list[PathType]
    consts: list = field(default_factory=list)    # list[TraitConst]
    line: int = 0
    col: int = 0


@dataclass
class TypeAliasDecl:
    """Top-level `type Name[<params>] = Target;` (DY-ID alias identity)."""
    name: str = ""
    target: object = None           # TypeExpr
    generics: list = field(default_factory=list)
    line: int = 0
    col: int = 0


@dataclass
class ImplDecl:
    trait_ref: object = None        # PathType | None (None => inherent impl)
    self_ty: object = None          # TypeExpr
    items: list = field(default_factory=list)  # list[FnDecl | AssocBinding]
    generics: list = field(default_factory=list)
    line: int = 0
    col: int = 0

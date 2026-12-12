"""Minimal type/effect/borrow checker skeleton for the Nova subset.

Scope (deliberately small, see README.md for the full contract):
  * Types: ints (all i*/u* widths collapse to `i64`-kind), Bool, str, Unit,
    tuples, Result<T,E> with Ok/Err/`?`/`fail`, &T / &mut T, Handle<T>,
    Option<T>, user structs/enums (simple generics), field access,
    struct literals, `.Ctor(..)` enum construction.
  * `match` (GRAMMAR.md §5.1): dotted-ctor/struct/tuple/literal/binding
    patterns, `|` alternatives, `@` binds, `when` guards (guards never
    count toward coverage), exhaustiveness with a missing-pattern
    witness, and redundant-arm detection (pattern-matrix algorithm).
  * Traits/impls (GRAMMAR.md §3.5, basic): associated types are required
    (no defaults, no GATs), trait methods required with matching
    signatures, duplicate (trait, Self) impls rejected, and the orphan
    rule (trait local OR Self head local; DIAGNOSTICS NOVA-TYPE007).
    Method bodies are checked like fns and callable via `<value>.m(..)`.
    Unknown/error recovery yields the wildcard type `unknown`, which
    unifies with everything, so one bad node produces one diagnostic,
    not a cascade.
  * Effects: trailing `!{...}` (closed atom set, GRAMMAR.md §3.2). A callee
    charges its *declared* effects; a few builtins/operations charge
    inherent effects (table below). inferred ⊆ declared is required
    (over-declaration allowed, unused-effect warnings deferred).
  * Borrow: lexical, block-scoped, statement-temporary model. No lifetimes,
    no NLL/last-use shrinking: a `let r = &mut x;` borrow lives to the end
    of its block even if `r` is dead earlier (documented over-approx).
  * `;` termination is NOT checked here: the parser already rejected
    missing/extra ';' (SV201/SV203) before any AST reaches this module.
"""
from __future__ import annotations
from dataclasses import dataclass, field

from . import ast_nodes as A


# ---------------------------------------------------------------- diagnostics
@dataclass(frozen=True)
class Diagnostic:
    code: str
    message: str
    line: int = 0
    col: int = 0

    def __str__(self):
        loc = f"{self.line}:{self.col}: " if self.line else ""
        return f"{loc}{self.code}: {self.message}"


# ---------------------------------------------------------------- types
@dataclass(frozen=True)
class Ty:
    # unknown|int|bool|str|char|float|unit|tuple|result|option|handle|chan
    # |ref|named|param|array|tensor|bytes|vec
    kind: str = "unknown"
    args: tuple = ()        # result:(ok,err) ref:(inner,) handle:(T,) tuple:elems named:type-args
    mutable: bool = False   # refs only
    name: str = ""          # named types and generic params (`Self`, `T`, ...)
    shape: tuple = ()       # array/tensor/bytes index shape: () == dynamic,
                            # else entries are int (closed) or str (const binder)

    def __str__(self):
        if self.kind == "ref":
            return f"&{'mut ' if self.mutable else ''}{self.args[0]}"
        if self.kind == "result":
            return f"Result<{self.args[0]}, {self.args[1]}>"
        if self.kind == "option":
            return f"Option<{self.args[0]}>"
        if self.kind == "handle":
            return f"Handle<{self.args[0]}>"
        if self.kind == "chan":
            return f"Chan<{self.args[0]}>"
        if self.kind == "array":
            if self.shape:
                return f"Array[{self.args[0]}, {_shape_str(self.shape)}]"
            return f"Array[{self.args[0]}, _]"
        if self.kind == "tensor":
            if self.shape:
                return f"Tensor[{self.args[0]}, ({_shape_str(self.shape)})]"
            return f"Tensor[{self.args[0]}, _]"
        if self.kind == "bytes":
            if self.shape:
                return f"Bytes[{_shape_str(self.shape)}]"
            return "Bytes"
        if self.kind == "vec":
            return f"Vec<{self.args[0]}>"
        if self.kind == "alloc":
            return str(self.args[0]) if self.args else "alloc"
        if self.kind == "tuple":
            return "(" + ", ".join(str(a) for a in self.args) + ")"
        if self.kind == "named":
            if self.args:
                return f"{self.name}<{', '.join(str(a) for a in self.args)}>"
            return self.name
        if self.kind == "param":
            return self.name
        return {"int": "i64", "bool": "Bool", "str": "str", "char": "char",
                "float": "f64", "unit": "Unit"}.get(self.kind, self.kind)


def _shape_str(shape) -> str:
    return ", ".join(str(s) for s in shape)


def _shape_unifies(a, b) -> bool:
    """Closed shape entries must match exactly; a symbolic binder (str)
    unifies with anything (skeleton: no const-generic solving)."""
    if not a or not b:
        return True
    if len(a) != len(b):
        return False
    return all(x == y or not isinstance(x, int) or not isinstance(y, int)
               for x, y in zip(a, b))


def _numel(shape):
    """Closed element count of a shape, or None if symbolic/dynamic."""
    if not shape or any(not isinstance(s, int) for s in shape):
        return None
    n = 1
    for s in shape:
        n *= s
    return n


UNKNOWN = Ty()
INT, BOOL, STR, UNIT = Ty("int"), Ty("bool"), Ty("str"), Ty("unit")
CHAR, FLOAT = Ty("char"), Ty("float")
_FLOAT_NAMES = {"f16", "f32", "f64"}


def _ref(mutable: bool, inner: Ty) -> Ty:
    return Ty("ref", (inner,), mutable)


def _result(ok: Ty, err: Ty) -> Ty:
    return Ty("result", (ok, err))


def _unifies(a: Ty, b: Ty) -> bool:
    if a.kind == "unknown" or b.kind == "unknown":
        return True
    if a.kind == "param" or b.kind == "param":
        return True  # generic parameter: skeleton unification is permissive
    if a.kind == "alloc":  # alloc[D] handle: unifies with its payload type
        return _unifies(a.args[0], b) if a.args else True
    if b.kind == "alloc":
        return _unifies(a, b.args[0]) if b.args else True
    if a.kind != b.kind:
        return False
    if a.kind == "named" and a.name != b.name:
        return False
    if a.kind == "ref" and a.mutable != b.mutable:
        return False
    if len(a.args) != len(b.args):
        return False
    if not _shape_unifies(a.shape, b.shape):
        return False
    return all(_unifies(x, y) for x, y in zip(a.args, b.args))


def _is_result_unit(ty: Ty) -> bool:
    """`Result<Unit, E>`: a Unit body value (no tail, `()` tail, or bare
    `return;`) is an implicit `Ok(())` for this return type."""
    return (ty.kind == "result" and len(ty.args) == 2
            and ty.args[0].kind == "unit")


def _return_unifies(actual: Ty, ret: Ty) -> bool:
    if _unifies(actual, ret):
        return True
    return actual.kind == "unit" and _is_result_unit(ret)


def _named(name: str, args=()) -> Ty:
    return Ty("named", tuple(args), False, name)


def _param(name: str) -> Ty:
    return Ty("param", (), False, name)


def _option(inner: Ty) -> Ty:
    return Ty("option", (inner,))


def _subst_ty(ty: Ty, env: dict, unknown_unbound: bool = False) -> Ty:
    """Substitute generic parameters in `ty` from `env` (name -> Ty)."""
    if ty.kind == "param":
        if ty.name in env:
            return env[ty.name]
        return UNKNOWN if unknown_unbound else ty
    if ty.kind == "unknown":
        return ty
    args = tuple(_subst_ty(a, env, unknown_unbound) for a in ty.args)
    return Ty(ty.kind, args, ty.mutable, ty.name, ty.shape)


def _contains_param(ty: Ty) -> bool:
    return ty.kind == "param" or any(_contains_param(a) for a in ty.args)


def _capture_ty(pattern: Ty, concrete: Ty, env: dict) -> bool:
    """Match `concrete` against a possibly-generic `pattern`, binding the
    pattern's parameters into `env`. Returns False on a hard mismatch
    (a previously-bound parameter disagrees); unknown sides always match."""
    if pattern.kind == "unknown" or concrete.kind == "unknown":
        return True
    if pattern.kind == "param":
        if pattern.name in env:
            return _unifies(env[pattern.name], concrete)
        if concrete.kind != "param":
            env[pattern.name] = concrete
        return True
    if concrete.kind == "param":
        return True
    if pattern.kind != concrete.kind:
        return False
    if pattern.kind == "named" and pattern.name != concrete.name:
        return False
    if pattern.kind == "ref" and pattern.mutable != concrete.mutable:
        return False
    if not _shape_unifies(pattern.shape, concrete.shape):
        return False
    if len(pattern.args) != len(concrete.args):
        return False
    return all(_capture_ty(p, c, env)
               for p, c in zip(pattern.args, concrete.args))


_INT_NAMES = {"i8", "i16", "i32", "i64", "i128", "u8", "u16", "u32", "u64", "u128"}

# Reserved builtin erasure names (spec/dynamic.md DY-BAN): a user
# struct/enum/trait declaration with one of these names is E-DYN002;
# `dynamic`/`Any` (incl. lowercase `any`) used as a *type* is the banned
# catch-all E-DYN001. The words as ordinary identifiers (variables,
# fields) are unaffected.
_REDECLARED_BUILTIN_TYPES = frozenset({"Any", "dynamic", "Erased", "TypeId"})
_BANNED_TYPE_NAMES = frozenset({"Any", "any", "dynamic"})

_I64_MIN, _I64_MAX = -(2**63), 2**63 - 1


def _const_int_value(node):
    """Literal constant value of a checker AST node, or None if not known.

    Deliberately tiny (the skeleton has no comptime evaluator): integer
    literals, unary `-`, and `+ - * << >>` over those, range-guarded to
    i64. Anything else (names, calls, `/`, `%`) is unknown here, so a
    shift by it is a dynamic amount -- valid statically, trapping at
    runtime when out of range (SEMANTICS.md §4). All widths collapse to
    the one i64 kind in this skeleton, so the width used below is 64.
    """
    if isinstance(node, A.IntLit):
        return node.value
    if isinstance(node, A.Unary) and node.op == "-":
        v = _const_int_value(node.operand)
        if v is None or v == _I64_MIN:
            return None
        return -v
    if isinstance(node, A.Binary) and node.op in ("+", "-", "*", "<<", ">>"):
        a = _const_int_value(node.left)
        b = _const_int_value(node.right)
        if a is None or b is None:
            return None
        if node.op in ("<<", ">>"):
            if not (0 <= b < 64):
                return None  # already a bad constant shift; do not fold it
            result = (a << b) if node.op == "<<" else (a >> b)
        elif node.op == "+":
            result = a + b
        elif node.op == "-":
            result = a - b
        else:
            result = a * b
        return result if _I64_MIN <= result <= _I64_MAX else None
    return None


def _interpolation_holes(value: str) -> list:
    """Hole source texts of a string literal (spec/text.md TX-INTERP):
    `{expr}` at brace depth 0, with `{{`/`}}` literal escapes skipped
    and nested braces / nested string and char literals respected.
    Unmatched braces end the scan silently (this subset only checks
    what holes format)."""
    holes = []
    i, n = 0, len(value)
    while i < n:
        c = value[i]
        if c == "{" and i + 1 < n and value[i + 1] == "{":
            i += 2
            continue
        if c == "}" and i + 1 < n and value[i + 1] == "}":
            i += 2
            continue
        if c != "{":
            i += 1
            continue
        depth, j, start = 1, i + 1, i + 1
        in_str = in_char = False
        while j < n and depth:
            ch = value[j]
            if in_str or in_char:
                if ch == "\\":
                    j += 2
                    continue
                if in_str and ch == '"':
                    in_str = False
                elif in_char and ch == "'":
                    in_char = False
            elif ch == '"':
                in_str = True
            elif ch == "'":
                in_char = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    break
            j += 1
        if depth:
            break  # unmatched '{': literal text in this subset
        holes.append(value[start:j])
        i = j + 1
    return holes


# ---------------------------------------------------------------- effects
# Closed atom set (GRAMMAR.md §3.2): 18 granular + alloc/panic/sync/log/Suspend.
KNOWN_EFFECTS = frozenset("""
    alloc panic sync log Suspend
    ClockRead EnvRead EnvWrite FsCreate FsDelete FsMetadata FsRead FsWrite
    IoRead IoWrite NetConnect NetListen NetRecv NetSend
    ProcessControl ProcessSpawn RandomRead ThreadSpawn
""".split())

# Inherent charges for builtin names / operations not modeled as user fns.
INHERENT_EFFECTS = {
    "sleep": frozenset({"Suspend"}),
    "suspend": frozenset({"Suspend"}),
    "recv": frozenset({"Suspend", "sync"}),
    "send": frozenset({"Suspend", "sync"}),
    "print": frozenset({"IoWrite"}),
}
JOIN_EFFECTS = frozenset({"Suspend", "sync"})     # Handle<T>.join() (§6)
SPAWN_EFFECTS = frozenset({"ThreadSpawn"})        # spawn { } (§6)
SCOPE_EFFECTS = frozenset({"Suspend"})            # scope exit auto-joins (§6)


@dataclass
class _Binding:
    ty: Ty
    mutable: bool = False


@dataclass
class _Sig:
    params: list = field(default_factory=list)    # list[(name, mutable, Ty)]
    ret: Ty = UNIT
    effects: frozenset = frozenset()
    has_effect_set: bool = True     # False == no `!{...}` written: unchecked


@dataclass
class _VariantInfo:
    name: str = ""
    payload_kind: str = "unit"      # 'unit' | 'tuple' | 'struct'
    payload_tys: tuple = ()         # 'tuple' payloads (template tys)
    payload_fields: tuple = ()      # 'struct' payloads: ((name, template Ty), ...)


@dataclass
class _TraitInfo:
    name: str = ""
    generics: tuple = ()
    assoc_names: tuple = ()         # declared associated type names, in order
    methods: dict = field(default_factory=dict)      # name -> (FnDecl, _Sig)
    node: object = None


@dataclass
class _ImplInfo:
    trait_name: object = None       # str | None (None == inherent impl)
    trait_arg_tys: tuple = ()       # template tys of `<Trait<...>>` args
    trait_ref: object = None        # PathType texpr
    self_ty: object = None          # TypeExpr texpr
    self_template: Ty = UNKNOWN     # self type with impl generics as params
    generics: tuple = ()
    assoc_bindings: dict = field(default_factory=dict)  # name -> Ty template
    method_sigs: dict = field(default_factory=dict)     # name -> _Sig
    methods: dict = field(default_factory=dict)         # name -> FnDecl
    duplicate: bool = False         # rejected duplicate (trait, Self) impl
    node: object = None


class Checker:
    def __init__(self):
        self.diags: list[Diagnostic] = []
        self.sigs: dict[str, _Sig] = {}
        self.scopes: list[dict[str, _Binding]] = []
        self.borrows: dict[str, list[tuple[bool, str]]] = {}  # root -> [(exclusive, holder)]
        self._temps: list[tuple[str, bool]] = []              # (root, exclusive) stmt temporaries
        self._loop_depth = 0
        self._spawn_depth = 0
        self._fn_name = ""
        self._ret_ty: Ty = UNIT
        self._declared: frozenset = frozenset()
        self._inferred: set = set()
        # struct/enum/trait/impl registries (this file's items are "local")
        self.structs: dict = {}     # name -> (generics tuple, [(field, template Ty)], node)
        self.enums: dict = {}       # name -> (generics tuple, [_VariantInfo], node)
        self.traits: dict = {}      # name -> _TraitInfo
        self.impls: list = []       # list[_ImplInfo], source order
        self.methods: dict = {}     # (head key, method name) -> (_ImplInfo, FnDecl, _Sig)
        self._genv: dict = {}       # generic param name -> Ty, for the decl being converted/checked
        self._current_trait = None  # trait whose method body is being checked

    # -- diagnostics / lookup --
    def _diag(self, code, message, node=None):
        line = getattr(node, "line", 0) or 0
        col = getattr(node, "col", 0) or 0
        self.diags.append(Diagnostic(code, message, line, col))

    def _lookup(self, name):
        for scope in reversed(self.scopes):
            if name in scope:
                return scope[name]
        return None

    # -- borrow bookkeeping --
    def _borrow_snapshot(self):
        return {k: len(v) for k, v in self.borrows.items()}

    def _borrow_restore(self, snap):
        for root in list(self.borrows):
            keep = snap.get(root, 0)
            del self.borrows[root][keep:]
            if not self.borrows[root]:
                del self.borrows[root]

    def _register_borrow(self, root, mutable, holder, node):
        existing = self.borrows.get(root, [])
        if mutable and existing:
            self._diag("BORROW_CONFLICT",
                       f"&mut borrow of {root!r} conflicts with an existing "
                       f"{'exclusive' if existing[0][0] else 'shared'} borrow", node)
        elif not mutable and any(ex for ex, _ in existing):
            self._diag("BORROW_CONFLICT",
                       f"shared borrow of {root!r} conflicts with an active &mut borrow", node)
        self.borrows.setdefault(root, []).append((mutable, holder))
        if holder is None:
            self._temps.append((root, mutable))

    def _pop_temps(self, mark):
        while len(self._temps) > mark:
            root, mutable = self._temps.pop()
            lst = self.borrows.get(root, [])
            for i in range(len(lst) - 1, -1, -1):
                if lst[i] == (mutable, None):
                    del lst[i]
                    break
            if lst == []:
                self.borrows.pop(root, None)

    # -- type conversion --
    def _param_env(self, names) -> dict:
        return {n: _param(n) for n in names}

    def _const_term(self, node, want_name):
        """One closed/symbolic shape entry from a const type-arg node:
        int literal, or a bare binder identifier; else a diagnostic."""
        if isinstance(node, A.ConstTypeArg):
            if isinstance(node.value, int) and node.value < 0:
                self._diag("TYPE_MISMATCH",
                           f"negative index {node.value} in {want_name} "
                           f"(NOVA-I001)", node)
            return node.value
        if isinstance(node, A.PathType) and not node.args \
                and not getattr(node, "square_args", []):
            return node.name  # const binder (e.g. the `N` in `Array[T, N]`)
        self._diag("TYPE_MISMATCH",
                   f"index term in {want_name} must be a const-expr "
                   f"(integer literal or binder; NOVA-I001)", node)
        return "?"

    def _shape_of(self, node, want_tuple, owner):
        if want_tuple:
            if not isinstance(node, A.TupleType):
                entry = self._const_term(node, owner) \
                    if isinstance(node, A.ConstTypeArg) else None
                if entry is not None:
                    self._diag("TYPE_MISMATCH",
                               f"{owner} shape must be a tuple "
                               f"(write ({entry},); NOVA-I001)", node)
                    return (entry,)
                self._diag("TYPE_MISMATCH",
                           f"{owner} shape must be a tuple of consts "
                           f"(NOVA-I001)", node)
                return ()
            return tuple(self._const_term(e, owner) for e in node.elems)
        if isinstance(node, A.TupleType):
            if len(node.elems) != 1:
                self._diag("TYPE_MISMATCH",
                           f"{owner} index is a single const, not a tuple "
                           f"(NOVA-I001)", node)
                return ()
            return (self._const_term(node.elems[0], owner),)
        return (self._const_term(node, owner),)

    def _indexed_ty(self, name, nodes, genv, texpr) -> Ty:
        if name == "Bytes":
            if len(nodes) != 1:
                self._diag("TYPE_MISMATCH",
                           f"Bytes takes 1 index argument, got {len(nodes)}",
                           texpr)
                return Ty("bytes", ())
            return Ty("bytes", (),
                      shape=self._shape_of(nodes[0], False, "Bytes[N]"))
        kind = "array" if name == "Array" else "tensor"
        if len(nodes) != 2:
            self._diag("TYPE_MISMATCH",
                       f"{name} takes 2 arguments (element, index), "
                       f"got {len(nodes)}", texpr)
            return Ty(kind, (UNKNOWN,))
        elem = self._ty_of(nodes[0], genv)
        shape = self._shape_of(nodes[1], name == "Tensor", f"{name}[..]")
        return Ty(kind, (elem,), shape=shape)

    def _ty_of(self, texpr, genv=None) -> Ty:
        if genv is None:
            genv = self._genv
        if texpr is None:
            return UNIT
        if isinstance(texpr, A.ConstTypeArg):
            return UNKNOWN  # const index term: only meaningful inside a shape
        if isinstance(texpr, A.RefType):
            return _ref(texpr.mutable, self._ty_of(texpr.inner, genv))
        if isinstance(texpr, A.TupleType):
            if not texpr.elems:
                return UNIT
            return Ty("tuple", tuple(self._ty_of(e, genv) for e in texpr.elems))
        if isinstance(texpr, A.ProjectionType):
            self_ty = self._ty_of(texpr.self_ty, genv)
            trait_name = texpr.trait_ref.name if isinstance(texpr.trait_ref, A.PathType) else None
            return self._resolve_projection(self_ty, trait_name, texpr.assoc, texpr)
        if isinstance(texpr, A.PathType):
            name = texpr.name
            segments = tuple(getattr(texpr, "segments", ()) or ())
            if len(segments) == 2:
                # `T::Assoc` / `Self::Assoc` shorthand projection, only when
                # the head is a parameter, `Self`, a local named type, or a
                # primitive -- otherwise it is a module path (`a::B` == B).
                head = segments[0]
                shorthand_ty = None
                if head in genv:
                    shorthand_ty = genv[head]
                    pref = self._current_trait if head == "Self" else None
                    return self._resolve_projection(shorthand_ty, pref, name, texpr)
                if head in self.structs or head in self.enums or head in _INT_NAMES \
                        or head in ("Bool", "bool", "str", "Str", "String", "char", "Unit",
                                    "Result", "Option", "Handle", "Chan") \
                        or head in _FLOAT_NAMES:
                    shorthand_ty = self._ty_of(A.PathType(head, [], texpr.line, texpr.col), genv)
                    return self._resolve_projection(shorthand_ty, None, name, texpr)
            if name in genv:
                return genv[name]
            if name in _BANNED_TYPE_NAMES and len(segments) <= 1:
                # No `dynamic`/`Any` catch-all type (spec/dynamic.md
                # DY-BAN, E-DYN001). Module-qualified leaves are a DLOG
                # question there and keep the UNKNOWN_TYPE path below.
                self._diag("E-DYN001",
                           f"banned erasure type {name!r} in type position "
                           f"(E-DYN001; use Erased, dyn Trait, a generic "
                           f"parameter, or an enum)", texpr)
                return UNKNOWN
            # Indexed builtins `Array[T, N]` / `Tensor[T, S]` / `Bytes[N]`
            # (GRAMMAR.md §3.3 square exception; the angle spelling is
            # tolerated too). Legacy mode spellings are diagnosed, not
            # silently treated as user types (SPEC-ALLOCATORS.md AL-M).
            arg_nodes = list(getattr(texpr, "square_args", []) or texpr.args)
            if name in ("Array", "Tensor", "Bytes") and arg_nodes:
                return self._indexed_ty(name, arg_nodes, genv, texpr)
            if name in ("Transfer", "Share") and getattr(texpr, "square_args", []):
                canon = "SendOwner" if name == "Transfer" else "Shared"
                self._diag("UNKNOWN_TYPE",
                           f"legacy mode {name!r} (use {canon}<..>; "
                           f"NOVA-A002)", texpr)
                return UNKNOWN
            if getattr(texpr, "square_args", []):
                # Square spellings of the angle builtins / user types
                # (`Result[Unit, str]`, `Option[i64]`): same args, angle rules.
                texpr = A.PathType(name, list(texpr.square_args),
                                   texpr.line, texpr.col, segments)
                arg_nodes = list(texpr.args)
            if name == "Vec" and len(arg_nodes) == 1:
                return Ty("vec", (self._ty_of(arg_nodes[0], genv),))
            if name == "Bytes" and not arg_nodes:
                return Ty("bytes", ())
            if name in ("AllocError", "ExplicitHeap", "Erased"):
                if arg_nodes:
                    self._diag("TYPE_MISMATCH",
                               f"type {name!r} takes no type arguments", texpr)
                return _named(name)
            if name in ("Shared", "Sealed", "SendOwner", "Cell") \
                    and len(arg_nodes) == 1:
                return _named(name, (self._ty_of(arg_nodes[0], genv),))
            if name in _INT_NAMES:
                return INT
            if name in ("Bool", "bool"):
                return BOOL
            if name in ("str", "Str", "String"):
                return STR
            if name == "char":
                return CHAR
            if name in _FLOAT_NAMES:
                return FLOAT
            if name == "Unit":
                return UNIT
            if name == "Result" and len(texpr.args) == 2:
                return _result(self._ty_of(texpr.args[0], genv), self._ty_of(texpr.args[1], genv))
            if name == "Handle" and len(texpr.args) == 1:
                return Ty("handle", (self._ty_of(texpr.args[0], genv),))
            if name == "Option" and len(texpr.args) == 1:
                return _option(self._ty_of(texpr.args[0], genv))
            if name == "Chan" and len(texpr.args) == 1:
                return Ty("chan", (self._ty_of(texpr.args[0], genv),))
            if name in ("Result", "Handle", "Option", "Chan"):
                want = {"Result": 2, "Handle": 1, "Option": 1, "Chan": 1}[name]
                self._diag("TYPE_MISMATCH",
                           f"{name} takes {want} type argument(s)", texpr)
                return UNKNOWN
            if name in self.structs or name in self.enums:
                reg = self.structs.get(name) or self.enums.get(name)
                generics = reg[0]
                if len(texpr.args) != len(generics):
                    self._diag("TYPE_MISMATCH",
                               f"type {name!r} takes {len(generics)} type argument(s), "
                               f"got {len(texpr.args)}", texpr)
                    args = tuple(self._ty_of(a, genv) for a in texpr.args)
                    args = args + (UNKNOWN,) * (len(generics) - len(args))
                    return _named(name, args[:len(generics)])
                return _named(name, tuple(self._ty_of(a, genv) for a in texpr.args))
            if name in self.traits:
                self._diag("UNKNOWN_TYPE",
                           f"trait {name!r} is not a concrete type "
                           f"(dyn dispatch is outside this checker subset)", texpr)
                return UNKNOWN
            self._diag("UNKNOWN_TYPE", f"unknown type {name!r} (outside checker subset)", texpr)
            return UNKNOWN
        return UNKNOWN

    def _resolve_projection(self, self_ty: Ty, trait_name, assoc: str, node) -> Ty:
        """`<Self as Trait>::Assoc` / `Self::Assoc` (GRAMMAR.md §3.3): find
        the unique impl binding. Trait generics were already substituted
        into binding templates at registration; impl/`Self` parameters are
        captured from `self_ty` here."""
        if trait_name is not None and trait_name not in self.traits:
            self._diag("UNKNOWN_TRAIT",
                       f"unknown trait {trait_name!r} in associated-type projection", node)
            return UNKNOWN
        matches = []
        for impl in self.impls:
            if impl.trait_name is None:
                continue
            if trait_name is not None and impl.trait_name != trait_name:
                continue
            tinfo = self.traits.get(impl.trait_name)
            if tinfo is None or assoc not in tinfo.assoc_names:
                continue
            if assoc not in impl.assoc_bindings:
                continue  # missing-binding diagnostic already emitted for the impl
            env: dict = {}
            if _capture_ty(impl.self_template, self_ty, env):
                matches.append(_subst_ty(impl.assoc_bindings[assoc], env, unknown_unbound=True))
        if not matches:
            if trait_name is not None:
                msg = (f"no impl of trait {trait_name!r} for {self_ty} "
                       f"provides associated type {assoc!r}")
            else:
                msg = f"no local impl provides associated type {assoc!r} for {self_ty}"
            self._diag("UNKNOWN_ASSOC_TYPE", msg, node)
            return UNKNOWN
        first = matches[0]
        if any(not _unifies(first, m) for m in matches[1:]):
            self._diag("AMBIGUOUS_PROJECTION",
                       f"associated type {assoc!r} for {self_ty} is ambiguous "
                       f"(shorthand projection needs one unambiguous impl)", node)
            return UNKNOWN
        return first

    def _sig_of_decl(self, decl: A.FnDecl, genv: dict) -> _Sig:
        params = [(p.name, p.mutable, self._ty_of(p.ty, genv)) for p in decl.params]
        for atom in sorted(set(decl.effects)):
            if atom not in KNOWN_EFFECTS:
                self._diag("UNKNOWN_EFFECT",
                           f"effect {atom!r} is not in the closed atom set "
                           f"(GRAMMAR.md §3.2)", decl)
        return _Sig(params, self._ty_of(decl.ret, genv),
                    frozenset(a for a in decl.effects if a in KNOWN_EFFECTS),
                    getattr(decl, "has_effect_set", True))

    # -- declaration registration --
    def _head_key(self, ty: Ty) -> str:
        if ty.kind == "ref":
            return self._head_key(ty.args[0])
        if ty.kind == "alloc":
            return self._head_key(ty.args[0]) if ty.args else "alloc"
        if ty.kind == "named":
            return ty.name
        if ty.kind == "result":
            return "Result"
        if ty.kind == "option":
            return "Option"
        if ty.kind == "param":
            return ty.name
        return {"int": "i64", "bool": "Bool", "str": "str", "char": "char",
                "float": "f64", "tuple": "tuple", "unit": "Unit",
                "handle": "Handle", "chan": "Chan", "array": "Array",
                "tensor": "Tensor", "bytes": "Bytes", "vec": "Vec"}.get(ty.kind, ty.kind)

    def _self_head_local(self, self_texpr) -> bool:
        """Orphan-rule locality: only a bare named local struct/enum head
        counts (single-file subset; see README limits)."""
        return (isinstance(self_texpr, A.PathType)
                and (self_texpr.name in self.structs or self_texpr.name in self.enums))

    _BUILTIN_TYPE_NAMES = frozenset(
        {"Any", "Dynamic", "Erased", "Result", "Option", "Handle", "Chan",
         "Vec", "Cell", "Bytes", "Array", "Tensor", "AllocError",
         "ExplicitHeap", "Shared", "Sealed", "SendOwner", "Bool", "bool",
         "str", "Str", "String", "char", "Unit"} | _INT_NAMES | _FLOAT_NAMES)

    def _register_types(self, decls):
        """Pass 0: collect struct/enum/trait shells so field/payload types
        may forward-reference decls written later in the file."""
        for d in decls:
            if isinstance(d, (A.StructDecl, A.EnumDecl, A.TraitDecl)) \
                    and (d.name in self._BUILTIN_TYPE_NAMES
                         or d.name in _REDECLARED_BUILTIN_TYPES):
                if d.name in _REDECLARED_BUILTIN_TYPES:
                    # Reserved erasure names (spec/dynamic.md DY-BAN):
                    # Any/dynamic/Erased/TypeId are E-DYN002.
                    self._diag("E-DYN002",
                               f"builtin type name {d.name!r} may not be "
                               f"redeclared (E-DYN002 / DY-BAN)", d)
                else:
                    self._diag("DUPLICATE_DECL",
                               f"builtin type name {d.name!r} may not be "
                               f"redeclared (E-DYN002 / DY-BAN)", d)
                continue
            if isinstance(d, A.StructDecl):
                if d.name in self.structs:
                    self._diag("DUPLICATE_DECL", f"struct {d.name!r} defined twice", d)
                    continue
                self.structs[d.name] = (tuple(d.generics), [], d)
            elif isinstance(d, A.EnumDecl):
                if d.name in self.enums:
                    self._diag("DUPLICATE_DECL", f"enum {d.name!r} defined twice", d)
                    continue
                self.enums[d.name] = (tuple(d.generics), [], d)
            elif isinstance(d, A.TraitDecl):
                if d.name in self.traits:
                    self._diag("DUPLICATE_DECL", f"trait {d.name!r} defined twice", d)
                    continue
                assoc_names = []
                for at in d.assoc_types:
                    if at.generics:
                        self._diag("GAT_NOT_ALLOWED",
                                   f"associated type {at.name!r} in trait {d.name!r} takes "
                                   f"generic parameters (GATs do not exist in v1; "
                                   f"GRAMMAR.md §3.5)", at)
                    if at.default_ty is not None:
                        self._diag("ASSOC_DEFAULT_NOT_ALLOWED",
                                   f"associated type {at.name!r} in trait {d.name!r} has a "
                                   f"default (no associated-type defaults in v1; "
                                   f"GRAMMAR.md §3.5)", at)
                    if at.name in assoc_names:
                        self._diag("DUPLICATE_ASSOC_TYPE",
                                   f"associated type {at.name!r} declared twice in "
                                   f"trait {d.name!r}", at)
                        continue
                    assoc_names.append(at.name)
                self.traits[d.name] = _TraitInfo(
                    d.name, tuple(d.generics), tuple(assoc_names), {}, d)

    def _convert_type_decls(self, decls):
        """Convert struct fields / enum payloads now that impl headers and
        associated bindings exist for projection resolution."""
        for name, (_gens, _fields, d) in list(self.structs.items()):
            genv = self._param_env(d.generics)
            seen, fields = set(), []
            for f in d.fields:
                if f.name in seen:
                    self._diag("DUPLICATE_FIELD",
                               f"field {f.name!r} declared twice in struct {name!r}", f)
                    continue
                seen.add(f.name)
                fields.append((f.name, self._ty_of(f.ty, genv)))
            self.structs[name] = (tuple(d.generics), fields, d)
        for name, (_gens, _vars, d) in list(self.enums.items()):
            genv = self._param_env(d.generics)
            seen, variants = set(), []
            for v in d.variants:
                if v.name in seen:
                    self._diag("DUPLICATE_VARIANT",
                               f"variant {v.name!r} declared twice in enum {name!r}", v)
                    continue
                seen.add(v.name)
                if v.payload_kind == "tuple":
                    ptys = tuple(self._ty_of(t, genv) for t in v.payload)
                    variants.append(_VariantInfo(v.name, "tuple", ptys, ()))
                elif v.payload_kind == "struct":
                    fseen, pf = set(), []
                    for f in v.payload:
                        if f.name in fseen:
                            self._diag("DUPLICATE_FIELD",
                                       f"field {f.name!r} declared twice in variant "
                                       f"{v.name!r} of enum {name!r}", f)
                            continue
                        fseen.add(f.name)
                        pf.append((f.name, self._ty_of(f.ty, genv)))
                    variants.append(_VariantInfo(v.name, "struct", (), tuple(pf)))
                else:
                    variants.append(_VariantInfo(v.name, "unit", (), ()))
            self.enums[name] = (tuple(d.generics), variants, d)

    def _trait_arg_env(self, impl: _ImplInfo, genv: dict) -> dict:
        """Map the trait's generic names to the impl's trait arguments."""
        env = dict(genv)
        tinfo = self.traits.get(impl.trait_name) if impl.trait_name else None
        if tinfo is not None:
            for gname, aty in zip(tinfo.generics, impl.trait_arg_tys):
                env[gname] = aty
        return env

    def _register_impls(self, decls):
        seen_impls = {}
        for d in decls:
            if not isinstance(d, A.ImplDecl):
                continue
            genv = self._param_env(d.generics)
            trait_name = d.trait_ref.name if isinstance(d.trait_ref, A.PathType) else None
            trait_args = ()
            if isinstance(d.trait_ref, A.PathType):
                trait_args = tuple(self._ty_of(a, genv) for a in d.trait_ref.args)
            self_template = self._ty_of(d.self_ty, genv)
            info = _ImplInfo(trait_name, trait_args, d.trait_ref, d.self_ty,
                             self_template, tuple(d.generics), {}, {}, {}, False, d)
            self.impls.append(info)
            # associated-type bindings (templates; trait args substituted)
            benv = self._trait_arg_env(info, genv)
            for item in d.items:
                if isinstance(item, A.AssocBinding):
                    if item.generics:
                        self._diag("GAT_NOT_ALLOWED",
                                   f"associated type binding {item.name!r} takes generic "
                                   f"parameters (GATs do not exist in v1)", item)
                    if item.name in info.assoc_bindings:
                        self._diag("DUPLICATE_ASSOC_TYPE",
                                   f"associated type {item.name!r} bound twice in one impl",
                                   item)
                        continue
                    info.assoc_bindings[item.name] = self._ty_of(item.ty, benv)
            # orphan rule: trait local OR Self head local (NOVA-TYPE007)
            self_local = self._self_head_local(d.self_ty)
            if trait_name is not None:
                if trait_name not in self.traits and not self_local:
                    self._diag("ORPHAN_RULE",
                               f"orphan impl: trait {trait_name!r} is not local and "
                               f"Self head {self_template} is not local (coherence: "
                               f"trait must be local or Self head local; NOVA-TYPE007)", d)
                elif trait_name not in self.traits:
                    self._diag("UNKNOWN_TRAIT",
                               f"impl of unknown trait {trait_name!r} (no trait with "
                               f"that name is declared in this file)", d)
                key = (trait_name, str(self_template),
                       tuple(str(a) for a in trait_args))
                if key in seen_impls:
                    info.duplicate = True
                    self._diag("DUPLICATE_IMPL",
                               f"duplicate impl of trait {trait_name!r} for "
                               f"{self_template} (coherence on (Trait, Self))", d)
                else:
                    seen_impls[key] = info
            elif not self_local:
                self._diag("ORPHAN_RULE",
                           f"inherent impl for non-local Self head {self_template}: "
                           f"Self head must be a local struct/enum (NOVA-TYPE007)", d)

    def _register_trait_methods(self, decls):
        for d in decls:
            if not isinstance(d, A.TraitDecl):
                continue
            tinfo = self.traits.get(d.name)
            if tinfo is None or tinfo.node is not d:
                continue  # duplicate trait: already diagnosed in pass 0
            genv = self._param_env(d.generics)
            genv["Self"] = _param("Self")
            for m in d.methods:
                if m.name in tinfo.methods:
                    self._diag("DUPLICATE_METHOD",
                               f"method {m.name!r} declared twice in trait {d.name!r}", m)
                    continue
                tinfo.methods[m.name] = (m, self._sig_of_decl(m, genv))
            for c in d.consts:
                self._ty_of(c.ty, genv)  # validate the const's type; value not checked

    def _check_impl_coherence(self):
        for impl in self.impls:
            if impl.duplicate:
                continue  # rejected in _register_impls; do not cascade
            if impl.trait_name is None:
                tinfo = None
            else:
                tinfo = self.traits.get(impl.trait_name)
            head = self._head_key(impl.self_template)
            # method signatures (also registers dispatchable methods)
            genv = self._param_env(impl.generics)
            genv = self._trait_arg_env(impl, genv)
            genv["Self"] = impl.self_template
            for item in impl.node.items:
                if not isinstance(item, A.FnDecl):
                    continue
                if item.name in impl.methods:
                    self._diag("DUPLICATE_METHOD",
                               f"method {item.name!r} defined twice in one impl", item)
                    continue
                sig = self._sig_of_decl(item, genv)
                impl.methods[item.name] = item
                impl.method_sigs[item.name] = sig
                mkey = (head, item.name)
                if mkey in self.methods:
                    self._diag("DUPLICATE_METHOD",
                               f"method {item.name!r} for {impl.self_template} defined "
                               f"by two impls", item)
                    continue
                self.methods[mkey] = (impl, item, sig)
            if tinfo is None:
                if impl.trait_name is None and impl.assoc_bindings:
                    for aname in impl.assoc_bindings:
                        self._diag("UNKNOWN_ASSOC_TYPE",
                                   f"associated type binding {aname!r} in an inherent "
                                   f"impl (no trait declares it)", impl.node)
                continue
            for aname in impl.assoc_bindings:
                if aname not in tinfo.assoc_names:
                    self._diag("UNKNOWN_ASSOC_TYPE",
                               f"impl of trait {tinfo.name!r} for {impl.self_template} "
                               f"binds undeclared associated type {aname!r}", impl.node)
            for aname in tinfo.assoc_names:
                if aname not in impl.assoc_bindings:
                    self._diag("MISSING_ASSOC_TYPE",
                               f"impl of trait {tinfo.name!r} for {impl.self_template} "
                               f"does not provide required associated type {aname!r} "
                               f"(associated types have no defaults in v1)", impl.node)
            for mname, (mdecl, msig) in tinfo.methods.items():
                if mname not in impl.methods:
                    self._diag("MISSING_TRAIT_METHOD",
                               f"impl of trait {tinfo.name!r} for {impl.self_template} "
                               f"does not implement required method {mname!r}", impl.node)
                    continue
                # expected signature: trait generics <- impl trait args, Self <- self ty
                env = {}
                for gname, aty in zip(tinfo.generics, impl.trait_arg_tys):
                    env[gname] = aty
                env["Self"] = impl.self_template
                exp_params = [(n, mu, _subst_ty(t, env, unknown_unbound=True))
                              for n, mu, t in msig.params]
                exp_ret = _subst_ty(msig.ret, env, unknown_unbound=True)
                isig = impl.method_sigs[mname]
                mismatch = (len(isig.params) != len(exp_params)
                            or any(not _unifies(a[2], b[2])
                                   for a, b in zip(isig.params, exp_params))
                            or not _unifies(isig.ret, exp_ret))
                if mismatch:
                    self._diag("METHOD_SIGNATURE_MISMATCH",
                               f"method {mname!r} in impl of trait {tinfo.name!r} for "
                               f"{impl.self_template} does not match the trait signature "
                               f"(params {[str(p[2]) for p in isig.params]} -> {isig.ret}, "
                               f"trait expects {[str(p[2]) for p in exp_params]} -> {exp_ret})",
                               impl.methods[mname])
            for mname in impl.methods:
                if mname not in tinfo.methods:
                    self._diag("UNKNOWN_TRAIT_METHOD",
                               f"impl of trait {tinfo.name!r} for {impl.self_template} "
                               f"defines {mname!r}, which the trait does not declare",
                               impl.methods[mname])

    # -- entry point --
    def check_program(self, decls) -> list[Diagnostic]:
        decls = list(decls)
        # type shells first, then impl headers/bindings, then conversion of
        # fields/payloads/signatures (projections resolve against impls).
        self._register_types(decls)
        self._register_impls(decls)
        self._convert_type_decls(decls)
        self._register_trait_methods(decls)
        self._check_impl_coherence()
        checked = []
        for d in decls:  # plain fn signatures: forward refs + recursion work
            if not isinstance(d, A.FnDecl):
                continue
            if d.name in self.sigs:
                self._diag("DUPLICATE_FN", f"fn {d.name!r} defined twice", d)
                continue
            genv = self._param_env(getattr(d, "generics", []) or [])
            self.sigs[d.name] = self._sig_of_decl(d, genv)
            checked.append(d)
        # Only the first decl per name is checked: a duplicate's body was
        # already rejected above, and checking it against the first decl's
        # signature would mask/fabricate its effect diagnostics.
        for d in checked:
            self._check_fn(d)
        for impl in self.impls:
            if impl.duplicate:
                continue  # rejected duplicate (trait, Self): bodies not rechecked
            genv = self._param_env(impl.generics)
            genv = self._trait_arg_env(impl, genv)
            genv["Self"] = impl.self_template
            for mname, mdecl in impl.methods.items():
                sig = impl.method_sigs[mname]
                self_ty = impl.self_template
                if mdecl.has_receiver and mdecl.receiver_ref:
                    self_binding_ty = _ref(mdecl.receiver_mut, self_ty)
                else:
                    self_binding_ty = self_ty
                self._check_fn_body(
                    mdecl, sig, f"{self_ty}::{mname}",
                    self_binding=(_Binding(self_binding_ty, False)
                                  if mdecl.has_receiver else None),
                    genv=dict(genv), current_trait=impl.trait_name)
        return self.diags

    def _check_fn(self, decl: A.FnDecl):
        sig = self.sigs[decl.name]
        genv = self._param_env(getattr(decl, "generics", []) or [])
        self._check_fn_body(decl, sig, decl.name, None, genv, None)

    def _check_fn_body(self, decl, sig, display_name, self_binding, genv, current_trait):
        self._fn_name, self._ret_ty = display_name, sig.ret
        saved_genv, saved_trait = self._genv, self._current_trait
        self._genv, self._current_trait = dict(genv or {}), current_trait
        self._declared, self._inferred = sig.effects, set()
        initial = {}
        if self_binding is not None:
            initial["self"] = self_binding
        for name, mutable, ty in sig.params:
            initial[name] = _Binding(ty, mutable)
        self.scopes = [initial]
        self.borrows, self._temps, self._loop_depth = {}, [], 0
        self._spawn_depth = 0
        body_ty = self._check_block(decl.body, expected=sig.ret)
        if decl.body is not None and decl.body.tail is not None:
            if not _return_unifies(body_ty, sig.ret) \
                    and not self._block_diverges(decl.body):
                self._diag("RETURN_MISMATCH",
                           f"fn {display_name!r} tail has type {body_ty}, expected {sig.ret}",
                           decl.body)
        elif sig.ret.kind != "unit" and not _is_result_unit(sig.ret) \
                and not self._block_diverges(decl.body):
            self._diag("RETURN_MISMATCH",
                       f"fn {display_name!r} returns {sig.ret} but its body has no "
                       f"tail value and does not end in return/fail", decl.body)
        # A fn with no `!{...}` written has no declared set to check
        # against (has_effect_set=False): inferred effects are
        # recorded but not enforced. Corpus entry points (`fn main() {}`)
        # use this form; annotated fns keep inferred-subset-declared.
        if sig.has_effect_set:
            for atom in sorted(self._inferred - self._declared):
                self._diag("MISSING_EFFECT",
                           f"fn {display_name!r} uses effect {atom!r} but its signature "
                           f"declares !{{{', '.join(sorted(self._declared))}}} -- "
                           f"add {atom} to the effect set", decl)
        self.scopes = []
        self._genv, self._current_trait = saved_genv, saved_trait

    def _tail_diverges(self, tail) -> bool:
        if isinstance(tail, (A.Scope, A.BlockExpr)):
            body = tail.body if isinstance(tail, A.Scope) else tail.block
            return self._block_diverges(body)
        if isinstance(tail, A.If):
            return self._if_diverges(tail)
        if isinstance(tail, A.MatchExpr):
            return bool(tail.arms) and all(
                self._arm_diverges(a) for a in tail.arms)
        return False

    def _block_diverges(self, block) -> bool:
        if block is None:
            return False
        if not block.stmts:
            return block.tail is not None and self._tail_diverges(block.tail)
        last = block.stmts[-1]
        if isinstance(last, (A.Return, A.Fail)):
            return True
        if isinstance(last, A.ExprStmt) and isinstance(last.expr, A.If) and last.expr.else_body is not None:
            return self._if_diverges(last.expr)
        if isinstance(last, A.ExprStmt) and isinstance(last.expr, A.MatchExpr):
            return bool(last.expr.arms) and all(
                self._arm_diverges(a) for a in last.expr.arms)
        if isinstance(last, A.ExprStmt) and isinstance(
                last.expr, (A.Scope, A.BlockExpr)):
            body = last.expr.body if isinstance(last.expr, A.Scope) \
                else last.expr.block
            return self._block_diverges(body)
        return False

    def _if_diverges(self, expr: A.If) -> bool:
        if expr.else_body is None:
            return False
        other = expr.else_body
        other_div = (self._if_diverges(other) if isinstance(other, A.If)
                     else self._block_diverges(other))
        return self._block_diverges(expr.then_body) and other_div

    def _arm_diverges(self, arm: A.MatchArm) -> bool:
        if isinstance(arm.result, A.FailArm):
            return True
        if isinstance(arm.result, A.BlockStmt):
            return self._block_diverges(arm.result)
        return False

    # -- blocks / statements --
    def _check_block(self, block: A.BlockStmt, expected=None) -> Ty:
        if block is None:
            return UNIT
        self.scopes.append({})
        snap = self._borrow_snapshot()
        try:
            for stmt in block.stmts:
                self._check_stmt(stmt)
            return self._check_expr(block.tail, expected) if block.tail is not None else UNIT
        finally:
            self._borrow_restore(snap)
            self.scopes.pop()

    def _check_stmt(self, stmt):
        mark = len(self._temps)
        try:
            self._dispatch_stmt(stmt)
        finally:
            self._pop_temps(mark)

    def _dispatch_stmt(self, stmt):
        if isinstance(stmt, A.Let):
            self._check_let(stmt)
        elif isinstance(stmt, A.Assign):
            self._check_assign(stmt)
        elif isinstance(stmt, A.ExprStmt):
            ty = self._check_expr(stmt.expr)
            if ty.kind == "result":
                self._diag("MUST_USE_RESULT",
                           "`Result` value discarded as a statement; use `?`, "
                           "bind it, or return it (Result must-use)", stmt.expr)
        elif isinstance(stmt, A.While):
            self._check_cond(stmt.cond, "while condition")
            self._loop_depth += 1
            try:
                self._check_block(stmt.body)
            finally:
                self._loop_depth -= 1
        elif isinstance(stmt, A.For):
            iter_ty = self._method_base_ty(self._check_expr(stmt.iter))
            if iter_ty.kind == "str":
                elem_ty = CHAR
            elif iter_ty.kind in ("array", "tensor", "vec", "bytes"):
                elem_ty = self._element_ty(iter_ty)
            elif iter_ty.kind in ("unknown", "param"):
                elem_ty = UNKNOWN
            else:
                self._diag("TYPE_MISMATCH",
                           f"cannot iterate over {iter_ty}", stmt.iter)
                elem_ty = UNKNOWN
            bindings: dict = {}
            self._bind_pattern(stmt.pattern, elem_ty, bindings)
            self.scopes.append({n: _Binding(t, False)
                                for n, t in bindings.items()})
            self._loop_depth += 1
            try:
                self._check_block(stmt.body)
            finally:
                self._loop_depth -= 1
                self.scopes.pop()
        elif isinstance(stmt, A.Return):
            ty = self._check_expr(stmt.value, self._ret_ty) if stmt.value is not None else UNIT
            if not _return_unifies(ty, self._ret_ty):
                self._diag("RETURN_MISMATCH",
                           f"return type {ty} does not match {self._ret_ty} "
                           f"in fn {self._fn_name!r}", stmt)
        elif isinstance(stmt, A.Fail):
            self._check_fail(stmt.value, stmt)
        elif isinstance(stmt, A.Break):
            if self._loop_depth == 0:
                self._diag("BREAK_OUTSIDE_LOOP", "`break` outside a loop", stmt)
        elif isinstance(stmt, A.Continue):
            if self._loop_depth == 0:
                self._diag("CONTINUE_OUTSIDE_LOOP", "`continue` outside a loop", stmt)
        else:
            self._diag("TYPE_MISMATCH", f"unsupported statement {type(stmt).__name__}", stmt)

    def _check_let(self, stmt: A.Let):
        pattern = getattr(stmt, "pattern", None)
        simple = pattern is None or isinstance(pattern, A.BindingPat)
        want = self._ty_of(stmt.ty) if stmt.ty is not None else None
        if simple and isinstance(stmt.value, A.Borrow):
            # a named borrow held until end of block (see README Borrows)
            ty = self._check_borrow(stmt.value, holder=stmt.name)
        else:
            ty = self._check_expr(stmt.value, want)
        if want is not None:
            if not _unifies(ty, want):
                self._diag("TYPE_MISMATCH",
                           f"let {stmt.name!r}: initializer type {ty} != annotated {want}",
                           stmt)
            ty = want if want.kind != "unknown" else ty
        if pattern is None:
            self.scopes[-1][stmt.name] = _Binding(ty, stmt.mutable)
        elif isinstance(pattern, A.BindingPat):
            self.scopes[-1][pattern.name] = _Binding(ty, stmt.mutable)
        else:
            bindings: dict = {}
            self._bind_pattern(pattern, ty, bindings)
            for bname, bty in bindings.items():
                self.scopes[-1][bname] = _Binding(bty, stmt.mutable)

    def _place_info(self, place):
        """(place Ty, root name, mutable-through-place?) for `x`, `x.f`,
        `*r`, `r.f` places. Emits UNKNOWN_FIELD etc. for struct places.
        Calling `_check_expr` on sub-bases deliberately re-checks reads
        (a read of an &mut-borrowed root is a BORROW_CONFLICT)."""
        if isinstance(place, A.Var):
            bind = self._lookup(place.name)
            if bind is None:
                self._diag("UNKNOWN_NAME", f"assignment to unbound name {place.name!r}", place)
                return UNKNOWN, place.name, False
            return bind.ty, place.name, bind.mutable
        if isinstance(place, A.Field):
            base_ty = self._check_expr(place.base)
            _bt, root, base_mut = self._place_info(place.base) \
                if isinstance(place.base, (A.Var, A.Field, A.Unary)) \
                else (base_ty, None, False)
            deref_mut = base_ty.kind == "ref" and base_ty.mutable
            fty = self._field_ty(base_ty, place.name, place)
            return (fty if fty is not None else UNKNOWN), root, base_mut or deref_mut
        if isinstance(place, A.Index):
            _ity = self._check_index(place)
            _bt, root, base_mut = self._place_info(place.obj) \
                if isinstance(place.obj, (A.Var, A.Field, A.Index, A.Unary)) \
                else (UNKNOWN, None, False)
            return _ity, root, base_mut
        if isinstance(place, A.Unary) and place.op == "*":
            operand_ty = self._check_expr(place.operand)
            _ot, root, _om = self._place_info(place.operand) \
                if isinstance(place.operand, (A.Var, A.Field, A.Unary)) \
                else (operand_ty, None, False)
            if operand_ty.kind == "ref":
                return operand_ty.args[0], root, operand_ty.mutable
            if operand_ty.kind != "unknown":
                self._diag("TYPE_MISMATCH",
                           f"cannot assign through a non-reference ({operand_ty})", place)
            return UNKNOWN, root, False
        self._diag("TYPE_MISMATCH",
                   "unsupported assignment place (subset: `x`, `x.f`, `*r`)", place)
        return UNKNOWN, None, False

    def _check_assign(self, stmt: A.Assign):
        # Place type first in the Field/Unary cases so the value can be
        # checked against the expected field type (ctor inference);
        # plain `x = e` keeps the original value-first order/message.
        place = stmt.place
        if isinstance(place, A.Var):
            value_ty = self._check_expr(stmt.value)
            bind = self._lookup(place.name)
            if bind is None:
                self._diag("UNKNOWN_NAME", f"assignment to unbound name {place.name!r}", place)
                return
            if not bind.mutable:
                self._diag("IMMUTABLE_ASSIGN",
                           f"cannot assign to immutable {place.name!r} (use `let mut`)", place)
                return
            if self.borrows.get(place.name):
                self._diag("BORROW_CONFLICT",
                           f"cannot assign to {place.name!r} while it is borrowed", place)
                return
            if not _unifies(value_ty, bind.ty):
                self._diag("TYPE_MISMATCH",
                           f"assignment type {value_ty} != {bind.ty} for {place.name!r}", stmt)
            return
        place_ty, root, place_mut = self._place_info(place)
        value_ty = self._check_expr(stmt.value, place_ty)
        through_ref = isinstance(place, A.Unary) and place.op == "*"
        if not place_mut:
            self._diag("IMMUTABLE_ASSIGN",
                       f"cannot assign through immutable place `{root}` "
                       f"(need `let mut` or `&mut`)", place)
            return
        # Assigning through *r uses the borrow; it does not conflict.
        # Dereferencing struct fields through a holder (`r.f = ..`) goes
        # through _check_expr reads of the holder, which borrow rules
        # already police, so only direct root places conflict here.
        if root is not None and not through_ref and isinstance(place, A.Field) \
                and self.borrows.get(root) and not (
                    isinstance(place.base, A.Var)
                    and (self._lookup(place.base.name) is not None
                         and self._lookup(place.base.name).ty.kind == "ref")):
            self._diag("BORROW_CONFLICT",
                       f"cannot assign through {root!r} while it is borrowed", place)
            return
        if not _unifies(value_ty, place_ty):
            self._diag("TYPE_MISMATCH",
                       f"assignment type {value_ty} != {place_ty}", stmt)

    def _check_fail(self, value, node):
        if self._ret_ty.kind != "result":
            # still check the operand for inner errors
            self._check_expr(value)
            self._diag("FAIL_NOT_RESULT",
                       f"`fail` in fn {self._fn_name!r} returning {self._ret_ty}: "
                       f"fail requires a Result<_, E> return type", node)
            return
        ty = self._check_expr(value)
        if not _unifies(ty, self._ret_ty.args[1]):
            self._diag("FAIL_TYPE_MISMATCH",
                       f"`fail` error type {ty} != fn error type {self._ret_ty.args[1]}", node)

    def _check_cond(self, cond, what):
        ty = self._check_expr(cond)
        if not _unifies(ty, BOOL):
            self._diag("TYPE_MISMATCH", f"{what} must be Bool, got {ty}", cond)

    # -- borrows (expressions) --
    def _check_borrow(self, node: A.Borrow, holder) -> Ty:
        if isinstance(node.operand, A.Field):
            fty, root, place_mut = self._place_info(node.operand)
            if node.mutable and not place_mut:
                self._diag("IMMUTABLE_ASSIGN",
                           f"cannot &mut an immutable field place", node)
            if root is not None:
                self._register_borrow(root, node.mutable, holder, node)
            return _ref(node.mutable, fty)
        if not isinstance(node.operand, A.Var):
            inner = self._check_expr(node.operand)
            self._diag("NON_PLACE_BORROW",
                       "can only borrow a variable in this subset (`&x` / `&mut x`)", node)
            return _ref(node.mutable, inner)
        root = node.operand
        bind = self._lookup(root.name)
        if bind is None:
            self._diag("UNKNOWN_NAME", f"borrow of unbound name {root.name!r}", root)
            return _ref(node.mutable, UNKNOWN)
        if node.mutable and not bind.mutable:
            self._diag("IMMUTABLE_ASSIGN",
                       f"cannot &mut immutable {root.name!r} (use `let mut`)", node)
        self._register_borrow(root.name, node.mutable, holder, node)
        return _ref(node.mutable, bind.ty)

    # -- struct/enum helpers --
    def _deref_ty(self, ty: Ty) -> Ty:
        return ty.args[0] if ty.kind == "ref" and ty.args else ty

    def _enum_env(self, enum_name: str, ty: Ty) -> dict:
        generics = self.enums[enum_name][0]
        return {g: a for g, a in zip(generics, self._deref_ty(ty).args)}

    def _struct_env(self, struct_name: str, ty: Ty) -> dict:
        generics = self.structs[struct_name][0]
        return {g: a for g, a in zip(generics, self._deref_ty(ty).args)}

    def _field_ty(self, base_ty: Ty, field_name: str, node):
        """Declared type of `field_name` on a struct-typed base (refs are
        dereferenced), with generic substitution. None after a diagnostic
        when the field/base is known-bad; UNKNOWN bases stay silent."""
        ty = self._deref_ty(base_ty)
        while ty.kind == "alloc" and ty.args:
            ty = self._deref_ty(ty.args[0])
        if ty.kind == "unknown" or ty.kind == "param":
            return UNKNOWN
        if ty.kind == "named" and ty.name in self.structs:
            env = self._struct_env(ty.name, ty)
            for fname, fty in self.structs[ty.name][1]:
                if fname == field_name:
                    return _subst_ty(fty, env, unknown_unbound=True)
            self._diag("UNKNOWN_FIELD",
                       f"struct {ty.name!r} has no field {field_name!r}", node)
            return None
        if ty.kind == "named" and ty.name in self.enums:
            self._diag("TYPE_MISMATCH",
                       f"field access {field_name!r} on enum {ty.name!r}; "
                       f"use `match` (.Ctor patterns) instead", node)
            return None
        self._diag("TYPE_MISMATCH",
                   f"field access {field_name!r} on non-struct type {ty}", node)
        return None

    def _check_field_inits(self, fields, declared, owner_desc, node,
                           env, infer_env=None):
        """Validate struct-literal-style field inits against `declared`
        ((name, template Ty) pairs). Returns {name: value Ty}. `env`
        substitutes generic params for expected types; `infer_env`, when
        given, captures generic arguments from the value types."""
        declared_map = dict(declared)
        seen, out = set(), {}
        for init in fields:
            fname = init.name
            fnode = init.value if init.value is not None else init
            if fname in seen:
                self._diag("DUPLICATE_FIELD",
                           f"field {fname!r} initialized twice in {owner_desc}", init)
                if init.value is not None:
                    self._check_expr(init.value)
                continue
            seen.add(fname)
            if fname not in declared_map:
                self._diag("UNKNOWN_FIELD",
                           f"{owner_desc} has no field {fname!r}", init)
                if init.value is not None:
                    self._check_expr(init.value)
                out[fname] = UNKNOWN
                continue
            # concrete parts of the declared type are always enforced;
            # unbound generic parameters become UNKNOWN (capture below)
            want = _subst_ty(declared_map[fname], env or {}, unknown_unbound=True)
            if init.value is None:  # shorthand `{ name }`
                vexpr = A.Var(fname, init.line, init.col)
                vty = self._check_expr(vexpr, want)
            else:
                vty = self._check_expr(init.value, want)
            if want is not None and not _unifies(vty, want):
                self._diag("TYPE_MISMATCH",
                           f"field {fname!r} of {owner_desc}: type {vty} != {want}",
                           fnode)
            if infer_env is not None:
                _capture_ty(declared_map[fname], vty, infer_env)
            out[fname] = vty
        for fname, _fty in declared:
            if fname not in seen:
                self._diag("MISSING_FIELD",
                           f"{owner_desc} literal is missing field {fname!r}", node)
        return out

    def _check_struct_lit(self, expr: A.StructLit, expected) -> Ty:
        exp = self._deref_ty(expected) if expected is not None else None
        if expr.name in self.enums:
            self._diag("TYPE_MISMATCH",
                       f"{expr.name!r} is an enum; construct it with a "
                       f"dotted constructor (`.Variant(..)`) or pattern", expr)
            for init in expr.fields:
                if init.value is not None:
                    self._check_expr(init.value)
            return UNKNOWN
        if expr.name not in self.structs:
            self._diag("UNKNOWN_TYPE", f"unknown struct {expr.name!r}", expr)
            for init in expr.fields:
                if init.value is not None:
                    self._check_expr(init.value)
            return UNKNOWN
        generics, fields, _node = self.structs[expr.name]
        env = None
        if exp is not None and exp.kind == "named" and exp.name == expr.name:
            env = {g: a for g, a in zip(generics, exp.args)}
        infer_env: dict = {}
        self._check_field_inits(expr.fields, fields, f"struct {expr.name!r}",
                                expr, env, infer_env)
        if env is not None:
            args = tuple(env.get(g, UNKNOWN) for g in generics)
        elif expr.type_args:
            args = tuple(self._ty_of(a) for a in expr.type_args)
            args = args + (UNKNOWN,) * (len(generics) - len(args))
        else:
            args = tuple(infer_env.get(g, UNKNOWN) for g in generics)
        return _named(expr.name, args[:len(generics)])

    def _check_ctor_expr(self, expr: A.CtorExpr, expected) -> Ty:
        exp = self._deref_ty(expected) if expected is not None else None
        name = expr.name
        # resolve: expected enum/result/option first, else a unique variant
        enum_name, generics, variant = None, (), None
        ret_ty = None
        builtin_payload = None   # (payload tys, result Ty) for Ok/Err/Some/None
        if exp is not None and exp.kind == "named" and exp.name in self.enums:
            enum_name = exp.name
            generics, variants, _n = self.enums[enum_name]
            variant = next((v for v in variants if v.name == name), None)
            if variant is None:
                self._diag("UNKNOWN_VARIANT",
                           f"enum {enum_name!r} has no variant {name!r}", expr)
        elif exp is not None and exp.kind == "result" and name in ("Ok", "Err"):
            idx = 0 if name == "Ok" else 1
            builtin_payload = ((exp.args[idx],), exp)
            ret_ty = exp
        elif exp is not None and exp.kind == "option" and name in ("Some", "None"):
            if name == "Some":
                builtin_payload = ((exp.args[0],), exp)
            else:
                builtin_payload = ((), exp)
            ret_ty = exp
        else:
            cands = []
            for ename, (_g, variants, _n) in self.enums.items():
                v = next((v for v in variants if v.name == name), None)
                if v is not None:
                    cands.append((ename, v))
            builtins = {"Ok": "result", "Err": "result",
                        "Some": "option", "None": "option"}
            if name in builtins and not cands:
                if name == "Ok":
                    builtin_payload, ret_ty = ((UNKNOWN,), _result(UNKNOWN, UNKNOWN))
                elif name == "Err":
                    builtin_payload, ret_ty = ((UNKNOWN,), _result(UNKNOWN, UNKNOWN))
                elif name == "Some":
                    builtin_payload = ((UNKNOWN,), _option(UNKNOWN))
                    ret_ty = builtin_payload[1]
                else:
                    builtin_payload = ((), _option(UNKNOWN))
                    ret_ty = builtin_payload[1]
            elif len(cands) == 1:
                enum_name, variant = cands[0]
                generics = self.enums[enum_name][0]
            elif len(cands) > 1:
                self._diag("UNKNOWN_VARIANT",
                           f"constructor {name!r} is ambiguous (variants of "
                           f"{[c[0] for c in cands]}); annotate the expected enum type",
                           expr)
            else:
                self._diag("UNKNOWN_VARIANT",
                           f"unknown constructor {name!r} (no enum/result/option "
                           f"variant by that name)", expr)
        # payload checking
        infer_env: dict = {}
        if builtin_payload is not None:
            payload_tys, _rt = builtin_payload
            self._check_ctor_payload(expr, "tuple", payload_tys, (), name, {})
            return ret_ty
        if variant is None:
            # still check payload exprs for inner errors
            if expr.args:
                for a in expr.args:
                    self._check_expr(a)
            if expr.fields:
                for init in expr.fields:
                    if init.value is not None:
                        self._check_expr(init.value)
            return UNKNOWN
        env = None
        if exp is not None and exp.kind == "named" and exp.name == enum_name:
            env = {g: a for g, a in zip(generics, exp.args)}
        if variant.payload_kind == "struct":
            self._check_ctor_payload(expr, "struct", (), variant.payload_fields,
                                     name, env if env is not None else {},
                                     infer_env=infer_env)
        else:
            self._check_ctor_payload(expr, variant.payload_kind,
                                     variant.payload_tys, (), name,
                                     env if env is not None else {}, infer_env)
        if env is not None:
            return _named(enum_name, tuple(env.get(g, UNKNOWN) for g in generics))
        args = tuple(infer_env.get(g, UNKNOWN) for g in generics)
        return _named(enum_name, args)

    def _check_ctor_payload(self, expr, payload_kind, payload_tys, payload_fields,
                            view_name, env, infer_env=None):
        """Check a ctor expression's args/fields against one variant.
        `env` substitutes generics for expected payload types."""
        if payload_kind == "unit":
            if expr.args:
                self._diag("ARITY",
                           f"variant {view_name!r} takes no payload, got "
                           f"{len(expr.args)} argument(s)", expr)
                for a in expr.args:
                    self._check_expr(a)
            if expr.fields:
                self._diag("TYPE_MISMATCH",
                           f"variant {view_name!r} is not a struct variant "
                           f"(no {{ }} payload)", expr)
                for init in expr.fields:
                    if init.value is not None:
                        self._check_expr(init.value)
            return
        if payload_kind == "struct":
            if expr.fields is None:
                self._diag("TYPE_MISMATCH",
                           f"variant {view_name!r} is a struct variant; write "
                           f"`.{view_name} {{ ... }}`", expr)
                if expr.args:
                    for a in expr.args:
                        self._check_expr(a)
                return
            if expr.args:
                self._diag("TYPE_MISMATCH",
                           f"variant {view_name!r} takes `{{ }}` fields, not `( )` args",
                           expr)
                for a in expr.args:
                    self._check_expr(a)
            self._check_field_inits(expr.fields, list(payload_fields),
                                    f"variant {view_name!r}", expr, env, infer_env)
            return
        # tuple payload
        if expr.fields is not None:
            self._diag("TYPE_MISMATCH",
                       f"variant {view_name!r} takes `( )` payload, not `{{ }}` fields",
                       expr)
            for init in expr.fields:
                if init.value is not None:
                    self._check_expr(init.value)
            return
        args = expr.args or []
        if len(args) != len(payload_tys):
            self._diag("ARITY",
                       f"variant {view_name!r} takes {len(payload_tys)} payload "
                       f"value(s), got {len(args)}", expr)
        for i, a in enumerate(args):
            want = (_subst_ty(payload_tys[i], env, unknown_unbound=True)
                    if i < len(payload_tys) else None)
            aty = self._check_expr(a, want)
            if want is not None and not _unifies(aty, want):
                self._diag("TYPE_MISMATCH",
                           f"payload {i} of variant {view_name!r}: type {aty} != {want}",
                           a)
            if infer_env is not None and i < len(payload_tys):
                _capture_ty(payload_tys[i], aty, infer_env)

    # -- indexed aggregates / allocation expressions --
    @staticmethod
    def _arg_pairs(args):
        """Call args as [(label-or-None, expr)] in source order."""
        out = []
        for a in args or []:
            if isinstance(a, A.LabelledArg):
                out.append((a.label, a.expr))
            else:
                out.append((None, a))
        return out

    def _method_base_ty(self, ty: Ty) -> Ty:
        """Receiver type for method dispatch: refs, alloc[D] handles, and
        the heap-handle wrappers (Shared/Sealed/SendOwner) unwrap to
        their payload."""
        while True:
            ty = self._deref_ty(ty)
            if ty.kind == "alloc" and ty.args:
                ty = ty.args[0]
                continue
            if ty.kind == "named" and ty.name in ("Shared", "Sealed",
                                                  "SendOwner") and ty.args:
                ty = ty.args[0]
                continue
            return ty

    @staticmethod
    def _element_ty(ty: Ty) -> Ty:
        ty = ty
        if ty.kind in ("array", "tensor", "vec") and ty.args:
            return ty.args[0]
        if ty.kind == "bytes":
            return INT
        return UNKNOWN

    def _check_list_lit(self, expr: A.ListLit, expected) -> Ty:
        exp = self._deref_ty(expected) if expected is not None else None
        is_seq = exp is not None and exp.kind in ("array", "tensor", "vec", "bytes")
        elem_exp = None
        if is_seq:
            elem_exp = INT if exp.kind == "bytes" else (
                exp.args[0] if exp.args else UNKNOWN)
            if exp.kind == "tensor" and len(exp.shape) > 1:
                # nested rows are tensors over the remaining shape
                elem_exp = Ty("tensor", (exp.args[0],), shape=exp.shape[1:])
        tys, nested = [], False
        for e in expr.elems:
            if isinstance(e, A.ListLit):
                nested = True
            tys.append(self._check_expr(e, elem_exp))
        if not expr.elems:
            if is_seq and exp.kind != "vec":
                return exp if len(exp.shape) == 1 or exp.kind == "bytes" \
                    else Ty(exp.kind, (elem_exp,), shape=(0,))
            return Ty("tensor" if nested else "array", (UNKNOWN,), shape=(0,))
        if nested:
            if any(not isinstance(e, A.ListLit) for e in expr.elems):
                self._diag("TYPE_MISMATCH",
                           "list literal mixes nested and flat elements "
                           "(ragged tensor literal; NOVA-I010)", expr)
                return Ty("tensor", (UNKNOWN,), shape=(len(expr.elems),))
            sub_shapes = [t.shape for t in tys]
            if len(set(sub_shapes)) > 1:
                self._diag("TYPE_MISMATCH",
                           f"ragged nested list literal: row shapes "
                           f"{sorted(set(sub_shapes), key=str)} differ "
                           f"(NOVA-I010)", expr)
            elem = self._element_ty(tys[0])
            shape = (len(expr.elems),) + (sub_shapes[0] if sub_shapes else ())
            kind = exp.kind if is_seq and exp.kind == "tensor" else "tensor"
            return Ty(kind, (elem,), shape=shape)
        elem = elem_exp if elem_exp is not None and elem_exp.kind != "unknown" \
            else tys[0]
        for t in tys:
            if not _unifies(t, elem):
                self._diag("TYPE_MISMATCH",
                           f"list literal elements disagree: {t} vs {elem}",
                           expr)
                break
        if is_seq and exp.kind == "vec":
            return Ty("vec", (elem,))
        if is_seq and exp.kind == "bytes":
            return Ty("bytes", (), shape=(len(expr.elems),))
        # A flat literal against a 1-D Tensor shape stays a tensor.
        kind = exp.kind if is_seq and exp.kind in ("array", "tensor") else "array"
        return Ty(kind, (elem,), shape=(len(expr.elems),))

    def _check_index(self, expr: A.Index, expected=None) -> Ty:
        base_ty = self._method_base_ty(self._check_expr(expr.obj))
        idx_tys = [self._check_expr(i) for i in expr.indices]
        for it in idx_tys:
            if not _unifies(it, INT):
                self._diag("TYPE_MISMATCH",
                           f"index must be i64, got {it}", expr)
        if base_ty.kind in ("unknown", "param"):
            return UNKNOWN
        if base_ty.kind == "str":
            self._diag("TYPE_MISMATCH",
                       "str is not indexable by integer (use Bytes/slices)",
                       expr)
            return UNKNOWN
        if base_ty.kind not in ("array", "tensor", "bytes", "vec"):
            self._diag("TYPE_MISMATCH",
                       f"{base_ty} is not indexable", expr)
            return UNKNOWN
        elem = self._element_ty(base_ty)
        consts = [_const_int_value(i) for i in expr.indices]
        shape = base_ty.shape
        closed = shape and all(isinstance(s, int) for s in shape)
        if base_ty.kind in ("array", "bytes"):
            if len(expr.indices) != 1:
                self._diag("TYPE_MISMATCH",
                           f"{base_ty} takes 1 index, got "
                           f"{len(expr.indices)}", expr)
            elif closed and consts[0] is not None \
                    and not (0 <= consts[0] < shape[0]):
                self._diag("TYPE_MISMATCH",
                           f"constant index {consts[0]} out of range for "
                           f"{base_ty} (NOVA-I009)", expr)
        elif base_ty.kind == "tensor":
            if closed and len(expr.indices) == 1:
                numel = _numel(shape)
                if consts[0] is not None and numel is not None \
                        and not (0 <= consts[0] < numel):
                    self._diag("TYPE_MISMATCH",
                               f"constant linear index {consts[0]} out of "
                               f"range for {base_ty} (NOVA-I009)", expr)
            elif closed and len(expr.indices) == len(shape):
                for c, dim in zip(consts, shape):
                    if c is not None and not (0 <= c < dim):
                        self._diag("TYPE_MISMATCH",
                                   f"constant index {c} out of range for "
                                   f"dimension of size {dim} in "
                                   f"{base_ty} (NOVA-I009)", expr)
                        break
            elif closed and len(expr.indices) not in (1, len(shape)):
                self._diag("TYPE_MISMATCH",
                           f"{base_ty} takes 1 linear or {len(shape)} "
                           f"index(es), got {len(expr.indices)}", expr)
        return elem

    _ALLOC_DOMAINS = frozenset({"ScopeArena", "TaskScope", "ExplicitHeap",
                                "Shared"})

    def _check_alloc_domain(self, domain, node):
        """Basic domain check (SPEC-ALLOCATORS.md): canonical domains,
        plus a bound heap-handle variable (`alloc[h]`). User naming of
        RuntimeHeap / UnknownHeap / unknown domains is diagnosed."""
        if domain in self._ALLOC_DOMAINS:
            return
        if domain == "RuntimeHeap":
            self._diag("UNKNOWN_ALLOC_DOMAIN",
                       "user code cannot name RuntimeHeap at an allocation "
                       "site (compiler/stdlib only; NOVA-A009)", node)
            return
        if domain == "UnknownHeap":
            self._diag("UNKNOWN_ALLOC_DOMAIN",
                       "UnknownHeap is a diagnostic sentinel, never a "
                       "selectable domain (NOVA-A001)", node)
            return
        if "::" not in domain and self._lookup(domain) is not None:
            return  # explicit-heap handle variable, e.g. `alloc[h]`
        self._diag("UNKNOWN_ALLOC_DOMAIN",
                   f"unknown allocation domain {domain!r} (canonical: "
                   f"ScopeArena, TaskScope, ExplicitHeap, Shared; "
                   f"NOVA-A001)", node)

    def _check_alloc_expr(self, expr: A.AllocExpr, expected=None) -> Ty:
        self._check_alloc_domain(expr.domain, expr)
        self._inferred.add("alloc")
        inner_ty = self._check_expr(expr.inner)
        # Domain-carrying handle type (kind "alloc", name=domain): it
        # unifies with the payload type but free/grow can still see the
        # domain for the basic AL-D checks.
        return _result(Ty("alloc", (inner_ty,), name=expr.domain),
                       _named("AllocError"))

    def _check_promote_expr(self, expr: A.PromoteExpr, expected=None) -> Ty:
        self._check_alloc_domain(expr.domain, expr)
        self._inferred.add("alloc")
        tys = []
        for _label, a in self._arg_pairs(expr.args):
            tys.append(self._check_expr(a))
        if len(tys) != 1:
            self._diag("ARITY",
                       f"promote takes 1 argument, got {len(tys)}", expr)
            return _result(UNKNOWN, _named("AllocError"))
        payload = tys[0].args[0] if tys[0].kind == "alloc" and tys[0].args \
            else tys[0]
        return _result(Ty("alloc", (payload,), name=expr.domain),
                       _named("AllocError"))

    # -- Display (spec/text.md TX-DISP) --
    def _is_bytes_ty(self, ty: Ty) -> bool:
        while ty is not None and ty.kind == "ref" and ty.args:
            ty = ty.args[0]
        while ty is not None and ty.kind == "alloc" and ty.args:
            ty = ty.args[0]
        return ty is not None and ty.kind == "bytes"

    def _diag_no_display(self, node, context: str):
        self._diag("TX-DISP",
                   f"Bytes has no Display (TX-DISP: {context} Bytes "
                   f"requires Display; encode explicitly first)", node)

    def _check_str_interp(self, expr: A.StrLit):
        """Type-check `{expr}` holes of a string literal and reject
        Bytes holes (TX-INTERP/TX-DISP). Holes are re-parsed with this
        package's own parser and checked in the current scope; effects
        and statement-temporary borrows from hole checking are rolled
        back (the literal's own type/effects are unchanged in this
        subset). Holes outside the subset (e.g. slices) fail to
        re-parse and are skipped, never fatal."""
        holes = _interpolation_holes(expr.value)
        if not holes:
            return
        from .lexer import ParseError
        from .parser import Parser
        for hole in holes:
            hole = hole.strip()
            if not hole:
                continue
            try:
                sub = Parser(hole).parse_expr()
            except ParseError:
                continue
            saved_inferred = self._inferred
            self._inferred = set(saved_inferred)
            mark = len(self._temps)
            try:
                ty = self._check_expr(sub)
            finally:
                self._pop_temps(mark)
                self._inferred = saved_inferred
            if self._is_bytes_ty(ty):
                self._diag_no_display(expr, "interpolating")

    # -- expressions --
    def _check_expr(self, expr, expected=None) -> Ty:
        if expr is None:
            return UNIT
        if isinstance(expr, A.IntLit):
            return INT
        if isinstance(expr, A.StrLit):
            self._check_str_interp(expr)
            return STR
        if isinstance(expr, A.CharLit):
            return CHAR
        if isinstance(expr, A.BoolLit):
            return BOOL
        if isinstance(expr, A.UnitLit):
            return UNIT
        if isinstance(expr, A.TupleExpr):
            exp = self._deref_ty(expected) if expected is not None else None
            elem_exp = exp.args if exp is not None and exp.kind == "tuple" else ()
            return Ty("tuple", tuple(
                self._check_expr(e, elem_exp[i] if i < len(elem_exp) else None)
                for i, e in enumerate(expr.elems)))
        if isinstance(expr, A.ListLit):
            return self._check_list_lit(expr, expected)
        if isinstance(expr, A.BytesLit):
            n = len(expr.value.encode("utf-8"))
            return Ty("bytes", (), shape=(n,))
        if isinstance(expr, A.Index):
            return self._check_index(expr, expected)
        if isinstance(expr, A.AllocExpr):
            return self._check_alloc_expr(expr, expected)
        if isinstance(expr, A.PromoteExpr):
            return self._check_promote_expr(expr, expected)
        if isinstance(expr, A.Var):
            return self._check_var(expr, expected)
        if isinstance(expr, A.Borrow):
            return self._check_borrow(expr, holder=None)
        if isinstance(expr, A.Unary):
            return self._check_unary(expr)
        if isinstance(expr, A.Binary):
            return self._check_binary(expr)
        if isinstance(expr, A.Call):
            return self._check_call(expr, expected)
        if isinstance(expr, A.Field):
            base_ty = self._check_expr(expr.base)
            fty = self._field_ty(base_ty, expr.name, expr)
            return fty if fty is not None else UNKNOWN
        if isinstance(expr, A.StructLit):
            return self._check_struct_lit(expr, expected)
        if isinstance(expr, A.CtorExpr):
            return self._check_ctor_expr(expr, expected)
        if isinstance(expr, A.Try):
            return self._check_try(expr, expected)
        if isinstance(expr, A.If):
            return self._check_if(expr, expected)
        if isinstance(expr, A.MatchExpr):
            return self._check_match(expr, expected)
        if isinstance(expr, A.Scope):
            self._inferred |= SCOPE_EFFECTS
            return self._check_block(expr.body, expected)
        if isinstance(expr, A.Spawn):
            self._inferred |= SPAWN_EFFECTS
            self._spawn_depth += 1
            try:
                self._check_block(expr.body)
            finally:
                self._spawn_depth -= 1
            return UNKNOWN  # Handle<T>: payload type not tracked (skeleton)
        if isinstance(expr, A.BlockExpr):
            return self._check_block(expr.block, expected)
        self._diag("TYPE_MISMATCH", f"unsupported expression {type(expr).__name__}", expr)
        return UNKNOWN

    def _check_var(self, expr: A.Var, expected=None) -> Ty:
        bind = self._lookup(expr.name)
        if bind is None:
            if expr.name == "None":
                exp = self._deref_ty(expected) if expected is not None else None
                if exp is not None and exp.kind == "option":
                    return exp
                return _option(UNKNOWN)  # builtin None constructor value
            self._diag("UNKNOWN_NAME", f"unbound name {expr.name!r}", expr)
            return UNKNOWN
        if any(ex for ex, _ in self.borrows.get(expr.name, [])):
            self._diag("BORROW_CONFLICT",
                       f"cannot read {expr.name!r} while it is &mut-borrowed", expr)
        return bind.ty

    def _check_unary(self, expr: A.Unary) -> Ty:
        if expr.op == "*":
            # Deref of a reference holder: reading the holder Var is fine
            # (it is the borrow, not the borrowed place).
            operand_ty = self._check_expr(expr.operand)
            if operand_ty.kind == "ref":
                return operand_ty.args[0]
            if operand_ty.kind == "unknown":
                return UNKNOWN
            self._diag("TYPE_MISMATCH", f"cannot deref {operand_ty} (not a reference)", expr)
            return UNKNOWN
        operand_ty = self._check_expr(expr.operand)
        if expr.op == "-":
            if not _unifies(operand_ty, INT):
                self._diag("TYPE_MISMATCH", f"unary '-' needs i64, got {operand_ty}", expr)
            return INT
        if expr.op == "!":
            if not _unifies(operand_ty, BOOL):
                self._diag("TYPE_MISMATCH", f"unary '!' needs Bool, got {operand_ty}", expr)
            return BOOL
        self._diag("TYPE_MISMATCH", f"unsupported unary {expr.op!r}", expr)
        return UNKNOWN

    def _check_binary(self, expr: A.Binary) -> Ty:
        op = expr.op
        lt = self._check_expr(expr.left)
        rt = self._check_expr(expr.right)
        if op in ("&&", "||"):
            if not (_unifies(lt, BOOL) and _unifies(rt, BOOL)):
                self._diag("TYPE_MISMATCH", f"'{op}' needs Bool operands, got {lt} and {rt}", expr)
            return BOOL
        if op in ("==", "!="):
            if not _unifies(lt, rt):
                self._diag("TYPE_MISMATCH", f"'{op}' needs matching types, got {lt} and {rt}", expr)
            return BOOL
        if op in ("<", "<=", ">", ">="):
            if not ((_unifies(lt, INT) and _unifies(rt, INT))
                    or (_unifies(lt, STR) and _unifies(rt, STR))):
                self._diag("TYPE_MISMATCH", f"'{op}' needs two i64 or two str, got {lt} and {rt}", expr)
            return BOOL
        if op == "+" and _unifies(lt, STR) and _unifies(rt, STR) and lt.kind == "str":
            return STR
        if op in ("<<", ">>"):
            if not (_unifies(lt, INT) and _unifies(rt, INT)):
                self._diag("TYPE_MISMATCH", f"'{op}' needs i64 operands, got {lt} and {rt}", expr)
                return UNKNOWN
            # SEMANTICS.md §4 / DIAGNOSTICS NOVA-OP004: a *constant* bad
            # shift amount is a compile error and never reaches the
            # runtime operator; a dynamic bad amount traps (exit 101) in
            # the oracle. This skeleton only recognises literal-constant
            # amounts (see _const_int_value); value overflow of `<<`
            # (e.g. `1 << 63`) is likewise a runtime trap, not diagnosed here.
            amount = _const_int_value(expr.right)
            if amount is not None and not (0 <= amount < 64):
                self._diag("BAD_SHIFT",
                           f"constant shift amount {amount} outside [0, 64) for i64 "
                           f"(NOVA-OP004; dynamic bad shifts trap at runtime, exit 101)",
                           expr)
            return INT
        if not (_unifies(lt, INT) and _unifies(rt, INT)):
            self._diag("TYPE_MISMATCH", f"'{op}' needs i64 operands, got {lt} and {rt}", expr)
        return INT

    def _finish_call(self, sig: _Sig, display: str, arg_tys, expr,
                     env: dict, base_env: dict):
        """Arity/type-check an already-checked argument list against `sig`,
        capture generic arguments, charge declared effects, return the
        substituted return type. `base_env` pre-binds impl/Self params."""
        if len(arg_tys) != len(sig.params):
            self._diag("ARITY",
                       f"{display} takes {len(sig.params)} argument(s), got {len(arg_tys)}",
                       expr)
        else:
            capture_env = dict(base_env)
            for (pname, _pmut, pty), aty in zip(sig.params, arg_tys):
                if _contains_param(pty):
                    if not _capture_ty(pty, aty, capture_env):
                        want = _subst_ty(pty, capture_env, unknown_unbound=True)
                        self._diag("TYPE_MISMATCH",
                                   f"argument {pname!r} of {display}: type {aty} != {want}",
                                   expr)
                elif not _unifies(aty, pty):
                    self._diag("TYPE_MISMATCH",
                               f"argument {pname!r} of {display}: type {aty} != {pty}", expr)
            env.update(capture_env)
        self._inferred |= sig.effects
        return _subst_ty(sig.ret, env, unknown_unbound=True) \
            if _contains_param(sig.ret) else sig.ret

    def _builtin_method_ty(self, meta_ty: Ty, name: str, expr, callee):
        """Skeleton builtin methods (Option queries/extractors, Vec/Cell,
        len). Returns the result Ty, or None when `name` is not a builtin
        method for this receiver (args then remain unchecked, as before)."""
        pairs = self._arg_pairs(expr.args)
        nodes = [a for _l, a in pairs]

        def arity(want):
            if len(nodes) != want:
                self._diag("ARITY",
                           f"{name} takes {want} argument(s), got "
                           f"{len(nodes)}", expr)
                for a in nodes:
                    self._check_expr(a)
                return False
            return True

        if name in ("isSome", "isNone", "unwrap", "unwrap_or"):
            if meta_ty.kind != "option":
                if meta_ty.kind not in ("unknown", "param"):
                    for a in nodes:
                        self._check_expr(a)
                    self._diag("TYPE_MISMATCH",
                               f"{name} receiver is not Option (got "
                               f"{meta_ty}; NOVA-FT003)", callee)
                return UNKNOWN
            inner = meta_ty.args[0]
            if name in ("isSome", "isNone"):
                arity(0)
                return BOOL
            if name == "unwrap":
                arity(0)
                self._inferred.add("panic")  # spec/flow.md: charged
                return inner
            if not arity(1):
                return inner
            aty = self._check_expr(nodes[0], inner)
            if not _unifies(aty, inner):
                self._diag("TYPE_MISMATCH",
                           f"unwrap_or fallback type {aty} != {inner}", expr)
            return inner
        if meta_ty.kind == "vec" and name == "push":
            if not arity(1):
                return UNIT
            elem = self._element_ty(meta_ty)
            aty = self._check_expr(nodes[0], elem)
            if not _unifies(aty, elem):
                self._diag("TYPE_MISMATCH",
                           f"Vec.push argument type {aty} != {elem}", expr)
            return UNIT
        if meta_ty.kind == "vec" and name == "pop":
            arity(0)
            return _option(self._element_ty(meta_ty))
        if meta_ty.kind == "vec" and name == "get":
            if not arity(1):
                return self._element_ty(meta_ty)
            ity = self._check_expr(nodes[0], INT)
            if not _unifies(ity, INT):
                self._diag("TYPE_MISMATCH",
                           f"Vec.get index must be i64, got {ity}", expr)
            return self._element_ty(meta_ty)
        if name == "len" and meta_ty.kind in ("array", "tensor", "vec",
                                              "bytes", "str"):
            arity(0)
            return INT
        if name == "is_empty" and meta_ty.kind in ("array", "tensor", "vec",
                                                   "bytes", "str"):
            arity(0)
            return BOOL
        if meta_ty.kind == "named" and meta_ty.name == "Cell":
            elem = meta_ty.args[0] if meta_ty.args else UNKNOWN
            if name == "get":
                arity(0)
                return elem
            if name == "add":
                if not arity(1):
                    return _result(elem, _named("AllocError"))
                aty = self._check_expr(nodes[0], elem)
                if not _unifies(aty, elem):
                    self._diag("TYPE_MISMATCH",
                               f"Cell.add argument type {aty} != {elem}", expr)
                self._inferred |= {"alloc", "sync"}
                return _result(elem, _named("AllocError"))
        return None

    def _check_par_call(self, name, expr, pairs):
        """`par_map(on: xs, budget?: n, f)` / `par_reduce(on: xs,
        init: v, budget?: n, f)` (spec/parallel.md §1/§3/§6): labelled
        builtin with a function-valued last positional argument."""
        allowed = {"on", "budget"} | ({"init"} if name == "par_reduce" else set())
        by_label, positional = {}, []
        for label, node in pairs:
            if label is None:
                positional.append(node)
            elif label in allowed:
                by_label[label] = node
            else:
                self._diag("UNKNOWN_NAME",
                           f"{name} has no labelled argument {label!r}",
                           node)
                self._check_expr(node)
        if "budget" in by_label:
            bnode = by_label["budget"]
            bty = self._check_expr(bnode)
            if not _unifies(bty, INT):
                self._diag("TYPE_MISMATCH",
                           f"budget must be i64, got {bty}", bnode)
            c = _const_int_value(bnode)
            if c is not None and c < 1:
                self._diag("TYPE_MISMATCH",
                           f"budget must be >= 1, got literal {c}", bnode)
        if "on" not in by_label:
            self._diag("ARITY", f"{name} requires an `on:` argument", expr)
            on_ty = UNKNOWN
        else:
            on_ty = self._method_base_ty(self._check_expr(by_label["on"]))
            if on_ty.kind not in ("array", "tensor", "vec", "bytes",
                                  "unknown", "param"):
                self._diag("TYPE_MISMATCH",
                           f"{name} `on:` must be an indexed sequence, "
                           f"got {on_ty}", by_label["on"])
        elem_in = self._element_ty(on_ty)
        init_ty = UNKNOWN
        if "init" in by_label:
            init_ty = self._check_expr(by_label["init"], elem_in)
            if not _unifies(init_ty, elem_in):
                self._diag("TYPE_MISMATCH",
                           f"{name} `init:` type {init_ty} != element "
                           f"type {elem_in}", by_label["init"])
        if not positional:
            self._diag("ARITY", f"{name} requires an element function", expr)
            return UNKNOWN
        for extra in positional[:-1]:
            self._check_expr(extra)
            self._diag("ARITY",
                       f"{name} takes one element function", extra)
        fn_node = positional[-1]
        ret = UNKNOWN
        if isinstance(fn_node, A.Var) and fn_node.name in self.sigs \
                and self._lookup(fn_node.name) is None:
            fsig = self.sigs[fn_node.name]
            bad = sorted(fsig.effects -
                         {"alloc", "panic", "Suspend", "sync", "ThreadSpawn"})
            if bad:
                self._diag("TYPE_MISMATCH",
                           f"element function {fn_node.name!r} is not "
                           f"ParallelSafe: effect(s) {bad} outside "
                           f"{{alloc, panic}} + nested-join (§6)", fn_node)
            if fsig.params:
                pty = fsig.params[0][2]
                if not _unifies(elem_in, pty):
                    self._diag("TYPE_MISMATCH",
                               f"element function parameter type {pty} != "
                               f"`on:` element type {elem_in}", fn_node)
            ret = fsig.ret
        else:
            self._check_expr(fn_node)
        self._inferred |= {"alloc", "ThreadSpawn", "sync"}
        if ret.kind == "result":
            if name == "par_map":
                return _result(Ty("vec", (ret.args[0],)), ret.args[1])
            return _result(ret.args[0], ret.args[1])
        if name == "par_reduce":
            return _result(init_ty if init_ty.kind != "unknown" else elem_in,
                           UNKNOWN)
        return _result(UNKNOWN, UNKNOWN)

    def _check_reshape_call(self, name, expr, pairs):
        """`reshape[Target](x)` / `reshape_checked[Target](x)`
        (spec/indexed.md IX-CONV): element type must be preserved;
        static reshape also needs provably-equal closed numels."""
        targs = list(getattr(expr, "type_args", []) or [])
        nodes = [a for l, a in pairs if l is None]
        for l, a in pairs:
            if l is not None:
                self._check_expr(a)
        if len(targs) != 1:
            self._diag("ARITY",
                       f"{name} requires one [Target] type argument", expr)
            for a in nodes:
                self._check_expr(a)
            return UNKNOWN
        target = self._ty_of(targs[0])
        if len(nodes) != 1:
            self._diag("ARITY",
                       f"{name} takes 1 argument, got {len(nodes)}", expr)
            for a in nodes:
                self._check_expr(a)
            return target
        src = self._method_base_ty(self._check_expr(nodes[0]))
        if target.kind not in ("array", "tensor", "bytes"):
            self._diag("TYPE_MISMATCH",
                       f"{name} target must be Array/Tensor/Bytes, got "
                       f"{target}", expr)
            return target
        if src.kind in ("array", "tensor", "bytes", "vec"):
            se, te = self._element_ty(src), self._element_ty(target)
            if not _unifies(se, te):
                self._diag("TYPE_MISMATCH",
                           f"{name} must preserve the element type "
                           f"(NOVA-I012): {se} != {te}", expr)
        if name == "reshape" and src.kind in ("array", "tensor", "bytes"):
            sn, tn = _numel(src.shape), _numel(target.shape)
            if sn is not None and tn is not None:
                if sn != tn:
                    self._diag("TYPE_MISMATCH",
                               f"static reshape numel mismatch {sn} != "
                               f"{tn} (NOVA-I006)", expr)
            elif src.shape and target.shape and src.shape != target.shape:
                self._diag("TYPE_MISMATCH",
                           f"cannot prove reshape numels equal for "
                           f"symbolic shapes {src.shape} -> "
                           f"{target.shape} (NOVA-I007)", expr)
            return target
        return _result(target, UNKNOWN)

    def _builtin_call_ty(self, name, expr, exp):
        """Skeleton stdlib builtin calls reached when no user fn shadows
        the name. Returns None (args unchecked) when not a builtin."""
        pairs = self._arg_pairs(expr.args)
        targs = list(getattr(expr, "type_args", []) or [])

        def elem_of_targs(owner):
            if len(targs) == 1:
                return self._ty_of(targs[0])
            if targs:
                self._diag("TYPE_MISMATCH",
                           f"{owner} takes 1 type argument, got "
                           f"{len(targs)}", expr)
                return self._ty_of(targs[0])
            return UNKNOWN

        def check_capacity(owner):
            for label, node in pairs:
                if label == "capacity":
                    cty = self._check_expr(node, INT)
                    if not _unifies(cty, INT):
                        self._diag("TYPE_MISMATCH",
                                   f"{owner} capacity must be i64, got "
                                   f"{cty}", node)
                    c = _const_int_value(node)
                    if name == "chan" and c is not None and c < 1:
                        self._diag("TYPE_MISMATCH",
                                   f"chan capacity must be > 0, got "
                                   f"literal {c}", node)

        if name == "len":
            if len(pairs) != 1:
                for _l, a in pairs:
                    self._check_expr(a)
                self._diag("ARITY",
                           f"len takes 1 argument, got {len(pairs)}", expr)
                return INT
            aty = self._method_base_ty(self._check_expr(pairs[0][1]))
            if aty.kind not in ("array", "tensor", "vec", "bytes", "str",
                                "unknown", "param"):
                self._diag("TYPE_MISMATCH",
                           f"len of non-sized type {aty}", expr)
            return INT
        if name in ("Vec", "Cell"):
            elem = elem_of_targs(name)
            for label, node in pairs:
                want = INT if label == "capacity" else (
                    elem if name == "Cell" and label is None else None)
                aty = self._check_expr(node, want)
                if label == "capacity" and not _unifies(aty, INT):
                    self._diag("TYPE_MISMATCH",
                               f"{name} capacity must be i64, got {aty}",
                               node)
            self._inferred.add("alloc")
            return Ty("vec", (elem,)) if name == "Vec" else _named("Cell", (elem,))
        if name == "chan":
            elem = elem_of_targs(name)
            check_capacity(name)
            for label, node in pairs:
                if label != "capacity":
                    self._check_expr(node)
            self._inferred.add("alloc")
            return _result(Ty("chan", (elem,)), _named("AllocError"))
        if name == "ExplicitHeap":
            check_capacity(name)
            for label, node in pairs:
                if label != "capacity":
                    self._check_expr(node)
            self._inferred.add("alloc")
            return _result(_named("ExplicitHeap"), _named("AllocError"))
        prim = {"Bool": BOOL, "bool": BOOL, "str": STR, "Str": STR,
                "char": CHAR, "Unit": UNIT}
        prim.update({n: INT for n in _INT_NAMES})
        prim.update({n: FLOAT for n in _FLOAT_NAMES})
        if name in prim:
            if len(pairs) > 1:
                self._diag("ARITY",
                           f"{name}(..) conversion takes at most 1 "
                           f"argument", expr)
            for _l, a in pairs:
                self._check_expr(a)
            return prim[name]
        if name == "clone_handle":
            if len(pairs) != 1:
                for _l, a in pairs:
                    self._check_expr(a)
                self._diag("ARITY",
                           f"clone_handle takes 1 argument, got "
                           f"{len(pairs)}", expr)
                return UNKNOWN
            self._inferred.add("alloc")
            return self._check_expr(pairs[0][1])
        if name == "seal":
            if len(pairs) != 1:
                for _l, a in pairs:
                    self._check_expr(a)
                self._diag("ARITY",
                           f"seal takes 1 argument, got {len(pairs)}", expr)
                return UNKNOWN
            self._inferred.add("alloc")
            aty = self._method_base_ty(self._check_expr(pairs[0][1]))
            if aty.kind == "named" and aty.name == "Sealed":
                return aty
            return _named("Sealed", (aty,))
        if name in ("free", "destroy_heap"):
            if len(pairs) != 1:
                for _l, a in pairs:
                    self._check_expr(a)
                self._diag("ARITY",
                           f"{name} takes 1 argument, got {len(pairs)}", expr)
                return _result(UNIT, _named("AllocError"))
            aty = self._check_expr(pairs[0][1])
            self._inferred.add("alloc")
            if name == "free" and aty.kind == "alloc" \
                    and aty.name in ("ScopeArena", "TaskScope"):
                self._diag("TYPE_MISMATCH",
                           f"individual free of a {aty.name} allocation "
                           f"(arenas are freed wholesale; NOVA-A006)",
                           expr)
            elif aty.kind != "alloc" and not (
                    aty.kind == "named" and aty.name == "ExplicitHeap"):
                self._diag("TYPE_MISMATCH",
                           f"{name} requires an alloc[..] heap handle, "
                           f"got {aty}", expr)
            return _result(UNIT, _named("AllocError"))
        if name == "grow":
            if len(pairs) != 2:
                for _l, a in pairs:
                    self._check_expr(a)
                self._diag("ARITY",
                           f"grow takes 2 arguments, got {len(pairs)}", expr)
                return _result(UNIT, _named("AllocError"))
            aty = self._check_expr(pairs[0][1])
            nty = self._check_expr(pairs[1][1], INT)
            if not _unifies(nty, INT):
                self._diag("TYPE_MISMATCH",
                           f"grow size must be i64, got {nty}", pairs[1][1])
            self._inferred.add("alloc")
            if aty.kind == "named" and aty.name == "Shared":
                self._diag("TYPE_MISMATCH",
                           "grow requires a sole local owner, not a "
                           "Shared handle (quiescence; NOVA-A005)", expr)
            elif aty.kind == "alloc" and aty.name in ("Shared",
                                                      "ExplicitHeap") \
                    and self._spawn_depth > 0:
                self._diag("TYPE_MISMATCH",
                           f"grow of a {aty.name} heap inside a spawned "
                           f"task is not quiescent (NOVA-A005)", expr)
            elif aty.kind not in ("alloc",) and not (
                    aty.kind == "named" and aty.name == "ExplicitHeap"):
                self._diag("TYPE_MISMATCH",
                           f"grow requires a heap handle, got {aty}", expr)
            return _result(UNIT, _named("AllocError"))
        if name in ("par_map", "par_reduce"):
            return self._check_par_call(name, expr, pairs)
        if name in ("reshape", "reshape_checked"):
            return self._check_reshape_call(name, expr, pairs)
        return None

    def _check_call(self, expr: A.Call, expected=None) -> Ty:
        callee = expr.callee
        exp = self._deref_ty(expected) if expected is not None else None
        # m(...) style method calls: h.join(), x.recv(), p.area(), c.get()
        if isinstance(callee, A.Field):
            base_ty = self._check_expr(callee.base)
            head_ty = self._deref_ty(base_ty)
            found = self.methods.get((self._head_key(head_ty), callee.name))
            if found is not None:
                impl, _mdecl, sig = found
                env: dict = {}
                _capture_ty(impl.self_template, head_ty, env)
                # expected arg types first (ctor inference in arguments),
                # with Self/impl params already substituted from the base
                exp_params = [_subst_ty(pty, env) for _n, _m, pty in sig.params]
                arg_tys = [self._check_expr(a, exp_params[i] if i < len(exp_params) else None)
                           for i, (_l, a) in enumerate(self._arg_pairs(expr.args))]
                return self._finish_call(sig, callee.name, arg_tys, expr, env, dict(env))
            builtin_ty = self._builtin_method_ty(
                self._method_base_ty(base_ty), callee.name, expr, callee)
            if builtin_ty is not None:
                return builtin_ty
            arg_tys = [self._check_expr(a) for _l, a in self._arg_pairs(expr.args)]
            if callee.name == "join":
                self._inferred |= JOIN_EFFECTS
                if head_ty.kind == "handle":
                    return head_ty.args[0]
                return UNKNOWN
            if callee.name in INHERENT_EFFECTS:
                self._inferred |= INHERENT_EFFECTS[callee.name]
                return UNKNOWN
            self._diag("UNKNOWN_NAME",
                       f"no method {callee.name!r} on {head_ty} in this subset", callee)
            return UNKNOWN
        if not isinstance(callee, A.Var):
            self._check_expr(callee)
            for _l, a in self._arg_pairs(expr.args):
                self._check_expr(a)
            self._diag("TYPE_MISMATCH", "only named functions can be called in this subset", expr)
            return UNKNOWN
        name = callee.name
        pairs = self._arg_pairs(expr.args)
        if name in ("Ok", "Err", "Some"):
            if len(pairs) != 1:
                for _l, a in pairs:
                    self._check_expr(a)
                self._diag("ARITY", f"{name} takes 1 argument, got {len(pairs)}", expr)
                return _result(UNKNOWN, UNKNOWN) if name != "Some" else _option(UNKNOWN)
            want = None
            if exp is not None:
                if name == "Ok" and exp.kind == "result":
                    want = exp.args[0]
                elif name == "Err" and exp.kind == "result":
                    want = exp.args[1]
                elif name == "Some" and exp.kind == "option":
                    want = exp.args[0]
            aty = self._check_expr(pairs[0][1], want)
            if name == "Ok":
                return _result(aty, exp.args[1] if exp is not None and exp.kind == "result"
                               else UNKNOWN)
            if name == "Err":
                return _result(exp.args[0] if exp is not None and exp.kind == "result"
                               else UNKNOWN, aty)
            return _option(aty)
        # A local/param binding shadows any fn of the same name: calling it
        # is calling a value, not the fn, so it must not charge the fn's
        # declared effects (name resolution precedes signature lookup).
        if self._lookup(name) is not None:
            self._diag("TYPE_MISMATCH", f"{name!r} is a value, not a function (subset)", expr)
            return UNKNOWN
        if name not in self.sigs:
            if name in INHERENT_EFFECTS:
                # still need arg types checked (inner diagnostics/effects)
                arg_tys = [self._check_expr(a) for _l, a in pairs]
                self._inferred |= INHERENT_EFFECTS[name]
                if name == "print":
                    # print requires Display (spec/text.md TX-DISP);
                    # Bytes/[u8] do not implement it. A StrLit argument
                    # was already hole-checked by _check_expr above, so
                    # only a direct Bytes value is diagnosed here.
                    for (_label, anode), aty in zip(pairs, arg_tys):
                        if self._is_bytes_ty(aty):
                            self._diag_no_display(anode, "printing")
                return UNKNOWN if name in ("recv", "send") else UNIT
            builtin_ty = self._builtin_call_ty(name, expr, exp)
            if builtin_ty is not None:
                return builtin_ty
            self._diag("UNKNOWN_NAME", f"call to unbound function {name!r}", callee)
            return UNKNOWN
        sig = self.sigs[name]
        exp_params = [pty for _n, _m, pty in sig.params]
        if any(label is not None for label, _a in pairs):
            arg_tys = self._check_labelled_args(sig, name, pairs, expr)
        else:
            arg_tys = [self._check_expr(a, exp_params[i] if i < len(exp_params) else None)
                       for i, (_l, a) in enumerate(pairs)]
        env: dict = {}
        ret = self._finish_call(sig, name, arg_tys, expr, env, {})
        if exp is not None and _unifies(ret, exp) and ret.kind == "unknown":
            return exp
        return ret

    def _check_labelled_args(self, sig, display, pairs, expr):
        """Map labelled args onto parameters by name (`f(b: 2, a: 1)`);
        positional args fill the next unfilled parameter. Returns arg
        types in parameter order (missing params shorten the list, which
        _finish_call reports as ARITY)."""
        names = [p[0] for p in sig.params]
        filled: dict = {}
        extra_tys = []
        nxt = 0
        for label, node in pairs:
            if label is not None:
                if label not in names:
                    self._diag("UNKNOWN_NAME",
                               f"{display} has no parameter labelled "
                               f"{label!r}", node)
                    extra_tys.append(self._check_expr(node))
                    continue
                idx = names.index(label)
                if idx in filled:
                    self._diag("ARITY",
                               f"parameter {label!r} of {display} filled "
                               f"twice", node)
                    self._check_expr(node, sig.params[idx][2])
                    continue
            else:
                while nxt < len(names) and nxt in filled:
                    nxt += 1
                if nxt >= len(names):
                    extra_tys.append(self._check_expr(node))
                    continue
                idx = nxt
            filled[idx] = self._check_expr(node, sig.params[idx][2])
        return [filled[i] for i in sorted(filled)] + extra_tys

    def _check_try(self, expr: A.Try, expected=None) -> Ty:
        ty = self._check_expr(expr.expr)
        if ty.kind != "result":
            if ty.kind != "unknown":
                self._diag("TRY_NOT_RESULT", f"`?` on non-Result type {ty}", expr)
            return UNKNOWN
        if self._ret_ty.kind != "result":
            self._diag("TRY_NOT_RESULT_FN",
                       f"`?` in fn {self._fn_name!r} returning {self._ret_ty}: "
                       f"enclosing fn must return Result<_, E>", expr)
            return ty.args[0]
        if not _unifies(ty.args[1], self._ret_ty.args[1]):
            self._diag("TRY_ERROR_MISMATCH",
                       f"`?` error type {ty.args[1]} != fn error type "
                       f"{self._ret_ty.args[1]} (direct From only; skeleton: must match)", expr)
        # The Ok type is the unwrapped value; it need not equal the fn's
        # own Ok type (e.g. `let buf = alloc[D] Vec(..)?;` mid-function).
        return ty.args[0]

    def _check_if(self, expr: A.If, expected=None) -> Ty:
        self._check_cond(expr.cond, "if condition")
        then_ty = self._check_block(expr.then_body, expected)
        if expr.else_body is None:
            return UNIT
        if isinstance(expr.else_body, A.If):
            else_ty = self._check_if(expr.else_body, expected)
        else:
            else_ty = self._check_block(expr.else_body, expected)
        if not _unifies(then_ty, else_ty):
            self._diag("TYPE_MISMATCH",
                       f"if branches disagree: {then_ty} vs {else_ty}", expr)
            return then_ty
        return then_ty

    # -- match (GRAMMAR.md §5.1) --
    # Normalized patterns are tuples: ("wild",) | ("lit", kind, value) |
    # ("ctor", name, (sub, ...)). Bool literals normalize to ctors
    # "true"/"false"; tuples to the single ctor "tuple".
    def _bind_subs_unknown(self, pat, out):
        if isinstance(pat, A.CtorPat):
            for s in (pat.args or []):
                self._bind_pattern(s, UNKNOWN, out)
            for _n, s in (pat.fields or []):
                self._bind_pattern(s, UNKNOWN, out)
        elif isinstance(pat, A.StructPat):
            for _n, s in pat.fields:
                self._bind_pattern(s, UNKNOWN, out)
        elif isinstance(pat, A.TuplePat):
            for s in pat.elems:
                self._bind_pattern(s, UNKNOWN, out)

    def _bind_struct_fields(self, fields, declared, rest, owner_desc, out):
        """Bind struct-pattern fields against declared [(name, Ty)] pairs.
        Returns normalized subpatterns in declaration order."""
        declared_map = dict(declared)
        seen, bound = set(), {}
        for fname, fpat in fields:
            if fname in seen:
                self._diag("DUPLICATE_FIELD",
                           f"field {fname!r} matched twice in {owner_desc}", fpat)
                self._bind_pattern(fpat, declared_map.get(fname, UNKNOWN), out)
                continue
            seen.add(fname)
            if fname not in declared_map:
                self._diag("UNKNOWN_FIELD",
                           f"{owner_desc} has no field {fname!r}", fpat)
                self._bind_pattern(fpat, UNKNOWN, out)
                continue
            bound[fname] = self._bind_pattern(fpat, declared_map[fname], out)
        subs = []
        for fname, _fty in declared:
            if fname not in seen:
                if not rest:
                    self._diag("MISSING_FIELD",
                               f"pattern for {owner_desc} is missing field {fname!r} "
                               f"(add it or use `..`)", fields[0][1] if fields else None)
                subs.append(("wild",))
            else:
                subs.append(bound.get(fname, ("wild",)))
        return tuple(subs)

    def _bind_pattern(self, pat, ty: Ty, out: dict):
        """Bind pattern variables into `out` (name -> Ty) against `ty`;
        returns the normalized pattern for coverage analysis."""
        if isinstance(pat, A.ModePat):
            # subset: `&` matching dereferences; `inout`/`move` modes are
            # parsed but not semantically distinguished (see README).
            inner_ty = self._deref_ty(ty) if pat.mode == "&" else ty
            return self._bind_pattern(pat.inner, inner_ty, out)
        if isinstance(pat, A.AtPat):
            out[pat.name] = ty
            return self._bind_pattern(pat.inner, self._deref_ty(ty), out)
        if isinstance(pat, A.WildcardPat):
            return ("wild",)
        if isinstance(pat, A.BindingPat):
            out[pat.name] = ty
            return ("wild",)
        if isinstance(pat, A.LiteralPat):
            inner = self._deref_ty(ty)
            want = {"int": INT, "str": STR, "char": CHAR, "bool": BOOL}.get(pat.kind, UNKNOWN)
            if inner.kind not in ("unknown", "param") and not _unifies(inner, want):
                self._diag("TYPE_MISMATCH",
                           f"literal pattern of type {want} against scrutinee "
                           f"type {inner}", pat)
            if pat.kind == "bool":
                return ("ctor", "true" if pat.value else "false", ())
            return ("lit", pat.kind, pat.value)
        if isinstance(pat, A.TuplePat):
            inner = self._deref_ty(ty)
            if inner.kind == "unit":
                elem_tys = ()
            elif inner.kind == "tuple":
                elem_tys = inner.args
            elif inner.kind in ("unknown", "param"):
                elem_tys = tuple(UNKNOWN for _ in pat.elems)
            else:
                self._diag("TYPE_MISMATCH",
                           f"tuple pattern against non-tuple type {inner}", pat)
                elem_tys = tuple(UNKNOWN for _ in pat.elems)
            if inner.kind in ("unit", "tuple") and len(pat.elems) != len(elem_tys):
                self._diag("ARITY",
                           f"tuple pattern has {len(pat.elems)} element(s), "
                           f"type {inner} has {len(elem_tys)}", pat)
            subs = tuple(
                self._bind_pattern(p, elem_tys[i] if i < len(elem_tys) else UNKNOWN, out)
                for i, p in enumerate(pat.elems))
            subs = subs[:len(elem_tys)] + (("wild",),) * max(0, len(elem_tys) - len(subs))
            return ("ctor", "tuple", subs)
        if isinstance(pat, A.StructPat):
            inner = self._deref_ty(ty)
            if inner.kind == "named" and inner.name in self.structs:
                env = self._struct_env(inner.name, inner)
                declared = [(n, _subst_ty(t, env, unknown_unbound=True))
                            for n, t in self.structs[inner.name][1]]
                subs = self._bind_struct_fields(
                    pat.fields, declared, pat.rest, f"struct {inner.name!r}", out)
                return ("ctor", inner.name, subs)
            if inner.kind in ("unknown", "param"):
                for _n, s in pat.fields:
                    self._bind_pattern(s, UNKNOWN, out)
                return ("wild",)
            self._diag("TYPE_MISMATCH",
                       f"struct pattern `{pat.name}` against non-struct type {inner}", pat)
            self._bind_subs_unknown(pat, out)
            return ("wild",)
        if isinstance(pat, A.CtorPat):
            inner = self._deref_ty(ty)
            catalog = None  # (payload_kind, payload_tys, payload_fields)
            if inner.kind == "named" and inner.name in self.enums:
                env = self._enum_env(inner.name, inner)
                for v in self.enums[inner.name][1]:
                    if v.name == pat.name:
                        if v.payload_kind == "struct":
                            catalog = ("struct", (), tuple(
                                (n, _subst_ty(t, env, unknown_unbound=True))
                                for n, t in v.payload_fields))
                        elif v.payload_kind == "tuple":
                            catalog = ("tuple", tuple(
                                _subst_ty(t, env, unknown_unbound=True)
                                for t in v.payload_tys), ())
                        else:
                            catalog = ("unit", (), ())
                        break
                if catalog is None:
                    self._diag("UNKNOWN_VARIANT",
                               f"enum {inner.name!r} has no variant {pat.name!r}", pat)
                    self._bind_subs_unknown(pat, out)
                    return ("wild",)
            elif inner.kind == "result" and pat.name in ("Ok", "Err"):
                catalog = ("tuple", (inner.args[0 if pat.name == "Ok" else 1],), ())
            elif inner.kind == "option" and pat.name in ("Some", "None"):
                catalog = ("tuple", (inner.args[0],), ()) if pat.name == "Some" \
                    else ("unit", (), ())
            elif inner.kind in ("unknown", "param"):
                self._bind_subs_unknown(pat, out)
                return ("wild",)
            else:
                self._diag("UNKNOWN_VARIANT",
                           f"constructor {pat.name!r} does not apply to scrutinee "
                           f"type {inner}", pat)
                self._bind_subs_unknown(pat, out)
                return ("wild",)
            payload_kind, payload_tys, payload_fields = catalog
            if payload_kind == "unit":
                if pat.args:
                    self._diag("ARITY",
                               f"variant {pat.name!r} takes no payload, pattern "
                               f"binds {len(pat.args)}", pat)
                    for s in pat.args:
                        self._bind_pattern(s, UNKNOWN, out)
                if pat.fields is not None:
                    self._diag("TYPE_MISMATCH",
                               f"variant {pat.name!r} is not a struct variant", pat)
                    for _n, s in pat.fields:
                        self._bind_pattern(s, UNKNOWN, out)
                return ("ctor", pat.name, ())
            if payload_kind == "struct":
                if pat.fields is None:
                    self._diag("TYPE_MISMATCH",
                               f"variant {pat.name!r} is a struct variant; "
                               f"match it with `.{{pat.name}} {{ ... }}`", pat)
                    self._bind_subs_unknown(pat, out)
                    return ("ctor", pat.name, (("wild",),) * len(payload_fields))
                subs = self._bind_struct_fields(
                    pat.fields, list(payload_fields), getattr(pat, "rest", False),
                    f"variant {pat.name!r}", out)
                return ("ctor", pat.name, subs)
            # tuple payload
            if pat.fields is not None:
                self._diag("TYPE_MISMATCH",
                           f"variant {pat.name!r} takes `( )` payload patterns, "
                           f"not `{{ }}`", pat)
                for _n, s in pat.fields:
                    self._bind_pattern(s, UNKNOWN, out)
                return ("ctor", pat.name, (("wild",),) * len(payload_tys))
            args = pat.args
            if args is None:
                self._diag("ARITY",
                           f"variant {pat.name!r} needs a `( )` payload pattern", pat)
                return ("ctor", pat.name, (("wild",),) * len(payload_tys))
            if len(args) != len(payload_tys):
                self._diag("ARITY",
                           f"variant {pat.name!r} pattern binds {len(args)} payload "
                           f"value(s), variant takes {len(payload_tys)}", pat)
            subs = tuple(
                self._bind_pattern(s, payload_tys[i] if i < len(payload_tys) else UNKNOWN, out)
                for i, s in enumerate(args))
            subs = subs[:len(payload_tys)] + (("wild",),) * max(0, len(payload_tys) - len(subs))
            return ("ctor", pat.name, subs)
        self._diag("TYPE_MISMATCH", f"unsupported pattern {type(pat).__name__}", pat)
        return ("wild",)

    # -- pattern-matrix coverage (Maranget-style specialization/default) --
    # Signature entries: (ctor name, payload tys, fmt, labels|None, dotted)
    def _signature(self, ty: Ty):
        ty = self._deref_ty(ty)
        if ty.kind == "named" and ty.name in self.enums:
            env = self._enum_env(ty.name, ty)
            out = []
            for v in self.enums[ty.name][1]:
                if v.payload_kind == "struct":
                    ptys = tuple(_subst_ty(t, env, unknown_unbound=True)
                                 for _n, t in v.payload_fields)
                    labels = tuple(n for n, _t in v.payload_fields)
                    out.append((v.name, ptys, "struct", labels, True))
                elif v.payload_kind == "tuple":
                    ptys = tuple(_subst_ty(t, env, unknown_unbound=True)
                                 for t in v.payload_tys)
                    out.append((v.name, ptys, "tuple", None, True))
                else:
                    out.append((v.name, (), "unit", None, True))
            return out
        if ty.kind == "named" and ty.name in self.structs:
            env = self._struct_env(ty.name, ty)
            ptys = tuple(_subst_ty(t, env, unknown_unbound=True)
                         for _n, t in self.structs[ty.name][1])
            labels = tuple(n for n, _t in self.structs[ty.name][1])
            return [(ty.name, ptys, "struct", labels, False)]
        if ty.kind == "result":
            return [("Ok", (ty.args[0],), "tuple", None, True),
                    ("Err", (ty.args[1],), "tuple", None, True)]
        if ty.kind == "option":
            return [("Some", (ty.args[0],), "tuple", None, True),
                    ("None", (), "unit", None, True)]
        if ty.kind == "bool":
            return [("true", (), "bool", None, False),
                    ("false", (), "bool", None, False)]
        if ty.kind == "tuple":
            return [("tuple", tuple(ty.args), "tuplefmt", None, False)]
        if ty.kind == "unit":
            return [("unit", (), "unitfmt", None, False)]
        return None  # infinite/opaque type (int, str, ...): literals only

    def _specialize(self, rows, ctor_name, arity):
        out = []
        for row in rows:
            first = row[0]
            if first[0] == "wild":
                out.append((("wild",),) * arity + row[1:])
            elif first[0] == "ctor" and first[1] == ctor_name:
                subs = tuple(first[2][:arity]) \
                    + (("wild",),) * max(0, arity - len(first[2]))
                out.append(subs + row[1:])
        return out

    @staticmethod
    def _default_matrix(rows):
        return [row[1:] for row in rows if row[0][0] == "wild"]

    @staticmethod
    def _format_witness(name, fmt, labels, dotted, wits):
        dot = "." if dotted else ""
        if fmt == "bool":
            return name
        if fmt == "unit":
            return f"{dot}{name}"
        if fmt == "tuplefmt":
            return "(" + ", ".join(wits) + ")"
        if fmt == "unitfmt":
            return "()"
        if fmt == "struct":
            if labels and any(w != "_" for w in wits):
                inner = ", ".join(f"{lab}: {w}" for lab, w in zip(labels, wits))
                return f"{dot}{name} {{ {inner} }}"
            return f"{dot}{name} {{ .. }}"
        return f"{dot}{name}({', '.join(wits)})"

    def _any_witness(self, ty) -> str:
        """A concrete value pattern for `ty` (first constructor, `_` payloads)."""
        sig = self._signature(ty)
        if not sig:
            return "_"
        name, ptys, fmt, labels, dotted = sig[0]
        return self._format_witness(name, fmt, labels, dotted, ["_"] * len(ptys))

    def _find_witness(self, tys, rows):
        """One uncovered witness vector (pattern strings) or None."""
        tys = list(tys)
        if not tys:
            return [] if not rows else None
        if not rows:
            return [self._any_witness(tys[0])] + ["_"] * (len(tys) - 1)
        sig = self._signature(tys[0])
        if sig is not None:
            present = {row[0][1] for row in rows if row[0][0] == "ctor"}
            if all(name in present for name, _p, _f, _l, _d in sig):
                for name, ptys, fmt, labels, dotted in sig:
                    sub = self._specialize(rows, name, len(ptys))
                    w = self._find_witness(list(ptys) + tys[1:], sub)
                    if w is not None:
                        head = self._format_witness(
                            name, fmt, labels, dotted, w[:len(ptys)])
                        return [head] + w[len(ptys):]
                return None
            rest = self._find_witness(tys[1:], self._default_matrix(rows))
            if rest is not None:
                # name a concrete missing constructor when there is one
                for name, ptys, fmt, labels, dotted in sig:
                    if name not in present:
                        head = self._format_witness(
                            name, fmt, labels, dotted, ["_"] * len(ptys))
                        return [head] + rest
                return ["_"] + rest
            return None
        rest = self._find_witness(tys[1:], self._default_matrix(rows))
        return ["_"] + rest if rest is not None else None

    def _is_useful(self, tys, rows, query) -> bool:
        tys = list(tys)
        if not tys:
            return not rows
        q = query[0]
        if q[0] == "ctor":
            sig = self._signature(tys[0]) or []
            ptys = ()
            for name, p, _f, _l, _d in sig:
                if name == q[1]:
                    ptys = p
                    break
            subs = tuple(q[2][:len(ptys)]) \
                + (("wild",),) * max(0, len(ptys) - len(q[2]))
            return self._is_useful(list(ptys) + tys[1:],
                                   self._specialize(rows, q[1], len(ptys)),
                                   subs + tuple(query[1:]))
        if q[0] == "lit":
            spec = [row[1:] for row in rows
                    if row[0][0] == "wild" or row[0] == q]
            return self._is_useful(tys[1:], spec, tuple(query[1:]))
        sig = self._signature(tys[0])
        if sig is None:
            return self._is_useful(tys[1:], self._default_matrix(rows),
                                   tuple(query[1:]))
        present = {row[0][1] for row in rows if row[0][0] == "ctor"}
        if all(name in present for name, _p, _f, _l, _d in sig):
            return any(
                self._is_useful(list(ptys) + tys[1:],
                                self._specialize(rows, name, len(ptys)),
                                (("wild",),) * len(ptys) + tuple(query[1:]))
                for name, ptys, _f, _l, _d in sig)
        return self._is_useful(tys[1:], self._default_matrix(rows),
                               tuple(query[1:]))

    def _check_match(self, expr: A.MatchExpr, expected=None) -> Ty:
        scrut_ty = self._check_expr(expr.scrutinee)
        check_coverage = scrut_ty.kind not in ("unknown", "param")
        prev_rows: list = []
        result_ty = None
        for arm in expr.arms:
            pats = arm.patterns if arm.patterns else [A.WildcardPat(arm.line, arm.col)]
            alt_rows, merged = [], None
            for pat in pats:
                bindings: dict = {}
                np = self._bind_pattern(pat, scrut_ty, bindings)
                alt_rows.append((np,))
                if merged is None:
                    merged = bindings
                else:
                    if set(bindings) != set(merged):
                        self._diag("PATTERN_BINDING_MISMATCH",
                                   "alternatives of one arm must bind the same "
                                   "variables", pat)
                    else:
                        for bname, bty in bindings.items():
                            if not _unifies(bty, merged[bname]):
                                self._diag("PATTERN_BINDING_MISMATCH",
                                           f"alternative binds {bname!r} with type "
                                           f"{bty}, other alternatives use {merged[bname]}",
                                           pat)
            self.scopes.append({n: _Binding(t, False)
                                for n, t in (merged or {}).items()})
            try:
                if arm.guard is not None:
                    gty = self._check_expr(arm.guard)
                    if not _unifies(gty, BOOL):
                        self._diag("GUARD_NOT_BOOL",
                                   f"match guard must be Bool, got {gty} "
                                   f"(only `when` guards, Bool-typed; NOVA-TYPE012)",
                                   arm.guard)
                if isinstance(arm.result, A.FailArm):
                    self._check_fail(arm.result.value, arm.result)
                    arm_ty = None  # diverges: contributes no value type
                elif isinstance(arm.result, A.BlockStmt):
                    arm_ty = self._check_block(arm.result, expected)
                else:
                    arm_ty = self._check_expr(arm.result, expected)
            finally:
                self.scopes.pop()
            if arm_ty is not None:
                if result_ty is None:
                    result_ty = arm_ty
                elif not _unifies(arm_ty, result_ty):
                    self._diag("TYPE_MISMATCH",
                               f"match arms disagree: {arm_ty} vs {result_ty}", arm)
            if check_coverage and not any(
                    self._is_useful((scrut_ty,), prev_rows, row) for row in alt_rows):
                self._diag("REDUNDANT_MATCH_ARM",
                           "match arm is redundant: every value it matches is "
                           "already covered by earlier unguarded arms "
                           "(NOVA-TYPE011)", arm)
            if arm.guard is None:
                # guarded arms never count toward coverage/exhaustiveness
                prev_rows.extend(alt_rows)
        if check_coverage:
            witness = self._find_witness((scrut_ty,), prev_rows)
            if witness is not None:
                self._diag("NON_EXHAUSTIVE_MATCH",
                           f"non-exhaustive match on {scrut_ty}: missing witness "
                           f"`{witness[0]}` (exhaustiveness witness error; "
                           f"GRAMMAR.md §5.1, NOVA-TYPE011)", expr)
        return result_ty if result_ty is not None else UNKNOWN


def check_program(decls) -> list[Diagnostic]:
    """Check parsed FnDecls. Returns [] when the program is valid."""
    return Checker().check_program(decls)

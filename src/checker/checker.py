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
    # |ref|named|param|array|tensor|bytes|vec|dyn|reflect|closure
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
        if self.kind == "dyn":
            if self.args:
                return f"dyn {self.name}<{', '.join(str(a) for a in self.args)}>"
            return f"dyn {self.name}"
        if self.kind == "reflect":
            return f"reflect<{self.args[0]}>" if self.args else "reflect"
        if self.kind == "closure":
            params = ", ".join(str(a) for a in self.args[:-1])
            return f"fn({params}) -> {self.args[-1]}" if self.args else "closure"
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


def _succ_shape(shape):
    """`Succ(..)` applied to a leading shape entry (cons): closed ints
    increment, binder strings wrap as `Succ(N)`, nested wraps nest."""
    if not shape:
        return ()
    head, rest = shape[0], shape[1:]
    if isinstance(head, int):
        return (head + 1,) + rest
    return (f"Succ({head})",) + rest


def _pred_shape(shape):
    """Predecessor of a leading shape entry (tail): closed ints
    decrement, `Succ(X)` unwraps to X, a bare binder becomes symbolic."""
    if not shape:
        return ()
    head, rest = shape[0], shape[1:]
    if isinstance(head, int):
        return (head - 1,) + rest
    if isinstance(head, str) and head.startswith("Succ(") \
            and head.endswith(")"):
        return (head[5:-1],) + rest
    return ("?",) + rest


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
    if a.kind == "dyn" and a.name != b.name:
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


def _contains_named(ty: Ty, name: str) -> bool:
    return (ty.kind in ("named", "dyn") and ty.name == name) \
        or any(_contains_named(a, name) for a in ty.args)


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
    if pattern.kind in ("named", "dyn") and pattern.name != concrete.name:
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
    const_str: object = None        # decoded text when bound to a StrLit
                                    # (const slice-boundary checks)


@dataclass
class _Sig:
    params: list = field(default_factory=list)    # list[(name, mutable, Ty)]
    ret: Ty = UNIT
    effects: frozenset = frozenset()
    has_effect_set: bool = True     # False == no `!{...}` written: unchecked
    generics: tuple = ()            # generic param names (for turbofish calls)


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
        self._scope_depth = 0       # enclosing `scope {}` count (actor/timer rules)
        self._consumed: set = set()  # Timer/Watchdog handles consumed (disarm/wait)
        self.aliases: dict = {}     # type alias name -> (generics tuple, Ty template)
        self._comptime_ctx = False  # inside a `comptime fn` body (DY-REFL)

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
        if isinstance(node, A.SuccTypeArg):
            inner = self._const_term(node.inner, want_name)
            if isinstance(inner, int):
                return inner + 1
            return f"Succ({inner})"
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

    def _dyn_ty_of(self, texpr: A.DynType, genv) -> Ty:
        """`dyn Trait` conversion (DY-DYN): exactly one fully-applied
        trait; multi-trait/bare forms are E-DYN004 and a dyn-ineligible
        trait (associated type, generic method, by-value Self) E-DYN005."""
        if texpr.trait_ref is None or texpr.extra_traits:
            self._diag("E-DYN004",
                       "malformed `dyn` type: exactly one trait is required "
                       "(no bare `dyn`, no `dyn A + B`; E-DYN004)", texpr)
            if texpr.trait_ref is None:
                return Ty("dyn", (), name="")
        ref = texpr.trait_ref
        trait_name = ref.name if isinstance(ref, A.PathType) else None
        if trait_name is None:
            self._diag("E-DYN004", "malformed `dyn` type (E-DYN004)", texpr)
            return Ty("dyn", (), name="")
        tinfo = self.traits.get(trait_name)
        if tinfo is None:
            self._diag("UNKNOWN_TRAIT",
                       f"unknown trait {trait_name!r} in `dyn` type", texpr)
            return Ty("dyn", (), name=trait_name)
        arg_nodes = list(getattr(ref, "args", []) or [])
        if tinfo.generics and len(arg_nodes) != len(tinfo.generics):
            self._diag("E-DYN004",
                       f"`dyn {trait_name}` must be fully applied "
                       f"({len(tinfo.generics)} trait argument(s)); E-DYN004",
                       texpr)
        if tinfo.assoc_names:
            self._diag("E-DYN005",
                       f"trait {trait_name!r} is not dyn-eligible: it "
                       f"declares associated type(s) {list(tinfo.assoc_names)} "
                       f"(E-DYN005)", texpr)
        else:
            for mname, (mdecl, _msig) in tinfo.methods.items():
                def _is_self(texpr2):
                    return isinstance(texpr2, A.PathType) \
                        and texpr2.name == "Self"
                bad = None
                if mdecl.generics:
                    bad = "a generic method"
                elif mdecl.has_receiver and not mdecl.receiver_ref:
                    bad = "a by-value `self` receiver"
                elif _is_self(mdecl.ret) or any(
                        _is_self(p.ty) for p in mdecl.params):
                    bad = "a by-value `Self` parameter/return"
                if bad:
                    self._diag("E-DYN005",
                               f"trait {trait_name!r} is not dyn-eligible: "
                               f"method {mname!r} has {bad} (E-DYN005)", texpr)
                    break
        return Ty("dyn", tuple(self._ty_of(a, genv) for a in arg_nodes),
                  name=trait_name)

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
        if isinstance(texpr, A.DynType):
            return self._dyn_ty_of(texpr, genv)
        if isinstance(texpr, A.SuccTypeArg):
            return UNKNOWN  # const index term: only meaningful inside a shape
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
            if name == "TypeId":
                if arg_nodes:
                    self._diag("E-DYN012",
                               "`TypeId` is not generic (write "
                               "`type_id<T>()`; E-DYN012)", texpr)
                return _named("TypeId")
            if name in self.aliases:
                generics, target = self.aliases[name]
                if len(arg_nodes) != len(generics):
                    self._diag("TYPE_MISMATCH",
                               f"type alias {name!r} takes {len(generics)} "
                               f"type argument(s), got {len(arg_nodes)}", texpr)
                    args = tuple(self._ty_of(a, genv) for a in arg_nodes)
                    env = dict(zip(generics, args))
                    return _subst_ty(target, env, unknown_unbound=True)
                env = dict(zip(generics,
                               (self._ty_of(a, genv) for a in arg_nodes)))
                return _subst_ty(target, env, unknown_unbound=True)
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
            # `List<T>` is the vec spelling of the parallel fixtures.
            if name == "List" and len(arg_nodes) == 1:
                return Ty("vec", (self._ty_of(arg_nodes[0], genv),))
            # stdlib actor ref `ActorRef<M, R, E>` (spec/actors.md §2).
            if name == "ActorRef":
                if len(arg_nodes) != 3:
                    self._diag("TYPE_MISMATCH",
                               f"ActorRef takes 3 type arguments "
                               f"(message, reply, error), got {len(arg_nodes)}",
                               texpr)
                    args = tuple(self._ty_of(a, genv) for a in arg_nodes)
                    return _named(name, (args + (UNKNOWN,) * 3)[:3])
                return _named(name, tuple(self._ty_of(a, genv)
                                          for a in arg_nodes))
            if name in self._BUILTIN_GENERIC1_TYPES:
                if len(arg_nodes) != 1:
                    self._diag("TYPE_MISMATCH",
                               f"{name} takes 1 type argument, "
                               f"got {len(arg_nodes)}", texpr)
                    inner = self._ty_of(arg_nodes[0], genv) \
                        if arg_nodes else UNKNOWN
                    return _named(name, (inner,))
                return _named(name, (self._ty_of(arg_nodes[0], genv),))
            if name in self._BUILTIN_NAMED_TYPES:
                if arg_nodes:
                    self._diag("TYPE_MISMATCH",
                               f"type {name!r} takes no type arguments", texpr)
                return _named(name)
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
                    getattr(decl, "has_effect_set", True),
                    tuple(getattr(decl, "generics", []) or ()))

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
        if ty.kind == "dyn":
            return f"dyn {ty.name}"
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
         "Vec", "List", "Cell", "Bytes", "Array", "Tensor", "AllocError",
         "ExplicitHeap", "Shared", "Sealed", "SendOwner", "Bool", "bool",
         "str", "Str", "String", "char", "Unit",
         # std.time vocabulary (spec/timers.md §1/§3-§7)
         "Duration", "Instant", "Deadline", "Timer", "TimerError",
         "TimeError", "CancelError", "TimeoutError", "RetryError",
         "RetryBudget", "Backoff", "OverrunPolicy", "PeriodicError",
         "Tick", "Watchdog", "WatchdogError", "WatchdogSlot",
         # timer-fixture error vocabularies (qualified-ctor spellings)
         "AttemptsErr", "UnitErr",
         # stdlib actor vocabulary (spec/actors.md §2)
         "ActorRef", "SpawnError", "PostError", "SendError", "AskError",
         "Utf8Error"} | _INT_NAMES | _FLOAT_NAMES)

    # No-argument builtin named types (std.time / actor error enums whose
    # variants are registered synthetically in _register_builtin_enums).
    _BUILTIN_NAMED_TYPES = frozenset({
        "Duration", "Instant", "Deadline", "Timer", "TimerError",
        "TimeError", "CancelError", "RetryBudget", "Watchdog",
        "WatchdogError", "WatchdogSlot", "AttemptsErr", "UnitErr",
        "SpawnError", "PostError", "SendError", "Utf8Error", "Tick",
        "Backoff", "OverrunPolicy"})
    # One-argument builtin named types: `Name<E>`.
    _BUILTIN_GENERIC1_TYPES = frozenset({
        "TimeoutError", "RetryError", "PeriodicError", "AskError"})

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
        # Type aliases (DY-ID): shells above already know struct/enum names,
        # so alias targets convert against them by name.
        for d in decls:
            if not isinstance(d, A.TypeAliasDecl):
                continue
            if d.name in _REDECLARED_BUILTIN_TYPES:
                self._diag("E-DYN002",
                           f"builtin type name {d.name!r} may not be "
                           f"redeclared (E-DYN002 / DY-BAN)", d)
                continue
            if d.name in self.structs or d.name in self.enums \
                    or d.name in self.traits or d.name in self.aliases \
                    or d.name in self._BUILTIN_TYPE_NAMES:
                self._diag("DUPLICATE_DECL",
                           f"type alias {d.name!r} conflicts with an "
                           f"existing declaration", d)
                continue
            genv = self._param_env(d.generics)
            self.aliases[d.name] = (tuple(d.generics),
                                    self._ty_of(d.target, genv))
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

    def _register_builtin_enums(self):
        """Synthetic stdlib enums (actors.md §2 error types, timers.md
        §1/§3-§6 vocabularies, text Utf8Error) so `.Ctor` construction
        and match coverage resolve against them. User declarations of
        these names were already diagnosed in _register_types; a name
        the user somehow registered is never overwritten. The `Tick`
        struct (timers.md §6) is registered the same way."""
        duration = _named("Duration")
        E = _param("E")
        U = lambda name: _VariantInfo(name, "unit", (), ())
        T = lambda name, tys: _VariantInfo(name, "tuple", tuple(tys), ())
        enums = {
            "SpawnError": ((), [U("Unavailable")]),
            "PostError": ((), [U("MailboxFull"), U("Stopped")]),
            "SendError": ((), [U("Stopped")]),
            "AskError": (("E",), [U("Stopped"), T("Failed", (E,)), U("NoReply")]),
            "TimeError": ((), [U("Overflow")]),
            "TimerError": ((), [U("Capacity"), U("StaleGeneration"),
                                U("InvalidDuration")]),
            "CancelError": ((), [U("Cancelled"), U("DeadlineExceeded"),
                                 U("WatchdogExpired")]),
            "TimeoutError": (("E",), [U("Overflow"), U("DeadlineExceeded"),
                                      U("Cancelled"), T("Failed", (E,))]),
            "RetryError": (("E",), [T("Failed", (E,)), U("DeadlineExceeded"),
                                    U("Cancelled"), U("InvalidBudget"),
                                    U("Overflow")]),
            "PeriodicError": (("E",), [U("InvalidPeriod"), U("Overflow"),
                                       T("Overrun", (INT, INT)),
                                       T("Body", (E,)), U("Cancelled"),
                                       U("DeadlineExceeded")]),
            "WatchdogError": ((), [U("AlreadyOwned"), U("NotOwner"),
                                   U("StaleGeneration"), U("InvalidTimeout")]),
            "Backoff": ((), [T("Fixed", (duration,)),
                             _VariantInfo("Exponential", "struct", (),
                                          (("base", duration),
                                           ("cap", duration)))]),
            "OverrunPolicy": ((), [U("SkipMissed"), U("Coalesce"),
                                   T("CatchUp", (INT,)), U("Fail")]),
            "AttemptsErr": ((), [U("Io")]),
            "UnitErr": ((), [U("Stop")]),
            "Utf8Error": ((), [U("Invalid")]),
            # Nat index patterns (IX-PAT): comptime `match` on a Nat binder
            # covers `.Zero` / `.Succ(_)`; registered so coverage works.
            "Nat": ((), [U("Zero"), T("Succ", (_named("Nat"),))]),
        }
        for name, (generics, variants) in enums.items():
            if name not in self.structs and name not in self.enums:
                self.enums[name] = (tuple(generics), variants, None)
        if "Tick" not in self.structs and "Tick" not in self.enums:
            self.structs["Tick"] = ((), [("index", INT),
                                         ("scheduled", _named("Instant")),
                                         ("missed_before", INT)], None)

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

    def _collect_call_names(self, node, out):
        """All bare/path call target names in an AST subtree."""
        if isinstance(node, A.Call):
            callee = node.callee
            if isinstance(callee, A.Var):
                out.add(callee.name)
        if isinstance(node, list):
            for item in node:
                self._collect_call_names(item, out)
            return
        for attr in getattr(node, "__dict__", {}).values():
            if isinstance(attr, (list, tuple)):
                for item in attr:
                    self._collect_call_names(item, out)
            elif hasattr(attr, "__dict__"):
                self._collect_call_names(attr, out)

    def _check_wcet_graph(self, decls):
        """WCET tiers (TC-V1): the annotated call graph must be acyclic --
        recursion (direct or mutual) in either annotated tier is rejected.
        Budgets themselves are parse-dropped measurements in this skeleton
        (structural sums over branches are not modelled)."""
        annotated = {}
        for d in decls:
            if isinstance(d, A.FnDecl) and getattr(d, "wcet", None):
                annotated.setdefault(d.name, d)
        if not annotated:
            return
        graph = {}
        for name, d in annotated.items():
            calls: set = set()
            self._collect_call_names(d.body, calls)
            graph[name] = calls & set(annotated)
        # A fn is cyclic when it can reach itself through annotated calls.
        for name, d in annotated.items():
            seen, stack = set(), list(graph.get(name, ()))
            cyclic = name in stack
            while stack and not cyclic:
                cur = stack.pop()
                if cur == name:
                    cyclic = True
                    break
                if cur in seen:
                    continue
                seen.add(cur)
                stack.extend(graph.get(cur, ()))
            if cyclic:
                self._diag("WCET_CYCLE",
                           f"wcet-annotated fn {name!r} is recursive: the "
                           f"annotated call graph must be acyclic "
                           f"(timers.md TC-V1, NOVA-T007)", d)

    # -- entry point --
    def check_program(self, decls) -> list[Diagnostic]:
        decls = list(decls)
        # type shells first, then impl headers/bindings, then conversion of
        # fields/payloads/signatures (projections resolve against impls).
        self._register_types(decls)
        self._register_impls(decls)
        self._convert_type_decls(decls)
        self._register_builtin_enums()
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
        self._check_wcet_graph(decls)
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
        saved_comptime = self._comptime_ctx
        self._genv, self._current_trait = dict(genv or {}), current_trait
        self._comptime_ctx = bool(getattr(decl, "comptime", False))
        self._declared, self._inferred = sig.effects, set()
        initial = {}
        if self_binding is not None:
            initial["self"] = self_binding
        for name, mutable, ty in sig.params:
            initial[name] = _Binding(ty, mutable)
        if self._comptime_ctx:
            # IX-PAT: a comptime fn may `match` a Nat index binder; bind
            # generic names as Nat values in comptime bodies only (a
            # runtime match on the erased binder stays UNKNOWN_NAME).
            for gname in getattr(decl, "generics", []) or []:
                initial.setdefault(gname, _Binding(_named("Nat"), False))
        self.scopes = [initial]
        self.borrows, self._temps, self._loop_depth = {}, [], 0
        self._spawn_depth = 0
        self._scope_depth = 0
        self._consumed = set()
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
        self._comptime_ctx = saved_comptime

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
            if isinstance(stmt.iter, A.RangeExpr):
                self._check_expr(stmt.iter)  # endpoint types (i64)
                iter_ty = Ty("array", (INT,), shape=())
            else:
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
            if self._scope_depth > 0 and _contains_named(ty, "Timer"):
                self._diag("TYPE_MISMATCH",
                           "Timer handle escapes its scope activation "
                           "(timers.md TC-S1, NOVA-T002)", stmt)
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
                code = self._erasure_mismatch_code(ty, want)
                if code == "E-DYN003":
                    self._diag(code,
                               f"let {stmt.name!r}: implicit erasure to "
                               f"Erased (write `.erased()`; E-DYN003)", stmt)
                elif code == "E-DYN006":
                    self._diag(code,
                               f"let {stmt.name!r}: implicit creation of "
                               f"`dyn` trait object (write `as dyn ..`; "
                               f"E-DYN006)", stmt)
                else:
                    self._diag("TYPE_MISMATCH",
                               f"let {stmt.name!r}: initializer type {ty} != annotated {want}",
                               stmt)
            ty = want if want.kind != "unknown" else ty
        const_str = stmt.value.value if isinstance(stmt.value, A.StrLit) else None
        if pattern is None:
            self.scopes[-1][stmt.name] = _Binding(ty, stmt.mutable, const_str)
            self._consumed.discard(stmt.name)
        elif isinstance(pattern, A.BindingPat):
            self.scopes[-1][pattern.name] = _Binding(
                ty, stmt.mutable, const_str)
            self._consumed.discard(pattern.name)
        else:
            bindings: dict = {}
            self._bind_pattern(pattern, ty, bindings)
            for bname, bty in bindings.items():
                self.scopes[-1][bname] = _Binding(bty, stmt.mutable)
                self._consumed.discard(bname)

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
                code = self._erasure_mismatch_code(value_ty, bind.ty)
                if code in ("E-DYN003", "E-DYN006"):
                    self._diag(code,
                               f"assignment to {place.name!r} crosses into "
                               f"an erasure type implicitly ({code})", stmt)
                else:
                    self._diag("TYPE_MISMATCH",
                               f"assignment type {value_ty} != {bind.ty} for {place.name!r}", stmt)
            bind.const_str = stmt.value.value \
                if isinstance(stmt.value, A.StrLit) else None
            self._consumed.discard(place.name)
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
        if ty.kind == "reflect":
            # DY-REFL descriptor surface (schematic): `.name` is the
            # pinned field; other descriptor fields stay unknown here.
            return STR if field_name == "name" else UNKNOWN
        if ty.kind == "named" and ty.name == "Erased":
            self._diag("E-DYN005",
                       f"field access {field_name!r} on Erased (erased "
                       f"values expose only casts / type_id(); E-DYN005)",
                       node)
            return None
        if ty.kind == "dyn":
            self._diag("E-DYN005",
                       f"field access {field_name!r} through `dyn "
                       f"{ty.name}` (only the trait's methods are "
                       f"callable; E-DYN005)", node)
            return None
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

    def _check_slice(self, expr: A.Index, rng: A.RangeExpr) -> Ty:
        """Slice `x[a..b]` (spec/text.md TX-SLICE): endpoints are i64;
        a text slice yields `str`, a Bytes slice yields `Bytes`, other
        sequences yield the base kind with a dynamic shape. When the
        base is a string literal (bound directly or via a `let`) and an
        endpoint is a compile-time constant, an interior/out-of-range
        constant endpoint is a compile error; a non-constant endpoint
        is a runtime panic, not a diagnostic."""
        base_ty = self._method_base_ty(self._check_expr(expr.obj))
        for end_node in (rng.start, rng.end):
            if end_node is None:
                continue
            ety = self._check_expr(end_node)
            if not _unifies(ety, INT):
                self._diag("TYPE_MISMATCH",
                           f"slice endpoint must be i64, got {ety}", end_node)
        if base_ty.kind in ("unknown", "param"):
            return UNKNOWN
        if base_ty.kind == "str":
            known = None
            if isinstance(expr.obj, A.StrLit):
                known = expr.obj.value
            elif isinstance(expr.obj, A.Var):
                bind = self._lookup(expr.obj.name)
                if bind is not None:
                    known = bind.const_str
            if known is not None:
                encoded = known.encode("utf-8")
                boundaries = {0}
                acc = 0
                for ch in known:
                    acc += len(ch.encode("utf-8"))
                    boundaries.add(acc)
                for is_end, node in ((False, rng.start), (True, rng.end)):
                    if node is None:
                        continue
                    c = _const_int_value(node)
                    if c is None:
                        continue
                    eff = c + 1 if (is_end and rng.inclusive) else c
                    if eff not in boundaries:
                        self._diag("TYPE_MISMATCH",
                                   f"constant slice index {eff} is not on "
                                   f"a scalar boundary (or is out of range) "
                                   f"for {len(encoded)}-byte text (TX-SLICE)",
                                   node)
            return STR
        if base_ty.kind == "bytes":
            return Ty("bytes", (), shape=())
        if base_ty.kind in ("array", "vec", "tensor"):
            elem = self._element_ty(base_ty)
            return Ty(base_ty.kind, (elem,), shape=())
        self._diag("TYPE_MISMATCH", f"{base_ty} cannot be sliced", expr)
        return UNKNOWN

    def _check_index(self, expr: A.Index, expected=None) -> Ty:
        if len(expr.indices) == 1 and isinstance(expr.indices[0], A.RangeExpr):
            return self._check_slice(expr, expr.indices[0])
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

    # -- dynamic erasure helpers (spec/dynamic.md DY-*) --
    @staticmethod
    def _is_erased_ty(ty: Ty) -> bool:
        ty = ty.args[0] if ty.kind == "ref" and ty.args else ty
        return ty.kind == "named" and ty.name == "Erased"

    @staticmethod
    def _is_dyn_ty(ty: Ty) -> bool:
        ty = ty.args[0] if ty.kind == "ref" and ty.args else ty
        return ty.kind == "dyn"

    @classmethod
    def _is_erasure_ty(cls, ty: Ty) -> bool:
        return cls._is_erased_ty(ty) or cls._is_dyn_ty(ty)

    def _erasure_mismatch_code(self, actual: Ty, want: Ty):
        """E-DYN003/E-DYN006 when a conversion crosses into an erasure
        type implicitly (ascription without `.erased()` / `as dyn`)."""
        w = self._deref_ty(want)
        a = self._deref_ty(actual)
        if w.kind == "named" and w.name == "Erased" \
                and not (a.kind == "named" and a.name == "Erased"):
            return "E-DYN003"
        if w.kind == "dyn" and a.kind != "dyn":
            return "E-DYN006"
        return None

    def _implements_trait(self, concrete: Ty, trait_name: str,
                          trait_arg_tys=()) -> bool:
        """True when some impl of `trait_name` (with unifying trait args)
        captures `concrete` as its Self type."""
        for impl in self.impls:
            if impl.trait_name != trait_name or impl.duplicate:
                continue
            ok = True
            for wa, ga in zip(trait_arg_tys, impl.trait_arg_tys):
                if not _unifies(wa, ga):
                    ok = False
                    break
            if ok and _capture_ty(impl.self_template, concrete, {}):
                return True
        return False

    def _dyn_upcast_ok(self, src: Ty, target: Ty) -> bool:
        """Plain-`as` dyn lattice (DY-CAST 4.4): concrete -> `dyn Trait`
        needs the impl; `dyn Sub` -> `dyn Super` needs Sub == Super or a
        declared supertrait chain. Unknown/param sides stay permissive."""
        s = self._deref_ty(src)
        t = self._deref_ty(target)
        if s.kind in ("unknown", "param") or t.kind in ("unknown", "param"):
            return True
        if s.kind == "dyn":
            if s.name == t.name:
                return True
            seen, stack = set(), [s.name]
            while stack:
                cur = stack.pop()
                if cur in seen:
                    continue
                seen.add(cur)
                tinfo = self.traits.get(cur)
                node = tinfo.node if tinfo else None
                for sup in (getattr(node, "supertraits", []) or []):
                    if isinstance(sup, A.PathType):
                        if sup.name == t.name:
                            return True
                        stack.append(sup.name)
            return False
        if s.kind == "named" and s.name == "Erased":
            return False
        return self._implements_trait(s, t.name, t.args)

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
        if isinstance(expr, A.RangeExpr):
            for end_node in (expr.start, expr.end):
                if end_node is None:
                    continue
                ety = self._check_expr(end_node)
                if not _unifies(ety, INT):
                    self._diag("TYPE_MISMATCH",
                               f"range endpoint must be i64, got {ety}",
                               end_node)
            return UNKNOWN  # range value type is not modelled (skeleton)
        if isinstance(expr, A.TrailingCall):
            return self._check_trailing_call(expr, expected)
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
        if isinstance(expr, A.Cast):
            return self._check_cast(expr, expected)
        if isinstance(expr, A.Closure):
            return self._check_closure_value(expr, expected)
        if isinstance(expr, A.Call):
            return self._check_call(expr, expected)
        if isinstance(expr, A.Field):
            if self._is_qualified_ctor_head(expr):
                return self._check_qualified_ctor(
                    expr.base.name, expr.name, [], expr, expected)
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
            self._scope_depth += 1
            try:
                return self._check_block(expr.body, expected)
            finally:
                self._scope_depth -= 1
        if isinstance(expr, A.Spawn):
            self._inferred |= SPAWN_EFFECTS
            # A spawned task captures by move: reading a place that is
            # still borrowed in the sender sends it cross-task while a
            # live borrow is retained (ALLOC-illegal-09 / AL-M1).
            borrowed_roots = {r for r, v in self.borrows.items() if v}
            if borrowed_roots:
                nodes = []
                self._walk_ast(expr.body, nodes)
                local_names: set = set()

                def _pat_names(pat):
                    if isinstance(pat, A.BindingPat):
                        local_names.add(pat.name)
                    elif isinstance(pat, A.AtPat):
                        local_names.add(pat.name)
                        _pat_names(pat.inner)
                    elif isinstance(pat, A.ModePat):
                        _pat_names(pat.inner)
                    elif isinstance(pat, A.TuplePat):
                        for e in pat.elems:
                            _pat_names(e)
                    elif isinstance(pat, A.CtorPat):
                        for e in (pat.args or []):
                            _pat_names(e)
                        for _n, e in (pat.fields or []):
                            _pat_names(e)
                    elif isinstance(pat, A.StructPat):
                        for _n, e in pat.fields:
                            _pat_names(e)

                for n in nodes:
                    if isinstance(n, A.Let):
                        if n.name:
                            local_names.add(n.name)
                        _pat_names(getattr(n, "pattern", None))
                    elif isinstance(n, A.For):
                        _pat_names(n.pattern)
                    elif isinstance(n, A.MatchArm):
                        for p in n.patterns:
                            _pat_names(p)
                    elif isinstance(n, A.Closure):
                        local_names.update(n.params)
                reported = set()
                for n in nodes:
                    if isinstance(n, A.Var) and n.name in borrowed_roots \
                            and n.name not in local_names \
                            and n.name not in reported:
                        reported.add(n.name)
                        self._diag("BORROW_CONFLICT",
                                   f"spawn captures {n.name!r} while a "
                                   f"live borrow of it is retained in the "
                                   f"sender (sendowner-aliased-send; "
                                   f"AL-M1)", n)
            self._spawn_depth += 1
            try:
                body_ty = self._check_block(expr.body)
            finally:
                self._spawn_depth -= 1
            # Unannotated spawn stays the permissive UNKNOWN handle, but
            # a declared `Handle<T>` annotation pins the body payload
            # (ALLOC-illegal-05: TaskScope backing typed as Shared).
            exp = self._deref_ty(expected) if expected is not None else None
            if exp is not None and exp.kind == "handle" and exp.args \
                    and not _unifies(body_ty, exp.args[0]):
                self._diag("TYPE_MISMATCH",
                           f"spawn body type {body_ty} != declared "
                           f"Handle payload {exp.args[0]}", expr)
            return UNKNOWN  # Handle<T>: payload type not tracked (skeleton)
        if isinstance(expr, A.BlockExpr):
            return self._check_block(expr.block, expected)
        self._diag("TYPE_MISMATCH", f"unsupported expression {type(expr).__name__}", expr)
        return UNKNOWN

    def _is_qualified_ctor_head(self, expr: A.Field) -> bool:
        """`Type.Variant` qualified-ctor spelling (oracle: a capitalised
        unbound head with a capitalised field names an enum variant,
        leniently inferred when the head type is not declared)."""
        base = expr.base
        return (isinstance(base, A.Var)
                and len(getattr(base, "segments", ()) or ()) <= 1
                and self._lookup(base.name) is None
                and base.name not in self.sigs
                and base.name[:1].isupper() and expr.name[:1].isupper())

    def _check_qualified_ctor(self, head, variant, arg_nodes, node, expected=None):
        """Value/call of a qualified enum ctor `Head::Variant(..)` or
        `Head.Variant`: declared (or synthetic builtin) enums check
        their payload; an undeclared head is leniently inferred as a
        named type (mirroring the oracle's inferred ctor values)."""
        exp = self._deref_ty(expected) if expected is not None else None
        if head in self.enums:
            generics, variants, _n = self.enums[head]
            found = next((v for v in variants if v.name == variant), None)
            if found is None:
                self._diag("UNKNOWN_VARIANT",
                           f"enum {head!r} has no variant {variant!r}", node)
                for a in arg_nodes:
                    self._check_expr(a)
                return UNKNOWN
            env = None
            if exp is not None and exp.kind == "named" and exp.name == head:
                env = {g: a for g, a in zip(generics, exp.args)}
            if found.payload_kind == "unit":
                if arg_nodes:
                    self._diag("ARITY",
                               f"variant {head}::{variant} takes no payload",
                               node)
                    for a in arg_nodes:
                        self._check_expr(a)
                return _named(head, tuple(
                    (env or {}).get(g, UNKNOWN) for g in generics))
            if found.payload_kind == "struct":
                self._diag("TYPE_MISMATCH",
                           f"variant {head}::{variant} is a struct variant; "
                           f"use `.{{variant}} {{ .. }}`", node)
                for a in arg_nodes:
                    self._check_expr(a)
                return _named(head, tuple(
                    (env or {}).get(g, UNKNOWN) for g in generics))
            if len(arg_nodes) != len(found.payload_tys):
                self._diag("ARITY",
                           f"variant {head}::{variant} takes "
                           f"{len(found.payload_tys)} argument(s), got "
                           f"{len(arg_nodes)}", node)
            infer: dict = {}
            for i, a in enumerate(arg_nodes):
                want = (_subst_ty(found.payload_tys[i], env or {},
                                  unknown_unbound=True)
                        if i < len(found.payload_tys) else None)
                aty = self._check_expr(a, want)
                if want is not None and not _unifies(aty, want):
                    self._diag("TYPE_MISMATCH",
                               f"payload {i} of {head}::{variant}: "
                               f"type {aty} != {want}", a)
                if i < len(found.payload_tys):
                    _capture_ty(found.payload_tys[i], aty, infer)
            if env is not None:
                args = tuple(env.get(g, UNKNOWN) for g in generics)
            else:
                args = tuple(infer.get(g, UNKNOWN) for g in generics)
            return _named(head, args)
        if head in self.structs or head in self.traits:
            self._diag("UNKNOWN_VARIANT",
                       f"{head!r} has no variant {variant!r}", node)
            for a in arg_nodes:
                self._check_expr(a)
            return UNKNOWN
        for a in arg_nodes:
            self._check_expr(a)
        return _named(head)

    def _check_var(self, expr: A.Var, expected=None) -> Ty:
        segments = tuple(getattr(expr, "segments", ()) or ())
        if len(segments) >= 2:
            # Path value `a::b::Name` (oracle PathExpr): builtin
            # associated consts and enum unit variants; a trailing
            # user-fn segment is a function item (type not modelled).
            head, last = segments[0], segments[-1]
            if len(segments) == 2:
                if head in _INT_NAMES and last in ("MAX", "MIN"):
                    return INT
                if head == "Duration" and last == "ZERO":
                    return _named("Duration")
                if head in self.enums:
                    return self._check_qualified_ctor(head, last, [], expr,
                                                      expected)
            if last in self.sigs and self._lookup(last) is None:
                return UNKNOWN  # function item value
            if self._lookup(last) is None:
                self._diag("UNKNOWN_NAME",
                           f"path {'::'.join(segments)} is not a value in this "
                           f"subset", expr)
                return UNKNOWN
            # module-qualified local name: prefix ignored (lenient)
        bind = self._lookup(expr.name)
        if bind is None:
            if expr.name == "None":
                exp = self._deref_ty(expected) if expected is not None else None
                if exp is not None and exp.kind == "option":
                    return exp
                return _option(UNKNOWN)  # builtin None constructor value
            if expr.name.startswith("SLOT_") \
                    and expr.name[5:].isdigit():
                return _named("WatchdogSlot")  # watchdog slot const
            if expr.name == "reflect" \
                    and getattr(expr, "type_args", None):
                if not self._comptime_ctx:
                    self._diag("E-DYN010",
                               "`reflect<T>` outside a `comptime fn` is "
                               "runtime reflection (E-DYN010)", expr)
                return Ty("reflect", (self._ty_of(expr.type_args[0]),))
            self._diag("UNKNOWN_NAME", f"unbound name {expr.name!r}", expr)
            return UNKNOWN
        if expr.name in self._consumed:
            self._diag("TYPE_MISMATCH",
                       f"use of {expr.name!r} after its handle was consumed "
                       f"(disarm/wait; timers.md TC-S2, NOVA-T003)", expr)
        if any(ex for ex, _ in self.borrows.get(expr.name, [])):
            self._diag("BORROW_CONFLICT",
                       f"cannot read {expr.name!r} while it is &mut-borrowed", expr)
        return bind.ty

    # -- casts (spec/dynamic.md DY-CAST) --
    def _check_cast(self, expr: A.Cast, expected=None) -> Ty:
        target_ty = self._ty_of(expr.target)
        src_ty = self._check_expr(expr.expr)
        if isinstance(expr.expr, A.Cast):
            self._diag("E-DYN008",
                       "casts do not chain (bind the intermediate value; "
                       "E-DYN008)", expr)
        op = expr.op
        if op == "unsafe_cast":
            self._diag("E-DYN011",
                       "`unsafe_cast` is unavailable in v1: every downcast "
                       "is checked (E-DYN011)", expr)
            return target_ty
        src_erased = self._is_erasure_ty(src_ty)
        src_known = src_erased or src_ty.kind not in ("unknown", "param")
        # A ref-to-erasure source counts as erased; a bare unknown/param
        # stays permissive (skeleton recovery, no cascade).
        if op == "is":
            if src_known and not src_erased:
                self._diag("E-DYN008",
                           "`is` needs an erased source (Erased/dyn); "
                           "erase explicitly first (E-DYN008)", expr)
            return BOOL
        if op in ("as?", "as!"):
            t_deref = self._deref_ty(target_ty)
            if t_deref.kind == "named" and t_deref.name == "Erased":
                self._diag("E-DYN008",
                           "`as?`/`as!` target may not be `Erased` "
                           "(already erased; E-DYN008)", expr)
            if src_known and not src_erased:
                self._diag("E-DYN008",
                           f"`{op}` needs an erased source (Erased/dyn); "
                           f"erase explicitly first (E-DYN008)", expr)
            if op == "as!":
                self._inferred.add("panic")
            payload = target_ty
            return _option(payload) if op == "as?" else payload
        # Plain `as`: numeric conversion or a dyn upcast only (DY-CAST 4.4).
        t_deref = self._deref_ty(target_ty)
        if t_deref.kind == "dyn":
            if self._is_erased_ty(src_ty) and not self._is_dyn_ty(src_ty):
                self._diag("E-DYN007",
                           "plain `as` from `Erased` to `dyn` is a "
                           "downcast/cross-cast (use `as?`/`as!`; E-DYN007)",
                           expr)
            elif src_known and not self._dyn_upcast_ok(src_ty, target_ty):
                s = self._deref_ty(src_ty)
                if s.kind == "dyn":
                    self._diag("E-DYN007",
                               f"plain `as` from `dyn {s.name}` to "
                               f"`{target_ty}` is a cross-cast (use "
                               f"`as?`/`as!`; E-DYN007)", expr)
                else:
                    self._diag("TYPE_MISMATCH",
                               f"{s} does not implement trait "
                               f"{t_deref.name!r} for `as dyn` upcast", expr)
            # `&T as dyn Trait` keeps the borrow: result is `&dyn Trait`.
            if src_ty.kind == "ref" and target_ty.kind != "ref":
                return _ref(src_ty.mutable, target_ty)
            return target_ty
        if src_erased:
            self._diag("E-DYN007",
                       "plain `as` never downcasts from an erased source "
                       "(use `as?` or `as!`; E-DYN007)", expr)
            return target_ty
        if t_deref.kind == "named" and t_deref.name == "Erased":
            self._diag("E-DYN003",
                       "plain `as` does not create an `Erased` (write "
                       "`.erased()`; E-DYN003)", expr)
            return target_ty
        numeric = ("int", "float")
        s_deref = self._deref_ty(src_ty)
        if s_deref.kind in numeric and t_deref.kind in numeric:
            return target_ty
        if _unifies(src_ty, target_ty):
            return src_ty  # identity `as` (target == source type)
        self._diag("TYPE_MISMATCH",
                   f"plain `as` is numeric conversion or a `dyn` upcast "
                   f"only (got {src_ty} as {target_ty}; E-DYN007)", expr)
        return target_ty

    def _check_closure_body(self, node: A.Closure, param_tys) -> Ty:
        """Check a pipe-closure body with its params bound; `return`
        refers to the closure (a Result-shaped slot so `?` inside stays
        permissive), effects propagate to the enclosing fn."""
        saved_ret, saved_name = self._ret_ty, self._fn_name
        saved_loop = self._loop_depth
        self._ret_ty = _result(UNKNOWN, UNKNOWN)
        self._fn_name = f"closure{{...}}"
        self._loop_depth = 0
        muts = list(getattr(node, "param_mutable", []) or [])
        scope = {}
        for i, pname in enumerate(node.params):
            ty = param_tys[i] if i < len(param_tys) else UNKNOWN
            scope[pname] = _Binding(ty, muts[i] if i < len(muts) else False)
        self.scopes.append(scope)
        try:
            body = node.body
            if isinstance(body, A.BlockStmt):
                return self._check_block(body)
            if isinstance(body, A.BlockExpr):
                return self._check_block(body.block)
            return self._check_expr(body)
        finally:
            self.scopes.pop()
            self._ret_ty, self._fn_name = saved_ret, saved_name
            self._loop_depth = saved_loop

    def _check_closure_value(self, expr: A.Closure, expected=None) -> Ty:
        """Standalone pipe closure used as an fn value."""
        param_tys = [self._ty_of(t) if t is not None else UNKNOWN
                     for t in (getattr(expr, "param_tys", []) or [])]
        while len(param_tys) < len(expr.params):
            param_tys.append(UNKNOWN)
        ret = self._check_closure_body(expr, param_tys)
        return Ty("closure", tuple(param_tys) + (ret,))

    def _walk_ast(self, node, out):
        """Collect every AST node in a subtree into `out` (pre-order)."""
        if node is None:
            return
        if isinstance(node, list):
            for item in node:
                self._walk_ast(item, out)
            return
        if hasattr(node, "__dict__"):
            out.append(node)
            for attr in node.__dict__.values():
                self._walk_ast(attr, out)

    @staticmethod
    def _place_root(place):
        while isinstance(place, (A.Field, A.Index)):
            place = place.base if isinstance(place, A.Field) else place.obj
        if isinstance(place, A.Unary) and place.op == "*":
            return Checker._place_root(place.operand)
        return place.name if isinstance(place, A.Var) else None

    def _check_par_closure(self, node: A.Closure, elem_ty: Ty, expr) -> Ty:
        """Trailing pipe closure as a par element fn: param 1 is the
        element type; body effects must stay ParallelSafe and the body
        may not mutate captured places or ask actors (parallel.md §6)."""
        param_tys = []
        ann_tys = list(getattr(node, "param_tys", []) or [])
        for i in range(len(node.params)):
            ann = ann_tys[i] if i < len(ann_tys) else None
            aty = self._ty_of(ann) if ann is not None else (
                elem_ty if i == 0 else UNKNOWN)
            if i == 0 and ann is not None and not _unifies(aty, elem_ty):
                self._diag("TYPE_MISMATCH",
                           f"element closure parameter type {aty} != "
                           f"`on:` element type {elem_ty}", node)
            param_tys.append(aty)
        # Capture-mutation scan (before body checking binds params):
        # an assignment whose root is neither a closure param nor
        # let-bound inside the body mutates an outer capture.
        nodes: list = []
        self._walk_ast(node.body, nodes)
        local_names = set(node.params)
        for n in nodes:
            if isinstance(n, A.Let):
                if n.name:
                    local_names.add(n.name)
                if isinstance(getattr(n, "pattern", None), A.BindingPat):
                    local_names.add(n.pattern.name)
            elif isinstance(n, A.Closure):
                local_names.update(n.params)
        for n in nodes:
            if isinstance(n, A.Assign):
                root = self._place_root(n.place)
                if root is not None and root not in local_names \
                        and self._lookup(root) is not None:
                    self._diag("TYPE_MISMATCH",
                               f"element closure mutates captured "
                               f"{root!r} (immutable captures only; "
                               f"parallel.md §6)", n)
            elif isinstance(n, A.Call) and isinstance(n.callee, A.Var) \
                    and n.callee.name == "ask":
                nodes_ask = n
                self._diag("TYPE_MISMATCH",
                           "element closure calls `ask` (sync from a "
                           "non-join source is not ParallelSafe; "
                           "parallel.md §6)", nodes_ask)
        before = set(self._inferred)
        ret = self._check_closure_body(node, param_tys)
        bad = sorted((self._inferred - before)
                     - {"alloc", "panic", "Suspend", "sync", "ThreadSpawn"})
        if bad:
            self._diag("TYPE_MISMATCH",
                       f"element closure is not ParallelSafe: effect(s) "
                       f"{bad} outside {{alloc, panic}} + nested-join "
                       f"(parallel.md §6)", node)
        return ret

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
        if self._is_erased_ty(lt) or self._is_erased_ty(rt):
            # DY-ERASED: no arithmetic/equality on Erased values (compare
            # TypeIds instead); likewise dyn values expose methods only.
            if op in ("==", "!=") or op not in ("&&", "||"):
                self._diag("E-DYN005",
                           f"operation {op!r} on an Erased value (only "
                           f"casts / type_id() are permitted; E-DYN005)",
                           expr)
                return BOOL if op in ("==", "!=", "<", "<=", ">", ">=",
                                      "&&", "||") else UNKNOWN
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
                    code = self._erasure_mismatch_code(aty, pty)
                    if code == "E-DYN003":
                        self._diag(code,
                                   f"argument {pname!r} of {display}: "
                                   f"implicit erasure to Erased (write "
                                   f"`.erased()`; E-DYN003)", expr)
                    elif code == "E-DYN006":
                        self._diag(code,
                                   f"argument {pname!r} of {display}: "
                                   f"implicit `dyn` creation (write "
                                   f"`as dyn ..`; E-DYN006)", expr)
                    else:
                        self._diag("TYPE_MISMATCH",
                                   f"argument {pname!r} of {display}: type {aty} != {pty}", expr)
            env.update(capture_env)
        self._inferred |= sig.effects
        return _subst_ty(sig.ret, env, unknown_unbound=True) \
            if _contains_param(sig.ret) else sig.ret

    def _check_erasure_method(self, base_ty, name, expr, callee):
        """`.erased()` / `.type_id()` (DY-ERASED/DY-ID). Returns the result
        type, or None when this is not an erasure method call."""
        pairs = self._arg_pairs(expr.args)
        if name == "type_id":
            if pairs:
                for _l, a in pairs:
                    self._check_expr(a)
                self._diag("ARITY",
                           f"type_id() takes no arguments, got {len(pairs)}",
                           expr)
            return _named("TypeId")
        # `.erased()`: the only creation form for Erased.
        meta = self._method_base_ty(base_ty)
        if pairs:
            for _l, a in pairs:
                self._check_expr(a)
            self._diag("ARITY",
                       f"erased() takes no arguments, got {len(pairs)}", expr)
        if self._is_erasure_ty(base_ty):
            self._diag("E-DYN003",
                       "`.erased()` on an already-erased value (no "
                       "re-erasure; E-DYN003)", expr)
            return base_ty
        borrowed = base_ty.kind == "ref"
        if not borrowed and meta.kind == "named" \
                and meta.name in self.structs:
            # E-DYN009: an owned erasure of a struct whose fields reach a
            # borrowed view (Str / &T) would dangle.
            def _reaches_borrowed(ty, seen=()):
                if ty.kind in ("unknown", "param"):
                    return False
                if ty.kind in ("str", "ref"):
                    return True
                if ty.kind == "named" and ty.name in self.structs \
                        and ty.name not in seen:
                    return any(_reaches_borrowed(t, seen + (ty.name,))
                               for _n, t in self.structs[ty.name][1])
                return any(_reaches_borrowed(a, seen) for a in ty.args)
            if any(_reaches_borrowed(t)
                   for _n, t in self.structs[meta.name][1]):
                self._diag("E-DYN009",
                           f"owned `.erased()` of {meta.name} would box a "
                           f"borrowed-region field (erase the borrowed "
                           f"form instead; E-DYN009)", expr)
        erased_ty = _named("Erased")
        if borrowed:
            return _ref(base_ty.mutable, erased_ty)
        return erased_ty

    def _check_dyn_method(self, head_ty, base_ty, callee, expr):
        """Single-trait dispatch on a `dyn Trait` receiver (DY-DYN):
        only the trait's declared methods, charged with their effects."""
        tinfo = self.traits.get(head_ty.name)
        if tinfo is None:
            for _l, a in self._arg_pairs(expr.args):
                self._check_expr(a)
            self._diag("UNKNOWN_TRAIT",
                       f"unknown trait {head_ty.name!r} in `dyn` dispatch",
                       callee)
            return UNKNOWN
        found = tinfo.methods.get(callee.name)
        if found is None:
            for _l, a in self._arg_pairs(expr.args):
                self._check_expr(a)
            self._diag("E-DYN005",
                       f"`dyn {head_ty.name}` has no method "
                       f"{callee.name!r} (only the trait's methods are "
                       f"callable; E-DYN005)", callee)
            return UNKNOWN
        _mdecl, sig = found
        env: dict = {}
        for gname, aty in zip(tinfo.generics, head_ty.args):
            env[gname] = aty
        exp_params = [_subst_ty(pty, env, unknown_unbound=True)
                      for _n, _m, pty in sig.params]
        arg_tys = [self._check_expr(a, exp_params[i]
                                    if i < len(exp_params) else None)
                   for i, (_l, a) in enumerate(self._arg_pairs(expr.args))]
        return self._finish_call(sig, callee.name, arg_tys, expr, env,
                                 dict(env))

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
                                              "bytes", "str", "unknown",
                                              "param"):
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
            if name == "set":
                if not arity(1):
                    return UNIT
                aty = self._check_expr(nodes[0], elem)
                if not _unifies(aty, elem):
                    self._diag("TYPE_MISMATCH",
                               f"Cell.set argument type {aty} != {elem}", expr)
                return UNIT
        if meta_ty.kind == "str":
            if name == "to_owned":
                arity(0)
                self._inferred.add("alloc")
                return STR
            if name == "push_str":
                if not arity(1):
                    return UNIT
                aty = self._check_expr(nodes[0], STR)
                if not _unifies(aty, STR):
                    self._diag("TYPE_MISMATCH",
                               f"push_str argument type {aty} != str", expr)
                return UNIT
            if name == "push":
                if not arity(1):
                    return UNIT
                aty = self._check_expr(nodes[0])
                if aty.kind not in ("char", "str", "unknown", "param"):
                    self._diag("TYPE_MISMATCH",
                               f"push argument type {aty} != char/str", expr)
                return UNIT
            if name == "chars":
                arity(0)
                return Ty("array", (CHAR,), shape=())
        if meta_ty.kind == "bytes":
            if name == "to_owned":
                arity(0)
                self._inferred.add("alloc")
                return Ty("bytes", (), shape=())
            if name == "push":
                if not arity(1):
                    return UNIT
                aty = self._check_expr(nodes[0], INT)
                if not _unifies(aty, INT):
                    self._diag("TYPE_MISMATCH",
                               f"Bytes.push argument type {aty} != i64", expr)
                return UNIT
        if meta_ty.kind == "named" and meta_ty.name == "Duration":
            if name in ("as_millis", "as_nanos", "as_secs"):
                arity(0)
                return INT
            if name == "is_zero":
                arity(0)
                return BOOL
        if meta_ty.kind == "named" and meta_ty.name == "Instant":
            if name == "checked_add":
                if not arity(1):
                    return _result(_named("Instant"), _named("TimeError"))
                aty = self._check_expr(nodes[0], _named("Duration"))
                if not _unifies(aty, _named("Duration")):
                    self._diag("TYPE_MISMATCH",
                               f"checked_add argument type {aty} != Duration",
                               expr)
                return _result(_named("Instant"), _named("TimeError"))
            if name == "saturating_add":
                if not arity(1):
                    return _named("Instant")
                aty = self._check_expr(nodes[0], _named("Duration"))
                if not _unifies(aty, _named("Duration")):
                    self._diag("TYPE_MISMATCH",
                               f"saturating_add argument type {aty} != Duration",
                               expr)
                return _named("Instant")
        if meta_ty.kind == "named" and meta_ty.name in ("Timer", "Watchdog"):
            return self._builtin_timer_method_ty(meta_ty.name, name, nodes,
                                                 expr, callee)
        if meta_ty.kind == "named" and meta_ty.name == "ActorRef":
            return self._builtin_actor_method_ty(meta_ty, name, nodes, expr)
        return None

    def _mark_consumed(self, callee):
        base = getattr(callee, "base", None)
        if isinstance(base, A.Var):
            self._consumed.add(base.name)

    def _builtin_timer_method_ty(self, kind_name, name, nodes, expr, callee):
        """Timer/Watchdog instance methods (spec/timers.md §3/§7):
        `rearm`/`wait`/`disarm` consume a Timer handle; `feed` does not
        consume a Watchdog, `disarm` does."""
        def arity(want):
            if len(nodes) != want:
                self._diag("ARITY",
                           f"{name} takes {want} argument(s), got "
                           f"{len(nodes)}", expr)
                for a in nodes:
                    self._check_expr(a)
                return False
            return True

        duration = _named("Duration")
        if kind_name == "Timer":
            if name == "rearm":
                if arity(1):
                    aty = self._check_expr(nodes[0], duration)
                    if not _unifies(aty, duration):
                        self._diag("TYPE_MISMATCH",
                                   f"Timer.rearm argument type {aty} != Duration",
                                   expr)
                self._inferred.add("ClockRead")
                self._mark_consumed(callee)
                return _result(_named("Timer"), _named("TimerError"))
            if name == "wait":
                arity(0)
                self._inferred |= {"ClockRead", "Suspend"}
                self._mark_consumed(callee)
                return _result(UNIT, _named("CancelError"))
            if name == "disarm":
                arity(0)
                self._inferred.add("ClockRead")
                self._mark_consumed(callee)
                return UNIT
            return None
        # Watchdog
        if name == "feed":
            arity(0)
            self._inferred.add("ClockRead")
            return _result(UNIT, _named("WatchdogError"))
        if name == "disarm":
            arity(0)
            self._inferred.add("ClockRead")
            self._mark_consumed(callee)
            return UNIT
        return None

    @staticmethod
    def _actor_parts(ref_ty: Ty):
        if ref_ty.kind == "named" and ref_ty.name == "ActorRef" \
                and len(ref_ty.args) == 3:
            return ref_ty.args
        return (UNKNOWN, UNKNOWN, UNKNOWN)

    def _actor_finish(self, op, parts, msg_ty, expr):
        """Shared result/effect tail for actor post/send/ask (msg_ty is
        None for stop). Result types per spec/actors.md §2."""
        _m, r_ty, e_ty = parts
        self._inferred.add("sync")
        if op == "post":
            return _result(UNIT, _named("PostError"))
        if op == "send":
            return _result(UNIT, _named("SendError"))
        if op == "ask":
            return _result(r_ty, _named("AskError", (e_ty,)))
        return UNIT  # stop

    def _builtin_actor_method_ty(self, ref_ty, name, nodes, expr):
        """Method forms `a.post(..)` / `a.ask(..)` / `a.stop()`."""
        if name not in ("post", "send", "ask", "stop"):
            return None
        m_ty, _r, _e = self._actor_parts(ref_ty)
        if name == "stop":
            if len(nodes) != 0:
                self._diag("ARITY",
                           f"stop takes 0 argument(s) in method form, got "
                           f"{len(nodes)}", expr)
                for a in nodes:
                    self._check_expr(a)
            return self._actor_finish("stop", self._actor_parts(ref_ty),
                                      None, expr)
        parts = self._actor_parts(ref_ty)
        if len(nodes) != 1:
            self._diag("ARITY",
                       f"{name} takes 1 message argument in method form, "
                       f"got {len(nodes)}", expr)
            for a in nodes:
                self._check_expr(a)
            msg_ty = UNKNOWN
        else:
            msg_ty = self._check_expr(nodes[0], m_ty)
            if not _unifies(msg_ty, m_ty):
                self._diag("TYPE_MISMATCH",
                           f"{name} message type {msg_ty} != actor message "
                           f"type {m_ty} (actors.md §2)", expr)
        return self._actor_finish(name, parts, msg_ty, expr)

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
        if isinstance(fn_node, A.Closure):
            ret = self._check_par_closure(fn_node, elem_in, expr)
        elif isinstance(fn_node, A.Var) and fn_node.name in self.sigs \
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
            aty = self._check_expr(pairs[0][1])
            if _contains_named(self._method_base_ty(aty), "Watchdog"):
                self._diag("TYPE_MISMATCH",
                           "Watchdog handle is single-owner and cannot be "
                           "cloned/shared (timers.md TC-W1, NOVA-T006)", expr)
            return aty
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
        if name in ("chars", "from_utf8", "bytes_of", "to_string"):
            return self._check_text_builtin(name, pairs, expr)
        if name in ("now", "remaining", "effective_deadline", "is_cancelled",
                    "advance_fake_clock", "watchdog"):
            return self._check_timer_builtin(name, pairs, expr)
        if name == "cons":
            # IX-OPS: `cons(x, xs)` prepends, result index Succ(xs index).
            positional = [a for l, a in pairs if l is None]
            for l, a in pairs:
                if l is not None:
                    self._check_expr(a)
            if len(positional) != 2:
                self._diag("ARITY",
                           f"cons takes 2 arguments, got {len(positional)}",
                           expr)
                for a in positional:
                    self._check_expr(a)
                return UNKNOWN
            seq = self._method_base_ty(self._check_expr(positional[1]))
            elem = self._element_ty(seq)
            xty = self._check_expr(positional[0], elem)
            if not _unifies(xty, elem):
                self._diag("TYPE_MISMATCH",
                           f"cons element type {xty} != sequence element "
                           f"type {elem}", positional[0])
            if seq.kind in ("array", "tensor", "vec"):
                kind = "array" if seq.kind == "vec" else seq.kind
                return Ty(kind, (elem,), shape=_succ_shape(seq.shape))
            return UNKNOWN
        if name == "tail":
            # IX-OPS: `tail(xs)` drops the first element (index pred).
            positional = [a for l, a in pairs if l is None]
            for l, a in pairs:
                if l is not None:
                    self._check_expr(a)
            if len(positional) != 1:
                self._diag("ARITY",
                           f"tail takes 1 argument, got {len(positional)}",
                           expr)
                for a in positional:
                    self._check_expr(a)
                return UNKNOWN
            seq = self._method_base_ty(self._check_expr(positional[0]))
            if seq.kind in ("array", "tensor", "vec"):
                kind = "array" if seq.kind == "vec" else seq.kind
                return Ty(kind, (self._element_ty(seq),),
                          shape=_pred_shape(seq.shape))
            return UNKNOWN
        return None

    def _check_text_builtin(self, name, pairs, expr):
        """Text conversions (spec/text.md TX-CONV/TX-DISP): `chars(s)`,
        `from_utf8(b) -> Result<str, Utf8Error>`, `bytes_of(s) -> Bytes`,
        `to_string(x) -> str`."""
        nodes = [a for _l, a in pairs]
        if len(nodes) != 1:
            for a in nodes:
                self._check_expr(a)
            self._diag("ARITY",
                       f"{name} takes 1 argument, got {len(nodes)}", expr)
            return {"chars": Ty("array", (CHAR,), shape=()),
                    "from_utf8": _result(STR, _named("Utf8Error")),
                    "bytes_of": Ty("bytes", (), shape=()),
                    "to_string": STR}[name]
        if name == "chars":
            aty = self._method_base_ty(self._check_expr(nodes[0], STR))
            if aty.kind not in ("str", "unknown", "param"):
                self._diag("TYPE_MISMATCH",
                           f"chars needs str, got {aty}", nodes[0])
            return Ty("array", (CHAR,), shape=())
        if name == "from_utf8":
            aty = self._method_base_ty(
                self._check_expr(nodes[0], Ty("bytes", (), shape=())))
            if aty.kind not in ("bytes", "unknown", "param"):
                self._diag("TYPE_MISMATCH",
                           f"from_utf8 needs Bytes, got {aty}", nodes[0])
            self._inferred.add("alloc")
            return _result(STR, _named("Utf8Error"))
        if name == "bytes_of":
            aty = self._method_base_ty(self._check_expr(nodes[0], STR))
            if aty.kind not in ("str", "unknown", "param"):
                self._diag("TYPE_MISMATCH",
                           f"bytes_of needs str, got {aty}", nodes[0])
            return Ty("bytes", (), shape=())
        # to_string
        aty = self._check_expr(nodes[0])
        if self._is_bytes_ty(aty):
            self._diag_no_display(nodes[0], "converting")
        self._inferred.add("alloc")
        return STR

    def _check_timer_builtin(self, name, pairs, expr):
        """Free-function timer surface (spec/timers.md): `now()`,
        `remaining()`/`effective_deadline()`/`is_cancelled()` queries,
        the fake-clock test harness `advance_fake_clock(d)`, and
        `watchdog(slot:, timeout:)`. All charge ClockRead (TC-0.4)."""
        duration = _named("Duration")
        by_label, positional = {}, []
        for label, node in pairs:
            if label is None:
                positional.append(node)
            elif label not in by_label:
                by_label[label] = node
            else:
                self._diag("UNKNOWN_NAME",
                           f"{name} argument {label!r} given twice", node)
                self._check_expr(node)

        def want_duration(node, what):
            aty = self._method_base_ty(self._check_expr(node, duration))
            if not _unifies(aty, duration):
                self._diag("TYPE_MISMATCH",
                           f"{what} must be Duration, got {aty}", node)
            return aty

        if name == "watchdog":
            for label in list(by_label):
                if label not in ("slot", "timeout"):
                    self._diag("UNKNOWN_NAME",
                               f"watchdog has no labelled argument {label!r}",
                               by_label[label])
                    self._check_expr(by_label[label])
            for a in positional:
                self._check_expr(a)
            if positional or "slot" not in by_label or "timeout" not in by_label:
                self._diag("ARITY",
                           "watchdog requires slot: and timeout: arguments",
                           expr)
            else:
                self._check_expr(by_label["slot"])  # SLOT_n const / slot value
                want_duration(by_label["timeout"], "watchdog timeout")
            self._inferred.add("ClockRead")
            return _result(_named("Watchdog"), _named("WatchdogError"))
        if name == "advance_fake_clock":
            if len(positional) != 1 or by_label:
                for _l, a in pairs:
                    self._check_expr(a)
                self._diag("ARITY",
                           "advance_fake_clock takes 1 Duration argument",
                           expr)
            else:
                want_duration(positional[0], "advance_fake_clock argument")
            self._inferred.add("ClockRead")
            return UNIT
        # now / remaining / effective_deadline / is_cancelled: no args
        if pairs:
            for _l, a in pairs:
                self._check_expr(a)
            self._diag("ARITY", f"{name} takes no arguments", expr)
        self._inferred.add("ClockRead")
        if name == "remaining":
            return _option(duration)
        if name == "effective_deadline":
            return _option(_named("Deadline"))
        if name == "is_cancelled":
            return BOOL
        return _named("Instant")  # now

    def _check_spawn_actor(self, pairs, expr):
        """`spawn_actor(capacity: N, init: S, handler)` (actors.md §2/§3):
        capacity is a comptime-constant positive i64, the call must be
        inside `scope{}`, and the handler `Fn(S, M) -> Result<(S,
        Option<R>), E>` determines `ActorRef<M, R, E>`."""
        slots = ("capacity", "init", "handler")
        filled: dict = {}
        for label, node in pairs:
            if label is not None:
                if label not in slots:
                    self._diag("UNKNOWN_NAME",
                               f"spawn_actor has no labelled argument "
                               f"{label!r}", node)
                    self._check_expr(node)
                    continue
                slot = label
            else:
                slot = next((s for s in slots if s not in filled), None)
                if slot is None:
                    self._diag("ARITY",
                               "spawn_actor takes capacity, init, handler",
                               expr)
                    self._check_expr(node)
                    continue
            if slot in filled:
                self._diag("ARITY",
                           f"spawn_actor argument {slot!r} given twice", node)
                self._check_expr(node)
                continue
            filled[slot] = node
        missing = [s for s in slots if s not in filled]
        if missing:
            self._diag("ARITY",
                       f"spawn_actor requires capacity:, init: and a "
                       f"handler (missing: {', '.join(missing)})", expr)
        if self._scope_depth == 0:
            self._diag("TYPE_MISMATCH",
                       "spawn_actor must be called inside scope{} "
                       "(actors.md §2; refs are scope-bound)", expr)
        self._inferred.add("ThreadSpawn")
        if "capacity" in filled:
            cnode = filled["capacity"]
            cty = self._check_expr(cnode, INT)
            if not _unifies(cty, INT):
                self._diag("TYPE_MISMATCH",
                           f"actor capacity must be i64, got {cty}", cnode)
            c = _const_int_value(cnode)
            if c is None:
                self._diag("TYPE_MISMATCH",
                           "actor capacity must be a comptime-constant "
                           "positive integer (actors.md §3)", cnode)
            elif c < 1:
                self._diag("TYPE_MISMATCH",
                           f"actor capacity must be > 0, got literal {c} "
                           f"(actors.md §3)", cnode)
        init_ty = self._check_expr(filled["init"]) if "init" in filled \
            else UNKNOWN
        m_ty = r_ty = e_ty = UNKNOWN
        if "handler" in filled:
            hnode = filled["handler"]
            hs = None
            if isinstance(hnode, A.Var) and self._lookup(hnode.name) is None:
                hs = self.sigs.get(hnode.name)
                if hs is None:
                    self._diag("UNKNOWN_NAME",
                               f"spawn_actor handler {hnode.name!r} is not "
                               f"a known function", hnode)
            else:
                self._check_expr(hnode)
                self._diag("TYPE_MISMATCH",
                           "spawn_actor handler must be a function item",
                           hnode)
            if hs is not None:
                if len(hs.params) != 2:
                    self._diag("ARITY",
                               "actor handler takes (state, message)",
                               hnode)
                else:
                    if "init" in filled and not _unifies(init_ty,
                                                         hs.params[0][2]):
                        self._diag("TYPE_MISMATCH",
                                   f"spawn_actor init type {init_ty} != "
                                   f"handler state type {hs.params[0][2]}",
                                   filled["init"])
                    m_ty = hs.params[1][2]
                ret = hs.ret
                if ret.kind == "result" and len(ret.args) == 2 \
                        and ret.args[0].kind == "tuple" \
                        and len(ret.args[0].args) == 2:
                    reply = ret.args[0].args[1]
                    r_ty = reply.args[0] if reply.kind == "option" \
                        and reply.args else UNKNOWN
                    e_ty = ret.args[1]
                else:
                    self._diag("TYPE_MISMATCH",
                               "actor handler must return "
                               "Result<(S, Option<R>), E> (actors.md §5)",
                               hnode)
        return _result(_named("ActorRef", (m_ty, r_ty, e_ty)),
                       _named("SpawnError"))

    def _check_actor_call(self, name, expr, exp):
        """Function-form actor ops (actors.md §2): `post`/`send` ->
        Result<Unit, PostError/SendError>, `ask` ->
        Result<R, AskError<E>>, `stop` -> Unit; all charge `sync`."""
        pairs = self._arg_pairs(expr.args)
        positional = []
        for label, node in pairs:
            if label is not None:
                self._diag("UNKNOWN_NAME",
                           f"{name} takes positional arguments, not "
                           f"labelled {label!r}", node)
                positional.append(node)
            else:
                positional.append(node)
        want = 1 if name == "stop" else 2
        if len(positional) != want:
            for a in positional:
                self._check_expr(a)
            self._diag("ARITY",
                       f"{name} takes {want} argument(s), got "
                       f"{len(positional)}", expr)
            parts = (UNKNOWN, UNKNOWN, UNKNOWN)
            return self._actor_finish(name, parts, None, expr)
        ref_base = self._method_base_ty(self._check_expr(positional[0]))
        parts = self._actor_parts(ref_base)
        if ref_base.kind == "named" and ref_base.name == "ActorRef":
            pass
        elif ref_base.kind in ("unknown", "param"):
            pass  # recovery: do not cascade
        else:
            self._diag("TYPE_MISMATCH",
                       f"{name} requires an ActorRef, got {ref_base}",
                       positional[0])
        if name == "stop":
            return self._actor_finish(name, parts, None, expr)
        m_ty = parts[0]
        msg_ty = self._check_expr(positional[1], m_ty)
        if not _unifies(msg_ty, m_ty):
            self._diag("TYPE_MISMATCH",
                       f"{name} message type {msg_ty} != actor message "
                       f"type {m_ty} (actors.md §2)", positional[1])
        return self._actor_finish(name, parts, msg_ty, expr)

    def _call_closure_ty(self, cty: Ty, expr, callee):
        """Call a pipe-closure value: args checked against its declared /
        inferred param types, result is its body type."""
        pairs = self._arg_pairs(expr.args)
        params = cty.args[:-1] if len(cty.args) >= 1 else ()
        ret = cty.args[-1] if cty.args else UNKNOWN
        if len(pairs) != len(params):
            for _l, a in pairs:
                self._check_expr(a)
            self._diag("ARITY",
                       f"closure takes {len(params)} argument(s), got "
                       f"{len(pairs)}", expr)
            return ret
        for (_l, anode), pty in zip(pairs, params):
            aty = self._check_expr(anode, pty)
            if pty.kind != "unknown" and not _unifies(aty, pty):
                self._diag("TYPE_MISMATCH",
                           f"closure argument type {aty} != {pty}", anode)
        return ret

    def _type_args_of_call(self, expr, callee):
        targs = list(getattr(expr, "type_args", []) or [])
        if not targs:
            targs = list(getattr(callee, "type_args", []) or [])
        return targs

    def _call_user_sig(self, name, expr, pairs, exp):
        sig = self.sigs[name]
        # Explicit turbofish/square type args seed the generic env first
        # (`is_rect<Rect>()`, `f<i64>(x)`); inference from args fills the rest.
        seed_env: dict = {}
        targs = self._type_args_of_call(expr, expr.callee)
        if targs and sig.generics:
            if len(targs) != len(sig.generics):
                self._diag("TYPE_MISMATCH",
                           f"{name} takes {len(sig.generics)} type "
                           f"argument(s), got {len(targs)}", expr)
            for gname, targ in zip(sig.generics, targs):
                seed_env[gname] = self._ty_of(targ)
        exp_params = [_subst_ty(pty, seed_env, unknown_unbound=True)
                      if seed_env else pty for _n, _m, pty in sig.params]
        if any(label is not None for label, _a in pairs):
            arg_tys = self._check_labelled_args(sig, name, pairs, expr)
        else:
            arg_tys = [self._check_expr(a, exp_params[i] if i < len(exp_params) else None)
                       for i, (_l, a) in enumerate(pairs)]
        env: dict = {}
        ret = self._finish_call(sig, name, arg_tys, expr, env, dict(seed_env))
        if exp is not None and _unifies(ret, exp) and ret.kind == "unknown":
            return exp
        return ret

    def _check_associated_builtin(self, head, last, pairs, expr):
        """Builtin associated-call registry for `Head::name(..)` path
        calls (mirroring oracle `_eval_path_call`): Duration ctors,
        Timer::after, RetryBudget::new, Instant::resolution. Returns
        None when (head, last) is not a builtin association."""
        duration = _named("Duration")
        nodes = []
        for label, anode in pairs:
            if label is not None:
                self._diag("UNKNOWN_NAME",
                           f"{head}::{last} takes positional arguments, "
                           f"not labelled {label!r}", anode)
            nodes.append(anode)

        def want_ty(node, want, what):
            aty = self._method_base_ty(self._check_expr(node, want))
            if not _unifies(aty, want):
                self._diag("TYPE_MISMATCH",
                           f"{head}::{last} {what} type {aty} != {want}",
                           node)
            return aty

        def arity(want_n, ret):
            if len(nodes) != want_n:
                for a in nodes:
                    self._check_expr(a)
                self._diag("ARITY",
                           f"{head}::{last} takes {want_n} argument(s), "
                           f"got {len(nodes)}", expr)
                return True
            return False

        if head == "Duration" and last in ("millis_const", "from_millis",
                                           "from_nanos"):
            ret = duration if last == "millis_const" \
                else _result(duration, _named("TimeError"))
            if arity(1, ret):
                return ret
            want_ty(nodes[0], INT, "argument")
            if last == "millis_const":
                c = _const_int_value(nodes[0])
                if c is not None and (c < 0 or c > _I64_MAX // 1_000_000):
                    self._diag("TYPE_MISMATCH",
                               f"Duration::millis_const({c}) is not a "
                               f"representable constant duration", nodes[0])
            return ret
        if head == "Timer" and last == "after":
            ret = _result(_named("Timer"), _named("TimerError"))
            if arity(1, ret):
                self._inferred.add("ClockRead")
                return ret
            want_ty(nodes[0], duration, "delay")
            self._inferred.add("ClockRead")
            return ret
        if head == "RetryBudget" and last == "new":
            ret = _result(_named("RetryBudget"),
                          _named("RetryError", (UNIT,)))
            if arity(3, ret):
                return ret
            aty = self._check_expr(nodes[0], INT)
            if not _unifies(aty, INT):
                self._diag("TYPE_MISMATCH",
                           f"RetryBudget::new attempts must be i64, "
                           f"got {aty}", nodes[0])
            c = _const_int_value(nodes[0])
            if c is not None and c < 1:
                self._diag("TYPE_MISMATCH",
                           f"RetryBudget::new max_attempts must be >= 1, "
                           f"got literal {c} (timers.md TC-R1, NOVA-T004)",
                           nodes[0])
            want_ty(nodes[1], duration, "window")
            want_ty(nodes[2], _named("Backoff"), "backoff")
            return ret
        if head == "Instant" and last == "resolution":
            if arity(0, duration):
                self._inferred.add("ClockRead")
                return duration
            self._inferred.add("ClockRead")
            return duration
        return None

    def _check_path_call(self, segments, expr, pairs, exp):
        """`a::b::f(..)` path calls: builtin associations, inherent
        impl associated fns, qualified enum ctors, and (for 3+
        segments) module-path user fns by last segment."""
        nodes = [a for _l, a in pairs]
        if len(segments) == 2:
            head, last = segments
            builtin = self._check_associated_builtin(head, last, pairs, expr)
            if builtin is not None:
                return builtin
            found = self.methods.get((head, last))
            if found is not None:
                impl, decl, sig = found
                if getattr(decl, "has_receiver", False):
                    for a in nodes:
                        self._check_expr(a)
                    self._diag("TYPE_MISMATCH",
                               f"{head}::{last} is a method (takes self); "
                               f"call it on a value", expr)
                    return UNKNOWN
                env: dict = {}
                _capture_ty(impl.self_template,
                            _named(head, tuple(UNKNOWN for _ in
                                               impl.self_template.args)),
                            env)
                exp_params = [_subst_ty(pty, env)
                              for _n, _m, pty in sig.params]
                arg_tys = [self._check_expr(
                    a, exp_params[i] if i < len(exp_params) else None)
                    for i, a in enumerate(nodes)]
                return self._finish_call(sig, f"{head}::{last}", arg_tys,
                                         expr, env, dict(env))
            if last[:1].isupper():
                for label, _a in pairs:
                    if label is not None:
                        self._diag("UNKNOWN_NAME",
                                   f"{head}::{last} takes positional "
                                   f"arguments, not labelled {label!r}", _a)
                return self._check_qualified_ctor(head, last, nodes, expr, exp)
            for a in nodes:
                self._check_expr(a)
            self._diag("UNKNOWN_NAME",
                       f"path call {head}::{last}(...) is not supported "
                       f"in this subset", expr.callee)
            return UNKNOWN
        last = segments[-1]
        if last in self.sigs and self._lookup(last) is None:
            return self._call_user_sig(last, expr, pairs, exp)
        for a in nodes:
            self._check_expr(a)
        self._diag("UNKNOWN_NAME",
                   f"path call {'::'.join(segments)}(...) is not supported "
                   f"in this subset", expr.callee)
        return UNKNOWN

    def _check_call(self, expr: A.Call, expected=None) -> Ty:
        callee = expr.callee
        exp = self._deref_ty(expected) if expected is not None else None
        # m(...) style method calls: h.join(), x.recv(), p.area(), c.get()
        if isinstance(callee, A.Field):
            if self._is_qualified_ctor_head(callee):
                nodes = []
                for label, anode in self._arg_pairs(expr.args):
                    if label is not None:
                        self._diag("UNKNOWN_NAME",
                                   f"qualified constructor takes positional "
                                   f"arguments, not labelled {label!r}", anode)
                    nodes.append(anode)
                return self._check_qualified_ctor(
                    callee.base.name, callee.name, nodes, expr, exp)
            base_ty = self._check_expr(callee.base)
            head_ty = self._deref_ty(base_ty)
            if callee.name in ("erased", "type_id"):
                handled = self._check_erasure_method(base_ty, callee.name,
                                                     expr, callee)
                if handled is not None:
                    return handled
            if self._is_erased_ty(base_ty):
                for _l, a in self._arg_pairs(expr.args):
                    self._check_expr(a)
                self._diag("E-DYN005",
                           f"method {callee.name!r} on Erased (erased "
                           f"values expose only casts / type_id(); "
                           f"E-DYN005)", callee)
                return UNKNOWN
            if head_ty.kind == "dyn":
                return self._check_dyn_method(head_ty, base_ty, callee,
                                              expr)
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
        if isinstance(callee, A.Closure):
            cty = self._check_expr(callee)
            return self._call_closure_ty(cty, expr, callee)
        if not isinstance(callee, A.Var):
            self._check_expr(callee)
            for _l, a in self._arg_pairs(expr.args):
                self._check_expr(a)
            self._diag("TYPE_MISMATCH", "only named functions can be called in this subset", expr)
            return UNKNOWN
        name = callee.name
        pairs = self._arg_pairs(expr.args)
        segments = tuple(getattr(callee, "segments", ()) or ())
        if len(segments) >= 2:
            return self._check_path_call(segments, expr, pairs, exp)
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
        # A pipe-closure value is callable through its Ty; other values
        # are not functions in this subset.
        bind = self._lookup(name)
        if bind is not None:
            if bind.ty.kind == "closure":
                return self._call_closure_ty(bind.ty, expr, callee)
            self._diag("TYPE_MISMATCH", f"{name!r} is a value, not a function (subset)", expr)
            return UNKNOWN
        if name not in self.sigs:
            if name == "unsafe_cast":
                # DY-UNSAFE: no unchecked cast exists in v1 (E-DYN011).
                for _l, a in pairs:
                    self._check_expr(a)
                self._diag("E-DYN011",
                           "`unsafe_cast` is unavailable in v1: every "
                           "downcast is checked (E-DYN011)", expr)
                targs = self._type_args_of_call(expr, callee)
                return self._ty_of(targs[0]) if targs else UNKNOWN
            if name == "type_id":
                # DY-ID: `type_id<T>() -> TypeId`; a value argument or a
                # missing type argument is a form misuse (E-DYN012).
                for _l, a in pairs:
                    self._check_expr(a)
                if pairs:
                    self._diag("E-DYN012",
                               "`type_id` takes no value argument (write "
                               "`type_id<T>()`; E-DYN012)", expr)
                targs = self._type_args_of_call(expr, callee)
                if len(targs) != 1:
                    self._diag("E-DYN012",
                               "`type_id<T>()` needs exactly one type "
                               "argument (E-DYN012)", expr)
                    return _named("TypeId")
                self._ty_of(targs[0])  # validate/resolve the nominal type
                return _named("TypeId")
            if name == "reflect":
                # DY-REFL: `reflect<T>()` is comptime-only static info.
                for _l, a in pairs:
                    self._check_expr(a)
                if not self._comptime_ctx:
                    self._diag("E-DYN010",
                               "`reflect<T>` outside a `comptime fn` is "
                               "runtime reflection (E-DYN010)", expr)
                if pairs:
                    self._diag("ARITY",
                               f"reflect takes no value arguments, got "
                               f"{len(pairs)}", expr)
                targs = self._type_args_of_call(expr, callee)
                if len(targs) != 1:
                    self._diag("TYPE_MISMATCH",
                               "`reflect<T>()` needs exactly one type "
                               "argument", expr)
                    return Ty("reflect", (UNKNOWN,))
                return Ty("reflect", (self._ty_of(targs[0]),))
            if name == "spawn_actor":
                return self._check_spawn_actor(pairs, expr)
            if name in ("post", "ask", "stop"):
                return self._check_actor_call(name, expr, exp)
            if name == "send":
                # `send` is overloaded: actor send when the first
                # argument is an ActorRef, chan send (inherent
                # Suspend+sync) otherwise. The ref argument is checked
                # exactly once here.
                positional = [a for _l, a in pairs]
                if positional:
                    ref_base = self._method_base_ty(
                        self._check_expr(positional[0]))
                    if ref_base.kind == "named" \
                            and ref_base.name == "ActorRef":
                        parts = self._actor_parts(ref_base)
                        if len(positional) != 2:
                            for a in positional[1:]:
                                self._check_expr(a)
                            self._diag("ARITY",
                                       f"send takes 2 arguments, got "
                                       f"{len(positional)}", expr)
                            return self._actor_finish("send", parts, None,
                                                      expr)
                        msg_ty = self._check_expr(positional[1], parts[0])
                        if not _unifies(msg_ty, parts[0]):
                            self._diag("TYPE_MISMATCH",
                                       f"send message type {msg_ty} != "
                                       f"actor message type {parts[0]} "
                                       f"(actors.md §2)", positional[1])
                        return self._actor_finish("send", parts, msg_ty, expr)
                    self._inferred |= INHERENT_EFFECTS["send"]
                    for a in positional[1:]:
                        self._check_expr(a)
                    return UNKNOWN
                self._inferred |= INHERENT_EFFECTS["send"]
                self._diag("ARITY", "send takes 2 arguments, got 0", expr)
                return UNKNOWN
            if name in INHERENT_EFFECTS:
                # still need arg types checked (inner diagnostics/effects)
                arg_tys = [self._check_expr(a) for _l, a in pairs]
                self._inferred |= INHERENT_EFFECTS[name]
                if name == "sleep" and arg_tys:
                    # sleep(Duration) is the timer checkpoint form:
                    # Result<Unit, CancelError>, ClockRead + Suspend.
                    dty = self._method_base_ty(arg_tys[0])
                    if dty.kind == "named" and dty.name == "Duration":
                        self._inferred.add("ClockRead")
                        return _result(UNIT, _named("CancelError"))
                    return UNIT
                if name == "print":
                    # print requires Display (spec/text.md TX-DISP);
                    # Bytes/[u8] do not implement it. A StrLit argument
                    # was already hole-checked by _check_expr above, so
                    # only a direct Bytes value is diagnosed here.
                    for (_label, anode), aty in zip(pairs, arg_tys):
                        if self._is_bytes_ty(aty):
                            self._diag_no_display(anode, "printing")
                        elif self._is_erased_ty(aty):
                            self._diag("E-DYN005",
                                       "Erased has no Display (only casts / "
                                       "type_id() are permitted; E-DYN005)",
                                       anode)
                return UNKNOWN if name in ("recv", "send") else UNIT
            builtin_ty = self._builtin_call_ty(name, expr, exp)
            if builtin_ty is not None:
                return builtin_ty
            self._diag("UNKNOWN_NAME", f"call to unbound function {name!r}", callee)
            return UNKNOWN
        return self._call_user_sig(name, expr, pairs, exp)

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

    def _check_trailing_call(self, expr: A.TrailingCall, expected=None) -> Ty:
        """Basic typecheck of `timeout(d) { body }` / `retry(budget:) {
        body }` / `every(...) { |tick| body }` (spec/timers.md §4-§6).
        The body is checked like a closure body: its own `return`s are
        checked against the construct's body result type (swapped in
        for the enclosing fn's), while effects propagate to the
        enclosing fn. Whole-construct results: timeout ->
        Result<T, TimeoutError<E>>, retry -> Result<T, RetryError<E>>,
        every -> Result<Unit, PeriodicError<E>> (T/E inferred from a
        Result tail when present, else unknown in this skeleton)."""
        name = expr.name
        pairs = self._arg_pairs(expr.args)
        by_label: dict = {}
        positional = []
        for label, node in pairs:
            if label is None:
                positional.append(node)
            elif label not in by_label:
                by_label[label] = node
            else:
                self._diag("UNKNOWN_NAME",
                           f"{name} argument {label!r} given twice", node)
                self._check_expr(node)
        duration = _named("Duration")

        def want_duration(node, what):
            aty = self._method_base_ty(self._check_expr(node, duration))
            if not _unifies(aty, duration):
                self._diag("TYPE_MISMATCH",
                           f"{what} must be Duration, got {aty}", node)

        if name == "timeout":
            if len(positional) != 1:
                for a in positional:
                    self._check_expr(a)
                self._diag("ARITY",
                           "timeout takes 1 Duration argument", expr)
            else:
                want_duration(positional[0], "timeout duration")
            for node in by_label.values():
                self._diag("UNKNOWN_NAME",
                           "timeout takes a positional Duration, not "
                           "labelled arguments", node)
                self._check_expr(node)
            self._inferred.add("ClockRead")
            body_ret = _result(UNKNOWN, UNKNOWN)
            err_ty = _named("TimeoutError", (UNKNOWN,))
        elif name == "retry":
            for a in positional:
                self._check_expr(a)
            for label in list(by_label):
                if label != "budget":
                    self._diag("UNKNOWN_NAME",
                               f"retry has no labelled argument {label!r}",
                               by_label[label])
                    self._check_expr(by_label.pop(label))
            if "budget" not in by_label:
                self._diag("ARITY", "retry requires a budget: argument", expr)
            else:
                bty = self._method_base_ty(
                    self._check_expr(by_label["budget"],
                                     _named("RetryBudget")))
                if not _unifies(bty, _named("RetryBudget")):
                    self._diag("TYPE_MISMATCH",
                               f"retry budget must be RetryBudget, got {bty}",
                               by_label["budget"])
            self._inferred.add("ClockRead")
            body_ret = _result(UNKNOWN, UNKNOWN)
            err_ty = _named("RetryError", (UNKNOWN,))
        else:  # every
            for a in positional:
                self._check_expr(a)
            for label in list(by_label):
                if label not in ("start", "period", "policy"):
                    self._diag("UNKNOWN_NAME",
                               f"every has no labelled argument {label!r}",
                               by_label[label])
                    self._check_expr(by_label.pop(label))
            missing = [s for s in ("start", "period", "policy")
                       if s not in by_label]
            if missing:
                self._diag("ARITY",
                           f"every requires start:, period: and policy: "
                           f"(missing: {', '.join(missing)}; "
                           f"timers.md TC-P3 has no default policy)",
                           expr)
            if "start" in by_label:
                sty = self._method_base_ty(
                    self._check_expr(by_label["start"], _named("Instant")))
                if not _unifies(sty, _named("Instant")):
                    self._diag("TYPE_MISMATCH",
                               f"every start must be Instant, got {sty}",
                               by_label["start"])
            if "period" in by_label:
                want_duration(by_label["period"], "every period")
            if "policy" in by_label:
                self._check_expr(by_label["policy"],
                                 _named("OverrunPolicy"))
            self._inferred |= {"ClockRead", "Suspend"}
            body_ret = _result(UNIT, UNKNOWN)
            err_ty = _named("PeriodicError", (UNKNOWN,))
        saved_ret, saved_name = self._ret_ty, self._fn_name
        self._ret_ty, self._fn_name = body_ret, f"{name}{{...}}"
        try:
            if expr.params:
                # `every` binds its tick; `retry` pipe params are
                # attempt values this skeleton leaves untyped.
                tick_ty = _named("Tick") if name == "every" else UNKNOWN
                bind_scope = {p: _Binding(tick_ty, False)
                              for p in expr.params}
                self.scopes.append(bind_scope)
                try:
                    body_ty = self._check_block(expr.body, body_ret)
                finally:
                    self.scopes.pop()
            else:
                body_ty = self._check_block(expr.body, body_ret)
        finally:
            self._ret_ty, self._fn_name = saved_ret, saved_name
        if name == "every":
            return _result(UNIT, err_ty)
        ok_ty, err_inner = UNKNOWN, UNKNOWN
        if body_ty.kind == "result" and len(body_ty.args) == 2:
            ok_ty, err_inner = body_ty.args
            if err_ty.name == "TimeoutError":
                err_ty = _named("TimeoutError", (err_inner,))
            elif err_ty.name == "RetryError":
                err_ty = _named("RetryError", (err_inner,))
        return _result(ok_ty, err_ty)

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
            # Skeleton leniency: stdlib actor/timer error enums have no
            # From conversions modelled yet, so `?` on them is accepted
            # at this basic level (their precise Result types above
            # still pin payloads); user error types keep the strict rule.
            err = ty.args[1]
            builtin_err = err.kind == "named" and err.name in (
                "SpawnError", "PostError", "SendError", "AskError",
                "CancelError", "TimeoutError", "RetryError", "TimerError",
                "WatchdogError", "TimeError", "PeriodicError")
            if not builtin_err:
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

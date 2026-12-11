"""Minimal type/effect/borrow checker skeleton for the Nova subset.

Scope (deliberately small, see README.md for the full contract):
  * Types: ints (all i*/u* widths collapse to `i64`-kind), Bool, str, Unit,
    tuples, Result<T,E> with Ok/Err/`?`/`fail`, &T / &mut T, Handle<T>.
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
    kind: str = "unknown"   # unknown|int|bool|str|unit|tuple|result|ref|handle
    args: tuple = ()        # result:(ok,err) ref:(inner,) handle:(T,) tuple:elems
    mutable: bool = False   # refs only

    def __str__(self):
        if self.kind == "ref":
            return f"&{'mut ' if self.mutable else ''}{self.args[0]}"
        if self.kind == "result":
            return f"Result<{self.args[0]}, {self.args[1]}>"
        if self.kind == "handle":
            return f"Handle<{self.args[0]}>"
        if self.kind == "tuple":
            return "(" + ", ".join(str(a) for a in self.args) + ")"
        return {"int": "i64", "bool": "Bool", "str": "str",
                "unit": "Unit"}.get(self.kind, self.kind)


UNKNOWN = Ty()
INT, BOOL, STR, UNIT = Ty("int"), Ty("bool"), Ty("str"), Ty("unit")


def _ref(mutable: bool, inner: Ty) -> Ty:
    return Ty("ref", (inner,), mutable)


def _result(ok: Ty, err: Ty) -> Ty:
    return Ty("result", (ok, err))


def _unifies(a: Ty, b: Ty) -> bool:
    if a.kind == "unknown" or b.kind == "unknown":
        return True
    if a.kind != b.kind:
        return False
    if a.kind == "ref" and a.mutable != b.mutable:
        return False
    if len(a.args) != len(b.args):
        return False
    return all(_unifies(x, y) for x, y in zip(a.args, b.args))


_INT_NAMES = {"i8", "i16", "i32", "i64", "i128", "u8", "u16", "u32", "u64", "u128"}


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


class Checker:
    def __init__(self):
        self.diags: list[Diagnostic] = []
        self.sigs: dict[str, _Sig] = {}
        self.scopes: list[dict[str, _Binding]] = []
        self.borrows: dict[str, list[tuple[bool, str]]] = {}  # root -> [(exclusive, holder)]
        self._temps: list[tuple[str, bool]] = []              # (root, exclusive) stmt temporaries
        self._loop_depth = 0
        self._fn_name = ""
        self._ret_ty: Ty = UNIT
        self._declared: frozenset = frozenset()
        self._inferred: set = set()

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
    def _ty_of(self, texpr) -> Ty:
        if texpr is None:
            return UNIT
        if isinstance(texpr, A.RefType):
            return _ref(texpr.mutable, self._ty_of(texpr.inner))
        if isinstance(texpr, A.TupleType):
            if not texpr.elems:
                return UNIT
            return Ty("tuple", tuple(self._ty_of(e) for e in texpr.elems))
        if isinstance(texpr, A.PathType):
            name = texpr.name
            if name in _INT_NAMES:
                return INT
            if name in ("Bool", "bool"):
                return BOOL
            if name == "str":
                return STR
            if name == "Unit":
                return UNIT
            if name == "Result" and len(texpr.args) == 2:
                return _result(self._ty_of(texpr.args[0]), self._ty_of(texpr.args[1]))
            if name == "Handle" and len(texpr.args) == 1:
                return Ty("handle", (self._ty_of(texpr.args[0]),))
            if name in ("Result", "Handle"):
                self._diag("TYPE_MISMATCH",
                           f"{name} takes {'2' if name == 'Result' else '1'} type argument(s)", texpr)
                return UNKNOWN
            self._diag("UNKNOWN_TYPE", f"unknown type {name!r} (outside checker subset)", texpr)
            return UNKNOWN
        return UNKNOWN

    # -- entry point --
    def check_program(self, decls) -> list[Diagnostic]:
        checked = []
        for d in decls:  # signatures first: forward refs + recursion work
            if d.name in self.sigs:
                self._diag("DUPLICATE_FN", f"fn {d.name!r} defined twice", d)
                continue
            params = [(p.name, p.mutable, self._ty_of(p.ty)) for p in d.params]
            for atom in sorted(set(d.effects)):
                if atom not in KNOWN_EFFECTS:
                    self._diag("UNKNOWN_EFFECT",
                               f"effect {atom!r} is not in the closed atom set "
                               f"(GRAMMAR.md §3.2)", d)
            self.sigs[d.name] = _Sig(params, self._ty_of(d.ret),
                                     frozenset(a for a in d.effects if a in KNOWN_EFFECTS))
            checked.append(d)
        # Only the first decl per name is checked: a duplicate's body was
        # already rejected above, and checking it against the first decl's
        # signature would mask/fabricate its effect diagnostics.
        for d in checked:
            self._check_fn(d)
        return self.diags

    def _check_fn(self, decl: A.FnDecl):
        sig = self.sigs[decl.name]
        self._fn_name, self._ret_ty = decl.name, sig.ret
        self._declared, self._inferred = sig.effects, set()
        self.scopes = [{name: _Binding(ty, mutable) for name, mutable, ty in sig.params}]
        self.borrows, self._temps, self._loop_depth = {}, [], 0
        body_ty = self._check_block(decl.body)
        if decl.body.tail is not None:
            if not _unifies(body_ty, sig.ret):
                self._diag("RETURN_MISMATCH",
                           f"fn {decl.name!r} tail has type {body_ty}, expected {sig.ret}",
                           decl.body)
        elif sig.ret.kind != "unit" and not self._block_diverges(decl.body):
            self._diag("RETURN_MISMATCH",
                       f"fn {decl.name!r} returns {sig.ret} but its body has no "
                       f"tail value and does not end in return/fail", decl.body)
        for atom in sorted(self._inferred - self._declared):
            self._diag("MISSING_EFFECT",
                       f"fn {decl.name!r} uses effect {atom!r} but its signature "
                       f"declares !{{{', '.join(sorted(self._declared))}}} -- "
                       f"add {atom} to the effect set", decl)
        self.scopes = []

    def _block_diverges(self, block) -> bool:
        if block is None or not block.stmts:
            return False
        last = block.stmts[-1]
        if isinstance(last, (A.Return, A.Fail)):
            return True
        if isinstance(last, A.ExprStmt) and isinstance(last.expr, A.If) and last.expr.else_body is not None:
            e = last.expr
            other = e.else_body
            return self._block_diverges(e.then_body) and (
                self._block_diverges(other) if isinstance(other, A.BlockStmt) else False)
        return False

    # -- blocks / statements --
    def _check_block(self, block: A.BlockStmt) -> Ty:
        if block is None:
            return UNIT
        self.scopes.append({})
        snap = self._borrow_snapshot()
        try:
            for stmt in block.stmts:
                self._check_stmt(stmt)
            return self._check_expr(block.tail) if block.tail is not None else UNIT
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
        elif isinstance(stmt, A.Return):
            ty = self._check_expr(stmt.value) if stmt.value is not None else UNIT
            if not _unifies(ty, self._ret_ty):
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
        if isinstance(stmt.value, A.Borrow):
            ty = self._check_borrow(stmt.value, holder=stmt.name)
        else:
            ty = self._check_expr(stmt.value)
        if stmt.ty is not None:
            want = self._ty_of(stmt.ty)
            if not _unifies(ty, want):
                self._diag("TYPE_MISMATCH",
                           f"let {stmt.name!r}: initializer type {ty} != annotated {want}",
                           stmt)
            ty = want if want.kind != "unknown" else ty
        self.scopes[-1][stmt.name] = _Binding(ty, stmt.mutable)

    def _check_assign(self, stmt: A.Assign):
        value_ty = self._check_expr(stmt.value)
        place = stmt.place
        if isinstance(place, A.Var):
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
        elif isinstance(place, A.Unary) and place.op == "*" and isinstance(place.operand, A.Var):
            holder = place.operand
            bind = self._lookup(holder.name)
            if bind is None:
                self._diag("UNKNOWN_NAME", f"unbound name {holder.name!r}", holder)
                return
            if bind.ty.kind != "ref":
                self._diag("TYPE_MISMATCH",
                           f"cannot assign through {holder.name!r}: type {bind.ty} is not a reference",
                           place)
                return
            if not bind.ty.mutable:
                self._diag("IMMUTABLE_ASSIGN",
                           f"cannot assign through shared reference {holder.name!r} (need &mut)", place)
                return
            if not _unifies(value_ty, bind.ty.args[0]):
                self._diag("TYPE_MISMATCH",
                           f"assignment through *{holder.name} type {value_ty} != {bind.ty.args[0]}",
                           stmt)
        else:
            self._diag("TYPE_MISMATCH", "unsupported assignment place (subset: `x` or `*r`)", stmt)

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

    # -- expressions --
    def _check_expr(self, expr) -> Ty:
        if expr is None:
            return UNIT
        if isinstance(expr, A.IntLit):
            return INT
        if isinstance(expr, A.StrLit):
            return STR
        if isinstance(expr, A.BoolLit):
            return BOOL
        if isinstance(expr, A.UnitLit):
            return UNIT
        if isinstance(expr, A.TupleExpr):
            return Ty("tuple", tuple(self._check_expr(e) for e in expr.elems))
        if isinstance(expr, A.Var):
            return self._check_var(expr)
        if isinstance(expr, A.Borrow):
            return self._check_borrow(expr, holder=None)
        if isinstance(expr, A.Unary):
            return self._check_unary(expr)
        if isinstance(expr, A.Binary):
            return self._check_binary(expr)
        if isinstance(expr, A.Call):
            return self._check_call(expr)
        if isinstance(expr, A.Field):
            self._check_expr(expr.base)
            return UNKNOWN  # bare field/method value: outside subset
        if isinstance(expr, A.Try):
            return self._check_try(expr)
        if isinstance(expr, A.If):
            return self._check_if(expr)
        if isinstance(expr, A.Scope):
            self._inferred |= SCOPE_EFFECTS
            return self._check_block(expr.body)
        if isinstance(expr, A.Spawn):
            self._inferred |= SPAWN_EFFECTS
            self._check_block(expr.body)
            return UNKNOWN  # Handle<T>: payload type not tracked (skeleton)
        if isinstance(expr, A.BlockExpr):
            return self._check_block(expr.block)
        self._diag("TYPE_MISMATCH", f"unsupported expression {type(expr).__name__}", expr)
        return UNKNOWN

    def _check_var(self, expr: A.Var) -> Ty:
        bind = self._lookup(expr.name)
        if bind is None:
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
        if not (_unifies(lt, INT) and _unifies(rt, INT)):
            self._diag("TYPE_MISMATCH", f"'{op}' needs i64 operands, got {lt} and {rt}", expr)
        return INT

    def _check_call(self, expr: A.Call) -> Ty:
        callee = expr.callee
        # h.join() / h.recv() style method calls
        if isinstance(callee, A.Field):
            base_ty = self._check_expr(callee.base)
            arg_tys = [self._check_expr(a) for a in expr.args]
            if callee.name == "join":
                self._inferred |= JOIN_EFFECTS
                if base_ty.kind == "handle":
                    return base_ty.args[0]
                return UNKNOWN
            if callee.name in INHERENT_EFFECTS:
                self._inferred |= INHERENT_EFFECTS[callee.name]
                return UNKNOWN
            self._diag("UNKNOWN_NAME",
                       f"no method {callee.name!r} in checker subset (only .join())", callee)
            return UNKNOWN
        if not isinstance(callee, A.Var):
            self._check_expr(callee)
            for a in expr.args:
                self._check_expr(a)
            self._diag("TYPE_MISMATCH", "only named functions can be called in this subset", expr)
            return UNKNOWN
        name = callee.name
        arg_tys = [self._check_expr(a) for a in expr.args]
        if name == "Ok":
            if len(arg_tys) != 1:
                self._diag("ARITY", f"Ok takes 1 argument, got {len(arg_tys)}", expr)
                return _result(UNKNOWN, UNKNOWN)
            return _result(arg_tys[0], UNKNOWN)
        if name == "Err":
            if len(arg_tys) != 1:
                self._diag("ARITY", f"Err takes 1 argument, got {len(arg_tys)}", expr)
                return _result(UNKNOWN, UNKNOWN)
            return _result(UNKNOWN, arg_tys[0])
        # A local/param binding shadows any fn of the same name: calling it
        # is calling a value, not the fn, so it must not charge the fn's
        # declared effects (name resolution precedes signature lookup).
        if self._lookup(name) is not None:
            self._diag("TYPE_MISMATCH", f"{name!r} is a value, not a function (subset)", expr)
            return UNKNOWN
        if name not in self.sigs:
            if name in INHERENT_EFFECTS:
                self._inferred |= INHERENT_EFFECTS[name]
                return UNKNOWN if name in ("recv", "send") else UNIT
            self._diag("UNKNOWN_NAME", f"call to unbound function {name!r}", callee)
            return UNKNOWN
        sig = self.sigs[name]
        if len(arg_tys) != len(sig.params):
            self._diag("ARITY",
                       f"{name} takes {len(sig.params)} argument(s), got {len(arg_tys)}", expr)
        else:
            for (pname, _pmut, pty), aty in zip(sig.params, arg_tys):
                if not _unifies(aty, pty):
                    self._diag("TYPE_MISMATCH",
                               f"argument {pname!r} of {name}: type {aty} != {pty}", expr)
        self._inferred |= sig.effects
        return sig.ret

    def _check_try(self, expr: A.Try) -> Ty:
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
        if not _unifies(ty.args[0], self._ret_ty.args[0]):
            self._diag("TYPE_MISMATCH",
                       f"`?` Ok type {ty.args[0]} != fn Ok type {self._ret_ty.args[0]}", expr)
        return ty.args[0]

    def _check_if(self, expr: A.If) -> Ty:
        self._check_cond(expr.cond, "if condition")
        then_ty = self._check_block(expr.then_body)
        if expr.else_body is None:
            return UNIT
        if isinstance(expr.else_body, A.If):
            else_ty = self._check_if(expr.else_body)
        else:
            else_ty = self._check_block(expr.else_body)
        if not _unifies(then_ty, else_ty):
            self._diag("TYPE_MISMATCH",
                       f"if branches disagree: {then_ty} vs {else_ty}", expr)
            return then_ty
        return then_ty


def check_program(decls) -> list[Diagnostic]:
    """Check parsed FnDecls. Returns [] when the program is valid."""
    return Checker().check_program(decls)

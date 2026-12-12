"""Recursive-descent parser for the checker subset.

Difference from oracle.parser: types and effect sets are KEPT, `?`/`fail`/
`&`/`&mut`/`*`/`scope`/`spawn`/`.join()` are parsed, and statement
termination is STRICT (GRAMMAR.md §4):

  * missing ';' after a simple statement  -> ParseError code SV201
  * lone ';' (empty statement)          -> ParseError code SV202
  * ';' after a block statement          -> ParseError code SV203

Missing-';' is therefore a parse-level error, never a checker Diagnostic:
check_source() raises ParseError before any type/effect/borrow checking.
"""
from __future__ import annotations
from . import ast_nodes as A
from .lexer import ParseError, Token, tokenize

I64_MIN, I64_MAX = -(2**63), 2**63 - 1


class Parser:
    def __init__(self, source: str):
        self.toks = tokenize(source)
        self.pos = 0
        # GRAMMAR.md §4: a struct literal must not be the outermost form of
        # an if/while/match condition. Set for exactly one _primary call.
        self._ban_struct_lit_once = False

    # -- token helpers --
    def peek(self, k=0):
        return self.toks[min(self.pos + k, len(self.toks) - 1)]

    def at(self, kind):
        return self.peek().kind == kind

    def eat(self, kind):
        if self.at(kind):
            self.pos += 1
            return True
        return False

    def expect(self, kind, code="SV205"):
        t = self.peek()
        if t.kind != kind:
            raise ParseError(f"expected {kind!r}, got {t.kind!r} ({t.text!r})",
                             t.line, t.col, code)
        self.pos += 1
        return t

    def error(self, msg, code="SV205"):
        t = self.peek()
        raise ParseError(msg, t.line, t.col, code)

    # `>>` lexes as one shift token, but at the end of nested type arguments
    # it closes two `<` generics (GRAMMAR.md §1). _eat_gt consumes one `>`
    # at a time, splitting `>>` and leaving a synthetic `>` for the outer type.
    def _at_gt(self):
        return self.peek().kind in (">", ">>")

    def _eat_gt(self):
        t = self.peek()
        if t.kind == ">":
            self.pos += 1
            return True
        if t.kind == ">>":
            self.toks[self.pos] = Token(">", ">", t.line, t.col + 1)
            return True
        return False

    def _expect_gt(self):
        if self._eat_gt():
            return
        t = self.peek()
        raise ParseError(f"expected '>', got {t.kind!r} ({t.text!r})",
                         t.line, t.col, "SV205")

    def _semi(self, what="statement"):
        """Require ';' after a simple statement (SV201). No ASI."""
        if self.eat(";"):
            return
        t = self.peek()
        raise ParseError(f"missing ';' after {what} (SV201: no ASI in Nova)",
                         t.line, t.col, "SV201")

    # -- program / declarations --
    def parse_program(self) -> list:
        decls = []
        while not self.at("EOF"):
            self.eat("pub")  # module-boundary visibility: parsed, dropped in this subset
            kind = self.peek().kind
            if kind == "comptime" and self.peek(1).kind == "fn":
                self.pos += 1  # `comptime fn` (DY-REFL context flag)
                decl = self.parse_fn()
                decl.comptime = True
            elif kind == "fn":
                decl = self.parse_fn()
            elif kind == "type":
                decl = self._parse_type_alias()
            elif kind == "struct":
                decl = self._parse_struct()
            elif kind == "enum":
                decl = self._parse_enum()
            elif kind == "trait":
                decl = self._parse_trait()
            elif kind == "impl":
                decl = self._parse_impl()
            else:
                t = self.peek()
                raise ParseError(
                    f"expected a declaration (fn/struct/enum/trait/impl/type), got "
                    f"{t.kind!r} ({t.text!r}); use/mod/const decls are "
                    f"outside the checker subset",
                    t.line, t.col, "SV205")
            decls.append(decl)
            if self.at(";"):
                tok = self.peek()
                raise ParseError("';' forbidden after a block declaration (SV203)",
                                 tok.line, tok.col, "SV203")
        return decls

    def parse_fn(self) -> A.FnDecl:
        self.eat("pub")
        decl = self._parse_fn_head()
        decl.body = self.parse_block()
        return decl

    def _parse_type_alias(self) -> A.TypeAliasDecl:
        """Top-level `type Name[<params>] = Target;` (DY-ID)."""
        kw = self.expect("type")
        name = self.expect("IDENT")
        generics = self._parse_generics()
        self.expect("=", "SV205")
        target = self.parse_type()
        self._semi("type alias declaration")
        return A.TypeAliasDecl(name.text, target, generics, kw.line, kw.col)

    def _parse_wcet_attr(self):
        """Consume an optional `wcet[Tier(budget: Duration::millis_const(N))]`
        fn attribute (spec/timers.md TC-V), returning (tier, budget_ms|None)
        or None. The tier/budget ride on the FnDecl; the checker enforces
        the acyclic-graph rule (TC-V1) over annotated fns."""
        if not (self.at("IDENT") and self.peek().text == "wcet"
                and self.peek(1).kind == "["):
            return None
        t = self.peek()
        self.pos += 1  # 'wcet'
        self.expect("[")
        toks = []
        depth = 1
        while depth:
            tok = self.peek()
            if tok.kind == "EOF":
                raise ParseError("unterminated wcet[...] attribute",
                                 t.line, t.col, "SV205")
            self.pos += 1
            if tok.kind in ("[", "("):
                depth += 1
            elif tok.kind in ("]", ")"):
                depth -= 1
                if depth == 0:
                    break
            toks.append(tok)
        tier = None
        for tok in toks:
            if tok.kind == "IDENT" and tok.text in ("Declared", "Verified",
                                                    "Unbounded"):
                tier = tok.text
                break
        budget = None
        for i, tok in enumerate(toks):
            if tok.kind == "IDENT" and tok.text == "millis_const" \
                    and i + 2 < len(toks) and toks[i + 1].kind == "(" \
                    and toks[i + 2].kind == "INT":
                budget = toks[i + 2].value
                break
        return (tier, budget)

    def _parse_effects(self):
        effects: list[str] = []
        has_effect_set = False
        if self.eat("!"):
            has_effect_set = True
            self.expect("{")
            while not self.at("}"):
                if self.at("EOF"):
                    self.error("unterminated effect set")
                effects.append(self.expect("IDENT").text)
                if not self.eat(","):
                    break
            self.expect("}")
        return effects, has_effect_set

    def _parse_bound_list(self):
        """`bound { '+' bound }` where a bound is a trait-ref path type.
        Fn-trait bounds are outside this subset (SV205 from parse_type)."""
        bounds = [self.parse_type()]
        while self.eat("+"):
            bounds.append(self.parse_type())
        return bounds

    def _parse_generics(self, allow_square=False) -> list:
        """`<` (or, for fn heads, `[`) name [':' bound-list] {',' ...} close;
        returns param names. Bounds are parsed and dropped (not enforced --
        see README limits). The square spelling `fn f[T, N: Nat](..)`
        (spec/indexed.md IX-PAT) is accepted on fn heads only: index
        binders may appear in fn type-parameter lists, never on user
        struct/enum/trait declarations (IX-TYPE I003)."""
        square = allow_square and self.at("[")
        if square:
            self.pos += 1
            names = []
            if not self.at("]"):
                while True:
                    names.append(self.expect("IDENT").text)
                    if self.eat(":"):
                        self._parse_bound_list()
                    if not self.eat(","):
                        break
                    if self.at("]"):
                        break  # trailing comma
            self.expect("]")
            return names
        if not self.eat("<"):
            return []
        names = []
        if not self._at_gt():
            while True:
                names.append(self.expect("IDENT").text)
                if self.eat(":"):
                    self._parse_bound_list()
                if not self.eat(","):
                    break
                if self._at_gt() or self.at(">"):
                    break  # trailing comma
        self._expect_gt()
        return names

    def _parse_where(self):
        """Consume an optional where-clause; bounds parsed and dropped."""
        if not self.eat("where"):
            return []
        bounds = []
        while True:
            ty = self.parse_type()
            self.expect(":", "SV205")
            bounds.append((ty, self._parse_bound_list()))
            if not self.eat(","):
                break
            if self.at("{") or self.at(";"):
                break
        return bounds

    def _parse_fn_head(self) -> A.FnDecl:
        kw = self.expect("fn")
        name = self.expect("IDENT")
        generics = self._parse_generics(allow_square=True)
        wcet = self._parse_wcet_attr()
        self.expect("(")
        params = []
        has_receiver = receiver_ref = receiver_mut = False
        if not self.at(")"):
            while True:
                p_tok = self.peek()
                if self.at("self"):
                    self.pos += 1
                    has_receiver = True
                elif self.at("&"):
                    self.pos += 1
                    receiver_mut = self.eat("mut")
                    self.expect("self")
                    has_receiver, receiver_ref = True, True
                else:
                    mutable = self.eat("mut")
                    # subset: parameters are binding patterns only
                    pat = self.parse_pattern()
                    if isinstance(pat, A.BindingPat):
                        pname = pat.name
                    elif isinstance(pat, A.WildcardPat):
                        pname = "_"
                    else:
                        raise ParseError(
                            "parameter pattern outside checker subset (binding only)",
                            p_tok.line, p_tok.col, "SV205")
                    self.expect(":", "SV205")
                    pty = self.parse_type()
                    self.eat("const")  # comptime-const param marker: parsed, dropped
                    params.append(A.Param(pname, mutable, pty, p_tok.line, p_tok.col))
                if not self.eat(","):
                    break
                if self.at(")"):
                    break  # trailing comma
        self.expect(")")
        wcet = self._parse_wcet_attr() or wcet
        ret = None
        if self.eat("->"):
            ret = self.parse_type()
        wcet = self._parse_wcet_attr() or wcet
        effects, has_effect_set = self._parse_effects()
        wcet = self._parse_wcet_attr() or wcet
        self._parse_where()
        return A.FnDecl(name.text, params, ret, effects, has_effect_set,
                        None, kw.line, kw.col,
                        generics=generics, has_receiver=has_receiver,
                        receiver_ref=receiver_ref, receiver_mut=receiver_mut,
                        wcet=wcet)

    def _parse_field_decls(self) -> list:
        """Field list up to (not consuming) the closing '}'."""
        fields = []
        while not self.at("}"):
            if self.at("EOF"):
                self.error("unterminated field list")
            ftok = self.expect("IDENT")
            self.expect(":", "SV205")
            fty = self.parse_type()
            fields.append(A.FieldDecl(ftok.text, fty, ftok.line, ftok.col))
            if not self.eat(","):
                break
        return fields

    def _parse_struct(self) -> A.StructDecl:
        kw = self.expect("struct")
        name = self.expect("IDENT")
        generics = self._parse_generics()
        self._parse_where()
        self.expect("{")
        fields = self._parse_field_decls()
        self.expect("}")
        return A.StructDecl(name.text, fields, generics, kw.line, kw.col)

    def _parse_enum(self) -> A.EnumDecl:
        kw = self.expect("enum")
        name = self.expect("IDENT")
        generics = self._parse_generics()
        self._parse_where()
        self.expect("{")
        variants = []
        while not self.at("}"):
            if self.at("EOF"):
                self.error("unterminated enum body")
            dot = self.expect(".", "SV205")
            vname = self.expect("IDENT")
            payload_kind, payload = "unit", []
            if self.at("("):
                self.pos += 1
                payload_kind = "tuple"
                if not self.at(")"):
                    while True:
                        payload.append(self.parse_type())
                        if not self.eat(","):
                            break
                        if self.at(")"):
                            break
                self.expect(")")
            elif self.at("{"):
                self.pos += 1
                payload_kind = "struct"
                payload = self._parse_field_decls()
                self.expect("}")
            variants.append(A.VariantDecl(vname.text, payload_kind, payload,
                                          dot.line, dot.col))
            if not self.eat(","):
                break
        self.expect("}")
        if not variants:
            self.error("enum must declare at least one variant")
        return A.EnumDecl(name.text, variants, generics, kw.line, kw.col)

    def _parse_trait(self) -> A.TraitDecl:
        kw = self.expect("trait")
        name = self.expect("IDENT")
        generics = self._parse_generics()
        supertraits = []
        if self.eat(":"):
            supertraits = self._parse_bound_list()
        self._parse_where()
        self.expect("{")
        methods, assoc_types, consts = [], [], []
        while not self.at("}"):
            if self.at("EOF"):
                self.error("unterminated trait body")
            if self.at("fn"):
                head = self._parse_fn_head()
                self._semi("trait fn item (no default body)")
                methods.append(head)
            elif self.at("type"):
                ttok = self.peek(); self.pos += 1
                aname = self.expect("IDENT")
                agens = self._parse_generics()
                default_ty = None
                if self.eat("="):
                    default_ty = self.parse_type()  # illegal v1: checker diagnoses
                self._semi("associated type declaration")
                assoc_types.append(A.AssocTypeDecl(aname.text, agens, default_ty,
                                                   ttok.line, ttok.col))
            elif self.at("const"):
                ctok = self.peek(); self.pos += 1
                cname = self.expect("IDENT")
                self.expect(":", "SV205")
                cty = self.parse_type()
                self.expect("=", "SV205")
                cval = self.parse_expr()
                self._semi("trait const")
                consts.append(A.TraitConst(cname.text, cty, cval, ctok.line, ctok.col))
            else:
                t = self.peek()
                raise ParseError(f"expected trait item (fn/type/const), got {t.kind!r}",
                                 t.line, t.col, "SV205")
        self.expect("}")
        return A.TraitDecl(name.text, methods, assoc_types, generics,
                           supertraits, consts, kw.line, kw.col)

    def _parse_impl(self) -> A.ImplDecl:
        kw = self.expect("impl")
        self.eat("comptime")  # parsed, dropped
        generics = self._parse_generics()
        first_ty = self.parse_type()
        trait_ref = None
        if self.eat("for"):
            if not isinstance(first_ty, A.PathType):
                raise ParseError("impl trait reference must be a trait path",
                                 first_ty.line, first_ty.col, "SV205")
            trait_ref, self_ty = first_ty, self.parse_type()
        else:
            self_ty = first_ty
        self._parse_where()
        self.expect("{")
        items = []
        while not self.at("}"):
            if self.at("EOF"):
                self.error("unterminated impl body")
            self.eat("pub")
            is_comptime = self.eat("comptime")
            if self.at("fn"):
                fn = self._parse_fn_head()
                fn.comptime = is_comptime or fn.comptime
                fn.body = self.parse_block()
                items.append(fn)
            elif self.at("type"):
                ttok = self.peek(); self.pos += 1
                aname = self.expect("IDENT")
                agens = self._parse_generics()
                self.expect("=", "SV205")
                bty = self.parse_type()
                self._semi("associated type binding")
                items.append(A.AssocBinding(aname.text, bty, agens, ttok.line, ttok.col))
            else:
                t = self.peek()
                raise ParseError(f"expected impl item (fn/type), got {t.kind!r}",
                                 t.line, t.col, "SV205")
        self.expect("}")
        return A.ImplDecl(trait_ref, self_ty, items, generics, kw.line, kw.col)

    def _parse_type_arg(self):
        """One type argument: a type, a const-expr (`3`, `-1`, a const
        binder name), a `Succ(..)` const application, or a tuple of
        those (a Tensor shape `(2, 3)`)."""
        t = self.peek()
        if t.kind == "IDENT" and t.text == "Succ" \
                and self.peek(1).kind == "(":
            self.pos += 2  # 'Succ' '('
            inner = self._parse_type_arg()
            self.expect(")")
            return A.SuccTypeArg(inner, t.line, t.col)
        if t.kind == "INT":
            self.pos += 1
            if t.value > I64_MAX:
                raise ParseError(f"integer literal {t.text!r} overflows i64",
                                 t.line, t.col)
            return A.ConstTypeArg(t.value, t.line, t.col)
        if self.at("-") and self.peek(1).kind == "INT":
            magnitude = self.peek(1).value
            self.pos += 2
            return A.ConstTypeArg(-magnitude, t.line, t.col)
        if self.at("("):
            self.pos += 1
            if self.eat(")"):
                return A.TupleType([], t.line, t.col)
            elems, had_comma = [], False
            while True:
                elems.append(self._parse_type_arg())
                if not self.eat(","):
                    break
                had_comma = True
                if self.at(")"):
                    break
            self.expect(")")
            if len(elems) == 1 and not had_comma \
                    and isinstance(elems[0], (A.ConstTypeArg, A.PathType)):
                # `(3)` / `(N)` in type-arg position is a 1-D shape, not
                # grouping (Tensor[T, (N)]); a parenthesised type with a
                # comma still follows the tuple branch below.
                return A.TupleType(elems, t.line, t.col)
            if len(elems) == 1 and not had_comma:
                return elems[0]  # grouping, not a 1-tuple
            return A.TupleType(elems, t.line, t.col)
        return self.parse_type()

    def _parse_dyn_trait_ref(self):
        """One trait ref after `dyn`: a plain path type (segments + angle
        args). Returns None when no identifier follows (bare `dyn`)."""
        if not self.at("IDENT"):
            return None
        return self.parse_type()

    def parse_type(self):
        t = self.peek()
        if t.kind == "IDENT" and t.text == "dyn":
            # `dyn Trait` (DY-DYN): exactly one trait; a `+ Trait` tail is
            # collected so the checker diagnoses E-DYN004.
            self.pos += 1
            trait_ref = self._parse_dyn_trait_ref()
            extra = []
            while self.at("+"):
                self.pos += 1
                nxt = self._parse_dyn_trait_ref()
                if nxt is not None:
                    extra.append(nxt)
            return A.DynType(trait_ref, extra, t.line, t.col)
        if self.at("<"):
            # projection type `<T as Trait<Args>>::Assoc` (GRAMMAR.md §3.3)
            self.pos += 1
            inner = self.parse_type()
            self.expect("as", "SV205")
            trait_ref = self.parse_type()
            self._expect_gt()
            self.expect("::", "SV205")
            assoc = self.expect("IDENT")
            return A.ProjectionType(inner, trait_ref, assoc.text, t.line, t.col)
        if self.eat("&"):
            mutable = self.eat("mut")
            return A.RefType(mutable, self.parse_type(), t.line, t.col)
        if self.eat("("):
            if self.eat(")"):
                return A.TupleType([], t.line, t.col)
            elems = []
            while True:
                elems.append(self.parse_type())
                if not self.eat(","):
                    break
            self.expect(")")
            if len(elems) == 1:
                return elems[0]  # lenient grouping (subset)
            return A.TupleType(elems, t.line, t.col)
        if not self.at("IDENT"):
            self.error("expected a type")
        segments = [self.expect("IDENT").text]
        while self.at("::") and self.peek(1).kind == "IDENT":
            self.pos += 1
            segments.append(self.expect("IDENT").text)
        name = segments[-1]
        if name == "Succ" and len(segments) == 1 and self.at("("):
            self.pos += 1
            inner = self._parse_type_arg()
            self.expect(")")
            return A.SuccTypeArg(inner, t.line, t.col)
        args, square_args = [], []
        while True:  # angle args, then the indexed square form `Array[T, N]`
            if self.eat("<"):
                if not self._at_gt():
                    while True:
                        args.append(self._parse_type_arg())
                        if not self.eat(","):
                            break
                self._expect_gt()
                continue
            if self.eat("["):
                if not self.at("]"):
                    while True:
                        square_args.append(self._parse_type_arg())
                        if not self.eat(","):
                            break
                        if self.at("]"):
                            break
                self.expect("]")
                continue
            break
        return A.PathType(name, args, t.line, t.col, tuple(segments),
                          square_args=square_args)

    # -- blocks / statements --
    def parse_block(self) -> A.BlockStmt:
        open_tok = self.expect("{")
        return self._parse_block_stmts(open_tok)

    def _parse_block_stmts(self, open_tok) -> A.BlockStmt:
        """Statements up to and including the closing '}' (the opening
        '{' is already consumed); shared by parse_block and trailing
        calls (`timeout(..) { .. }`, whose `{ |tick| .. }` form for
        `every` skips the optional pipe header here)."""
        stmts = []
        tail = None
        while not self.at("}"):
            if self.at("EOF"):
                self.error("unterminated block")
            if self.at(";"):
                self.error("empty statement ';' is invalid (SV202)", "SV202")
            item = self._parse_block_item()
            if isinstance(item, A.BlockStmt):  # tail marker: merge
                tail = item.tail
                stmts.extend(item.stmts)
                break
            stmts.append(item)
        self.expect("}")
        return A.BlockStmt(stmts, tail, open_tok.line, open_tok.col)

    def _parse_block_item(self):
        # simple statements (each requires ';')
        if self.at("let"):
            return self._parse_let()
        if self.at("return"):
            return self._parse_return()
        if self.at("fail"):
            t = self.peek(); self.pos += 1
            value = self.parse_expr()
            self._semi("`fail` statement")
            return A.Fail(value, t.line, t.col)
        if self.at("break"):
            t = self.peek(); self.pos += 1
            self._semi("`break`")
            return A.Break(t.line, t.col)
        if self.at("continue"):
            t = self.peek(); self.pos += 1
            self._semi("`continue`")
            return A.Continue(t.line, t.col)
        if self.at("while"):
            t = self.peek(); self.pos += 1
            cond = self._parse_cond_expr()
            body = self.parse_block()
            if self.at(";"):
                tok = self.peek()
                raise ParseError("';' forbidden after block statement (SV203)",
                                 tok.line, tok.col, "SV203")
            return A.While(cond, body, t.line, t.col)
        if self.at("for"):
            t = self.peek(); self.pos += 1
            pat = self.parse_pattern()
            self.expect("in", "SV205")
            it = self._parse_cond_expr()
            body = self.parse_block()
            if self.at(";"):
                tok = self.peek()
                raise ParseError("';' forbidden after block statement (SV203)",
                                 tok.line, tok.col, "SV203")
            return A.For(pat, it, body, t.line, t.col)
        # general expression: assignment / expr-stmt / tail / block-headed stmt
        expr = self.parse_expr()
        if self.eat("="):
            if not (isinstance(expr, (A.Var, A.Field, A.Index))
                    or (isinstance(expr, A.Unary) and expr.op == "*")):
                self.error("assignment place must be a variable, field, index, or *place (subset)")
            value = self.parse_expr()
            self._semi("assignment")
            return A.Assign(expr, value, getattr(expr, "line", 0), getattr(expr, "col", 0))
        if A._is_block_headed(expr):
            # Block-headed form: ';' forbidden (SV203); before '}' it is the
            # block tail, otherwise a statement needing no ';'.
            if self.at(";"):
                tok = self.peek()
                raise ParseError("';' forbidden after block statement (SV203)",
                                 tok.line, tok.col, "SV203")
            if self.at("}"):
                return A.BlockStmt([], expr)
            return A.ExprStmt(expr, getattr(expr, "line", 0), getattr(expr, "col", 0))
        return self._expr_item_tail(expr)

    def _expr_item_tail(self, expr):
        """Non-block-headed expression item. Returns ExprStmt, or a
        BlockStmt tail-marker when the next token is '}'."""
        if self.eat(";"):
            return A.ExprStmt(expr, getattr(expr, "line", 0), getattr(expr, "col", 0))
        if self.at("}"):
            return A.BlockStmt([], expr)
        t = self.peek()
        raise ParseError("missing ';' after expression statement (SV201: no ASI in Nova)",
                         t.line, t.col, "SV201")

    def _parse_cond_expr(self):
        """Condition/scrutinee expression: outermost struct literal banned
        (GRAMMAR.md §4); the following block stays unambiguous."""
        self._ban_struct_lit_once = True
        try:
            return self.parse_expr()
        finally:
            self._ban_struct_lit_once = False

    def _parse_let(self):
        kw = self.expect("let")
        mutable = self.eat("mut")
        pattern = self.parse_pattern()
        name = pattern.name if isinstance(pattern, A.BindingPat) else ""
        ty = None
        if self.eat(":"):
            ty = self.parse_type()
        self.expect("=")
        value = self.parse_expr()
        self._semi("`let` statement")
        return A.Let(name, mutable, value, ty, kw.line, kw.col, pattern=pattern)

    def _parse_return(self):
        kw = self.expect("return")
        if self.eat(";"):
            return A.Return(None, kw.line, kw.col)
        if self.at("}"):
            t = self.peek()
            raise ParseError("missing ';' after `return` (SV201: no ASI in Nova)",
                             t.line, t.col, "SV201")
        value = self.parse_expr()
        self._semi("`return` statement")
        return A.Return(value, kw.line, kw.col)

    # -- expressions (precedence climbing) --
    def parse_expr(self):
        # Range level (GRAMMAR.md §5, loosest), mirroring the oracle:
        # `logic-or [(".." | "..=") [logic-or]]`; an absent right side
        # stays None (open-ended slice `s[a..]` / for-range).
        left = self._binary(0)
        if self.at("..") or self.at("..="):
            t = self.peek(); self.pos += 1
            right = self._binary(0) if self._starts_expr() else None
            return A.RangeExpr(left, right, t.kind == "..=", t.line, t.col)
        return left

    def _starts_expr(self):
        return self.peek().kind in (
            "INT", "STRING", "CHAR", "IDENT", "true", "false", "self",
            "(", "[", "-", "!", "&", "*", ".",
            "match", "if", "scope", "spawn")

    # GRAMMAR.md §5 precedence, loosest first. Bitwise `| ^ &` sit between
    # comparison and shift in the grammar but are outside this subset, so
    # shift is the level directly above additive (`a + b << c` == `(a + b) << c`).
    _LEVELS = [("||",), ("&&",), ("==", "!="), ("<", "<=", ">", ">="),
               ("<<", ">>"), ("+", "-"), ("*", "/", "%")]

    def _cast_tail(self, expr):
        """Cast suffixes (DY-CAST) wrapping one unary/postfix operand:
        `e as T`, `e as? T`, `e as! T`, `e is T` (and the infix
        `e unsafe_cast T` spelling, diagnosed E-DYN011 by the checker).
        Applied at the binary base so a cast binds looser than postfix
        call/index/field/`?` but tighter than binary ops. `as?`/`as!`
        lex as `as` + `?`/`!` (spaced or not)."""
        while True:
            if self.at("as"):
                t = self.peek(); self.pos += 1
                op = "as"
                if self.eat("?"):
                    op = "as?"
                elif self.eat("!"):
                    op = "as!"
                expr = A.Cast(expr, op, self.parse_type(), t.line, t.col)
                continue
            if self.at("IDENT") and self.peek().text == "is":
                t = self.peek(); self.pos += 1
                expr = A.Cast(expr, "is", self.parse_type(), t.line, t.col)
                continue
            if self.at("IDENT") and self.peek().text == "unsafe_cast":
                t = self.peek(); self.pos += 1
                expr = A.Cast(expr, "unsafe_cast", self.parse_type(),
                              t.line, t.col)
                continue
            return expr

    def _binary(self, level):
        if level >= len(self._LEVELS):
            return self._cast_tail(self._unary())
        left = self._binary(level + 1)
        while self.peek().kind in self._LEVELS[level]:
            tok = self.peek(); self.pos += 1
            right = self._binary(level + 1)
            left = A.Binary(tok.kind, left, right, tok.line, tok.col)
        return left

    def _unary(self):
        t = self.peek()
        if self.at("-") or self.at("!"):
            op = t.kind; self.pos += 1
            if op == "-" and self.at("INT") and self.peek().value == 2**63:
                self.pos += 1
                return self._postfix_tail(A.IntLit(I64_MIN, t.line, t.col))
            operand = self._unary()
            return A.Unary(op, operand, t.line, t.col)
        if self.eat("&"):
            mutable = self.eat("mut")
            return A.Borrow(mutable, self._unary(), t.line, t.col)
        if self.eat("*"):
            return A.Unary("*", self._unary(), t.line, t.col)
        return self._postfix_tail(self._primary())

    def _parse_call_args(self):
        """At '(': consume `'(' [arg {',' arg}] ')'`. An arg may be labelled
        (`capacity: 4`, `on: xs`, `budget: 2`, `slot: s`, `timeout: d`,
        `policy: p`); labels ride along as LabelledArg nodes."""
        self.expect("(")
        args = []
        if not self.at(")"):
            while True:
                if self.at("IDENT") and self.peek(1).kind == ":":
                    lt = self.expect("IDENT")
                    self.expect(":")
                    args.append(A.LabelledArg(lt.text, self.parse_expr(),
                                              lt.line, lt.col))
                else:
                    args.append(self.parse_expr())
                if not self.eat(","):
                    break
                if self.at(")"):
                    break  # trailing comma
        self.expect(")")
        return args

    def _try_square_generic_call(self, expr):
        """Speculative `name[Target](args)` (reshape[Array[...]](x)): at
        '[' after a Var. On success returns the Call; otherwise rolls every
        token back (including `>>` splits) and returns None, so `[` keeps
        its indexing meaning. Requires a genuine type argument (not bare
        int indices) so `t[1](x)` stays an index-then-call."""
        snapshot, save = self.toks[:], self.pos
        t = self.peek()
        try:
            self.pos += 1
            targs = []
            if not self.at("]"):
                while True:
                    targs.append(self._parse_type_arg())
                    if not self.eat(","):
                        break
                    if self.at("]"):
                        break
            self.expect("]")
            if not self.at("(") or not any(
                    isinstance(a, (A.PathType, A.TupleType, A.RefType,
                                   A.ProjectionType)) for a in targs):
                self.toks, self.pos = snapshot, save
                return None
            args = self._parse_call_args()
            return A.Call(expr, args, t.line, t.col, targs)
        except ParseError:
            self.toks, self.pos = snapshot, save
            return None

    def _parse_index_bracket(self, expr):
        """At '[': consume one bracket postfix and return the Index node.
        Slices `x[a..b]` / `x[a..]` / `x[..b]` / `x[..]` / `..=` parse to
        a sole RangeExpr index (mirroring oracle.parser); ordinary
        indices `x[i]` / `x[i, j]` are unchanged."""
        t = self.peek()
        self.pos += 1
        if self.at("..") or self.at("..="):
            inclusive = self.at("..=")
            self.pos += 1
            end = None if self.at("]") else self._binary(0)
            self.expect("]")
            return A.Index(expr, [A.RangeExpr(None, end, inclusive,
                                              t.line, t.col)],
                           t.line, t.col)
        indices = []
        if not self.at("]"):
            while True:
                ix = self.parse_expr()
                indices.append(ix)
                if isinstance(ix, A.RangeExpr):
                    break  # slice: sole index; `]` must follow
                if not self.eat(","):
                    break
                if self.at("]"):
                    break
        self.expect("]")
        return A.Index(expr, indices, t.line, t.col)

    def _parse_pipe_params(self):
        """At '|': consume `|name, ...|` (optional `mut`, optional
        `: Type` per param), returning (names, tys, mutables)."""
        t = self.expect("|")
        names, tys, muts = [], [], []
        if not self.at("|"):
            while True:
                muts.append(self.eat("mut"))
                ptok = self.expect("IDENT")
                names.append(ptok.text)
                if self.eat(":"):
                    tys.append(self.parse_type())
                else:
                    tys.append(None)
                if not self.eat(","):
                    break
                if self.at("|"):
                    break
        self.expect("|")
        return names, tys, muts

    def _parse_trailing_block(self, call):
        """At '{' after a timeout/retry/every call: consume the trailing
        block (an optional `|name|` pipe header is accepted for `every`
        and `retry`) and return TrailingCall."""
        t = self.peek()
        open_tok = self.expect("{")
        params = []
        if call.callee.name in ("every", "retry") and self.at("|"):
            params, _tys, _muts = self._parse_pipe_params()
        body = self._parse_block_stmts(open_tok)
        return A.TrailingCall(call.callee.name, call.args, body,
                              t.line, t.col, params)

    def _postfix_tail(self, expr, allow_try=True):
        while True:
            if self.at("("):
                t = self.peek()
                args = self._parse_call_args()
                expr = A.Call(expr, args, t.line, t.col,
                              list(getattr(expr, "type_args", []) or []))
            elif self.at("{") and isinstance(expr, A.Call) \
                    and isinstance(expr.callee, A.Var) \
                    and len(getattr(expr.callee, "segments", ()) or ()) <= 1 \
                    and expr.callee.name in ("timeout", "retry", "every"):
                # Trailing-block construct `timeout(d) { body }`
                # (spec/timers.md), parsed as one unit so the block is
                # not mistaken for a struct literal / bare block.
                expr = self._parse_trailing_block(expr)
            elif self.at("{") and isinstance(expr, A.Call) \
                    and isinstance(expr.callee, A.Var) \
                    and len(getattr(expr.callee, "segments", ()) or ()) <= 1 \
                    and expr.callee.name in ("par_map", "par_reduce") \
                    and self.peek(1).kind == "|":
                # Trailing pipe closure `par_map(...) { |x| body }`
                # (spec/parallel.md §1): the closure rides as the final
                # positional argument of the Call, exactly like a named
                # element fn. Pipe-gated so a following bare `{` block
                # is never mistaken for a trailing body.
                t = self.peek()
                open_tok = self.expect("{")
                names, tys, muts = self._parse_pipe_params()
                body = self._parse_block_stmts(open_tok)
                expr.args.append(A.Closure(names, body, t.line, t.col,
                                           tys, muts))
            elif isinstance(expr, A.Var) and self.at("["):
                call = self._try_square_generic_call(expr)
                if call is None:
                    expr = self._parse_index_bracket(expr)
                else:
                    expr = call
            elif self.at("["):
                expr = self._parse_index_bracket(expr)
            elif self.eat("."):
                name = self.expect("IDENT")
                expr = A.Field(expr, name.text, name.line, name.col)
            elif allow_try and self.at("?"):
                t = self.peek(); self.pos += 1
                expr = A.Try(expr, t.line, t.col)
            else:
                return expr

    def _primary(self):
        t = self.peek()
        if t.kind == "INT":
            self.pos += 1
            if t.value > I64_MAX:
                raise ParseError(f"integer literal {t.text!r} overflows i64",
                                 t.line, t.col)
            return A.IntLit(t.value, t.line, t.col)
        if t.kind == "STRING":
            self.pos += 1
            return A.StrLit(t.value, t.line, t.col)
        if t.kind == "CHAR":
            self.pos += 1
            return A.CharLit(t.value, t.line, t.col)
        if t.kind == "true":
            self.pos += 1
            return A.BoolLit(True, t.line, t.col)
        if t.kind == "false":
            self.pos += 1
            return A.BoolLit(False, t.line, t.col)
        if self.at("."):
            # inferred constructor `.Ctor(..)` / `.Ctor { .. }` / `.Ctor`
            self.pos += 1
            cname = self.expect("IDENT")
            args = fields = None
            if self.at("("):
                self.pos += 1
                args = []
                if not self.at(")"):
                    while True:
                        args.append(self.parse_expr())
                        if not self.eat(","):
                            break
                        if self.at(")"):
                            break
                self.expect(")")
            elif self.at("{"):
                fields = self._parse_field_inits()
            return A.CtorExpr(cname.text, args, fields, True, t.line, t.col)
        if t.kind == "self":
            self.pos += 1
            return A.Var("self", t.line, t.col)
        if t.kind == "|":
            # Pipe closure `|x| expr` / `|x| { ... }` as a fn value.
            names, tys, muts = self._parse_pipe_params()
            if self.at("{"):
                body = self.parse_block()
            else:
                body = self.parse_expr()
            return A.Closure(names, body, t.line, t.col, tys, muts)
        if (t.kind == "IDENT" and t.text in ("alloc", "promote")
                and self.peek(1).kind == "["):
            return self._parse_alloc_promote(t)
        if t.kind == "IDENT":
            return self._parse_ident_primary(t)
        if self.eat("("):
            if self.eat(")"):
                return A.UnitLit(t.line, t.col)
            first = self.parse_expr()
            if self.eat(","):
                elems = [first]
                while not self.at(")"):
                    elems.append(self.parse_expr())
                    if not self.eat(","):
                        break
                self.expect(")")
                return A.TupleExpr(elems, t.line, t.col)
            self.expect(")")
            return first
        if self.at("match"):
            return self._parse_match()
        if self.at("if"):
            return self._parse_if()
        if self.eat("scope"):
            return A.Scope(self.parse_block(), t.line, t.col)
        if self.eat("spawn"):
            return A.Spawn(self.parse_block(), t.line, t.col)
        if self.at("{"):
            return A.BlockExpr(self.parse_block(), t.line, t.col)
        if self.at("["):
            self.pos += 1
            elems = []
            if not self.at("]"):
                while True:
                    elems.append(self.parse_expr())
                    if not self.eat(","):
                        break
                    if self.at("]"):
                        break  # trailing comma
            self.expect("]")
            return A.ListLit(elems, t.line, t.col)
        self.error(f"expected expression, got {t.kind!r} ({t.text!r})")

    def _parse_alloc_promote(self, t):
        """`alloc[Domain] T(...)` / `promote[Domain](x)` (SPEC-ALLOCATORS.md:
        surface spellings provisional, semantics normative). `alloc` and
        `promote` are contextual identifiers, special only before '['."""
        self.pos += 1  # the alloc/promote name
        self.expect("[")
        segs = [self.expect("IDENT").text]
        while self.eat("::"):
            segs.append(self.expect("IDENT").text)
        self.expect("]")
        domain = "::".join(segs)
        if t.text == "alloc":
            # The inner allocation expression: postfix calls/fields/indexes
            # belong to it, but a trailing `?` applies to the alloc result.
            inner = self._postfix_tail(self._primary(), allow_try=False)
            return A.AllocExpr(domain, inner, t.line, t.col)
        args = self._parse_call_args()
        return A.PromoteExpr(domain, args, t.line, t.col)

    def _type_args_ahead(self) -> bool:
        """True when the `<...>` at the cursor balances and is followed by
        `{` or `(` (a turbofish struct literal / call), not a comparison.

        Balancing alone is not enough: in `a < b || c > d { ... }` the
        scan can wander past the comparison and find a balancing `>`
        before some later `{`. A genuine type-argument region may only
        contain type tokens (idents, commas, nested `<...>`, `::`, `&`,
        grouping/tuple parens), so any other token (literal, operator,
        `;`, ...) disqualifies it and `<` stays a comparison. Differential
        testing (tests/test_differential_codegen.py) found comparisons
        like `(c < -7) || (b < 0)` misparsed as type arguments."""
        if not self.at("<"):
            return False
        allowed = {"IDENT", ",", "<", ">", ">>", "::", "&", "mut",
                   "(", ")", "[", "]", "as", "_", "INT", "-"}
        depth, j = 0, self.pos
        while j < len(self.toks):
            kind = self.toks[j].kind
            if kind not in allowed:
                return False
            if kind == "<":
                depth += 1
            elif kind == ">":
                depth -= 1
            elif kind == ">>":
                depth -= 2
            if depth < 0:
                return False
            j += 1
            if depth == 0:
                return j < len(self.toks) and self.toks[j].kind in ("{", "(")
        return False

    def _parse_ident_primary(self, t):
        segments = [self.expect("IDENT").text]
        while self.at("::") and self.peek(1).kind == "IDENT":
            self.pos += 1
            segments.append(self.expect("IDENT").text)
        # Byte-string literal `b"hi"`: the lexer yields IDENT(b) + STRING;
        # adjacency (same line, string starts right after `b`) keeps a
        # variable named `b` followed by a string from merging.
        if segments == ["b"] and self.at("STRING"):
            stok = self.peek()
            if stok.line == t.line and stok.col == t.col + 1:
                self.pos += 1
                return A.BytesLit(stok.value, t.line, t.col)
        type_args = []
        if self._type_args_ahead():
            self.expect("<")
            if not self._at_gt():
                while True:
                    type_args.append(self._parse_type_arg())
                    if not self.eat(","):
                        break
            self._expect_gt()
        if self.at("{") and not self._ban_struct_lit_once:
            fields = self._parse_field_inits()
            return A.StructLit(segments[-1], fields, type_args,
                               tuple(segments), t.line, t.col)
        if self._ban_struct_lit_once:
            self._ban_struct_lit_once = False  # consumed: outermost primary only
        var = A.Var(segments[-1], t.line, t.col, tuple(segments), type_args)
        return var

    def _parse_field_inits(self) -> list:
        """`{ name [: expr] { ',' ... } }` for struct literals / struct
        enum-variant constructions. Assumes the cursor is at '{'."""
        self.expect("{")
        fields = []
        while not self.at("}"):
            if self.at("EOF"):
                self.error("unterminated struct literal")
            ftok = self.expect("IDENT")
            value = None
            if self.eat(":"):
                value = self.parse_expr()
            fields.append(A.FieldInit(ftok.text, value, ftok.line, ftok.col))
            if not self.eat(","):
                break
        self.expect("}")
        return fields

    # -- patterns (GRAMMAR.md §5.1) --
    def parse_pattern(self):
        t = self.peek()
        if self.eat("&"):
            return A.ModePat("&", self.parse_pattern(), t.line, t.col)
        if self.at("inout") or self.at("move"):
            mode = t.kind; self.pos += 1
            return A.ModePat(mode, self.parse_pattern(), t.line, t.col)
        core = self._parse_pattern_core()
        if isinstance(core, A.BindingPat) and self.eat("@"):
            inner = self.parse_pattern()
            return A.AtPat(core.name, inner, core.line, core.col)
        return core

    def _parse_pattern_core(self):
        t = self.peek()
        if self.at("."):
            self.pos += 1
            cname = self.expect("IDENT")
            args = fields = None
            rest = False
            if self.at("("):
                self.pos += 1
                args = []
                if not self.at(")"):
                    while True:
                        args.append(self.parse_pattern())
                        if not self.eat(","):
                            break
                        if self.at(")"):
                            break
                self.expect(")")
            elif self.at("{"):
                fields, rest = self._parse_struct_pat_fields()
            else:
                rest = False
            return A.CtorPat(cname.text, args, fields, True, t.line, t.col, rest)
        if self.at("("):
            self.pos += 1
            if self.eat(")"):
                return A.TuplePat([], t.line, t.col)
            elems = []
            had_comma = False
            while True:
                elems.append(self.parse_pattern())
                if not self.eat(","):
                    break
                had_comma = True
                if self.at(")"):
                    break
            self.expect(")")
            if len(elems) == 1 and not had_comma:
                return elems[0]  # grouping, not a 1-tuple (subset leniency)
            return A.TuplePat(elems, t.line, t.col)
        if t.kind == "INT":
            self.pos += 1
            return A.LiteralPat("int", t.value, t.line, t.col)
        if t.kind == "STRING":
            self.pos += 1
            return A.LiteralPat("str", t.value, t.line, t.col)
        if t.kind == "CHAR":
            self.pos += 1
            return A.LiteralPat("char", t.value, t.line, t.col)
        if t.kind == "true":
            self.pos += 1
            return A.LiteralPat("bool", True, t.line, t.col)
        if t.kind == "false":
            self.pos += 1
            return A.LiteralPat("bool", False, t.line, t.col)
        if t.kind == "IDENT":
            self.pos += 1
            if t.text == "_":
                return A.WildcardPat(t.line, t.col)
            segments = [t.text]
            while self.at("::") and self.peek(1).kind == "IDENT":
                self.pos += 1
                segments.append(self.expect("IDENT").text)
            if self.at("{"):
                flds, rest = self._parse_struct_pat_fields()
                return A.StructPat(segments[-1], flds, rest,
                                   tuple(segments), t.line, t.col)
            if self.at("("):
                self.pos += 1
                args = []
                if not self.at(")"):
                    while True:
                        args.append(self.parse_pattern())
                        if not self.eat(","):
                            break
                        if self.at(")"):
                            break
                self.expect(")")
                return A.CtorPat(segments[-1], args, None, False, t.line, t.col)
            if len(segments) == 1:
                return A.BindingPat(segments[0], t.line, t.col)
            # `mod::Name` with no payload: treat last segment as ctor name;
            # the checker diagnoses it unless it resolves as a unit variant.
            return A.CtorPat(segments[-1], None, None, False, t.line, t.col)
        self.error(f"expected a pattern, got {t.kind!r} ({t.text!r})")

    def _parse_struct_pat_fields(self):
        """`{ [field {',' field}] [','] ['..'] }` -> ([(name, pat)], rest).
        Assumes the cursor is at '{'."""
        self.expect("{")
        fields, rest = [], False
        while not self.at("}"):
            if self.at("EOF"):
                self.error("unterminated struct pattern")
            if self.eat(".."):
                rest = True
                self.eat(",")
                break
            ftok = self.expect("IDENT")
            if self.eat(":"):
                fpat = self.parse_pattern()
            else:
                fpat = A.BindingPat(ftok.text, ftok.line, ftok.col)
            fields.append((ftok.text, fpat))
            if not self.eat(","):
                break
        self.expect("}")
        return fields, rest

    # -- match (GRAMMAR.md §5.1) --
    def _parse_match(self) -> A.MatchExpr:
        t = self.expect("match")
        scrutinee = self._parse_cond_expr()
        self.expect("{")
        arms = []
        while not self.at("}"):
            if self.at("EOF"):
                self.error("unterminated match")
            atok = self.peek()
            patterns = []
            if not self.at("when") and not self.at("=>"):
                patterns.append(self.parse_pattern())
                while self.eat("|"):
                    patterns.append(self.parse_pattern())
            guard = None
            if self.eat("when"):
                guard = self.parse_expr()
            self.expect("=>", "SV205")
            if self.at("fail"):
                ftok = self.peek(); self.pos += 1
                result = A.FailArm(self.parse_expr(), ftok.line, ftok.col)
            elif self.at("{"):
                result = self.parse_block()
            else:
                result = self.parse_expr()
            self.expect(",", "SV205")  # every arm ends with ',' (GRAMMAR §5.1)
            arms.append(A.MatchArm(patterns, guard, result, atok.line, atok.col))
        self.expect("}")
        return A.MatchExpr(scrutinee, arms, t.line, t.col)

    def _parse_if(self):
        t = self.expect("if")
        cond = self._parse_cond_expr()
        then = self.parse_block()
        els = None
        if self.eat("else"):
            els = self._parse_if() if self.at("if") else self.parse_block()
        return A.If(cond, then, els, t.line, t.col)


def parse(source: str) -> list:
    """Parse a checker-subset program. Raises ParseError (incl. SV201 missing
    ';') -- parse failures never reach the checker as Diagnostics."""
    return Parser(source).parse_program()

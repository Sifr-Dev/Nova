"""Recursive-descent parser. Types / effect sets are parsed and discarded:
the oracle checks semantics dynamically, never statically (skeleton)."""
from __future__ import annotations
from . import ast_nodes as A
from .lexer import ParseError, Token, tokenize

I64_MIN, I64_MAX = -(2**63), 2**63 - 1


class Parser:
    def __init__(self, source: str):
        self.toks = tokenize(source)
        self.pos = 0
        # Struct names are pre-scanned so `Rect { .. }` parses as a struct
        # literal (not a Var followed by a block) anywhere, while an
        # ordinary variable in `if x { .. }` condition position stays a Var.
        self._struct_names = {
            self.toks[i + 1].text
            for i in range(len(self.toks) - 1)
            if self.toks[i].kind == "struct" and self.toks[i + 1].kind == "IDENT"}
        # Set while parsing an if/while/match condition: struct-literal
        # recognition is suppressed for the condition's first primary, so
        # `match None { .. }` / `if ready { .. }` keep their block braces
        # (GRAMMAR.md section 4: conditions must not be brace-headed).
        self._cond_first = False

    # -- token helpers --
    def peek(self, k=0):
        return self.toks[min(self.pos + k, len(self.toks) - 1)]
    def at(self, kind): return self.peek().kind == kind
    def eat(self, kind):
        if self.at(kind): self.pos += 1; return True
        return False
    def expect(self, kind):
        t = self.peek()
        if t.kind != kind:
            raise ParseError(f"expected {kind!r}, got {t.kind!r} ({t.text!r})", t.line, t.col)
        self.pos += 1; return t
    def error(self, msg):
        t = self.peek(); raise ParseError(msg, t.line, t.col)
    # `>>` lexes as one shift token, but at the end of nested type arguments
    # it closes two `<` generics (GRAMMAR.md §1). _eat_gt therefore consumes
    # one `>` at a time, splitting a `>>` token and leaving a synthetic `>`
    # for the enclosing type.
    def _at_gt(self): return self.peek().kind in (">", ">>")
    def _eat_gt(self):
        t = self.peek()
        if t.kind == ">":
            self.pos += 1; return True
        if t.kind == ">>":
            self.toks[self.pos] = Token(">", ">", t.line, t.col + 1)
            return True
        return False
    def _expect_gt(self):
        if self._eat_gt(): return
        t = self.peek()
        raise ParseError(f"expected '>', got {t.kind!r} ({t.text!r})", t.line, t.col)

    # -- program / declarations --
    def parse_program(self) -> list:
        decls = []
        while not self.at("EOF"):
            self.eat("pub")  # module visibility: parsed, dropped (oracle subset)
            if self.at("struct"):
                decls.append(self.parse_struct_decl())
            elif self.at("enum"):
                decls.append(self.parse_enum_decl())
            elif self.at("trait"):
                decls.append(self.parse_trait_decl())
            elif self.at("impl"):
                decls.append(self.parse_impl_decl())
            elif self.at("type"):
                # Top-level type alias `type Name = Target;` (DY-ID):
                # recorded so alias identity resolves in type_id/casts.
                self.pos += 1
                aname = self.expect("IDENT").text
                self._skip_generic_params()
                self.expect("=")
                target = self._capture_type_arg()
                self.expect(";")
                decls.append(A.TypeAliasDecl(aname, target))
            elif self.at("IDENT") and self.peek().text == "comptime" \
                    and self.peek(1).kind == "fn":
                self.pos += 1  # `comptime` (contextual): DY-REFL context flag
                decl = self.parse_fn()
                decl.comptime = True
                decls.append(decl)
            else:
                decls.append(self.parse_fn())
        return decls

    def _capture_generic_params(self):
        """Consume an optional `<...>` or `[...]` generic-parameter list,
        returning the binder names (the leading IDENT of each top-level
        comma segment: `T` in `T`, `N` in `N: Nat`). Bounds are dropped.
        Nested `<`/`[` push close expectations (`>>` splits like type args,
        via _eat_gt), so `Succ(N)` parens inside bounds are inert."""
        if not (self.at("<") or self.at("[")):
            return []
        stack = []
        names = []
        seg_start = True
        while not self.at("EOF"):
            t = self.peek()
            if t.kind == "<":
                stack.append(">")
                self.pos += 1
                seg_start = len(stack) == 1
                continue
            if t.kind == "[":
                stack.append("]")
                self.pos += 1
                seg_start = len(stack) == 1
                continue
            if stack and stack[-1] == ">" and self._at_gt():
                self._eat_gt()
                stack.pop()
                if not stack:
                    return names
                seg_start = False
                continue
            if t.kind == "]" and stack and stack[-1] == "]":
                self.pos += 1
                stack.pop()
                if not stack:
                    return names
                seg_start = False
                continue
            if len(stack) == 1:
                if t.kind == ",":
                    seg_start = True
                elif t.kind == "IDENT" and seg_start:
                    names.append(t.text)
                    seg_start = False
                elif t.kind == ":":
                    seg_start = False
            self.pos += 1
        self.error("unterminated generic parameter list")

    def _skip_generic_params(self):
        """Consume an optional `<...>`/`[...]` generic list, dropped
        (see _capture_generic_params)."""
        self._capture_generic_params()

    def _skip_wcet_attr(self):
        """Consume an optional `wcet[...]` tier attribute on a fn head
        (timers TC-V surface: `wcet[Declared(budget: Duration::...)]`):
        parsed and dropped (the oracle enforces no WCET tiers)."""
        if not (self.at("IDENT") and self.peek().text == "wcet"
                and self.peek(1).kind == "["):
            return []
        self.pos += 1  # 'wcet'
        toks = []
        depth = 0
        while not self.at("EOF"):
            t = self.peek()
            if t.kind in ("[", "("):
                depth += 1
            elif t.kind in ("]", ")"):
                depth -= 1
                self.pos += 1
                toks.append(t.text)
                if depth == 0:
                    return toks
                continue
            toks.append(t.text)
            self.pos += 1
        self.error("unterminated wcet[...] attribute")

    def _skip_where(self, stops=("{",)):
        """Consume an optional `where ...` clause up to a stop token (the
        body `{`, or `;` for a trait fn-head). Bounds are not interpreted
        (oracle drops all type-level info); a bound containing a bare `{`
        (effect set in an Fn bound) would end the clause early --
        accepted leniency, documented in the README."""
        if not self.eat("where"):
            return
        while self.peek().kind not in stops:
            if self.at("EOF"):
                self.error("unterminated where clause")
            self.pos += 1

    def parse_struct_decl(self) -> A.StructDecl:
        self.expect("struct")
        name = self.expect("IDENT").text
        self._skip_generic_params()
        self._skip_where()
        self.expect("{")
        fields = []
        while not self.at("}"):
            if self.at("EOF"):
                self.error("unterminated struct declaration")
            fields.append(self.expect("IDENT").text)
            self.expect(":")
            self.parse_type()
            self.eat(",")
        self.expect("}")
        return A.StructDecl(name, fields)

    def parse_enum_decl(self) -> A.EnumDecl:
        self.expect("enum")
        name = self.expect("IDENT").text
        self._skip_generic_params()
        self._skip_where()
        self.expect("{")
        variants = []
        while not self.at("}"):
            if self.at("EOF"):
                self.error("unterminated enum declaration")
            self.expect(".")
            vname = self.expect("IDENT").text
            arity, sfields = 0, None
            if self.eat("("):
                arity = 0
                if not self.at(")"):
                    while True:
                        self.parse_type(); arity += 1
                        if not self.eat(","):
                            break
                self.expect(")")
            elif self.at("{"):
                self.pos += 1
                sfields = []
                while not self.at("}"):
                    if self.at("EOF"):
                        self.error("unterminated enum struct variant")
                    sfields.append(self.expect("IDENT").text)
                    self.expect(":")
                    self.parse_type()
                    self.eat(",")
                self.expect("}")
                arity = None
            variants.append(A.EnumVariant(vname, arity, sfields))
            self.eat(",")
        self.expect("}")
        return A.EnumDecl(name, variants)

    def _parse_bound_list(self):
        """`bound {+ bound}` after a trait `:`: each bound is a trait-ref
        type; only nominal head names are kept (bounds not interpreted)."""
        names = []
        while True:
            head = self.parse_type()
            if head is not None:
                names.append(head)
            if not self.eat("+"):
                break
        return names

    def parse_trait_decl(self) -> A.TraitDecl:
        self.expect("trait")
        name = self.expect("IDENT").text
        self._skip_generic_params()
        supertraits = self._parse_bound_list() if self.eat(":") else []
        self._skip_where()
        self.expect("{")
        methods, assoc_types, consts = [], [], []
        while not self.at("}"):
            if self.at("EOF"):
                self.error("unterminated trait declaration")
            self.eat("pub")  # lenient: grammar puts no `pub` on trait items
            if self.at("fn"):
                head = self._parse_fn_head(allow_receiver=True, with_body=False)
                self.expect(";")
                methods.append(head)
            elif self.eat("type"):
                assoc_types.append(self.expect("IDENT").text)
                self._skip_generic_params()
                self.expect(";")  # no default (GRAMMAR section 3.5)
            elif self.eat("const"):
                consts.append(self.expect("IDENT").text)
                self.expect(":")
                self.parse_type()
                self.expect("=")
                self.parse_expr()  # const value parsed & ignored
                self.expect(";")
            else:
                self.error("expected a trait item (fn-head, type, or const)")
        self.expect("}")
        return A.TraitDecl(name, methods, assoc_types, consts, supertraits)

    def parse_impl_decl(self) -> A.ImplDecl:
        self.expect("impl")
        self._skip_generic_params()
        # A trait-ref `for` a Self type, or a bare Self type (inherent).
        # parse_type returns the nominal head name, type args dropped, so
        # `impl<T> Container<T> for Vec<T>` registers under `Vec`.
        head = self.parse_type()
        if self.eat("for"):
            trait_name, type_name = head, self.parse_type()
        else:
            trait_name, type_name = None, head
        if type_name is None:
            self.error("impl needs a named Self type")
        self._skip_where()
        self.expect("{")
        methods, assoc_types = [], []
        while not self.at("}"):
            if self.at("EOF"):
                self.error("unterminated impl declaration")
            self.eat("pub")  # `pub fn` on impl methods (parsed, dropped)
            if self.at("fn"):
                methods.append(self._parse_fn_head(allow_receiver=True, with_body=True))
            elif self.eat("type"):
                assoc_types.append(self.expect("IDENT").text)
                self._skip_generic_params()
                self.expect("=")
                self.parse_type()  # assoc binding value parsed & ignored
                self.expect(";")
            else:
                self.error("expected an impl item (fn or type)")
        self.expect("}")
        return A.ImplDecl(trait_name, type_name, methods, assoc_types)

    def parse_fn(self) -> A.FnDecl:
        return self._parse_fn_head()

    def _parse_fn_head(self, allow_receiver=False, with_body=True) -> A.FnDecl:
        """`fn name(params) [-> T] [!{...}] [where ...]` plus the body
        block, or (trait items) terminated by the caller's `;`."""
        self.expect("fn")
        name = self.expect("IDENT").text
        generic_params = self._capture_generic_params()
        wcet = self._skip_wcet_attr()
        self.expect("(")
        params, muts = [], []
        has_receiver = False
        if not self.at(")"):
            while True:
                if allow_receiver and (self.at("&") or (
                        self.at("IDENT") and self.peek().text == "self"
                        and self.peek(1).kind != ":")):
                    # Receiver-param: [ `&` [mut] ] self (GRAMMAR §3.1).
                    # Only `&mut self` binds mutably; field writes through
                    # `&self`/`self` trap `immutable` at run time.
                    if has_receiver or params:
                        self.error("a receiver param must come first")
                    recv_mut = False
                    if self.eat("&"):
                        recv_mut = self.eat("mut")
                    if not (self.at("IDENT") and self.peek().text == "self"):
                        self.error("expected 'self' in receiver param")
                    self.pos += 1
                    has_receiver = True
                    params.append("self"); muts.append(recv_mut)
                else:
                    muts.append(self.eat("mut"))  # `mut x: T`: binding mutability
                    params.append(self.expect("IDENT").text)
                    if self.eat(":"): self.parse_type()
                if not self.eat(","): break
        self.expect(")")
        wcet = self._skip_wcet_attr() or wcet
        if self.eat("->"): self.parse_type()
        wcet = self._skip_wcet_attr() or wcet
        # optional effect set: !{...} (parsed, ignored -- oracle has no effects)
        if self.eat("!"):
            self.expect("{")
            while not self.at("}"):
                if self.at("EOF"): self.error("unterminated effect set")
                self.pos += 1
            self.expect("}")
        self._skip_where(stops=("{",) if with_body else (";",))
        body = self.parse_block() if with_body else None
        return A.FnDecl(name, params, body, muts, has_receiver,
                        generic_params, False, wcet)

    def parse_type(self):
        """Skip one type, returning its nominal head name (last path
        segment) or None for fn/tuple types. The head is only used to key
        impl registration; every type is otherwise parsed & dropped:
        IDENT ['.'|'::' IDENT] [<args>|[args]] | '(' [type,...] ')'
        | '&' [mut] type | 'dyn' type | '<' type 'as' trait-ref '>' '::' IDENT"""
        if self.at("fn"):  # fn-type: `fn(T, ...) -> T !{...}` (types dropped)
            self.pos += 1
            self.expect("(")
            if not self.at(")"):
                while True:
                    self.parse_type()
                    if not self.eat(","): break
            self.expect(")")
            if self.eat("->"):
                self.parse_type()
            if self.eat("!"):
                self.expect("{")
                while not self.at("}"):
                    if self.at("EOF"):
                        self.error("unterminated effect set")
                    self.pos += 1
                self.expect("}")
            return None
        if self.at("<"):  # projection `<T as Trait>::Assoc` (GRAMMAR §3.3)
            self.pos += 1
            self.parse_type()
            if not self.eat("as"):
                self.error("expected 'as' in a projection type")
            self.parse_type()
            self._expect_gt()
            self.expect("::")
            return self.expect("IDENT").text
        if self.eat("("):
            if not self.at(")"):
                while True:
                    # _parse_type_arg also takes consts: shapes `(2, 3)`.
                    self._parse_type_arg()
                    if not self.eat(","): break
            self.expect(")"); return None
        if self.eat("&"):
            self.eat("mut"); return self.parse_type()
        if not self.at("IDENT"): self.error("expected a type")
        if self.peek().text == "dyn":  # `dyn Trait`: parsed & dropped
            self.pos += 1
            return self.parse_type()
        head = self.expect("IDENT").text
        while self.at(".") or self.at("::"):  # `Self::Item`, `mod::Type`
            self.pos += 1
            if not self.at("IDENT"): self.error("expected identifier after '.'/'::' in type")
            head = self.expect("IDENT").text
        if self.at("("):  # const application term `Succ(N)` / `Succ(3)` (IX-OPS)
            self.pos += 1
            if not self.at(")"):
                while True:
                    self._parse_type_arg()
                    if not self.eat(","): break
                    if self.at(")"): break
            self.expect(")")
        while True:  # angle generics (canonical) and square spellings (legacy fixtures)
            if self.eat("<"):
                if not self._at_gt():
                    while True:
                        self._parse_type_arg()
                        if not self.eat(","): break
                self._expect_gt(); continue
            if self.eat("["):
                if not self.at("]"):
                    while True:
                        self._parse_type_arg()
                        if not self.eat(","): break
                self.expect("]"); continue
            break
        return head

    def _parse_type_arg(self):
        """One type argument: a type, or a const expr (int literal / -int)."""
        if self.at("INT"):
            self.pos += 1; return
        if self.at("-") and self.peek(1).kind == "INT":
            self.pos += 2; return
        self.parse_type()

    def parse_block(self) -> A.BlockStmt:
        self.expect("{")
        stmts = []
        while not self.at("}"):
            if self.at("EOF"): self.error("unterminated block")
            stmts.append(self.parse_stmt())
        self.expect("}")
        return A.BlockStmt(stmts)

    # -- statements --
    def parse_stmt(self):
        if self.eat("let"):
            mutable = self.eat("mut")
            name = self.expect("IDENT").text
            if self.eat(":"): self.parse_type()
            self.expect("=")
            value = self.parse_expr()
            self.eat(";")  # lenient: Nova requires ';'; oracle tolerates omission
            return A.Let(name, mutable, value)
        if self.eat("return"):
            if self.eat(";"): return A.Return(None)
            if self.at("}"): return A.Return(None)
            value = self.parse_expr(); self.eat(";")
            return A.Return(value)
        if self.eat("if"):
            return self._parse_if_tail()
        if self.eat("while"):
            cond = self._parse_condition()
            return A.While(cond, self.parse_block())
        if self.eat("for"):
            mutable = self.eat("mut")
            pat = self.parse_pattern()
            self.expect("in")
            iterable = self._parse_condition()
            return A.For(pat, iterable, self.parse_block(), mutable)
        if self.eat("break"): self.eat(";"); return A.Break()
        if self.eat("continue"): self.eat(";"); return A.Continue()
        if self.eat("fail"):
            value = self.parse_expr(); self.eat(";")
            return A.Fail(value)
        if self.at("{"):
            return self.parse_block()  # bare block statement
        if self.eat("defer"):
            if self.at("{"):
                node = A.Defer(self.parse_block()); self.eat(";"); return node
            value = self.parse_expr(); self.eat(";")
            return A.Defer(value)
        # Assignment to a place (`x =`, `p.f =`, `a[i] =`) or an expression
        # statement (or tail expression without ';'). The target parses as
        # an ordinary expression; a following single `=` (not `==`) makes
        # it an assignment. Compound ops (`+=` ...) are not parsed.
        expr = self.parse_expr()
        if self.eat("="):
            value = self.parse_expr(); self.eat(";")
            if isinstance(expr, A.Var):
                return A.Assign(expr.name, value)
            if isinstance(expr, A.Field):
                return A.FieldAssign(expr.obj, expr.name, value)
            if isinstance(expr, A.Index):
                return A.IndexAssign(expr.obj, expr.indices, value)
            self.error("invalid assignment target (need a name, field, or index place)")
        self.eat(";")
        return A.ExprStmt(expr)

    def _parse_if_tail(self) -> A.If:
        cond = self._parse_condition()
        then = self.parse_block()
        els = None
        if self.eat("else"):
            els = A.If(*self._if_parts()) if self.eat("if") else self.parse_block()
        return A.If(cond, then, els)

    def _if_parts(self):
        node = self._parse_if_tail()
        return node.cond, node.then_body, node.else_body

    # -- expressions (precedence climbing; all left-assoc, eval order = parse order) --
    def parse_expr(self):
        # Range level (GRAMMAR.md §5, loosest): `logic-or [(".." | "..=")
        # [logic-or]]`, non-associative -- a second range operator is left
        # for the caller to reject. An absent right side stays None.
        left = self._binary(0)
        if self.at("..") or self.at("..="):
            inclusive = self.at("..=")
            self.pos += 1
            right = self._binary(0) if self._starts_expr() else None
            return A.Range(left, right, inclusive)
        return left

    def _starts_expr(self):
        return self.peek().kind in (
            "INT", "STRING", "BYTES", "IDENT", "(", "[", "-", "!", "&", ".",
            "scope", "shield", "spawn", "select", "match")

    # GRAMMAR.md §5 precedence, loosest first. Bitwise `| ^ &` sit between
    # comparison and shift in the grammar but are outside this subset, so
    # shift is the level directly above additive: `a + b << c` is
    # `(a + b) << c` and `a << b + c` is `a << (b + c)`.
    _LEVELS = [("||",), ("&&",), ("==", "!="), ("<", "<=", ">", ">="),
               ("<<", ">>"), ("+", "-"), ("*", "/", "%")]

    def _cast_tail(self, expr):
        """Cast suffixes (DY-CAST) wrapping one unary/postfix operand:
        `e as T`, `e as? T`, `e as! T`, `e is T`. Applied at the binary
        base so a cast binds looser than unary ops (`-1 as u8` converts
        -1) but tighter than binary ops (`a + b as i64` converts b).
        `as?`/`as!` lex as `as` + `?`/`!`."""
        while True:
            if self.at("as"):
                self.pos += 1
                op = "as"
                if self.eat("?"): op = "as?"
                elif self.eat("!"): op = "as!"
                expr = A.Cast(expr, op, self._parse_cast_target())
                continue
            if self.at("IDENT") and self.peek().text == "is":
                self.pos += 1
                expr = A.Cast(expr, "is", self._parse_cast_target())
                continue
            return expr

    def _binary(self, level):
        if level >= len(self._LEVELS): return self._cast_tail(self._unary())
        left = self._binary(level + 1)
        while self.peek().kind in self._LEVELS[level]:
            op = self.peek().kind; self.pos += 1
            left = A.Binary(op, left, self._binary(level + 1))
        return left

    def _unary(self):
        if self.at("&"):  # borrow expression `&place` / `&mut place`
            self.pos += 1
            mutable = self.eat("mut")
            return A.Borrow(self._unary(), mutable)
        if self.at("-") or self.at("!"):
            op = self.peek().kind; self.pos += 1
            # -9223372036854775808: magnitude literal is out of positive range.
            if op == "-" and self.at("INT") and self.peek().value == 2**63:
                self.pos += 1
                return self._postfix_tail(A.IntLit(I64_MIN))
            return A.Unary(op, self._unary())
        return self._postfix_tail(self._primary())

    def _parse_call_args(self):
        """At '(': consume '(' [arg {',' arg}] ')' where an arg may be
        labelled (`capacity: 4`); labels ride along as Labelled nodes."""
        self.expect("(")
        args = []
        if not self.at(")"):
            while True:
                if self.at("IDENT") and self.peek(1).kind == ":":
                    label = self.expect("IDENT").text; self.expect(":")
                    args.append(A.Labelled(label, self.parse_expr()))
                else:
                    args.append(self.parse_expr())
                if not self.eat(","): break
                if self.at(")"): break  # trailing comma tolerated
        self.expect(")")
        return args

    # -- generic type-argument capture (for indexed builtins) --
    # A capture is an int (const arg), None-ish ("&", inner), ("tuple", [...])
    # for a shape, or (name, [args]) for a named type. Mostly dropped by the
    # interpreter; `reshape_checked[Target]` mines it for the target length.
    def _capture_type_args(self):
        """At '<' or '[': consume one bracketed type-arg list, return captures."""
        angle = self.at("<")
        self.pos += 1
        args = []
        if angle:
            if self._at_gt():
                self._expect_gt(); return args
        elif self.at("]"):
            self.pos += 1; return args
        while True:
            args.append(self._capture_type_arg())
            if not self.eat(","):
                break
            if self.at("]") or (angle and self._at_gt()):
                break  # trailing comma
        if angle:
            self._expect_gt()
        else:
            self.expect("]")
        return args

    def _capture_type_arg(self):
        t = self.peek()
        if t.kind == "INT":
            self.pos += 1; return t.value
        if t.kind == "-" and self.peek(1).kind == "INT":
            v = self.peek(1).value; self.pos += 2; return -v
        if self.eat("("):
            items = []
            if not self.at(")"):
                while True:
                    items.append(self._capture_type_arg())
                    if not self.eat(","):
                        break
            self.expect(")")
            return ("tuple", items)
        if self.eat("&"):
            self.eat("mut")
            return ("&", self._capture_type_arg())
        if self.at("fn"):
            self.pos += 1
            if self.at("("):
                depth = 0
                while not self.at("EOF"):
                    if self.eat("("):
                        depth += 1
                    elif self.eat(")"):
                        depth -= 1
                        if depth == 0:
                            break
                    else:
                        self.pos += 1
            return ("fn", [])
        if self.at("."):  # enum index term `.Ctor`
            self.pos += 1
            return ("." + self.expect("IDENT").text, [])
        if self.at("IDENT"):
            name = self.expect("IDENT").text
            while self.eat("::"):
                name += "." + self.expect("IDENT").text
            if self.at("("):  # const application `Succ(N)` in a type-arg list
                self.pos += 1
                nested = []
                if not self.at(")"):
                    while True:
                        nested.append(self._capture_type_arg())
                        if not self.eat(","): break
                        if self.at(")"): break
                self.expect(")")
                return (name, nested)
            nested = self._capture_type_args() if self.at("<") or self.at("[") else []
            return (name, nested)
        self.error(f"expected a type argument, got {t.kind!r}")

    def _parse_cast_target(self):
        """One cast target type, kept as a capture descriptor (same shapes
        as _capture_type_arg, plus `('dyn', trait)` and borrow wrappers):
        `&[mut] T`, `&[mut] dyn Trait`, `dyn Trait`, or a plain type."""
        if self.at("&"):
            self.pos += 1
            mut = self.eat("mut")
            return ("&mut" if mut else "&", self._parse_cast_target())
        if self.at("IDENT") and self.peek().text == "dyn":
            self.pos += 1
            return ("dyn", self._capture_type_arg())
        return self._capture_type_arg()

    def _parse_pipe_params(self):
        """At '|': consume `|name, ...|` (labels/types tolerated, dropped),
        return the parameter names."""
        self.expect("|")
        params = []
        if not self.at("|"):
            while True:
                self.eat("mut")
                params.append(self.expect("IDENT").text)
                if self.eat(":"): self.parse_type()
                if not self.eat(","): break
                if self.at("|"): break
        self.expect("|")
        return params

    def _postfix_tail(self, expr):
        while True:
            if self.at("("):
                expr = A.Call(expr, self._parse_call_args())
                continue
            if self.at("{") and isinstance(expr, A.Call) \
                    and isinstance(expr.callee, A.Var) \
                    and (expr.callee.name in ("timeout", "retry", "every")
                         or (expr.callee.name in ("par_map", "par_reduce")
                             and self.peek(1).kind == "|")):
                # par_* trailing form is the pipe-closure spelling only:
                # a bare `{` after par_map(...) is a following block/match
                # brace, never a trailing body.
                # Trailing-block construct `timeout(d) { body }` (timers.md) /
                # trailing pipe closure `par_map(...) { |x| ... }`
                # (parallel.md section 1): parsed as a unit so the block
                # is not a bare statement.
                if self.peek(1).kind == "|":
                    self.pos += 1  # '{'
                    params = self._parse_pipe_params()
                    if self.at("{"):
                        body = self.parse_block()
                    else:
                        stmts = []
                        while not self.at("}"):
                            if self.at("EOF"):
                                self.error("unterminated trailing closure")
                            stmts.append(self.parse_stmt())
                        self.expect("}")
                        body = A.BlockStmt(stmts)
                    expr = A.TrailingCall(expr.callee.name, expr.args,
                                          A.Closure(params, body),
                                          getattr(expr, "type_args", []))
                else:
                    body = self.parse_block()
                    expr = A.TrailingCall(expr.callee.name, expr.args, body,
                                          getattr(expr, "type_args", []))
                continue
            # Generic call `name<T>(...)` / `name[T](...)` (Vec<i64>(...),
            # reshape_checked[Array[i64, 3]](...), legacy chan[T](...)):
            # speculative -- roll back unless `(` follows the closing
            # bracket, so `<` comparisons and `[` indexing keep working.
            if isinstance(expr, A.Var) and (self.at("<") or self.at("[")):
                snapshot, save = self.toks[:], self.pos
                try:
                    targs = self._capture_type_args()
                except ParseError:
                    targs = None
                if targs is not None and self.at("("):
                    expr = A.Call(expr, self._parse_call_args(), targs)
                    continue
                self.toks, self.pos = snapshot, save
            if self.at("["):
                self.pos += 1
                if self.at("..") or self.at("..="):
                    # open-start slice `[..b]` / `[..=b]` / `[..]`
                    inclusive = self.at("..=")
                    self.pos += 1
                    end = None if self.at("]") else self._binary(0)
                    self.expect("]")
                    expr = A.Index(expr, [A.Range(None, end, inclusive)])
                    continue
                indices = []
                while True:
                    ix = self.parse_expr()
                    indices.append(ix)
                    if isinstance(ix, A.Range):
                        break  # slice `s[a..b]` / `s[a..]` / `s[a..=b]`: sole index
                    if not self.eat(","):
                        break
                    if self.at("]"):
                        break
                self.expect("]")
                expr = A.Index(expr, indices)
                continue
            if self.at("."):
                self.pos += 1
                name = self.expect("IDENT").text
                targs = []
                if self.at("<"):  # generic method `x.m<T>(...)`: args dropped
                    snapshot, save = self.toks[:], self.pos
                    try:
                        targs = self._capture_type_args()
                    except ParseError:
                        targs = []
                    if not self.at("("):
                        self.toks, self.pos = snapshot, save
                        targs = []
                if self.at("("):
                    expr = A.MethodCall(expr, name, self._parse_call_args(), targs)
                else:
                    expr = A.Field(expr, name)
                continue
            if self.eat("?"):
                expr = A.Try(expr)
                continue
            break
        return expr

    def _parse_select(self) -> A.Select:
        self.expect("{")
        arms = []
        while not self.at("}"):
            if self.at("EOF"): self.error("unterminated select")
            if self.at("IDENT") and self.peek().text == "_" and self.peek(1).kind == "=>":
                self.pos += 1; guard = None
            else:
                guard = self.parse_expr()
            self.expect("=>")
            result = self.parse_block() if self.at("{") else self.parse_expr()
            arms.append(A.SelectArm(guard, result))
            self.eat(",")
        self.expect("}")
        return A.Select(arms)

    def _parse_struct_inits(self):
        """At '{': consume `{ field [: expr] {, ...} }` (bare field = shorthand)."""
        self.expect("{")
        inits = []
        while not self.at("}"):
            if self.at("EOF"):
                self.error("unterminated struct literal")
            fname = self.expect("IDENT").text
            inits.append((fname, self.parse_expr() if self.eat(":") else A.Var(fname)))
            if not self.eat(","):
                break
        self.expect("}")
        return inits

    def _parse_condition(self):
        prev = self._cond_first
        self._cond_first = True
        try:
            return self.parse_expr()
        finally:
            self._cond_first = prev

    def _parse_match(self) -> A.Match:
        scrutinee = self._parse_condition()
        self.expect("{")
        arms = []
        while not self.at("}"):
            if self.at("EOF"):
                self.error("unterminated match")
            pat = self.parse_pattern()
            alternatives = pat.alternatives if isinstance(pat, A.OrPat) else [pat]
            guard = self.parse_expr() if self.eat("when") else None
            self.expect("=>")
            if self.eat("fail"):
                result = A.Fail(self.parse_expr())
            elif self.at("{"):
                result = self.parse_block()
            else:
                result = self.parse_expr()
            self.eat(",")  # arm terminator (leniently optional, like `;`)
            arms.append(A.MatchArm(alternatives, guard, result))
        self.expect("}")
        return A.Match(scrutinee, arms)

    def parse_pattern(self):
        """Pattern alternatives `p1 | p2 | ...` (GRAMMAR.md section 5.1)."""
        first = self._parse_single_pattern()
        if not self.at("|"):
            return first
        alternatives = [first]
        while self.eat("|"):
            alternatives.append(self._parse_single_pattern())
        return A.OrPat(alternatives)

    def _parse_single_pattern(self):
        mode = None
        if self.eat("&"):
            mode = "&"
        elif self.at("IDENT") and self.peek().text in ("move", "inout"):
            mode = self.peek().text; self.pos += 1
        core = self._pattern_core()
        if self.eat("@"):
            if not isinstance(core, A.BindPat):
                self.error("'@' needs a plain binding name on its left")
            core = A.AtPat(core.name, self._parse_single_pattern())
        return A.ModePat(mode, core) if mode else core

    def _pattern_core(self):
        if self.eat("."):
            variant = self.expect("IDENT").text
            if self.eat("("):
                subs = []
                if not self.at(")"):
                    while True:
                        subs.append(self.parse_pattern())
                        if not self.eat(","):
                            break
                        if self.at(")"):
                            break
                self.expect(")")
                return A.CtorPat(variant, subs, None)
            if self.at("{"):
                fields, rest = self._parse_struct_pattern_fields()
                return A.CtorPat(variant, None, fields, rest)
            return A.CtorPat(variant, None, None)
        t = self.peek()
        if t.kind == "INT":
            self.pos += 1
            return A.LitPat(self._int_value(t))
        if t.kind == "STRING":
            if type(t.value) is not str:
                self.error("string interpolation is not allowed in a pattern")
            self.pos += 1; return A.LitPat(t.value)
        if t.kind == "-" and self.peek(1).kind == "INT":
            tok = self.peek(1); self.pos += 2
            if tok.value == 2**63:
                return A.LitPat(I64_MIN)
            if tok.value > 2**63:
                raise ParseError(f"integer literal {tok.text!r} overflows i64",
                                 tok.line, tok.col)
            return A.LitPat(-tok.value)
        if self.eat("("):
            if self.eat(")"):
                return A.LitPat(None)
            subs = [self.parse_pattern()]
            while self.eat(","):
                if self.at(")"):
                    break
                subs.append(self.parse_pattern())
            self.expect(")")
            return subs[0] if len(subs) == 1 else A.TuplePat(subs)
        if t.kind == "IDENT":
            self.pos += 1
            if t.text == "true": return A.LitPat(True)
            if t.text == "false": return A.LitPat(False)
            if t.text == "_": return A.WildcardPat()
            if self.at("{"):
                fields, rest = self._parse_struct_pattern_fields()
                return A.StructPat(t.text, fields, rest)
            if self.at("<") and t.text in self._struct_names:
                snapshot, save = self.toks[:], self.pos
                try:
                    self._capture_type_args()
                except ParseError:
                    self.toks, self.pos = snapshot, save
                else:
                    if self.at("{"):
                        fields, rest = self._parse_struct_pattern_fields()
                        return A.StructPat(t.text, fields, rest)
                    self.toks, self.pos = snapshot, save
            return A.BindPat(t.text)
        self.error(f"expected a pattern, got {t.kind!r}")

    def _parse_struct_pattern_fields(self):
        """At '{': consume `{ [field [: pattern] {, ...}] [..] }`."""
        self.expect("{")
        fields, rest = [], False
        while not self.at("}"):
            if self.at("EOF"):
                self.error("unterminated struct pattern")
            if self.eat(".."):
                rest = True
                self.eat(",")
                continue
            fname = self.expect("IDENT").text
            if self.eat(":"):
                pat = self.parse_pattern()
            else:
                pat = A.WildcardPat() if fname == "_" else A.BindPat(fname)
            fields.append((fname, pat))
            if not self.eat(","):
                break
        self.expect("}")
        return fields, rest

    def _primary(self):
        cond_first = self._cond_first
        self._cond_first = False
        if self.eat("scope"): return A.Scope(self.parse_block())
        if self.eat("shield"): return A.Shield(self.parse_block())
        if self.eat("spawn"): return A.Spawn(self.parse_block())
        if self.eat("select"): return self._parse_select()
        if self.eat("match"): return self._parse_match()
        if self.at("|"):  # pipe closure `|x, y| expr` / `|x| { ... }`
            params = self._parse_pipe_params()
            body = self.parse_block() if self.at("{") else self.parse_expr()
            return A.Closure(params, body)
        t = self.peek()
        if t.kind == "INT":
            self.pos += 1
            return A.IntLit(self._int_value(t))
        if t.kind == "STRING":
            self.pos += 1; return self._string_node(t)
        if t.kind == "BYTES":
            self.pos += 1; return A.BytesLit(t.value)
        if self.at("."):
            self.pos += 1
            variant = self.expect("IDENT").text
            if self.at("("):
                return A.CtorExpr(variant, self._parse_call_args(), None)
            if self.at("{"):
                return A.CtorExpr(variant, None, self._parse_struct_inits())
            return A.CtorExpr(variant, None, None)
        if self.at("["):
            self.pos += 1
            items = []
            if not self.at("]"):
                while True:
                    items.append(self.parse_expr())
                    if not self.eat(","):
                        break
                    if self.at("]"):
                        break
            self.expect("]")
            return A.ListLit(items)
        if t.kind == "IDENT":
            self.pos += 1
            if t.text == "true": return A.BoolLit(True)
            if t.text == "false": return A.BoolLit(False)
            if self.at("::"):  # path expression `Type::assoc` / `a::b::f`
                parts = [t.text]
                while self.eat("::"):
                    parts.append(self.expect("IDENT").text)
                if not cond_first and self.at("{") \
                        and parts[-1] in self._struct_names:
                    return A.StructLit(parts[-1], self._parse_struct_inits())
                return A.PathExpr(parts)
            # Declared structs anywhere in the file, plus any capitalised
            # name (unknown types then trap dynamically as unbound structs,
            # instead of misparsing as Var + block). Lowercase names stay
            # Vars so `if ready { .. }` conditions keep parsing.
            if not cond_first and (t.text in self._struct_names or t.text[:1].isupper()):
                if self.at("{"):
                    return A.StructLit(t.text, self._parse_struct_inits())
                if self.at("<"):
                    snapshot, save = self.toks[:], self.pos
                    try:
                        self._capture_type_args()
                    except ParseError:
                        self.toks, self.pos = snapshot, save
                    else:
                        if self.at("{"):
                            return A.StructLit(t.text, self._parse_struct_inits())
                        self.toks, self.pos = snapshot, save
            return A.Var(t.text)
        if self.eat("("):
            if self.eat(")"):
                return A.UnitLit()
            first = self.parse_expr()
            if self.eat(","):
                items = [first]
                while not self.at(")"):
                    items.append(self.parse_expr())
                    if not self.eat(","):
                        break
                self.expect(")")
                return A.TupleLit(items)
            self.expect(")")
            return first
        self.error(f"expected expression, got {t.kind!r}")

    def _string_node(self, tok):
        """STRING token -> StrLit, or InterpStr when the lexer recorded
        hole parts (each hole's raw source is sub-parsed as an expr)."""
        v = tok.value
        if type(v) is str:
            return A.StrLit(v)
        parts = []
        for seg in v:
            if type(seg) is str:
                parts.append(A.StrLit(seg))
            else:
                parts.append(self._parse_hole(seg[1], tok))
        return A.InterpStr(parts)

    def _parse_hole(self, src: str, tok):
        try:
            sub = Parser(src)
        except ParseError as e:
            raise ParseError(f"bad interpolation hole {{{src}}}: {e.message}",
                             tok.line, tok.col)
        sub._struct_names = set(self._struct_names) | sub._struct_names
        try:
            expr = sub.parse_expr()
        except ParseError as e:
            raise ParseError(f"bad interpolation hole {{{src}}}: {e.message}",
                             tok.line, tok.col)
        if not sub.at("EOF"):
            t = sub.peek()
            raise ParseError(
                f"bad interpolation hole {{{src}}}: unexpected {t.kind!r} "
                "(format specifiers are not supported)",
                tok.line, tok.col)
        return expr

    @staticmethod
    def _int_value(tok) -> int:
        # SPEC-0001 Numerics: literal overflow is a compile error, not a trap.
        if tok.value > I64_MAX:
            raise ParseError(f"integer literal {tok.text!r} overflows i64", tok.line, tok.col)
        return tok.value


def parse(source: str) -> list:
    return Parser(source).parse_program()

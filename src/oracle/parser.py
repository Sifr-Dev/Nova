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
        fns = []
        while not self.at("EOF"):
            self.eat("pub")  # module visibility: parsed, dropped (oracle subset)
            fns.append(self.parse_fn())
        return fns

    def parse_fn(self) -> A.FnDecl:
        self.expect("fn")
        name = self.expect("IDENT").text
        self.expect("(")
        params = []
        if not self.at(")"):
            while True:
                self.eat("mut")  # `mut x: T` params: parsed, mutability dropped
                params.append(self.expect("IDENT").text)
                if self.eat(":"): self.parse_type()
                if not self.eat(","): break
        self.expect(")")
        if self.eat("->"): self.parse_type()
        # optional effect set: !{...} (parsed, ignored -- oracle has no effects)
        if self.eat("!"):
            self.expect("{")
            while not self.at("}"):
                if self.at("EOF"): self.error("unterminated effect set")
                self.pos += 1
            self.expect("}")
        return A.FnDecl(name, params, self.parse_block())

    def parse_type(self):
        """Skip one type: IDENT [<type,...> | [type,...]] | '(' [type,...] ')' | IDENT '.' IDENT ..."""
        if self.eat("("):
            if not self.at(")"):
                while True:
                    self.parse_type()
                    if not self.eat(","): break
            self.expect(")"); return
        if self.eat("&"):
            self.eat("mut"); self.parse_type(); return
        if not self.at("IDENT"): self.error("expected a type")
        self.pos += 1
        while self.eat("."):
            if not self.at("IDENT"): self.error("expected identifier after '.' in type")
            self.pos += 1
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
            cond = self.parse_expr()
            return A.While(cond, self.parse_block())
        if self.eat("break"): self.eat(";"); return A.Break()
        if self.eat("continue"): self.eat(";"); return A.Continue()
        if self.eat("defer"):
            if self.at("{"):
                node = A.Defer(self.parse_block()); self.eat(";"); return node
            value = self.parse_expr(); self.eat(";")
            return A.Defer(value)
        if self.at("IDENT") and self.peek(1).kind == "=":
            name = self.expect("IDENT").text; self.expect("=")
            value = self.parse_expr(); self.eat(";")
            return A.Assign(name, value)
        # expression statement (or tail expression without ';')
        expr = self.parse_expr()
        self.eat(";")
        return A.ExprStmt(expr)

    def _parse_if_tail(self) -> A.If:
        cond = self.parse_expr()
        then = self.parse_block()
        els = None
        if self.eat("else"):
            els = A.If(*self._if_parts()) if self.eat("if") else self.parse_block()
        return A.If(cond, then, els)

    def _if_parts(self):
        node = self._parse_if_tail()
        return node.cond, node.then_body, node.else_body

    # -- expressions (precedence climbing; all left-assoc, eval order = parse order) --
    def parse_expr(self): return self._binary(0)

    # GRAMMAR.md §5 precedence, loosest first. Bitwise `| ^ &` sit between
    # comparison and shift in the grammar but are outside this subset, so
    # shift is the level directly above additive: `a + b << c` is
    # `(a + b) << c` and `a << b + c` is `a << (b + c)`.
    _LEVELS = [("||",), ("&&",), ("==", "!="), ("<", "<=", ">", ">="),
               ("<<", ">>"), ("+", "-"), ("*", "/", "%")]

    def _binary(self, level):
        if level >= len(self._LEVELS): return self._unary()
        left = self._binary(level + 1)
        while self.peek().kind in self._LEVELS[level]:
            op = self.peek().kind; self.pos += 1
            left = A.Binary(op, left, self._binary(level + 1))
        return left

    def _unary(self):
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

    def _postfix_tail(self, expr):
        while True:
            if self.at("("):
                expr = A.Call(expr, self._parse_call_args())
                continue
            # chan<T>(...) / legacy chan[T](...): generic args parsed & dropped.
            # Only for the literal name `chan`, so `<` stays a comparison elsewhere.
            if isinstance(expr, A.Var) and expr.name == "chan" and self.at("<"):
                self.pos += 1
                if not self._at_gt():
                    while True:
                        self._parse_type_arg()
                        if not self.eat(","): break
                self._expect_gt(); continue
            if isinstance(expr, A.Var) and expr.name == "chan" and self.at("["):
                self.pos += 1
                if not self.at("]"):
                    while True:
                        self._parse_type_arg()
                        if not self.eat(","): break
                self.expect("]"); continue
            if self.at("."):
                self.pos += 1
                name = self.expect("IDENT").text
                if self.at("("):
                    expr = A.MethodCall(expr, name, self._parse_call_args())
                else:
                    expr = A.Field(expr, name)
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

    def _primary(self):
        if self.eat("scope"): return A.Scope(self.parse_block())
        if self.eat("shield"): return A.Shield(self.parse_block())
        if self.eat("spawn"): return A.Spawn(self.parse_block())
        if self.eat("select"): return self._parse_select()
        t = self.peek()
        if t.kind == "INT":
            self.pos += 1
            return A.IntLit(self._int_value(t))
        if t.kind == "STRING":
            self.pos += 1; return A.StrLit(t.value)
        if t.kind == "IDENT":
            self.pos += 1
            if t.text == "true": return A.BoolLit(True)
            if t.text == "false": return A.BoolLit(False)
            return A.Var(t.text)
        if self.eat("("):
            inner = self.parse_expr(); self.expect(")"); return inner
        self.error(f"expected expression, got {t.kind!r}")

    @staticmethod
    def _int_value(tok) -> int:
        # SPEC-0001 Numerics: literal overflow is a compile error, not a trap.
        if tok.value > I64_MAX:
            raise ParseError(f"integer literal {tok.text!r} overflows i64", tok.line, tok.col)
        return tok.value


def parse(source: str) -> list:
    return Parser(source).parse_program()

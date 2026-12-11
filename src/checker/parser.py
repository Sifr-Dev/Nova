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
        fns = []
        while not self.at("EOF"):
            fns.append(self.parse_fn())
        return fns

    def parse_fn(self) -> A.FnDecl:
        self.eat("pub")
        kw = self.expect("fn")
        name = self.expect("IDENT")
        self.expect("(")
        params = []
        if not self.at(")"):
            while True:
                p_tok = self.peek()
                mutable = self.eat("mut")
                pname = self.expect("IDENT")
                self.expect(":", "SV205")
                pty = self.parse_type()
                params.append(A.Param(pname.text, mutable, pty, p_tok.line, p_tok.col))
                if not self.eat(","):
                    break
                if self.at(")"):
                    break  # trailing comma
        self.expect(")")
        ret = None
        if self.eat("->"):
            ret = self.parse_type()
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
        body = self.parse_block()
        return A.FnDecl(name.text, params, ret, effects, has_effect_set,
                        body, kw.line, kw.col)

    def parse_type(self):
        t = self.peek()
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
        name = self.expect("IDENT").text
        while self.eat("::"):
            name = self.expect("IDENT").text  # last segment names the type
        args = []
        if self.eat("<"):
            if not self._at_gt():
                while True:
                    args.append(self.parse_type())
                    if not self.eat(","):
                        break
            self._expect_gt()
        return A.PathType(name, args, t.line, t.col)

    # -- blocks / statements --
    def parse_block(self) -> A.BlockStmt:
        open_tok = self.expect("{")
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
            cond = self.parse_expr()
            body = self.parse_block()
            if self.at(";"):
                tok = self.peek()
                raise ParseError("';' forbidden after block statement (SV203)",
                                 tok.line, tok.col, "SV203")
            return A.While(cond, body, t.line, t.col)
        # general expression: assignment / expr-stmt / tail / block-headed stmt
        expr = self.parse_expr()
        if self.eat("="):
            if not (isinstance(expr, A.Var)
                    or (isinstance(expr, A.Unary) and expr.op == "*")):
                self.error("assignment place must be a variable or *place (subset)")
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

    def _parse_let(self):
        kw = self.expect("let")
        mutable = self.eat("mut")
        name = self.expect("IDENT")
        ty = None
        if self.eat(":"):
            ty = self.parse_type()
        self.expect("=")
        value = self.parse_expr()
        self._semi("`let` statement")
        return A.Let(name.text, mutable, value, ty, kw.line, kw.col)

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
        return self._binary(0)

    _LEVELS = [("||",), ("&&",), ("==", "!="), ("<", "<=", ">", ">="),
               ("+", "-"), ("*", "/", "%")]

    def _binary(self, level):
        if level >= len(self._LEVELS):
            return self._unary()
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

    def _postfix_tail(self, expr):
        while True:
            if self.at("("):
                t = self.peek(); self.pos += 1
                args = []
                if not self.at(")"):
                    while True:
                        args.append(self.parse_expr())
                        if not self.eat(","):
                            break
                self.expect(")")
                expr = A.Call(expr, args, t.line, t.col)
            elif self.eat("."):
                name = self.expect("IDENT")
                expr = A.Field(expr, name.text, name.line, name.col)
            elif self.at("?"):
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
        if t.kind == "true":
            self.pos += 1
            return A.BoolLit(True, t.line, t.col)
        if t.kind == "false":
            self.pos += 1
            return A.BoolLit(False, t.line, t.col)
        if t.kind == "IDENT":
            self.pos += 1
            return A.Var(t.text, t.line, t.col)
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
        if self.at("if"):
            return self._parse_if()
        if self.eat("scope"):
            return A.Scope(self.parse_block(), t.line, t.col)
        if self.eat("spawn"):
            return A.Spawn(self.parse_block(), t.line, t.col)
        if self.at("{"):
            return A.BlockExpr(self.parse_block(), t.line, t.col)
        self.error(f"expected expression, got {t.kind!r} ({t.text!r})")

    def _parse_if(self):
        t = self.expect("if")
        cond = self.parse_expr()
        then = self.parse_block()
        els = None
        if self.eat("else"):
            els = self._parse_if() if self.at("if") else self.parse_block()
        return A.If(cond, then, els, t.line, t.col)


def parse(source: str) -> list:
    """Parse a checker-subset program. Raises ParseError (incl. SV201 missing
    ';') -- parse failures never reach the checker as Diagnostics."""
    return Parser(source).parse_program()

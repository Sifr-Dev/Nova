"""Codegen-local extended frontend additions: array literals,
indexing, `Array[T, N]` types, ranges, and `for` loops.

Structs, enums, leading-dot constructors and `match` are parsed by
the checker parser itself (``checker.parser`` / ``checker.ast_nodes``:
``StructDecl``, ``EnumDecl``, ``StructLit``, ``CtorExpr``,
``MatchExpr``, patterns) and reach codegen through the normal
checker-first route in ``compiler.lower_source``. The checker parser
now also accepts list literals, single indexing, `for` over an array
and `Array[T, N]`; ``compiler`` canonicalises those checker nodes to
the forms below at its validation boundary. Range iterations
(``for i in lo..hi``) are still outside the checker subset, so
programs using them fail checker parsing and are retried here. This
parser subclasses the checker parser (inheriting fn/block/statement
parsing and SV201/SV203 termination) and overrides only
``parse_type``, ``_parse_block_item``, ``_postfix_tail`` and
``_primary``.

The range/`For` nodes below live here (not in
``checker.ast_nodes``); a range node is only meaningful as a `for`
iterable, and codegen rejects it elsewhere. Slices (`xs[1..2]`) are
a parse error in this subset.
"""
from __future__ import annotations

import sys
from dataclasses import dataclass, field
from pathlib import Path

_SRC_DIR = Path(__file__).resolve().parents[1]
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from checker import ast_nodes as _A  # noqa: E402
from checker.lexer import ParseError  # noqa: E402
from checker.parser import Parser as _CheckerParser  # noqa: E402

__all__ = [
    "ArrayLit", "ArrayType", "For", "Index", "RangeExpr",
    "parse_extended",
]


@dataclass
class ArrayType:
    elem: object = None
    length: int = 0
    line: int = 0
    col: int = 0


@dataclass
class ArrayLit:
    elems: list = field(default_factory=list)
    line: int = 0
    col: int = 0


@dataclass
class Index:
    base: object = None
    index: object = None
    line: int = 0
    col: int = 0


@dataclass
class RangeExpr:
    start: object = None
    end: object = None
    inclusive: bool = False
    line: int = 0
    col: int = 0


@dataclass
class For:
    var: object = None                            # str, or None for `_`
    iterable: object = None
    body: object = None                           # BlockStmt
    line: int = 0
    col: int = 0


class _ExtendedParser(_CheckerParser):
    def parse_type(self):
        t = self.peek()
        if (self.at("IDENT") and t.text == "Array"
                and self.peek(1).kind in ("[", "<")):
            self.pos += 1  # 'Array'
            bracket = self.eat("[")
            if not bracket:
                self.expect("<")
            elem = self.parse_type()
            self.expect(",")
            if self.at("-"):
                self.error("Array length must be a non-negative integer")
            length = self.expect("INT")
            self.eat(",")  # trailing comma tolerated
            if bracket:
                self.expect("]")
            else:
                self._expect_gt()
            return ArrayType(elem, length.value, t.line, t.col)
        return super().parse_type()

    def _parse_block_item(self):
        # Checker copy (let/return/fail/break/continue/while/general),
        # plus the `for` branch and Index as an assignment place.
        if self.at("let"):
            return self._parse_let()
        if self.at("return"):
            return self._parse_return()
        if self.at("fail"):
            t = self.peek(); self.pos += 1
            value = self.parse_expr()
            self._semi("`fail` statement")
            return _A.Fail(value, t.line, t.col)
        if self.at("break"):
            t = self.peek(); self.pos += 1
            self._semi("`break`")
            return _A.Break(t.line, t.col)
        if self.at("continue"):
            t = self.peek(); self.pos += 1
            self._semi("`continue`")
            return _A.Continue(t.line, t.col)
        if self.at("while"):
            t = self.peek(); self.pos += 1
            cond = self._parse_cond_expr()
            body = self.parse_block()
            if self.at(";"):
                tok = self.peek()
                raise ParseError("';' forbidden after block statement (SV203)",
                                 tok.line, tok.col, "SV203")
            return _A.While(cond, body, t.line, t.col)
        if self.at("for"):
            return self._parse_for()
        expr = self.parse_expr()
        if self.eat("="):
            if not (isinstance(expr, (_A.Var, _A.Field, Index))
                    or (isinstance(expr, _A.Unary) and expr.op == "*")):
                self.error("assignment place must be a variable, field, "
                           "index, or *place (subset)")
            value = self.parse_expr()
            self._semi("assignment")
            return _A.Assign(expr, value, getattr(expr, "line", 0),
                             getattr(expr, "col", 0))
        if _A._is_block_headed(expr):
            if self.at(";"):
                tok = self.peek()
                raise ParseError("';' forbidden after block statement (SV203)",
                                 tok.line, tok.col, "SV203")
            if self.at("}"):
                return _A.BlockStmt([], expr)
            return _A.ExprStmt(expr, getattr(expr, "line", 0),
                               getattr(expr, "col", 0))
        return self._expr_item_tail(expr)

    def _parse_for(self) -> For:
        t = self.expect("for")
        if self.at("IDENT") and self.peek().text == "_":
            self.pos += 1
            var = None
        else:
            var = self.expect("IDENT").text
        self.expect("in")
        iterable = self._parse_cond_expr()
        if self.at("..") or self.at("..="):
            inclusive = self.at("..=")
            self.pos += 1
            end = self._parse_cond_expr()
            iterable = RangeExpr(iterable, end, inclusive, t.line, t.col)
        body = self.parse_block()
        if self.at(";"):
            tok = self.peek()
            raise ParseError("';' forbidden after block statement (SV203)",
                             tok.line, tok.col, "SV203")
        return For(var, iterable, body, t.line, t.col)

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
                expr = _A.Call(expr, args, t.line, t.col)
            elif self.eat("."):
                name = self.expect("IDENT")
                expr = _A.Field(expr, name.text, name.line, name.col)
            elif self.at("["):
                t = self.peek(); self.pos += 1
                index = self.parse_expr()
                if self.at("..") or self.at("..="):
                    self.error("slices are outside the codegen subset "
                               "(single index only)")
                self.expect("]")
                expr = Index(expr, index, t.line, t.col)
            elif self.at("?"):
                t = self.peek(); self.pos += 1
                expr = _A.Try(expr, t.line, t.col)
            else:
                return expr

    def _primary(self):
        if self.at("["):
            open_tok = self.expect("[")
            elems = []
            if not self.at("]"):
                while True:
                    elems.append(self.parse_expr())
                    if not self.eat(","):
                        break
                    if self.at("]"):
                        break
            self.expect("]")
            return ArrayLit(elems, open_tok.line, open_tok.col)
        return super()._primary()


def parse_extended(source: str) -> list:
    """Parse a program using the array/for extension (checker decls
    plus codegen-local For/Index/ArrayLit nodes where used). Raises
    the checker's ParseError."""
    return _ExtendedParser(source).parse_program()

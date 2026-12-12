"""Codegen-local extended frontend: sequences, interpolation and loops.

In addition to array literals/indexing, `Array[T, N]` types and ranges,
this frontend preserves interpolation holes, char literals and Tensor
multi-indices for the direct-ELF subset.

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
parsing and SV201/SV203 termination) and overrides tokenization plus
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
from checker.lexer import KEYWORDS, ParseError, Token  # noqa: E402
from checker.parser import Parser as _CheckerParser  # noqa: E402

__all__ = [
    "ArrayLit", "ArrayType", "CharLit", "For", "Index", "InterpStr",
    "RangeExpr", "TensorIndex", "parse_extended",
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
class TensorIndex:
    base: object = None
    indices: list = field(default_factory=list)
    line: int = 0
    col: int = 0


@dataclass
class InterpStr:
    parts: list = field(default_factory=list)  # StrLit segments + hole exprs
    line: int = 0
    col: int = 0


@dataclass
class CharLit:
    value: str = ""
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
    def __init__(self, source: str):
        # The checker lexer treats interpolation as plain text. Reuse the
        # oracle's hole-aware lexer, adapting its tokens to the checker parser
        # (and its ParseError type) without changing the shared frontends.
        from oracle.lexer import ParseError as OracleParseError, tokenize
        try:
            raw = tokenize(source)
        except OracleParseError as e:
            raise ParseError(e.message, e.line, e.col, "SV205") from None
        source_lines = source.splitlines()
        self.toks = []
        for tok in raw:
            kind = tok.text if tok.text in KEYWORDS else tok.kind
            if (kind == "STRING" and 0 < tok.line <= len(source_lines)
                    and 0 < tok.col <= len(source_lines[tok.line - 1])
                    and source_lines[tok.line - 1][tok.col - 1] == "'"):
                kind = "CHAR"
            self.toks.append(Token(kind, tok.text, tok.line, tok.col, tok.value))
        self.pos = 0
        self._ban_struct_lit_once = False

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
            if not (isinstance(expr, (_A.Var, _A.Field, Index, TensorIndex))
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
                t = self.peek()
                args = self._parse_call_args()
                expr = _A.Call(expr, args, t.line, t.col,
                               list(getattr(expr, "type_args", []) or []))
            elif self.eat("."):
                name = self.expect("IDENT")
                expr = _A.Field(expr, name.text, name.line, name.col)
            elif self.at("["):
                if isinstance(expr, _A.Var):
                    if expr.name == "reshape_checked":
                        t = self.expect("[")
                        target = self._parse_type_arg()
                        self.expect("]")
                        args = self._parse_call_args()
                        expr = _A.Call(expr, args, t.line, t.col, [target])
                        continue
                    call = self._try_square_generic_call(expr)
                    if call is not None:
                        expr = call
                        continue
                t = self.peek(); self.pos += 1
                indices = []
                if not self.at("]"):
                    while True:
                        indices.append(self.parse_expr())
                        if not self.eat(","):
                            break
                        if self.at("]"):
                            break
                self.expect("]")
                if len(indices) == 1:
                    expr = Index(expr, indices[0], t.line, t.col)
                else:
                    expr = TensorIndex(expr, indices, t.line, t.col)
            elif self.at("?"):
                t = self.peek(); self.pos += 1
                expr = _A.Try(expr, t.line, t.col)
            else:
                return expr

    def _primary(self):
        if self.at("CHAR"):
            tok = self.expect("CHAR")
            return CharLit(tok.value, tok.line, tok.col)
        if self.at("STRING") and type(self.peek().value) is list:
            tok = self.expect("STRING")
            parts = []
            for part in tok.value:
                if type(part) is str:
                    parts.append(_A.StrLit(part, tok.line, tok.col))
                    continue
                try:
                    sub = _ExtendedParser(part[1])
                    expr = sub.parse_expr()
                    if not sub.at("EOF"):
                        raise ParseError("unexpected tokens in interpolation hole",
                                         tok.line, tok.col, "SV205")
                except ParseError as e:
                    raise ParseError(f"bad interpolation hole: {e.message}",
                                     tok.line, tok.col, "SV205") from None
                parts.append(expr)
            return InterpStr(parts, tok.line, tok.col)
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

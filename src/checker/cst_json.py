"""Rust CST JSON -> checker AST conversion (roadmap step 1).

Optional input path parallel to the direct Python parser in ``parser.py``
(which is kept unchanged): ``check_source_json(json_text)`` takes the
lossless CST JSON emitted by ``nova-parser --json`` (format
``nova-cst-json``, version 1; see ``src/parser/src/json_cst.rs``),
converts it to the same ``ast_nodes`` the checker already consumes, and
runs ``check_program``. It returns ``list[Diagnostic]`` exactly like
``check_source``; malformed JSON / losslessness violations raise
``ParseError``.

Supported subset (mirrors the Python parser's subset):

* declarations: ``FnDecl``/``FnHead`` (trait heads; ``comptime`` carried
  through), ``StructDecl``, ``EnumDecl``, ``TraitDecl``, ``ImplDecl``
  (incl. associated-type bindings and trait consts), ``TypeAliasDecl``;
  generics/where-bounds/bounds parsed and dropped like the Python
  parser (``Fn(...)`` bounds are unsupported).
* types: path types (angle args + the ``Array``/``Tensor``/``Bytes``
  square form, as ``TypeArg`` nodes), ``&T``/``&mut T``, tuples/unit,
  projections ``<T as Trait>::Assoc``, ``dyn Trait`` (``TypeDyn``).
* statements: let (binding/tuple/struct patterns), assign (``=`` only),
  expr statements, return/fail/break/continue, block statements, tail
  expressions, ``while``/``for`` (as statements, as in ``parser.py``).
* expressions: int/str/bool/unit/tuple/list/bytes literals, vars and
  ``a::b`` paths, ``.Ctor`` construction (incl. call form), struct
  literals, calls (labelled args, turbofish/square type args carried on
  both the ``Var`` and the ``Call`` as the Python parser does), field
  access, indexing/multi-index, unary ``-``/``!``, borrows ``&``/``&mut``,
  the binary ops the Python parser knows, postfix ``?``, casts
  (``Cast``: ``is``/``as``/``as?``/``as!``), pipe closures (``Closure``;
  trailing ``par_map``/``par_reduce`` closures ride as the final call
  argument, like the Python parser), ``if``, ``match`` (incl. ``fail``
  arms and block arms), ``scope``/``spawn``, trailing-block timer calls
  (``timeout``/``retry``/``every`` with an optional ``|tick|`` header,
  as ``TrailingCall``), bare blocks, and grouping (unwrapped).
* patterns: wildcard/binding/int/str/char/bool literals, dotted ctors,
  struct patterns, tuples, ``name @ pat``, ``&``/``inout``/``move`` modes.

Everything else raises :class:`UnsupportedCstNodeError` (a ``ParseError``
subclass naming the CST ``kind``) instead of silently producing a wrong
AST: ``use``/``const``/``mod`` declarations, fn types, ``Fn(...)``
trait refs, ``select``/``shield``, ranges, slices, ``defer``, float
literals, bitwise ``| ^ &`` binary ops, compound assignments
(``+=`` ...), non-int index consts, and method type arguments. That is
the documented fallback: callers see a clear "unsupported CST node
<kind>" parse-level error, never a fabricated checker diagnostic.

Line/col are recovered from byte spans over the reconstructed source
(the JSON token stream must reconstruct ``source`` exactly, verified
here); identifiers are NFC-normalized to match ``lexer.py`` identity.
"""
from __future__ import annotations

import json
import unicodedata

from . import ast_nodes as A
from .checker import check_program
from .lexer import ParseError

I64_MIN, I64_MAX = -(2**63), 2**63 - 1

#: CST kinds this converter deliberately refuses (see module docstring).
UNSUPPORTED_CST_KINDS = (
    "UseDecl", "ConstDecl", "ModDecl",
    "TypeFn", "TraitRefFn",
    "Select", "Shield",
    "DeferExprStmt", "DeferBlockStmt",
)


class UnsupportedCstNodeError(ParseError):
    """A Rust CST node outside the checker subset (parse-level, SV205).

    Subclasses ``ParseError`` so existing ``except ParseError`` callers
    treat it as "does not reach the checker", like a direct-parser
    rejection; ``kind`` names the offending CST node kind.
    """

    def __init__(self, kind: str, message: str, line: int = 1, col: int = 1):
        super().__init__(
            f"unsupported CST node {kind!r}: {message} "
            f"(outside the checker subset; see checker/cst_json.py)",
            line, col, "SV205")
        self.kind = kind
        self.cst_kind = kind


def _ident(text) -> str:
    """NFC-normalize an identifier, mirroring checker/lexer.py identity."""
    return unicodedata.normalize("NFC", str(text))


def _parse_int_text(text: str):
    """Parse a Rust integer-literal spelling (decimal/0x/0o/0b, ``_``s,
    optional leading ``-``) to a Python int, or None if not an integer."""
    t = str(text).replace("_", "")
    sign = 1
    if t.startswith("-"):
        sign, t = -1, t[1:]
    elif t.startswith("+"):
        t = t[1:]
    if not t:
        return None
    try:
        if t.startswith(("0x", "0X", "0o", "0O", "0b", "0B")):
            return sign * int(t, 0)
        if all("0" <= c <= "9" for c in t):
            return sign * int(t, 10)
    except ValueError:
        return None
    return None


_BINARY_OPS = {"||", "&&", "==", "!=", "<", "<=", ">", ">=",
               "<<", ">>", "+", "-", "*", "/", "%"}


class _Converter:
    def __init__(self, doc: dict):
        if not isinstance(doc, dict):
            raise ParseError("CST JSON document must be an object", 1, 1)
        if doc.get("format") != "nova-cst-json":
            raise ParseError(
                f"expected nova-cst-json document, got format "
                f"{doc.get('format')!r}", 1, 1)
        if doc.get("version") != 1:
            raise ParseError(
                f"unsupported CST JSON version {doc.get('version')!r} "
                f"(expected 1)", 1, 1)
        root = doc.get("root")
        if not isinstance(root, dict) or root.get("kind") != "SourceFile":
            raise ParseError("CST JSON root must be a SourceFile node", 1, 1)
        self.root = root
        tokens = doc.get("tokens") or root.get("tokens") or []
        rebuilt = "".join(
            str(t.get("leading_trivia", "")) + str(t.get("text", ""))
            for t in tokens if isinstance(t, dict))
        source = doc.get("source")
        if source is None:
            source = rebuilt
        elif tokens and rebuilt != source:
            raise ParseError(
                "CST JSON is not lossless: token stream does not "
                "reconstruct the source", 1, 1)
        self.source = source
        self._src_bytes = source.encode("utf-8")
        self._lc_cache: dict[int, tuple[int, int]] = {}

    # -- position helpers --
    def lc(self, node):
        if isinstance(node, dict) and node.get("kind") == "Token" \
                and "line" in node and "col" in node:
            return int(node["line"]), int(node["col"])
        span = (node or {}).get("span") or {}
        start = int(span.get("start", 0))
        if start in self._lc_cache:
            return self._lc_cache[start]
        prefix = self._src_bytes[:start].decode("utf-8", "replace")
        line = prefix.count("\n") + 1
        last = prefix.rfind("\n")
        col = len(prefix) + 1 if last < 0 else len(prefix) - last
        self._lc_cache[start] = (line, col)
        return line, col

    def slice_text(self, node) -> str:
        span = (node or {}).get("span") or {}
        start, end = int(span.get("start", 0)), int(span.get("end", 0))
        return self._src_bytes[start:end].decode("utf-8", "replace")

    def unsupported(self, node, message):
        line, col = self.lc(node)
        raise UnsupportedCstNodeError(
            str((node or {}).get("kind", "?")), message, line, col)

    def malformed(self, node, message):
        line, col = self.lc(node)
        raise ParseError(f"malformed CST JSON: {message}", line, col)

    # -- small accessors --
    @staticmethod
    def kind(node):
        return node.get("kind") if isinstance(node, dict) else None

    def tok_text(self, tok) -> str:
        return str((tok or {}).get("text", ""))

    def tok_ident(self, tok) -> str:
        return _ident(self.tok_text(tok))

    def seg_texts(self, node):
        texts = node.get("segment_texts") if isinstance(node, dict) else None
        if texts:
            return [_ident(t) for t in texts]
        segs = (node or {}).get("segments") or []
        return [self.tok_ident(t) for t in segs]

    def need(self, node, field):
        v = (node or {}).get(field)
        if v is None:
            self.malformed(node, f"node {self.kind(node)!r} missing "
                                 f"required field {field!r}")
        return v

    # -- literal decoding (mirrors lexer.py STRING rules) --
    def decode_string(self, node, text: str) -> str:
        line, col = self.lc(node)
        if len(text) < 2 or not text.startswith('"'):
            raise ParseError(f"malformed string literal {text!r}", line, col)
        body = text[1:]
        if body.endswith('"'):
            body = body[:-1]
        else:
            raise ParseError("unterminated string literal", line, col)
        out: list[str] = []
        i = 0
        simple = {"n": "\n", "r": "\r", "t": "\t", "\\": "\\", '"': '"', "0": "\0", "'": "'"}
        while i < len(body):
            c = body[i]
            if c != "\\":
                out.append(c)
                i += 1
                continue
            i += 1
            if i >= len(body):
                raise ParseError("unterminated escape", line, col)
            e = body[i]
            i += 1
            if e in simple:
                out.append(simple[e])
            elif e == "u":
                if i >= len(body) or body[i] != "{":
                    raise ParseError("expected '{' after \\u", line, col)
                j = body.find("}", i)
                if j < 0:
                    raise ParseError("unterminated \\u{...}", line, col)
                hexd = body[i + 1:j]
                if not (1 <= len(hexd) <= 6):
                    raise ParseError("\\u{...} needs 1..6 hex digits", line, col)
                try:
                    out.append(chr(int(hexd, 16)))
                except (ValueError, OverflowError):
                    raise ParseError(f"bad code point \\u{{{hexd}}}", line, col)
                i = j + 1
            else:
                raise ParseError(f"unknown escape \\{e}", line, col)
        return "".join(out)

    def decode_char(self, node, text: str) -> str:
        """Decode a char-literal token text (`'x'`, `'\\n'`, `'\\u{...}'`)
        to its single scalar (mirrors lexer.py CHAR rules)."""
        line, col = self.lc(node)
        if len(text) < 2 or not text.startswith("'") or not text.endswith("'"):
            raise ParseError(f"malformed char literal {text!r}", line, col)
        body = text[1:-1]
        if not body:
            raise ParseError("empty char literal ''", line, col)
        if body.startswith("\\"):
            # Reuse the string decoder on a quoted rendering of the escape.
            scalar = self.decode_string(node, '"' + body.replace('"', '\\"') + '"')
            if len(scalar) != 1:
                raise ParseError("char literal must contain exactly one scalar",
                                 line, col)
            return scalar
        if len(body) != 1:
            raise ParseError("char literal must contain exactly one scalar",
                             line, col)
        return body

    def int_literal(self, node, text, *, check_overflow: bool) -> int:
        v = _parse_int_text(text)
        if v is None:
            self.malformed(node, f"integer literal {text!r} does not parse")
        if check_overflow and v > I64_MAX:
            line, col = self.lc(node)
            raise ParseError(f"integer literal {text!r} overflows i64",
                             line, col)
        return v

    # -- program / declarations --
    def program(self) -> list:
        items = self.need(self.root, "items")
        if not isinstance(items, list):
            self.malformed(self.root, "SourceFile.items must be a list")
        return [self.decl(d) for d in items]

    def decl(self, node):
        k = self.kind(node)
        if k == "FnDecl":
            return self.fn_decl(node)
        if k == "StructDecl":
            line, col = self.lc(node)
            return A.StructDecl(
                self.tok_ident(self.need(node, "name")),
                [self.field_decl(f) for f in node.get("fields") or []],
                self.generic_names(node), line, col)
        if k == "EnumDecl":
            line, col = self.lc(node)
            return A.EnumDecl(
                self.tok_ident(self.need(node, "name")),
                [self.variant(v) for v in node.get("variants") or []],
                self.generic_names(node), line, col)
        if k == "TraitDecl":
            return self.trait_decl(node)
        if k == "ImplDecl":
            return self.impl_decl(node)
        if k == "TypeAliasDecl":
            line, col = self.lc(node)
            self.drop_where_bounds(node)
            return A.TypeAliasDecl(
                self.tok_ident(self.need(node, "name")),
                self.type_of(self.need(node, "ty")),
                self.generic_names(node), line, col)
        if k in ("UseDecl", "ConstDecl", "ModDecl"):
            self.unsupported(
                node, "declaration kind is outside the checker subset "
                      "(the Python parser rejects it with SV205 too)")
        self.unsupported(node, "unknown declaration kind")

    def generic_names(self, node) -> list:
        names = []
        for g in node.get("generics") or []:
            for b in g.get("bounds") or []:
                self.trait_ref(b)  # validate/drop, as parser.py does
            names.append(_ident(g.get("name_text")
                                or self.tok_text(g.get("name"))))
        return names

    def drop_where_bounds(self, node):
        for w in node.get("where_bounds") or []:
            self.type_of(w.get("ty"))
            for b in w.get("bounds") or []:
                self.trait_ref(b)

    def field_decl(self, node):
        line, col = self.lc(node)
        return A.FieldDecl(self.tok_ident(self.need(node, "name")),
                           self.type_of(self.need(node, "ty")), line, col)

    def variant(self, node):
        line, col = self.lc(self.need(node, "dot")) \
            if node.get("dot") else self.lc(node)
        payload = node.get("payload")
        name = self.tok_ident(self.need(node, "name"))
        if payload is None:
            return A.VariantDecl(name, "unit", [], line, col)
        pk = self.kind(payload)
        if pk == "VariantPayloadTuple":
            return A.VariantDecl(
                name, "tuple",
                [self.type_of(t) for t in payload.get("elems") or []],
                line, col)
        if pk == "VariantPayloadStruct":
            return A.VariantDecl(
                name, "struct",
                [self.field_decl(f) for f in payload.get("fields") or []],
                line, col)
        self.unsupported(payload, "unknown variant payload kind")

    def fn_params(self, node):
        """-> (params, has_receiver, receiver_ref, receiver_mut)."""
        params = []
        has_receiver = receiver_ref = receiver_mut = False
        for p in node.get("params") or []:
            pk = self.kind(p)
            line, col = self.lc(p)
            if pk == "ParamReceiver":
                has_receiver = True
                receiver_ref = p.get("amp") is not None
                receiver_mut = p.get("mutable") is not None
            elif pk == "ParamNamed":
                pat = self.pattern(self.need(p, "pattern"))
                if isinstance(pat, A.BindingPat):
                    pname = pat.name
                elif isinstance(pat, A.WildcardPat):
                    pname = "_"
                else:
                    raise ParseError(
                        "parameter pattern outside checker subset "
                        "(binding only)", line, col)
                params.append(A.Param(pname, p.get("mutable") is not None,
                                      self.type_of(self.need(p, "ty")),
                                      line, col))
            else:
                self.unsupported(p, "unknown parameter kind")
        return params, has_receiver, receiver_ref, receiver_mut

    def fn_decl(self, node, body=True):
        line, col = self.lc(node)
        params, has_receiver, receiver_ref, receiver_mut = \
            self.fn_params(node)
        generics = self.generic_names(node)
        self.drop_where_bounds(node)
        effects = list(node.get("effect_texts")
                       or [self.tok_text(t) for t in node.get("effects") or []])
        has_effect_set = node.get("has_effect_set")
        if has_effect_set is None:
            has_effect_set = bool(effects)
        return A.FnDecl(
            _ident(node.get("name_text") or self.tok_text(node.get("name"))),
            params,
            self.type_of(node["ret"]) if node.get("ret") is not None else None,
            effects, bool(has_effect_set),
            self.block(node["body"]) if (body and node.get("body") is not None)
            else None,
            line, col,
            generics=generics, has_receiver=has_receiver,
            receiver_ref=receiver_ref, receiver_mut=receiver_mut,
            comptime=node.get("comptime") is not None)

    def trait_decl(self, node):
        line, col = self.lc(node)
        methods, assoc_types, consts = [], [], []
        for item in node.get("items") or []:
            ik = self.kind(item)
            iline, icol = self.lc(item)
            if ik == "TraitItemFn":
                methods.append(self.fn_decl(self.need(item, "head"),
                                            body=False))
            elif ik == "TraitItemAssocType":
                assoc_types.append(A.AssocTypeDecl(
                    self.tok_ident(self.need(item, "name")),
                    self.generic_names(item), None, iline, icol))
            elif ik == "TraitItemConst":
                consts.append(A.TraitConst(
                    self.tok_ident(self.need(item, "name")),
                    self.type_of(self.need(item, "ty")),
                    self.expr(self.need(item, "value")), iline, icol))
            else:
                self.unsupported(item, "unknown trait item kind")
        supertraits = [self.trait_ref(t)
                       for t in node.get("supertraits") or []]
        self.drop_where_bounds(node)
        return A.TraitDecl(
            self.tok_ident(self.need(node, "name")), methods, assoc_types,
            self.generic_names(node), supertraits, consts, line, col)

    def impl_decl(self, node):
        line, col = self.lc(node)
        trait_ref = None
        if node.get("trait_ref") is not None:
            trait_ref = self.trait_ref(node["trait_ref"])
        self.drop_where_bounds(node)
        items = []
        for item in node.get("items") or []:
            ik = self.kind(item)
            if ik == "FnDecl":
                items.append(self.fn_decl(item))
            elif ik == "ImplItemAssocType":
                iline, icol = self.lc(item)
                items.append(A.AssocBinding(
                    self.tok_ident(self.need(item, "name")),
                    self.type_of(self.need(item, "ty")),
                    self.generic_names(item), iline, icol))
            else:
                self.unsupported(item, "unknown impl item kind")
        return A.ImplDecl(trait_ref, self.type_of(self.need(node, "ty")),
                          items, self.generic_names(node), line, col)

    # -- types --
    def type_of(self, node):
        if node is None:
            return None
        k = self.kind(node)
        line, col = self.lc(node)
        if k == "TypePath":
            segments = self.seg_texts(node)
            if not segments:
                self.malformed(node, "TypePath with no segments")
            return A.PathType(
                segments[-1],
                [self.type_arg(a) for a in node.get("args") or []],
                line, col, tuple(segments))
        if k == "TypeRef":
            return A.RefType(node.get("mutable") is not None,
                             self.type_of(self.need(node, "inner")),
                             line, col)
        if k == "TypeTuple":
            elems = [self.type_of(e) for e in node.get("elems") or []]
            if len(elems) == 1:
                return elems[0]  # parser.py grouping leniency
            return A.TupleType(elems, line, col)
        if k == "TypeProjection":
            return A.ProjectionType(
                self.type_of(self.need(node, "self_ty")),
                self.trait_ref(self.need(node, "trait_ref")),
                _ident(node.get("assoc_text")
                       or self.tok_text(node.get("assoc"))),
                line, col)
        if k == "TypeDyn":
            return A.DynType(self.trait_ref(self.need(node, "trait_ref")),
                             [], line, col)
        if k == "TypeFn":
            self.unsupported(node, "type form is outside the checker subset")
        self.unsupported(node, "unknown type kind")

    def type_arg(self, node):
        k = self.kind(node)
        line, col = self.lc(node)
        if k == "TypeArgType":
            return self.type_of(self.need(node, "ty"))
        if k == "TypeArgConst":
            text = str(node.get("text", ""))
            return A.ConstTypeArg(
                self.int_literal(node, text, check_overflow=True),
                line, col)
        if k == "TypeArgIndex":
            return self.index_term(self.need(node, "index"))
        self.unsupported(node, "unknown type-argument kind")

    def index_term(self, node):
        k = self.kind(node)
        line, col = self.lc(node)
        if k == "IndexConst":
            text = str(node.get("text", ""))
            v = _parse_int_text(text)
            if v is None:
                self.unsupported(
                    node, f"non-integer index const {text!r} is outside "
                          f"the checker subset")
            if v > I64_MAX:
                raise ParseError(
                    f"integer literal {text!r} overflows i64", line, col)
            return A.ConstTypeArg(v, line, col)
        if k == "IndexBinder":
            name = _ident(node.get("name_text") or self.tok_text(node.get("tok")))
            return A.PathType(name, [], line, col, (name,))
        if k == "IndexShape":
            return A.TupleType(
                [self.index_term(e) for e in node.get("elems") or []],
                line, col)
        if k == "IndexSucc":
            line, col = self.lc(node)
            return A.SuccTypeArg(self.index_term(self.need(node, "inner")),
                                 line, col)
        self.unsupported(node, "unknown index-term kind")

    def trait_ref(self, node):
        k = self.kind(node)
        line, col = self.lc(node)
        if k == "TraitRefPath":
            segments = self.seg_texts(node)
            if not segments:
                self.malformed(node, "TraitRefPath with no segments")
            return A.PathType(
                segments[-1],
                [self.type_arg(a) for a in node.get("args") or []],
                line, col, tuple(segments))
        if k == "TraitRefFn":
            self.unsupported(node, "`Fn(...)` trait references are outside "
                                   "the checker subset")
        self.unsupported(node, "unknown trait-reference kind")

    # -- patterns --
    def pattern(self, node):
        k = self.kind(node)
        line, col = self.lc(node)
        if k == "PatternWildcard":
            return A.WildcardPat(line, col)
        if k == "PatternBinding":
            return A.BindingPat(_ident(node.get("name_text")
                                       or self.tok_text(node.get("tok"))),
                                line, col)
        if k == "PatternLiteral":
            tok = self.need(node, "tok")
            tk = tok.get("token_kind")
            text = self.tok_text(tok)
            if tk == "Int":
                return A.LiteralPat(
                    "int", self.int_literal(node, text,
                                            check_overflow=False),
                    line, col)
            if tk == "Str":
                return A.LiteralPat("str", self.decode_string(node, text),
                                    line, col)
            if tk == "CharLit":
                return A.LiteralPat("char", self.decode_char(node, text),
                                    line, col)
            if tk == "True":
                return A.LiteralPat("bool", True, line, col)
            if tk == "False":
                return A.LiteralPat("bool", False, line, col)
            self.unsupported(node, f"literal pattern token {tk!r} is "
                                   f"outside the checker subset")
        if k == "PatternCtor":
            return self.ctor_pattern(node, line, col)
        if k == "PatternStruct":
            segments = self.seg_texts(node)
            if not segments:
                self.malformed(node, "PatternStruct with no path")
            return A.StructPat(
                segments[-1],
                [(fn_, fp) for fn_, fp in
                 (self.struct_pat_field(f) for f in node.get("fields") or [])],
                bool(node.get("rest")), tuple(segments), line, col)
        if k == "PatternTuple":
            elems = [self.pattern(e) for e in node.get("elems") or []]
            if len(elems) == 1 and "," not in self.slice_text(node):
                return elems[0]  # grouping, as in parser.py
            return A.TuplePat(elems, line, col)
        if k == "PatternBind":
            return A.AtPat(
                _ident(node.get("name_text") or self.tok_text(node.get("name"))),
                self.pattern(self.need(node, "inner")), line, col)
        if k == "PatternMode":
            mode = {"Ref": "&", "Inout": "inout", "Move": "move"}.get(
                node.get("mode"))
            if mode is None:
                self.malformed(node, f"unknown pattern mode "
                                     f"{node.get('mode')!r}")
            return A.ModePat(mode, self.pattern(self.need(node, "inner")),
                             line, col)
        self.unsupported(node, "unknown pattern kind")

    def struct_pat_field(self, node):
        pat = self.pattern(self.need(node, "pattern"))
        name_tok = node.get("name")
        if name_tok is not None:
            return _ident(node.get("name_text") or self.tok_text(name_tok)), pat
        if isinstance(pat, A.BindingPat):
            return pat.name, pat
        self.unsupported(node, "shorthand struct-pattern field without a "
                               "binding pattern is outside the subset")

    def ctor_pattern(self, node, line, col):
        name = _ident(node.get("name_text") or self.tok_text(node.get("name")))
        args = node.get("args")
        if args is None:
            return A.CtorPat(name, None, None, True, line, col, False)
        ak = self.kind(args)
        if ak == "CtorArgsTuple":
            return A.CtorPat(
                name, [self.pattern(e) for e in args.get("elems") or []],
                None, True, line, col, False)
        if ak == "CtorArgsStruct":
            fields = [self.struct_pat_field(f)
                      for f in args.get("fields") or []]
            return A.CtorPat(name, None, fields, True, line, col,
                             bool(args.get("rest")))
        self.unsupported(args, "unknown ctor-pattern arguments kind")

    # -- blocks / statements --
    def block(self, node) -> A.BlockStmt:
        line, col = self.lc(self.need(node, "lbrace")) \
            if node.get("lbrace") else self.lc(node)
        stmts = [self.stmt(s) for s in node.get("stmts") or []]
        tail = None
        if node.get("tail") is not None:
            t = self.expr(node["tail"])
            if isinstance(t, (A.While, A.For)):
                stmts.append(t)  # parser.py: while/for are statements
            else:
                tail = t
        return A.BlockStmt(stmts, tail, line, col)

    def stmt(self, node):
        k = self.kind(node)
        line, col = self.lc(node)
        if k == "LetStmt":
            pat = self.pattern(self.need(node, "pattern"))
            name = pat.name if isinstance(pat, A.BindingPat) else ""
            return A.Let(name, node.get("mutable") is not None,
                         self.expr(self.need(node, "value")),
                         self.type_of(node["ty"])
                         if node.get("ty") is not None else None,
                         line, col, pattern=pat)
        if k == "AssignStmt":
            op = node.get("op_text") or self.tok_text(node.get("op"))
            if op != "=":
                self.unsupported(
                    node, f"compound assignment {op!r} is outside the "
                          f"checker subset (only `=`)")
            return A.Assign(self.expr(self.need(node, "place")),
                            self.expr(self.need(node, "value")), line, col)
        if k == "ExprStmt":
            return A.ExprStmt(self.expr(self.need(node, "expr")), line, col)
        if k == "ReturnStmt":
            return A.Return(
                self.expr(node["value"]) if node.get("value") is not None
                else None, line, col)
        if k == "FailStmt":
            return A.Fail(self.expr(self.need(node, "value")), line, col)
        if k == "BreakStmt":
            return A.Break(line, col)
        if k == "ContinueStmt":
            return A.Continue(line, col)
        if k == "BlockStmt":
            e = self.expr(self.need(node, "expr"))
            if isinstance(e, (A.While, A.For)):
                return e
            eline, ecol = getattr(e, "line", line), getattr(e, "col", col)
            return A.ExprStmt(e, eline, ecol)
        if k in ("DeferExprStmt", "DeferBlockStmt"):
            self.unsupported(node, "`defer` statements are outside the "
                                   "checker subset")
        self.unsupported(node, "unknown statement kind")

    # -- expressions --
    def expr(self, node):
        k = self.kind(node)
        line, col = self.lc(node)

        if k == "Literal":
            tok = self.need(node, "tok")
            tk = tok.get("token_kind")
            text = self.tok_text(tok)
            if tk == "Int":
                return A.IntLit(
                    self.int_literal(node, text, check_overflow=True),
                    line, col)
            if tk == "Str":
                return A.StrLit(self.decode_string(node, text), line, col)
            if tk == "CharLit":
                return A.CharLit(self.decode_char(node, text), line, col)
            if tk == "ByteStr":
                raw = text.removeprefix("b")
                return A.BytesLit(self.decode_string(node, raw), line, col)
            if tk == "True":
                return A.BoolLit(True, line, col)
            if tk == "False":
                return A.BoolLit(False, line, col)
            self.unsupported(
                node, f"literal token {tk!r} (float) is outside the "
                      f"checker subset")

        if k == "Path":
            return self.path_expr(node, line, col)

        if k == "Unit":
            return A.UnitLit(line, col)
        if k == "Tuple":
            return A.TupleExpr([self.expr(e) for e in node.get("elems") or []],
                               line, col)
        if k == "Group":
            return self.expr(self.need(node, "inner"))
        if k == "List":
            return A.ListLit([self.expr(e) for e in node.get("elems") or []],
                             line, col)
        if k == "StructLit":
            return self.struct_lit(node, line, col)
        if k == "If":
            els = None
            if node.get("els") is not None:
                els = self.else_of(node["els"])
            return A.If(self.expr(self.need(node, "cond")),
                        self.block(self.need(node, "then_block")),
                        els, line, col)
        if k == "While":
            return A.While(self.expr(self.need(node, "cond")),
                           self.block(self.need(node, "body")), line, col)
        if k == "For":
            return A.For(self.pattern(self.need(node, "pattern")),
                         self.expr(self.need(node, "iter")),
                         self.block(self.need(node, "body")), line, col)
        if k == "Match":
            return A.MatchExpr(
                self.expr(self.need(node, "scrutinee")),
                [self.match_arm(a) for a in node.get("arms") or []],
                line, col)
        if k == "Scope":
            return A.Scope(self.block(self.need(node, "body")), line, col)
        if k == "Spawn":
            return A.Spawn(self.block(self.need(node, "body")), line, col)
        if k == "BlockExpr":
            return A.BlockExpr(self.block(self.need(node, "block")),
                               line, col)
        if k == "Unary":
            return self.unary(node, line, col)
        if k == "Binary":
            op = node.get("op_text") or self.tok_text(node.get("op"))
            if op not in _BINARY_OPS:
                self.unsupported(
                    node, f"binary operator {op!r} is outside the checker "
                          f"subset")
            return A.Binary(op, self.expr(self.need(node, "left")),
                            self.expr(self.need(node, "right")), line, col)
        if k == "Call":
            return self.call(node, line, col)
        if k == "TrailingCall":
            return self.trailing_call(node, line, col)
        if k == "Field":
            if node.get("type_args"):
                self.unsupported(node, "method type arguments are outside "
                                       "the checker subset")
            name_tok = self.need(node, "name")
            if name_tok.get("token_kind") not in ("Ident", None):
                raise ParseError(
                    f"expected a field name, got {self.tok_text(name_tok)!r}",
                    line, col)
            return A.Field(self.expr(self.need(node, "base")),
                           self.tok_ident(name_tok), line, col)
        if k == "Index":
            base_raw = self.need(node, "base")
            self.reject_alloc_index(base_raw)
            return A.Index(self.expr(base_raw),
                           [self.expr(self.need(node, "index"))],
                           line, col)
        if k == "MultiIndex":
            base_raw = self.need(node, "base")
            self.reject_alloc_index(base_raw)
            return A.Index(
                self.expr(base_raw),
                [self.expr(i) for i in node.get("indices") or []],
                line, col)
        if k == "Try":
            return A.Try(self.expr(self.need(node, "expr")), line, col)
        if k == "Slice":
            base_raw = self.need(node, "base")
            self.reject_alloc_index(base_raw)
            start = self.expr(node["start"]) \
                if node.get("start") is not None else None
            end = self.expr(node["end"]) \
                if node.get("end") is not None else None
            return A.Index(self.expr(base_raw),
                           [A.RangeExpr(start, end,
                                        bool(node.get("inclusive")),
                                        line, col)], line, col)
        if k == "Range":
            start = self.expr(node["start"]) \
                if node.get("start") is not None else None
            end = self.expr(node["end"]) \
                if node.get("end") is not None else None
            return A.RangeExpr(start, end, bool(node.get("inclusive")),
                               line, col)

        if k == "Cast":
            op = {"Is": "is", "As": "as", "AsQuestion": "as?",
                  "AsBang": "as!"}.get(node.get("op"))
            if op is None:
                self.malformed(node, f"unknown cast op {node.get('op')!r}")
            return A.Cast(self.expr(self.need(node, "expr")), op,
                          self.type_of(self.need(node, "ty")), line, col)
        if k == "Closure":
            names, tys, muts = self.closure_params(node.get("params") or [])
            return A.Closure(names, self.expr(self.need(node, "body")),
                             line, col, tys, muts)
        if k in ("Select", "Shield"):
            self.unsupported(node, "expression form is outside the checker "
                                   "subset")
        self.unsupported(node, "unknown expression kind")

    def closure_params(self, raw_params):
        """CST ClosureParam list -> (names, tys, mutables), mirroring
        parser.py's ``_parse_pipe_params`` (binding/wildcard patterns)."""
        names, tys, muts = [], [], []
        for p in raw_params:
            pline, pcol = self.lc(p)
            pat = self.pattern(self.need(p, "pattern"))
            if isinstance(pat, A.BindingPat):
                names.append(pat.name)
            elif isinstance(pat, A.WildcardPat):
                names.append("_")
            else:
                raise ParseError(
                    "closure parameter pattern outside checker subset "
                    "(binding only)", pline, pcol)
            tys.append(self.type_of(p["ty"]) if p.get("ty") is not None
                       else None)
            muts.append(p.get("mutable") is not None)
        return names, tys, muts

    def reject_alloc_index(self, base_raw):
        if self.kind(base_raw) == "Path" \
                and base_raw.get("leading_dot") is None \
                and self.seg_texts(base_raw) in (["alloc"], ["promote"]):
            self.unsupported(
                base_raw, "`alloc[...]`/`promote[...]` bracket forms are "
                          "not encoded unambiguously in the Rust CST "
                          "index shape")

    def path_parts(self, node):
        """(segments, type_args, leading_dot?) for Path/PathExpr nodes."""
        segments = self.seg_texts(node)
        type_args = [self.type_arg(a) for a in node.get("type_args") or []]
        return segments, type_args, node.get("leading_dot") is not None

    def path_expr(self, node, line, col):
        segments, type_args, dotted = self.path_parts(node)
        if not segments:
            self.malformed(node, "Path with no segments")
        if dotted:
            if len(segments) != 1:
                self.unsupported(
                    node, "multi-segment dotted constructor paths are "
                          "outside the checker subset")
            if type_args:
                self.unsupported(node, "type arguments on a dotted "
                                       "constructor are outside the subset")
            return A.CtorExpr(segments[0], None, None, True, line, col)
        if segments == ["self"]:
            return A.Var("self", line, col)
        return A.Var(segments[-1], line, col, tuple(segments), type_args)

    def struct_lit(self, node, line, col):
        path = self.need(node, "path")
        segments, type_args, dotted = self.path_parts(path)
        if dotted or not segments:
            self.unsupported(node, "dotted struct literals are outside "
                                   "the checker subset")
        fields = []
        for f in node.get("fields") or []:
            fline, fcol = self.lc(f)
            value = self.expr(f["value"]) if f.get("value") is not None \
                else None
            fields.append(A.FieldInit(
                self.tok_ident(self.need(f, "name")), value, fline, fcol))
        return A.StructLit(segments[-1], fields, type_args,
                           tuple(segments), line, col)

    def else_of(self, node):
        k = self.kind(node)
        if k == "ElseBlock":
            return self.block(self.need(node, "block"))
        if k == "ElseIf":
            return self.expr(self.need(node, "expr"))
        self.unsupported(node, "unknown else kind")

    def unary(self, node, line, col):
        op = node.get("op_text") or self.tok_text(node.get("op"))
        operand_raw = self.need(node, "operand")
        if op == "&":
            return A.Borrow(node.get("mutable") is not None,
                            self.expr(operand_raw), line, col)
        if op == "-":
            # parser.py folds `-(2**63)` to IntLit(I64_MIN) directly.
            if self.kind(operand_raw) == "Literal":
                tok = operand_raw.get("tok") or {}
                if tok.get("token_kind") == "Int" and \
                        _parse_int_text(self.tok_text(tok)) == 2**63:
                    return A.IntLit(I64_MIN, line, col)
            return A.Unary("-", self.expr(operand_raw), line, col)
        if op == "!":
            return A.Unary("!", self.expr(operand_raw), line, col)
        self.unsupported(node, f"unary operator {op!r} is outside the "
                               f"checker subset")

    def call(self, node, line, col):
        callee_raw = self.need(node, "callee")
        args_raw = node.get("args") or []
        # `.Ctor(..)` arrives as Call(Path(dotted), args).
        if self.kind(callee_raw) == "Path" \
                and callee_raw.get("leading_dot") is not None:
            segments, type_args, _ = self.path_parts(callee_raw)
            if len(segments) != 1 or type_args:
                self.unsupported(callee_raw, "dotted constructor call "
                                             "outside the checker subset")
            args = []
            for a in args_raw:
                if a.get("label") is not None:
                    self.unsupported(a, "labelled constructor arguments "
                                        "are outside the subset")
                args.append(self.expr(self.need(a, "expr")))
            cline, ccol = self.lc(callee_raw)
            return A.CtorExpr(segments[0], args, None, True, cline, ccol)
        callee = self.expr(callee_raw)
        args = []
        for a in args_raw:
            if a.get("label") is not None:
                aline, acol = self.lc(a)
                label = _ident(a.get("label_text")
                               or self.tok_text(a.get("label")))
                args.append(A.LabelledArg(
                    label, self.expr(self.need(a, "expr")), aline, acol))
            else:
                args.append(self.expr(self.need(a, "expr")))
        type_args = list(getattr(callee, "type_args", []) or []) \
            if isinstance(callee, A.Var) else []
        return A.Call(callee, args, line, col, type_args)

    def trailing_call(self, node, line, col):
        """`timeout(d) { }` / `retry(budget:) { }` / `every(...) {
        |tick| }` (GRAMMAR §5 trailing closure; spec/timers.md) ->
        checker ``TrailingCall``, and ``par_map(...) { |x| .. }`` /
        ``par_reduce(...) { |x| .. }`` (spec/parallel.md) -> a ``Call``
        whose final argument is a ``Closure``, mirroring ``parser.py``.

        Mirrors ``parser.py``'s ``_parse_trailing_block`` exactly: only
        a bare-name ``Var`` callee (no path segments) named
        ``timeout``/``retry``/``every`` becomes a ``TrailingCall``;
        its ``|name|`` pipe header (plain identifiers only) is
        accepted for ``every``/``retry``. ``par_map``/``par_reduce``
        accept the pipe-closure form only (a bare block after them is
        a following ``{``, never a trailing body)."""
        call_raw = self.need(node, "call")
        if self.kind(call_raw) != "Call":
            self.malformed(node, "TrailingCall.call must be a Call node")
        call = self.call(call_raw, *self.lc(call_raw))
        callee = getattr(call, "callee", None)
        name = getattr(callee, "name", None)
        segments = getattr(callee, "segments", ()) or ()
        if not isinstance(call, A.Call) or not isinstance(callee, A.Var) \
                or len(segments) > 1 \
                or name not in ("timeout", "retry", "every",
                                "par_map", "par_reduce"):
            self.unsupported(
                node, "trailing-block calls other than bare "
                      "`timeout`/`retry`/`every`/`par_map`/`par_reduce` "
                      "are outside the checker subset")
        params, tys, muts = [], [], []
        if node.get("lpipe") is not None or node.get("params"):
            if name == "timeout":
                self.unsupported(
                    node, "a `|...|` header on a trailing block is "
                          "only supported for `every`/`retry`")
            params, tys, muts = self.closure_params(
                node.get("params") or [])
            if name in ("every", "retry") and (
                    any(t is not None for t in tys) or any(muts)):
                self.unsupported(
                    node, "`every`/`retry` trailing parameters are "
                          "plain names only")
        block_raw = self.need(node, "block")
        body = self.block(block_raw)
        if name in ("par_map", "par_reduce"):
            if node.get("lpipe") is None and not node.get("params"):
                self.unsupported(
                    node, "`par_map`/`par_reduce` trailing closures "
                          "need a `|...|` pipe header")
            # parser.py positions the Closure at the trailing `{`.
            cline, ccol = line, col
            if isinstance(block_raw, dict) and block_raw.get("lbrace") \
                    is not None:
                cline, ccol = self.lc(block_raw["lbrace"])
            call.args.append(A.Closure(params, body, cline, ccol, tys, muts))
            return call
        # parser.py positions a TrailingCall at its `{`.
        if isinstance(block_raw, dict) and block_raw.get("lbrace") \
                is not None:
            line, col = self.lc(block_raw["lbrace"])
        return A.TrailingCall(name, call.args, body, line, col, params)

    def match_arm(self, node):
        line, col = self.lc(node)
        result = self.arm_result(self.need(node, "result"))
        guard = self.expr(node["guard"]) if node.get("guard") is not None \
            else None
        return A.MatchArm(
            [self.pattern(p) for p in node.get("patterns") or []],
            guard, result, line, col)

    def arm_result(self, node):
        k = self.kind(node)
        line, col = self.lc(node)
        if k == "ArmResultFail":
            return A.FailArm(self.expr(self.need(node, "expr")), line, col)
        if k == "ArmResultExpr":
            raw = self.need(node, "expr")
            if self.kind(raw) == "BlockExpr":
                return self.block(self.need(raw, "block"))
            return self.expr(raw)
        self.unsupported(node, "unknown match/select arm result kind")


def cst_json_to_ast(doc_or_text) -> list:
    """Convert Rust CST JSON (text, bytes, or decoded dict) to the
    checker AST (``list`` of decls). Raises ``ParseError`` (or its
    ``UnsupportedCstNodeError`` subclass) for malformed/unsupported input.
    """
    if isinstance(doc_or_text, (bytes, bytearray)):
        text = bytes(doc_or_text).decode("utf-8")
    elif isinstance(doc_or_text, str):
        text = doc_or_text
    else:
        text = None
    if text is not None:
        try:
            doc = json.loads(text)
        except json.JSONDecodeError as e:
            raise ParseError(f"invalid CST JSON: {e}", e.lineno, e.colno)
    else:
        doc = doc_or_text
    return _Converter(doc).program()


#: Alias: parse CST JSON into a checker program.
parse_cst_json = cst_json_to_ast


def check_source_json(json_text) -> list:
    """Check a program given as Rust CST JSON (``nova-parser --json``).

    Returns ``[]`` iff valid, like ``check_source``. Raises
    ``ParseError`` for malformed JSON and ``UnsupportedCstNodeError``
    for CST nodes outside the checker subset.
    """
    return check_program(cst_json_to_ast(json_text))

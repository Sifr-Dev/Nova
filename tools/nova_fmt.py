#!/usr/bin/env python3
"""Nova source formatter checker (SPEC-0001 Formatter row; GRAMMAR §4).

Canonical style enforced here:

  * indent: 4 spaces per level (never tabs);
  * width: 100 Unicode scalars per line.  Over-width code lines are
    wrapped at commas or operators (breaks chosen after the comma /
    operator, or before a ``.`` method/field dot) by the formatter;
    comment-only lines and lines with no break opportunity (a single
    long literal/identifier) are left as-is and still reported;
  * trailing commas (GRAMMAR §1): a comma-separated list that spans
    multiple lines always ends with a trailing comma after its last
    element, and a single-line list never has one.  Match/select arm
    commas are terminators (GRAMMAR §5.1: every arm ends with ``,``),
    not list trailing commas, so they are always present.  Angle
    brackets are only enforced where the ``<...>`` span is
    unambiguously a generic list (no space before ``<``, a top-level
    comma inside, and a delimiter/operator after the closing ``>``);
    closure ``|...|`` parameter lists are not enforced;
  * imports: each contiguous run of ``use`` / ``pub use`` declarations
    is sorted lexicographically by path (then alias), grouped as
    std / external / local with exactly one blank line between
    groups and none within a group.  Std is a leading ``std`` segment
    or a SPEC-0001 stdlib module name; local is a leading ``.`` or a
    ``crate`` / ``self`` / ``super`` head segment; everything else is
    external;
  * line endings: LF only, exactly one final LF, no BOM;
  * no trailing whitespace on any line;
  * statement termination (GRAMMAR §4, SV201/SV202/SV203): ``;`` is
    required after simple statements (``let``, assignment, expression,
    ``return``, ``fail``, ``break``, ``continue``, ``defer expr``;
    top-level ``use`` / ``type`` / ``const``) and forbidden after block
    statements and block declarations (``if``/``else``, ``while``,
    ``for``, ``match``, ``scope``, ``shield``, ``select``, ``spawn``,
    ``defer { block }``, bare blocks; ``fn``/``struct``/``enum``/
    ``trait``/``impl``/``mod``).  Match/select arms and enum/struct
    fields end with ``,``, not ``;``.  A lone ``;`` (empty statement)
    is invalid.  A bare expression immediately before the closing
    ``}`` of its block is a tail expression and takes no ``;``.

Modes:

  * default / ``--check``: report violations, rewrite nothing.
  * ``--format FILE``: print the formatted text of one file.
  * ``--write``: rewrite files in place (explicit opt-in only).
  * ``--idempotence [FILE...]``: verify ``F(F(x)) == F(x)`` per file.
    With no files, the first 10 ``*.nova`` files of
    ``examples/first10/`` are checked when that directory is present;
    otherwise the first 10 ``*.nova`` files found under the repo root
    (sorted) are used as a fallback sample (the source is reported).

With no file arguments in check/write mode, every ``*.nova`` file
under the repo root (the parent of ``tools/``) is processed.

Exit status: 0 = clean, 1 = a violation (or idempotence failure),
2 = I/O or decoding error.  ``--strict`` promotes warnings (currently
only over-width comment-only lines) to errors.  Stdlib only.

Heuristic limits (this is a line-oriented checker, not the lossless
CST formatter of SPEC-0001):

  * No full parse: statements are recognised from the first token of a
    statement, delimiter depths, and trailing operators/commas.  Code
    that puts several statements on one line is handled at ``;``
    boundaries, but a statement split across lines is only tracked
    while it is inside ``()``/``[]`` or ends with a continuation
    operator (or awaits a block ``{``).
  * Indentation is modelled as brace depth plus one continuation level
    inside brackets/parens, after a trailing operator, or while a
    block ``{`` is still pending.  Continuations aligned to a column
    other than the next 4-space level are reported (E106).
  * Block-comment interiors and string/char literal contents are
    preserved verbatim by the formatter (only LF, trailing whitespace,
    indentation of code lines, the final newline, BOM, the semicolon
    fixes above, trailing-comma fixes, import sorting, and wrapping
    of over-width code lines with a comma/operator break point are
    normalised).  String/char contents are never break points.
  * Wrapping only breaks an already over-width physical line; it
    never re-joins or re-flows lines that fit, so existing line
    breaks are preserved.  Trailing ``//`` comments move to the last
    wrapped fragment; lines containing ``/*`` are never wrapped.
  * Import sorting never moves a ``use`` across a standalone comment
    line that is not directly attached to the following ``use`` in
    the same run, across any other declaration, or across a block
    boundary: such comments and declarations are barriers that split
    runs (comments before the first ``use`` of a run, e.g. a file
    header, stay in place).  Trailing same-line comments and comment
    lines directly above a non-first ``use`` move with that ``use``.
  * Indexing / indexed-type brackets (``a[i]``, ``Array[T, N]``) are
    not comma lists for the trailing-comma rule (index-args has no
    trailing-comma production); list literals are.
  * Formatting iterates the fixes above to a fixpoint, so wrapping a
    single-line list (which makes it multiline, hence trailing-comma
    carrying) settles within one ``format_text`` call.

Usage:
    python3 tools/nova_fmt.py [--strict] [--json] [-q] [FILE...]
    python3 tools/nova_fmt.py --format FILE
    python3 tools/nova_fmt.py --write FILE...
    python3 tools/nova_fmt.py --idempotence [FILE...]
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

INDENT = 4
WIDTH = 100

# --- issue codes -----------------------------------------------------------
# E100 BOM present            E105 final newline wrong      E203 empty ';'
# E101 CR/CRLF (not LF)       E106 wrong indent level       E204 unclosed delim
# E102 trailing whitespace    E107 line over width (code)   E205 unmatched delim
# E103 tab character          W107 line over width (comment-only)
# E104 indent not multiple    E108 trailing comma (single-line list has
#   of 4                      one / multiline list lacks one, or a
#                             match/select arm lacks its terminator ',')
#                             E109 imports unsorted / ungrouped / wrong
#                             blank-line separation between groups
#                             E201 missing ';' (simple stmt)
#                             E202 stray ';' (block stmt/decl, arm, field)
#                             E401 F(F(x)) != F(x) (idempotence mode only)

_TOKEN_RE = re.compile(
    r"\.\.=?|==|!=|<=|>=|&&|\|\||<<|>>|->|=>|::|\+=|-=|\*=|/=|%=|"
    r"[^\W\d_]\w*|_\w*|\d\w*|"
    r"[{}()\[\],;:?@#.+*/%<>=!&|^~\-]"
)

_PREFIXES = {"pub", "async", "comptime"}
_BLOCK_KW = {"if", "while", "for", "match", "scope", "shield", "select",
             "spawn", "else"}
_SIMPLE_KW = {"let", "return", "fail", "break", "continue"}
_DECL_BLOCK_KW = {"fn", "struct", "enum", "trait", "impl", "mod"}
_DECL_SIMPLE_KW = {"use", "type", "const"}
_ARM_FRAMES = {"match", "select"}
_FIELD_FRAMES = {"enum", "structdecl", "structlit", "effect"}
_ASSIGN_OPS = {"=", "+=", "-=", "*=", "/=", "%="}
_CONT_END_CHARS = "+-*/%=<>!&|^~,@.:"
_CONT_END_OPS = ("..=", "..", "->", "=>", "==", "!=", "<=", ">=", "&&",
                 "||", "<<", ">>", "::", "+=", "-=", "*=", "/=", "%=")
_CONT_STARTERS = {".", "&&", "||", "+", "-", "*", "/", "%", "==", "!=",
                  "<", ">", "<=", ">=", "&", "|", "^", "<<", ">>",
                  "..", "..=", "=>", "->"}

# Reserved/contextual keywords (GRAMMAR §2.2): an identifier-shaped
# token with one of these spellings is never an operand-ending token
# or a plain path head for the heuristics below.
_KEYWORDS = {
    "pub", "use", "fn", "let", "mut", "const", "struct", "enum",
    "trait", "impl", "type", "if", "else", "while", "for", "in",
    "match", "when", "return", "fail", "break", "continue", "defer",
    "where", "as", "scope", "spawn", "select", "shield", "comptime",
    "move", "inout", "self", "Self", "async", "await", "effects",
}
# SPEC-0001 Stdlib row module names (plus unicode/sync, cited as
# std.unicode / std.sync): a bare use of one is a std import.
_STD_MODULES = {
    "core", "collections", "text", "numeric", "error", "hash",
    "random", "time", "fs", "process", "env", "net", "console",
    "test", "log", "unicode", "sync",
}
_LOCAL_IMPORT_HEADS = {"crate", "self", "super"}
# Brace frames whose contents are comma-separated lists subject to the
# trailing-comma rule, and frames whose commas are arm terminators.
_TRAILING_BRACE_KINDS = {"enum", "structdecl", "structlit", "effect"}
_ARM_BRACE_KINDS = {"match", "select"}
# Operators a wrap may break after (binary position only; see
# _break_candidates).  Single "<" / ">" are a fallback pool because
# they are as often generic brackets as comparisons.
_BREAK_AFTER_OPS = {
    "&&", "||", "==", "!=", "<=", ">=", "<<", ">>", "->", "=>", "::",
    "..", "..=", "+=", "-=", "*=", "/=", "%=", "=", "+", "-", "*",
    "/", "%", "&", "|", "^",
}
# Tokens that may legitimately follow a generic <...> span.
_AFTER_GENERIC_OK = {
    "(", ",", ")", "]", "}", ";", ":", "=", "==", "!=", "<", ">",
    "<=", ">=", "->", "=>", "{", "!", ".", "?", "+", "-", "*", "/",
    "%", "&&", "||", "&", "|", "^", "..", "..=", "+=", "-=", "*=",
    "/=", "%=", "@",
}


@dataclass
class Issue:
    severity: str  # "error" | "warning"
    code: str
    message: str
    line: int | None = None
    col: int | None = None

    def to_dict(self) -> dict:
        return {"severity": self.severity, "code": self.code,
                "line": self.line, "col": self.col, "message": self.message}


@dataclass
class Report:
    path: str | None
    strict: bool = False
    issues: list[Issue] = field(default_factory=list)
    idempotent: bool | None = None
    changed: bool | None = None

    @property
    def ok(self) -> bool:
        return not any(i.severity == "error" for i in self.issues)

    @property
    def errors(self) -> list[Issue]:
        return [i for i in self.issues if i.severity == "error"]

    @property
    def warnings(self) -> list[Issue]:
        return [i for i in self.issues if i.severity == "warning"]

    def codes(self) -> list[str]:
        return [i.code for i in self.issues]

    def to_dict(self) -> dict:
        return {"path": self.path, "ok": self.ok, "strict": self.strict,
                "idempotent": self.idempotent, "changed": self.changed,
                "issues": [i.to_dict() for i in self.issues]}


# --- masking ---------------------------------------------------------------

def _mask_lines(lines: list[str]) -> list[tuple[str, bool]]:
    """Blank string/char contents and comments (quotes are kept).

    Returns (masked_line, started_inside_block_comment) per line.  The
    masked line has the same length as the input so columns agree.
    Delimiter/keyword analysis runs on masked lines, so ``;``/``{}``
    inside literals and comments never confuse it.
    """
    out: list[tuple[str, bool]] = []
    in_block = False
    for raw in lines:
        started = in_block
        buf: list[str] = []
        i, n = 0, len(raw)
        while i < n:
            if in_block:
                end = raw.find("*/", i)
                if end < 0:
                    buf.append(" " * (n - i))
                    i = n
                else:
                    buf.append(" " * (end + 2 - i))
                    i = end + 2
                    in_block = False
                continue
            c = raw[i]
            nxt = raw[i + 1:i + 2]
            if c == "/" and nxt == "/":
                buf.append(" " * (n - i))
                i = n
            elif c == "/" and nxt == "*":
                buf.append("  ")
                i += 2
                in_block = True
            elif c in "\"'":
                quote = c
                buf.append(c)
                i += 1
                while i < n:
                    ch = raw[i]
                    if ch == "\\":
                        buf.append("  ")
                        i += 2
                        continue
                    buf.append(ch if ch == quote else " ")
                    i += 1
                    if ch == quote:
                        break
            else:
                buf.append(c)
                i += 1
        masked = "".join(buf)
        if len(masked) < n:  # escape at end of line overshot
            masked += " " * (n - len(masked))
        out.append((masked[:n], started))
    return out


@dataclass
class _Tok:
    text: str
    start: int
    end: int


def _tokenize(masked: str) -> list[_Tok]:
    return [_Tok(m.group(), m.start(), m.end())
            for m in _TOKEN_RE.finditer(masked)]


def _tokenize_with_literals(masked: str) -> list[_Tok]:
    """_tokenize plus one synthetic token per string/char literal.

    Masked literals keep only their delimiting quotes (the token
    regex skips quotes), so without this a literal last element is
    invisible to trailing-comma / wrap analysis.  Quotes inside
    literals and comments are blanked in masked text, so pairing
    same-quote delimiters left to right is exact.
    """
    toks = _tokenize(masked)
    literals: list[_Tok] = []
    i, n = 0, len(masked)
    while i < n:
        if masked[i] in "\"'":
            quote = masked[i]
            end = masked.find(quote, i + 1)
            if end < 0:
                literals.append(_Tok(quote, i, n))
                break
            literals.append(_Tok(quote, i, end + 1))
            i = end + 1
        else:
            i += 1
    if not literals:
        return toks
    return sorted(toks + literals, key=lambda t: (t.start, t.end))


def _ends_continuation(masked_stripped: str) -> bool:
    if not masked_stripped:
        return False
    if masked_stripped.endswith(_CONT_END_OPS):
        return True
    return masked_stripped[-1] in _CONT_END_CHARS


@dataclass
class _Stmt:
    head: str  # simple | decl-simple | block | decl-block | expr | arm | field
    keyword: str | None
    start_paren: int
    start_bracket: int
    start_brace_len: int
    is_assign: bool = False
    opened_brace: bool = False
    restored: bool = False


@dataclass
class _Frame:
    kind: str
    saved: _Stmt | None
    # closure frames: 0 = none, 1 = expect opening '|', 2 = in params
    params_state: int = 0
    open_line: int | None = None
    open_col: int | None = None


@dataclass
class _BracePair:
    """A matched ``{`` ... ``}`` pair (char positions within lines)."""
    kind: str
    open_line: int
    open_col: int
    close_line: int
    close_col: int


@dataclass
class _LineInfo:
    masked: str
    started_in_block: bool
    tokens: list[_Tok]
    expected_level: int | None  # None for blank lines
    remove_semis: list[int] = field(default_factory=list)  # char positions
    add_semi_at: int | None = None


# --- core line engine --------------------------------------------------------

def _analyze(lines: list[str], strict: bool = False) -> tuple[list[Issue], list[_LineInfo]]:
    """Backward-compatible wrapper: issues and per-line info only."""
    issues, infos, _pairs = _analyze_full(lines, strict=strict)
    return issues, infos


def _analyze_full(lines: list[str], strict: bool = False) -> tuple[list[Issue], list[_LineInfo], list[_BracePair]]:
    """Run the delimiter/statement state machine over body lines.

    ``lines`` must already be LF-normalised and have no trailing
    split artefact.  Returns (issues, per-line info, brace pairs).
    """
    brace_pairs: list[_BracePair] = []
    issues: list[Issue] = []
    masked_lines = _mask_lines(lines)
    token_lines = [_tokenize(m) for m, _ in masked_lines]

    def next_nonblank(i: int) -> int | None:
        for j in range(i + 1, len(lines)):
            if token_lines[j]:
                return j
        return None

    infos: list[_LineInfo] = []
    brace_stack: list[_Frame] = []
    paren_depth = 0
    bracket_depth = 0
    stmt: _Stmt | None = None
    prev_continuation = False

    def innermost() -> str:
        return brace_stack[-1].kind if brace_stack else "top"

    def classify_start(toks: list[_Tok], idx: int) -> _Stmt:
        inner = innermost()
        if inner in _ARM_FRAMES:
            return _Stmt("arm", None, paren_depth, bracket_depth,
                         len(brace_stack))
        if inner in _FIELD_FRAMES:
            return _Stmt("field", None, paren_depth, bracket_depth,
                         len(brace_stack))
        i = idx
        while i < len(toks) and toks[i].text in _PREFIXES:
            i += 1
        kw = toks[i].text if i < len(toks) else None
        if kw is None:
            return _Stmt("block", None, paren_depth, bracket_depth,
                         len(brace_stack))
        if kw in _SIMPLE_KW:
            return _Stmt("simple", kw, paren_depth, bracket_depth,
                         len(brace_stack))
        if kw == "defer":
            nxt = toks[i + 1].text if i + 1 < len(toks) else None
            head = "block" if nxt == "{" else "simple"
            return _Stmt(head, kw, paren_depth, bracket_depth,
                         len(brace_stack))
        if kw in _BLOCK_KW:
            return _Stmt("block", kw, paren_depth, bracket_depth,
                         len(brace_stack))
        if kw == "{":
            return _Stmt("block", None, paren_depth, bracket_depth,
                         len(brace_stack))
        if kw == "fn":
            line_has_brace = any(
                t.text == "{" and not (j > 0 and toks[j - 1].text == "!")
                for j, t in enumerate(toks) if j >= idx)
            if inner == "trait" and not line_has_brace:
                return _Stmt("decl-simple", kw, paren_depth, bracket_depth,
                             len(brace_stack))
            return _Stmt("decl-block", kw, paren_depth, bracket_depth,
                         len(brace_stack))
        if kw in _DECL_BLOCK_KW:
            return _Stmt("decl-block", kw, paren_depth, bracket_depth,
                         len(brace_stack))
        if kw in _DECL_SIMPLE_KW:
            return _Stmt("decl-simple", kw, paren_depth, bracket_depth,
                         len(brace_stack))
        # bare expression or assignment statement
        st = _Stmt("expr", None, paren_depth, bracket_depth,
                   len(brace_stack))
        depth_p = depth_b = depth_br = 0
        for t in toks[idx:]:
            tx = t.text
            if tx == ";" and depth_p == depth_b == depth_br == 0:
                break
            if tx in ("(", "["):
                if tx == "(":
                    depth_p += 1
                else:
                    depth_b += 1
            elif tx in (")", "]"):
                if tx == ")":
                    depth_p -= 1
                else:
                    depth_b -= 1
            elif tx == "{":
                depth_br += 1
            elif tx == "}":
                depth_br -= 1
            elif (tx in _ASSIGN_OPS and depth_p == depth_b == depth_br == 0):
                st.is_assign = True
                break
        return st

    def brace_kind(toks: list[_Tok], idx: int) -> str:
        prev = toks[idx - 1].text if idx > 0 else None
        nxt = toks[idx + 1].text if idx + 1 < len(toks) else None
        if prev == "!":
            return "effect"
        for t in reversed(toks[:idx]):
            if t.text in ("{", "}", ";"):
                break
            if t.text in _BLOCK_KW or t.text == "defer":
                return t.text if t.text in ("match", "select") else "block"
        if stmt is not None and stmt.head == "decl-block":
            return {"enum": "enum", "struct": "structdecl",
                    "trait": "trait", "impl": "impl"}.get(stmt.keyword or "",
                                                          "block")
        if stmt is not None and stmt.keyword in _ARM_FRAMES:
            # match/select whose '{' is on a later line than the keyword
            return stmt.keyword
        if nxt == "|" or prev == ")":
            return "closure"
        if prev is not None and (prev[0].isalpha() or prev[0] == "_"
                                 or prev in ("]", ">")):
            if stmt is not None and stmt.head in ("simple", "expr", "arm",
                                                  "field"):
                return "structlit"
            if stmt is None and innermost() in _FIELD_FRAMES | _ARM_FRAMES:
                return "structlit"
        return "block"

    for li, raw in enumerate(lines):
        masked, started_in_block = masked_lines[li]
        toks = token_lines[li]
        info = _LineInfo(masked, started_in_block, toks, None)
        infos.append(info)
        lineno = li + 1

        # --- expected indent level (computed at line start) ---
        if toks:
            lead_brace = lead_paren = lead_bracket = lead_angle = 0
            for t in toks:
                if t.text == "}":
                    lead_brace += 1
                elif t.text == ")":
                    lead_paren += 1
                elif t.text == "]":
                    lead_bracket += 1
                elif t.text in (">", ">>"):
                    lead_angle += 1
                else:
                    break
            level = len(brace_stack) - lead_brace
            first = toks[0].text
            awaiting = (stmt is not None and stmt.head in ("block", "decl-block")
                        and not stmt.opened_brace)
            bonus = 0
            # A line starting with a closing delimiter is not a
            # continuation line: it sits at the enclosing level.
            lead_closer = bool(lead_brace or lead_paren
                               or lead_bracket or lead_angle)
            if first != "{" and not lead_closer:
                eff_paren = paren_depth - lead_paren
                eff_bracket = bracket_depth - lead_bracket
                base_paren = stmt.start_paren if stmt else 0
                base_bracket = stmt.start_bracket if stmt else 0
                if (eff_paren > base_paren or eff_bracket > base_bracket
                        or (stmt is not None and prev_continuation)
                        or awaiting
                        or (stmt is not None and first in _CONT_STARTERS)):
                    bonus = 1
            info.expected_level = max(0, level + bonus)

        # --- token walk ---
        unmatched_reported = False
        for idx, tok in enumerate(toks):
            t = tok.text
            # closure parameter list `{ |params| ... }`: not statements
            if brace_stack and brace_stack[-1].params_state:
                frame_top = brace_stack[-1]
                if frame_top.params_state == 1 and t == "|":
                    frame_top.params_state = 2
                elif frame_top.params_state == 2 and t == "|":
                    frame_top.params_state = 0
                elif t == "(":
                    paren_depth += 1
                elif t == ")":
                    paren_depth = max(0, paren_depth - 1)
                elif t == "[":
                    bracket_depth += 1
                elif t == "]":
                    bracket_depth = max(0, bracket_depth - 1)
                continue
            if t == "{":
                if stmt is None:
                    stmt = classify_start(toks, idx)
                kind = brace_kind(toks, idx)
                if stmt is not None and kind not in ("effect", "structlit"):
                    stmt.opened_brace = True
                    stmt.restored = False
                pending = 1 if (kind == "closure" and idx + 1 < len(toks)
                                and toks[idx + 1].text == "|") else 0
                brace_stack.append(_Frame(kind, stmt, pending,
                                          li, tok.start))
                stmt = None
                continue
            if t == "}":
                if brace_stack:
                    frame = brace_stack.pop()
                    if frame.open_line is not None and frame.open_col is not None:
                        brace_pairs.append(_BracePair(
                            frame.kind, frame.open_line, frame.open_col,
                            li, tok.start))
                    stmt = frame.saved
                    if stmt is not None and frame.kind not in (
                            "effect", "structlit"):
                        stmt.opened_brace = True
                        stmt.restored = True
                    elif stmt is not None:
                        stmt.restored = False
                elif not unmatched_reported:
                    issues.append(Issue("error", "E205",
                                        "unmatched closing brace '}'",
                                        lineno, tok.start + 1))
                    unmatched_reported = True
                continue
            if t == "(":
                if stmt is None:
                    stmt = classify_start(toks, idx)
                paren_depth += 1
                continue
            if t == ")":
                paren_depth -= 1
                if paren_depth < 0:
                    paren_depth = 0
                    if not unmatched_reported:
                        issues.append(Issue("error", "E205",
                                            "unmatched closing parenthesis ')'",
                                            lineno, tok.start + 1))
                        unmatched_reported = True
                continue
            if t == "[":
                if stmt is None:
                    stmt = classify_start(toks, idx)
                bracket_depth += 1
                continue
            if t == "]":
                bracket_depth -= 1
                if bracket_depth < 0:
                    bracket_depth = 0
                    if not unmatched_reported:
                        issues.append(Issue("error", "E205",
                                            "unmatched closing bracket ']'",
                                            lineno, tok.start + 1))
                        unmatched_reported = True
                continue
            if t == ";":
                if stmt is None:
                    issues.append(Issue("error", "E203",
                                        "empty ';' (no empty statements)",
                                        lineno, tok.start + 1))
                    info.remove_semis.append(tok.start)
                elif stmt.head in ("simple", "decl-simple", "expr"):
                    stmt = None
                elif stmt.head == "arm":
                    issues.append(Issue("error", "E202",
                                        "stray ';' after match/select arm "
                                        "(arms end with ',')",
                                        lineno, tok.start + 1))
                    info.remove_semis.append(tok.start)
                    stmt = None
                elif stmt.head == "field":
                    issues.append(Issue("error", "E202",
                                        "stray ';' after field/variant "
                                        "(fields end with ',')",
                                        lineno, tok.start + 1))
                    info.remove_semis.append(tok.start)
                    stmt = None
                else:  # block / decl-block
                    if stmt.opened_brace:
                        issues.append(Issue("error", "E202",
                                            "stray ';' after block statement "
                                            "or declaration",
                                            lineno, tok.start + 1))
                        info.remove_semis.append(tok.start)
                    elif stmt.keyword not in ("fn", "spawn"):
                        issues.append(Issue("error", "E202",
                                            "stray ';' before block body "
                                            f"of '{stmt.keyword or 'block'}'",
                                            lineno, tok.start + 1))
                        info.remove_semis.append(tok.start)
                    stmt = None
                continue
            if t == ",":
                if (stmt is not None and stmt.head in ("arm", "field")
                        and paren_depth == stmt.start_paren
                        and bracket_depth == stmt.start_bracket
                        and len(brace_stack) == stmt.start_brace_len):
                    stmt = None
                continue
            # regular token
            if stmt is None:
                stmt = classify_start(toks, idx)
            if stmt.restored and stmt.head in ("block", "decl-block"):
                if t == "else":
                    stmt.head = "block"
                    stmt.keyword = "else"
                    stmt.opened_brace = False
                    stmt.restored = False
                    continue
                if t in (".", "?") or t == "(":
                    stmt.head = "expr"
                    stmt.restored = False
                    continue
            if stmt.head == "block" and stmt.keyword == "else" and t == "if":
                stmt.keyword = "if"
                continue

        # --- end-of-line verdict ---
        prev_continuation = False
        if stmt is not None:
            stripped = masked.rstrip()
            balanced = (paren_depth == stmt.start_paren
                        and bracket_depth == stmt.start_bracket
                        and len(brace_stack) == stmt.start_brace_len)
            ends_cont = _ends_continuation(stripped)
            nxt = next_nonblank(li)
            nxt_first = token_lines[nxt][0].text if nxt is not None else None
            nxt_continues = nxt_first in _CONT_STARTERS if nxt_first else False
            if not balanced:
                prev_continuation = True
            elif stmt.head in ("block", "decl-block"):
                if stmt.opened_brace and stmt.restored:
                    stmt = None  # block statement complete
                elif not stmt.opened_brace:
                    prev_continuation = True  # awaiting '{' / more signature
                # opened but not restored cannot happen at this level
            elif stmt.head in ("arm", "field"):
                if ends_cont or nxt_continues:
                    prev_continuation = True
                else:
                    stmt = None  # arm/field ended (comma checked elsewhere)
            else:  # simple / decl-simple / expr
                if ends_cont or nxt_continues:
                    prev_continuation = True
                elif (stmt.head == "expr" and not stmt.is_assign
                      and nxt_first == "}"):
                    stmt = None  # tail expression: no ';'
                else:
                    issues.append(Issue(
                        "error", "E201",
                        f"missing ';' after {stmt.head} statement"
                        + (f" ('{stmt.keyword}')" if stmt.keyword else ""),
                        lineno, len(stripped) + 1))
                    info.add_semi_at = len(stripped)
                    stmt = None

    # --- EOF verdicts ---
    last_line = len(lines) if lines else None
    if brace_stack:
        open_kinds = ", ".join(f.kind for f in brace_stack)
        issues.append(Issue("error", "E204",
                            f"unclosed '{{' at end of file ({open_kinds})",
                            last_line, None))
    if paren_depth or bracket_depth:
        issues.append(Issue("error", "E204",
                            f"unclosed delimiter at end of file "
                            f"(paren depth {paren_depth}, "
                            f"bracket depth {bracket_depth})",
                            last_line, None))
    if stmt is not None and stmt.head in ("simple", "decl-simple"):
        issues.append(Issue("error", "E201",
                            f"missing ';' after {stmt.head} statement "
                            "at end of file", last_line, None))
    elif stmt is not None and stmt.head == "expr" and stmt.is_assign:
        issues.append(Issue("error", "E201",
                            "missing ';' after assignment statement "
                            "at end of file", last_line, None))

    issues.sort(key=lambda i: (i.line or 0, i.col or 0, i.code))
    return issues, infos, brace_pairs


# --- trailing commas ---------------------------------------------------------

def _is_ident_like(text: str) -> bool:
    return bool(text) and (text[0].isalpha() or text[0] == "_")


def _operand_ending(text: str) -> bool:
    if text in (")", "]", "}", ">", ">>", "?", '"', "'"):
        return True
    if text in ("self", "Self", "true", "false"):
        return True
    if _is_ident_like(text):
        return text not in _KEYWORDS
    return bool(text) and text[0].isdigit()


@dataclass
class _FlatTok:
    line: int
    start: int
    end: int
    text: str


def _flat_tokens(lines: list[str]) -> tuple[list[tuple[str, bool]], list[_FlatTok]]:
    masked_lines = _mask_lines(lines)
    flat: list[_FlatTok] = []
    for li, (masked, _started) in enumerate(masked_lines):
        for tok in _tokenize_with_literals(masked):
            flat.append(_FlatTok(li, tok.start, tok.end, tok.text))
    return masked_lines, flat


def _match_delimiter_pairs(flat: list[_FlatTok]) -> list[tuple[int, int]]:
    pairs: list[tuple[int, int]] = []
    stack: list[int] = []
    opener_for = {")": "(", "]": "[", "}": "{"}
    for idx, tok in enumerate(flat):
        if tok.text in ("(", "[", "{"):
            stack.append(idx)
        elif tok.text in opener_for:
            for s in range(len(stack) - 1, -1, -1):
                if flat[stack[s]].text == opener_for[tok.text]:
                    pairs.append((stack[s], idx))
                    del stack[s]
                    break
    return pairs


def _top_level_commas(flat: list[_FlatTok], open_idx: int, close_idx: int,
                      *, angle: bool = False) -> int:
    depth = 0
    adepth = 0
    count = 0
    for tok in flat[open_idx + 1:close_idx]:
        t = tok.text
        if t in ("(", "[", "{"):
            depth += 1
        elif t in (")", "]", "}"):
            depth -= 1
        elif angle and t == "<":
            adepth += 1
        elif angle and t == ">":
            adepth -= 1
        elif angle and t == ">>":
            adepth -= 2
        elif t == "," and depth == 0 and adepth == 0:
            count += 1
    return count


def _trailing_comma_analysis(
        lines: list[str], brace_pairs: list[_BracePair]
) -> tuple[list[Issue], list[tuple[int, int, str]]]:
    """Trailing-comma issues (E108) and edits ``(line, col, action)``.

    ``action`` is ``"add"`` (insert ``,`` at col) or ``"remove"``
    (delete the ``,`` at col).  Positions are char offsets in lines.
    """
    issues: list[Issue] = []
    edits: list[tuple[int, int, str]] = []
    masked_lines, flat = _flat_tokens(lines)
    pos2idx = {(t.line, t.start): i for i, t in enumerate(flat)}

    def add_missing(line: int, col: int, what: str) -> None:
        edits.append((line, col, "add"))
        issues.append(Issue(
            "error", "E108",
            f"missing trailing comma in multiline {what} "
            "(always multiline)", line + 1, col + 1))

    def remove_single(line: int, col: int, what: str) -> None:
        edits.append((line, col, "remove"))
        issues.append(Issue(
            "error", "E108",
            f"trailing comma in single-line {what} (never single-line)",
            line + 1, col + 1))

    # Brace pairs recorded by _analyze_full (kind-aware).
    for pair in brace_pairs:
        if pair.kind not in _TRAILING_BRACE_KINDS | _ARM_BRACE_KINDS:
            continue
        oi = pos2idx.get((pair.open_line, pair.open_col))
        ci = pos2idx.get((pair.close_line, pair.close_col))
        if oi is None or ci is None or ci <= oi + 1:
            continue  # empty list: nothing to trail
        prev = flat[ci - 1]
        if pair.kind in _ARM_BRACE_KINDS:
            # Arm commas are terminators (GRAMMAR §5.1), always present.
            if prev.text != ",":
                edits.append((prev.line, prev.end, "add"))
                issues.append(Issue(
                    "error", "E108",
                    "missing ',' after last match/select arm",
                    prev.line + 1, prev.end + 1))
            continue
        if pair.open_line != pair.close_line:
            if prev.text != ",":
                add_missing(prev.line, prev.end, "list")
        elif prev.text == ",":
            remove_single(prev.line, prev.start, "list")

    # Parentheses and brackets (brace pairs are handled above).
    for oi, ci in _match_delimiter_pairs(flat):
        open_tok = flat[oi]
        if open_tok.text == "{" or ci <= oi + 1:
            continue
        prev_open = flat[oi - 1] if oi > 0 else None
        if open_tok.text == "[":
            # Operand-ending predecessor => indexing / indexed type,
            # not a list literal; index-args has no trailing comma.
            if prev_open is not None and _operand_ending(prev_open.text):
                continue
        else:  # "("
            if _top_level_commas(flat, oi, ci) < 1:
                call_like = prev_open is not None and (
                    prev_open.text in ("fn", ")", "]", ">", ">>")
                    or (_is_ident_like(prev_open.text)
                        and prev_open.text not in _KEYWORDS))
                if not call_like:
                    continue  # grouping / condition parens: no list
        prev = flat[ci - 1]
        if open_tok.line != flat[ci].line:
            if prev.text != ",":
                add_missing(prev.line, prev.end, "list")
        elif prev.text == ",":
            remove_single(prev.line, prev.start, "list")

    # Angle-bracket generic lists, only where unambiguous (see module
    # docstring): no space before '<', identifier head, a top-level
    # comma inside, and a delimiter/operator after the closing '>'.
    stack: list[int] = []
    angle_pairs: list[tuple[int, int, int, int]] = []
    for idx, tok in enumerate(flat):
        if tok.text == "<":
            stack.append(idx)
        elif tok.text == ">":
            if stack:
                angle_pairs.append((stack.pop(), idx, tok.line, tok.start))
        elif tok.text == ">>":
            popped: list[int] = []
            for _ in range(2):
                if stack:
                    popped.append(stack.pop())
            if popped:
                angle_pairs.append((popped[0], idx, tok.line, tok.start))
            if len(popped) > 1:
                angle_pairs.append((popped[1], idx, tok.line, tok.start + 1))
    for oi, ci, close_line, close_col in angle_pairs:
        if ci <= oi + 1:
            continue
        open_tok = flat[oi]
        head = flat[oi - 1] if oi > 0 else None
        if (head is None or not _is_ident_like(head.text)
                or head.text in _KEYWORDS or head.end != open_tok.start
                or head.line != open_tok.line):
            continue
        if _top_level_commas(flat, oi, ci, angle=True) < 1:
            continue
        next_tok = flat[ci + 1] if ci + 1 < len(flat) else None
        if next_tok is not None and next_tok.text not in _AFTER_GENERIC_OK:
            continue
        multiline = open_tok.line != close_line
        masked_close = masked_lines[close_line][0]
        p = close_col - 1
        while p >= 0 and masked_close[p] in " \t":
            p -= 1
        has_trailing = p >= 0 and masked_close[p] == ","
        if multiline:
            if has_trailing:
                continue
            if p >= 0:
                add_missing(close_line, p + 1, "generic list")
            else:
                prev_elem = flat[ci - 1]
                if prev_elem.text == ",":
                    continue  # trailing comma on the previous line
                add_missing(prev_elem.line, prev_elem.end, "generic list")
        elif has_trailing:
            remove_single(close_line, p, "generic list")
    return issues, edits


def _apply_trailing_edits(lines: list[str],
                          edits: list[tuple[int, int, str]]) -> list[str]:
    out = list(lines)
    by_line: dict[int, list[tuple[int, str]]] = {}
    for line_no, col, action in set(edits):
        by_line.setdefault(line_no, []).append((col, action))
    for line_no, line_edits in by_line.items():
        if not (0 <= line_no < len(out)):
            continue
        for col, action in sorted(line_edits, key=lambda e: -e[0]):
            line = out[line_no]
            if action == "add":
                col = max(0, min(col, len(line)))
                out[line_no] = line[:col] + "," + line[col:]
            elif 0 <= col < len(line) and line[col] == ",":
                out[line_no] = line[:col] + line[col + 1:]
    return out


# --- import sorting ----------------------------------------------------------

@dataclass
class _ImportUnit:
    stmt_start: int
    stmt_end: int  # inclusive line index of the terminating ';' line
    comments: list[int]  # attached comment-only lines directly above
    group: int  # 0 std, 1 external, 2 local
    key: tuple  # (group, path, alias, pub-last) lexicographic


def _import_group(path_no_ws: str) -> int:
    if path_no_ws.startswith("."):
        return 2
    first = re.split(r"::|\.", path_no_ws, maxsplit=1)[0] if path_no_ws else ""
    if first in _LOCAL_IMPORT_HEADS:
        return 2
    if first == "std" or first in _STD_MODULES:
        return 0
    return 1


def _import_key(masked_stmt: str) -> tuple:
    code = " ".join(masked_stmt.split())
    m = re.match(r"(pub\s+)?use\s+(.+?);?\s*$", code)
    if not m:
        return (1, code, "", 1)
    rest = m.group(2)
    alias = ""
    am = re.match(r"(.+?)\s+as\s+([^\s;]+)$", rest)
    if am:
        rest, alias = am.group(1), am.group(2)
    path = re.sub(r"\s+", "", rest)
    return (_import_group(path), path, alias, 0 if m.group(1) else 1)


def _import_runs(lines: list[str]) -> list[list[_ImportUnit]]:
    """Contiguous use-declaration runs, split at comment/declaration barriers."""
    masked_lines = _mask_lines(lines)
    token_lines = [_tokenize(m) for m, _ in masked_lines]

    def is_use_start(i: int) -> bool:
        toks = token_lines[i]
        if len(toks) >= 2 and toks[0].text == "use":
            return True
        return (len(toks) >= 3 and toks[0].text == "pub"
                and toks[1].text == "use")

    def stmt_end(i: int) -> int:
        depth = 0
        for j in range(i, len(lines)):
            for tok in token_lines[j]:
                if tok.text in ("(", "[", "{"):
                    depth += 1
                elif tok.text in (")", "]", "}"):
                    depth = max(0, depth - 1)
                elif tok.text == ";" and depth == 0:
                    return j
        return i

    runs: list[list[_ImportUnit]] = []
    current: list[_ImportUnit] = []
    pending_comments: list[int] = []

    def flush_barrier() -> None:
        nonlocal current
        if current:
            runs.append(current)
            current = []
        pending_comments.clear()

    i = 0
    while i < len(lines):
        if not token_lines[i] and lines[i].strip() == "":
            if pending_comments:
                flush_barrier()  # comment then blank: not attached
            i += 1
            continue
        if not token_lines[i]:
            # Comment-only line (incl. block-comment interior lines).
            pending_comments.append(i)
            i += 1
            continue
        if is_use_start(i):
            end = stmt_end(i)
            # Comments attach only to a non-first use in the run; those
            # before the first use (file header etc.) stay in place.
            attached = list(pending_comments) if current else []
            pending_comments.clear()
            masked_stmt = " ".join(masked_lines[k][0]
                                   for k in range(i, end + 1))
            key = _import_key(masked_stmt)
            current.append(_ImportUnit(i, end, attached, key[0], key))
            i = end + 1
            continue
        flush_barrier()  # any other declaration ends the run
        i += 1
    if current:
        runs.append(current)
    return runs


def _import_issues(lines: list[str]) -> list[Issue]:
    issues: list[Issue] = []
    for run in _import_runs(lines):
        if len(run) < 2:
            continue
        expected = sorted(run, key=lambda u: u.key)
        if expected != run:
            for pos, unit in enumerate(run):
                if unit is not expected[pos]:
                    issues.append(Issue(
                        "error", "E109",
                        "imports must be sorted lexicographically, "
                        "grouped std/external/local",
                        unit.stmt_start + 1, 1))
                    break
            continue  # blank-line findings would only add noise here
        for prev, nxt in zip(run, run[1:]):
            display_start = nxt.comments[0] if nxt.comments else nxt.stmt_start
            blanks = sum(1 for k in range(prev.stmt_end + 1, display_start)
                         if lines[k].strip() == "")
            if nxt.group != prev.group and blanks == 0:
                issues.append(Issue(
                    "error", "E109",
                    "import groups (std/external/local) must be "
                    "separated by exactly one blank line",
                    nxt.stmt_start + 1, 1))
            elif nxt.group == prev.group and blanks > 0:
                issues.append(Issue(
                    "error", "E109",
                    "no blank line allowed within an import group",
                    nxt.stmt_start + 1, 1))
    return issues


def _sort_imports(lines: list[str]) -> list[str]:
    out = list(lines)
    for run in reversed(_import_runs(lines)):
        if len(run) < 2:
            continue
        region_start = (run[0].comments[0] if run[0].comments
                        else run[0].stmt_start)
        region_end = run[-1].stmt_end
        new_region: list[str] = []
        prev_group: int | None = None
        for unit in sorted(run, key=lambda u: u.key):
            if prev_group is not None and unit.group != prev_group:
                new_region.append("")
            for c in unit.comments:
                new_region.append(out[c])
            for k in range(unit.stmt_start, unit.stmt_end + 1):
                new_region.append(out[k])
            prev_group = unit.group
        out[region_start:region_end + 1] = new_region
    return out


# --- wrapping ----------------------------------------------------------------

def _split_trailing_comment(raw: str) -> tuple[str, str]:
    """Split a trailing ``//`` or single-line ``/* */`` comment off a line.

    Returns (code, comment) with comment empty when there is no
    trailing comment (a block comment with code after it is not
    trailing).  String/char contents are honoured.
    """
    i, n = 0, len(raw)
    quote = ""
    while i < n:
        c = raw[i]
        if quote:
            if c == "\\":
                i += 2
                continue
            if c == quote:
                quote = ""
            i += 1
            continue
        if raw[i:i + 2] == "//":
            return raw[:i], raw[i:]
        if raw[i:i + 2] == "/*":
            end = raw.find("*/", i + 2)
            if end >= 0 and raw[end + 2:].strip() == "":
                return raw[:i], raw[i:]
            i += 2
            continue
        if c in "\"'":
            quote = c
        i += 1
    return raw, ""


def _break_candidates(text: str, masked: str, limit: int) -> int | None:
    """Best break offset in ``text`` for a head of at most ``limit`` chars.

    Breaks are after a comma or a binary operator, or before a ``.``
    (method/field access).  The latest fitting break wins across all
    kinds; single ``<``/``>`` are only used when nothing else fits.
    """
    toks = _tokenize_with_literals(masked)
    pools: list[list[tuple[int, int]]] = [[], []]  # [main, angle-fallback]
    for idx, tok in enumerate(toks):
        prev = toks[idx - 1] if idx > 0 else None
        nxt = toks[idx + 1] if idx + 1 < len(toks) else None
        if nxt is not None and nxt.text in (")", "]", "}"):
            continue  # do not strand a closing delimiter alone
        if tok.text == ",":
            pos = tok.end
            if 0 < pos <= limit and pos < len(text):
                pools[0].append((pos, 0))
        elif tok.text == ".":
            if prev is None or nxt is None:
                continue
            prev_num = bool(prev.text) and prev.text[0].isdigit()
            next_num = bool(nxt.text) and nxt.text[0].isdigit()
            if prev_num and next_num:
                continue  # float literal: never split at the dot
            if prev.text in (".", "..", "..="):
                continue
            pos = tok.start
            if 0 < pos <= limit and pos < len(text):
                pools[0].append((pos, 0))
        elif tok.text in _BREAK_AFTER_OPS:
            if prev is None or not _operand_ending(prev.text):
                continue  # unary position: not a binary break
            pos = tok.end
            if 0 < pos <= limit and pos < len(text):
                pools[0].append((pos, 0))
        elif tok.text in ("<", ">"):
            if prev is None or not _operand_ending(prev.text):
                continue
            pos = tok.end
            if 0 < pos <= limit and pos < len(text):
                pools[1].append((pos, 0))
    for pool in pools:
        if pool:
            return max(pos for pos, _depth in pool)
    return None


def _break_code_line(text: str, masked: str, base_indent: int,
                     suffix_len: int) -> list[str]:
    segments: list[str] = []
    rest, rest_masked = text, masked
    indent_len = base_indent
    while True:
        if indent_len + len(rest) + suffix_len <= WIDTH:
            segments.append(rest)
            return segments
        limit = WIDTH - indent_len
        if limit <= 0:
            segments.append(rest)
            return segments
        pos = _break_candidates(rest, rest_masked, limit)
        if pos is None:
            segments.append(rest)
            return segments
        head = rest[:pos].rstrip(" \t")
        tail_raw = rest[pos:]
        strip_n = len(tail_raw) - len(tail_raw.lstrip(" \t"))
        tail = tail_raw.lstrip(" \t")
        if not head or not tail:
            segments.append(rest)
            return segments
        segments.append(head)
        rest = tail
        rest_masked = rest_masked[pos + strip_n:]
        indent_len = base_indent + INDENT


def _wrap_overlong_lines(lines: list[str]) -> list[str]:
    out: list[str] = []
    masked_lines = _mask_lines(lines)
    for raw, (masked, started_in_block) in zip(lines, masked_lines):
        if started_in_block or len(raw) <= WIDTH or "/*" in raw:
            out.append(raw)
            continue
        code, comment = _split_trailing_comment(raw)
        code = code.rstrip(" \t")
        if not code.strip():
            out.append(raw)  # comment-only line: preserved verbatim
            continue
        masked_code = _mask_lines([code])[0][0]
        if not _tokenize(masked_code):
            out.append(raw)
            continue
        indent_len = len(code) - len(code.lstrip(" "))
        text = code[indent_len:]
        masked_text = masked_code[indent_len:]
        suffix = (" " + comment) if comment else ""
        segments = _break_code_line(text, masked_text, indent_len,
                                     len(suffix))
        if len(segments) == 1:
            # No code break was needed/possible.  If the line is only
            # over width because of wide alignment before a trailing
            # comment, collapsing that to one space may make it fit.
            if comment:
                normalized = " " * indent_len + segments[0] + suffix
                out.append(normalized if len(normalized) <= WIDTH else raw)
            else:
                out.append(raw)
            continue
        for si, seg in enumerate(segments):
            seg_indent = indent_len if si == 0 else indent_len + INDENT
            line = " " * seg_indent + seg
            if si == len(segments) - 1 and suffix:
                line += suffix
            out.append(line)
    return out


def _body_lines(normalized: str) -> list[str]:
    """Split LF-normalised text into lines without the trailing artefact."""
    if normalized == "":
        return []
    lines = normalized.split("\n")
    if normalized.endswith("\n"):
        lines.pop()
    return lines


def _normalize(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


# --- public check API --------------------------------------------------------

def check_text(text: str, *, name: str | None = None,
               strict: bool = False) -> Report:
    """Check Nova source text; never modifies anything."""
    report = Report(path=name, strict=strict)
    body = text[1:] if text.startswith("\ufeff") else text
    if text.startswith("\ufeff"):
        report.issues.append(Issue("error", "E100",
                                   "UTF-8 BOM present (strip it; LF text)",
                                   1, 1))
    # CR / CRLF positions on the original text.
    for ln, orig in enumerate(text.split("\n"), 1):
        if "\r" in orig:
            report.issues.append(Issue(
                "error", "E101",
                "CR/CRLF line ending (LF only)", ln, orig.index("\r") + 1))

    normalized = _normalize(body)
    if normalized and not (normalized.endswith("\n")
                            and not normalized.endswith("\n\n")):
        report.issues.append(Issue(
            "error", "E105",
            "file must end with exactly one LF", None, None))
    lines = _body_lines(normalized)

    semi_issues, infos, brace_pairs = _analyze_full(lines, strict=strict)
    report.issues.extend(semi_issues)
    trailing_issues, _edits = _trailing_comma_analysis(lines, brace_pairs)
    report.issues.extend(trailing_issues)
    report.issues.extend(_import_issues(lines))

    for li, (raw, info) in enumerate(zip(lines, infos)):
        lineno = li + 1
        if raw != raw.rstrip(" \t"):
            report.issues.append(Issue(
                "error", "E102", "trailing whitespace",
                lineno, len(raw.rstrip(" \t")) + 1))
        if len(raw) > WIDTH:
            if info.tokens:
                report.issues.append(Issue(
                    "error", "E107",
                    f"line exceeds {WIDTH} scalars ({len(raw)})",
                    lineno, WIDTH + 1))
            else:
                sev = "error" if strict else "warning"
                code = "E107" if strict else "W107"
                report.issues.append(Issue(
                    sev, code,
                    f"comment/blank line exceeds {WIDTH} scalars "
                    f"({len(raw)})", lineno, WIDTH + 1))
        if info.started_in_block:
            continue  # block-comment interior: content, not code layout
        leading_ws = raw[:len(raw) - len(raw.lstrip(" \t"))]
        if "\t" in leading_ws or "\t" in info.masked:
            report.issues.append(Issue(
                "error", "E103", "tab character (indent with spaces)",
                lineno, raw.index("\t") + 1))
            continue
        stripped = raw.strip()
        if not stripped:
            continue
        indent_len = len(raw) - len(raw.lstrip(" "))
        if indent_len % INDENT != 0:
            report.issues.append(Issue(
                "error", "E104",
                f"indent of {indent_len} spaces is not a multiple of "
                f"{INDENT}", lineno, 1))
        elif (info.expected_level is not None
              and indent_len // INDENT != info.expected_level):
            report.issues.append(Issue(
                "error", "E106",
                f"indent {indent_len} spaces, expected "
                f"{INDENT * info.expected_level} spaces "
                f"(level {info.expected_level} x {INDENT})",
                lineno, 1))

    report.issues.sort(key=lambda i: (i.line or 0, i.col or 0, i.code))
    return report


def check_bytes(data: bytes, *, name: str | None = None,
                strict: bool = False) -> Report:
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        report = Report(path=name, strict=strict)
        report.issues.append(Issue("error", "E001",
                                   f"not valid UTF-8: {exc}", None, None))
        return report
    return check_text(text, name=name, strict=strict)


def check_path(path: str | Path, *, strict: bool = False) -> Report:
    p = Path(path)
    return check_bytes(p.read_bytes(), name=str(p), strict=strict)


# --- formatter -----------------------------------------------------------------

def _format_once(lines: list[str]) -> list[str]:
    """One formatting pass: semicolons, trailing commas, indent, wrap, imports."""
    _, infos = _analyze(lines)

    semi_lines: list[str] = []
    for raw, info in zip(lines, infos):
        line = raw
        for pos in sorted(info.remove_semis, reverse=True):
            line = line[:pos] + line[pos + 1:]
        if info.add_semi_at is not None:
            at = info.add_semi_at
            # removals are all before add position in practice; clamp
            removed_before = sum(1 for p in info.remove_semis if p < at)
            at -= removed_before
            at = max(0, min(at, len(line)))
            line = line[:at] + ";" + line[at:]
        semi_lines.append(line.rstrip(" \t"))

    # Trailing-comma fixes are computed on the semicolon-fixed lines
    # (positions shift when a ';' is removed/added on the same line).
    _, _, brace_pairs = _analyze_full(semi_lines)
    _issues, edits = _trailing_comma_analysis(semi_lines, brace_pairs)
    fixed_lines = _apply_trailing_edits(semi_lines, edits)

    out: list[str] = []
    for raw, info in zip(fixed_lines, infos):
        line = raw.rstrip(" \t")
        if not line.strip():
            out.append("")
        elif info.started_in_block:
            out.append(line)  # preserve block-comment interior verbatim
        elif info.expected_level is not None:
            out.append(" " * (INDENT * info.expected_level)
                       + line.lstrip(" \t"))
        else:
            out.append(line)
    out = _wrap_overlong_lines(out)
    out = _sort_imports(out)
    while out and out[-1] == "":
        out.pop()
    return out


def format_text(text: str) -> str:
    """Format Nova source text.  Idempotent: F(F(x)) == F(x).

    Normalises BOM (at most one, as before), CRLF/CR -> LF, trailing
    whitespace, indentation (4 spaces/level), the semicolon fixes of
    the checker, trailing commas, grouped import sorting, wrapping
    of over-width code lines at commas/operators, and the single
    trailing LF.  Passes repeat to a fixpoint (bounded) so that a
    wrap which turns a single-line list into a multiline one settles
    its trailing comma within this call.  Lines with no break point
    and comment-only lines are left as-is (still reported).
    """
    body = text[1:] if text.startswith("\ufeff") else text
    normalized = _normalize(body)
    if normalized == "":
        return ""
    lines = _body_lines(normalized)
    for _attempt in range(16):
        new_lines = _format_once(lines)
        if new_lines == lines:
            lines = new_lines
            break
        lines = new_lines
    while lines and lines[-1] == "":
        lines.pop()
    if not lines:
        return ""
    return "\n".join(lines) + "\n"


def is_idempotent(text: str) -> bool:
    once = format_text(text)
    return format_text(once) == once


# --- discovery -----------------------------------------------------------------

def discover_first10(root: Path) -> tuple[list[Path], str]:
    """First-10 sample set: examples/first10 if present, else repo-wide."""
    first10 = root / "examples" / "first10"
    if first10.is_dir():
        files = sorted(first10.glob("*.nova"))
        if files:
            return files[:10], "examples/first10"
    return sorted(root.rglob("*.nova"))[:10], "repo-first10-fallback"


def discover_files(paths: list[str], root: Path) -> list[Path]:
    if not paths:
        return sorted(root.rglob("*.nova"))
    found: list[Path] = []
    for raw in paths:
        p = Path(raw)
        if p.is_dir():
            found.extend(sorted(p.rglob("*.nova")))
        else:
            found.append(p)
    return found


# --- CLI ---------------------------------------------------------------------

def _fmt_report(report: Report) -> str:
    head = (f"{'OK' if report.ok else 'FAIL'} {report.path} "
            f"errors={len(report.errors)} warnings={len(report.warnings)}")
    if report.idempotent is not None:
        head += f" idempotent={'yes' if report.idempotent else 'no'}"
    if report.changed is not None:
        head += f" changed={'yes' if report.changed else 'no'}"
    lines = [head]
    for i in report.issues:
        loc = report.path or ""
        if i.line is not None:
            loc += f":{i.line}"
            if i.col is not None:
                loc += f":{i.col}"
        lines.append(f"  {loc}: {i.severity.upper()} {i.code} {i.message}"
                     if loc else
                     f"  {i.severity.upper()} {i.code} {i.message}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="nova_fmt",
        description="Nova formatter check: indent 4, width 100 scalars "
                    "(wrapping at commas/operators), trailing commas "
                    "(multiline only), sorted grouped imports, LF only, "
                    "no trailing whitespace, simple-statement ';' "
                    "heuristic (GRAMMAR §4). Default mode checks "
                    "only and rewrites nothing.")
    ap.add_argument("files", metavar="FILE", nargs="*",
                    help="Nova file(s) or directory(ies); default: all "
                         "*.nova under the repo root")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true",
                      help="check only (default)")
    mode.add_argument("--format", action="store_true",
                      help="print formatted text of a single FILE")
    mode.add_argument("--write", action="store_true",
                      help="rewrite files in place with formatted text")
    mode.add_argument("--idempotence", action="store_true",
                      help="verify F(F(x)) == F(x); with no files, uses "
                           "examples/first10 (first 10) if present")
    ap.add_argument("--strict", action="store_true",
                    help="promote warnings (over-width comment lines) "
                         "to errors")
    ap.add_argument("--json", action="store_true",
                    help="emit a JSON report instead of text")
    ap.add_argument("-q", "--quiet", action="store_true",
                    help="suppress OK lines (failures still printed)")
    args = ap.parse_args(argv)

    root = Path(__file__).resolve().parents[1]
    io_failed = False

    def read_text(p: Path) -> str | None:
        nonlocal io_failed
        try:
            return p.read_bytes().decode("utf-8")
        except OSError as exc:
            io_failed = True
            print(f"nova_fmt: {p}: {exc.strerror or exc}", file=sys.stderr)
            return None
        except UnicodeDecodeError as exc:
            io_failed = True
            print(f"nova_fmt: {p}: not valid UTF-8: {exc}", file=sys.stderr)
            return None

    if args.format:
        if len(args.files) != 1:
            ap.error("--format requires exactly one FILE")
        text = read_text(Path(args.files[0]))
        if text is None:
            return 2
        if args.json:
            formatted = format_text(text)
            print(json.dumps({"path": args.files[0], "changed":
                              formatted != text, "formatted": formatted},
                             indent=2))
        else:
            sys.stdout.write(format_text(text))
        return 2 if io_failed else 0

    idempotence_source: str | None = None
    if args.idempotence:
        if args.files:
            files = discover_files(args.files, root)
            idempotence_source = "explicit"
        else:
            files, idempotence_source = discover_first10(root)
    else:
        files = discover_files(args.files, root)

    reports: list[Report] = []
    for f in files:
        text = read_text(f)
        if text is None:
            rep = Report(path=str(f), strict=args.strict)
            rep.issues.append(Issue("error", "EIO", "cannot read file"))
            reports.append(rep)
            continue
        if args.idempotence:
            rep = check_text(text, name=str(f), strict=args.strict)
            rep.idempotent = is_idempotent(text)
            if not rep.idempotent:
                rep.issues.append(Issue(
                    "error", "E401", "F(F(x)) != F(x): formatting is "
                    "not idempotent", None, None))
                rep.issues.sort(key=lambda i: (i.line or 0, i.col or 0,
                                               i.code))
        elif args.write:
            formatted = format_text(text)
            rep = check_text(formatted, name=str(f), strict=args.strict)
            rep.changed = formatted != text
            if rep.changed:
                try:
                    Path(f).write_bytes(formatted.encode("utf-8"))
                except OSError as exc:
                    io_failed = True
                    print(f"nova_fmt: {f}: {exc.strerror or exc}",
                          file=sys.stderr)
                    rep.issues.append(Issue("error", "EIO",
                                            f"cannot write file: {exc}"))
        else:
            rep = check_text(text, name=str(f), strict=args.strict)
        reports.append(rep)

    ok = all(r.ok for r in reports) and not io_failed

    if args.json:
        payload: dict = {
            "ok": ok,
            "strict": args.strict,
            "indent": INDENT,
            "width": WIDTH,
            "files": [r.to_dict() for r in reports],
            "summary": {
                "files": len(reports),
                "errors": sum(len(r.errors) for r in reports),
                "warnings": sum(len(r.warnings) for r in reports),
            },
        }
        if idempotence_source is not None:
            payload["idempotence_source"] = idempotence_source
        print(json.dumps(payload, indent=2))
    else:
        if idempotence_source is not None:
            print(f"idempotence source: {idempotence_source} "
                  f"({len(reports)} file(s))")
        for r in reports:
            if args.quiet and r.ok:
                continue
            print(_fmt_report(r))

    if io_failed:
        return 2
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Nova source formatter checker (SPEC-0001 Formatter row; GRAMMAR §4).

Canonical style enforced here:

  * indent: 4 spaces per level (never tabs);
  * width: 100 Unicode scalars per line;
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
    indentation of code lines, the final newline, BOM, and the
    semicolon fixes above are normalised).
  * Lines over the width limit are reported but never wrapped
    (wrapping needs a CST); formatting is still idempotent.
  * The trailing-comma and sorted-imports rules from the SPEC-0001
    formatter row are out of scope for this checker.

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
# E104 indent not multiple    E201 missing ';' (simple stmt)
#   of 4                      E202 stray ';' (block stmt/decl, arm, field)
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
    """Run the delimiter/statement state machine over body lines.

    ``lines`` must already be LF-normalised and have no trailing
    split artefact.  Returns (issues, per-line info for formatting).
    """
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
            lead_brace = lead_paren = lead_bracket = 0
            for t in toks:
                if t.text == "}":
                    lead_brace += 1
                elif t.text == ")":
                    lead_paren += 1
                elif t.text == "]":
                    lead_bracket += 1
                else:
                    break
            level = len(brace_stack) - lead_brace
            first = toks[0].text
            awaiting = (stmt is not None and stmt.head in ("block", "decl-block")
                        and not stmt.opened_brace)
            bonus = 0
            if first != "{":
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
                brace_stack.append(_Frame(kind, stmt, pending))
                stmt = None
                continue
            if t == "}":
                if brace_stack:
                    frame = brace_stack.pop()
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
    return issues, infos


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

    semi_issues, infos = _analyze(lines, strict=strict)
    report.issues.extend(semi_issues)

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

def format_text(text: str) -> str:
    """Format Nova source text.  Idempotent: F(F(x)) == F(x).

    Normalises BOM, CRLF/CR -> LF, trailing whitespace, indentation
    (4 spaces/level), the semicolon fixes of the checker, and the
    single trailing LF.  Over-width lines are left as-is (reported by
    the checker, never wrapped here).
    """
    body = text[1:] if text.startswith("\ufeff") else text
    normalized = _normalize(body)
    if normalized == "":
        return ""
    lines = _body_lines(normalized)
    _, infos = _analyze(lines)

    out: list[str] = []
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
        line = line.rstrip(" \t")
        if not line.strip():
            out.append("")
        elif info.started_in_block:
            out.append(line)  # preserve block-comment interior verbatim
        elif info.expected_level is not None:
            out.append(" " * (INDENT * info.expected_level)
                       + line.lstrip(" \t"))
        else:
            out.append(line)
    while out and out[-1] == "":
        out.pop()
    if not out:
        return ""
    return "\n".join(out) + "\n"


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
        description="Nova formatter check: indent 4, width 100 scalars, "
                    "LF only, no trailing whitespace, simple-statement "
                    "';' heuristic (GRAMMAR §4). Default mode checks "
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

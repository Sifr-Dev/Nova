#!/usr/bin/env python3
"""Minimal Nova LSP server over stdio (JSON-RPC, Content-Length framing).

Implements a deliberately small, stdlib-only subset of LSP 3.17:

  * ``initialize`` / ``initialized`` / ``shutdown`` / ``exit``
  * ``textDocument/didOpen`` / ``didChange`` (full sync) / ``didClose``
    / ``didSave``, each republishing ``textDocument/publishDiagnostics``
  * ``textDocument/hover`` -- stub: keywords, primitive types, builtins
    and in-document declarations; ``null`` for anything unresolved
  * ``textDocument/definition`` -- stub: first in-document declaration
    of the word at the cursor (``fn``/``let``/``struct``/.../params)
  * ``textDocument/completion`` -- keywords + primitive types +
    builtins + identifiers declared in the open document, filtered by
    the prefix word at the cursor (not member-aware)
  * ``textDocument/formatting`` -- delegates to ``tools/nova_fmt.py``'s
    ``format_text`` (loaded by path from alongside this file), so LSP
    formatting is byte-identical to the CLI: indent 4, width 100
    scalars, LF, single trailing newline, trailing commas (multiline
    ``()``/``[]``/``{}`` lists and generic ``<>`` lists, never on a
    single-line list), grouped std/external/local import sorting,
    wrapping of over-width lines at commas/operators/``.``, and the
    ``nova_fmt`` semicolon fixes.  If ``nova_fmt.py`` is missing or
    fails to load, a built-in line-based fallback formatter (the
    previous heuristic) is used so the server still formats.

Protocol robustness is deliberately small-scale, not full LSP or
JSON-RPC compliance: a body that is framed correctly but is not valid
JSON/UTF-8 gets a ``-32700`` parse-error response (``id: null``) and
the stream stays synchronized for the next message; structurally
invalid messages (non-object, missing/non-string ``method``) get
``-32600`` (``id: null`` when there is no usable id), and invalid
request ``params`` get ``-32602``.  Requests before ``initialize``
get ``-32002`` and requests after ``shutdown`` get ``-32600``, while
out-of-lifecycle notifications are dropped (``exit`` always works).
Unknown requests -- including ``$/...`` and ``workspace/...`` ones --
get ``-32601``; unknown notifications are ignored, and notification
methods sent as requests get ``-32600``.  No requests are ever sent
to the client, ``$/cancelRequest`` is ignored (handlers are
synchronous), and batch arrays are tolerated element-wise rather
than relied upon.

Diagnostics are a heuristic only: Nova requires ``;`` after simple
statements and forbids it after block statements, with no ASI
(SPEC-0001).  A line that looks like a simple statement and does not
end in ``;`` (nor is a brace/operator/comma continuation, a block
header, a match/select arm, a field label, or a tail expression
immediately before ``}``) is flagged ``missing-semicolon``.  False
positives/negatives are possible around tail expressions and wrapped
declarations; the real checker remains authoritative.

Positions follow the LSP default (UTF-16 code units); conversions
below handle astral-plane scalars correctly.  All logging goes to
stderr -- stdout carries protocol bytes only.

Usage:
    python3 tools/lsp_server.py [--stdio]

Exit status: 0 after ``shutdown`` + ``exit`` (or EOF), 1 on ``exit``
without a preceding ``shutdown``.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import re
import sys
from pathlib import Path
from urllib.parse import unquote, urlparse

INDENT = 4
WIDTH = 100
SERVER_NAME = "nova-lsp"
SERVER_VERSION = "0.1.0"

# Reserved keywords, spec/GRAMMAR.md section 2.2 (exact spelling).
RESERVED = [
    "pub", "use", "fn", "let", "mut", "const", "struct", "enum",
    "trait", "impl", "type", "if", "else", "while", "for", "in",
    "match", "when", "return", "fail", "break", "continue", "defer",
    "where", "as", "scope", "spawn", "select", "shield", "true",
    "false",
]
CONTEXTUAL = ["comptime", "move", "inout", "self", "Self"]
PRIMITIVE_TYPES = [
    "i8", "i16", "i32", "i64", "i128",
    "u8", "u16", "u32", "u64", "u128",
    "f16", "f32", "f64", "char", "str", "Bool", "Unit", "String",
    "Result", "Option", "Handle", "Chan",
]
KEYWORD_DOC = {
    "fn": "function declaration: `fn name(params) -> Type !{Effects} { body }`",
    "let": "immutable binding: `let name: Type = expr;`",
    "mut": "marks a mutable place (`let mut`, `&mut T`)",
    "pub": "export from the containing module",
    "use": "import declaration",
    "const": "compile-time constant declaration",
    "struct": "struct type declaration",
    "enum": "enum type declaration",
    "trait": "trait declaration",
    "impl": "impl block",
    "type": "type alias declaration",
    "if": "conditional; body is a braced block",
    "else": "alternative branch of `if`",
    "while": "loop over a braced block",
    "for": "`for x in iterable { ... }`",
    "in": "iterator source in a `for` loop",
    "match": "`match value { .Ctor(..) when guard => expr, }`",
    "when": "guard keyword of a match arm (the only guard spelling)",
    "return": "return from the enclosing function",
    "fail": "`fail expr;` propagates an error as `Err`",
    "break": "exit the enclosing loop",
    "continue": "skip to the next loop iteration",
    "defer": "run the block at scope exit (LIFO with drops)",
    "where": "where clause",
    "as": "type ascription / conversion",
    "scope": "structured concurrency scope: `scope { spawn { ... } }`",
    "spawn": "`spawn { block }` inside a `scope`; returns `Handle<T>`",
    "select": "deterministic fair select over channel arms",
    "shield": "cleanup block shielded from cancellation delivery",
    "true": "boolean literal",
    "false": "boolean literal",
    "comptime": "compile-time qualifier (contextual keyword)",
}
TYPE_DOC = {}
for _t in ("i8", "i16", "i32", "i64", "i128"):
    TYPE_DOC[_t] = "signed integer primitive type"
for _t in ("u8", "u16", "u32", "u64", "u128"):
    TYPE_DOC[_t] = "unsigned integer primitive type"
for _t in ("f16", "f32", "f64"):
    TYPE_DOC[_t] = "floating-point primitive type (f16 is storage-only)"
TYPE_DOC.update({
    "char": "Unicode scalar value",
    "str": "valid UTF-8 string slice (no normalization invariant)",
    "Bool": "boolean type",
    "Unit": "unit type `()`",
    "String": "owned UTF-8 string",
    "Result": "`Result[T, E]` -- `Ok`/`Err`, postfix `?`, lowercase `fail e;`",
    "Option": "`Option[T]` -- `Some`/`None`",
    "Handle": "scope-bound task handle; consume with `.join()`",
    "Chan": "bounded channel `Chan[T]`",
})
BUILTIN_DOC = {
    "Ok": "success constructor of `Result[T, E]`",
    "Err": "failure constructor of `Result[T, E]`",
    "Some": "constructor of `Option[T]`",
    "None": "absence constructor of `Option[T]`",
    "print": "print a value to stdout (stdlib)",
    "len": "length (bytes for `str`) (stdlib)",
}
_DECL_KIND = {"fn": 3, "struct": 7, "enum": 7, "trait": 8,
              "type": 7, "const": 21, "let": 6, "for": 6, "param": 6}
_KEYWORDS_SET = set(RESERVED) | set(CONTEXTUAL)
_BLOCK_HEADS = {"if", "else", "while", "for", "match", "scope", "spawn",
                "select", "shield", "defer", "comptime"}
_DECL_HEADS = {"fn", "struct", "enum", "trait", "impl"}
_OPERATOR_TAILS = ("=>", "->", "::", "&&", "||", "==", "!=", "<=", ">=",
                   "+=", "-=", "*=", "/=", "..", "+", "-", "*", "/", "%",
                   "=", "<", ">", "&", "|", ".", "?", ",", "(", "[",
                   ":", "!")  # note: "{" excluded -- a block opener
# does not make the following statement a continuation


def log(*args) -> None:
    print(SERVER_NAME + ":", *args, file=sys.stderr, flush=True)


# ----------------------------------------------------------------------
# text helpers (positions are UTF-16 code units per LSP default)
# ----------------------------------------------------------------------

def _utf16_len(s: str) -> int:
    return sum(2 if ord(c) > 0xFFFF else 1 for c in s)


def _utf16_to_cp(line: str, char: int) -> int:
    """UTF-16 column in `line` -> code-point index (clamped)."""
    units = 0
    for idx, c in enumerate(line):
        if units >= char:
            return idx
        units += 2 if ord(c) > 0xFFFF else 1
    return len(line)


def _cp_to_position(lines: list[str], line_no: int, cp: int) -> dict:
    line = lines[line_no] if 0 <= line_no < len(lines) else ""
    return {"line": line_no, "character": _utf16_len(line[:cp])}


def _position_to_cp(lines: list[str], pos: dict) -> tuple[int, int] | None:
    try:
        line_no = int(pos.get("line", 0))
        char = int(pos.get("character", 0))
    except (TypeError, ValueError, AttributeError):
        return None
    if not (0 <= line_no < len(lines)):
        return None
    return line_no, _utf16_to_cp(lines[line_no], max(char, 0))


def _strip_strings_comments(line: str) -> str:
    """Blank string/char literal interiors and drop a `//` comment.

    Length is preserved up to the comment so indices still align with
    the original line.  Used only for heuristic scans (depths, decls).
    """
    out: list[str] = []
    i, n = 0, len(line)
    while i < n:
        c = line[i]
        if c == '"':
            out.append(" ")
            i += 1
            while i < n:
                if line[i] == "\\" and i + 1 < n:
                    out.append("  ")
                    i += 2
                    continue
                closing = line[i] == '"'
                out.append(" ")
                i += 1
                if closing:
                    break
            continue
        if c == "'":
            j = i + 1
            ok = False
            while j < n and j - i <= 16:
                if line[j] == "\\":
                    j += 2
                    continue
                if line[j] == "'":
                    ok = True
                    break
                j += 1
            if ok:
                out.append(" " * (j - i + 1))
                i = j + 1
                continue
        if c == "/" and i + 1 < n and line[i + 1] == "/":
            break
        out.append(c)
        i += 1
    return "".join(out)


def _word_at(text: str, pos: dict) -> tuple[str, int, int, int] | None:
    """(word, line, start_cp, end_cp) for the word at `pos`, or None."""
    lines = text.split("\n")
    got = _position_to_cp(lines, pos)
    if got is None:
        return None
    line_no, cp = got
    line = lines[line_no]
    idx = cp
    if not (idx < len(line) and (line[idx] == "_"
                                 or line[idx].isalnum())):
        if idx > 0 and (line[idx - 1] == "_" or line[idx - 1].isalnum()):
            idx -= 1
        else:
            return None
    start = idx
    while start > 0 and (line[start - 1] == "_"
                         or line[start - 1].isalnum()):
        start -= 1
    end = idx
    while end < len(line) and (line[end] == "_" or line[end].isalnum()):
        end += 1
    word = line[start:end]
    if not word or word[0].isdigit():
        return None
    return word, line_no, start, end


_DECL_RE = re.compile(
    r"\b(fn|struct|enum|trait|type|const|let|for)\s+(mut\s+)?(\w+)")


def find_declarations(text: str) -> list[dict]:
    """In-document declarations: name, kind word, line/start/end (cp)."""
    decls: list[dict] = []
    seen: set[tuple[str, int, int]] = set()
    for line_no, raw in enumerate(text.split("\n")):
        code = _strip_strings_comments(raw)
        for m in _DECL_RE.finditer(code):
            name = m.group(3)
            if not name or name[0].isdigit() or name in _KEYWORDS_SET:
                continue
            key = (name, line_no, m.start(3))
            if key in seen:
                continue
            seen.add(key)
            decls.append({"name": name, "kind": m.group(1),
                          "line": line_no, "start": m.start(3),
                          "end": m.end(3), "text": raw.strip()})
            if m.group(1) == "fn":
                open_i = code.find("(", m.end(3))
                close_i = code.find(")", open_i + 1) if open_i >= 0 else -1
                if close_i > open_i:
                    base = open_i + 1
                    for part in code[base:close_i].split(","):
                        seg = part.strip()
                        pm = re.match(r"([^\W\d_]\w*)\s*:", seg)
                        if pm and pm.group(1) not in _KEYWORDS_SET:
                            pname = pm.group(1)
                            pstart = code.find(pname, base, close_i)
                            dkey = (pname, line_no, pstart)
                            if pstart >= 0 and dkey not in seen:
                                seen.add(dkey)
                                decls.append({
                                    "name": pname, "kind": "param",
                                    "line": line_no, "start": pstart,
                                    "end": pstart + len(pname),
                                    "text": raw.strip()})
                        base += len(part) + 1
    return decls


def find_declaration(text: str, word: str,
                     cursor_line: int | None = None) -> dict | None:
    """Closest declaration at/above the cursor, else the first."""
    matches = [d for d in find_declarations(text) if d["name"] == word]
    if not matches:
        return None
    if cursor_line is not None:
        above = [d for d in matches if d["line"] <= cursor_line]
        if above:
            return above[-1]
    return matches[0]


# ----------------------------------------------------------------------
# diagnostics: missing-`;` heuristic
# ----------------------------------------------------------------------

def compute_diagnostics(text: str) -> list[dict]:
    lines = text.split("\n")
    codes = [_strip_strings_comments(ln) for ln in lines]
    stripped = [c.strip() for c in codes]

    def next_nonblank(i: int) -> str:
        for j in range(i + 1, len(lines)):
            if stripped[j]:
                return stripped[j]
        return ""

    def prev_nonblank(i: int) -> str:
        for j in range(i - 1, -1, -1):
            if stripped[j]:
                return stripped[j]
        return ""

    diags: list[dict] = []
    paren_depth = bracket_depth = 0
    for i, raw in enumerate(lines):
        code, s = codes[i], stripped[i]
        depth_start = (paren_depth, bracket_depth)
        prev = prev_nonblank(i)
        if s:
            exempt = False
            if s[0] in "})]{" or s.startswith("//"):
                exempt = True
            elif s.endswith((";", "{", "}", ",", ":", "=>")):
                exempt = True
            elif s.endswith(_OPERATOR_TAILS):
                exempt = True
            elif depth_start != (0, 0):
                exempt = True  # continuation inside () / []
            elif prev and prev.endswith(_OPERATOR_TAILS):
                exempt = True  # previous line continues onto this one
            elif "=>" in s or re.match(r"^\.[A-Za-z_]", s):
                exempt = True  # match/select arm or pattern ctor
            else:
                mhead = re.match(r"^(?:pub\s+)?([A-Za-z_][\w]*)", s)
                head = mhead.group(1) if mhead else ""
                if head in _BLOCK_HEADS or head in _DECL_HEADS:
                    exempt = True  # block/decl header; body or `;` follows
                elif (re.match(r"^[A-Za-z_][\w]*\s*:", s)
                      and prev.endswith(("{", ",", "(", "["))):
                    exempt = True  # struct field / label continuation
                elif next_nonblank(i).startswith("}"):
                    # Tail expression before `}` needs no `;` -- unless
                    # it is a statement form that always requires one.
                    stmt = bool(re.match(
                        r"^(let|return|fail|break|continue|defer)\b", s))
                    assign = bool(re.search(r"(?<![=!<>+\-*/%&|^])=(?!=)", s)) \
                        and not re.match(r"^[A-Za-z_][\w]*\s*:", s)
                    if not (stmt or assign):
                        exempt = True
            if not exempt:
                end_cp = len(code.rstrip())
                col = _utf16_len(raw[:end_cp])
                diags.append({
                    "range": {
                        "start": {"line": i, "character": col},
                        "end": {"line": i, "character": col + 1},
                    },
                    "severity": 1,
                    "code": "missing-semicolon",
                    "source": SERVER_NAME,
                    "message": "Missing ';' after statement "
                               "(Nova requires ';' after simple "
                               "statements; newline is not a terminator)",
                })
        paren_depth = max(0, paren_depth + code.count("(")
                          - code.count(")"))
        bracket_depth = max(0, bracket_depth + code.count("[")
                            - code.count("]"))
    return diags


# ----------------------------------------------------------------------
# formatting: delegate to tools/nova_fmt.format_text when available
# (byte-identical to the CLI); the heuristic below is only a fallback
# for a standalone copy of this file without nova_fmt.py alongside it.
# ----------------------------------------------------------------------

_NOVA_FMT_PATH = Path(__file__).resolve().parent / "nova_fmt.py"


def _load_nova_fmt(path: Path = _NOVA_FMT_PATH):
    """Load ``nova_fmt`` by file path, or None if unavailable.

    A distinct module name is used (and registered in ``sys.modules``
    before execution, as its dataclasses look the module up by name)
    so this never clobbers a ``nova_fmt`` module loaded by the caller.
    """
    if not path.is_file():
        log("nova_fmt not found at", path, "; using fallback formatter")
        return None
    try:
        spec = importlib.util.spec_from_file_location(
            "_nova_lsp_nova_fmt", path)
        if spec is None or spec.loader is None:
            log("cannot load nova_fmt from", path,
                "; using fallback formatter")
            return None
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
    except Exception as exc:  # missing/broken formatter must not kill LSP
        log("failed to load nova_fmt:", repr(exc),
            "; using fallback formatter")
        return None
    if not callable(getattr(module, "format_text", None)):
        log("nova_fmt at", path, "has no format_text;"
            " using fallback formatter")
        return None
    return module


_nova_fmt_module = _load_nova_fmt()


def format_text(text: str) -> str:
    """Format via ``nova_fmt.format_text``; fall back if unavailable.

    Delegation makes LSP output byte-identical to
    ``python3 tools/nova_fmt.py --format`` -- including wrapping at
    operators/dots (not just commas), trailing-comma fixes beyond
    ``()``/``[]`` (enum/struct/match/generic lists), grouped import
    sorting, and semicolon fixes.  The local heuristic is used only
    when ``nova_fmt`` could not be loaded or raises.
    """
    module = _nova_fmt_module
    if module is not None:
        try:
            return module.format_text(text)
        except Exception as exc:
            log("nova_fmt.format_text failed:", repr(exc),
                "; using fallback formatter")
    return _format_text_fallback(text)


_MATCH_CLOSE = {"(": ")", "[": "]", "{": "}"}
_MATCH_OPEN = {v: k for k, v in _MATCH_CLOSE.items()}


def _expand_tabs(content: str) -> str:
    out: list[str] = []
    col = 0
    i, n = 0, len(content)
    in_str = False
    while i < n:
        c = content[i]
        if in_str:
            out.append(c)
            col += 1
            if c == "\\" and i + 1 < n:
                out.append(content[i + 1])
                col += 1
                i += 2
                continue
            if c == '"':
                in_str = False
            i += 1
            continue
        if c == '"':
            in_str = True
            out.append(c)
            col += 1
        elif c == "\t":
            pad = INDENT - (col % INDENT)
            out.append(" " * pad)
            col += pad
        else:
            out.append(c)
            col += 1
        i += 1
    return "".join(out)


def _strip_single_line_trailing_commas(content: str) -> str:
    """Drop `,)` / `,]` / `,}` only when the opener is on this line."""
    code = _strip_strings_comments(content)
    stack: list[str] = []
    drop: set[int] = set()
    for i, c in enumerate(code):
        if c in _MATCH_CLOSE:
            stack.append(c)
        elif c in _MATCH_OPEN:
            if stack and stack[-1] == _MATCH_OPEN[c]:
                stack.pop()
        elif c == "," and stack:
            j = i + 1
            while j < len(code) and code[j] in " \t":
                j += 1
            if (j < len(code) and code[j] in _MATCH_OPEN
                    and stack[-1] == _MATCH_OPEN[code[j]]):
                drop.update(range(i, j))
    if not drop:
        return content
    return "".join(c for idx, c in enumerate(content) if idx not in drop)


def _split_at_min_depth_commas(content: str) -> list[str] | None:
    """Split at commas inside the outermost bracket(s) on this line."""
    code = _strip_strings_comments(content)
    depth = 0
    commas: list[tuple[int, int]] = []  # (index, depth) at the comma
    for i, c in enumerate(code):
        if c in _MATCH_CLOSE:
            depth += 1
        elif c in _MATCH_OPEN:
            depth -= 1
        elif c == "," and depth >= 1:
            commas.append((i, depth))
    if not commas:
        return None
    min_depth = min(d for _, d in commas)
    cuts = [i for i, d in commas if d == min_depth]
    parts: list[str] = []
    start = 0
    for cut in cuts:
        parts.append(content[start:cut + 1].strip())
        start = cut + 1
    parts.append(content[start:].strip())
    if len(parts) < 2 or any(not p for p in parts):
        return None
    return parts


def _insert_trailing_comma(part: str) -> str:
    """`...ddd);` -> `...ddd,);` when a closer closes the outer bracket."""
    code = _strip_strings_comments(part)
    local = 0
    for i, c in enumerate(code):
        if c in _MATCH_CLOSE:
            local += 1
        elif c in _MATCH_OPEN:
            if local == 0:
                return part[:i] + "," + part[i:]
            local -= 1
    return part


def _wrapped_lines(content: str, level: int) -> list[tuple[int, str]] | None:
    """Greedy comma wrap to <= WIDTH, or None if impossible/too long."""
    parts = _split_at_min_depth_commas(content)
    if parts is None:
        return None
    parts[-1] = _insert_trailing_comma(parts[-1])
    out: list[tuple[int, str]] = []
    cur, cur_level = "", level
    for seg in parts:
        if not cur:
            cur, cur_level = seg, level
            continue
        trial = " " * (INDENT * cur_level) + cur + " " + seg
        if len(trial) <= WIDTH:
            cur += " " + seg
        else:
            out.append((cur_level, cur))
            cur, cur_level = seg, level + 1
    if cur:
        out.append((cur_level, cur))
    if any(INDENT * lv + len(s) > WIDTH for lv, s in out):
        return None
    return out


def _format_text_fallback(text: str) -> str:
    """Pre-delegation heuristic: re-indent, comma-wrap, LF. Kept only
    for the no-``nova_fmt`` case; it does not sort imports, wrap at
    operators/dots, or fix semicolons/trailing commas like the CLI."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    out: list[str] = []
    brace_depth = paren_depth = bracket_depth = 0
    pending_blank = False
    for raw in text.split("\n"):
        if not raw.strip():
            if out:
                pending_blank = True
            continue
        content = _expand_tabs(raw.strip())
        code = _strip_strings_comments(content)
        if content.startswith("}"):
            level = max(brace_depth - 1, 0)
        elif content[0] in ")]":
            level = max(brace_depth, 0)
        elif paren_depth > 0 or bracket_depth > 0:
            level = brace_depth + 1
        else:
            level = max(brace_depth, 0)
        content = _strip_single_line_trailing_commas(content)
        if pending_blank:
            out.append("")
            pending_blank = False
        indent = " " * (INDENT * level)
        emitted: list[tuple[int, str]] | None = None
        if (len(indent) + len(content) > WIDTH
                and not content.startswith("//")):
            emitted = _wrapped_lines(content, level)
        if emitted is None:
            out.append(indent + content)
        else:
            out.extend(" " * (INDENT * lv) + s for lv, s in emitted)
        brace_depth = max(0, brace_depth + code.count("{")
                          - code.count("}"))
        paren_depth = max(0, paren_depth + code.count("(")
                          - code.count(")"))
        bracket_depth = max(0, bracket_depth + code.count("[")
                            - code.count("]"))
    # Trailing comma for a pre-existing multiline () / [] closer.
    for i in range(1, len(out)):
        s = out[i].strip()
        if re.fullmatch(r"[)\]]+[;,]*", s):
            prev = out[i - 1]
            if prev.strip() and not prev.rstrip().endswith(
                    (",", "(", "[", "{", ";", "=>", "=")):
                out[i - 1] = prev.rstrip() + ","
    return "\n".join(out) + "\n" if out else ""


# ----------------------------------------------------------------------
# hover / definition / completion
# ----------------------------------------------------------------------

def hover_result(text: str, pos: dict) -> dict | None:
    got = _word_at(text, pos)
    if got is None:
        return None
    word, line_no, start, end = got
    lines = text.split("\n")
    rng = {"start": _cp_to_position(lines, line_no, start),
           "end": _cp_to_position(lines, line_no, end)}
    decl = find_declaration(text, word, line_no)
    if decl is not None:
        value = (f"```nova\n{decl['text']}\n```\n\n"
                 f"Nova {decl['kind']} `{word}` (stub hover)")
    elif word in KEYWORD_DOC:
        value = f"**{word}** -- {KEYWORD_DOC[word]}\n\n_Nova keyword (stub hover)_"
    elif word in TYPE_DOC:
        value = f"**{word}** -- {TYPE_DOC[word]}\n\n_Nova primitive type (stub hover)_"
    elif word in BUILTIN_DOC:
        value = f"**{word}** -- {BUILTIN_DOC[word]}\n\n_Nova builtin (stub hover)_"
    else:
        return None
    return {"contents": {"kind": "markdown", "value": value}, "range": rng}


def definition_result(uri: str, text: str, pos: dict) -> dict | None:
    got = _word_at(text, pos)
    if got is None:
        return None
    word, line_no, _s, _e = got
    if word in _KEYWORDS_SET or word in TYPE_DOC or word in BUILTIN_DOC:
        return None
    decl = find_declaration(text, word, line_no)
    if decl is None:
        return None
    lines = text.split("\n")
    return {"uri": uri,
            "range": {"start": _cp_to_position(lines, decl["line"],
                                                decl["start"]),
                      "end": _cp_to_position(lines, decl["line"],
                                              decl["end"])}}


def completion_result(text: str, pos: dict) -> dict:
    lines = text.split("\n")
    got = _position_to_cp(lines, pos)
    prefix = ""
    if got is not None:
        line_no, cp = got
        line = lines[line_no]
        start = cp
        while start > 0 and (line[start - 1] == "_"
                             or line[start - 1].isalnum()):
            start -= 1
        prefix = line[start:cp]
        if prefix and prefix[0].isdigit():
            prefix = ""

    def keep(label: str) -> bool:
        return label.startswith(prefix)

    items: list[dict] = []
    seen: set[str] = set()

    def add(label, kind, detail):
        if label not in seen and keep(label):
            seen.add(label)
            items.append({"label": label, "kind": kind, "detail": detail})

    for decl in find_declarations(text):
        add(decl["name"], _DECL_KIND.get(decl["kind"], 6),
            decl["text"][:80])
    for kw in RESERVED + CONTEXTUAL:
        add(kw, 14, KEYWORD_DOC.get(kw, "Nova keyword"))
    for t in PRIMITIVE_TYPES:
        add(t, 7, TYPE_DOC.get(t, "Nova type"))
    for name, doc in BUILTIN_DOC.items():
        add(name, 4 if name[:1].isupper() else 3, doc)
    return {"isIncomplete": False, "items": items}


def _whole_range(text: str) -> dict:
    parts = text.split("\n")
    return {"start": {"line": 0, "character": 0},
            "end": {"line": len(parts) - 1,
                    "character": _utf16_len(parts[-1])}}


def _apply_change(text: str, change: dict) -> str:
    """Apply one sync change; malformed changes leave `text` unchanged.

    The server advertises Full sync, so a change without ``range``
    replaces the whole document.  A change whose ``text`` is not a
    string, whose ``range``/positions are not objects, whose range
    is out of bounds, or whose start is after its end is ignored
    rather than corrupting (or wiping) the stored document.
    """
    if not isinstance(text, str) or not isinstance(change, dict):
        return text
    new = change.get("text")
    if not isinstance(new, str):
        return text
    rng = change.get("range")
    if rng is None:
        return new
    if not isinstance(rng, dict) \
            or not isinstance(rng.get("start"), dict) \
            or not isinstance(rng.get("end"), dict):
        return text
    lines = text.split("\n")
    a = _position_to_cp(lines, rng["start"])
    b = _position_to_cp(lines, rng["end"])
    if a is None or b is None:
        return text

    def offset(line_no: int, cp: int) -> int:
        return sum(len(lines[k]) + 1 for k in range(line_no)) + cp

    oa, ob = offset(*a), offset(*b)
    if oa > ob:
        return text
    return text[:oa] + new + text[ob:]


def _read_file_uri(uri: str) -> str | None:
    if not uri.startswith("file://"):
        return None
    try:
        path = Path(unquote(urlparse(uri).path))
        return path.read_text(encoding="utf-8") if path.is_file() else None
    except OSError:
        return None


# ----------------------------------------------------------------------
# server
# ----------------------------------------------------------------------

# Notification-only methods: receiving one with an `id` is a client
# protocol error (answered -32600 after the notification is applied).
_NOTIFICATION_METHODS = frozenset({
    "textDocument/didOpen", "textDocument/didChange",
    "textDocument/didClose", "textDocument/didSave",
})


class Server:
    def __init__(self, send):
        self.send = send
        self.docs: dict[str, dict] = {}
        self.initialized = False
        self.shutdown_received = False

    # -- plumbing -------------------------------------------------------
    def _reply(self, req_id, result) -> None:
        self.send({"jsonrpc": "2.0", "id": req_id, "result": result})

    def _reply_if_request(self, is_request: bool, req_id, result) -> None:
        # Notifications must never be answered (JSON-RPC); only the
        # request forms of hover/definition/completion/formatting,
        # initialize and shutdown get a response.
        if is_request:
            self._reply(req_id, result)

    def _reply_error(self, req_id, code: int, message: str) -> None:
        self.send({"jsonrpc": "2.0", "id": req_id,
                   "error": {"code": code, "message": message}})

    def _publish(self, uri: str) -> None:
        doc = self.docs.get(uri)
        text = doc.get("text") if doc else None
        diags = compute_diagnostics(text) if isinstance(text, str) else []
        self.send({"jsonrpc": "2.0",
                   "method": "textDocument/publishDiagnostics",
                   "params": {"uri": uri, "diagnostics": diags}})

    @staticmethod
    def _text_document(params) -> dict | None:
        td = params.get("textDocument") if isinstance(params, dict) \
            else None
        return td if isinstance(td, dict) else None

    def _doc_for(self, params: dict) -> tuple[str, str] | None:
        td = self._text_document(params)
        if td is None:
            return None
        uri = td.get("uri")
        if not isinstance(uri, str):
            return None
        doc = self.docs.get(uri)
        if doc is not None and isinstance(doc.get("text"), str):
            return uri, doc["text"]
        text = _read_file_uri(uri)
        return (uri, text) if text is not None else None

    # -- dispatch --------------------------------------------------------
    def handle(self, msg) -> bool:
        """Handle one message; return True when the loop should exit.

        Malformed messages never raise out of here: requests get a
        JSON-RPC error response, malformed notifications are logged
        and dropped, and document state is only ever mutated with
        validated (string-uri / string-text) payloads.
        """
        if not isinstance(msg, dict):
            self._reply_error(None, -32600,
                              "Invalid Request: message must be an object")
            return False
        method = msg.get("method")
        if method is None:
            # A well-formed client response (we never send requests,
            # so any response is unsolicited) is ignored; anything
            # else without a method is an invalid request.
            if "id" in msg and ("result" in msg or "error" in msg):
                return False
            self._reply_error(None, -32600,
                              "Invalid Request: missing method")
            return False
        if not isinstance(method, str):
            if "id" in msg:
                self._reply_error(msg.get("id"), -32600,
                                  "Invalid Request: method must be a string")
            else:
                log("ignoring message with non-string method:",
                    repr(method))
            return False
        req_id = msg.get("id")
        is_request = "id" in msg
        if method == "exit":
            # Checked before params/lifecycle validation: `exit`
            # must work even with junk params or before initialize.
            return True
        raw_params = msg.get("params")
        if raw_params is None:
            params = {}
        elif isinstance(raw_params, dict):
            params = raw_params
        else:
            if is_request:
                self._reply_error(req_id, -32602,
                                  "Invalid params: params must be an object")
            else:
                log("ignoring", method, "with non-object params:",
                    repr(raw_params))
            return False
        try:
            if self.shutdown_received and method != "shutdown":
                if is_request:
                    self._reply_error(
                        req_id, -32600,
                        "Invalid Request: server has shut down")
                return False
            if not self.initialized and method != "initialize":
                if is_request:
                    self._reply_error(
                        req_id, -32002,
                        "ServerNotInitialized: send initialize first")
                return False
            if method == "initialize":
                if is_request:
                    self.initialized = True
                self._reply_if_request(is_request, req_id, {
                    "capabilities": {
                        "textDocumentSync": 1,  # Full
                        "hoverProvider": True,
                        "definitionProvider": True,
                        "completionProvider": {
                            "triggerCharacters": ["."],
                            "resolveProvider": False,
                        },
                        "documentFormattingProvider": True,
                    },
                    "serverInfo": {"name": SERVER_NAME,
                                   "version": SERVER_VERSION},
                })
            elif method == "shutdown":
                self.shutdown_received = True
                self._reply_if_request(is_request, req_id, None)
            elif method == "textDocument/didOpen":
                td = self._text_document(params)
                uri = td.get("uri") if td else None
                text = td.get("text") if td else None
                if td is None or not isinstance(uri, str) or not uri \
                        or not isinstance(text, str):
                    log("ignoring malformed textDocument/didOpen params")
                else:
                    self.docs[uri] = {"text": text,
                                      "version": td.get("version")}
                    self._publish(uri)
            elif method == "textDocument/didChange":
                td = self._text_document(params)
                uri = td.get("uri") if td else None
                changes = params.get("contentChanges")
                if td is None or not isinstance(uri, str) or not uri \
                        or not isinstance(changes, list):
                    log("ignoring malformed textDocument/didChange params")
                else:
                    text = self.docs.get(uri, {}).get("text", "")
                    if not isinstance(text, str):
                        text = ""
                    for change in changes:
                        if isinstance(change, dict) \
                                and isinstance(change.get("text"), str):
                            text = _apply_change(text, change)
                        else:
                            log("skipping malformed contentChange:",
                                repr(change))
                    self.docs[uri] = {"text": text,
                                      "version": td.get("version")}
                    self._publish(uri)
            elif method == "textDocument/didClose":
                td = self._text_document(params)
                uri = td.get("uri") if td else None
                if isinstance(uri, str) and uri:
                    self.docs.pop(uri, None)
                    self._publish(uri)
                else:
                    log("ignoring malformed textDocument/didClose params")
            elif method == "textDocument/didSave":
                td = self._text_document(params)
                uri = td.get("uri") if td else None
                if not isinstance(uri, str) or not uri:
                    log("ignoring malformed textDocument/didSave params")
                elif "text" in params:
                    text = params.get("text")
                    if isinstance(text, str):
                        self.docs[uri] = {"text": text, "version": None}
                        self._publish(uri)
                    else:
                        log("ignoring textDocument/didSave with "
                            "non-string text")
            elif method == "textDocument/hover":
                got = self._doc_for(params)
                self._reply_if_request(is_request, req_id,
                                       hover_result(got[1], params.get("position") or {})
                                       if got else None)
            elif method == "textDocument/definition":
                got = self._doc_for(params)
                self._reply_if_request(is_request, req_id,
                                       definition_result(
                                           got[0], got[1],
                                           params.get("position") or {})
                                       if got else None)
            elif method == "textDocument/completion":
                got = self._doc_for(params)
                self._reply_if_request(is_request, req_id,
                                       completion_result(
                                           got[1],
                                           params.get("position") or {})
                                       if got else
                                       {"isIncomplete": False, "items": []})
            elif method == "textDocument/formatting":
                got = self._doc_for(params)
                if got is None:
                    self._reply_if_request(is_request, req_id, None)
                else:
                    formatted = format_text(got[1])
                    self._reply_if_request(
                        is_request, req_id,
                        [] if formatted == got[1] else [{
                            "range": _whole_range(got[1]),
                            "newText": formatted}])
            elif method.startswith(("$/", "workspace/")) or \
                    method in ("initialized",):
                # Known no-op *notifications* ($/cancelRequest,
                # initialized, ...); as requests they must still
                # be answered or the client hangs waiting.
                if is_request:
                    self._reply_error(req_id, -32601,
                                      f"Method not found: {method}")
            elif is_request:
                self._reply_error(req_id, -32601,
                                  f"Method not found: {method}")
            # unknown notifications are ignored
            if is_request and method in _NOTIFICATION_METHODS:
                self._reply_error(
                    req_id, -32600,
                    f"Invalid Request: {method} is a notification, "
                    "not a request")
        except Exception as exc:  # never die on one bad message
            log("error handling", method, ":", repr(exc))
            if is_request:
                self._reply_error(req_id, -32603, f"Internal error: {exc}")
        return False


def _read_message(stream) -> dict | None:
    headers: dict[str, str] = {}
    while True:
        line = stream.readline()
        if not line:
            return None
        if line in (b"\r\n", b"\n"):
            break
        name, _, value = line.decode("ascii", "replace").partition(":")
        headers[name.strip().lower()] = value.strip()
    try:
        length = int(headers.get("content-length", ""))
    except ValueError:
        log("bad Content-Length:", headers)
        return None
    body = b""
    while len(body) < length:
        chunk = stream.read(length - len(body))
        if not chunk:
            return None
        body += chunk
    try:
        return json.loads(body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        log("bad JSON message:", repr(exc))
        return {}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="nova-lsp",
        description="Minimal Nova LSP server over stdio "
                    "(Content-Length framed JSON-RPC).")
    ap.add_argument("--stdio", action="store_true",
                    help="use stdio transport (the only mode; accepted "
                         "for client compatibility)")
    ap.parse_args(argv)

    stdin, stdout = sys.stdin.buffer, sys.stdout.buffer

    def send(payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False,
                          separators=(",", ":")).encode("utf-8")
        stdout.write(b"Content-Length: %d\r\n\r\n" % len(body) + body)
        stdout.flush()

    server = Server(send)
    while True:
        msg = _read_message(stdin)
        if msg is None:
            return 0  # transport closed
        batch = msg if isinstance(msg, list) else [msg]
        should_exit = False
        for one in batch:
            if server.handle(one):
                should_exit = True
        if should_exit:
            return 0 if server.shutdown_received else 1


if __name__ == "__main__":
    raise SystemExit(main())

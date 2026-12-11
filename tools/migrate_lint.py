#!/usr/bin/env python3
"""Nova migration linter: flag banned pre-Model-B constructs in .nova files.

Scans Nova sources for constructs that the canonical grammar
(``spec/GRAMMAR.md``) rejects and the diagnostics registry
(``spec/DIAGNOSTICS.md``) renames, and emits one diagnostic per hit
with a concrete fix.  Canonical ``NOVA-*`` codes are primary; the
legacy migration aliases ``E2001``-``E2003`` are carried alongside
(``legacy_code``/``alias``) and printed in text output, e.g.
``error[E2001/NOVA-PARSE006]``.

=======================  ======================  ==========
Banned construct         Canonical code          Legacy
=======================  ======================  ==========
``async fn`` / blocks    ``NOVA-PARSE006``       ``E2001``
prefix/postfix ``await`` ``NOVA-PARSE007``       ``E2002``
``Task[...]``/``Future`` ``NOVA-PARSE008``       ``E2003``
``spawn <call>``         ``NOVA-PARSE020``       --
``try``/``catch``/``throw``/``raise`` ``NOVA-PARSE017`` --
``null`` literal         ``NOVA-FT001`` (*)
``effects{...}``         ``NOVA-PARSE018``       --
coarse atom in ``!{...}`` ``NOVA-EFFECT001``     --
suffix literals (``255u8``) ``NOVA-LEX004``      --
``pub(crate)``           ``NOVA-PARSE010``       --
=======================  ======================  ==========

(*) ``NOVA-FT001`` is the flow-family code for "absence not via
``Option<T>``: ``null``/``nil`` literal" (``spec/flow.md``); the
DLOG registry has no dedicated null-literal row.

Detection is lexical, not a parse: comments and string/char/byte
literals are masked (length- and newline-preserving) before matching
so banned words inside them never fire, while expressions inside
string interpolation holes ``"{expr}"`` are still scanned.  A leading
BOM is stripped (consumes no column, per DIAGNOSTICS section 1).
Columns are 1-based Unicode scalar columns; end columns exclusive.

Deliberate heuristics (documented false-positive guards): ``try`` /
``catch`` only fire in construct position (``try {``, ``catch (...) {``)
and ``throw``/``raise`` only when an operand follows (never an
adjacent-paren call ``throw(...)``/``raise(...)``), so these words
remain usable as ordinary identifiers elsewhere; coarse effect atoms
(``io``/``fs``/``net``/``clock``/``env``/``async``/``spawn``) only fire
in atom position inside a ``!{...}`` effect set, never as ordinary
identifiers; ``await``
only fires as a prefix with an operand (or as postfix ``.await``);
``spawn`` only fires when not followed by ``{``; ``null`` does not
fire as a declaration/field name; ``Task``/``Future`` fire only in
generic type spelling ``Task[...]`` / ``Task<...>``.

Usage:
    python3 tools/migrate_lint.py                # scan whole repo
    python3 tools/migrate_lint.py path/to/file.nova examples/
    python3 tools/migrate_lint.py --json src/    # JSON diagnostics
    python3 tools/migrate_lint.py --self-test    # snippet tests

Positional paths may be files or directories (searched recursively
for ``*.nova``); ``-`` lints stdin.  With no paths, the repo root
(parent of ``tools/``, or ``--root``) is scanned.

Exit status: 0 = clean, 1 = diagnostics found, 2 = usage/IO error.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import unittest
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

__all__ = [
    "Diagnostic",
    "lint_source",
    "lint_text",
    "lint_snippet",
    "lint_file",
    "scan_paths",
    "mask_comments_and_literals",
    "main",
]

# ---------------------------------------------------------------------------
# Rule metadata: construct id -> (canonical code, legacy alias)
# ---------------------------------------------------------------------------

RULE_META: dict[str, tuple[str, str | None]] = {
    "async-fn": ("NOVA-PARSE006", "E2001"),
    "async-block": ("NOVA-PARSE006", "E2001"),
    "await": ("NOVA-PARSE007", "E2002"),
    "await-postfix": ("NOVA-PARSE007", "E2002"),
    "task-type": ("NOVA-PARSE008", "E2003"),
    "spawn-call": ("NOVA-PARSE020", None),
    "try": ("NOVA-PARSE017", None),
    "catch": ("NOVA-PARSE017", None),
    "throw": ("NOVA-PARSE017", None),
    "raise": ("NOVA-PARSE017", None),
    "null-literal": ("NOVA-FT001", None),
    "effects-spelling": ("NOVA-PARSE018", None),
    "coarse-effect-atom": ("NOVA-EFFECT001", None),
    "literal-suffix": ("NOVA-LEX004", None),
    "pub-tiered": ("NOVA-PARSE010", None),
}

_DECL_WORDS = {
    "let", "fn", "mut", "struct", "enum", "trait", "type", "const", "mod",
}

_CHAR_RE = re.compile(r"'(?:\\.|[^'\\\n])'")

_SUFFIX_RE = re.compile(
    r"""
    (?<![\w.])
    (?P<num>
        0[xX][0-9a-fA-F_]+
      | 0[oO][0-7_]+
      | 0[bB][01_]+
      | \d[\d_]*(?:\.(?!\.)\d[\d_]*)?(?:[eE][+-]?\d[\d_]*)?
    )
    (?P<suffix>[a-zA-Z_][\w]*)?
    (?![\w])
    """,
    re.VERBOSE,
)
# NOTE: `suffix` is optional on purpose.  With a required suffix the
# engine backtracks a legal literal (0xDEAD -> num 0xDEA + suffix D,
# 1e5 -> num 1 + suffix e5, 1_000 -> num 1 + suffix _000).  Optional
# suffix + greedy numeric token = maximal munch: legal literals match
# with suffix=None and are skipped by the finder below.

_ASYNC_RE = re.compile(
    r"(?<![\w.])async(?:\s+fn\b|\s+move(?=\s*(?:\{|\|))|\s*(?:\{|\|))"
)
_AWAIT_RE = re.compile(r"(?<![\w.])await\b")
_AWAIT_POSTFIX_RE = re.compile(r"\.await\b")
_TASK_RE = re.compile(r"(?<![\w.])(Task|Future)\b")
_SPAWN_RE = re.compile(r"(?<![\w.])spawn\b")
_TRY_RE = re.compile(r"(?<![\w.])try\s*\{")
_CATCH_RE = re.compile(r'(?<![\w.])catch\b\s*(?:\([^)]*\)\s*)?\{')
_THROW_RE = re.compile(r"(?<![\w.])throw\b")
_RAISE_RE = re.compile(r"(?<![\w.])raise\b")

# Coarse (pre-granular) effect-atom spellings (GRAMMAR §9, DIAGNOSTICS
# NOVA-EFFECT001): banned in atom position inside ``!{...}`` only; the
# same words are ordinary identifiers elsewhere.  Values are the
# granular replacement suggested in the fix text.
_COARSE_ATOM_FIX: dict[str, str] = {
    "io": "`IoRead`/`IoWrite`",
    "fs": "`FsRead`/`FsWrite`/`FsCreate`/`FsDelete`/`FsMetadata`",
    "net": "`NetConnect`/`NetListen`/`NetSend`/`NetRecv`",
    "clock": "`ClockRead`",
    "env": "`EnvRead`/`EnvWrite`",
    "async": "`Suspend`",
    "spawn": "`ThreadSpawn`",
}
_NULL_RE = re.compile(r"(?<![\w.])null\b")
_EFFECTS_RE = re.compile(r"(?<![\w.])effects\s*[\{\[]")
_PUB_RE = re.compile(r"(?<![\w.])pub\s*\(\s*[A-Za-z_][^)]*\)")


# ---------------------------------------------------------------------------
# Diagnostic
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Diagnostic:
    code: str
    legacy_code: str | None
    construct: str
    path: str
    line: int
    column: int
    end_line: int
    end_column: int
    message: str
    fix: str
    severity: str = "error"

    @property
    def alias(self) -> str | None:
        return self.legacy_code

    @property
    def help(self) -> str:
        return self.fix

    @property
    def span(self) -> dict:
        return {
            "start_line": self.line,
            "start_col": self.column,
            "end_line": self.end_line,
            "end_col": self.end_column,
        }

    def to_dict(self) -> dict:
        return {
            "code": self.code,
            "legacy_code": self.legacy_code,
            "alias": self.legacy_code,
            "severity": self.severity,
            "path": self.path,
            "line": self.line,
            "column": self.column,
            "end_line": self.end_line,
            "end_column": self.end_column,
            "span": self.span,
            "construct": self.construct,
            "message": self.message,
            "help": self.fix,
            "fix": self.fix,
        }

    def format_text(self) -> str:
        tag = self.legacy_code or self.code
        if self.legacy_code:
            tag = f"{self.legacy_code}/{self.code}"
        else:
            tag = self.code
        return (
            f"{self.path}:{self.line}:{self.column}: "
            f"error[{tag}]: {self.message} | help: {self.fix}"
        )


# ---------------------------------------------------------------------------
# Masking comments and literals (offsets and newlines preserved)
# ---------------------------------------------------------------------------

def mask_comments_and_literals(text: str) -> str:
    """Blank out comments and string/char/byte literals in-place.

    Every masked character becomes a space except newlines, so all
    offsets and line/column positions in the result match the input.
    Expressions inside ``"{...}"`` interpolation holes stay visible.
    """
    out = list(text)
    n = len(text)

    def blank(a: int, b: int) -> None:
        for k in range(a, min(b, n)):
            if out[k] not in "\n\r":
                out[k] = " "

    # Stack frames: ["string", is_byte] or ["hole", brace_depth].
    stack: list[list] = []
    i = 0
    while i < n:
        top = stack[-1] if stack else None
        if top is not None and top[0] == "string":
            c = text[i]
            if c == "\\":
                blank(i, i + 2)
                i += 2
                continue
            if c == '"':
                blank(i, i + 1)
                stack.pop()
                i += 1
                continue
            if c == "\n":  # unterminated string: recover at the newline
                stack.pop()
                continue
            if c == "{" and not top[1]:
                if i + 1 < n and text[i + 1] == "{":
                    blank(i, i + 2)
                    i += 2
                    continue
                blank(i, i + 1)
                stack.append(["hole", 1])
                i += 1
                continue
            blank(i, i + 1)
            i += 1
            continue

        # Code mode (top level, or inside an interpolation hole).
        c = text[i]
        if text.startswith("//", i):
            j = text.find("\n", i)
            blank(i, n if j == -1 else j)
            i = n if j == -1 else j
            continue
        if text.startswith("/*", i):
            j = text.find("*/", i + 2)
            end = n if j == -1 else j + 2
            blank(i, end)
            i = end
            continue
        if (
            c == "b"
            and i + 1 < n
            and text[i + 1] == '"'
            and (i == 0 or not (text[i - 1].isalnum() or text[i - 1] == "_"))
        ):
            blank(i, i + 2)
            stack.append(["string", True])
            i += 2
            continue
        if c == '"':
            blank(i, i + 1)
            stack.append(["string", False])
            i += 1
            continue
        if c == "'":
            m = _CHAR_RE.match(text, i)
            if m:
                blank(i, m.end())
                i = m.end()
                continue
            i += 1
            continue
        if top is not None and top[0] == "hole":
            if c == "{":
                top[1] += 1
            elif c == "}":
                top[1] -= 1
                if top[1] == 0:
                    blank(i, i + 1)
                    stack.pop()
            i += 1
            continue
        i += 1
    return "".join(out)


# ---------------------------------------------------------------------------
# Position helpers
# ---------------------------------------------------------------------------

def _line_col(text: str, offset: int) -> tuple[int, int]:
    line = text.count("\n", 0, offset) + 1
    line_start = text.rfind("\n", 0, offset) + 1
    return line, offset - line_start + 1


def _skip_ws(text: str, i: int) -> int:
    while i < len(text) and text[i].isspace():
        i += 1
    return i


def _next_significant(text: str, i: int) -> int:
    """Skip whitespace and comments in the *original* text."""
    n = len(text)
    while i < n:
        if text[i].isspace():
            i += 1
        elif text.startswith("//", i):
            j = text.find("\n", i)
            i = n if j == -1 else j
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            i = n if j == -1 else j + 2
        else:
            break
    return i


def _prev_nonws_char(text: str, i: int) -> str:
    i -= 1
    while i >= 0 and text[i].isspace():
        i -= 1
    return text[i] if i >= 0 else ""


def _word_before(text: str, i: int) -> str:
    m = re.search(r"([A-Za-z_][\w]*)\s*$", text[:i])
    return m.group(1) if m else ""


def _is_operand_start(ch: str) -> bool:
    return bool(ch) and (ch.isalnum() or ch == "_" or ch in "([{\"'&*!-")


def _snippet(text: str, a: int, b: int, limit: int = 48) -> str:
    s = " ".join(text[a:b].split())
    return s if len(s) <= limit else s[: limit - 3] + "..."


# ---------------------------------------------------------------------------
# Core lint
# ---------------------------------------------------------------------------

def lint_source(text: str, path: str = "<snippet>") -> list[Diagnostic]:
    """Lint one Nova source string; return sorted, deduplicated hits."""
    if text.startswith("\ufeff"):
        text = text[1:]
    masked = mask_comments_and_literals(text)
    hits: list[Diagnostic] = []

    def add(start: int, end: int, construct: str, message: str, fix: str) -> None:
        code, legacy = RULE_META[construct]
        line, col = _line_col(masked, start)
        end_line, end_col = _line_col(masked, end)
        hits.append(
            Diagnostic(
                code=code,
                legacy_code=legacy,
                construct=construct,
                path=path,
                line=line,
                column=col,
                end_line=end_line,
                end_column=end_col,
                message=message,
                fix=fix,
            )
        )

    # -- async fn / async block (E2001) ------------------------------------
    for m in _ASYNC_RE.finditer(masked):
        word = _snippet(text, m.start(), m.end())
        construct = "async-fn" if "fn" in word.split() else "async-block"
        add(
            m.start(),
            m.end(),
            construct,
            f"`{word}` is banned: Nova has no async functions or blocks "
            f"(Model B); use a plain fn plus spawn/join",
            "drop `async`, make it a plain `fn`, run the work in "
            "`spawn { ... }` inside `scope {}` (returns `Handle<T>`), "
            "consume with `handle.join()`, and charge `Suspend` in `!{...}`",
        )

    # -- await prefix / postfix (E2002) -------------------------------------
    for m in _AWAIT_RE.finditer(masked):
        if _word_before(masked, m.start()) in _DECL_WORDS:
            continue
        if _prev_nonws_char(masked, m.start()) == ".":
            continue
        nxt = _next_significant(text, m.end())
        if nxt >= len(text) or not _is_operand_start(text[nxt]):
            continue  # bare identifier use, assignment target, label, ...
        add(
            m.start(),
            m.end(),
            "await",
            "`await` prefix is banned: Nova uses structured `spawn`/`join`, "
            "not async/await (Model B)",
            "replace `await t` with `t.join()` and add `Suspend` (and "
            "`sync`) to the enclosing fn's `!{...}` effect set",
        )
    for m in _AWAIT_POSTFIX_RE.finditer(masked):
        add(
            m.start(),
            m.end(),
            "await-postfix",
            "postfix `.await` is banned: Nova uses structured `spawn`/`join`, "
            "not async/await (Model B)",
            "replace `t.await` with `t.join()` and add `Suspend` (and "
            "`sync`) to the enclosing fn's `!{...}` effect set",
        )

    # -- Task[...] / Task<...> / Future (E2003; bracket or angle form) -----
    for m in _TASK_RE.finditer(masked):
        j = _skip_ws(masked, m.end())
        if j >= len(masked) or masked[j] not in "[<":
            continue
        opener = masked[j]
        closer = "]" if opener == "[" else ">"
        depth = 0
        k = j
        end = len(masked)
        while k < len(masked):
            if masked[k] == opener:
                depth += 1
            elif masked[k] == closer:
                depth -= 1
                if depth == 0:
                    end = k + 1
                    break
            k += 1
        word = _snippet(text, m.start(), end)
        add(
            m.start(),
            end,
            "task-type",
            f"`{word}` is banned: there is no builtin Task/Future type "
            f"(Model B)",
            "use `Handle<T>` (angle brackets) for the scope-bound result "
            "of `spawn { ... }`, consumed with `handle.join()`",
        )

    # -- spawn <call> (PARSE020): spawn must be followed by `{` -------------
    for m in _SPAWN_RE.finditer(masked):
        j = _skip_ws(masked, m.end())
        if j >= len(masked) or masked[j] == "{":
            continue
        # Effect-atom position (`!{spawn}`) is not a spawn construct.
        if _prev_nonws_char(masked, m.start()) in "{," and masked[j] in "},":
            continue
        nxt = masked[j]
        if nxt == "(":
            fix = (
                "rewrite `spawn foo()` as `let h = spawn { foo() };` "
                "inside `scope {}` and consume the result with `h.join()`"
            )
        else:
            fix = (
                "wrap the work in braces: `let h = spawn { foo() };` "
                "inside `scope {}`, then consume with `h.join()`"
            )
        add(
            m.start(),
            m.end(),
            "spawn-call",
            "`spawn` must be written `spawn { block }` (braces only, "
            "inside `scope {}`); call-parenthesis and detached-task "
            "spellings are banned",
            fix,
        )

    # -- try / catch / throw (PARSE017) -------------------------------------
    for m in _TRY_RE.finditer(masked):
        if _word_before(masked, m.start()) in _DECL_WORDS:
            continue
        add(
            m.start(),
            m.end(),
            "try",
            "`try { ... }` is banned: Nova has no exception constructs; "
            "errors are `Result<T,E>` values",
            "return `Result<T,E>` from the enclosing fn, return "
            "`Err(e)` / `fail e;` on failure, and propagate with postfix `?`",
        )
    for m in _CATCH_RE.finditer(masked):
        if _word_before(masked, m.start()) in _DECL_WORDS:
            continue
        add(
            m.start(),
            m.end(),
            "catch",
            "`catch` is banned: Nova has no exception constructs; "
            "errors are `Result<T,E>` values",
            "handle `Err(e)` with `match` on the `Result`, or propagate "
            "it with postfix `?` to the enclosing `Result`-returning fn",
        )
    for m in _THROW_RE.finditer(masked):
        if _word_before(masked, m.start()) in _DECL_WORDS:
            continue
        if m.end() < len(text) and text[m.end()] == "(":
            continue  # adjacent-paren call of an identifier named throw
        nxt = _next_significant(text, m.end())
        if nxt >= len(text) or not _is_operand_start(text[nxt]):
            continue  # identifier use (`let throw`, `throw =`, label, ...)
        add(
            m.start(),
            m.end(),
            "throw",
            "`throw` is banned: Nova has no exception constructs; "
            "errors are `Result<T,E>` values",
            "return `Err(e)` (or `fail e;`) from a `Result`-returning fn "
            "instead of throwing; propagate with postfix `?`",
        )
    for m in _RAISE_RE.finditer(masked):
        if _word_before(masked, m.start()) in _DECL_WORDS:
            continue
        if m.end() < len(text) and text[m.end()] == "(":
            continue  # adjacent-paren call of an identifier named raise
        nxt = _next_significant(text, m.end())
        if nxt >= len(text) or not _is_operand_start(text[nxt]):
            continue  # identifier use (`let raise`, `raise =`, label, ...)
        add(
            m.start(),
            m.end(),
            "raise",
            "`raise` is banned: Nova has no exception constructs; "
            "errors are `Result<T,E>` values",
            "return `Err(e)` (or `fail e;`) from a `Result`-returning fn "
            "instead of raising; propagate with postfix `?`",
        )

    # -- null literal (FT001) ------------------------------------------------
    for m in _NULL_RE.finditer(masked):
        if _word_before(masked, m.start()) in _DECL_WORDS:
            continue
        if _prev_nonws_char(masked, m.start()) == ".":
            continue  # field/method name, not a literal
        nxt = _next_significant(text, m.end())
        if nxt < len(text) and text[nxt] == ":":
            continue  # field/parameter name
        add(
            m.start(),
            m.end(),
            "null-literal",
            "`null` literal is banned: absence is represented by "
            "`Option<T>`, never by a null value",
            "annotate the type as `Option<T>` and use `.None` for the "
            "absent case (match `.Some(v)` / `.None` at use sites)",
        )

    # -- effects{...} spelling (PARSE018) ------------------------------------
    for m in _EFFECTS_RE.finditer(masked):
        word = _snippet(text, m.start(), m.end())
        add(
            m.start(),
            m.end(),
            "effects-spelling",
            f"`{word}` is a banned effect spelling: effects are a "
            f"trailing bang-brace set only",
            "write the trailing effect set after the return type: "
            "`fn f() -> T !{Suspend} { ... }` (no `effects` keyword)",
        )

    # -- suffix literals, e.g. 255u8 (LEX004) --------------------------------
    for m in _SUFFIX_RE.finditer(masked):
        suffix = m.group("suffix")
        if suffix is None:
            continue  # legal literal, maximal numeric token consumed it
        literal = text[m.start() : m.end()]
        num = m.group("num")
        if suffix.lower() in {
            "u8", "u16", "u32", "u64", "u128",
            "i8", "i16", "i32", "i64", "i128",
            "f16", "f32", "f64", "usize", "isize",
        }:
            fix = (
                f"drop the `{suffix}` suffix: ascribe the type "
                f"(`let x: {suffix} = {num};`) or use the conversion "
                f"call `{suffix}({num})`"
            )
        else:
            fix = (
                f"drop the `{suffix}` suffix from `{literal}`: ascribe "
                f"the target type (`let x: T = {num};`) or use a "
                f"conversion call (`T({num})`)"
            )
        add(
            m.start(),
            m.end(),
            "literal-suffix",
            f"literal `{literal}` has a banned suffix `{suffix}`: "
            f"Nova numeric literals take no type suffix",
            fix,
        )

    # -- pub(crate) and other tiered visibility (PARSE010) -------------------
    for m in _PUB_RE.finditer(masked):
        word = _snippet(text, m.start(), m.end())
        add(
            m.start(),
            m.end(),
            "pub-tiered",
            f"`{word}` is banned: visibility is module-boundary `pub` "
            f"only, with no tiered spellings",
            "drop the parenthesised tier: use plain `pub` for exported "
            "items, or no visibility for module-internal items",
        )

    # Dedup exact repeats, then sort by (line, column, code).
    seen: set[tuple] = set()
    unique: list[Diagnostic] = []
    for d in hits:
        key = (d.code, d.path, d.line, d.column, d.end_line, d.end_column)
        if key not in seen:
            seen.add(key)
            unique.append(d)
    unique.sort(key=lambda d: (d.line, d.column, d.code))
    return unique


lint_text = lint_source
lint_snippet = lint_source


def lint_file(path: Path, display: str | None = None) -> list[Diagnostic]:
    """Lint one .nova file (UTF-8; BOM tolerated)."""
    text = Path(path).read_bytes().decode("utf-8-sig")
    return lint_source(text, path=display or Path(path).as_posix())


# ---------------------------------------------------------------------------
# Tree scanning / CLI
# ---------------------------------------------------------------------------

def _default_root() -> Path:
    here = Path(__file__).resolve().parent.parent
    if (here / "conformance").is_dir() or (here / "spec").is_dir():
        return here
    cwd = Path.cwd().resolve()
    if (cwd / "conformance").is_dir() or (cwd / "spec").is_dir():
        return cwd
    return here


def _display_path(p: Path, root: Path) -> str:
    try:
        return p.resolve().relative_to(root.resolve()).as_posix()
    except (ValueError, OSError):
        return p.as_posix()


def scan_paths(
    inputs: list[Path], root: Path
) -> tuple[list[Diagnostic], int, list[str]]:
    """Scan files/dirs (`-` = stdin). Returns (diagnostics, files, errors)."""
    diagnostics: list[Diagnostic] = []
    errors: list[str] = []
    files_scanned = 0
    for inp in inputs:
        if str(inp) == "-":
            files_scanned += 1
            diagnostics.extend(lint_source(sys.stdin.read(), path="<stdin>"))
            continue
        if inp.is_dir():
            targets = sorted(
                (p for p in inp.rglob("*.nova") if p.is_file()),
                key=lambda p: p.as_posix(),
            )
        elif inp.is_file():
            targets = [inp]
        else:
            errors.append(f"{inp}: no such file or directory")
            continue
        for target in targets:
            files_scanned += 1
            display = _display_path(target, root)
            try:
                diagnostics.extend(lint_file(target, display=display))
            except (OSError, UnicodeDecodeError) as exc:
                errors.append(f"{display}: {exc}")
    diagnostics.sort(key=lambda d: (d.path, d.line, d.column, d.code))
    return diagnostics, files_scanned, errors


def _print_summary(diagnostics: list[Diagnostic], files_scanned: int) -> None:
    files_hit = len({d.path for d in diagnostics})
    by_code = Counter(d.code for d in diagnostics)
    by_construct = Counter(d.construct for d in diagnostics)
    print(
        f"# scanned {files_scanned} .nova file(s): "
        f"{len(diagnostics)} diagnostic(s) in {files_hit} file(s)"
    )
    if by_code:
        print("# by-code " + " ".join(
            f"{k}={by_code[k]}" for k in sorted(by_code)))
    if by_construct:
        print("# by-construct " + " ".join(
            f"{k}={by_construct[k]}" for k in sorted(by_construct)))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Scan .nova files for banned migration constructs "
                    "(async fn, await, Task[...], spawn <call>, "
                    "try/catch/throw, null, effects{, suffix literals, "
                    "pub(crate)) and emit E2001-style diagnostics with fixes."
    )
    parser.add_argument(
        "paths", nargs="*", type=Path,
        help=".nova files or directories (default: repo root); '-' = stdin",
    )
    parser.add_argument(
        "--root", type=Path, default=None,
        help="repo root for the default scan and relative display paths",
    )
    parser.add_argument(
        "--json", action="store_true", dest="json",
        help="emit diagnostics as a JSON array",
    )
    parser.add_argument(
        "--format", choices=("text", "json"), default=None,
        help="output format (default: text, or json with --json)",
    )
    parser.add_argument(
        "--self-test", action="store_true",
        help="run the embedded snippet tests and exit",
    )
    args = parser.parse_args(argv)

    if args.self_test:
        return _run_self_tests()

    root = (args.root.resolve() if args.root else _default_root())
    inputs: list[Path] = list(args.paths) if args.paths else [root]
    diagnostics, files_scanned, errors = scan_paths(inputs, root)

    for err in errors:
        print(f"error: {err}", file=sys.stderr)

    as_json = args.json or args.format == "json"
    if as_json:
        sys.stdout.write(
            json.dumps([d.to_dict() for d in diagnostics], indent=2) + "\n"
        )
    else:
        for d in diagnostics:
            print(d.format_text())
        _print_summary(diagnostics, files_scanned)

    if errors:
        return 2
    return 1 if diagnostics else 0


# ---------------------------------------------------------------------------
# Embedded snippet tests (`--self-test`, also importable as a TestCase)
# ---------------------------------------------------------------------------

class MigrateLintSnippetTests(unittest.TestCase):
    """One positive and clean-negative coverage per banned construct."""

    def codes(self, text: str) -> list[tuple[str, str | None, str]]:
        return [
            (d.construct, d.legacy_code, d.code)
            for d in lint_source(text)
        ]

    def test_async_fn(self) -> None:
        hits = lint_source(
            "pub async fn fetch(x: i64) -> i64 !{} {\n    x\n}\n"
        )
        self.assertEqual([d.construct for d in hits], ["async-fn"])
        self.assertEqual(hits[0].code, "NOVA-PARSE006")
        self.assertEqual(hits[0].legacy_code, "E2001")
        self.assertEqual((hits[0].line, hits[0].column), (1, 5))
        self.assertIn("join()", hits[0].fix)

    def test_async_block(self) -> None:
        hits = lint_source("fn f() -> i64 !{} {\n    async { 1 }\n}\n")
        self.assertEqual([d.code for d in hits], ["NOVA-PARSE006"])

    def test_await_prefix(self) -> None:
        hits = lint_source("fn f(t: Handle<i64>) -> i64 !{} {\n    await t\n}\n")
        self.assertEqual([d.construct for d in hits], ["await"])
        self.assertEqual(hits[0].legacy_code, "E2002")
        self.assertEqual(hits[0].code, "NOVA-PARSE007")
        self.assertIn("t.join()", hits[0].fix)

    def test_await_postfix(self) -> None:
        hits = lint_source("fn f(t: Handle<i64>) -> i64 !{} {\n    t.await\n}\n")
        self.assertEqual([d.construct for d in hits], ["await-postfix"])

    def test_task_bracket_and_angle(self) -> None:
        for src in (
            "fn f() -> Task[i64] !{} {\n    1\n}\n",
            "fn f() -> Task<i64> !{} {\n    1\n}\n",
            "let t: Future[i64] = g();\n",
        ):
            hits = lint_source(src)
            self.assertEqual([d.code for d in hits], ["NOVA-PARSE008"], src)
            self.assertEqual(hits[0].legacy_code, "E2003")
            self.assertIn("Handle<T>", hits[0].fix)

    def test_spawn_call(self) -> None:
        hits = lint_source(
            "fn f() -> i64 !{} {\n"
            "    scope {\n"
            "        let h = spawn work(4);\n"
            "        h.join()\n"
            "    }\n"
            "}\n"
        )
        self.assertEqual([d.construct for d in hits], ["spawn-call"])
        self.assertEqual(hits[0].code, "NOVA-PARSE020")
        self.assertIn("spawn { foo() }", hits[0].fix)

    def test_spawn_call_parens(self) -> None:
        hits = lint_source("let h = spawn(work());\n")
        self.assertEqual([d.construct for d in hits], ["spawn-call"])

    def test_try_catch_throw(self) -> None:
        hits = lint_source(
            "fn f() -> Result<i64, str> !{} {\n"
            "    try { risky(); } catch (e) { throw e; }\n"
            "}\n"
        )
        self.assertEqual(
            [d.construct for d in hits], ["try", "catch", "throw"]
        )
        self.assertTrue(all(d.code == "NOVA-PARSE017" for d in hits))
        self.assertTrue(all("Result" in d.fix for d in hits))

    def test_null_literal(self) -> None:
        hits = lint_source("let x: Option<i64> = null;\n")
        self.assertEqual([d.construct for d in hits], ["null-literal"])
        self.assertEqual(hits[0].code, "NOVA-FT001")
        self.assertIn(".None", hits[0].fix)

    def test_effects_spelling(self) -> None:
        hits = lint_source(
            "fn f() -> i64 effects{Suspend} {\n    1\n}\n"
        )
        self.assertEqual([d.construct for d in hits], ["effects-spelling"])
        self.assertEqual(hits[0].code, "NOVA-PARSE018")
        self.assertIn("!{Suspend}", hits[0].fix)

    def test_suffix_literals(self) -> None:
        hits = lint_source(
            "let a = 255u8;\nlet b = 1_000i64;\nlet c = 0xFFu16;\n"
            "let d = 1.5f32;\n"
        )
        self.assertEqual(
            [d.construct for d in hits], ["literal-suffix"] * 4
        )
        self.assertTrue(all(d.code == "NOVA-LEX004" for d in hits))
        self.assertIn("255u8", hits[0].message)
        self.assertIn("u8(255)", hits[0].fix)

    def test_legal_number_spellings_do_not_fire(self) -> None:
        # Regression: suffix regex must maximal-munch legal literals
        # instead of backtracking (0xDEAD, 1e5, 1_000, 0b1010, ranges).
        src = (
            "let a = 0xDEAD;\nlet b = 1e5;\nlet c = 1..10;\n"
            "let d = 1_000;\nlet e = 0b1010;\nlet f = 2.5e-3;\n"
            "let g = 0o777;\nlet h = 42;\n"
        )
        self.assertEqual(lint_source(src), [])

    def test_pub_crate(self) -> None:
        hits = lint_source("pub(crate) fn f() -> i64 !{} {\n    1\n}\n")
        self.assertEqual([d.construct for d in hits], ["pub-tiered"])
        self.assertEqual(hits[0].code, "NOVA-PARSE010")
        self.assertIn("pub(crate)", hits[0].message)

    def test_clean_canonical_code(self) -> None:
        src = (
            "pub fn fetch_pair(ch: Chan<i64>) -> Result<i64, str> "
            "!{ThreadSpawn, Suspend, sync} {\n"
            "    scope {\n"
            "        let handle: Handle<i64> = spawn { Ok(1) };\n"
            "        let byte: u8 = 255;\n"
            "        let total = handle.join()?;\n"
            "        Ok(total + i64(byte))\n"
            "    }\n"
            "}\n"
        )
        self.assertEqual(lint_source(src), [])

    def test_no_false_positives_in_strings_or_comments(self) -> None:
        src = (
            '// async fn fake() { await t; } Task[i64] pub(crate)\n'
            'let s = "try catch throw null effects{{ 255u8 spawn(x)";\n'
            "/* await t; throw e; */\n"
            "let c = 'a';\n"
        )
        self.assertEqual(lint_source(src), [])

    def test_interpolation_hole_is_still_scanned(self) -> None:
        hits = lint_source('let s = "got {await t}";\n')
        self.assertEqual([d.construct for d in hits], ["await"])

    def test_legitimate_identifiers_do_not_fire(self) -> None:
        # try/catch/throw/null as plain identifiers are legal Nova;
        # whole-word forms above must not false-positive on these.
        src = (
            "let throw = 1;\n"
            "let null_value = throw + 1;\n"
            "fn catch(x: i64) -> i64 !{} {\n    x\n}\n"
            "let z = catch(2);\n"
            "let w = throw(3);\n"
        )
        self.assertEqual(lint_source(src), [])

    def test_positions_are_scalar_columns(self) -> None:
        hits = lint_source("fn f() -> i64 !{} {\n    let x = 255u8;\n}\n")
        self.assertEqual(len(hits), 1)
        self.assertEqual((hits[0].line, hits[0].column), (2, 13))
        self.assertEqual(hits[0].end_column, 18)


def _run_self_tests() -> int:
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(
        MigrateLintSnippetTests
    )
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())

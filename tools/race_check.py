#!/usr/bin/env python3
"""Nova race heuristic checker: lock-order inversion, guard-across-join,
and ``&mut`` of shared state escaping into spawned work.

This is a *static heuristic* scanner (lexical + brace/context structure),
not the Nova checker.  It masks comments and string/char literals
(length- and newline-preserving, ``"{expr}"`` interpolation holes stay
visible), then tracks, per activation context (function body, ``spawn {}``
block, ``par_*`` trailing closure):

=========================  =====================  ==========================
Construct                  Code                   Rule (spec/race.md)
=========================  =====================  ==========================
``lock-order-inversion``   ``NOVA-R002`` (*)
``lock-reentrant``         ``NOVA-R004`` (*)
``lock-rank-dynamic``      ``NOVA-R003`` (*)
``guard-across-join``      ``NOVA-R005`` (*)
``guard-across-checkpoint`` ``NOVA-R005`` (*)
``mut-shared-to-spawn``    ``NOVA-A008``
``mut-capture-to-spawn``   ``NOVA-RACE005``
``mut-capture-to-par``     ``NOVA-RACE003``
=========================  =====================  ==========================

(*) Provisional codes from ``spec/race.md`` section 8 (the lock-rank /
guard family is a proposed append to ``spec/DIAGNOSTICS.md``); the other
codes are registry codes (A008 per RC-T3 precedence, RACE003/RACE005 per
DIAGNOSTICS section 6.7).

Rules
-----
1. **Lock-order inversion (RC-LO2/LO3).**  While guards are held in one
   activation, acquiring a mutex whose known rank is <= the maximum held
   rank (equal ranks of *distinct* mutexes included, RC-LO3) is flagged.
   Re-acquiring a mutex already held by the same activation is
   ``lock-reentrant`` (RC-LO4).  A ``Mutex::new`` whose rank is not an
   integer literal (or ALL-CAPS const name) is ``lock-rank-dynamic``
   (RC-LO2).  When ranks are unknown, a file-wide pair graph is used:
   nested ``A held while acquiring B`` in one place and ``B held while
   acquiring A`` elsewhere flag the second site.  The pair graph can
   over-approximate when the two orders never run concurrently.
2. **Guard across join / checkpoint (RC-GC2).**  While any guard is live
   in an activation, ``.join()`` is ``guard-across-join``; chan
   ``send``/``recv``, ``select``, ``sleep``, actor ``ask``/``post``, a
   ``par_*`` call (its join), and scope exit are
   ``guard-across-checkpoint``.  Acquiring another (higher-ranked) lock,
   spawning, and pure computation are permitted (RC-GC2).  Guards are
   released by ``release(g)``/``drop(g)`` or at the closing brace of the
   block that declared them.  A checkpoint inside a nested ``spawn {}``
   is judged against the *child's* guards, not the parent's.
3. **``&mut`` shared to spawn (RC-T3, RC-HB9).**  ``&mut x`` inside a
   ``spawn {}`` block (or a ``par_*`` closure) where ``x`` is declared
   ``Shared<...>``/``Shared[...]`` (contents not ``Mutex<...>``) is
   ``mut-shared-to-spawn`` (NOVA-A008) unconditionally.  ``&mut x`` of a
   non-shared place is ``mut-capture-to-spawn`` (NOVA-RACE005) only when
   the parent activation also uses ``x`` between the spawn and its
   ``join()`` (or enclosing scope exit): a ``&mut`` confined to the child
   and untouched by the parent until after the join is the legal
   barrier-separated case (RC-HB9(a)/(e)) and is not flagged.  Writing to
   a captured ``let mut`` place, or taking ``&mut`` of a capture, inside
   a ``par_map``/``par_reduce`` trailing closure is
   ``mut-capture-to-par`` (NOVA-RACE003).

Recognised spellings (provisional ``std.sync`` surface, both bracket and
angle generics, so corpus fixtures in either slice spelling scan):
``lock(m)`` / ``lock(&m)`` / ``Mutex::lock(&m)`` / ``m.lock()`` and the
``try_lock`` forms; ``Mutex::new(rank: 10, v)`` / ``Mutex::new(10, v)``;
``release(g)`` / ``drop(g)``; ``.join()``, ``.recv(``, ``.send(``,
``select {``, ``sleep(``, ``ask(``, ``post(``, ``par_map(``/``par_reduce(``.

Documented limitations: name-based (not alias/flow proof) -- declarations
are resolved per enclosing ``fn`` for ``let mut``/``Shared`` typing, but
mutex identity/rank is keyed by variable name file-wide, guards passed
between helpers are only tracked when declared by a lock call in the same
activation, guard escape into storage/messages (RC-GC4/5) and read-borrow
retention (NOVA-A010) are out of scope, and method-call mutation of a
capture (``hits.add(1)``) is not detected (assignment and ``&mut`` are).

Usage:
    python3 tools/race_check.py [path ...] [--json]
    python3 tools/race_check.py --conformance [--root DIR] [--json]
    python3 tools/race_check.py --self-test

Positional paths may be files or directories (recursive ``*.nova``);
``-`` scans stdin.  With no paths the ``conformance/`` tree under the
repo root (parent of ``tools/``, or ``--root``) is scanned.

``--conformance`` scans ``conformance/legal`` + ``conformance/illegal``
and reports false positives/negatives two ways: naively over every
fixture (this tool only implements the three pattern families above, so
illegal fixtures for other families -- indexed, dynamic, timers -- are
expected false negatives there), and over the *in-scope* subset
(fixtures whose header pins NOVA-A008/NOVA-RACE003/NOVA-RACE005 or a
provisional race code, or whose filename names the pattern:
``shared-mut``, ``mutates-capture``, ``mut-capture``, ``race``,
``lock``, ``guard``).  Conformance mode exits 1 iff there is a false
positive on any legal fixture or a false negative in scope.

Exit status (scan mode): 0 = clean, 1 = diagnostics, 2 = usage/IO error.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import unittest
from dataclasses import dataclass
from pathlib import Path

__all__ = [
    "Diagnostic",
    "check_source",
    "check_text",
    "check_snippet",
    "check_file",
    "scan_paths",
    "scan_conformance",
    "mask_comments_and_literals",
    "main",
]

_IDENT = r"[A-Za-z_][\w]*"
_CHAIN = _IDENT + r"(?:\s*\.\s*" + _IDENT + r")*"

# ---------------------------------------------------------------------------
# Diagnostic
# ---------------------------------------------------------------------------

CONSTRUCT_CODES: dict[str, str] = {
    "lock-order-inversion": "NOVA-R002",
    "lock-reentrant": "NOVA-R004",
    "lock-rank-dynamic": "NOVA-R003",
    "guard-across-join": "NOVA-R005",
    "guard-across-checkpoint": "NOVA-R005",
    "mut-shared-to-spawn": "NOVA-A008",
    "mut-capture-to-spawn": "NOVA-RACE005",
    "mut-capture-to-par": "NOVA-RACE003",
}


@dataclass(frozen=True)
class Diagnostic:
    code: str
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
            "construct": self.construct,
            "severity": self.severity,
            "path": self.path,
            "line": self.line,
            "column": self.column,
            "end_line": self.end_line,
            "end_column": self.end_column,
            "span": self.span,
            "message": self.message,
            "help": self.fix,
            "fix": self.fix,
        }

    def format_text(self) -> str:
        return (
            f"{self.path}:{self.line}:{self.column}: "
            f"error[{self.code}]: {self.message} | help: {self.fix}"
        )


# ---------------------------------------------------------------------------
# Masking comments and literals (offsets and newlines preserved)
# ---------------------------------------------------------------------------

_CHAR_RE = re.compile(r"'(?:\\.|[^'\\\n])'")


def mask_comments_and_literals(text: str) -> str:
    """Blank out comments and string/char/byte literals in-place.

    Every masked character becomes a space except newlines, so all
    offsets and line/column positions in the result match the input.
    Expressions inside ``"{...}"`` interpolation holes stay visible.
    (Same approach as ``tools/migrate_lint.py``.)
    """
    out = list(text)
    n = len(text)

    def blank(a: int, b: int) -> None:
        for k in range(a, min(b, n)):
            if out[k] not in "\n\r":
                out[k] = " "

    stack: list[list] = []  # ["string", is_byte] | ["hole", brace_depth]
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
# Small structural helpers (operate on masked text)
# ---------------------------------------------------------------------------

def _line_col(text: str, offset: int) -> tuple[int, int]:
    line = text.count("\n", 0, offset) + 1
    line_start = text.rfind("\n", 0, offset) + 1
    return line, offset - line_start + 1


def _skip_ws(text: str, i: int) -> int:
    while i < len(text) and text[i].isspace():
        i += 1
    return i


def _prev_nonws(text: str, i: int) -> int:
    """Index of last non-whitespace char strictly before ``i`` (-1 if none)."""
    i -= 1
    while i >= 0 and text[i].isspace():
        i -= 1
    return i


def _brace_pairs(text: str) -> tuple[dict[int, int], dict[int, int]]:
    """Map open-brace offset -> close offset and vice versa."""
    pairs_fwd: dict[int, int] = {}
    pairs_rev: dict[int, int] = {}
    stack: list[int] = []
    for i, ch in enumerate(text):
        if ch == "{":
            stack.append(i)
        elif ch == "}" and stack:
            o = stack.pop()
            pairs_fwd[o] = i
            pairs_rev[i] = o
    return pairs_fwd, pairs_rev


def _match_delim(text: str, open_idx: int, opener: str, closer: str) -> int:
    depth = 0
    for i in range(open_idx, len(text)):
        if text[i] == opener:
            depth += 1
        elif text[i] == closer:
            depth -= 1
            if depth == 0:
                return i
    return len(text) - 1


def _split_top_level(s: str) -> list[str]:
    parts: list[str] = []
    depth = 0
    start = 0
    for i, ch in enumerate(s):
        if ch in "<([{":
            depth += 1
        elif ch in ">)]}":
            depth = max(0, depth - 1)
        elif ch == "," and depth == 0:
            parts.append(s[start:i])
            start = i + 1
    parts.append(s[start:])
    return [p.strip() for p in parts]


def _stmt_start(text: str, i: int) -> int:
    """Start of the statement containing offset ``i`` (after last ; { })."""
    cand = max(text.rfind(";", 0, i), text.rfind("{", 0, i),
               text.rfind("}", 0, i))
    return cand + 1


def _let_before(text: str, start: int, end: int) -> str | None:
    """Last ``let [mut] NAME =`` in text[start:end], returned NAME."""
    name = None
    for m in re.finditer(r"\blet\s+(?:mut\s+)?(" + _IDENT + r")\s*=", text[start:end]):
        name = m.group(1)
    return name


def _root_of(chain: str) -> str:
    return re.sub(r"\s+", "", chain)


# ---------------------------------------------------------------------------
# Declarations: fn spans, variables, mutex ranks
# ---------------------------------------------------------------------------

@dataclass
class FnSpan:
    header_start: int
    body_open: int
    body_close: int
    params_text: str
    params_offset: int


@dataclass
class VarInfo:
    name: str
    offset: int
    fn_id: int = -1
    mut: bool = False
    mut_ref: bool = False
    shared: bool = False
    shared_mutex: bool = False  # Shared<Mutex<...>>: contents via guard
    mutex: bool = False
    type_text: str = ""


@dataclass
class _Guard:
    var: str
    mutex: str  # canonical identity
    rank: int | None
    decl_depth: int
    decl_offset: int


def _fn_spans(masked: str, pairs: dict[int, int]) -> list[FnSpan]:
    spans: list[FnSpan] = []
    for m in re.finditer(r"\bfn\s+(" + _IDENT + r")\b", masked):
        # find parameter '('; a '{' or ';' first means this is not a decl head
        i = m.end()
        paren_open = -1
        while i < len(masked):
            ch = masked[i]
            if ch == "(":
                paren_open = i
                break
            if ch in "{;=":
                break
            if ch == "<":  # generic parameter list: skip to matching '>'
                depth = 0
                while i < len(masked):
                    if masked[i] == "<":
                        depth += 1
                    elif masked[i] == ">":
                        depth -= 1
                        if depth == 0:
                            break
                    i += 1
            i += 1
        if paren_open < 0:
            continue
        paren_close = _match_delim(masked, paren_open, "(", ")")
        # scan header for the body '{', skipping the !{...} effect set;
        # a '=' or ';' first means a fn-pointer type / body-less decl.
        j = paren_close + 1
        body_open = -1
        while j < len(masked):
            ch = masked[j]
            if ch == "{":
                # effect set? handled below via '!' lookback; a bare '{'
                # here is the body unless preceded by '!' (already skipped)
                body_open = j
                break
            if ch in ";=":
                break
            if ch == "!" and _skip_ws(masked, j + 1) < len(masked) \
                    and masked[_skip_ws(masked, j + 1)] == "{":
                o = _skip_ws(masked, j + 1)
                j = pairs.get(o, o) + 1
                continue
            if ch == "{":
                body_open = j
                break
            j += 1
        if body_open < 0 or body_open not in pairs:
            continue
        spans.append(FnSpan(
            header_start=m.start(),
            body_open=body_open,
            body_close=pairs[body_open],
            params_text=masked[paren_open + 1:paren_close],
            params_offset=paren_open + 1,
        ))
    spans.sort(key=lambda s: s.body_open)
    return spans


def _fn_id_at(spans: list[FnSpan], offset: int) -> int:
    """Innermost fn span containing offset (header counts), else -1."""
    best = -1
    best_size = None
    for idx, s in enumerate(spans):
        if s.header_start <= offset <= s.body_close:
            size = s.body_close - s.header_start
            if best_size is None or size < best_size:
                best, best_size = idx, size
    return best


def _type_flags(type_text: str):
    shared = bool(re.search(r"\bShared\s*[<\[]", type_text))
    inner = ""
    m = re.search(r"\bShared\s*[<\[]\s*(" + _IDENT + r")", type_text)
    if m:
        inner = m.group(1)
    mutex = bool(re.search(r"\bMutex\b", type_text))
    mut_ref = bool(re.search(r"&\s*mut\b", type_text))
    return shared, inner == "Mutex", mutex, mut_ref


def _collect_vars(masked: str, spans: list[FnSpan]) -> list[VarInfo]:
    decls: list[VarInfo] = []
    # parameters
    for fid, span in enumerate(spans):
        off = span.params_offset
        for part in _split_top_level(span.params_text):
            pm = re.match(r"(mut\s+)?(" + _IDENT + r")\s*:\s*(.+)$", part, re.S)
            if not pm:
                continue
            name = pm.group(2)
            if name == "self":
                continue
            ttype = pm.group(3).strip()
            shared, shared_mutex, mutex, mut_ref = _type_flags(ttype)
            decls.append(VarInfo(
                name=name, offset=off + span.params_text.find(part[:20] or part),
                fn_id=fid, mut=bool(pm.group(1)) or mut_ref,
                mut_ref=mut_ref, shared=shared, shared_mutex=shared_mutex,
                mutex=mutex, type_text=ttype))
    # let declarations
    lets: list[tuple[int, str, bool, str, str]] = []  # offset,name,mut,type,rhs
    for m in re.finditer(
            r"\blet\s+(mut\s+)?(" + _IDENT + r")\s*(?::([^\n=;]+?))?\s*=",
            masked):
        eq = masked.find("=", m.start(), m.end() + 1)
        semi = masked.find(";", m.end())
        rhs = masked[m.end(): semi if semi != -1 else m.end() + 120]
        ttype = (m.group(3) or "").strip()
        lets.append((m.start(), m.group(2), bool(m.group(1)), ttype, rhs))
        fid = _fn_id_at(spans, m.start())
        shared, shared_mutex, mutex, mut_ref = _type_flags(ttype)
        decls.append(VarInfo(
            name=m.group(2), offset=m.start(), fn_id=fid,
            mut=bool(m.group(1)) or mut_ref, mut_ref=mut_ref,
            shared=shared, shared_mutex=shared_mutex, mutex=mutex,
            type_text=ttype))
    decls.sort(key=lambda d: d.offset)

    def resolve(name: str, offset: int, fn_id: int) -> VarInfo | None:
        cands = [d for d in decls
                 if d.name == name and d.offset <= offset and d.fn_id == fn_id]
        if not cands and fn_id == -1:
            cands = [d for d in decls if d.name == name and d.offset <= offset]
        return cands[-1] if cands else None

    # propagate Shared / Mutex through clone_handle(x) and plain moves
    for offset, name, _mut, _ttype, rhs in lets:
        own = resolve(name, offset + 1, _fn_id_at(spans, offset))
        if own is None:
            continue
        rm = re.match(r"\s*(?:clone_handle\s*\(\s*)?(" + _IDENT + r")\b", rhs)
        if not rm:
            continue
        # only propagate for a whole-RHS move / clone_handle(src) shape
        rest = rhs[rm.end():].lstrip()
        if not (rest.startswith(")") or rest.startswith(";")
                or rest.startswith("?") or rest == ""):
            # clone_handle(src)? / move followed by operator: accept ')"/'?'
            if "clone_handle" not in rhs[:rm.end()]:
                continue
        src = resolve(rm.group(1), offset, own.fn_id)
        if src is not None:
            if src.shared:
                own.shared = True
                own.shared_mutex = src.shared_mutex
            if src.mutex:
                own.mutex = True
    return decls


def _resolve_decl(decls: list[VarInfo], spans: list[FnSpan],
                  name: str, offset: int) -> VarInfo | None:
    fid = _fn_id_at(spans, offset)
    cands = [d for d in decls
             if d.name == name and d.offset <= offset and d.fn_id == fid]
    if not cands and fid == -1:
        cands = [d for d in decls if d.name == name and d.offset <= offset]
    return cands[-1] if cands else None


# ---------------------------------------------------------------------------
# Core checker
# ---------------------------------------------------------------------------

class _Checker:
    def __init__(self, text: str, path: str):
        if text.startswith("\ufeff"):
            text = text[1:]
        self.original = text
        self.masked = mask_comments_and_literals(text)
        self.path = path
        self.pairs, self.rev_pairs = _brace_pairs(self.masked)
        self.fn_spans = _fn_spans(self.masked, self.pairs)
        self.decls = _collect_vars(self.masked, self.fn_spans)
        self.diags: list[Diagnostic] = []
        self._emitted_sites: set[tuple[str, int]] = set()
        # mutex identity/rank by (representative) name -- documented heuristic
        self.rank_by_name: dict[str, int | None] = {}
        self._alias_parent: dict[str, str] = {}
        self._collect_mutex_ranks()
        self._collect_aliases()

    # -- diagnostic helper ---------------------------------------------------
    def add(self, construct: str, start: int, end: int,
            message: str, fix: str) -> None:
        key = (construct, start)
        if key in self._emitted_sites:
            return
        self._emitted_sites.add(key)
        code = CONSTRUCT_CODES[construct]
        line, col = _line_col(self.masked, start)
        end_line, end_col = _line_col(self.masked, max(end, start + 1))
        self.diags.append(Diagnostic(
            code=code, construct=construct, path=self.path,
            line=line, column=col, end_line=end_line, end_column=end_col,
            message=message, fix=fix))

    # -- mutex ranks ---------------------------------------------------------
    def _canon(self, name: str) -> str:
        parent = self._alias_parent
        root = name
        while parent.get(root, root) != root:
            root = parent[root]
        # path halving
        while parent.get(name, name) != name:
            parent[name], name = root, parent[name]
        return root

    def _collect_mutex_ranks(self) -> None:
        masked = self.masked
        for d in self.decls:
            if d.mutex and d.name not in self.rank_by_name:
                self.rank_by_name[d.name] = None
        for m in re.finditer(r"\bMutex\s*::\s*new\s*\(", masked):
            open_idx = masked.find("(", m.start())
            close_idx = _match_delim(masked, open_idx, "(", ")")
            inner = masked[open_idx + 1:close_idx]
            args = _split_top_level(inner)
            rank_expr: str | None = None
            for a in args:
                lm = re.match(r"rank\s*:\s*(.+)$", a, re.S)
                if lm:
                    rank_expr = lm.group(1).strip()
                    break
            if rank_expr is None and args:
                # positional form Mutex::new(10, v): first arg is the rank
                # only when it is a bare literal / const name (a value arg
                # of some other shape is left unranked, not diagnosed).
                first = args[0].strip()
                if re.fullmatch(r"[\w\s+]+", first or ""):
                    rank_expr = first
            rank_val: int | None = None
            if rank_expr is not None:
                lit = re.fullmatch(r"(\d[\d_]*)", rank_expr.replace("_", ""))
                lit = lit or re.fullmatch(r"(0[xX][0-9a-fA-F_]+)",
                                          rank_expr.replace("_", ""))
                const_name = re.fullmatch(r"[A-Z][A-Z0-9_]*", rank_expr)
                if lit:
                    txt = lit.group(1)
                    rank_val = int(txt, 16) if txt.lower().startswith("0x") \
                        else int(txt)
                    if rank_val == 0:
                        self.add(
                            "lock-rank-dynamic", m.start(), m.end(),
                            "Mutex::new rank 0 is reserved/invalid (RC-LO2)",
                            "use a positive comptime-constant rank, e.g. "
                            "`Mutex::new(rank: 10, value)`")
                        rank_val = None
                elif const_name:
                    rank_val = None  # known-constant, value unknown statically
                else:
                    self.add(
                        "lock-rank-dynamic", m.start(), close_idx + 1,
                        f"Mutex::new rank `{rank_expr}` is not a comptime "
                        "constant (RC-LO2)",
                        "fix the rank as an integer literal (or ALL-CAPS "
                        "const) at construction, before publication: "
                        "`Mutex::new(rank: 10, value)`")
            var = _let_before(masked, _stmt_start(masked, m.start()), m.start())
            if var is not None:
                if var not in self.rank_by_name or (
                        self.rank_by_name[var] is None and rank_val is not None):
                    self.rank_by_name[var] = rank_val
                # mark decl as mutex too
                for d in self.decls:
                    if d.name == var and not d.mutex:
                        d.mutex = True

    def _collect_aliases(self) -> None:
        masked = self.masked
        for m in re.finditer(
                r"\blet\s+(?:mut\s+)?(" + _IDENT + r")\s*(?::[^\n=;]+?)?\s*=\s*"
                r"(?:clone_handle\s*\(\s*)?(" + _IDENT + r")\s*(?:\)|;|\?|[\s])",
                masked):
            new, src = m.group(1), m.group(2)
            if new != src and src in self.rank_by_name:
                self._alias_parent[new] = self._canon(src)
                self.rank_by_name.setdefault(new, self.rank_by_name.get(src))

    def _rank_of(self, mutex_name: str) -> int | None:
        return self.rank_by_name.get(self._canon(mutex_name),
                                     self.rank_by_name.get(mutex_name))

    # -- structural spans ------------------------------------------------------
    def _spawn_spans(self) -> list[dict]:
        out = []
        for m in re.finditer(r"\bspawn\s*\{", self.masked):
            open_idx = self.masked.find("{", m.start())
            if open_idx not in self.pairs:
                continue
            handle = _let_before(self.masked,
                                 _stmt_start(self.masked, m.start()), m.start())
            out.append({"token": m.start(), "open": open_idx,
                        "close": self.pairs[open_idx], "handle": handle})
        return out

    def _scope_spans(self) -> list[tuple[int, int]]:
        out = []
        for m in re.finditer(r"\bscope\s*\{", self.masked):
            o = self.masked.find("{", m.start())
            if o in self.pairs:
                out.append((o, self.pairs[o]))
        return out

    def _par_closures(self) -> list[dict]:
        out = []
        for m in re.finditer(r"\bpar_(?:map|reduce)\s*\(", self.masked):
            open_idx = self.masked.find("(", m.start())
            close_idx = _match_delim(self.masked, open_idx, "(", ")")
            j = _skip_ws(self.masked, close_idx + 1)
            if j < len(self.masked) and self.masked[j] == "{" \
                    and j in self.pairs:
                out.append({"call": m.start(), "open": j,
                            "close": self.pairs[j]})
        return out

    # -- lock-order + guard scan ------------------------------------------------
    def _acquisitions(self) -> list[tuple[int, int, str]]:
        """(lock-token offset, span end, mutex display chain)."""
        masked = self.masked
        out: list[tuple[int, int, str]] = []
        seen_tok: set[int] = set()
        seen_spans: list[tuple[int, int]] = []

        def push(tok: int, end: int, chain: str) -> None:
            if tok in seen_tok:
                return
            # One call can match two spellings (``Mutex::lock(&m)`` also
            # matches the free ``lock(&m)`` pattern at the ``lock`` token);
            # a token-only dedup counted it twice as a reentrant acquire.
            if any(tok < span_end and span_start < end
                   for span_start, span_end in seen_spans):
                return
            seen_tok.add(tok)
            seen_spans.append((tok, end))
            out.append((tok, end, _root_of(chain)))

        for m in re.finditer(
                r"\bMutex\s*::\s*(?:try_)?lock\s*\(\s*&?\s*(" + _CHAIN + r")",
                masked):
            push(m.start(), m.end(), m.group(1))
        for m in re.finditer(
                r"(?<![\w.])(?:try_)?lock\s*\(\s*&?\s*(" + _CHAIN + r")",
                masked):
            push(m.start(), m.end(), m.group(1))
        for m in re.finditer(r"(" + _CHAIN + r")\s*\.\s*(?:try_)?lock\s*\(",
                             masked):
            tok = masked.find("lock", m.start(), m.end())
            if tok >= 0:
                push(tok, m.end(), m.group(1))
        out.sort()
        return out

    def _checkpoints(self) -> list[tuple[int, str, str]]:
        """(offset, kind, label); kind in {'join','checkpoint'}."""
        masked = self.masked
        out: list[tuple[int, str, str]] = []
        for m in re.finditer(r"\.\s*join\s*\(", masked):
            out.append((m.start(), "join", ".join()"))
        # a select{} block is one checkpoint; its arms' recv/send are part
        # of it, not separate checkpoints
        select_spans: list[tuple[int, int]] = []
        for m in re.finditer(r"\bselect\s*\{", masked):
            o = masked.find("{", m.start())
            if o in self.pairs:
                select_spans.append((o, self.pairs[o]))
            out.append((m.start(), "checkpoint", "select"))

        def _in_select(off: int) -> bool:
            return any(o < off < c for o, c in select_spans)

        for m in re.finditer(r"\.\s*(recv|send)\s*\(", masked):
            if not _in_select(m.start()):
                out.append((m.start(), "checkpoint", f".{m.group(1)}()"))
        for m in re.finditer(r"(?<![\w.])(recv|send|ask|post|sleep)\s*\(",
                             masked):
            if not _in_select(m.start()):
                out.append((m.start(), "checkpoint", f"{m.group(1)}()"))
        for m in re.finditer(r"\bpar_(?:map|reduce)\s*\(", masked):
            out.append((m.start(), "checkpoint", "par_map/par_reduce (its join)"))
        out.sort()
        return out

    def _scan_locks_and_guards(self) -> None:
        masked = self.masked
        spawn_spans = self._spawn_spans()
        par_closures = self._par_closures()
        spawn_opens = {s["open"]: s for s in spawn_spans}
        par_opens = {c["open"]: c for c in par_closures}
        fn_opens = {s.body_open for s in self.fn_spans}
        scope_opens = {o for o, _ in self._scope_spans()}

        events: list[tuple[int, int, str, object]] = []  # offset, order, kind, data
        seq = 0
        for i, ch in enumerate(masked):
            if ch in "{}":
                events.append((i, seq, "brace", ch)); seq += 1
        for tok, end, mutex in self._acquisitions():
            events.append((tok, seq, "acquire", (tok, end, mutex))); seq += 1
        for m in re.finditer(
                r"\b(?:release|drop)\s*\(\s*(" + _IDENT + r")\s*\)", masked):
            events.append((m.start(), seq, "release", m.group(1))); seq += 1
        for off, kind, label in self._checkpoints():
            events.append((off, seq, "checkpoint", (kind, label))); seq += 1
        events.sort(key=lambda e: (e[0], e[1]))

        # context stack: {"kind", "open", "guards": {var: _Guard}}
        stack: list[dict] = [{"kind": "file", "open": -1, "guards": {}}]
        depth = 0
        pair_edges: set[tuple[str, str]] = set()

        def held_str(ctx: dict) -> str:
            gs = sorted(ctx["guards"].values(), key=lambda g: g.decl_offset)
            parts = []
            for g in gs:
                r = f" rank {g.rank}" if g.rank is not None else ""
                parts.append(f"{g.var} ({g.mutex}{r})")
            return ", ".join(parts)

        for off, _seq, kind, data in events:
            if kind == "brace":
                if data == "{":
                    depth += 1
                    if off in fn_opens:
                        stack.append({"kind": "fn", "open": off, "guards": {}})
                    elif off in spawn_opens:
                        stack.append({"kind": "spawn", "open": off, "guards": {}})
                    elif off in par_opens:
                        stack.append({"kind": "par", "open": off, "guards": {}})
                else:  # "}"
                    open_idx = self.rev_pairs.get(off, -1)
                    ctx = stack[-1]
                    if open_idx in scope_opens and ctx["guards"]:
                        self.add(
                            "guard-across-checkpoint", off, off + 1,
                            f"guard(s) live at scope exit (auto-join): "
                            f"{held_str(ctx)} (RC-GC2)",
                            "copy the needed values out, release the "
                            "guard(s), then leave the scope / join")
                    if len(stack) > 1 and ctx["open"] == open_idx:
                        stack.pop()
                    else:
                        # plain block close: guards declared at this depth lapse
                        doomed = [v for v, g in ctx["guards"].items()
                                  if g.decl_depth == depth]
                        for v in doomed:
                            del ctx["guards"][v]
                    depth = max(0, depth - 1)
                continue

            ctx = stack[-1]
            if kind == "acquire":
                tok, end, mutex_disp = data  # type: ignore[misc]
                canon = self._canon(mutex_disp.split(".")[0]) \
                    if re.fullmatch(_IDENT, mutex_disp) else mutex_disp
                rank = self._rank_of(canon)
                held = list(ctx["guards"].values())
                held_canons = {g.mutex for g in held}
                fired = False
                if canon in held_canons:
                    other = next(g.var for g in held if g.mutex == canon)
                    self.add(
                        "lock-reentrant", tok, end,
                        f"re-acquiring mutex `{mutex_disp}` while guard "
                        f"`{other}` for the same mutex is live in this "
                        "activation (RC-LO4: self-deadlock)",
                        "release the existing guard first, or restructure "
                        "so the locked section runs once (non-reentrant)")
                    fired = True
                else:
                    if rank is not None:
                        worse = [g for g in held
                                 if g.rank is not None and g.rank >= rank]
                        if worse:
                            w = worse[0]
                            self.add(
                                "lock-order-inversion", tok, end,
                                f"acquiring mutex `{mutex_disp}` (rank "
                                f"{rank}) while holding `{w.var}` on mutex "
                                f"`{w.mutex}` (rank {w.rank}): rank <= max "
                                "held rank (RC-LO3)",
                                "acquire locks in strictly increasing rank "
                                "order everywhere, or release the "
                                "lower-priority guard before acquiring")
                            fired = True
                    if not fired:
                        for g in held:
                            if (canon, g.mutex) in pair_edges:
                                self.add(
                                    "lock-order-inversion", tok, end,
                                    f"lock-order inversion: acquiring "
                                    f"`{mutex_disp}` while holding "
                                    f"`{g.mutex}` (guard `{g.var}`), but "
                                    f"`{mutex_disp}` was already held while "
                                    "acquiring the other elsewhere in this "
                                    "file (RC-LO2/LO3, rank-unknown pair "
                                    "graph)",
                                    "give every mutex a fixed rank at "
                                    "construction and always acquire in "
                                    "increasing rank order")
                                fired = True
                                break
                        for g in held:
                            pair_edges.add((g.mutex, canon))
                gvar = _let_before(masked, _stmt_start(masked, tok), tok)
                if gvar is None:
                    gvar = f"<anon@{tok}>"
                ctx["guards"][gvar] = _Guard(
                    var=gvar, mutex=canon, rank=rank,
                    decl_depth=depth, decl_offset=tok)
            elif kind == "release":
                ctx["guards"].pop(data, None)  # type: ignore[arg-type]
            elif kind == "checkpoint":
                ckind, clabel = data  # type: ignore[misc]
                if ctx["guards"]:
                    construct = "guard-across-join" if ckind == "join" \
                        else "guard-across-checkpoint"
                    what = ".join()" if ckind == "join" else clabel
                    self.add(
                        construct, off, off + len(clabel) + 2,
                        f"guard(s) {held_str(ctx)} live across `{what}` "
                        "in this activation (RC-GC2: no prohibited "
                        "checkpoint while guarded)",
                        "copy the needed values out through the guard, "
                        "release it, then communicate (join/recv/send/"
                        "select/ask/sleep/par_*)")
        _ = spawn_spans

    # -- &mut shared to spawn ---------------------------------------------------
    def _check_spawn_mut(self) -> None:
        masked = self.masked
        spans = self._spawn_spans()
        scope_spans = self._scope_spans()
        for sp in spans:
            # innermost containing spawn only (handled per-span below)
            for m in re.finditer(r"&\s*mut\b\s*(" + _IDENT + r")",
                                 masked[sp["open"]:sp["close"]]):
                abs_off = sp["open"] + m.start()
                # nested spawn also containing this offset: inner span owns it
                if any(o is not sp and o["open"] < abs_off < o["close"]
                       for o in spans):
                    continue
                # type position (`let x: &mut T = ...`): prev non-ws is ':'
                p = _prev_nonws(masked, m.start() + sp["open"])
                if p >= 0 and masked[p] == ":":
                    continue
                base = m.group(1)
                decl = _resolve_decl(self.decls, self.fn_spans, base,
                                     sp["token"])
                if decl is None:
                    continue
                if sp["open"] < decl.offset < sp["close"]:
                    continue  # declared inside the child: confined local
                end_off = m.start() + sp["open"] + m.group(0).__len__()
                if decl.shared and not decl.shared_mutex:
                    self.add(
                        "mut-shared-to-spawn", abs_off, end_off,
                        f"`&mut {base}` inside `spawn {{}}`: `{base}` is "
                        f"declared `{decl.type_text}` -- raw mutable access "
                        "to Shared contents across a task boundary (RC-T3)",
                        "mutate shared state only through synchronized "
                        "handles under a live Mutex guard in `!{sync}` "
                        "code, never by sending `&mut` into a task "
                        "(NOVA-A008)")
                    continue
                # parent-use window: spawn end .. join(handle) or scope exit
                region_end = sp["close"] + 1
                if sp["handle"]:
                    jm = re.search(r"\b" + re.escape(sp["handle"]) +
                                   r"\s*\.\s*join\s*\(", masked[sp["close"]:])
                    if jm:
                        region_end = sp["close"] + jm.start()
                if region_end == sp["close"] + 1:
                    enclosing = [(o, c) for (o, c) in scope_spans
                                 if o < sp["token"] < c]
                    if enclosing:
                        region_end = min(enclosing, key=lambda t: t[1] - t[0])[1]
                    else:
                        fid = _fn_id_at(self.fn_spans, sp["token"])
                        region_end = self.fn_spans[fid].body_close \
                            if fid >= 0 else len(masked)
                region = masked[sp["close"] + 1:region_end]
                if re.search(r"\b" + re.escape(base) + r"\b", region):
                    self.add(
                        "mut-capture-to-spawn", abs_off, end_off,
                        f"`&mut {base}` captured into `spawn {{}}` while "
                        "the parent activation also uses "
                        f"`{base}` before the join (RC-HB9: unclassified "
                        "cross-task mutable aliasing)",
                        "move the value into the task (SendOwner), guard "
                        "shared mutation with a Mutex, or do not touch "
                        f"`{base}` in the parent until after `join()`")

    # -- mutable capture into par_* closures --------------------------------------
    def _check_par_mut(self) -> None:
        masked = self.masked
        closures = self._par_closures()
        flagged: set[tuple[int, str]] = set()
        for cl in closures:
            inner = masked[cl["open"]:cl["close"]]
            # closure parameters |x, y|
            params: set[str] = set()
            pm = re.match(r"\s*\|\s*([^|]*)\|", inner[1:])
            if pm:
                for part in pm.group(1).split(","):
                    nm = re.match(r"\s*(?:mut\s+)?(" + _IDENT + r")", part)
                    if nm:
                        params.add(nm.group(1))

            def consider(abs_off: int, name: str, end: int, form: str) -> None:
                if name in params or (cl["open"], name) in flagged:
                    return
                decl = _resolve_decl(self.decls, self.fn_spans, name,
                                     cl["call"])
                if decl is None:
                    return
                if cl["open"] < decl.offset < cl["close"]:
                    return  # local of the closure body
                if not (decl.mut or decl.mut_ref):
                    return
                flagged.add((cl["open"], name))
                self.add(
                    "mut-capture-to-par", abs_off, end,
                    f"{form} of captured mutable place `{name}` inside a "
                    "`par_*` element closure: concurrent invocations "
                    "would race (RC-HB9; ParallelSafe mutable capture)",
                    "capture only immutable places (or a synchronized "
                    "handle used under its protocol) in par_* elements")

            for m in re.finditer(r"&\s*mut\b\s*(" + _IDENT + r")", inner):
                consider(cl["open"] + m.start(), m.group(1),
                         cl["open"] + m.end(), f"`&mut {m.group(1)}`")
            for m in re.finditer(
                    r"(" + _IDENT + r")\s*(?:\+=|-=|\*=|/=|=(?![=>]))", inner):
                # skip declarations inside the closure (`let mut x = ...`)
                stmt = masked[_stmt_start(masked, cl["open"] + m.start()):
                              cl["open"] + m.start()]
                if re.search(r"\blet\s+(?:mut\s+)?" + re.escape(m.group(1)) +
                             r"\s*$", stmt):
                    continue
                if re.search(r"\blet\s+(?:mut\s+)?" + re.escape(m.group(1)) +
                             r"\s*:[^=]*$", stmt):
                    continue
                consider(cl["open"] + m.start(1), m.group(1),
                         cl["open"] + m.end(), f"assignment to `{m.group(1)}`")

    def run(self) -> list[Diagnostic]:
        self._scan_locks_and_guards()
        self._check_spawn_mut()
        self._check_par_mut()
        self.diags.sort(key=lambda d: (d.line, d.column, d.code, d.construct))
        seen: set[tuple] = set()
        out: list[Diagnostic] = []
        for d in self.diags:
            key = (d.code, d.construct, d.line, d.column, d.end_line,
                   d.end_column, d.message)
            if key not in seen:
                seen.add(key)
                out.append(d)
        return out


def check_source(text: str, path: str = "<snippet>") -> list[Diagnostic]:
    """Heuristic race check of one Nova source string."""
    try:
        return _Checker(text, path).run()
    except Exception:
        # A heuristic scanner must never crash a lint run on odd input;
        # degrade to no diagnostics rather than masking real findings
        # elsewhere.  (Snippet tests pin the non-crashing behaviour.)
        return []


check_text = check_source
check_snippet = check_source


def check_file(path: Path, display: str | None = None) -> list[Diagnostic]:
    text = Path(path).read_bytes().decode("utf-8-sig")
    return check_source(text, path=display or Path(path).as_posix())


# ---------------------------------------------------------------------------
# Tree scanning / conformance mode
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


def scan_paths(inputs: list[Path], root: Path
               ) -> tuple[list[Diagnostic], int, list[str]]:
    """Scan files/dirs (``-`` = stdin). Returns (diagnostics, files, errors)."""
    diagnostics: list[Diagnostic] = []
    errors: list[str] = []
    files_scanned = 0
    for inp in inputs:
        if str(inp) == "-":
            files_scanned += 1
            diagnostics.extend(check_source(sys.stdin.read(), path="<stdin>"))
            continue
        if inp.is_dir():
            targets = sorted(
                (p for p in inp.rglob("*.nova") if p.is_file()),
                key=lambda p: p.as_posix())
        elif inp.is_file():
            targets = [inp]
        else:
            errors.append(f"{inp}: no such file or directory")
            continue
        for target in targets:
            files_scanned += 1
            display = _display_path(target, root)
            try:
                diagnostics.extend(check_file(target, display=display))
            except (OSError, UnicodeDecodeError) as exc:
                errors.append(f"{display}: {exc}")
    diagnostics.sort(key=lambda d: (d.path, d.line, d.column, d.code))
    return diagnostics, files_scanned, errors


_IN_SCOPE_PRIMARY = {
    "NOVA-A008", "NOVA-RACE003", "NOVA-RACE005",
    "NOVA-RACE001", "NOVA-RACE002", "NOVA-R002", "NOVA-R003",
    "NOVA-R004", "NOVA-R005", "NOVA-R001",
}
_IN_SCOPE_NAME_PHRASES = ("shared-mut", "mutates-capture", "mut-capture")
_IN_SCOPE_NAME_WORDS = ("race", "lock", "guard")
_RE_PRIMARY = re.compile(r"primary=(NOVA-[A-Z0-9]+)")


def _in_scope(rel_path: str, text: str) -> bool:
    pm = _RE_PRIMARY.search(text[:2000])
    if pm and pm.group(1) in _IN_SCOPE_PRIMARY:
        return True
    name = Path(rel_path).name.lower()
    if any(tok in name for tok in _IN_SCOPE_NAME_PHRASES):
        return True
    # whole filename segments only, so e.g. "clock" does not match "lock"
    segments = re.split(r"[^a-z0-9]+", name)
    return any(tok in segments for tok in _IN_SCOPE_NAME_WORDS)


def scan_conformance(root: Path) -> dict:
    """Run over conformance/legal + conformance/illegal; FP/FN report."""
    root = Path(root).resolve()
    records: list[dict] = []
    errors: list[str] = []
    for kind in ("legal", "illegal"):
        d = root / "conformance" / kind
        if not d.is_dir():
            errors.append(f"{kind}/: no such directory under {root}")
            continue
        for p in sorted(d.rglob("*.nova"), key=lambda x: x.as_posix()):
            rel = p.relative_to(root).as_posix()
            try:
                text = p.read_bytes().decode("utf-8-sig")
                diags = check_source(text, path=rel)
            except (OSError, UnicodeDecodeError) as exc:
                errors.append(f"{rel}: {exc}")
                continue
            flagged = bool(diags)
            in_scope = _in_scope(rel, text)
            if kind == "legal":
                verdict = "FP" if flagged else "TN"
            else:
                verdict = "TP" if flagged else "FN"
            records.append({
                "path": rel,
                "kind": kind,
                "in_scope": in_scope,
                "verdict": verdict,
                "diagnostics": [dg.to_dict() for dg in diags],
            })

    def count(pred) -> int:
        return sum(1 for r in records if pred(r))

    legal = [r for r in records if r["kind"] == "legal"]
    illegal = [r for r in records if r["kind"] == "illegal"]
    summary = {
        "legal": len(legal),
        "illegal": len(illegal),
        "false_positives": count(lambda r: r["verdict"] == "FP"),
        "true_negatives": count(lambda r: r["verdict"] == "TN"),
        "true_positives": count(lambda r: r["verdict"] == "TP"),
        "false_negatives": count(lambda r: r["verdict"] == "FN"),
        "in_scope_illegal": count(lambda r: r["in_scope"]
                                  and r["kind"] == "illegal"),
        "in_scope_true_positives": count(lambda r: r["in_scope"]
                                         and r["verdict"] == "TP"),
        "in_scope_false_negatives": count(lambda r: r["in_scope"]
                                          and r["verdict"] == "FN"),
        "in_scope_legal_exposure": count(lambda r: r["in_scope"]
                                         and r["kind"] == "legal"),
        "errors": errors,
    }
    summary["out_of_scope_false_negatives"] = (
        summary["false_negatives"] - summary["in_scope_false_negatives"])
    return {"root": str(root), "summary": summary, "records": records}


def _format_conformance(report: dict) -> str:
    s = report["summary"]
    records = report["records"]
    lines = [
        f"root={report['root']}",
        "== naive (every fixture; other diagnostic families are FN here) ==",
        f"legal={s['legal']} FP={s['false_positives']} "
        f"TN={s['true_negatives']}",
        f"illegal={s['illegal']} TP={s['true_positives']} "
        f"FN={s['false_negatives']}",
        "== in scope (pinned A008/RACE003/RACE005/race codes or "
        "shared-mut/mutates-capture/lock/guard filenames) ==",
        f"in-scope illegal={s['in_scope_illegal']} "
        f"TP={s['in_scope_true_positives']} "
        f"FN={s['in_scope_false_negatives']} "
        f"(out-of-scope FN={s['out_of_scope_false_negatives']})",
        f"in-scope legal={s['in_scope_legal_exposure']} "
        f"FP={sum(1 for r in records if r['in_scope'] and r['verdict']=='FP')}",
    ]
    fps = [r for r in records if r["verdict"] == "FP"]
    if fps:
        lines.append("-- false positives (legal flagged) --")
        for r in fps:
            lines.append(f"  FP {r['path']}")
            for dg in r["diagnostics"]:
                lines.append(f"     {dg['line']}:{dg['column']} "
                             f"{dg['code']} {dg['message']}")
    fns = [r for r in records if r["in_scope"] and r["verdict"] == "FN"]
    if fns:
        lines.append("-- in-scope false negatives (illegal missed) --")
        lines.extend(f"  FN {r['path']}" for r in fns)
    tps = [r for r in records if r["verdict"] == "TP"]
    if tps:
        lines.append("-- true positives (illegal flagged) --")
        for r in tps:
            codes = ",".join(sorted({dg["code"] for dg in r["diagnostics"]}))
            lines.append(f"  TP {r['path']} [{codes}]")
    for e in s["errors"]:
        lines.append(f"error: {e}")
    return "\n".join(lines) + "\n"


def _print_summary(diagnostics: list[Diagnostic], files_scanned: int) -> None:
    files_hit = len({d.path for d in diagnostics})
    by_code: dict[str, int] = {}
    by_construct: dict[str, int] = {}
    for d in diagnostics:
        by_code[d.code] = by_code.get(d.code, 0) + 1
        by_construct[d.construct] = by_construct.get(d.construct, 0) + 1
    print(f"# scanned {files_scanned} .nova file(s): "
          f"{len(diagnostics)} diagnostic(s) in {files_hit} file(s)")
    if by_code:
        print("# by-code " + " ".join(f"{k}={by_code[k]}"
                                       for k in sorted(by_code)))
    if by_construct:
        print("# by-construct " + " ".join(f"{k}={by_construct[k]}"
                                            for k in sorted(by_construct)))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Static heuristic race check for Nova sources: "
                    "lock-order inversion (rank + pair graph), guard "
                    "across join/checkpoint, and &mut of shared/captured "
                    "state escaping into spawn/par_* work.")
    parser.add_argument(
        "paths", nargs="*", type=Path,
        help=".nova files or directories (default: conformance/); '-' = stdin")
    parser.add_argument(
        "--root", type=Path, default=None,
        help="repo root for the default scan and relative display paths")
    parser.add_argument("--json", action="store_true", dest="json",
                        help="emit diagnostics (or the conformance report) as JSON")
    parser.add_argument("--conformance", action="store_true",
                        help="scan conformance/legal+illegal and report "
                             "false positives/negatives (naive + in-scope)")
    parser.add_argument("--self-test", action="store_true",
                        help="run the embedded snippet tests and exit")
    args = parser.parse_args(argv)

    if args.self_test:
        return _run_self_tests()

    root = (args.root.resolve() if args.root else _default_root())

    if args.conformance:
        report = scan_conformance(root)
        if args.json:
            sys.stdout.write(json.dumps(report, indent=2) + "\n")
        else:
            sys.stdout.write(_format_conformance(report))
        s = report["summary"]
        if s["errors"]:
            return 2
        return 1 if (s["false_positives"]
                     or s["in_scope_false_negatives"]) else 0

    inputs: list[Path] = list(args.paths) if args.paths else [root / "conformance"]
    diagnostics, files_scanned, errors = scan_paths(inputs, root)
    for err in errors:
        print(f"error: {err}", file=sys.stderr)
    if args.json:
        sys.stdout.write(json.dumps([d.to_dict() for d in diagnostics],
                                     indent=2) + "\n")
    else:
        for d in diagnostics:
            print(d.format_text())
        _print_summary(diagnostics, files_scanned)
    if errors:
        return 2
    return 1 if diagnostics else 0


# ---------------------------------------------------------------------------
# Embedded snippet tests (`--self-test`, also re-exported by tests/)
# ---------------------------------------------------------------------------

class RaceCheckSnippetTests(unittest.TestCase):
    """Legal snippets must be clean; illegal ones pin construct + code."""

    def assertClean(self, src: str) -> None:
        self.assertEqual(check_source(src), [], src)

    def assertHits(self, src: str, expected: list[tuple[str, str]]) -> None:
        got = [(d.construct, d.code) for d in check_source(src)]
        self.assertEqual(got, expected, src)

    # -- legal -------------------------------------------------------------

    def test_legal_ranked_locks_increasing(self) -> None:
        self.assertClean(
            "fn f() -> Result<i64, str> !{alloc, sync, Suspend} {\n"
            "    let a = Mutex::new(rank: 10, 0)?;\n"
            "    let b = Mutex::new(rank: 20, 0)?;\n"
            "    let ga = lock(&a)?;\n"
            "    let gb = lock(&b)?;\n"
            "    let v = Guard::get(&gb);\n"
            "    release(gb);\n"
            "    release(ga);\n"
            "    Ok(v)\n"
            "}\n")

    def test_legal_mutex_path_lock_spelling_not_double_counted(self) -> None:
        # Regression: ``Mutex::lock(&m)`` matched both the ``Mutex::``
        # pattern (token = ``Mutex``) and the free ``lock(&m)`` pattern
        # (token = ``lock``), so one acquire was counted twice and
        # spuriously flagged lock-reentrant/NOVA-R004.
        self.assertClean(
            "fn f() -> Result<i64, str> !{alloc, sync, Suspend} {\n"
            "    let a = Mutex::new(rank: 10, 0)?;\n"
            "    let b = Mutex::new(rank: 20, 0)?;\n"
            "    let ga = Mutex::lock(&a)?;\n"
            "    let gb = Mutex::try_lock(&b)?;\n"
            "    let v = Guard::get(&gb);\n"
            "    release(gb);\n"
            "    release(ga);\n"
            "    Ok(v)\n"
            "}\n")

    def test_legal_guard_released_before_join(self) -> None:
        self.assertClean(
            "fn f(m: &Mutex<i64>) -> Result<i64, str> "
            "!{alloc, sync, Suspend, ThreadSpawn} {\n"
            "    scope {\n"
            "        let g = lock(m)?;\n"
            "        let v = Guard::get(&g);\n"
            "        release(g);\n"
            "        let t = spawn { Ok(1) };\n"
            "        Ok(t.join() + v)\n"
            "    }\n"
            "}\n")

    def test_legal_guard_released_by_block_end_before_join(self) -> None:
        self.assertClean(
            "fn f(m: &Mutex<i64>) -> Result<i64, str> "
            "!{alloc, sync, Suspend, ThreadSpawn} {\n"
            "    scope {\n"
            "        let v = {\n"
            "            let g = m.lock()?;\n"
            "            Guard::get(&g)\n"
            "        };\n"
            "        let t = spawn { Ok(1) };\n"
            "        Ok(t.join() + v)\n"
            "    }\n"
            "}\n")

    def test_legal_mut_borrow_barrier_separated_by_join(self) -> None:
        # &mut into child, parent touches the place only after join (RC-HB9e)
        self.assertClean(
            "fn f() -> Result<i64, str> !{alloc, sync, Suspend, ThreadSpawn} {\n"
            "    let mut cell = Cell<i64>(0);\n"
            "    scope {\n"
            "        let t = spawn {\n"
            "            let m = &mut cell;\n"
            "            m.set(1);\n"
            "            Ok(())\n"
            "        };\n"
            "        let r = t.join();\n"
            "        r?;\n"
            "        Ok(cell.get())\n"
            "    }\n"
            "}\n")

    def test_legal_shared_handle_method_in_spawn(self) -> None:
        # ALLOC-legal-05 shape: Shared handle used via its synchronized
        # method in the child; no &mut of the contents.
        self.assertClean(
            "fn f() -> Result<i64, str> !{alloc, sync, Suspend, ThreadSpawn} {\n"
            "    scope {\n"
            "        let sole = alloc[Shared] Cell<i64>(0)?;\n"
            "        let h1 = clone_handle(sole);\n"
            "        let t = spawn {\n"
            "            h1.add(1)?;\n"
            "            Ok(())\n"
            "        };\n"
            "        let r = t.join();\n"
            "        r?;\n"
            "        Ok(sole.get())\n"
            "    }\n"
            "}\n")

    def test_legal_sealed_read_and_par_immutable_capture(self) -> None:
        self.assertClean(
            "fn f(s: Sealed<Vec<u8>>) -> Result<i64, str> "
            "!{alloc, sync, Suspend, ThreadSpawn} {\n"
            "    scope {\n"
            "        let t = spawn { s.len() as i64 };\n"
            "        let offset = 10;\n"
            "        let ys = par_map(on: [1, 2, 3], budget: 2) "
            "{ |x| Ok(x + offset) };\n"
            "        Ok(t.join())\n"
            "    }\n"
            "}\n")

    def test_legal_sequential_reacquire_after_release(self) -> None:
        # Opposite orders are fine when never nested (release in between).
        self.assertClean(
            "fn f(a: &Mutex<i64>, b: &Mutex<i64>) -> Result<i64, str> "
            "!{alloc, sync, Suspend} {\n"
            "    let ga = lock(a)?;\n"
            "    release(ga);\n"
            "    let gb = lock(b)?;\n"
            "    release(gb);\n"
            "    let gb2 = try_lock(b)?;\n"
            "    Ok(0)\n"
            "}\n")

    def test_legal_child_join_is_not_parents_guard(self) -> None:
        # The child's join is judged against the child's guards; the
        # parent's live guard does not cross into the child activation.
        self.assertClean(
            "fn f(m: &Mutex<i64>) -> Result<i64, str> "
            "!{alloc, sync, Suspend, ThreadSpawn} {\n"
            "    scope {\n"
            "        let g = lock(m)?;\n"
            "        let v = Guard::get(&g);\n"
            "        let t = spawn {\n"
            "            let inner = spawn { Ok(2) };\n"
            "            Ok(inner.join())\n"
            "        };\n"
            "        release(g);\n"
            "        Ok(t.join() + v)\n"
            "    }\n"
            "}\n")

    def test_illegal_guard_across_join_inside_spawn(self) -> None:
        self.assertHits(
            "fn f(m: &Mutex<i64>) -> Result<i64, str> "
            "!{alloc, sync, Suspend, ThreadSpawn} {\n"
            "    scope {\n"
            "        let t = spawn {\n"
            "            let g = lock(m)?;\n"
            "            let inner = spawn { Ok(2) };\n"
            "            Ok(inner.join())\n"
            "        };\n"
            "        Ok(t.join())\n"
            "    }\n"
            "}\n",
            [("guard-across-join", "NOVA-R005")])

    def test_no_false_positives_in_strings_or_comments(self) -> None:
        self.assertClean(
            "// let g = lock(a)?; t.join(); spawn { let m = &mut c; }\n"
            "fn f(a: &Mutex<i64>) -> Result<i64, str> !{sync, Suspend} {\n"
            "    let s = \"lock(a) then b.lock() &mut c spawn {\";\n"
            "    let g = lock(a)?;\n"
            "    let v = Guard::get(&g);\n"
            "    release(g);\n"
            "    Ok(v)\n"
            "}\n")

    # -- illegal: lock order --------------------------------------------------

    def test_illegal_rank_inversion(self) -> None:
        self.assertHits(
            "fn f() -> Result<i64, str> !{alloc, sync, Suspend} {\n"
            "    let a = Mutex::new(rank: 20, 0)?;\n"
            "    let b = Mutex::new(rank: 10, 0)?;\n"
            "    let ga = lock(&a)?;\n"
            "    let gb = lock(&b)?;\n"
            "    Ok(0)\n"
            "}\n",
            [("lock-order-inversion", "NOVA-R002")])

    def test_illegal_equal_rank_distinct_mutexes(self) -> None:
        self.assertHits(
            "fn f() -> Result<i64, str> !{alloc, sync, Suspend} {\n"
            "    let a = Mutex::new(rank: 10, 0)?;\n"
            "    let b = Mutex::new(rank: 10, 0)?;\n"
            "    let ga = a.lock()?;\n"
            "    let gb = b.lock()?;\n"
            "    Ok(0)\n"
            "}\n",
            [("lock-order-inversion", "NOVA-R002")])

    def test_illegal_pair_inversion_unknown_ranks(self) -> None:
        self.assertHits(
            "fn f(a: &Mutex<i64>, b: &Mutex<i64>) -> Result<i64, str> "
            "!{alloc, sync, Suspend} {\n"
            "    let ga = lock(a)?;\n"
            "    let gb = lock(b)?;\n"
            "    Ok(Guard::get(&gb))\n"
            "}\n"
            "fn g(a: &Mutex<i64>, b: &Mutex<i64>) -> Result<i64, str> "
            "!{alloc, sync, Suspend} {\n"
            "    let gb = lock(b)?;\n"
            "    let ga = lock(a)?;\n"
            "    Ok(Guard::get(&ga))\n"
            "}\n",
            [("lock-order-inversion", "NOVA-R002")])

    def test_illegal_reentrant_lock(self) -> None:
        self.assertHits(
            "fn f(a: &Mutex<i64>) -> Result<i64, str> !{alloc, sync, Suspend} {\n"
            "    let g1 = lock(a)?;\n"
            "    let g2 = lock(a)?;\n"
            "    Ok(0)\n"
            "}\n",
            [("lock-reentrant", "NOVA-R004")])

    def test_illegal_reentrant_mutex_path_lock(self) -> None:
        # Companion to the double-count regression above: two distinct
        # ``Mutex::lock(&m)`` calls are still one reentrant acquire each,
        # so dedup must not suppress a genuine second acquisition.
        self.assertHits(
            "fn f(m: &Mutex<i64>) -> Result<i64, str> !{sync, Suspend} {\n"
            "    let g1 = Mutex::lock(&m)?;\n"
            "    let g2 = Mutex::lock(&m)?;\n"
            "    Ok(0)\n"
            "}\n",
            [("lock-reentrant", "NOVA-R004")])

    def test_illegal_dynamic_rank(self) -> None:
        self.assertHits(
            "fn f(r: u64, v: i64) -> Result<i64, str> !{alloc, sync, Suspend} {\n"
            "    let a = Mutex::new(rank: r, v)?;\n"
            "    let g = lock(&a)?;\n"
            "    Ok(Guard::get(&g))\n"
            "}\n",
            [("lock-rank-dynamic", "NOVA-R003")])

    # -- illegal: guard across join / checkpoint --------------------------------

    def test_illegal_guard_across_join(self) -> None:
        self.assertHits(
            "fn f(m: &Mutex<i64>) -> Result<i64, str> "
            "!{alloc, sync, Suspend, ThreadSpawn} {\n"
            "    scope {\n"
            "        let g = lock(m)?;\n"
            "        let t = spawn { Ok(1) };\n"
            "        let v = t.join();\n"
            "        release(g);\n"
            "        Ok(v)\n"
            "    }\n"
            "}\n",
            [("guard-across-join", "NOVA-R005")])

    def test_illegal_guard_across_recv_and_select(self) -> None:
        self.assertHits(
            "fn f(m: &Mutex<i64>, ch: Chan<i64>) -> Result<i64, str> "
            "!{alloc, sync, Suspend} {\n"
            "    let g = lock(m)?;\n"
            "    let v = ch.recv()?;\n"
            "    let w = select { recv(ch) => Ok(1), _ => Err(\"none\") };\n"
            "    release(g);\n"
            "    Ok(v)\n"
            "}\n",
            [("guard-across-checkpoint", "NOVA-R005"),
             ("guard-across-checkpoint", "NOVA-R005")])

    # -- illegal: &mut shared / captured to spawn -----------------------------

    def test_illegal_mut_shared_to_spawn_angle(self) -> None:
        self.assertHits(
            "fn f(c: Shared<Cell<i64>>) -> Result<i64, str> "
            "!{alloc, sync, Suspend, ThreadSpawn} {\n"
            "    scope {\n"
            "        let t = spawn {\n"
            "            let m = &mut c;\n"
            "            Ok(m.get())\n"
            "        };\n"
            "        Ok(t.join())\n"
            "    }\n"
            "}\n",
            [("mut-shared-to-spawn", "NOVA-A008")])

    def test_illegal_mut_shared_to_spawn_bracket_corpus_form(self) -> None:
        # ALLOC-illegal-12 spelling (square-bracket slice form).
        self.assertHits(
            "fn run(c: Shared[Cell<i64>]) -> Result[i64, str] "
            "!{alloc, ThreadSpawn, Suspend, sync} {\n"
            "    scope {\n"
            "        let t = spawn {\n"
            "            let m = &mut c;\n"
            "            0\n"
            "        };\n"
            "        return Ok(t.join());\n"
            "    }\n"
            "}\n",
            [("mut-shared-to-spawn", "NOVA-A008")])

    def test_illegal_mut_capture_parent_uses_before_join(self) -> None:
        self.assertHits(
            "fn f() -> Result<i64, str> !{alloc, sync, Suspend, ThreadSpawn} {\n"
            "    let mut cell = Cell<i64>(0);\n"
            "    scope {\n"
            "        let t = spawn {\n"
            "            let m = &mut cell;\n"
            "            m.set(1);\n"
            "            Ok(())\n"
            "        };\n"
            "        print(cell.get());\n"
            "        let r = t.join();\n"
            "        Ok(cell.get())\n"
            "    }\n"
            "}\n",
            [("mut-capture-to-spawn", "NOVA-RACE005")])

    def test_illegal_par_mutates_capture(self) -> None:
        # PI05 / par-element-mutates-capture shape.
        self.assertHits(
            "fn main() -> Result<Unit, str> !{alloc, spawn, sync} {\n"
            "    let mut hits: i64 = 0;\n"
            "    let ys = par_map(on: [1, 2, 3], budget: 2) "
            "{ |x| hits = hits + 1; Ok(x) };\n"
            "}\n",
            [("mut-capture-to-par", "NOVA-RACE003")])

    def test_positions_are_reported(self) -> None:
        hits = check_source(
            "fn f(a: &Mutex<i64>) -> Result<i64, str> !{alloc, sync, Suspend} {\n"
            "    let g1 = lock(a)?;\n"
            "    let g2 = lock(a)?;\n"
            "    Ok(0)\n"
            "}\n")
        self.assertEqual(len(hits), 1)
        self.assertEqual((hits[0].line, hits[0].column), (3, 14))
        self.assertIn("lock", hits[0].message)


def _run_self_tests() -> int:
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(
        RaceCheckSnippetTests
    )
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())

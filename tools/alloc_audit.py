#!/usr/bin/env python3
"""Nova allocation audit: lexical heap-domain classification of ``.nova`` sites.

Static scanner (stdlib only, no parser dependency) in the discipline of
``tools/migrate_lint.py`` / ``tools/security_audit.py``: comments and
string/char/byte literals are masked (length- and newline-preserving)
before rules run, expressions inside ``"{...}"`` interpolation holes stay
visible, and a leading BOM is stripped. This is the gap-filling *static*
half of ``spec/SPEC-ALLOCATORS.md`` AL-A1 for today's tree: the spec's own
position (AL-A1/AL-A2, REVIEW P-20) is that no compiler allocator/audit
exists in the compiler path yet, so this tool classifies what can be
proved lexically and fail-closes everything else to ``UnknownHeap``
(AL-A4). It is NOT a checker and does not claim ``UnknownHeap = 0`` for
any build; see "Honest limits" below.

Allocation-site families recognised (heuristic definitions):

===================  =====================================================
construct            spelling (masked text)
===================  =====================================================
``alloc`` explicit   ``alloc[Domain]`` / ``alloc[h]`` followed by a
                     construction operand ``Type<...>(...)`` /
                     ``Type[...](...)`` / ``Type(...)``.
``alloc`` bare       ``alloc`` NOT in an ``!{...}`` effect set, NOT
                     followed by ``[``, with a following construction
                     operand (call parens required). The effect atom
                     ``!{alloc}`` is never a site.
``promote``          ``promote[Domain](x)`` -- a fresh allocation in the
                     target domain (AL-P4), counted as its own site.
``Vec``              ``Vec<T>(args)`` / ``Vec[T](args)`` / ``Vec(args)``
                     call form only; type mentions (``Vec<T>`` in a
                     signature/annotation, ``struct Vec<T>``,
                     ``impl<T> Vec<T>``) are not sites.
``String``           ``String(...)``, ``String::new/from*/with_capacity*(...)``,
                     ``<expr>.to_owned()``, a string literal bound by
                     ``let x: String = "..."``, and the stdlib free calls
                     ``from_utf8(/from_char(/str_to_owned(/to_string(``
                     (definitions ``fn name(...)`` excluded).
``Box``              ``Box<T>(...)`` / ``Box[T](...)`` / ``Box(...)`` /
                     ``Box::new(...)``. (Zero occurrences in the repo at
                     time of writing; recognised for the provisional
                     spelling so future fixtures are audited, not skipped.)
``str``              ``str(...)`` call (provisional fixture spelling,
                     e.g. ALLOC-legal-04, when not under ``alloc[...]``).
``ExplicitHeap``     ``ExplicitHeap(capacity: N)`` heap-instance creation.
``chan``             ``chan<T>(capacity: N)`` -- compiler buffer (AL-D5).
``spawn``            ``spawn { ... }`` -- task block / TCB (AL-D2 note).
===================  =====================================================

``push``/``push_str``/``grow``/``free``/``seal``/``clone_handle`` are
operations on an existing backing (growth or mode transitions), not new
allocation sites, and are deliberately NOT counted.

Domain classification (first match wins), mirroring AL-D6:

1. ``alloc[X]`` / ``promote[X]`` with canonical ``X`` in
   {ScopeArena, TaskScope, ExplicitHeap, Shared} -> declared domain
   (basis ``declared`` / ``promote``), regardless of lexical context.
2. ``alloc[h]`` where ``h`` is let-bound to ``ExplicitHeap(...)`` in the
   same file -> ``ExplicitHeap`` (basis ``declared-receiver``). An
   identifier that is not a known heap variable -> ``UnknownHeap``
   (basis ``unresolved-receiver``); any other bracket content ->
   ``UnknownHeap`` (basis ``bad-domain``).
3. ``X == RuntimeHeap`` named by user code -> domain ``RuntimeHeap``
   with diagnostic ``NOVA-A009`` (AL-D5/AL-D8: users cannot name it).
4. Bare/implicit sites (bare ``alloc``, ``Vec``/``String``/``Box``/``str``
   constructions, stdlib allocating calls):
   a. bound to / constructing ``Erased`` (``let e: Erased = alloc ...``,
      or operand type ``Erased``) -> ``UnknownHeap`` (``erased-binding``;
      the ALLOC-illegal-01 mechanism: identity lost, never defaulted).
   b. inside a ``comptime fn`` body -> ``RuntimeHeap`` (``comptime``, AL-D7).
   c. inside ``spawn { ... }`` -> ``TaskScope`` (``inferred-spawn``).
   d. else inside ``scope { ... }`` -> ``ScopeArena`` (``inferred-scope``).
   e. else if the binding annotation is ``Shared<...>``/``Sealed<...>``
      -> ``Shared`` (``inferred-published``).
   f. else if the file is under a ``stdlib/`` path segment ->
      ``RuntimeHeap`` (``stdlib-internal``, AL-D6).
   g. else if directly inside a ``fn``/``main`` body (the call
      activation arena, AL-D1 ``ScopeArena`` lifetime for a fn
      activation; steps b-f above are the more specific contexts and
      win first: ``comptime``/``spawn{}``/``scope{}``/published/stdlib)
      -> ``ScopeArena`` (``inferred-fn-activation``).
   h. else (outside any fn body) -> ``UnknownHeap`` (``no-context``)
      with ``NOVA-A001``.
   ``ExplicitHeap(...)`` creations are ``ExplicitHeap``
   (``heap-construction``); ``chan(...)``/``spawn{...}`` synthesized
   compiler sites are ``RuntimeHeap`` (``compiler-chan`` /
   ``compiler-spawn``) and never carry A009 (not user-named).

Diagnostics emitted per site: ``NOVA-A001`` (domain is ``UnknownHeap``)
and ``NOVA-A009`` (user-named ``RuntimeHeap``). Every other allocator
code (A002 legacy modes, A003 domain x mode matrix, A004 arena escape,
A005 non-quiescent growth, A006 illicit free, A007 sealed mutation,
A008 shared-mut escape, A010 aliased send, A011 destroy-before-join,
A012 runtime audit) is checker/runtime semantics: this lexical scanner
does NOT implement or claim them. A site with no diagnostic here is
fully classified, not proved legal -- e.g. ALLOC-illegal-04's
ScopeArena escape and ALLOC-illegal-05's TaskScope/Shared matrix
violation classify cleanly and are still illegal programs.

Bytes are static estimates, never measured runtime bytes:

- ``capacity: N`` (integer literal) x element size for ``Vec``/``Box``/
  ``chan``/``vec_with_capacity`` where the element is a known primitive
  (i8/u8/bool=1, i16/u16/f16=2, i32/u32/f32/char=4, i64/u64/f64=8,
  i128/u128=16). ``ExplicitHeap(capacity: N)`` counts N bytes (the
  fixtures denominate heap capacity in bytes).
- Scalar construction (``Cell<i64>(0)``, ``Box<i64>(v)``): element size.
- ``str("...")`` / ``String`` literal bindings: UTF-8 byte length of the
  literal (``None`` if it has interpolation holes or is not a literal).
- Everything else (``promote``, ``spawn``, ``to_owned()``, stdlib calls
  over dynamic input, non-literal capacity, unknown element type):
  ``bytes=None`` with a ``bytes_basis`` reason. Totals therefore report
  ``known_bytes`` and a count of unknown-bytes sites separately; the
  gate line ``UnknownHeap sites=<n> bytes=<b>`` sums known bytes only
  and passes only when ``sites=0`` (which implies no unknown-bytes
  Unknown sites).

Honest limits (read before trusting any count):

- Lexical, not semantic: no type checking, escape/mode/quiescence
  analysis, or interprocedural reasoning. Inference is lexical nesting
  (``fn`` body / ``scope{}`` / ``spawn{}`` braces) plus binding
  annotations only.
- Fn-activation inference is lexical ``fn``-body span membership, not
  scoping/escape analysis: any bare construction inside a ``fn`` body
  (outside ``comptime``/``spawn{}``/``scope{}``, which take precedence)
  is ``ScopeArena`` (``inferred-fn-activation``; AL-D1 call-activation
  arena). Escape past return/scope (NOVA-A004) is checker semantics
  and is not claimed. A bare construction outside any fn body still
  fails closed to ``UnknownHeap`` (``no-context``), as do erased and
  unresolved/bad-domain ``alloc[...]`` sites.
- ``seal(x)``/``clone_handle(x)`` do not imply the ``Shared`` domain
  (AL-M3: sealing does not change domain); only a ``Shared``/``Sealed``
  binding annotation triggers inferred-published above.
- ``scope{}`` frames and ``select{}`` queues are not synthesized as
  compiler sites (only ``chan`` buffers and ``spawn`` blocks are);
  one ``spawn {`` is one syntactic site, which need not equal one TCB.
- Stdlib attribution is by call site, not by callee body (AL-D5 wants
  the stdlib site); stdlib bodies are ``fail .Todo`` skeletons today.
- Disguise variants under ``conformance/disguised/`` are scanned as
  ordinary files, so whole-repo counts multiply each disguised fixture
  (original + blank/comments/rename/ws copies). Pass explicit paths
  (e.g. ``conformance/legal conformance/illegal stdlib``) for
  canonical-fixture counts.
- Element sizes assume the usual primitive widths; aggregate/generic
  element sizes are unknown. String literal lengths decode common
  escapes only.

Usage:
    python3 tools/alloc_audit.py                    # scan whole repo (.nova)
    python3 tools/alloc_audit.py conformance/legal stdlib/
    python3 tools/alloc_audit.py --json path/...
    python3 tools/alloc_audit.py --all              # text: list every site
    python3 tools/alloc_audit.py --self-test        # snippet tests
    python3 tools/alloc_audit.py -                  # stdin

With no paths, the repo root (parent of ``tools/``, or ``--root``) is
scanned recursively for ``*.nova``. Sites under ``conformance/illegal/``
are reported with ``expected_illegal: true`` and do not fail the audit
unless ``--strict`` is given.

Exit status: 0 = gate clean (no failing A001/A009 sites), 1 = failing
sites, 2 = usage/IO error.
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
    "Site",
    "audit_source",
    "scan_source",
    "audit_nova_source",
    "scan_paths",
    "summarize",
    "mask_comments_and_literals",
    "DOMAINS",
    "main",
]

# Canonical domain order for reports (AL-A4 encodings are
# UnknownHeap=0, ScopeArena=1, TaskScope=2, ExplicitHeap=3, Shared=4,
# RuntimeHeap=5; report order here follows the task listing).
DOMAINS = ("ScopeArena", "TaskScope", "ExplicitHeap", "Shared", "RuntimeHeap", "Unknown")
_CANONICAL = frozenset(DOMAINS[:5])

_ELEMENT_SIZES = {
    "i8": 1, "u8": 1, "bool": 1,
    "i16": 2, "u16": 2, "f16": 2,
    "i32": 4, "u32": 4, "f32": 4, "char": 4,
    "i64": 8, "u64": 8, "f64": 8,
    "i128": 16, "u128": 16,
}

_CHAR_RE = re.compile(r"'(?:\\.|[^'\\\n])'")
_IDENT_RE = re.compile(r"[A-Za-z_][\w]*")
_FN_WORD_RE = re.compile(r"\bfn\s*$")


# ---------------------------------------------------------------------------
# Site
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Site:
    path: str
    line: int
    column: int
    end_line: int
    end_column: int
    domain: str  # ScopeArena|TaskScope|ExplicitHeap|Shared|RuntimeHeap|Unknown
    basis: str  # declared|promote|declared-receiver|inferred-*|... (see docstring)
    construct: str  # alloc|promote|Vec|String|Box|str|ExplicitHeap|chan|spawn|...
    binding: str | None  # let-bound variable name, if lexically visible
    bytes: int | None  # static estimate; None = not lexically known
    bytes_basis: str
    code: str | None  # NOVA-A001 | NOVA-A009 | None
    message: str
    fix: str
    snippet: str
    expected_illegal: bool = False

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
            "path": self.path,
            "line": self.line,
            "column": self.column,
            "end_line": self.end_line,
            "end_column": self.end_column,
            "span": self.span,
            "domain": self.domain,
            "basis": self.basis,
            "construct": self.construct,
            "binding": self.binding,
            "bytes": self.bytes,
            "bytes_basis": self.bytes_basis,
            "code": self.code,
            "message": self.message,
            "help": self.fix,
            "fix": self.fix,
            "snippet": self.snippet,
            "expected_illegal": self.expected_illegal,
        }

    def format_text(self) -> str:
        if self.code:
            return (
                f"{self.path}:{self.line}:{self.column}: "
                f"error[{self.code}]: {self.message} | help: {self.fix}"
            )
        size = "?" if self.bytes is None else str(self.bytes)
        return (
            f"{self.path}:{self.line}:{self.column}: "
            f"site domain={self.domain} basis={self.basis} "
            f"construct={self.construct} bytes={size} `{self.snippet}`"
        )


# ---------------------------------------------------------------------------
# Masking comments and literals (offsets and newlines preserved)
# Same discipline as tools/migrate_lint.py / tools/security_audit.py.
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
# Lexical helpers (operate on masked text unless noted)
# ---------------------------------------------------------------------------


def _line_col(text: str, offset: int) -> tuple[int, int]:
    line = text.count("\n", 0, offset) + 1
    line_start = text.rfind("\n", 0, offset) + 1
    return line, offset - line_start + 1


def _is_illegal_fixture(path: str) -> bool:
    parts = [p for p in path.replace("\\", "/").split("/") if p not in ("", ".")]
    return any(
        parts[i] == "conformance" and parts[i + 1] == "illegal"
        for i in range(len(parts) - 1)
    )


def _is_stdlib_path(path: str) -> bool:
    parts = [seg for seg in path.replace("\\", "/").split("/") if seg not in ("", ".")]
    return "stdlib" in parts


def _skip_ws(text: str, i: int) -> int:
    while i < len(text) and text[i].isspace():
        i += 1
    return i


def _prev_nonws_char(text: str, i: int) -> str:
    i -= 1
    while i >= 0 and text[i].isspace():
        i -= 1
    return text[i] if i >= 0 else ""


def _snippet(text: str, a: int, b: int, limit: int = 90) -> str:
    s = " ".join(text[a:b].split())
    return s if len(s) <= limit else s[: limit - 3] + "..."


def _parse_balanced(text: str, i: int, opener: str, closer: str) -> tuple[int, int, int]:
    """Parse from ``text[i] == opener``. Returns (inner_start, inner_end, end).

    ``end`` is just past the matching closer (or len(text) if unbalanced).
    Depth counts only the given opener/closer pair; masked literals keep
    stray brackets in strings/comments from skewing the count.
    """
    assert text[i] == opener
    depth = 0
    j = i
    n = len(text)
    while j < n:
        c = text[j]
        if c == opener:
            depth += 1
        elif c == closer:
            depth -= 1
            if depth == 0:
                return i + 1, j, j + 1
        j += 1
    return i + 1, n, n


def _match_brace(text: str, open_idx: int) -> int:
    _a, _b, end = _parse_balanced(text, open_idx, "{", "}")
    return end


def _in_spans(pos: int, spans: list[tuple[int, int]]) -> bool:
    return any(a <= pos < b for a, b in spans)


def _effect_spans(masked: str) -> list[tuple[int, int]]:
    """Spans of ``!{...}`` effect sets (effect atoms are never sites)."""
    spans: list[tuple[int, int]] = []
    for m in re.finditer(r"!(?=\s*\{)", masked):
        j = _skip_ws(masked, m.end())
        if j < len(masked) and masked[j] == "{":
            spans.append((m.start(), _match_brace(masked, j)))
    return spans


def _block_spans(masked: str, keyword: str) -> list[tuple[int, int]]:
    """(open_brace, end) spans for ``keyword { ... }`` blocks."""
    spans: list[tuple[int, int]] = []
    for m in re.finditer(r"(?<![\w.])" + keyword + r"\s*\{", masked):
        open_idx = masked.index("{", m.start(), m.end() + 1)
        spans.append((open_idx, _match_brace(masked, open_idx)))
    return spans


_FN_RE = re.compile(
    r"(?<![\w.])(?P<comptime>comptime\s+)?(?:pub\s+)?fn\s+(?P<name>[A-Za-z_][\w]*)"
)


def _fn_body_span_at(masked: str, i: int) -> tuple[int, int] | None:
    """Body span after an ``fn`` header (scan starts just past the name).

    Skips ``!{...}`` effect sets; returns ``None`` for a body-less
    declaration (``;``) or when an enclosing ``}`` closes first.
    """
    n = len(masked)
    while i < n:
        c = masked[i]
        if c in ";}":
            return None
        if c == "!":
            j = _skip_ws(masked, i + 1)
            if j < n and masked[j] == "{":
                i = _match_brace(masked, j)
                continue
            i += 1
            continue
        if c == "{":
            return (i, _match_brace(masked, i))
        i += 1
    return None


def _fn_body_spans(masked: str, *, comptime_only: bool = False) -> list[tuple[int, int]]:
    """Body spans of ``fn`` definitions (optionally only ``comptime fn``)."""
    spans: list[tuple[int, int]] = []
    for m in _FN_RE.finditer(masked):
        if comptime_only and not m.group("comptime"):
            continue
        span = _fn_body_span_at(masked, m.end())
        if span is not None:
            spans.append(span)
    return spans


def _comptime_body_spans(masked: str) -> list[tuple[int, int]]:
    """Body spans of ``comptime fn`` definitions (AL-D7)."""
    return _fn_body_spans(masked, comptime_only=True)


def _heap_var_names(masked: str) -> set[str]:
    """Variables let-bound to ``ExplicitHeap(...)`` in this file."""
    names: set[str] = set()
    rx = re.compile(
        r"\blet\s+(?:mut\s+)?(?P<name>[A-Za-z_][\w]*)"
        r"(?:\s*:[^=;\n]+)?\s*=\s*ExplicitHeap\s*\("
    )
    for m in rx.finditer(masked):
        names.add(m.group("name"))
    return names


def _statement_start(masked: str, pos: int) -> int:
    """Offset just past the nearest preceding ``;``, ``{`` or ``}``."""
    best = -1
    for ch in ";{}":
        k = masked.rfind(ch, 0, pos)
        if k > best:
            best = k
    return best + 1


def _binding_name(segment: str) -> str | None:
    """Last ``let`` binding (or plain assignment target) in a statement prefix."""
    binding: str | None = None
    for m in re.finditer(r"\blet\s+(?:mut\s+)?([A-Za-z_][\w]*)", segment):
        binding = m.group(1)
    if binding is None:
        m = re.search(r"^\s*([A-Za-z_][\w]*)\s*=(?!=)", segment)
        if m:
            binding = m.group(1)
    return binding


def _split_top_level(inner: str) -> list[str]:
    parts: list[str] = []
    depth = 0
    start = 0
    for idx, c in enumerate(inner):
        if c in "<[(":
            depth += 1
        elif c in ">])":
            depth -= 1
        elif c == "," and depth == 0:
            parts.append(inner[start:idx])
            start = idx + 1
    parts.append(inner[start:])
    return parts


def _elem_size(elem_inner: str | None) -> int | None:
    """Primitive element size from a generic argument list, else None."""
    if not elem_inner:
        return None
    first = _split_top_level(elem_inner)[0].strip()
    first = re.sub(r"^[&*\s]+", "", first)
    first = re.sub(r"^(?:mut|ref)\s+", "", first).strip()
    if "<" in first or "[" in first or "(" in first:
        return None  # aggregate / nested generic: size not lexically known
    first = first.split("::")[-1].strip()
    return _ELEMENT_SIZES.get(first)


def _capacity_literal(call_inner_masked: str) -> int | None:
    m = re.search(r"capacity\s*:\s*(\d[\d_]*)(?![\w])", call_inner_masked)
    if not m:
        return None
    try:
        return int(m.group(1).replace("_", ""))
    except ValueError:
        return None


def _utf8_len_unescaped(inner: str) -> int:
    """UTF-8 byte length of a raw string-literal body (common escapes only)."""
    total = 0
    i = 0
    simple = {"n": "\n", "t": "\t", "r": "\r", "0": "\0", "\\": "\\", '"': '"', "'": "'"}
    while i < len(inner):
        c = inner[i]
        if c == "\\" and i + 1 < len(inner):
            nxt = inner[i + 1]
            if nxt == "u" and i + 2 < len(inner) and inner[i + 2] == "{":
                j = inner.find("}", i + 3)
                if j != -1:
                    try:
                        total += len(chr(int(inner[i + 3 : j] or "0", 16)).encode("utf-8"))
                    except (ValueError, OverflowError):
                        total += 1
                    i = j + 1
                    continue
            total += len(simple.get(nxt, nxt).encode("utf-8"))
            i += 2
            continue
        total += len(c.encode("utf-8"))
        i += 1
    return total


def _has_interpolation_hole(inner: str) -> bool:
    i = 0
    while i < len(inner):
        c = inner[i]
        if c == "\\":
            i += 2
            continue
        if c == "{":
            if i + 1 < len(inner) and inner[i + 1] == "{":
                i += 2
                continue
            return True
        i += 1
    return False


def _parse_string_literal_at(original: str, i: int) -> tuple[int | None, int, bool] | None:
    """Parse a ``"..."`` (optionally ``b"..."``) literal at offset ``i``.

    Returns (utf8_len or None, end_offset, has_hole), or None if no
    literal starts there / it is unterminated at a newline.
    """
    n = len(original)
    if i < n and original[i] == "b" and i + 1 < n and original[i + 1] == '"':
        i += 1
    if i >= n or original[i] != '"':
        return None
    j = i + 1
    while j < n:
        c = original[j]
        if c == "\\":
            j += 2
            continue
        if c == '"':
            inner = original[i + 1 : j]
            if _has_interpolation_hole(inner):
                return None, j + 1, True
            return _utf8_len_unescaped(inner), j + 1, False
        if c == "\n":
            return None
        j += 1
    return None


def _parse_operand(masked: str, i: int) -> dict | None:
    """Parse ``Ident<...>(...)`` / ``Ident[...](...)`` / ``Ident(...)`` at ``i``.

    Returns dict(name, elem_inner, elem_span, call_open, call_inner_end,
    call_end, end) with call fields None when no call parens follow.
    """
    i = _skip_ws(masked, i)
    m = _IDENT_RE.match(masked, i)
    if not m:
        return None
    name = m.group(0)
    j = _skip_ws(masked, m.end())
    elem_inner: str | None = None
    if j < len(masked) and masked[j] in "<[":
        closer = ">" if masked[j] == "<" else "]"
        a, b, j2 = _parse_balanced(masked, j, masked[j], closer)
        elem_inner = masked[a:b]
        j = _skip_ws(masked, j2)
    if j < len(masked) and masked[j] == "(":
        a, b, end = _parse_balanced(masked, j, "(", ")")
        return {
            "name": name,
            "elem_inner": elem_inner,
            "call_open": j,
            "call_inner_start": a,
            "call_inner_end": b,
            "call_end": end,
            "end": end,
        }
    return {
        "name": name,
        "elem_inner": elem_inner,
        "call_open": None,
        "call_inner_start": None,
        "call_inner_end": None,
        "call_end": None,
        "end": j,
    }


def _is_fn_definition(masked_prefix: str) -> bool:
    """True when the prefix ends with ``fn`` (a definition, not a call)."""
    return bool(_FN_WORD_RE.search(masked_prefix))


# ---------------------------------------------------------------------------
# Bytes estimation
# ---------------------------------------------------------------------------


def _estimate_bytes(
    construct: str,
    elem_inner: str | None,
    call_open: int | None,
    call_inner: str | None,
    original: str,
    operand_name: str | None = None,
) -> tuple[int | None, str]:
    """Static byte estimate for one construction. See module docstring."""
    kind = operand_name or construct
    if kind in ("Vec", "Box", "chan", "vec_with_capacity"):
        if call_inner is not None:
            cap = _capacity_literal(call_inner)
            if cap is not None:
                size = _elem_size(elem_inner)
                if size is not None:
                    return cap * size, "capacity-literal x elem-size"
                return None, "capacity-literal, unknown elem size"
            if "capacity" in call_inner:
                return None, "capacity-not-a-literal"
        size = _elem_size(elem_inner)
        if size is not None:
            return size, "scalar-elem-size"
        return None, "no lexical size (unknown elem / no capacity)"
    if kind in ("str", "String"):
        if call_open is not None:
            lit = _parse_string_literal_at(original, _skip_ws(original, call_open + 1))
            if lit is not None:
                nbytes, _end, has_hole = lit
                if has_hole:
                    return None, "string literal with interpolation holes"
                return nbytes, "string-literal utf8 len"
        return None, "dynamic string construction"
    if kind in ("spawn", "promote", "to_owned"):
        return None, "size-not-lexical"
    # Generic operand (Cell<T>, custom types, ...): scalar elem size if known.
    size = _elem_size(elem_inner)
    if size is not None and call_open is not None:
        return size, "scalar-elem-size"
    return None, "no lexical size"


# ---------------------------------------------------------------------------
# Core audit
# ---------------------------------------------------------------------------

_A001_FIX = (
    "write alloc[ScopeArena|TaskScope|ExplicitHeap|Shared] explicitly, or "
    "place the construction inside a fn body (its ScopeArena activation "
    "arena) / scope { ... } / spawn { ... } so the AL-D6 inference "
    "applies; never rely on a RuntimeHeap default"
)
_A009_FIX = (
    "allocate in ScopeArena/TaskScope/ExplicitHeap/Shared; RuntimeHeap is "
    "reserved for compiler-generated chan/spawn/scope sites (AL-D5)"
)


def audit_source(text: str, path: str = "<snippet>") -> list[Site]:
    """Audit one Nova source string; return sites sorted by position."""
    if text.startswith("\ufeff"):
        text = text[1:]
    original = text
    masked = mask_comments_and_literals(text)
    expected_illegal = _is_illegal_fixture(path)
    is_stdlib = _is_stdlib_path(path)

    effect_spans = _effect_spans(masked)
    scope_spans = _block_spans(masked, "scope")
    spawn_spans = _block_spans(masked, "spawn")
    comptime_spans = _comptime_body_spans(masked)
    fn_spans = _fn_body_spans(masked)
    heap_vars = _heap_var_names(masked)

    claimed: list[tuple[int, int]] = []

    def in_claimed(pos: int) -> bool:
        return _in_spans(pos, claimed)

    # Raw hits collected in priority order; each becomes a Site at the end.
    raw: list[dict] = []

    def add_raw(hit: dict) -> None:
        claimed.append((hit["start"], hit["end"]))
        raw.append(hit)

    def classify_implicit(start: int, operand_name: str | None) -> tuple[str, str]:
        seg_start = _statement_start(masked, start)
        segment = masked[seg_start:start]
        erased = bool(re.search(r":\s*Erased\b", segment)) or operand_name == "Erased"
        if erased:
            return "Unknown", "erased-binding"
        if _in_spans(start, comptime_spans):
            return "RuntimeHeap", "comptime"
        if _in_spans(start, spawn_spans):
            return "TaskScope", "inferred-spawn"
        if _in_spans(start, scope_spans):
            return "ScopeArena", "inferred-scope"
        if re.search(r":\s*(?:Shared|Sealed)\s*[<\[]", segment):
            return "Shared", "inferred-published"
        if is_stdlib:
            return "RuntimeHeap", "stdlib-internal"
        # Directly in a fn/main body: the fn activation arena (AL-D1).
        # comptime/spawn/scope/published/stdlib above are more specific.
        if _in_spans(start, fn_spans):
            return "ScopeArena", "inferred-fn-activation"
        return "Unknown", "no-context"

    def resolve_bracket(content: str, is_promote: bool) -> tuple[str, str, bool]:
        """(domain, basis, user_named_runtimeheap) for alloc[X]/promote[X]."""
        content = content.strip()
        if content in _CANONICAL:
            if content == "RuntimeHeap":
                return "RuntimeHeap", ("promote" if is_promote else "declared"), True
            return content, ("promote" if is_promote else "declared"), False
        if not is_promote and _IDENT_RE.fullmatch(content):
            if content in heap_vars:
                return "ExplicitHeap", "declared-receiver", False
            return "Unknown", "unresolved-receiver", False
        return "Unknown", "bad-domain", False

    # -- 1. explicit alloc[...] --------------------------------------------
    for m in re.finditer(r"(?<![\w.])alloc\s*\[", masked):
        start = m.start()
        if in_claimed(start):
            continue
        bracket_open = masked.index("[", start, m.end())
        a, b, bracket_end = _parse_balanced(masked, bracket_open, "[", "]")
        content = masked[a:b]
        operand = _parse_operand(masked, bracket_end)
        end = bracket_end
        construct = "alloc"
        operand_name = None
        elem_inner = None
        call_open = None
        call_inner = None
        if operand is not None and operand["call_open"] is not None:
            operand_name = operand["name"]
            elem_inner = operand["elem_inner"]
            call_open = operand["call_open"]
            call_inner = masked[operand["call_inner_start"] : operand["call_inner_end"]]
            end = operand["call_end"]
            if end < len(masked) and masked[end] == "?":
                end += 1
        elif operand is not None:
            operand_name = operand["name"]
            elem_inner = operand["elem_inner"]
            end = operand["end"]
        domain, basis, user_rh = resolve_bracket(content, is_promote=False)
        # An Erased operand loses domain identity even under alloc[..]
        # only when the bracket itself failed to name a domain; a
        # canonical declared domain is provable, so it wins.
        if domain == "Unknown" and operand_name == "Erased":
            basis = "erased-binding"
        nbytes, bytes_basis = _estimate_bytes(
            construct, elem_inner, call_open, call_inner, original, operand_name
        )
        add_raw(
            {
                "start": start,
                "end": end,
                "construct": construct,
                "domain": domain,
                "basis": basis,
                "user_runtimeheap": user_rh,
                "bytes": nbytes,
                "bytes_basis": bytes_basis,
                "bracket": content.strip(),
            }
        )

    # -- 2. promote[Domain](...) --------------------------------------------
    for m in re.finditer(r"(?<![\w.])promote\s*\[", masked):
        start = m.start()
        if in_claimed(start):
            continue
        bracket_open = masked.index("[", start, m.end())
        a, b, bracket_end = _parse_balanced(masked, bracket_open, "[", "]")
        content = masked[a:b]
        j = _skip_ws(masked, bracket_end)
        end = bracket_end
        if j < len(masked) and masked[j] == "(":
            _a2, _b2, end = _parse_balanced(masked, j, "(", ")")
            if end < len(masked) and masked[end] == "?":
                end += 1
        domain, basis, user_rh = resolve_bracket(content, is_promote=True)
        add_raw(
            {
                "start": start,
                "end": end,
                "construct": "promote",
                "domain": domain,
                "basis": basis,
                "user_runtimeheap": user_rh,
                "bytes": None,
                "bytes_basis": "promote-copies-source-size-not-lexical",
                "bracket": content.strip(),
            }
        )

    # -- 3. ExplicitHeap(capacity: N) ---------------------------------------
    for m in re.finditer(r"(?<![\w.])ExplicitHeap\s*\(\s*capacity\s*:\s*(\d[\d_]*)", masked):
        start = m.start()
        if in_claimed(start):
            continue
        call_open = masked.index("(", start, m.end())
        _a, _b, end = _parse_balanced(masked, call_open, "(", ")")
        if end < len(masked) and masked[end] == "?":
            end += 1
        try:
            nbytes: int | None = int(m.group(1).replace("_", ""))
            bytes_basis = "heap-capacity-bytes"
        except ValueError:
            nbytes, bytes_basis = None, "heap-capacity-not-a-literal"
        add_raw(
            {
                "start": start,
                "end": end,
                "construct": "ExplicitHeap",
                "domain": "ExplicitHeap",
                "basis": "heap-construction",
                "user_runtimeheap": False,
                "bytes": nbytes,
                "bytes_basis": bytes_basis,
            }
        )

    # -- 4. chan<T>(capacity: N) compiler buffers ----------------------------
    for m in re.finditer(r"(?<![\w.])chan\s*(?:<|\[|\()", masked):
        start = m.start()
        if in_claimed(start):
            continue
        # Only the lowercase call spelling is a construction site.
        operand_like = _parse_operand(masked, start)
        # _parse_operand expects a leading identifier; `chan` qualifies.
        if operand_like is None or operand_like["call_open"] is None:
            continue
        call_inner = masked[
            operand_like["call_inner_start"] : operand_like["call_inner_end"]
        ]
        if _capacity_literal(call_inner) is None and "capacity" not in call_inner:
            continue  # chan(...) without capacity: not the fixture spelling
        end = operand_like["call_end"]
        if end < len(masked) and masked[end] == "?":
            end += 1
        nbytes, bytes_basis = _estimate_bytes(
            "chan", operand_like["elem_inner"], operand_like["call_open"], call_inner, original
        )
        add_raw(
            {
                "start": start,
                "end": end,
                "construct": "chan",
                "domain": "RuntimeHeap",
                "basis": "compiler-chan",
                "user_runtimeheap": False,
                "bytes": nbytes,
                "bytes_basis": bytes_basis,
            }
        )

    # -- 5. spawn { ... } task blocks ----------------------------------------
    for m in re.finditer(r"(?<![\w.])spawn\s*\{", masked):
        start = m.start()
        if in_claimed(start):
            continue
        open_idx = masked.index("{", start, m.end() + 1)
        add_raw(
            {
                "start": start,
                "end": open_idx + 1,
                "construct": "spawn",
                "domain": "RuntimeHeap",
                "basis": "compiler-spawn",
                "user_runtimeheap": False,
                "bytes": None,
                "bytes_basis": "task-block-size-not-lexical",
            }
        )

    # -- 6. bare alloc <operand>(...) -----------------------------------------
    for m in re.finditer(r"(?<![\w.])alloc\b", masked):
        start = m.start()
        if in_claimed(start) or _in_spans(start, effect_spans):
            continue
        nxt = _skip_ws(masked, m.end())
        if nxt < len(masked) and masked[nxt] == "[":
            continue  # explicit form handled above
        operand = _parse_operand(masked, nxt)
        if operand is None or operand["call_open"] is None:
            continue  # identifier use / declaration named alloc: not a site
        end = operand["call_end"]
        if end < len(masked) and masked[end] == "?":
            end += 1
        domain, basis = classify_implicit(start, operand["name"])
        call_inner = masked[operand["call_inner_start"] : operand["call_inner_end"]]
        nbytes, bytes_basis = _estimate_bytes(
            "alloc",
            operand["elem_inner"],
            operand["call_open"],
            call_inner,
            original,
            operand["name"],
        )
        add_raw(
            {
                "start": start,
                "end": end,
                "construct": "alloc",
                "domain": domain,
                "basis": basis,
                "user_runtimeheap": False,
                "bytes": nbytes,
                "bytes_basis": bytes_basis,
            }
        )

    # -- 7. implicit Vec / Box constructions ---------------------------------
    def implicit_generic(construct_name: str, pattern_src: str, extra_new: bool = False) -> None:
        for m in re.finditer(pattern_src, masked):
            start = m.start()
            if in_claimed(start):
                continue
            operand = _parse_operand(masked, start)
            if operand is None:
                continue
            if extra_new:
                # Box::new(...) form: name is Box, ::new(...) follows.
                # (Box<T>(...) call form falls through to the normal path.)
                j = _skip_ws(masked, m.end())
                if masked.startswith("::", j):
                    k = _skip_ws(masked, j + 2)
                    nm = _IDENT_RE.match(masked, k)
                    if nm and nm.group(0) == "new":
                        p = _skip_ws(masked, nm.end())
                        if p < len(masked) and masked[p] == "(":
                            _a3, _b3, end3 = _parse_balanced(masked, p, "(", ")")
                            domain, basis = classify_implicit(start, "Box")
                            nbytes, bytes_basis = _estimate_bytes(
                                "Box", None, p, masked[_a3:_b3], original
                            )
                            add_raw(
                                {
                                    "start": start,
                                    "end": end3,
                                    "construct": "Box",
                                    "domain": domain,
                                    "basis": basis,
                                    "user_runtimeheap": False,
                                    "bytes": nbytes,
                                    "bytes_basis": bytes_basis,
                                }
                            )
                    continue
            if operand["call_open"] is None:
                continue  # type mention, not a construction
            end = operand["call_end"]
            if end < len(masked) and masked[end] == "?":
                end += 1
            domain, basis = classify_implicit(start, construct_name)
            call_inner = masked[operand["call_inner_start"] : operand["call_inner_end"]]
            nbytes, bytes_basis = _estimate_bytes(
                construct_name,
                operand["elem_inner"],
                operand["call_open"],
                call_inner,
                original,
            )
            add_raw(
                {
                    "start": start,
                    "end": end,
                    "construct": construct_name,
                    "domain": domain,
                    "basis": basis,
                    "user_runtimeheap": False,
                    "bytes": nbytes,
                    "bytes_basis": bytes_basis,
                }
            )

    implicit_generic("Vec", r"(?<![\w.])Vec(?=\s*(?:<|\[|\())")
    implicit_generic("Box", r"(?<![\w.])Box(?=\s*(?:<|\[|\(|::))", extra_new=True)

    # -- 8. implicit String / str constructions -------------------------------
    # str(...) and String(...) calls.
    for construct_name, pat in (
        ("str", r"(?<![\w.])str\s*\("),
        ("String", r"(?<![\w.])String\s*\("),
        (
            "String",
            r"(?<![\w.])String\s*::\s*(?:new|from\w*|with_capacity\w*)\s*\(",
        ),
    ):
        for m in re.finditer(pat, masked):
            start = m.start()
            if in_claimed(start):
                continue
            call_open = masked.index("(", start, m.end())
            _a, _b, end = _parse_balanced(masked, call_open, "(", ")")
            if end < len(masked) and masked[end] == "?":
                end += 1
            domain, basis = classify_implicit(start, construct_name)
            nbytes, bytes_basis = _estimate_bytes(
                construct_name, None, call_open, masked[_a:_b], original
            )
            add_raw(
                {
                    "start": start,
                    "end": end,
                    "construct": construct_name,
                    "domain": domain,
                    "basis": basis,
                    "user_runtimeheap": False,
                    "bytes": nbytes,
                    "bytes_basis": bytes_basis,
                }
            )

    # .to_owned() -> owned String (text.md TX-CONV).
    for m in re.finditer(r"\.to_owned\s*\(\s*\)", masked):
        start = m.start()
        if in_claimed(start):
            continue
        end = m.end()
        if end < len(masked) and masked[end] == "?":
            end += 1
        domain, basis = classify_implicit(start, "String")
        add_raw(
            {
                "start": start,
                "end": end,
                "construct": "to_owned",
                "domain": domain,
                "basis": basis,
                "user_runtimeheap": False,
                "bytes": None,
                "bytes_basis": "dynamic-source-length",
            }
        )

    # String literal bound directly: let x: String = "...";
    for m in re.finditer(r":\s*String\s*=", masked):
        eq = masked.index("=", m.start(), m.end())
        lit_start = _skip_ws(original, eq + 1)
        lit = _parse_string_literal_at(original, lit_start)
        if lit is None:
            continue
        nbytes, lit_end, has_hole = lit
        if in_claimed(lit_start):
            continue
        domain, basis = classify_implicit(lit_start, "String")
        add_raw(
            {
                "start": lit_start,
                "end": lit_end,
                "construct": "String",
                "domain": domain,
                "basis": basis,
                "user_runtimeheap": False,
                "bytes": None if has_hole else nbytes,
                "bytes_basis": (
                    "string literal with interpolation holes"
                    if has_hole
                    else "string-literal utf8 len"
                ),
            }
        )

    # -- 9. stdlib allocating calls (free-function spellings) -----------------
    for m in re.finditer(
        r"(?<![\w.])vec_with_capacity\s*(?:<[^>\n]*>)?\s*\(", masked
    ):
        start = m.start()
        if in_claimed(start) or _is_fn_definition(masked[:start]):
            continue
        call_open = masked.index("(", start, m.end())
        a, b, end = _parse_balanced(masked, call_open, "(", ")")
        if end < len(masked) and masked[end] == "?":
            end += 1
        # Element type is not visible at a vec_with_capacity call without
        # turbofish; salvage it from <...> when present.
        elem_inner = None
        lt = masked.find("<", start, call_open)
        if lt != -1:
            ga, gb, _ge = _parse_balanced(masked, lt, "<", ">")
            elem_inner = masked[ga:gb]
        domain, basis = classify_implicit(start, "Vec")
        nbytes, bytes_basis = _estimate_bytes(
            "vec_with_capacity", elem_inner, call_open, masked[a:b], original
        )
        add_raw(
            {
                "start": start,
                "end": end,
                "construct": "vec_with_capacity",
                "domain": domain,
                "basis": basis,
                "user_runtimeheap": False,
                "bytes": nbytes,
                "bytes_basis": bytes_basis,
            }
        )

    for m in re.finditer(
        r"(?<![\w.])(from_utf8|from_char|str_to_owned|to_string)\s*\(", masked
    ):
        start = m.start()
        if in_claimed(start) or _is_fn_definition(masked[:start]):
            continue
        if _prev_nonws_char(masked, start) == ".":
            continue  # method spelling: not the stdlib free-call heuristic
        call_open = masked.index("(", start, m.end())
        _a, _b, end = _parse_balanced(masked, call_open, "(", ")")
        if end < len(masked) and masked[end] == "?":
            end += 1
        domain, basis = classify_implicit(start, "String")
        add_raw(
            {
                "start": start,
                "end": end,
                "construct": m.group(1),
                "domain": domain,
                "basis": basis,
                "user_runtimeheap": False,
                "bytes": None,
                "bytes_basis": "dynamic-source-length",
            }
        )

    # -- materialise Sites -----------------------------------------------------
    sites: list[Site] = []
    seen: set[tuple[int, str]] = set()
    for hit in sorted(raw, key=lambda h: (h["start"], h["end"])):
        key = (hit["start"], hit["construct"])
        if key in seen:
            continue
        seen.add(key)
        start, end = hit["start"], hit["end"]
        line, col = _line_col(masked, start)
        end_line, end_col = _line_col(masked, end)
        seg_start = _statement_start(masked, start)
        binding = _binding_name(masked[seg_start:start])
        domain = hit["domain"]
        code: str | None = None
        message = ""
        fix = ""
        if hit.get("user_runtimeheap"):
            code = "NOVA-A009"
            message = (
                "user code names RuntimeHeap at an allocation site "
                f"(`{_snippet(original, start, min(end, start + 40))}`): "
                "RuntimeHeap sites are compiler/stdlib-attributed only "
                "(AL-D5/AL-D8)"
            )
            fix = _A009_FIX
        elif domain == "Unknown":
            code = "NOVA-A001"
            snippet0 = _snippet(original, start, end)
            where = {
                "erased-binding": "allocation erased to `Erased`: domain identity is lost at the site",
                "unresolved-receiver": "alloc[..] receiver is not a known ExplicitHeap variable in this file",
                "bad-domain": "alloc[..]/promote[..] does not name a canonical heap domain",
                "no-context": "no lexical heap context (outside any fn body, not in scope{}/spawn{}, no alloc[Domain], not stdlib-internal)",
            }.get(hit["basis"], "domain unprovable by this scanner")
            message = (
                f"allocation site classified UnknownHeap: {where} "
                f"(`{snippet0}`); fail-closed per AL-D6/AL-A4 (never a "
                "silent RuntimeHeap default)"
            )
            fix = _A001_FIX
        sites.append(
            Site(
                path=path,
                line=line,
                column=col,
                end_line=end_line,
                end_column=end_col,
                domain=domain,
                basis=hit["basis"],
                construct=hit["construct"],
                binding=binding,
                bytes=hit["bytes"],
                bytes_basis=hit["bytes_basis"],
                code=code,
                message=message,
                fix=fix,
                snippet=_snippet(original, start, end),
                expected_illegal=expected_illegal,
            )
        )
    sites.sort(key=lambda s: (s.line, s.column, s.construct))
    return sites


scan_source = audit_source
audit_nova_source = audit_source


# ---------------------------------------------------------------------------
# Summary / tree scanning / CLI
# ---------------------------------------------------------------------------


def summarize(sites: list[Site]) -> dict:
    """Aggregate counts: per-domain sites/known-bytes/unknown-bytes + gate line."""
    by_domain: dict[str, dict] = {}
    for d in DOMAINS:
        ds = [s for s in sites if s.domain == d]
        by_domain[d] = {
            "sites": len(ds),
            "bytes": sum(s.bytes for s in ds if s.bytes is not None),
            "unknown_bytes_sites": sum(1 for s in ds if s.bytes is None),
        }
    unknown = by_domain["Unknown"]
    return {
        "total_sites": len(sites),
        "files_with_sites": len({s.path for s in sites}),
        "by_domain": by_domain,
        "by_construct": dict(sorted(Counter(s.construct for s in sites).items())),
        "by_basis": dict(sorted(Counter(s.basis for s in sites).items())),
        "diagnostics": dict(
            sorted(Counter(s.code for s in sites if s.code).items())
        ),
        "unknown_heap": {
            "sites": unknown["sites"],
            "bytes": unknown["bytes"],
            "unknown_bytes_sites": unknown["unknown_bytes_sites"],
        },
        "unknown_heap_line": (
            f"UnknownHeap sites={unknown['sites']} bytes={unknown['bytes']}"
        ),
    }


_SKIP_DIRS = {".git", "__pycache__", ".pytest_cache", "target", "node_modules", ".venv", "venv"}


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
) -> tuple[list[Site], int, list[str]]:
    """Scan .nova files/dirs (`-` = stdin). Returns (sites, files, errors)."""
    sites: list[Site] = []
    errors: list[str] = []
    files_scanned = 0
    for inp in inputs:
        if str(inp) == "-":
            files_scanned += 1
            sites.extend(audit_source(sys.stdin.read(), path="<stdin>"))
            continue
        if inp.is_dir():
            targets = sorted(
                (
                    p
                    for p in inp.rglob("*.nova")
                    if p.is_file()
                    and not any(part in _SKIP_DIRS for part in p.parts)
                ),
                key=lambda p: p.as_posix(),
            )
        elif inp.is_file():
            targets = [inp]
        else:
            errors.append(f"{inp}: no such file or directory")
            continue
        for target in targets:
            display = _display_path(target, root)
            try:
                raw_bytes = target.read_bytes()
            except OSError as exc:
                errors.append(f"{display}: {exc}")
                continue
            if b"\x00" in raw_bytes[:8192]:
                continue  # binary payload under a .nova suffix: not scanned
            try:
                text = raw_bytes.decode("utf-8-sig")
            except UnicodeDecodeError as exc:
                errors.append(f"{display}: not valid UTF-8 ({exc})")
                continue
            files_scanned += 1
            sites.extend(audit_source(text, path=display))
    sites.sort(key=lambda s: (s.path, s.line, s.column, s.construct))
    return sites, files_scanned, errors


def _failing(sites: list[Site], strict: bool) -> list[Site]:
    """Sites carrying a diagnostic that fails the gate.

    A site fails when it has a code (A001 UnknownHeap or A009
    user-RuntimeHeap) and is not an expected-illegal fixture site
    (unless ``--strict``). Non-diagnostic sites never fail: domain
    classification alone does not prove legality (see module docstring).
    """
    return [
        s
        for s in sites
        if s.code is not None and (strict or not s.expected_illegal)
    ]


def _print_summary(sites: list[Site], files_scanned: int, strict: bool) -> None:
    summary = summarize(sites)
    failing = _failing(sites, strict)
    expected = sum(1 for s in sites if s.code is not None and s.expected_illegal)
    print(
        f"# scanned {files_scanned} .nova file(s): {summary['total_sites']} "
        f"allocation site(s) in {summary['files_with_sites']} file(s)"
    )
    parts = []
    for d in DOMAINS:
        info = summary["by_domain"][d]
        label = "UnknownHeap" if d == "Unknown" else d
        parts.append(
            f"{label} sites={info['sites']} bytes={info['bytes']}"
            + (f"(+{info['unknown_bytes_sites']} unknown-bytes)" if info["unknown_bytes_sites"] else "")
        )
    print("# by-domain " + " | ".join(parts))
    if summary["diagnostics"]:
        print(
            "# by-diagnostic "
            + " ".join(f"{k}={v}" for k, v in summary["diagnostics"].items())
        )
    print(summary["unknown_heap_line"])
    print(
        f"# {expected} diagnostic site(s) in conformance/illegal fixtures "
        f"(expected{', counted' if strict else ', ignored unless --strict'})"
    )
    print(
        "OVERALL: " + ("FAIL" if failing else "PASS")
        + f" ({len(failing)} failing diagnostic site(s))"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="alloc_audit",
        description="Lexically classify Nova .nova allocation sites "
        "(alloc[Domain], promote[Domain], Vec/String/Box/str constructions, "
        "ExplicitHeap/chan/spawn sites) into heap domains "
        "(ScopeArena/TaskScope/ExplicitHeap/Shared/RuntimeHeap/Unknown) "
        "and report UnknownHeap sites/bytes. Heuristic static audit "
        "(SPEC-ALLOCATORS AL-A1), not a checker: see module docstring.",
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
        help="emit a JSON report",
    )
    parser.add_argument(
        "--format", choices=("text", "json"), default=None,
        help="output format (default: text, or json with --json)",
    )
    parser.add_argument(
        "--strict", action="store_true",
        help="also fail on diagnostic sites in conformance/illegal fixtures "
        "(default: those are expected illustrations, reported separately)",
    )
    parser.add_argument(
        "--all", action="store_true",
        help="text mode: list every site (default: diagnostic sites only; "
        "JSON always contains every site)",
    )
    parser.add_argument(
        "--self-test", action="store_true",
        help="run the embedded snippet tests and exit",
    )
    args = parser.parse_args(argv)

    if args.self_test:
        return _run_self_tests()

    root = args.root.resolve() if args.root else _default_root()
    inputs: list[Path] = list(args.paths) if args.paths else [root]
    sites, files_scanned, errors = scan_paths(inputs, root)

    for err in errors:
        print(f"error: {err}", file=sys.stderr)

    failing = _failing(sites, args.strict)
    as_json = args.json or args.format == "json"
    if as_json:
        report = {
            "ok": not failing and not errors,
            "root": root.as_posix(),
            "strict": args.strict,
            "files_scanned": files_scanned,
            "sites": [s.to_dict() for s in sites],
            "summary": {
                **summarize(sites),
                "failing": len(failing),
                "expected_illegal_diagnostics": sum(
                    1 for s in sites if s.code is not None and s.expected_illegal
                ),
            },
            "limits": (
                "lexical heuristic audit, not a checker: A002-A008/A010-A012 "
                "semantics (escape, modes, quiescence, mutation) are not "
                "detected; bytes are static estimates (None = not lexically "
                "known); fn-activation arena inferred by fn-body span membership"
            ),
        }
        sys.stdout.write(json.dumps(report, indent=2) + "\n")
    else:
        shown = sites if args.all else [s for s in sites if s.code is not None]
        for s in shown:
            print(s.format_text())
        _print_summary(sites, files_scanned, args.strict)

    if errors:
        return 2
    return 1 if failing else 0


# ---------------------------------------------------------------------------
# Embedded snippet tests (`--self-test`, also re-exported by
# tests/test_alloc_audit.py, which adds the ALLOC fixture-corpus tests).
# ---------------------------------------------------------------------------


class AllocAuditSnippetTests(unittest.TestCase):
    def sites(self, src: str, path: str = "<snippet>") -> list[Site]:
        return audit_source(src, path=path)

    def domains(self, src: str, path: str = "<snippet>") -> list[str]:
        return [s.domain for s in self.sites(src, path)]

    def codes(self, src: str, path: str = "<snippet>") -> list[str | None]:
        return [s.code for s in self.sites(src, path)]

    # -- explicit alloc[...] ---------------------------------------------------

    def test_explicit_alloc_each_canonical_domain(self) -> None:
        for dom in ("ScopeArena", "TaskScope", "ExplicitHeap", "Shared"):
            src = f"fn f() -> i64 !{{alloc}} {{\n    let b = alloc[{dom}] Vec<u8>(capacity: 4)?;\n    0\n}}\n"
            hits = self.sites(src)
            self.assertEqual(len(hits), 1, src)
            self.assertEqual(hits[0].domain, dom)
            self.assertEqual(hits[0].basis, "declared")
            self.assertIsNone(hits[0].code)
            self.assertEqual(hits[0].bytes, 4)  # Vec<u8> capacity 4 x 1

    def test_alloc_vec_not_double_counted(self) -> None:
        src = "fn f() -> i64 !{alloc} {\n    let b = alloc[ScopeArena] Vec<i64>(capacity: 8)?;\n    0\n}\n"
        hits = self.sites(src)
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0].construct, "alloc")
        self.assertEqual(hits[0].bytes, 64)

    def test_user_runtimeheap_is_a009_not_unknown(self) -> None:
        # ALLOC-illegal-10 shape (NOVA-A009).
        src = "fn f() -> i64 !{alloc} {\n    let b = alloc[RuntimeHeap] Vec<u8>(capacity: 4)?;\n    0\n}\n"
        hits = self.sites(src)
        self.assertEqual([(s.domain, s.code) for s in hits], [("RuntimeHeap", "NOVA-A009")])

    def test_bad_bracket_and_unresolved_receiver_are_unknown(self) -> None:
        src = "fn f() -> i64 !{alloc} {\n    let b = alloc[42] Vec<u8>(capacity: 4)?;\n    0\n}\n"
        hits = self.sites(src)
        self.assertEqual([(s.domain, s.basis, s.code) for s in hits],
                         [("Unknown", "bad-domain", "NOVA-A001")])
        src2 = "fn f() -> i64 !{alloc} {\n    let b = alloc[q] Vec<u8>(capacity: 4)?;\n    0\n}\n"
        hits2 = self.sites(src2)
        self.assertEqual([(s.domain, s.basis) for s in hits2],
                         [("Unknown", "unresolved-receiver")])

    def test_explicit_heap_receiver_and_construction(self) -> None:
        # ALLOC-legal-03 shape.
        src = (
            "fn f() -> i64 !{alloc} {\n"
            "    let mut h = ExplicitHeap(capacity: 4096)?;\n"
            "    let a = alloc[h] Vec<u8>(capacity: 16)?;\n"
            "    0\n}\n"
        )
        hits = self.sites(src)
        self.assertEqual([s.domain for s in hits], ["ExplicitHeap", "ExplicitHeap"])
        self.assertEqual([s.basis for s in hits], ["heap-construction", "declared-receiver"])
        self.assertEqual([s.bytes for s in hits], [4096, 16])

    def test_promote_is_target_domain_site(self) -> None:
        # ALLOC-legal-02 shape.
        src = "fn f() -> i64 !{alloc} {\n    let out = promote[Shared](buf)?;\n    0\n}\n"
        hits = self.sites(src)
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0].domain, "Shared")
        self.assertEqual(hits[0].construct, "promote")
        self.assertIsNone(hits[0].bytes)

    # -- bare alloc / implicit inference ---------------------------------------

    def test_effect_atom_alloc_is_not_a_site(self) -> None:
        src = "fn f() -> i64 !{alloc} {\n    let alloc = 3;\n    alloc\n}\n"
        self.assertEqual(self.sites(src), [])

    def test_bare_alloc_erased_is_unknown_a001(self) -> None:
        # ALLOC-illegal-01 shape (NOVA-A001, AL-D6 fail-closed).
        src = "fn f() -> Result<i64, AllocError> !{alloc} {\n    let e: Erased = alloc Vec[i64](capacity: 2)?;\n    Ok(0)\n}\n"
        hits = self.sites(src)
        self.assertEqual(len(hits), 1)
        self.assertEqual((hits[0].domain, hits[0].basis, hits[0].code),
                         ("Unknown", "erased-binding", "NOVA-A001"))
        self.assertEqual(hits[0].bytes, 16)

    def test_implicit_inference_scope_spawn_published(self) -> None:
        in_scope = "fn f() -> i64 !{alloc} {\n    scope {\n        let v = Vec<i64>(capacity: 2);\n    }\n    0\n}\n"
        self.assertEqual(self.domains(in_scope), ["ScopeArena"])
        # Nested scope{} wins over the enclosing fn activation arena.
        self.assertEqual(self.sites(in_scope)[0].basis, "inferred-scope")
        in_spawn = (
            "fn f() -> i64 !{alloc, ThreadSpawn, Suspend} {\n"
            "    scope {\n        let t = spawn {\n"
            "            let v = Vec<i64>(capacity: 2);\n            0\n        };\n"
            "        t.join()\n    }\n}\n"
        )
        hits = self.sites(in_spawn)
        self.assertEqual([s.domain for s in hits], ["RuntimeHeap", "TaskScope"])
        self.assertEqual(hits[1].basis, "inferred-spawn")
        published = "fn f() -> i64 !{alloc} {\n    let h: Shared<Vec<u8>> = Vec<u8>(capacity: 4);\n    0\n}\n"
        hits_p = self.sites(published)
        self.assertEqual([(s.domain, s.basis, s.bytes) for s in hits_p],
                         [("Shared", "inferred-published", 4)])

    def test_bare_construction_in_fn_body_is_fn_activation(self) -> None:
        # AL-D1 fn activation arena: a bare construction directly in a
        # fn/main body (no nested scope{}/spawn{}) is ScopeArena.
        src = "fn main() -> i64 !{alloc} {\n    let v = Vec<i64>(capacity: 3);\n    0\n}\n"
        hits = self.sites(src)
        self.assertEqual([(s.domain, s.basis, s.code, s.bytes) for s in hits],
                         [("ScopeArena", "inferred-fn-activation", None, 24)])

    def test_bare_string_and_alloc_in_fn_body_are_fn_activation(self) -> None:
        src = (
            "fn main() -> i64 !{alloc} {\n"
            "    let a = alloc Vec<u8>(capacity: 2)?;\n"
            '    let s = "x".to_owned();\n'
            "    match from_utf8(b) {\n"
            "        .Ok(t) => print(t),\n"
            "        .Err(_) => print(-1),\n"
            "    }\n"
            "    0\n}\n"
        )
        hits = self.sites(src)
        self.assertEqual([s.construct for s in hits], ["alloc", "to_owned", "from_utf8"])
        self.assertEqual([(s.domain, s.basis) for s in hits],
                         [("ScopeArena", "inferred-fn-activation")] * 3)
        self.assertTrue(all(s.code is None for s in hits))

    def test_bare_construction_outside_fn_body_is_unknown(self) -> None:
        # Fail-closed residual: no fn activation arena at top level.
        src = "let v = Vec<i64>(capacity: 3);\n"
        hits = self.sites(src)
        self.assertEqual([(s.domain, s.basis, s.code) for s in hits],
                         [("Unknown", "no-context", "NOVA-A001")])

    def test_type_mentions_are_not_constructions(self) -> None:
        src = (
            "fn f(v: Vec<u8>) -> Result<Vec<u8>, AllocError> !{} {\n"
            "    let w: Vec<u8> = v;\n    Ok(w)\n}\n"
        )
        self.assertEqual(self.sites(src), [])

    def test_stdlib_internal_and_definition_guards(self) -> None:
        decl = "pub fn vec_with_capacity<T>(capacity: i64) -> Result<Vec<T>, AllocError> !{alloc} {\n    fail .Todo;\n}\n"
        self.assertEqual(self.sites(decl, path="stdlib/collections.nova"), [])
        call = "fn f() -> i64 !{alloc} {\n    let v = vec_with_capacity<i64>(capacity: 4)?;\n    0\n}\n"
        hits = self.sites(call, path="stdlib/collections.nova")
        self.assertEqual([(s.domain, s.basis, s.bytes) for s in hits],
                         [("RuntimeHeap", "stdlib-internal", 32)])
        hits_user = self.sites(call, path="<snippet>")
        self.assertEqual([(s.domain, s.basis) for s in hits_user],
                         [("ScopeArena", "inferred-fn-activation")])

    # -- String / Box ------------------------------------------------------------

    def test_string_constructions_and_bytes(self) -> None:
        src = (
            'fn f() -> i64 !{alloc} {\n    scope {\n'
            '        let s: String = "abc";\n'
            '        let t = "xy".to_owned();\n'
            "    }\n    0\n}\n"
        )
        hits = self.sites(src)
        self.assertEqual([s.construct for s in hits], ["String", "to_owned"])
        self.assertEqual([s.domain for s in hits], ["ScopeArena", "ScopeArena"])
        self.assertEqual(hits[0].bytes, 3)
        self.assertIsNone(hits[1].bytes)
        interp = 'fn f() -> i64 !{alloc} {\n    scope {\n        let s: String = "hi {name}";\n    }\n    0\n}\n'
        hits2 = self.sites(interp)
        self.assertEqual(len(hits2), 1)
        self.assertIsNone(hits2[0].bytes)  # hole sizes are not lexical

    def test_box_construction(self) -> None:
        src = "fn f() -> i64 !{alloc} {\n    scope {\n        let b = Box<i64>(3);\n    }\n    0\n}\n"
        hits = self.sites(src)
        self.assertEqual([(s.construct, s.domain, s.bytes) for s in hits],
                         [("Box", "ScopeArena", 8)])

    def test_str_literal_under_alloc_shared(self) -> None:
        # ALLOC-legal-04 shape: alloc[Shared] str("payload") -> 7 bytes.
        src = 'fn f() -> i64 !{alloc} {\n    let raw = alloc[Shared] str("payload")?;\n    0\n}\n'
        hits = self.sites(src)
        self.assertEqual([(s.domain, s.bytes) for s in hits], [("Shared", 7)])

    # -- compiler sites -----------------------------------------------------------

    def test_chan_and_spawn_are_runtimeheap_compiler_sites(self) -> None:
        # ALLOC-legal-06 shape: enumerated RuntimeHeap, no A009.
        src = (
            "fn f() -> i64 !{alloc, ThreadSpawn, Suspend, sync} {\n"
            "    scope {\n        let ch = chan<i64>(capacity: 1)?;\n"
            "        let t = spawn {\n            Ok(())\n        };\n"
            "        0\n    }\n}\n"
        )
        hits = self.sites(src)
        self.assertEqual([s.domain for s in hits], ["RuntimeHeap", "RuntimeHeap"])
        self.assertEqual([s.basis for s in hits], ["compiler-chan", "compiler-spawn"])
        self.assertTrue(all(s.code is None for s in hits))
        self.assertEqual(hits[0].bytes, 8)

    def test_comptime_body_is_runtimeheap(self) -> None:
        src = "comptime fn f() -> i64 !{alloc} {\n    let v = Vec<u8>(capacity: 2);\n    0\n}\n"
        hits = self.sites(src)
        self.assertEqual([(s.domain, s.basis) for s in hits], [("RuntimeHeap", "comptime")])

    # -- masking / positions -------------------------------------------------------

    def test_comments_and_strings_do_not_fire(self) -> None:
        src = (
            "// alloc[Shared] Vec<i64>(capacity: 8)\n"
            "fn f() -> i64 !{} {\n"
            '    let s = "alloc[ScopeArena] Vec<u8>(capacity: 1)";\n'
            "    0\n}\n"
        )
        self.assertEqual(self.sites(src), [])

    def test_interpolation_hole_is_scanned(self) -> None:
        src = 'fn f() -> i64 !{} {\n    scope {\n        let s = "v={Vec<u8>(capacity: 1)}";\n    }\n    0\n}\n'
        hits = self.sites(src)
        self.assertEqual([s.domain for s in hits], ["ScopeArena"])

    def test_positions(self) -> None:
        src = "fn f() -> i64 !{alloc} {\n    let b = alloc[ScopeArena] Vec<u8>(capacity: 4)?;\n    0\n}\n"
        hits = self.sites(src)
        self.assertEqual(len(hits), 1)
        self.assertEqual((hits[0].line, hits[0].column), (2, 13))
        self.assertEqual(hits[0].binding, "b")

    def test_growth_and_mode_ops_are_not_sites(self) -> None:
        src = (
            "fn f() -> i64 !{alloc} {\n    scope {\n"
            "        let mut v = alloc[ScopeArena] Vec<u8>(capacity: 4)?;\n"
            "        v.push(1);\n        grow(v, 8)?;\n"
            "        let s = seal(v);\n        0\n    }\n}\n"
        )
        hits = self.sites(src)
        self.assertEqual([s.construct for s in hits], ["alloc"])


def _run_self_tests() -> int:
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(AllocAuditSnippetTests)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())

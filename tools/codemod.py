#!/usr/bin/env python3
"""Nova codemod: mechanical migration of legacy/Rust-like snippets to Nova.

Operates on ``.nova``-ish / Rust-like source text (it is a lexical
rewriter, not a parser) and rewrites the banned pre-Model-B spellings
catalogued in ``spec/GRAMMAR.md`` §9 and flagged by
``tools/migrate_lint.py``:

=======================  ==============================================
Legacy spelling          Codemod result
=======================  ==============================================
``&'a T`` / ``&'a mut T`` ``&T`` / ``&mut T`` (lifetime deleted)
``<'a, T>`` generics     lifetime parameters/bounds deleted
``where T: 'a``           lifetime bounds deleted (whole clause if empty)
``effects {...}`` / ``[]`` ``!{...}`` (trailing effect set)
``async fn f(..) !{..}``  ``fn f(..) !{.., Suspend}`` (+ a note)
``await t`` / ``t.await`` ``t.join()``
``spawn foo()``           ``spawn { foo() }``
``spawn(foo())``          ``spawn { foo() }``
``pub(crate)``            ``pub``  (**warning**: visibility widens)
``255u8``                 ``255``  (**warning**: ascribe/convert)
=======================  ==============================================

Ambiguity policy — *never silent*: anything the codemod detects but
cannot rewrite mechanically with confidence (unary or macro ``await``
operands, non-call ``spawn`` operands, ``async`` blocks/closures,
``pub(super)``-style tiers, ``effects`` outside signature position,
nested lifetimes it did not remove, overlapping edits, ...) is left
byte-for-byte unchanged and reported as an ``ambiguous`` diagnostic
with a concrete manual fix.  In ``write`` mode a file containing any
ambiguous construct is not written at all, so a partial migration can
never land silently.

Detection masks comments and string/char/byte literals
(length- and newline-preserving, as in ``migrate_lint``) before
matching, so banned words inside them never fire, while expressions
inside ``"{...}"`` interpolation holes are still rewritten.  A leading
BOM is stripped for processing (consumes no column) and restored.
Input containing an unterminated string literal or block comment is
refused whole -- byte-identical output plus one ``ambiguous`` note per
unterminated lexeme -- rather than migrated around the damage, and any
single edit that would have to swallow comment/string content sitting
between its tokens (``await /*c*/ t``) is likewise demoted to
``ambiguous`` instead of deleting that content.

Rewrites run as sequential phases (pub tiers, literal suffixes,
reference lifetimes, generic lifetimes, where lifetimes, legacy
``effects``, ``async fn``, postfix ``.await``, prefix ``await``,
``spawn``), each phase re-masking the working text; within a phase,
non-overlapping edits are applied left-to-right and overlaps are
demoted to ``ambiguous`` notes.  Diagnostic positions are those of
the phase that produced them.

CLI:

    python3 tools/codemod.py [--mode diff|check|write] [--json] [PATH...]
    python3 tools/codemod.py diff  PATH...     # unified diff (default)
    python3 tools/codemod.py check PATH...     # report, rewrite nothing
    python3 tools/codemod.py write PATH...     # rewrite in place (opt-in)
    python3 tools/codemod.py --self-test       # run tests/test_codemod.py

``PATH``s may be files (any extension; ``.nova``-ish snippets welcome)
or directories (searched recursively for ``*.nova``); ``-`` is stdin.
With no paths the repo root (parent of ``tools/``, or ``--root``) is
scanned.  ``diff`` prints only diffs to stdout (notes to stderr);
``check`` prints notes plus a summary to stdout and modifies nothing.

Exit status: 0 = clean (``write``: success, warned transforms applied;
files with ambiguous constructs are skipped and reported instead),
1 = changes needed / ambiguous constructs remain, 2 = usage/IO error.
"""
from __future__ import annotations

import argparse
import difflib
import json
import re
import sys
import unittest
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

__all__ = [
    "Diagnostic",
    "Note",
    "CodemodResult",
    "TransformResult",
    "transform_source",
    "transform_text",
    "codemod_source",
    "migrate_source",
    "apply_codemod",
    "mask_comments_and_literals",
    "collect_targets",
    "main",
]

MODES = ("diff", "check", "write")

# ---------------------------------------------------------------------------
# Diagnostic / result records
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Diagnostic:
    """One codemod note: an applied edit or a direct finding."""

    rule: str
    severity: str  # "info" | "note" | "warning" | "ambiguous"
    path: str
    line: int
    column: int
    end_line: int
    end_column: int
    message: str
    fix: str
    applied: bool = False
    replacement: str | None = None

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
            "rule": self.rule,
            "severity": self.severity,
            "path": self.path,
            "line": self.line,
            "column": self.column,
            "end_line": self.end_line,
            "end_column": self.end_column,
            "span": self.span,
            "message": self.message,
            "fix": self.fix,
            "help": self.fix,
            "applied": self.applied,
            "replacement": self.replacement,
        }

    def format_text(self) -> str:
        return (
            f"{self.path}:{self.line}:{self.column}: "
            f"{self.severity}[{self.rule}]: {self.message} | help: {self.fix}"
        )


Note = Diagnostic


@dataclass
class CodemodResult:
    text: str
    notes: list[Diagnostic] = field(default_factory=list)
    path: str = "<snippet>"

    @property
    def changed(self) -> bool:
        return any(n.applied for n in self.notes)

    @property
    def edits(self) -> list[Diagnostic]:
        return [n for n in self.notes if n.applied]

    @property
    def ambiguous(self) -> list[Diagnostic]:
        return [n for n in self.notes if n.severity == "ambiguous"]

    @property
    def warnings(self) -> list[Diagnostic]:
        return [n for n in self.notes if n.severity == "warning"]


TransformResult = CodemodResult


@dataclass(frozen=True)
class _Edit:
    start: int
    end: int
    replacement: str
    rule: str
    severity: str
    message: str
    fix: str


# ---------------------------------------------------------------------------
# Masking comments and literals (offsets and newlines preserved)
# ---------------------------------------------------------------------------

_CHAR_RE = re.compile(r"'(?:\\u\{[0-9a-fA-F]+\}|\\.|[^'\\\n])'")


def mask_comments_and_literals(text: str) -> str:
    """Blank out comments and string/char/byte literals in-place.

    Every masked character becomes a space except newlines, so all
    offsets and line/column positions match the input.  Expressions
    inside ``"{...}"`` interpolation holes stay visible.
    """
    masked, _unterminated = _mask_impl(text)
    return masked


def _mask_impl(text: str) -> tuple[str, list[tuple[int, int, str]]]:
    """Mask as `mask_comments_and_literals`, plus unterminated lexemes.

    Returns (masked_text, [(start, end, kind), ...]) with one entry per
    string/byte-string literal terminated by a newline or EOF instead
    of its closing quote, and per block comment with no ``*/`` before
    EOF.  ``kind`` is ``"string literal"`` or ``"block comment"``.
    """
    out = list(text)
    n = len(text)
    unterminated: list[tuple[int, int, str]] = []

    def blank(a: int, b: int) -> None:
        for k in range(a, min(b, n)):
            if out[k] not in "\n\r":
                out[k] = " "

    # Stack frames: ["string", is_byte, start] or ["hole", brace_depth].
    stack: list[list] = []
    i = 0
    while i < n:
        top = stack[-1] if stack else None
        if top is not None and top[0] == "string":
            c = text[i]
            if c == "\\":
                # `\u{...}` is one escape (GRAMMAR §2.3): its braces do
                # NOT open an interpolation hole, and its hex digits
                # must never be seen as code (suffix stripping would
                # otherwise corrupt e.g. "\u{1F600}" -> "\u{1}").
                if i + 2 < n and text[i + 1] == "u" and text[i + 2] == "{":
                    j = i + 3
                    while j < n and text[j] not in "}\n":
                        j += 1
                    end = j + 1 if j < n and text[j] == "}" else j
                    blank(i, end)
                    i = end
                    continue
                blank(i, i + 2)
                i += 2
                continue
            if c == '"':
                blank(i, i + 1)
                stack.pop()
                i += 1
                continue
            if c == "\n":  # unterminated string: recover at the newline
                unterminated.append((top[2], i, "string literal"))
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
    return "".join(out), unterminated


# ---------------------------------------------------------------------------
# Lexical helpers (all operate on the masked/source pair, same offsets)
# ---------------------------------------------------------------------------

_DECL_WORDS = {
    "let", "fn", "mut", "struct", "enum", "trait", "type", "const", "mod",
}

_LIFETIME_NAME = r"(?:[^\W\d_]\w*|_)"
_LIFETIME_RE = re.compile(rf"'(?P<name>{_LIFETIME_NAME})")
_PURE_LIFETIME_RE = re.compile(rf"^'(?P<name>{_LIFETIME_NAME})$")


def _line_col(text: str, offset: int) -> tuple[int, int]:
    line = text.count("\n", 0, offset) + 1
    line_start = text.rfind("\n", 0, offset) + 1
    return line, offset - line_start + 1


def _is_ident_start(ch: str) -> bool:
    return bool(ch) and (ch.isalpha() or ch == "_")


def _is_ident_char(ch: str) -> bool:
    return bool(ch) and (ch.isalnum() or ch == "_")


def _skip_ws(masked: str, i: int) -> int:
    n = len(masked)
    while i < n and masked[i].isspace():
        i += 1
    return i


def _trim_span(masked: str, s: int, e: int) -> tuple[int, int]:
    while s < e and masked[s].isspace():
        s += 1
    while e > s and masked[e - 1].isspace():
        e -= 1
    return s, e


def _consume_ident(masked: str, i: int) -> int:
    n = len(masked)
    while i < n and _is_ident_char(masked[i]):
        i += 1
    return i


def _prev_nonws_char(masked: str, i: int) -> str:
    i -= 1
    while i >= 0 and masked[i].isspace():
        i -= 1
    return masked[i] if i >= 0 else ""


def _word_before(masked: str, i: int) -> str:
    m = re.search(r"([^\W\d_]\w*)\s*$", masked[:i])
    return m.group(1) if m else ""


def _snippet(text: str, a: int, b: int, limit: int = 48) -> str:
    s = " ".join(text[a:b].split())
    return s if len(s) <= limit else s[: limit - 3] + "..."


def _consume_balanced(masked: str, i: int, opener: str, closer: str) -> int | None:
    """Index just past the matching closer for masked[i]==opener, or None."""
    depth = 0
    n = len(masked)
    j = i
    while j < n:
        c = masked[j]
        if c == opener:
            depth += 1
        elif c == closer:
            depth -= 1
            if depth == 0:
                return j + 1
        j += 1
    return None


def _consume_angle(masked: str, i: int) -> int | None:
    """Index just past matching '>' for masked[i]=='<', or None.

    ``->`` is skipped as a unit; ``>>`` counts as two closers.
    """
    depth = 0
    n = len(masked)
    j = i
    while j < n:
        if masked.startswith("->", j):
            j += 2
            continue
        c = masked[j]
        if c == "<":
            depth += 1
        elif c == ">":
            depth -= 1
            if depth == 0:
                return j + 1
        j += 1
    return None


def _matching_open_paren(masked: str, close_idx: int) -> int | None:
    depth = 0
    j = close_idx
    while j >= 0:
        c = masked[j]
        if c == ")":
            depth += 1
        elif c == "(":
            depth -= 1
            if depth == 0:
                return j
        j -= 1
    return None


def _split_top_level(
    masked: str, start: int, end: int, sep: str
) -> tuple[list[tuple[int, int]], list[int]]:
    """Split masked[start:end] at top-level `sep` (outside ()[]{}<>)."""
    spans: list[tuple[int, int]] = []
    seps: list[int] = []
    depth_paren = depth_bracket = depth_brace = depth_angle = 0
    seg_start = start
    j = start
    while j < end:
        if masked.startswith("->", j):
            j += 2
            continue
        c = masked[j]
        if c == "(":
            depth_paren += 1
        elif c == ")":
            depth_paren = max(0, depth_paren - 1)
        elif c == "[":
            depth_bracket += 1
        elif c == "]":
            depth_bracket = max(0, depth_bracket - 1)
        elif c == "{":
            depth_brace += 1
        elif c == "}":
            depth_brace = max(0, depth_brace - 1)
        elif c == "<":
            depth_angle += 1
        elif c == ">":
            depth_angle = max(0, depth_angle - 1)
        elif (
            c == sep
            and depth_paren == 0
            and depth_bracket == 0
            and depth_brace == 0
            and depth_angle == 0
        ):
            spans.append((seg_start, j))
            seps.append(j)
            seg_start = j + 1
        j += 1
    spans.append((seg_start, end))
    return spans, seps


def _find_top_level_colon(masked: str, start: int, end: int) -> int | None:
    """First single ':' (not '::') at depth 0 in masked[start:end]."""
    depth_paren = depth_bracket = depth_brace = depth_angle = 0
    j = start
    while j < end:
        if masked.startswith("->", j):
            j += 2
            continue
        c = masked[j]
        if c == "(":
            depth_paren += 1
        elif c == ")":
            depth_paren = max(0, depth_paren - 1)
        elif c == "[":
            depth_bracket += 1
        elif c == "]":
            depth_bracket = max(0, depth_bracket - 1)
        elif c == "{":
            depth_brace += 1
        elif c == "}":
            depth_brace = max(0, depth_brace - 1)
        elif c == "<":
            depth_angle += 1
        elif c == ">":
            depth_angle = max(0, depth_angle - 1)
        elif (
            c == ":"
            and depth_paren == 0
            and depth_bracket == 0
            and depth_brace == 0
            and depth_angle == 0
            and masked[j - 1 : j] != ":"
            and masked[j + 1 : j + 2] != ":"
        ):
            return j
        j += 1
    return None


def _plan_run_deletions(
    text: str,
    masked: str,
    items: list[tuple[int, int]],
    dropped: list[int],
    seps: list[int],
) -> list[tuple[int, int]]:
    """Deletion spans removing `dropped` items (with one separator each).

    Consecutive dropped runs are merged so separators are never
    double-counted.  Trailing runs consume the preceding separator;
    other runs consume the following separator plus same-line spaces
    (in the *original* text, so comments are never eaten).  If every
    item is dropped the spans cover the trimmed item range; callers
    adjust/replace that case as needed.
    """
    if not dropped:
        return []
    drop_set = set(dropped)
    runs: list[list[int]] = []
    for idx in dropped:
        if runs and idx == runs[-1][-1] + 1:
            runs[-1].append(idx)
        else:
            runs.append([idx])
    spans: list[tuple[int, int]] = []
    n_items = len(items)
    for run in runs:
        first, last = run[0], run[-1]
        if len(run) == n_items:
            s, _ = _trim_span(masked, *items[first])
            _, e = _trim_span(masked, *items[last])
            spans.append((s, e))
        elif last == n_items - 1:
            s = seps[first - 1]
            _, e = _trim_span(masked, *items[last])
            spans.append((s, e))
        else:
            s, _ = _trim_span(masked, *items[first])
            e = seps[last] + 1
            while e < len(text) and text[e] in " \t":
                e += 1
            spans.append((s, e))
    return spans


# ---------------------------------------------------------------------------
# Phase plumbing
# ---------------------------------------------------------------------------

def _diag(
    text: str, path: str, start: int, end: int, rule: str, severity: str,
    message: str, fix: str, applied: bool = False,
    replacement: str | None = None,
) -> Diagnostic:
    line, col = _line_col(text, start)
    end_line, end_col = _line_col(text, end)
    return Diagnostic(
        rule=rule, severity=severity, path=path, line=line, column=col,
        end_line=end_line, end_column=end_col, message=message, fix=fix,
        applied=applied, replacement=replacement,
    )


def _apply_phase(
    text: str, path: str, edits: list[_Edit],
    direct: list[Diagnostic] | None = None,
) -> tuple[str, list[Diagnostic]]:
    """Apply non-overlapping edits; demote overlaps to ambiguous notes."""
    notes: list[Diagnostic] = list(direct or [])
    ordered = sorted(edits, key=lambda e: (e.start, e.end))
    accepted: list[_Edit] = []
    rejected: list[_Edit] = []
    last_end = -1
    for e in ordered:
        if e.start < last_end:
            rejected.append(e)
            continue
        accepted.append(e)
        last_end = max(last_end, e.end)
    out: list[str] = []
    pos = 0
    for e in accepted:
        out.append(text[pos : e.start])
        out.append(e.replacement)
        pos = e.end
        notes.append(_diag(
            text, path, e.start, e.end, e.rule, e.severity, e.message,
            e.fix, applied=True, replacement=e.replacement,
        ))
    out.append(text[pos:])
    for e in rejected:
        notes.append(_diag(
            text, path, e.start, e.end, e.rule, "ambiguous",
            f"overlapping edit skipped: {e.message}", e.fix,
        ))
    return "".join(out), notes


# ---------------------------------------------------------------------------
# Phase 1: pub(crate) -> pub (warn); other tiers ambiguous
# ---------------------------------------------------------------------------

_PUB_RE = re.compile(r"(?<![\w.])pub(?P<ws>\s*)\((?P<inner>[^)]*)\)")


def _phase_pub(text: str, path: str) -> tuple[str, list[Diagnostic]]:
    masked = mask_comments_and_literals(text)
    edits: list[_Edit] = []
    direct: list[Diagnostic] = []
    for m in _PUB_RE.finditer(masked):
        inner = m.group("inner").strip()
        word = _snippet(text, m.start(), m.end())
        if inner == "crate":
            edits.append(_Edit(
                m.start(), m.end(), "pub", "pub-crate", "warning",
                "`pub(crate)` widened to `pub`: Nova visibility is "
                "module-boundary `pub` only (NOVA-PARSE010), so this "
                "may now export the item beyond its crate",
                "keep `pub` for exported items; drop it entirely if "
                "the item was meant to stay module-internal",
            ))
        else:
            direct.append(_diag(
                text, path, m.start(), m.end(), "pub-tiered", "ambiguous",
                f"`{word}` is a tiered visibility with no mechanical "
                f"Nova spelling (NOVA-PARSE010)",
                "choose plain `pub` (exported) or no visibility "
                "(module-internal) by hand",
            ))
    return _apply_phase(text, path, edits, direct)


# ---------------------------------------------------------------------------
# Phase 2: suffix literals (strip + ascription warning)
# ---------------------------------------------------------------------------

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

_KNOWN_SUFFIXES = {
    "u8", "u16", "u32", "u64", "u128",
    "i8", "i16", "i32", "i64", "i128",
    "f16", "f32", "f64", "usize", "isize",
}


def _phase_suffix(text: str, path: str) -> tuple[str, list[Diagnostic]]:
    masked = mask_comments_and_literals(text)
    edits: list[_Edit] = []
    for m in _SUFFIX_RE.finditer(masked):
        suffix = m.group("suffix")
        if suffix is None:
            continue  # legal literal, maximal numeric token consumed it
        literal = text[m.start() : m.end()]
        num = m.group("num")
        if suffix.lower() in _KNOWN_SUFFIXES:
            fix = (
                f"ascribe the type (`let x: {suffix} = {num};`) or use "
                f"the conversion call `{suffix}({num})`"
            )
        else:
            fix = (
                f"ascribe the target type (`let x: T = {num};`) or use "
                f"a conversion call (`T({num})`)"
            )
        edits.append(_Edit(
            m.start("suffix"), m.end("suffix"), "",
            "literal-suffix", "warning",
            f"stripped suffix `{suffix}` from literal `{literal}` "
            f"(NOVA-LEX004): Nova numeric literals take no type suffix",
            fix,
        ))
    return _apply_phase(text, path, edits)


# ---------------------------------------------------------------------------
# Phases 3-5: lifetimes
# ---------------------------------------------------------------------------

_LIFETIME_REF_RE = re.compile(
    rf"&[ \t]*'(?P<name>{_LIFETIME_NAME})(?P<mut>[ \t]+mut\b)?[ \t]*"
)


def _phase_lifetime_refs(text: str, path: str) -> tuple[str, list[Diagnostic]]:
    masked = mask_comments_and_literals(text)
    edits: list[_Edit] = []
    for m in _LIFETIME_REF_RE.finditer(masked):
        # A '&' glued to a preceding identifier is not a reference start
        # we trust (e.g. expression soup); leave it for the sweep.
        if m.start() > 0 and _is_ident_char(masked[m.start() - 1]):
            continue
        if m.group("mut"):
            replacement = "&mut "
            msg = (
                f"deleted lifetime `'{m.group('name')}` from `&'.. mut` "
                f"reference: Nova has no lifetime syntax (region "
                f"inference is implicit)"
            )
        else:
            replacement = "&"
            msg = (
                f"deleted lifetime `'{m.group('name')}` from `&'..` "
                f"reference: Nova has no lifetime syntax (region "
                f"inference is implicit)"
            )
        edits.append(_Edit(
            m.start(), m.end(), replacement, "lifetime-ref", "info",
            msg, "write the reference as `&T` / `&mut T`",
        ))
    return _apply_phase(text, path, edits)


def _clean_bound_region(
    text: str, masked: str, colon_idx: int, entry_end: int,
) -> tuple[list[tuple[int, int]], bool]:
    """Deletion spans for pure-lifetime bound segments after `colon_idx`.

    Returns (deletions, all_bounds_dropped).
    """
    spans, seps = _split_top_level(masked, colon_idx + 1, entry_end, "+")
    dropped: list[int] = []
    for idx, (s, e) in enumerate(spans):
        ts, te = _trim_span(masked, s, e)
        if _PURE_LIFETIME_RE.match(masked[ts:te]):
            dropped.append(idx)
    if not dropped:
        return [], False
    if len(dropped) == len(spans):
        _, te = _trim_span(masked, *spans[-1])
        return [(colon_idx, te)], True
    return _plan_run_deletions(text, masked, spans, dropped, seps), False


def _phase_lifetime_generics(text: str, path: str) -> tuple[str, list[Diagnostic]]:
    masked = mask_comments_and_literals(text)
    edits: list[_Edit] = []
    n = len(masked)
    i = 0
    while i < n:
        if masked[i] != "<":
            i += 1
            continue
        prev = _prev_nonws_char(masked, i)
        if not _is_ident_char(prev):
            i += 1
            continue
        end = _consume_angle(masked, i)
        if end is None:
            i += 1
            continue
        inner_s, inner_e = i + 1, end - 1
        if not _LIFETIME_RE.search(masked[inner_s:inner_e]):
            i = end
            continue
        spans, seps = _split_top_level(masked, inner_s, inner_e, ",")
        dropped_entries: list[int] = []
        deletions: list[tuple[int, int]] = []
        for idx, (s, e) in enumerate(spans):
            ts, te = _trim_span(masked, s, e)
            if ts >= te:
                continue
            seg = masked[ts:te]
            colon = _find_top_level_colon(masked, ts, te)
            head_end = colon if colon is not None else te
            hs, he = _trim_span(masked, ts, head_end)
            head = masked[hs:he]
            if _PURE_LIFETIME_RE.match(head):
                dropped_entries.append(idx)
                continue
            if colon is None:
                continue  # nested lifetime: kept; sweep will report it
            dels, _all = _clean_bound_region(text, masked, colon, te)
            deletions.extend(dels)
        if dropped_entries and len(dropped_entries) == len(
            [1 for (s, e) in spans if _trim_span(masked, s, e)[0] < _trim_span(masked, s, e)[1]]
        ):
            deletions.append((i, end))
            dropped_entries = []
        elif dropped_entries:
            deletions.extend(
                _plan_run_deletions(text, masked, spans, dropped_entries, seps)
            )
        for (s, e) in deletions:
            edits.append(_Edit(
                s, e, "", "lifetime-generic", "info",
                "deleted lifetime parameter/bound from generic list: "
                "Nova has no lifetime syntax (region inference is implicit)",
                "remove any remaining `'a` spellings by hand",
            ))
        i = end
    return _apply_phase(text, path, edits)


def _phase_lifetime_where(text: str, path: str) -> tuple[str, list[Diagnostic]]:
    masked = mask_comments_and_literals(text)
    edits: list[_Edit] = []
    n = len(masked)
    i = 0
    while i < n:
        m = re.search(r"\bwhere\b", masked[i:])
        if m is None:
            break
        w_start = i + m.start()
        w_end = i + m.end()
        if _prev_nonws_char(masked, w_start) == "." or _word_before(masked, w_start) in _DECL_WORDS:
            i = w_end
            continue
        # Find terminator at depth 0: body '{', ';', enclosing '}', EOF.
        depth_angle = depth_paren = depth_bracket = depth_brace = 0
        term = n
        term_char = ""
        j = w_end
        while j < n:
            if masked.startswith("->", j):
                j += 2
                continue
            c = masked[j]
            if c == "<":
                depth_angle += 1
            elif c == ">":
                depth_angle = max(0, depth_angle - 1)
            elif c == "(":
                depth_paren += 1
            elif c == ")":
                depth_paren = max(0, depth_paren - 1)
            elif c == "[":
                depth_bracket += 1
            elif c == "]":
                depth_bracket = max(0, depth_bracket - 1)
            elif c == "{":
                if depth_angle == 0 and depth_paren == 0 and depth_bracket == 0 and depth_brace == 0:
                    term, term_char = j, "{"
                    break
                depth_brace += 1
            elif c == "}":
                if depth_brace > 0:
                    depth_brace -= 1
                elif depth_angle == 0 and depth_paren == 0 and depth_bracket == 0:
                    term, term_char = j, "}"
                    break
            elif c == ";" and depth_angle == 0 and depth_paren == 0 and depth_bracket == 0 and depth_brace == 0:
                term, term_char = j, ";"
                break
            j += 1
        if not _LIFETIME_RE.search(masked[w_end:term]):
            i = term + 1 if term < n else n
            continue
        spans, seps = _split_top_level(masked, w_end, term, ",")
        dropped_entries: list[int] = []
        deletions: list[tuple[int, int]] = []
        nonempty = 0
        for idx, (s, e) in enumerate(spans):
            ts, te = _trim_span(masked, s, e)
            if ts >= te:
                continue
            nonempty += 1
            colon = _find_top_level_colon(masked, ts, te)
            head_end = colon if colon is not None else te
            hs, he = _trim_span(masked, ts, head_end)
            head = masked[hs:he]
            if _PURE_LIFETIME_RE.match(head):
                dropped_entries.append(idx)
                continue
            if colon is None:
                continue
            b_spans, b_seps = _split_top_level(masked, colon + 1, te, "+")
            b_dropped = [
                k for k, (bs, be) in enumerate(b_spans)
                if _PURE_LIFETIME_RE.match(masked[_trim_span(masked, bs, be)[0]:_trim_span(masked, bs, be)[1]])
            ]
            if not b_dropped:
                continue
            if len(b_dropped) == len(b_spans):
                dropped_entries.append(idx)
            else:
                deletions.extend(
                    _plan_run_deletions(text, masked, b_spans, b_dropped, b_seps)
                )
        if dropped_entries and len(dropped_entries) >= nonempty and nonempty:
            # Whole clause goes; keep one space before a body '{'.
            del_start = w_start
            while del_start > 0 and text[del_start - 1] in " \t":
                del_start -= 1
            replacement = " " if term_char == "{" else ""
            edits.append(_Edit(
                del_start, term, replacement, "lifetime-where", "info",
                "deleted `where` clause whose only bound(s) were "
                "lifetimes: Nova has no lifetime syntax",
                "remove any remaining `'a` spellings by hand",
            ))
        else:
            if dropped_entries:
                deletions.extend(
                    _plan_run_deletions(text, masked, spans, dropped_entries, seps)
                )
            for (s, e) in deletions:
                edits.append(_Edit(
                    s, e, "", "lifetime-where", "info",
                    "deleted lifetime bound from `where` clause: Nova "
                    "has no lifetime syntax (region inference is implicit)",
                    "remove any remaining `'a` spellings by hand",
                ))
        i = term + 1 if term < n else n
    return _apply_phase(text, path, edits)


def _sweep_lifetimes(text: str, path: str) -> list[Diagnostic]:
    masked = mask_comments_and_literals(text)
    notes: list[Diagnostic] = []
    for m in _LIFETIME_RE.finditer(masked):
        notes.append(_diag(
            text, path, m.start(), m.end(), "lifetime-remaining",
            "ambiguous",
            f"lifetime `'{m.group('name')}` remains with no mechanical "
            f"Nova spelling (nested generic argument or unsupported "
            f"position); Nova has no lifetime syntax anywhere",
            "delete the lifetime by hand (region inference is "
            "implicit) and re-run the codemod",
        ))
    return notes


# ---------------------------------------------------------------------------
# Phase 6: effects {...} / effects [...] -> !{...}
# ---------------------------------------------------------------------------

_EFFECTS_RE = re.compile(r"(?<![\w.])effects\b")
_COARSE_ATOMS = {"io", "fs", "net", "clock", "env", "async", "spawn"}


def _looks_like_signature(masked: str, start: int) -> bool:
    seg_start = max(
        masked.rfind(c, 0, start) for c in ";{}"
    ) + 1
    seg = masked[seg_start:start]
    if re.search(r"\bfn\b", seg):
        return True
    return seg.strip() == ""  # snippet fragment starting with `effects{`


def _phase_effects(text: str, path: str) -> tuple[str, list[Diagnostic]]:
    masked = mask_comments_and_literals(text)
    edits: list[_Edit] = []
    direct: list[Diagnostic] = []
    for m in _EFFECTS_RE.finditer(masked):
        if _word_before(masked, m.start()) in _DECL_WORDS:
            continue
        nxt = _skip_ws(masked, m.end())
        if nxt >= len(masked) or masked[nxt] not in "[{":
            continue  # identifier named `effects`, not the legacy spelling
        closer = "}" if masked[nxt] == "{" else "]"
        close_end = _consume_balanced(masked, nxt, masked[nxt], closer)
        word = _snippet(text, m.start(), m.end())
        if close_end is None:
            direct.append(_diag(
                text, path, m.start(), nxt + 1, "effects", "ambiguous",
                f"`{word}` legacy effect spelling has no matching "
                f"delimiter; left unchanged (NOVA-PARSE018)",
                "close the legacy `effects {...}` set and re-run, or "
                "rewrite it as trailing `!{...}` by hand",
            ))
            continue
        if not _looks_like_signature(masked, m.start()):
            direct.append(_diag(
                text, path, m.start(), close_end, "effects", "ambiguous",
                f"`{_snippet(text, m.start(), close_end)}` looks like "
                f"the legacy `effects {{...}}` spelling but is not in "
                f"signature position; left unchanged (NOVA-PARSE018)",
                "if this is an effect set, rewrite it as trailing "
                "`!{...}` after the return type by hand",
            ))
            continue
        inner = text[nxt + 1 : close_end - 1]
        replacement = "!{" + inner.strip() + "}" if inner.strip() else "!{}"
        edits.append(_Edit(
            m.start(), close_end, replacement, "effects", "info",
            f"converted legacy `{word}` spelling to trailing "
            f"`!{{...}}` effect set (NOVA-PARSE018)",
            "effects are a trailing bang-brace set only: "
            "`fn f() -> T !{Suspend} { ... }`",
        ))
        inner_masked = masked[nxt + 1 : close_end - 1]
        for am in re.finditer(r"[^\W\d_]\w*", inner_masked):
            atom = am.group(0)
            if atom in _COARSE_ATOMS:
                direct.append(_diag(
                    text, path, nxt + 1 + am.start(), nxt + 1 + am.end(),
                    "coarse-effect-atom", "warning",
                    f"coarse effect atom `{atom}` has no granular Nova "
                    f"mapping (closed atom set, GRAMMAR §3.2)",
                    "choose the granular atom(s) by hand "
                    "(`IoRead`/`IoWrite`, `FsRead`, `NetSend`, "
                    "`ThreadSpawn`, `Suspend`, ...)",
                ))
    return _apply_phase(text, path, edits, direct)


# ---------------------------------------------------------------------------
# Postfix-chain parsing (shared by await / spawn)
# ---------------------------------------------------------------------------

@dataclass
class _Chain:
    end: int
    has_call: bool = False
    last_is_join_call: bool = False
    trailing_brace: bool = False
    question_in_chain: bool = False


def _parse_postfix_chain(masked: str, i: int) -> _Chain | None:
    n = len(masked)
    if i >= n:
        return None
    has_call = False
    question_in_chain = False
    ch = masked[i]
    if ch == "(":
        end = _consume_balanced(masked, i, "(", ")")
        if end is None:
            return None
        if re.search(r"[^\W\d_]\w*\s*\(", masked[i + 1 : end - 1]):
            has_call = True
        cur = end
    elif _is_ident_start(ch):
        cur = _consume_ident(masked, i)
        while True:
            save = cur
            j = _skip_ws(masked, cur)
            if not masked.startswith("::", j):
                break
            k = _skip_ws(masked, j + 2)
            if k < n and masked[k] == "<":
                e = _consume_angle(masked, k)
                if e is None:
                    return None
                cur = e
                continue
            if k < n and _is_ident_start(masked[k]):
                cur = _consume_ident(masked, k)
                continue
            cur = save
            break
    elif ch.isdigit():
        cur = i
        while cur < n and (masked[cur].isalnum() or masked[cur] == "_"):
            cur += 1
        if (
            cur < n
            and masked[cur] == "."
            and cur + 1 < n
            and masked[cur + 1].isdigit()
        ):
            cur += 1
            while cur < n and (masked[cur].isalnum() or masked[cur] == "_"):
                cur += 1
    else:
        return None

    end = cur
    last_is_join_call = False
    while True:
        j = _skip_ws(masked, cur)
        if j >= n:
            break
        c = masked[j]
        if c == ".":
            k = _skip_ws(masked, j + 1)
            if k >= n or not _is_ident_start(masked[k]):
                break
            name_end = _consume_ident(masked, k)
            name = masked[k:name_end]
            after = name_end
            is_call = False
            t = _skip_ws(masked, after)
            if masked.startswith("::", t):
                lt = _skip_ws(masked, t + 2)
                if lt < n and masked[lt] == "<":
                    e = _consume_angle(masked, lt)
                    if e is None:
                        return None
                    after = e
                    t = _skip_ws(masked, after)
            if t < n and masked[t] == "(":
                e = _consume_balanced(masked, t, "(", ")")
                if e is None:
                    return None
                after = e
                is_call = True
                has_call = True
            cur = after
            end = cur
            last_is_join_call = name == "join" and is_call
            continue
        if c == "(":
            e = _consume_balanced(masked, j, "(", ")")
            if e is None:
                return None
            cur = e
            end = cur
            has_call = True
            last_is_join_call = False
            continue
        if c == "[":
            e = _consume_balanced(masked, j, "[", "]")
            if e is None:
                return None
            cur = e
            end = cur
            last_is_join_call = False
            continue
        if c == "?":
            k = _skip_ws(masked, j + 1)
            if k < n and masked[k] in ".([":
                question_in_chain = True
                cur = j + 1
                end = cur
                last_is_join_call = False
                continue
            break  # trailing `?` stays outside the operand
        if c == "{" and has_call:
            return _Chain(
                end=end, has_call=has_call,
                last_is_join_call=last_is_join_call, trailing_brace=True,
                question_in_chain=question_in_chain,
            )
        break
    return _Chain(
        end=end, has_call=has_call, last_is_join_call=last_is_join_call,
        trailing_brace=False, question_in_chain=question_in_chain,
    )


# ---------------------------------------------------------------------------
# Phase 7: async fn -> fn + Suspend effect note
# ---------------------------------------------------------------------------

_ASYNC_FN_RE = re.compile(r"(?<![\w.])async(?P<ws>\s+)fn\b")
_ASYNC_OTHER_FN_RE = re.compile(
    r"(?<![\w.])async\s+(?:unsafe|const|extern)\s+fn\b"
)


def _scan_signature(
    masked: str, fn_start: int
) -> tuple[int, str, int, tuple[int, int] | None] | None:
    """Scan a fn signature starting at `fn_start` (index of `fn`).

    Returns (term_pos, term_kind, where_pos, effect_span) where
    term_kind is "body" | "semi" | "eof", where_pos is -1 if absent,
    effect_span is (bang_index, index_after_closing_brace) or None.
    Returns None if the parameter list cannot be located.
    """
    n = len(masked)
    idx = _skip_ws(masked, fn_start + 2)
    if idx >= n or not _is_ident_start(masked[idx]):
        return None
    idx = _skip_ws(masked, _consume_ident(masked, idx))
    if idx < n and masked[idx] == "<":
        e = _consume_angle(masked, idx)
        if e is None:
            return None
        idx = _skip_ws(masked, e)
    if idx >= n or masked[idx] != "(":
        return None
    params_end = _consume_balanced(masked, idx, "(", ")")
    if params_end is None:
        return None
    depth_angle = depth_paren = depth_bracket = 0
    where_pos = -1
    effect_span: tuple[int, int] | None = None
    j = params_end
    while j < n:
        if masked.startswith("->", j):
            j += 2
            continue
        c = masked[j]
        if c == "<":
            depth_angle += 1
        elif c == ">":
            depth_angle = max(0, depth_angle - 1)
        elif c == "(":
            depth_paren += 1
        elif c == ")":
            depth_paren = max(0, depth_paren - 1)
        elif c == "[":
            depth_bracket += 1
        elif c == "]":
            depth_bracket = max(0, depth_bracket - 1)
        elif depth_angle == 0 and depth_paren == 0 and depth_bracket == 0:
            if c == "{":
                return (j, "body", where_pos, effect_span)
            if c == ";":
                return (j, "semi", where_pos, effect_span)
            if c == "!" and effect_span is None:
                k = _skip_ws(masked, j + 1)
                if k < n and masked[k] == "{":
                    e = _consume_balanced(masked, k, "{", "}")
                    if e is not None:
                        effect_span = (j, e)
                        j = e
                        continue
            if (
                where_pos < 0
                and masked.startswith("where", j)
                and not _is_ident_char(masked[j - 1] if j else "")
                and not _is_ident_char(masked[j + 5] if j + 5 < n else "")
            ):
                where_pos = j
        j += 1
    return (n, "eof", where_pos, effect_span)


def _phase_async(text: str, path: str) -> tuple[str, list[Diagnostic]]:
    masked = mask_comments_and_literals(text)
    edits: list[_Edit] = []
    direct: list[Diagnostic] = []
    fn_spans: list[tuple[int, int]] = []

    for m in _ASYNC_FN_RE.finditer(masked):
        fn_start = m.start("ws") + len(m.group("ws"))
        # m.group("ws") starts right after `async`; fn starts at its end.
        fn_start = m.start() + 5 + len(m.group("ws"))
        fn_spans.append((m.start(), m.end()))
        edits.append(_Edit(
            m.start(), fn_start, "", "async-fn", "info",
            "dropped `async` from fn (NOVA-PARSE006/E2001): Nova has "
            "ordinary fns only; suspension is charged as `Suspend`",
            "run the work via `spawn { ... }` inside `scope {}` "
            "(returns `Handle<T>`) and consume it with `handle.join()`",
        ))
        sig = _scan_signature(masked, fn_start)
        if sig is None:
            direct.append(_diag(
                text, path, m.start(), m.end(), "suspend-effect",
                "ambiguous",
                "dropped `async` but could not locate the fn parameter "
                "list, so no `Suspend` effect was added",
                "charge suspension by hand: add `Suspend` to the "
                "trailing `!{...}` effect set",
            ))
            continue
        term_pos, term_kind, where_pos, effect_span = sig
        region_end = term_pos
        if effect_span is not None:
            bang, eff_end = effect_span
            inner_s = masked.index("{", bang) + 1
            inner_e = eff_end - 1
            if re.search(r"\bSuspend\b", masked[inner_s:inner_e]):
                direct.append(_diag(
                    text, path, bang, eff_end, "suspend-effect", "info",
                    "dropped `async`; `Suspend` is already declared in "
                    "the trailing effect set",
                    "keep `Suspend` in `!{...}` (suspension is charged "
                    "as `Suspend`, there is no `async` atom)",
                ))
            else:
                insert_pos = inner_e
                while insert_pos > inner_s and masked[insert_pos - 1].isspace():
                    insert_pos -= 1
                if masked[inner_s:insert_pos].strip() == "":
                    ins_text = "Suspend"
                elif masked[insert_pos - 1] == ",":
                    ins_text = " Suspend"
                else:
                    ins_text = ", Suspend"
                edits.append(_Edit(
                    insert_pos, insert_pos, ins_text, "suspend-effect",
                    "note",
                    "added `Suspend` to the trailing effect set for "
                    "the former `async fn` (suspension is charged as "
                    "`Suspend`; there is no `async` atom)",
                    "keep `Suspend` in `!{...}`; over-declaration only "
                    "warns, under-declaration is an error",
                ))
            continue
        # No modern effect set found.
        head = masked[fn_start:region_end]
        if re.search(r"\beffects\b", head) or term_kind == "eof":
            direct.append(_diag(
                text, path, m.start(), m.end(), "suspend-effect",
                "ambiguous",
                "dropped `async` but could not place a `Suspend` "
                "effect set (legacy `effects` spelling or unterminated "
                "signature); no effect set was added",
                "add `Suspend` by hand: trailing `!{Suspend}` after "
                "the return type, before the body/`where` clause",
            ))
            continue
        point = where_pos if where_pos >= 0 else term_pos
        prev_char = masked[point - 1] if point > 0 else ""
        if term_kind == "semi":
            ins_text = "!{Suspend}" if prev_char.isspace() else " !{Suspend}"
        else:
            ins_text = "!{Suspend} " if prev_char.isspace() else " !{Suspend} "
        edits.append(_Edit(
            point, point, ins_text, "suspend-effect", "note",
            "added trailing `!{Suspend}` for the former `async fn` "
            "(suspension is charged as `Suspend`; there is no "
            "`async` atom)",
            "keep `Suspend` in `!{...}`; over-declaration only warns, "
            "under-declaration is an error",
        ))

    # async blocks/closures and qualified async fns: never silent.
    for m in _ASYNC_OTHER_FN_RE.finditer(masked):
        direct.append(_diag(
            text, path, m.start(), m.end(), "async-fn", "ambiguous",
            f"`{_snippet(text, m.start(), m.end())}` has no mechanical "
            f"Nova spelling (only plain `async fn` is converted)",
            "drop the qualifiers by hand, charge `Suspend` in "
            "`!{...}`, and re-run the codemod",
        ))
    for m in re.finditer(r"(?<![\w.])async\b", masked):
        if any(s <= m.start() < e for (s, e) in fn_spans):
            continue
        if any(s <= m.start() < e for (s, e) in (
            (x.start(), x.end()) for x in _ASYNC_OTHER_FN_RE.finditer(masked)
        )):
            continue
        if _word_before(masked, m.start()) in _DECL_WORDS:
            continue
        if _prev_nonws_char(masked, m.start()) == ".":
            continue
        nxt = _skip_ws(masked, m.end())
        rest = masked[nxt:]
        is_block = (
            nxt < len(masked)
            and (masked[nxt] in "{|" or re.match(r"move\b", rest) is not None)
        )
        if is_block:
            direct.append(_diag(
                text, path, m.start(), m.end(), "async-block",
                "ambiguous",
                "`async` block/closure has no mechanical Nova mapping "
                "(NOVA-PARSE006/E2001)",
                "rewrite by hand as `spawn { ... }` inside `scope {}` "
                "returning `Handle<T>`, consumed with `handle.join()` "
                "charged `Suspend`",
            ))
    return _apply_phase(text, path, edits, direct)


# ---------------------------------------------------------------------------
# Phases 8-9: await
# ---------------------------------------------------------------------------

_AWAIT_RE = re.compile(r"(?<![\w.])await\b")
_AWAIT_POSTFIX_RE = re.compile(r"\.await\b")


def _phase_await_postfix(text: str, path: str) -> tuple[str, list[Diagnostic]]:
    masked = mask_comments_and_literals(text)
    edits: list[_Edit] = []
    direct: list[Diagnostic] = []
    for m in _AWAIT_POSTFIX_RE.finditer(masked):
        # Receiver already ends in `.join()`?  `.await` there is ambiguous.
        prev = m.start() - 1
        while prev >= 0 and masked[prev].isspace():
            prev -= 1
        if prev < 0:
            direct.append(_diag(
                text, path, m.start(), m.end(), "await-postfix",
                "ambiguous",
                "postfix `.await` with no receiver; left unchanged",
                "write `handle.join()` by hand",
            ))
            continue
        ambiguous = False
        if masked[prev] == ")":
            open_idx = _matching_open_paren(masked, prev)
            if open_idx is not None:
                before = masked[:open_idx].rstrip()
                if before.endswith("join") and (
                    len(before) == 4 or before[-5] == "."
                ):
                    ambiguous = True
        nxt = _skip_ws(masked, m.end())
        if nxt < len(masked) and masked[nxt] == "(":
            ambiguous = True
        if ambiguous:
            direct.append(_diag(
                text, path, m.start(), m.end(), "await-postfix",
                "ambiguous",
                "postfix `.await` on an already-joined/call receiver "
                "cannot be mapped mechanically (double-join risk)",
                "drop the redundant await by hand: `handle.join()` "
                "already returns the value",
            ))
            continue
        edits.append(_Edit(
            m.start(), m.end(), ".join()", "await-postfix", "info",
            "rewrote postfix `.await` as `.join()` "
            "(NOVA-PARSE007/E2002)",
            "add `Suspend` (and `sync`) to the enclosing fn's "
            "`!{...}` effect set",
        ))
    return _apply_phase(text, path, edits, direct)


def _phase_await_prefix(text: str, path: str) -> tuple[str, list[Diagnostic]]:
    masked = mask_comments_and_literals(text)
    edits: list[_Edit] = []
    direct: list[Diagnostic] = []

    def ambiguous(start: int, end: int, why: str) -> None:
        direct.append(_diag(
            text, path, start, end, "await-prefix", "ambiguous",
            f"prefix `await` left unchanged: {why} "
            f"(NOVA-PARSE007/E2002)",
            "rewrite by hand as `handle.join()` and charge `Suspend` "
            "in the enclosing fn's `!{...}` effect set",
        ))

    for m in _AWAIT_RE.finditer(masked):
        if _word_before(masked, m.start()) in _DECL_WORDS:
            continue
        if _prev_nonws_char(masked, m.start()) == ".":
            continue  # postfix form (previous phase)
        nxt = _skip_ws(masked, m.end())
        if nxt >= len(masked):
            ambiguous(m.start(), m.end(), "`await` has no operand")
            continue
        ch = masked[nxt]
        if ch in "=:":
            continue  # identifier use (`await = ..`, field/label name)
        if ch in ",;)]}":
            ambiguous(m.start(), m.end(), "`await` has no operand")
            continue
        if ch == "{":
            ambiguous(
                m.start(), nxt + 1,
                "the operand is a bare block (`await { ... }`)",
            )
            continue
        chain = _parse_postfix_chain(masked, nxt)
        if chain is None:
            ambiguous(
                m.start(), nxt + 1,
                "the operand is not a simple path/call/postfix chain "
                "(unary, literal, or macro operand)",
            )
            continue
        operand_masked = masked[nxt : chain.end]
        after = _skip_ws(masked, chain.end)
        if re.search(r"\bawait\b", operand_masked) or re.search(
            r"\basync\b", operand_masked
        ):
            ambiguous(
                m.start(), chain.end,
                "the operand itself contains `await`/`async` "
                "(double-await), so rewriting would double-join",
            )
            continue
        if chain.question_in_chain:
            ambiguous(
                m.start(), chain.end,
                "the operand contains a postfix `?` in chain position, "
                "so `?`/`join()` ordering is unclear",
            )
            continue
        if chain.last_is_join_call:
            ambiguous(
                m.start(), chain.end,
                "the operand already ends in `.join()`; prefixing "
                "another `.join()` would double-join",
            )
            continue
        if chain.trailing_brace:
            ambiguous(
                m.start(), chain.end,
                "a trailing block/closure follows the operand",
            )
            continue
        if (
            after < len(masked)
            and masked[after] == "!"
            and masked[after + 1 : after + 2] != "="
        ):
            ambiguous(
                m.start(), chain.end,
                "the operand is a macro invocation (`foo!{...}`)",
            )
            continue
        operand = text[nxt : chain.end]
        edits.append(_Edit(
            m.start(), chain.end, operand + ".join()", "await-prefix",
            "info",
            f"rewrote `await {_snippet(text, nxt, chain.end)}` as "
            f"`{_snippet(operand, 0, len(operand))}.join()` "
            f"(NOVA-PARSE007/E2002)",
            "add `Suspend` (and `sync`) to the enclosing fn's "
            "`!{...}` effect set",
        ))
    return _apply_phase(text, path, edits, direct)


# ---------------------------------------------------------------------------
# Phase 10: spawn call -> spawn { call }
# ---------------------------------------------------------------------------

_SPAWN_RE = re.compile(r"(?<![\w.])spawn\b")
_SPAWN_TERMINATORS = set(",;)]}")


def _phase_spawn(text: str, path: str) -> tuple[str, list[Diagnostic]]:
    masked = mask_comments_and_literals(text)
    edits: list[_Edit] = []
    direct: list[Diagnostic] = []

    def ambiguous(start: int, end: int, why: str) -> None:
        direct.append(_diag(
            text, path, start, end, "spawn-call", "ambiguous",
            f"`spawn` call left unchanged: {why} (NOVA-PARSE020)",
            "rewrite by hand as `let h = spawn { ... };` inside "
            "`scope {}`, then consume with `h.join()`",
        ))

    for m in _SPAWN_RE.finditer(masked):
        if _word_before(masked, m.start()) in _DECL_WORDS:
            continue
        prev = _prev_nonws_char(masked, m.start())
        nxt = _skip_ws(masked, m.end())
        if nxt < len(masked) and masked[nxt] == "{":
            continue  # already `spawn { block }`
        if prev in "{," and nxt < len(masked) and masked[nxt] in "},":
            continue  # effect atom position (`!{spawn}`)
        if nxt >= len(masked):
            ambiguous(m.start(), m.end(), "`spawn` has no operand")
            continue
        ch = masked[nxt]
        if ch in "=:":
            continue  # identifier use
        if ch in ",;)]}":
            continue  # identifier use as a value (e.g. `[spawn, f]`)
        if masked.startswith("::", nxt):
            ambiguous(m.start(), nxt + 2, "turbofish `spawn::<...>(..)`")
            continue
        if ch == "(":
            close = _consume_balanced(masked, nxt, "(", ")")
            if close is None:
                ambiguous(m.start(), nxt + 1, "unbalanced `spawn(`")
                continue
            inner_spans, _seps = _split_top_level(
                masked, nxt + 1, close - 1, ","
            )
            nonempty = [
                (s, e) for (s, e) in inner_spans
                if _trim_span(masked, s, e)[0] < _trim_span(masked, s, e)[1]
            ]
            inner = text[nxt + 1 : close - 1].strip()
            if not inner:
                ambiguous(m.start(), close, "`spawn()` has no work")
                continue
            if len(nonempty) > 1:
                ambiguous(
                    m.start(), close,
                    "`spawn(..)` has multiple top-level arguments",
                )
                continue
            edits.append(_Edit(
                m.start(), close, "spawn { " + inner + " }",
                "spawn-call", "info",
                "rewrote `spawn(call)` as `spawn { call }` "
                "(NOVA-PARSE020): braces only, inside `scope {}`",
                "consume the scope-bound `Handle<T>` with `h.join()`; "
                "charge `ThreadSpawn` (+ `Suspend`/`sync` on join)",
            ))
            continue
        chain = _parse_postfix_chain(masked, nxt)
        if chain is None:
            ambiguous(
                m.start(), nxt + 1,
                "the operand is not a simple call expression",
            )
            continue
        if not chain.has_call:
            ambiguous(
                m.start(), chain.end,
                "the operand is not a call (`spawn` the work as "
                "`spawn { foo() }`, not a bare value)",
            )
            continue
        if chain.trailing_brace:
            ambiguous(
                m.start(), chain.end,
                "a trailing block/closure follows the call",
            )
            continue
        if chain.question_in_chain:
            ambiguous(
                m.start(), chain.end,
                "the operand contains a postfix `?` in chain position",
            )
            continue
        after = _skip_ws(masked, chain.end)
        if after < len(masked) and masked[after] not in _SPAWN_TERMINATORS:
            ambiguous(
                m.start(), chain.end,
                f"the call is followed by `{masked[after]}` (operator "
                f"or macro), so the operand extent is unclear",
            )
            continue
        operand = text[nxt : chain.end]
        edits.append(_Edit(
            m.start(), chain.end, "spawn { " + operand + " }",
            "spawn-call", "info",
            "rewrote `spawn call` as `spawn { call }` "
            "(NOVA-PARSE020): braces only, inside `scope {}`",
            "consume the scope-bound `Handle<T>` with `h.join()`; "
            "charge `ThreadSpawn` (+ `Suspend`/`sync` on join)",
        ))
    return _apply_phase(text, path, edits, direct)


# ---------------------------------------------------------------------------
# Driver
# ---------------------------------------------------------------------------

_PHASES = (
    _phase_pub,
    _phase_suffix,
    _phase_lifetime_refs,
    _phase_lifetime_generics,
    _phase_lifetime_where,
    _phase_effects,
    _phase_async,
    _phase_await_postfix,
    _phase_await_prefix,
    _phase_spawn,
)


def transform_source(text: str, path: str = "<snippet>") -> CodemodResult:
    """Run all codemod phases over `text`; return new text plus notes.

    Notes carry `applied=True` for rewrites that were made and
    `severity="ambiguous"` for detected constructs deliberately left
    unchanged.  A leading BOM is preserved in the output text and
    consumes no column in any note.
    """
    bom = text.startswith("\ufeff")
    body = text[1:] if bom else text
    notes: list[Diagnostic] = []
    work = body
    for phase in _PHASES:
        work, phase_notes = phase(work, path)
        notes.extend(phase_notes)
    notes.extend(_sweep_lifetimes(work, path))

    seen: set[tuple] = set()
    unique: list[Diagnostic] = []
    for d in notes:
        key = (
            d.rule, d.severity, d.line, d.column, d.end_line,
            d.end_column, d.message, d.applied,
        )
        if key not in seen:
            seen.add(key)
            unique.append(d)
    unique.sort(key=lambda d: (d.line, d.column, d.rule, d.message))
    return CodemodResult(
        text=("\ufeff" + work) if bom else work,
        notes=unique, path=path,
    )


transform_text = transform_source
codemod_source = transform_source
migrate_source = transform_source


def apply_codemod(text: str, path: str = "<snippet>") -> str:
    """Convenience wrapper returning only the rewritten text."""
    return transform_source(text, path=path).text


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


def collect_targets(
    inputs: list[Path], root: Path
) -> tuple[list[tuple[Path | None, str]], list[str]]:
    """Resolve inputs to (path, display) pairs; None path means stdin."""
    targets: list[tuple[Path | None, str]] = []
    errors: list[str] = []
    for inp in inputs:
        if str(inp) == "-":
            targets.append((None, "<stdin>"))
            continue
        if inp.is_dir():
            targets.extend(
                (p, _display_path(p, root))
                for p in sorted(inp.rglob("*.nova"), key=lambda q: q.as_posix())
                if p.is_file()
            )
        elif inp.is_file():
            targets.append((inp, _display_path(inp, root)))
        else:
            errors.append(f"{inp}: no such file or directory")
    return targets, errors


def _read_target_text(path: Path | None, stdin_cache: dict) -> str:
    if path is None:
        if "text" not in stdin_cache:
            stdin_cache["text"] = sys.stdin.read()
        return stdin_cache["text"]
    data = path.read_bytes()
    # utf-8-sig decoding: a BOM becomes a leading U+FEFF we preserve
    # through the transform and back onto disk byte-for-byte.
    return data.decode("utf-8-sig") if data.startswith(b"\xef\xbb\xbf") \
        else data.decode("utf-8")


def _summary_line(stats: Counter, files_scanned: int) -> str:
    return (
        f"# scanned {files_scanned} file(s): "
        f"{stats['edits']} transform(s) in {stats['files_changed']} "
        f"file(s), {stats['warnings']} warning(s), "
        f"{stats['ambiguous']} ambiguous"
    )


def _run_self_tests() -> int:
    test_file = Path(__file__).resolve().parent.parent / "tests" / "test_codemod.py"
    if not test_file.is_file():
        print(f"error: self-test file not found: {test_file}", file=sys.stderr)
        return 2
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "nova_codemod_selftest_tests", test_file
    )
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    suite = unittest.defaultTestLoader.loadTestsFromModule(mod)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return 0 if result.wasSuccessful() else 1


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    mode: str | None = None
    if argv and argv[0] in MODES:
        mode = argv.pop(0)

    parser = argparse.ArgumentParser(
        description="Mechanically migrate legacy/Rust-like Nova snippets: "
                    "delete lifetimes, effects{..} -> !{..}, async fn -> "
                    "fn + Suspend note, await t -> t.join(), spawn call "
                    "-> spawn { call }, pub(crate) -> pub (warn), strip "
                    "literal suffixes (warn). Ambiguous constructs are "
                    "reported, never silently rewritten."
    )
    parser.add_argument(
        "paths", nargs="*", type=Path,
        help=".nova-ish files or directories (default: repo root *.nova); "
             "'-' = stdin",
    )
    parser.add_argument(
        "--mode", choices=MODES, default=None,
        help="diff (default), check, or write",
    )
    parser.add_argument("--check", action="store_true", help="alias --mode check")
    parser.add_argument("--diff", action="store_true", help="alias --mode diff")
    parser.add_argument("--write", action="store_true", help="alias --mode write")
    parser.add_argument(
        "--root", type=Path, default=None,
        help="repo root for the default scan and relative display paths",
    )
    parser.add_argument("--json", action="store_true", dest="json_out",
                        help="emit a JSON report")
    parser.add_argument(
        "--format", choices=("text", "json"), default=None,
        help="output format (default: text, or json with --json)",
    )
    parser.add_argument(
        "--self-test", action="store_true",
        help="run tests/test_codemod.py and exit",
    )
    args = parser.parse_args(argv)

    if args.self_test:
        return _run_self_tests()

    flag_modes = [
        m for m, on in (
            ("diff", args.diff), ("check", args.check), ("write", args.write)
        ) if on
    ]
    if len(flag_modes) > 1 or (mode and args.mode and mode != args.mode) or (
        mode and flag_modes and mode not in flag_modes
    ) or (args.mode and flag_modes and args.mode not in flag_modes):
        parser.error("conflicting modes given (diff/check/write)")
    mode = mode or args.mode or (flag_modes[0] if flag_modes else "diff")
    as_json = args.json_out or args.format == "json"

    root = args.root.resolve() if args.root else _default_root()
    inputs: list[Path] = list(args.paths) if args.paths else [root]
    targets, errors = collect_targets(inputs, root)

    stats: Counter = Counter()
    files_scanned = 0
    json_files: list[dict] = []
    stdin_cache: dict = {}
    stdin_transformed: str | None = None

    for target_path, display in targets:
        try:
            original = _read_target_text(target_path, stdin_cache)
        except (OSError, UnicodeDecodeError) as exc:
            errors.append(f"{display}: {exc}")
            continue
        files_scanned += 1
        result = transform_source(original, path=display)
        changed = result.text != original
        stats["edits"] += len(result.edits)
        stats["warnings"] += len(result.warnings)
        stats["ambiguous"] += len(result.ambiguous)
        stats["notes"] += len(result.notes)
        if changed:
            stats["files_changed"] += 1

        diff_text = ""
        if changed:
            diff_text = "".join(difflib.unified_diff(
                original.splitlines(keepends=True),
                result.text.splitlines(keepends=True),
                fromfile=f"a/{display}",
                tofile=f"b/{display}",
            ))
            if diff_text and not diff_text.endswith("\n"):
                diff_text += "\n"

        if as_json:
            json_files.append({
                "path": display,
                "changed": changed,
                "diff": diff_text if mode == "diff" else "",
                "notes": [n.to_dict() for n in result.notes],
            })
        elif mode == "diff":
            if diff_text:
                sys.stdout.write(diff_text)
            for note in result.notes:
                print(note.format_text(), file=sys.stderr)
        elif mode == "check":
            for note in result.notes:
                print(note.format_text())
        elif mode == "write":
            for note in result.notes:
                print(note.format_text(), file=sys.stderr)
            if target_path is None:
                stdin_transformed = result.text
            elif changed and not result.ambiguous:
                try:
                    target_path.write_bytes(result.text.encode("utf-8"))
                except OSError as exc:
                    errors.append(f"{display}: {exc}")
            elif changed and result.ambiguous:
                print(
                    f"{display}: ambiguous construct(s) present; "
                    f"file NOT written",
                    file=sys.stderr,
                )

    summary = {
        "files_scanned": files_scanned,
        "files_changed": stats["files_changed"],
        "edits": stats["edits"],
        "warnings": stats["warnings"],
        "ambiguous": stats["ambiguous"],
        "notes": stats["notes"],
    }
    summary_line = _summary_line(stats, files_scanned)

    if as_json:
        sys.stdout.write(json.dumps({
            "mode": mode,
            "files": json_files,
            "summary": summary,
        }, indent=2) + "\n")
    elif mode == "check":
        print(summary_line)
    elif mode == "write" and stdin_transformed is not None:
        sys.stdout.write(stdin_transformed)
        print(summary_line, file=sys.stderr)
    else:
        print(summary_line, file=sys.stderr)

    for err in errors:
        print(f"error: {err}", file=sys.stderr)
    if errors:
        return 2
    if mode in ("diff", "check"):
        return 1 if (stats["files_changed"] or stats["ambiguous"]) else 0
    # write: 1 only when ambiguous files were skipped, not for warned edits
    return 1 if stats["ambiguous"] else 0


if __name__ == "__main__":
    raise SystemExit(main())

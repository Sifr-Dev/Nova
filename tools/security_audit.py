#!/usr/bin/env python3
"""Nova security audit: secrets, stdlib FFI ban, ambient authority, comptime purity.

Lexical scanner (stdlib only, no parser dependency). Four rule families:

===========================  ================================================
Rule                         What it catches
===========================  ================================================
secrets (SEC-SECRET001/002)  Committed credential literals: cloud/token
                             shapes (AWS key ids, GitHub/OpenAI/Slack/Google
                             tokens, JWTs, private-key headers) and
                             credential assignments (``api_key = "..."``,
                             ``password: "..."``, ``*_KEY=...`` env style).
                             Matched values are NEVER printed (name + length
                             only). Lines carrying the marker
                             ``security-audit:allow-secret`` are suppressed
                             (for tests with deliberate fakes). Documented
                             non-credentials: bare ``token`` with a short
                             digit-free value (debugger/lexer span-token
                             identifiers such as ``"tok.add.body"``), and
                             lowercase ``*_token`` names in code files
                             (uppercase-only env rule there; any-case in
                             config-like files such as ``.env``).
stdlib-ffi (SEC-STDLIB001-3) ``unsafe`` / ``unsafe_cast`` / ``extern`` /
003)                         raw-pointer spellings (``*const``/``*mut``,
                             ``raw_ptr``) and FFI surface in ``stdlib/``
                             code only. SPEC-0001 Stdlib row: no FFI v1,
                             no raw pointers -- so in stdlib these must
                             be none. ``.md`` files are scanned only
                             inside ```nova fenced blocks (prose such as
                             "no ``extern`` in v1" never fires).
ambient-authority            Env/time/random authority calls (``getenv``,
(SEC-AMBIENT001-003)         ``env::``, ``std.env``, ``argv``, ``now()``,
                             ``sleep``/``timeout``/``every``/``watchdog``,
                             ``Instant::``, ``system_time_now``, ``random()``,
                             ...) inside a function whose declared effect
                             set ``!{...}`` does not cover the required
                             atom (``EnvRead``/``EnvWrite``, ``ClockRead``,
                             ``RandomRead``). An explicit empty ``!{}``
                             (pure) is the sharpest case. The legacy timer
                             atom spelling ``clock`` also satisfies time
                             authority (timers.md provisional spelling).
                             Functions with NO effect set are not judged
                             here (many provisional fixtures omit it).
comptime-purity              Impurity keywords (ambient env/time/random
(SEC-COMPTIME001/002)        calls plus ``print``, ``spawn``, ``join``/
                             ``send``/``recv``, ``select``, fs/net/process
                             calls, ``exit``, stdio handles) inside a
                             ``comptime fn`` body, and effectful atoms
                             declared on a ``comptime fn`` signature.
                             Comptime evaluation is pure and deterministic
                             (SPEC-0001 Comptime row, NOVA-EFFECT008).
                             ``alloc``/``panic`` atoms and ``reflect<T>`` /
                             ``type_id<T>()`` are allowed in comptime.
===========================  ================================================

Comments and string/char literals are masked (length- and newline-
preserving, same discipline as ``tools/migrate_lint.py``; expressions in
``"{...}"`` interpolation holes stay visible) before Nova-source rules
run, so banned words inside them never fire. Secrets scanning deliberately
runs on raw text (a secret in a string is the finding), but only on
credential shapes -- bare words like "timer token" or "secret" in prose
do not fire.

Findings under ``conformance/illegal/`` that illustrate the banned
behaviour (e.g. TIMER-illegal-08's ``sleep`` in ``!{}``) are reported with
``expected_illegal: true`` and do not fail the audit unless ``--strict``
is given. Secret findings fail everywhere, including illegal fixtures.

Usage:
    python3 tools/security_audit.py                 # scan whole repo
    python3 tools/security_audit.py stdlib tools/   # scan given paths
    python3 tools/security_audit.py --json          # JSON report
    python3 tools/security_audit.py --self-test     # snippet tests

Positional paths may be files or directories (searched recursively);
``-`` scans stdin for secrets + Nova rules. With no paths, the repo root
(parent of ``tools/``, or ``--root``) is scanned.

Exit status: 0 = clean, 1 = error findings, 2 = usage/IO error.
Warnings (the bare ``token = "..."`` assignment shape) never fail the run.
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
    "Finding",
    "audit_secrets_text",
    "audit_nova_source",
    "lint_source",
    "audit_stdlib_source",
    "audit_stdlib_markdown",
    "scan_paths",
    "mask_comments_and_literals",
    "main",
]

ALLOW_SECRET_MARKER = "security-audit:allow-secret"

# ---------------------------------------------------------------------------
# Finding
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Finding:
    code: str
    severity: str  # "error" | "warning"
    category: str  # "secrets" | "stdlib-ffi" | "ambient-authority" | "comptime-purity"
    path: str
    line: int
    column: int
    end_line: int
    end_column: int
    message: str
    fix: str
    expected_illegal: bool = False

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
            "severity": self.severity,
            "category": self.category,
            "path": self.path,
            "line": self.line,
            "column": self.column,
            "end_line": self.end_line,
            "end_column": self.end_column,
            "span": self.span,
            "message": self.message,
            "help": self.fix,
            "fix": self.fix,
            "expected_illegal": self.expected_illegal,
        }

    def format_text(self) -> str:
        return (
            f"{self.path}:{self.line}:{self.column}: "
            f"{self.severity}[{self.code}]: {self.message} | help: {self.fix}"
        )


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


def _finding(
    code: str,
    severity: str,
    category: str,
    text: str,
    path: str,
    start: int,
    end: int,
    message: str,
    fix: str,
    expected_illegal: bool | None = None,
) -> Finding:
    line, col = _line_col(text, start)
    end_line, end_col = _line_col(text, end)
    return Finding(
        code=code,
        severity=severity,
        category=category,
        path=path,
        line=line,
        column=col,
        end_line=end_line,
        end_column=end_col,
        message=message,
        fix=fix,
        expected_illegal=(
            _is_illegal_fixture(path) if expected_illegal is None else expected_illegal
        ),
    )


# ---------------------------------------------------------------------------
# Masking comments and literals (offsets and newlines preserved)
# Same discipline as tools/migrate_lint.py: blank comments and
# string/char/byte literals, but keep "{expr}" interpolation holes visible.
# ---------------------------------------------------------------------------

_CHAR_RE = re.compile(r"'(?:\\.|[^'\\\n])'")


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
# Secrets (raw text; values never echoed)
# ---------------------------------------------------------------------------

_SECRET_FIX = (
    "remove the credential, rotate it if it was ever real, and load it "
    "from the environment or a secret manager at runtime; never commit literals"
)

# High-confidence token shapes: (label, compiled regex). The regex sources
# themselves must not match these patterns (they use character classes /
# escapes where a literal would), verified by running the audit on itself.
_HIGH_CONFIDENCE_SECRETS: list[tuple[str, re.Pattern]] = [
    ("AWS access key id", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("GitHub token", re.compile(r"\bgh[opsu]_[A-Za-z0-9]{20,}\b")),
    ("GitHub fine-grained token", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b")),
    ("OpenAI-style API key", re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{20,}\b")),
    ("Slack token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b")),
    ("Google API key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("private key block header", re.compile(r"-----BEGIN (?:[A-Z][A-Z ]*)?PRIVATE KEY-----")),
    (
        "JWT",
        re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"),
    ),
]

_CRED_NAME = (
    r"api[_-]?key|apikey|client[_-]?secret|access[_-]?token|auth[_-]?token"
    r"|private[_-]?key|secret[_-]?key|password|passwd|secret|token"
)
_SECRET_ASSIGN_RE = re.compile(
    r"(?i)\b(?P<name>" + _CRED_NAME + r")\b"
    r"(?:\s*:\s*[A-Za-z_][\w<>,\s\[\]]{0,40}?)?\s*[:=]\s*"
    r"(?:(?P<q>[\"'])(?P<val>[^\"'\n]{8,})(?P=q)"
    r"|(?P<val2>[^\s\"'#;,\]}]{8,}))"
)
# In code files the env rule is uppercase only (no IGNORECASE): env names
# are uppercase by convention, and lowercase *_token assignments there are
# ordinary identifiers (debugger span tokens, lexer tokens -- e.g.
# ``callsite_token="tok.main.call_inc"``) and must not fire. Config-like
# files (.env/.yml/.toml/.sh/...) use the any-case variant instead: a
# lowercase ``my_secret_token=...`` line in a real .env is still a
# committed credential, not an identifier.
_ENV_ASSIGN_RE = re.compile(
    r"(?m)^[ \t]*(?:export\s+)?(?P<name>[A-Z][A-Z0-9_]*"
    r"(?:_KEY|_SECRET|_TOKEN|_PASSWORD|_PASSWD))\s*=\s*(?P<val>[^\s#]{8,})"
)
_ENV_ASSIGN_RE_ANYCASE = re.compile(
    r"(?im)^[ \t]*(?:export\s+)?(?P<name>[A-Z][A-Z0-9_]*"
    r"(?:_KEY|_SECRET|_TOKEN|_PASSWORD|_PASSWD))\s*=\s*(?P<val>[^\s#]{8,})"
)

_PLACEHOLDER_MARKERS = (
    "example",
    "fake",
    "dummy",
    "placeholder",
    "changeme",
    "change-me",
    "redacted",
    "xxxx",
    "your-key",
    "your_key",
    "yourkey",
    "sample",
    "todo",
    "not-a-real",
    "notreal",
)


def _is_placeholder_value(value: str) -> bool:
    """True for non-credential values: env refs, placeholders, ellipses."""
    v = value.strip().strip("\"'")
    if len(v) < 8:
        return True
    if v.startswith(("$", "<", "{{", "%{", "os.", "secrets.", "env.", "(")):
        return True
    low = v.lower()
    if any(m in low for m in ("environ", "getenv", "secrets.", "os.environ")):
        return True
    if any(m in low for m in _PLACEHOLDER_MARKERS):
        return True
    if "..." in v or v in ("********", "........"):
        return True
    if len(set(v)) <= 2:  # *****, xxxxxxxx, 11111111, ...
        return True
    return False


_CONFIG_SUFFIXES = {".yml", ".yaml", ".toml", ".sh", ".ini", ".cfg", ".txt"}


def _is_config_like(path: str) -> bool:
    name = Path(path).name
    return name.startswith(".env") or Path(path).suffix.lower() in _CONFIG_SUFFIXES


def audit_secrets_text(text: str, path: str = "<snippet>") -> list[Finding]:
    """Scan raw text for committed credential literals (values redacted)."""
    if text.startswith("\ufeff"):
        text = text[1:]
    lines = text.splitlines()
    hits: list[Finding] = []

    def line_of(offset: int) -> str:
        return lines[text.count("\n", 0, offset)] if lines else ""

    def allowed(offset: int) -> bool:
        return ALLOW_SECRET_MARKER in line_of(offset)

    # -- high-confidence token shapes ------------------------------------
    seen_spans: set[tuple[int, int]] = set()
    for label, rx in _HIGH_CONFIDENCE_SECRETS:
        for m in rx.finditer(text):
            if (m.start(), m.end()) in seen_spans or allowed(m.start()):
                continue
            seen_spans.add((m.start(), m.end()))
            hits.append(
                _finding(
                    "SEC-SECRET001",
                    "error",
                    "secrets",
                    text,
                    path,
                    m.start(),
                    m.end(),
                    f"{label} committed (length {m.end() - m.start()}); value redacted",
                    _SECRET_FIX,
                    expected_illegal=False,
                )
            )

    # -- credential assignments ------------------------------------------
    seen_assign: set[tuple[int, str]] = set()  # (line, lowered name)
    for m in _SECRET_ASSIGN_RE.finditer(text):
        if allowed(m.start()):
            continue
        value = m.group("val") or m.group("val2") or ""
        if _is_placeholder_value(value):
            continue
        # Unquoted RHS in code is an expression (variable/call), not a
        # literal; only config-like files carry bare credential values.
        if not m.group("val") and ("(" in value or not _is_config_like(path)):
            continue
        name = m.group("name")
        # Bare `token` is weak evidence in this repo (lexer/debugger span
        # tokens like "tok.add.body"): require digit-bearing or long
        # values, which identifier-like token strings do not have.
        if name.lower() == "token" and len(value) < 24 and not any(
            ch.isdigit() for ch in value
        ):
            continue
        line_no = text.count("\n", 0, m.start()) + 1
        key = (line_no, name.lower())
        if key in seen_assign:
            continue
        seen_assign.add(key)
        severity = "warning" if name.lower() == "token" else "error"
        hits.append(
            _finding(
                "SEC-SECRET002",
                severity,
                "secrets",
                text,
                path,
                m.start("name"),
                m.end("name"),
                f"credential assignment to `{name}` with a literal value "
                f"(length {len(value.strip(chr(34) + chr(39)))}); value redacted",
                _SECRET_FIX,
                expected_illegal=False,
            )
        )

    # -- env-style NAME=value literals ------------------------------------
    # Any-case names only in config-like files (see _ENV_ASSIGN_RE above).
    _env_rx = _ENV_ASSIGN_RE_ANYCASE if _is_config_like(path) else _ENV_ASSIGN_RE
    for m in _env_rx.finditer(text):
        if allowed(m.start()):
            continue
        raw_value = m.group("val")
        value = raw_value.strip("\"'")
        if _is_placeholder_value(value) or "(" in raw_value:
            continue
        # In code files, only a quoted literal counts here; bare RHS is an
        # expression. Config-like files (.env/.yml/.toml/...) carry bare values.
        if not _is_config_like(path) and raw_value[:1] not in ("\"", "'"):
            continue
        name = m.group("name")
        line_no = text.count("\n", 0, m.start()) + 1
        key = (line_no, name.lower())
        # Same line/name already reported via the assignment rule (e.g.
        # API_KEY = "..." matches both shapes' intent). Env names carry
        # a suffix the cred-name rule cannot match, so overlap is rare.
        if key in seen_assign:
            continue
        seen_assign.add(key)
        hits.append(
            _finding(
                "SEC-SECRET002",
                "error",
                "secrets",
                text,
                path,
                m.start("name"),
                m.end("name"),
                f"credential env assignment `{name}` with a literal value "
                f"(length {len(value)}); value redacted",
                _SECRET_FIX,
                expected_illegal=False,
            )
        )

    hits.sort(key=lambda d: (d.line, d.column, d.code))
    return hits


# ---------------------------------------------------------------------------
# Stdlib FFI ban (unsafe / extern / raw pointers) -- stdlib code only
# ---------------------------------------------------------------------------

_STDLIB_FIX = (
    "v1 stdlib has no FFI, unsafe, or raw pointers (SPEC-0001 Stdlib row); "
    "use safe &T/&mut T references and declare the effects in !{...} instead"
)

_STDLIB_FFI_RULES: list[tuple[str, str, re.Pattern]] = [
    ("SEC-STDLIB001", "unsafe_cast", re.compile(r"\bunsafe_cast\b")),
    ("SEC-STDLIB001", "unsafe", re.compile(r"\bunsafe\b")),
    ("SEC-STDLIB002", "extern", re.compile(r"\bextern\b")),
    (
        "SEC-STDLIB003",
        "raw pointer (*const/*mut)",
        re.compile(r"\*\s*(?:const|mut)\b"),
    ),
    (
        "SEC-STDLIB003",
        "raw pointer name",
        re.compile(r"\braw_ptr\b|\bRawPtr\b|\braw_pointer\b", re.IGNORECASE),
    ),
    ("SEC-STDLIB003", "FFI surface", re.compile(r"\bffi\b", re.IGNORECASE)),
]


def _scan_stdlib_masked(masked: str, original: str, path: str) -> list[Finding]:
    hits: list[Finding] = []
    for code, label, rx in _STDLIB_FFI_RULES:
        for m in rx.finditer(masked):
            snippet = " ".join(original[m.start() : m.end()].split())
            hits.append(
                _finding(
                    code,
                    "error",
                    "stdlib-ffi",
                    masked,
                    path,
                    m.start(),
                    m.end(),
                    f"`{snippet}` in stdlib ({label}): FFI/unsafe/raw "
                    f"pointers do not exist in v1 stdlib",
                    _STDLIB_FIX,
                    expected_illegal=False,
                )
            )
    hits.sort(key=lambda d: (d.line, d.column, d.code))
    return hits


def audit_stdlib_source(text: str, path: str = "<stdlib>") -> list[Finding]:
    """Scan one stdlib Nova source string for unsafe/extern/raw pointers."""
    if text.startswith("\ufeff"):
        text = text[1:]
    return _scan_stdlib_masked(mask_comments_and_literals(text), text, path)


def _extract_fenced_nova_lang(text: str) -> str:
    """Blank everything except ```nova fenced code (offsets preserved)."""
    out: list[str] = []
    in_fence = False
    keep = False
    for line in text.splitlines(keepends=True):
        stripped = line.strip()
        body = line.rstrip("\r\n")
        newline = line[len(body) :]
        if stripped.startswith("```"):
            lang = stripped[3:].strip().lower()
            if not in_fence:
                in_fence = True
                keep = lang in ("nova", "")
            else:
                in_fence = False
                keep = False
            out.append(" " * len(body) + newline)
            continue
        out.append(body + newline if (in_fence and keep) else " " * len(body) + newline)
    return "".join(out)


def audit_stdlib_markdown(text: str, path: str = "<stdlib.md>") -> list[Finding]:
    """Scan ```nova blocks of a stdlib .md file for the v1 FFI ban."""
    if text.startswith("\ufeff"):
        text = text[1:]
    fenced = _extract_fenced_nova_lang(text)
    return _scan_stdlib_masked(mask_comments_and_literals(fenced), fenced, path)


# ---------------------------------------------------------------------------
# Nova function extraction (ambient authority + comptime purity)
# ---------------------------------------------------------------------------


@dataclass
class _FnInfo:
    name: str
    is_comptime: bool
    effects: frozenset[str] | None  # None = no effect set written
    effects_span: tuple[int, int] | None
    body_start: int  # offset of '{'
    body_end: int  # offset just past matching '}'


_FN_RE = re.compile(
    r"(?<![\w.])(?:pub\s+)?(?P<comptime>comptime\s+|const\s+)?(?:pub\s+)?"
    r"fn\s+(?P<name>[A-Za-z_][\w]*)"
)


def _match_brace(text: str, open_idx: int) -> int:
    depth = 0
    for i in range(open_idx, len(text)):
        c = text[i]
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return i + 1
    return len(text)


def _iter_functions(masked: str) -> list[_FnInfo]:
    fns: list[_FnInfo] = []
    for m in _FN_RE.finditer(masked):
        i = m.end()
        effects: frozenset[str] | None = None
        effects_span: tuple[int, int] | None = None
        body_start: int | None = None
        body_end: int | None = None
        n = len(masked)
        while i < n:
            c = masked[i]
            if c == ";":
                break  # trait/body-less signature: no body to audit
            if c == "!":
                j = i + 1
                while j < n and masked[j].isspace():
                    j += 1
                if j < n and masked[j] == "{":
                    close = masked.find("}", j)
                    if close == -1:
                        i = n
                        break
                    inner = masked[j + 1 : close]
                    effects = frozenset(
                        a.strip() for a in inner.split(",") if a.strip()
                    )
                    effects_span = (i, close + 1)
                    i = close + 1
                    continue
                i += 1
                continue
            if c == "{":
                body_start = i
                body_end = _match_brace(masked, i)
                break
            i += 1
        if body_start is None or body_end is None:
            continue
        fns.append(
            _FnInfo(
                name=m.group("name"),
                is_comptime=m.group("comptime") is not None,
                effects=effects,
                effects_span=effects_span,
                body_start=body_start,
                body_end=body_end,
            )
        )
    return fns


# Ambient authority: (category-key, code, satisfying atoms, fix atom label,
# [(label, regex), ...])
_AMBIENT_RULES: list[tuple[str, str, frozenset[str], str, list[tuple[str, re.Pattern]]]] = [
    (
        "env",
        "SEC-AMBIENT001",
        frozenset({"EnvRead", "EnvWrite"}),
        "EnvRead/EnvWrite",
        [
            ("getenv()", re.compile(r"\b(?:getenv|setenv|get_env|set_env|env_var|lookup_env)\s*\(")),
            ("env::", re.compile(r"\b(?:Env|env)\s*::\s*[A-Za-z_]")),
            ("std.env", re.compile(r"\bstd\.env\b")),
            ("environ", re.compile(r"\benviron\b\s*(?:\(|::|\[|\.)")),
            ("args()", re.compile(r"\bargs\s*\(\s*\)")),
            ("argv", re.compile(r"\bargv\b")),
            ("current_dir()", re.compile(r"\bcurrent_dir\s*\(")),
            ("home_dir()", re.compile(r"\bhome_dir\s*\(")),
        ],
    ),
    (
        "time",
        "SEC-AMBIENT002",
        frozenset({"ClockRead", "clock"}),
        "ClockRead",
        [
            ("now()", re.compile(r"\bnow\s*\(")),
            ("sleep()", re.compile(r"\bsleep(?:_until)?\s*\(")),
            ("timeout()", re.compile(r"\btimeout\s*\(")),
            ("every()", re.compile(r"\bevery\s*\(")),
            ("retry()", re.compile(r"\bretry\s*\(")),
            ("watchdog()", re.compile(r"\bwatchdog\s*\(")),
            ("Timer::", re.compile(r"\bTimer\s*::\s*[A-Za-z_]\w*\s*\(")),
            (
                "Instant::/Clock::",
                re.compile(r"\b(?:Instant|Clock|ManualClock|SystemTime|WallClock)\s*::\s*[A-Za-z_]\w*\s*\("),
            ),
            ("system_time_now", re.compile(r"\bsystem_time_now\b")),
            ("wall_clock", re.compile(r"\bwall_clock\b")),
            ("clock_gettime", re.compile(r"\bclock_gettime\b")),
            ("std.time", re.compile(r"\bstd\.time\b")),
            ("advance_fake_clock()", re.compile(r"\badvance_fake_clock\s*\(")),
        ],
    ),
    (
        "random",
        "SEC-AMBIENT003",
        frozenset({"RandomRead"}),
        "RandomRead",
        [
            ("random()", re.compile(r"\b(?:random|rand|entropy|getrandom)\s*\(")),
            ("random_bytes()", re.compile(r"\brandom_bytes\s*\(")),
            ("Random::", re.compile(r"\bRandom\s*::")),
            ("rand::", re.compile(r"\brand\s*::")),
            ("fill_random()", re.compile(r"\bfill_random\s*\(")),
        ],
    ),
]

_COMPTIME_EXTRA_PATTERNS: list[tuple[str, re.Pattern]] = [
    ("print()", re.compile(r"\bprint(?:ln)?\s*\(")),
    ("eprint()", re.compile(r"\beprint(?:ln)?\s*\(")),
    ("spawn", re.compile(r"\bspawn\b\s*(?:\{|\()")),
    ("join/send/recv", re.compile(r"\.(?:join|send|recv)\s*\(")),
    ("select", re.compile(r"\bselect\s*\{")),
    ("fs call", re.compile(r"\b(?:read_file|write_file|open_file|create_file|delete_file|remove_file|rename_file)\s*\(")),
    ("fs::/std.fs", re.compile(r"\b(?:Fs|fs|std\.fs)\s*(?:::|\.)")),
    ("net call", re.compile(r"\b(?:connect|listen|bind|accept)\s*\(")),
    ("net::/std.net", re.compile(r"\b(?:Net|net|std\.net)\s*(?:::|\.)")),
    ("process call", re.compile(r"\b(?:exec|spawn_process|run_process|process_spawn|system_command)\s*\(")),
    ("process::/std.process", re.compile(r"\b(?:Process|process|std\.process)\s*(?:::|\.)")),
    ("exit()", re.compile(r"\b(?:exit|abort)\s*\(")),
    ("stdio handle", re.compile(r"\b(?:stdin|stdout|stderr)\b")),
    ("io::/std.io", re.compile(r"\b(?:Io|io|std\.io)\s*(?:::|\.)")),
]

_COMPTIME_BAD_ATOMS = frozenset(
    {
        "ClockRead", "clock", "EnvRead", "EnvWrite", "RandomRead",
        "FsCreate", "FsDelete", "FsMetadata", "FsRead", "FsWrite",
        "IoRead", "IoWrite", "NetConnect", "NetListen", "NetRecv", "NetSend",
        "ProcessControl", "ProcessSpawn", "ThreadSpawn", "spawn",
        "Suspend", "sync", "log",
    }
)


def _ambient_matches(
    body: str,
) -> list[tuple[str, str, frozenset[str], str, str, int, int]]:
    """(rule-key, code, satisfying-atoms, atom-label, label, start, end)."""
    out: list[tuple[str, str, frozenset[str], str, str, int, int]] = []
    seen: set[tuple[str, int, int]] = set()
    for key, code, atoms, atom_label, patterns in _AMBIENT_RULES:
        for label, rx in patterns:
            for m in rx.finditer(body):
                span = (key, m.start(), m.end())
                if span in seen:
                    continue
                seen.add(span)
                out.append((key, code, atoms, atom_label, label, m.start(), m.end()))
    out.sort(key=lambda t: (t[5], t[6]))
    return out


def audit_nova_source(text: str, path: str = "<snippet>") -> list[Finding]:
    """Audit one Nova source string for ambient authority + comptime purity."""
    if text.startswith("\ufeff"):
        text = text[1:]
    masked = mask_comments_and_literals(text)
    expected_illegal = _is_illegal_fixture(path)
    hits: list[Finding] = []

    for fn in _iter_functions(masked):
        body = masked[fn.body_start : fn.body_end]
        base = fn.body_start

        if fn.is_comptime:
            # Effectful atoms declared on a comptime signature.
            if fn.effects is not None and fn.effects_span is not None:
                bad = sorted(fn.effects & _COMPTIME_BAD_ATOMS)
                if bad:
                    s, e = fn.effects_span
                    hits.append(
                        _finding(
                            "SEC-COMPTIME002",
                            "error",
                            "comptime-purity",
                            masked,
                            path,
                            s,
                            e,
                            f"comptime fn `{fn.name}` declares effectful "
                            f"atom(s) {', '.join(bad)}: comptime evaluation "
                            f"is pure and deterministic",
                            "drop the effect atoms from the comptime fn "
                            "signature (comptime is pure; `alloc`/`panic` "
                            "atoms are the only tolerated charges)",
                            expected_illegal=expected_illegal,
                        )
                    )
            # Impurity keywords in the comptime body (ambient + extra).
            spans: dict[tuple[int, int], str] = {}
            for _key, _code, _atoms, _alabel, label, s, e in _ambient_matches(body):
                spans.setdefault((s, e), label)
            for label, rx in _COMPTIME_EXTRA_PATTERNS:
                for m in rx.finditer(body):
                    spans.setdefault((m.start(), m.end()), label)
            for (s, e), label in sorted(spans.items()):
                snippet = " ".join(text[base + s : base + e].split())
                hits.append(
                    _finding(
                        "SEC-COMPTIME001",
                        "error",
                        "comptime-purity",
                        masked,
                        path,
                        base + s,
                        base + e,
                        f"comptime fn `{fn.name}` uses impure `{label}` "
                        f"(`{snippet}`): comptime evaluation must be pure "
                        f"and deterministic (no env/time/random/IO/process)",
                        "move the effectful operation to ordinary runtime "
                        "code with the matching atom in !{...}; keep the "
                        "comptime fn pure (reflect<T>/type_id<T>() are allowed)",
                        expected_illegal=expected_illegal,
                    )
                )
            continue

        # Ordinary fn: only judge functions with an explicit effect set.
        if fn.effects is None:
            continue
        for key, code, atoms, atom_label, label, s, e in _ambient_matches(body):
            if fn.effects & atoms:
                continue  # declared authority is not ambient authority
            snippet = " ".join(text[base + s : base + e].split())
            if not fn.effects:
                where = f"pure fn `{fn.name}` (!{{}})"
            else:
                where = (
                    f"fn `{fn.name}` (declared !{{{', '.join(sorted(fn.effects))}}})"
                )
            hits.append(
                _finding(
                    code,
                    "error",
                    "ambient-authority",
                    masked,
                    path,
                    base + s,
                    base + e,
                    f"{where} uses ambient {key} authority `{label}` "
                    f"(`{snippet}`) without declaring {atom_label}: there "
                    f"is no un-effected ambient authority",
                    f"declare `{atom_label}` in the fn's trailing !{{...}} "
                    f"effect set, or pass the value in as a parameter",
                    expected_illegal=expected_illegal,
                )
            )

    hits.sort(key=lambda d: (d.line, d.column, d.code))
    return hits


lint_source = audit_nova_source


# ---------------------------------------------------------------------------
# Tree scanning / CLI
# ---------------------------------------------------------------------------

_SKIP_DIRS = {
    ".git",
    "__pycache__",
    ".pytest_cache",
    "target",
    "node_modules",
    ".venv",
    "venv",
}

_TEXT_SUFFIXES = {
    ".nova", ".md", ".py", ".rs", ".toml", ".json", ".yml", ".yaml",
    ".txt", ".sh", ".c", ".h", ".cfg", ".ini", ".lock",
}
_BINARY_SUFFIXES = {
    ".pyc", ".pyo", ".so", ".o", ".a", ".elf", ".png", ".jpg", ".jpeg",
    ".gif", ".ico", ".pdf", ".zip", ".gz", ".woff", ".woff2", ".ttf",
    ".otf", ".wasm", ".class", ".jar",
}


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


def _is_stdlib_path(display: str) -> bool:
    # Repo-relative displays start with "stdlib/"; absolute displays (scan
    # input outside --root) carry it as a later segment. Either counts.
    parts = [seg for seg in display.split("/") if seg not in ("", ".")]
    return "stdlib" in parts


def _is_text_file(p: Path) -> bool:
    if p.suffix.lower() in _BINARY_SUFFIXES:
        return False
    if p.suffix.lower() in _TEXT_SUFFIXES:
        return True
    if p.name.startswith(".env") or p.name in ("Dockerfile", "Makefile"):
        return True
    return p.suffix == ""


def _audit_text(
    text: str, suffix: str, display: str
) -> list[Finding]:
    """All rules for one text file."""
    hits: list[Finding] = []
    hits.extend(audit_secrets_text(text, path=display))
    if suffix == ".nova":
        hits.extend(audit_nova_source(text, path=display))
    if _is_stdlib_path(display):
        if suffix == ".nova":
            hits.extend(audit_stdlib_source(text, path=display))
        elif suffix == ".md":
            hits.extend(audit_stdlib_markdown(text, path=display))
    return hits


def scan_paths(
    inputs: list[Path], root: Path
) -> tuple[list[Finding], int, list[str]]:
    """Scan files/dirs (`-` = stdin). Returns (findings, files, errors)."""
    findings: list[Finding] = []
    errors: list[str] = []
    files_scanned = 0
    for inp in inputs:
        if str(inp) == "-":
            files_scanned += 1
            text = sys.stdin.read()
            findings.extend(audit_secrets_text(text, path="<stdin>"))
            findings.extend(audit_nova_source(text, path="<stdin>"))
            continue
        if inp.is_dir():
            targets: list[Path] = []
            for p in sorted(inp.rglob("*"), key=lambda q: q.as_posix()):
                if any(part in _SKIP_DIRS for part in p.parts):
                    continue
                if p.is_file() and _is_text_file(p):
                    targets.append(p)
        elif inp.is_file():
            targets = [inp] if _is_text_file(inp) else []
            if not targets:
                errors.append(f"{inp}: not a text file (unsupported suffix)")
                continue
        else:
            errors.append(f"{inp}: no such file or directory")
            continue
        for target in targets:
            display = _display_path(target, root)
            try:
                raw = target.read_bytes()
            except OSError as exc:
                errors.append(f"{display}: {exc}")
                continue
            if b"\x00" in raw[:8192]:
                continue  # binary payload under a text suffix: not scanned
            try:
                text = raw.decode("utf-8-sig")
            except UnicodeDecodeError as exc:
                errors.append(f"{display}: not valid UTF-8 ({exc})")
                continue
            files_scanned += 1
            findings.extend(_audit_text(text, target.suffix.lower(), display))
    findings.sort(key=lambda d: (d.path, d.line, d.column, d.code))
    return findings, files_scanned, errors


def _failing(findings: list[Finding], strict: bool) -> list[Finding]:
    return [
        d
        for d in findings
        if d.severity == "error" and (strict or not d.expected_illegal)
    ]


def _print_summary(findings: list[Finding], files_scanned: int, strict: bool) -> None:
    errors = sum(1 for d in findings if d.severity == "error")
    warnings = sum(1 for d in findings if d.severity == "warning")
    expected = sum(1 for d in findings if d.expected_illegal)
    failing = _failing(findings, strict)
    print(
        f"# scanned {files_scanned} text file(s): {len(findings)} finding(s) "
        f"({errors} error(s), {warnings} warning(s)); "
        f"{expected} in conformance/illegal fixtures (expected"
        + (", counted" if strict else ", ignored unless --strict")
        + ")"
    )
    if findings:
        by_code = Counter(d.code for d in findings)
        print("# by-code " + " ".join(f"{k}={by_code[k]}" for k in sorted(by_code)))
        by_cat = Counter(d.category for d in findings)
        print(
            "# by-category "
            + " ".join(f"{k}={by_cat[k]}" for k in sorted(by_cat))
        )
    stdlib_hits = [d for d in findings if d.category == "stdlib-ffi"]
    stdlib_failing = [d for d in stdlib_hits if not d.expected_illegal]
    print(
        "stdlib FFI (v1: unsafe/extern/raw pointer = none): "
        + ("FAIL" if stdlib_failing else "PASS")
        + f" ({len(stdlib_hits)} finding(s) in stdlib code)"
    )
    print(
        "OVERALL: " + ("FAIL" if failing else "PASS")
        + f" ({len(failing)} failing error(s))"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="security_audit",
        description="Scan the Nova repo for committed secrets, stdlib "
        "unsafe/extern/raw-pointer (FFI) surface (none in v1), ambient "
        "env/time/random authority in pure !{} fns, and comptime impurity "
        "keywords. Secret values are never printed.",
    )
    parser.add_argument(
        "paths", nargs="*", type=Path,
        help="files or directories (default: repo root); '-' = stdin",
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
        "-q", "--quiet", action="store_true",
        help="suppress the text summary (findings still printed)",
    )
    parser.add_argument(
        "--strict", action="store_true",
        help="also fail on findings in conformance/illegal fixtures "
        "(default: those are expected illustrations, reported separately)",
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
    findings, files_scanned, errors = scan_paths(inputs, root)

    for err in errors:
        print(f"error: {err}", file=sys.stderr)

    as_json = args.json or args.format == "json"
    if as_json:
        failing = _failing(findings, args.strict)
        report = {
            "ok": not failing and not errors,
            "root": root.as_posix(),
            "strict": args.strict,
            "files_scanned": files_scanned,
            "findings": [d.to_dict() for d in findings],
            "summary": {
                "errors": sum(1 for d in findings if d.severity == "error"),
                "warnings": sum(1 for d in findings if d.severity == "warning"),
                "expected_illegal": sum(
                    1 for d in findings if d.expected_illegal
                ),
                "failing": len(failing),
                "by_code": dict(
                    sorted(Counter(d.code for d in findings).items())
                ),
                "by_category": dict(
                    sorted(Counter(d.category for d in findings).items())
                ),
                "stdlib_ffi_findings": sum(
                    1 for d in findings if d.category == "stdlib-ffi"
                ),
            },
        }
        sys.stdout.write(json.dumps(report, indent=2) + "\n")
    else:
        for d in findings:
            print(d.format_text())
        if not args.quiet:
            _print_summary(findings, files_scanned, args.strict)

    if errors:
        return 2
    return 1 if _failing(findings, args.strict) else 0


# ---------------------------------------------------------------------------
# Embedded snippet tests (`--self-test`, also re-exported by
# tests/test_security_audit.py). Deliberate fake credentials are built by
# concatenation and/or carry the allow-secret marker so this file itself
# stays clean under a repo scan.
# ---------------------------------------------------------------------------


class SecurityAuditSnippetTests(unittest.TestCase):
    def codes(self, hits: list[Finding]) -> list[str]:
        return [d.code for d in hits]

    # -- secrets ----------------------------------------------------------

    def test_aws_key_shape_flagged_and_redacted(self) -> None:
        fake = "AKIA" + "1234567890ABCDEF"  # security-audit:allow-secret
        hits = audit_secrets_text(f'key = "{fake}"\n')  # security-audit:allow-secret
        self.assertEqual(self.codes(hits), ["SEC-SECRET001"])
        self.assertNotIn(fake, hits[0].format_text())
        self.assertNotIn(fake, hits[0].message)
        self.assertIn("redacted", hits[0].message)

    def test_github_and_private_key_shapes(self) -> None:
        gh = "ghp_" + "A1b2" * 6  # security-audit:allow-secret
        hits = audit_secrets_text(f'token_value = "{gh}"\n')  # security-audit:allow-secret
        self.assertIn("SEC-SECRET001", self.codes(hits))
        self.assertNotIn(gh, hits[0].format_text())
        hdr = "-----BEGIN " + "RSA PRIVATE KEY-----"  # security-audit:allow-secret
        hits = audit_secrets_text(hdr + "\n")  # security-audit:allow-secret
        self.assertIn("SEC-SECRET001", self.codes(hits))

    def test_credential_assignment_flagged(self) -> None:
        src = 'api_key = "correcthorsebatterystaple"\n'  # security-audit:allow-secret
        hits = audit_secrets_text(src)
        self.assertEqual(self.codes(hits), ["SEC-SECRET002"])
        self.assertEqual(hits[0].severity, "error")
        self.assertNotIn("correcthorsebatterystaple", hits[0].format_text())

    def test_bare_token_assignment_is_warning(self) -> None:
        src = 'token = "tok_live_9f8e7d6c5b4a"\n'  # security-audit:allow-secret
        hits = audit_secrets_text(src)
        self.assertEqual(self.codes(hits), ["SEC-SECRET002"])
        self.assertEqual(hits[0].severity, "warning")

    def test_env_refs_and_placeholders_clean(self) -> None:
        clean = [
            'api_key = os.environ["MY_KEY"]\n',
            "NOVA_CONFORMANCE_KEY: ${{ secrets.NOVA_CONFORMANCE_KEY }}\n",
            'password = "changeme-please-rotate"\n',
            'secret = "..."\n',
            'MY_API_KEY=${MY_API_KEY}\n',
            "// the watchdog token (TC-W2) generation check\n",
            "let token = make_token();\n",
            # identifier-like span tokens (debugger/lexer) are not credentials
            'bp = m.add(token="tok.add.body")\n',
            'callsite_token="tok.main.call_inc"\n',
        ]
        for src in clean:
            self.assertEqual(audit_secrets_text(src), [], src)

    def test_lowercase_env_assignment_flagged_only_in_config(self) -> None:
        src = "my_secret_token=correcthorsebatterystaple\n"
        hits = audit_secrets_text(src, path=".env")
        self.assertEqual(self.codes(hits), ["SEC-SECRET002"])
        self.assertEqual(hits[0].severity, "error")
        # In code, lowercase *_token is an ordinary identifier (span tokens);
        # uppercase env names still fire there.
        self.assertEqual(audit_secrets_text(src, path="tools/x.py"), [])
        hits = audit_secrets_text(
            'MY_SECRET_TOKEN="correcthorsebatterystaple"\n', path="tools/x.py"
        )
        self.assertEqual(self.codes(hits), ["SEC-SECRET002"])

    def test_allow_marker_suppresses_line(self) -> None:
        src = 'api_key = "correcthorsebatterystaple"  # security-audit:allow-secret\n'
        self.assertEqual(audit_secrets_text(src), [])

    # -- stdlib FFI ban ----------------------------------------------------

    def test_stdlib_unsafe_extern_raw_pointer(self) -> None:
        src = (
            "pub fn bad(p: *mut i64) -> i64 !{} {\n"
            "    unsafe { unsafe_cast }\n"
            "}\n"
            'extern "C" fn ext(x: i64) -> i64 !{};\n'
        )
        hits = audit_stdlib_source(src, path="stdlib/core.nova")
        found = {(d.code, d.message.split(":")[0]) for d in hits}
        self.assertTrue(any(c == "SEC-STDLIB003" for c, _ in found), hits)
        self.assertTrue(any(c == "SEC-STDLIB001" for c, _ in found), hits)
        self.assertTrue(any(c == "SEC-STDLIB002" for c, _ in found), hits)
        self.assertTrue(all(d.category == "stdlib-ffi" for d in hits))

    def test_stdlib_clean_stub_and_prose_do_not_fire(self) -> None:
        clean = (
            "pub fn get(&self, i: i64) -> Result<i64, IndexError> !{} {\n"
            "    fail .Todo;\n"
            "}\n"
            "// no extern, no raw pointers (v1)\n"
            'let s = "unsafe extern *const";\n'
        )
        self.assertEqual(audit_stdlib_source(clean), [])
        md = (
            "# core\nNo `extern`, no raw pointers, no unsafe in v1.\n"
            "```nova\npub fn checked_add(a: i64) -> i64 !{};\n```\n"
        )
        self.assertEqual(audit_stdlib_markdown(md), [])

    def test_stdlib_markdown_fence_is_scanned(self) -> None:
        md = (
            "prose: extern is banned\n"
            "```nova\npub fn f(p: *const u8) -> i64 !{};\n```\n"
        )
        hits = audit_stdlib_markdown(md, path="stdlib/core.md")
        self.assertEqual(self.codes(hits), ["SEC-STDLIB003"])
        self.assertEqual(hits[0].line, 3)

    # -- ambient authority -------------------------------------------------

    def test_time_in_pure_fn_flagged(self) -> None:
        src = "fn f() -> i64 !{} {\n    let t = now();\n    sleep(t);\n    0\n}\n"
        hits = audit_nova_source(src)
        self.assertEqual(self.codes(hits), ["SEC-AMBIENT002", "SEC-AMBIENT002"])

    def test_env_and_random_in_pure_fn_flagged(self) -> None:
        src = (
            "fn f() -> i64 !{} {\n"
            "    let a = env::get(\"X\");\n"
            "    let b = random_bytes(4);\n"
            "    a + b\n"
            "}\n"
        )
        hits = audit_nova_source(src)
        self.assertEqual(
            self.codes(hits), ["SEC-AMBIENT001", "SEC-AMBIENT003"]
        )

    def test_declared_authority_is_clean(self) -> None:
        clean = [
            "fn f() -> i64 !{ClockRead} {\n    let t = now();\n    0\n}\n",
            # legacy timers.md atom spelling also satisfies time authority
            "fn f() -> i64 !{clock, Suspend} {\n    sleep(Duration::millis_const(1));\n    0\n}\n",
            "fn f() -> i64 !{EnvRead} {\n    getenv(\"X\");\n    0\n}\n",
            "fn f() -> i64 !{RandomRead} {\n    random_bytes(8);\n    0\n}\n",
            # constant durations are pure construction, not clock reads
            "fn f() -> i64 !{} {\n    let d = Duration::millis_const(10);\n    0\n}\n",
        ]
        for src in clean:
            self.assertEqual(audit_nova_source(src), [], src)

    def test_missing_atom_in_nonpure_fn_flagged(self) -> None:
        src = "fn f() -> i64 !{Suspend} {\n    let t = now();\n    0\n}\n"
        hits = audit_nova_source(src)
        self.assertEqual(self.codes(hits), ["SEC-AMBIENT002"])
        self.assertIn("ClockRead", hits[0].fix)

    def test_no_effect_set_not_judged_and_literals_masked(self) -> None:
        # No !{...} written: provisional spelling, outside this rule's scope.
        self.assertEqual(
            audit_nova_source("fn f() -> i64 {\n    let t = now();\n    0\n}\n"), []
        )
        src = (
            "fn f() -> i64 !{} {\n"
            '    let s = "now() getenv( sleep(";\n'
            "    // now() in a comment\n"
            "    0\n"
            "}\n"
        )
        self.assertEqual(audit_nova_source(src), [])

    def test_interpolation_hole_is_still_scanned(self) -> None:
        src = 'fn f() -> i64 !{} {\n    print("{now()}");\n    0\n}\n'
        hits = audit_nova_source(src)
        self.assertEqual(self.codes(hits), ["SEC-AMBIENT002"])

    def test_illegal_fixture_classification(self) -> None:
        src = "fn run() -> i64 !{} {\n    return sleep(Duration::millis_const(10));\n}\n"
        bad = audit_nova_source(src, path="conformance/illegal/TIMER-x.nova")
        self.assertTrue(bad[0].expected_illegal)
        ok = audit_nova_source(src, path="examples/x.nova")
        self.assertFalse(ok[0].expected_illegal)

    # -- comptime purity ---------------------------------------------------

    def test_comptime_impurity_flagged(self) -> None:
        src = (
            "comptime fn f() -> i64 {\n"
            "    let t = now();\n"
            "    print(t);\n"
            "    sleep(t);\n"
            "    0\n"
            "}\n"
        )
        hits = audit_nova_source(src)
        self.assertTrue(hits)
        self.assertTrue(all(d.code == "SEC-COMPTIME001" for d in hits), hits)
        self.assertTrue(all(d.category == "comptime-purity" for d in hits))

    def test_comptime_declared_effect_flagged(self) -> None:
        src = "comptime fn f() -> i64 !{ClockRead} {\n    0\n}\n"
        hits = audit_nova_source(src)
        self.assertEqual(self.codes(hits), ["SEC-COMPTIME002"])

    def test_comptime_pure_code_clean(self) -> None:
        src = (
            "struct Rect { w: i64, }\n"
            "comptime fn is_rect[T]() -> Bool {\n"
            "    return type_id<T>() == type_id<Rect>();\n"
            "}\n"
            "comptime fn rect_name() -> Str {\n"
            "    return reflect<Rect>().name;\n"
            "}\n"
            "comptime fn next(x: i64) -> i64 !{alloc} {\n"
            "    x + 1\n"
            "}\n"
        )
        self.assertEqual(audit_nova_source(src), [])

    def test_print_in_pure_runtime_fn_not_comptime_issue(self) -> None:
        src = "fn f() -> i64 !{} {\n    print(1);\n    0\n}\n"
        self.assertEqual(audit_nova_source(src), [])


def _run_self_tests() -> int:
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(
        SecurityAuditSnippetTests
    )
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())

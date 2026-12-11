"""Seeded fuzz tests for the Nova Python tools (tools/*.py).

For each of >=300 seeded inputs (plus fixed edge cases) this feeds the
same random byte/token text to the Python APIs of all four tools:

  * tools/migrate_lint.py    -- lint_source (+ mask_comments_and_literals)
  * tools/race_check.py      -- check_source (+ mask_comments_and_literals)
  * tools/security_audit.py  -- audit_secrets_text, audit_nova_source,
                                audit_stdlib_source, audit_stdlib_markdown
                                (+ mask_comments_and_literals)
  * tools/nova_fmt.py        -- check_text, check_bytes, format_text

and, for a deterministic subprocess subset (spread across every input
kind, plus invalid-UTF-8 edge files), runs each tool script end-to-end
on a temp file.

Per case the tests assert:

  * no exception / no Python traceback escapes the API, and the
    subprocess is not killed by a signal (host crash) and does not
    time out -- every call is bounded (SIGALRM per API call,
    subprocess timeout); input sizes are capped too;
  * subprocess exit codes are in {0, 1, 2} only (0 = clean,
    1 = findings/violations, 2 = usage/IO/decode error);
  * determinism: every API bundle and every subprocess run is executed
    twice and the results (exit code, stdout, stderr / serialised
    diagnostics) must be byte-identical.

Generation depends only on ``random.Random(seed)`` (one stream per
case), so any failure reproduces from its seed alone.  ``seed % 8``
selects the input kind (raw bytes, token soup, mutated templates,
delimiter/string/comment torture, control/unicode soup, over-width
lines, structured-snippet mutation, keyword/number soup), which
guarantees every run exercises all generators rather than hoping
random draws cover them.  Note race_check.check_source already
swallows internal exceptions by design, so its direct mask call and
the subprocess path are what exercise unwrapped code there.

Run from <Nova>/:
    python3 -m unittest tests.test_tools_fuzz -v
    python3 -m unittest discover -s tests -p test_tools_fuzz.py -v
"""

from __future__ import annotations

import contextlib
import importlib.util
import os
import random
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]  # <Nova>/
TOOLS_DIR = ROOT / "tools"

SEED_BASE = 20261212
NUM_SEED_CASES = 336  # >= 300 seeded inputs, before edge cases
MAX_INPUT_BYTES = 4096
API_TIMEOUT_SECONDS = 5.0
SUBPROCESS_TIMEOUT_SECONDS = 10
SUBPROCESS_PER_TOOL = 16  # subset size per tool (plus invalid-byte edges)
ALLOWED_EXIT_CODES = frozenset({0, 1, 2})


def _load_tool(module_name: str, filename: str):
    path = TOOLS_DIR / filename
    spec = importlib.util.spec_from_file_location(module_name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod  # dataclasses look the module up by name
    spec.loader.exec_module(mod)
    return mod


migrate_lint = _load_tool("tools_fuzz_migrate_lint", "migrate_lint.py")
race_check = _load_tool("tools_fuzz_race_check", "race_check.py")
security_audit = _load_tool("tools_fuzz_security_audit", "security_audit.py")
nova_fmt = _load_tool("tools_fuzz_nova_fmt", "nova_fmt.py")


class _CaseTimeout(TimeoutError):
    pass


@contextlib.contextmanager
def _time_limit(seconds: float):
    """Bound one API call with SIGALRM where available (main thread)."""
    if (
        not hasattr(signal, "SIGALRM")
        or threading.current_thread() is not threading.main_thread()
    ):
        yield
        return

    def _handler(signum, frame):
        raise _CaseTimeout(f"exceeded {seconds}s")

    previous = signal.signal(signal.SIGALRM, _handler)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


class Case:
    """One fuzz input: API text plus the bytes written to disk."""

    __slots__ = ("label", "kind", "text", "data")

    def __init__(self, label, kind: str, text: str, data: bytes):
        self.label = label
        self.kind = kind
        self.text = text
        self.data = data

    def __repr__(self) -> str:  # pragma: no cover - failure messages
        return f"Case({self.label!r}, {self.kind}, {self.text[:120]!r})"


# ---------------------------------------------------------------------------
# Input generation (seeded)
# ---------------------------------------------------------------------------

_IDENTIFIERS = (
    "fn", "pub", "let", "mut", "const", "struct", "enum", "trait", "impl",
    "use", "type", "if", "else", "while", "for", "in", "match", "when",
    "return", "fail", "break", "continue", "defer", "where", "as", "scope",
    "spawn", "select", "shield", "comptime", "move", "inout", "self",
    "Self", "async", "await", "effects", "try", "catch", "throw", "null",
    "Mutex", "Shared", "Handle", "Chan", "Result", "Option", "Ok", "Err",
    "lock", "try_lock", "join", "send", "recv", "sleep", "now", "getenv",
    "random_bytes", "print", "println", "unsafe", "extern", "ffi",
    "raw_ptr", "x", "y", "foo", "bar", "acc", "m", "g", "h", "token",
    "true", "false", "i64", "u8", "str", "bool",
)

_NUMBERS = (
    "0", "1", "42", "255", "255u8", "1_000", "0xFF", "0xDEAD", "0b1010",
    "0o777", "1.5", "1e5", "2.5e-3", "1..10", "99999999999999999999999999",
    "0x", "1__2", ".5", "5.",
)

_OPERATORS = (
    "(", ")", "{", "}", "[", "]", "<", ">", ">>", "<<", ":", ";", ",", ".",
    "=", "+", "-", "*", "/", "%", "!", "&", "|", "?", "->", "=>", "..",
    "..=", "::", "==", "!=", "<=", ">=", "+=", "@", "#", "~", "^",
)

_LITERALS = (
    '"abc"', '"{await t}"', '"{{}}"', '"unterminated', "'a'", "'\\n'",
    "'ab'", "b\"bytes\"", '"esc\\"aped"', '"{x}"', "''", '""',
)

_COMMENTS = (
    "// hi\n", "/* block */", "/* unterminated", "//", "/**/",
    "/* nest /* inner */",
)

_FRAGMENTS = _IDENTIFIERS + _NUMBERS + _OPERATORS + _LITERALS + _COMMENTS

_SEPARATORS = (" ", " ", " ", "\n", "", ";", "  ", "\t", "\r\n", ";\n")

_TEMPLATES = (
    "fn main() -> Result[i64, str] !{alloc} {\n"
    "    let x = square(4);\n"
    "    if x > 0 {\n"
    "        return Ok(x);\n"
    "    }\n"
    "    Ok(x * x)\n"
    "}\n",
    "pub async fn fetch(t: Handle<i64>) -> i64 !{} {\n"
    "    await t\n"
    "}\n"
    "let bad = 255u8;\n"
    "let n = null;\n",
    "fn f() -> i64 !{sync, Suspend} {\n"
    "    scope {\n"
    "        let a = Mutex::new(rank: 10, 0)?;\n"
    "        let ga = lock(&a)?;\n"
    "        let h = spawn { now() };\n"
    "        h.join()\n"
    "    }\n"
    "}\n",
    "comptime fn g() -> i64 !{} {\n"
    "    let t = sleep(1);\n"
    "    env::get(\"X\")\n"
    "}\n"
    "use std.core;\n"
    "use ext.mod;\n",
)


def _join_tokens(rng: random.Random, tokens) -> str:
    parts = []
    for tok in tokens:
        parts.append(tok)
        parts.append(rng.choice(_SEPARATORS))
    return "".join(parts)


def _mutate(rng: random.Random, text: str, max_ops: int = 14) -> str:
    """Random insert/delete/duplicate/truncate mutations of ``text``."""
    chars = list(text)
    for _ in range(rng.randint(1, max_ops)):
        if not chars:
            chars = list(rng.choice(_FRAGMENTS))
            continue
        op = rng.random()
        pos = rng.randrange(len(chars) + 1)
        if op < 0.35:
            frag = rng.choice(_FRAGMENTS)
            chars[pos:pos] = list(frag)
        elif op < 0.55:
            end = min(len(chars), pos + rng.randint(1, 12))
            del chars[pos:end]
        elif op < 0.75 and pos < len(chars):
            end = min(len(chars), pos + rng.randint(1, 16))
            piece = chars[pos:end]
            at = rng.randrange(len(chars) + 1)
            chars[at:at] = piece
        elif op < 0.9 and pos < len(chars):
            chars[pos] = rng.choice("(){}[]<>\"'/*;,:.=\n\t ")
        else:
            chars = chars[:pos]  # truncate mid-token / mid-literal
    return "".join(chars)


def _structured(rng: random.Random, seed: int) -> str:
    header = rng.choice((
        "fn f() -> i64 !{} {\n",
        "pub comptime fn g(x: i64) -> i64 !{ClockRead} {\n",
        "fn h() -> Result<i64, str> !{alloc, sync} {\n",
        "pub fn k(m: Mutex<i64>, s: Shared<i64>) -> i64 !{} {\n",
    ))
    body_tokens = [f"s{seed}"] + [
        rng.choice(_FRAGMENTS) for _ in range(rng.randint(0, 40))
    ]
    return header + _join_tokens(rng, body_tokens) + "\n}\n"


def generate_case(seed: int) -> Case:
    """One seeded fuzz input, fully determined by ``seed``."""
    rng = random.Random(seed)
    kind = seed % 8
    if kind == 0:  # raw random bytes (may be invalid UTF-8 on disk)
        data = rng.randbytes(rng.randint(0, 512))
        return Case(seed, "raw_bytes", data.decode("latin-1"), data)
    if kind == 1:  # token soup
        tokens = [f"s{seed}"] + [
            rng.choice(_FRAGMENTS) for _ in range(rng.randint(0, 140))
        ]
        text = _join_tokens(rng, tokens)
        kind_name = "token_soup"
    elif kind == 2:  # mutated valid-ish template
        text = _mutate(rng, rng.choice(_TEMPLATES))
        kind_name = "mutated_template"
    elif kind == 3:  # delimiter / string / comment torture
        frags = (
            "(", ")", "{", "}", "[", "]", "{{", "}}", "((", "))", '""',
            '"', "'", "\\\"", "\\", "//", "/*", "*/", "/**/", "//\n",
            '"{', '}"', '"{{}}"', "b\"", ";\n", "{|", "|}", "fn f() {",
        )
        text = "".join(rng.choice(frags) for _ in range(rng.randint(0, 160)))
        kind_name = "delimiter_torture"
    elif kind == 4:  # control characters and unicode
        pool = (
            "\t", "\r", "\r\n", "\n", " ", "\x00", "\x01", "\x07", "\x08",
            "\x0b", "\x0c", "\x1b", "\x7f", "\ufeff", "é", "ü", "中", "😀",
            "é", " ", " ", "ß", "λ", "fn", "let", "x", ";", "{", "}",
        )
        text = "".join(rng.choice(pool) for _ in range(rng.randint(0, 200)))
        kind_name = "control_unicode"
    elif kind == 5:  # over-width / whitespace-heavy lines
        lines = []
        for _ in range(rng.randint(0, 8)):
            tok = rng.choice(_FRAGMENTS)
            lines.append(
                rng.choice(("", " ", "    ", "\t", "  "))
                + " ".join([tok] * rng.randint(1, 40))
                + rng.choice(("", " ", "\t", "   "))
            )
        text = "\n".join(lines)
        kind_name = "long_lines"
    elif kind == 6:  # structured snippet, mutated
        text = _mutate(rng, _structured(rng, seed), max_ops=10)
        kind_name = "structured_mutation"
    else:  # keyword / number soup, tightly joined
        words = _IDENTIFIERS + _NUMBERS + _OPERATORS
        text = "".join(
            rng.choice(words) + rng.choice(("", " ", "\n", ";"))
            for _ in range(rng.randint(0, 160))
        )
        kind_name = "keyword_number_soup"
    text = text[:MAX_INPUT_BYTES]
    return Case(seed, kind_name, text, text.encode("utf-8", "surrogatepass"))


def _edge_cases() -> list[Case]:
    edges = [
        ("", b""),
        ("\n", b"\n"),
        ("\x00", b"\x00"),
        ("﻿fn f() -> i64 !{} {\n    1\n}\n",
         "﻿fn f() -> i64 !{} {\n    1\n}\n".encode("utf-8")),
        ("fn f() {\r\n\tlet x = 1;  \r\n}\r\n",
         b"fn f() {\r\n\tlet x = 1;  \r\n}\r\n"),
        ('"unterminated', b'"unterminated'),
        ("/* unterminated", b"/* unterminated"),
        ("'" , b"'"),
        ("{{{{((((}}}}))))", b"{{{{((((}}}}))))"),
        ("a" * 2000 + ";", b"a" * 2000 + b";"),
        ("é😀中λ" * 40, "é😀中λ".encode("utf-8") * 40),
        # Invalid UTF-8 payloads: API text is the latin-1 round-trip,
        # disk/check_bytes see the raw bytes (exit 2 / E001 paths).
        (b"\xff\xfe fn f() {}".decode("latin-1"), b"\xff\xfe fn f() {}"),
        (b"\x80\x81\x82 let x = 1;".decode("latin-1"),
         b"\x80\x81\x82 let x = 1;"),
        (b"fn f() {\xc3}".decode("latin-1"), b"fn f() {\xc3}"),
        (b"\xed\xa0\x80".decode("latin-1"), b"\xed\xa0\x80"),
        (b"abc\xffdef\x00ghi".decode("latin-1"), b"abc\xffdef\x00ghi"),
    ]
    return [
        Case(f"edge-{i}", "edge", text, data)
        for i, (text, data) in enumerate(edges)
    ]


EDGE_CASES = _edge_cases()
SEEDED_CASES = [generate_case(SEED_BASE + i) for i in range(NUM_SEED_CASES)]
ALL_CASES = SEEDED_CASES + EDGE_CASES
INVALID_UTF8_EDGES = [c for c in EDGE_CASES if c.label in
                      ("edge-11", "edge-12", "edge-13", "edge-14", "edge-15")]


# ---------------------------------------------------------------------------
# Python-API bundles (each returns a JSON-able snapshot for comparison)
# ---------------------------------------------------------------------------

def _bundle_migrate_lint(text: str):
    return {
        "mask": migrate_lint.mask_comments_and_literals(text),
        "diagnostics": [d.to_dict() for d in migrate_lint.lint_source(text)],
    }


def _bundle_race_check(text: str):
    return {
        "mask": race_check.mask_comments_and_literals(text),
        "diagnostics": [d.to_dict() for d in race_check.check_source(text)],
    }


def _bundle_security_audit(text: str):
    return {
        "mask": security_audit.mask_comments_and_literals(text),
        "secrets": [
            d.to_dict() for d in security_audit.audit_secrets_text(text)
        ],
        "nova": [
            d.to_dict() for d in security_audit.audit_nova_source(text)
        ],
        "stdlib": [
            d.to_dict() for d in security_audit.audit_stdlib_source(text)
        ],
        "stdlib_md": [
            d.to_dict()
            for d in security_audit.audit_stdlib_markdown(text)
        ],
    }


def _bundle_nova_fmt(text: str, data: bytes):
    return {
        "report": nova_fmt.check_text(text).to_dict(),
        "bytes_report": nova_fmt.check_bytes(data).to_dict(),
        "formatted": nova_fmt.format_text(text),
    }


_API_BUNDLES = (
    ("migrate_lint", lambda c: _bundle_migrate_lint(c.text)),
    ("race_check", lambda c: _bundle_race_check(c.text)),
    ("security_audit", lambda c: _bundle_security_audit(c.text)),
    ("nova_fmt", lambda c: _bundle_nova_fmt(c.text, c.data)),
)


def _run_api_checked(test: unittest.TestCase, case: Case, tool: str, fn):
    """Run one API bundle twice; assert no crash/hang and determinism."""
    results = []
    for run_no in (1, 2):
        start = time.monotonic()
        try:
            with _time_limit(API_TIMEOUT_SECONDS):
                result = fn(case)
        except _CaseTimeout as exc:
            test.fail(
                f"{tool} API timed out after {API_TIMEOUT_SECONDS}s "
                f"(case={case.label!r} kind={case.kind} run={run_no}): {exc}\n"
                f"input={case.text[:500]!r} data={case.data[:200]!r}")
        except Exception as exc:  # noqa: BLE001 - fuzz: any escape is a bug
            test.fail(
                f"{tool} API raised {type(exc).__name__}: {exc} "
                f"(case={case.label!r} kind={case.kind} run={run_no})\n"
                f"input={case.text[:500]!r} data={case.data[:200]!r}")
        elapsed = time.monotonic() - start
        test.assertLess(
            elapsed, API_TIMEOUT_SECONDS,
            f"{tool} API too slow ({elapsed:.2f}s) case={case.label!r} "
            f"kind={case.kind} input={case.text[:300]!r}")
        results.append(result)
    test.assertEqual(
        results[0], results[1],
        f"{tool} API non-deterministic (case={case.label!r} "
        f"kind={case.kind})\ninput={case.text[:500]!r}\n"
        f"run1={results[0]!r:.1000}\nrun2={results[1]!r:.1000}")
    return results[0]


# ---------------------------------------------------------------------------
# Subprocess layer
# ---------------------------------------------------------------------------

_TOOL_SCRIPTS = {
    "migrate_lint": TOOLS_DIR / "migrate_lint.py",
    "race_check": TOOLS_DIR / "race_check.py",
    "security_audit": TOOLS_DIR / "security_audit.py",
    "nova_fmt": TOOLS_DIR / "nova_fmt.py",
}


def _subprocess_argv(tool: str, path: Path, variant: int) -> list[str]:
    script = str(_TOOL_SCRIPTS[tool])
    argv = [sys.executable, script]
    if tool == "nova_fmt":
        if variant % 3 == 1:
            argv += ["--json", str(path)]
        elif variant % 3 == 2:
            argv += ["--format", str(path)]
        else:
            argv.append(str(path))
    elif variant % 2 == 1:
        argv += ["--json", str(path)]
    else:
        argv.append(str(path))
    return argv


def _run_subprocess_checked(
    test: unittest.TestCase, case: Case, tool: str, path: Path, variant: int,
    env: dict,
) -> subprocess.CompletedProcess:
    argv = _subprocess_argv(tool, path, variant)
    try:
        return subprocess.run(
            argv,
            capture_output=True,
            cwd=str(ROOT),
            env=env,
            timeout=SUBPROCESS_TIMEOUT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        test.fail(
            f"{tool} subprocess timed out after "
            f"{SUBPROCESS_TIMEOUT_SECONDS}s (case={case.label!r} "
            f"kind={case.kind} argv={argv!r})\n"
            f"input={case.text[:500]!r} data={case.data[:200]!r}")
    except Exception as exc:  # noqa: BLE001
        test.fail(
            f"{tool} subprocess failed to run: {type(exc).__name__}: {exc} "
            f"(case={case.label!r} argv={argv!r})")


def _subprocess_subset() -> list[Case]:
    """Evenly spread seeded cases across kinds + invalid-UTF-8 edges."""
    step = max(1, len(SEEDED_CASES) // SUBPROCESS_PER_TOOL)
    picked = SEEDED_CASES[::step][:SUBPROCESS_PER_TOOL]
    return picked + INVALID_UTF8_EDGES


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

class TestToolsFuzzGenerator(unittest.TestCase):
    def test_generator_seeded_deterministic_varied_bounded(self):
        self.assertGreaterEqual(NUM_SEED_CASES, 300)
        self.assertGreaterEqual(len(ALL_CASES), 300)
        kinds = Counter()
        datas = []
        for index in range(NUM_SEED_CASES):
            seed = SEED_BASE + index
            with self.subTest(seed=seed):
                first = generate_case(seed)
                again = generate_case(seed)
                self.assertEqual(
                    (first.kind, first.text, first.data),
                    (again.kind, again.text, again.data),
                    f"generator not deterministic for seed={seed}")
                self.assertLessEqual(len(first.data), MAX_INPUT_BYTES + 64)
                self.assertLessEqual(len(first.text), MAX_INPUT_BYTES)
                kinds[first.kind] += 1
                datas.append(first.data)
        # Every generator kind is exercised by the seed residues.
        self.assertEqual(len(kinds), 8, dict(kinds))
        for kind_name, count in kinds.items():
            self.assertGreaterEqual(count, 30, f"{kind_name}={count}")
        # Inputs are genuinely varied, not 336 copies of one string.
        self.assertGreater(len(set(datas)), 300, len(set(datas)))


class TestToolsFuzzPythonApis(unittest.TestCase):
    def test_apis_no_crash_deterministic(self):
        self.assertGreaterEqual(len(ALL_CASES), 300)
        self.assertEqual(
            {name for name, _ in _API_BUNDLES},
            {"migrate_lint", "race_check", "security_audit", "nova_fmt"})
        kind_counts: Counter = Counter()
        tool_cases: Counter = Counter()
        api_calls = 0
        start_all = time.monotonic()
        for case in ALL_CASES:
            kind_counts[case.kind] += 1
            for tool, bundle in _API_BUNDLES:
                with self.subTest(case=case.label, kind=case.kind, tool=tool):
                    _run_api_checked(self, case, tool, bundle)
                    tool_cases[tool] += 1
                    api_calls += 2  # double run
        elapsed = time.monotonic() - start_all
        total_tool_cases = sum(tool_cases.values())
        print(
            f"[tools_fuzz API] inputs={len(ALL_CASES)} "
            f"(seeded={len(SEEDED_CASES)} edges={len(EDGE_CASES)}) "
            f"tool_cases={total_tool_cases} api_calls={api_calls} "
            f"kinds={dict(sorted(kind_counts.items()))} "
            f"per_tool={dict(sorted(tool_cases.items()))} "
            f"elapsed={elapsed:.1f}s")
        self.assertGreaterEqual(total_tool_cases, 300)
        for tool in _TOOL_SCRIPTS:
            self.assertEqual(tool_cases[tool], len(ALL_CASES), tool)


class TestToolsFuzzSubprocess(unittest.TestCase):
    def test_subprocess_subset_exit_codes_no_traceback_deterministic(self):
        subset = _subprocess_subset()
        self.assertGreaterEqual(len(subset), SUBPROCESS_PER_TOOL)
        self.assertTrue(INVALID_UTF8_EDGES)
        env = dict(os.environ)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        exit_counts: dict[str, Counter] = {t: Counter() for t in _TOOL_SCRIPTS}
        runs = 0
        start_all = time.monotonic()
        with tempfile.TemporaryDirectory(prefix="nova-tools-fuzz-") as td:
            tmp = Path(td)
            for index, case in enumerate(subset):
                path = tmp / f"case{index}.nova"
                path.write_bytes(case.data)
                for tool in _TOOL_SCRIPTS:
                    with self.subTest(case=case.label, kind=case.kind,
                                      tool=tool):
                        first = _run_subprocess_checked(
                            self, case, tool, path, index, env)
                        second = _run_subprocess_checked(
                            self, case, tool, path, index, env)
                        runs += 2
                        for run_no, res in ((1, first), (2, second)):
                            # Negative returncode = killed by a signal.
                            self.assertGreaterEqual(
                                res.returncode, 0,
                                f"{tool} host crash (signal "
                                f"{-res.returncode}) case={case.label!r} "
                                f"run={run_no}\nstdout={res.stdout[:400]!r} "
                                f"stderr={res.stderr[:400]!r}")
                            self.assertIn(
                                res.returncode, ALLOWED_EXIT_CODES,
                                f"{tool} unexpected exit code "
                                f"{res.returncode} case={case.label!r} "
                                f"run={run_no}\nstdout={res.stdout[:400]!r} "
                                f"stderr={res.stderr[:400]!r}")
                            self.assertNotIn(
                                b"Traceback", res.stdout + res.stderr,
                                f"{tool} python traceback case="
                                f"{case.label!r} run={run_no}\n"
                                f"stderr={res.stderr[:1000]!r}")
                        self.assertEqual(
                            (first.returncode, first.stdout, first.stderr),
                            (second.returncode, second.stdout, second.stderr),
                            f"{tool} subprocess non-deterministic "
                            f"case={case.label!r} kind={case.kind}\n"
                            f"input={case.text[:300]!r}")
                        exit_counts[tool][first.returncode] += 1
        elapsed = time.monotonic() - start_all
        tool_cases = len(subset) * len(_TOOL_SCRIPTS)
        print(
            f"[tools_fuzz subprocess] cases_per_tool={len(subset)} "
            f"tool_cases={tool_cases} runs={runs} "
            f"exits={ {t: dict(sorted(c.items())) for t, c in exit_counts.items()} } "
            f"elapsed={elapsed:.1f}s")
        self.assertGreaterEqual(tool_cases, 300 // len(_TOOL_SCRIPTS))
        self.assertEqual(
            sum(sum(c.values()) for c in exit_counts.values()), tool_cases)
        for tool, counts in exit_counts.items():
            self.assertEqual(sum(counts.values()), len(subset), tool)
            self.assertTrue(set(counts) <= ALLOWED_EXIT_CODES, (tool, counts))


if __name__ == "__main__":
    unittest.main()

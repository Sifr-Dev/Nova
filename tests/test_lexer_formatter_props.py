"""Executable property tests for the lexer/formatter theorems in
``proofs/LEXER-FORMATTER.md``.

Run:
    python3 -m pytest tests/test_lexer_formatter_props.py -v
    python3 -m unittest tests.test_lexer_formatter_props

Properties pinned here
----------------------
T1 (lexer losslessness, Rust ``src/lexer``):
    for every ``*.nova`` fixture in the repo (recursive, currently 137
    files), ``lex`` succeeds in *both* ``split_gt_gt`` configurations and
    ``reconstruct() == source`` byte-for-byte (``verify_lossless()``).
    The Rust lexer is driven through a throwaway harness crate built in
    a temp directory (path dependency on ``src/lexer``, zero registry
    dependencies, ``CARGO_NET_OFFLINE=true``); the pre-existing
    ``cargo test`` suite in ``src/lexer`` is also run verbatim.  The
    Python oracle lexer (``src/oracle/lexer.py``) is *not* used as the
    T1 witness: it drops whitespace/comments and empties string token
    text, so it cannot reconstruct source (pinned as a negative test).

T2 (formatter idempotence):
    for ``F`` in {``tools/nova_fmt.py:format_text``,
    ``tools/lsp_server.py:format_text``} and every file under
    ``examples/**/*.nova``, ``F(F(x)) == F(x)``.  On the examples both
    formatters are additionally the identity (fixed points).  T2 is
    also checked on all repo ``*.nova`` files, on deterministic
    mutations of the examples, and on synthetic edge inputs.  One
    documented boundary is pinned explicitly: both formatters strip
    exactly one leading BOM per pass (the LSP formatter delegates to
    ``nova_fmt.format_text``), so inputs with >= 2 leading BOMs
    (LEX002-invalid Nova, outside the T2 domain) are not idempotent
    after one pass and need one pass per BOM to converge.

If ``cargo`` is unavailable the Rust tests are skipped (reported as
skips, never silently passed); everything else is stdlib-only.
"""
from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LEXER_DIR = ROOT / "src" / "lexer"
NOVA_FMT_TOOL = ROOT / "tools" / "nova_fmt.py"
LSP_TOOL = ROOT / "tools" / "lsp_server.py"


def _all_nova_files() -> list[Path]:
    """Every .nova fixture in the repo (recursive, sorted, no target/)."""
    out = []
    for p in sorted(ROOT.rglob("*.nova")):
        rel_parts = p.relative_to(ROOT).parts
        if "target" in rel_parts or ".git" in rel_parts:
            continue
        out.append(p)
    return out


def _canonical_nova_files() -> list[Path]:
    """All .nova fixtures except the generated disguised corpus.

    The disguised variants under conformance/disguised/ are intentionally
    non-canonical -- ``ws`` collapses indentation (nova_fmt reformats
    it) and ``blank`` adds leading blank lines (the LSP formatter
    strips them) -- so formatter *identity* cannot hold for the corpus
    as a whole.  They remain in _all_nova_files() for the
    lexer-losslessness (T1) and formatter *idempotence* (T2)
    properties, which must hold on every input.  The ``blank``
    variants are nevertheless pinned separately below: nova_fmt
    preserves leading blank lines, so they are fixed points iff they
    end with exactly one LF (tools/disguise_gen.py ``blank``).
    """
    out = []
    for p in _all_nova_files():
        rel_parts = p.relative_to(ROOT).parts
        if rel_parts[:2] == ("conformance", "disguised"):
            continue
        out.append(p)
    return out


def _example_files() -> list[Path]:
    return sorted((ROOT / "examples").rglob("*.nova"))


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod  # dataclasses look the module up by name
    spec.loader.exec_module(mod)
    return mod


nova_fmt = _load_module("nova_fmt_props", NOVA_FMT_TOOL)
lsp = _load_module("lsp_server_props", LSP_TOOL)


# ---------------------------------------------------------------------------
# Rust harness (T1): throwaway crate with a path dependency on src/lexer.
# For each file argument it lexes in both split_gt_gt configurations and
# reports LOSSLESS/LOSSY/LEXERR/READERR plus one SUMMARY line.  Exit 0 iff
# nothing is lossy and nothing failed to read.
# ---------------------------------------------------------------------------

_HARNESS_CARGO_TOML = """\
[package]
name = "nova_lex_harness"
version = "0.1.0"
edition = "2021"

[dependencies]
nova-lexer = { path = %r }
"""

_HARNESS_MAIN_RS = r"""
use nova_lexer::*;
use std::process::ExitCode;

fn main() -> ExitCode {
    let mut ok = 0usize;
    let mut lexerr = 0usize;
    let mut lossy = 0usize;
    let mut readerr = 0usize;
    for arg in std::env::args().skip(1) {
        let bytes = match std::fs::read(&arg) {
            Ok(b) => b,
            Err(e) => {
                readerr += 1;
                println!("READERR {arg} {e}");
                continue;
            }
        };
        // Config 1 (default): split_gt_gt = true, via lex_bytes.
        match lex_bytes(&bytes) {
            Ok(f) => {
                if f.verify_lossless()
                    && f.reconstruct().as_bytes() == bytes.as_slice()
                {
                    ok += 1;
                } else {
                    lossy += 1;
                    println!("LOSSY {arg} split_gt_gt=true");
                }
            }
            Err(e) => {
                lexerr += 1;
                println!("LEXERR {arg} split_gt_gt=true {e}");
            }
        }
        // Config 2: split_gt_gt = false, via lex_with_config on &str.
        match std::str::from_utf8(&bytes) {
            Ok(src) => match lex_with_config(src, LexerConfig { split_gt_gt: false }) {
                Ok(f) => {
                    if f.verify_lossless() && f.reconstruct() == src {
                        ok += 1;
                    } else {
                        lossy += 1;
                        println!("LOSSY {arg} split_gt_gt=false");
                    }
                }
                Err(e) => {
                    lexerr += 1;
                    println!("LEXERR {arg} split_gt_gt=false {e}");
                }
            },
            Err(e) => {
                lexerr += 1;
                println!("LEXERR {arg} split_gt_gt=false invalid-utf8 {e}");
            }
        }
    }
    println!("SUMMARY ok={ok} lexerr={lexerr} lossy={lossy} readerr={readerr}");
    if lossy > 0 || readerr > 0 {
        ExitCode::from(2)
    } else {
        ExitCode::SUCCESS
    }
}
"""


def _cargo_env() -> dict:
    env = dict(os.environ)
    env["CARGO_NET_OFFLINE"] = "true"  # zero-dep path crate; never network
    env["CARGO_TERM_COLOR"] = "never"
    return env


def _run(cmd, *, cwd=None, timeout=600):
    return subprocess.run(
        cmd, cwd=cwd, env=_cargo_env(), capture_output=True,
        text=True, timeout=timeout)


def _parse_summary(output: str) -> dict:
    """Parse the harness SUMMARY line into {ok, lexerr, lossy, readerr}."""
    for line in output.splitlines():
        if line.startswith("SUMMARY "):
            fields = {}
            for tok in line.split()[1:]:
                k, _, v = tok.partition("=")
                fields[k] = int(v)
            return fields
    raise AssertionError(f"harness produced no SUMMARY line:\n{output}")


class RustHarness:
    """Builds the throwaway harness crate once per test class run."""

    def __init__(self):
        self.tmpdir: Path | None = None
        self.binary: Path | None = None
        self.build_output = ""

    def build(self):
        self.tmpdir = Path(tempfile.mkdtemp(prefix="nova_lex_harness_"))
        src = self.tmpdir / "src"
        src.mkdir()
        (self.tmpdir / "Cargo.toml").write_text(
            _HARNESS_CARGO_TOML % str(LEXER_DIR), encoding="utf-8")
        (src / "main.rs").write_text(_HARNESS_MAIN_RS, encoding="utf-8")
        r = _run(["cargo", "build", "--quiet",
                  "--manifest-path", str(self.tmpdir / "Cargo.toml")],
                 timeout=600)
        self.build_output = r.stdout + r.stderr
        if r.returncode != 0:
            raise AssertionError(
                f"harness cargo build failed ({r.returncode}):\n"
                f"{self.build_output}")
        self.binary = self.tmpdir / "target" / "debug" / "nova_lex_harness"
        assert self.binary.is_file(), self.build_output

    def run_on(self, files) -> tuple[subprocess.CompletedProcess, dict]:
        r = _run([str(self.binary), *[str(f) for f in files]], timeout=300)
        summary = _parse_summary(r.stdout + r.stderr)
        return r, summary

    def cleanup(self):
        if self.tmpdir is not None:
            shutil.rmtree(self.tmpdir, ignore_errors=True)
            self.tmpdir = None


def _require_cargo(test: unittest.TestCase) -> bool:
    if shutil.which("cargo") is None:
        test.skipTest("cargo not available: Rust lexer leg (T1) cannot run")
        return False
    return True


# Synthetic lexer inputs: (name, bytes, expect_lossless_ok).
# Valid inputs must round-trip in both configurations; invalid inputs
# must be reported LEXERR (never LOSSY), exhibiting T1's conditional
# domain (lex failure => no LexedFile => reconstruct undefined).
SYNTHETIC_LEX_CASES: list[tuple[str, bytes, bool]] = [
    ("empty", b"", True),
    ("whitespace_only", b"  \n\t\r\n ", True),
    ("line_comment_only", b"// nothing else", True),
    ("block_comment_only", b"/* a /* b */", True),  # first */ closes
    ("single_bom", b"\xef\xbb\xbffn f() {}\n", True),
    ("crlf_tabs", "fn f() {\r\n\tlet x = 1;\r\n}\r\n".encode(), True),
    ("generics_gt_gt", b"fn f(x: Vec<Vec<i64>>) -> i64 { 0 }\n", True),
    ("numbers", b"let a = 0xDEAD_BEEF + 1_000 + 0o17 + 0b101 + 2.5e+10;\n", True),
    ("strings_chars_bytes",
     b"let s = \"a\\n\\x41\\u{42}\";\nlet c = '\\u{1F600}';\n"
     b"let b = b\"hi\\xFF\";\n", True),
    ("interpolation",
     '"hello {name}, {{ok}} {f("}}")} end"\n'.encode(), True),
    ("unicode_ident", "let café = \"héllo\";\n".encode("utf-8"), True),
    ("trailing_trivia", b"let x = 1;   \n// tail comment no newline", True),
    ("double_bom_invalid", b"\xef\xbb\xbf\xef\xbb\xbffn f() {}\n", False),
    ("unterminated_string_invalid", b'let s = "abc\n', False),
    ("unterminated_block_comment_invalid", b"let x = 1; /* tail", False),
    ("illegal_char_invalid", b"let x = #;\n", False),
    ("invalid_utf8", b"let x = \xff;\n", False),
    ("suffix_literal_invalid", b"let x = 255u8;\n", False),
]


class TestRustLexerLosslessness(unittest.TestCase):
    """T1: reconstruct == source over all .nova fixtures (Rust lexer)."""

    @classmethod
    def setUpClass(cls):
        cls.harness = RustHarness()
        cls.addClassCleanup(cls.harness.cleanup)
        if shutil.which("cargo") is not None:
            cls.harness.build()
        cls._corpus_result = None  # (files, proc, summary), cached

    def _corpus(self):
        if self.__class__._corpus_result is None:
            files = _all_nova_files()
            proc, summary = self.harness.run_on(files)
            self.__class__._corpus_result = (files, proc, summary)
        return self.__class__._corpus_result

    def test_existing_cargo_test_suite_passes(self):
        """The pre-existing src/lexer suite (incl. its corpus sweep)."""
        _require_cargo(self)
        r = _run(["cargo", "test", "--quiet"], cwd=str(LEXER_DIR),
                 timeout=600)
        out = r.stdout + r.stderr
        self.assertEqual(r.returncode, 0, out)
        self.assertIn("test result: ok", out)

    def test_lossless_all_fixtures_both_configs(self):
        _require_cargo(self)
        files, proc, s = self._corpus()
        self.assertGreaterEqual(
            len(files), 137,
            f"fixture discovery shrank unexpectedly: {len(files)} files")
        # Every fixture lexes successfully (premise of T1) ...
        lexerr_lines = [ln for ln in proc.stdout.splitlines()
                        if ln.startswith("LEXERR")]
        self.assertEqual(s["lexerr"], 0,
                         "lex failures:\n" + "\n".join(lexerr_lines))
        self.assertEqual(s["readerr"], 0, proc.stdout)
        # ... and reconstruct == source in both configurations.
        self.assertEqual(s["lossy"], 0,
                         "LOSSY fixtures:\n" + "\n".join(
                             ln for ln in proc.stdout.splitlines()
                             if ln.startswith("LOSSY")))
        self.assertEqual(s["ok"], 2 * len(files),
                         f"expected 2 lossless checks per fixture: {s}")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_synthetic_edges_lossless_or_lexerr_never_lossy(self):
        _require_cargo(self)
        with tempfile.TemporaryDirectory() as d:
            paths = []
            for name, data, _ok in SYNTHETIC_LEX_CASES:
                p = Path(d) / f"{name}.nova"
                p.write_bytes(data)
                paths.append(p)
            proc, s = self.harness.run_on(paths)
            out = proc.stdout
            self.assertEqual(s["lossy"], 0, out)  # never lossy, ever
            self.assertEqual(s["readerr"], 0, out)
            n_valid = sum(1 for _, _, ok in SYNTHETIC_LEX_CASES if ok)
            n_invalid = len(SYNTHETIC_LEX_CASES) - n_valid
            self.assertEqual(s["ok"], 2 * n_valid, out)
            self.assertEqual(s["lexerr"], 2 * n_invalid, out)
            for name, _data, ok in SYNTHETIC_LEX_CASES:
                tagged = [ln for ln in out.splitlines()
                          if f"{name}.nova" in ln and "SUMMARY" not in ln]
                if ok:
                    self.assertEqual(tagged, [], name)
                else:
                    self.assertTrue(tagged, f"{name}: expected LEXERR")
                    self.assertTrue(
                        all(ln.startswith("LEXERR") for ln in tagged),
                        f"{name}: {tagged}")

    def test_formatted_mutants_still_lex_losslessly(self):
        """Cross-check T1∘T2: formatter output of a messy input lexes."""
        _require_cargo(self)
        messy = ("fn f(x: i64) -> i64 {\r\n        let y = x + 1  \r\n"
                 "    return y;\r\n};\r\n")
        with tempfile.TemporaryDirectory() as d:
            paths = []
            for label, mod in (("nova_fmt", nova_fmt), ("lsp", lsp)):
                p = Path(d) / f"formatted_{label}.nova"
                p.write_text(mod.format_text(messy), encoding="utf-8")
                paths.append(p)
            proc, s = self.harness.run_on(paths)
            self.assertEqual((s["lossy"], s["lexerr"], s["readerr"]),
                             (0, 0, 0), proc.stdout)
            self.assertEqual(s["ok"], 2 * len(paths), proc.stdout)


class TestOracleLexerIsNotLossless(unittest.TestCase):
    """Negative witness: why T1 uses the Rust lexer, not the oracle."""

    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(ROOT / "src"))
        from oracle.lexer import tokenize as _oracle_tokenize
        cls.tokenize = staticmethod(_oracle_tokenize)

    def test_oracle_drops_trivia_and_string_text(self):
        src = (ROOT / "examples" / "first10"
               / "01-result-propagation.nova").read_text(encoding="utf-8")
        toks = self.tokenize(src)  # succeeds on this file
        recon = "".join(t.text for t in toks if t.kind != "EOF")
        # Oracle emits no whitespace/comment tokens and sets STRING
        # token text to "", so token-text concat cannot equal source.
        self.assertNotEqual(recon, src)
        self.assertLess(len(recon), len(src))

    def test_oracle_tokenises_but_is_lossy_on_former_closure_pipe_fixtures(self):
        # Stale-premise pin (both original rejection reasons are gone):
        # `|` is in the oracle lexer's `_SINGLE` operator set and char
        # literals lex as one-scalar STRING tokens (token text "")
        # in `src/oracle/lexer.py`, so `tokenize` now *accepts* both
        # fixtures that this test formerly expected it to reject.
        # They remain lossiness witnesses, not rejection witnesses:
        # the oracle drops all whitespace/comments and empties
        # STRING/char token text, so token-text concatenation
        # cannot reproduce the source (cf. previous test).
        src = (ROOT / "examples" / "timers-periodic.nova").read_text(
            encoding="utf-8")
        toks = self.tokenize(src)  # closure pipes tokenise, no raise
        self.assertIn("|", [t.kind for t in toks])
        self.assertNotEqual(
            "".join(t.text for t in toks if t.kind != "EOF"), src)
        # The other originally-paired fixture (char literal +
        # interpolation) also tokenises now; its char literal is a
        # decoded STRING value with empty token text.
        src = (ROOT / "conformance" / "legal"
               / "text_interpolation_display.nova").read_text(
                   encoding="utf-8")
        toks = self.tokenize(src)
        self.assertIn("é", [t.value for t in toks if t.kind == "STRING"])
        self.assertNotEqual(
            "".join(t.text for t in toks if t.kind != "EOF"), src)


# ---------------------------------------------------------------------------
# T2: formatter idempotence
# ---------------------------------------------------------------------------

def _mutations(text: str) -> dict[str, str]:
    """Deterministic shape-only mutations of a valid source text."""
    return {
        "crlf": text.replace("\n", "\r\n"),
        "cr_only": text.replace("\n", "\r"),
        "single_bom": "\ufeff" + text,
        "overindent": "\n".join(
            ("        " + ln if ln.strip() else ln)
            for ln in text.split("\n")),
        "tab_indent": "\n".join(
            ("\t" + ln if ln.strip() else ln) for ln in text.split("\n")),
        "trailing_ws": "\n".join(
            (ln + "   " if ln.strip() else ln) for ln in text.split("\n")),
        "no_final_nl": text.rstrip("\n"),
        "extra_final_blanks": text + "\n\n\n",
        "double_blank_lines": "\n\n".join(text.split("\n")),
    }


SYNTHETIC_FMT_CASES: dict[str, str] = {
    "empty": "",
    "blank_only": "\n\n\n",
    "crlf_only": "\r\n\r\n",
    "single_bom": "\ufefffn f() {}\n",
    "messy_semicolons": (
        "fn f() {\r\n        let x = 1  \r\n    return x;\r\n};\r\n"),
    "missing_semis": "fn f() {\n    let x = 1\n    print(x)\n}\n",
    "strings_with_delims": (
        "fn f() {\n    let s = \"a;b{c}//x\";\n    let c = '{';\n"
        "    return 1;\n}\n"),
    "tab_in_string": "fn f() {\n    let s = \"a\tb\";\n    return 1;\n}\n",
    "block_comment": (
        "fn f() {\n    /* comment ; { } */\n    return 1;\n}\n"),
    "unclosed_block_comment_text": "/* x",
    "unclosed_brace_text": "fn f() {\n",
    "long_unwrappable_atom": (
        "fn f() {\n    let x = " + "1" * 120 + ";\n    return x;\n}\n"),
    "long_wrappable_call": (
        "fn f() {\n    let v = g("
        + ", ".join("a" * 20 for _ in range(5)) + ");\n}\n"),
    "long_comment": "// " + "x" * 150 + "\nfn f() {}\n",
    "tail_expr": "fn f(x: i64) -> i64 {\n    x * x\n}\n",
    "match_arms": (
        "fn f(s: Shape) -> i64 {\n    match s {\n"
        "        .Circle(r) => r * r,\n        _ => 0,\n    }\n}\n"),
}


class TestFormatterIdempotence(unittest.TestCase):
    """T2: F(F(x)) == F(x) for both format_text implementations."""

    def _assert_idempotent(self, mod_label, mod, text, where):
        once = mod.format_text(text)
        twice = mod.format_text(once)
        self.assertEqual(twice, once,
                         f"{mod_label} not idempotent on {where}:\n"
                         f"--- input ---\n{text!r}\n"
                         f"--- F(x) ---\n{once!r}\n"
                         f"--- F(F(x)) ---\n{twice!r}")
        return once

    def test_examples_present(self):
        files = _example_files()
        self.assertEqual(len(files), 13,
                         f"expected 13 example files, found {len(files)}")

    def test_nova_fmt_idempotent_on_examples(self):
        for p in _example_files():
            self._assert_idempotent(
                "nova_fmt", nova_fmt,
                p.read_text(encoding="utf-8"), str(p))

    def test_lsp_idempotent_on_examples(self):
        for p in _example_files():
            self._assert_idempotent(
                "lsp", lsp, p.read_text(encoding="utf-8"), str(p))

    def test_examples_are_fixed_points_of_both_formatters(self):
        # Stronger than T2 on this corpus (observed): F(x) == x.
        for p in _example_files():
            text = p.read_text(encoding="utf-8")
            self.assertEqual(nova_fmt.format_text(text), text,
                             f"nova_fmt changes {p}")
            self.assertEqual(lsp.format_text(text), text,
                             f"lsp changes {p}")

    def test_both_idempotent_on_all_repo_fixtures(self):
        files = _all_nova_files()
        self.assertGreaterEqual(len(files), 137)
        for p in files:
            text = p.read_text(encoding="utf-8")
            self._assert_idempotent("nova_fmt", nova_fmt, text, str(p))
            self._assert_idempotent("lsp", lsp, text, str(p))

    def test_nova_fmt_is_identity_on_all_repo_fixtures(self):
        # Observed stronger property for nova_fmt (not claimed for lsp,
        # which reformats 19 non-example fixtures on the first pass).
        # Domain: canonical fixtures.  The generated disguised corpus
        # (conformance/disguised/) is intentionally non-canonical
        # (its ``ws`` variants fail identity by construction), so it
        # is excluded here; T2 idempotence above still covers those
        # files, and the ``blank`` variants are pinned below.
        files = _canonical_nova_files()
        self.assertGreaterEqual(len(files), 137)
        # Collect every offender before failing: a per-file assertEqual
        # stopped at the first mismatch with an unreadable whole-file
        # diff (e.g. the 101-column array literal in src/s1/buffer.nova),
        # hiding any remaining non-canonical files.  Fix by running
        # ``python3 tools/nova_fmt.py --write <file>...`` on the listed
        # files (formatting only; identity must then hold for all).
        bad = [str(p.relative_to(ROOT)) for p in files
               if nova_fmt.format_text(
                   p.read_text(encoding="utf-8"))
               != p.read_text(encoding="utf-8")]
        self.assertEqual(
            bad, [],
            f"nova_fmt is not the identity on {len(bad)}/{len(files)} "
            f"canonical fixtures (run tools/nova_fmt.py --write on "
            f"them): {bad}")

    def test_blank_disguised_are_nova_fmt_fixed_points(self):
        # Regression pin for the reported failure on
        # ALLOC-legal-01-scope-arena--blank.nova: the blank disguise
        # adds leading blank lines (preserved by nova_fmt) but must
        # end with exactly one LF, otherwise nova_fmt strips the
        # trailing blank line and identity fails.  Only nova_fmt is
        # pinned here; the LSP formatter strips leading blank lines.
        files = sorted(
            (ROOT / "conformance" / "disguised").rglob("*--blank.nova"))
        self.assertTrue(files, "no blank disguised fixtures found")
        self.assertIn(
            ROOT / "conformance/disguised/legal"
            / "ALLOC-legal-01-scope-arena--blank.nova", files)
        for p in files:
            text = p.read_text(encoding="utf-8")
            self.assertTrue(text.endswith("\n"), str(p))
            self.assertFalse(text.endswith("\n\n"), str(p))
            self.assertEqual(nova_fmt.format_text(text), text, str(p))

    def test_idempotent_on_mutations_of_examples(self):
        for p in _example_files():
            text = p.read_text(encoding="utf-8")
            for label, mutant in _mutations(text).items():
                self._assert_idempotent(
                    "nova_fmt", nova_fmt, mutant, f"{p} [{label}]")
                self._assert_idempotent(
                    "lsp", lsp, mutant, f"{p} [{label}]")

    def test_idempotent_on_synthetic_edges(self):
        for label, text in SYNTHETIC_FMT_CASES.items():
            self._assert_idempotent("nova_fmt", nova_fmt, text, label)
            self._assert_idempotent("lsp", lsp, text, label)

    def test_double_bom_boundary_is_outside_t2_domain(self):
        """Documented counterexample, outside the lex-valid domain.

        Both formatters strip at most one leading BOM per pass
        (``tools/nova_fmt.py`` ``format_text``: ``text[1:]`` if it
        starts with a BOM; ``tools/lsp_server.py`` ``format_text``
        delegates to ``nova_fmt.format_text``, so it inherits this
        exactly).  A doubly-BOM'd input therefore converges only
        after two passes and ``F(F(x)) != F(x)`` for both ``F``.
        Such input is LEX002-invalid for the Rust lexer (a BOM is
        trivia only at offset 0; see ``test_synthetic_edges_...``),
        hence excluded from T2's domain: lex-valid sources with
        <= 1 leading BOM.  The true boundary is pinned here: a
        single BOM is stripped in one pass and is idempotent
        thereafter, while >= 2 BOMs need one pass per BOM (triple
        BOM included) before reaching the same clean fixed point.
        """
        clean = "fn f() {}\n"
        for label, mod in (("nova_fmt", nova_fmt), ("lsp", lsp)):
            # Inside the domain: <= 1 BOM -> idempotent, BOM gone.
            single = "\ufeff" + clean
            self.assertEqual(mod.format_text(single), clean, label)
            self._assert_idempotent(label, mod, single, "single_bom")
            # Outside the domain: 2 BOMs -> not idempotent in one
            # pass, converges after the second pass to a fixed point.
            text = "\ufeff\ufeff" + clean
            once = mod.format_text(text)
            self.assertEqual(once, single, label)
            self.assertNotEqual(mod.format_text(once), once, label)
            self.assertEqual(mod.format_text(once), clean, label)
            self.assertEqual(
                mod.format_text(mod.format_text(once)), clean, label)
            # One pass per BOM: a triple BOM needs three passes.
            triple = "\ufeff" + text
            self.assertEqual(mod.format_text(triple), text, label)
            self.assertEqual(
                mod.format_text(mod.format_text(triple)), single, label)
            self.assertEqual(
                mod.format_text(mod.format_text(
                    mod.format_text(triple))), clean, label)


if __name__ == "__main__":
    unittest.main()

"""Tests for tools/codemod.py: golden migration pairs, ambiguity policy,
idempotence, robustness, and the diff/check/write CLI.

Golden pairs are taken from the migration guide spellings
(GRAMMAR §9 / migrate_lint rules): lifetime deletion, legacy
``effects{...}`` -> ``!{...}``, ``async fn`` -> ``fn`` + ``Suspend``
note, ``await t``/``t.await`` -> ``t.join()``, ``spawn call`` ->
``spawn { call }``, ``pub(crate)`` -> ``pub`` (warning), and suffix
literal stripping (ascription warning).  Ambiguous constructs must be
left unchanged and reported, never silently rewritten.

Run from <Nova>/:
    python3 -m unittest tests.test_codemod -v
    python3 tools/codemod.py --self-test
"""
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_TOOL = ROOT / "tools" / "codemod.py"
_spec = importlib.util.spec_from_file_location("nova_codemod", _TOOL)
codemod = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = codemod
_spec.loader.exec_module(codemod)

transform_source = codemod.transform_source


# ---------------------------------------------------------------------------
# Golden pairs: (name, source, expected, {(rule, severity), ...} required)
# ---------------------------------------------------------------------------

GOLDEN = [
    (
        "lifetime-ref",
        "fn f(x: &'a str) -> &'a str !{} {\n    x\n}\n",
        "fn f(x: &str) -> &str !{} {\n    x\n}\n",
        {("lifetime-ref", "info")},
    ),
    (
        "lifetime-ref-mut",
        "fn f(x: &'a mut i64) -> i64 !{} {\n    *x\n}\n",
        "fn f(x: &mut i64) -> i64 !{} {\n    *x\n}\n",
        {("lifetime-ref", "info")},
    ),
    (
        "lifetime-generic-param",
        "fn f<'a, T>(x: &'a T) -> &'a T !{} {\n    x\n}\n",
        "fn f<T>(x: &T) -> &T !{} {\n    x\n}\n",
        {("lifetime-generic", "info"), ("lifetime-ref", "info")},
    ),
    (
        "lifetime-generic-sole",
        "struct S<'a> {\n    s: &'a str,\n}\n",
        "struct S {\n    s: &str,\n}\n",
        {("lifetime-generic", "info")},
    ),
    (
        "lifetime-generic-bound",
        "fn f<T: 'a>(x: &'a T) -> &'a T !{} {\n    x\n}\n",
        "fn f<T>(x: &T) -> &T !{} {\n    x\n}\n",
        {("lifetime-generic", "info")},
    ),
    (
        "lifetime-where-drop-clause",
        "fn f<T>(x: &'a T) -> T !{} where T: 'a {\n    x\n}\n",
        "fn f<T>(x: &T) -> T !{} {\n    x\n}\n",
        {("lifetime-where", "info")},
    ),
    (
        "lifetime-where-partial",
        "fn f<T>(x: &'a T) -> T !{} where T: 'a + Clone {\n    x\n}\n",
        "fn f<T>(x: &T) -> T !{} where T: Clone {\n    x\n}\n",
        {("lifetime-where", "info")},
    ),
    (
        "effects-braces",
        "fn f() -> i64 effects{Suspend, sync} {\n    1\n}\n",
        "fn f() -> i64 !{Suspend, sync} {\n    1\n}\n",
        {("effects", "info")},
    ),
    (
        "effects-brackets",
        "fn f() -> i64 effects[alloc] {\n    1\n}\n",
        "fn f() -> i64 !{alloc} {\n    1\n}\n",
        {("effects", "info")},
    ),
    (
        "effects-empty",
        "fn f() -> i64 effects{} {\n    1\n}\n",
        "fn f() -> i64 !{} {\n    1\n}\n",
        {("effects", "info")},
    ),
    (
        "effects-coarse-atom-warns",
        "fn f() -> i64 effects{io} {\n    1\n}\n",
        "fn f() -> i64 !{io} {\n    1\n}\n",
        {("effects", "info"), ("coarse-effect-atom", "warning")},
    ),
    (
        "async-existing-empty-set",
        "pub async fn fetch(x: i64) -> i64 !{} {\n    x\n}\n",
        "pub fn fetch(x: i64) -> i64 !{Suspend} {\n    x\n}\n",
        {("async-fn", "info"), ("suspend-effect", "note")},
    ),
    (
        "async-existing-atoms",
        "async fn f() -> i64 !{sync} {\n    1\n}\n",
        "fn f() -> i64 !{sync, Suspend} {\n    1\n}\n",
        {("async-fn", "info"), ("suspend-effect", "note")},
    ),
    (
        "async-no-effect-set",
        "async fn f() -> i64 {\n    1\n}\n",
        "fn f() -> i64 !{Suspend} {\n    1\n}\n",
        {("async-fn", "info"), ("suspend-effect", "note")},
    ),
    (
        "async-no-effect-set-where",
        "async fn f<T>(x: T) -> T where T: Clone {\n    x\n}\n",
        "fn f<T>(x: T) -> T !{Suspend} where T: Clone {\n    x\n}\n",
        {("async-fn", "info"), ("suspend-effect", "note")},
    ),
    (
        "async-trait-semi",
        "trait T {\n    async fn f() -> i64;\n}\n",
        "trait T {\n    fn f() -> i64 !{Suspend};\n}\n",
        {("suspend-effect", "note")},
    ),
    (
        "async-legacy-effects",
        "async fn f() -> i64 effects{sync} {\n    1\n}\n",
        "fn f() -> i64 !{sync, Suspend} {\n    1\n}\n",
        {("effects", "info"), ("suspend-effect", "note")},
    ),
    (
        "async-suspend-already-declared",
        "async fn f() -> i64 !{Suspend, sync} {\n    1\n}\n",
        "fn f() -> i64 !{Suspend, sync} {\n    1\n}\n",
        {("async-fn", "info"), ("suspend-effect", "info")},
    ),
    (
        "await-prefix",
        "fn f(t: Handle<i64>) -> i64 !{} {\n    await t\n}\n",
        "fn f(t: Handle<i64>) -> i64 !{} {\n    t.join()\n}\n",
        {("await-prefix", "info")},
    ),
    (
        "await-postfix",
        "fn f(t: Handle<i64>) -> i64 !{} {\n    t.await\n}\n",
        "fn f(t: Handle<i64>) -> i64 !{} {\n    t.join()\n}\n",
        {("await-postfix", "info")},
    ),
    (
        "await-chain-call",
        "fn f() -> i64 !{} {\n    await handles[0].get()\n}\n",
        "fn f() -> i64 !{} {\n    handles[0].get().join()\n}\n",
        {("await-prefix", "info")},
    ),
    (
        "await-trailing-question",
        "fn f(t: Handle<i64>) -> Result<i64, str> !{} {\n    await t?\n}\n",
        "fn f(t: Handle<i64>) -> Result<i64, str> !{} {\n    t.join()?\n}\n",
        {("await-prefix", "info")},
    ),
    (
        "spawn-paren-call",
        "fn f() -> i64 !{} {\n    scope {\n"
        "        let h = spawn(work(4));\n        h.join()\n    }\n}\n",
        "fn f() -> i64 !{} {\n    scope {\n"
        "        let h = spawn { work(4) };\n        h.join()\n    }\n}\n",
        {("spawn-call", "info")},
    ),
    (
        "spawn-bare-call",
        "fn f() -> i64 !{} {\n    scope {\n"
        "        let h = spawn work(4);\n        h.join()\n    }\n}\n",
        "fn f() -> i64 !{} {\n    scope {\n"
        "        let h = spawn { work(4) };\n        h.join()\n    }\n}\n",
        {("spawn-call", "info")},
    ),
    (
        "pub-crate-warns",
        "pub(crate) fn f() -> i64 !{} {\n    1\n}\n",
        "pub fn f() -> i64 !{} {\n    1\n}\n",
        {("pub-crate", "warning")},
    ),
    (
        "suffix-literals-warn",
        "let a: u8 = 255u8;\nlet b = 1.5f32;\nlet c = 0xFFu16;\n",
        "let a: u8 = 255;\nlet b = 1.5;\nlet c = 0xFF;\n",
        {("literal-suffix", "warning")},
    ),
    (
        "combined-migration-guide",
        "pub(crate) async fn fetch_pair(ch: &'a Chan<i64>) "
        "-> Result<i64, str> effects{sync} {\n"
        "    scope {\n"
        "        let h = spawn recv(ch);\n"
        "        let total = await h;\n"
        "        Ok(total)\n"
        "    }\n}\n",
        "pub fn fetch_pair(ch: &Chan<i64>) "
        "-> Result<i64, str> !{sync, Suspend} {\n"
        "    scope {\n"
        "        let h = spawn { recv(ch) };\n"
        "        let total = h.join();\n"
        "        Ok(total)\n"
        "    }\n}\n",
        {
            ("pub-crate", "warning"), ("async-fn", "info"),
            ("lifetime-ref", "info"), ("effects", "info"),
            ("suspend-effect", "note"), ("spawn-call", "info"),
            ("await-prefix", "info"),
        },
    ),
]

# Ambiguous: (name, source, expected_text). The construct must survive
# unchanged (other, unambiguous edits in the same file may still apply)
# and at least one `ambiguous` note must explain why.
AMBIGUOUS = [
    (
        "await-unary-operand",
        "fn f(t: i64) -> i64 !{} {\n    await -t\n}\n",
        "fn f(t: i64) -> i64 !{} {\n    await -t\n}\n",
    ),
    (
        "await-macro-operand",
        "fn f() -> i64 !{} {\n    await foo!{x}\n}\n",
        "fn f() -> i64 !{} {\n    await foo!{x}\n}\n",
    ),
    (
        "await-double-await",
        "fn f(t: Handle<i64>) -> i64 !{} {\n    await t.await\n}\n",
        # postfix `.await` is rewritten; the outer prefix await is then
        # ambiguous (already `.join()`ed) and must be reported, not
        # turned into a double join.
        "fn f(t: Handle<i64>) -> i64 !{} {\n    await t.join()\n}\n",
    ),
    (
        "spawn-operator-after-call",
        "fn f() -> i64 !{} {\n    scope {\n"
        "        let h = spawn work(4) + 1;\n        h.join()\n    }\n}\n",
        "fn f() -> i64 !{} {\n    scope {\n"
        "        let h = spawn work(4) + 1;\n        h.join()\n    }\n}\n",
    ),
    (
        "spawn-bare-value",
        "fn f(x: i64) -> i64 !{} {\n    let h = spawn x;\n    x\n}\n",
        "fn f(x: i64) -> i64 !{} {\n    let h = spawn x;\n    x\n}\n",
    ),
    (
        "spawn-empty-parens",
        "let h = spawn();\n",
        "let h = spawn();\n",
    ),
    (
        "async-block",
        "fn f() -> i64 !{} {\n    async { 1 }\n}\n",
        "fn f() -> i64 !{} {\n    async { 1 }\n}\n",
    ),
    (
        "async-closure",
        "let f = async |x| x;\n",
        "let f = async |x| x;\n",
    ),
    (
        "async-unsafe-fn",
        "async unsafe fn f() -> i64 !{} {\n    1\n}\n",
        "async unsafe fn f() -> i64 !{} {\n    1\n}\n",
    ),
    (
        "pub-super-tier",
        "pub(super) fn f() -> i64 !{} {\n    1\n}\n",
        "pub(super) fn f() -> i64 !{} {\n    1\n}\n",
    ),
    (
        "nested-generic-lifetime",
        "type X = Foo<Bar<'a>>;\n",
        "type X = Foo<Bar<'a>>;\n",
    ),
    (
        "effects-outside-signature",
        "fn f(effects: bool) -> i64 !{} {\n"
        "    if effects { 1 } else { 0 }\n}\n",
        "fn f(effects: bool) -> i64 !{} {\n"
        "    if effects { 1 } else { 0 }\n}\n",
    ),
    (
        "await-no-operand",
        "fn f() -> i64 !{} {\n    await;\n}\n",
        "fn f() -> i64 !{} {\n    await;\n}\n",
    ),
]

CLEAN = [
    (
        "canonical-model-b",
        "pub fn fetch_pair(ch: Chan<i64>) -> Result<i64, str> "
        "!{ThreadSpawn, Suspend, sync} {\n"
        "    scope {\n"
        "        let handle: Handle<i64> = spawn { Ok(1) };\n"
        "        let total = handle.join()?;\n"
        "        Ok(total)\n"
        "    }\n}\n",
    ),
    (
        "legal-number-spellings",
        "let a = 0xDEAD;\nlet b = 1e5;\nlet c = 1..10;\n"
        "let d = 1_000;\nlet e = 0b1010;\nlet f = 2.5e-3;\n",
    ),
    (
        "banned-words-in-comments-and-strings",
        "// async fn fake() { await t; } pub(crate) 255u8\n"
        'let s = "await t 255u8 pub(crate) effects{x}";\n'
        "let c = 'a';\n",
    ),
    (
        "identifier-uses",
        "let await = 1;\nlet effects = 5;\nlet spawn = 2;\nspawn = 3;\n",
    ),
    (
        "already-spawn-braces",
        "fn f() -> i64 !{} {\n    scope {\n"
        "        let h = spawn { work(4) };\n        h.join()\n    }\n}\n",
    ),
    ("empty", ""),
]


class TestGoldenPairs(unittest.TestCase):
    def test_golden_pairs(self) -> None:
        for name, src, expected, required in GOLDEN:
            with self.subTest(name=name):
                result = transform_source(src)
                self.assertEqual(result.text, expected)
                self.assertTrue(result.changed)
                self.assertEqual(result.ambiguous, [])
                got = {(n.rule, n.severity) for n in result.notes}
                self.assertTrue(
                    required <= got,
                    f"{name}: missing {required - got} in {sorted(got)}",
                )

    def test_suffix_warning_mentions_ascription(self) -> None:
        result = transform_source("let x: u8 = 255u8;\n")
        self.assertEqual(result.text, "let x: u8 = 255;\n")
        warn = result.warnings
        self.assertEqual(len(warn), 1)
        self.assertEqual(warn[0].rule, "literal-suffix")
        self.assertIn("255u8", warn[0].message)
        self.assertIn("u8(255)", warn[0].fix)
        self.assertIn("let x: u8 = 255;", warn[0].fix)

    def test_pub_crate_warning_text(self) -> None:
        result = transform_source("pub(crate) fn f() -> i64 !{} {\n    1\n}\n")
        self.assertEqual(len(result.warnings), 1)
        self.assertIn("pub(crate)", result.warnings[0].message)
        self.assertIn("widened", result.warnings[0].message)

    def test_suspend_note_text(self) -> None:
        result = transform_source("async fn f() -> i64 !{} {\n    1\n}\n")
        notes = [n for n in result.notes if n.rule == "suspend-effect"]
        self.assertEqual(len(notes), 1)
        self.assertEqual(notes[0].severity, "note")
        self.assertIn("Suspend", notes[0].message)


class TestAmbiguousNeverSilent(unittest.TestCase):
    def test_ambiguous_constructs_left_and_reported(self) -> None:
        for name, src, expected in AMBIGUOUS:
            with self.subTest(name=name):
                result = transform_source(src)
                self.assertEqual(result.text, expected, name)
                self.assertNotEqual(
                    result.ambiguous, [],
                    f"{name}: ambiguous construct passed silently",
                )
                for note in result.ambiguous:
                    self.assertEqual(note.severity, "ambiguous")
                    self.assertTrue(note.message)
                    self.assertTrue(note.fix)


class TestCleanAndIdempotence(unittest.TestCase):
    def test_clean_sources_unchanged_no_notes(self) -> None:
        for name, src in CLEAN:
            with self.subTest(name=name):
                result = transform_source(src)
                self.assertEqual(result.text, src)
                self.assertEqual(result.notes, [])

    def test_idempotent_on_all_golden_and_ambiguous(self) -> None:
        sources = (
            [src for _n, src, _e, _r in GOLDEN]
            + [src for _n, src, _e in AMBIGUOUS]
            + [src for _n, src in CLEAN]
        )
        for src in sources:
            with self.subTest(src=src[:40]):
                once = transform_source(src)
                twice = transform_source(once.text)
                self.assertEqual(twice.text, once.text)
                self.assertEqual(twice.edits, [])

    def test_deterministic(self) -> None:
        src = GOLDEN[-1][1]
        first = transform_source(src)
        second = transform_source(src)
        self.assertEqual(first.text, second.text)
        self.assertEqual(first.notes, second.notes)

    def test_interpolation_hole_is_rewritten(self) -> None:
        result = transform_source('let s = "got {await t}";\n')
        self.assertEqual(result.text, 'let s = "got {t.join()}";\n')

    def test_bom_preserved_and_column_free(self) -> None:
        result = transform_source(
            "\ufeffpub(crate) fn f() -> i64 !{} {\n    1\n}\n"
        )
        self.assertTrue(result.text.startswith("\ufeffpub fn"))
        self.assertEqual(result.warnings[0].column, 1)


class TestRobustness(unittest.TestCase):
    def test_weird_inputs_do_not_crash_and_are_stable(self) -> None:
        weird = [
            "", "await", "spawn(", "async fn", "effects{", "&'a",
            "fn f(", "\U0001f600 await t", "\x00spawn x", "pub(",
            "<'a", "where T: 'a", "await (((t", "spawn foo(",
            "effects[", "'a", "fn f<'a>(x: &'a", "await t\n" * 50,
            "spawn " * 40, "{" * 200, "<" * 100 + "'a" + "<" * 100,
            "pub(crate) async fn f(x: &'a mut i64) -> i64 "
            "effects{sync} {\n    await t\n}\n",
        ]
        for src in weird:
            with self.subTest(src=src[:40]):
                result = transform_source(src)
                self.assertIsInstance(result.text, str)
                again = transform_source(result.text)
                self.assertEqual(again.text, result.text)
                self.assertEqual(again.edits, [])

    def test_api_aliases_and_convenience(self) -> None:
        self.assertIs(codemod.transform_text, transform_source)
        self.assertIs(codemod.codemod_source, transform_source)
        self.assertIs(codemod.migrate_source, transform_source)
        self.assertEqual(
            codemod.apply_codemod("let x = 255u8;\n"), "let x = 255;\n"
        )
        self.assertIs(codemod.TransformResult, codemod.CodemodResult)

    def test_note_positions(self) -> None:
        result = transform_source("let x = 255u8;\n")
        self.assertEqual(len(result.notes), 1)
        note = result.notes[0]
        self.assertEqual((note.line, note.column), (1, 12))
        self.assertEqual(note.end_column, 14)
        self.assertEqual(note.span["start_col"], 12)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _run_cli(args, input_text=None):
    return subprocess.run(
        [sys.executable, str(_TOOL), *args],
        cwd=str(ROOT),
        input=input_text,
        capture_output=True,
        text=True,
        timeout=60,
    )


DIRTY = (
    "pub(crate) async fn f(x: &'a i64) -> i64 effects{sync} {\n"
    "    scope {\n"
    "        let h = spawn work(x);\n"
    "        await h\n"
    "    }\n}\n"
)
CLEAN_SRC = "pub fn f() -> i64 !{} {\n    1\n}\n"
AMBIGUOUS_SRC = "fn f() -> i64 !{} {\n    async { 1 }\n}\n"


class TestCli(unittest.TestCase):
    def test_check_dirty_exit1_and_file_untouched(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "dirty.nova"
            path.write_text(DIRTY, encoding="utf-8")
            res = _run_cli(["check", str(path)])
            self.assertEqual(res.returncode, 1, res.stderr)
            self.assertEqual(path.read_text(encoding="utf-8"), DIRTY)
            self.assertIn("pub-crate", res.stdout)
            self.assertIn("warning", res.stdout)
            self.assertIn("# scanned 1 file(s)", res.stdout)
            self.assertNotIn("Traceback", res.stdout + res.stderr)

    def test_check_clean_exit0(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "clean.nova"
            path.write_text(CLEAN_SRC, encoding="utf-8")
            res = _run_cli(["check", str(path)])
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("# scanned 1 file(s): 0 transform(s)", res.stdout)

    def test_diff_subcommand_and_default(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "dirty.nova"
            path.write_text(DIRTY, encoding="utf-8")
            for argv in (["diff", str(path)], [str(path)], ["--diff", str(path)]):
                with self.subTest(argv=argv[0]):
                    res = _run_cli(argv)
                    self.assertEqual(res.returncode, 1, res.stderr)
                    self.assertEqual(path.read_text(encoding="utf-8"), DIRTY)
                    self.assertIn("--- a/", res.stdout)
                    self.assertIn("+++ b/", res.stdout)
                    self.assertIn("-pub(crate) async fn", res.stdout)
                    self.assertIn("+pub fn f(x: &i64)", res.stdout)
                    self.assertIn("spawn { work(x) }", res.stdout)
                    self.assertIn("h.join()", res.stdout)
            clean = Path(td) / "clean.nova"
            clean.write_text(CLEAN_SRC, encoding="utf-8")
            res = _run_cli(["diff", str(clean)])
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(res.stdout, "")

    def test_check_flag_and_mode_flag(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "dirty.nova"
            path.write_text(DIRTY, encoding="utf-8")
            for argv in (
                ["--check", str(path)],
                ["--mode", "check", str(path)],
            ):
                with self.subTest(argv=argv):
                    res = _run_cli(argv)
                    self.assertEqual(res.returncode, 1, res.stderr)
                    self.assertIn("pub-crate", res.stdout)

    def test_write_applies_and_rechecks_clean(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "dirty.nova"
            path.write_text(DIRTY, encoding="utf-8")
            res = _run_cli(["write", str(path)])
            self.assertEqual(res.returncode, 0, res.stderr)
            written = path.read_text(encoding="utf-8")
            self.assertIn("pub fn f(x: &i64) -> i64 !{sync, Suspend}", written)
            self.assertIn("spawn { work(x) }", written)
            self.assertIn("h.join()", written)
            self.assertIn("pub-crate", res.stderr)  # warned, not silent
            res2 = _run_cli(["check", str(path)])
            self.assertEqual(res2.returncode, 0, res2.stderr)

    def test_write_skips_ambiguous_file(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "amb.nova"
            src = "pub(crate) fn f() -> i64 !{} {\n    async { 1 }\n}\n"
            path.write_text(src, encoding="utf-8")
            res = _run_cli(["--write", str(path)])
            self.assertEqual(res.returncode, 1, res.stderr)
            # Never a silent partial migration: file stays byte-identical.
            self.assertEqual(path.read_text(encoding="utf-8"), src)
            self.assertIn("ambiguous", res.stderr)
            self.assertIn("NOT written", res.stderr)

    def test_write_pure_ambiguous_exit1_unchanged(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "amb.nova"
            path.write_text(AMBIGUOUS_SRC, encoding="utf-8")
            res = _run_cli(["check", str(path)])
            self.assertEqual(res.returncode, 1, res.stderr)
            self.assertIn("ambiguous[async-block]", res.stdout)

    def test_stdin_diff_and_check(self) -> None:
        res = _run_cli(["diff", "-"], input_text=DIRTY)
        self.assertEqual(res.returncode, 1, res.stderr)
        self.assertIn("+++ b/<stdin>", res.stdout)
        res = _run_cli(["check", "-"], input_text=CLEAN_SRC)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("# scanned 1 file(s)", res.stdout)

    def test_stdin_write_prints_transformed(self) -> None:
        res = _run_cli(["write", "-"], input_text=CLEAN_SRC.replace(
            "pub fn", "pub(crate) fn"
        ))
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertTrue(res.stdout.startswith("pub fn f()"))

    def test_json_check_report(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "dirty.nova"
            path.write_text(DIRTY, encoding="utf-8")
            res = _run_cli(["check", "--json", str(path)])
            self.assertEqual(res.returncode, 1, res.stderr)
            report = json.loads(res.stdout)
            self.assertEqual(report["mode"], "check")
            self.assertEqual(report["summary"]["files_scanned"], 1)
            self.assertEqual(report["summary"]["files_changed"], 1)
            self.assertGreaterEqual(report["summary"]["warnings"], 1)
            rules = {n["rule"] for n in report["files"][0]["notes"]}
            self.assertIn("pub-crate", rules)
            self.assertIn("await-prefix", rules)

    def test_directory_scan(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            Path(td, "a.nova").write_text(CLEAN_SRC, encoding="utf-8")
            Path(td, "b.nova").write_text(DIRTY, encoding="utf-8")
            res = _run_cli(["check", td])
            self.assertEqual(res.returncode, 1, res.stderr)
            self.assertIn("# scanned 2 file(s)", res.stdout)

    def test_missing_file_exit2_no_traceback(self) -> None:
        res = _run_cli(["check", "/nonexistent/definitely-missing.nova"])
        self.assertEqual(res.returncode, 2)
        self.assertIn("no such file or directory", res.stderr)
        self.assertNotIn("Traceback", res.stdout + res.stderr)


if __name__ == "__main__":
    unittest.main()

"""Result<T, E> codegen tests: `fn main() -> Result<Unit/E...>`,
``Ok``/``Err`` construction, ``?`` propagation, and ``fail``.

``Result<T, E>`` is lowered as a builtin tag+payload enum (Ok tag 0,
Err tag 1); `main` returning it maps Ok to exit 0 and Err (direct,
``fail``, or propagated with ``?``) to exit 1. The canonical program
is ``examples/first10/01-result-propagation.nova`` (prints 42).

Run from <Nova>/:
    python3 -m unittest discover -s src/codegen/tests -v
"""
import platform
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

CODEGEN_DIR = Path(__file__).resolve().parents[1]
SRC_DIR = CODEGEN_DIR.parent
ROOT = SRC_DIR.parent
sys.path.insert(0, str(SRC_DIR))

from codegen import CodegenError, compile_source, lower_source  # noqa: E402

RUN_OK = sys.platform.startswith("linux") \
    and platform.machine() in ("x86_64", "AMD64")

FIRST10_01 = ROOT / "examples" / "first10" / "01-result-propagation.nova"

__all__ = ["TestResultMain", "TestResultPropagation",
           "TestResultRejection", "TestResultFallback"]


def run_source(source, opt_level=0):
    with tempfile.TemporaryDirectory() as d:
        exe = Path(d, "prog")
        exe.write_bytes(compile_source(source, opt_level=opt_level))
        exe.chmod(0o755)
        return subprocess.run([str(exe)], capture_output=True, timeout=10)


@unittest.skipUnless(RUN_OK, "needs a Linux x86-64 host to run the ELF")
class TestResultMain(unittest.TestCase):
    def assert_run(self, source, stdout, code=0, opt_level=0):
        r = run_source(source, opt_level=opt_level)
        self.assertEqual(r.stdout, stdout, r.stderr)
        self.assertEqual(r.returncode, code, r.stderr)

    def test_first10_01_builds_and_runs_42(self):
        self.assert_run(FIRST10_01.read_text(encoding="utf-8"), b"42\n", 0)

    def test_first10_01_at_o1(self):
        self.assert_run(FIRST10_01.read_text(encoding="utf-8"), b"42\n", 0,
                        opt_level=1)

    def test_first10_01_err_path_exit1_no_output(self):
        src = FIRST10_01.read_text(encoding="utf-8").replace(
            "checked_add_one(41)", "checked_add_one(0 - 1)")
        self.assert_run(src, b"", 1)

    def test_main_ok_unit_exit0(self):
        self.assert_run(
            'fn main() -> Result<Unit, str> !{IoWrite} { print("hi"); '
            'Ok(()) }', b"hi\n", 0)

    def test_main_err_str_exit1_prior_prints_stand(self):
        self.assert_run(
            'fn main() -> Result<Unit, str> !{} { print("before"); '
            'return Err("boom"); }', b"before\n", 1)

    def test_main_result_i64_ok_exit0_err_exit1(self):
        self.assert_run(
            'fn main() -> Result<i64, str> !{} { Ok(42) }', b"", 0)
        self.assert_run(
            'fn main() -> Result<i64, i64> !{} { Err(3) }', b"", 1)

    def test_main_fail_exit1(self):
        self.assert_run(
            'fn main() -> Result<Unit, str> !{} { print("before"); '
            'fail "no"; }', b"before\n", 1)

    def test_legacy_i64_main_unchanged(self):
        self.assert_run('fn main() -> i64 { print("bye"); return 3; }',
                        b"bye\n", 3)
        self.assert_run("fn main() -> i64 { return 42; }", b"", 42)
        self.assert_run('fn main() { print("hi"); }', b"hi\n", 0)


@unittest.skipUnless(RUN_OK, "needs a Linux x86-64 host to run the ELF")
class TestResultPropagation(unittest.TestCase):
    def assert_run(self, source, stdout, code=0, opt_level=0):
        r = run_source(source, opt_level=opt_level)
        self.assertEqual(r.stdout, stdout, r.stderr)
        self.assertEqual(r.returncode, code, r.stderr)

    def test_question_short_circuits(self):
        # Err from the helper: the print after `?` must not run.
        self.assert_run(
            'fn inner() -> Result<i64, str> !{} { fail "x"; } '
            'fn main() -> Result<Unit, str> !{} { let v = inner()?; '
            'print(v); print("after"); Ok(()) }', b"", 1)

    def test_question_chain_ok(self):
        self.assert_run(
            'fn inner(x: i64) -> Result<i64, str> !{} { '
            'if x < 0 { fail "neg"; } Ok(x + 1) } '
            'fn mid(x: i64) -> Result<i64, str> !{} { '
            'let v = inner(x)?; Ok(v * 2) } '
            'fn main() -> Result<Unit, str> !{} { let v = mid(20)?; '
            'print(v); Ok(()) }', b"42\n", 0, opt_level=1)

    def test_question_i64_err_payload(self):
        self.assert_run(
            'fn f() -> Result<i64, i64> !{} { fail 9; } '
            'fn main() -> Result<Unit, i64> !{} { let v = f()?; '
            'print(v); Ok(()) }', b"", 1)

    def test_fail_match_arm(self):
        src = ('fn classify(x: i64) -> Result<i64, str> !{} { match x { '
               '0 => fail "zero", _ => Ok(x), } } '
               'fn main() -> Result<Unit, str> !{} { '
               'print(classify(9)?); print(classify(0)?); Ok(()) }')
        self.assert_run(src, b"9\n", 1)

    def test_match_on_result(self):
        self.assert_run(
            'fn f() -> Result<i64, str> !{} { Err("e") } '
            'fn main() { print(match f() { .Ok(v) => v, '
            '.Err(_) => 0 - 7, }); }', b"-7\n", 0)

    def test_question_on_var_and_param(self):
        self.assert_run(
            'fn h(r: Result<i64, str>) -> Result<i64, str> !{} { '
            'let v = r?; Ok(v + 1) } '
            'fn main() -> Result<Unit, str> !{} { print(h(Ok(41))?); '
            'Ok(()) }', b"42\n", 0)
        self.assert_run(
            'fn h(r: Result<i64, str>) -> Result<i64, str> !{} { '
            'let v = r?; Ok(v + 1) } '
            'fn main() -> Result<Unit, str> !{} { print(h(Err("x"))?); '
            'Ok(()) }', b"", 1)

    def test_composite_payload_question(self):
        self.assert_run(
            'struct Point { x: i64, y: i64 } '
            'fn f() -> Result<Point, str> !{} { '
            'Ok(Point { x: 20, y: 22 }) } '
            'fn main() -> Result<Unit, str> !{} { let p = f()?; '
            'print(p.x + p.y); Ok(()) }', b"42\n", 0)

    def test_question_inside_ok_and_binary(self):
        self.assert_run(
            'fn inner() -> Result<i64, str> !{} { Ok(41) } '
            'fn outer() -> Result<i64, str> !{} { '
            'return Ok(inner()? + 1); } '
            'fn main() -> Result<Unit, str> !{} { print(outer()?); '
            'Ok(()) }', b"42\n", 0)

    def test_recursive_question_helper(self):
        self.assert_run(
            'fn f(n: i64) -> Result<i64, str> !{} { '
            'if n <= 0 { return Ok(0); } let v = f(n - 1)?; '
            'Ok(v + 1) } '
            'fn main() -> Result<Unit, str> !{} { print(f(50)?); '
            'Ok(()) }', b"50\n", 0)


class TestResultRejection(unittest.TestCase):
    def assert_codegen_error(self, source, *words):
        with self.assertRaises(CodegenError) as cm:
            compile_source(source)
        for w in words:
            self.assertIn(w, str(cm.exception))

    def test_question_in_non_result_fn_rejected(self):
        self.assert_codegen_error(
            'fn f() -> Result<i64, str> !{} { Ok(1) } '
            'fn main() -> i64 { let v = f()?; return v; }',
            "`?`", "Result")

    def test_question_on_non_result_rejected(self):
        self.assert_codegen_error(
            'fn main() -> Result<Unit, str> !{} { let v = 1?; Ok(()) }',
            "`?`", "Result")

    def test_fail_in_non_result_fn_rejected(self):
        self.assert_codegen_error(
            'fn main() -> i64 { fail "x"; }', "Fail", "Result")

    def test_ok_without_expected_result_rejected(self):
        self.assert_codegen_error(
            'fn main() -> i64 { let r = Ok(5); return 0; }',
            "Ok", "Result")

    def test_question_err_type_mismatch_rejected(self):
        self.assert_codegen_error(
            'fn f() -> Result<i64, i64> !{} { Ok(1) } '
            'fn main() -> Result<Unit, str> !{} { let v = f()?; Ok(()) }',
            "Err type", "Result")

    def test_print_str_variable_rejected(self):
        self.assert_codegen_error(
            'fn main() -> Result<Unit, str> !{} { let s: str = "hi"; '
            'print(s); Ok(()) }', "print")

    def test_composite_non_result_main_still_rejected(self):
        self.assert_codegen_error(
            'struct P { x: i64 } fn main() -> P { return P { x: 1 }; }',
            "main()")


class TestResultFallback(unittest.TestCase):
    def test_fallback_assembler_matches_tools_bytes(self):
        from codegen import compiler as _compiler
        src = FIRST10_01.read_text(encoding="utf-8")
        prog = lower_source(src)
        via_fallback = _compiler._generate_general_elf(
            prog.decls, use_tools=False)
        self.assertEqual(via_fallback, prog.to_bytes())


if __name__ == "__main__":
    unittest.main()

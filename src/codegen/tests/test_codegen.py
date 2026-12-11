"""Codegen tests: compile the subsets (legacy literals + general
calls/stack code, incl. the recursive fib example), run the ELF
binary, check the strict direct-ELF profile, determinism, and CLI.

Run from <Nova>/:
    python3 -m unittest discover -s src/codegen/tests -v
    python3 -m unittest tests.test_codegen -v      (shim, same tests)
Binary-execution tests are skipped off Linux/x86-64.
"""
import hashlib
import importlib.util
import os
import platform
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

CODEGEN_DIR = Path(__file__).resolve().parents[1]    # src/codegen/
SRC_DIR = CODEGEN_DIR.parent                         # src/
ROOT = SRC_DIR.parent                                # <Nova>/
sys.path.insert(0, str(SRC_DIR))

from codegen import (  # noqa: E402
    CodegenError,
    CompiledProgram,
    MachineProgram,
    ParseError,
    compile_file,
    compile_source,
    lower_source,
)
from codegen import compiler as _compiler  # noqa: E402

EXAMPLES = CODEGEN_DIR / "examples"
RUN_OK = sys.platform.startswith("linux") \
    and platform.machine() in ("x86_64", "AMD64")
__all__ = ["TestElfProfile", "TestExamples", "TestRunBinary",
           "TestSubsetRejection", "TestCli", "TestFibEndToEnd",
           "TestGeneralSubset"]


def _load_tool(name, filename):
    spec = importlib.util.spec_from_file_location(
        name, ROOT / "tools" / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses need the registered module
    spec.loader.exec_module(module)
    return module


elf_emitter = _load_tool("_codegen_test_elf_emitter", "elf_emitter.py")
elf_check = _load_tool("_codegen_test_elf_check", "elf_check.py")


def run_source(source):
    """Compile `source` and run the resulting binary in a temp dir."""
    with tempfile.TemporaryDirectory() as d:
        exe = Path(d, "prog")
        exe.write_bytes(compile_source(source))
        exe.chmod(0o755)
        return subprocess.run([str(exe)], capture_output=True, timeout=10)


def run_elf(data: bytes):
    with tempfile.TemporaryDirectory() as d:
        exe = Path(d, "prog")
        exe.write_bytes(data)
        exe.chmod(0o755)
        return subprocess.run([str(exe)], capture_output=True, timeout=10)


@unittest.skipUnless(RUN_OK, "needs a Linux x86-64 host to run the ELF")
class TestRunBinary(unittest.TestCase):
    def assert_run(self, source, stdout, code):
        r = run_source(source)
        self.assertEqual(r.stdout, stdout, r.stderr)
        self.assertEqual(r.returncode, code, r.stderr)

    def test_print_string_hello(self):
        self.assert_run('fn main() { print("hello"); }', b"hello\n", 0)

    def test_print_int_literal(self):
        self.assert_run("fn main() { print(42); }", b"42\n", 0)
        self.assert_run("fn main() { print(0x2A); }", b"42\n", 0)

    def test_print_negative_int_and_bool(self):
        self.assert_run("fn main() { print(-7); print(true); }",
                        b"-7\ntrue\n", 0)

    def test_print_escapes_and_unicode(self):
        self.assert_run(r'fn main() { print("a\tb"); }', b"a\tb\n", 0)
        self.assert_run('fn main() { print("héllo"); }',
                        "héllo\n".encode("utf-8"), 0)

    def test_multiple_prints_in_order(self):
        self.assert_run(
            'fn main() { print("hi"); print(42); print("bye"); }',
            b"hi\n42\nbye\n", 0)

    def test_return_code(self):
        self.assert_run('fn main() -> i64 { print("bye"); return 3; }',
                        b"bye\n", 3)

    def test_exit_only_and_empty_main(self):
        self.assert_run("fn main() -> i64 { return 42; }", b"", 42)
        self.assert_run("fn main() { }", b"", 0)
        self.assert_run("fn main() { return; }", b"", 0)

    def test_tail_int_is_implicit_return(self):
        self.assert_run("fn main() -> i64 { 42 }", b"", 42)
        self.assert_run("fn main() -> i64 { print(1); 7 }", b"1\n", 7)

    def test_code_after_return_is_unreachable(self):
        self.assert_run(
            'fn main() -> i64 { print("a"); return 1; print("b"); }',
            b"a\n", 1)

    def test_effect_set_is_parsed_and_ignored(self):
        self.assert_run('fn main() !{IoWrite} { print("hi"); }',
                        b"hi\n", 0)

    # -- general subset: real code (calls, stack locals, runtime print) --
    def test_let_assign_and_while_loop(self):
        self.assert_run(
            "fn main() { let mut s: i64 = 0; let mut i: i64 = 1; "
            "while i <= 10 { s = s + i; i = i + 1; } print(s); }",
            b"55\n", 0)

    def test_arithmetic_comparison_and_logic_exprs(self):
        self.assert_run(
            "fn main() { print(3 - 10); print(6 * 7); print(17 % 5); "
            "print(17 / 5); print(1 < 2); print(1 && 0); }",
            b"-7\n42\n2\n3\n1\n0\n", 0)

    def test_print_computed_negative_zero_and_intmin(self):
        self.assert_run("fn main() { print(0); print(0 - 5); }",
                        b"0\n-5\n", 0)
        self.assert_run("fn main() { print(-9223372036854775807 - 1); }",
                        b"-9223372036854775808\n", 0)

    def test_helper_calls_and_if_expression(self):
        self.assert_run(
            "fn add(a: i64, b: i64) -> i64 { return a + b; } "
            "fn main() { let x: i64 = if add(1, 2) == 3 { 10 } "
            "else { 20 }; print(add(x, add(1, 2))); }",
            b"13\n", 0)

    def test_let_print_computed_and_discarded_expr_stmt(self):
        # Formerly subset-rejected, now general path: plain `let`,
        # runtime print of a computed expression, a discarded `42;`
        # expression statement, and a helper next to main (strict-ELF
        # coverage for the same sources: TestGeneralSubset).
        self.assert_run(
            "fn main() { let x: i64 = 41; 42; print(x + 1); }",
            b"42\n", 0)
        self.assert_run("fn main() { print(1 + 2); }", b"3\n", 0)
        self.assert_run(
            "fn f(a: i64) -> i64 { return a + 1; } "
            "fn main() { let x: i64 = f(41); print(x); }",
            b"42\n", 0)

    def test_return_declared_variable_and_computed_expr(self):
        # Only string-literal / undeclared returns still reject (see
        # TestSubsetRejection.test_non_literal_return).
        self.assert_run("fn main() -> i64 { let x: i64 = 7; return x; }",
                        b"", 7)
        self.assert_run("fn main() -> i64 { return 40 + 2; }", b"", 42)


class TestSubsetRejection(unittest.TestCase):
    def assert_codegen_error(self, source, *words):
        with self.assertRaises(CodegenError) as cm:
            compile_source(source)
        for w in words:
            self.assertIn(w, str(cm.exception))

    def test_no_main_and_duplicate_main(self):
        self.assert_codegen_error("fn other() { }", "no fn main")
        self.assert_codegen_error(
            "fn main() { } fn main() { }", "duplicate")

    def test_main_must_take_no_params(self):
        self.assert_codegen_error(
            "fn main(x: i64) -> i64 { return x; }", "no parameters")
        # (helper functions next to main are supported by the general
        # path -- see TestGeneralSubset / TestFibEndToEnd.)

    def test_unsupported_statements(self):
        self.assert_codegen_error("fn main() { fail 1; }", "Fail")
        self.assert_codegen_error("fn main() { break; }", "break")
        self.assert_codegen_error(
            "fn main() { let mut x: i64 = 1; *x = 2; }", "variable")

    def test_unsupported_calls_and_args(self):
        self.assert_codegen_error("fn main() { foo(); }", "foo")
        self.assert_codegen_error("fn main() { print(); }", "1 argument")
        self.assert_codegen_error("fn main() { print(missing); }",
                                  "undeclared")
        self.assert_codegen_error(
            "fn f(a: i64) -> i64 { return a; } "
            "fn main() { print(f(1, 2)); }", "argument")
        self.assert_codegen_error(
            "fn main() { let x: i64 = print(1); }", "statement")
        # (print(1 + 2) and `42;` are supported by the general path --
        # see TestRunBinary.test_let_print_computed_and_discarded_expr_stmt.)

    def test_non_literal_return(self):
        # Returning a declared variable / computed expr is supported
        # (TestRunBinary.test_return_declared_variable_and_computed_expr);
        # a string literal or undeclared variable still rejects.
        self.assert_codegen_error('fn main() -> i64 { return "x"; }',
                                  "string")
        self.assert_codegen_error("fn main() -> i64 { return x; }",
                                  "undeclared")

    def test_exit_code_range(self):
        self.assert_codegen_error("fn main() -> i64 { return 256; }",
                                  "0..255")
        self.assert_codegen_error("fn main() -> i64 { return -1; }",
                                  "0..255")

    def test_syntax_errors_are_parse_errors(self):
        with self.assertRaises(ParseError):  # SV201: missing ';' between stmts
            compile_source('fn main() { print("hi") print("bye"); }')
        with self.assertRaises(ParseError):  # unterminated string
            compile_source('fn main() { print("hi); }')
        # A final expression before '}' is a tail expression (GRAMMAR.md
        # sec. 4 rule 2), not an ExprStmt missing ';': a non-int tail is
        # outside the codegen subset, so CodegenError, not ParseError.
        with self.assertRaises(CodegenError):
            compile_source('fn main() { print("hi") }')

    def test_lower_source_shape(self):
        prog = lower_source('fn main() -> i64 { print("x"); return 5; }')
        self.assertEqual(prog, CompiledProgram(b"x\n", 5))
        self.assertEqual(prog.payload, b"x\n")
        self.assertEqual(prog.elf_bytes, prog.to_bytes())


class TestElfProfile(unittest.TestCase):
    def test_strict_profile_and_determinism(self):
        for source in ('fn main() { print("hello"); }',
                       "fn main() -> i64 { return 42; }",
                       "fn main() { print(42); }"):
            data = compile_source(source)
            report = elf_check.validate_bytes(data, strict=True)
            self.assertTrue(report.ok, report.issues)
            self.assertEqual(data, compile_source(source))  # deterministic

    def test_bytes_match_tools_elf_emitter(self):
        # Reuse proof: our ELF is exactly what tools/elf_emitter emits
        # for the same payload + exit code (single write + exit).
        hello = compile_source('fn main() { print("hello"); }')
        self.assertEqual(hello, elf_emitter.emit_hello(b"hello\n", 0))
        exit_only = compile_source("fn main() -> i64 { return 42; }")
        self.assertEqual(exit_only, elf_emitter.emit_exit(42))
        multi = compile_source('fn main() { print("a"); print(1); }')
        self.assertEqual(multi, elf_emitter.emit(b"a\n1\n", 0))

    @unittest.skipUnless(RUN_OK, "needs a Linux x86-64 host to run the ELF")
    def test_fallback_emitter_without_tools(self):
        # Same strict profile + runnable output when tools/ is absent.
        data = _compiler._emit_fallback(b"hi\n", 3)
        report = elf_check.validate_bytes(data, strict=True)
        self.assertTrue(report.ok, report.issues)
        r = run_elf(data)
        self.assertEqual((r.stdout, r.returncode), (b"hi\n", 3))
        data = _compiler._emit_fallback(None, 9)
        r = run_elf(data)
        self.assertEqual((r.stdout, r.returncode), (b"", 9))


class TestExamples(unittest.TestCase):
    def test_example_files_compile_strict(self):
        for name in ("hello.nova", "print_int.nova", "return_code.nova",
                     "fib.nova"):
            data = compile_source((EXAMPLES / name).read_text("utf-8"))
            self.assertTrue(
                elf_check.validate_bytes(data, strict=True).ok, name)

    @unittest.skipUnless(RUN_OK, "needs a Linux x86-64 host to run the ELF")
    def test_example_files_run(self):
        expected = {"hello.nova": (b"hello\n", 0),
                    "print_int.nova": (b"42\n", 0),
                    "return_code.nova": (b"bye\n", 3),
                    "fib.nova": (b"55\n", 0)}
        for name, want in expected.items():
            with tempfile.TemporaryDirectory() as d:
                exe = compile_file(EXAMPLES / name, Path(d, "prog"))
                r = subprocess.run([str(exe)], capture_output=True,
                                   timeout=10)
                self.assertEqual((r.stdout, r.returncode), want, name)


class TestCli(unittest.TestCase):
    def run_cli(self, *args, stdin=None):
        env = {**os.environ, "PYTHONPATH": str(SRC_DIR)}
        return subprocess.run(
            [sys.executable, "-m", "codegen", *args],
            capture_output=True, text=True, input=stdin,
            env=env, timeout=30, cwd=ROOT)

    def test_compile_example_and_run_it(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d, "hello")
            r = self.run_cli(str(EXAMPLES / "hello.nova"), "-o", str(out))
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("ok:", r.stdout)
            self.assertTrue(out.stat().st_mode & 0o111)
            if RUN_OK:
                run = subprocess.run([str(out)], capture_output=True,
                                     timeout=10)
                self.assertEqual((run.stdout, run.returncode),
                                 (b"hello\n", 0))

    def test_default_output_name_and_stdin(self):
        with tempfile.TemporaryDirectory() as d:
            src = Path(d, "prog.nova")
            src.write_text("fn main() { print(7); }", encoding="utf-8")
            r = self.run_cli(str(src))
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertTrue(Path(d, "prog").exists())
            out = Path(d, "from_stdin")
            r = self.run_cli("-", "-o", str(out), stdin="fn main() { }\n")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertTrue(
                elf_check.validate_path(out, strict=True).ok)

    def test_parse_and_codegen_errors_exit_2_no_output(self):
        with tempfile.TemporaryDirectory() as d:
            bad = Path(d, "bad.nova")
            bad.write_text('fn main() { print("hi") print("bye"); }',
                           encoding="utf-8")
            out = Path(d, "bad")
            r = self.run_cli(str(bad), "-o", str(out))
            self.assertEqual(r.returncode, 2)
            self.assertIn("parse error", r.stderr)
            self.assertFalse(out.exists())

            # `let` is supported by the general path (compiler.py subset
            # docstring), so use a call to an undefined fn: outside both
            # subsets, hence a CodegenError -> exit 2, still no output.
            bad.write_text("fn main() { foo(); }",
                           encoding="utf-8")
            r = self.run_cli(str(bad), "-o", str(out))
            self.assertEqual(r.returncode, 2)
            self.assertIn("codegen error", r.stderr)
            self.assertFalse(out.exists())

    def test_compile_file_api(self):
        with tempfile.TemporaryDirectory() as d:
            src = Path(d, "p.nova")
            src.write_text("fn main() -> i64 { return 5; }",
                           encoding="utf-8")
            out = compile_file(src)  # default: sibling, suffix removed
            self.assertEqual(out, Path(d, "p"))
            self.assertTrue(out.stat().st_mode & 0o111)
            self.assertTrue(elf_check.validate_path(out, strict=True).ok)


class TestGeneralSubset(unittest.TestCase):
    """General path: compile-time shape + strict profile (no run)."""

    FIB_SRC = (
        "fn fib(n: i64) -> i64 { if n < 2 { return n; } "
        "return fib(n - 1) + fib(n - 2); } "
        "fn main() { print(fib(10)); }")

    def test_lower_source_dispatches_to_machine_program(self):
        prog = lower_source(self.FIB_SRC)
        self.assertIsInstance(prog, MachineProgram)
        # Legacy programs still lower to the payload/exit-code form.
        legacy = lower_source('fn main() { print("x"); }')
        self.assertIsInstance(legacy, CompiledProgram)
        self.assertEqual(legacy, CompiledProgram(b"x\n", 0))

    def test_general_programs_pass_strict_profile(self):
        for source in (self.FIB_SRC,
                       "fn main() { let mut i: i64 = 0; "
                       "while i < 3 { print(i); i = i + 1; } }",
                       "fn f(a: i64, b: i64) -> i64 { return a * b; } "
                       "fn main() { print(f(6, 7)); }",
                       # let / computed print / discarded expr stmt /
                       # helper, and return of a variable (run coverage:
                       # TestRunBinary).
                       "fn main() { let x: i64 = 41; 42; print(x + 1); }",
                       "fn main() { print(1 + 2); }",
                       "fn f(a: i64) -> i64 { return a + 1; } "
                       "fn main() { let x: i64 = f(41); print(x); }",
                       "fn main() -> i64 { let x: i64 = 7; return x; }"):
            data = compile_source(source)
            report = elf_check.validate_bytes(data, strict=True)
            self.assertTrue(report.ok, report.issues)

    def test_too_many_params_and_non_i64_types_rejected(self):
        with self.assertRaises(CodegenError) as cm:
            compile_source(
                "fn f(a: i64, b: i64, c: i64, d: i64, e: i64, g: i64, "
                "h: i64) -> i64 { return a; } fn main() { }")
        self.assertIn("at most 6", str(cm.exception))
        with self.assertRaises(CodegenError) as cm:
            compile_source(
                "fn f(s: Str) -> i64 { return 1; } fn main() { }")
        self.assertIn("i64", str(cm.exception))

    def test_duplicate_fn_and_missing_main_rejected(self):
        with self.assertRaises(CodegenError) as cm:
            compile_source("fn f() -> i64 { return 1; } "
                           "fn f() -> i64 { return 2; } fn main() { }")
        self.assertIn("duplicate", str(cm.exception))
        with self.assertRaises(CodegenError) as cm:
            compile_source("fn f() -> i64 { return 1; }")
        self.assertIn("no fn main", str(cm.exception))


@unittest.skipUnless(RUN_OK, "needs a Linux x86-64 host to run the ELF")
class TestFibEndToEnd(unittest.TestCase):
    """End-to-end: Nova fib -> direct ELF -> run -> strict -> sha256."""

    INLINE_SRC = (
        "fn fib(n: i64) -> i64 {\n"
        "    if n < 2 { return n; }\n"
        "    return fib(n - 1) + fib(n - 2);\n"
        "}\n"
        "fn main() { print(fib(10)); }\n")

    def test_fib_example_runs_prints_55(self):
        src = (EXAMPLES / "fib.nova").read_text(encoding="utf-8")
        r = run_source(src)
        self.assertEqual(r.stdout, b"55\n", r.stderr)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_fib_inline_source_runs_prints_55(self):
        r = run_source(self.INLINE_SRC)
        self.assertEqual((r.stdout, r.returncode), (b"55\n", 0), r.stderr)
        # Variants exercise the same code paths at other depths.
        self.assertEqual(run_source(self.INLINE_SRC.replace("(10)", "(0)"))
                         .stdout, b"0\n")
        self.assertEqual(run_source(self.INLINE_SRC.replace("(10)", "(15)"))
                         .stdout, b"610\n")

    def test_fib_strict_profile_and_sha256_determinism(self):
        src = (EXAMPLES / "fib.nova").read_text(encoding="utf-8")
        first = compile_source(src)
        second = compile_source(src)
        self.assertEqual(first, second)
        self.assertEqual(hashlib.sha256(first).hexdigest(),
                         hashlib.sha256(second).hexdigest())
        report = elf_check.validate_bytes(first, strict=True)
        self.assertTrue(report.ok, report.issues)
        self.assertEqual(report.sha256,
                         hashlib.sha256(first).hexdigest())

    def test_fib_fallback_assembler_matches_tools_bytes(self):
        # tools/ absent path: vendored assembler + ELF wrap must
        # produce byte-identical output (and still run + strict-pass).
        prog = lower_source(self.INLINE_SRC)
        self.assertIsInstance(prog, MachineProgram)
        via_fallback = _compiler._generate_general_elf(
            prog.decls, use_tools=False)
        self.assertEqual(via_fallback, prog.to_bytes())
        self.assertTrue(
            elf_check.validate_bytes(via_fallback, strict=True).ok)
        r = run_elf(via_fallback)
        self.assertEqual((r.stdout, r.returncode), (b"55\n", 0))

    def test_elf_emitter_assembler_function_call(self):
        # Direct elf_emitter.Assembler use: _start calls `answer`,
        # which returns 42 in RAX; exit status must be 42.
        asm = elf_emitter.Assembler()
        asm.label("_start").call("answer")
        asm.mov_r64_r64(elf_emitter.RDI, elf_emitter.RAX)
        asm.mov_r64_imm(elf_emitter.RAX, elf_emitter.SYS_EXIT).syscall()
        asm.label("answer").mov_r64_imm(elf_emitter.RAX, 42).ret()
        data = elf_emitter.emit_code(asm.finish())
        self.assertTrue(elf_check.validate_bytes(data, strict=True).ok)
        r = run_elf(data)
        self.assertEqual((r.stdout, r.returncode), (b"", 42))
        # And a second emit of the same assembly is byte-identical.
        asm2 = elf_emitter.Assembler()
        asm2.label("_start").call("answer")
        asm2.mov_r64_r64(elf_emitter.RDI, elf_emitter.RAX)
        asm2.mov_r64_imm(elf_emitter.RAX, elf_emitter.SYS_EXIT).syscall()
        asm2.label("answer").mov_r64_imm(elf_emitter.RAX, 42).ret()
        self.assertEqual(data, elf_emitter.emit_code(asm2.finish()))

    def test_cli_compiles_fib_example_and_it_runs(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d, "fib")
            env = {**os.environ, "PYTHONPATH": str(SRC_DIR)}
            r = subprocess.run(
                [sys.executable, "-m", "codegen",
                 str(EXAMPLES / "fib.nova"), "-o", str(out)],
                capture_output=True, text=True, env=env, timeout=30,
                cwd=ROOT)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertTrue(elf_check.validate_path(out, strict=True).ok)
            run = subprocess.run([str(out)], capture_output=True,
                                 timeout=10)
            self.assertEqual((run.stdout, run.returncode), (b"55\n", 0))


if __name__ == "__main__":
    unittest.main()

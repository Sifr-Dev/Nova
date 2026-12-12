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
from checker import ast_nodes as _A  # noqa: E402
from codegen.folding import fold_expr, wrap_i64  # noqa: E402

EXAMPLES = CODEGEN_DIR / "examples"
RUN_OK = sys.platform.startswith("linux") \
    and platform.machine() in ("x86_64", "AMD64")
__all__ = ["TestElfProfile", "TestExamples", "TestRunBinary",
           "TestSubsetRejection", "TestCli", "TestFibEndToEnd",
           "TestGeneralSubset", "TestConstantFolding", "TestOptLevelRun",
           "TestOptLevel2Run"]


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
        # Computed Bool values print true/false (oracle Display), not
        # the internal 0/1 i64 payload (see test_differential_codegen).
        self.assert_run(
            "fn main() { print(3 - 10); print(6 * 7); print(17 % 5); "
            "print(17 / 5); print(1 < 2); print(1 && 0); }",
            b"-7\n42\n2\n3\ntrue\nfalse\n", 0)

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


class TestConstantFolding(unittest.TestCase):
    """fold_expr unit tests (no execution): -O1 literal folding rules,
    including the cases that must NOT fold (trapping division) and
    must NOT drop side effects."""

    INT64_MIN = -(2**63)

    def test_overflowing_results_left_unfolded(self):
        # Checked arithmetic: results that overflow i64 must NOT
        # fold to a wrapped value -- the runtime trap (exit 101)
        # has to fire exactly as at -O0.
        for expr in (_A.Binary("+", _A.IntLit(2**63 - 1), _A.IntLit(1)),
                     _A.Binary("*", _A.IntLit(2**62), _A.IntLit(4)),
                     _A.Binary("-", _A.IntLit(self.INT64_MIN), _A.IntLit(1)),
                     _A.Binary("-", _A.IntLit(-(2**63) + 1), _A.IntLit(2))):
            self.assertIsInstance(fold_expr(expr), _A.Binary, expr)

    def test_in_range_boundary_results_fold(self):
        folded = fold_expr(
            _A.Binary("-", _A.IntLit(-(2**63) + 1), _A.IntLit(1)))
        self.assertEqual(folded.value, self.INT64_MIN)
        folded = fold_expr(_A.Unary("-", _A.IntLit(2**63 - 1)))
        self.assertEqual(folded.value, -(2**63 - 1))

    def test_truncating_division_not_floor(self):
        # Hardware idiv truncates toward zero; Python // floors (-4).
        self.assertEqual(
            fold_expr(_A.Binary("/", _A.IntLit(-7), _A.IntLit(2))).value, -3)
        self.assertEqual(
            fold_expr(_A.Binary("%", _A.IntLit(-7), _A.IntLit(2))).value, -1)
        self.assertEqual(
            fold_expr(_A.Binary("/", _A.IntLit(7), _A.IntLit(-2))).value, -3)
        self.assertEqual(
            fold_expr(_A.Binary("%", _A.IntLit(7), _A.IntLit(-2))).value, 1)

    def test_trapping_divisions_left_unfolded(self):
        for op in ("/", "%"):
            folded = fold_expr(_A.Binary(op, _A.IntLit(1), _A.IntLit(0)))
            self.assertIsInstance(folded, _A.Binary, op)
            folded = fold_expr(_A.Binary(
                op, _A.IntLit(self.INT64_MIN), _A.IntLit(-1)))
            self.assertIsInstance(folded, _A.Binary, op)
        # -INT64_MIN traps; neither the negation nor an enclosing
        # fold may use its wrapped bits or drop the trap.
        neg = _A.Unary("-", _A.IntLit(self.INT64_MIN))
        self.assertIsInstance(fold_expr(neg), _A.Unary)
        self.assertIsInstance(
            fold_expr(_A.Binary("+", neg, _A.IntLit(1))), _A.Binary)
        # No -(-x) -> x either: the inner negation traps at INT64_MIN.
        self.assertIsInstance(
            fold_expr(_A.Unary("-", _A.Unary("-", _A.Var("x")))), _A.Unary)

    def test_unknown_operator_left_unfolded(self):
        folded = fold_expr(_A.Binary("<<", _A.IntLit(1), _A.IntLit(2)))
        self.assertIsInstance(folded, _A.Binary)

    def test_identities_keep_operand(self):
        x = _A.Var("x")
        self.assertIs(fold_expr(_A.Binary("+", x, _A.IntLit(0))), x)
        self.assertIs(fold_expr(_A.Binary("+", _A.IntLit(0), x)), x)
        self.assertIs(fold_expr(_A.Binary("-", x, _A.IntLit(0))), x)
        self.assertIs(fold_expr(_A.Binary("*", x, _A.IntLit(1))), x)
        self.assertIs(fold_expr(_A.Binary("/", x, _A.IntLit(1))), x)

    def test_mul_zero_drops_only_pure_operands(self):
        folded = fold_expr(_A.Binary("*", _A.Var("x"), _A.IntLit(0)))
        self.assertIsInstance(folded, _A.IntLit)
        self.assertEqual(folded.value, 0)
        call = _A.Call(_A.Var("f"), [])
        folded = fold_expr(_A.Binary("*", call, _A.IntLit(0)))
        self.assertIsInstance(folded, _A.Binary)  # call kept (side effects)
        folded = fold_expr(_A.Binary("*", _A.IntLit(0), call))
        self.assertIsInstance(folded, _A.Binary)

    def test_logic_folding_and_normalisation_guard(self):
        # Both literals: plain boolean result.
        folded = fold_expr(_A.Binary("&&", _A.IntLit(1), _A.IntLit(0)))
        self.assertEqual((type(folded), folded.value), (_A.BoolLit, False))
        # Deciding literal drops the RHS (runtime never evaluates it).
        call = _A.Call(_A.Var("f"), [])
        folded = fold_expr(_A.Binary("||", _A.BoolLit(True), call))
        self.assertEqual((type(folded), folded.value), (_A.BoolLit, True))
        folded = fold_expr(_A.Binary("&&", _A.BoolLit(False), call))
        self.assertEqual((type(folded), folded.value), (_A.BoolLit, False))
        # Non-deciding literal with a non-bool RHS must NOT drop the
        # normalisation: `true && x` is bool(x), not x.
        folded = fold_expr(_A.Binary("&&", _A.BoolLit(True), _A.Var("x")))
        self.assertIsInstance(folded, _A.Binary)
        # ...but with an already-0/1 RHS it may.
        folded = fold_expr(_A.Binary(
            "&&", _A.BoolLit(True), _A.Binary("<", _A.IntLit(1), _A.IntLit(2))))
        self.assertEqual((type(folded), folded.value), (_A.BoolLit, True))

    def test_if_literal_selects_branch(self):
        then_b = _A.BlockStmt([], _A.IntLit(1))
        else_b = _A.BlockStmt([], _A.IntLit(2))
        folded = fold_expr(_A.If(_A.BoolLit(False), then_b, else_b))
        self.assertIsInstance(folded, _A.BlockExpr)
        self.assertIs(folded.block, else_b)
        folded = fold_expr(_A.If(_A.IntLit(0), then_b, None))
        self.assertIsInstance(folded, _A.UnitLit)

    def test_wrap_i64(self):
        self.assertEqual(wrap_i64(2**63), self.INT64_MIN)
        self.assertEqual(wrap_i64(-1), -1)
        self.assertEqual(wrap_i64(2**64 + 5), 5)


def _run_opt(source, opt_level):
    with tempfile.TemporaryDirectory() as d:
        exe = Path(d, "prog")
        exe.write_bytes(compile_source(source, opt_level=opt_level))
        exe.chmod(0o755)
        return subprocess.run([str(exe)], capture_output=True, timeout=10)


class TestOptLevelRun(unittest.TestCase):
    """-O1 vs -O0 end-to-end: same runtime behaviour (stdout + exit /
    trap), smaller code for foldable/peephole-able programs."""

    LOOPSUM_SRC = (
        "fn main() {\n"
        "    let mut s: i64 = 0;\n"
        "    let mut i: i64 = 1;\n"
        "    while i <= 50000 {\n"
        "        s = s + i;\n"
        "        i = i + 1;\n"
        "    }\n"
        "    print(s);\n"
        "}\n")

    def assert_same_at_both_levels(self, source, stdout, code=0):
        for lvl in (0, 1):
            r = _run_opt(source, lvl)
            self.assertEqual(r.stdout, stdout, f"O{lvl}: {r.stderr}")
            self.assertEqual(r.returncode, code, f"O{lvl}")
        return

    def test_invalid_opt_level_rejected(self):
        for bad in (-1, 3, 99):
            with self.assertRaises(CodegenError):
                compile_source("fn main() { }", opt_level=bad)
            with self.assertRaises(CodegenError):
                lower_source("fn main() { }", opt_level=bad)

    def test_o1_loop_smaller_than_o0_and_deterministic(self):
        # -O1 must shrink this loop (imm/simple-RHS peepholes kill
        # the push/pop spills) and stay deterministic. No exact O0
        # byte pin here: the extended-subset work legitimately
        # changes -O0 emission; bench/CODEGEN-RESULTS.md records the
        # hashes per run instead.
        o0 = compile_source(self.LOOPSUM_SRC)
        o1 = compile_source(self.LOOPSUM_SRC, opt_level=1)
        self.assertLess(len(o1), len(o0))
        self.assertEqual(o0, compile_source(self.LOOPSUM_SRC))
        self.assertEqual(o1, compile_source(self.LOOPSUM_SRC, opt_level=1))

    def test_o1_legacy_path_unchanged(self):
        src = 'fn main() { print("hi"); print(42); }'
        self.assertEqual(compile_source(src, opt_level=1),
                         compile_source(src, opt_level=0))

    @unittest.skipUnless(RUN_OK, "needs a Linux x86-64 host to run the ELF")
    def test_o1_loopsum_and_fib_correct(self):
        self.assert_same_at_both_levels(self.LOOPSUM_SRC, b"1250025000\n")
        self.assert_same_at_both_levels(
            "fn fib(n: i64) -> i64 { if n < 2 { return n; } "
            "return fib(n - 1) + fib(n - 2); } "
            "fn main() { print(fib(15)); }", b"610\n")
        self.assert_same_at_both_levels(
            "fn main() { let mut s: i64 = 0; let mut i: i64 = 1; "
            "while i <= 10 { s = s + i; i = i + 1; } print(s); }", b"55\n")

    @unittest.skipUnless(RUN_OK, "needs a Linux x86-64 host to run the ELF")
    def test_o1_literal_arithmetic_folds(self):
        self.assert_same_at_both_levels(
            "fn main() { print((1 + 2) * (3 + 4) - 5); }", b"16\n")
        self.assertLess(
            len(compile_source("fn main() { print((1 + 2) * (3 + 4)); }",
                               opt_level=1)),
            len(compile_source("fn main() { print((1 + 2) * (3 + 4)); }")))
        self.assert_same_at_both_levels(
            "fn main() { print(-7 / 2); print(-7 % 2); "
            "print(7 / -2); print(7 % -2); }", b"-3\n-1\n-3\n1\n")
        # In-range boundary folds; overflowing results trap at both
        # levels (checked arithmetic, never a wrapped print).
        self.assert_same_at_both_levels(
            "fn main() { print(-9223372036854775807 - 1); }",
            b"-9223372036854775808\n")
        for src in ("fn main() { print(9223372036854775807 + 1); }",
                    "fn main() { print(-(-9223372036854775807 - 1)); }",
                    "fn main() { let x: i64 = -9223372036854775807 - 1; "
                    "print(-x); }"):
            for lvl in (0, 1):
                r = _run_opt(src, lvl)
                self.assertEqual(r.stdout, b"", f"O{lvl} {src}")
                self.assertNotEqual(r.returncode, 0, f"O{lvl} {src}")

    @unittest.skipUnless(RUN_OK, "needs a Linux x86-64 host to run the ELF")
    def test_o1_trapping_divisions_still_trap(self):
        # Neither /0 nor INT64_MIN / -1 may be folded away: at both
        # levels the program must trap (signal death, or the codegen's
        # deliberate trap exit) without printing a result -- folding
        # them to a wrapped value would print one and exit 0.
        for src in ("fn main() { print(1 / 0); }",
                    "fn main() { print(1 % 0); }",
                    "fn main() { print((-9223372036854775807 - 1) / -1); }",
                    "fn main() { print((-9223372036854775807 - 1) % -1); }"):
            for lvl in (0, 1):
                r = _run_opt(src, lvl)
                self.assertEqual(r.stdout, b"", f"O{lvl} {src}")
                self.assertNotEqual(r.returncode, 0, f"O{lvl} {src}")

    @unittest.skipUnless(RUN_OK, "needs a Linux x86-64 host to run the ELF")
    def test_or_short_circuit_matches_oracle_at_both_levels(self):
        # Pins the || bugfix: truthy-left `||` is 1 (oracle semantics)
        # at -O0 as well as -O1. (Table was 0,1,0,0 before the fix.)
        self.assert_same_at_both_levels(
            "fn main() { print(1 || 0); print(0 || 1); "
            "print(1 || 1); print(0 || 0); }",
            b"true\ntrue\ntrue\nfalse\n")
        self.assert_same_at_both_levels(
            "fn main() { print(1 && 0); print(0 && 1); "
            "print(1 && 1); print(0 && 0); }",
            b"false\nfalse\ntrue\nfalse\n")

    @unittest.skipUnless(RUN_OK, "needs a Linux x86-64 host to run the ELF")
    def test_o1_short_circuit_skips_trapping_rhs(self):
        self.assert_same_at_both_levels(
            "fn main() { print(0 && (1 / 0)); print(1 || (1 / 0)); }",
            b"false\ntrue\n")

    @unittest.skipUnless(RUN_OK, "needs a Linux x86-64 host to run the ELF")
    def test_o1_mul_zero_keeps_call_side_effects(self):
        self.assert_same_at_both_levels(
            "fn f() -> i64 { print(9); return 5; } "
            "fn main() { print(f() * 0); print(0 * f()); }",
            b"9\n0\n9\n0\n")

    @unittest.skipUnless(RUN_OK, "needs a Linux x86-64 host to run the ELF")
    def test_o1_identities_operand_order_and_normalisation(self):
        self.assert_same_at_both_levels(
            "fn main() { let x: i64 = 41; print(x + 0); print(0 + x); "
            "print(x * 1); print(1 * x); print(x / 1); print(-(-x)); }",
            b"41\n41\n41\n41\n41\n41\n")
        self.assert_same_at_both_levels(
            "fn main() { let x: i64 = 3; print(10 - x); print(10 / x); "
            "print(10 % x); print(x - 10); }", b"7\n3\n1\n-7\n")
        # `1 && x` is bool-valued (true), it is not x (5); `x || 0`
        # with truthy x is true (this is the corrected || semantics).
        self.assert_same_at_both_levels(
            "fn main() { let x: i64 = 5; print(1 && x); print(0 || x); "
            "print(x && 1); print(x || 0); }",
            b"true\ntrue\ntrue\ntrue\n")

    @unittest.skipUnless(RUN_OK, "needs a Linux x86-64 host to run the ELF")
    def test_o1_peephole_complex_left_simple_right(self):
        # Left operand calls (clobbers caller-saved regs); the simple
        # variable RHS must still be loaded *after* the call.
        self.assert_same_at_both_levels(
            "fn f() -> i64 { return 6; } "
            "fn main() { let x: i64 = 7; print(f() * x); print(f() + x); "
            "print(x * f()); print(x + f()); }", b"42\n13\n42\n13\n")

    @unittest.skipUnless(RUN_OK, "needs a Linux x86-64 host to run the ELF")
    def test_o1_if_literal_branch_keeps_block_effects(self):
        self.assert_same_at_both_levels(
            "fn main() { let y: i64 = if true { print(3); 4 } "
            "else { 5 }; print(y); "
            "let z: i64 = if 0 { 1 } else { 2 }; print(z); }",
            b"3\n4\n2\n")

    def test_o1_fallback_assembler_and_strict_profile(self):
        src = ("fn main() { let mut s: i64 = 0; let mut i: i64 = 1; "
               "while i <= 10 { s = s + i; i = i + 1; } print(s); }")
        prog = lower_source(src, opt_level=1)
        self.assertIsInstance(prog, MachineProgram)
        self.assertEqual(prog.opt_level, 1)
        via_fallback = _compiler._generate_general_elf(
            prog.decls, use_tools=False, opt_level=1)
        self.assertEqual(via_fallback, prog.to_bytes())
        self.assertTrue(
            elf_check.validate_bytes(via_fallback, strict=True).ok)
        self.assertLess(len(prog.to_bytes()), len(compile_source(src)))

    @unittest.skipUnless(RUN_OK, "needs a Linux x86-64 host to run the ELF")
    def test_cli_o1(self):
        with tempfile.TemporaryDirectory() as d:
            src = Path(d, "loop.nova")
            src.write_text(
                "fn main() -> i64 { let mut s: i64 = 0; let mut i: i64 = 1; "
                "while i <= 10 { s = s + i; i = i + 1; } print(s); "
                "return 1 + 2 * 3; }", encoding="utf-8")
            out = Path(d, "loop")
            env = {**os.environ, "PYTHONPATH": str(SRC_DIR)}
            r = subprocess.run(
                [sys.executable, "-m", "codegen", str(src), "-O1",
                 "-o", str(out)],
                capture_output=True, text=True, env=env, timeout=30,
                cwd=ROOT)
            self.assertEqual(r.returncode, 0, r.stderr)
            run = subprocess.run([str(out)], capture_output=True, timeout=10)
            self.assertEqual((run.stdout, run.returncode), (b"55\n", 7))


class TestOptLevel2Run(unittest.TestCase):
    """-O2 (loop-local callee-saved register allocation, regalloc.py)
    vs -O0/-O1 differentially: identical stdout + exit code (traps
    included) on planner-accepted programs, byte-identical to -O1 on
    planner-rejected programs (stack-slot fallback)."""

    def assert_same_at_all_levels(self, source, stdout, code=0):
        for lvl in (0, 1, 2):
            r = _run_opt(source, lvl)
            self.assertEqual(r.stdout, stdout, f"O{lvl}: {r.stderr}")
            self.assertEqual(r.returncode, code, f"O{lvl}")

    @unittest.skipUnless(RUN_OK, "needs a Linux x86-64 host to run the ELF")
    def test_o2_loops_and_calls(self):
        self.assert_same_at_all_levels(
            TestOptLevelRun.LOOPSUM_SRC, b"1250025000\n")
        # Allocating caller + allocating callee (prologue/epilogue
        # save/restore on both sides), values live across calls.
        self.assert_same_at_all_levels(
            "fn f(n: i64) -> i64 { let mut a: i64 = 0; let mut j: i64 = 0; "
            "while (j < n) { a = a + j; j = j + 1; } return a; } "
            "fn main() { let mut t: i64 = 0; let mut i: i64 = 0; "
            "while (i < 5) { t = t + f(10); i = i + 1; } print(t); }",
            b"225\n")
        # Non-allocating recursive callee called from an allocating loop.
        self.assert_same_at_all_levels(
            "fn fib(n: i64) -> i64 { if n < 2 { return n; } "
            "return fib(n - 1) + fib(n - 2); } "
            "fn main() { let mut t: i64 = 0; let mut i: i64 = 0; "
            "while (i < 4) { t = t + fib(10); i = i + 1; } print(t); }",
            b"220\n")
        # Allocating recursive function: each activation's registers
        # must survive the recursive call.
        self.assert_same_at_all_levels(
            "fn rec(n: i64) -> i64 { let mut s: i64 = n; let mut i: i64 = 0; "
            "while (0 < n) { i = i + 1; return rec(n - 1) + s; } "
            "return s + 100; } fn main() { print(rec(5)); }", b"115\n")
        # print inside the loop (runtime itoa clobbers caller-saved
        # registers only) and complex-RHS assignment via the generic path.
        self.assert_same_at_all_levels(
            "fn main() { let mut s: i64 = 1; let mut i: i64 = 0; "
            "while (i < 4) { print(s); s = s * 3; i = i + 1; } }",
            b"1\n3\n9\n27\n")
        self.assert_same_at_all_levels(
            "fn f(n: i64) -> i64 { return n * 2; } "
            "fn main() { let mut x: i64 = 3; let mut i: i64 = 0; "
            "while (i < 3) { x = f(x) + x; i = i + 1; } print(x); }",
            b"81\n")

    @unittest.skipUnless(RUN_OK, "needs a Linux x86-64 host to run the ELF")
    def test_o2_shadowing_pressure_and_nesting(self):
        # Shadowed let: initializer sees the outer binding; the outer
        # binding is unchanged after the inner scope.
        self.assert_same_at_all_levels(
            "fn main() { let mut x: i64 = 1; let mut s: i64 = 0; "
            "let mut i: i64 = 0; while (i < 3) { let x: i64 = x + 10; "
            "s = s + x; i = i + 1; } print(s); print(x); }", b"33\n1\n")
        # Same-scope redefinition: the second let's initializer reads
        # the first binding; each needs its own interval/register.
        self.assert_same_at_all_levels(
            "fn main() { let mut x: i64 = 1; let mut i: i64 = 0; "
            "while (i < 2) { i = i + 1; } let x: i64 = x + 41; print(x); }",
            b"42\n")
        # Sequential inner blocks (register reuse after scope exit).
        self.assert_same_at_all_levels(
            "fn main() { let mut s: i64 = 0; let mut i: i64 = 0; "
            "while (i < 2) { { let a: i64 = 5; s = s + a; } "
            "{ let b: i64 = 7; s = s + b; } i = i + 1; } print(s); }",
            b"24\n")
        # Nested loops with a let in the outer body.
        self.assert_same_at_all_levels(
            "fn main() { let mut s: i64 = 0; let mut i: i64 = 0; "
            "while (i < 3) { let mut j: i64 = 0; while (j < 3) "
            "{ s = s + i * j; j = j + 1; } i = i + 1; } print(s); }",
            b"9\n")
        # Register pressure: five hot accumulators, three registers;
        # the planner spills the rest to stack slots for their whole
        # interval -- the result must still be exact.
        self.assert_same_at_all_levels(
            "fn main() { let mut a: i64 = 0; let mut b: i64 = 0; "
            "let mut c: i64 = 0; let mut d: i64 = 0; let mut e: i64 = 0; "
            "let mut i: i64 = 0; while (i < 4) { a = a + 1; b = b + 2; "
            "c = c + 3; d = d + 4; e = e + 5; i = i + 1; } print(a); "
            "print(b); print(c); print(d); print(e); }",
            b"4\n8\n12\n16\n20\n")
        # Bool binding register-resident across the loop.
        self.assert_same_at_all_levels(
            "fn main() { let mut b: Bool = true; let mut i: i64 = 0; "
            "while (i < 3) { b = b && true; i = i + 1; } print(b); }",
            b"true\n")
        # Unconditional break/continue (an `if` guard would make the
        # whole function planner-ineligible and fall back instead).
        self.assert_same_at_all_levels(
            "fn main() { let mut i: i64 = 0; let mut s: i64 = 0; "
            "while (i < 10) { i = i + 1; s = s + i; break; } print(s); }",
            b"1\n")
        self.assert_same_at_all_levels(
            "fn main() { let mut i: i64 = 0; let mut s: i64 = 0; "
            "while (i < 4) { i = i + 1; s = s + i; continue; } print(s); }",
            b"10\n")

    @unittest.skipUnless(RUN_OK, "needs a Linux x86-64 host to run the ELF")
    def test_o2_traps_match_other_levels(self):
        # Division by zero mid-loop: same stdout prefix, same exit 101.
        self.assert_same_at_all_levels(
            "fn main() { let mut s: i64 = 10; let mut i: i64 = 0; "
            "while (i < 5) { print(s); s = s / (i - 2); i = i + 1; } "
            "print(s); }", b"10\n-5\n5\n", code=101)
        # Overflow through the direct register form (`x = x + 1`
        # as add-reg-imm) must still trap, not wrap.
        self.assert_same_at_all_levels(
            "fn main() { let mut x: i64 = 9223372036854775807; "
            "let mut i: i64 = 0; while (i < 2) { print(x); x = x + 1; "
            "i = i + 1; } print(x); }",
            b"9223372036854775807\n", code=101)
        # -INT64_MIN-shaped RHS trap via `-var` in the direct form.
        self.assert_same_at_all_levels(
            "fn main() { let mut x: i64 = -9223372036854775807 - 1; "
            "let mut i: i64 = 0; while (i < 1) { x = 0 + -x; i = i + 1; } "
            "print(x); }", b"", code=101)
        # Non-trapping division/modulo through the generic path.
        self.assert_same_at_all_levels(
            "fn main() { let mut x: i64 = 100; let mut i: i64 = 0; "
            "while (i < 3) { x = x / 3; i = i + 1; } print(x); }", b"3\n")

    def test_o2_fallback_is_byte_identical_to_o1(self):
        # Planner-rejected functions (if/recursion, unannotated lets,
        # composites) must emit exactly the -O1 bytes at -O2.
        for src in (
            "fn fib(n: i64) -> i64 { if n < 2 { return n; } "
            "return fib(n - 1) + fib(n - 2); } "
            "fn main() { print(fib(10)); }",
            "fn main() { let mut s = 0; let mut i = 0; "
            "while (i < 3) { s = s + i; i = i + 1; } print(s); }",
            "struct P { x: i64 } fn main() { let mut p: P = P { x: 1 }; "
            "let mut i: i64 = 0; while (i < 3) { p.x = p.x + 1; "
            "i = i + 1; } print(p.x); }",
            # Straight-line only: no loop, planner declines.
            "fn main() { let x: i64 = 41; print(x + 1); }",
        ):
            self.assertEqual(compile_source(src, opt_level=2),
                             compile_source(src, opt_level=1), src)

    def test_o2_smaller_deterministic_and_strict(self):
        src = TestOptLevelRun.LOOPSUM_SRC
        o2 = compile_source(src, opt_level=2)
        self.assertLess(len(o2), len(compile_source(src, opt_level=1)))
        self.assertEqual(o2, compile_source(src, opt_level=2))
        prog = lower_source(src, opt_level=2)
        self.assertEqual(prog.opt_level, 2)
        via_fallback = _compiler._generate_general_elf(
            prog.decls, use_tools=False, opt_level=2)
        self.assertEqual(via_fallback, prog.to_bytes())
        self.assertTrue(
            elf_check.validate_bytes(via_fallback, strict=True).ok)

    @unittest.skipUnless(RUN_OK, "needs a Linux x86-64 host to run the ELF")
    def test_cli_o2(self):
        with tempfile.TemporaryDirectory() as d:
            src = Path(d, "loop.nova")
            src.write_text(TestOptLevelRun.LOOPSUM_SRC, encoding="utf-8")
            out = Path(d, "loop")
            env = {**os.environ, "PYTHONPATH": str(SRC_DIR)}
            r = subprocess.run(
                [sys.executable, "-m", "codegen", str(src), "-O2",
                 "-o", str(out)],
                capture_output=True, text=True, env=env, timeout=30,
                cwd=ROOT)
            self.assertEqual(r.returncode, 0, r.stderr)
            run = subprocess.run([str(out)], capture_output=True, timeout=10)
            self.assertEqual((run.stdout, run.returncode),
                             (b"1250025000\n", 0))


# Extended-subset tests (structs, enums + match, arrays + for) live in
# test_extended_subset.py; re-exported here so the root-suite shim
# (tests/test_codegen.py, which mirrors Test* names from this module)
# finds them too.
from codegen.tests.test_extended_subset import (  # noqa: E402,F401
    TestArraysFor,
    TestEnumsMatch,
    TestExtendedExamples,
    TestExtendedFallback,
    TestExtendedRejection,
    TestStructs,
)


if __name__ == "__main__":
    unittest.main()

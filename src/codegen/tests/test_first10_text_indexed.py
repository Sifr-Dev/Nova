"""Direct-ELF coverage for first10 text, Tensor and checked-reshape support."""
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
FIRST10 = ROOT / "examples" / "first10"


def run_source(source, opt_level=0):
    with tempfile.TemporaryDirectory() as d:
        exe = Path(d, "prog")
        exe.write_bytes(compile_source(source, opt_level=opt_level))
        exe.chmod(0o755)
        return subprocess.run([str(exe)], capture_output=True, timeout=10)


@unittest.skipUnless(RUN_OK, "needs a Linux x86-64 host to run the ELF")
class First10TextIndexedTest(unittest.TestCase):
    def assert_run(self, source, stdout, code=0, opt_level=0):
        result = run_source(source, opt_level)
        self.assertEqual(result.stdout, stdout, result.stderr)
        self.assertEqual(result.returncode, code, result.stderr)

    def test_requested_first10_programs_at_o0_and_o1(self):
        for name in ("03-loop-mutation", "04-text-len-chars",
                     "05-string-interpolation", "07-tensor-index",
                     "08-reshape-checked", "09-option-match",
                     "10-scope-spawn-join"):
            source = (FIRST10 / f"{name}.nova").read_text(encoding="utf-8")
            expected = (FIRST10 / f"{name}.out").read_bytes()
            for opt_level in (0, 1):
                with self.subTest(name=name, opt_level=opt_level):
                    self.assert_run(source, expected, opt_level=opt_level)

    def test_chars_prints_unicode_scalars(self):
        self.assert_run(
            'fn main() { for c in chars("Aé😀") { print(c); } }',
            "A\né\n😀\n".encode("utf-8"))

    def test_interpolation_display_and_owned_string(self):
        self.assert_run(
            'fn main() { let name = "Nova"; let n: i64 = 41; '
            'let text: String = "hello {name}, n={n + 1}, b={true}, s={"hi"}"; '
            'print(text); print(len(text)); }',
            b"hello Nova, n=42, b=true, s=hi\n30\n")

    def test_interpolation_braces_and_nested_string(self):
        self.assert_run(
            'fn main() { let y = 7; print("{{ok}}"); '
            'print("{ "y={y}" }"); print("{ "}}" }"); }',
            b"{ok}\ny=7\n}\n")

    def test_string_push_str_and_push_char(self):
        self.assert_run(
            'fn main() { let mut text = "hi"; text.push(\'é\'); '
            'text.push_str(" {1 + 1}"); print(text); print(len(text)); }',
            "hié 2\n6\n".encode("utf-8"))

    def test_char_literal_and_push_without_interpolation(self):
        # Checker-first route (no interpolation hole to trigger the
        # extended reparse): standalone char literals canonicalise
        # checker CharLit -> frontend CharLit.
        source = (
            'fn main() { print(\'é\'); print(\'😀\'); '
            'let mut text = "hi"; text.push(\'é\'); '
            'print(text); print(len(text)); }')
        expected = "é\n😀\nhié\n4\n".encode("utf-8")
        self.assert_run(source, expected)
        self.assert_run(source, expected, opt_level=1)

    def test_chars_loop_char_compare_break_continue(self):
        self.assert_run(
            'fn main() { for c in chars("aéb") { '
            'if c == \'é\' { break; } print(c); } print("done"); }',
            b"a\ndone\n")
        self.assert_run(
            'fn main() { let mut n: i64 = 0; for c in chars("aéb") { '
            'if c == \'é\' { continue; } n = n + 1; } print(n); }',
            b"2\n", opt_level=1)
        self.assert_run(
            'fn main() -> Result<Unit, str> !{IoWrite} { '
            'for c in chars("hé") { if c == \'é\' { print(c); } } Ok(()) }',
            "é\n".encode("utf-8"))

    def test_char_comparison_and_match_pattern(self):
        self.assert_run(
            'fn main() { print(\'a\' == \'a\'); print(\'a\' < \'b\'); '
            'print(\'b\' >= \'é\'); }', b"true\ntrue\nfalse\n")
        self.assert_run(
            'fn main() { for c in chars("aé") { match c { '
            '\'é\' => print("e"), _ => print(c), } } }', b"a\ne\n")

    def test_char_arithmetic_and_mixed_compare_rejected(self):
        for source in (
                'fn main() { print(\'a\' + \'b\'); }',
                'fn main() { print(\'a\' == 97); }',
                'fn main() { let mut s: String = "a"; '
                's.push_str(\'b\'); print(s); }'):
            with self.subTest(source=source):
                with self.assertRaises(CodegenError):
                    compile_source(source)

    def test_tensor_multi_and_flat_index(self):
        self.assert_run(
            'fn main() { let t: Tensor[i64, (2, 2)] = [[1, 2], [3, 4]]; '
            'print(t[0, 1] + t[1, 0]); print(t[3]); print(len(t)); }',
            b"5\n4\n4\n")

    def test_tensor_multi_index_bounds_trap(self):
        self.assert_run(
            'fn main() { let t: Tensor[i64, (2, 2)] = [[1, 2], [3, 4]]; '
            'print(t[0, 2]); }', b"", code=101)

    def test_reshape_checked_tensor_ok_and_err(self):
        source = (
            'fn main() { '
            'let mut v: Vec<i64> = Vec<i64>(capacity: 4); '
            'v.push(1); v.push(2); v.push(3); v.push(4); '
            'match reshape_checked[Tensor[i64, (2, 2)]](v) { '
            '.Ok(t) => print(t[1, 0] + t[0, 1]), .Err(_) => print(-1), } '
            'let mut w: Vec<i64> = Vec<i64>(capacity: 1); w.push(1); '
            'match reshape_checked[Tensor[i64, (2, 2)]](w) { '
            '.Ok(_) => print(99), .Err(_) => print(-1), } }')
        self.assert_run(source, b"5\n-1\n")
        self.assert_run(source, b"5\n-1\n", opt_level=1)

    def test_reshape_checked_result_propagates_str_err(self):
        self.assert_run(
            'fn main() -> Result<Unit, str> !{} { '
            'let v: Vec<i64> = Vec<i64>(capacity: 0); '
            'let a = reshape_checked[Array[i64, 1]](v)?; '
            'print(a[0]); Ok(()) }', b"", code=1)


class First10TextIndexedValidationTest(unittest.TestCase):
    def test_spawn_outside_scope_stays_a_clear_error(self):
        # 10-scope-spawn-join is supported (see the loop above and
        # test_option_scope.py); spawn outside a scope is not.
        with self.assertRaises(CodegenError) as caught:
            compile_source('fn main() { let h = spawn { 1 }; }')
        self.assertIn("Scope", str(caught.exception))
        self.assertIn("outside a scope", str(caught.exception))

    def test_fallback_matches_tools_for_text_and_reshape(self):
        from codegen import compiler
        for name in ("05-string-interpolation", "08-reshape-checked"):
            source = (FIRST10 / f"{name}.nova").read_text(encoding="utf-8")
            program = lower_source(source)
            fallback = compiler._generate_general_elf(program.decls, use_tools=False)
            self.assertEqual(fallback, program.to_bytes(), name)


if __name__ == "__main__":
    unittest.main()

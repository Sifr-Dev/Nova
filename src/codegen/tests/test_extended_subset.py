"""Extended-subset codegen tests: structs, enums + match (`.Ctor`,
guards), arrays and `for` loops.

These constructs are outside the checker-parser subset: programs using
them are routed through the codegen-local extended frontend
(``codegen.frontend``) and lowered by the general path. The supported
subset is documented in ``compiler.py``; rejections below pin the
honest boundaries (unknown fields/ctors, non-exhaustive match, array
fields, recursive by-value types, ...).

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
sys.path.insert(0, str(SRC_DIR))

from codegen import CodegenError, compile_file, compile_source  # noqa: E402

EXAMPLES = CODEGEN_DIR / "examples"
RUN_OK = sys.platform.startswith("linux") \
    and platform.machine() in ("x86_64", "AMD64")

__all__ = ["TestStructs", "TestEnumsMatch", "TestArraysFor",
           "TestExtendedRejection", "TestExtendedFallback",
           "TestExtendedExamples"]


def run_source(source):
    with tempfile.TemporaryDirectory() as d:
        exe = Path(d, "prog")
        exe.write_bytes(compile_source(source))
        exe.chmod(0o755)
        return subprocess.run([str(exe)], capture_output=True, timeout=10)


RECT = "struct Point { x: i64, y: i64 } "


@unittest.skipUnless(RUN_OK, "needs a Linux x86-64 host to run the ELF")
class TestStructs(unittest.TestCase):
    def assert_run(self, source, stdout, code=0):
        r = run_source(source)
        self.assertEqual(r.stdout, stdout, r.stderr)
        self.assertEqual(r.returncode, code, r.stderr)

    def test_construct_access_and_field_assign(self):
        self.assert_run(
            RECT + "fn main() { let mut p = Point { x: 3, y: 4 }; "
            "print(p.x + p.y); p.x = 10; print(p.x); print(p.y); }",
            b"7\n10\n4\n")

    def test_shorthand_fields_and_field_order(self):
        self.assert_run(
            RECT + "fn main() { let x: i64 = 5; let y: i64 = 6; "
            "let p = Point { y, x }; print(p.x); print(p.y); }",
            b"5\n6\n")

    def test_struct_param_and_return(self):
        self.assert_run(
            RECT +
            "fn sum(p: Point) -> i64 { return p.x + p.y; } "
            "fn make() -> Point { return Point { x: 20, y: 22 }; } "
            "fn main() { let p = make(); print(sum(p)); "
            "print(sum(Point { x: 1, y: 2 })); print(make().y); }",
            b"42\n3\n22\n")

    def test_nested_struct_layout_and_assign(self):
        self.assert_run(
            RECT +
            "struct Rect { origin: Point, w: i64 } "
            "fn main() { let mut r = Rect { origin: Point { x: 1, y: 2 }, "
            "w: 9 }; print(r.origin.x + r.origin.y + r.w); "
            "r.origin = Point { x: 10, y: 20 }; "
            "r.origin.y = 3; print(r.origin.x + r.origin.y); }",
            b"12\n13\n")

    def test_struct_copy_is_by_value(self):
        self.assert_run(
            RECT + "fn main() { let p = Point { x: 1, y: 2 }; "
            "let mut q = p; q.x = 99; print(p.x); print(q.x); }",
            b"1\n99\n")

    def test_struct_param_recursion(self):
        self.assert_run(
            RECT +
            "fn down(p: Point, n: i64) -> i64 { "
            "if n == 0 { return p.x; } "
            "return down(Point { x: p.x + 1, y: p.y }, n - 1); } "
            "fn main() { print(down(Point { x: 0, y: 0 }, 50)); }",
            b"50\n")

    def test_struct_in_let_and_tail_return(self):
        self.assert_run(
            RECT +
            "fn make(x: i64) -> Point { Point { x: x, y: x + 1 } } "
            "fn main() { print(make(4).x + make(4).y); }",
            b"9\n")


SHAPE = "enum Shape { .Circle(i64), .Rect(i64, i64) } "


@unittest.skipUnless(RUN_OK, "needs a Linux x86-64 host to run the ELF")
class TestEnumsMatch(unittest.TestCase):
    def assert_run(self, source, stdout, code=0):
        r = run_source(source)
        self.assertEqual(r.stdout, stdout, r.stderr)
        self.assertEqual(r.returncode, code, r.stderr)

    def test_ctor_construction_and_param(self):
        self.assert_run(
            SHAPE +
            "fn code(s: Shape) -> i64 { match s { "
            ".Circle(r) => r, .Rect(w, h) => w * 10 + h, } } "
            "fn main() { print(code(.Circle(5))); "
            "print(code(.Rect(3, 4))); }",
            b"5\n34\n")

    def test_match_guards_fall_through(self):
        self.assert_run(
            SHAPE +
            "fn area(s: Shape) -> i64 { match s { "
            ".Rect(w, h) when w > h => w * h + 100, "
            ".Rect(w, h) => w * h, .Circle(r) => r * r, } } "
            "fn main() { print(area(.Rect(4, 3))); "
            "print(area(.Rect(3, 4))); print(area(.Circle(2))); }",
            b"112\n12\n4\n")

    def test_unit_variant_wildcard_and_binding_patterns(self):
        self.assert_run(
            "enum Opt { .Some(i64), .None } "
            "fn get(o: Opt) -> i64 { match o { "
            ".Some(v) => v, _ => 0 - 1, } } "
            "fn describe(o: Opt) -> i64 { match o { "
            "other => 7, } } "
            "fn main() { print(get(.Some(42))); print(get(.None)); "
            "print(describe(.None)); }",
            b"42\n-1\n7\n")

    def test_enum_return_and_match_on_call(self):
        self.assert_run(
            SHAPE +
            "fn make() -> Shape { return .Rect(2, 5); } "
            "fn main() { match make() { "
            ".Rect(w, h) => print(w + h), .Circle(r) => print(r), } }",
            b"7\n")

    def test_match_literal_patterns_and_alternatives(self):
        self.assert_run(
            "enum E { .A(i64), .B(i64) } "
            "fn main() { let e = .B(8); "
            "print(match e { .A(n) | .B(n) => n, _ => 0, }); "
            "print(match 3 { 1 => 10, 3 => 30, _ => 99, }); }",
            b"8\n30\n")

    def test_enum_payload_struct_binding(self):
        self.assert_run(
            RECT +
            "enum Wrap { .P(Point), .Empty } "
            "fn main() { let w: Wrap = .P(Point { x: 6, y: 7 }); "
            "match w { .P(pt) => print(pt.x + pt.y), .Empty => print(0), } }",
            b"13\n")

    def test_match_block_arm_and_struct_pattern(self):
        self.assert_run(
            RECT +
            "fn main() { let p = Point { x: 2, y: 3 }; "
            "match p { Point { x: a, y: b } => { print(a * b); }, "
            "_ => print(0), } }",
            b"6\n")

    def test_annotated_ctor_disambiguates(self):
        self.assert_run(
            "enum A { .Same } enum B { .Same } "
            "fn which(a: A) -> i64 { match a { .Same => 1, } } "
            "fn main() { let x: A = .Same; print(which(x)); }",
            b"1\n")


@unittest.skipUnless(RUN_OK, "needs a Linux x86-64 host to run the ELF")
class TestArraysFor(unittest.TestCase):
    def assert_run(self, source, stdout, code=0):
        r = run_source(source)
        self.assertEqual(r.stdout, stdout, r.stderr)
        self.assertEqual(r.returncode, code, r.stderr)

    def test_array_index_read_write_and_annotation(self):
        self.assert_run(
            "fn main() { let xs: Array[i64, 3] = [10, 20, 30]; "
            "let mut i: i64 = 1; xs[i] = 99; "
            "print(xs[0] + xs[1] + xs[2]); }",
            b"139\n")

    def test_for_over_array_variable_and_literal(self):
        self.assert_run(
            "fn main() { let xs = [1, 2, 3, 4, 5]; "
            "let mut total: i64 = 0; "
            "for x in xs { total = total + x; } print(total); "
            "for y in [10, 20] { total = total + y; } print(total); }",
            b"15\n45\n")

    def test_for_break_continue_and_wildcard_var(self):
        self.assert_run(
            "fn main() { let mut n: i64 = 0; let mut seen: i64 = 0; "
            "for x in [5, 6, 7, 8] { "
            "if x == 6 { continue; } if x == 8 { break; } "
            "seen = seen + x; } "
            "for _ in [1, 1] { n = n + 1; } "
            "print(seen); print(n); }",
            b"12\n2\n")

    def test_for_ranges(self):
        self.assert_run(
            "fn main() { let mut s: i64 = 0; "
            "for i in 0..4 { s = s + i; } print(s); "
            "for j in 1..=3 { s = s + j; } print(s); }",
            b"6\n12\n")

    def test_index_out_of_bounds_traps_101(self):
        r = run_source("fn main() { let xs = [1, 2]; print(xs[5]); }")
        self.assertEqual((r.stdout, r.returncode), (b"", 101))
        r = run_source("fn main() { let xs = [1, 2]; print(xs[0 - 1]); }")
        self.assertEqual((r.stdout, r.returncode), (b"", 101))

    def test_array_param(self):
        self.assert_run(
            "fn first(xs: Array[i64, 3]) -> i64 { return xs[2]; } "
            "fn main() { print(first([7, 8, 9])); "
            "let a = [1, 2, 3]; print(first(a)); }",
            b"9\n3\n")


class TestExtendedRejection(unittest.TestCase):
    def assert_codegen_error(self, source, *words):
        with self.assertRaises(CodegenError) as cm:
            compile_source(source)
        for w in words:
            self.assertIn(w, str(cm.exception))

    def test_unknown_field_and_missing_field(self):
        self.assert_codegen_error(
            RECT + "fn main() { let p = Point { x: 1, y: 2 }; "
            "print(p.z); }", "field", "z")
        self.assert_codegen_error(
            RECT + "fn main() { let p = Point { x: 1 }; }", "field")

    def test_unknown_and_ambiguous_ctor(self):
        self.assert_codegen_error(
            SHAPE + "fn main() { let s = .Nope(1); }", "Nope")
        self.assert_codegen_error(
            "enum A { .Same } enum B { .Same } "
            "fn main() { let x = .Same; }", "ambiguous")

    def test_non_exhaustive_match(self):
        self.assert_codegen_error(
            SHAPE + "fn f(s: Shape) -> i64 { match s { "
            ".Circle(r) => r, } } fn main() { print(f(.Circle(1))); }",
            "non-exhaustive")
        self.assert_codegen_error(
            "fn main() { print(match 1 { x when x > 5 => 1, }); }",
            "non-exhaustive")

    def test_array_field_and_recursive_type_rejected(self):
        self.assert_codegen_error(
            "struct S { a: Array[i64, 2] } fn main() { }",
            "array", "field")
        self.assert_codegen_error(
            "struct Node { next: Node } fn main() { }", "recursive")
        self.assert_codegen_error(
            "enum E { .Kids(Array[i64, 2]) } fn main() { }", "array")

    def test_for_and_index_on_non_array_rejected(self):
        self.assert_codegen_error(
            "fn main() { let mut n: i64 = 0; for x in n { n = x; } }",
            "for")
        self.assert_codegen_error(
            "fn main() { let n: i64 = 3; print(n[0]); }", "index")

    def test_print_composite_rejected(self):
        self.assert_codegen_error(
            RECT + "fn main() { let p = Point { x: 1, y: 2 }; "
            "print(p); }", "print")

    def test_tuple_pattern_rejected(self):
        # `(x, y)` is a real tuple pattern (checker parses it); the
        # codegen subset rejects tuple patterns.
        self.assert_codegen_error(
            "fn main() { match 1 { (x, y) => print(x), _ => print(0), } }",
            "tuple")


class TestExtendedFallback(unittest.TestCase):
    def test_fallback_assembler_matches_tools_bytes(self):
        from codegen import compiler as _compiler
        from codegen import lower_source as _lower
        src = (SHAPE +
               "fn area(s: Shape) -> i64 { match s { "
               ".Rect(w, h) => w * h, .Circle(r) => r * r, } } "
               "fn main() { print(area(.Rect(3, 4))); }")
        prog = _lower(src)
        via_fallback = _compiler._generate_general_elf(
            prog.decls, use_tools=False)
        self.assertEqual(via_fallback, prog.to_bytes())
        if RUN_OK:
            r = run_source(src)
            self.assertEqual((r.stdout, r.returncode), (b"12\n", 0))


class TestExtendedExamples(unittest.TestCase):
    def test_extended_examples_compile_strict_and_deterministic(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "_ext_test_elf_check", SRC_DIR.parent / "tools" / "elf_check.py")
        elf_check = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = elf_check
        spec.loader.exec_module(elf_check)
        for name in ("structs.nova", "enum_match.nova", "for_array.nova"):
            data = compile_source((EXAMPLES / name).read_text("utf-8"))
            self.assertTrue(elf_check.validate_bytes(data, strict=True).ok,
                            name)
            self.assertEqual(data,
                             compile_source((EXAMPLES / name).read_text("utf-8")),
                             name)

    @unittest.skipUnless(RUN_OK, "needs a Linux x86-64 host to run the ELF")
    def test_extended_examples_run(self):
        expected = {"structs.nova": (b"14\n3\n", 0),
                    "enum_match.nova": (b"13\n75\n", 0),
                    "for_array.nova": (b"15\n6\n", 0)}
        for name, want in expected.items():
            with tempfile.TemporaryDirectory() as d:
                exe = compile_file(EXAMPLES / name, Path(d, "prog"))
                r = subprocess.run([str(exe)], capture_output=True, timeout=10)
                self.assertEqual((r.stdout, r.returncode), want, name)


if __name__ == "__main__":
    unittest.main()

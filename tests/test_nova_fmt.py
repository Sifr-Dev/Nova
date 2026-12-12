"""Tests for tools/nova_fmt.py: stdlib unittest, no third-party deps.

Run:  python3 -m unittest discover -s tests   (or: pytest tests/test_nova_fmt.py)
"""
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "tools" / "nova_fmt.py"

_spec = importlib.util.spec_from_file_location("nova_fmt", TOOL)
fmt = importlib.util.module_from_spec(_spec)
sys.modules["nova_fmt"] = fmt  # dataclasses look the module up by name
_spec.loader.exec_module(fmt)

check_text = fmt.check_text
format_text = fmt.format_text

CANONICAL = """\
fn main() -> Result[i64, str] !{alloc} {
    let x = square(4);
    if x > 0 {
        return Ok(x);
    }
    Ok(x * x)
}
"""


def codes(report):
    return [i.code for i in report.issues]


class TestLexicalRules(unittest.TestCase):
    def test_canonical_clean_and_stable(self):
        rep = check_text(CANONICAL)
        self.assertTrue(rep.ok, rep.issues)
        self.assertEqual(format_text(CANONICAL), CANONICAL)

    def test_crlf_and_lone_cr(self):
        rep = check_text(CANONICAL.replace("\n", "\r\n"))
        self.assertIn("E101", codes(rep))
        self.assertNotIn("E105", codes(rep))  # CRLF still ends with LF-ish
        out = format_text(CANONICAL.replace("\n", "\r\n"))
        self.assertEqual(out, CANONICAL)
        self.assertNotIn("\r", out)

    def test_trailing_whitespace(self):
        bad = CANONICAL.replace("let x = square(4);", "let x = square(4);  \t")
        rep = check_text(bad)
        self.assertIn("E102", codes(rep))
        self.assertIn("E103", codes(rep))  # tab after code also flagged
        self.assertEqual(format_text(bad), CANONICAL)

    def test_tab_indent(self):
        bad = CANONICAL.replace("    let x", "\tlet x")
        rep = check_text(bad)
        self.assertIn("E103", codes(rep))
        self.assertEqual(format_text(bad), CANONICAL)

    def test_indent_not_multiple_of_4(self):
        bad = CANONICAL.replace("    let x", "  let x")
        rep = check_text(bad)
        self.assertIn("E104", codes(rep))
        self.assertEqual(format_text(bad), CANONICAL)

    def test_indent_wrong_level(self):
        bad = CANONICAL.replace("    let x", "        let x")
        rep = check_text(bad)
        self.assertIn("E106", codes(rep))
        self.assertFalse(rep.ok)
        self.assertEqual(format_text(bad), CANONICAL)

    def test_final_newline(self):
        rep = check_text(CANONICAL.rstrip("\n"))
        self.assertIn("E105", codes(rep))
        self.assertEqual(format_text(CANONICAL.rstrip("\n")), CANONICAL)
        rep2 = check_text(CANONICAL + "\n\n")
        self.assertIn("E105", codes(rep2))
        self.assertEqual(format_text(CANONICAL + "\n\n"), CANONICAL)

    def test_bom(self):
        rep = check_text("\ufeff" + CANONICAL)
        self.assertIn("E100", codes(rep))
        self.assertEqual(format_text("\ufeff" + CANONICAL), CANONICAL)

    def test_empty_file(self):
        self.assertTrue(check_text("").ok)
        self.assertEqual(format_text(""), "")
        self.assertEqual(format_text("\n\n"), "")


class TestWidth(unittest.TestCase):
    def test_code_line_over_width_is_error(self):
        line = "    let x = " + "1" * 90 + ";"
        self.assertGreater(len(line), fmt.WIDTH)
        src = "fn f() -> i64 {\n" + line + "\n    return x;\n}\n"
        rep = check_text(src)
        self.assertIn("E107", codes(rep))
        self.assertFalse(rep.ok)

    def test_exactly_width_ok(self):
        line = "    let x = " + "1" * 87 + ";"
        self.assertEqual(len(line), fmt.WIDTH)
        src = "fn f() -> i64 {\n" + line + "\n    return x;\n}\n"
        self.assertNotIn("E107", codes(check_text(src)))
        self.assertNotIn("W107", codes(check_text(src)))

    def test_comment_only_over_width_is_warning(self):
        src = "// " + "x" * 120 + "\n" + CANONICAL
        rep = check_text(src)
        self.assertIn("W107", codes(rep))
        self.assertTrue(rep.ok)  # warning only
        strict = check_text(src, strict=True)
        self.assertIn("E107", codes(strict))
        self.assertFalse(strict.ok)

    def test_width_counts_scalars_not_bytes(self):
        # 101 codepoints but 202 UTF-8 bytes: width is in scalars.
        src = "// " + "é" * 99 + "\n" + CANONICAL
        rep = check_text(src)
        self.assertIn("W107", codes(rep))


class TestSemicolons(unittest.TestCase):
    def assert_code(self, src, code):
        self.assertIn(code, codes(check_text(src)), src)

    def assert_clean(self, src):
        rep = check_text(src)
        self.assertEqual([i for i in rep.issues if i.severity == "error"],
                         [], rep.issues)
        self.assertEqual(format_text(src), src)

    def test_missing_semi_let(self):
        src = ("fn f() -> i64 {\n    let x = 1\n    return x;\n}\n")
        self.assert_code(src, "E201")
        fixed = format_text(src)
        self.assertIn("let x = 1;", fixed)
        self.assertTrue(check_text(fixed).ok)

    def test_missing_semi_assign_before_close(self):
        src = "fn f() -> i64 {\n    let mut x = 1;\n    x = 2\n}\n"
        self.assert_code(src, "E201")  # assignment is never a tail expr

    def test_missing_semi_return_before_close(self):
        src = "fn f() -> i64 {\n    return 1\n}\n"
        self.assert_code(src, "E201")

    def test_missing_semi_expr_mid_block(self):
        src = ("fn f() -> i64 {\n    print(1)\n    return 0;\n}\n")
        self.assert_code(src, "E201")
        self.assertIn("print(1);", format_text(src))

    def test_tail_expressions_take_no_semi(self):
        self.assert_clean("fn f(x: i64) -> i64 !{} {\n    x * x\n}\n")
        self.assert_clean("fn f(x: i64) -> i64 !{} {\n    Ok(x)\n}\n")
        self.assert_clean("fn f() -> i64 {\n    let y = 2;\n    y\n}\n")

    def test_stray_semi_after_if_block(self):
        src = ("fn f() -> i64 {\n    if true {\n        print(1);\n    };\n"
               "    return 0;\n}\n")
        self.assert_code(src, "E202")
        self.assertNotIn("};\n    return", format_text(src))
        self.assertTrue(check_text(format_text(src)).ok)

    def test_stray_semi_after_fn_decl(self):
        src = "fn f() -> i64 {\n    return 1;\n};\n"
        self.assert_code(src, "E202")

    def test_empty_semi(self):
        src = "fn f() -> i64 {\n    ;\n    return 0;;\n}\n"
        self.assert_code(src, "E203")
        fixed = format_text(src)
        self.assertNotIn("E203", codes(check_text(fixed)))
        self.assertIn("return 0;", fixed)

    def test_let_spawn_block_takes_semi(self):
        self.assert_clean(
            "fn main() {\n    scope {\n"
            "        let a: Handle[i64] = spawn { square(4) };\n"
            "        print(a.join());\n    }\n}\n")

    def test_multiline_let_spawn_block_takes_semi(self):
        self.assert_clean(
            "fn main() {\n    scope {\n"
            "        let h = spawn {\n            square(4)\n        };\n"
            "        print(h.join());\n    }\n}\n")

    def test_match_arms_end_with_comma(self):
        self.assert_clean(
            "fn f(s: Shape) -> i64 {\n    match s {\n"
            "        .Circle(r) => r * r,\n        _ => 0,\n    }\n}\n")
        bad = ("fn f(s: Shape) -> i64 {\n    match s {\n"
               "        .Circle(r) => r * r;\n    }\n}\n")
        self.assert_code(bad, "E202")

    def test_match_arm_block(self):
        self.assert_clean(
            "fn f(s: Shape) -> i64 {\n    match s {\n"
            "        .Circle(r) => {\n            let a = r;\n            a\n"
            "        },\n        _ => 0,\n    }\n}\n")

    def test_enum_and_struct_fields(self):
        self.assert_clean(
            "enum Shape {\n    .Circle(i64),\n    .Rect(i64, i64),\n}\n"
            "struct Point {\n    x: i64,\n    y: i64,\n}\n")

    def test_struct_literal_in_let_takes_semi(self):
        self.assert_clean(
            "fn f() -> i64 {\n    let p = Point {\n        x: 1,\n"
            "        y: 2,\n    };\n    return p.x;\n}\n")

    def test_struct_literal_tail_no_semi(self):
        self.assert_clean(
            "fn f() -> Point {\n    Point {\n        x: 1,\n    }\n}\n")

    def test_else_chain(self):
        self.assert_clean(
            "fn f(x: i64) -> i64 {\n    if x > 0 {\n        return 1;\n"
            "    } else {\n        return 0;\n    }\n}\n")

    def test_trait_fn_head(self):
        self.assert_clean(
            "pub trait Display {\n    fn to_display(self) -> Str !{};\n}\n")

    def test_defer_expr_vs_block(self):
        self.assert_clean(
            "fn f() {\n    defer cleanup();\n    defer {\n"
            "        cleanup();\n    }\n}\n")

    def test_top_level_simple_decls(self):
        self.assert_clean("use foo::bar;\nconst N: i64 = 3;\n")
        self.assert_code("const N: i64 = 3\n", "E201")

    def test_trailing_closure_regression(self):
        # Regression: closure params after '{' must not start a statement.
        # (Multiline call: trailing comma after the last argument.)
        self.assert_clean(
            "fn run() -> i64 {\n"
            "    let a = every(start: now(),\n"
            "        policy: .SkipMissed,) { |tick|\n"
            "        print(tick.index);\n        return Ok(());\n"
            "    };\n    return 0;\n}\n")

    def test_continuation_call(self):
        self.assert_clean(
            "fn f() -> i64 {\n    let x = g(1,\n        2,);\n"
            "    return x;\n}\n")
        bad = "fn f() -> i64 {\n    let x = g(1,\n        2)\n    return x;\n}\n"
        self.assert_code(bad, "E201")
        self.assertIn("2,);", format_text(bad))

    def test_effect_set_multiline(self):
        self.assert_clean(
            "fn f() -> i64 !{\n    alloc,\n    panic,\n} {\n    return 0;\n}\n")

    def test_literals_masked(self):
        self.assert_clean(
            "fn f() -> i64 {\n    let s = \"a;b{c}//x\";\n"
            "    let c = '{';\n    let q = '\\'';\n    return 0;\n}\n")

    def test_block_comment_masked_and_preserved(self):
        src = ("fn f() -> i64 {\n    /* comment ; { } dedent\n"
               "       still comment } */\n    return 0;\n}\n")
        rep = check_text(src)
        self.assertTrue(rep.ok, rep.issues)
        self.assertEqual(format_text(src), src)

    def test_unclosed_delimiter(self):
        rep = check_text("fn f() -> i64 {\n    return 0;\n")
        self.assertIn("E204", codes(rep))

    def test_non_utf8(self):
        rep = fmt.check_bytes(b"fn f() {}\xff")
        self.assertIn("E001", codes(rep))
        self.assertFalse(rep.ok)


class TestTrailingCommas(unittest.TestCase):
    def assert_formats(self, src, expected):
        self.assertEqual(format_text(src), expected)
        rep = check_text(expected)
        self.assertTrue(rep.ok, rep.issues)
        self.assertEqual(format_text(expected), expected)

    def assert_e108_then_fixed(self, src, expected):
        self.assertIn("E108", codes(check_text(src)), src)
        self.assert_formats(src, expected)

    def test_single_line_trailing_comma_removed(self):
        cases = [
            ("fn f() -> i64 {\n    let x = g(1, 2,);\n    return x;\n}\n",
             "fn f() -> i64 {\n    let x = g(1, 2);\n    return x;\n}\n"),
            ("fn f() -> i64 {\n    let xs = [1, 2,];\n    return xs;\n}\n",
             "fn f() -> i64 {\n    let xs = [1, 2];\n    return xs;\n}\n"),
            ("struct Rect { w: i64, }\n",
             "struct Rect { w: i64 }\n"),
            ("struct Rect { w: i64, h: i64, }\n",
             "struct Rect { w: i64, h: i64 }\n"),
            ("fn f() -> i64 {\n    let p = Point { x: 1, y: 2, };\n"
             "    return p.x;\n}\n",
             "fn f() -> i64 {\n    let p = Point { x: 1, y: 2 };\n"
             "    return p.x;\n}\n"),
            ("fn f() -> i64 !{alloc, panic,} {\n    return 0;\n}\n",
             "fn f() -> i64 !{alloc, panic} {\n    return 0;\n}\n"),
            ("fn f() -> i64 {\n    let x: Result<i64, str,> = Ok(1);\n"
             "    return x;\n}\n",
             "fn f() -> i64 {\n    let x: Result<i64, str> = Ok(1);\n"
             "    return x;\n}\n"),
            ("fn f() -> i64 {\n    let x = g(1, 'a',);\n    return x;\n}\n",
             "fn f() -> i64 {\n    let x = g(1, 'a');\n    return x;\n}\n"),
        ]
        for src, expected in cases:
            with self.subTest(src=src):
                self.assert_e108_then_fixed(src, expected)

    def test_single_line_lists_without_trailing_comma_are_identities(self):
        # Regression pin (traits.nova identity failure): a single-line
        # list with NO trailing comma must be a fixed point -- the
        # formatter must never ADD one (trailing commas are
        # multiline-only, GRAMMAR §1).  Covers every brace/paren/
        # bracket/angle list kind, incl. a struct decl following a
        # trait decl (the shape that first surfaced the report; the
        # fixture itself carried the stray single-line comma that
        # E108 correctly removes).  Match/select arms are the sole
        # exception (arm ',' is a terminator, always present).
        cases = [
            "struct Rect { w: i64, h: i64 }\n",
            "pub struct Rect { w: i64, h: i64 }\n",
            "trait Display {\n    fn to_display(self) -> Str !{};\n}\n"
            "struct Rect { w: i64, h: i64 }\n",
            "enum E { .A, .B(i64, i64) }\n",
            "struct S { x: Result<i64, str>, y: Vec<i64> }\n",
            "fn f() -> i64 !{alloc, panic} {\n    return 0;\n}\n",
            "fn f() -> i64 {\n    let p = Point { x: 1, y: 2 };\n"
            "    return p.x;\n}\n",
            "fn f() -> Point {\n    Point { x: 1, y: 2 }\n}\n",
            "fn f() -> i64 {\n    return g(Point { x: 1, y: 2 });\n}\n",
            "fn f() -> i64 {\n    let xs = [Point { x: 1, y: 2 },"
            " Point { x: 3, y: 4 }];\n    return 0;\n}\n",
            "fn f(a: i64, b: i64) -> i64 {\n    return a;\n}\n",
            "fn f() -> i64 {\n    let x = g(1, 2);\n    return x;\n}\n",
            "fn f() -> i64 {\n    let x: Result<i64, str> = Ok(1);\n"
            "    return 0;\n}\n",
            "fn f() -> i64 {\n    let x: Result<Vec<i64>, str> = Ok(1);\n"
            "    return 0;\n}\n",
            "fn f() -> i64 {\n    let xs = [1, 2];\n    return 0;\n}\n",
            "fn f() -> i64 {\n    let g = { |a: i64, b: i64| a + b };\n"
            "    return 0;\n}\n",
        ]
        for src in cases:
            with self.subTest(src=src):
                self.assertNotIn("E108", codes(check_text(src)))
                self.assert_formats(src, src)

    def test_multiline_missing_trailing_comma_added(self):
        cases = [
            ("fn f() -> i64 {\n    let x = g(1,\n        2);\n"
             "    return x;\n}\n",
             "fn f() -> i64 {\n    let x = g(1,\n        2,);\n"
             "    return x;\n}\n"),
            ("fn f() -> i64 {\n    let xs = [\n        1,\n        2\n    ];\n"
             "    return xs;\n}\n",
             "fn f() -> i64 {\n    let xs = [\n        1,\n        2,\n    ];\n"
             "    return xs;\n}\n"),
            ("fn f() -> i64 {\n    let p = Point {\n        x: 1,\n"
             "        y: 2\n    };\n    return p.x;\n}\n",
             "fn f() -> i64 {\n    let p = Point {\n        x: 1,\n"
             "        y: 2,\n    };\n    return p.x;\n}\n"),
            ("enum E {\n    .A,\n    .B(i64)\n}\n",
             "enum E {\n    .A,\n    .B(i64),\n}\n"),
            ("fn f() -> i64 !{\n    alloc,\n    panic\n} {\n    return 0;\n}\n",
             "fn f() -> i64 !{\n    alloc,\n    panic,\n} {\n    return 0;\n}\n"),
            ("fn f() -> Result<i64, str> {\n    let x: Result<\n"
             "        i64,\n        str\n    > = Ok(1);\n    return x;\n}\n",
             "fn f() -> Result<i64, str> {\n    let x: Result<\n"
             "        i64,\n        str,\n    > = Ok(1);\n    return x;\n}\n"),
        ]
        for src, expected in cases:
            with self.subTest(src=src):
                self.assert_e108_then_fixed(src, expected)

    def test_match_arm_terminator_always_present(self):
        # Arm commas are terminators (GRAMMAR §5.1), also single-line.
        self.assert_e108_then_fixed(
            "fn f(s: Shape) -> i64 {\n    match s {\n"
            "        .Circle(r) => r * r,\n        _ => 0\n    }\n}\n",
            "fn f(s: Shape) -> i64 {\n    match s {\n"
            "        .Circle(r) => r * r,\n        _ => 0,\n    }\n}\n")
        self.assert_e108_then_fixed(
            "fn f(s: Shape) -> i64 {\n    match s { _ => 0 }\n}\n",
            "fn f(s: Shape) -> i64 {\n    match s { _ => 0, }\n}\n")
        # Already present single-line: kept, not treated as trailing.
        self.assert_formats(
            "fn f(s: Shape) -> i64 {\n    match s { _ => 0, }\n}\n",
            "fn f(s: Shape) -> i64 {\n    match s { _ => 0, }\n}\n")

    def test_string_literal_last_element(self):
        # Regression: masked literals are invisible to the plain token
        # regex; a separator comma before a string must not be treated
        # as a trailing comma (which would corrupt the call).
        clean = ("fn f() -> i64 {\n    let x = g(1, \"hello\");\n"
                 "    return x;\n}\n")
        self.assertNotIn("E108", codes(check_text(clean)))
        self.assert_formats(clean, clean)
        self.assert_e108_then_fixed(
            "fn f() -> i64 {\n    let x = g(1,\n        \"hello\");\n"
            "    return x;\n}\n",
            "fn f() -> i64 {\n    let x = g(1,\n        \"hello\",);\n"
            "    return x;\n}\n")
        self.assert_e108_then_fixed(
            "fn f() -> i64 {\n    let p = Point {\n        label: \"hi\"\n"
            "    };\n    return 0;\n}\n",
            "fn f() -> i64 {\n    let p = Point {\n        label: \"hi\",\n"
            "    };\n    return 0;\n}\n")

    def test_grouping_and_index_brackets_are_not_lists(self):
        grouping = ("fn f(a: i64, b: i64) -> i64 {\n    let x = (a +\n"
                    "        b);\n    return x;\n}\n")
        self.assertNotIn("E108", codes(check_text(grouping)))
        self.assert_formats(grouping, grouping)
        index = ("fn f(a: Arr, i: i64) -> i64 {\n    let x = a[\n"
                 "        i\n    ];\n    return x;\n}\n")
        self.assertNotIn("E108", codes(check_text(index)))
        self.assert_formats(index, index)
        indexed_type = ("fn f() -> i64 {\n    let x: Array[i64,\n"
                        "        3] = y;\n    return 0;\n}\n")
        self.assertNotIn("E108", codes(check_text(indexed_type)))
        self.assert_formats(indexed_type, indexed_type)

    def test_empty_lists_get_no_comma(self):
        self.assert_formats("fn f() -> i64 {\n    let x = g();\n"
                            "    return x;\n}\n",
                            "fn f() -> i64 {\n    let x = g();\n"
                            "    return x;\n}\n")
        self.assert_formats("struct E {\n}\n", "struct E {\n}\n")

    def test_trailing_comma_preserves_comments(self):
        self.assert_e108_then_fixed(
            "fn f() -> i64 {\n    let x = g(1, // first\n"
            "        2 // second\n    );\n    return x;\n}\n",
            "fn f() -> i64 {\n    let x = g(1, // first\n"
            "        2, // second\n    );\n    return x;\n}\n")


class TestWrapping(unittest.TestCase):
    def assert_wrapped_clean(self, src):
        once = format_text(src)
        self.assertTrue(all(len(ln) <= fmt.WIDTH
                            for ln in once.splitlines()), once)
        rep = check_text(once)
        self.assertTrue(rep.ok, rep.issues)
        self.assertEqual(format_text(once), once)
        return once

    def test_long_call_wraps_at_commas(self):
        arg = "a" * 20
        src = ("fn f() -> i64 {\n    let v = g("
               + ", ".join([arg] * 5) + ");\n    return v;\n}\n")
        self.assertIn("E107", codes(check_text(src)))
        expected = ("fn f() -> i64 {\n    let v = g("
                    + ", ".join([arg] * 3) + ",\n        "
                    + ", ".join([arg] * 2) + ",);\n    return v;\n}\n")
        once = self.assert_wrapped_clean(src)
        self.assertEqual(once, expected)
        # Wrapping made the list multiline, so it gained a trailing comma.
        self.assertIn("a" * 20 + ",);", once)

    def test_long_binary_expression_wraps_at_operators(self):
        term = "a" * 10
        src = ("fn f() -> i64 {\n    let x = " + " + ".join([term] * 12)
               + ";\n    return x;\n}\n")
        expected = ("fn f() -> i64 {\n    let x = "
                    + " + ".join([term] * 6) + " +\n        "
                    + " + ".join([term] * 6) + ";\n    return x;\n}\n")
        once = self.assert_wrapped_clean(src)
        self.assertEqual(once, expected)

    def test_long_fn_signature_wraps(self):
        src = ("fn sum_handler(state: i64, msg: SumMsg) -> "
               "Result<(i64, Option<i64>), str> !{alloc, ThreadSpawn, sync} {\n"
               "    return Ok((state, None));\n}\n")
        once = self.assert_wrapped_clean(src)
        self.assertIn("!{alloc, ThreadSpawn,\n    sync,} {", once)

    def test_long_method_chain_wraps_before_dot(self):
        src = ("fn f() -> i64 {\n    let x = some_object.method_one()"
               ".method_two().method_three().method_four().method_five()"
               ".method_six();\n    return x;\n}\n")
        expected = ("fn f() -> i64 {\n    let x = some_object.method_one()"
                    ".method_two().method_three().method_four().method_five()\n"
                    "        .method_six();\n    return x;\n}\n")
        once = self.assert_wrapped_clean(src)
        self.assertEqual(once, expected)

    def test_trailing_comment_moves_to_last_fragment(self):
        arg = "a" * 10
        src = ("fn f() -> i64 {\n    let x = g(" + ", ".join([arg] * 10)
               + "); // keep me\n    return x;\n}\n")
        once = self.assert_wrapped_clean(src)
        self.assertEqual(once.count("// keep me"), 1)
        self.assertTrue(once.splitlines()[2].endswith("// keep me"), once)

    def test_string_contents_never_split(self):
        literal = '"' + ",".join(["a" * 10] * 10) + '"'
        src = "fn f() -> i64 {\n    let s = " + literal + ";\n    return 0;\n}\n"
        once = format_text(src)
        self.assertIn(literal, once)  # intact, commas inside untouched
        self.assertEqual(format_text(once), once)

    def test_comment_only_long_line_not_wrapped(self):
        src = "// " + "x" * 150 + "\nfn f() {}\n"
        self.assertEqual(format_text(src), src)
        self.assertIn("W107", codes(check_text(src)))

    def test_short_multiline_call_is_not_reflowed(self):
        src = ("fn f() -> i64 {\n    let x = g(1,\n        2,);\n"
               "    return x;\n}\n")
        self.assertEqual(format_text(src), src)


class TestImportSorting(unittest.TestCase):
    def assert_formats(self, src, expected):
        self.assertEqual(format_text(src), expected)
        rep = check_text(expected)
        self.assertTrue(rep.ok, rep.issues)
        self.assertEqual(format_text(expected), expected)

    def assert_e109_then_fixed(self, src, expected):
        self.assertIn("E109", codes(check_text(src)), src)
        self.assert_formats(src, expected)

    def test_sorts_within_group_lexicographically(self):
        self.assert_e109_then_fixed(
            "use foo::zebra;\nuse foo::apple;\n",
            "use foo::apple;\nuse foo::zebra;\n")

    def test_groups_std_external_local(self):
        self.assert_e109_then_fixed(
            "use crate::local_thing;\n"
            "use external_pkg::thing;\n"
            "use std::text::Utf8Error;\n"
            "use core::Display;\n"
            "use crate::apple;\n"
            "use external_pkg::another;\n"
            "use std::collections::Vec;\n",
            "use core::Display;\n"
            "use std::collections::Vec;\n"
            "use std::text::Utf8Error;\n"
            "\n"
            "use external_pkg::another;\n"
            "use external_pkg::thing;\n"
            "\n"
            "use crate::apple;\n"
            "use crate::local_thing;\n")

    def test_bare_stdlib_module_names_are_std_group(self):
        self.assert_e109_then_fixed(
            "use external_pkg::thing;\n"
            "use text::from_utf8;\n"
            "use crate::local_thing;\n"
            "use collections::Vec;\n",
            "use collections::Vec;\n"
            "use text::from_utf8;\n"
            "\n"
            "use external_pkg::thing;\n"
            "\n"
            "use crate::local_thing;\n")

    def test_local_leading_dot_and_crate_heads(self):
        self.assert_e109_then_fixed(
            "use foo::bar;\nuse .local::thing;\nuse crate::apple;\n",
            "use foo::bar;\n"
            "\n"
            "use .local::thing;\n"
            "use crate::apple;\n")

    def test_blank_line_between_groups_required(self):
        self.assert_e109_then_fixed(
            "use std::collections::Vec;\nuse foo::bar;\nuse crate::apple;\n",
            "use std::collections::Vec;\n"
            "\n"
            "use foo::bar;\n"
            "\n"
            "use crate::apple;\n")

    def test_no_blank_line_within_group(self):
        self.assert_e109_then_fixed(
            "use foo::apple;\n\nuse foo::zebra;\n",
            "use foo::apple;\nuse foo::zebra;\n")

    def test_alias_then_pub_tiebreaks(self):
        self.assert_e109_then_fixed(
            "use foo::bar as zed;\nuse foo::bar as alpha;\n",
            "use foo::bar as alpha;\nuse foo::bar as zed;\n")
        self.assert_e109_then_fixed(
            "use foo::beta;\npub use foo::alpha;\n",
            "pub use foo::alpha;\nuse foo::beta;\n")

    def test_trailing_comment_moves_with_import(self):
        self.assert_e109_then_fixed(
            "use foo::zebra; // zee\nuse foo::apple; // ay\n",
            "use foo::apple; // ay\nuse foo::zebra; // zee\n")

    def test_attached_comment_moves_header_stays(self):
        self.assert_e109_then_fixed(
            "use foo::zebra;\n// about apple\nuse foo::apple;\n",
            "// about apple\nuse foo::apple;\nuse foo::zebra;\n")
        self.assert_e109_then_fixed(
            "// header\nuse foo::zebra;\nuse foo::apple;\n",
            "// header\nuse foo::apple;\nuse foo::zebra;\n")

    def test_barrier_comment_blocks_sorting_across_it(self):
        # A comment separated from the next use by a blank line is a
        # barrier: comment preserved in place, runs sorted separately.
        src = "use foo::zebra;\n// floating\n\nuse foo::apple;\n"
        self.assertNotIn("E109", codes(check_text(src)))
        self.assert_formats(src, src)

    def test_declarations_split_runs(self):
        src = "use foo::zebra;\nfn f() {}\nuse foo::apple;\n"
        self.assert_formats(src, src)

    def test_multiline_use_moves_as_one_unit(self):
        self.assert_e109_then_fixed(
            "use foo::\n    zebra;\nuse foo::apple;\n",
            "use foo::apple;\nuse foo::\n    zebra;\n")

    def test_duplicates_preserved(self):
        src = "use foo::bar;\nuse foo::bar;\n"
        self.assert_formats(src, src)

    def test_already_grouped_is_identity(self):
        src = ("use core::Display;\nuse std::collections::Vec;\n"
               "\nuse external_pkg::another;\n"
               "\nuse crate::apple;\n")
        self.assert_formats(src, src)


class TestIdempotence(unittest.TestCase):
    MESSY = (
        "fn main() -> Result[i64, str] !{alloc} {\r\n"
        "        let x = square(4)  \r\n"
        "    if x > 0 {\r\n"
        "        return Ok(x)\r\n"
        "    };\r\n"
        "    ;\r\n"
        "    Ok(x)\r\n"
        "}"
    )

    def test_messy_formats_clean_and_stable(self):
        once = format_text(self.MESSY)
        self.assertEqual(format_text(once), once)
        rep = check_text(once)
        self.assertTrue(rep.ok, rep.issues)
        self.assertTrue(fmt.is_idempotent(self.MESSY))

    def test_format_wraps_at_equals_for_long_literal(self):
        # A break after '=' exists, so the literal moves to a
        # continuation line that fits: formatted output is clean.
        long_line = "    let x = " + "1" * 90 + ";"
        src = "fn f() -> i64 {\n" + long_line + "\n    return x;\n}\n"
        once = format_text(src)
        self.assertTrue(all(len(ln) <= fmt.WIDTH
                            for ln in once.splitlines()), once)
        self.assertTrue(check_text(once).ok, check_text(once).issues)
        self.assertTrue(fmt.is_idempotent(src))

    def test_format_preserves_unwrappable_long_lines(self):
        # No comma/operator/dot break point: left as-is, still E107.
        long_line = "    " + "a" * 120 + ";"
        src = "fn f() -> i64 {\n" + long_line + "\n    return 0;\n}\n"
        self.assertEqual(format_text(src), src)
        self.assertIn("E107", codes(check_text(src)))
        self.assertTrue(fmt.is_idempotent(src))


class TestDiscovery(unittest.TestCase):
    def _write(self, root: Path, rel: str):
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("fn f() {}\n")

    def test_first10_dir_preferred_and_capped(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            for i in range(12):
                self._write(root, f"examples/first10/{i:02d}-x.nova")
            self._write(root, "examples/other.nova")
            files, source = fmt.discover_first10(root)
            self.assertEqual(source, "examples/first10")
            self.assertEqual(len(files), 10)
            self.assertTrue(files[0].name.startswith("00-"))

    def test_fallback_when_first10_absent(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            for i in range(15):
                self._write(root, f"conformance/{i:02d}.nova")
            files, source = fmt.discover_first10(root)
            self.assertEqual(source, "repo-first10-fallback")
            self.assertEqual(len(files), 10)


class TestRepoSamples(unittest.TestCase):
    def test_first10_idempotent(self):
        first10 = ROOT / "examples" / "first10"
        if not first10.is_dir():
            self.skipTest("examples/first10 not present")
        files = sorted(first10.glob("*.nova"))
        self.assertTrue(files)
        for p in files:
            self.assertTrue(fmt.is_idempotent(p.read_text()), p.name)

    def test_all_repo_samples_idempotent(self):
        files = sorted(ROOT.rglob("*.nova"))
        self.assertTrue(files)
        for p in files:
            self.assertTrue(fmt.is_idempotent(p.read_text()), str(p))

    def test_first10_are_fixed_points(self):
        # examples/first10 is already canonical under every rule
        # (indent, semicolons, trailing commas, width, imports).
        first10 = ROOT / "examples" / "first10"
        if not first10.is_dir():
            self.skipTest("examples/first10 not present")
        files = sorted(first10.glob("*.nova"))
        self.assertEqual(len(files), 10)
        for p in files:
            text = p.read_text()
            self.assertEqual(format_text(text), text, p.name)
            self.assertTrue(check_text(text).ok, p.name)

    def test_stdlib_skeletons_are_fixed_points(self):
        stdlib = ROOT / "stdlib"
        if not stdlib.is_dir():
            self.skipTest("stdlib not present")
        files = sorted(stdlib.glob("*.nova"))
        self.assertTrue(files)
        for p in files:
            self.assertEqual(format_text(p.read_text()), p.read_text(),
                             p.name)


class TestCli(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, str(TOOL), *args],
            capture_output=True, text=True, cwd=ROOT, timeout=60)

    def test_check_exit_codes_and_json(self):
        with tempfile.TemporaryDirectory() as d:
            good = Path(d) / "good.nova"
            good.write_text(CANONICAL)
            bad = Path(d) / "bad.nova"
            bad.write_text("fn f() -> i64 {\n    let x = 1\n    return x;\n}\n")
            r = self.run_cli("--json", str(good), str(bad))
            self.assertEqual(r.returncode, 1)
            payload = json.loads(r.stdout)
            self.assertFalse(payload["ok"])
            self.assertEqual(payload["indent"], 4)
            self.assertEqual(payload["width"], 100)
            by_path = {f["path"]: f for f in payload["files"]}
            self.assertIn("E201", [i["code"] for i in by_path[str(bad)]["issues"]])
            self.assertEqual(self.run_cli(str(good)).returncode, 0)

    def test_format_stdout(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "a.nova"
            src = "fn f() -> i64 {\n        return 0;\n}\n"
            p.write_text(src)
            r = self.run_cli("--format", str(p))
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(r.stdout, format_text(src))

    def test_write_mode(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "a.nova"
            p.write_text("fn f() -> i64 {\n        return 0\n}\n")
            r = self.run_cli("--write", str(p))
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual(p.read_text(), format_text(
                "fn f() -> i64 {\n        return 0\n}\n"))
            self.assertEqual(self.run_cli("--write", str(p)).returncode, 0)

    def test_idempotence_mode_explicit_file(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "a.nova"
            p.write_text(CANONICAL)
            r = self.run_cli("--idempotence", "--json", str(p))
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            payload = json.loads(r.stdout)
            self.assertEqual(payload["idempotence_source"], "explicit")
            self.assertTrue(payload["files"][0]["idempotent"])


if __name__ == "__main__":
    unittest.main()

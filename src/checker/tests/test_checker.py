"""Checker tests: valid program, borrow conflict, missing Suspend,
missing ';' at parse level, plus Result/?/fail, mutability, effects, CLI.

Run from <Nova>/:
    python3 -m unittest discover -s src/checker/tests -v
    PYTHONPATH=src python3 -m unittest checker.tests.test_checker -v
"""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

CHECKER_DIR = Path(__file__).resolve().parents[1]     # src/checker/
SRC_DIR = CHECKER_DIR.parent                          # src/
sys.path.insert(0, str(SRC_DIR))

from checker import ParseError, check_source  # noqa: E402
from checker.lexer import tokenize  # noqa: E402


def codes(source):
    return [d.code for d in check_source(source)]


def diags(source):
    return check_source(source)


VALID = """
fn div_hint(x: i64) -> Result<i64, str> !{} {
    if x == 0 {
        fail "div0";
    }
    Ok(100 / x)
}

fn bump(r: &mut i64) -> i64 !{} {
    *r = *r + 1;
    *r
}

fn wait_a_bit() -> i64 !{Suspend} {
    sleep(1);
    7
}

fn main() -> Result<i64, str> !{Suspend} {
    let mut x: i64 = 41;
    let inc = bump(&mut x);
    {
        let s = &x;
        let t = &x;
    }
    x = x + 1;
    let y = div_hint(2)?;
    let z = wait_a_bit();
    Ok(x + y + z + inc)
}
"""


class TestValid(unittest.TestCase):
    def test_valid_program(self):
        # ints, Result + `?` + `fail`, Suspend used & declared, let mut,
        # &mut through a call (temporary), two shared borrows in a block
        # released at block end, then assignment.
        self.assertEqual(diags(VALID), [])

    def test_overdeclared_effect_is_allowed(self):
        src = "fn f() -> i64 !{Suspend, IoWrite} { 1 }"
        self.assertEqual(diags(src), [])


class TestBorrowConflict(unittest.TestCase):
    def test_shared_after_exclusive_conflicts(self):
        src = """
        fn main() -> i64 !{} {
            let mut x: i64 = 1;
            let r = &mut x;
            let s = &x;
            0
        }
        """
        self.assertIn("BORROW_CONFLICT", codes(src))

    def test_exclusive_after_shared_conflicts(self):
        src = """
        fn main() -> i64 !{} {
            let mut x: i64 = 1;
            let s = &x;
            let r = &mut x;
            0
        }
        """
        self.assertIn("BORROW_CONFLICT", codes(src))

    def test_assign_while_borrowed_conflicts(self):
        src = """
        fn main() -> i64 !{} {
            let mut x: i64 = 1;
            let s = &x;
            x = 2;
            0
        }
        """
        self.assertIn("BORROW_CONFLICT", codes(src))

    def test_two_shared_borrows_are_fine(self):
        src = """
        fn main() -> i64 !{} {
            let x: i64 = 1;
            let a = &x;
            let b = &x;
            *a + *b
        }
        """
        self.assertEqual(diags(src), [])

    def test_mut_borrow_of_immutable_is_rejected(self):
        src = """
        fn main() -> i64 !{} {
            let x: i64 = 1;
            let r = &mut x;
            0
        }
        """
        self.assertIn("IMMUTABLE_ASSIGN", codes(src))

    def test_assign_to_immutable_let_is_rejected(self):
        src = "fn main() -> i64 !{} { let x: i64 = 1; x = 2; 0 }"
        self.assertIn("IMMUTABLE_ASSIGN", codes(src))

    def test_borrow_released_at_block_end(self):
        src = """
        fn main() -> i64 !{} {
            let mut x: i64 = 1;
            {
                let r = &mut x;
                *r = 9;
            }
            x = x + 1;
            x
        }
        """
        self.assertEqual(diags(src), [])


class TestEffects(unittest.TestCase):
    def test_missing_suspend_sleep(self):
        src = """
        fn main() -> i64 !{} {
            sleep(1);
            0
        }
        """
        ds = diags(src)
        self.assertIn("MISSING_EFFECT", [d.code for d in ds])
        self.assertTrue(any("Suspend" in d.message for d in ds), ds)

    def test_missing_suspend_join(self):
        src = """
        fn f(h: Handle<i64>) -> i64 !{} {
            h.join()
        }
        """
        ds = diags(src)
        self.assertIn("MISSING_EFFECT", [d.code for d in ds])
        self.assertTrue(any("Suspend" in d.message for d in ds), ds)

    def test_suspend_declared_is_fine(self):
        src = "fn f(h: Handle<i64>) -> i64 !{Suspend, sync} { h.join() }"
        self.assertEqual(diags(src), [])

    def test_callee_effects_propagate(self):
        src = """
        fn nap() -> i64 !{Suspend} { sleep(1); 1 }
        fn main() -> i64 !{} { nap() }
        """
        ds = diags(src)
        self.assertIn("MISSING_EFFECT", [d.code for d in ds])
        self.assertTrue(any("Suspend" in d.message for d in ds), ds)

    def test_unknown_effect_atom(self):
        src = "fn f() -> i64 !{fly} { 1 }"
        self.assertIn("UNKNOWN_EFFECT", codes(src))

    def test_unknown_effects_sorted_and_deduplicated(self):
        # Diagnostic order must not depend on source spelling order,
        # duplicate atoms, or the container a programmatic FnDecl used.
        ds = diags("fn f() -> i64 !{zzz, aaa, zzz} { 1 }")
        self.assertEqual([d.code for d in ds],
                         ["UNKNOWN_EFFECT", "UNKNOWN_EFFECT"], ds)
        self.assertIn("'aaa'", ds[0].message)
        self.assertIn("'zzz'", ds[1].message)

    def test_spawn_charges_thread_spawn(self):
        src = """
        fn main() -> i64 !{} {
            let h = scope {
                spawn {
                    1
                }
            };
            0
        }
        """
        ds = diags(src)
        self.assertTrue(any(d.code == "MISSING_EFFECT" and "ThreadSpawn" in d.message
                            for d in ds), ds)


class TestResultTryFail(unittest.TestCase):
    def test_try_in_non_result_fn(self):
        src = """
        fn g() -> Result<i64, str> !{} { Ok(1) }
        fn main() -> i64 !{} { g()? }
        """
        self.assertIn("TRY_NOT_RESULT_FN", codes(src))

    def test_try_on_non_result(self):
        src = "fn main() -> i64 !{} { let x: i64 = 1; x? }"
        self.assertIn("TRY_NOT_RESULT", codes(src))

    def test_fail_outside_result_fn(self):
        src = 'fn main() -> i64 !{} { fail "boom"; }'
        self.assertIn("FAIL_NOT_RESULT", codes(src))

    def test_fail_error_type_mismatch(self):
        src = """
        fn main() -> Result<i64, str> !{} {
            fail 42;
        }
        """
        self.assertIn("FAIL_TYPE_MISMATCH", codes(src))

    def test_discarded_result_statement(self):
        src = """
        fn g() -> Result<i64, str> !{} { Ok(1) }
        fn main() -> i64 !{} { g(); 0 }
        """
        self.assertIn("MUST_USE_RESULT", codes(src))


class TestTypes(unittest.TestCase):
    def test_annotation_mismatch(self):
        src = 'fn main() -> i64 !{} { let x: i64 = "s"; 0 }'
        self.assertIn("TYPE_MISMATCH", codes(src))

    def test_binary_operand_mismatch(self):
        src = 'fn main() -> i64 !{} { 1 + "s" }'
        self.assertIn("TYPE_MISMATCH", codes(src))

    def test_unbound_name_and_arity(self):
        self.assertIn("UNKNOWN_NAME", codes("fn main() -> i64 !{} { nope }"))
        src = """
        fn g(a: i64) -> i64 !{} { a }
        fn main() -> i64 !{} { g(1, 2) }
        """
        self.assertIn("ARITY", codes(src))


class TestCharLiteralsAndResultUnit(unittest.TestCase):
    """Char literals (checker lexer CHAR token -> `char` type, incl.
    patterns), the `String` type alias (str kind), and implicit `Ok(())`
    for `Result<Unit, E>` fall-off-end / bare return."""

    def test_char_literal_typed_and_patterns(self):
        src = """
        fn main() -> i64 !{} {
            let c: char = 'é';
            let q: char = '\\'';
            let n: char = '\\u{1F600}';
            match c {
                'é' => 1,
                _ => 0,
            }
        }
        """
        self.assertEqual(diags(src), [])

    def test_char_literal_lexical_rejects(self):
        for bad in ("fn main() !{} { let c: char = ''; }",
                    "fn main() !{} { let c: char = 'ab'; }",
                    "fn main() !{} { let c: char = 'a; }"):
            with self.assertRaises(ParseError):
                check_source(bad)

    def test_char_type_mismatch(self):
        src = "fn main() !{} { let c: char = \"x\"; }"
        self.assertIn("TYPE_MISMATCH", codes(src))
        src = "fn main() !{} { let s: str = 'x'; }"
        self.assertIn("TYPE_MISMATCH", codes(src))

    def test_string_alias_is_str_kind_but_bytes_still_mismatch(self):
        self.assertEqual(
            diags('fn main() !{IoWrite} { let s: String = "hi"; print(s); }'),
            [])
        src = 'fn main() !{} { let b: Bytes = b"hi"; let s: String = b; }'
        self.assertIn("TYPE_MISMATCH", codes(src))

    def test_result_unit_implicit_ok(self):
        for src in (
            "fn main() -> Result<Unit, str> !{} { let x: i64 = 1; }",
            "fn main() -> Result<Unit, str> !{} { return; }",
            "fn main() -> Result<Unit, str> !{} { return (); }",
            'fn main() -> Result<Unit, str> !{} { fail "x"; }',
        ):
            self.assertEqual(diags(src), [], src)

    def test_non_unit_result_still_requires_value(self):
        src = "fn main() -> Result<i64, str> !{} { let x: i64 = 1; }"
        self.assertIn("RETURN_MISMATCH", codes(src))
        src = "fn main() -> i64 !{} { let x: i64 = 1; }"
        self.assertIn("RETURN_MISMATCH", codes(src))

    def test_char_token_values(self):
        toks = tokenize("'é' '\\'' '\\u{41}'")
        self.assertEqual([(t.kind, t.value) for t in toks[:3]],
                         [("CHAR", "é"), ("CHAR", "'"), ("CHAR", "A")])


class TestRedeclaredBuiltinErasureNames(unittest.TestCase):
    """spec/dynamic.md DY-BAN: Any/dynamic/Erased/TypeId are reserved
    builtin erasure names. Redeclaring one as a user struct/enum/trait
    is E-DYN002; using dynamic/Any/any as a *type* is E-DYN001. The
    words as ordinary identifiers (variables) are unaffected."""

    def test_struct_erased_redeclared_is_e_dyn002(self):
        src = """
        struct Erased { x: i64 }
        fn main() {
            print(1);
        }
        """
        ds = diags(src)
        self.assertIn("E-DYN002", [d.code for d in ds], ds)

    def test_all_reserved_names_all_decl_kinds(self):
        for name in ("Any", "dynamic", "Erased", "TypeId"):
            decls = (
                f"struct {name} {{ x: i64 }}",
                f"enum {name} {{ .A }}",
                f"trait {name} {{ }}",
            )
            for decl in decls:
                src = decl + " fn main() { print(1); }"
                ds = diags(src)
                self.assertIn("E-DYN002", [d.code for d in ds], (decl, ds))

    def test_banned_type_position_is_e_dyn001(self):
        for ty in ("Any", "dynamic", "any"):
            src = f"fn main() {{ let x: {ty} = 1; }}"
            ds = diags(src)
            self.assertEqual([d.code for d in ds], ["E-DYN001"], (ty, ds))

    def test_banned_type_nested_in_generic_is_e_dyn001(self):
        src = "fn main() { let x: Option<Any> = None; }"
        self.assertIn("E-DYN001", codes(src))

    def test_builtin_erased_type_position_is_fine(self):
        src = "fn f(e: Erased) -> i64 !{} { 0 } fn main() -> i64 !{} { 0 }"
        self.assertEqual(diags(src), [])

    def test_words_as_variable_names_are_fine(self):
        src = """
        fn main() {
            let Any: i64 = 1;
            let dynamic: i64 = 2;
            let Erased: i64 = 3;
            print(Any + dynamic + Erased);
        }
        """
        self.assertEqual(diags(src), [])


class TestBytesNotDisplay(unittest.TestCase):
    """spec/text.md TX-DISP: Bytes (and &Bytes) have no Display, so a
    Bytes value in an interpolation hole or as a direct print argument
    is TX-DISP. Bytes-derived scalars (len, elements) are fine."""

    def test_interpolated_bytes_rejected(self):
        src = """
        fn main() {
            let b: Bytes = b"hi";
            print("b={b}");
        }
        """
        ds = diags(src)
        self.assertIn("TX-DISP", [d.code for d in ds], ds)
        self.assertTrue(any("Bytes has no Display" in d.message for d in ds), ds)

    def test_printed_bytes_rejected(self):
        src = 'fn main() { let b: Bytes = b"hi"; print(b); }'
        self.assertIn("TX-DISP", codes(src))

    def test_printed_ref_bytes_rejected(self):
        src = 'fn main() { let b: Bytes = b"hi"; print(&b); }'
        self.assertIn("TX-DISP", codes(src))

    def test_interpolated_ref_bytes_rejected(self):
        src = 'fn main() { let b: Bytes = b"hi"; print("{&b}"); }'
        self.assertIn("TX-DISP", codes(src))

    def test_interpolated_bytes_field_rejected(self):
        src = """
        struct S { b: Bytes }
        fn main() {
            let s = S { b: b"hi" };
            print("b={s.b}");
        }
        """
        self.assertIn("TX-DISP", codes(src))

    def test_len_of_bytes_interpolated_is_fine(self):
        src = 'fn main() { let b: Bytes = b"hi"; print("{len(b)}"); }'
        self.assertEqual(diags(src), [])

    def test_bytes_element_interpolated_is_fine(self):
        src = 'fn main() { let b: Bytes = b"hi"; print("{b[0]}"); }'
        self.assertEqual(diags(src), [])

    def test_str_and_int_holes_are_fine(self):
        src = 'fn main() { let s: Str = "x"; print("{s} {42}"); }'
        self.assertEqual(diags(src), [])

    def test_doubled_braces_are_literal_not_a_hole(self):
        src = 'fn main() { let b: Bytes = b"hi"; print("{{b}}"); }'
        self.assertEqual(diags(src), [])

    def test_unbound_hole_name_is_rejected(self):
        src = 'fn main() { print("{nope}"); }'
        self.assertIn("UNKNOWN_NAME", codes(src))


class TestShifts(unittest.TestCase):
    """`<<` / `>>`: i64 operands -> i64 (GRAMMAR.md §5); a literal-constant
    bad amount is BAD_SHIFT (skeleton alias for spec NOVA-OP004,
    SEMANTICS.md §4), while a dynamic amount is checked only for type --
    an out-of-range dynamic amount traps at runtime (oracle, exit 101)."""

    def test_valid_int_shifts(self):
        src = """
        fn main() -> i64 !{} {
            let a: i64 = 8;
            let s: i64 = 1;
            (a >> s) + (a << s) + (1 << 63)
        }
        """
        self.assertEqual(diags(src), [])

    def test_shift_precedence_over_additive(self):
        # `1 + 2 << 2` parses as `(1 + 2) << 2` in both front ends.
        self.assertEqual(diags("fn main() -> i64 !{} { 1 + 2 << 2 }"), [])

    def test_shift_operand_type_mismatch(self):
        self.assertIn("TYPE_MISMATCH", codes("fn main() -> i64 !{} { true << 1 }"))
        self.assertIn("TYPE_MISMATCH", codes('fn main() -> i64 !{} { 1 << "s" }'))
        self.assertIn("TYPE_MISMATCH", codes('fn main() -> i64 !{} { "a" >> 1 }'))

    def test_constant_bad_shift_rejected(self):
        for expr in ("1 << 64", "1 << -1", "8 >> 64", "8 >> (32 + 32)", "1 << 100"):
            ds = diags(f"fn main() -> i64 !{{}} {{ {expr} }}")
            self.assertIn("BAD_SHIFT", [d.code for d in ds], expr)
            self.assertTrue(any("NOVA-OP004" in d.message for d in ds), ds)

    def test_dynamic_bad_shift_is_not_a_checker_error(self):
        # Amount is a runtime value: checker accepts (type only); the
        # oracle traps bad-shift 101 when it is out of range.
        src = "fn main() -> i64 !{} { let s: i64 = 64; 1 << s }"
        self.assertEqual(diags(src), [])

    def test_nested_generic_close_gt_gt_not_shift(self):
        # GRAMMAR.md §1: trailing `>>` of nested type args is two closers.
        src = """
        fn f(x: Result<Result<i64, str>, str>) -> i64 !{} { 0 }
        fn main() -> i64 !{} { 0 }
        """
        self.assertEqual(diags(src), [])


class TestMissingSemicolonIsParseLevel(unittest.TestCase):
    """Missing ';' must be rejected by the PARSER (SV201, GRAMMAR.md §4:
    no ASI) and never surface as a checker Diagnostic: check_source raises
    ParseError before any type/effect/borrow checking runs."""

    def test_missing_semi_after_let_is_sv201_parse_error(self):
        src = "fn main() -> i64 !{} { let x: i64 = 1 0 }"
        with self.assertRaises(ParseError) as cm:
            check_source(src)
        self.assertEqual(cm.exception.code, "SV201")

    def test_missing_semi_between_statements_is_sv201(self):
        src = "fn main() -> i64 !{} { let x: i64 = 1 let y: i64 = 2; 0 }"
        with self.assertRaises(ParseError) as cm:
            check_source(src)
        self.assertEqual(cm.exception.code, "SV201")

    def test_semi_after_block_statement_is_sv203(self):
        src = "fn main() -> i64 !{} { if true { } ; 0 }"
        with self.assertRaises(ParseError) as cm:
            check_source(src)
        self.assertEqual(cm.exception.code, "SV203")


class TestUnicode17Identifiers(unittest.TestCase):
    """GRAMMAR §2.2: Unicode 17.0.0 XID, NFC identity, 255-byte cap,
    ASCII digits only -- mirroring src/oracle/lexer.py. The generated
    ranges (tools/gen_unicode17_xid_ranges.pl) are copied into
    checker/lexer.py from src/oracle/unicode17_ranges.py."""

    def test_tai_yo_identifier_accepted(self):
        # U+1E6C0 TAI YO LETTER LOW KO, new in Unicode 17 (unassigned in
        # Python's Unicode 16 unicodedata, so the old isalpha() rejected it).
        tai_yo = "\U0001E6C0"
        toks = tokenize(tai_yo + "x")
        self.assertEqual((toks[0].kind, toks[0].text), ("IDENT", tai_yo + "x"))
        src = f"fn main() -> i64 !{{}} {{ let {tai_yo} = 41; {tai_yo} + 1 }}"
        self.assertEqual(diags(src), [])

    def test_emoji_rejected(self):
        for src in ("\U0001F600", "x\U0001F600"):
            with self.assertRaises(ParseError, msg=repr(src)):
                tokenize(src)
        with self.assertRaises(ParseError):
            check_source("fn main() -> i64 !{} { let \U0001F600 = 1; 0 }")

    def test_decomposed_equals_composed(self):
        decomposed = "e\u0301"   # e + COMBINING ACUTE ACCENT
        composed = "\u00e9"      # precomposed é
        self.assertEqual(tokenize(decomposed)[0].text, composed)
        self.assertEqual(tokenize(decomposed)[0].text,
                         tokenize(composed)[0].text)
        # Downstream identity: bind decomposed, use the composed spelling.
        src = (f"fn main() -> i64 !{{}} {{ let {decomposed}: i64 = 1; "
               f"{composed} }}")
        self.assertEqual(diags(src), [])

    def test_non_xid_continue_rejected(self):
        # U+00B2 SUPERSCRIPT TWO is alnum but not XID_Continue (the old
        # isalnum() approximation accepted it inside identifiers).
        with self.assertRaises(ParseError):
            tokenize("x\u00b2")

    def test_ascii_digits_only_for_literals(self):
        # U+0663 ARABIC-INDIC DIGIT THREE is XID_Continue but cannot start
        # a literal (old isdigit() lexed it as INT); it may continue an ident.
        with self.assertRaises(ParseError):
            tokenize("\u0663")
        self.assertEqual(tokenize("x\u0663")[0].text, "x\u0663")

    def test_identifier_byte_cap(self):
        self.assertEqual(tokenize("a" * 255)[0].kind, "IDENT")
        with self.assertRaises(ParseError):
            tokenize("a" * 256)
        with self.assertRaises(ParseError):  # 128 x 2 UTF-8 bytes = 256
            tokenize("\u00e9" * 128)


class TestCli(unittest.TestCase):
    def run_cli(self, source):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "prog.nova"
            path.write_text(source, encoding="utf-8")
            env = {**os.environ, "PYTHONPATH": str(SRC_DIR)}
            return subprocess.run(
                [sys.executable, "-m", "checker", str(path)],
                capture_output=True, text=True, env=env, timeout=30)

    def test_cli_valid_exit_0(self):
        r = self.run_cli(VALID)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("ok:", r.stdout)

    def test_cli_borrow_conflict_exit_1(self):
        src = """
        fn main() -> i64 !{} {
            let mut x: i64 = 1;
            let r = &mut x;
            let s = &x;
            0
        }
        """
        r = self.run_cli(src)
        self.assertEqual(r.returncode, 1)
        self.assertIn("BORROW_CONFLICT", r.stderr)

    def test_cli_redeclared_erased_exit_1(self):
        src = "struct Erased { x: i64 } fn main() { print(1); }"
        r = self.run_cli(src)
        self.assertEqual(r.returncode, 1)
        self.assertIn("E-DYN002", r.stderr)

    def test_cli_bytes_not_display_exit_1(self):
        src = 'fn main() { let b: Bytes = b"hi"; print("b={b}"); }'
        r = self.run_cli(src)
        self.assertEqual(r.returncode, 1)
        self.assertIn("TX-DISP", r.stderr)

    def test_cli_missing_semi_exit_2_parse_error(self):
        r = self.run_cli("fn main() -> i64 !{} { let x: i64 = 1 0 }")
        self.assertEqual(r.returncode, 2)
        self.assertIn("SV201", r.stderr)


if __name__ == "__main__":
    unittest.main()

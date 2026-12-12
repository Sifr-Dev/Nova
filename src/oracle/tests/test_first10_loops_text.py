"""Oracle tests: `for` loops (collections + ranges), `chars(s)` scalar
iteration, string interpolation holes, and mutable String ops
(push_str/push/to_owned) behind first10/03, 04, 05.

Run from <Nova>/:
    python3 -m unittest discover -s src/oracle/tests -v
"""
import sys
import unittest
from pathlib import Path

ORACLE_DIR = Path(__file__).resolve().parents[1]      # src/oracle/
SRC_DIR = ORACLE_DIR.parent                           # src/
sys.path.insert(0, str(SRC_DIR))

from oracle import FakeWorld, ParseError, Trap, run_source  # noqa: E402

__all__ = ["TestForLoops", "TestRanges", "TestChars",
           "TestInterpolation", "TestStringMutOps"]


def lines_of(source):
    return run_source(source).world.lines


def trap_of(source, kind=None):
    world = FakeWorld()
    try:
        run_source(source, world=world)
    except Trap as t:
        if kind is not None:
            assert t.kind == kind, f"expected trap kind {kind!r}, got {t.kind!r}: {t}"
        assert t.exit_code == 101
        return t, world.lines
    raise AssertionError(f"expected Trap({kind}), none raised for: {source!r}")


class TestForLoops(unittest.TestCase):
    def test_array_var_and_mut_outer(self):
        src = """
        fn main() {
            let mut a: Array[i64, 3] = [10, 20, 30];
            a[2] = 35;
            let mut total: i64 = 0;
            for x in a { total = total + x; }
            print(total);
        }
        """
        self.assertEqual(lines_of(src), ["65"])

    def test_vec_and_tensor_row_major(self):
        src = """
        fn main() {
            let mut v: Vec<i64> = Vec<i64>(capacity: 2);
            v.push(1); v.push(2);
            for x in v { print(x); }
            let t: Tensor[i64, (2, 3)] = [[1, 2, 3], [4, 5, 6]];
            for x in t { print(x); }
        }
        """
        self.assertEqual(lines_of(src), ["1", "2", "1", "2", "3", "4", "5", "6"])

    def test_tuple_pattern_and_wildcard(self):
        src = """
        fn main() {
            let mut total: i64 = 0;
            for (a, b) in [(1, 2), (3, 4)] { total = total + a * b; }
            print(total);
            let mut n: i64 = 0;
            for _ in [7, 8, 9] { n = n + 1; }
            print(n);
        }
        """
        self.assertEqual(lines_of(src), ["14", "3"])

    def test_break_continue_return(self):
        src = """
        fn f() -> i64 {
            let mut total: i64 = 0;
            for i in 0..10 {
                if i == 2 { continue; }
                if i == 5 { break; }
                total = total + i;
            }
            return total;
        }
        fn g() -> i64 {
            for i in 0..10 { if i == 3 { return i; } }
            return -1;
        }
        fn main() { print(f()); print(g()); }
        """
        self.assertEqual(lines_of(src), ["8", "3"])  # 0+1+3+4, then return 3

    def test_nested_break_exits_inner_only(self):
        src = """
        fn main() {
            let mut total: i64 = 0;
            for i in 0..3 {
                for j in 0..3 {
                    if j == 1 { break; }
                    total = total + i * 10 + j;
                }
            }
            print(total);
        }
        """
        self.assertEqual(lines_of(src), ["30"])  # j=0 terms: 0 + 10 + 20

    def test_loop_var_fresh_immutable_shadow(self):
        # The loop binding shadows the outer x per iteration and is gone
        # afterwards; assigning it traps like any immutable let.
        src = "fn main() { let x = 99; for x in [1, 2] { print(x); } print(x); }"
        self.assertEqual(lines_of(src), ["1", "2", "99"])
        trap_of("fn main() { for x in [1, 2] { x = 9; } }", "immutable")

    def test_for_mut_loop_var(self):
        src = """
        fn main() {
            let mut total: i64 = 0;
            for mut x in [1, 2, 3] { x = x * 10; total = total + x; }
            print(total);
        }
        """
        self.assertEqual(lines_of(src), ["60"])

    def test_pattern_mismatch_traps(self):
        trap_of("fn main() { for (a, b) in [1, 2] { print(a); } }", "pattern")

    def test_non_iterable_traps(self):
        trap_of("fn main() { for i in 5 { print(i); } }", "type")
        # Direct Str iteration is rejected: scalars come via chars(s).
        trap_of('fn main() { for c in "ab" { print(c); } }', "type")

    def test_defer_runs_per_iteration(self):
        src = 'fn main() { for i in 0..3 { defer print(i); } print("after"); }'
        self.assertEqual(lines_of(src), ["0", "1", "2", "after"])


class TestRanges(unittest.TestCase):
    def test_exclusive_and_inclusive(self):
        src = """
        fn main() {
            let mut a: i64 = 0;
            let mut b: i64 = 0;
            for i in 0..5 { a = a + i; }
            for i in 1..=4 { b = b + i; }
            print(a); print(b);
        }
        """
        self.assertEqual(lines_of(src), ["10", "10"])

    def test_empty_ranges(self):
        src = """
        fn main() {
            for i in 5..5 { print(i); }
            for i in 5..2 { print(i); }
            for i in 5..=4 { print(i); }
            print("done");
        }
        """
        self.assertEqual(lines_of(src), ["done"])

    def test_variable_and_expression_bounds(self):
        src = """
        fn main() {
            let lo = 2;
            let hi = 5;
            for i in lo..hi + 1 { print(i); }
            for i in -2..2 { print(i); }
        }
        """
        self.assertEqual(lines_of(src), ["2", "3", "4", "5", "-2", "-1", "0", "1"])

    def test_endpoints_evaluated_once_left_to_right(self):
        src = """
        fn trace(x: i64) -> i64 { print(x); return x; }
        fn main() {
            let mut total: i64 = 0;
            for i in trace(1)..trace(3) { total = total + i; }
            print(total);
        }
        """
        self.assertEqual(lines_of(src), ["1", "3", "3"])

    def test_inclusive_at_i64_max_terminates(self):
        # Test-before-step: no b+1 is ever computed (Q5).
        src = "fn main() { for i in 9223372036854775807..=9223372036854775807 { print(i); } }"
        self.assertEqual(lines_of(src), ["9223372036854775807"])

    def test_range_value_iterates(self):
        src = "fn main() { let r = 0..3; for i in r { print(i); } }"
        self.assertEqual(lines_of(src), ["0", "1", "2"])

    def test_bad_ranges_trap_or_parse_error(self):
        trap_of("fn main() { for i in true..3 { print(i); } }", "type")
        trap_of("fn main() { for i in 0.. { print(i); } }", "type")
        with self.assertRaises(ParseError):  # open start is slice-only syntax
            run_source("fn main() { for i in ..3 { print(i); } }")
        with self.assertRaises(ParseError):  # ranges are non-associative
            run_source("fn main() { for i in 0..5..10 { print(i); } }")
        # slices `s[a..b]` are supported (TX-SLICE byte boundaries)
        self.assertEqual(lines_of('fn main() { let s = "abc"; print(s[0..2]); }'),
                         ["ab"])


class TestChars(unittest.TestCase):
    def test_scalars_in_order_no_normalization(self):
        src = """
        fn main() {
            for c in chars("héllo") { print(c); }
            print(len(chars("é")));
        }
        """
        self.assertEqual(lines_of(src), ["h", "é", "l", "l", "o", "1"])
        # "e" + combining acute is two scalars; composed é is one.
        src2 = 'fn main() { print(len(chars("e\\u{0301}"))); }'
        self.assertEqual(lines_of(src2), ["2"])

    def test_count_and_index(self):
        src = 'fn main() { print(len(chars("héllo"))); print(chars("héllo")[1]); }'
        self.assertEqual(lines_of(src), ["5", "é"])

    def test_empty_and_method_form(self):
        src = """
        fn main() {
            for c in chars("") { print(c); }
            for c in "aé".chars() { print(c); }
            print("done");
        }
        """
        self.assertEqual(lines_of(src), ["a", "é", "done"])

    def test_chars_type_traps(self):
        trap_of("fn main() { print(chars(5)); }", "type")
        trap_of('fn main() { print(len(chars("a", "b"))); }', "arity")

    def test_scalar_matches_char_literal(self):
        src = """
        fn main() {
            for c in chars("ab") {
                match c { 'a' => print(1), _ => print(0), }
            }
        }
        """
        self.assertEqual(lines_of(src), ["1", "0"])


class TestInterpolation(unittest.TestCase):
    def test_holes_int_str_bool_exprs(self):
        src = """
        fn main() {
            let name = "Nova";
            let n: i64 = 41;
            print("hello {name}, n={n + 1}, b={true}, s={"hi"}");
        }
        """
        self.assertEqual(lines_of(src), ["hello Nova, n=42, b=true, s=hi"])

    def test_call_field_and_index_holes(self):
        src = """
        struct P { x: i64, }
        fn main() {
            let p = P { x: 3 };
            let a = [10, 20];
            let name = "Nova";
            print("len={len(name)} p={p.x} a={a[1]} s={name.len()}");
        }
        """
        self.assertEqual(lines_of(src), ["len=4 p=3 a=20 s=4"])

    def test_literal_braces_and_nested_string_hole(self):
        src = """
        fn main() {
            let y = 7;
            print("{{ok}}");
            print("{ "y={y}" }");
            print("{ "}}" }");
        }
        """
        self.assertEqual(lines_of(src), ["{ok}", "y=7", "}"])

    def test_holes_evaluate_left_to_right(self):
        src = """
        fn trace(x: i64) -> i64 { print(x); return x; }
        fn main() { print("{trace(1)}-{trace(2)}"); }
        """
        self.assertEqual(lines_of(src), ["1", "2", "1-2"])

    def test_result_is_owned_string_value(self):
        src = """
        fn main() {
            let name = "Nova";
            let text: String = "hello {name}, len={len(name)}, {{ok}}";
            print(text);
            print(len(text));
        }
        """
        self.assertEqual(lines_of(src), ["hello Nova, len=4, {ok}", "23"])

    def test_no_display_hole_traps(self):
        trap_of("fn main() { print(\"{[1, 2]}\"); }", "type")

    def test_malformed_holes_are_parse_errors(self):
        for bad in ('print("{}");', 'print("a } b");', 'print("{x:>3}");',
                    'print("{x");'):
            with self.assertRaises(ParseError, msg=bad):
                run_source(f"fn main() {{ let x = 1; {bad} }}")
        with self.assertRaises(ParseError):  # holes are not patterns
            run_source('fn main() { match "a" { "a{x}" => print(1), _ => print(0), } }')


class TestStringMutOps(unittest.TestCase):
    def test_push_str_and_len(self):
        src = """
        fn main() {
            let mut text: String = "hello";
            text.push_str("!");
            print(text);
            print(len(text));
        }
        """
        self.assertEqual(lines_of(src), ["hello!", "6"])

    def test_push_char(self):
        src = "fn main() { let mut t = \"hi\"; t.push('!'); print(t); }"
        self.assertEqual(lines_of(src), ["hi!"])
        trap_of('fn main() { let mut t = "hi"; t.push("ab"); }', "type")
        trap_of('fn main() { let mut t = "hi"; t.push(33); }', "type")

    def test_push_str_places_field_and_index(self):
        src = """
        struct P { s: String, }
        fn main() {
            let mut p = P { s: "hi" };
            p.s.push_str("!");
            print(p.s);
            let mut a = ["yo"];
            a[0].push_str("?");
            print(a[0]);
        }
        """
        self.assertEqual(lines_of(src), ["hi!", "yo?"])

    def test_push_str_needs_mutable_place(self):
        trap_of('fn main() { let t = "hi"; t.push_str("!"); }', "immutable")
        trap_of('fn main() { "hi".push_str("!"); }', "immutable")
        trap_of('fn main() { let mut t = "hi"; t.push_str(1); }', "type")
        trap_of('fn main() { let n = 5; n.push_str("!"); }', "type")

    def test_to_owned_and_to_string(self):
        src = """
        fn main() {
            let mut s: String = "héllo".to_owned();
            s.push_str("!");
            print(s);
            print(to_string(42) + "!");
        }
        """
        self.assertEqual(lines_of(src), ["héllo!", "42!"])

    def test_mut_param_string(self):
        src = """
        fn shout(mut s: String) { s.push_str("!"); print(s); }
        fn main() { shout("hi"); }
        """
        self.assertEqual(lines_of(src), ["hi!"])
        trap_of('fn shout(s: String) { s.push_str("!"); } fn main() { shout("hi"); }',
                "immutable")

    def test_interpolated_arg_and_concat_still_work(self):
        src = """
        fn main() {
            let name = "Nova";
            let mut t: String = "hello {name}";
            t.push_str(" {name}!");
            print(t);
            print("a" + "b");
        }
        """
        self.assertEqual(lines_of(src), ["hello Nova Nova!", "ab"])


if __name__ == "__main__":
    unittest.main()

"""Oracle tests: struct decl/literal/field, enum .Ctor, match (when/or/@),
plus the first10 programs that now run (02/07/08/09, and 01/06/10).

Run from <Nova>/:
    python3 -m unittest discover -s src/oracle/tests -v
"""
import os
import subprocess
import sys
import unittest
from pathlib import Path

ORACLE_DIR = Path(__file__).resolve().parents[1]      # src/oracle/
SRC_DIR = ORACLE_DIR.parent                           # src/
NOVA_ROOT = SRC_DIR.parent
FIRST10 = NOVA_ROOT / "examples" / "first10"
sys.path.insert(0, str(SRC_DIR))

from oracle import FakeWorld, ParseError, Trap, run_source  # noqa: E402

__all__ = ["TestStruct", "TestEnum", "TestMatch", "TestFirst10", "TestSeqMisc"]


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


class TestStruct(unittest.TestCase):
    def test_decl_literal_and_field_read(self):
        src = """
        struct Point { x: i64, y: i64, }
        fn main() {
            let p = Point { x: 3, y: 4 };
            print(p.x + p.y);
        }
        """
        self.assertEqual(lines_of(src), ["7"])

    def test_shorthand_field_init(self):
        src = """
        struct UserId { raw: i64, }
        fn main() {
            let raw = 1041;
            let id = UserId { raw };
            print(id.raw);
        }
        """
        self.assertEqual(lines_of(src), ["1041"])

    def test_generic_struct_decl_and_literal(self):
        src = """
        struct Box<T> { v: T, }
        fn main() {
            let b = Box<i64> { v: 3 };
            let c = Box { v: 4 };
            print(b.v + c.v);
        }
        """
        self.assertEqual(lines_of(src), ["7"])

    def test_missing_field_traps(self):
        src = "struct P { x: i64, y: i64, } fn main() { let p = P { x: 1 }; }"
        trap_of(src, "missing-field")

    def test_unknown_field_init_traps(self):
        src = "struct P { x: i64, } fn main() { let p = P { x: 1, z: 2 }; }"
        trap_of(src, "no-field")

    def test_unknown_field_read_traps(self):
        src = "struct P { x: i64, } fn main() { let p = P { x: 1 }; print(p.z); }"
        trap_of(src, "no-field")

    def test_unknown_struct_traps(self):
        # Capitalised unknown type: a dynamic unbound trap, not a misparse.
        src = "fn main() { let p = Nope { x: 1 }; }"
        trap_of(src, "unbound")

    def test_duplicate_field_init_traps(self):
        src = "struct P { x: i64, } fn main() { let p = P { x: 1, x: 2 }; }"
        trap_of(src, "duplicate-field")

    def test_field_assign_mutable(self):
        src = """
        struct P { x: i64, }
        fn main() {
            let mut p = P { x: 1 };
            p.x = p.x + 41;
            print(p.x);
        }
        """
        self.assertEqual(lines_of(src), ["42"])

    def test_field_assign_immutable_traps(self):
        src = "struct P { x: i64, } fn main() { let p = P { x: 1 }; p.x = 2; }"
        trap_of(src, "immutable")

    def test_nested_struct_field_read_and_assign(self):
        src = """
        struct Inner { x: i64, }
        struct Outer { inner: Inner, }
        fn main() {
            let mut o = Outer { inner: Inner { x: 1 } };
            o.inner.x = 9;
            print(o.inner.x);
        }
        """
        self.assertEqual(lines_of(src), ["9"])

    def test_struct_value_copy_on_bind(self):
        # Tree semantics: binding clones, so mutating q leaves p alone.
        src = """
        struct P { x: i64, }
        fn main() {
            let mut p = P { x: 1 };
            let mut q = p;
            q.x = 2;
            print(p.x);
            print(q.x);
        }
        """
        self.assertEqual(lines_of(src), ["1", "2"])

    def test_struct_equality_type_strict(self):
        src = """
        struct P { x: i64, }
        struct Q { x: i64, }
        fn main() {
            print(P { x: 1 } == P { x: 1 });
            print(P { x: 1 } != P { x: 2 });
            print(P { x: 1 } == P { x: true });
            print(P { x: 1 } == Q { x: 1 });
        }
        """
        self.assertEqual(lines_of(src), ["true", "true", "false", "false"])

    def test_struct_arg_is_value_copy(self):
        src = """
        struct P { x: i64, }
        fn bumped(p: P) -> P { return P { x: p.x + 1 }; }
        fn main() {
            let p = P { x: 1 };
            print(bumped(p).x);
            print(p.x);
        }
        """
        self.assertEqual(lines_of(src), ["2", "1"])

    def test_print_struct_no_display_traps(self):
        src = "struct P { x: i64, } fn main() { print(P { x: 1 }); }"
        trap_of(src, "type")


class TestEnum(unittest.TestCase):
    def test_dotted_ctor_and_match(self):
        src = """
        enum Shape { .Circle(i64), .Rect(i64, i64), }
        fn area(s: Shape) -> i64 {
            match s {
                .Circle(r) => r * r * 3,
                .Rect(w, h) => w * h,
            }
        }
        fn main() { print(area(.Rect(3, 4))); print(area(.Circle(5))); }
        """
        self.assertEqual(lines_of(src), ["12", "75"])

    def test_unit_variant(self):
        src = """
        enum Cmd { .Inc(i64), .Get, }
        fn apply(cmd: Cmd) -> i64 {
            match cmd {
                .Inc(n) => n,
                .Get => 0,
            }
        }
        fn main() { print(apply(.Get)); print(apply(.Inc(6))); }
        """
        self.assertEqual(lines_of(src), ["0", "6"])

    def test_struct_variant_ctor_pattern_and_field(self):
        src = """
        enum E { .Move { dx: i64, dy: i64, }, .Stay, }
        fn go(e: E) -> i64 {
            match e {
                .Move { dx, dy } => dx + dy,
                whole @ .Stay => 0,
            }
        }
        fn main() { print(go(.Move { dx: 1, dy: 2 })); print(go(.Stay)); }
        """
        self.assertEqual(lines_of(src), ["3", "0"])

    def test_ctor_arity_traps(self):
        src = "enum S { .A(i64), } fn main() { let s = .A(1, 2); }"
        trap_of(src, "arity")

    def test_generic_enum_decl(self):
        src = """
        enum Wrap<T> { .Box(T), .Empty, }
        fn get(w: Wrap<i64>) -> i64 {
            match w { .Box(v) => v, .Empty => -1, }
        }
        fn main() { print(get(.Box(4))); print(get(.Empty)); }
        """
        self.assertEqual(lines_of(src), ["4", "-1"])

    def test_enum_equality(self):
        src = """
        enum S { .A(i64), .B, }
        fn main() {
            print(.A(1) == .A(1));
            print(.A(1) != .B);
            print(.B == .B);
        }
        """
        self.assertEqual(lines_of(src), ["true", "true", "true"])

    def test_bare_option_result_ctors_dotted_patterns(self):
        src = """
        fn main() {
            match Some(21) { .Some(n) => print(n), .None => print(-1), }
            match None { .Some(n) => print(n), .None => print(-1), }
            match Ok(7) { .Ok(v) => print(v), .Err(_) => print(-1), }
            match Err("e") { .Ok(v) => print(v), .Err(_) => print(-1), }
            match .Some(8) { .Some(n) => print(n), .None => print(-1), }
        }
        """
        self.assertEqual(lines_of(src), ["21", "-1", "7", "-1", "8"])

    def test_inferred_unknown_ctor_lenient(self):
        # Documented leniency: with no expected-type tracking an
        # undeclared dotted ctor still constructs/matches by name.
        src = """
        fn main() {
            match .BrandNew(3) { .BrandNew(v) => print(v), _ => print(0), }
        }
        """
        self.assertEqual(lines_of(src), ["3"])


class TestMatch(unittest.TestCase):
    def test_literal_patterns(self):
        src = """
        fn f(x: i64) -> i64 { match x { -1 => 100, 0 => 200, n => n, } }
        fn g(s: Str) -> i64 { match s { "hi" => 1, _ => 0, } }
        fn h(b: bool) -> i64 { match b { true => 1, false => 0, } }
        fn main() {
            print(f(-1)); print(f(0)); print(f(9));
            print(g("hi")); print(g("bye"));
            print(h(true)); print(h(false));
        }
        """
        self.assertEqual(lines_of(src),
                         ["100", "200", "9", "1", "0", "1", "0"])

    def test_or_alternatives_at_arm_level(self):
        src = """
        enum E { .A(i64), .B(i64), .C, }
        fn f(e: E) -> i64 {
            match e {
                .A(n) | .B(n) => n * 10,
                .C => -1,
            }
        }
        fn main() { print(f(.A(2))); print(f(.B(3))); print(f(.C)); }
        """
        self.assertEqual(lines_of(src), ["20", "30", "-1"])

    def test_or_nested_in_ctor_pattern(self):
        src = """
        enum E { .A(i64), .B(i64), }
        enum W { .Wrap(E), }
        fn f(w: W) -> i64 {
            match w { .Wrap(.A(x) | .B(x)) => x * 10, }
        }
        fn main() { print(f(.Wrap(.A(2)))); print(f(.Wrap(.B(3)))); }
        """
        self.assertEqual(lines_of(src), ["20", "30"])

    def test_when_guard_fallthrough(self):
        src = """
        fn f(x: i64) -> i64 {
            match x {
                n when n > 10 => n,
                n when n > 0 => n * 2,
                _ => -1,
            }
        }
        fn main() { print(f(20)); print(f(5)); print(f(-3)); }
        """
        self.assertEqual(lines_of(src), ["20", "10", "-1"])

    def test_when_guard_bindings_do_not_leak(self):
        # A false guard discards the arm's bindings; the next arm binds
        # its own names afresh.
        src = """
        fn f(x: i64) -> i64 {
            match x {
                big when big > 100 => big,
                small => small + 1,
            }
        }
        fn main() { print(f(5)); }
        """
        self.assertEqual(lines_of(src), ["6"])

    def test_at_bind_whole_scrutinee(self):
        src = """
        fn f(x: Option<i64>) -> i64 {
            match x {
                s @ .Some(v) => match s { .Some(w) => w + v, .None => 0, },
                .None => -1,
            }
        }
        fn main() { print(f(Some(21))); print(f(None)); }
        """
        self.assertEqual(lines_of(src), ["42", "-1"])

    def test_wildcard_and_bind_all(self):
        src = """
        fn f(x: i64) -> i64 { match x { y => y * 2, } }
        fn g(x: i64) -> i64 { match x { _ => 7, } }
        fn main() { print(f(21)); print(g(-5)); }
        """
        self.assertEqual(lines_of(src), ["42", "7"])

    def test_non_exhaustive_traps_and_keeps_output(self):
        src = "fn main() { print(1); match 5 { 1 => print(2), } }"
        _t, lines = trap_of(src, "match-non-exhaustive")
        self.assertEqual(lines, ["1"])

    def test_guard_non_bool_traps(self):
        src = "fn main() { match 1 { n when n => print(n), _ => print(0), } }"
        trap_of(src, "type")

    def test_duplicate_binding_traps(self):
        src = """
        enum E { .P(i64, i64), }
        fn main() { match .P(1, 2) { .P(x, x) => print(x), _ => print(0), } }
        """
        trap_of(src, "duplicate-binding")

    def test_scrutinee_evaluated_once(self):
        src = """
        fn trace(x: i64) -> i64 { print(x); return x; }
        fn main() {
            match trace(3) {
                1 => print(10),
                2 => print(20),
                n when n > 0 => print(n),
                _ => print(30),
            }
        }
        """
        self.assertEqual(lines_of(src), ["3", "3"])  # trace once, arm prints n

    def test_block_arm_and_tail_value(self):
        src = """
        enum S { .A(i64), .B, }
        fn f(s: S) -> i64 {
            match s {
                .A(v) => { let d = v * 2; d + 1 },
                .B => 0,
            }
        }
        fn main() { print(f(.A(8))); print(f(.B)); }
        """
        self.assertEqual(lines_of(src), ["17", "0"])

    def test_struct_pattern_and_rest(self):
        src = """
        struct Rect { w: i64, h: i64, }
        fn area(r: Rect) -> i64 {
            match r {
                Rect { w, h } => w * h,
            }
        }
        fn width(r: Rect) -> i64 {
            match r {
                Rect { w: ww, .. } => ww,
            }
        }
        fn main() {
            print(area(Rect { w: 3, h: 4 }));
            print(width(Rect { w: 5, h: 6 }));
        }
        """
        self.assertEqual(lines_of(src), ["12", "5"])

    def test_tuple_and_unit_patterns(self):
        src = """
        fn f(p: (i64, i64)) -> i64 { match p { (a, b) => a + b, } }
        fn main() {
            print(f((3, 4)));
            match () { () => print(1), _ => print(0), }
        }
        """
        self.assertEqual(lines_of(src), ["7", "1"])

    def test_pattern_mode_parsed_and_dropped(self):
        # `move`/`&` modes are parsed and ignored (no borrow checker).
        src = """
        fn f(x: i64) -> i64 { match x { move n => n + 1, } }
        fn g(x: i64) -> i64 { match x { &n => n + 2, } }
        fn main() { print(f(1)); print(g(1)); }
        """
        self.assertEqual(lines_of(src), ["2", "3"])

    def test_ctor_pattern_arity_traps(self):
        src = """
        enum S { .A(i64), }
        fn main() { match .A(1) { .A(x, y) => print(x), _ => print(0), } }
        """
        trap_of(src, "pattern-arity")

    def test_fail_arm_and_question_propagation(self):
        src = """
        fn classify(x: i64) -> Result<i64, str> {
            match x {
                0 => fail "zero",
                n => Ok(n),
            }
        }
        fn checked(x: i64) -> Result<i64, str> {
            if x < 0 { fail "negative"; }
            Ok(x + 1)
        }
        fn main() -> Result<Unit, str> !{IoWrite} {
            match classify(0) { .Ok(_) => print(1), .Err(_) => print(-1), }
            match classify(7) { .Ok(v) => print(v), .Err(_) => print(-2), }
            let y = checked(41)?;
            print(y);
            Ok(())
        }
        """
        self.assertEqual(lines_of(src), ["-1", "7", "42"])
        # `?` on Err unwinds the enclosing fn to Err(e) (identity From).
        result = run_source("fn main() -> Result<i64, str> { "
                            "let y = Err(\"neg\")?; Ok(y) }")
        self.assertEqual(result.value.variant, "Err")
        self.assertEqual(result.value.args, ("neg",))
        # `?` does not apply to Option.
        trap_of("fn main() { let y = Some(1)?; }", "type")


class TestFirst10(unittest.TestCase):
    def run_first10(self, name, expected):
        out = (FIRST10 / f"{name}.out").read_text(encoding="utf-8")
        self.assertEqual(out.splitlines(), expected)
        result = run_source((FIRST10 / f"{name}.nova").read_text(encoding="utf-8"))
        self.assertEqual(result.exit_code, 0)
        self.assertEqual(result.world.lines, expected)

    def test_first10_02_enum_match(self):
        self.run_first10("02-enum-match", ["12", "75"])

    def test_first10_09_option_match(self):
        self.run_first10("09-option-match", ["42", "-1"])

    def test_first10_07_tensor_index(self):
        self.run_first10("07-tensor-index", ["6", "5", "6"])

    def test_first10_08_reshape_checked(self):
        self.run_first10("08-reshape-checked", ["9", "-1"])

    def test_first10_01_result_propagation(self):
        self.run_first10("01-result-propagation", ["42"])

    def test_first10_06_array_fixed(self):
        self.run_first10("06-array-fixed", ["35", "3"])

    def test_first10_10_scope_spawn_join(self):
        self.run_first10("10-scope-spawn-join", ["41"])

    def test_first10_03_loop_mutation(self):
        self.run_first10("03-loop-mutation", ["15"])

    def test_first10_04_text_len_chars(self):
        self.run_first10("04-text-len-chars", ["6", "5"])

    def test_first10_05_string_interpolation(self):
        self.run_first10("05-string-interpolation", ["hello Nova!"])

    def test_cli_first10_02(self):
        env = {**os.environ, "PYTHONPATH": str(SRC_DIR)}
        r = subprocess.run(
            [sys.executable, "-m", "oracle", str(FIRST10 / "02-enum-match.nova")],
            capture_output=True, text=True, env=env, timeout=30)
        self.assertEqual((r.returncode, r.stdout), (0, "12\n75\n"), r.stderr)


class TestSeqMisc(unittest.TestCase):
    def test_index_out_of_bounds_traps(self):
        trap_of("fn main() { let a = [1, 2]; print(a[5]); }",
                "index-out-of-bounds")
        trap_of("fn main() { let t = [[1, 2], [3, 4]]; print(t[0, 2]); }",
                "index-out-of-bounds")
        trap_of("fn main() { let a = [1, 2]; print(a[-1]); }",
                "index-out-of-bounds")

    def test_immutable_index_assign_traps(self):
        trap_of("fn main() { let a = [1, 2]; a[0] = 9; }", "immutable")

    def test_ragged_tensor_literal_traps(self):
        trap_of("fn main() { let t = [[1, 2], [3]]; }", "type")

    def test_vec_push_pop_get_len(self):
        src = """
        fn main() {
            let mut v: Vec<i64> = Vec<i64>(capacity: 2);
            v.push(10);
            print(len(v));
            print(v.get(5) == None);
            match v.get(0) { .Some(x) => print(x), .None => print(-1), }
            match v.pop() { .Some(x) => print(x), .None => print(-1), }
            match v.pop() { .Some(x) => print(x), .None => print(-1), }
        }
        """
        self.assertEqual(lines_of(src), ["1", "true", "10", "10", "-1"])

    def test_reshape_checked_tensor_target(self):
        src = """
        fn main() {
            let mut v: Vec<i64> = Vec<i64>(capacity: 4);
            v.push(1); v.push(2); v.push(3); v.push(4);
            match reshape_checked[Tensor[i64, (2, 2)]](v) {
                .Ok(t) => print(t[1, 0] + t[0, 1]),
                .Err(_) => print(-1),
            }
            let mut w: Vec<i64> = Vec<i64>(capacity: 1);
            w.push(1);
            match reshape_checked[Tensor[i64, (2, 2)]](w) {
                .Ok(_) => print(99),
                .Err(_) => print(-1),
            }
        }
        """
        self.assertEqual(lines_of(src), ["5", "-1"])

    def test_len_str_counts_utf8_bytes(self):
        # TX-LEN: len counts bytes, so "héllo" (é = 2 bytes) is 6.
        src = 'fn main() { print(len("héllo")); }'
        self.assertEqual(lines_of(src), ["6"])

    def test_parse_error_still_parse_error(self):
        with self.assertRaises(ParseError):
            run_source("fn main() { match 1 { => print(1), } }")


if __name__ == "__main__":
    unittest.main()

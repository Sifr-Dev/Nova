"""Oracle tests: trait decls, `impl Trait for Type` + inherent impl
methods, `p.method(args)` dispatch, associated types (parsed, values
ignored), and `Self` types. All generic-free: generic params/type args
and bounds parse & drop (see README limits).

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
sys.path.insert(0, str(SRC_DIR))

from oracle import FakeWorld, ParseError, Trap, run_source  # noqa: E402

__all__ = ["TestTraitsImpls", "TestMethodSemantics", "TestTraitLimits"]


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


class TestTraitsImpls(unittest.TestCase):
    def test_display_trait_drives_print_to_string_and_interpolation(self):
        # Display-ish trait (stdlib/core.nova shape): a user
        # `to_display(self) -> Str` impl is consulted by print,
        # to_string, and interpolation holes.
        src = """
        pub trait Display { fn to_display(self) -> Str !{}; }
        struct Rect { w: i64, h: i64, }
        impl Display for Rect {
            fn to_display(self) -> Str { return "rect!"; }
        }
        fn main() {
            let r = Rect { w: 3, h: 4 };
            print(r.to_display());
            print(r);
            print(to_string(r));
            print("r={r}");
        }
        """
        self.assertEqual(lines_of(src), ["rect!", "rect!", "rect!", "r=rect!"])

    def test_print_without_display_impl_still_traps(self):
        src = "struct P { x: i64, } fn main() { print(P { x: 1 }); }"
        trap_of(src, "type")

    def test_trait_decl_alone_gives_no_method(self):
        src = """
        trait Display { fn to_display(self) -> Str; }
        struct Rect { w: i64, }
        fn main() { let r = Rect { w: 1 }; print(r.to_display()); }
        """
        trap_of(src, "type")

    def test_inherent_impl_area(self):
        src = """
        struct Rect { w: i64, h: i64, }
        impl Rect { pub fn area(&self) -> i64 { return self.w * self.h; } }
        fn main() {
            let r = Rect { w: 3, h: 4 };
            print(r.area());
            print(Rect { w: 2, h: 5 }.area());
        }
        """
        self.assertEqual(lines_of(src), ["12", "10"])

    def test_trait_impl_dispatch_by_concrete_type(self):
        src = """
        trait Shape { fn area(&self) -> i64; }
        struct Rect { w: i64, h: i64, }
        struct Circle { r: i64, }
        impl Shape for Rect { fn area(&self) -> i64 { return self.w * self.h; } }
        impl Shape for Circle { fn area(&self) -> i64 { return self.r * self.r * 3; } }
        fn via(s: Shape) -> i64 { return s.area(); }
        fn main() {
            print(via(Rect { w: 3, h: 4 }));
            print(via(Circle { r: 5 }));
        }
        """
        self.assertEqual(lines_of(src), ["12", "75"])

    def test_method_with_args_and_self_chain(self):
        src = """
        struct Rect { w: i64, h: i64, }
        impl Rect {
            fn area(&self) -> i64 { return self.w * self.h; }
            fn scaled(&self, k: i64) -> i64 { return self.area() * k; }
        }
        fn main() { let r = Rect { w: 3, h: 4 }; print(r.scaled(2)); }
        """
        self.assertEqual(lines_of(src), ["24"])

    def test_associated_type_declared_and_bound_values_ignored(self):
        src = """
        trait Container {
            type Item;
            const CAP: i64 = 16;
            fn get(&self) -> Self::Item;
        }
        struct Box { v: i64, }
        impl Container for Box where Box: Container {
            type Item = i64;
            fn get(&self) -> Self::Item { return self.v; }
        }
        fn main() { let b = Box { v: 41 }; print(b.get() + 1); }
        """
        self.assertEqual(lines_of(src), ["42"])

    def test_self_return_type_and_chaining(self):
        src = """
        struct Counter { x: i64, }
        impl Counter {
            fn inc(&mut self) -> Self {
                self.x = self.x + 1;
                return Counter { x: self.x };
            }
        }
        fn main() {
            let mut c = Counter { x: 40 };
            print(c.inc().x);
            print(c.x);
            print(c.inc().inc().x);
        }
        """
        self.assertEqual(lines_of(src), ["41", "41", "43"])

    def test_supertrait_bound_list_parsed_and_dropped(self):
        # No conformance checking in the oracle: `Shape: Named` parses,
        # and `area` dispatches without any `Named` impl.
        src = """
        trait Named { fn name(&self) -> Str; }
        trait Shape: Named { fn area(&self) -> i64; }
        struct Rect { w: i64, h: i64, }
        impl Shape for Rect { fn area(&self) -> i64 { return self.w * self.h; } }
        fn main() { print(Rect { w: 3, h: 4 }.area()); }
        """
        self.assertEqual(lines_of(src), ["12"])

    def test_enum_inherent_method(self):
        src = """
        enum E { .A(i64), .B, }
        impl E {
            fn get(&self) -> i64 {
                match self { .A(v) => v, .B => -1, }
            }
        }
        fn main() { print(.A(41).get() + 1); print(.B.get()); }
        """
        self.assertEqual(lines_of(src), ["42", "-1"])


class TestMethodSemantics(unittest.TestCase):
    def test_mut_self_field_write_and_whole_self_reassign(self):
        src = """
        struct Counter { x: i64, }
        impl Counter {
            fn bump(&mut self) -> i64 { self.x = self.x + 1; return self.x; }
            fn reset(&mut self) { self = Counter { x: 0 }; }
        }
        fn main() {
            let mut c = Counter { x: 41 };
            print(c.bump());
            print(c.x);
            c.reset();
            print(c.x);
        }
        """
        self.assertEqual(lines_of(src), ["42", "42", "0"])

    def test_mut_self_on_immutable_binding_traps(self):
        src = """
        struct Counter { x: i64, }
        impl Counter { fn bump(&mut self) -> i64 { self.x = self.x + 1; return self.x; } }
        fn main() { let c = Counter { x: 1 }; print(c.bump()); }
        """
        trap_of(src, "immutable")

    def test_ref_self_field_write_traps(self):
        src = """
        struct Counter { x: i64, }
        impl Counter { fn set(&self) { self.x = 9; } }
        fn main() { let mut c = Counter { x: 1 }; c.set(); }
        """
        trap_of(src, "immutable")

    def test_unknown_method_traps(self):
        src = "struct Rect { w: i64, } fn main() { print(Rect { w: 1 }.nope()); }"
        trap_of(src, "type")

    def test_method_missing_on_receiver_type_traps(self):
        src = """
        struct Rect { w: i64, h: i64, }
        struct Circle { r: i64, }
        impl Rect { fn area(&self) -> i64 { return self.w * self.h; } }
        fn main() { print(Circle { r: 5 }.area()); }
        """
        trap_of(src, "type")

    def test_method_wrong_arity_traps_after_args_evaluated(self):
        world = FakeWorld()
        src = """
        struct Rect { w: i64, h: i64, }
        impl Rect { fn area(&self) -> i64 { return self.w * self.h; } }
        fn trace(x: i64) -> i64 { print(x); return x; }
        fn main() { let r = Rect { w: 3, h: 4 }; print(r.area(trace(9))); }
        """
        with self.assertRaises(Trap) as cm:
            run_source(src, world=world)
        self.assertEqual(cm.exception.kind, "arity")
        self.assertEqual(world.lines, ["9"])  # arg side effect precedes arity

    def test_duplicate_method_traps(self):
        src = """
        struct Rect { w: i64, }
        impl Rect { fn area(&self) -> i64 { return self.w; } }
        impl Rect { fn area(&self) -> i64 { return self.w * 2; } }
        fn main() { }
        """
        trap_of(src, "duplicate-method")

    def test_duplicate_trait_impl_traps(self):
        src = """
        trait Shape { fn area(&self) -> i64; }
        struct Rect { w: i64, }
        impl Shape for Rect { fn area(&self) -> i64 { return self.w; } }
        impl Shape for Rect { fn area(&self) -> i64 { return self.w; } }
        fn main() { }
        """
        trap_of(src, "duplicate-impl")

    def test_to_display_must_return_str(self):
        src = """
        trait Display { fn to_display(self) -> Str; }
        struct Rect { w: i64, }
        impl Display for Rect { fn to_display(self) -> Str { return self.w; } }
        fn main() { print(Rect { w: 1 }); }
        """
        trap_of(src, "type")

    def test_method_result_is_value_copy(self):
        # Returning a field/whole value crosses the clone boundary, so a
        # later `&mut` call on the result cannot alias the original.
        src = """
        struct Counter { x: i64, }
        impl Counter {
            fn clone_x(&self) -> Counter { return Counter { x: self.x }; }
            fn bump(&mut self) -> i64 { self.x = self.x + 1; return self.x; }
        }
        fn main() {
            let mut c = Counter { x: 1 };
            let mut d = c.clone_x();
            print(d.bump());
            print(c.x);
        }
        """
        self.assertEqual(lines_of(src), ["2", "1"])


class TestTraitLimits(unittest.TestCase):
    def test_dyn_type_annotation_parses_dispatch_is_concrete(self):
        # Limit pin: `dyn Trait` as a *type* is parsed & dropped; there
        # is no erasure/vtable -- calls dispatch on the concrete value.
        src = """
        trait Shape { fn area(&self) -> i64; }
        struct Rect { w: i64, h: i64, }
        impl Shape for Rect { fn area(&self) -> i64 { return self.w * self.h; } }
        fn via(s: dyn Shape) -> i64 { return s.area(); }
        fn main() {
            let d: dyn Shape = Rect { w: 2, h: 5 };
            print(d.area());
            print(via(Rect { w: 3, h: 4 }));
        }
        """
        self.assertEqual(lines_of(src), ["10", "12"])

    def test_dyn_cast_forms_parse_and_dispatch(self):
        # `as dyn Trait` upcasts (DY-DYN/DY-CAST) parse and evaluate:
        # dispatch goes through the single trait to the concrete impl.
        # Full cast semantics live in test_dynamic_closures_timers.py.
        src = """
        trait Shape { fn area(&self) -> i64; }
        struct Rect { w: i64, h: i64, }
        impl Shape for Rect { fn area(&self) -> i64 { return self.w * self.h; } }
        fn main() {
            let r = Rect { w: 1, h: 2 };
            let d: dyn Shape = r as dyn Shape;
            print(d.area());
        }
        """
        self.assertEqual(lines_of(src), ["2"])

    def test_trait_fn_with_default_body_is_parse_error(self):
        src = "trait T { fn m(&self) -> i64 { return 1; } }"
        with self.assertRaises(ParseError):
            run_source(src)

    def test_cli_traits_example(self):
        env = {**os.environ, "PYTHONPATH": str(SRC_DIR)}
        r = subprocess.run(
            [sys.executable, "-m", "oracle",
             str(ORACLE_DIR / "examples" / "traits.nova")],
            capture_output=True, text=True, env=env, timeout=30)
        self.assertEqual((r.returncode, r.stdout), (0, "rect\n12\n"), r.stderr)


if __name__ == "__main__":
    unittest.main()

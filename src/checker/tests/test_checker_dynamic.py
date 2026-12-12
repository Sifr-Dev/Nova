"""Checker tests for the dynamic surface (spec/dynamic.md DY-*), pipe
closures (spec/parallel.md), square fn generics / Succ index terms
(spec/indexed.md), `comptime fn` + `reflect<T>`, type aliases, and the
`wcet[...]` fn attribute (spec/timers.md TC-V).

Run from <Nova>/:
    PYTHONPATH=src python3 -m unittest checker.tests.test_checker_dynamic -v
"""
import sys
import unittest
from pathlib import Path

CHECKER_DIR = Path(__file__).resolve().parents[1]
SRC_DIR = CHECKER_DIR.parent
sys.path.insert(0, str(SRC_DIR))

from checker import check_source


def codes(source):
    return [d.code for d in check_source(source)]


def diags(source):
    return check_source(source)


class TestCasts(unittest.TestCase):
    def test_numeric_as(self):
        src = """
        fn f(n: i64) -> i64 !{} { return n as u8 as i64; }
        fn main() -> i64 !{} { return f(3); }
        """
        # chained casts are diagnosed; single numeric conversion is fine
        self.assertIn("E-DYN008", codes(src))
        src = "fn f(n: i64) -> i64 !{} { return n as u8; }"
        self.assertEqual(diags(src), [])

    def test_plain_as_downcast_rejected(self):
        src = """
        struct Rect { w: i64 }
        fn main() {
            let e: Erased = Rect { w: 3 }.erased();
            let r: Rect = e as Rect;
            print(r.w);
        }
        """
        self.assertIn("E-DYN007", codes(src))

    def test_cast_on_concrete_source_rejected(self):
        src = """
        struct Rect { w: i64 }
        fn main() {
            let rect = Rect { w: 3 };
            if rect is Rect { print(1); } else { print(0); }
        }
        """
        self.assertIn("E-DYN008", codes(src))

    def test_as_question_and_bang_roundtrip(self):
        src = """
        struct Rect { w: i64 }
        struct Circle { r: i64 }
        fn main() !{panic, IoWrite} {
            let e: Erased = Rect { w: 3 }.erased();
            if e is Rect { print(1); } else { print(0); }
            match e as? Rect {
                .Some(r) => print(r.w),
                .None => print(0),
            }
            let c: Erased = Circle { r: 7 }.erased();
            match c as? Rect {
                .Some(_) => print(1),
                .None => print(0),
            }
            let moved: Erased = Circle { r: 7 }.erased();
            let circle = moved as! Circle;
            print(circle.r);
        }
        """
        self.assertEqual(diags(src), [])

    def test_as_bang_requires_panic_effect(self):
        src = """
        struct Rect { w: i64 }
        fn main() !{} {
            let e: Erased = Rect { w: 3 }.erased();
            let r = e as! Rect;
            print(r.w);
        }
        """
        ds = diags(src)
        self.assertTrue(any(d.code == "MISSING_EFFECT"
                            and "panic" in d.message for d in ds), ds)

    def test_unsafe_cast_rejected(self):
        src = """
        struct Rect { w: i64 }
        fn main() {
            let e: Erased = Rect { w: 3 }.erased();
            let r = unsafe_cast<Rect>(e);
            print(r.w);
        }
        """
        self.assertIn("E-DYN011", codes(src))
        src = src.replace("unsafe_cast<Rect>(e)", "e unsafe_cast Rect")
        self.assertIn("E-DYN011", codes(src))

    def test_plain_as_erased_rejected(self):
        src = """
        struct Rect { w: i64 }
        fn main() {
            let rect = Rect { w: 3 };
            let e = rect as Erased;
            print(1);
        }
        """
        self.assertIn("E-DYN003", codes(src))


class TestErasedAndDyn(unittest.TestCase):
    def test_erased_field_rejected(self):
        src = """
        struct Rect { w: i64 }
        fn main() {
            let e: Erased = Rect { w: 3 }.erased();
            print(e.w);
        }
        """
        self.assertIn("E-DYN005", codes(src))

    def test_implicit_erasure_rejected(self):
        src = """
        struct Rect { w: i64 }
        fn main() {
            let rect = Rect { w: 3 };
            let e: Erased = rect;
            print(1);
        }
        """
        self.assertIn("E-DYN003", codes(src))

    def test_owned_erasure_of_borrowed_rejected(self):
        src = """
        struct Borrowed { s: Str }
        fn leak(s: Str) {
            let b = Borrowed { s: s };
            let e = b.erased();
            print(1);
        }
        fn main() { leak("hi"); }
        """
        self.assertIn("E-DYN009", codes(src))

    def test_borrowed_erased_ok(self):
        src = """
        struct Rect { w: i64 }
        fn main() {
            let rect = Rect { w: 3 };
            let view: &Erased = (&rect).erased();
            match view as? &Rect {
                .Some(r) => print(r.w),
                .None => print(0),
            }
        }
        """
        self.assertEqual(diags(src), [])

    def test_dyn_dispatch_and_downcast(self):
        src = """
        trait Shape { fn area(&self) -> i64; }
        struct Rect { w: i64, h: i64 }
        struct Circle { r: i64 }
        impl Shape for Rect {
            fn area(&self) -> i64 { return self.w * self.h; }
        }
        impl Shape for Circle {
            fn area(&self) -> i64 { return self.r * self.r * 3; }
        }
        fn main() {
            let rect = Rect { w: 3, h: 4 };
            let d: &dyn Shape = &rect as dyn Shape;
            print(d.area());
            if d is Rect { print(1); } else { print(0); }
            match d as? &Circle {
                .Some(c) => print(c.r),
                .None => print(12),
            }
            let owned: dyn Shape = Rect { w: 2, h: 5 } as dyn Shape;
            print(owned.area());
            match owned as? Rect {
                .Some(r) => print(r.w + r.h),
                .None => print(0),
            }
        }
        """
        self.assertEqual(diags(src), [])

    def test_implicit_dyn_rejected(self):
        src = """
        trait Shape { fn area(&self) -> i64; }
        struct Rect { w: i64, h: i64 }
        impl Shape for Rect {
            fn area(&self) -> i64 { return self.w * self.h; }
        }
        fn main() {
            let rect = Rect { w: 3, h: 4 };
            let d: dyn Shape = rect;
            print(d.area());
        }
        """
        self.assertIn("E-DYN006", codes(src))

    def test_dyn_assoc_trait_rejected(self):
        src = """
        trait Container {
            type Item;
            fn get(&self) -> Self::Item;
        }
        fn take(c: &dyn Container) {}
        fn main() { print(1); }
        """
        self.assertIn("E-DYN005", codes(src))

    def test_dyn_multi_trait_rejected(self):
        src = """
        trait Shape { fn area(&self) -> i64; }
        trait Named { fn name(&self) -> Str; }
        fn main() {
            let d: dyn Shape + Named = 1;
            print(1);
        }
        """
        self.assertIn("E-DYN004", codes(src))

    def test_dyn_unknown_method_rejected(self):
        src = """
        trait Shape { fn area(&self) -> i64; }
        struct Rect { w: i64 }
        impl Shape for Rect {
            fn area(&self) -> i64 { return self.w; }
        }
        fn main() {
            let d: dyn Shape = Rect { w: 3 } as dyn Shape;
            print(d.w);
        }
        """
        self.assertIn("E-DYN005", codes(src))

    def test_typeid_forms(self):
        src = """
        struct Rect { w: i64 }
        struct Circle { r: i64 }
        type RectAlias = Rect;
        fn main() {
            let e: Erased = Rect { w: 1 }.erased();
            if e.type_id() == type_id<Rect>() { print(1); } else { print(0); }
            if e.type_id() == type_id<RectAlias>() { print(1); } else { print(0); }
            if type_id<Rect>() != type_id<Circle>() { print(1); } else { print(0); }
        }
        """
        self.assertEqual(diags(src), [])

    def test_typeid_generic_spelling_rejected(self):
        src = """
        struct Rect { w: i64 }
        fn main() {
            let id: TypeId<Rect> = type_id<Rect>();
            print(1);
        }
        """
        self.assertIn("E-DYN012", codes(src))


class TestComptimeReflect(unittest.TestCase):
    def test_comptime_reflect_ok(self):
        src = """
        struct Rect { w: i64, h: i64 }
        comptime fn is_rect[T]() -> Bool {
            return type_id<T>() == type_id<Rect>();
        }
        comptime fn rect_name() -> Str {
            return reflect<Rect>().name;
        }
        fn main() {
            if is_rect<Rect>() { print(1); } else { print(0); }
            if is_rect<i64>() { print(1); } else { print(0); }
            let n: Str = rect_name();
            print(len(n));
        }
        """
        self.assertEqual(diags(src), [])

    def test_runtime_reflect_rejected(self):
        src = """
        struct Rect { w: i64 }
        fn main() {
            let n = reflect<Rect>().name;
            print(len(n));
        }
        """
        self.assertIn("E-DYN010", codes(src))

    def test_type_alias_reserved_name(self):
        src = """
        type Erased = i64;
        fn main() { print(1); }
        """
        self.assertIn("E-DYN002", codes(src))


class TestPipeClosures(unittest.TestCase):
    def test_trailing_par_closure(self):
        src = """
        fn main() -> Result<Unit, str> !{alloc, ThreadSpawn, sync} {
            let via_closure = par_map(on: [1, 2, 3], budget: 2) { |x| Ok(x + 1) };
            let offset = 10;
            let captured = par_map(on: [1, 2, 3], budget: 2) { |x| Ok(x + offset) };
            Ok(())
        }
        """
        self.assertEqual(diags(src), [])

    def test_nested_par_trailing_closure(self):
        src = """
        fn inner(x: i64) -> Result<List<i64>, str> !{alloc, ThreadSpawn, sync} {
            par_map(on: [1, 2], budget: 1) { |y| Ok(y * x) }
        }
        fn main() -> Result<Unit, str> !{alloc, ThreadSpawn, sync} {
            let nested = par_map(on: [10, 20], budget: 1, inner);
            Ok(())
        }
        """
        self.assertEqual(diags(src), [])

    def test_standalone_closure_value(self):
        src = """
        fn main() -> i64 !{} {
            let g = |x: i64| x + 1;
            return g(41);
        }
        """
        self.assertEqual(diags(src), [])

    def test_par_closure_mutating_capture_rejected(self):
        src = """
        fn main() -> Result<Unit, str> !{alloc, ThreadSpawn, sync} {
            let mut hits: i64 = 0;
            let ys = par_map(on: [1, 2, 3], budget: 2) { |x| hits = hits + 1; Ok(x) };
            Ok(())
        }
        """
        self.assertIn("TYPE_MISMATCH", codes(src))

    def test_par_closure_ask_rejected(self):
        src = """
        enum M { .Get, }
        fn h(state: i64, msg: M) -> Result<(i64, Option<i64>), str> !{alloc} {
            match msg { .Get => Ok((state, Some(state))), }
        }
        fn main() -> Result<Unit, str> !{ThreadSpawn, sync, alloc} {
            scope {
                let counter = spawn_actor(capacity: 8, init: 0, h) ?;
                let ys = par_map(on: [1, 2, 3], budget: 2) { |x| ask(&counter, .Get) };
                stop(&counter);
            }
            Ok(())
        }
        """
        self.assertIn("TYPE_MISMATCH", codes(src))

    def test_par_closure_effect_rejected(self):
        src = """
        fn main() -> Result<Unit, str> !{alloc, ThreadSpawn, sync, IoWrite} {
            let ys = par_map(on: [1, 2, 3], budget: 2) { |x| print(x); Ok(x) };
            Ok(())
        }
        """
        self.assertIn("TYPE_MISMATCH", codes(src))


class TestSquareGenericsAndSucc(unittest.TestCase):
    def test_square_fn_generics_and_succ(self):
        src = """
        fn head[T, N: Nat](a: &Array[T, Succ(N)]) -> T {
            return a[0];
        }
        fn main() {
            let a: Array[i64, 3] = [7, 8, 9];
            print(head(&a));
            let c: Array[i64, 4] = cons(6, a);
            print(len(c));
            let t: Array[i64, 3] = tail(c);
            print(t[0]);
            print(t[2]);
        }
        """
        self.assertEqual(diags(src), [])

    def test_comptime_nat_match_exhaustive(self):
        src = """
        comptime fn is_zero[N: Nat]() -> Bool {
            match N { .Zero => true, .Succ(_) => false, }
        }
        """
        self.assertEqual(diags(src), [])
        src = """
        comptime fn is_succ[N: Nat]() -> Bool {
            match N { .Succ(_) => true, }
        }
        """
        self.assertIn("NON_EXHAUSTIVE_MATCH", codes(src))

    def test_runtime_nat_match_rejected(self):
        src = """
        fn classify[N: Nat](a: Array[i64, N]) -> i64 {
            match N {
                .Zero => 0,
                .Succ(_) => len(a),
            }
        }
        fn main() { print(0); }
        """
        self.assertNotEqual(diags(src), [])


class TestWcet(unittest.TestCase):
    def test_wcet_tiers_ok(self):
        src = """
        fn leaf(x: i64) -> i64 wcet[Declared(budget: Duration::millis_const(2))] !{} {
            return x + 1;
        }
        fn caller(x: i64) -> i64 wcet[Declared(budget: Duration::millis_const(5))] !{} {
            let a = leaf(x);
            let b = leaf(a);
            return b;
        }
        fn verified_sum() -> i64 wcet[Verified(budget: Duration::millis_const(3))] !{} {
            let mut s: i64 = 0;
            for i in 0..8 { s = s + i; }
            return s;
        }
        """
        self.assertEqual(diags(src), [])

    def test_wcet_recursion_rejected(self):
        src = """
        fn f(n: i64) -> i64 wcet[Verified(budget: Duration::millis_const(3))] !{} {
            if n <= 0 { return 0; }
            return f(n - 1) + 1;
        }
        """
        self.assertIn("WCET_CYCLE", codes(src))


class TestSpawnBorrowCapture(unittest.TestCase):
    def test_spawn_capture_with_retained_borrow_rejected(self):
        src = """
        fn run() -> Result<i64, AllocError> !{alloc, ThreadSpawn, Suspend, sync} {
            scope {
                let buf = alloc[ScopeArena] Vec<u8>(capacity: 4)?;
                let held = &buf;
                let t = spawn { buf.len() as i64 };
                return Ok(t.join() + held.len() as i64);
            }
        }
        """
        self.assertIn("BORROW_CONFLICT", codes(src))


if __name__ == "__main__":
    unittest.main()

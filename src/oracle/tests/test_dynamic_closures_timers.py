"""Oracle tests: dynamic erasure/casts (DY-*), pipe closures + trailing
par/retry/every forms, numeric `as` conversions, square/Succ generic
tolerance, and wcet[...] attributes — the engine-consistency oracle gaps
(a)-(e). Target conformance fixtures run to their goldens here.

Run from <Nova>/:
    python3 -m unittest discover -s src/oracle/tests -v
"""
import sys
import unittest
from pathlib import Path

ORACLE_DIR = Path(__file__).resolve().parents[1]      # src/oracle/
SRC_DIR = ORACLE_DIR.parent                           # src/
REPO = ORACLE_DIR.parents[1]                          # Nova/
sys.path.insert(0, str(SRC_DIR))

from oracle import FakeWorld, Trap, run_source  # noqa: E402
from oracle.interpreter import Interpreter  # noqa: E402
from oracle.parser import parse  # noqa: E402

__all__ = ["TestDynamicCasts", "TestPipeClosures", "TestNumericAs",
           "TestIndexedGenerics", "TestWcetAndTimers", "TestTargetFixtures"]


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


def fixture_src(fid):
    return (REPO / "conformance" / "legal" / f"{fid}.nova") \
        .read_text(encoding="utf-8-sig")


def fixture_golden(fid):
    return (REPO / "conformance" / "golden" / f"{fid}.out") \
        .read_text(encoding="utf-8").splitlines()


def run_entry(fid, fn=None, args=()):
    interp = Interpreter()
    interp.load(parse(fixture_src(fid)))
    if fn is None:
        # run_source equivalent through main
        return run_source(fixture_src(fid)).world.lines
    interp.call_function(fn, list(args))
    return interp.world.lines


SHAPES = """
trait Shape { fn area(&self) -> i64; }
struct Rect { w: i64, h: i64, }
struct Circle { r: i64, }
impl Shape for Rect { fn area(&self) -> i64 { return self.w * self.h; } }
impl Shape for Circle { fn area(&self) -> i64 { return self.r * self.r * 3; } }
"""


class TestDynamicCasts(unittest.TestCase):
    def test_erased_roundtrip_is_asquestion_asbang(self):
        src = SHAPES + """
        fn main() {
            let e: Erased = Rect { w: 3, h: 4 }.erased();
            if e is Rect { print(1); } else { print(0); }
            if e is Circle { print(1); } else { print(0); }
            match e as? Rect {
                .Some(r) => print(r.w * r.h),
                .None => print(0),
            }
            let rect = Rect { w: 3, h: 9 };
            let view: &Erased = (&rect).erased();
            match view as? &Rect {
                .Some(r) => print(r.w),
                .None => print(0),
            }
            let moved: Erased = Circle { r: 7 }.erased();
            let circle = moved as! Circle;
            print(circle.r);
        }
        """
        self.assertEqual(lines_of(src), ["1", "0", "12", "3", "7"])

    def test_as_bang_mismatch_traps_cast_error(self):
        src = SHAPES + """
        fn main() !{panic} {
            let e: Erased = Circle { r: 7 }.erased();
            let r = e as! Rect;
            print(r.w);
        }
        """
        t, lines = trap_of(src, "cast-error")
        self.assertIn("CastError", str(t))
        self.assertEqual(lines, [])  # never a wrong-typed value

    def test_unsafe_cast_unavailable(self):
        src = SHAPES + """
        fn main() {
            let e: Erased = Rect { w: 3, h: 4 }.erased();
            let r = unsafe_cast<Rect>(e);
            print(r.w);
        }
        """
        trap_of(src, "cast-error")

    def test_plain_as_never_downcasts(self):
        src = SHAPES + """
        fn main() {
            let e: Erased = Rect { w: 3, h: 4 }.erased();
            let r = e as Rect;
            print(r.w);
        }
        """
        trap_of(src, "cast-error")

    def test_is_on_concrete_source_traps(self):
        src = SHAPES + """
        fn main() {
            let r = Rect { w: 3, h: 4 };
            if r is Rect { print(1); } else { print(0); }
        }
        """
        trap_of(src, "cast-error")

    def test_erased_surface_is_type_id_and_casts_only(self):
        field_src = SHAPES + """
        fn main() {
            let e: Erased = Rect { w: 3, h: 4 }.erased();
            print(e.w);
        }
        """
        trap_of(field_src, "type")
        eq_src = SHAPES + """
        fn main() {
            let e: Erased = Rect { w: 3, h: 4 }.erased();
            if e == e { print(1); }
        }
        """
        trap_of(eq_src, "type")

    def test_dyn_single_trait_dispatch_and_surface(self):
        src = SHAPES + """
        fn main() {
            let d: &dyn Shape = &Rect { w: 3, h: 4 } as dyn Shape;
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
        self.assertEqual(lines_of(src), ["12", "1", "12", "10", "7"])

    def test_dyn_field_access_traps(self):
        src = SHAPES + """
        fn main() {
            let d: dyn Shape = Rect { w: 2, h: 5 } as dyn Shape;
            print(d.w);
        }
        """
        trap_of(src, "type")

    def test_dyn_plain_as_cross_cast_traps(self):
        src = """
        trait Shape { fn area(&self) -> i64; }
        trait Named { fn name(&self) -> Str; }
        struct Rect { w: i64, h: i64, }
        impl Shape for Rect { fn area(&self) -> i64 { return self.w * self.h; } }
        impl Named for Rect { fn name(&self) -> Str { return "r"; } }
        fn main() {
            let d: dyn Shape = Rect { w: 2, h: 3 } as dyn Shape;
            let n = d as dyn Named;
            print(n.name());
        }
        """
        trap_of(src, "cast-error")

    def test_type_id_nominal_identity_and_alias(self):
        src = """
        struct Rect { w: i64, }
        struct Circle { r: i64, }
        type RectAlias = Rect;
        fn main() {
            let e: Erased = Rect { w: 1 }.erased();
            if e.type_id() == type_id<Rect>() { print(1); } else { print(0); }
            if e.type_id() == type_id<RectAlias>() { print(1); } else { print(0); }
            if type_id<Rect>() != type_id<Circle>() { print(1); } else { print(0); }
            if type_id<Result<i64, str>>() != type_id<Result<u8, str>>() {
                print(1);
            } else { print(0); }
        }
        """
        self.assertEqual(lines_of(src), ["1", "1", "1", "1"])

    def test_comptime_reflect_static_only(self):
        src = """
        struct Rect { w: i64, h: i64, }
        comptime fn is_rect[T]() -> bool {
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
        self.assertEqual(lines_of(src), ["1", "0", "4"])

    def test_reflect_at_runtime_traps(self):
        src = """
        struct Rect { w: i64, }
        fn main() {
            let n = reflect<Rect>().name;
            print(len(n));
        }
        """
        trap_of(src, "type")

    def test_erased_redeclare_traps_at_load(self):
        src = """
        struct Erased { x: i64, }
        fn main() { print(1); }
        """
        trap_of(src, "type")


class TestPipeClosures(unittest.TestCase):
    def test_par_map_trailing_closure_and_capture(self):
        src = """
        fn main() -> Result<i64, str> !{} {
            let offset = 10;
            let via = par_map(on: [1, 2, 3], budget: 2) { |x| Ok(x + offset) }?;
            print(via[0] + via[2]);
            return Ok(0);
        }
        """
        self.assertEqual(lines_of(src), ["24"])

    def test_par_reduce_trailing_closure_canonical_tree(self):
        # leaves [100, 10, 1, 2]: combine(combine(100,10), combine(1,2))
        # = 90 - (-1) = 91 (canonical tree, not a fold).
        src = """
        fn main() -> Result<i64, str> !{} {
            let r = par_reduce(on: [10, 1, 2], init: 100, budget: 2)
                { |a, b| Ok(a - b) }?;
            print(r);
            return Ok(0);
        }
        """
        self.assertEqual(lines_of(src), ["91"])

    def test_nested_par_map_progress(self):
        src = """
        fn inner(x: i64) -> Result<Array<i64>, str> !{alloc, ThreadSpawn, sync} {
            par_map(on: [1, 2], budget: 1) { |y| Ok(y * x) }
        }
        fn main() -> Result<i64, str> !{alloc, ThreadSpawn, sync} {
            let nested = par_map(on: [10, 20], budget: 1, inner)?;
            print(nested[0][1] + nested[1][0]);
            return Ok(0);
        }
        """
        self.assertEqual(lines_of(src), ["40"])

    def test_closure_value_call_and_return_boundary(self):
        # `return` inside a closure body exits the closure, not main.
        src = """
        fn main() {
            let f = |x| { if x > 0 { return x * 2; } return -1; };
            print(f(21));
            print(f(-5));
        }
        """
        self.assertEqual(lines_of(src), ["42", "-1"])

    def test_par_map_followed_by_match_brace_still_parses(self):
        # A bare `{` after par_map(...) is the match brace, not a
        # trailing body (only the pipe form is trailing for par_*).
        src = """
        fn square(x: i64) -> Result<i64, str> !{} { Ok(x * x) }
        fn main() {
            match par_map(on: [2, 3], budget: 1, square) {
                .Ok(xs) => print(xs[1]),
                .Err(_) => print(-1),
            }
        }
        """
        self.assertEqual(lines_of(src), ["9"])


class TestNumericAs(unittest.TestCase):
    def test_as_i64_conversion(self):
        src = """
        fn total() -> Result<i64, str> !{} {
            let mut buf = Vec<i64>(capacity: 8);
            buf.push(3);
            buf.push(4);
            return Ok(buf.len() as i64);
        }
        fn main() { print(total()?); }
        """
        self.assertEqual(lines_of(src), ["2"])

    def test_numeric_as_traps_out_of_range(self):
        trap_of("fn main() { print(300 as u8); }\n", "overflow")
        trap_of("fn main() { print(-1 as u8); }\n", "overflow")
        self.assertEqual(
            lines_of("fn main() { print(255 as u8); print(-5 as i64); }\n"),
            ["255", "-5"])


class TestIndexedGenerics(unittest.TestCase):
    def test_square_generic_fn_params_parse(self):
        src = """
        fn twice[T](x: i64) -> i64 { return x + x; }
        fn main() { print(twice<i64>(21)); }
        """
        self.assertEqual(lines_of(src), ["42"])

    def test_succ_type_term_and_cons_tail_builtins(self):
        src = """
        fn head<T, N: Nat>(a: &Array[T, Succ(N)]) -> T { return a[0]; }
        fn main() {
            let a: Array[i64, 3] = [7, 8, 9];
            print(head(&a));
            let c: Array[i64, 4] = cons(6, a);
            print(len(c));
            let t: Array[i64, 3] = tail(c);
            print(t[0] + t[2]);
        }
        """
        self.assertEqual(lines_of(src), ["7", "4", "16"])


class TestWcetAndTimers(unittest.TestCase):
    def test_wcet_attribute_parses_and_is_dropped(self):
        src = """
        fn leaf(x: i64) -> i64 wcet[Declared(budget: Duration::millis_const(2))] !{} {
            return x + 1;
        }
        fn main() { print(leaf(41)); }
        """
        self.assertEqual(lines_of(src), ["42"])

    def test_retry_block_and_pipe_forms(self):
        block_src = """
        fn main() -> Result<i64, str> !{ClockRead} {
            let c = Cell<i64>(0);
            let budget = RetryBudget::new(3, Duration::millis_const(1000),
                Backoff::Fixed(Duration::millis_const(10)))?;
            let r = retry(budget: budget) {
                let k = c.get() + 1;
                c.set(k);
                if k < 3 { return Err(AttemptsErr.Io); }
                return Ok(7);
            };
            match r {
                .Ok(v) => print(v),
                _ => print(-1),
            }
            return Ok(0);
        }
        """
        self.assertEqual(lines_of(block_src), ["7"])
        pipe_src = block_src.replace(
            "retry(budget: budget) {", "retry(budget: budget) { |attempt|")
        self.assertEqual(lines_of(pipe_src), ["7"])

    def test_retry_exhaustion_returns_failed(self):
        src = """
        fn main() -> Result<i64, str> !{ClockRead} {
            let budget = RetryBudget::new(2, Duration::millis_const(1000),
                Backoff::Fixed(Duration::millis_const(10)))?;
            let r = retry(budget: budget) { return Err(AttemptsErr.Io); };
            match r {
                .Err(.Failed(_)) => print("failed"),
                _ => print("unexpected"),
            }
            return Ok(0);
        }
        """
        self.assertEqual(lines_of(src), ["failed"])


class TestTargetFixtures(unittest.TestCase):
    """Run the engine-consistency oracle-gap fixtures to their goldens."""

    def test_dynamic_fixtures(self):
        for fid in ("dynamic_comptime_reflect", "dynamic_typeid",
                    "dynamic_dyn_trait", "dynamic_erased_roundtrip"):
            with self.subTest(fid=fid):
                self.assertEqual(run_entry(fid), fixture_golden(fid))

    def test_dynamic_as_bang_panics_traps(self):
        with self.assertRaises(Trap) as cm:
            run_source(fixture_src("dynamic_as_bang_panics"))
        self.assertEqual(cm.exception.kind, "cast-error")
        self.assertEqual(cm.exception.exit_code, 101)

    def test_indexed_successor_fixture(self):
        self.assertEqual(run_entry("indexed_successor"),
                         fixture_golden("indexed_successor"))

    def test_timer_periodic_fixtures(self):
        for fid in ("TIMER-legal-04-periodic-skip-and-coalesce",
                    "TIMER-legal-05-periodic-catchup-and-fail"):
            with self.subTest(fid=fid):
                self.assertEqual(run_entry(fid, "run"), fixture_golden(fid))

    def test_timer_retry_fixture(self):
        fid = "TIMER-legal-03-timeout-retry-budget"
        self.assertEqual(run_entry(fid, "run"), fixture_golden(fid))

    def test_timer_wcet_fixture_values(self):
        interp = Interpreter()
        interp.load(parse(fixture_src("TIMER-legal-07-wcet-tiers")))
        self.assertEqual(interp.call_function("caller", [40]), 42)
        self.assertEqual(interp.call_function("verified_sum", []), 28)

    def test_par_accept_stage_fixtures_run(self):
        for fid in ("par-nested-helping-progress",
                    "par-trailing-closure-form"):
            with self.subTest(fid=fid):
                # accept-stage (no golden): main runs cleanly (its tail
                # `let` yields Unit in this subset)
                interp = Interpreter()
                interp.load(parse(fixture_src(fid)))
                self.assertIsNone(interp.call_function("main", []))

    def test_alloc_accept_stage_fixtures_parse(self):
        # ALLOC-01/02/04 are manifest stage=accept with no main/golden:
        # the oracle-parse question is the consistency surface; the
        # `as i64` conversions inside them parse (see TestNumericAs for
        # the runtime conversion semantics).
        for fid in ("ALLOC-legal-01-scope-arena",
                    "ALLOC-legal-02-task-promote-join",
                    "ALLOC-legal-04-sealed-publish"):
            with self.subTest(fid=fid):
                self.assertTrue(parse(fixture_src(fid)))


if __name__ == "__main__":
    unittest.main()

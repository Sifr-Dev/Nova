"""Oracle tests: actors (bounded mailbox, spec/actors.md), path expressions
(`Type::assoc`, builtin Duration), slices/Bytes (TX-SLICE), and the
sequential-canonical par_map/par_reduce host forms.

Run from <Nova>/:
    python3 -m unittest discover -s src/oracle/tests -v
"""
import sys
import unittest
from pathlib import Path

ORACLE_DIR = Path(__file__).resolve().parents[1]      # src/oracle/
SRC_DIR = ORACLE_DIR.parent                           # src/
REPO = SRC_DIR.parent                                 # <Nova>/
sys.path.insert(0, str(SRC_DIR))

from oracle import FakeWorld, Trap, run_source

__all__ = [
    "TestActorsConformance",
    "TestActorsMailbox",
    "TestParMapReduce",
    "TestPathExprs",
    "TestSlicesBytes",
]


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


_COUNTER = """
enum CM { .Inc(i64), .Get, }
fn counter(state: i64, msg: CM) -> Result<(i64, Option<i64>), str> !{alloc} {
    match msg {
        .Inc(n) => Ok((state + n, None)),
        .Get => Ok((state, Some(state))),
    }
}
"""


class TestActorsMailbox(unittest.TestCase):
    def test_post_send_ask_order(self):
        src = """
        enum Msg { .Push(str), .Get, }
        fn h(state: str, msg: Msg) -> Result<(str, Option<str>), str> !{alloc} {
            match msg {
                .Push(s) => Ok((state + s, None)),
                .Get => Ok((state, Some(state))),
            }
        }
        fn main() -> Result<Unit, str> !{ThreadSpawn, sync, alloc} {
            scope {
                let a = spawn_actor(capacity: 8, init: "", h) ?;
                post(&a, .Push("a")) ?;
                send(&a, .Push("b")) ?;
                let t = ask(&a, .Get) ?;
                print(t);
                stop(&a);
            }
        }
        """
        self.assertEqual(lines_of(src), ["ab"])  # per-sender FIFO (actors.md S3)

    def test_method_forms(self):
        src = _COUNTER + """
        fn main() -> Result<Unit, str> !{ThreadSpawn, sync, alloc} {
            scope {
                let a = spawn_actor(capacity: 4, init: 0, counter) ?;
                a.post(.Inc(2)) ?;
                a.send(.Inc(3)) ?;
                print(a.ask(.Get) ?);
                a.stop();
            }
        }
        """
        self.assertEqual(lines_of(src), ["5"])

    def test_mailbox_full_post_nonblocking(self):
        # Handler is occupied by .Block (sleep); send(Record(1)) blocks until
        # .Block is dequeued, then Record(1) fills the single pending slot, so
        # post(Record(2)) fails fast with .MailboxFull and is dropped: the
        # final ask sees only Record(1) applied.
        src = """
        enum M { .Block, .Record(i64), .Get, }
        fn h(state: i64, msg: M) -> Result<(i64, Option<i64>), str> !{alloc, Suspend} {
            match msg {
                .Block => { sleep(10); Ok((state, None)) },
                .Record(n) => Ok((state + n, None)),
                .Get => Ok((state, Some(state))),
            }
        }
        fn main() -> Result<Unit, str> !{ThreadSpawn, sync, alloc, Suspend} {
            scope {
                let a = spawn_actor(capacity: 1, init: 0, h) ?;
                post(&a, .Block) ?;
                send(&a, .Record(1)) ?;
                match post(&a, .Record(2)) {
                    .Ok(_) => print("second-ok"),
                    .Err(.MailboxFull) => print("full"),
                    .Err(_) => print("other"),
                }
                print(ask(&a, .Get) ?);
                stop(&a);
            }
        }
        """
        self.assertEqual(lines_of(src), ["full", "1"])

    def test_send_blocks_under_backpressure(self):
        # A concurrent send(Record(2)) cannot return while the mailbox is
        # full; it lands after Record(1) is dequeued, so the ask sees 1+2.
        src = """
        enum M { .Block, .Record(i64), .Get, }
        fn h(state: i64, msg: M) -> Result<(i64, Option<i64>), str> !{alloc, Suspend} {
            match msg {
                .Block => { sleep(10); Ok((state, None)) },
                .Record(n) => Ok((state + n, None)),
                .Get => Ok((state, Some(state))),
            }
        }
        fn main() -> Result<Unit, str> !{ThreadSpawn, sync, alloc, Suspend} {
            scope {
                let a = spawn_actor(capacity: 1, init: 0, h) ?;
                post(&a, .Block) ?;
                send(&a, .Record(1)) ?;
                let sender = spawn {
                    match send(&a, .Record(2)) {
                        .Ok(_) => print("sent2"),
                        .Err(_) => print("senderr"),
                    }
                    0
                };
                print(sender.join());
                print(ask(&a, .Get) ?);
                stop(&a);
            }
        }
        """
        self.assertEqual(lines_of(src), ["sent2", "0", "3"])

    def test_ask_no_reply_actor_stays_alive(self):
        src = """
        enum M { .Inc(i64), .Get, }
        fn h(state: i64, msg: M) -> Result<(i64, Option<i64>), str> !{alloc} {
            match msg {
                .Inc(n) => Ok((state + n, None)),
                .Get => Ok((state, None)),
            }
        }
        fn main() -> Result<Unit, str> !{ThreadSpawn, sync, alloc} {
            scope {
                let a = spawn_actor(capacity: 4, init: 0, h) ?;
                match ask(&a, .Get) {
                    .Err(.NoReply) => print("noreply"),
                    .Err(_) => print("stopped"),
                    .Ok(_) => print("ok"),
                }
                post(&a, .Inc(5)) ?;
                match ask(&a, .Get) {
                    .Err(.NoReply) => print("noreply2"),
                    .Err(_) => print("stopped2"),
                    .Ok(_) => print("ok2"),
                }
                stop(&a);
            }
        }
        """
        self.assertEqual(lines_of(src), ["noreply", "noreply2"])

    def test_stop_semantics(self):
        # ask queued before stop wakes Stopped; stop is idempotent; every
        # later op is an immediate Err(.Stopped) (never blocks, never
        # .MailboxFull).
        src = _COUNTER + """
        fn main() -> Result<Unit, str> !{ThreadSpawn, sync, alloc, Suspend} {
            scope {
                let a = spawn_actor(capacity: 4, init: 0, counter) ?;
                let asker = spawn {
                    match ask(&a, .Get) {
                        .Ok(_) => print("ask-ok"),
                        .Err(.Stopped) => print("ask-stopped"),
                        .Err(_) => print("ask-other"),
                    }
                    0
                };
                sleep(0);
                stop(&a);
                stop(&a);
                print(asker.join());
                match post(&a, .Inc(1)) {
                    .Ok(_) => print("post-ok"),
                    .Err(.Stopped) => print("post-stopped"),
                    .Err(_) => print("post-other"),
                }
                match send(&a, .Inc(1)) {
                    .Ok(_) => print("send-ok"),
                    .Err(.Stopped) => print("send-stopped"),
                    .Err(_) => print("send-other"),
                }
                match ask(&a, .Get) {
                    .Err(.Stopped) => print("late-stopped"),
                    .Err(_) => print("late-other"),
                    .Ok(_) => print("late-ok"),
                }
            }
        }
        """
        self.assertEqual(lines_of(src),
                         ["ask-stopped", "0", "post-stopped",
                          "send-stopped", "late-stopped"])

    def test_handler_failure_failed_then_stopped(self):
        # asker of the failing message and queued askers get .Failed(e);
        # operations started after the failure get .Stopped (never .Failed).
        src = """
        enum M { .Block, .Inc(i64), .Boom, .Get, }
        fn h(state: i64, msg: M) -> Result<(i64, Option<i64>), str> !{alloc} {
            match msg {
                .Block => Ok((state, None)),
                .Inc(n) => Ok((state + n, None)),
                .Boom => fail "kaboom",
                .Get => Ok((state, Some(state))),
            }
        }
        fn main() -> Result<Unit, str> !{ThreadSpawn, sync, alloc} {
            scope {
                let a = spawn_actor(capacity: 8, init: 0, h) ?;
                match ask(&a, .Boom) {
                    .Err(.Failed(m)) => print(m),
                    .Err(_) => print("other"),
                    .Ok(_) => print("ok"),
                }
                match ask(&a, .Get) {
                    .Err(.Failed(_)) => print("failed"),
                    .Err(.Stopped) => print("stopped"),
                    .Err(_) => print("other2"),
                    .Ok(_) => print("ok2"),
                }
                let b = spawn_actor(capacity: 8, init: 0, h) ?;
                post(&b, .Block) ?;
                post(&b, .Inc(1)) ?;
                post(&b, .Boom) ?;
                match ask(&b, .Get) {
                    .Err(.Failed(m)) => print(m),
                    .Err(_) => print("q-other"),
                    .Ok(_) => print("q-ok"),
                }
                match post(&b, .Inc(1)) {
                    .Err(.Stopped) => print("post-stopped"),
                    .Err(_) => print("post-other"),
                    .Ok(_) => print("post-ok"),
                }
                stop(&a);
                stop(&b);
            }
        }
        """
        self.assertEqual(lines_of(src),
                         ["kaboom", "stopped", "kaboom", "post-stopped"])

    def test_handler_trap_is_not_failure(self):
        # A trap in the handler is exit 101 (div0), never Err(.Failed).
        src = """
        enum M { .Boom, .Get, }
        fn h(state: i64, msg: M) -> Result<(i64, Option<i64>), str> !{alloc} {
            match msg {
                .Boom => Ok((1 / 0, None)),
                .Get => Ok((state, Some(state))),
            }
        }
        fn main() -> Result<Unit, str> !{ThreadSpawn, sync, alloc} {
            scope {
                let a = spawn_actor(capacity: 4, init: 0, h) ?;
                print("before");
                print(ask(&a, .Boom) ?);
                print("after");
            }
        }
        """
        _t, lines = trap_of(src, "div0")
        self.assertEqual(lines, ["before"])

    def test_scope_exit_stops_actors(self):
        # A standing ask is woken with .Stopped by scope exit (actors stop
        # before the scope joins its tasks), so the scope completes.
        src = _COUNTER + """
        fn main() -> Result<Unit, str> !{ThreadSpawn, sync, alloc, Suspend} {
            scope {
                let a = spawn_actor(capacity: 4, init: 0, counter) ?;
                let t = spawn {
                    match ask(&a, .Get) {
                        .Err(.Stopped) => print("stopped"),
                        .Err(_) => print("other"),
                        .Ok(_) => print("ok"),
                    }
                    0
                };
                sleep(0);
                print("body-end");
            }
            print("after-scope");
        }
        """
        self.assertEqual(lines_of(src), ["body-end", "stopped", "after-scope"])

    def test_spawn_actor_validation(self):
        trap_of("fn main() { let a = spawn_actor(capacity: 1, init: 0, main); }",
                "actor-outside-scope")
        trap_of(_COUNTER + """
        fn main() { scope { let a = spawn_actor(capacity: 0, init: 0, counter); } }
        """, "capacity")
        trap_of(_COUNTER + """
        fn main() { scope { let a = spawn_actor(capacity: "x", init: 0, counter); } }
        """, "type")
        trap_of(_COUNTER + """
        fn main() { scope { let a = spawn_actor(capacity: 1, init: 0, nope); } }
        """, "unbound")


class TestActorsConformance(unittest.TestCase):
    """Run the legal actors-* fixtures as-is.  AL02/AL03 describe harness
    latches/concurrent senders that are not in the fixture code: AL02's
    Record(1) therefore sees a full mailbox as .Block is still pending and
    main returns Err(.MailboxFull); AL03's ask sees 1 (harness Record(2)
    absent).  Both still run to completion without traps."""

    def _run_fixture(self, name):
        src = (REPO / "conformance" / "legal" / f"{name}.nova").read_text(
            encoding="utf-8")
        return run_source(src)

    def test_actors_fixtures_run(self):
        for name in ("actors-post-send-ask-order", "actors-ask-no-reply",
                     "actors-handler-uses-par-map",
                     "actors-send-blocks-backpressure",
                     "actors-ask-failure-pending", "actors-stop-semantics"):
            with self.subTest(name=name):
                result = self._run_fixture(name)
                self.assertEqual(result.exit_code, 0)
                self.assertEqual(result.world.lines, [])
                self.assertIsNone(result.value)  # main fell off the end

    def test_actor_mailbox_full_fixture_returns_err(self):
        result = self._run_fixture("actors-mailbox-full-post")
        self.assertEqual(result.exit_code, 0)
        self.assertEqual(result.world.lines, [])
        # value is Result Err(.MailboxFull) from the `?` on Record(1): the
        # harness latch that would dequeue .Block first is not in the fixture.
        variant = result.value.variant
        self.assertEqual(variant, "Err")
        self.assertEqual(result.value.args[0].variant, "MailboxFull")


class TestPathExprs(unittest.TestCase):
    def test_duration_ctors_and_methods(self):
        src = """
        fn main() {
            let d = Duration::millis_const(100);
            print(d.as_millis());
            print(d.as_nanos());
            print(d == Duration::from_millis(100) ?);
            print(Duration::from_nanos(1500000) ?.as_millis());
            print(Duration::ZERO.is_zero());
            match Duration::from_millis(-1) {
                .Err(.Overflow) => print("overflow"),
                .Ok(_) => print("ok"),
            }
            match Duration::from_nanos(-5) {
                .Err(.Overflow) => print("overflow2"),
                .Ok(_) => print("ok2"),
            }
        }
        """
        self.assertEqual(lines_of(src),
                         ["100", "100000000", "true", "1", "true",
                          "overflow", "overflow2"])

    def test_duration_millis_const_validation(self):
        trap_of("fn main() { print(Duration::millis_const(-1).as_millis()); }",
                "value")
        trap_of("fn main() { print(Duration::millis_const(9223372036854775807).as_millis()); }",
                "overflow")
        trap_of('fn main() { print(Duration::millis_const("x").as_millis()); }',
                "type")

    def test_duration_sleep_and_neq_int(self):
        src = """
        fn main() !{ThreadSpawn, Suspend} {
            scope {
                let h = spawn { sleep(Duration::millis_const(5)); print("slow"); 0 };
                print("host");
            }
        }
        """
        self.assertEqual(lines_of(src), ["host", "slow"])
        trap_of("fn main() { print(Duration::millis_const(1) == 1); }", "type")

    def test_int_consts_and_range(self):
        src = """
        fn main() {
            print(i64::MAX);
            print(i64::MIN);
            for i in 0..=i64::MAX { print(1); break; }
        }
        """
        self.assertEqual(lines_of(src), ["9223372036854775807",
                                         "-9223372036854775808", "1"])

    def test_impl_associated_fn_and_qualified_ctor(self):
        src = """
        struct UserId { raw: i64, }
        enum E { .Fixed(i64), .Unit, .Pair(i64), }
        impl UserId {
            fn mint(raw: i64) -> Option<UserId> !{} {
                if raw < 0 { return .None; }
                return .Some(UserId { raw: raw });
            }
            fn value(&self) -> i64 !{} { return self.raw; }
        }
        fn main() {
            match UserId::mint(41) {
                .Some(id) => print(id.value() + 1000),
                .None => print(-1),
            }
            match UserId::mint(-7) {
                .Some(_) => print(1041),
                .None => print(-1),
            }
            match E::Fixed(3) { .Fixed(v) => print(v), _ => print(0), }
            match E::Pair(4) { .Pair(v) => print(v), _ => print(0), }
            match E::Unit { .Unit => print("unit"), _ => print("x"), }
            match E.Unit { .Unit => print("dotted"), _ => print("y"), }
        }
        """
        self.assertEqual(lines_of(src), ["1041", "-1", "3", "4", "unit", "dotted"])

    def test_module_path_fn(self):
        src = """
        fn helper(x: i64) -> i64 !{} { return x * 2; }
        fn main() { print(modx::inner::helper(21)); }
        """
        self.assertEqual(lines_of(src), ["42"])

    def test_unsupported_paths_trap(self):
        trap_of("fn main() { print(Timer::after(Duration::millis_const(1))); }",
                "type")
        trap_of("fn main() { print(Duration::nope(1)); }", "type")
        trap_of("fn main() { let d = Duration::nope; }", "type")


class TestSlicesBytes(unittest.TestCase):
    def _golden(self, name):
        out = REPO / "conformance" / "golden" / f"{name}.out"
        return out.read_text(encoding="utf-8").splitlines() if out.is_file() else []

    def test_text_fixtures_match_golden(self):
        for name in ("text_bytes", "text_len_slice", "text_owned_borrowed"):
            with self.subTest(name=name):
                src = (REPO / "conformance" / "legal" / f"{name}.nova").read_text(
                    encoding="utf-8")
                result = run_source(src)
                self.assertEqual(result.world.lines, self._golden(name))

    def test_text_slice_mid_scalar_panics_fixture(self):
        src = (REPO / "conformance" / "legal"
               / "text_slice_mid_scalar_panics.nova").read_text(encoding="utf-8")
        _t, lines = trap_of(src, "slice-boundary")
        self.assertEqual(lines, self._golden("text_slice_mid_scalar_panics"))

    def test_open_ended_and_inclusive_slices(self):
        src = """
        fn main() {
            let s: Str = "héllo";
            print(s[1..3]);
            print(s[..1]);
            print(s[3..]);
            print(s[0..=0]);
            print(len(s[1..1]));
            print(s[..]);
        }
        """
        self.assertEqual(lines_of(src), ["é", "h", "llo", "h", "0", "héllo"])

    def test_sequence_slices(self):
        src = """
        fn main() {
            let a = [10, 20, 30, 40];
            print(len(a[1..3]));
            print(a[1..3][1]);
            let mut v: Vec<i64> = Vec<i64>(capacity: 4);
            v.push(1); v.push(2); v.push(3);
            print(len(v[1..]));
            print(v[..2][0]);
            let t = (7, 8, 9);
            print(len(t[1..3]));
            print(len(t[0..1]));
        }
        """
        self.assertEqual(lines_of(src), ["2", "30", "2", "1", "2", "1"])

    def test_slice_bounds_traps(self):
        trap_of('fn main() { let s = "abc"; print(s[0..99]); }',
                "index-out-of-bounds")
        trap_of('fn main() { let s = "abc"; print(s[2..1]); }',
                "index-out-of-bounds")
        trap_of('fn main() { let s = "héllo"; print(s[0..2]); }',
                "slice-boundary")
        trap_of('fn main() { let s = "abc"; print(s[3]); }', "type")
        trap_of('fn main() { let mut s = "abc"; s[0..2] = "x"; }', "type")

    def test_bytes_ops(self):
        src = """
        fn main() {
            let mut b: Bytes = b"hi";
            print(len(b));
            print(b[1]);
            b[0] = 72;
            b.push(33);
            print(len(b));
            print(b[0]);
            print(b[2]);
            print(len(b[0..2]));
            print(bytes_of("hé")[0]);
            match from_utf8(b"hi") { .Ok(s) => print(s), .Err(_) => print("bad"), }
            match from_utf8(b"\\xff") { .Ok(_) => print("ok"), .Err(_) => print("invalid"), }
        }
        """
        self.assertEqual(lines_of(src),
                         ["2", "105", "3", "72", "33", "2", "104", "hi", "invalid"])

    def test_bytes_slice_splits_scalar_and_traps(self):
        # Any byte boundary may be sliced for Bytes (TX-SLICE).
        src = """
        fn main() {
            let b = bytes_of("é");
            print(len(b[0..1]));
            print(b[0..1][0]);
        }
        """
        self.assertEqual(lines_of(src), ["1", "195"])
        trap_of('fn main() { let mut b = b"hi"; b[0] = 300; }', "value")
        trap_of('fn main() { print(from_utf8("hi")); }', "type")


class TestParMapReduce(unittest.TestCase):
    def test_canonical_tree_is_not_a_fold(self):
        src = """
        fn sub(a: i64, b: i64) -> Result<i64, str> !{} { Ok(a - b) }
        fn main() {
            print(par_reduce(on: [10, 20, 30], init: 100, budget: 2, sub) ?);
            print(par_reduce(on: [10, 20, 30, 40, 50], init: 0, budget: 3, sub) ?);
            print(par_reduce(on: [], init: 7, sub) ?);
        }
        """
        self.assertEqual(lines_of(src), ["100", "-30", "7"])

    def test_par_map_order_and_lowest_error(self):
        src = """
        fn square(x: i64) -> Result<i64, str> !{} { Ok(x * x) }
        fn fail_some(x: i64) -> Result<i64, str> !{} {
            match x {
                3 => fail "e3",
                6 => fail "e6",
                _ => Ok(x),
            }
        }
        fn main() {
            let xs = par_map(on: [1, 2, 3, 4], budget: 2, square) ?;
            print(xs[0] + xs[3]);
            match par_map(on: [1, 2, 3, 4, 5, 6], budget: 4, fail_some) {
                .Err(e) => print(e),
                .Ok(_) => print("ok"),
            }
        }
        """
        self.assertEqual(lines_of(src), ["17", "e3"])

    def test_par_budget_validated_before_invocations(self):
        src = """
        fn square(x: i64) -> Result<i64, str> !{} { print("called"); Ok(x * x) }
        fn main() { print(par_map(on: [1], budget: 0, square) ?); }
        """
        _t, lines = trap_of(src, "value")
        self.assertEqual(lines, [])  # element fn never invoked


if __name__ == "__main__":
    unittest.main()

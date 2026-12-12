"""Checker tests for the oracle-supported constructs it previously
rejected: `a::b::f(..)` path calls (builtin Duration/Timer/RetryBudget
associations, impl associated fns, qualified enum ctors), trailing-
block timeout/retry/every calls, slices `x[a..b]`, the actor stdlib
(spawn_actor/post/send/ask/stop), and the timer/text builtins they
need (Timer/Watchdog methods, now/sleep(Duration), from_utf8/chars).

Run from <Nova>/:
    PYTHONPATH=src python3 -m unittest checker.tests.test_checker_oracle_constructs -v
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


class TestPathExprs(unittest.TestCase):
    def test_duration_ctors_and_path_values(self):
        src = """
        fn main() !{IoWrite} {
            let d = Duration::millis_const(100);
            print(d.as_millis());
            print(Duration::ZERO.is_zero());
            print(i64::MAX);
            match Duration::from_millis(5) {
                .Ok(v) => print(v.as_millis()),
                .Err(_) => print(-1),
            }
        }
        """
        self.assertEqual(diags(src), [])

    def test_duration_millis_const_negative_const_rejected(self):
        src = "fn main() { let d = Duration::millis_const(-1); }"
        self.assertIn("TYPE_MISMATCH", codes(src))

    def test_impl_associated_fn_and_module_path(self):
        src = """
        struct UserId { raw: i64 }
        impl UserId {
            fn mint(raw: i64) -> Option<UserId> !{} {
                if raw < 0 { return .None; }
                return .Some(UserId { raw: raw });
            }
        }
        fn helper(x: i64) -> i64 !{} { return x * 2; }
        fn main() !{IoWrite} {
            match UserId::mint(41) {
                .Some(_) => print(helper(1)),
                .None => print(-1),
            }
            print(modx::inner::helper(21));
        }
        """
        self.assertEqual(diags(src), [])

    def test_impl_associated_fn_ok(self):
        src = """
        struct UserId { raw: i64 }
        impl UserId {
            fn mint(raw: i64) -> Option<UserId> !{} {
                if raw < 0 { return .None; }
                return .Some(UserId { raw: raw });
            }
            fn value(&self) -> i64 !{} { return self.raw; }
        }
        fn main() -> i64 !{} {
            match UserId::mint(41) {
                .Some(id) => id.value(),
                .None => -1,
            }
        }
        """
        self.assertEqual(diags(src), [])

    def test_unknown_path_call_rejected(self):
        src = "fn main() { print(Duration::nope(1)); }"
        self.assertIn("UNKNOWN_NAME", codes(src))
        src = "fn main() { let d = Deadline::from_wall(1); }"
        self.assertIn("UNKNOWN_NAME", codes(src))


class TestTrailingBlocks(unittest.TestCase):
    def test_timeout_ok(self):
        src = """
        fn run() -> Result<i64, TimeError> !{ClockRead, Suspend, IoWrite} {
            let r = timeout(Duration::millis_const(10)) {
                return sleep(Duration::millis_const(1));
            };
            match r {
                .Ok(_) => print("ok"),
                .Err(_) => print("err"),
            }
            Ok(0)
        }
        """
        self.assertEqual(diags(src), [])

    def test_retry_ok(self):
        src = """
        fn run() -> Result<i64, str> !{ClockRead, IoWrite} {
            let budget = RetryBudget::new(2, Duration::millis_const(100),
                Backoff::Fixed(Duration::millis_const(1))) ?;
            let r = retry(budget: budget) { return Err("x"); };
            match r {
                .Ok(v) => print(v),
                .Err(.Failed(e)) => print(e),
                .Err(_) => print("e"),
            }
            Ok(0)
        }
        """
        self.assertEqual(diags(src), [])

    def test_every_ok_with_tick(self):
        src = """
        fn run() -> i64 !{ClockRead, Suspend, IoWrite} {
            let a = every(start: now(),
                period: Duration::millis_const(10),
                policy: .SkipMissed) { |tick|
                print(tick.index);
                return Ok(());
            };
            0
        }
        """
        self.assertEqual(diags(src), [])

    def test_every_missing_policy_rejected(self):
        src = """
        fn run() -> i64 !{ClockRead, Suspend} {
            let a = every(start: now(), period: Duration::millis_const(10)) {
                return Ok(());
            };
            0
        }
        """
        self.assertIn("ARITY", codes(src))

    def test_retry_zero_attempts_rejected(self):
        src = """
        fn run() -> i64 !{ClockRead} {
            let budget = RetryBudget::new(0, Duration::millis_const(100),
                Backoff::Fixed(Duration::millis_const(1)));
            0
        }
        """
        self.assertIn("TYPE_MISMATCH", codes(src))

    def test_timeout_requires_clock_effect(self):
        src = """
        fn run() -> i64 !{} {
            let r = timeout(Duration::millis_const(10)) { return Ok(1); };
            0
        }
        """
        ds = diags(src)
        self.assertTrue(any(d.code == "MISSING_EFFECT"
                            and "ClockRead" in d.message for d in ds), ds)


class TestSlices(unittest.TestCase):
    def test_str_and_bytes_slices(self):
        src = """
        fn main() !{IoWrite} {
            let s: Str = "héllo";
            let part: Str = s[1..3];
            print(part);
            let b: Bytes = b"hi";
            print(len(b[0..1]));
            print(s[..1]);
            print(s[3..]);
        }
        """
        self.assertEqual(diags(src), [])

    def test_slice_var_endpoint_ok(self):
        src = """
        fn main() !{IoWrite} {
            let s: Str = "héllo";
            let end: i64 = 2;
            print(s[0..end]);
        }
        """
        self.assertEqual(diags(src), [])

    def test_slice_const_mid_scalar_rejected(self):
        src = 'fn main() { let s: Str = "héllo"; print(s[0..2]); }'
        self.assertIn("TYPE_MISMATCH", codes(src))
        src = 'fn main() { print("héllo"[0..2]); }'
        self.assertIn("TYPE_MISMATCH", codes(src))

    def test_str_int_index_rejected(self):
        src = 'fn main() { let s: Str = "héllo"; print(s[1]); }'
        self.assertIn("TYPE_MISMATCH", codes(src))

    def test_range_for_loop(self):
        src = """
        fn main() -> i64 !{} {
            let mut s: i64 = 0;
            for i in 0..3 { s = s + i; }
            s
        }
        """
        self.assertEqual(diags(src), [])


class TestActors(unittest.TestCase):
    PRELUDE = """
    enum M { .Inc(i64), .Get, }
    fn h(state: i64, msg: M) -> Result<(i64, Option<i64>), str> !{alloc} {
        match msg {
            .Inc(n) => Ok((state + n, None)),
            .Get => Ok((state, Some(state))),
        }
    }
    fn main() -> Result<Unit, str> !{ThreadSpawn, sync, alloc, Suspend} {
        scope {
            %s
        }
        Ok(())
    }
    """

    def _with_body(self, body):
        return self.PRELUDE % body

    def test_actor_ops_and_result_types(self):
        src = self._with_body("""
            let a = spawn_actor(capacity: 4, init: 0, h) ?;
            post(&a, .Inc(1)) ?;
            send(&a, .Inc(2)) ?;
            let v: Result<i64, AskError<str>> = ask(&a, .Get);
            let p: Result<Unit, PostError> = post(&a, .Inc(3));
            a.post(.Inc(4)) ?;
            stop(&a);
        """)
        self.assertEqual(diags(src), [])

    def test_spawn_outside_scope_rejected(self):
        src = """
        enum M { .Get, }
        fn h(state: i64, msg: M) -> Result<(i64, Option<i64>), str> !{alloc} {
            match msg { .Get => Ok((state, Some(state))), }
        }
        fn main() -> Result<Unit, str> !{ThreadSpawn, alloc} {
            let a = spawn_actor(capacity: 4, init: 0, h) ?;
            Ok(())
        }
        """
        self.assertIn("TYPE_MISMATCH", codes(src))

    def test_capacity_zero_and_nonconst_rejected(self):
        zero = self._with_body(
            "let a = spawn_actor(capacity: 0, init: 0, h) ?;")
        self.assertIn("TYPE_MISMATCH", codes(zero))
        nonconst = self._with_body("""
            let cap: i64 = 4;
            let a = spawn_actor(capacity: cap, init: 0, h) ?;
        """)
        self.assertIn("TYPE_MISMATCH", codes(nonconst))

    def test_ask_wrong_message_type_rejected(self):
        src = self._with_body("""
            let a = spawn_actor(capacity: 4, init: 0, h) ?;
            let wrong = ask(&a, "hello");
        """)
        self.assertIn("TYPE_MISMATCH", codes(src))

    def test_unknown_handler_rejected(self):
        src = self._with_body(
            "let a = spawn_actor(capacity: 4, init: 0, nope) ?;")
        self.assertIn("UNKNOWN_NAME", codes(src))


class TestTimersAndTextBuiltins(unittest.TestCase):
    def test_timer_lifecycle_ok(self):
        src = """
        fn run() -> Result<i64, TimerError> !{ClockRead, Suspend, IoWrite} {
            scope {
                let t = Timer::after(Duration::millis_const(10))?;
                let t = t.rearm(Duration::millis_const(20))?;
                let r = t.wait();
                r?;
                print("fired");
            }
            Ok(0)
        }
        """
        self.assertEqual(diags(src), [])

    def test_use_after_disarm_rejected(self):
        src = """
        fn run() -> Result<i64, TimerError> !{ClockRead, Suspend} {
            scope {
                let t = Timer::after(Duration::millis_const(10))?;
                t.disarm();
                let r = t.wait();
            }
            Ok(0)
        }
        """
        self.assertIn("TYPE_MISMATCH", codes(src))

    def test_watchdog_ok(self):
        src = """
        fn run() -> Result<i64, WatchdogError> !{ClockRead, IoWrite} {
            let mut wd = watchdog(slot: SLOT_0,
                                  timeout: Duration::millis_const(10))?;
            advance_fake_clock(Duration::millis_const(20));
            let r = wd.feed();
            match r {
                .Err(_) => print("rejected"),
                .Ok(_) => print("unexpected"),
            }
            wd.disarm();
            Ok(0)
        }
        """
        self.assertEqual(diags(src), [])

    def test_instant_plus_rejected(self):
        src = """
        fn run() -> Instant !{ClockRead} {
            let t = now() + Duration::millis_const(10);
            return t;
        }
        """
        self.assertIn("TYPE_MISMATCH", codes(src))

    def test_text_builtins(self):
        src = """
        fn main() !{IoWrite, alloc} {
            let b: Bytes = b"hi";
            match from_utf8(b) {
                .Ok(s) => print(s),
                .Err(_) => print("invalid"),
            }
            let s: Str = "héllo";
            let mut n: i64 = 0;
            for c in chars(s) { n = n + 1; }
            print(n);
            let owned = s.to_owned();
            print(owned);
            let copy: Bytes = bytes_of(s);
            print(len(copy));
        }
        """
        self.assertEqual(diags(src), [])

    def test_string_push_str(self):
        src = """
        fn main() !{IoWrite, alloc} {
            let mut s: String = "héllo".to_owned();
            let view: Str = s[1..3];
            print(view);
            s.push_str("!");
            print(s);
        }
        """
        self.assertEqual(diags(src), [])


if __name__ == "__main__":
    unittest.main()

"""Oracle Model B tests: scope/spawn/join, fair select, bounded chan,
shield cancellation checkpoints, LIFO defer, Suspend parse-drop.

The interpreter drives src/runtime/scheduler.py deterministically, so
every interleaving below is exact and reproducible (no wall clock).

Run from <Nova>/:
    python3 -m unittest discover -s src/oracle/tests -v
"""
import sys
import unittest
from pathlib import Path

ORACLE_DIR = Path(__file__).resolve().parents[1]      # src/oracle/
SRC_DIR = ORACLE_DIR.parent                           # src/
sys.path.insert(0, str(SRC_DIR))

from oracle import FakeWorld, Trap, run_source  # noqa: E402

EXAMPLES = ORACLE_DIR / "examples"
__all__ = ["TestSpawnOrder", "TestJoin", "TestChanAndSelect",
           "TestShieldCancelDefer", "TestSuspendEffect", "TestDeadlock"]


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


class TestSpawnOrder(unittest.TestCase):
    def test_spawn_order_interleaving(self):
        src = """
        fn main() !{ThreadSpawn, Suspend, sync} {
            scope {
                let a = spawn { print("A1"); sleep(0); print("A2"); 1 };
                let b = spawn { print("B1"); sleep(0); print("B2"); 2 };
                print(a.join());
                print(b.join());
            }
        }
        """
        # FIFO ready queue: A and B alternate at the sleep(0) checkpoint;
        # the explicit joins then deliver values in join order (1, then 2).
        self.assertEqual(lines_of(src), ["A1", "B1", "A2", "B2", "1", "2"])
        self.assertEqual(lines_of(src), ["A1", "B1", "A2", "B2", "1", "2"])  # deterministic

    def test_scope_auto_join_waits_in_spawn_order(self):
        src = """
        fn main() !{ThreadSpawn, Suspend} {
            scope {
                let slow = spawn { sleep(5); print("slow"); 0 };
                let fast = spawn { sleep(1); print("fast"); 0 };
                print("host-done");
            }
        }
        """
        # The host body runs its prints before any child is scheduled;
        # scope exit auto-joins slow first (virtual clock), but fast's
        # timer fires first, so print order is host, fast, slow.
        self.assertEqual(lines_of(src), ["host-done", "fast", "slow"])

    def test_spawn_outside_scope_traps(self):
        t, lines = trap_of("fn main() { let h = spawn { 1 }; }", "spawn-outside-scope")
        self.assertEqual(lines, [])


class TestJoin(unittest.TestCase):
    def test_join_error_delivers_child_trap_kind(self):
        src = """
        fn main() !{ThreadSpawn, Suspend} {
            scope {
                print("before");
                let h = spawn { 1 / 0 };
                print(h.join());
                print("unreached");
            }
        }
        """
        t, lines = trap_of(src, "div0")
        self.assertEqual(lines, ["before"])  # host traps at the join checkpoint

    def test_auto_join_first_error_in_spawn_order_wins(self):
        src = """
        fn main() !{ThreadSpawn, Suspend} {
            scope {
                let a = spawn { 9223372036854775807 + 1 };
                let b = spawn { 1 / 0 };
                print("x");
            }
        }
        """
        # Both children trap; spawn order (a: overflow) beats b's div0,
        # even though b is cancelled when a's failure is delivered.
        t, lines = trap_of(src, "overflow")
        self.assertEqual(lines, ["x"])

    def test_double_join_traps(self):
        src = """
        fn main() !{ThreadSpawn, Suspend} {
            scope {
                let h = spawn { 1 };
                print(h.join());
                print(h.join());
            }
        }
        """
        t, lines = trap_of(src, "double-join")
        self.assertEqual(lines, ["1"])

    def test_join_after_scope_exit_is_consumed(self):
        src = """
        fn main() !{ThreadSpawn, Suspend} {
            let mut out: i64 = 0;
            scope {
                let h = spawn { 3 };
                out = h;
            }
            print(out.join());
        }
        """
        # Scope exit auto-joined (consumed) the handle, so the late join traps.
        t, lines = trap_of(src, "double-join")
        self.assertEqual(lines, [])

    def test_helper_fn_can_join_passed_handle(self):
        src = """
        fn doit(h: Handle<i64>) -> i64 !{Suspend} { return h.join(); }
        fn main() !{ThreadSpawn, Suspend} {
            scope {
                let h = spawn { 42 };
                print(doit(h));
            }
        }
        """
        self.assertEqual(lines_of(src), ["42"])


class TestChanAndSelect(unittest.TestCase):
    def test_chan_capacity_must_be_positive(self):
        trap_of("fn main() { let c = chan<i64>(capacity: 0); }", "capacity")
        trap_of("fn main() { let c = chan<i64>(capacity: -1); }", "capacity")
        trap_of("fn main() { let c = chan<i64>(); }", "capacity")

    def test_bounded_handoff_via_methods(self):
        src = """
        fn main() !{ThreadSpawn, Suspend, sync} {
            scope {
                let c: Chan<i64> = chan<i64>(capacity: 1);
                let p = spawn { c.send(1); c.send(2); c.send(3); 0 };
                let m = spawn { print(c.recv()); print(c.recv()); print(c.recv()); 0 };
            }
        }
        """
        self.assertEqual(lines_of(src), ["1", "2", "3"])

    def test_select_fair_abab(self):
        src = """
        fn main() !{ThreadSpawn, Suspend, sync} {
            let cha: Chan<i64> = chan<i64>(capacity: 4);
            let chb: Chan<i64> = chan<i64>(capacity: 4);
            send(cha, "A0"); send(chb, "B0");
            send(cha, "A1"); send(chb, "B1");
            send(cha, "A2"); send(chb, "B2");
            scope {
                let consumer = spawn {
                    let mut i: i64 = 0;
                    while i < 6 {
                        select {
                            recv(cha) => { print(it); },
                            recv(chb) => { print(it); },
                        }
                        i = i + 1;
                    }
                    0
                };
                print(consumer.join());
            }
        }
        """
        # Both arms always ready: the rotated cursor alternates the winner.
        self.assertEqual(lines_of(src), ["A0", "B0", "A1", "B1", "A2", "B2", "0"])

    def test_select_default_arm_when_nothing_ready(self):
        src = """
        fn main() {
            let c: Chan<i64> = chan<i64>(capacity: 1);
            select {
                recv(c) => { print("got"); },
                _ => { print("fallback"); },
            }
        }
        """
        self.assertEqual(lines_of(src), ["fallback"])

    def test_select_join_arm_binds_it(self):
        src = """
        fn main() !{ThreadSpawn, Suspend} {
            scope {
                let h = spawn { 42 };
                sleep(0);
                select {
                    h.join() => { print(it); },
                    _ => { print("no"); },
                }
            }
        }
        """
        # sleep(0) lets the child finish first, so the join arm is ready
        # and beats the default; `it` is the joined value.
        self.assertEqual(lines_of(src), ["42"])

    def test_select_send_arm(self):
        src = """
        fn main() {
            let c: Chan<i64> = chan<i64>(capacity: 1);
            select {
                send(c, 7) => { print("sent"); },
                _ => { print("no"); },
            }
            print(recv(c));
        }
        """
        self.assertEqual(lines_of(src), ["sent", "7"])

    def test_full_channel_send_blocks_to_deadlock(self):
        src = """
        fn main() {
            let c: Chan<i64> = chan<i64>(capacity: 1);
            send(c, 1);
            send(c, 2);
            print(recv(c));
        }
        """
        t, lines = trap_of(src, "deadlock")  # second send can never proceed
        self.assertEqual(lines, [])


class TestShieldCancelDefer(unittest.TestCase):
    def test_cancel_lifo_defer_after_shield(self):
        src = """
        fn main() !{ThreadSpawn, Suspend, sync} {
            scope {
                let bad = spawn { sleep(1); 1 / 0 };
                let slow = spawn {
                    defer { print("defer-1"); }
                    defer { print("defer-2"); }
                    shield { sleep(10); print("shield-done"); }
                    sleep(1);
                    print("slow-survived");
                    0
                };
                print("host");
            }
        }
        """
        # bad fails at t=1 and its trap wins the join; slow is cancelled
        # but shield suspends delivery: its sleep(10) completes and prints
        # shield-done, cancellation lands at the next checkpoint, and the
        # defers then unwind LIFO (defer-2 before defer-1).
        t, lines = trap_of(src, "div0")
        self.assertEqual(lines, ["host", "shield-done", "defer-2", "defer-1"])

    def test_host_trap_cancels_child_cleanup(self):
        src = """
        fn main() !{ThreadSpawn, Suspend} {
            scope {
                let h = spawn {
                    defer { print("child-cleanup"); }
                    sleep(100);
                    print("child-end");
                    0
                };
                1 / 0
            }
        }
        """
        t, lines = trap_of(src, "div0")
        self.assertEqual(lines, ["child-cleanup"])

    def test_defer_lifo_on_return(self):
        src = """
        fn f() -> i64 {
            defer { print("d1"); }
            defer { print("d2"); }
            print("body");
            return 7;
        }
        fn main() { print(f()); }
        """
        self.assertEqual(lines_of(src), ["body", "d2", "d1", "7"])

    def test_defer_lifo_per_loop_iteration_and_place_capture(self):
        src = """
        fn main() {
            let mut i: i64 = 0;
            while i < 2 {
                defer { print(i); }
                print(100 + i);
                i = i + 1;
            }
        }
        """
        # Per-iteration frames: each defer pops at iteration end and reads
        # the captured place's then-current value (i already incremented).
        self.assertEqual(lines_of(src), ["100", "1", "101", "2"])

    def test_defer_expr_form(self):
        self.assertEqual(
            lines_of('fn main() { defer print("d"); print("b"); }'), ["b", "d"])

    def test_shield_block_runs_normally(self):
        src = 'fn main() { shield { sleep(2); print("in"); } print("out"); }'
        self.assertEqual(lines_of(src), ["in", "out"])


class TestSuspendEffect(unittest.TestCase):
    def test_suspend_effect_parsed_and_dropped(self):
        # !{...} including Suspend/ThreadSpawn is parsed and ignored by the
        # oracle (no effect enforcement), in main and in helper fns alike.
        src = """
        fn w() -> i64 !{Suspend, sync} { return 5; }
        fn main() !{ThreadSpawn, Suspend, sync} {
            scope {
                let h = spawn { w() };
                print(h.join());
            }
        }
        """
        self.assertEqual(lines_of(src), ["5"])
        self.assertEqual(lines_of("fn main() !{Suspend} { print(1); }"), ["1"])

    def test_modelb_example_file(self):
        result = run_source((EXAMPLES / "modelb.nova").read_text(encoding="utf-8"))
        self.assertEqual(result.world.lines, ["42", "0"])


class TestDeadlock(unittest.TestCase):
    def test_blocked_recv_auto_join_deadlocks_as_trap(self):
        src = """
        fn main() {
            scope {
                let c: Chan<i64> = chan<i64>(capacity: 1);
                let h = spawn { recv(c) };
            }
        }
        """
        t, lines = trap_of(src, "deadlock")
        self.assertEqual(lines, [])


if __name__ == "__main__":
    unittest.main()

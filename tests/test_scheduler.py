"""Deterministic cooperative scheduler simulator tests.

Covers the three pinned behaviours -- spawn order, select fairness (ABAB),
cancel cleanup -- plus virtual-clock timer order, shield delivery
suspension, join error precedence and deadlock detection.

Run from <Nova>/:
    python3 -m unittest tests.test_scheduler -v
    python3 -m unittest discover -s tests -v
"""
import sys
import unittest
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parent.parent / "src"
sys.path.insert(0, str(SRC_DIR))

from runtime.scheduler import (  # noqa: E402
    Cancelled,
    Chan,
    DeadlockError,
    DeadlineExceeded,
    Scheduler,
    TaskFailed,
    TrapError,
)


class TestSpawnOrder(unittest.TestCase):
    def test_spawn_order_deterministic_interleaving(self):
        log = []

        def worker(ctx, name):
            log.append(name + "1")
            yield from ctx.yield_now()
            log.append(name + "2")
            return name

        def main(ctx):
            with ctx.scope() as sc:
                sc.spawn(worker, "A")
                sc.spawn(worker, "B")
                sc.spawn(worker, "C")
                results = yield from sc.finish(ctx)
            return results

        results = Scheduler().run(main)
        # FIFO ready queue: each task runs segment 1 in spawn order, then
        # segment 2 in spawn order.  Identical on every run.
        self.assertEqual(log, ["A1", "B1", "C1", "A2", "B2", "C2"])
        self.assertEqual(results, ["A", "B", "C"])
        # And a second fresh scheduler reproduces it exactly.
        log.clear()
        self.assertEqual(Scheduler().run(main), ["A", "B", "C"])
        self.assertEqual(log, ["A1", "B1", "C1", "A2", "B2", "C2"])

    def test_join_returns_values_in_spawn_order_not_completion_order(self):
        def slow(ctx):
            yield from ctx.sleep(10)
            return "slow"

        def fast(ctx):
            yield from ctx.sleep(1)
            return "fast"

        def main(ctx):
            with ctx.scope() as sc:
                hs = sc.spawn(slow)
                hf = sc.spawn(fast)
                # Join fast first (finishes first), then slow.
                first = yield from ctx.join(hf)
                second = yield from ctx.join(hs)
            return first, second

        self.assertEqual(Scheduler().run(main), ("fast", "slow"))

    def test_child_error_delivered_by_join(self):
        def boom(ctx):
            yield from ctx.yield_now()
            raise ValueError("child boom")

        def main(ctx):
            with ctx.scope() as sc:
                h = sc.spawn(boom)
                with self.assertRaises(TaskFailed) as cm:
                    yield from ctx.join(h)
                self.assertIsInstance(cm.exception.cause, ValueError)
                yield from sc.finish(ctx)

        Scheduler().run(main)


class TestSelectFairness(unittest.TestCase):
    def test_select_fairness_abab(self):
        cha, chb = Chan(capacity=8), Chan(capacity=8)
        for i in range(3):
            cha.send_now(f"A{i}")
            chb.send_now(f"B{i}")

        def consumer(ctx):
            out = []
            for _ in range(6):
                sel = yield from ctx.select(ctx.on_recv(cha), ctx.on_recv(chb))
                out.append(sel.value)
            return out

        def main(ctx):
            with ctx.scope() as sc:
                h = sc.spawn(consumer)
                results = yield from sc.finish(ctx)
            return results

        # Both arms always ready => rotated cursor alternates the winner.
        self.assertEqual(Scheduler().run(main), [["A0", "B0", "A1", "B1", "A2", "B2"]])

    def test_select_single_ready_does_not_advance_cursor(self):
        cha, chb = Chan(capacity=8), Chan(capacity=8)
        cha.send_now("only-a")

        def consumer(ctx):
            out = []
            # Only A ready: picked without tie, cursor stays at A.
            sel = yield from ctx.select(ctx.on_recv(cha), ctx.on_recv(chb))
            out.append(sel.value)
            cha.send_now("A2")
            chb.send_now("B1")
            # Now both ready: tie starts at cursor (A) -> A, then B.
            for _ in range(2):
                sel = yield from ctx.select(ctx.on_recv(cha), ctx.on_recv(chb))
                out.append(sel.value)
            return out

        def main(ctx):
            with ctx.scope() as sc:
                sc.spawn(consumer)
                return (yield from sc.finish(ctx))

        self.assertEqual(Scheduler().run(main), [["only-a", "A2", "B1"]])

    def test_select_blocks_until_producer_sends(self):
        ch = Chan(capacity=2)

        def producer(ctx):
            yield from ctx.sleep(5)
            yield from ctx.send(ch, "ping")
            return "sent"

        def consumer(ctx):
            sel = yield from ctx.select(ctx.on_recv(ch), ctx.on_timer(100))
            return sel.value

        def main(ctx):
            with ctx.scope() as sc:
                sc.spawn(producer)
                sc.spawn(consumer)
                results = yield from sc.finish(ctx)
            return results

        sched = Scheduler()
        self.assertEqual(sched.run(main), ["sent", "ping"])
        self.assertEqual(sched.clock.now(), 5)

    def test_select_default_arm(self):
        ch = Chan(capacity=1)

        def main(ctx):
            sel = yield from ctx.select(ctx.on_recv(ch), default="fallback")
            return sel.index, sel.value

        self.assertEqual(Scheduler().run(main), (-1, "fallback"))

    def test_select_default_does_not_suppress_deadline_or_cancel(self):
        # TC-D5/TC-C3: ready poll first, then the checkpoint fires; the
        # default arm (which is not a ready branch) must not mask a
        # passed deadline or a latched cancellation (outside shield).
        ch = Chan(capacity=1)

        def main_deadline(ctx):
            with ctx.with_deadline(0):
                sel = yield from ctx.select(ctx.on_recv(ch), default="fallback")
            return sel.index, sel.value

        with self.assertRaises(DeadlineExceeded):
            Scheduler().run(main_deadline)

        seen = []

        def worker(ctx):
            try:
                yield from ctx.sleep(50)
            except Cancelled:
                try:
                    yield from ctx.select(ctx.on_recv(ch), default="fallback")
                except Cancelled:
                    seen.append("cancelled-at-default-select")
                    raise

        def main(ctx):
            with ctx.scope() as sc:
                sc.spawn(worker)
                yield from ctx.yield_now()
                sc.cancel()
                with self.assertRaises(Cancelled):
                    yield from sc.finish(ctx)

        Scheduler().run(main)
        self.assertEqual(seen, ["cancelled-at-default-select"])


class TestCancelCleanup(unittest.TestCase):
    def test_cancel_cleanup_shield_and_lifo_defers(self):
        cleanup = []

        def worker(ctx):
            ctx.defer(lambda: cleanup.append("defer-1"))
            ctx.defer(lambda: cleanup.append("defer-2"))
            try:
                yield from ctx.sleep(100)
            except Cancelled:
                cleanup.append("worker-cancelled")
                # shield{}: this checkpoint runs normally despite the latch.
                with ctx.shield():
                    yield from ctx.sleep(1)
                cleanup.append("worker-shield-done")
                raise

        def main(ctx):
            with ctx.scope() as sc:
                sc.spawn(worker)
                yield from ctx.yield_now()   # worker starts, blocks on sleep
                sc.cancel()
                with self.assertRaises(Cancelled):
                    yield from sc.finish(ctx)
                cleanup.append("main-after-finish")

        sched = Scheduler()
        sched.run(main)
        # Shielded cleanup completes, defers run LIFO, scope then raises.
        self.assertEqual(
            cleanup,
            ["worker-cancelled", "worker-shield-done",
             "defer-2", "defer-1", "main-after-finish"],
        )
        self.assertEqual(sched.clock.now(), 1)  # only the shielded sleep ran

    def test_cancel_is_sticky_and_shield_defers_delivery(self):
        seen = []

        def worker(ctx):
            with ctx.shield():
                pass
            try:
                yield from ctx.sleep(50)
            except Cancelled:
                seen.append("cancelled-at-sleep")
            # Latch is sticky: the next checkpoint also raises (TC-C3).
            try:
                yield from ctx.yield_now()
            except Cancelled:
                seen.append("cancelled-again")
                raise

        def main(ctx):
            with ctx.scope() as sc:
                sc.spawn(worker)
                yield from ctx.yield_now()
                sc.cancel()
                with self.assertRaises(Cancelled):
                    yield from sc.finish(ctx)

        Scheduler().run(main)
        self.assertEqual(seen, ["cancelled-at-sleep", "cancelled-again"])

    def test_first_error_cancels_siblings(self):
        cleanup = []

        def bad(ctx):
            yield from ctx.yield_now()
            raise ValueError("first failure")

        def sibling(ctx):
            ctx.defer(lambda: cleanup.append("sibling-cleaned"))
            yield from ctx.sleep(100)
            cleanup.append("sibling-survived")

        def main(ctx):
            with ctx.scope() as sc:
                sc.spawn(bad)
                sc.spawn(sibling)
                with self.assertRaises(TaskFailed) as cm:
                    yield from sc.finish(ctx)
                self.assertIsInstance(cm.exception.cause, ValueError)

        Scheduler().run(main)
        self.assertEqual(cleanup, ["sibling-cleaned"])

    def test_shield_never_suppresses_trap(self):
        def trapper(ctx):
            with ctx.shield():
                raise TrapError("overflow", "boom")
            yield from ctx.yield_now()  # pragma: no cover

        caught = []

        def main(ctx):
            with ctx.scope() as sc:
                sc.spawn(trapper)
                with self.assertRaises(TrapError) as cm:
                    yield from sc.finish(ctx)
                caught.append(cm.exception)

        Scheduler().run(main)
        self.assertEqual(len(caught), 1)
        self.assertEqual(caught[0].exit_code, 101)


class TestVirtualClockTimers(unittest.TestCase):
    def test_timer_firing_order_deadline_then_registration(self):
        order = []

        def sleeper(ctx, label, d):
            yield from ctx.sleep(d)
            order.append(label)
            return label

        def main(ctx):
            with ctx.scope() as sc:
                sc.spawn(sleeper, "late-5-first", 5)
                sc.spawn(sleeper, "early-1", 1)
                sc.spawn(sleeper, "late-5-second", 5)
                yield from sc.finish(ctx)

        sched = Scheduler()
        sched.run(main)
        self.assertEqual(order, ["early-1", "late-5-first", "late-5-second"])
        self.assertEqual(sched.clock.now(), 5)

    def test_deadline_expiry_at_checkpoint(self):
        seen = []

        def worker(ctx):
            with ctx.with_deadline(3):
                try:
                    yield from ctx.sleep(10)
                except DeadlineExceeded:
                    seen.append("deadline")
                    raise

        def main(ctx):
            with ctx.scope() as sc:
                sc.spawn(worker)
                with self.assertRaises(DeadlineExceeded):
                    yield from sc.finish(ctx)

        sched = Scheduler()
        sched.run(main)
        self.assertEqual(seen, ["deadline"])
        self.assertEqual(sched.clock.now(), 3)

    def test_min_inherited_deadline_cannot_be_extended(self):
        # Inner deadline 100 under an outer 5: effective is 5 (TC-D3).
        sched = Scheduler()

        def main(ctx):
            with ctx.with_deadline(5):
                with ctx.with_deadline(100):
                    self.assertEqual(ctx.effective_deadline(), 5)
                    self.assertEqual(ctx.remaining(), 5)
                    yield from ctx.sleep(10)  # deadline fires at t=5

        with self.assertRaises(DeadlineExceeded):
            sched.run(main)
        self.assertEqual(sched.clock.now(), 5)


class TestDeadlockAndChannels(unittest.TestCase):
    def test_bounded_channel_blocking_handoff(self):
        ch = Chan(capacity=1)
        out = []

        def producer(ctx):
            for v in ("a", "b", "c"):
                yield from ctx.send(ch, v)
            return "producer-done"

        def consumer(ctx):
            for _ in range(3):
                out.append((yield from ctx.recv(ch)))
            return "consumer-done"

        def main(ctx):
            with ctx.scope() as sc:
                sc.spawn(producer)
                sc.spawn(consumer)
                return (yield from sc.finish(ctx))

        self.assertEqual(Scheduler().run(main), ["producer-done", "consumer-done"])
        self.assertEqual(out, ["a", "b", "c"])

    def test_channel_capacity_must_be_positive(self):
        with self.assertRaises(ValueError):
            Chan(capacity=0)

    def test_join_cycle_is_deadlock_not_hang(self):
        handles = {}

        def ping(ctx):
            yield from ctx.join(handles["pong"])

        def pong(ctx):
            yield from ctx.join(handles["ping"])

        def main(ctx):
            with ctx.scope() as sc:
                handles["ping"] = sc.spawn(ping)
                handles["pong"] = sc.spawn(pong)
                yield from sc.finish(ctx)

        with self.assertRaises((DeadlockError, TaskFailed)):
            Scheduler().run(main)

    def test_blocked_recv_with_no_sender_deadlocks(self):
        ch = Chan(capacity=1)

        def main(ctx):
            with ctx.scope() as sc:
                sc.spawn(lambda c: c.recv(ch))
                yield from sc.finish(ctx)

        with self.assertRaises((DeadlockError, TaskFailed)):
            Scheduler().run(main)


if __name__ == "__main__":
    unittest.main()

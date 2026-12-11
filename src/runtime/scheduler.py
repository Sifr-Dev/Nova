"""Deterministic cooperative scheduler simulator for Nova (Model B).

This module simulates the v1 concurrency model from SPEC-0001 / GRAMMAR.md
section 6 and the timer / cancellation rules in spec/timers.md, without
real threads.  Tasks are Python generators; the scheduler runs exactly one
generator segment at a time from a FIFO ready queue, so every run of the
same program produces the same interleaving (no wall clock, no randomness,
no work stealing -- work stealing is rejected in v1 precisely because it
breaks fixpoint/replay).

Nova concept                 Simulator spelling
---------------------------  ------------------------------------------------
``scope { ... }``            ``with ctx.scope() as sc:`` (see note below)
``spawn { block }``          ``sc.spawn(gen_fn, *args, name=...)``
``Handle<T>.join()``         ``yield from ctx.join(handle)``
                             (or ``yield from handle.join(ctx)``)
``select { ... }``           ``yield from ctx.select(case_a, case_b, ...)``
``shield { ... }``           ``with ctx.shield(): ...``
bounded ``chan<T>(N)``       ``Chan(capacity=N)``; ``yield from ctx.send(ch, v)``
                             / ``yield from ctx.recv(ch)``
``sleep`` / timers           ``yield from ctx.sleep(d)``; ``ctx.timer(d)``
                             driven by the injected :class:`VirtualClock`

Note on ``scope`` exit: Nova's ``scope{}`` auto-joins on exit.  A Python
``__exit__`` cannot suspend, so in this simulator the auto-join is the
explicit checkpoint ``yield from sc.finish(ctx)`` *inside* the ``with``
block.  ``finish`` joins every unjoined handle in spawn order, cancels
siblings on the first failure, runs their cleanup, and only then raises
(the winner is chosen by the TC-C5 precedence: trap > deadline >
non-cancellation error > cancelled).  Exiting the ``with`` block without
``finish`` cancels any remaining children and is reported as a misuse
``RuntimeError`` (or propagates the body's own exception).

Cancellation / deadlines (spec/timers.md TC-C*, TC-D*):
  * Delivery happens only at checkpoints -- ``join``, ``sleep``, ``send``,
    ``recv``, ``select``, ``yield_now`` and scope finish.  Pure computation
    between checkpoints observes nothing.
  * Once requested, cancellation latches (``TC-C3``).  ``shield{}``
    suspends *delivery* (checkpoints inside run normally); delivery
    resumes at the first checkpoint after the shield exits.  Shield never
    suppresses traps.
  * Virtual time never decreases.  When no task is ready the scheduler
    advances the :class:`VirtualClock` to the next timer deadline and
    fires due timers in ``(deadline, registration sequence)`` order
    (``TC-0.3``).  Timers are generation-guarded (``TC-S2``): a stale
    wakeup whose generation no longer matches is silently dropped.
  * ``select`` is fair: ready cases are polled in rotated-cursor order,
    and the per-task/site cursor advances past the winner *only on ties*
    (more than one ready case) -- hence ABAB when two cases stay ready.

Example::

    sched = Scheduler()
    def worker(ctx, name, log):
        log.append(name + "1")
        yield from ctx.yield_now()
        log.append(name + "2")
        return name

    def main(ctx):
        log = []
        with ctx.scope() as sc:
            sc.spawn(worker, "A", log)
            sc.spawn(worker, "B", log)
            results = yield from sc.finish(ctx)
        return log, results

    sched.run(main)   # -> (["A1", "B1", "A2", "B2"], ["A", "B"])
"""
from __future__ import annotations

import heapq
import inspect
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass, field
from fractions import Fraction

__all__ = [
    "Scheduler",
    "VirtualClock",
    "ManualClock",
    "Scope",
    "Handle",
    "TaskHandle",
    "TaskContext",
    "Ctx",
    "Chan",
    "Timer",
    "SelectCase",
    "Selected",
    "Cancelled",
    "DeadlineExceeded",
    "DeadlockError",
    "TaskFailed",
    "TrapError",
    "StaleTimerError",
]


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------

class TrapError(BaseException):
    """Uncatchable trap (Nova exit 101).  Never suppressed by shield.

    Deliberately a ``BaseException`` (like ``KeyboardInterrupt``), not an
    ``Exception``: task code doing ``except Exception`` around a trapping
    operation (or inside ``shield{}``) must not be able to recover from
    a trap (SC-U1: cleanup runs to completion but cannot recover).
    Internal delivery points catch ``TrapError`` explicitly."""

    exit_code = 101

    def __init__(self, kind: str, message: str = ""):
        super().__init__(f"{kind}: {message}" if message else kind)
        self.kind = kind
        self.message = message


class Cancelled(Exception):
    """Cooperative cancellation delivered at a checkpoint (TC-C2/C3)."""


class DeadlineExceeded(Exception):
    """The task's effective (min-inherited) deadline has passed (TC-D3/D5)."""


class DeadlockError(Exception):
    """Cyclic join, or every task blocked with no timer left to fire."""


class TaskFailed(Exception):
    """A joined child finished with a non-cancellation error.

    ``cause`` is the child's original exception; ``handle`` identifies the
    child, ``spawn_index`` its position in its scope (spawn order).
    """

    def __init__(self, handle, cause):
        self.handle = handle
        self.cause = cause
        self.spawn_index = handle.spawn_index if handle is not None else -1
        name = handle.name if handle is not None else "?"
        super().__init__(f"task {name!r} (#{self.spawn_index}) failed: {cause!r}")


class StaleTimerError(Exception):
    """Timer handle used after disarm/fire/scope-exit (TC-S2, NOVA-T010)."""


_SENTINEL = object()


def _frac(value) -> Fraction:
    if isinstance(value, Fraction):
        return value
    if isinstance(value, float):
        return Fraction(str(value))
    return Fraction(value)


def _num(fr: Fraction):
    """Fraction -> int when integral, else float (readable expectations)."""
    return int(fr) if fr.denominator == 1 else float(fr)


# ---------------------------------------------------------------------------
# Virtual clock
# ---------------------------------------------------------------------------

class VirtualClock:
    """Injected monotonic clock (TC-0.3 ``ManualClock``).

    ``advance(d)`` moves time forward by ``d`` and fires every due timer
    in ``(deadline, registration sequence)`` order.  The scheduler also
    advances this clock automatically when no task is ready.
    """

    def __init__(self, start=0):
        self._now = _frac(start)
        self._scheduler = None

    def now(self):
        return _num(self._now)

    def now_fraction(self) -> Fraction:
        return self._now

    def advance(self, d):
        d = _frac(d)
        if d < 0:
            raise ValueError("virtual clock cannot move backwards")
        target = self._now + d
        if self._scheduler is not None:
            self._scheduler._fire_due(target)
        self._now = target
        return self.now()

    def _set(self, t: Fraction):
        if t > self._now:
            self._now = t


ManualClock = VirtualClock


# ---------------------------------------------------------------------------
# Scheduler-internal operations (yielded by TaskContext helpers)
# ---------------------------------------------------------------------------

@dataclass
class _YieldOp:
    pass


@dataclass
class _SleepOp:
    deadline: Fraction


@dataclass
class _JoinOp:
    handle: "Handle"


@dataclass
class _SendOp:
    chan: "Chan"
    value: object


@dataclass
class _RecvOp:
    chan: "Chan"


@dataclass
class _SelectOp:
    cases: tuple
    site: object


@dataclass
class _TimerWaitOp:
    timer: "Timer"


@dataclass
class _Registration:
    kind: str                      # sleep | timer | select-timer | deadline
    task_id: int
    block_id: int
    generation: int = -1           # timer generation at registration
    timer: object = None           # Timer (timer/select-timer) or case timer
    case: object = None            # SelectCase for select-timer
    deadline_value: object = None  # effective deadline for deadline regs


# ---------------------------------------------------------------------------
# Channels (bounded only; capacity is required and > 0)
# ---------------------------------------------------------------------------

class Chan:
    """Bounded channel.  ``capacity`` >= 1 is mandatory (no unbounded v1)."""

    def __init__(self, capacity: int):
        if isinstance(capacity, bool) or not isinstance(capacity, int) or capacity < 1:
            raise ValueError(f"chan capacity must be an int >= 1, got {capacity!r}")
        self.capacity = capacity
        self._buffer = deque()
        self._send_waiters = deque()   # (task, block_id, value)
        self._recv_waiters = deque()   # (task, block_id)
        self._select_waiters = []      # (task, block_id)

    def __len__(self):
        return len(self._buffer)

    # -- non-task setup helpers (tests / harness prefill) --
    def send_now(self, value):
        if len(self._buffer) >= self.capacity:
            raise RuntimeError("send_now on full channel")
        self._buffer.append(value)
        return value

    def recv_now(self):
        if not self._buffer:
            raise RuntimeError("recv_now on empty channel")
        return self._buffer.popleft()

    # -- select-case factories (ctx has identical helpers) --
    def on_recv(self, label=None):
        return SelectCase("recv", chan=self, label=label)

    def on_send(self, value, label=None):
        return SelectCase("send", chan=self, value=value, label=label)


class SelectCase:
    """One arm of a ``select``.  Built by ``ctx.on_*`` / ``Chan.on_*``."""

    def __init__(self, kind, chan=None, handle=None, timer=None, value=None,
                 label=None):
        self.kind = kind            # recv | send | join | timer
        self.chan = chan
        self.handle = handle
        self.timer = timer          # Timer for kind == "timer"
        self.value = value          # send payload
        self.label = label
        self.received = None        # recv handoff slot

    def __repr__(self):
        return f"<SelectCase {self.kind} label={self.label!r}>"


@dataclass
class Selected:
    index: int                     # winning arm index; -1 for default
    value: object
    case: object = None


# ---------------------------------------------------------------------------
# Timers (scoped, generation-guarded, TC-S*)
# ---------------------------------------------------------------------------

class Timer:
    """One-shot scoped timer.  Bound to one scope activation.

    Every arm/disarm/rearm/scope-exit bumps ``generation``; heap wakeups
    carry the generation they were issued under and are dropped when it
    no longer matches (the ABA pin, TC-S2).
    """

    def __init__(self, scheduler, scope, deadline: Fraction):
        self._scheduler = scheduler
        self.scope = scope
        self.activation_id = scope.activation_id if scope is not None else -1
        self.slot_id = scheduler._next_timer_slot()
        self.generation = 0
        self.deadline = deadline
        self.armed = True
        self.fired = False
        if scope is not None:
            scope._timers.append(self)

    def _check_fresh(self):
        if (not self.armed and not self.fired) or self.generation < 0:
            raise StaleTimerError("stale timer handle (TC-S2)")
        if self.scope is not None and self.scope.finished:
            raise StaleTimerError("timer bound to a finished scope (TC-S2)")

    def disarm(self):
        self._check_fresh()
        self.armed = False
        self.fired = False
        self.generation += 1
        return None

    def rearm(self, duration):
        self._check_fresh()
        duration = _frac(duration)
        if duration < 0:
            raise ValueError("timer duration must be >= 0")
        self.generation += 1
        self.armed = True
        self.fired = False
        self.deadline = self._scheduler.clock._now + duration
        return self

    def wait(self, ctx):
        yield from ctx.wait_timer(self)


# ---------------------------------------------------------------------------
# Handles and tasks
# ---------------------------------------------------------------------------

class Handle:
    """Scope-bound ``Handle<T>`` returned by ``spawn``."""

    def __init__(self, task, scope, spawn_index, name):
        self.task = task
        self.scope = scope
        self.spawn_index = spawn_index
        self.name = name
        self._delivered = False     # outcome already delivered via join()

    def done(self) -> bool:
        return self.task.done

    def cancelled(self) -> bool:
        return self.task.done and isinstance(self.task.exc, Cancelled)

    def join(self, ctx):
        """``yield from handle.join(ctx)`` -- Nova ``handle.join()``."""
        yield from ctx.join(self)

    def result_now(self):
        """Outcome without suspending (only valid once done)."""
        if not self.task.done:
            raise DeadlockError(f"handle {self.name!r} is not done")
        return _deliver_outcome(self.task)

    __repr__ = f"<Handle>"


TaskHandle = Handle


def _deliver_outcome(task):
    """Value on success; raise the delivered form of the outcome."""
    if isinstance(task.exc, TrapError):
        raise task.exc
    if task.exc is not None:
        raise TaskFailed(task.handle, task.exc)
    return task.value


@dataclass
class _Task:
    id: int
    name: str
    gen: object
    scope: object                  # owning Scope or None (root)
    parent: object = None
    spawn_index: int = -1
    state: str = "ready"           # ready | running | blocked | done
    done: bool = False
    value: object = None
    exc: object = None             # Cancelled/DeadlineExceeded/TrapError/other
    handle: object = None
    ctx: object = None
    cancel_requested: bool = False
    shield_depth: int = 0
    deadline_stack: list = field(default_factory=list)  # list[Fraction]
    scope_stack: list = field(default_factory=list)     # entered Scopes
    defers: list = field(default_factory=list)
    cleanup_errors: list = field(default_factory=list)
    block_id: int = 0
    block_kind: str = ""
    waiting_on: object = None      # task blocked-on via join (cycle check)
    wake_reason: object = None     # event | cancel | deadline | deadlock
    received_value: object = None
    pending_send_value: object = None

    def effective_deadline(self):
        vals = [d for d in self.deadline_stack if d is not None]
        return min(vals) if vals else None


# ---------------------------------------------------------------------------
# Scope
# ---------------------------------------------------------------------------

class Scope:
    """Structured ``scope{}``: owns every task spawned in it (no detached)."""

    def __init__(self, scheduler, parent_task, activation_id, deadline=None):
        self.scheduler = scheduler
        self.parent_task = parent_task
        self.activation_id = activation_id
        self.deadline = deadline   # absolute Fraction or None
        self.handles = []
        self.finished = False
        self.cancelled = False
        self._timers = []
        self._children = []        # scopes created by tasks of this scope

    # -- spawn ------------------------------------------------------------
    def spawn(self, fn, *args, name=None, **kwargs):
        """Nova ``spawn { block }``: ``fn`` is a generator function
        ``fn(ctx, *args)`` (plain callables are also accepted and run as
        one atomic segment).  Returns a scope-bound :class:`Handle`.
        Spawn order is preserved in ``Handle.spawn_index``."""
        if self.finished:
            raise RuntimeError("spawn into a finished scope")
        sched = self.scheduler
        parent = self.parent_task
        stack = list(parent.deadline_stack) if parent is not None else []
        if self.deadline is not None:
            stack.append(self.deadline)
        # Child inherits its parent's cancellation latch at spawn (TC-C4).
        inherited_cancel = bool(parent and parent.cancel_requested) or self.cancelled
        task, handle = sched._new_task(
            fn, args, kwargs, scope=self, parent=parent,
            name=name or getattr(fn, "__name__", "task"),
            spawn_index=len(self.handles), deadline_stack=stack)
        task.cancel_requested = inherited_cancel
        self.handles.append(handle)
        sched._ready.append(task)
        return handle

    # -- cancellation -----------------------------------------------------
    def cancel(self):
        """Request cancellation of every live task in this scope and,
        transitively, of tasks they spawned (TC-C2).  Delivery still
        happens only at checkpoints (and never inside ``shield``)."""
        if self.cancelled and self.finished:
            return
        self.cancelled = True
        sched = self.scheduler
        for handle in self.handles:
            sched._request_cancel(handle.task)
        for child in list(self._children):
            child.cancel()

    # -- structured join ----------------------------------------------------
    def finish(self, ctx):
        """Auto-join every unjoined handle, in spawn order.

        On the first non-cancellation failure the remaining siblings are
        cancelled and cleaned up before this raises.  The winner follows
        TC-C5 precedence: trap > deadline > child error > cancelled.
        On success returns the list of values in spawn order."""
        if self.finished:
            raise RuntimeError("scope.finish() called twice")
        sched = self.scheduler
        outcomes = []  # (handle, exc-or-None) for undelivered outcomes
        for handle in self.handles:
            if handle._delivered and handle.task.done:
                continue
            if not handle.task.done:
                try:
                    yield from ctx.join(handle)
                except TrapError as e:
                    handle._delivered = True
                    outcomes.append((handle, e))
                    self.cancel()
                except (Cancelled, DeadlineExceeded) as e:
                    handle._delivered = True
                    outcomes.append((handle, e))
                except TaskFailed as e:
                    handle._delivered = True
                    outcomes.append((handle, e.cause))
                    # First failure: siblings are cancelled + cleaned up.
                    self.cancel()
                else:
                    handle._delivered = True
                    outcomes.append((handle, None))
            else:
                # Already done but never delivered: counts now.
                handle._delivered = True
                outcomes.append((handle, handle.task.exc))
                if handle.task.exc is not None and not isinstance(
                        handle.task.exc, (Cancelled, DeadlineExceeded)):
                    self.cancel()
        self._mark_finished()
        winner = _scope_winner(outcomes)
        if winner is not None:
            handle, exc = winner
            if isinstance(exc, TrapError):
                raise exc
            if isinstance(exc, (Cancelled, DeadlineExceeded)):
                raise exc
            raise TaskFailed(handle, exc)
        return [h.task.value for h in self.handles]

    def _mark_finished(self):
        if self.finished:
            return
        self.finished = True
        # Leaving the scope invalidates its timers (TC-S1/S2).
        for t in self._timers:
            if t.armed:
                t.armed = False
                t.generation += 1
        if self.parent_task is not None and self in self.parent_task.scope_stack:
            self.parent_task.scope_stack.remove(self)

    # -- context manager (entry/exit bookkeeping; join is finish()) -------
    def __enter__(self):
        if self.parent_task is not None:
            self.parent_task.scope_stack.append(self)
        return self

    def __exit__(self, exc_type, exc, tb):
        if self.parent_task is not None and self in self.parent_task.scope_stack:
            self.parent_task.scope_stack.remove(self)
        if not self.finished:
            pending = [h for h in self.handles if not h.task.done]
            self.cancel()
            self._mark_finished()
            if exc_type is None and pending:
                raise RuntimeError(
                    "scope exited with unjoined handles; "
                    "use 'yield from sc.finish(ctx)' inside the with-block")
        return False


def _scope_winner(outcomes):
    """TC-C5 / SPEC-0001: trap > deadline > child Err > cancelled.

    Within a class the first in spawn order wins."""
    undelivered = [(h, e) for (h, e) in outcomes if e is not None]
    if not undelivered:
        return None
    for cls in (TrapError, DeadlineExceeded):
        for h, e in undelivered:
            if isinstance(e, cls):
                return h, e
    for h, e in undelivered:
        if not isinstance(e, Cancelled):
            return h, e
    return undelivered[0]


# ---------------------------------------------------------------------------
# Task context (the `ctx` passed to every task)
# ---------------------------------------------------------------------------

class TaskContext:
    """Cooperative context for one task.  Suspension helpers are
    generators: ``yield from ctx.sleep(d)``, ``yield from ctx.join(h)``..."""

    def __init__(self, scheduler, task):
        self._scheduler = scheduler
        self._task = task

    @property
    def task(self):
        return self._task

    @property
    def clock(self):
        return self._scheduler.clock

    @property
    def scheduler(self):
        return self._scheduler

    # -- queries (not checkpoints, TC-C1) ----------------------------------
    def is_cancelled(self) -> bool:
        return self._task.cancel_requested

    def effective_deadline(self):
        eff = self._task.effective_deadline()
        return _num(eff) if eff is not None else None

    def remaining(self):
        eff = self._task.effective_deadline()
        if eff is None:
            return None
        left = eff - self.clock._now
        return _num(left) if left > 0 else 0

    # -- defer / LIFO cleanup ------------------------------------------------
    def defer(self, fn):
        """Register LIFO cleanup, run on task exit for any outcome."""
        self._task.defers.append(fn)
        return fn

    # -- shield / deadlines --------------------------------------------------
    @contextmanager
    def shield(self):
        """``shield{}``: suspend cancellation/deadline delivery inside."""
        self._task.shield_depth += 1
        try:
            yield
        finally:
            self._task.shield_depth -= 1

    @contextmanager
    def with_deadline(self, duration):
        """Push a deadline for this dynamic extent (min-inheritance, TC-D3)."""
        d = _frac(duration)
        entry = self.clock._now + d
        self._task.deadline_stack.append(entry)
        try:
            yield
        finally:
            self._task.deadline_stack.remove(entry)

    # -- checkpoint enforcement ------------------------------------------------
    def _checkpoint(self):
        """Raise at a checkpoint if delivery is due (deadline > cancelled)."""
        task = self._task
        if task.shield_depth > 0:
            return
        eff = task.effective_deadline()
        if eff is not None and eff <= self.clock._now:
            raise DeadlineExceeded(
                f"deadline {_num(eff)} passed at {_num(self.clock._now)}")
        if task.cancel_requested:
            raise Cancelled(f"task {task.name!r} cancelled")

    # -- suspension primitives ---------------------------------------------------
    def yield_now(self):
        """Checkpoint + reschedule behind the other ready tasks."""
        self._checkpoint()
        yield _YieldOp()
        self._checkpoint()

    def sleep(self, duration):
        """Checkpoint; suspend until the virtual clock reaches now+d."""
        d = _frac(duration)
        if d < 0:
            raise ValueError("sleep duration must be >= 0")
        if d == 0:
            yield from self.yield_now()
            return
        self._checkpoint()
        yield _SleepOp(self.clock._now + d)
        if self._task.wake_reason in ("cancel", "deadline"):
            self._checkpoint()
            # shielded wake: fall through and return normally (TC-C3)

    def timer(self, duration) -> Timer:
        """Create a scoped one-shot timer (TC-S)."""
        d = _frac(duration)
        if d < 0:
            raise ValueError("timer duration must be >= 0")
        stack = self._task.scope_stack
        scope = stack[-1] if stack else self._task.scope
        t = Timer(self._scheduler, scope, self.clock._now + d)
        return t

    def wait_timer(self, timer: Timer):
        while True:
            if timer.fired:
                return
            if not timer.armed:
                raise StaleTimerError("wait on a disarmed/stale timer (TC-S2)")
            self._checkpoint()
            yield _TimerWaitOp(timer)
            if self._task.wake_reason in ("cancel", "deadline"):
                self._checkpoint()
            if timer.fired:
                return

    def join(self, handle: Handle):
        """``Handle.join()`` checkpoint: return the child's value, or raise
        TaskFailed (child error) / Cancelled / DeadlineExceeded / TrapError
        / DeadlockError."""
        task = self._task
        if handle.task is task:
            raise DeadlockError("task joining itself")
        if handle.task.done:
            handle._delivered = True
            return _deliver_outcome(handle.task)
        self._checkpoint()
        yield _JoinOp(handle)
        reason = task.wake_reason
        if reason == "deadlock":
            raise DeadlockError(
                f"cyclic join involving {task.name!r} and {handle.name!r}")
        if reason in ("cancel", "deadline"):
            self._checkpoint()
        handle._delivered = True
        return _deliver_outcome(handle.task)

    def send(self, chan: Chan, value):
        self._checkpoint()
        yield _SendOp(chan, value)
        if self._task.wake_reason in ("cancel", "deadline"):
            self._checkpoint()

    def recv(self, chan: Chan):
        self._checkpoint()
        yield _RecvOp(chan)
        if self._task.wake_reason in ("cancel", "deadline"):
            self._checkpoint()
        return self._task.received_value

    # -- channels as select arms -------------------------------------------------
    def on_recv(self, chan: Chan, label=None):
        return SelectCase("recv", chan=chan, label=label)

    def on_send(self, chan: Chan, value, label=None):
        return SelectCase("send", chan=chan, value=value, label=label)

    def on_join(self, handle: Handle, label=None):
        return SelectCase("join", handle=handle, label=label)

    def on_timer(self, duration, label=None):
        """Select arm that becomes ready when a fresh timer fires."""
        return SelectCase("timer", timer=self.timer(duration), label=label)

    after = on_timer

    def select(self, *cases, site=None, default=_SENTINEL):
        """Fair ``select``.  Returns :class:`Selected`.

        Ready cases win in rotated-cursor order (per-task/site cursor,
        advanced past the winner only on ties).  If nothing is ready the
        task blocks; a ``default`` value (if given) is returned at once
        with ``index == -1`` -- the ``_`` arm.  Already-passed deadlines
        are only consulted after the ready poll (TC-D5)."""
        task = self._task
        sched = self._scheduler
        if site is None:
            frame = inspect.currentframe()
            caller = frame.f_back if frame is not None else None
            site = (caller.f_code.co_filename, caller.f_lineno) if caller else ("?", 0)
        key = (task.id, site)
        n = len(cases)
        if n == 0:
            raise ValueError("select needs at least one case")
        while True:
            ready_idx = [i for i, c in enumerate(cases)
                         if sched._case_ready(c, task)]
            if ready_idx:
                if len(ready_idx) > 1:
                    cursor = sched._select_cursors.get(key, 0) % n
                    order = [(cursor + k) % n for k in range(n)]
                    chosen = next(i for i in order if i in ready_idx)
                    sched._select_cursors[key] = (chosen + 1) % n
                else:
                    chosen = ready_idx[0]
                value = sched._case_commit(cases[chosen], task)
                # Losing timer arms are disarmed; their wakeups go stale.
                for i, c in enumerate(cases):
                    if i != chosen and c.kind == "timer" and c.timer.armed:
                        c.timer.armed = False
                        c.timer.generation += 1
                return Selected(index=chosen, value=value, case=cases[chosen])
            # TC-C3 stickiness / TC-D5: once no branch is ready, the
            # checkpoint fires before the default arm (and before
            # blocking) -- a latched cancellation or passed deadline is
            # delivered here, never masked by `default`.  Inside shield{}
            # _checkpoint is a no-op and the default arm runs normally.
            self._checkpoint()
            if default is not _SENTINEL:
                return Selected(index=-1, value=default, case=None)
            yield _SelectOp(tuple(cases), key)
            # Woken: loop re-polls ready cases first (TC-D5); a cancel or
            # deadline wake with nothing ready raises at _checkpoint above.
            if task.wake_reason in ("cancel", "deadline"):
                self._checkpoint()

    # -- scopes ------------------------------------------------------------------


def _ctx_scope(self, deadline=None):
    sched = self._scheduler
    abs_dl = None
    if deadline is not None:
        abs_dl = self.clock._now + _frac(deadline)
    scope = Scope(sched, self._task, sched._next_activation(), deadline=abs_dl)
    if self._task.scope is not None:
        self._task.scope._children.append(scope)
    return scope


TaskContext.scope = _ctx_scope
Ctx = TaskContext


# ---------------------------------------------------------------------------
# Scheduler
# ---------------------------------------------------------------------------

class Scheduler:
    """Deterministic single-worker cooperative scheduler (v1).

    One FIFO ready queue; each step runs one generator segment.  When no
    task is ready the virtual clock advances to the earliest pending
    timer/deadline and due wakeups fire in ``(deadline, seq)`` order.
    """

    def __init__(self, clock=None, max_steps: int = 100_000):
        self.clock = clock if clock is not None else VirtualClock()
        self.clock._scheduler = self
        self.max_steps = max_steps
        self._ready = deque()
        self._tasks = {}
        self._heap = []            # (deadline, seq, reg_id)
        self._regs = {}            # reg_id -> _Registration
        self._select_cursors = {}  # (task_id, site) -> int
        self._task_seq = 0
        self._reg_seq = 0
        self._timer_slot_seq = 0
        self._activation_seq = 0
        self._steps = 0
        self.trace = []            # (task_name, event) audit-friendly log
        self._current = None

    # -- counters -------------------------------------------------------------
    def _next_task_id(self):
        self._task_seq += 1
        return self._task_seq

    def _next_reg_id(self):
        self._reg_seq += 1
        return self._reg_seq

    def _next_timer_slot(self):
        self._timer_slot_seq += 1
        return self._timer_slot_seq

    def _next_activation(self):
        self._activation_seq += 1
        return self._activation_seq

    # -- construction -----------------------------------------------------------
    def _make_ctx(self, task):
        return TaskContext(self, task)

    def _wrap(self, fn, ctx, args, kwargs):
        if inspect.isgeneratorfunction(fn):
            gen = fn(ctx, *args, **kwargs)
            if not inspect.isgenerator(gen):
                raise TypeError(f"{fn!r} did not produce a generator")
            return gen

        def _plain():
            result = fn(ctx, *args, **kwargs)
            if inspect.isgenerator(result):
                return (yield from result)
            return result

        return _plain()

    def _new_task(self, fn, args, kwargs, scope, parent, name,
                  spawn_index, deadline_stack):
        tid = self._next_task_id()
        task = _Task(id=tid, name=name, gen=None, scope=scope,
                     parent=parent, spawn_index=spawn_index,
                     deadline_stack=list(deadline_stack))
        ctx = self._make_ctx(task)
        task.ctx = ctx
        task.gen = self._wrap(fn, ctx, args, kwargs)
        handle = Handle(task, scope, spawn_index, name)
        task.handle = handle
        self._tasks[tid] = task
        return task, handle

    def scope(self, deadline=None):
        """Create a scope whose parent task is the running task (if any)."""
        parent = self._current
        abs_dl = None
        if deadline is not None:
            abs_dl = self.clock._now + _frac(deadline)
        return Scope(self, parent, self._next_activation(), deadline=abs_dl)

    # -- running ------------------------------------------------------------------
    def run(self, main_fn, *args, name="main", **kwargs):
        """Run ``main_fn(ctx, *args)`` as the root task to completion.
        Returns its value; its exception (Cancelled, TaskFailed,
        DeadlineExceeded, TrapError, DeadlockError, ...) propagates."""
        root, _ = self._new_task(main_fn, args, kwargs, scope=None,
                                 parent=None, name=name, spawn_index=-1,
                                 deadline_stack=[])
        # Root's enclosing scope gives main.ctx.scope() a parent to hang
        # child scopes from; root itself is not scope-owned.
        self._ready.append(root)
        self.trace.append((root.name, "spawn"))
        self._loop()
        if root.exc is not None:
            raise root.exc
        return root.value

    run_main = run

    def _loop(self):
        while True:
            unfinished = [t for t in self._tasks.values() if not t.done]
            if not unfinished:
                return
            if self._ready:
                self._steps += 1
                if self._steps > self.max_steps:
                    self._abort_all(TrapError(
                        "step-limit", f"exceeded {self.max_steps} steps"))
                    return
                task = self._ready.popleft()
                if task.done or task.state == "done":
                    continue
                self._run_segment(task)
                continue
            # Nobody ready: advance virtual time to the next wakeup.
            nxt = self._earliest_deadline()
            if nxt is not None:
                self._fire_due(nxt)
                continue
            self._abort_all(DeadlockError(
                "all tasks blocked with no pending timer "
                f"(names={[t.name for t in unfinished]})"))
            return

    def _run_segment(self, task):
        self._current = task
        task.state = "running"
        # wake_reason is deliberately preserved: the resuming helper
        # inspects it to decide between normal return and delivery.
        self.trace.append((task.name, "run"))
        try:
            op = next(task.gen)
        except StopIteration as stop:
            self._current = None
            self._complete(task, value=stop.value)
            return
        except BaseException as e:  # Cancelled, Trap, user errors...
            self._current = None
            # A generator that raised is closed; finally-blocks already ran.
            if isinstance(e, (KeyboardInterrupt, SystemExit)):
                raise
            self._complete(task, exc=e)
            return
        self._current = None
        self._handle_op(task, op)

    # -- completion ---------------------------------------------------------------
    def _complete(self, task, value=None, exc=None):
        if task.done:
            return
        task.done = True
        task.state = "done"
        task.value = value
        task.exc = exc
        task.waiting_on = None
        self.trace.append((task.name, "done"))
        # LIFO cleanup; an ordinary cleanup failure never replaces the
        # primary outcome (TC-C5).  A TRAP in cleanup converts the outcome
        # to that trap and outranks cancellation/errors (SC-U1/SC-X5), and
        # the remaining defers still run; a second trap in the same task
        # aborts the remaining cleanup immediately (SC-U2 double panic).
        while task.defers:
            fn = task.defers.pop()
            try:
                fn()
            except BaseException as e:
                task.cleanup_errors.append(e)
                if isinstance(e, TrapError):
                    if isinstance(task.exc, TrapError):
                        break
                    task.exc = e
        # Wake joiners and select-join waiters (FIFO by registration).
        for waiter, bid in list(getattr(task, "_join_waiters", [])):
            if waiter.state == "blocked" and waiter.block_id == bid:
                self._wake(waiter, "event")
        for waiter, bid in list(getattr(task, "_select_join_waiters", [])):
            if waiter.state == "blocked" and waiter.block_id == bid:
                self._wake(waiter, "event")

    def _abort_all(self, exc):
        for task in list(self._tasks.values()):
            if task.done:
                continue
            try:
                task.gen.close()
            except BaseException:
                pass
            self._complete(task, exc=exc)

    # -- waking / cancelling --------------------------------------------------------
    def _wake(self, task, reason):
        if task.done or task.state != "blocked":
            return
        task.state = "ready"
        task.wake_reason = reason
        task.waiting_on = None
        self._ready.append(task)
        self.trace.append((task.name, f"wake:{reason}"))

    def _request_cancel(self, task):
        if task.done or task.cancel_requested:
            task.cancel_requested = True
            return
        task.cancel_requested = True
        # Wake blocked, non-shielded tasks so the latch is delivered at
        # their current checkpoint promptly (TC-C2).  Shielded tasks keep
        # running normally; delivery resumes after the shield exits.
        if task.state == "blocked" and task.shield_depth == 0:
            self._wake(task, "cancel")
        # Transitive: tasks this task spawned via its own scopes.
        if task.scope is not None:
            pass
        for t in list(self._tasks.values()):
            if t.parent is task and not t.done:
                self._request_cancel(t)
        for sc in list(getattr(task, "scope_stack", [])):
            for h in sc.handles:
                if not h.task.done:
                    self._request_cancel(h.task)

    # -- timers ---------------------------------------------------------------------
    def _register(self, deadline: Fraction, reg: _Registration):
        rid = self._next_reg_id()
        heapq.heappush(self._heap, (deadline, rid, rid))
        self._regs[rid] = reg
        return rid

    def _reg_valid(self, reg: _Registration) -> bool:
        task = self._tasks.get(reg.task_id)
        if reg.kind == "deadline":
            return (task is not None and task.state == "blocked"
                    and task.block_id == reg.block_id
                    and task.effective_deadline() == reg.deadline_value)
        if reg.kind == "sleep":
            return (task is not None and task.state == "blocked"
                    and task.block_id == reg.block_id)
        if reg.kind in ("timer", "select-timer"):
            t = reg.timer
            return (t.armed and not t.fired and t.generation == reg.generation
                    and task is not None and task.state == "blocked"
                    and task.block_id == reg.block_id)
        return False

    def _earliest_deadline(self):
        while self._heap:
            deadline, _, rid = self._heap[0]
            reg = self._regs.get(rid)
            if reg is not None and self._reg_valid(reg):
                return deadline
            heapq.heappop(self._heap)
            self._regs.pop(rid, None)
        return None

    def _fire_due(self, target: Fraction):
        """Fire every valid registration with deadline <= target, in
        (deadline, registration sequence) order, then set the clock."""
        while self._heap and self._heap[0][0] <= target:
            deadline, _, rid = heapq.heappop(self._heap)
            reg = self._regs.pop(rid, None)
            if reg is None or not self._reg_valid(reg):
                if deadline > self.clock._now:
                    self.clock._set(deadline)
                continue
            if deadline > self.clock._now:
                self.clock._set(deadline)
            task = self._tasks[reg.task_id]
            if reg.kind == "sleep":
                self._wake(task, "event")
            elif reg.kind == "timer":
                reg.timer.fired = True
                reg.timer.armed = False
                self._wake(task, "event")
            elif reg.kind == "select-timer":
                reg.timer.fired = True
                reg.timer.armed = False
                self._wake(task, "event")
                self._wake_select_waiters_for_case(reg.case)
            elif reg.kind == "deadline":
                if task.shield_depth == 0:
                    self._wake(task, "deadline")
                # Shielded: delivery deferred to the post-shield checkpoint.
        if target > self.clock._now:
            self.clock._set(target)

    # -- operation handling ------------------------------------------------------------
    def _block(self, task, kind):
        task.state = "blocked"
        task.wake_reason = None
        task.block_id += 1
        task.block_kind = kind
        eff = task.effective_deadline()
        if eff is not None:
            self._register(eff, _Registration(
                "deadline", task.id, task.block_id, deadline_value=eff))
        return task.block_id

    def _handle_op(self, task, op):
        if isinstance(op, _YieldOp):
            task.state = "ready"
            task.wake_reason = "event"
            self._ready.append(task)
        elif isinstance(op, _SleepOp):
            bid = self._block(task, "sleep")
            self._register(op.deadline, _Registration("sleep", task.id, bid))
        elif isinstance(op, _TimerWaitOp):
            t = op.timer
            if t.fired:
                task.state = "ready"
                task.wake_reason = "event"
                self._ready.append(task)
            elif not t.armed or (t.scope is not None and t.scope.finished):
                task.state = "ready"
                task.wake_reason = "event"
                self._ready.append(task)
            else:
                bid = self._block(task, "timer")
                self._register(t.deadline, _Registration(
                    "timer", task.id, bid, generation=t.generation, timer=t))
        elif isinstance(op, _JoinOp):
            target = op.handle.task
            if target.done:
                task.state = "ready"
                task.wake_reason = "event"
                self._ready.append(task)
                return
            # Cycle check: follow target's waiting-on chain.
            cur, seen = target, set()
            cycle = False
            while cur is not None and cur.id not in seen:
                seen.add(cur.id)
                if cur is task:
                    cycle = True
                    break
                cur = cur.waiting_on
            if cycle:
                task.state = "ready"
                task.wake_reason = "deadlock"
                self._ready.append(task)
                return
            bid = self._block(task, "join")
            task.waiting_on = target
            if not hasattr(target, "_join_waiters"):
                target._join_waiters = []
            target._join_waiters.append((task, bid))
        elif isinstance(op, _SendOp):
            self._op_send(task, op)
        elif isinstance(op, _RecvOp):
            self._op_recv(task, op)
        elif isinstance(op, _SelectOp):
            bid = self._block(task, "select")
            task.waiting_on = None
            for case in op.cases:
                self._register_case_waiter(case, task, bid)
        else:
            raise TrapError("internal", f"unknown scheduler op {op!r}")

    def _op_send(self, task, op: _SendOp):
        chan = op.chan
        # Direct handoff to a blocked receiver.
        recv = self._pop_valid_recv_waiter(chan)
        if recv is not None:
            rtask, _ = recv
            rtask.received_value = op.value
            self._wake(rtask, "event")
            self._wake_select_waiters(chan)
            task.state = "ready"
            task.wake_reason = "event"
            self._ready.append(task)
            return
        # Blocked selects wanting to send?  They commit on resume; only
        # wake when the buffer could accept OR a receiver is waiting
        # (checked again on resume), so wake them to re-poll if a slot
        # is free.
        if len(chan._buffer) < chan.capacity:
            chan._buffer.append(op.value)
            self._wake_select_waiters(chan)
            task.state = "ready"
            task.wake_reason = "event"
            self._ready.append(task)
            return
        bid = self._block(task, "send")
        task.pending_send_value = op.value
        chan._send_waiters.append((task, bid, op.value))
        self._wake_select_waiters(chan)

    def _op_recv(self, task, op: _RecvOp):
        chan = op.chan
        if chan._buffer:
            task.received_value = chan._buffer.popleft()
            self._promote_sender(chan)
            task.state = "ready"
            task.wake_reason = "event"
            self._ready.append(task)
            return
        sender = self._pop_valid_send_waiter(chan)
        if sender is not None:
            stask, _, value = sender
            task.received_value = value
            self._wake(stask, "event")
            self._wake_select_waiters(chan)
            task.state = "ready"
            task.wake_reason = "event"
            self._ready.append(task)
            return
        bid = self._block(task, "recv")
        chan._recv_waiters.append((task, bid))
        self._wake_select_waiters(chan)

    def _promote_sender(self, chan: Chan):
        """After a recv freed a slot, move one blocked sender's value in."""
        sender = self._pop_valid_send_waiter(chan)
        if sender is not None:
            stask, _, value = sender
            chan._buffer.append(value)
            stask.pending_send_value = None
            self._wake(stask, "event")
            self._wake_select_waiters(chan)

    def _pop_valid_recv_waiter(self, chan):
        while chan._recv_waiters:
            task, bid = chan._recv_waiters[0]
            if task.state == "blocked" and task.block_id == bid and task.block_kind == "recv":
                chan._recv_waiters.popleft()
                return task, bid
            chan._recv_waiters.popleft()
        return None

    def _pop_valid_send_waiter(self, chan):
        while chan._send_waiters:
            task, bid, value = chan._send_waiters[0]
            if task.state == "blocked" and task.block_id == bid and task.block_kind == "send":
                chan._send_waiters.popleft()
                return task, bid, value
            chan._send_waiters.popleft()
        return None

    # -- select -----------------------------------------------------------------------
    def _register_case_waiter(self, case, task, bid):
        if case.kind == "recv":
            case.chan._select_waiters.append((task, bid))
        elif case.kind == "send":
            case.chan._select_waiters.append((task, bid))
        elif case.kind == "join":
            t = case.handle.task
            if not hasattr(t, "_select_join_waiters"):
                t._select_join_waiters = []
            t._select_join_waiters.append((task, bid))
        elif case.kind == "timer":
            t = case.timer
            if t.armed and not t.fired:
                self._register(t.deadline, _Registration(
                    "select-timer", task.id, bid, generation=t.generation,
                    timer=t, case=case))

    def _wake_select_waiters(self, chan: Chan):
        for task, bid in list(chan._select_waiters):
            if task.state == "blocked" and task.block_id == bid and task.block_kind == "select":
                self._wake(task, "event")

    def _wake_select_waiters_for_case(self, case):
        # Timer firing already woke the registering task directly.
        pass

    def _case_ready(self, case: SelectCase, task) -> bool:
        if case.kind == "recv":
            return bool(case.chan._buffer) or self._has_valid_sender(case.chan)
        if case.kind == "send":
            return (len(case.chan._buffer) < case.chan.capacity
                    or self._has_valid_receiver(case.chan))
        if case.kind == "join":
            return case.handle.task.done
        if case.kind == "timer":
            return case.timer.fired
        return False

    def _has_valid_sender(self, chan):
        return any(t.state == "blocked" and t.block_id == bid and t.block_kind == "send"
                   for t, bid, _ in chan._send_waiters)

    def _has_valid_receiver(self, chan):
        return any(t.state == "blocked" and t.block_id == bid and t.block_kind == "recv"
                   for t, bid in chan._recv_waiters)

    def _case_commit(self, case: SelectCase, task):
        if case.kind == "recv":
            chan = case.chan
            if chan._buffer:
                value = chan._buffer.popleft()
                self._promote_sender(chan)
                self._wake_select_waiters(chan)
                return value
            sender = self._pop_valid_send_waiter(chan)
            stask, _, value = sender
            self._wake(stask, "event")
            return value
        if case.kind == "send":
            chan = case.chan
            recv = self._pop_valid_recv_waiter(chan)
            if recv is not None:
                rtask, _ = recv
                rtask.received_value = case.value
                self._wake(rtask, "event")
                return case.value
            chan._buffer.append(case.value)
            self._wake_select_waiters(chan)
            return case.value
        if case.kind == "join":
            case.handle._delivered = True
            return _deliver_outcome(case.handle.task)
        if case.kind == "timer":
            return _num(case.timer.deadline)
        raise TrapError("internal", f"unknown select case {case.kind!r}")

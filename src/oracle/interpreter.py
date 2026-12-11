"""Tree-walk interpreter for the Nova oracle subset, extended to Model B.

Semantics pinned by SPEC-0001 (Numerics row) + text.md (Display row):
  * ints are i64; runtime overflow / div0 / min/-1 trap with exit code 101,
    never wrap. Literal overflow is a ParseError (compile time), see parser.
  * shifts (SEMANTICS.md §4, delta<</delta>>): amount outside [0, 64) traps
    "bad-shift" (101); `<<` is exact `a * 2**s` through `_checked` (a result
    outside i64 traps "overflow" -- §4's "result in width" read with the
    never-wrap rule, the interpretation flagged in proofs/NUMERIC-TRAPS.md);
    `>>` is arithmetic (sign-extending floor). The oracle skeleton does no
    constant folding, so a literal bad amount also traps here instead of
    being the full-spec CL-0 `NOVA-OP004` compile error.
  * evaluation is strictly left-to-right: binary operands, call arguments,
    let/assign RHS, each in source order. && / || short-circuit.
  * print(x) is the only output effect; it goes to FakeWorld (recorded,
    optionally streamed to a sink by the CLI). Display: no quotes, bool as
    true/false.
Errors the real compiler would reject statically (type/name/arity) surface
here as uncatchable Traps (exit 101) because this skeleton has no checker.

Model B (GRAMMAR.md section 6) concurrency is wired through the
deterministic cooperative scheduler in src/runtime/scheduler.py via the
adapter in this module: every interpreter execution function is a Python
generator, and each Nova task is driven by one scheduler task.  Pure
computation between checkpoints never yields to the scheduler; suspension
(checkpoints) happens exactly at join / chan send / chan recv / select /
sleep / scope-exit auto-join, as the spec requires.  Surface constructs:

  scope { ... }        structured owner; exit auto-joins in spawn order,
                       first undelivered error (spawn order) wins and
                       siblings are cancelled + cleaned up first (SC-J1).
  spawn { ... }        only inside scope{}; returns a HandleValue captured
                       by value-copy of the visible bindings at spawn.
  h.join() / join(h)   consuming join (checkpoint); double join and join
                       after scope exit trap.
  select { g => r, _ => r }
                       g is recv(ch)/ch.recv(), send(ch,v)/ch.send(v),
                       h.join(), or sleep(d); fair rotated-cursor choice
                       (scheduler).  The winning operation's value is bound
                       to `it` inside the arm (oracle host choice: the
                       grammar fixes no binding syntax).  `_` is the
                       default arm, taken only when nothing is ready.
  shield { ... }       suppresses cancellation delivery inside; delivery
                       resumes at the first checkpoint after the shield.
                       Never suppresses traps.
  chan<T>(capacity: N) bounded channel, N > 0 required (trap otherwise);
                       also chan(capacity: N) / chan(N) tolerated.
  send(ch, v) / ch.send(v), recv(ch) / ch.recv(), sleep(n)  (checkpoints;
                       sleep is in scheduler virtual-time units).
  defer expr; / defer { ... }   LIFO per block frame, on every exit path
                       (fallthrough/return/break/continue/trap/cancel).
                       Bound to the binding places visible at registration
                       (snapshot of dicts, shared _Binding objects).

Effect sets `!{...}` (incl. Suspend/ThreadSpawn) are parsed and dropped:
the oracle enforces no effects.  Scheduler exceptions are converted at
task/scope boundaries: child traps keep their Trap kind/exit 101, other
child failures surface as Trap("task-failed", ...), deadlock as
Trap("deadlock", ...), root cancellation as Trap("cancelled", ...).
"""
from __future__ import annotations
import sys
from dataclasses import dataclass, field
from pathlib import Path
from . import ast_nodes as A
from .lexer import ParseError  # re-exported
from .parser import I64_MAX, I64_MIN, parse

__all__ = ["Trap", "FakeWorld", "Interpreter", "run_source", "display",
           "RunResult", "ParseError", "HandleValue", "ChanValue"]


def _load_scheduler():
    """Import src/runtime/scheduler.py (PYTHONPATH=src normally suffices;
    fall back to a path load relative to this package otherwise)."""
    try:
        from runtime import scheduler
        return scheduler
    except ImportError:
        import importlib.util
        path = Path(__file__).resolve().parent.parent / "runtime" / "scheduler.py"
        spec = importlib.util.spec_from_file_location("nova_runtime_scheduler", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module


_sched = _load_scheduler()
Scheduler = _sched.Scheduler
_SchedChan = _sched.Chan
_TrapError = _sched.TrapError
_Cancelled = _sched.Cancelled
_DeadlineExceeded = _sched.DeadlineExceeded
_DeadlockError = _sched.DeadlockError
_TaskFailed = _sched.TaskFailed
_BUILTINS = {"print", "chan", "send", "recv", "sleep", "join"}


class Trap(Exception):
    """Uncatchable runtime trap; process exit code is always 101."""
    exit_code = 101
    def __init__(self, kind: str, message: str = ""):
        super().__init__(f"{kind}: {message}" if message else kind)
        self.kind, self.message = kind, message


def display(value) -> str:
    if type(value) is bool: return "true" if value else "false"
    if type(value) is int: return str(value)
    if type(value) is str: return value
    if value is None: return ""
    raise Trap("type", f"value of type {type(value).__name__} has no Display")


def _is_int(v): return type(v) is int
def _is_bool(v): return type(v) is bool


def _typename(v) -> str:
    if _is_bool(v): return "bool"
    if _is_int(v): return "i64"
    if type(v) is str: return "Str"
    if v is None: return "Unit"
    if isinstance(v, HandleValue): return "Handle"
    if isinstance(v, ChanValue): return "Chan"
    return type(v).__name__


class FakeWorld:
    """Deterministic stand-in for the console. Records every print in order.

    `sink` (default None) is called with each printed line as it happens --
    the CLI uses it to stream; tests leave it None and inspect `.lines`.
    """
    def __init__(self, sink=None):
        self.lines: list[str] = []
        self.events: list[tuple[str, str]] = []
        self._sink = sink
    def print(self, value) -> None:
        text = display(value)
        self.lines.append(text)
        self.events.append(("print", text))
        if self._sink is not None: self._sink(text)
    @property
    def output(self) -> str:
        return "".join(ln + "\n" for ln in self.lines)


class _Return(Exception):
    def __init__(self, value): self.value = value
class _Break(Exception): pass
class _Continue(Exception): pass


@dataclass
class _Binding:
    value: object
    mutable: bool


@dataclass
class _Defer:
    body: object                    # expr | BlockStmt
    scopes: list                    # snapshot [dict(s) for s in env.scopes]


class ChanValue:
    """Oracle value wrapping one scheduler bounded channel."""
    __slots__ = ("chan",)
    def __init__(self, chan): self.chan = chan
    @property
    def capacity(self): return self.chan.capacity
    def __repr__(self): return f"ChanValue(capacity={self.capacity})"


@dataclass
class _ScopeRecord:
    sched_scope: object = None      # runtime.scheduler.Scope
    handles: list = field(default_factory=list)  # HandleValue, spawn order
    finished: bool = False


class HandleValue:
    """Oracle Handle<T>: scope-bound spawn result, consumed by join()."""
    __slots__ = ("handle", "record", "delivered")
    def __init__(self, handle, record):
        self.handle = handle        # runtime.scheduler.Handle
        self.record = record        # _ScopeRecord owning the spawn
        self.delivered = False
    @property
    def spawn_index(self): return self.handle.spawn_index
    def __repr__(self): return f"HandleValue(#{self.spawn_index})"


@dataclass
class _Env:
    """Per-task execution state.  One _Env per scheduler task; generators
    of different tasks never share one, so interleaving cannot corrupt
    another task's scopes/frames/scope stack."""
    ctx: object                     # runtime.scheduler.TaskContext
    scopes: list = field(default_factory=list)        # list[dict[str,_Binding]]
    defer_frames: list = field(default_factory=list)  # list[list[_Defer]]
    scope_stack: list = field(default_factory=list)   # list[_ScopeRecord]


def _convert_sched_error(e) -> Exception:
    """Map a scheduler-boundary exception to the exception the oracle task
    should observe: oracle Trap / scheduler Cancelled / DeadlineExceeded."""
    if isinstance(e, Trap):
        return e
    if isinstance(e, _TrapError):
        return Trap(e.kind, e.message)
    if isinstance(e, _TaskFailed):
        cause = e.cause
        if isinstance(cause, Trap):
            return cause
        if isinstance(cause, _TrapError):
            return Trap(cause.kind, cause.message)
        if isinstance(cause, (_Cancelled, _DeadlineExceeded)):
            return cause
        if isinstance(cause, _DeadlockError):
            return Trap("deadlock", str(cause))
        return Trap("task-failed", f"spawned task failed: {cause!r}")
    if isinstance(e, _DeadlockError):
        return Trap("deadlock", str(e))
    if isinstance(e, (_Cancelled, _DeadlineExceeded)):
        return e
    return Trap("task-failed", f"scheduler error: {e!r}")


def _trap_from_sched_error(e) -> Trap:
    """_convert_sched_error lifted to a Trap (for run_source boundaries)."""
    conv = _convert_sched_error(e)
    if isinstance(conv, Trap):
        return conv
    if isinstance(conv, _Cancelled):
        return Trap("cancelled", str(conv) or "task cancelled")
    if isinstance(conv, _DeadlineExceeded):
        return Trap("deadline", str(conv) or "deadline exceeded")
    return conv


@dataclass
class RunResult:
    value: object
    world: FakeWorld
    exit_code: int = 0


@dataclass
class Interpreter:
    functions: dict = field(default_factory=dict)
    world: FakeWorld = field(default_factory=FakeWorld)
    max_steps: int = 1_000_000
    steps: int = 0

    # -- entry points --
    def load(self, decls: list) -> None:
        for d in decls:
            if d.name in self.functions:
                raise Trap("duplicate-fn", f"fn {d.name!r} defined twice")
            self.functions[d.name] = d

    def run_main(self):
        """Legacy synchronous entry: drives fn main() through the scheduler
        and returns its value (raises Trap).  Prefer run_source()."""
        if "main" not in self.functions:
            raise Trap("no-main", "program has no fn main()")
        return self.call_function("main", [])

    def call_function(self, name: str, arg_values: list):
        """Legacy synchronous entry (see run_main).  Internal task code uses
        _call_function_gen directly with the task's _Env."""
        if name not in self.functions:
            raise Trap("unbound", f"unknown fn {name!r}")
        def make(ctx):
            env = _Env(ctx=ctx)
            return (yield from self._call_function_gen(name, list(arg_values), env))
        return self._drive(make)

    def _drive(self, make_gen, scheduler=None):
        sched = scheduler or Scheduler(max_steps=max(100_000, 4 * self.max_steps))
        def _root(ctx):
            return (yield from make_gen(ctx))
        old = sys.getrecursionlimit()
        if old < 10000: sys.setrecursionlimit(10000)
        try:
            return sched.run(_root)
        except Trap:
            raise
        except RecursionError:
            raise Trap("stack-overflow", "recursion depth exceeded the oracle limit") from None
        except BaseException as e:
            raise _trap_from_sched_error(e) from None
        finally:
            if sys.getrecursionlimit() != old: sys.setrecursionlimit(old)

    # -- helpers --
    def _step(self):
        self.steps += 1
        if self.steps > self.max_steps:
            raise Trap("step-limit", f"exceeded {self.max_steps} steps (infinite loop?)")

    @staticmethod
    def _lookup(scopes, name):
        for scope in reversed(scopes):
            if name in scope: return scope[name]
        return None

    @staticmethod
    def _checked(v: int) -> int:
        if v < I64_MIN or v > I64_MAX:
            raise Trap("overflow", f"i64 overflow ({v})")
        return v

    @staticmethod
    def _require_bool(v, what):
        if not _is_bool(v):
            raise Trap("type", f"{what} must be bool, got {type(v).__name__}")
        return v

    @staticmethod
    def _require_chan(v, what):
        if not isinstance(v, ChanValue):
            raise Trap("type", f"{what} needs a Chan, got {_typename(v)}")
        return v.chan

    @staticmethod
    def _require_handle(v, what):
        if not isinstance(v, HandleValue):
            raise Trap("type", f"{what} needs a Handle, got {_typename(v)}")
        return v

    @staticmethod
    def _require_duration(v, what):
        if not _is_int(v):
            raise Trap("type", f"{what} needs an i64 duration, got {_typename(v)}")
        if v < 0:
            raise Trap("value", f"{what} duration must be >= 0, got {v}")
        return v

    @staticmethod
    def _reject_labels(labelled_args, what):
        for label, _v in labelled_args:
            if label is not None:
                raise Trap("type", f"labelled argument {label!r} unsupported for {what} "
                                   "(only chan(capacity: N) takes a label)")

    # -- function calls (generator core) --
    def _call_function_gen(self, name: str, arg_values: list, env: _Env):
        decl = self.functions[name]
        env.scopes.append({p: _Binding(v, False) for p, v in zip(decl.params, arg_values)})
        try:
            return (yield from self._exec_block(decl.body, env))
        except _Return as r:
            return r.value
        finally:
            env.scopes.pop()

    # -- block frames + defers --
    def _exec_block(self, block: A.BlockStmt, env: _Env):
        env.scopes.append({})
        frame: list = []
        env.defer_frames.append(frame)
        exc = None
        result = None
        try:
            for stmt in block.stmts:
                result = yield from self._exec_stmt(stmt, env)
        except Exception as e:
            exc = e
        exc = yield from self._run_frame_defers(frame, env, exc)
        env.defer_frames.pop()
        env.scopes.pop()
        if exc is not None:
            raise exc
        return result

    def _run_frame_defers(self, frame: list, env: _Env, primary):
        """Pop defer entries LIFO (pop-then-run), folding failures into the
        primary outcome: a Trap in cleanup converts the outcome and the
        remaining defers still run; a second Trap during a Trap unwind
        aborts the remaining cleanup (simplified SC-U2 double panic)."""
        while frame:
            entry = frame.pop()
            try:
                yield from self._exec_defer(entry, env)
            except (_Return, _Break, _Continue):
                t = Trap("defer-control",
                         "defer body cannot return/break/continue out of its block")
                if isinstance(primary, Trap):
                    frame.clear(); return t
                primary = t
            except Trap as t:
                if isinstance(primary, Trap):
                    frame.clear(); return t
                primary = t
            except Exception as e:  # Cancelled etc. raised inside cleanup
                if primary is None:
                    primary = e
                # during a Trap unwind (or after a sealed control exit) a
                # non-trap cleanup failure never replaces the primary outcome
        return primary

    def _exec_defer(self, entry: _Defer, env: _Env):
        saved = env.scopes
        env.scopes = list(entry.scopes)
        try:
            if isinstance(entry.body, A.BlockStmt):
                return (yield from self._exec_block(entry.body, env))
            return (yield from self._eval(entry.body, env))
        finally:
            env.scopes = saved

    # -- statements --
    def _exec_stmt(self, stmt, env: _Env):
        self._step()
        if isinstance(stmt, A.Let):
            value = yield from self._eval(stmt.value, env)  # RHS before binding (outer x visible)
            env.scopes[-1][stmt.name] = _Binding(value, stmt.mutable)
            return None
        if isinstance(stmt, A.Assign):
            value = yield from self._eval(stmt.value, env)
            bind = self._lookup(env.scopes, stmt.name)
            if bind is None: raise Trap("unbound", f"assignment to unbound name {stmt.name!r}")
            if not bind.mutable: raise Trap("immutable", f"cannot assign to immutable {stmt.name!r}")
            bind.value = value
            return None
        if isinstance(stmt, A.Defer):
            if not env.defer_frames:
                raise Trap("internal", "defer outside any block frame")
            env.defer_frames[-1].append(
                _Defer(stmt.body, [dict(s) for s in env.scopes]))
            return None
        if isinstance(stmt, A.ExprStmt):
            return (yield from self._eval(stmt.expr, env))
        if isinstance(stmt, A.If):
            return (yield from self._exec_if(stmt, env))
        if isinstance(stmt, A.While):
            while True:
                self._step()
                if not self._require_bool((yield from self._eval(stmt.cond, env)), "while condition"):
                    break
                try:
                    yield from self._exec_block(stmt.body, env)
                except _Break: break
                except _Continue: continue
            return None
        if isinstance(stmt, A.Break): raise _Break()
        if isinstance(stmt, A.Continue): raise _Continue()
        if isinstance(stmt, A.Return):
            raise _Return(None if stmt.value is None else (yield from self._eval(stmt.value, env)))
        raise Trap("internal", f"unknown statement {type(stmt).__name__}")

    def _exec_if(self, stmt: A.If, env: _Env):
        if self._require_bool((yield from self._eval(stmt.cond, env)), "if condition"):
            return (yield from self._exec_block(stmt.then_body, env))
        if isinstance(stmt.else_body, A.If):
            return (yield from self._exec_if(stmt.else_body, env))
        if stmt.else_body is not None:
            return (yield from self._exec_block(stmt.else_body, env))
        return None

    # -- scope{} / spawn{} / join --
    def _exec_scope(self, expr: A.Scope, env: _Env):
        """scope{body}: host frame defers pop only AFTER the auto-join
        (SC-J0/J1.5); children are joined in spawn order on every exit."""
        record = _ScopeRecord(sched_scope=env.ctx.scope())
        sched_scope = record.sched_scope
        with sched_scope:
            env.scope_stack.append(record)
            env.scopes.append({})
            frame: list = []
            env.defer_frames.append(frame)
            exc = None
            result = None
            try:
                for stmt in expr.body.stmts:
                    result = yield from self._exec_stmt(stmt, env)
            except Exception as e:
                exc = e
            replacement = None
            try:
                replacement = yield from self._finish_scope(record, env, exc)
            except Exception as e:
                replacement = e  # unconverted winner from the fallthrough path
            if replacement is not None:
                exc = replacement
            record.finished = True
            exc = yield from self._run_frame_defers(frame, env, exc)
            env.defer_frames.pop()
            env.scopes.pop()
            env.scope_stack.pop()
        if exc is not None:
            raise exc
        return result

    def _finish_scope(self, record: _ScopeRecord, env: _Env, host_exc):
        """Run scheduler Scope.finish (spawn-order auto-join).  Returns a
        replacement exception only when a sealed control exit (return /
        break / continue crossing the scope) is replaced by a child
        error/trap/deadline (SC-J3); raises the converted winner on the
        plain fallthrough path; suppresses child outcomes when the host
        already trapped/was cancelled (host outcome seals first)."""
        sched_scope = record.sched_scope
        try:
            if host_exc is None:
                try:
                    yield from sched_scope.finish(env.ctx)
                except BaseException as e:
                    raise _convert_sched_error(e)
            elif isinstance(host_exc, (_Return, _Break, _Continue)):
                try:
                    yield from sched_scope.finish(env.ctx)
                except BaseException as e:
                    conv = _convert_sched_error(e)
                    if isinstance(conv, (Trap, _DeadlineExceeded)):
                        return conv
            else:
                sched_scope.cancel()
                try:
                    yield from sched_scope.finish(env.ctx)
                except BaseException:
                    pass  # host trap/cancel seals; child outcomes suppressed
            return None
        finally:
            record.finished = True
            for hv in record.handles:
                hv.delivered = True

    def _spawn(self, expr: A.Spawn, env: _Env) -> HandleValue:
        """spawn{block} (not a checkpoint): register the child with the
        innermost enclosing scope; it first runs at the parent's next
        checkpoint.  Captured bindings are place snapshots at spawn."""
        if not env.scope_stack:
            raise Trap("spawn-outside-scope", "spawn{} needs an enclosing scope{}")
        record = env.scope_stack[-1]
        if record.finished or record.sched_scope.finished:
            raise Trap("scope-exited", "spawn into a finished scope")
        snapshot = [dict(s) for s in env.scopes]
        block = expr.body
        interp = self

        def _task(ctx):
            child = _Env(ctx=ctx, scopes=[dict(s) for s in snapshot])
            try:
                return (yield from interp._exec_block(block, child))
            except _Return as r:
                return r.value  # lenient: return inside spawn = task tail
            except (_Break, _Continue):
                raise Trap("task-boundary",
                           "break/continue inside spawn{} has no loop in the spawned task")

        sched_handle = record.sched_scope.spawn(_task, name=f"spawn{len(record.handles)}")
        hv = HandleValue(sched_handle, record)
        record.handles.append(hv)
        return hv

    def _join_handle(self, hv: HandleValue, env: _Env):
        """Consuming join (checkpoint).  Child traps keep kind/exit 101;
        child cancellation/deadline propagate as such; other child errors
        become Trap('task-failed')."""
        if hv.delivered:
            raise Trap("double-join", f"handle #{hv.spawn_index} was already joined")
        if hv.record.finished:
            raise Trap("scope-exited", f"handle #{hv.spawn_index} outlived its scope")
        try:
            value = yield from env.ctx.join(hv.handle)
        except (_Cancelled, _DeadlineExceeded):
            raise  # joiner itself cancelled at the checkpoint; not delivered
        except BaseException as e:
            hv.delivered = True
            raise _convert_sched_error(e)
        hv.delivered = True
        return value

    # -- select --
    def _is_builtin_name(self, name, env: _Env) -> bool:
        return name in _BUILTINS and name not in self.functions \
            and self._lookup(env.scopes, name) is None

    def _eval_args(self, raw_args, env: _Env):
        """Evaluate call/method arguments strictly left-to-right.
        Returns [(label-or-None, value), ...]."""
        out = []
        for a in raw_args:
            if isinstance(a, A.Labelled):
                out.append((a.label, (yield from self._eval(a.expr, env))))
            else:
                out.append((None, (yield from self._eval(a, env))))
        return out

    def _select_case_for_guard(self, guard, env: _Env):
        """Build one scheduler SelectCase from a guard expression, evaluating
        its operands left-to-right without performing the operation.
        Returns (case, HandleValue-or-None)."""
        if isinstance(guard, A.Call) and isinstance(guard.callee, A.Var) \
                and self._is_builtin_name(guard.callee.name, env):
            name = guard.callee.name
            labelled = yield from self._eval_args(guard.args, env)
            self._reject_labels(labelled, f"select guard {name}()")
            args = [v for _l, v in labelled]
            if name == "recv":
                if len(args) != 1: raise Trap("arity", f"recv takes 1 argument, got {len(args)}")
                return env.ctx.on_recv(self._require_chan(args[0], "recv")), None
            if name == "send":
                if len(args) != 2: raise Trap("arity", f"send takes 2 arguments, got {len(args)}")
                return env.ctx.on_send(self._require_chan(args[0], "send"), args[1]), None
            if name == "sleep":
                if len(args) != 1: raise Trap("arity", f"sleep takes 1 argument, got {len(args)}")
                return env.ctx.on_timer(self._require_duration(args[0], "sleep")), None
            if name == "join":
                if len(args) != 1: raise Trap("arity", f"join takes 1 argument, got {len(args)}")
                hv = self._require_handle(args[0], "join")
                self._check_joinable(hv)
                return env.ctx.on_join(hv.handle), hv
            # print/chan are not select guards: fall through to the trap below
            raise Trap("type", f"{name}() cannot be a select guard "
                               "(use recv/send/join/sleep)")
        if isinstance(guard, A.MethodCall):
            obj = yield from self._eval(guard.obj, env)
            labelled = yield from self._eval_args(guard.args, env)
            self._reject_labels(labelled, f"select guard .{guard.name}()")
            args = [v for _l, v in labelled]
            if isinstance(obj, ChanValue) and guard.name == "recv":
                if args: raise Trap("arity", f"recv takes 0 arguments, got {len(args)}")
                return env.ctx.on_recv(obj.chan), None
            if isinstance(obj, ChanValue) and guard.name == "send":
                if len(args) != 1: raise Trap("arity", f"send takes 1 argument, got {len(args)}")
                return env.ctx.on_send(obj.chan, args[0]), None
            if isinstance(obj, HandleValue) and guard.name == "join":
                if args: raise Trap("arity", f"join takes 0 arguments, got {len(args)}")
                self._check_joinable(obj)
                return env.ctx.on_join(obj.handle), obj
            raise Trap("type", f"{_typename(obj)}.{guard.name}() cannot be a select guard "
                               "(use recv/send/join)")
        yield from self._eval(guard, env)  # side effects happen, then reject
        raise Trap("type", "select arm guard must be a recv/send/join/sleep operation")

    @staticmethod
    def _check_joinable(hv: HandleValue):
        if hv.delivered:
            raise Trap("double-join", f"handle #{hv.spawn_index} was already joined")
        if hv.record.finished:
            raise Trap("scope-exited", f"handle #{hv.spawn_index} outlived its scope")

    def _eval_select(self, expr: A.Select, env: _Env):
        if not expr.arms:
            raise Trap("type", "select{} needs at least one arm")
        cases = []
        case_map = []  # scheduler case index -> (arm, HandleValue|None)
        default_arm = None
        for arm in expr.arms:
            if arm.guard is None:
                if default_arm is None:
                    default_arm = arm
                continue  # extra `_` arms are unreachable (first default wins)
            case, hv = yield from self._select_case_for_guard(arm.guard, env)
            cases.append(case)
            case_map.append((arm, hv))
        try:
            if default_arm is None:
                sel = yield from env.ctx.select(*cases, site=id(expr))
            else:
                sel = yield from env.ctx.select(*cases, site=id(expr), default=None)
        except BaseException as e:
            if isinstance(e, (_Cancelled, _DeadlineExceeded)):
                raise
            raise _convert_sched_error(e)
        if sel.index == -1:
            arm, value = default_arm, None
        else:
            arm, hv = case_map[sel.index]
            value = sel.value
            if hv is not None:
                hv.delivered = True
        env.scopes.append({"it": _Binding(value, False)})
        try:
            if isinstance(arm.result, A.BlockStmt):
                return (yield from self._exec_block(arm.result, env))
            return (yield from self._eval(arm.result, env))
        finally:
            env.scopes.pop()

    # -- expressions (strictly left-to-right) --
    def _eval(self, expr, env: _Env):
        self._step()
        if isinstance(expr, A.IntLit): return expr.value
        if isinstance(expr, A.StrLit): return expr.value
        if isinstance(expr, A.BoolLit): return expr.value
        if isinstance(expr, A.Var):
            bind = self._lookup(env.scopes, expr.name)
            if bind is None: raise Trap("unbound", f"unbound name {expr.name!r}")
            return bind.value
        if isinstance(expr, A.Unary):
            v = yield from self._eval(expr.operand, env)
            if expr.op == "!": return not self._require_bool(v, "operand of '!'")
            if not _is_int(v): raise Trap("type", f"operand of unary '-' must be int, got {type(v).__name__}")
            return self._checked(-v)
        if isinstance(expr, A.Binary):
            return (yield from self._eval_binary(expr, env))
        if isinstance(expr, A.Call):
            return (yield from self._eval_call(expr, env))
        if isinstance(expr, A.MethodCall):
            return (yield from self._eval_method(expr, env))
        if isinstance(expr, A.Field):
            obj = yield from self._eval(expr.obj, env)
            raise Trap("type", f"{_typename(obj)} has no field {expr.name!r} in this subset")
        if isinstance(expr, A.Spawn):
            return self._spawn(expr, env)
        if isinstance(expr, A.Scope):
            return (yield from self._exec_scope(expr, env))
        if isinstance(expr, A.Shield):
            with env.ctx.shield():
                return (yield from self._exec_block(expr.body, env))
        if isinstance(expr, A.Select):
            return (yield from self._eval_select(expr, env))
        raise Trap("internal", f"unknown expression {type(expr).__name__}")

    def _eval_binary(self, expr: A.Binary, env: _Env):
        op = expr.op
        if op == "&&":
            left = self._require_bool((yield from self._eval(expr.left, env)), "operand of '&&'")
            if not left: return False  # short-circuit: right never evaluated
            return self._require_bool((yield from self._eval(expr.right, env)), "operand of '&&'")
        if op == "||":
            left = self._require_bool((yield from self._eval(expr.left, env)), "operand of '||'")
            if left: return True
            return self._require_bool((yield from self._eval(expr.right, env)), "operand of '||'")
        left = yield from self._eval(expr.left, env)    # left...
        right = yield from self._eval(expr.right, env)  # ...then right, always in this order
        ints = _is_int(left) and _is_int(right)
        if op == "==" or op == "!=":
            if type(left) is not type(right) and not (left is None and right is None):
                raise Trap("type", f"cannot compare {type(left).__name__} with {type(right).__name__}")
            return (left == right) if op == "==" else (left != right)
        if op in ("<", "<=", ">", ">="):
            if not (ints or (type(left) is str and type(right) is str)):
                raise Trap("type", f"'{op}' needs two ints or two strings")
            return {"<": left < right, "<=": left <= right,
                    ">": left > right, ">=": left >= right}[op]
        if op == "+" and type(left) is str and type(right) is str:
            return left + right
        if not ints:
            raise Trap("type", f"'{op}' needs int operands, got "
                               f"{type(left).__name__} and {type(right).__name__}")
        if op in ("<<", ">>"):
            # Amount is validated only after both operands evaluated (SM-E2
            # left-to-right, then delta; SEMANTICS.md §4). Width is 64: the
            # oracle's only integer type is i64.
            if right < 0 or right >= 64:
                raise Trap("bad-shift", f"shift amount {right} outside [0, 64) for i64")
            if op == "<<":
                # Python `<<` on a non-negative amount is exact a * 2**s;
                # _checked traps "overflow" when it leaves i64 (never wraps).
                return self._checked(left << right)
            # Python `>>` is arithmetic/floor for negative left too; the
            # result is always in range, but route it through _checked anyway.
            return self._checked(left >> right)
        if op == "+": return self._checked(left + right)
        if op == "-": return self._checked(left - right)
        if op == "*": return self._checked(left * right)
        if op in ("/", "%"):
            if right == 0: raise Trap("div0", f"integer {'/' if op == '/' else '%'} by zero")
            if left == I64_MIN and right == -1:
                raise Trap("overflow", "i64 min / -1 overflows")
            q = abs(left) // abs(right)
            if (left < 0) != (right < 0): q = -q  # truncating division (Nova/C style)
            return q if op == "/" else left - q * right
        raise Trap("internal", f"unknown operator {op!r}")

    def _eval_call(self, expr: A.Call, env: _Env):
        # Callee identity resolved first, then args strictly left-to-right,
        # then arity checked -- so arg side effects precede an arity trap.
        name = expr.callee.name if isinstance(expr.callee, A.Var) else None
        is_builtin = name is not None and self._is_builtin_name(name, env)
        if name is not None and name not in self.functions and not is_builtin:
            yield from self._eval(expr.callee, env)  # raises unbound / yields non-callable value
            raise Trap("type", f"{name!r} is not a function")
        if name is None:
            yield from self._eval(expr.callee, env)
            raise Trap("type", "only named functions can be called in this subset")
        labelled_args = yield from self._eval_args(expr.args, env)
        if is_builtin:
            return (yield from self._eval_builtin(name, labelled_args, env))
        self._reject_labels(labelled_args, f"call to {name}()")
        args = [v for _l, v in labelled_args]
        decl = self.functions[name]
        if len(args) != len(decl.params):
            raise Trap("arity", f"{name} takes {len(decl.params)} argument(s), got {len(args)}")
        return (yield from self._call_function_gen(name, args, env))

    def _eval_builtin(self, name: str, labelled_args, env: _Env):
        args = [v for _l, v in labelled_args]
        if name == "chan":
            return self._make_chan(labelled_args)
        self._reject_labels(labelled_args, f"{name}()")
        if name == "print":
            if len(args) != 1:
                raise Trap("arity", f"print takes 1 argument, got {len(args)}")
            self.world.print(args[0])
            return None
        if name == "send":
            if len(args) != 2:
                raise Trap("arity", f"send takes 2 arguments, got {len(args)}")
            chan = self._require_chan(args[0], "send")
            yield from env.ctx.send(chan, args[1])  # checkpoint
            return None
        if name == "recv":
            if len(args) != 1:
                raise Trap("arity", f"recv takes 1 argument, got {len(args)}")
            chan = self._require_chan(args[0], "recv")
            return (yield from env.ctx.recv(chan))  # checkpoint
        if name == "sleep":
            if len(args) != 1:
                raise Trap("arity", f"sleep takes 1 argument, got {len(args)}")
            yield from env.ctx.sleep(self._require_duration(args[0], "sleep"))  # checkpoint
            return None
        if name == "join":
            if len(args) != 1:
                raise Trap("arity", f"join takes 1 argument, got {len(args)}")
            return (yield from self._join_handle(self._require_handle(args[0], "join"), env))
        raise Trap("internal", f"unknown builtin {name!r}")

    def _make_chan(self, labelled_args) -> ChanValue:
        """chan<T>(capacity: N): exactly one positive capacity, labelled or
        (tolerated) positional.  Missing/zero/negative/duplicated capacity
        traps (the real checker requires a comptime-constant N > 0)."""
        values = []
        for label, v in labelled_args:
            if label is not None and label != "capacity":
                raise Trap("type", f"chan() unknown label {label!r} (only capacity:)")
            values.append(v)
        if not values:
            raise Trap("capacity", "chan<T>(capacity: N) requires a capacity > 0")
        if len(values) > 1:
            raise Trap("arity", f"chan takes one capacity, got {len(values)}")
        cap = values[0]
        if not _is_int(cap):
            raise Trap("type", f"chan capacity must be i64, got {_typename(cap)}")
        if cap < 1:
            raise Trap("capacity", f"chan capacity must be > 0, got {cap}")
        return ChanValue(_SchedChan(cap))

    def _eval_method(self, expr: A.MethodCall, env: _Env):
        obj = yield from self._eval(expr.obj, env)          # receiver...
        labelled_args = yield from self._eval_args(expr.args, env)  # ...then args L-to-R
        self._reject_labels(labelled_args, f".{expr.name}()")
        args = [v for _l, v in labelled_args]
        if isinstance(obj, HandleValue) and expr.name == "join":
            if args: raise Trap("arity", f"join takes 0 arguments, got {len(args)}")
            return (yield from self._join_handle(obj, env))
        if isinstance(obj, ChanValue) and expr.name == "send":
            if len(args) != 1: raise Trap("arity", f"send takes 1 argument, got {len(args)}")
            yield from env.ctx.send(obj.chan, args[0])  # checkpoint
            return None
        if isinstance(obj, ChanValue) and expr.name == "recv":
            if args: raise Trap("arity", f"recv takes 0 arguments, got {len(args)}")
            return (yield from env.ctx.recv(obj.chan))  # checkpoint
        raise Trap("type", f"{_typename(obj)} has no method {expr.name!r} in this subset "
                           "(Handle.join / Chan.send / Chan.recv only)")


def run_source(source: str, world: FakeWorld | None = None,
               max_steps: int = 1_000_000, scheduler=None) -> RunResult:
    """Parse + run fn main() on the deterministic scheduler.  Raises Trap
    (exit 101) or ParseError.  A Trap preserves whatever FakeWorld already
    printed before trapping.  `scheduler` may supply a preconfigured
    runtime.scheduler.Scheduler (e.g. with an inspected VirtualClock)."""
    interp = Interpreter(world=world or FakeWorld(), max_steps=max_steps)
    interp.load(parse(source))
    if "main" not in interp.functions:
        raise Trap("no-main", "program has no fn main()")
    def make(ctx):
        env = _Env(ctx=ctx)
        return (yield from interp._call_function_gen("main", [], env))
    value = interp._drive(make, scheduler=scheduler)
    return RunResult(value=value, world=interp.world, exit_code=0)

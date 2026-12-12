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

Aggregates/match (GRAMMAR.md sections 3.4, 5.1, 5): `struct` decls with
named fields, struct literals, field read/assign; `enum` decls with
leading-dot variants (tuple payloads and struct-body variants), dotted
`.Ctor` construction (plus the bare builtin `Ok`/`Err`/`Some`/`None`
spellings the first10 examples use), and `match` with literal / binding /
wildcard / ctor / struct / tuple patterns, `|` alternatives, `@` whole
binds, and `when` guards (pattern modes `&`/`move`/`inout` are parsed and
dropped -- there is no borrow/move checker). Aggregate values are trees:
they are cloned on binding/assignment/call/return (SM-V2 host pinning),
equality is structural and type-strict (bool is not int), and there is
no Display for aggregates (IX-TYPE: Array/Tensor have none either).
Minimal indexed/sequence support so examples/first10 runs:
list literals (flat -> Array, uniform nested -> Tensor), index reads and
writes, `len`, `for` over collections/`a..b`/`a..=b` ranges/`chars(s)`
scalar iteration, string interpolation holes with Display, mutable
String `push_str`/`push`/`to_owned` place write-back, an oracle-host
`Vec` (push/pop/get/len), and
`reshape`/`reshape_checked[Target]` (closed targets only). `fail e;` /
`fail e` arms and postfix `?` convert at the fn/task boundary to a
`Result.Err` (identity `From` only -- see README "Non-goals").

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

Actors (spec/actors.md v1 slice, on the same scheduler): `spawn_actor(capacity:
N, init: S, handler)` inside `scope{}` returns `Ok(ActorRef)` and spawns the
handler as a scope task; `post(&ref, m)` is nonblocking (`Err(.MailboxFull)`
when pending == capacity), `send(&ref, m)` blocks for a slot, `ask(&ref, m)`
blocks for the reply, `stop(&ref)` is idempotent.  Pending-slot accounting,
handler `Err` terminal `Failed` to standing askers then `Stopped` to later
callers, `Ok((s, None))` to an ask as `Err(.NoReply)`, and handler traps exit
101 are implemented on per-ask reply chans + a wakeup-token chan; successful
enqueues linearize synchronously in the caller's segment (the actor wakes at
its next checkpoint), and scope exit stops its actors before the auto-join.
Path expressions `Type::assoc(..)` / `Type::CONST` dispatch to builtin
`Duration` constructors, `i64::MAX`/`MIN`, declared-enum qualified ctors, and
user inherent-impl associated fns.  Slices `x[a..b]` (open ends allowed)
follow TX-SLICE (Str byte boundaries, Bytes any byte); `par_map`/`par_reduce`
run sequentially in the caller with the canonical-tree / lowest-index-error
results of spec/parallel.md (budget validated, concurrency not simulated).

Dynamic erasure (spec/dynamic.md DY-*): `.erased()` creates an owned
`Erased` (borrowed via `(&x).erased()`); a plain-`as` upcast creates a
single-trait `dyn Trait` value dispatching only that trait's methods to the
concrete impl. Checked casts `e is T` / `e as? T` / `e as! T` require an
erased source; `as!` mismatch traps `cast-error` (101) and there is no
unchecked cast (`unsafe_cast<...>(..)` traps cast-error). Plain `as` is
upcast/identity/numeric-conversion only (numeric targets trap `overflow`
out of range). `type_id<T>()` / `value.type_id()` give nominal `TypeId`
identity (aliases resolved, generic args distinct); `reflect<T>()` is
static info (`.name` only) available inside `comptime fn` bodies and traps
elsewhere. Pipe closures `|x| body` are values capturing their defining
env (shared bindings); the trailing forms `par_map/par_reduce(...) { |x|
.. }`, `retry(budget:) { .. }` and `every(...) { |tick| .. }` are supported
(retry/every simulated sequentially on the host fake clock with `Cell` /
`now()` / `advance_fake_clock()`, timers TC-P policies included);
`timeout(...) {}` still traps `type`. `wcet[...]` fn attributes parse and
drop; `cons`/`tail` and `Succ(N)` type terms parse for the indexed surface.

Effect sets `!{...}` (incl. Suspend/ThreadSpawn) are parsed and dropped:
the oracle enforces no effects.  Scheduler exceptions are converted at
task/scope boundaries: child traps keep their Trap kind/exit 101, other
child failures surface as Trap("task-failed", ...), deadlock as
Trap("deadlock", ...), root cancellation as Trap("cancelled", ...).
"""
from __future__ import annotations
import sys
from collections import deque
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from . import ast_nodes as A
from .lexer import ParseError  # re-exported
from .parser import I64_MAX, I64_MIN, parse

__all__ = ["Trap", "FakeWorld", "Interpreter", "run_source", "display",
           "RunResult", "ParseError", "HandleValue", "ChanValue",
           "StructValue", "EnumValue", "ArrayValue", "TensorValue",
           "TupleValue", "VecValue", "RangeValue", "BytesValue",
           "DurationValue", "ActorRefValue", "TypeIdValue", "ErasedValue",
           "DynValue", "CellValue", "ClosureValue", "RetryBudgetValue"]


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
_TYPE_ARGS_KEY = "\x00type_args"  # hidden env-scope key: generic instantiation map
_BUILTINS = {"print", "chan", "send", "recv", "sleep", "join",
             "len", "chars", "to_string", "Vec", "reshape", "reshape_checked",
             "Ok", "Err", "Some", "None", "from_utf8", "bytes_of",
             "spawn_actor", "post", "ask", "stop", "par_map", "par_reduce",
             "Cell", "now", "advance_fake_clock", "cons", "tail", "type_id"}


class Trap(Exception):
    """Uncatchable runtime trap; process exit code is always 101."""
    exit_code = 101
    def __init__(self, kind: str, message: str = ""):
        super().__init__(f"{kind}: {message}" if message else kind)
        self.kind, self.message = kind, message


_COLL_MODULE = "unset"


def _collections_module():
    """Lazy stdlib_collections (it imports Trap from this module, so a
    top-level import here would be circular at first load)."""
    global _COLL_MODULE
    if _COLL_MODULE == "unset":
        try:
            from . import stdlib_collections as m
        except Exception:
            m = None
        _COLL_MODULE = m
    return _COLL_MODULE


def _enum_view(v):
    """(variant, args tuple, fields dict|None) for enum-shaped values:
    our EnumValue, plus host Option Some/NONE (stdlib_collections)."""
    if isinstance(v, EnumValue):
        return (v.variant, tuple(v.args), v.fields)
    m = _collections_module()
    if m is not None:
        if isinstance(v, m.Some):
            return ("Some", (v.value,), None)
        if type(v) is type(m.NONE):
            return ("None", (), None)
    return None


def _is_vec_like(v) -> bool:
    if isinstance(v, VecValue):
        return True
    m = _collections_module()
    return m is not None and isinstance(v, m.Vec)


def _seq_items(v):
    """Element list for sequence values (Array/Tensor/Tuple/Vec/host Vec)."""
    if isinstance(v, (ArrayValue, VecValue)):
        return list(v.items)
    if isinstance(v, TensorValue):
        return list(v.flat)
    if isinstance(v, TupleValue):
        return list(v.items)
    if isinstance(v, BytesValue):
        return list(v.data)
    if isinstance(v, RangeValue):
        return list(v)
    m = _collections_module()
    if m is not None and isinstance(v, m.Vec):
        return v.to_list()
    return None


def _fields_equal(a, b) -> bool:
    if (a is None) != (b is None):
        return False
    if a is None:
        return True
    return a.keys() == b.keys() and all(_values_equal(a[k], b[k]) for k in a)


def _values_equal(a, b) -> bool:
    """Type-strict structural equality (bool is not int; SM-V2 trees).
    Cross-representation enum/Vec values compare by content, so a host
    `Some(1)` equals `.Some(1)` and a host Vec equals an oracle Vec."""
    if a is b:
        return True
    ea, eb = _enum_view(a), _enum_view(b)
    if ea is not None or eb is not None:
        return (ea is not None and eb is not None and ea[0] == eb[0]
                and len(ea[1]) == len(eb[1])
                and all(_values_equal(x, y) for x, y in zip(ea[1], eb[1]))
                and _fields_equal(ea[2], eb[2]))
    if _is_vec_like(a) and _is_vec_like(b):
        sa, sb = _seq_items(a), _seq_items(b)
        return len(sa) == len(sb) and all(_values_equal(x, y) for x, y in zip(sa, sb))
    if type(a) is not type(b):
        return False
    if isinstance(a, StructValue):
        return a.type_name == b.type_name and _fields_equal(a.fields, b.fields)
    if isinstance(a, EnumValue):  # unreachable (enum view above), kept for clarity
        return (a.variant == b.variant and len(a.args) == len(b.args)
                and all(_values_equal(x, y) for x, y in zip(a.args, b.args))
                and _fields_equal(a.fields, b.fields))
    if isinstance(a, ArrayValue):
        return len(a.items) == len(b.items) and \
            all(_values_equal(x, y) for x, y in zip(a.items, b.items))
    if isinstance(a, TensorValue):
        return a.shape == b.shape and len(a.flat) == len(b.flat) and \
            all(_values_equal(x, y) for x, y in zip(a.flat, b.flat))
    if isinstance(a, TupleValue):
        return len(a.items) == len(b.items) and \
            all(_values_equal(x, y) for x, y in zip(a.items, b.items))
    if isinstance(a, VecValue):
        return len(a.items) == len(b.items) and \
            all(_values_equal(x, y) for x, y in zip(a.items, b.items))
    if isinstance(a, RangeValue):
        return (a.start == b.start and a.end == b.end
                and a.inclusive == b.inclusive)
    if isinstance(a, BytesValue):
        return a.data == b.data
    if isinstance(a, DurationValue):
        return a.nanos == b.nanos
    if isinstance(a, TypeIdValue):
        return a.key == b.key
    try:
        return bool(a == b)
    except Exception:
        return False


def _clone(v):
    """Tree-clone aggregate values (SM-V2). VecValue/host Vec are shared
    containers (host precedent in stdlib_collections: construction copies
    the container, elements are the values pushed); scalars, Chan and
    Handle values pass through."""
    if isinstance(v, StructValue):
        return StructValue(v.type_name, {k: _clone(x) for k, x in v.fields.items()})
    if isinstance(v, EnumValue):
        return EnumValue(v.enum_name, v.variant,
                         tuple(_clone(x) for x in v.args),
                         None if v.fields is None else
                         {k: _clone(x) for k, x in v.fields.items()})
    if isinstance(v, ArrayValue):
        return ArrayValue([_clone(x) for x in v.items])
    if isinstance(v, TensorValue):
        return TensorValue(v.shape, [_clone(x) for x in v.flat])
    if isinstance(v, TupleValue):
        return TupleValue(tuple(_clone(x) for x in v.items))
    if isinstance(v, BytesValue):
        return BytesValue(bytearray(v.data))
    if isinstance(v, ErasedValue):
        return ErasedValue(_clone(v.inner), v.borrowed) if v.borrowed \
            else ErasedValue(_clone(v.inner))
    if isinstance(v, DynValue):
        return DynValue(v.trait, _clone(v.inner), v.borrowed)
    m = _collections_module()
    if m is not None and isinstance(v, m.Some):
        return m.Some(_clone(v.value))
    return v


class StructValue:
    """A struct/tuple-struct tree value: nominal type + ordered fields."""
    __slots__ = ("type_name", "fields")

    def __init__(self, type_name, fields):
        self.type_name, self.fields = type_name, dict(fields)

    @property
    def name(self):
        return self.type_name

    def __eq__(self, other):
        return _values_equal(self, other) if isinstance(other, StructValue) else NotImplemented

    def __repr__(self):
        inner = ", ".join(f"{k}: {v!r}" for k, v in self.fields.items())
        return f"{self.type_name} {{ {inner} }}"


class EnumValue:
    """An enum constructor value. `enum_name` is None when the constructor
    was inferred (`.Ctor`) with no unique declared enum, or a builtin
    (Option/Result); matching is by variant name (see README leniency)."""
    __slots__ = ("enum_name", "variant", "args", "fields")

    def __init__(self, enum_name, variant, args=(), fields=None):
        self.enum_name, self.variant = enum_name, variant
        self.args = tuple(args)
        self.fields = None if fields is None else dict(fields)

    @property
    def payload(self):
        return self.args

    def __eq__(self, other):
        return _values_equal(self, other) if _enum_view(other) is not None else NotImplemented

    def __repr__(self):
        if self.fields is not None:
            inner = ", ".join(f"{k}: {v!r}" for k, v in self.fields.items())
            return f".{self.variant} {{ {inner} }}"
        if self.args:
            return f".{self.variant}({', '.join(repr(x) for x in self.args)})"
        return f".{self.variant}"


class ArrayValue:
    """Fixed-size 1-D sequence from a flat list literal / reshape target."""
    __slots__ = ("items",)

    def __init__(self, items):
        self.items = list(items)

    def __len__(self):
        return len(self.items)

    def __iter__(self):
        return iter(self.items)

    def __getitem__(self, i):
        return self.items[i]

    def __eq__(self, other):
        return _values_equal(self, other) if isinstance(other, ArrayValue) else NotImplemented

    def __repr__(self):
        return f"ArrayValue({self.items!r})"


class TensorValue:
    """Row-major multi-D sequence: `shape` dims + flat element list."""
    __slots__ = ("shape", "flat")

    def __init__(self, shape, flat):
        self.shape, self.flat = tuple(shape), list(flat)

    @property
    def items(self):
        return self.flat

    def __len__(self):
        return len(self.flat)

    def __iter__(self):
        return iter(self.flat)

    def __eq__(self, other):
        return _values_equal(self, other) if isinstance(other, TensorValue) else NotImplemented

    def __repr__(self):
        return f"TensorValue(shape={self.shape!r}, flat={self.flat!r})"


class TupleValue:
    __slots__ = ("items",)

    def __init__(self, items):
        self.items = tuple(items)

    def __len__(self):
        return len(self.items)

    def __iter__(self):
        return iter(self.items)

    def __getitem__(self, i):
        return self.items[i]

    def __eq__(self, other):
        return _values_equal(self, other) if isinstance(other, TupleValue) else NotImplemented

    def __repr__(self):
        return f"TupleValue({self.items!r})"


class VecValue:
    """Oracle-host Vec<T>: a shared mutable container (push/pop/get/len).
    `capacity` is a validated hint only; it never affects len/contents."""
    __slots__ = ("items", "capacity")

    def __init__(self, items=(), capacity=None):
        self.items, self.capacity = list(items), capacity

    def __len__(self):
        return len(self.items)

    def __iter__(self):
        return iter(self.items)

    def __getitem__(self, i):
        return self.items[i]

    def __eq__(self, other):
        return _values_equal(self, other) if _is_vec_like(other) else NotImplemented

    def __repr__(self):
        return f"VecValue({self.items!r})"


class RangeValue:
    """Closed integer range `a..b` / `a..=b` (immutable; `for` iterates it
    by counter without materializing, other sequence uses snapshot it)."""
    __slots__ = ("start", "end", "inclusive")

    def __init__(self, start, end, inclusive=False):
        self.start, self.end, self.inclusive = start, end, bool(inclusive)

    def __iter__(self):
        if self.start is None or self.end is None:
            raise Trap("type", "open-ended range (..b / a..) has no "
                               "iteration value outside a slice")
        cur = self.start
        while (cur <= self.end) if self.inclusive else (cur < self.end):
            yield cur
            if self.inclusive and cur == self.end:
                break
            cur += 1

    def __eq__(self, other):
        return _values_equal(self, other) if isinstance(other, RangeValue) else NotImplemented

    def __repr__(self):
        return f"RangeValue({self.start}..{'=' if self.inclusive else ''}{self.end})"


class BytesValue:
    """Nova `Bytes` / `[u8]` (TX-OWN): a mutable byte container.  Slicing
    yields a fresh BytesValue copy (the oracle tracks no view lifetime);
    index reads yield u8 ints, index writes/`push` mutate in place."""
    __slots__ = ("data",)

    def __init__(self, data=b""):
        self.data = bytearray(data)

    def __len__(self):
        return len(self.data)

    def __iter__(self):
        return iter(self.data)

    def __getitem__(self, i):
        return self.data[i]

    def __eq__(self, other):
        return _values_equal(self, other) if isinstance(other, BytesValue) else NotImplemented

    def __repr__(self):
        return f"BytesValue({bytes(self.data)!r})"


class DurationValue:
    """Nova `Duration` (spec/timers.md section 1): a non-negative span,
    stored as a checked i64 nanosecond count.  Scheduler durations are
    virtual-clock units; 1 unit here is 1 millisecond."""
    __slots__ = ("nanos",)

    def __init__(self, nanos):
        self.nanos = nanos

    def __eq__(self, other):
        return _values_equal(self, other) if isinstance(other, DurationValue) else NotImplemented

    def __repr__(self):
        return f"DurationValue({self.nanos}ns)"


class TypeIdValue:
    """Nova `TypeId` (DY-ID): opaque nominal identity token. `key` is the
    oracle's canonical nominal string (alias-resolved, generic args kept);
    identity is per-run by construction (DY-ID opacity rule)."""
    __slots__ = ("key",)

    def __init__(self, key):
        self.key = key

    def __eq__(self, other):
        return _values_equal(self, other) if isinstance(other, TypeIdValue) else NotImplemented

    def __hash__(self):
        return hash((TypeIdValue, self.key))

    def __repr__(self):
        return f"TypeIdValue({self.key!r})"


class ErasedValue:
    """Nova `Erased` (DY-ERASED): sealed container for one concrete value.
    Owned erasure clones the contents (tree semantics); borrowed erasure
    (`(&x).erased()`) keeps the live value. No fields/methods (DY-ERASED
    permitted surface: type_id() and the DY-CAST casts only)."""
    __slots__ = ("inner", "borrowed")

    def __init__(self, inner, borrowed=False):
        self.inner, self.borrowed = inner, borrowed

    def __repr__(self):
        return f"ErasedValue({self.inner!r}, borrowed={self.borrowed})"


class DynValue:
    """Nova `dyn Trait` (DY-DYN): single-trait erasure created only by a
    plain-`as` upcast. Dispatches Trait methods to the concrete impl
    (_eval_method restricts the callable surface to the trait's methods)."""
    __slots__ = ("trait", "inner", "borrowed")

    def __init__(self, trait, inner, borrowed=False):
        self.trait, self.inner, self.borrowed = trait, inner, borrowed

    def __repr__(self):
        return f"DynValue(dyn {self.trait}({self.inner!r}), borrowed={self.borrowed})"


class CellValue:
    """Nova `Cell<T>` interior cell (timers fixtures): shared mutable slot;
    get()/set() read/write it. Cloning shares the cell (Vec precedent)."""
    __slots__ = ("value",)

    def __init__(self, value=None):
        self.value = value

    def __repr__(self):
        return f"CellValue({self.value!r})"


class RetryBudgetValue:
    """Oracle-host `RetryBudget` (timers TC-R): attempts incl. first try,
    one total window (ms), and the backoff between attempts (ms)."""
    __slots__ = ("max_attempts", "window_ms", "backoff_ms")

    def __init__(self, max_attempts, window_ms, backoff_ms):
        self.max_attempts, self.window_ms, self.backoff_ms = \
            max_attempts, window_ms, backoff_ms

    def __repr__(self):
        return (f"RetryBudgetValue(attempts={self.max_attempts}, "
                f"window_ms={self.window_ms}, backoff_ms={self.backoff_ms})")


class ClosureValue:
    """A pipe closure `|x| body` with its capture snapshot: copies of the
    scope dicts at evaluation time sharing _Binding objects (the spawn /
    defer precedent), so Cell captures stay live and immutable captures
    read their captured values."""
    __slots__ = ("params", "body", "captured")

    def __init__(self, params, body, captured):
        self.params, self.body, self.captured = list(params), body, captured

    def __repr__(self):
        return f"ClosureValue(params={self.params!r})"


@dataclass
class _ActorEnvelope:
    msg: object = None
    reply_chan: object = None  # scheduler Chan(1) for asks, else None


@dataclass
class _ActorWaiter:
    """A send/ask caller parked waiting for a mailbox slot.  The actor (or
    stop/failure) sets `outcome` then delivers one token on `signal_chan`:
    ("enqueued", _), ("stopped", _), ("failed", e), or ("trap", Trap)."""
    kind: str = ""               # "send" | "ask"
    msg: object = None
    reply_chan: object = None
    signal_chan: object = None
    outcome: object = None


class ActorRefValue:
    """Nova `ActorRef<M, R, E>` (spec/actors.md): thread-safe handle to a
    scope-spawned actor task.  Shares identity across clones (like
    Chan/Handle): the mailbox is the actor's private FIFO deque, bounded
    by `capacity` *pending* messages (in-flight does not count)."""
    __slots__ = ("capacity", "fail_err", "handle", "handler_name",
                 "mailbox", "sched", "space_waiters", "state", "status",
                 "token_chan", "trap")

    def __init__(self, capacity, handler_name, state, sched):
        self.capacity = capacity
        self.handler_name = handler_name
        self.state = state
        self.mailbox: deque = deque()
        self.space_waiters: deque = deque()
        self.status = "alive"    # alive | stopped | failed | trapped
        self.fail_err = None
        self.trap = None
        self.token_chan = _SchedChan(max(1, capacity))
        self.sched = sched
        self.handle = None

    def __repr__(self):
        return (f"ActorRefValue(handler={self.handler_name!r}, "
                f"pending={len(self.mailbox)}, status={self.status!r})")


ActorValue = ActorRefValue  # short alias


def display(value) -> str:
    if type(value) is bool: return "true" if value else "false"
    if type(value) is int: return str(value)
    if type(value) is str: return value
    if value is None: return ""
    if isinstance(value, TypeIdValue): return f"TypeId({value.key})"  # DY-ID Display
    # Aggregates have no Display in this subset (IX-TYPE pins Array/Tensor
    # as no-Display; struct/enum/tuple follow the same rule here).
    raise Trap("type", f"value of type {_typename(value)} has no Display")


def _is_int(v): return type(v) is int
def _is_bool(v): return type(v) is bool


def _typename(v) -> str:
    if _is_bool(v): return "bool"
    if _is_int(v): return "i64"
    if type(v) is str: return "Str"
    if v is None: return "Unit"
    if isinstance(v, HandleValue): return "Handle"
    if isinstance(v, ChanValue): return "Chan"
    if isinstance(v, StructValue): return v.type_name
    if isinstance(v, EnumValue):
        return f"{v.enum_name}.{v.variant}" if v.enum_name else v.variant
    if isinstance(v, ArrayValue): return "Array"
    if isinstance(v, TensorValue): return "Tensor"
    if isinstance(v, TupleValue): return "tuple"
    if isinstance(v, RangeValue): return "Range"
    if isinstance(v, BytesValue): return "Bytes"
    if isinstance(v, DurationValue): return "Duration"
    if isinstance(v, ActorRefValue): return "ActorRef"
    if isinstance(v, TypeIdValue): return "TypeId"
    if isinstance(v, ErasedValue): return "Erased"
    if isinstance(v, DynValue): return f"dyn {v.trait}"
    if isinstance(v, CellValue): return "Cell"
    if isinstance(v, ClosureValue): return "closure"
    if isinstance(v, RetryBudgetValue): return "RetryBudget"
    if _is_vec_like(v): return "Vec"
    if _enum_view(v) is not None: return "Option"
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
class _Fail(Exception):
    """`fail e` / `?`-on-Err unwind: converted to Err(e) at the innermost
    fn/task boundary (SM-R6). Identity From conversion only."""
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
    actors: list = field(default_factory=list)   # ActorRefValue, spawn order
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
    comptime_depth: int = 0         # >0 inside a `comptime fn` (DY-REFL)


def _convert_sched_error(e) -> Exception:
    """Map a scheduler-boundary exception to the exception the oracle task
    should observe: oracle Trap / scheduler Cancelled / DeadlineExceeded."""
    if isinstance(e, Trap):
        return e
    if isinstance(e, _Fail):  # defensive: fn/task boundaries convert _Fail first
        return Trap("fail-escaped", "fail/? escaped its fn/task boundary")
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
    structs: dict = field(default_factory=dict)       # name -> StructDecl
    enums: dict = field(default_factory=dict)         # name -> EnumDecl
    enum_variants: dict = field(default_factory=dict) # variant -> [(enum, EnumVariant)]
    traits: dict = field(default_factory=dict)        # name -> TraitDecl
    methods: dict = field(default_factory=dict)       # (type_name, method) -> FnDecl (impls)
    trait_impls: dict = field(default_factory=dict)   # (trait, type_name) -> ImplDecl
    assoc_types: dict = field(default_factory=dict)   # type_name -> {assoc names bound}
    aliases: dict = field(default_factory=dict)       # type alias name -> capture target
    clock_ms: int = 0  # oracle-host fake clock (timers TC-0.3): now() /
    # advance_fake_clock() / every() scheduling, in whole milliseconds
    world: FakeWorld = field(default_factory=FakeWorld)
    max_steps: int = 1_000_000
    steps: int = 0

    # -- entry points --
    def load(self, decls: list) -> None:
        for d in decls:
            if isinstance(d, (A.StructDecl, A.EnumDecl, A.TraitDecl)) \
                    and d.name in ("Erased", "TypeId", "Any", "dynamic"):
                raise Trap("type", f"builtin name {d.name!r} may not be "
                                   "redeclared (DY-BAN)")
            if isinstance(d, A.FnDecl):
                if d.name in self.functions:
                    raise Trap("duplicate-fn", f"fn {d.name!r} defined twice")
                self.functions[d.name] = d
            elif isinstance(d, A.StructDecl):
                if d.name in self.structs or d.name in self.enums:
                    raise Trap("duplicate-type", f"type {d.name!r} defined twice")
                if len(set(d.fields)) != len(d.fields):
                    raise Trap("duplicate-field",
                               f"struct {d.name!r} declares a field twice")
                self.structs[d.name] = d
            elif isinstance(d, A.EnumDecl):
                if d.name in self.structs or d.name in self.enums:
                    raise Trap("duplicate-type", f"type {d.name!r} defined twice")
                seen = set()
                for v in d.variants:
                    if v.name in seen:
                        raise Trap("duplicate-variant",
                                   f"enum {d.name!r} declares variant .{v.name} twice")
                    seen.add(v.name)
                    if v.struct_fields is not None and \
                            len(set(v.struct_fields)) != len(v.struct_fields):
                        raise Trap("duplicate-field",
                                   f"enum {d.name!r} variant .{v.name} declares a field twice")
                self.enums[d.name] = d
                for v in d.variants:
                    self.enum_variants.setdefault(v.name, []).append((d, v))
            elif isinstance(d, A.TraitDecl):
                if d.name in self.structs or d.name in self.enums or d.name in self.traits:
                    raise Trap("duplicate-type", f"type {d.name!r} defined twice")
                if len({m.name for m in d.methods}) != len(d.methods):
                    raise Trap("duplicate-method",
                               f"trait {d.name!r} declares a method twice")
                self.traits[d.name] = d
            elif isinstance(d, A.TypeAliasDecl):
                if d.name in self.aliases or d.name in self.structs \
                        or d.name in self.enums or d.name in self.traits:
                    raise Trap("duplicate-type",
                               f"type alias {d.name!r} defined twice")
                self.aliases[d.name] = d.target
            elif isinstance(d, A.ImplDecl):
                if d.trait_name is not None:
                    key = (d.trait_name, d.type_name)
                    if key in self.trait_impls:
                        raise Trap("duplicate-impl",
                                   f"impl {d.trait_name} for {d.type_name} defined twice")
                    self.trait_impls[key] = d
                self.assoc_types.setdefault(d.type_name, set()).update(d.assoc_types)
                # Str/String alias: a string value carries no spelling.
                type_names = ((d.type_name, "String") if d.type_name == "Str"
                              else (d.type_name, "Str") if d.type_name == "String"
                              else (d.type_name,))
                for m in d.methods:
                    for tn in type_names:
                        if (tn, m.name) in self.methods:
                            raise Trap("duplicate-method",
                                       f"method {tn}.{m.name} defined twice")
                        self.methods[(tn, m.name)] = m
            else:
                raise Trap("internal", f"unknown declaration {type(d).__name__}")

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
        if isinstance(v, DurationValue):
            return Fraction(v.nanos, 1_000_000)  # scheduler units are millis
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
                                   "(only chan/Vec(capacity: N) take a label)")

    # -- aggregate places (field/index read+write helpers) --
    def _require_mutable_place(self, target, env: _Env):
        """Field/index assignment needs a mutable root binding. A place
        rooted in a temporary (call result) has no binding to check and
        is leniently allowed -- the value is discarded after the write."""
        root = target
        while isinstance(root, (A.Field, A.Index)):
            root = root.obj
        if not isinstance(root, A.Var):
            return
        bind = self._lookup(env.scopes, root.name)
        if bind is None:
            raise Trap("unbound", f"assignment to unbound name {root.name!r}")
        if not bind.mutable:
            raise Trap("immutable", f"cannot assign to a field/element of immutable {root.name!r}")

    @staticmethod
    def _get_field(obj, name):
        # Live place reference: binding boundaries (let/assign/args/return)
        # clone, so `p.inner.x = 1` and `let q = p.inner` both behave.
        if isinstance(obj, ErasedValue):
            raise Trap("type", "Erased has no fields; downcast with "
                               "is/as?/as! first (DY-ERASED)")
        if isinstance(obj, DynValue):
            raise Trap("type", f"dyn {obj.trait} exposes only its trait "
                               "methods, no fields (DY-DYN)")
        if isinstance(obj, StructValue):
            if name not in obj.fields:
                raise Trap("no-field", f"struct {obj.type_name!r} has no field {name!r}")
            return obj.fields[name]
        if isinstance(obj, EnumValue) and obj.fields is not None:
            if name not in obj.fields:
                raise Trap("no-field",
                           f"enum variant .{obj.variant} has no field {name!r}")
            return obj.fields[name]
        raise Trap("type", f"{_typename(obj)} has no field {name!r}")

    @staticmethod
    def _set_field(obj, name, value):
        if isinstance(obj, StructValue):
            if name not in obj.fields:
                raise Trap("no-field", f"struct {obj.type_name!r} has no field {name!r}")
            obj.fields[name] = value
            return
        if isinstance(obj, EnumValue) and obj.fields is not None:
            if name not in obj.fields:
                raise Trap("no-field",
                           f"enum variant .{obj.variant} has no field {name!r}")
            obj.fields[name] = value
            return
        raise Trap("type", f"{_typename(obj)} has no field {name!r} to assign")

    @staticmethod
    def _require_index(v, what="index"):
        if not _is_int(v):
            raise Trap("type", f"{what} must be i64, got {_typename(v)}")
        return v

    @staticmethod
    def _bounds(i, n, what="index"):
        if not 0 <= i < n:
            raise Trap("index-out-of-bounds",
                       f"{what} {i} out of bounds (length {n})")
        return i

    def _tensor_offset(self, tensor: TensorValue, indices) -> int:
        """Row-major offset: either one flat index (07-tensor-index puts
        `t[4]` beside `t[1, 2]`) or one index per dimension."""
        if len(indices) == 1:
            return self._bounds(indices[0], len(tensor.flat), "flat index")
        if len(indices) != len(tensor.shape):
            raise Trap("arity", f"Tensor with shape {tensor.shape} takes "
                                f"{len(tensor.shape)} index(es) (or 1 flat), "
                                f"got {len(indices)}")
        offset = 0
        for ix, dim in zip(indices, tensor.shape):
            offset = offset * dim + self._bounds(ix, dim)
        return offset

    def _resolve_slice(self, rng, length):
        """RangeValue + length -> (start, end_exclusive) byte/element
        bounds (TX-SLICE).  Open ends default to 0/length; `..=b` means
        end_exclusive b+1.  OOB / reversed bounds trap (never a Result)."""
        def _end(v, what):
            if v is None: return None
            return self._require_index(v, what)
        start = 0 if rng.start is None else _end(rng.start, "slice start")
        raw_end = length if rng.end is None else _end(rng.end, "slice end")
        end = raw_end + 1 if (rng.inclusive and rng.end is not None) else raw_end
        if not (0 <= start <= length and 0 <= end <= length and start <= end):
            raise Trap("index-out-of-bounds",
                       f"slice [{start}..{end}] out of bounds (length {length})")
        return start, end

    def _get_slice(self, obj, rng):
        if type(obj) is str:
            try:
                encoded = obj.encode("utf-8")
            except UnicodeEncodeError:
                raise Trap("invalid-utf8",
                           "Str contains lone surrogates; not valid UTF-8") from None
            start, end = self._resolve_slice(rng, len(encoded))

            def _on_boundary(i):
                return i == len(encoded) or (encoded[i] & 0xC0) != 0x80

            if not _on_boundary(start) or not _on_boundary(end):
                raise Trap("slice-boundary",
                           f"slice [{start}..{end}] splits a multi-byte scalar")
            return encoded[start:end].decode("utf-8")
        if isinstance(obj, BytesValue):
            start, end = self._resolve_slice(rng, len(obj.data))
            return BytesValue(obj.data[start:end])
        if isinstance(obj, ArrayValue):
            start, end = self._resolve_slice(rng, len(obj.items))
            return ArrayValue(obj.items[start:end])
        if isinstance(obj, VecValue):
            start, end = self._resolve_slice(rng, len(obj.items))
            return VecValue(obj.items[start:end])
        if _is_vec_like(obj):
            items = _seq_items(obj)
            start, end = self._resolve_slice(rng, len(items))
            return VecValue(items[start:end])
        if isinstance(obj, TensorValue):
            if len(obj.shape) != 1:
                raise Trap("type", "Tensor slice needs a 1-D tensor in this subset")
            start, end = self._resolve_slice(rng, len(obj.flat))
            return TensorValue((end - start,), obj.flat[start:end])
        if isinstance(obj, TupleValue):
            start, end = self._resolve_slice(rng, len(obj.items))
            return TupleValue(obj.items[start:end])
        raise Trap("type", f"{_typename(obj)} cannot be sliced")

    def _get_index(self, obj, indices):
        if len(indices) == 1 and isinstance(indices[0], RangeValue):
            return self._get_slice(obj, indices[0])
        if type(obj) is str:
            raise Trap("type", "Str cannot be indexed by an integer "
                               "(TX-SLICE: use a slice s[a..b] or chars(s))")
        if isinstance(obj, BytesValue):
            indices = [self._require_index(i) for i in indices]
            if len(indices) != 1:
                raise Trap("arity", f"Bytes takes 1 index, got {len(indices)}")
            return obj.data[self._bounds(indices[0], len(obj.data))]
        indices = [self._require_index(i) for i in indices]
        if isinstance(obj, ArrayValue):
            if len(indices) != 1:
                raise Trap("arity", f"Array takes 1 index, got {len(indices)}")
            return obj.items[self._bounds(indices[0], len(obj.items))]
        if isinstance(obj, TensorValue):
            return obj.flat[self._tensor_offset(obj, indices)]
        if _is_vec_like(obj):
            if len(indices) != 1:
                raise Trap("arity", f"Vec takes 1 index, got {len(indices)}")
            items = _seq_items(obj)
            return items[self._bounds(indices[0], len(items))]
        raise Trap("type", f"{_typename(obj)} cannot be indexed")

    def _set_index(self, obj, indices, value):
        if isinstance(obj, BytesValue):
            indices = [self._require_index(i) for i in indices]
            if len(indices) != 1:
                raise Trap("arity", f"Bytes takes 1 index, got {len(indices)}")
            if not _is_int(value) or not 0 <= value <= 255:
                raise Trap("value", f"Bytes element must be a u8 (0..255), got {value!r}")
            obj.data[self._bounds(indices[0], len(obj.data))] = value
            return
        indices = [self._require_index(i) for i in indices]
        if isinstance(obj, ArrayValue):
            if len(indices) != 1:
                raise Trap("arity", f"Array takes 1 index, got {len(indices)}")
            obj.items[self._bounds(indices[0], len(obj.items))] = value
            return
        if isinstance(obj, TensorValue):
            obj.flat[self._tensor_offset(obj, indices)] = value
            return
        if isinstance(obj, VecValue):
            if len(indices) != 1:
                raise Trap("arity", f"Vec takes 1 index, got {len(indices)}")
            obj.items[self._bounds(indices[0], len(obj.items))] = value
            return
        if _is_vec_like(obj):  # host Vec from stdlib_collections
            if len(indices) != 1:
                raise Trap("arity", f"Vec takes 1 index, got {len(indices)}")
            obj[indices[0]] = value  # host __setitem__ traps OOB itself
            return
        raise Trap("type", f"{_typename(obj)} cannot be indexed for assignment")

    # -- function calls (generator core) --
    def _call_function_gen(self, name: str, arg_values: list, env: _Env,
                           type_args=()):
        decl = self.functions[name]
        # Aggregate args/returns are tree-cloned (SM-V2): mutating a field
        # of the callee's copy never aliases the caller's value.
        muts = decl.param_mutable
        if len(muts) != len(decl.params):
            muts = [False] * len(decl.params)
        env.scopes.append({p: _Binding(_clone(v), m)
                           for p, v, m in zip(decl.params, arg_values, muts)})
        pushed = 1
        if type_args:
            # Generic instantiation: binder name -> capture descriptor, so
            # type_id<T>() / reflect<T>() inside resolve against this
            # instantiation (DY-ID/DY-REFL). The hidden key cannot collide
            # with a Nova identifier.
            tmap = dict(zip(decl.generic_params or (), type_args))
            env.scopes.append({_TYPE_ARGS_KEY: _Binding(tmap, False)})
            pushed += 1
        is_comptime = bool(getattr(decl, "comptime", False))
        if is_comptime:
            env.comptime_depth += 1
        try:
            return _clone((yield from self._exec_block(decl.body, env)))
        except _Return as r:
            return _clone(r.value)
        except _Fail as f:
            return EnumValue("Result", "Err", (_clone(f.value),))
        finally:
            if is_comptime:
                env.comptime_depth -= 1
            for _ in range(pushed):
                env.scopes.pop()

    def _type_arg_capture(self, env: _Env, name: str):
        """The capture descriptor bound to generic binder `name` by the
        innermost enclosing generic instantiation, or None."""
        for scope in reversed(env.scopes):
            bind = scope.get(_TYPE_ARGS_KEY)
            if bind is not None and name in bind.value:
                return bind.value[name]
        return None

    def _call_closure_gen(self, clo: ClosureValue, arg_values: list,
                          env: _Env):
        """Call a pipe closure with the given argument values. `return`
        inside the closure body exits the closure (not the enclosing fn);
        `fail` converts to Err at this boundary, exactly like a fn call
        (SM-R6). Captures are the snapshot taken when the closure value
        was created (shared _Binding objects)."""
        if len(arg_values) != len(clo.params):
            raise Trap("arity", f"closure takes {len(clo.params)} "
                                f"argument(s), got {len(arg_values)}")
        saved = env.scopes
        env.scopes = list(clo.captured) + [
            {p: _Binding(_clone(v), False)
             for p, v in zip(clo.params, arg_values)}]
        try:
            if isinstance(clo.body, A.BlockStmt):
                try:
                    result = yield from self._exec_block(clo.body, env)
                except _Return as r:
                    result = r.value
            else:
                try:
                    result = yield from self._eval(clo.body, env)
                except _Return as r:
                    result = r.value
            return _clone(result)
        except _Fail as f:
            return EnumValue("Result", "Err", (_clone(f.value),))
        except (_Break, _Continue):
            raise Trap("type", "break/continue inside a closure body has "
                               "no enclosing loop")
        finally:
            env.scopes = saved

    # -- nominal type identity (DY-ID) + checked casts (DY-CAST) --
    @staticmethod
    def _canon_prim(name: str) -> str:
        return {"str": "Str", "String": "Str"}.get(name, name)

    def _capture_key(self, cap, env: _Env = None, depth: int = 0) -> str:
        """Canonical nominal key for a capture-form type descriptor:
        alias-resolved (type RectAlias = Rect), primitive spellings folded
        (str/String -> Str), generic arguments kept (Result<i64, Str> is
        distinct from Result<u8, Str>), binder references resolved against
        the enclosing generic instantiation when `env` is given."""
        if type(cap) is int:
            return str(cap)
        if isinstance(cap, str):
            return self._canon_prim(cap.split(".")[-1])
        if isinstance(cap, tuple) and cap:
            head = cap[0]
            if head == "&":
                return "&" + self._capture_key(cap[1], env, depth)
            if head == "&mut":
                return "&mut " + self._capture_key(cap[1], env, depth)
            if head == "tuple":
                inner = ", ".join(self._capture_key(x, env, depth)
                                  for x in cap[1])
                return f"({inner})" if len(cap[1]) != 1 else f"({inner},)"
            if head == "fn":
                return "fn"
            if head == "dyn" or head == "dyn_mut":
                return "dyn " + self._capture_key(cap[1], env, depth)
            name = str(head)
            args = cap[1] if len(cap) > 1 and isinstance(cap[1], list) else []
            leaf = name.split(".")[-1]
            if depth < 32:
                if env is not None and "." not in name:
                    bound = self._type_arg_capture(env, name)
                    if bound is not None:
                        return self._capture_key(bound, env, depth + 1)
                if leaf in self.aliases:
                    return self._capture_key(self.aliases[leaf], env,
                                             depth + 1)
            base = self._canon_prim(leaf)
            if args:
                inner = ", ".join(self._capture_key(a, env, depth)
                                  for a in args)
                return f"{base}<{inner}>"
            return base
        return "?"

    def _value_type_key(self, v) -> str:
        """Canonical nominal key of a runtime value's concrete type."""
        if isinstance(v, ErasedValue):
            return "Erased"
        if isinstance(v, DynValue):
            return f"dyn {v.trait}"
        if _is_bool(v):
            return "bool"
        if _is_int(v):
            return "i64"
        if type(v) is str:
            return "Str"
        if v is None:
            return "Unit"
        if isinstance(v, StructValue):
            return self._canon_prim(v.type_name)
        if isinstance(v, EnumValue):
            if v.enum_name:
                return v.enum_name
            view = _enum_view(v)
            return view[0] if view else "enum"
        if isinstance(v, ArrayValue):
            return f"Array<{self._elem_key(v.items)}, {len(v.items)}>"
        if isinstance(v, TensorValue):
            shape = ", ".join(str(d) for d in v.shape)
            return f"Tensor<{self._elem_key(v.flat)}, ({shape})>"
        if isinstance(v, TupleValue):
            inner = ", ".join(self._value_type_key(x) for x in v.items)
            return f"({inner})" if len(v.items) != 1 else f"({inner},)"
        if isinstance(v, VecValue):
            return f"Vec<{self._elem_key(v.items)}>"
        if isinstance(v, BytesValue):
            return "Bytes"
        if isinstance(v, DurationValue):
            return "Duration"
        if isinstance(v, CellValue):
            return f"Cell<{self._value_type_key(v.value)}>"
        if isinstance(v, TypeIdValue):
            return "TypeId"
        if isinstance(v, HandleValue):
            return "Handle"
        if isinstance(v, ChanValue):
            return "Chan"
        if isinstance(v, ActorRefValue):
            return "ActorRef"
        if isinstance(v, RangeValue):
            return "Range"
        view = _enum_view(v)
        if view is not None:
            if view[0] == "Some" and view[1]:
                return f"Option<{self._value_type_key(view[1][0])}>"
            return "Option"
        if _is_vec_like(v):
            return f"Vec<{self._elem_key(_seq_items(v) or [])}>"
        return type(v).__name__

    def _elem_key(self, items) -> str:
        return self._value_type_key(items[0]) if items else "?"

    def _concrete_head(self, v) -> str:
        """Nominal head name keying impl lookup for a concrete value."""
        if isinstance(v, (ErasedValue, DynValue)):
            return self._concrete_head(v.inner)
        key = self._value_type_key(v)
        head = key.split("<")[0].split("(")[0].strip()
        return head.split()[-1] if head else key

    def _trait_supers(self, trait: str) -> set:
        seen, todo = set(), list(self.traits[trait].supertraits) \
            if trait in self.traits else []
        while todo:
            cur = todo.pop()
            if cur in seen:
                continue
            seen.add(cur)
            if cur in self.traits:
                todo.extend(self.traits[cur].supertraits)
        return seen

    def _implements(self, trait: str, v) -> bool:
        head = self._concrete_head(v)
        return any(t == trait or trait in self._trait_supers(t)
                   for (t, h) in self.trait_impls if h == head)

    @staticmethod
    def _cast_error(msg):
        raise Trap("cast-error", f"CastError: {msg}")

    def _eval_cast(self, expr: A.Cast, env: _Env):
        """Checked casts (DY-CAST): `is` (pure test), `as?` (Option),
        `as!` (payload or CastError trap 101), plain `as` (upcast to
        `dyn Trait` only, identity, or numeric conversion which traps
        when out of range). There is no unchecked cast: `unsafe_cast`
        traps in _eval_call. Sources of is/as?/as! must be erased
        (Erased/dyn); a plain-`as` downcast is a CastError."""
        v = yield from self._eval(expr.expr, env)
        target = expr.target
        borrowed_target = False
        while isinstance(target, tuple) and target \
                and target[0] in ("&", "&mut"):
            borrowed_target = True
            target = target[1]
        is_dyn = isinstance(target, tuple) and target and target[0] == "dyn"
        dyn_trait = None
        if is_dyn:
            cap = target[1]
            leaf = str(cap[0]).split(".")[-1] if isinstance(cap, tuple) \
                and cap else str(cap)
            dyn_trait = self._canon_prim(leaf)
            target_key = f"dyn {dyn_trait}"
        else:
            target_key = self._capture_key(target, env)
        erased_src = isinstance(v, (ErasedValue, DynValue))
        borrowed_src = isinstance(expr.expr, A.Borrow) or \
            (isinstance(v, (ErasedValue, DynValue)) and v.borrowed)
        inner = v.inner if erased_src else v

        def _payload():
            return inner if (borrowed_src or borrowed_target) \
                else _clone(inner)

        def _matches() -> bool:
            if is_dyn:
                return self._implements(dyn_trait, inner)
            if target_key == "Erased":
                return True
            return self._value_type_key(inner) == target_key

        if expr.op == "is":
            if not erased_src:
                self._cast_error("`is` needs an erased source "
                                 "(Erased/dyn Trait); erase explicitly "
                                 "first with .erased() or `as dyn Trait`")
            return _matches()
        if expr.op in ("as?", "as!"):
            if not erased_src:
                self._cast_error(f"`{expr.op}` needs an erased source "
                                 "(Erased/dyn Trait)")
            if not is_dyn and target_key == "Erased":
                self._cast_error(f"`{expr.op}` target Erased is meaningless "
                                 "(the value is already erased)")
            if _matches():
                payload = DynValue(dyn_trait, _payload(), borrowed_target) \
                    if is_dyn else _payload()
                return EnumValue("Option", "Some", (payload,)) \
                    if expr.op == "as?" else payload
            if expr.op == "as?":
                return EnumValue("Option", "None", ())
            self._cast_error(f"as! to {target_key} failed: concrete type "
                             f"is {self._value_type_key(inner)}")
        # plain `as`
        if is_dyn:
            if isinstance(v, DynValue) and dyn_trait != v.trait \
                    and dyn_trait not in self._trait_supers(v.trait):
                self._cast_error(f"plain `as` cannot cross-cast "
                                 f"dyn {v.trait} to dyn {dyn_trait} "
                                 "(use as?/as!)")
            if not self._implements(dyn_trait, inner):
                self._cast_error(f"{self._value_type_key(inner)} does not "
                                 f"implement dyn {dyn_trait}")
            return DynValue(dyn_trait,
                            inner if borrowed_src else _clone(inner),
                            borrowed_target or borrowed_src)
        numeric = {"i64": (I64_MIN, I64_MAX), "isize": (I64_MIN, I64_MAX),
                   "i8": (-128, 127), "i16": (-32768, 32767),
                   "i32": (-(2**31), 2**31 - 1),
                   "u8": (0, 255), "u16": (0, 65535),
                   "u32": (0, 2**32 - 1), "u64": (0, 2**64 - 1),
                   "usize": (0, 2**64 - 1)}
        if target_key in numeric and not borrowed_target:
            if erased_src:
                self._cast_error("numeric `as` cannot take an erased source")
            if not _is_int(v):
                raise Trap("type", f"numeric `as {target_key}` needs an "
                                   f"int value, got {_typename(v)}")
            lo, hi = numeric[target_key]
            if not lo <= v <= hi:
                raise Trap("overflow", f"CastError: {v} out of range for "
                                       f"{target_key}")
            return v
        if target_key == "Erased":
            self._cast_error("plain `as` does not create an Erased "
                             "(use .erased())")
        if erased_src:
            self._cast_error(f"plain `as` never downcasts {target_key} "
                             "from an erased source (use as?/as!)")
        if self._value_type_key(v) == target_key:
            return v  # identity cast (incl. borrowed &T form)
        self._cast_error(f"plain `as` cannot convert "
                         f"{self._value_type_key(v)} to {target_key}")

    @staticmethod
    def _method_type_name(v):
        """Nominal type name keying user-method dispatch (the receiver's
        concrete type; EnumValue without an inferred enum name has none)."""
        if isinstance(v, StructValue): return v.type_name
        if isinstance(v, EnumValue): return v.enum_name
        if _is_vec_like(v): return "Vec"
        if _enum_view(v) is not None: return "Option"
        if isinstance(v, ArrayValue): return "Array"
        if isinstance(v, TensorValue): return "Tensor"
        if isinstance(v, TupleValue): return "tuple"
        if isinstance(v, RangeValue): return "Range"
        if isinstance(v, BytesValue): return "Bytes"
        if isinstance(v, DurationValue): return "Duration"
        if isinstance(v, ActorRefValue): return "ActorRef"
        if isinstance(v, HandleValue): return "Handle"
        if isinstance(v, ChanValue): return "Chan"
        if isinstance(v, DynValue): return Interpreter._method_type_name(v.inner)
        if isinstance(v, CellValue): return "Cell"
        if _is_bool(v): return "bool"
        if _is_int(v): return "i64"
        if type(v) is str: return "String"
        if v is None: return "Unit"
        return None

    def _call_method_gen(self, decl: A.FnDecl, receiver, arg_values: list,
                         env: _Env, setter=None):
        """Call an impl method. The receiver binds `self` live (not
        cloned): `&mut self` field writes must land on the caller's place,
        are gated by the `self` binding's mutability, and every other
        boundary (args, result) clones as usual. `setter`, for `&mut
        self` receivers on a place, flushes a whole-`self` reassignment
        back on normal/return exit (field writes already landed live)."""
        if decl.body is None:
            raise Trap("type", f"method {decl.name!r} has no body "
                               "(trait declaration only)")
        muts = decl.param_mutable
        if len(muts) != len(decl.params):
            muts = [False] * len(decl.params)
        scope = {}
        if decl.has_receiver:
            scope[decl.params[0]] = _Binding(receiver, muts[0])
            pairs = list(zip(decl.params[1:], arg_values, muts[1:]))
        else:  # associated fn without a receiver, called on an instance
            pairs = list(zip(decl.params, arg_values, muts))
        for p, v, m in pairs:
            scope[p] = _Binding(_clone(v), m)
        env.scopes.append(scope)
        try:
            try:
                result = yield from self._exec_block(decl.body, env)
            except _Return as r:
                result = r.value
            except _Fail as f:
                return EnumValue("Result", "Err", (_clone(f.value),))
            if setter is not None:
                setter(scope[decl.params[0]].value)
            return _clone(result)
        finally:
            env.scopes.pop()

    def _display_of(self, v, env: _Env):
        """Display formatting as used by print/to_string/interpolation:
        a user `to_display(self) -> Str` method (any trait/inherent impl)
        wins by name; otherwise the builtin Display (aggregates trap)."""
        tname = self._method_type_name(v)
        decl = self.methods.get((tname, "to_display")) if tname else None
        if decl is not None and decl.has_receiver:
            muts = decl.param_mutable
            more = len(decl.params) - 1
            if more:
                raise Trap("arity", f"{tname}.to_display takes 0 argument(s), "
                                    f"declares {more} more")
            text = yield from self._call_method_gen(decl, v, [], env)
            if type(text) is not str:
                raise Trap("type", f"{tname}.to_display must return Str, "
                                   f"got {_typename(text)}")
            return text
        return display(v)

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
            env.scopes[-1][stmt.name] = _Binding(_clone(value), stmt.mutable)
            return None
        if isinstance(stmt, A.Assign):
            value = yield from self._eval(stmt.value, env)
            bind = self._lookup(env.scopes, stmt.name)
            if bind is None: raise Trap("unbound", f"assignment to unbound name {stmt.name!r}")
            if not bind.mutable: raise Trap("immutable", f"cannot assign to immutable {stmt.name!r}")
            bind.value = _clone(value)
            return None
        if isinstance(stmt, A.FieldAssign):
            obj = yield from self._eval(stmt.obj, env)
            value = yield from self._eval(stmt.value, env)
            self._require_mutable_place(stmt.obj, env)
            self._set_field(obj, stmt.name, _clone(value))
            return None
        if isinstance(stmt, A.IndexAssign):
            obj = yield from self._eval(stmt.obj, env)
            indices = []
            for ix in stmt.indices:
                indices.append((yield from self._eval(ix, env)))
            value = yield from self._eval(stmt.value, env)
            self._require_mutable_place(stmt.obj, env)
            self._set_index(obj, indices, _clone(value))
            return None
        if isinstance(stmt, A.Fail):
            fail_value = yield from self._eval(stmt.value, env)
            raise _Fail(fail_value)
        if isinstance(stmt, A.BlockStmt):
            return (yield from self._exec_block(stmt, env))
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
        if isinstance(stmt, A.For):
            return (yield from self._exec_for(stmt, env))
        if isinstance(stmt, A.Break): raise _Break()
        if isinstance(stmt, A.Continue): raise _Continue()
        if isinstance(stmt, A.Return):
            raise _Return(None if stmt.value is None else (yield from self._eval(stmt.value, env)))
        raise Trap("internal", f"unknown statement {type(stmt).__name__}")

    def _exec_for(self, stmt: A.For, env: _Env):
        """for pat in iter { body }: the iterable evaluates once, L-to-R.
        Collections snapshot at loop head; ranges iterate by counter,
        test-before-step, so `a..=i64::MAX` terminates without computing
        b+1 (Q5). Each iteration gets a fresh frame (SC-LP): the pattern
        bindings live in their own scope around the body's block frame,
        so break/continue/return/fail/trap unwind per-iteration defers
        exactly like `while` bodies do."""
        iterable = yield from self._eval(stmt.iterable, env)
        if isinstance(iterable, RangeValue):
            if iterable.start is None or iterable.end is None:
                raise Trap("type", "open-ended range (..b / a..) cannot be "
                                   "iterated outside a slice")
            cur, end, incl = iterable.start, iterable.end, iterable.inclusive
            while True:
                if (cur > end) if incl else (cur >= end):
                    break
                self._step()
                if (yield from self._for_iteration(stmt, cur, env)) == "break":
                    break
                if incl and cur == end:
                    break
                cur += 1
            return None
        items = _seq_items(iterable)
        if items is None:
            if type(iterable) is str:
                raise Trap("type", "for over Str/String directly is not "
                                   "supported (use for c in chars(s))")
            raise Trap("type", f"for needs a collection, range, or "
                               f"chars(...), got {_typename(iterable)}")
        for item in list(items):  # snapshot: mutation in the body is unseen
            self._step()
            if (yield from self._for_iteration(stmt, item, env)) == "break":
                break
        return None

    def _for_iteration(self, stmt: A.For, item, env: _Env):
        """One iteration: pattern-bind the element (cloned, fresh scope),
        run the body block; _Break/_Continue become 'break'/'continue'."""
        bindings = self._match_pattern(item, stmt.pattern)
        if bindings is None:
            raise Trap("pattern", "for-loop pattern does not match an element")
        env.scopes.append({k: _Binding(_clone(v), stmt.mutable)
                           for k, v in bindings.items()})
        try:
            yield from self._exec_block(stmt.body, env)
        except _Break:
            return "break"
        except _Continue:
            return "continue"
        finally:
            env.scopes.pop()
        return None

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
        # actors.md section 2/6.3: scope exit stops every actor spawned in
        # the scope BEFORE joining its tasks, so blocked askers/senders wake
        # with Stopped instead of deadlocking the join.
        for actor in record.actors:
            self._actor_stop(actor)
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
                return _clone((yield from interp._exec_block(block, child)))
            except _Return as r:
                return _clone(r.value)  # lenient: return inside spawn = task tail
            except _Fail as f:  # fail/? targets the task outcome (SM-R6b)
                return EnumValue("Result", "Err", (_clone(f.value),))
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
        return _clone(value)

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
        if isinstance(expr, A.InterpStr):
            # TX-INTERP: holes evaluate L-to-R, each formatted with Display
            # (display() traps "type" for values without one, e.g. Array).
            out = []
            for part in expr.parts:
                if isinstance(part, A.StrLit):
                    out.append(part.value)
                else:
                    out.append((yield from self._display_of(
                        (yield from self._eval(part, env)), env)))
            return "".join(out)
        if isinstance(expr, A.Range):
            if expr.start is None or expr.end is None:
                raise Trap("type", "open-ended ranges (a.. / ..b) need a "
                                   "slice position, which the oracle does "
                                   "not support; give both endpoints")
            start = yield from self._eval(expr.start, env)
            end = yield from self._eval(expr.end, env)
            if not _is_int(start) or not _is_int(end):
                raise Trap("type", f"range endpoints must be i64, got "
                                   f"{_typename(start)} and {_typename(end)}")
            return RangeValue(start, end, expr.inclusive)
        if isinstance(expr, A.BytesLit): return BytesValue(expr.value)
        if isinstance(expr, A.Borrow):
            return (yield from self._eval(expr.operand, env))
        if isinstance(expr, A.PathExpr):
            return self._eval_path_value(expr.parts)
        if isinstance(expr, A.BoolLit): return expr.value
        if isinstance(expr, A.Var):
            bind = self._lookup(env.scopes, expr.name)
            if bind is None:
                # Bare builtin unit ctors (`None` in first10/09): a bound
                # variable or user fn of the same name shadows this.
                if expr.name in ("Some", "None", "Ok", "Err") \
                        and expr.name not in self.functions:
                    return self._make_ctor_value(expr.name, [])
                raise Trap("unbound", f"unbound name {expr.name!r}")
            return bind.value
        if isinstance(expr, A.Unary):
            v = yield from self._eval(expr.operand, env)
            if expr.op == "!": return not self._require_bool(v, "operand of '!'")
            if not _is_int(v): raise Trap("type", f"operand of unary '-' must be int, got {type(v).__name__}")
            return self._checked(-v)
        if isinstance(expr, A.Binary):
            return (yield from self._eval_binary(expr, env))
        if isinstance(expr, A.Cast):
            return (yield from self._eval_cast(expr, env))
        if isinstance(expr, A.Closure):
            return ClosureValue(expr.params, expr.body,
                                [dict(s) for s in env.scopes])
        if isinstance(expr, A.TrailingCall):
            return (yield from self._eval_trailing(expr, env))
        if isinstance(expr, A.Call):
            return (yield from self._eval_call(expr, env))
        if isinstance(expr, A.MethodCall):
            return (yield from self._eval_method(expr, env))
        if isinstance(expr, A.Field):
            if isinstance(expr.obj, A.Var) \
                    and self._lookup(env.scopes, expr.obj.name) is None \
                    and expr.obj.name[:1].isupper() and expr.name[:1].isupper() \
                    and expr.obj.name not in self.functions:
                # Qualified enum ctor `Type.Variant` (Timer `AttemptsErr.Io`
                # spelling): the head names a type, not a bound variable.
                return self._make_ctor_value(expr.name, [])
            obj = yield from self._eval(expr.obj, env)
            return self._get_field(obj, expr.name)
        if isinstance(expr, A.UnitLit):
            return None
        if isinstance(expr, A.StructLit):
            return (yield from self._eval_struct_lit(expr, env))
        if isinstance(expr, A.CtorExpr):
            return (yield from self._eval_ctor(expr, env))
        if isinstance(expr, A.ListLit):
            return (yield from self._eval_list_lit(expr, env))
        if isinstance(expr, A.TupleLit):
            items = []
            for it in expr.items:
                items.append((yield from self._eval(it, env)))
            return TupleValue(tuple(items))
        if isinstance(expr, A.Index):
            obj = yield from self._eval(expr.obj, env)
            if len(expr.indices) == 1 and isinstance(expr.indices[0], A.Range):
                # Slice: open ends stay None (a standalone Range eval traps
                # them); endpoints evaluate L-to-R.
                rng = expr.indices[0]
                start = None if rng.start is None else (yield from self._eval(rng.start, env))
                end = None if rng.end is None else (yield from self._eval(rng.end, env))
                return self._get_slice(obj, RangeValue(start, end, rng.inclusive))
            indices = []
            for ix in expr.indices:
                indices.append((yield from self._eval(ix, env)))
            return self._get_index(obj, indices)
        if isinstance(expr, A.Match):
            return (yield from self._eval_match(expr, env))
        if isinstance(expr, A.Try):
            v = yield from self._eval(expr.expr, env)
            view = _enum_view(v)
            if view is not None and view[0] == "Ok" and view[2] is None and len(view[1]) == 1:
                return view[1][0]
            if view is not None and view[0] == "Err" and view[2] is None and len(view[1]) == 1:
                raise _Fail(view[1][0])
            raise Trap("type", f"`?` needs a Result value, got {_typename(v)} "
                               "(`?` does not apply to Option)")
        if isinstance(expr, A.Fail):
            raise _Fail((yield from self._eval(expr.value, env)))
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

    # -- struct/enum construction, list literals, match --
    @staticmethod
    def _validate_field_inits(owner, declared, inits):
        """inits: [(field, value)] already evaluated L-to-R (side effects
        precede these traps, mirroring call arity). Returns ordered dict."""
        seen = {}
        for fname, v in inits:
            if fname in seen:
                raise Trap("duplicate-field", f"{owner} field {fname!r} given twice")
            if fname not in declared:
                raise Trap("no-field", f"{owner} has no field {fname!r}")
            seen[fname] = v
        missing = [f for f in declared if f not in seen]
        if missing:
            raise Trap("missing-field",
                       f"{owner} missing field(s): {', '.join(missing)}")
        return {f: seen[f] for f in declared}

    def _eval_struct_lit(self, expr: A.StructLit, env: _Env):
        inits = []
        for fname, fexpr in expr.inits:  # field inits evaluate in source order
            inits.append((fname, (yield from self._eval(fexpr, env))))
        decl = self.structs.get(expr.name)
        if decl is None:
            raise Trap("unbound", f"unknown struct {expr.name!r}")
        fields = self._validate_field_inits(f"struct {expr.name!r}", decl.fields, inits)
        return StructValue(expr.name, fields)

    def _eval_ctor(self, expr: A.CtorExpr, env: _Env):
        if expr.struct_inits is not None:
            inits = []
            for fname, fexpr in expr.struct_inits:
                inits.append((fname, (yield from self._eval(fexpr, env))))
            candidates = self.enum_variants.get(expr.variant, [])
            struct_cands = [(e, v) for e, v in candidates if v.struct_fields is not None]
            if not struct_cands:
                if candidates:
                    raise Trap("type", f".{expr.variant} is not a struct variant")
                raise Trap("unbound", f"unknown enum variant .{expr.variant} (struct form)")
            init_names = {f for f, _v in inits}
            chosen = next(((e, v) for e, v in struct_cands
                           if set(v.struct_fields) == init_names), struct_cands[0])
            fields = self._validate_field_inits(
                f"enum variant .{expr.variant}", chosen[1].struct_fields, inits)
            return EnumValue(chosen[0].name, expr.variant, (), fields)
        labelled = yield from self._eval_args(expr.args or [], env)
        self._reject_labels(labelled, f".{expr.variant}()")
        return self._make_ctor_value(expr.variant, [v for _l, v in labelled])

    def _eval_path_value(self, parts):
        """Value (non-call) path: builtin associated consts and declared
        enum unit variants (`i64::MAX`, `Duration::ZERO`, `E::Unit`)."""
        if len(parts) == 2:
            head, last = parts
            if head == "i64" and last == "MAX": return I64_MAX
            if head == "i64" and last == "MIN": return I64_MIN
            if head == "Duration" and last == "ZERO": return DurationValue(0)
            for enum_decl, var in self.enum_variants.get(last, []):
                if enum_decl.name == head and var.struct_fields is None:
                    if var.arity != 0:
                        raise Trap("arity", f"{head}::{last} takes {var.arity} "
                                            f"argument(s), got 0")
                    return EnumValue(head, last, ())
        raise Trap("type", f"path {'::'.join(parts)} is not a value in this "
                           "subset (associated fns are callable; only "
                           "i64::MAX/MIN, Duration::ZERO, and enum unit "
                           "variants are values)")

    def _make_ctor_value(self, variant, args):
        args = tuple(_clone(v) for v in args)
        candidates = self.enum_variants.get(variant, [])
        if candidates:
            fits = [(e, v) for e, v in candidates
                    if v.struct_fields is None and v.arity == len(args)]
            if fits:
                enum_name = fits[0][0].name if len(fits) == 1 else None
                return EnumValue(enum_name, variant, args)
            _e, first = candidates[0]
            if first.struct_fields is not None:
                raise Trap("arity", f".{variant} is a struct variant "
                                    f"({', '.join(first.struct_fields)}); "
                                    "use .Ctor { field: value } form")
            raise Trap("arity", f".{variant} takes {first.arity} argument(s), "
                                f"got {len(args)}")
        builtin = {"Some": ("Option", 1), "None": ("Option", 0),
                   "Ok": ("Result", 1), "Err": ("Result", 1)}.get(variant)
        if builtin is not None:
            enum_name, arity = builtin
            if len(args) != arity:
                raise Trap("arity", f"{variant} takes {arity} argument(s), got {len(args)}")
            return EnumValue(enum_name, variant, args)
        # No declared/builtin variant: lenient inferred constructor (the
        # oracle tracks no expected type, so `.Ctor` cannot be resolved).
        return EnumValue(None, variant, args)

    def _eval_list_lit(self, expr: A.ListLit, env: _Env):
        values = []
        for it in expr.items:
            values.append((yield from self._eval(it, env)))
        if not values:
            return ArrayValue([])
        if any(isinstance(v, TensorValue) for v in values):
            if not all(isinstance(v, TensorValue) for v in values):
                raise Trap("type", "list literal mixes tensor and non-tensor elements")
            if len({v.shape for v in values}) != 1:
                raise Trap("type", "ragged tensor literal: element shapes differ")
            flat = [x for v in values for x in v.flat]
            return TensorValue((len(values),) + values[0].shape, flat)
        if any(isinstance(v, ArrayValue) for v in values):
            if not all(isinstance(v, ArrayValue) for v in values):
                raise Trap("type", "list literal mixes array and non-array elements")
            if len({len(v.items) for v in values}) != 1:
                raise Trap("type", "ragged nested list literal: row lengths differ")
            flat = [x for v in values for x in v.items]
            return TensorValue((len(values), len(values[0].items)), flat)
        return ArrayValue(values)

    def _eval_match(self, expr: A.Match, env: _Env):
        scrutinee = yield from self._eval(expr.scrutinee, env)  # evaluated once
        for arm in expr.arms:  # top-to-bottom; first test+guard wins (SM-R7)
            for alt in arm.alternatives:
                bindings = self._match_pattern(scrutinee, alt)
                if bindings is None:
                    continue
                env.scopes.append({k: _Binding(_clone(v), False)
                                   for k, v in bindings.items()})
                try:
                    if arm.guard is not None and not self._require_bool(
                            (yield from self._eval(arm.guard, env)), "match guard"):
                        continue  # finally pops this arm's bindings; try next
                    if isinstance(arm.result, A.BlockStmt):
                        return (yield from self._exec_block(arm.result, env))
                    return (yield from self._eval(arm.result, env))
                finally:
                    env.scopes.pop()
        raise Trap("match-non-exhaustive",
                   "no match arm matched the scrutinee "
                   "(real Nova rejects this statically: NOVA-TYPE011)")

    @staticmethod
    def _merge_bindings(base, extra):
        for k, v in extra.items():
            if k in base:
                raise Trap("duplicate-binding", f"pattern binds {k!r} twice")
            base[k] = v
        return base

    def _match_pattern(self, value, pat):
        """Pure test phase (SM-R7): bindings dict on success, None on no
        match. Variant-shape mismatches on a matched variant trap."""
        if isinstance(pat, A.ModePat):  # modes parsed/dropped (no checker)
            return self._match_pattern(value, pat.subpattern)
        if isinstance(pat, A.OrPat):
            for alt in pat.alternatives:
                got = self._match_pattern(value, alt)
                if got is not None:
                    return got
            return None
        if isinstance(pat, A.AtPat):
            got = self._match_pattern(value, pat.subpattern)
            if got is None:
                return None
            if pat.name in got:
                raise Trap("duplicate-binding", f"pattern binds {pat.name!r} twice")
            got[pat.name] = value  # whole scrutinee (cloned at arm entry)
            return got
        if isinstance(pat, A.WildcardPat):
            return {}
        if isinstance(pat, A.BindPat):
            return {pat.name: value}
        if isinstance(pat, A.LitPat):
            if type(value) is type(pat.value) and value == pat.value:
                return {}
            return None
        if isinstance(pat, A.TuplePat):
            if not isinstance(value, TupleValue):
                return None
            if len(pat.subpatterns) != len(value.items):
                raise Trap("pattern-arity",
                           f"tuple pattern has {len(pat.subpatterns)} element(s), "
                           f"the value has {len(value.items)}")
            out: dict = {}
            for sub, item in zip(pat.subpatterns, value.items):
                got = self._match_pattern(item, sub)
                if got is None:
                    return None
                self._merge_bindings(out, got)
            return out
        if isinstance(pat, A.CtorPat):
            view = _enum_view(value)
            if view is None or view[0] != pat.variant:
                return None
            args, fields = view[1], view[2]
            if pat.struct_fields is not None:
                if fields is None:
                    raise Trap("pattern", f".{pat.variant} carries a tuple "
                                          "payload, not struct fields")
                out = {}
                for fname, sub in pat.struct_fields:
                    # `..` (rest) is parsed but not enforced/needed: the
                    # literal-side validation guarantees every declared
                    # field is present, and unlisted fields are ignored.
                    if fname not in fields:
                        raise Trap("no-field",
                                   f"enum variant .{pat.variant} has no field {fname!r}")
                    got = self._match_pattern(fields[fname], sub)
                    if got is None:
                        return None
                    self._merge_bindings(out, got)
                return out
            if pat.subpatterns is not None:
                if fields is not None:
                    raise Trap("pattern", f".{pat.variant} is a struct variant; "
                                          "use a struct pattern")
                if len(pat.subpatterns) != len(args):
                    raise Trap("pattern-arity",
                               f".{pat.variant} pattern has {len(pat.subpatterns)} "
                               f"value(s), the value carries {len(args)}")
                out = {}
                for sub, item in zip(pat.subpatterns, args):
                    got = self._match_pattern(item, sub)
                    if got is None:
                        return None
                    self._merge_bindings(out, got)
                return out
            if fields is None and args:
                raise Trap("pattern-arity",
                           f".{pat.variant} unit pattern, the value carries "
                           f"{len(args)} payload(s)")
            return {}
        if isinstance(pat, A.StructPat):
            if not isinstance(value, StructValue) or value.type_name != pat.type_name:
                return None
            out = {}
            for fname, sub in pat.fields:
                if fname not in value.fields:
                    raise Trap("no-field",
                               f"struct {pat.type_name!r} has no field {fname!r}")
                got = self._match_pattern(value.fields[fname], sub)
                if got is None:
                    return None
                self._merge_bindings(out, got)
            return out
        raise Trap("internal", f"unknown pattern {type(pat).__name__}")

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
            # Structural equality (SEMANTICS.md delta-cmp): aggregates compare
            # by content; mismatched categories are a type trap, as before.
            if isinstance(left, (ErasedValue, DynValue)) \
                    or isinstance(right, (ErasedValue, DynValue)):
                raise Trap("type", "erased values have no == (DY-ERASED: "
                                   "compare TypeIds, downcast first)")
            lea, leb = _enum_view(left), _enum_view(right)
            if lea is not None or leb is not None:
                if lea is None or leb is None:
                    raise Trap("type", f"cannot compare {_typename(left)} with {_typename(right)}")
                eq = _values_equal(left, right)
                return eq if op == "==" else not eq
            if _is_vec_like(left) or _is_vec_like(right):
                if not (_is_vec_like(left) and _is_vec_like(right)):
                    raise Trap("type", f"cannot compare {_typename(left)} with {_typename(right)}")
                eq = _values_equal(left, right)
                return eq if op == "==" else not eq
            if type(left) is not type(right) and not (left is None and right is None):
                raise Trap("type", f"cannot compare {type(left).__name__} with {type(right).__name__}")
            eq = _values_equal(left, right)
            return eq if op == "==" else not eq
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
        if isinstance(expr.callee, A.PathExpr):
            return (yield from self._eval_path_call(expr, env))
        # Callee identity resolved first, then args strictly left-to-right,
        # then arity checked -- so arg side effects precede an arity trap.
        name = expr.callee.name if isinstance(expr.callee, A.Var) else None
        is_builtin = name is not None and self._is_builtin_name(name, env)
        if name == "unsafe_cast" and name not in self.functions \
                and self._lookup(env.scopes, "unsafe_cast") is None:
            # DY-UNSAFE: no unchecked cast exists in v1. Args still
            # evaluate L-to-R, then the CastError trap (never a value).
            yield from self._eval_args(expr.args, env)
            raise Trap("cast-error", "CastError: unsafe_cast is unavailable "
                                    "in v1 (every downcast is checked: "
                                    "is/as?/as!)")
        if name == "reflect" and name not in self.functions \
                and self._lookup(env.scopes, "reflect") is None:
            # DY-REFL: reflect<T>() is static info only, comptime-only.
            # The descriptor is a host struct whose sole field is `name`;
            # it carries no runtime structural surface beyond that.
            yield from self._eval_args(expr.args, env)
            if env.comptime_depth == 0:
                raise Trap("type", "reflect<T> is comptime-only (DY-REFL: "
                                   "runtime sees TypeId identity only)")
            targs = getattr(expr, "type_args", []) or []
            if len(targs) != 1:
                raise Trap("arity", "reflect<T> needs exactly one type "
                                    "argument")
            key = self._capture_key(targs[0], env)
            dname = key.split("<")[0].strip()
            return StructValue("ReflectDescriptor", {"name": dname})
        if isinstance(expr.callee, A.Closure) or (
                name is not None
                and isinstance((b := self._lookup(env.scopes, name)),
                               _Binding)
                and isinstance(b.value, ClosureValue)):
            # Pipe-closure call: `f(args)` where f binds a closure value,
            # or a directly parenthesised closure callee.
            if isinstance(expr.callee, A.Closure):
                clo = yield from self._eval(expr.callee, env)
            else:
                clo = b.value
            labelled_args = yield from self._eval_args(expr.args, env)
            self._reject_labels(labelled_args, "closure call")
            return (yield from self._call_closure_gen(
                clo, [v for _l, v in labelled_args], env))
        if is_builtin and name == "spawn_actor":
            # The handler argument is a function item, never evaluated.
            return (yield from self._eval_spawn_actor(expr.args, env))
        if is_builtin and name in ("par_map", "par_reduce"):
            # The element/combine argument is a function item, never evaluated.
            return (yield from self._eval_par(name, expr.args, env))
        if name is not None and name not in self.functions and not is_builtin:
            yield from self._eval(expr.callee, env)  # raises unbound / yields non-callable value
            raise Trap("type", f"{name!r} is not a function")
        if name is None:
            yield from self._eval(expr.callee, env)
            raise Trap("type", "only named functions can be called in this subset")
        labelled_args = yield from self._eval_args(expr.args, env)
        if is_builtin:
            return (yield from self._eval_builtin(name, labelled_args, env,
                                                  getattr(expr, "type_args", [])))
        self._reject_labels(labelled_args, f"call to {name}()")
        args = [v for _l, v in labelled_args]
        decl = self.functions[name]
        if len(args) != len(decl.params):
            raise Trap("arity", f"{name} takes {len(decl.params)} argument(s), got {len(args)}")
        return (yield from self._call_function_gen(
            name, args, env, getattr(expr, "type_args", [])))

    def _eval_builtin(self, name: str, labelled_args, env: _Env, type_args=()):
        args = [v for _l, v in labelled_args]
        if name == "chan":
            return self._make_chan(labelled_args)
        if name == "Vec":
            return self._make_vec(labelled_args)
        if name == "Cell":
            self._reject_labels(labelled_args, "Cell()")
            if len(args) != 1:
                raise Trap("arity", f"Cell takes 1 argument, got {len(args)}")
            return CellValue(_clone(args[0]))
        if name == "now":
            self._reject_labels(labelled_args, "now()")
            if args:
                raise Trap("arity", f"now takes 0 arguments, got {len(args)}")
            return DurationValue(self.clock_ms * 1_000_000)
        if name == "advance_fake_clock":
            self._reject_labels(labelled_args, "advance_fake_clock()")
            if len(args) != 1:
                raise Trap("arity", "advance_fake_clock takes 1 argument, "
                                    f"got {len(args)}")
            self.clock_ms += self._duration_millis(args[0],
                                                   "advance_fake_clock()")
            return None
        if name == "type_id":
            # DY-ID: type_id<T>() -> TypeId of the nominal type argument.
            self._reject_labels(labelled_args, "type_id()")
            if args:
                raise Trap("type", "type_id takes no value argument "
                                   "(write type_id<T>() or value.type_id())")
            if not type_args or len(type_args) != 1:
                raise Trap("arity", "type_id<T>() needs exactly one type "
                                    "argument")
            return TypeIdValue(self._capture_key(type_args[0], env))
        if name == "cons":
            self._reject_labels(labelled_args, "cons()")
            if len(args) != 2:
                raise Trap("arity", f"cons takes 2 arguments, got {len(args)}")
            return self._cons(args[0], args[1])
        if name == "tail":
            self._reject_labels(labelled_args, "tail()")
            if len(args) != 1:
                raise Trap("arity", f"tail takes 1 argument, got {len(args)}")
            return self._tail(args[0])
        if name in ("Ok", "Err", "Some", "None"):
            self._reject_labels(labelled_args, f"{name}()")
            return self._make_ctor_value(name, args)
        if name == "len":
            self._reject_labels(labelled_args, "len()")
            if len(args) != 1:
                raise Trap("arity", f"len takes 1 argument, got {len(args)}")
            return self._len_of(args[0])
        if name == "chars":
            self._reject_labels(labelled_args, "chars()")
            if len(args) != 1:
                raise Trap("arity", f"chars takes 1 argument, got {len(args)}")
            return self._chars_of(args[0])
        if name == "to_string":
            self._reject_labels(labelled_args, "to_string()")
            if len(args) != 1:
                raise Trap("arity", f"to_string takes 1 argument, got {len(args)}")
            return (yield from self._display_of(args[0], env))
        if name == "from_utf8":
            self._reject_labels(labelled_args, "from_utf8()")
            if len(args) != 1:
                raise Trap("arity", f"from_utf8 takes 1 argument, got {len(args)}")
            if not isinstance(args[0], BytesValue):
                raise Trap("type", f"from_utf8 needs Bytes, got {_typename(args[0])}")
            try:
                return EnumValue("Result", "Ok", (bytes(args[0].data).decode("utf-8"),))
            except UnicodeDecodeError:
                return EnumValue("Result", "Err", (EnumValue(None, "Utf8Error", ()),))
        if name == "bytes_of":
            self._reject_labels(labelled_args, "bytes_of()")
            if len(args) != 1:
                raise Trap("arity", f"bytes_of takes 1 argument, got {len(args)}")
            if type(args[0]) is not str:
                raise Trap("type", f"bytes_of needs Str/String, got {_typename(args[0])}")
            try:
                return BytesValue(args[0].encode("utf-8"))
            except UnicodeEncodeError:
                raise Trap("invalid-utf8", "Str contains lone surrogates") from None
        if name in ("reshape", "reshape_checked"):
            self._reject_labels(labelled_args, f"{name}()")
            if len(args) != 1:
                raise Trap("arity", f"{name} takes 1 argument, got {len(args)}")
            return self._reshape(name, type_args, args[0])
        self._reject_labels(labelled_args, f"{name}()")
        if name == "print":
            if len(args) != 1:
                raise Trap("arity", f"print takes 1 argument, got {len(args)}")
            self.world.print((yield from self._display_of(args[0], env)))
            return None
        if name == "post":
            if len(args) != 2:
                raise Trap("arity", f"post takes 2 arguments, got {len(args)}")
            return self._actor_post(args[0], args[1])
        if name == "ask":
            if len(args) != 2:
                raise Trap("arity", f"ask takes 2 arguments, got {len(args)}")
            return (yield from self._actor_ask_gen(args[0], args[1], env))
        if name == "stop":
            if len(args) != 1:
                raise Trap("arity", f"stop takes 1 argument, got {len(args)}")
            self._actor_stop_op(args[0])
            return None
        if name == "send":
            if len(args) != 2:
                raise Trap("arity", f"send takes 2 arguments, got {len(args)}")
            if isinstance(args[0], ActorRefValue):
                return (yield from self._actor_send_gen(args[0], args[1], env))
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

    @staticmethod
    def _duration_millis(v, what) -> int:
        """Host fake-clock conversion: Duration -> whole milliseconds
        (sub-millisecond spans truncate; the oracle clock is ms-grained),
        a bare int is taken as milliseconds (lenient)."""
        if isinstance(v, DurationValue):
            return v.nanos // 1_000_000
        if _is_int(v):
            return v
        raise Trap("type", f"{what} needs a Duration, got {_typename(v)}")

    def _cons(self, x, seq):
        """cons(x, xs) (IX-OPS Array successor surface): prepend, keeping
        the container kind (Array / 1-D Tensor / Vec)."""
        if isinstance(seq, ArrayValue):
            return ArrayValue([_clone(x)] + list(seq.items))
        if isinstance(seq, TensorValue):
            if len(seq.shape) != 1:
                raise Trap("type", "cons needs a 1-D Tensor in this subset")
            return TensorValue((len(seq.flat) + 1,), [_clone(x)] + list(seq.flat))
        if isinstance(seq, VecValue):
            return VecValue([_clone(x)] + list(seq.items))
        items = _seq_items(seq)
        if items is not None:
            return ArrayValue([_clone(x)] + list(items))
        raise Trap("type", f"cons needs a sequence, got {_typename(seq)}")

    def _tail(self, seq):
        """tail(xs) (IX-OPS): drop the first element, keeping the kind."""
        if isinstance(seq, ArrayValue):
            items, make = list(seq.items), ArrayValue
        elif isinstance(seq, TensorValue):
            if len(seq.shape) != 1:
                raise Trap("type", "tail needs a 1-D Tensor in this subset")
            items = list(seq.flat)
            make = lambda it: TensorValue((len(it),), it)
        elif isinstance(seq, VecValue):
            items, make = list(seq.items), VecValue
        else:
            got = _seq_items(seq)
            if got is None:
                raise Trap("type", f"tail needs a sequence, got {_typename(seq)}")
            items, make = list(got), ArrayValue
        if not items:
            raise Trap("index-out-of-bounds", "tail of an empty sequence")
        return make(items[1:])

    # -- actors (spec/actors.md) --
    @staticmethod
    def _result_ok(v):
        return EnumValue("Result", "Ok", (_clone(v),))

    @staticmethod
    def _result_err(enum_name, variant, payload=()):
        inner = EnumValue(enum_name, variant,
                          tuple(_clone(x) for x in payload))
        return EnumValue("Result", "Err", (inner,))

    @staticmethod
    def _deliver_now(sched, chan, value):
        """Synchronous chan delivery without yielding the caller (the
        simulator's send_now harness-pre-fill precedent, via its own
        waiter-pop/wake helpers): hand off to a blocked receiver, else
        buffer.  Successful actor enqueues linearize at this point in the
        caller's segment; the woken task runs at its next checkpoint."""
        recv = sched._pop_valid_recv_waiter(chan)
        if recv is not None:
            rtask, _bid = recv
            rtask.received_value = value
            sched._wake(rtask, "event")
            sched._wake_select_waiters(chan)
            return
        chan._buffer.append(value)
        sched._wake_select_waiters(chan)

    @staticmethod
    def _actor_require_ref(v, what):
        if not isinstance(v, ActorRefValue):
            raise Trap("type", f"{what} needs an ActorRef, got {_typename(v)}")
        return v

    def _actor_enqueue(self, actor, envelope):
        actor.mailbox.append(envelope)
        self._deliver_now(actor.sched, actor.token_chan, True)

    @staticmethod
    def _actor_slot_free(actor):
        return (actor.status == "alive" and not actor.space_waiters
                and len(actor.mailbox) < actor.capacity)

    def _actor_post(self, ref, msg):
        actor = self._actor_require_ref(ref, "post")
        if actor.status != "alive":
            return self._result_err("PostError", "Stopped")
        if not self._actor_slot_free(actor):
            return self._result_err("PostError", "MailboxFull")
        self._actor_enqueue(actor, _ActorEnvelope(_clone(msg), None))
        return self._result_ok(None)

    def _actor_send_gen(self, ref, msg, env: _Env):
        actor = self._actor_require_ref(ref, "send")
        if actor.status != "alive":
            return self._result_err("SendError", "Stopped")
        if self._actor_slot_free(actor):
            self._actor_enqueue(actor, _ActorEnvelope(_clone(msg), None))
            return self._result_ok(None)
        waiter = _ActorWaiter("send", _clone(msg), None, _SchedChan(1))
        actor.space_waiters.append(waiter)
        try:
            yield from env.ctx.recv(waiter.signal_chan)
        except (_Cancelled, _DeadlineExceeded):
            if waiter in actor.space_waiters:
                actor.space_waiters.remove(waiter)
            raise
        if waiter.outcome is not None and waiter.outcome[0] == "enqueued":
            return self._result_ok(None)
        if waiter.outcome is not None and waiter.outcome[0] == "trap":
            raise waiter.outcome[1]
        return self._result_err("SendError", "Stopped")

    def _actor_ask_gen(self, ref, msg, env: _Env):
        actor = self._actor_require_ref(ref, "ask")
        if actor.status != "alive":
            return self._result_err("AskError", "Stopped")
        reply_chan = _SchedChan(1)
        if self._actor_slot_free(actor):
            self._actor_enqueue(actor, _ActorEnvelope(_clone(msg), reply_chan))
        else:
            waiter = _ActorWaiter("ask", _clone(msg), reply_chan, _SchedChan(1))
            actor.space_waiters.append(waiter)
            try:
                yield from env.ctx.recv(waiter.signal_chan)
            except (_Cancelled, _DeadlineExceeded):
                if waiter in actor.space_waiters:
                    actor.space_waiters.remove(waiter)
                raise
            outcome = waiter.outcome
            if outcome is None or outcome[0] == "stopped":
                return self._result_err("AskError", "Stopped")
            if outcome[0] == "failed":
                return self._result_err("AskError", "Failed", (outcome[1],))
            if outcome[0] == "trap":
                raise outcome[1]
            # "enqueued": message transferred by the actor; wait for reply
        kind, val = (yield from env.ctx.recv(reply_chan))
        if kind == "ok":
            return self._result_ok(val)
        if kind == "failed":
            return self._result_err("AskError", "Failed", (val,))
        if kind == "trap":
            raise val
        if kind == "noreply":
            return self._result_err("AskError", "NoReply")
        return self._result_err("AskError", "Stopped")

    def _actor_stop_op(self, ref):
        self._actor_stop(self._actor_require_ref(ref, "stop"))

    def _actor_stop(self, actor: ActorRefValue):
        """Explicit stop / scope-exit stop (idempotent): queued messages
        are dropped (their askers get Stopped), space-waiters wake Stopped,
        the in-flight handler (if any) completes and still replies."""
        if actor.status != "alive":
            return
        actor.status = "stopped"
        for item in list(actor.mailbox):
            if item.reply_chan is not None:
                self._deliver_now(actor.sched, item.reply_chan, ("stopped", None))
        actor.mailbox.clear()
        for w in list(actor.space_waiters):
            w.outcome = ("stopped", None)
            self._deliver_now(actor.sched, w.signal_chan, True)
        actor.space_waiters.clear()
        self._deliver_now(actor.sched, actor.token_chan, True)

    def _actor_fill_slot(self, actor: ActorRefValue):
        """Slot freed by a dequeue: transfer the oldest space-waiter's
        message into the mailbox atomically (FIFO backpressure)."""
        while actor.space_waiters and len(actor.mailbox) < actor.capacity \
                and actor.status == "alive":
            w = actor.space_waiters.popleft()
            actor.mailbox.append(_ActorEnvelope(w.msg, w.reply_chan))
            w.outcome = ("enqueued", None)
            self._deliver_now(actor.sched, w.signal_chan, True)
            self._deliver_now(actor.sched, actor.token_chan, True)

    def _actor_fail(self, actor: ActorRefValue, inflight, err):
        """Handler Err(e): terminal.  Standing askers (in-flight + queued +
        space-waiting asks) get Failed(e); space-waiting sends get Stopped;
        later operations get Stopped (status check)."""
        actor.status = "failed"
        actor.fail_err = _clone(err)
        if inflight is not None and inflight.reply_chan is not None:
            self._deliver_now(actor.sched, inflight.reply_chan,
                              ("failed", _clone(err)))
        for item in list(actor.mailbox):
            if item.reply_chan is not None:
                self._deliver_now(actor.sched, item.reply_chan,
                                  ("failed", _clone(err)))
        actor.mailbox.clear()
        for w in list(actor.space_waiters):
            w.outcome = ("failed", _clone(err)) if w.kind == "ask" \
                else ("stopped", None)
            self._deliver_now(actor.sched, w.signal_chan, True)
        actor.space_waiters.clear()

    def _actor_terminal_trap(self, actor: ActorRefValue, inflight, trap):
        actor.status = "trapped"
        actor.trap = trap
        if inflight is not None and inflight.reply_chan is not None:
            self._deliver_now(actor.sched, inflight.reply_chan, ("trap", trap))
        for item in list(actor.mailbox):
            if item.reply_chan is not None:
                self._deliver_now(actor.sched, item.reply_chan, ("trap", trap))
        actor.mailbox.clear()
        for w in list(actor.space_waiters):
            w.outcome = ("trap", trap)
            self._deliver_now(actor.sched, w.signal_chan, True)
        actor.space_waiters.clear()

    def _actor_loop(self, actor: ActorRefValue, env: _Env):
        interp = self
        try:
            while True:
                if actor.status != "alive":
                    return None
                yield from env.ctx.recv(actor.token_chan)  # checkpoint
                if actor.status != "alive":
                    return None
                if not actor.mailbox:
                    continue  # stale token (stop drained between wake/run)
                item = actor.mailbox.popleft()  # in-flight: no longer pending
                self._actor_fill_slot(actor)
                try:
                    result = (yield from interp._call_function_gen(
                        actor.handler_name, [actor.state, item.msg], env))
                    view = _enum_view(result)
                    if view is not None and view[0] == "Err" \
                            and view[2] is None and len(view[1]) == 1:
                        self._actor_fail(actor, item, view[1][0])
                        return None
                    if view is None or view[0] != "Ok" or view[2] is not None \
                            or len(view[1]) != 1:
                        raise Trap("type", f"actor handler {actor.handler_name!r} "
                                           "must return Result<(S, Option<R>), E>, "
                                           f"got {_typename(result)}")
                    payload = view[1][0]
                    if not isinstance(payload, TupleValue) or len(payload.items) != 2:
                        raise Trap("type", f"actor handler {actor.handler_name!r} "
                                           "Ok payload must be a (state, reply) tuple")
                    new_state, reply_opt = payload.items
                    if item.reply_chan is not None:
                        rv = _enum_view(reply_opt)
                        if rv is not None and rv[0] == "Some" and len(rv[1]) == 1:
                            outcome = ("ok", _clone(rv[1][0]))
                        elif rv is not None and rv[0] == "None" and len(rv[1]) == 0:
                            outcome = ("noreply", None)
                        else:
                            raise Trap("type", f"actor handler {actor.handler_name!r} "
                                               "reply must be Option, got "
                                               f"{_typename(reply_opt)}")
                    else:
                        outcome = None
                except (_Cancelled, _DeadlineExceeded):
                    raise  # handled by the loop's outer clause
                except Trap as t:
                    # actors.md section 5: traps exit 101, never .Failed.
                    self._actor_terminal_trap(actor, item, t)
                    raise
                except Exception as e:  # noqa: BLE001 -- internal bug: never strand askers
                    t = Trap("internal",
                             f"actor handler failed unexpectedly: {e!r}")
                    self._actor_terminal_trap(actor, item, t)
                    raise t
                actor.state = new_state
                if outcome is not None:
                    # Delivered even if stop() ran during the handler (6.1).
                    self._deliver_now(actor.sched, item.reply_chan, outcome)
        except (_Cancelled, _DeadlineExceeded):
            self._actor_stop(actor)
            raise

    def _eval_spawn_actor(self, raw_args, env: _Env):
        vals: dict = {}
        handler_name = None
        filled: set = set()

        def _handler_of(node):
            return node.name if isinstance(node, A.Var) else None

        for raw in raw_args:
            if isinstance(raw, A.Labelled):
                if raw.label in ("capacity", "init") and raw.label not in filled:
                    filled.add(raw.label)
                    vals[raw.label] = (yield from self._eval(raw.expr, env))
                elif raw.label == "handler" and "handler" not in filled:
                    filled.add("handler")
                    handler_name = _handler_of(raw.expr)
                    if handler_name is None:
                        yield from self._eval(raw.expr, env)
                        raise Trap("type", "spawn_actor handler must be a "
                                           "function item")
                else:
                    yield from self._eval(raw.expr, env)
                    raise Trap("type", f"spawn_actor() unknown or duplicate "
                                       f"label {raw.label!r}")
                continue
            slot = next((s for s in ("capacity", "init", "handler")
                         if s not in filled), None)
            if slot is None:
                yield from self._eval(raw, env)
                raise Trap("arity", "spawn_actor takes capacity, init, and handler")
            filled.add(slot)
            if slot == "handler":
                handler_name = _handler_of(raw)
                if handler_name is None:
                    yield from self._eval(raw, env)
                    raise Trap("type", "spawn_actor handler must be a function item")
            else:
                vals[slot] = (yield from self._eval(raw, env))
        if "capacity" not in vals or "init" not in vals or handler_name is None:
            raise Trap("arity", "spawn_actor(capacity: N, init: S, handler) "
                                "needs all three arguments")
        if handler_name not in self.functions:
            raise Trap("unbound", f"unknown handler fn {handler_name!r}")
        if not env.scope_stack:
            raise Trap("actor-outside-scope",
                       "spawn_actor must be called inside scope{}")
        record = env.scope_stack[-1]
        if record.finished or record.sched_scope.finished:
            raise Trap("scope-exited", "spawn_actor into a finished scope")
        cap = vals["capacity"]
        if not _is_int(cap):
            raise Trap("type", f"actor capacity must be i64, got {_typename(cap)}")
        if cap < 1:
            raise Trap("capacity", f"actor capacity must be > 0, got {cap}")
        actor = ActorRefValue(cap, handler_name, _clone(vals["init"]),
                              env.ctx.scheduler)
        interp = self

        def _task(ctx, _a=actor):
            aenv = _Env(ctx=ctx)
            return (yield from interp._actor_loop(_a, aenv))

        sched_handle = record.sched_scope.spawn(
            _task, name=f"actor{len(record.actors)}")
        hv = HandleValue(sched_handle, record)
        actor.handle = hv
        record.handles.append(hv)
        record.actors.append(actor)
        return EnumValue("Result", "Ok", (actor,))

    # -- path calls (`Type::assoc(..)`) + builtin Duration --
    def _duration_ctor(self, name, labelled_args):
        self._reject_labels(labelled_args, f"Duration::{name}()")
        args = [v for _l, v in labelled_args]
        if len(args) != 1:
            raise Trap("arity", f"Duration::{name} takes 1 argument, got {len(args)}")
        v = args[0]
        if not _is_int(v):
            raise Trap("type", f"Duration::{name} argument must be i64, "
                               f"got {_typename(v)}")

        def _err_overflow():
            return EnumValue("Result", "Err",
                             (EnumValue("TimeError", "Overflow", ()),))

        if name == "millis_const":
            if v < 0:
                raise Trap("value", f"Duration::millis_const must be >= 0, got {v}")
            nanos = v * 1_000_000
            if nanos > I64_MAX:
                raise Trap("overflow", f"Duration::millis_const({v}) overflows")
            return DurationValue(nanos)
        if name == "from_millis":
            if v < 0 or v * 1_000_000 > I64_MAX:
                return _err_overflow()
            return EnumValue("Result", "Ok", (DurationValue(v * 1_000_000),))
        # from_nanos
        if v < 0:
            return _err_overflow()
        return EnumValue("Result", "Ok", (DurationValue(v),))

    def _eval_path_call(self, expr: A.Call, env: _Env):
        parts = expr.callee.parts
        if len(parts) == 2 and parts[0] == "Duration" \
                and parts[1] in ("millis_const", "from_millis", "from_nanos"):
            labelled = yield from self._eval_args(expr.args, env)
            return self._duration_ctor(parts[1], labelled)
        if len(parts) == 2 and parts[0] == "RetryBudget" and parts[1] == "new":
            # RetryBudget::new(max_attempts, window, Backoff::Fixed(d))
            # -> Result<RetryBudget, _>: invalid budgets are Err values
            # (the caller's `?` surfaces them), never traps/wraps.
            labelled = yield from self._eval_args(expr.args, env)
            self._reject_labels(labelled, "RetryBudget::new()")
            args = [v for _l, v in labelled]

            def _bad():
                return EnumValue("Result", "Err",
                                 (EnumValue(None, "InvalidBudget", ()),))

            if len(args) != 3 or not _is_int(args[0]) or args[0] < 1:
                return _bad()
            bview = _enum_view(args[2])
            if bview is None or bview[0] != "Fixed" or len(bview[1]) != 1:
                return _bad()
            try:
                window_ms = self._duration_millis(args[1],
                                                  "RetryBudget::new window")
                backoff_ms = self._duration_millis(bview[1][0],
                                                   "RetryBudget::new backoff")
            except Trap:
                return _bad()
            if window_ms < 0 or backoff_ms < 0:
                return _bad()
            return EnumValue("Result", "Ok", (RetryBudgetValue(
                args[0], window_ms, backoff_ms),))
        if len(parts) == 2:
            head, last = parts
            decl = self.methods.get((head, last))
            if decl is not None and not decl.has_receiver:
                labelled = yield from self._eval_args(expr.args, env)
                self._reject_labels(labelled, f"{head}::{last}()")
                args = [v for _l, v in labelled]
                if len(args) != len(decl.params):
                    raise Trap("arity", f"{head}::{last} takes "
                                        f"{len(decl.params)} argument(s), got {len(args)}")
                return (yield from self._call_method_gen(decl, None, args, env))
            if last[:1].isupper():
                # Qualified enum ctor `Backoff::Fixed(d)` (declared or
                # leniently inferred, like dotted ctors).
                labelled = yield from self._eval_args(expr.args, env)
                self._reject_labels(labelled, f"{head}::{last}()")
                args = [v for _l, v in labelled]
                named = [(e, v) for e, v in self.enum_variants.get(last, [])
                         if e.name == head]
                if named:
                    _e, first = named[0]
                    if first.struct_fields is not None or first.arity != len(args):
                        raise Trap("arity",
                                   f"{head}::{last} takes "
                                   f"{first.arity if first.struct_fields is None else 'struct field'} "
                                   f"argument(s), got {len(args)}")
                    return EnumValue(head, last,
                                     tuple(_clone(a) for a in args))
                if head in self.enums or head in self.structs or head in self.traits:
                    raise Trap("type", f"{head} has no variant .{last}")
                return EnumValue(head, last, tuple(_clone(a) for a in args))
        if len(parts) > 2 and parts[-1] in self.functions \
                and self._lookup(env.scopes, parts[-1]) is None:
            labelled = yield from self._eval_args(expr.args, env)
            self._reject_labels(labelled, f"{'::'.join(parts)}()")
            args = [v for _l, v in labelled]
            decl = self.functions[parts[-1]]
            if len(args) != len(decl.params):
                raise Trap("arity", f"{parts[-1]} takes {len(decl.params)} "
                                    f"argument(s), got {len(args)}")
            return (yield from self._call_function_gen(parts[-1], args, env))
        yield from self._eval_args(expr.args, env)  # side effects first
        raise Trap("type", f"path call {'::'.join(parts)}(...) is not "
                           "supported in this subset (builtin Duration "
                           "ctors, impl associated fns, and qualified enum "
                           "ctors only)")

    # -- callable elements (fn items, pipe closures, trailing blocks) --
    def _call_element_gen(self, element, arg_values: list, env: _Env):
        """Invoke a par/retry/every element: ("fn", name) | ("closure",
        ClosureValue) | ("block", BlockStmt). Fn/closure/block boundaries
        all convert `fail`/`?` to Err and `return` to the element result."""
        kind, payload = element
        if kind == "fn":
            return (yield from self._call_function_gen(payload, arg_values, env))
        if kind == "closure":
            return (yield from self._call_closure_gen(payload, arg_values, env))
        try:
            result = yield from self._exec_block(payload, env)
        except _Return as r:
            result = r.value
        except _Fail as f:
            return EnumValue("Result", "Err", (_clone(f.value),))
        return _clone(result)

    def _make_trailing_element(self, body, env: _Env):
        """TrailingCall body -> element: a pipe Closure node captures the
        current env; a plain BlockStmt runs param-free."""
        if isinstance(body, A.Closure):
            return ("closure", (yield from self._eval(body, env)))
        return ("block", body)

    @staticmethod
    def _decode_result(result, who: str):
        view = _enum_view(result)
        if view is not None and view[2] is None and len(view[1]) == 1:
            if view[0] == "Ok":
                return ("ok", view[1][0])
            if view[0] == "Err":
                return ("err", view[1][0])
        raise Trap("type", f"{who} must return Result, got "
                           f"{_typename(result)}")

    def _eval_trailing(self, expr: A.TrailingCall, env: _Env):
        """Trailing-block constructs: par_map/par_reduce trailing pipe
        closures (parallel.md), retry/every with block or pipe bodies
        (timers.md, simulated sequentially on the host fake clock).
        timeout(...) {} remains parse-only (traps `type`)."""
        if expr.name in ("par_map", "par_reduce"):
            return (yield from self._eval_par(expr.name, expr.args, env,
                                              trailing=expr.body))
        if expr.name == "retry":
            return (yield from self._eval_retry(expr, env))
        if expr.name == "every":
            return (yield from self._eval_every(expr, env))
        yield from self._eval_args(expr.args, env)  # args still evaluate L-to-R
        raise Trap("type", f"{expr.name}(...){{}} trailing-block construct "
                           "is unsupported in this subset (timers surface)")

    def _eval_retry(self, expr: A.TrailingCall, env: _Env):
        """retry(budget: b) { attempt -> Result }: attempts incl. the
        first, Fixed backoff advancing the host fake clock between tries,
        one total window; exhausted attempts return Err(.Failed(last))."""
        budget = None
        for raw in expr.args:
            if isinstance(raw, A.Labelled):
                if raw.label == "budget" and budget is None:
                    budget = yield from self._eval(raw.expr, env)
                else:
                    yield from self._eval(raw.expr, env)
                    raise Trap("type", f"retry() unknown or duplicate label "
                                       f"{raw.label!r}")
                continue
            if budget is not None:
                yield from self._eval(raw, env)
                raise Trap("arity", "retry takes one budget: argument")
            budget = yield from self._eval(raw, env)  # positional tolerated
        if budget is None:
            raise Trap("arity", "retry(budget: b) needs a budget: argument")
        if not isinstance(budget, RetryBudgetValue):
            raise Trap("type", f"retry budget must be a RetryBudget, got "
                               f"{_typename(budget)}")
        element = yield from self._make_trailing_element(expr.body, env)
        start_ms = self.clock_ms
        for attempt in range(1, budget.max_attempts + 1):
            call_args = [attempt] if element[0] == "closure" \
                and len(element[1].params) == 1 else []
            kind, val = self._decode_result(
                (yield from self._call_element_gen(element, call_args, env)),
                "retry attempt")
            if kind == "ok":
                return EnumValue("Result", "Ok", (_clone(val),))
            if attempt >= budget.max_attempts \
                    or self.clock_ms - start_ms + budget.backoff_ms \
                    > budget.window_ms:
                return EnumValue("Result", "Err",
                                 (EnumValue("RetryError", "Failed",
                                            (_clone(val),)),))
            self.clock_ms += budget.backoff_ms
        raise Trap("internal", "retry loop fell through")  # pragma: no cover

    def _eval_every(self, expr: A.TrailingCall, env: _Env):
        """every(start:, period:, policy:) { |tick| body -> Result }:
        absolute-schedule periodic simulation on the host fake clock
        (timers TC-P). Overruns follow the policy: .SkipMissed runs none
        of the missed ticks, .Coalesce runs one invocation carrying the
        latest missed tick, .CatchUp(n) bursts the earliest n missed
        ticks (the rest counted skipped), .Fail terminates with
        Err(.Overrun(first_missed, missed)). A body Err(Stop) disarms
        normally (Ok(())). missed_before counts ticks skipped/dropped
        before the invocation."""
        vals: dict = {}
        slots = ("start", "period", "policy")
        for raw in expr.args:
            if isinstance(raw, A.Labelled):
                if raw.label in slots and raw.label not in vals:
                    vals[raw.label] = (yield from self._eval(raw.expr, env))
                else:
                    yield from self._eval(raw.expr, env)
                    raise Trap("type", f"every() unknown or duplicate label "
                                       f"{raw.label!r}")
                continue
            slot = next((s for s in slots if s not in vals), None)
            if slot is None:
                yield from self._eval(raw, env)
                raise Trap("arity", "every takes start:, period:, policy:")
            vals[slot] = (yield from self._eval(raw, env))
        for req in slots:
            if req not in vals:
                raise Trap("arity", f"every(...) needs a {req}: argument")
        start_ms = self._duration_millis(vals["start"], "every start:")
        period_ms = self._duration_millis(vals["period"], "every period:")
        pview = _enum_view(vals["policy"])
        if pview is None:
            raise Trap("type", f"every policy must be an overrun policy, "
                               f"got {_typename(vals['policy'])}")
        policy, pargs = pview[0], pview[1]
        if period_ms <= 0:
            return EnumValue("Result", "Err",
                             (EnumValue(None, "InvalidPeriod", ()),))
        element = yield from self._make_trailing_element(expr.body, env)
        skipped = 0
        queue: list = []
        pending_dropped = 0
        next_k = 0
        accounted_up_to = -1  # highest tick index already run-or-dropped:
        # a dropped CatchUp tick must not be re-detected as missed after
        # the burst drains (its schedule is still in the past).
        while True:
            self._step()
            k = queue.pop(0) if queue else next_k
            sched = start_ms + k * period_ms
            if self.clock_ms < sched:
                self.clock_ms = sched
            tick = StructValue("Tick", {
                "index": k,
                "scheduled": DurationValue(sched * 1_000_000),
                "missed_before": skipped})
            result = (yield from self._call_element_gen(element, [tick], env))
            view = _enum_view(result)
            if view is not None and view[0] == "Err" and view[2] is None \
                    and len(view[1]) == 1:
                payload = view[1][0]
                pv = _enum_view(payload)
                if pv is not None and pv[0] == "Stop":
                    return EnumValue("Result", "Ok", (None,))
                return EnumValue("Result", "Err", (_clone(payload),))
            if view is None or view[0] != "Ok" or view[2] is not None \
                    or len(view[1]) != 1:
                raise Trap("type", f"every body must return Result, got "
                                   f"{_typename(result)}")
            if queue:
                continue  # CatchUp burst: run queued ticks back-to-back
            if pending_dropped:
                skipped += pending_dropped
                pending_dropped = 0
            end_ms = self.clock_ms
            missed = []
            j = max(k + 1, accounted_up_to + 1)
            while start_ms + j * period_ms < end_ms:
                missed.append(j)
                j += 1
            if not missed:
                next_k = max(k + 1, accounted_up_to + 1)
                continue
            accounted_up_to = missed[-1]
            if policy == "SkipMissed":
                skipped += len(missed)
                next_k = missed[-1] + 1
            elif policy == "Coalesce":
                skipped += len(missed) - 1
                next_k = missed[-1]
            elif policy == "CatchUp":
                if len(pargs) != 1 or not _is_int(pargs[0]) or pargs[0] < 0:
                    raise Trap("type", ".CatchUp(n) needs a non-negative "
                                       "integer burst size")
                queue = missed[:pargs[0]]
                pending_dropped = max(0, len(missed) - pargs[0])
                next_k = missed[-1] + 1
            elif policy == "Fail":
                return EnumValue("Result", "Err",
                                 (EnumValue(None, "Overrun",
                                            (missed[0], len(missed))),))
            else:
                raise Trap("type", f"unknown every policy .{policy}")

    # -- par_map / par_reduce (sequential, canonical results) --
    def _eval_par(self, name, raw_args, env: _Env, trailing=None):
        vals: dict = {}
        element = None
        for raw in raw_args:
            if isinstance(raw, A.Labelled):
                allowed = ("on", "budget") + (("init",) if name == "par_reduce" else ())
                if raw.label in allowed and raw.label not in vals:
                    vals[raw.label] = (yield from self._eval(raw.expr, env))
                else:
                    yield from self._eval(raw.expr, env)
                    raise Trap("type", f"{name}() unknown or duplicate label "
                                       f"{raw.label!r}")
                continue
            if element is not None:
                yield from self._eval(raw, env)
                raise Trap("arity", f"{name} takes one element/combine fn")
            if isinstance(raw, A.Closure):
                element = ("closure", (yield from self._eval(raw, env)))
            elif isinstance(raw, A.Var) \
                    and isinstance(self._lookup(env.scopes, raw.name),
                                   _Binding) \
                    and isinstance(self._lookup(env.scopes, raw.name).value,
                                   ClosureValue):
                element = ("closure",
                           self._lookup(env.scopes, raw.name).value)
            elif isinstance(raw, A.Var):
                element = ("fn", raw.name)
            else:
                yield from self._eval(raw, env)
                raise Trap("type", f"{name}() element fn must be a function "
                                   "item or pipe closure")
        if trailing is not None:
            if element is not None:
                raise Trap("arity", f"{name} takes one element/combine fn")
            element = (yield from self._make_trailing_element(trailing, env))
        if "on" not in vals:
            raise Trap("arity", f"{name}(on: xs, ...) needs an on: argument")
        if name == "par_reduce" and "init" not in vals:
            raise Trap("arity", "par_reduce(on: xs, init: z, ...) needs init:")
        if element is None:
            raise Trap("arity", f"{name} needs an element/combine fn item")
        if "budget" in vals:
            b = vals["budget"]
            if not _is_int(b) or b < 1:
                raise Trap("value", f"{name} budget must be >= 1, got {b!r}")
        who = element[1] if element[0] == "fn" else "closure"
        if element[0] == "fn" and element[1] not in self.functions:
            raise Trap("unbound", f"unknown fn {element[1]!r}")
        items = _seq_items(vals["on"])
        if items is None:
            raise Trap("type", f"{name} on: needs a sequence, "
                               f"got {_typename(vals['on'])}")
        items = list(items)

        def _decode(result):
            return self._decode_result(result, str(who))

        if name == "par_map":
            out = []
            for item in items:
                kind, val = _decode(
                    (yield from self._call_element_gen(element, [item], env)))
                if kind == "err":
                    return EnumValue("Result", "Err", (_clone(val),))
                out.append(_clone(val))
            return EnumValue("Result", "Ok", (ArrayValue(out),))
        leaves = [vals["init"]] + items

        def _tree(lo, hi):
            if hi - lo == 1:
                return ("ok", leaves[lo])
                yield  # pragma: no cover - generator marker
            mid = lo + (hi - lo) // 2
            lk, lv = (yield from _tree(lo, mid))
            if lk == "err":
                return ("err", lv)
            rk, rv = (yield from _tree(mid, hi))
            if rk == "err":
                return ("err", rv)
            return _decode((yield from self._call_element_gen(
                element, [lv, rv], env)))

        kind, val = (yield from _tree(0, len(leaves)))
        if kind == "err":
            return EnumValue("Result", "Err", (_clone(val),))
        return EnumValue("Result", "Ok", (_clone(val),))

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

    @staticmethod
    def _chars_of(v) -> ArrayValue:
        """chars(s): the scalars of a Str/String as 1-codepoint strs, in
        order, no normalization (TX-LEN). Lone surrogates (reachable only
        via a \\u{...} escape) trap "invalid-utf8", like len()."""
        if type(v) is not str:
            raise Trap("type", f"chars needs Str/String, got {_typename(v)}")
        try:
            v.encode("utf-8")
        except UnicodeEncodeError:
            raise Trap("invalid-utf8",
                       "Str contains lone surrogates; not valid UTF-8 scalars") from None
        return ArrayValue(list(v))

    @staticmethod
    def _len_of(v) -> int:
        """len(): Str counts UTF-8 bytes (TX-LEN); sequences count elements
        (Tensor: numel). Anything else is a type trap."""
        if type(v) is str:
            try:
                return len(v.encode("utf-8"))
            except UnicodeEncodeError:
                raise Trap("invalid-utf8", "Str holds lone surrogates") from None
        if isinstance(v, BytesValue):
            return len(v.data)
        if isinstance(v, (ArrayValue, TensorValue, TupleValue, VecValue)):
            return len(v)
        m = _collections_module()
        if m is not None and isinstance(v, m.Vec):
            return len(v)
        raise Trap("type", f"len needs Str/Array/Tensor/Vec, got {_typename(v)}")

    def _make_vec(self, labelled_args) -> VecValue:
        """Vec<T>(capacity: N) / Vec() / Vec(iterable). A single positional
        int is a capacity hint (host choice); capacity never affects len."""
        caps, values = [], []
        for label, v in labelled_args:
            if label is not None and label != "capacity":
                raise Trap("type", f"Vec() unknown label {label!r} (only capacity:)")
            (caps if label is not None else values).append(v)
        if len(caps) > 1:
            raise Trap("arity", "Vec takes one capacity, got it twice")
        if caps:
            if values:
                raise Trap("arity", "Vec takes either capacity: N or an iterable, not both")
            cap = caps[0]
            if not _is_int(cap):
                raise Trap("type", f"Vec capacity must be i64, got {_typename(cap)}")
            if cap < 0:
                raise Trap("capacity", f"Vec capacity must be >= 0, got {cap}")
            return VecValue([], capacity=cap)
        if not values:
            return VecValue()
        if len(values) > 1:
            raise Trap("arity", f"Vec takes one iterable argument, got {len(values)}")
        v = values[0]
        if _is_int(v):
            if v < 0:
                raise Trap("capacity", f"Vec capacity must be >= 0, got {v}")
            return VecValue([], capacity=v)
        items = _seq_items(v)
        if items is None:
            raise Trap("type", f"Vec source must be a sequence, got {_typename(v)}")
        return VecValue([_clone(x) for x in items])

    @staticmethod
    def _collect_ints(cap):
        if type(cap) is int:
            return [cap]
        if isinstance(cap, tuple) and len(cap) == 2:
            head, rest = cap
            if head == "&":
                return Interpreter._collect_ints(rest)
            if isinstance(rest, list):
                out = []
                for a in rest:
                    out += Interpreter._collect_ints(a)
                return out
        return []

    def _reshape_target(self, name, type_args):
        """Closed target -> (expected numel, shape tuple). Binder targets
        (Array[i64, N]) trap: the oracle has no comptime binders."""
        if not type_args:
            raise Trap("type", f"{name} needs a [Target] type argument")
        target = type_args[0]
        while isinstance(target, tuple) and target and target[0] == "&":
            target = target[1]
        def bad(why):
            return Trap("type", f"{name} target: {why}")
        if isinstance(target, tuple) and len(target) == 2 and isinstance(target[1], list):
            head, targs = target
            if head == "Array" or head == "Bytes":
                ints = [a for a in targs if type(a) is int]
                if len(ints) != 1:
                    raise bad(f"{head}[T, N] needs one closed Nat length")
                if ints[0] < 0:
                    raise Trap("value", f"{name} target length must be >= 0, got {ints[0]}")
                return ints[0], (ints[0],)
            if head == "Tensor":
                if len(targs) < 2:
                    raise bad("Tensor[T, S] needs a shape argument")
                shape_cap = targs[-1]
                if type(shape_cap) is int:
                    dims = (shape_cap,)
                elif isinstance(shape_cap, tuple) and shape_cap and shape_cap[0] == "tuple" \
                        and all(type(x) is int for x in shape_cap[1]):
                    dims = tuple(shape_cap[1])
                else:
                    raise bad("Tensor shape must be closed Nat(s), e.g. (2, 3)")
                if any(d < 0 for d in dims):
                    raise Trap("value", f"{name} target dims must be >= 0, got {dims}")
                numel = 1
                for d in dims:
                    numel *= d
                return numel, dims
        ints = self._collect_ints(target)
        if len(ints) == 1 and ints[0] >= 0:
            return ints[0], (ints[0],)
        raise bad("cannot determine a closed length from the target type")

    def _reshape(self, name, type_args, v):
        expected, shape = self._reshape_target(name, type_args)
        items = _seq_items(v)
        if items is None:
            raise Trap("type", f"{name} source must be a sequence, got {_typename(v)}")
        items = [_clone(x) for x in items]
        if len(items) != expected:
            if name == "reshape_checked":
                return EnumValue("Result", "Err",
                                 (EnumValue(None, "LengthMismatch",
                                            (expected, len(items))),))
            raise Trap("length-mismatch",
                       f"reshape to length {expected} from {len(items)} element(s)")
        made = ArrayValue(items) if len(shape) == 1 else TensorValue(shape, items)
        return EnumValue("Result", "Ok", (made,)) if name == "reshape_checked" else made

    def _eval_place(self, expr, env: _Env):
        """Evaluate a receiver expression once, L-to-R like _eval, returning
        (value, setter-or-None). The setter writes a new value back through
        the live place (binding / struct field / element) for the string
        mutators; None means the receiver is a temporary. Place reads
        return live containers, mirroring _eval's Field/Index reads."""
        if isinstance(expr, A.Var):
            bind = self._lookup(env.scopes, expr.name)
            if bind is None:
                return ((yield from self._eval(expr, env)), None)
            def _set_var(v, _bind=bind, _name=expr.name):
                if not _bind.mutable:
                    raise Trap("immutable", f"cannot mutate immutable {_name!r}")
                _bind.value = v
            return bind.value, _set_var
        if isinstance(expr, A.Field):
            parent, _pset = yield from self._eval_place(expr.obj, env)
            return (self._get_field(parent, expr.name),
                    lambda v: self._set_field(parent, expr.name, v))
        if isinstance(expr, A.Index):
            parent, _pset = yield from self._eval_place(expr.obj, env)
            indices = []
            for ix in expr.indices:
                indices.append((yield from self._eval(ix, env)))
            indices = [self._require_index(i) for i in indices]
            return (self._get_index(parent, indices),
                    lambda v: self._set_index(parent, indices, v))
        return ((yield from self._eval(expr, env)), None)

    def _eval_method(self, expr: A.MethodCall, env: _Env):
        if isinstance(expr.obj, A.Var) \
                and self._lookup(env.scopes, expr.obj.name) is None \
                and expr.obj.name[:1].isupper() and expr.name[:1].isupper() \
                and expr.obj.name not in self.functions:
            # Qualified enum ctor call `Type.Variant(args)`.
            labelled_args = yield from self._eval_args(expr.args, env)
            self._reject_labels(labelled_args, f"{expr.obj.name}::{expr.name}()")
            return self._make_ctor_value(expr.name,
                                         [v for _l, v in labelled_args])
        obj, _setter = yield from self._eval_place(expr.obj, env)  # receiver...
        labelled_args = yield from self._eval_args(expr.args, env)  # ...then args L-to-R
        self._reject_labels(labelled_args, f".{expr.name}()")
        args = [v for _l, v in labelled_args]
        # Erased / dyn surface (DY-ERASED + DY-DYN): type_id() and the
        # casts are Erased's whole surface; dyn exposes exactly its one
        # trait's methods, dispatched to the concrete impl.
        if isinstance(obj, ErasedValue):
            if expr.name == "type_id":
                if args: raise Trap("arity", f"type_id takes 0 arguments, got {len(args)}")
                return TypeIdValue(self._value_type_key(obj.inner))
            if expr.name == "erased":
                self._cast_error("already erased: .erased() on an Erased "
                                 "value (no re-erasure)")
            raise Trap("type", f"Erased has no method {expr.name!r} "
                               "(permitted surface: type_id() and the "
                               "is/as?/as! casts)")
        if isinstance(obj, DynValue):
            if expr.name == "type_id":
                if args: raise Trap("arity", f"type_id takes 0 arguments, got {len(args)}")
                return TypeIdValue(self._value_type_key(obj.inner))
            if expr.name == "erased":
                if args: raise Trap("arity", f"erased takes 0 arguments, got {len(args)}")
                return ErasedValue(_clone(obj))
            tdecl = self.traits.get(obj.trait)
            if tdecl is not None \
                    and expr.name not in {m.name for m in tdecl.methods}:
                raise Trap("type", f"dyn {obj.trait} exposes only "
                                   f"{obj.trait}'s methods, not "
                                   f"{expr.name!r} (downcast first)")
            obj, _setter = obj.inner, None
        if expr.name == "erased":
            # DY-ERASED creation: the only spelling. `(&x).erased()` is
            # the borrowed form; anything else is owned (contents cloned).
            if args: raise Trap("arity", f"erased takes 0 arguments, got {len(args)}")
            borrowed = isinstance(expr.obj, A.Borrow)
            return ErasedValue(obj if borrowed else _clone(obj), borrowed)
        if expr.name == "type_id":
            # Lenient concrete form (spec surface is erased/dyn): the
            # nominal TypeId of the receiver's concrete type.
            if args: raise Trap("arity", f"type_id takes 0 arguments, got {len(args)}")
            return TypeIdValue(self._value_type_key(
                obj.inner if isinstance(obj, DynValue) else obj))
        if isinstance(obj, CellValue):
            if expr.name == "get":
                if args: raise Trap("arity", f"get takes 0 arguments, got {len(args)}")
                return _clone(obj.value)
            if expr.name == "set":
                if len(args) != 1:
                    raise Trap("arity", f"set takes 1 argument, got {len(args)}")
                obj.value = _clone(args[0])
                return None
        if expr.name == "push_str" or (expr.name == "push" and type(obj) is str):
            # String mutators (TX-OWN): receiver is a Python str, so the
            # grown value writes back through the receiver place. A Vec
            # `push` falls through to the container handling below.
            if type(obj) is not str:
                raise Trap("type", f"push_str needs a String receiver, got {_typename(obj)}")
            if len(args) != 1:
                raise Trap("arity", f"{expr.name} takes 1 argument, got {len(args)}")
            if expr.name == "push_str":
                if type(args[0]) is not str:
                    raise Trap("type", f"push_str needs a Str/String argument, "
                                       f"got {_typename(args[0])}")
                addition = args[0]
            else:
                if type(args[0]) is not str or len(args[0]) != 1:
                    raise Trap("type", "String.push needs a single char scalar")
                addition = args[0]
            self._require_mutable_place(expr.obj, env)
            if _setter is None:
                raise Trap("immutable", f"{expr.name} needs a mutable String place")
            grown = obj + addition
            try:
                grown.encode("utf-8")
            except UnicodeEncodeError:
                raise Trap("invalid-utf8",
                           "String contains lone surrogates; not valid UTF-8") from None
            _setter(grown)
            return None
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
        if isinstance(obj, DurationValue) \
                and expr.name in ("as_millis", "as_nanos", "as_secs", "is_zero"):
            if args: raise Trap("arity", f"{expr.name} takes 0 arguments, got {len(args)}")
            if expr.name == "as_millis": return obj.nanos // 1_000_000
            if expr.name == "as_nanos": return obj.nanos
            if expr.name == "as_secs": return obj.nanos // 1_000_000_000
            return obj.nanos == 0
        if isinstance(obj, BytesValue):
            if expr.name == "push":
                if len(args) != 1: raise Trap("arity", f"Bytes.push takes 1 argument, got {len(args)}")
                if not _is_int(args[0]) or not 0 <= args[0] <= 255:
                    raise Trap("value", f"Bytes.push needs a u8 (0..255), got {args[0]!r}")
                self._require_mutable_place(expr.obj, env)
                if _setter is None:
                    raise Trap("immutable", "Bytes.push needs a mutable Bytes place")
                obj.data.append(args[0])
                return None
            if expr.name == "to_owned":
                if args: raise Trap("arity", f"to_owned takes 0 arguments, got {len(args)}")
                return BytesValue(bytearray(obj.data))
        if isinstance(obj, ActorRefValue):
            if expr.name == "post":
                if len(args) != 1: raise Trap("arity", f"post takes 1 argument, got {len(args)}")
                return self._actor_post(obj, args[0])
            if expr.name == "send":
                if len(args) != 1: raise Trap("arity", f"send takes 1 argument, got {len(args)}")
                return (yield from self._actor_send_gen(obj, args[0], env))
            if expr.name == "ask":
                if len(args) != 1: raise Trap("arity", f"ask takes 1 argument, got {len(args)}")
                return (yield from self._actor_ask_gen(obj, args[0], env))
            if expr.name == "stop":
                if args: raise Trap("arity", f"stop takes 0 arguments, got {len(args)}")
                self._actor_stop_op(obj)
                return None
        if isinstance(obj, VecValue):
            if expr.name == "push":
                if len(args) != 1: raise Trap("arity", f"push takes 1 argument, got {len(args)}")
                obj.items.append(_clone(args[0]))
                return None
            if expr.name == "pop":
                if args: raise Trap("arity", f"pop takes 0 arguments, got {len(args)}")
                if not obj.items:
                    return EnumValue("Option", "None", ())
                return EnumValue("Option", "Some", (_clone(obj.items.pop()),))
            if expr.name == "get":
                if len(args) != 1: raise Trap("arity", f"get takes 1 argument, got {len(args)}")
                i = self._require_index(args[0], "Vec.get index")
                if not 0 <= i < len(obj.items):
                    return EnumValue("Option", "None", ())
                return EnumValue("Option", "Some", (_clone(obj.items[i]),))
            if expr.name == "clear":
                if args: raise Trap("arity", f"clear takes 0 arguments, got {len(args)}")
                obj.items.clear()
                return None
        host = _collections_module()
        if host is not None and isinstance(obj, host.Vec):
            if expr.name == "push":
                if len(args) != 1: raise Trap("arity", f"push takes 1 argument, got {len(args)}")
                obj.push(args[0]); return None
            if expr.name == "pop":
                if args: raise Trap("arity", f"pop takes 0 arguments, got {len(args)}")
                view = _enum_view(obj.pop())
                return EnumValue("Option", view[0], tuple(_clone(x) for x in view[1]))
            if expr.name == "get":
                if len(args) != 1: raise Trap("arity", f"get takes 1 argument, got {len(args)}")
                view = _enum_view(obj.get(args[0]))
                return EnumValue("Option", view[0], tuple(_clone(x) for x in view[1]))
        if type(obj) is str and expr.name == "to_owned":
            if args: raise Trap("arity", f"to_owned takes 0 arguments, got {len(args)}")
            return obj  # Str -> String copy; values are plain strs here
        if type(obj) is str and expr.name == "chars":
            if args: raise Trap("arity", f"chars takes 0 arguments, got {len(args)}")
            return self._chars_of(obj)
        # User trait/inherent impl methods, dispatched by the receiver's
        # nominal type (generic-free: type args/bounds were dropped at
        # parse time). Type-specific builtins above win on name ties.
        tname = self._method_type_name(obj)
        decl = self.methods.get((tname, expr.name)) if tname else None
        if decl is not None:
            muts = decl.param_mutable
            if len(muts) != len(decl.params):
                muts = [False] * len(decl.params)
            expected = len(decl.params) - (1 if decl.has_receiver else 0)
            if len(args) != expected:
                raise Trap("arity", f"{tname}.{expr.name} takes {expected} "
                                    f"argument(s), got {len(args)}")
            recv_mut = bool(decl.has_receiver and muts[0])
            if recv_mut:
                self._require_mutable_place(expr.obj, env)
            return (yield from self._call_method_gen(
                decl, obj, args, env, setter=_setter if recv_mut else None))
        if expr.name == "len":
            if args: raise Trap("arity", f"len takes 0 arguments, got {len(args)}")
            return self._len_of(obj)
        if expr.name == "is_empty" and _seq_items(obj) is not None:
            if args: raise Trap("arity", f"is_empty takes 0 arguments, got {len(args)}")
            return len(_seq_items(obj)) == 0
        raise Trap("type", f"{_typename(obj)} has no method {expr.name!r} in this subset "
                           "(Handle.join / Chan.send|recv / Vec.push|pop|get / "
                           "String.push_str|push|to_owned / user impl methods / "
                           ".len() / .chars() only)")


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

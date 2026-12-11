#!/usr/bin/env python3
"""Nova REPL skeleton: persistent session, checkpoints, fs grants.

A single-file, stdlib-only REPL *skeleton* built on the Nova oracle
interpreter (``src/oracle``) when it is importable.  Evaluation uses the
oracle's subset and semantics (checked i64, traps exit-kind 101,
``print`` effects, left-to-right evaluation); this module adds the
session layer the oracle lacks:

Session persistence
    One directory per session, mode ``0700``; every file the REPL
    writes inside it (``state.json``) is mode ``0600``.  Both are
    enforced with explicit ``chmod``/``os.open`` modes, including when
    reopening a directory/file that already exists with looser modes.
    State is written atomically (temp file in the same directory +
    fsync + ``os.replace`` + directory fsync), so a crash cannot leave
    a half-written ``state.json``.  Persisted: bindings (value +
    mutability), function sources, grants, and the checkpoint stack.
    Effects/output are *not* persisted -- they already happened.

    Bindings whose value is not JSON-persistable (e.g. an oracle
    ``ChanValue`` or ``HandleValue`` bound at the top level -- live
    scheduler objects with no JSON form) are *transient*: usable for
    the rest of the process, excluded from the persisted ``bindings``
    on save (recorded by name/type under ``transient_bindings``), and
    unavailable after a reload.  Saving never fails because of them;
    reloading reports them (``transient_bindings`` /
    ``unavailable_bindings`` / ``load_warnings``, a ``UserWarning``,
    and the ``:load`` output line) while every persistable binding is
    restored intact.  The marker is re-saved until the name is bound
    again to a persistable value.

    Default location: ``$NOVA_REPL_DIR/<name>``, else
    ``$XDG_STATE_HOME/nova-repl/<name>``, else
    ``~/.local/state/nova-repl/<name>`` (default name ``main``).
    Pass a directory explicitly (tests should) or ``ephemeral=True``
    for a throwaway temp dir.  A symlinked session dir or state file
    is rejected rather than followed.

Checkpoint / rollback / commit
    ``checkpoint(label=None)`` snapshots *bindings only* (variable
    values + mutability, and REPL-defined functions, which are
    bindings of a kind) by deep copy.  ``rollback(label=None)``
    restores that snapshot (latest checkpoint if no label; the named
    checkpoint itself is kept, later checkpoints are discarded, so
    rolling back twice is safe).  ``commit(label=None)`` accepts the
    current bindings as the new baseline: the named (or latest)
    checkpoint and any after it are discarded and state is persisted,
    so committed bindings survive a reload and can no longer be
    rolled back past.

    Rollback undoes bindings ONLY.  Effects are not undone, by design
    and unavoidably: printed output already emitted stays emitted,
    files written through a grant stay written, and future effects
    (actors, network) cannot be unsent either.  Grants are likewise
    *not* part of a checkpoint: revoking a grant, rolling back, still
    leaves the grant revoked ("revoke survives rollback") -- and,
    symmetrically, a grant made after a checkpoint is not undone by
    rolling back to it.  Use ``checkpoint`` to snapshot data, not to
    time-travel the world.

Grants (deny by default)
    Filesystem access is governed by an allow-list of path prefixes
    with per-prefix read/write ops.  With no grants, every fs access
    is denied -- checked *before* the path is touched, so a denied
    write creates no file.  A prefix matches a candidate iff the
    canonical (``resolve``d, so ``..`` and existing symlinks are
    folded) candidate equals the prefix or is beneath it:
    granting ``/data`` allows ``/data/f.txt`` but not ``/data2/f.txt``
    and not ``/data/../etc/passwd``.  Relative grant/candidate paths
    are resolved against the cwd *at the time of the call* and stored
    absolute.  Grants are persisted immediately on grant/revoke.

    This is a skeleton guard inside this process, not an OS sandbox:
    it does not stop other code in the process, and a checked path can
    still be swapped by a concurrent writer between check and open
    (TOCTOU).  Real confinement needs ``openat2(RESOLVE_BENEATH)`` or
    equivalent in the runtime; see Non-goals.

REPL language (skeleton subset)
    Lines are Nova-oracle statements in a persistent scope:
    ``let (mut)? name = expr;``, ``name = expr;``, expression
    statements, ``if``/``while``.  ``fn name(..) { .. }`` defines a
    function usable by later lines (functions see REPL globals;
    re-``let``/re-``fn`` replaces, REPL-style).  Builtins:
    ``print(x)`` (effect, recorded in ``session.world``) plus
    ``read_file(path)`` / ``write_file(path, text)`` gated by grants
    (aliases ``read_text``/``write_text``).  Lines starting with ``:``
    are meta-commands: ``:checkpoint [label]``, ``:rollback [label]``,
    ``:commit [label]``, ``:grant PATH [r|w|rw]``,
    ``:revoke PATH [r|w|rw]``, ``:grants``, ``:bindings``,
    ``:functions``, ``:save``, ``:load``, ``:help``, ``:quit``.
    A trap mid-line keeps bindings/effects produced before it
    (matching the oracle keeping output printed before a trap) and
    propagates to the caller; the interactive loop reports it and
    continues.

Usage:
    python3 tools/repl.py [--session-dir DIR] [--grant PREFIX]...
    python3 -m unittest discover -s tests   # tests/test_repl.py

Non-goals / TODO: multi-line editing beyond brace continuation, a
real Nova parser front-end (the oracle subset is reused as-is), OS
sandboxing, concurrent sessions on one directory (single writer --
no locking), integrity/authenticity of ``state.json`` (a same-user
attacker who can write the 0600 file owns the session; this is a
local single-user skeleton), history files, completion.

Exit status (CLI): 0 on clean EOF / ``:quit``; argparse errors exit 2.
Programmatic traps surface as oracle ``Trap`` (kind e.g. ``overflow``),
parse errors as oracle ``ParseError``, denied fs access as
``GrantDenied`` (a ``PermissionError``), bad/no checkpoint as
``CheckpointError`` (a ``LookupError``).
"""
from __future__ import annotations

import argparse
import copy
import json
import os
import re
import shlex
import stat
import sys
import tempfile
import warnings
from dataclasses import dataclass, field
from pathlib import Path

__all__ = [
    "FORMAT", "VERSION", "HELP_TEXT",
    "GrantDenied", "CheckpointError", "NoCheckpoint",
    "GrantSet", "Grants", "Checkpoint", "EvalResult", "Binding",
    "Session", "ReplSession", "NovaRepl", "REPL",
    "create_session", "run_interactive", "run_repl", "main",
]

FORMAT = "nova-repl-session/1"
VERSION = 1

_DIR_MODE = 0o700
_FILE_MODE = 0o600
_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")

HELP_TEXT = """\
Nova REPL skeleton -- meta-commands (Nova statements otherwise, persistent scope):
  :checkpoint [label]   snapshot bindings (not effects, not grants)
  :rollback [label]     restore bindings to a checkpoint (latest if unnamed)
  :commit [label]       accept current bindings; discard checkpoint(s)
  :grant PATH [r|w|rw]  allow fs access under PATH (default rw; deny-by-default)
  :revoke PATH [r|w|rw] remove fs access under PATH (survives rollback)
  :grants               list grants        :bindings  list bindings
  :functions            list functions     :save / :load  persist / reload state
  :help                 this text          :quit / :exit  leave (state is saved)
Builtins: print(x); read_file(path); write_file(path, text) -- grant-gated.
"""


# --------------------------------------------------------------------- errors

class GrantDenied(PermissionError):
    """Filesystem access not covered by any grant (deny by default)."""

    def __init__(self, path, op: str = "read", prefix=None):
        self.path = Path(path)
        self.op = op
        self.prefix = Path(prefix) if prefix is not None else None
        msg = f"fs {op} denied for {self.path} (no matching grant)"
        if prefix is not None:
            msg += f"; closest grant prefix: {prefix}"
        super().__init__(msg)


class CheckpointError(LookupError):
    """Rollback/commit named a checkpoint that does not exist."""

NoCheckpoint = CheckpointError  # alias


# --------------------------------------------------------------------- values

@dataclass
class Binding:
    """One named value plus its mutability (persisted form of a binding)."""
    value: object = None
    mutable: bool = False


def _validate_json_value(value, what: str = "value") -> None:
    """Only JSON-shaped scalars/containers persist; reject the rest early.

    ``bool`` is checked before ``int`` (bool is an int subclass).  Floats
    are rejected: the oracle subset has no float type, and silently
    rounding/persisting one would hide bugs.
    """
    if value is None or type(value) is bool or type(value) is str:
        return
    if type(value) is int:
        return
    if type(value) is list:
        for item in value:
            _validate_json_value(item, what)
        return
    if type(value) is dict:
        for k, v in value.items():
            if type(k) is not str:
                raise TypeError(f"{what}: dict keys must be str, got {type(k).__name__}")
            _validate_json_value(v, what)
        return
    raise TypeError(
        f"{what}: {type(value).__name__} is not persistable "
        "(allowed: None/bool/int/str/list/dict with str keys)")


# Oracle live-object values: no JSON form, and identity is their
# semantics (two names for one channel must share its buffer), so
# they are never deep-copied -- they are transient bindings.
_TRANSIENT_LEAF_TYPES = frozenset({"ChanValue", "HandleValue"})


def _is_json_persistable(value) -> bool:
    try:
        _validate_json_value(value)
    except (TypeError, RecursionError):
        return False
    return True


def _is_transient_leaf(value) -> bool:
    return type(value).__name__ in _TRANSIENT_LEAF_TYPES


def _offending_type_name(value, _seen=None) -> str:
    """Type name of the non-persistable part of ``value`` (for markers)."""
    if type(value) in (list, tuple):
        if _seen is None:
            _seen = set()
        if id(value) in _seen:
            return type(value).__name__
        _seen.add(id(value))
        for item in value:
            if not _is_json_persistable(item):
                return _offending_type_name(item, _seen)
        return type(value).__name__
    if type(value) is dict:
        if _seen is None:
            _seen = set()
        if id(value) in _seen:
            return "dict"
        _seen.add(id(value))
        for k, v in value.items():
            if type(k) is not str:
                return "dict"
            if not _is_json_persistable(v):
                return _offending_type_name(v, _seen)
        return "dict"
    return type(value).__name__


def _copy_value(value, _memo=None):
    """Copy a binding value for storage/snapshotting.

    JSON containers are copied recursively; transient live objects
    (ChanValue/HandleValue) keep their identity -- deep-copying a
    channel would fork its buffer/waiters, and a handle may not be
    copyable at all (its task generator).  Other objects are
    deep-copied when possible, falling back to the object itself.
    """
    if _memo is None:
        _memo = {}
    if type(value) is list:
        oid = id(value)
        if oid in _memo:
            return _memo[oid]
        out: list = []
        _memo[oid] = out
        out.extend(_copy_value(item, _memo) for item in value)
        return out
    if type(value) is tuple:
        oid = id(value)
        if oid in _memo:
            return _memo[oid]
        out_t = tuple(_copy_value(item, _memo) for item in value)
        _memo[oid] = out_t
        return out_t
    if type(value) is dict:
        oid = id(value)
        if oid in _memo:
            return _memo[oid]
        out_d: dict = {}
        _memo[oid] = out_d
        for k, v in value.items():
            out_d[k] = _copy_value(v, _memo)
        return out_d
    if _is_transient_leaf(value):
        return value
    if value is None or type(value) in (bool, int, str, float):
        return value
    try:
        return copy.deepcopy(value)
    except Exception:
        return value


def _normalize_transient_entries(data) -> list:
    """Tolerantly normalize persisted transient markers to entry dicts."""
    out = []
    if not isinstance(data, list):
        return out
    for entry in data:
        if isinstance(entry, str) and entry:
            out.append({"name": entry, "type": "non-JSON", "mutable": False})
        elif isinstance(entry, dict) and isinstance(entry.get("name"), str) and entry["name"]:
            out.append({
                "name": entry["name"],
                "type": entry.get("type") if isinstance(entry.get("type"), str) and entry.get("type") else "non-JSON",
                "mutable": bool(entry.get("mutable", False)),
            })
    return out


def _partition_bindings(bindings, mutable=None, extra_transient=()):
    """Split ``bindings`` into (persistable, transient markers).

    Persistable entries keep the ``{"value": ..., "mutable": ...}``
    shape; transient ones become ``{"name", "type", "mutable"}``
    markers.  ``extra_transient`` markers (e.g. unavailable after a
    reload) are preserved for names not currently bound.
    """
    mutable = mutable or {}
    persistent: dict = {}
    transient: list = []
    seen: set = set()
    for name in sorted(bindings):
        value = bindings[name]
        if _is_json_persistable(value):
            persistent[name] = {"value": _copy_value(value),
                                "mutable": bool(mutable.get(name, False))}
        else:
            transient.append({"name": name,
                              "type": _offending_type_name(value),
                              "mutable": bool(mutable.get(name, False))})
            seen.add(name)
    for entry in _normalize_transient_entries(list(extra_transient)):
        name = entry["name"]
        if name in bindings or name in seen:
            continue
        transient.append(entry)
        seen.add(name)
    transient.sort(key=lambda e: e["name"])
    return persistent, transient


def _transient_warning(entries, context: str = "reload") -> str:
    listing = ", ".join(f"{e['name']} ({e.get('type', 'non-JSON')})"
                        for e in sorted(entries, key=lambda x: x["name"]))
    return (f"warning: transient binding(s) unavailable after {context} "
            f"(not persisted): {listing}")


def _canonical(path) -> Path:
    """Absolute, symlink/`..`-folded form of ``path``. Empty string is an
    error (``Path("")`` would silently mean the cwd)."""
    if isinstance(path, str) and not path.strip():
        raise ValueError("empty path")
    return Path(path).expanduser().resolve()


def _display(value) -> str:
    """Nova Display for the oracle scalar types (str unquoted)."""
    if type(value) is bool:
        return "true" if value else "false"
    if type(value) is int:
        return str(value)
    if type(value) is str:
        return value
    if value is None:
        return ""
    return repr(value)


# --------------------------------------------------------------------- grants

_OP_ALIASES = {"r": "read", "read": "read", "w": "write", "write": "write",
               "rw": "rw", "read-write": "rw", "read_write": "rw"}


def _norm_ops(ops, *, read: bool, write: bool) -> set[str]:
    out: set[str] = set()
    if ops is not None:
        if isinstance(ops, str):
            ops = [ops]
        for o in ops:
            n = _OP_ALIASES.get(str(o).lower())
            if n is None:
                raise ValueError(f"unknown fs op {o!r} (want read/write/rw)")
            if n == "rw":
                out.update(("read", "write"))
            else:
                out.add(n)
    if read:
        out.add("read")
    if write:
        out.add("write")
    return out


@dataclass
class GrantSet:
    """Allow-list of fs prefixes, each with a subset of {read, write}.

    Deny by default: an empty GrantSet allows nothing.  ``grant`` unions
    ops onto a prefix; ``revoke`` with no ops removes the prefix entirely,
    with ops removes only those.
    """
    _grants: dict = field(default_factory=dict)  # Path -> set[str]

    def grant(self, prefix, *, read: bool = True, write: bool = True,
              ops=None) -> Path:
        canon = _canonical(prefix)
        wanted = _norm_ops(ops, read=read, write=write)
        if not wanted:
            raise ValueError("grant with no ops (want read and/or write)")
        self._grants.setdefault(canon, set()).update(wanted)
        return canon

    def revoke(self, prefix, *, read: bool = False, write: bool = False,
               ops=None) -> bool:
        """Remove ops (default: all) for ``prefix``. True if anything changed."""
        canon = _canonical(prefix)
        current = self._grants.get(canon)
        if not current:
            return False
        drop = _norm_ops(ops, read=read, write=write)
        if not drop:
            del self._grants[canon]
            return True
        before = set(current)
        current.difference_update(drop)
        if not current:
            del self._grants[canon]
        return current != before

    def allows(self, path, op: str = "read", *, write: bool = False) -> bool:
        if write:
            op = "write"
        op = _norm_ops(op, read=False, write=False)
        if len(op) != 1:
            raise ValueError(f"allows() takes exactly one op, got {op}")
        (op,) = tuple(op)
        cand = _canonical(path)
        return any(op in ops and (cand == p or cand.is_relative_to(p))
                   for p, ops in self._grants.items())

    # friendlier spellings
    is_allowed = allows
    check_allowed = allows

    def check(self, path, op: str = "read", *, write: bool = False) -> Path:
        """Return the canonical path, or raise ``GrantDenied``."""
        if write:
            op = "write"
        if not self.allows(path, op):
            cand = _canonical(path)
            nearest = None
            for p in self._grants:
                if cand == p or cand.is_relative_to(p.parent) or p.is_relative_to(cand.parent):
                    nearest = p
                    break
            raise GrantDenied(cand, op, nearest)
        return _canonical(path)

    require = check

    @property
    def prefixes(self) -> tuple:
        return tuple(sorted(self._grants))

    def ops_for(self, prefix) -> frozenset:
        return frozenset(self._grants.get(_canonical(prefix), ()))

    def __contains__(self, path) -> bool:
        cand = _canonical(path)
        return any(cand == p or cand.is_relative_to(p) for p in self._grants)

    def __iter__(self):
        return iter(self.prefixes)

    def __len__(self) -> int:
        return len(self._grants)

    def __bool__(self) -> bool:
        return bool(self._grants)

    def to_list(self) -> list:
        return [{"prefix": str(p), "ops": sorted(ops)}
                for p, ops in sorted(self._grants.items())]

    @classmethod
    def from_list(cls, data) -> "GrantSet":
        gs = cls()
        if data is None:
            return gs
        if not isinstance(data, list):
            raise ValueError("grants: expected a list")
        for entry in data:
            if not isinstance(entry, dict) or "prefix" not in entry:
                raise ValueError(f"grants: bad entry {entry!r}")
            ops = entry.get("ops", ["read", "write"])
            gs.grant(entry["prefix"], read=False, write=False, ops=list(ops))
        return gs

    def copy(self) -> "GrantSet":
        return GrantSet({p: set(o) for p, o in self._grants.items()})


Grants = GrantSet  # alias


# ------------------------------------------------------------------ checkpoints

@dataclass
class Checkpoint:
    """A bindings-only snapshot. Deliberately excludes grants/effects.

    Non-persistable bindings (e.g. channels) live in ``bindings`` only
    in-process; on disk they are recorded under ``transient_bindings``
    and are unavailable after a reload+rollback.
    """
    label: str
    bindings: dict = field(default_factory=dict)            # name -> plain value
    mutable: dict = field(default_factory=dict)             # name -> bool
    function_sources: dict = field(default_factory=dict)    # name -> source text
    transient_bindings: list = field(default_factory=list)  # persisted markers

    def to_dict(self) -> dict:
        persistent, transient = _partition_bindings(
            self.bindings, self.mutable, self.transient_bindings)
        return {
            "label": self.label,
            "bindings": persistent,
            "transient_bindings": transient,
            "function_sources": dict(self.function_sources),
        }

    @classmethod
    def from_dict(cls, data) -> "Checkpoint":
        if not isinstance(data, dict) or not isinstance(data.get("label"), str):
            raise ValueError(f"bad checkpoint entry: {data!r}")
        bindings, mutable = {}, {}
        for name, entry in (data.get("bindings") or {}).items():
            if isinstance(entry, dict) and "value" in entry:
                bindings[name] = entry["value"]
                mutable[name] = bool(entry.get("mutable", False))
            else:  # tolerate a bare-value encoding
                bindings[name] = entry
                mutable[name] = False
        sources = data.get("function_sources") or {}
        if not isinstance(sources, dict):
            raise ValueError(f"checkpoint {data['label']!r}: bad function_sources")
        return cls(label=data["label"], bindings=bindings, mutable=mutable,
                   function_sources=dict(sources),
                   transient_bindings=_normalize_transient_entries(
                       data.get("transient_bindings")))


@dataclass
class EvalResult:
    value: object = None
    output: list = field(default_factory=list)   # print() lines from this eval
    kind: str = "value"                          # value|meta|ok|empty|quit

    @property
    def lines(self) -> list:
        return self.output


# --------------------------------------------------------------------- oracle

_ORACLE = None        # SimpleNamespace(...) once loaded
_ORACLE_ERR = None    # exception if loading failed
_INTERP_CLS = None


class _FallbackWorld:
    """Stand-in for oracle.FakeWorld when the oracle cannot be imported."""
    def __init__(self, sink=None):
        self.lines: list = []
        self.events: list = []
        self._sink = sink

    def print(self, value) -> None:
        text = _display(value)
        self.lines.append(text)
        self.events.append(("print", text))
        if self._sink is not None:
            self._sink(text)

    @property
    def output(self) -> str:
        return "".join(ln + "\n" for ln in self.lines)


def _load_oracle():
    """Import src/oracle (repo layout: tools/repl.py -> ../src). Cached."""
    global _ORACLE, _ORACLE_ERR
    if _ORACLE is not None:
        return _ORACLE
    if _ORACLE_ERR is not None:
        raise RuntimeError(f"Nova oracle unavailable: {_ORACLE_ERR}") from _ORACLE_ERR
    try:
        from types import SimpleNamespace
        root = Path(__file__).resolve().parents[1]
        src = root / "src"
        if (src / "oracle").is_dir() and str(src) not in sys.path:
            sys.path.insert(0, str(src))
        from oracle import ast_nodes as _A
        from oracle.interpreter import (
            FakeWorld, Interpreter, Scheduler, Trap, _Binding, _Break,
            _Continue, _Env, _Return, _trap_from_sched_error)
        from oracle.lexer import ParseError
        from oracle.parser import parse
        _ORACLE = SimpleNamespace(
            A=_A, FakeWorld=FakeWorld, Interpreter=Interpreter,
            Scheduler=Scheduler, Trap=Trap, Env=_Env,
            trap_from_sched_error=_trap_from_sched_error,
            Binding=_Binding, Break=_Break, Continue=_Continue,
            Return=_Return, ParseError=ParseError, parse=parse)
        return _ORACLE
    except Exception as e:  # remember and re-raise as a clear RuntimeError
        _ORACLE_ERR = e
        raise RuntimeError(f"Nova oracle unavailable: {e}") from e


def _interp_class(oracle):
    """Interpreter subclass: REPL globals visible in fns + fs builtins."""
    global _INTERP_CLS
    if _INTERP_CLS is not None:
        return _INTERP_CLS
    A, Trap, Binding, Return = oracle.A, oracle.Trap, oracle.Binding, oracle.Return

    class _ReplInterpreter(oracle.Interpreter):
        # The oracle interpreter is generator-based (Model B): every
        # _exec_*/_eval* takes an _Env (per-task scopes/defer frames) and
        # must be driven with ``yield from`` by a scheduler task.  REPL
        # globals stay visible inside functions because a call appends
        # the parameter scope onto the caller's env scopes, whose bottom
        # scope is the REPL scope (see Session._execute).
        def _eval_call(self, expr, env):
            name = expr.callee.name if isinstance(expr.callee, A.Var) else None
            fs_names = ("read_file", "write_file", "read_text", "write_text")
            if (name in fs_names and name not in self.functions
                    and self._lookup(env.scopes, name) is None):
                labelled = yield from self._eval_args(expr.args, env)
                self._reject_labels(labelled, f"call to {name}()")
                args = [v for _label, v in labelled]
                return self._repl_session._fs_builtin(name, args)
            return (yield from super()._eval_call(expr, env))

    _INTERP_CLS = _ReplInterpreter
    return _INTERP_CLS


# ------------------------------------------------------------------ persistence

def _default_session_dir(name: str) -> Path:
    if not name or "/" in name or "\\" in name or name in (".", ".."):
        raise ValueError(f"bad session name {name!r}")
    env = os.environ.get("NOVA_REPL_DIR")
    if env:
        base = Path(env).expanduser()
    elif os.environ.get("XDG_STATE_HOME"):
        base = Path(os.environ["XDG_STATE_HOME"]).expanduser() / "nova-repl"
    else:
        base = Path.home() / ".local" / "state" / "nova-repl"
    return base / name


def _ensure_session_dir(path: Path) -> Path:
    """Create ``path`` if needed and force mode 0700. Symlink leaf -> error."""
    path = Path(path)
    if path.is_symlink():
        raise ValueError(f"session dir {path} is a symlink; refusing to follow it")
    if path.exists() and not path.is_dir():
        raise ValueError(f"session dir {path} exists and is not a directory")
    path.mkdir(parents=True, exist_ok=True, mode=_DIR_MODE)
    os.chmod(path, _DIR_MODE)  # mkdir mode is umask-filtered; force it
    return path


def _fsync_dir(path: Path) -> None:
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _atomic_write_json(path: Path, payload) -> None:
    """Write ``payload`` as JSON to ``path`` (0600) atomically."""
    data = (json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False)
            + "\n").encode("utf-8")
    tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, _FILE_MODE)
    try:
        os.fchmod(fd, _FILE_MODE)
        view = memoryview(data)
        while view:
            view = view[os.write(fd, view):]
        os.fsync(fd)
    finally:
        os.close(fd)
    try:
        os.replace(tmp, path)
        os.chmod(path, _FILE_MODE)
        _fsync_dir(path.parent)
    except BaseException:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


# ---------------------------------------------------------------------- session

class Session:
    """A persistent Nova REPL session. See module docstring for semantics.

    ``Session(dir)`` is the primary form; ``session_dir=``/``directory=``
    are keyword aliases, ``name=`` selects under the default base dir,
    ``ephemeral=True`` uses a fresh temp dir, ``":memory:"`` is accepted
    as a synonym for ephemeral.  ``load=False`` starts empty even if
    state exists on disk (state is then overwritten on first save).
    """

    def __init__(self, path=None, *, session_dir=None, directory=None,
                 name: str = "main", load: bool = True, ephemeral: bool = False,
                 grants=None, sink=None, max_steps: int = 1_000_000):
        chosen = session_dir or directory or path
        if ephemeral or chosen == ":memory:":
            raw = tempfile.mkdtemp(prefix="nova-repl-")
            self._dir = Path(raw)
            load = False
        elif chosen is not None:
            self._dir = Path(chosen).expanduser()
        else:
            self._dir = _default_session_dir(name)
        _ensure_session_dir(self._dir)

        self.sink = sink
        self.max_steps = int(max_steps)
        self._world = None
        self.bindings: dict = {}
        self._mutable: dict = {}
        self.functions: dict = {}
        self.function_sources: dict = {}
        self.grants: GrantSet = grants.copy() if isinstance(grants, GrantSet) else GrantSet()
        if grants is not None and not isinstance(grants, GrantSet):
            self.grants = GrantSet.from_list(grants)
        self._checkpoints: list = []
        self._cp_counter = 0
        self.closed = False
        # name -> {"type": str, "mutable": bool}: transient bindings
        # recorded on disk but not restored by the last load.
        self._unavailable_transient: dict = {}
        self.load_warnings: list = []
        if load:
            self.load()

    # -- identity / world -------------------------------------------------
    @property
    def dir(self) -> Path:
        return self._dir

    @property
    def session_dir(self) -> Path:
        return self._dir

    @property
    def path(self) -> Path:
        return self._dir

    @property
    def state_path(self) -> Path:
        return self._dir / "state.json"

    @property
    def world(self):
        if self._world is None:
            try:
                self._world = _load_oracle().FakeWorld(sink=self.sink)
            except Exception:
                self._world = _FallbackWorld(sink=self.sink)
        return self._world

    @property
    def effects(self) -> list:
        """Recorded effects: [('print', text), ('fs.write', path), ...].

        Never rolled back -- see module docstring."""
        return list(self.world.events)

    @property
    def output(self) -> str:
        return self.world.output

    def _check_open(self) -> None:
        if self.closed:
            raise ValueError("session is closed")

    # -- persistence --------------------------------------------------------
    def _state_dict(self) -> dict:
        persistent, transient = _partition_bindings(
            self.bindings, self._mutable,
            extra_transient=[{"name": n, **e}
                             for n, e in self._unavailable_transient.items()])
        return {
            "format": FORMAT,
            "version": VERSION,
            "bindings": persistent,
            "transient_bindings": transient,
            "function_sources": dict(self.function_sources),
            "grants": self.grants.to_list(),
            "checkpoints": [cp.to_dict() for cp in self._checkpoints],
            "checkpoint_counter": self._cp_counter,
        }

    @property
    def transient_bindings(self) -> list:
        """Sorted names of transient (non-persistable) bindings: those
        bound live in this process (e.g. a channel) plus those recorded
        on disk but unavailable after the last reload."""
        return sorted(set(self._live_transient_names())
                      | set(self.unavailable_bindings))

    @property
    def unavailable_bindings(self) -> list:
        """Sorted names a reload could not restore (transient on disk)."""
        return sorted(
            n for n in self._unavailable_transient
            if not (n in self.bindings and _is_json_persistable(self.bindings[n])))

    def _live_transient_names(self) -> list:
        return [k for k, v in self.bindings.items()
                if not _is_json_persistable(v)]

    def save(self) -> Path:
        """Persist bindings+functions+grants+checkpoints (atomic, 0600).

        Transient (non-JSON) bindings are recorded as markers, not
        values, and never make the save fail."""
        self._check_open()
        _atomic_write_json(self.state_path, self._state_dict())
        return self.state_path

    persist = save

    def load(self) -> bool:
        """(Re)load state from disk. False if no state file exists yet.

        Corrupt state raises ``ValueError`` rather than silently wiping
        the session.  A loaded state file is tightened back to 0600.
        Transient bindings recorded on disk are reported, not restored:
        they appear in ``unavailable_bindings``/``transient_bindings``,
        in ``load_warnings``, and as a ``UserWarning``.
        """
        state = self.state_path
        if not state.exists():
            self._unavailable_transient = {}
            self.load_warnings = []
            return False
        if state.is_symlink():
            raise ValueError(f"state file {state} is a symlink; refusing to follow it")
        try:
            payload = json.loads(state.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
            raise ValueError(f"corrupt session state {state}: {e}") from e
        if not isinstance(payload, dict) or payload.get("format") != FORMAT:
            raise ValueError(f"corrupt session state {state}: bad format header")
        bindings, mutable = {}, {}
        unavailable: dict = {}
        for key, entry in (payload.get("bindings") or {}).items():
            if isinstance(entry, dict) and entry.get("transient"):
                # marker-style entry: recorded but not restorable
                unavailable[key] = {
                    "type": entry.get("type")
                    if isinstance(entry.get("type"), str) and entry.get("type")
                    else "non-JSON",
                    "mutable": bool(entry.get("mutable", False)),
                }
                continue
            if isinstance(entry, dict) and "value" in entry:
                bindings[key] = entry["value"]
                mutable[key] = bool(entry.get("mutable", False))
            else:
                bindings[key] = entry
                mutable[key] = False
            _validate_json_value(bindings[key], f"binding {key!r}")
        for marker in _normalize_transient_entries(payload.get("transient_bindings")):
            if marker["name"] not in bindings:
                unavailable[marker["name"]] = {
                    "type": marker["type"], "mutable": marker["mutable"]}
        sources = payload.get("function_sources") or {}
        if not isinstance(sources, dict) or not all(
                isinstance(k, str) and isinstance(v, str) for k, v in sources.items()):
            raise ValueError(f"corrupt session state {state}: bad function_sources")
        checkpoints = []
        for raw_cp in payload.get("checkpoints") or []:
            cp = Checkpoint.from_dict(raw_cp)
            for v in cp.bindings.values():
                _validate_json_value(v, f"checkpoint {cp.label!r} binding")
            checkpoints.append(cp)
        # adopt only after everything validated
        self.bindings = bindings
        self._mutable = mutable
        self.function_sources = dict(sources)
        self.functions = self._build_functions(self.function_sources, state)
        for cp in checkpoints:
            self._build_functions(cp.function_sources, state)  # validate now
        self.grants = GrantSet.from_list(payload.get("grants") or [])
        self._checkpoints = checkpoints
        self._unavailable_transient = unavailable
        if unavailable:
            msg = _transient_warning(
                [{"name": n, "type": e["type"]} for n, e in unavailable.items()])
            self.load_warnings = [msg]
            warnings.warn(msg, UserWarning, stacklevel=2)
        else:
            self.load_warnings = []
        counter = payload.get("checkpoint_counter", len(checkpoints))
        self._cp_counter = counter if type(counter) is int and counter >= 0 else len(checkpoints)
        try:
            os.chmod(state, _FILE_MODE)
        except OSError:
            pass
        return True

    # alias that reads naturally after external edits
    reload = load

    def _build_functions(self, sources: dict, where) -> dict:
        if not sources:
            return {}
        oracle = _load_oracle()
        decls: dict = {}
        for src in dict.fromkeys(sources.values()):  # unique, order-preserving
            for d in oracle.parse(src):
                decls[d.name] = d
        missing = [n for n in sources if n not in decls]
        if missing:
            raise ValueError(f"corrupt session state {where}: "
                             f"function(s) {missing} not in their sources")
        return {name: decls[name] for name in sources}

    def _persist_quiet(self) -> None:
        """Best-effort save during error propagation (never masks the error)."""
        try:
            if not self.closed:
                _atomic_write_json(self.state_path, self._state_dict())
        except Exception:
            pass

    def close(self) -> None:
        if not self.closed:
            try:
                _atomic_write_json(self.state_path, self._state_dict())
            finally:
                self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False

    # -- bindings (programmatic) --------------------------------------------
    def bind(self, name: str, value, mutable: bool = False):
        """Set a binding directly (persisted). Returns value.

        Non-JSON values (e.g. ChanValue/HandleValue) are accepted as
        transient bindings: live in this process, recorded as markers
        on save, unavailable after a reload (see module docstring).
        """
        self._check_open()
        if not isinstance(name, str) or not _IDENT_RE.match(name):
            raise ValueError(f"bad binding name {name!r}")
        self.bindings[name] = _copy_value(value)
        self._mutable[name] = bool(mutable)
        if _is_json_persistable(value):
            self._unavailable_transient.pop(name, None)
        self.save()
        return value

    def assign(self, name: str, value):
        """REPL-style assignment: name must exist and be mutable."""
        self._check_open()
        if name not in self.bindings:
            raise KeyError(f"assignment to unbound name {name!r}")
        if not self._mutable.get(name, False):
            raise PermissionError(f"cannot assign to immutable {name!r}")
        return self.bind(name, value, mutable=True)

    def get(self, name: str, default=None):
        return self.bindings.get(name, default)

    def is_mutable(self, name: str) -> bool:
        return bool(self._mutable.get(name, False))

    def __contains__(self, name) -> bool:
        return name in self.bindings

    def __getitem__(self, name):
        return self.bindings[name]

    def __setitem__(self, name, value) -> None:
        self.bind(name, value, mutable=True)  # dict-like convenience

    def __delitem__(self, name) -> None:
        # bindings are only removed by rollback; keep the mapping honest
        del self.bindings[name]
        self._mutable.pop(name, None)
        self.save()

    # -- grants (session-level; persisted) ------------------------------------
    def grant_fs(self, prefix, *, read: bool = True, write: bool = True, ops=None) -> Path:
        self._check_open()
        canon = self.grants.grant(prefix, read=read, write=write, ops=ops)
        self.save()
        return canon

    grant = grant_fs

    def revoke_fs(self, prefix, *, read: bool = False, write: bool = False, ops=None) -> bool:
        self._check_open()
        changed = self.grants.revoke(prefix, read=read, write=write, ops=ops)
        if changed:
            self.save()
        return changed

    revoke = revoke_fs

    def allows_fs(self, path, op: str = "read", *, write: bool = False) -> bool:
        return self.grants.allows(path, op, write=write)

    def check_fs(self, path, op: str = "read", *, write: bool = False) -> Path:
        return self.grants.check(path, op, write=write)

    # -- grant-gated filesystem ----------------------------------------------
    def read_text(self, path) -> str:
        self._check_open()
        canon = self.grants.check(path, "read")
        text = canon.read_text(encoding="utf-8")
        self.world.events.append(("fs.read", str(canon)))
        return text

    read_file = read_text

    def write_text(self, path, data: str) -> int:
        """Write ``data`` under a write grant; returns UTF-8 byte count.
        The check runs before any parent-dir creation or file touch."""
        self._check_open()
        if not isinstance(data, str):
            raise TypeError(f"write_text data must be str, got {type(data).__name__}")
        canon = self.grants.check(path, "write")
        canon.parent.mkdir(parents=True, exist_ok=True)
        canon.write_text(data, encoding="utf-8")
        self.world.events.append(("fs.write", str(canon)))
        return len(data.encode("utf-8"))

    write_file = write_text

    def _fs_builtin(self, name: str, args: list):
        """read_file/write_file as seen by evaluated Nova code."""
        oracle = _load_oracle()
        want = 1 if name.startswith("read") else 2
        if len(args) != want:
            raise oracle.Trap("arity", f"{name} takes {want} argument(s), got {len(args)}")
        if not all(isinstance(a, str) for a in args):
            raise oracle.Trap("type", f"{name} arguments must be strings")
        if want == 1:
            return self.read_text(args[0])
        return self.write_text(args[0], args[1])

    # -- checkpoint / rollback / commit ----------------------------------------
    def checkpoint(self, label=None) -> str:
        """Snapshot bindings (+functions) only. Grants/effects excluded."""
        self._check_open()
        if label is None:
            self._cp_counter += 1
            label = f"cp{self._cp_counter}"
            while any(cp.label == label for cp in self._checkpoints):
                self._cp_counter += 1
                label = f"cp{self._cp_counter}"
        else:
            label = str(label).strip()
            if not label:
                raise ValueError("empty checkpoint label")
            # re-checkpointing a label replaces the old snapshot (moved to top)
            self._checkpoints = [c for c in self._checkpoints if c.label != label]
        self._checkpoints.append(Checkpoint(
            label=label,
            bindings={k: _copy_value(v) for k, v in self.bindings.items()},
            mutable=dict(self._mutable),
            function_sources=dict(self.function_sources)))
        self.save()
        return label

    snapshot = checkpoint
    mark = checkpoint

    def checkpoints(self) -> list:
        return [cp.label for cp in self._checkpoints]

    def _index_of(self, label) -> int:
        for i, cp in enumerate(self._checkpoints):
            if cp.label == label:
                return i
        raise CheckpointError(
            f"no checkpoint {label!r} (have: {self.checkpoints() or 'none'})")

    def rollback(self, label=None) -> str:
        """Restore bindings from a checkpoint (latest if unnamed).

        The target checkpoint is kept (rollback is repeatable);
        checkpoints after it are discarded.  Grants and effects are
        untouched: a revoked grant stays revoked, output stays
        emitted, granted files stay written.
        """
        self._check_open()
        if not self._checkpoints:
            raise CheckpointError("no checkpoint to roll back to")
        idx = len(self._checkpoints) - 1 if label is None else self._index_of(label)
        cp = self._checkpoints[idx]
        # rebuild functions first: a failure here leaves the session intact
        functions = self._build_functions(cp.function_sources, f"checkpoint {cp.label!r}")
        self.bindings = {k: _copy_value(v) for k, v in cp.bindings.items()}
        self._mutable = dict(cp.mutable)
        self.function_sources = dict(cp.function_sources)
        self.functions = functions
        del self._checkpoints[idx + 1:]
        dropped = []
        for marker in _normalize_transient_entries(cp.transient_bindings):
            name = marker["name"]
            if name not in self.bindings:
                self._unavailable_transient[name] = {
                    "type": marker["type"], "mutable": marker["mutable"]}
                dropped.append(marker)
        if dropped:
            warnings.warn(_transient_warning(dropped, context="rollback"),
                          UserWarning, stacklevel=2)
        self.save()
        return cp.label

    restore = rollback

    def commit(self, label=None):
        """Accept current bindings; discard checkpoint(s) and persist.

        No label: discard the latest checkpoint.  With a label: discard
        it and every checkpoint after it.  With no checkpoints at all,
        this is just a persist (returns None).
        """
        self._check_open()
        if not self._checkpoints:
            self.save()
            return None
        idx = len(self._checkpoints) - 1 if label is None else self._index_of(label)
        committed = self._checkpoints[idx].label
        del self._checkpoints[idx:]
        self.save()
        return committed

    def has_checkpoint(self, label) -> bool:
        return any(cp.label == label for cp in self._checkpoints)

    # -- evaluation -------------------------------------------------------------
    def _make_interpreter(self, oracle, scope):
        cls = _interp_class(oracle)
        interp = cls(functions=dict(self.functions), world=self.world,
                     max_steps=self.max_steps)
        interp._repl_scope = scope
        interp._repl_session = self
        return interp

    def _adopt_scope(self, scope) -> None:
        self.bindings = {k: _copy_value(b.value) for k, b in scope.items()}
        self._mutable = {k: bool(b.mutable) for k, b in scope.items()}
        for name in list(self._unavailable_transient):
            if (name in self.bindings
                    and _is_json_persistable(self.bindings[name])):
                del self._unavailable_transient[name]

    def _execute(self, oracle, work):
        """Run generator ``work(interp, env)`` over a scope seeded from
        bindings, driven as the root task of the oracle scheduler.

        Bindings are adopted back even on runtime failure, so
        effects/binding changes before the trap survive -- exactly like
        oracle output printed before a trap.  The caller decides on
        persistence.  Oracle ``Trap``s and REPL ``GrantDenied``s
        propagate unchanged; other scheduler-boundary errors are mapped
        to ``Trap`` exactly as ``Interpreter._drive`` does.
        """
        scope = {k: oracle.Binding(_copy_value(v), bool(self._mutable.get(k, False)))
                 for k, v in self.bindings.items()}
        interp = self._make_interpreter(oracle, scope)

        def make(ctx):
            env = oracle.Env(ctx=ctx, scopes=[scope], defer_frames=[[]])
            frame = env.defer_frames[0]
            try:
                result = yield from work(interp, env)
            except GeneratorExit:
                raise  # scheduler abort/close: must not yield again
            except BaseException as primary:
                primary = (yield from interp._run_frame_defers(frame, env, primary))
                env.defer_frames.pop()
                raise primary
            exc = yield from interp._run_frame_defers(frame, env, None)
            env.defer_frames.pop()
            if exc is not None:
                raise exc
            return result

        sched = oracle.Scheduler(max_steps=max(100_000, 4 * self.max_steps))

        def _root(ctx):
            return (yield from make(ctx))

        old = sys.getrecursionlimit()
        if old < 10000:
            sys.setrecursionlimit(10000)
        try:
            return sched.run(_root)
        except (oracle.Trap, GrantDenied):
            raise
        except RecursionError:
            raise oracle.Trap("stack-overflow",
                              "recursion depth exceeded the oracle limit") from None
        except BaseException as e:
            # A GrantDenied raised in a spawned child surfaces wrapped
            # in scheduler TaskFailed (cause chain); surface it as-is.
            cause = e
            seen = set()
            while hasattr(cause, "cause") and id(cause) not in seen:
                seen.add(id(cause))
                cause = cause.cause
            if isinstance(cause, GrantDenied):
                raise cause from None
            if isinstance(cause, oracle.Trap):
                raise cause from None
            raise oracle.trap_from_sched_error(e) from None
        finally:
            self._adopt_scope(scope)
            if sys.getrecursionlimit() != old:
                sys.setrecursionlimit(old)

    def _eval_nova(self, source: str) -> EvalResult:
        oracle = _load_oracle()
        before = len(self.world.lines)
        try:
            value = self._eval_nova_inner(oracle, source)
        except BaseException:
            self._persist_quiet()  # keep pre-trap bindings; never mask the error
            raise
        self.save()
        return EvalResult(value=value,
                          output=list(self.world.lines[before:]), kind="value")

    def _eval_nova_inner(self, oracle, source: str):
        stripped = source.strip()
        if re.match(r"fn\s", stripped):
            decls = oracle.parse(source)
            # parse fully before registering anything
            sources = {d.name: source.strip() for d in decls}
            self.functions.update({d.name: d for d in decls})
            self.function_sources.update(sources)
            return None

        # Evaluate statements directly against the session scope: wrapping
        # in a block would push/pop a scope and lose top-level `let`s.
        program = oracle.parse("fn __repl__() {\n" + source + "\n}")
        stmts = program[0].body.stmts

        def work(interp, env):
            value = None
            try:
                for stmt in stmts:
                    value = yield from interp._exec_stmt(stmt, env)
            except oracle.Return as r:
                return r.value
            except oracle.Break:
                raise oracle.Trap("break", "break outside a loop") from None
            except oracle.Continue:
                raise oracle.Trap("continue", "continue outside a loop") from None
            return value

        return self._execute(oracle, work)

    def call(self, name: str, *args):
        """Call a REPL-defined function with plain Python scalar args."""
        self._check_open()
        oracle = _load_oracle()
        if name not in self.functions:
            raise KeyError(f"no REPL function {name!r}")
        for a in args:
            _validate_json_value(a, f"argument to {name}")
        decl = self.functions[name]
        if len(args) != len(decl.params):
            raise oracle.Trap(
                "arity",
                f"{name} takes {len(decl.params)} argument(s), got {len(args)}")

        def work(interp, env):
            return (yield from interp._call_function_gen(name, list(args), env))

        try:
            value = self._execute(oracle, work)
        except BaseException:
            self._persist_quiet()
            raise
        self.save()
        return value

    call_function = call

    # -- meta-commands ------------------------------------------------------------
    def _eval_meta(self, line: str) -> EvalResult:
        body = line.strip()[1:].strip()
        try:
            parts = shlex.split(body)
        except ValueError as e:
            raise ValueError(f"bad meta-command: {e}") from e
        if not parts:
            return EvalResult(None, HELP_TEXT.strip().splitlines(), "meta")
        cmd, rest = parts[0].lower(), parts[1:]

        def one_path_arg(cmdname):
            if not rest:
                raise ValueError(f":{cmdname} needs a path argument")
            return rest[0]

        def ops_arg(default_ops):
            if len(rest) < 2:
                return default_ops
            op = _OP_ALIASES.get(rest[1].lower())
            if op is None:
                raise ValueError(f"bad ops {rest[1]!r} (want r, w or rw)")
            return op

        if cmd in ("quit", "exit", "q"):
            self.save()
            self.closed = True
            return EvalResult(None, [], "quit")
        if cmd in ("help", "h", "?"):
            return EvalResult(None, HELP_TEXT.strip().splitlines(), "meta")
        if cmd in ("checkpoint", "snapshot", "mark"):
            label = self.checkpoint(rest[0] if rest else None)
            return EvalResult(label, [f"checkpoint {label}"], "meta")
        if cmd in ("rollback", "restore"):
            label = self.rollback(rest[0] if rest else None)
            return EvalResult(label, [f"rolled back to {label}"], "meta")
        if cmd == "commit":
            committed = self.commit(rest[0] if rest else None)
            text = f"committed {committed}" if committed else "committed (no checkpoint)"
            return EvalResult(committed, [text], "meta")
        if cmd == "grant":
            prefix = one_path_arg(cmd)
            ops = ops_arg(None)
            if ops is None:
                canon = self.grant_fs(prefix)
                shown = "rw"
            elif ops == "read":
                canon = self.grant_fs(prefix, read=True, write=False)
                shown = "r"
            elif ops == "write":
                canon = self.grant_fs(prefix, read=False, write=True)
                shown = "w"
            else:
                canon = self.grant_fs(prefix)
                shown = "rw"
            return EvalResult(canon, [f"grant {shown} {canon}"], "meta")
        if cmd == "revoke":
            prefix = one_path_arg(cmd)
            ops = ops_arg(None)
            kw = {} if ops is None else (
                {"read": True} if ops == "read" else
                {"write": True} if ops == "write" else {})
            changed = self.revoke_fs(prefix, **kw)
            return EvalResult(changed, [f"revoke {prefix} ({'changed' if changed else 'was not granted'})"], "meta")
        if cmd == "grants":
            rows = [f"grant {'r' if o == {'read'} else 'w' if o == {'write'} else 'rw'} {p}"
                    for p in self.grants.prefixes
                    for o in [set(self.grants.ops_for(p))]]
            return EvalResult(self.grants.to_list(), rows or ["(no grants: deny by default)"], "meta")
        if cmd in ("bindings", "vars"):
            rows = [f"{k} = {_display(self.bindings[k])}"
                    + ("" if self.is_mutable(k) else "  (immutable)")
                    + ("" if _is_json_persistable(self.bindings[k]) else "  (transient)")
                    for k in sorted(self.bindings)]
            return EvalResult(dict(self.bindings), rows or ["(no bindings)"], "meta")
        if cmd == "functions":
            rows = [f"fn {n}(...)" for n in sorted(self.functions)]
            return EvalResult(sorted(self.functions), rows or ["(no functions)"], "meta")
        if cmd == "checkpoints":
            return EvalResult(self.checkpoints(),
                              [f"checkpoint {c}" for c in self.checkpoints()] or ["(no checkpoints)"],
                              "meta")
        if cmd == "save":
            self.save()
            _p, live_transient = _partition_bindings(self.bindings, self._mutable)
            rows = [f"saved {self.state_path}"]
            rows += [f"warning: binding {e['name']!r} ({e['type']}) is transient "
                     f"and will be unavailable after reload" for e in live_transient]
            return EvalResult(True, rows, "meta")
        if cmd == "load":
            self.load()
            rows = [f"loaded {self.state_path}"] + list(self.load_warnings)
            return EvalResult(True, rows, "meta")
        raise ValueError(f"unknown meta-command :{cmd} (try :help)")

    # -- public eval entry points -----------------------------------------------
    def eval_line(self, source: str) -> EvalResult:
        """Evaluate one REPL entry (statement(s), fn def, or :meta command)."""
        self._check_open()
        if not isinstance(source, str):
            raise TypeError(f"eval_line source must be str, got {type(source).__name__}")
        if not source.strip():
            return EvalResult(None, [], "empty")
        _validate = source.lstrip()
        if _validate.startswith(":"):
            return self._eval_meta(_validate)
        return self._eval_nova(source)

    eval = eval_line
    run = eval_line
    execute = eval_line
    push = eval_line


ReplSession = Session
NovaRepl = Session
REPL = Session


def create_session(*args, **kwargs) -> Session:
    return Session(*args, **kwargs)


# ------------------------------------------------------------------- REPL loop

def _is_incomplete(source: str) -> bool:
    """True if braces are unbalanced (ignoring strings and // comments)."""
    depth = 0
    in_str = False
    i = 0
    while i < len(source):
        c = source[i]
        if in_str:
            if c == "\\":
                i += 1
            elif c == '"':
                in_str = False
        elif c == '"':
            in_str = True
        elif c == "/" and source[i:i + 2] == "//":
            j = source.find("\n", i)
            i = len(source) if j < 0 else j
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
        i += 1
    return depth > 0


def run_interactive(session: Session, *, input_fn=input, print_fn=print,
                    err_fn=None) -> int:
    """Drive ``session`` line by line until quit/EOF. Returns 0.

    Output printed by evaluated code during a line is shown even if the
    line then traps (delta of the world log before the error report).
    """
    if err_fn is None:
        err_fn = lambda msg: print(msg, file=sys.stderr)  # noqa: E731
    buf = ""
    while not session.closed:
        try:
            line = input_fn("nova> " if not buf else "... ")
        except EOFError:
            break
        except KeyboardInterrupt:
            buf = ""
            err_fn("^C")
            continue
        buf = f"{buf}\n{line}" if buf else line
        if _is_incomplete(buf):
            continue
        source, buf = buf, ""
        if not source.strip():
            continue
        before = len(session.world.lines)
        try:
            result = session.eval_line(source)
        except Exception as e:  # Trap, ParseError, GrantDenied, CheckpointError...
            for ln in session.world.lines[before:]:
                print_fn(ln)
            err_fn(f"error: {e}")
            continue
        for ln in result.output:
            print_fn(ln)
        if result.kind == "value" and result.value is not None:
            print_fn(_display(result.value))
    return 0


run_repl = run_interactive


def main(argv=None) -> int:
    p = argparse.ArgumentParser(
        prog="nova-repl",
        description="Nova REPL skeleton: persistent session (dir 0700, "
                    "files 0600), bindings-only checkpoint/rollback, "
                    "deny-by-default fs grants by prefix.")
    p.add_argument("--session-dir", type=Path, default=None,
                   help="session directory (default: $NOVA_REPL_DIR or "
                        "~/.local/state/nova-repl/main)")
    p.add_argument("--name", default="main", help="session name under the default dir")
    p.add_argument("--grant", action="append", default=[], metavar="PREFIX",
                   help="grant read+write under PREFIX (repeatable)")
    p.add_argument("--read-grant", action="append", default=[], metavar="PREFIX",
                   help="grant read-only under PREFIX (repeatable)")
    p.add_argument("--write-grant", action="append", default=[], metavar="PREFIX",
                   help="grant write-only under PREFIX (repeatable)")
    p.add_argument("--ephemeral", action="store_true",
                   help="use a throwaway temp session dir")
    args = p.parse_args(argv)

    session = Session(args.session_dir, name=args.name, ephemeral=args.ephemeral)
    try:
        for prefix in args.grant:
            session.grant_fs(prefix)
        for prefix in args.read_grant:
            session.grant_fs(prefix, read=True, write=False)
        for prefix in args.write_grant:
            session.grant_fs(prefix, read=False, write=True)
        return run_interactive(session)
    finally:
        session.close()


if __name__ == "__main__":
    raise SystemExit(main())

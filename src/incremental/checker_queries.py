"""Multi-file incremental checking on top of `src/checker`.

The checker skeleton is single-file (see `src/checker/README.md`):
there is no module system to reuse, so this adapter defines the
smallest honest multi-file semantics a query graph can cache:

* A corpus is ``dict[path, source]``.  A file *depends on* another
  file when it references (calls, names as a type, or constructs) a
  top-level name defined there.  References are extracted from the
  parsed AST; definitions are the top-level fn/struct/enum/trait
  names.
* Checking one file means checking the *combined text*: a synthetic
  stub declaration for each referenced foreign function (same
  signature, trivially-valid synthetic body) followed by the file's
  own source, run through `checker.check_source`.  Only function
  stubs are synthesized; a referenced foreign fn whose return type
  has no synthetic value (see `_synthetic_expr`) poisons the check
  instead of silently checking against a wrong stub.  Struct/enum/
  trait cross-file references are recorded as dependencies (so their
  interface changes bust dependents) but are *not* stubbed -- a file
  in that subset will report the checker's own unknown-name/type
  diagnostics, identically in the incremental and clean paths.

Queries (all inputs canonicalized and SHA-256 fingerprinted):

* ``interface(path)`` -- inputs: the file's source text.  Value: the
  file's interface descriptor {defined names, referenced names,
  per-decl canonical dumps with bodies/positions stripped, stub
  texts}.  Its output fingerprint is the file's *interface
  fingerprint*: a body-only edit recomputes it but reproduces the
  same fingerprint, which is what stops propagation downstream.
* ``index()`` -- inputs: every file's interface fingerprint.  Value:
  the name->defining-files map and per-file reference lists.  Body-only
  edits hit it by cutoff.  The index is built once per corpus
  revision: its executor demands only the interfaces of files whose
  source changed since the last indexed revision (tracked against a
  snapshot of the sources) and reuses the cached interface results
  for unchanged files, instead of re-demanding every interface.
  A `check_all` round over unchanged sources serves the previous
  revision's results without any engine demand at all (unless a
  result was poisoned, in which case the round replays through the
  engine so poison hits are recorded).
* ``check(path)`` -- inputs: the file's source text, the interface
  fingerprints of its direct dependencies, and CHECKER_VERSION.
  Value: the diagnostics list.  A file that fails to parse (its own
  interface is poisoned) is poison-cached.  Poison also *propagates*:
  a poisoned file's definitions are unknowable this round, so a file
  referencing a name that no healthy file defines (and that is not a
  builtin) cannot be checked soundly while any file is poisoned; it
  is poison-cached as `DependencyPoisoned`, naming the unresolved
  names and the poisoned files.  With no poisoned file in the corpus
  the same reference is an ordinary `UNKNOWN_NAME` diagnostic.
  Unrelated files (no unresolved references) are unaffected.

`clean_check` is the reference implementation: the same semantics
computed directly, no engine, no cache.  The equivalence tests assert
the two agree after arbitrary edit sequences; that tests the caching
keying (the part this package owns), not the checker (whose own suite
covers it).  Diagnostics' line numbers are adjusted back by the
number of stub lines prepended, so they refer to the file itself;
any diagnostic originating in a stub (line <= stub count) is kept
verbatim -- the synthetic corpus produces none, and neither path
filters them.

Known skeleton limits: single-threaded; ASTs are re-parsed inside
compute thunks (only interfaces/diagnostics are cached, as canonical
values); the CAS is in-memory; interface granularity is per-file (any
signature change in a file busts all its direct dependents, even for
names they do not use).
"""
from __future__ import annotations

import re
import random
from dataclasses import dataclass, fields, is_dataclass

from checker import check_source, parse
from checker import ast_nodes as A

from .cas import ContentAddressedStore
from .engine import (DependencyPoisoned, PoisonedResult, QueryEngine,
                     QueryKey, QueryResult, format_error)

# Bump when the checker subset/stub semantics change: it is part of
# every check query's input fingerprint.
CHECKER_VERSION = "checker-skeleton-stub1"


# ---------------------------------------------------------------- results
@dataclass(frozen=True)
class FileResult:
    path: str
    status: str                 # "ok" | "diagnostics" | "poisoned"
    diagnostics: tuple = ()     # tuple[(code, message, line, col), ...]
    error: str | None = None    # formatted poison error when poisoned

    def codes(self):
        return [d[0] for d in self.diagnostics]


def _result_from_query(path: str, result: QueryResult) -> FileResult:
    if result.poisoned:
        return FileResult(path, "poisoned", (), result.error)
    diags = tuple(tuple(d) for d in result.value["diagnostics"])
    return FileResult(path, "diagnostics" if diags else "ok", diags, None)


# ---------------------------------------------------------------- AST utils
def _walk(node):
    """Yield every dataclass node in an AST, depth-first."""
    if is_dataclass(node) and not isinstance(node, type):
        yield node
        for f in fields(node):
            yield from _walk(getattr(node, f.name))
    elif isinstance(node, (list, tuple)):
        for item in node:
            yield from _walk(item)


def _dump(value):
    """Canonical AST dump excluding bodies and source positions."""
    if is_dataclass(value) and not isinstance(value, type):
        out = {"$ast": type(value).__name__}
        for f in fields(value):
            if f.name in ("line", "col", "body"):
                continue
            out[f.name] = _dump(getattr(value, f.name))
        return out
    if isinstance(value, (list, tuple)):
        return [_dump(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _dump(v) for k, v in value.items()}
    return value


def _defined_and_referenced(decls):
    defined = []
    for d in decls:
        if isinstance(d, (A.FnDecl, A.StructDecl, A.EnumDecl, A.TraitDecl)):
            defined.append(d.name)
    refs = set()
    for node in _walk(list(decls)):
        if isinstance(node, A.Call) and isinstance(node.callee, A.Var):
            refs.add(node.callee.name)
        elif isinstance(node, A.PathType):
            refs.add(node.name)
            refs.update(getattr(node, "segments", ()) or ())
        elif isinstance(node, A.StructLit):
            refs.add(node.name)
    return defined, refs


# ---------------------------------------------------------------- stubs
_INT_NAMES = {"i8", "i16", "i32", "i64", "i128",
              "u8", "u16", "u32", "u64", "u128"}


def _render_type(texpr):
    """Source text for a type expression, or None if unsupported."""
    if isinstance(texpr, A.PathType):
        name = "::".join(texpr.segments) if texpr.segments else texpr.name
        args = list(getattr(texpr, "square_args", []) or texpr.args)
        rendered = []
        for a in args:
            r = _render_type(a)
            if r is None:
                return None
            rendered.append(r)
        if getattr(texpr, "square_args", []):
            return f"{name}[{', '.join(rendered)}]"
        if rendered:
            return f"{name}<{', '.join(rendered)}>"
        return name
    if isinstance(texpr, A.RefType):
        inner = _render_type(texpr.inner)
        return None if inner is None else f"&{'mut ' if texpr.mutable else ''}{inner}"
    if isinstance(texpr, A.TupleType):
        parts = []
        for e in texpr.elems:
            r = _render_type(e)
            if r is None:
                return None
            parts.append(r)
        if len(parts) == 1:
            return f"({parts[0]},)"
        return "(" + ", ".join(parts) + ")"
    if isinstance(texpr, A.ConstTypeArg):
        return str(texpr.value)
    return None  # ProjectionType etc.: unsupported in stubs


def _synthetic_expr(texpr):
    """A literal expression of exactly this type, or None if none is known."""
    if isinstance(texpr, A.PathType):
        name = texpr.name
        if name in _INT_NAMES:
            return "0"
        if name in ("Bool", "bool"):
            return "true"
        if name in ("str", "Str"):
            return '""'
        if name == "Unit":
            return "()"
        if name == "Result" and len(texpr.args) == 2:
            ok = _synthetic_expr(texpr.args[0])
            return None if ok is None else f"Ok({ok})"
        if name == "Option" and len(texpr.args) == 1:
            return "None"
        return None
    if isinstance(texpr, A.TupleType):
        parts = []
        for e in texpr.elems:
            s = _synthetic_expr(e)
            if s is None:
                return None
            parts.append(s)
        if len(parts) == 1:
            return f"({parts[0]},)"
        return "(" + ", ".join(parts) + ")"
    return None


def _stub_text(decl):
    """Stub declaration text for a foreign fn, or None if unsupported."""
    if not isinstance(decl, A.FnDecl) or decl.has_receiver or decl.generics:
        return None
    params = []
    for p in decl.params:
        ty = _render_type(p.ty)
        if ty is None:
            return None
        params.append(f"{'mut ' if p.mutable else ''}{p.name}: {ty}")
    ret = _render_type(decl.ret) if decl.ret is not None else None
    if decl.ret is not None and ret is None:
        return None
    expr = _synthetic_expr(decl.ret) if decl.ret is not None else ""
    if decl.ret is not None and expr is None:
        return None
    effects = ""
    if decl.has_effect_set or decl.effects:
        effects = " !{" + ", ".join(decl.effects) + "}"
    ret_part = f" -> {ret}" if ret else ""
    body = f"{{ {expr} }}" if expr else "{ }"
    return f"pub fn {decl.name}({', '.join(params)}){ret_part}{effects} {body}"


# ---------------------------------------------------------------- interface
def interface_value(source: str) -> dict:
    """Parsed interface of one file. Raises ParseError (poison upstream)."""
    decls = parse(source)
    defined, refs = _defined_and_referenced(decls)
    stubs = {}
    for d in decls:
        if isinstance(d, A.FnDecl):
            stubs[d.name] = _stub_text(d)
    return {
        "defined_names": sorted(set(defined)),
        "referenced_names": sorted(refs),
        "decls": [_dump(d) for d in decls],
        "stubs": stubs,   # fn name -> stub text | None (unsupported)
    }


def _index_value(ifaces: dict) -> dict:
    """Name map from {path: interface value | None(poisoned)}."""
    defined_by: dict[str, list] = {}
    refs: dict[str, list] = {}
    poisoned = []
    for path in sorted(ifaces):
        value = ifaces[path]
        if value is None:
            poisoned.append(path)
            refs[path] = []
            continue
        refs[path] = list(value["referenced_names"])
        for name in value["defined_names"]:
            defined_by.setdefault(name, []).append(path)
    return {"defined_by": {k: sorted(v) for k, v in sorted(defined_by.items())},
            "refs": refs, "poisoned_files": sorted(poisoned)}


def _dep_plan(index: dict, path: str) -> dict:
    """{dep_path: [referenced names defined there]} for `path`."""
    plan: dict[str, set] = {}
    for name in index["refs"].get(path, []):
        for dep in index["defined_by"].get(name, []):
            if dep != path:
                plan.setdefault(dep, set()).add(name)
    return {dep: sorted(names) for dep, names in sorted(plan.items())}


_BUILTIN_REFS = frozenset(
    _INT_NAMES | {"Bool", "bool", "str", "Str", "char", "Unit", "Result",
                  "Option", "Handle", "Chan", "Vec", "Array", "Tensor",
                  "Bytes", "Ok", "Err", "Some", "None", "print", "sleep",
                  "suspend", "recv", "send"})


def _unresolved_refs(index: dict, path: str) -> list:
    """Referenced names no file defines and that are not builtins."""
    defined_by = index["defined_by"]
    return sorted(n for n in index["refs"].get(path, [])
                  if n not in defined_by and n not in _BUILTIN_REFS)


def _check_value(source: str, dep_stubs: dict, own_error,
                 unresolved=(), poisoned_files=()) -> dict:
    """The check computation, shared by the engine thunk and `clean_check`.

    `dep_stubs`: {dep_path: {fn_name: stub text | None}} for the names
    this file references.  Raises PoisonedResult with the exact string
    both paths report: the file's own parse error verbatim, or a
    DependencyPoisoned propagation when unresolved references might
    be defined by a poisoned file.
    """
    if own_error is not None:
        raise PoisonedResult(own_error)
    if unresolved and poisoned_files:
        raise DependencyPoisoned(
            "DependencyPoisoned: unresolved name(s) "
            + ", ".join(unresolved)
            + " may be defined by poisoned file(s) "
            + ", ".join(poisoned_files))
    stub_texts = []
    for dep in sorted(dep_stubs):
        for name in sorted(dep_stubs[dep]):
            text = dep_stubs[dep][name]
            if text is None:
                raise PoisonedResult(f"UnsupportedStub: {dep}:{name}")
            stub_texts.append(text)
    combined = "\n".join(stub_texts + [source])
    n_stubs = len(stub_texts)
    try:
        diags = check_source(combined)
    except Exception as exc:
        raise PoisonedResult(format_error(exc)) from exc
    out = []
    for d in diags:
        line = d.line - n_stubs if d.line > n_stubs else d.line
        out.append([d.code, d.message, line, d.col])
    return {"diagnostics": out}


# ---------------------------------------------------------------- clean path
def clean_check(sources: dict) -> dict:
    """Reference multi-file check with no cache. Returns {path: FileResult}."""
    ifaces: dict[str, dict | None] = {}
    errors: dict[str, str | None] = {}
    for path in sorted(sources):
        try:
            ifaces[path] = interface_value(sources[path])
            errors[path] = None
        except Exception as exc:
            ifaces[path] = None
            errors[path] = format_error(exc)
    index = _index_value(ifaces)
    results = {}
    for path in sorted(sources):
        plan = _dep_plan(index, path)
        dep_stubs = {}
        for dep, names in plan.items():
            dep_stubs[dep] = {n: (ifaces[dep]["stubs"].get(n)
                                  if ifaces[dep] else None) for n in names}
        try:
            value = _check_value(sources[path], dep_stubs, errors[path],
                                 unresolved=_unresolved_refs(index, path),
                                 poisoned_files=index["poisoned_files"])
        except PoisonedResult as exc:
            results[path] = FileResult(path, "poisoned", (), str(exc))
            continue
        diags = tuple(tuple(d) for d in value["diagnostics"])
        results[path] = FileResult(path, "diagnostics" if diags else "ok",
                                   diags, None)
    return results


# ---------------------------------------------------------------- engine path
def _source_diff(current: dict, snapshot: dict | None) -> tuple:
    """(changed-or-added, removed) paths of `current` vs `snapshot`.

    Text comparison (identity first -- `set_source`/`set_sources`
    share string objects for untouched files, so the common case is
    a pointer compare).  ``snapshot=None`` means nothing was ever
    indexed: every current path counts as changed.
    """
    if snapshot is None:
        return set(current), set()
    changed = {
        p for p, text in current.items()
        if p not in snapshot or (snapshot[p] is not text and snapshot[p] != text)
    }
    removed = set(snapshot) - set(current)
    return changed, removed


class IncrementalChecker:
    """Persistent multi-file checker backed by a QueryEngine + CAS.

    Revision state (the fix for the old O(N^2) demand shape, where
    every `check` re-demanded `index`, whose executor re-demanded
    every `interface`):

    * ``_index_sources`` / ``_iface_cache`` -- snapshot of the sources
      the cached index was built from, and the per-file interface
      results for that snapshot.  Rebuilding the index for a new
      revision demands only changed/added files' interfaces and
      reuses the cached results for the rest.  A `check` executor
      likewise reuses the cached own-interface result when it matches
      the current source text, instead of re-demanding it (a resolve +
      fingerprint per file per round, almost always a CAS hit).
    * ``_rev_sources`` / ``_rev_results`` -- snapshot and results of
      the last completed `check_all`.  An unchanged revision (and no
      poisoned result -- poison replays must stay observable in the
      engine stats) is served straight from this cache.
    """

    def __init__(self, sources: dict, store: ContentAddressedStore | None = None):
        self.sources = dict(sources)
        self.engine = QueryEngine(store)
        self.engine.register("interface", self._interface_executor)
        self.engine.register("index", self._index_executor)
        self.engine.register("check", self._check_executor)
        self._index_sources: dict | None = None
        self._iface_cache: dict = {}
        self._index_result: QueryResult | None = None
        self._rev_sources: dict | None = None
        self._rev_results: dict | None = None

    def set_sources(self, sources: dict) -> None:
        self.sources = dict(sources)

    def set_source(self, path: str, text: str) -> None:
        self.sources[path] = text

    def remove_source(self, path: str) -> None:
        self.sources.pop(path, None)

    # -- executors: demand deps first, then resolve with canonical inputs --
    def _interface_executor(self, engine, key):
        path = key.args[0]
        source = self.sources[path]
        return engine.resolve(key, {"source": source},
                              lambda: interface_value(source))

    def _index_executor(self, engine, key):
        # Built once per corpus revision: demand only changed/added
        # files' interfaces vs the last indexed snapshot; unchanged
        # files contribute their cached interface result.  (The
        # per-round engine memo additionally ensures this executor
        # runs at most once per round however many checks demand it.)
        changed, removed = _source_diff(self.sources, self._index_sources)
        if (not changed and not removed and self._index_result is not None
                and not self._index_result.poisoned):
            engine.stats.hits += 1
            result = self._index_result
            return QueryResult(result.key, result.value, result.fingerprint,
                               False, None, True)

        results = {}
        for path in sorted(self.sources):
            if path in changed or path not in self._iface_cache:
                results[path] = engine.get(QueryKey("interface", (path,)))
            else:
                results[path] = self._iface_cache[path]

        def compute():
            ifaces = {p: (None if r.poisoned else r.value)
                      for p, r in results.items()}
            return _index_value(ifaces)

        inputs = {"interfaces": {p: results[p].fingerprint
                                  for p in sorted(results)}}
        result = engine.resolve(key, inputs, compute)
        if not result.poisoned:
            self._iface_cache = dict(results)
            self._index_sources = dict(self.sources)
            self._index_result = result
        return result

    def _check_executor(self, engine, key):
        path = key.args[0]
        index_result = engine.get(QueryKey("index"))
        # Reuse the own-interface result the index build just resolved
        # for this exact source text instead of re-demanding it through
        # the engine for every file: that re-demand ran a resolve +
        # fingerprint per file per round (99 of 100 were CAS hits on a
        # 1-file-edit round) even though the index executor had already
        # demanded only the changed files' interfaces.  `own` is only
        # consulted for its poison error, and the cached result for the
        # identical source text carries the identical value/error.
        # Fall back to a demand when no cached result matches the
        # current source (e.g. an index build that poisoned before
        # caching).
        source = self.sources[path]
        indexed_text = (self._index_sources.get(path)
                        if self._index_sources is not None else None)
        cached_own = self._iface_cache.get(path)
        if cached_own is not None and (indexed_text is source
                                       or indexed_text == source):
            own = cached_own
        else:
            own = engine.get(QueryKey("interface", (path,)))
        plan = _dep_plan(index_result.value, path)
        dep_results = {dep: engine.get(QueryKey("interface", (dep,)))
                       for dep in sorted(plan)}
        dep_stubs = {}
        for dep, names in plan.items():
            r = dep_results[dep]
            dep_stubs[dep] = {n: (r.value["stubs"].get(n) if not r.poisoned
                                  else None) for n in names}
        unresolved = _unresolved_refs(index_result.value, path)
        poisoned_files = index_result.value["poisoned_files"]

        def compute():
            return _check_value(
                self.sources[path], dep_stubs,
                own.error if own.poisoned else None,
                unresolved=unresolved, poisoned_files=poisoned_files)

        # Poison state is only an input for files with unresolved
        # references; including it globally would bust every check
        # whenever any file breaks.
        inputs = {"source": self.sources[path], "checker": CHECKER_VERSION,
                  "deps": {d: dep_results[d].fingerprint for d in sorted(plan)},
                  "unresolved": unresolved,
                  "poisoned_files": poisoned_files if unresolved else []}
        return engine.resolve(key, inputs, compute)

    def check_all(self) -> dict:
        """One rebuild round over the current sources: {path: FileResult}.

        Unchanged revision (same sources as the last completed round,
        no file poisoned): serve the cached results with zero engine
        demands.  A poisoned result disables this shortcut so poison
        replays remain visible in the engine stats.  Otherwise every
        file's `check` is demanded through the engine (CAS hits for
        the unchanged ones); the `index` those checks demand is
        built once for this revision, demanding only the changed
        files' interfaces.
        """
        self.engine.new_round()
        changed, removed = _source_diff(self.sources, self._rev_sources)
        if (not changed and not removed and self._rev_results is not None
                and set(self._rev_results) == set(self.sources)
                and all(r.status != "poisoned"
                        for r in self._rev_results.values())):
            return dict(self._rev_results)
        results = {p: _result_from_query(
            p, self.engine.get(QueryKey("check", (p,))))
            for p in sorted(self.sources)}
        self._rev_sources = dict(self.sources)
        self._rev_results = dict(results)
        return results


# ---------------------------------------------------------------- corpus
def make_corpus(seed: int = 0) -> dict:
    """Synthetic multi-file Nova corpus (deterministic given `seed`).

    Dependency edges (file -> files it references):

        mid1 -> base        mid2 -> mid1, base      leaf -> mid2
        side1 -> side       top -> leaf, side1      lone -> (none)

    Every fn is `i64 -> i64 !{}`, one per line, so text edits in the
    demo/tests stay surgical.
    """
    rng = random.Random(seed)
    c = [rng.randint(1, 9) for _ in range(8)]
    return {
        "base.nova": (
            f"pub fn base(x: i64) -> i64 !{{}} {{ x + {c[0]} }}\n"
            f"pub fn base2(x: i64) -> i64 !{{}} {{ x * {c[1]} }}\n"),
        "mid1.nova":
            f"pub fn mid1(x: i64) -> i64 !{{}} {{ base(x) + {c[2]} }}\n",
        "mid2.nova":
            f"pub fn mid2(x: i64) -> i64 !{{}} {{ mid1(x) + base2(x) + {c[3]} }}\n",
        "leaf.nova":
            f"pub fn leaf(x: i64) -> i64 !{{}} {{ mid2(x) * {c[4]} }}\n",
        "side.nova":
            f"pub fn side(x: i64) -> i64 !{{}} {{ x - {c[5]} }}\n",
        "side1.nova":
            f"pub fn side1(x: i64) -> i64 !{{}} {{ side(x) + {c[6]} }}\n",
        "top.nova":
            f"pub fn top(x: i64) -> i64 !{{}} {{ leaf(x) + side1(x) + {c[7]} }}\n",
        "lone.nova":
            "pub fn lone(x: i64) -> i64 !{} { x + 1 }\n",
    }


# ---------------------------------------------------------------- random edits
_DIGITS = re.compile(r"(?<![A-Za-z0-9_])\d+")   # not the `64` in i64
_FN_LINE = re.compile(
    r"pub fn (\w+)\(([^)]*)\) -> (i64|Bool) !\{([^}]*)\} \{ ([^}]*) \}")


def random_corpus_edit(sources: dict, rng: random.Random,
                       original: dict) -> tuple:
    """Apply one random edit; return (new_sources, description).

    Menu: body-constant tweak (signature-preserving), break/heal a
    parse error, rename a callee to a nonexistent name, toggle an
    effect set, flip a fn's return type i64<->Bool (body adjusted),
    add/remove an independent file, restore a file from `original`.
    Used by the equivalence tests and the demo; every edit is a plain
    source-text edit, so the incremental/clean equivalence check is
    meaningful for each.
    """
    out = dict(sources)
    paths = sorted(out)
    op = rng.randrange(8)
    path = rng.choice(paths)
    text = out[path]

    if op == 0:  # body-constant tweak
        hits = list(_DIGITS.finditer(text))
        if hits:
            m = rng.choice(hits)
            out[path] = text[:m.start()] + str(rng.randint(0, 99)) + text[m.end():]
            return out, f"body-constant tweak in {path}"
        return out, "no-op (no literal to tweak)"
    if op == 1:  # break parse
        out[path] = text + "pub fn broken( {\n"
        return out, f"appended broken decl to {path} (poison)"
    if op == 2:  # heal parse / tweak
        healed = text.replace("pub fn broken( {\n", "")
        out[path] = healed if healed != text else text
        return out, f"healed {path}" if healed != text else "no-op (nothing broken)"
    if op == 3:  # rename a callee to nonexistent
        m = _FN_LINE.search(text)
        calls = re.findall(r"\b([A-Za-z_]\w*)\(x\)", text)
        callees = [c for c in calls if c != "nosuch_fn"]
        if callees:
            callee = rng.choice(callees)
            out[path] = text.replace(f"{callee}(x)", "nosuch_fn(x)", 1)
            return out, f"renamed callee {callee} -> nosuch_fn in {path}"
        return out, "no-op (no callee to rename)"
    if op == 4:  # toggle effect set on first fn line
        if "!{}" in text:
            out[path] = text.replace("!{}", "!{IoWrite}", 1)
            return out, f"added IoWrite effect in {path}"
        if "!{IoWrite}" in text:
            out[path] = text.replace("!{IoWrite}", "!{}", 1)
            return out, f"removed IoWrite effect in {path}"
        return out, "no-op (no effect set to toggle)"
    if op == 5:  # flip a return type, body adjusted to stay primary-valid
        done = False
        for m in _FN_LINE.finditer(text):
            name, params, ret, effects, _body = m.groups()
            if ret == "i64":
                new = f"pub fn {name}({params}) -> Bool !{{{effects}}} {{ true }}"
            else:
                new = f"pub fn {name}({params}) -> i64 !{{{effects}}} {{ 0 }}"
            out[path] = text[:m.start()] + new + text[m.end():]
            done = True
            break
        return out, (f"flipped return type in {path}" if done
                     else "no-op (no flippable fn line)")
    if op == 6:  # add/remove an independent file
        if "extra.nova" in out:
            del out["extra.nova"]
            return out, "removed extra.nova"
        out["extra.nova"] = "pub fn extra(x: i64) -> i64 !{} { x + 3 }\n"
        return out, "added extra.nova"
    # op == 7: restore a file from the original corpus
    if path in original:
        out[path] = original[path]
        return out, f"restored {path} from original corpus"
    return out, "no-op (nothing to restore)"

"""Demand-driven query-graph engine with early cutoff and poison caching.

Model (a small salsa-style skeleton, single-threaded):

* A query is identified by a :class:`QueryKey` ``(kind, args)`` and is
  implemented by an executor registered for its kind.  Executors are
  *demand-driven*: to compute a query they first ``engine.get(dep)``
  every sub-query they need (recording those as dependencies), then
  declare their canonical inputs and call ``engine.resolve``.
* ``resolve`` computes ``input_fingerprint = sha256(canonical({kind,
  args, inputs}))`` (memoized per distinct value in `cas`, so equal
  inputs are hashed once, not once per demand) and consults, in
  order: the CAS poison map (same
  inputs failed before -> replay the failure, counted as a poison
  hit), then the CAS index (same inputs computed before -> serve the
  stored content-addressed result, counted as a hit), else it executes
  the compute thunk and stores result/poison under the fingerprint.
* Within one round a key is resolved only once: `get` serves repeat
  demands of the same key from a per-round memo (counted as hits /
  poison hits) without re-running the executor.  External inputs an
  executor reads are therefore assumed stable within a round;
  `new_round()` starts the next revision and drops the memo.
* Early cutoff: because a query's inputs are built from its
  dependencies' *output fingerprints* (not their source inputs), a
  dependency that recomputes to the same output fingerprint leaves
  every dependent's input fingerprint unchanged, so dependents serve
  from cache without executing.  A hit of that shape (previous memo
  for the key had the same input fingerprint, and at least one
  recorded dependency was computed this round) is counted as a
  *cutoff*.  ``engine.new_round()`` must be called at the start of a
  rebuild round; it resets the per-round computed set the cutoff
  test reads.

Executors must demand dependencies *before* calling ``resolve``
(``compute`` is a leaf; dependencies demanded inside it are not
recorded in the memo).  A dependency cycle raises
:class:`QueryCycleError` out of the outermost ``get``.

Poison: any exception escaping a compute thunk is formatted
(``"TypeName: message"``, or verbatim for :class:`PoisonedResult`),
stored in the CAS under the input fingerprint, and returned as a
poisoned :class:`QueryResult` instead of propagating.  Executors that
depend on a poisoned sub-query should raise ``PoisonedResult`` (or
``DependencyPoisoned``) inside their thunk so the dependent is
poisoned -- and cached as such -- rather than computing on garbage.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field

from .cas import ContentAddressedStore, fingerprint


class QueryCycleError(RuntimeError):
    """A query (transitively) demanded itself."""


class PoisonedResult(Exception):
    """Raise inside a compute thunk to poison-cache an exact error string.

    ``str(exc)`` is stored verbatim (no ``TypeName:`` prefix), which
    lets adapters preserve an underlying error's formatted string.
    """


class DependencyPoisoned(PoisonedResult):
    """A required sub-query is poisoned; this query cannot compute."""


def format_error(exc: BaseException) -> str:
    if isinstance(exc, PoisonedResult):
        return str(exc)
    return f"{type(exc).__name__}: {exc}"


@dataclass(frozen=True)
class QueryKey:
    kind: str
    args: tuple = ()          # tuple[str, ...]

    def __str__(self):
        return f"{self.kind}({', '.join(self.args)})" if self.args else self.kind


@dataclass
class QueryResult:
    key: QueryKey
    value: object = None      # canonicalizable result; None when poisoned
    fingerprint: str = ""     # output digest; the *input* fingerprint when poisoned
    poisoned: bool = False
    error: str | None = None  # formatted error when poisoned
    from_cache: bool = False  # served without executing the compute thunk


@dataclass
class _Memo:
    input_fingerprint: str
    output_digest: str | None
    deps: tuple
    poison_error: str | None


@dataclass
class Stats:
    """Monotonic counters; take ``snapshot()`` before a round and
    ``delta(before)`` after it for per-round counts."""
    demands: int = 0        # get() calls
    computed: int = 0       # compute-thunk executions (incl. ones that poisoned)
    hits: int = 0           # CAS index hits (no execution)
    poison_hits: int = 0    # CAS poison replays (no execution)
    poison_stores: int = 0  # computations that failed and were cached as poison
    cutoffs: int = 0        # hits where a dep recomputed but this input fp held
    computed_by_kind: Counter = field(default_factory=Counter)
    computed_keys: Counter = field(default_factory=Counter)  # str(QueryKey) -> count

    def snapshot(self) -> "Stats":
        return Stats(self.demands, self.computed, self.hits, self.poison_hits,
                     self.poison_stores, self.cutoffs,
                     Counter(self.computed_by_kind), Counter(self.computed_keys))

    def delta(self, before: "Stats") -> "Stats":
        def sub(counter, other):
            out = Counter()
            for k, v in counter.items():
                d = v - other.get(k, 0)
                if d:
                    out[k] = d
            return out
        return Stats(self.demands - before.demands,
                     self.computed - before.computed,
                     self.hits - before.hits,
                     self.poison_hits - before.poison_hits,
                     self.poison_stores - before.poison_stores,
                     self.cutoffs - before.cutoffs,
                     sub(self.computed_by_kind, before.computed_by_kind),
                     sub(self.computed_keys, before.computed_keys))


class QueryEngine:
    def __init__(self, store: ContentAddressedStore | None = None):
        self.store = store if store is not None else ContentAddressedStore()
        self._executors: dict[str, object] = {}
        self._memo: dict[QueryKey, _Memo] = {}
        self.stats = Stats()
        self._frames: list[list[QueryKey]] = []   # dep-recording stack
        self._visiting: set[QueryKey] = set()
        self._computed_this_round: set[QueryKey] = set()
        self._round_results: dict[QueryKey, QueryResult] = {}

    # -- registration / round bookkeeping --
    def register(self, kind: str, executor) -> None:
        """`executor(engine, key) -> QueryResult` (via `resolve`)."""
        self._executors[kind] = executor

    def new_round(self) -> None:
        """Reset per-round state. Call once at the start of a rebuild."""
        self._computed_this_round = set()
        self._round_results = {}

    def clear_memo(self) -> None:
        """Drop per-key memos; the CAS (index/blobs/poison) survives.

        Exists to demonstrate that hits come from content addressing,
        not from the memo: after clearing, an unchanged query is a CAS
        hit, not a cutoff.
        """
        self._memo.clear()
        self._round_results = {}

    @property
    def computed_this_round(self) -> frozenset:
        return frozenset(self._computed_this_round)

    # -- demand --
    def get(self, key: QueryKey) -> QueryResult:
        self.stats.demands += 1
        if key in self._visiting:
            raise QueryCycleError(f"query cycle through {key}")
        if self._frames:
            self._frames[-1].append(key)
        # Per-round memo: a key demanded again in the same round is
        # served without re-running its executor (this is what stops
        # a shared sub-query -- e.g. the corpus index, demanded by
        # every check -- from re-demanding all of *its* sub-queries
        # per demand, the old O(N^2) shape).  Counted like the CAS
        # hit it replaces.
        cached = self._round_results.get(key)
        if cached is not None:
            if cached.poisoned:
                self.stats.poison_hits += 1
            else:
                self.stats.hits += 1
            return QueryResult(cached.key, cached.value, cached.fingerprint,
                               cached.poisoned, cached.error, True)
        executor = self._executors.get(key.kind)
        if executor is None:
            raise KeyError(f"no executor registered for query kind {key.kind!r}")
        self._visiting.add(key)
        self._frames.append([])
        try:
            result = executor(self, key)
        finally:
            self._frames.pop()
            self._visiting.discard(key)
        self._round_results[key] = result
        return result

    def resolve(self, key: QueryKey, inputs, compute) -> QueryResult:
        """Serve `key` from cache if `inputs` are unchanged, else compute.

        `compute` is a zero-arg thunk returning a canonicalizable
        value; it runs only on a CAS miss.  Dependencies must already
        have been demanded via `get` during this executor's prologue.
        """
        if not self._frames:
            raise RuntimeError("resolve() called outside an executor frame")
        deps = tuple(dict.fromkeys(self._frames[-1]))
        input_fp = fingerprint({"kind": key.kind, "args": list(key.args),
                                "inputs": inputs})
        prev = self._memo.get(key)

        poison = self.store.poison_for(input_fp)
        if poison is not None:
            self.stats.poison_hits += 1
            self._memo[key] = _Memo(input_fp, None, deps, poison)
            return QueryResult(key, None, input_fp, True, poison, True)

        digest = self.store.lookup(input_fp)
        if digest is not None:
            self.stats.hits += 1
            if (prev is not None and prev.input_fingerprint == input_fp
                    and any(d in self._computed_this_round for d in deps)):
                self.stats.cutoffs += 1
            self._memo[key] = _Memo(input_fp, digest, deps, None)
            return QueryResult(key, self.store.get(digest), digest,
                               False, None, True)

        self.stats.computed += 1
        self.stats.computed_by_kind[key.kind] += 1
        self.stats.computed_keys[str(key)] += 1
        self._computed_this_round.add(key)
        try:
            value = compute()
        except Exception as exc:  # poison caching: failures are results too
            error = format_error(exc)
            self.store.put_poison(input_fp, error)
            self.stats.poison_stores += 1
            self._memo[key] = _Memo(input_fp, None, deps, error)
            return QueryResult(key, None, input_fp, True, error, False)
        digest = self.store.put(value)
        self.store.link(input_fp, digest)
        self._memo[key] = _Memo(input_fp, digest, deps, None)
        return QueryResult(key, value, digest, False, None, False)

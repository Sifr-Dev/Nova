"""Content-addressed store (CAS) for the incremental query graph.

Canonicalization is the contract everything else keys on: a value is
encoded as deterministic JSON (sorted dict keys, compact separators,
UTF-8) with explicit type tags for tuple/set/dict so that ``(1, 2)``,
``[1, 2]`` and ``{1, 2}`` never collide.  The SHA-256 of those bytes is
the content address.  Floats are rejected: their text form is not a
canonicalization this skeleton wants to defend.

The store holds two maps:

* ``_blobs``: output digest -> canonical bytes of a query result value.
  Identical results from different queries/rounds share one entry --
  that sharing is what makes the cache content-addressed rather than
  merely keyed.
* ``_index``: input fingerprint -> output digest.  A query's input
  fingerprint is ``sha256(canonical({kind, args, inputs}))`` (see
  ``engine.QueryEngine.resolve``); a hit here means "these exact
  canonical inputs were computed before", regardless of which logical
  query key produced them.
* ``_poison``: input fingerprint -> formatted error string.  Poison
  caching: a failing computation is remembered under its input
  fingerprint, so re-demanding the same inputs replays the failure
  instead of re-executing (and re-raising through) the computation.

In-memory only (skeleton scope); ``put``/``get`` are the seam where a
disk-backed CAS would go.  Single-threaded, like the rest of the
package.
"""
from __future__ import annotations

import hashlib
import json


def _encode(value):
    # bool must precede int: bool is an int subclass in Python.
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, tuple):
        return {"$t": [_encode(v) for v in value]}
    if isinstance(value, list):
        return [_encode(v) for v in value]
    if isinstance(value, (set, frozenset)):
        items = sorted((_encode(v) for v in value),
                       key=lambda e: json.dumps(e, sort_keys=True,
                                                ensure_ascii=False))
        return {"$s": items}
    if isinstance(value, dict):
        out = {}
        for k in value:
            if not isinstance(k, str):
                raise TypeError(
                    f"canonical dict keys must be str, got {type(k).__name__}")
            out[k] = _encode(value[k])
        return {"$d": out}
    raise TypeError(
        f"value of type {type(value).__name__} is not canonicalizable "
        "(allowed: None/bool/int/str/list/tuple/set/frozenset/dict[str, ...])")


def _decode(node):
    if isinstance(node, list):
        return [_decode(v) for v in node]
    if isinstance(node, dict):
        if set(node) == {"$t"}:
            return tuple(_decode(v) for v in node["$t"])
        if set(node) == {"$s"}:
            return {_decode(v) for v in node["$s"]}
        if set(node) == {"$d"}:
            return {k: _decode(v) for k, v in node["$d"].items()}
        return {k: _decode(v) for k, v in node.items()}
    return node


def canonical_bytes(value) -> bytes:
    """Deterministic bytes for a canonicalizable value."""
    return json.dumps(_encode(value), sort_keys=True,
                      separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def canonical_value(data: bytes):
    """Inverse of :func:`canonical_bytes`."""
    return _decode(json.loads(data.decode("utf-8")))


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _freeze(value):
    """Hashable snapshot of a canonicalizable value, shape-tagged so
    that ``(1, 2)``, ``[1, 2]`` and ``{1, 2}`` stay distinct (mirroring
    the tags in :func:`_encode`).  Used as the memo key for
    :func:`fingerprint`: freezing traverses the value once, after
    which repeated fingerprints of equal values cost a dict lookup
    instead of a fresh JSON encode + SHA-256.
    """
    if value is None:
        return ("n", None)
    if isinstance(value, bool):  # before int: bool is an int subclass
        return ("b", value)
    if isinstance(value, (int, str)):
        return (type(value).__name__, value)
    if isinstance(value, tuple):
        return ("t", tuple(_freeze(v) for v in value))
    if isinstance(value, list):
        return ("l", tuple(_freeze(v) for v in value))
    if isinstance(value, (set, frozenset)):
        return ("s", frozenset(_freeze(v) for v in value))
    if isinstance(value, dict):
        out = []
        for k in value:
            if not isinstance(k, str):
                raise TypeError(
                    f"canonical dict keys must be str, got {type(k).__name__}")
            out.append((k, _freeze(value[k])))
        return ("d", frozenset(out))
    raise TypeError(
        f"value of type {type(value).__name__} is not canonicalizable "
        "(allowed: None/bool/int/str/list/tuple/set/frozenset/dict[str, ...])")


# Bounded memo: query inputs repeat enormously across demands/rounds
# (same source texts, same dependency fingerprints), so hashing each
# distinct value once removes the per-demand SHA-256.  The bound
# keeps the memo from becoming an unbounded second store.
_FINGERPRINT_CACHE: dict = {}
_FINGERPRINT_CACHE_LIMIT = 262144


def fingerprint(value) -> str:
    """SHA-256 of the canonical encoding of `value` (64 hex chars).

    Memoized per distinct value (hash once): equal values -- the same
    source text, the same input dict -- fingerprint from the cache
    instead of re-encoding and re-hashing on every demand.
    """
    key = _freeze(value)
    digest = _FINGERPRINT_CACHE.get(key)
    if digest is None:
        digest = sha256_hex(canonical_bytes(value))
        if len(_FINGERPRINT_CACHE) >= _FINGERPRINT_CACHE_LIMIT:
            _FINGERPRINT_CACHE.clear()
        _FINGERPRINT_CACHE[key] = digest
    return digest


_MISSING = object()


class ContentAddressedStore:
    """Digest-addressed result blobs plus input->output and poison maps."""

    def __init__(self):
        self._blobs: dict[str, bytes] = {}
        self._decoded: dict[str, object] = {}
        self._index: dict[str, str] = {}
        self._poison: dict[str, str] = {}

    # -- result blobs --
    def put(self, value) -> str:
        """Store `value`; return its content digest (its fingerprint).

        The digest comes from the memoized :func:`fingerprint`, so
        storing an equal value again costs no re-encode/re-hash.
        """
        digest = fingerprint(value)
        if digest not in self._blobs:
            self._blobs[digest] = canonical_bytes(value)
        self._decoded.setdefault(digest, value)
        return digest

    def get(self, digest: str):
        """Decoded value for `digest`, or None if absent.

        Decoded values are memoized per digest (the JSON decode was
        the dominant per-demand cost: every repeated demand used to
        re-decode the whole result).  The returned object is shared
        between calls -- canonical query values are treated as
        immutable throughout this package, and callers must not
        mutate them.
        """
        if digest in self._decoded:
            return self._decoded[digest]
        data = self._blobs.get(digest)
        if data is None:
            return None
        value = canonical_value(data)
        self._decoded[digest] = value
        return value

    def has(self, digest: str) -> bool:
        return digest in self._blobs

    # -- input fingerprint -> output digest --
    def link(self, input_fingerprint: str, output_digest: str) -> None:
        self._index[input_fingerprint] = output_digest

    def lookup(self, input_fingerprint: str):
        return self._index.get(input_fingerprint)

    # -- poison cache (keyed by input fingerprint) --
    def put_poison(self, input_fingerprint: str, error: str) -> None:
        self._poison.setdefault(input_fingerprint, error)

    def poison_for(self, input_fingerprint: str):
        return self._poison.get(input_fingerprint)

    # -- sizes (honest introspection for reports/tests) --
    @property
    def blob_count(self) -> int:
        return len(self._blobs)

    @property
    def index_count(self) -> int:
        return len(self._index)

    @property
    def poison_count(self) -> int:
        return len(self._poison)

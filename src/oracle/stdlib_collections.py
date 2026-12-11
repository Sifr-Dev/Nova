"""Python oracle-host collections: Vec / Map / Set / BTreeMap / BTreeSet.

This module is *host* code for the Nova oracle, not Nova source.  The
oracle language subset has no collection syntax yet (no literals, method
calls, or indexing -- see README.md "Non-goals"), so nothing here is wired
into the parser/interpreter.  These classes pin, in Python, the runtime
value semantics a future interpreter integration should reuse, following
stdlib/collections.md + error.md + spec/flow.md (FL-OPT) where they speak,
and making an explicit host choice where the Nova skeleton is silent
(HashMap/HashSet are deferred there -- "no signatures proposed").

Value model (same as interpreter.py): ints are checked i64, bool is *not*
int (``True`` is a different value from ``1``), plus Str, Unit (Python
``None``), Option (``Some`` / ``NONE`` below), and nested collections.
Unsupported Python values (float, list, dict, ...) are rejected with a
Trap("type", ...) instead of being silently coerced.

Trap vs Option -- the core distinction (pinned by tests):

  ================  ============================  ========================
  op                absent / out-of-range         wrong type
  ================  ============================  ========================
  Vec.get(i)        NONE (Option)                 Trap("type"/"overflow")
  Vec[i]  (bare)    Trap("index-out-of-bounds")   Trap("type")
  Vec.pop()         NONE on empty (never traps)   n/a
  Vec.push(x)       n/a -- returns Unit (None)    Trap("type") on bad value
  Map.get(k)        NONE                          Trap("type")
  Map[k]  (bare)    Trap("missing-key")           Trap("type")
  Map.remove(k)     NONE                          Trap("type")
  Set.remove(x)     NONE                          Trap("type")
  Option.unwrap()   Trap("none-unwrap") on NONE   n/a
  ================  ============================  ========================

Rationale, from the Nova skeleton: ``Vec::get`` is the checked accessor
(collections.md declares it ``Result<T, IndexError>``; the oracle host has
no Result yet, so its checked form returns Option -- absence, not an
error), while bare indexing traps and is *never* IndexError (error.md:
"Traps ... are never Results"; IX-OPS: out-of-range is a panic/trap).
``Vec::pop`` is declared ``-> Option<T>``, so empty-pop is NONE.
``push`` is declared ``Result<Unit, AllocError>`` in Nova, but the Python
host models no allocation failure, so host ``push`` returns Unit and
documented Err(AllocError) has no host analogue.

Ordering:

  * Vec: push/index order (iteration is index order, IX-OPS).
  * BTreeMap / BTreeSet: **sorted by key** (int numeric, Str
    lexicographic, bool False<True), deterministically and *independent
    of insertion order*.  Inserting the same pairs in any order yields
    the same iteration.  That determinism across runs/implementations is
    the point of a BTree; it differs from HashMap below.
  * HashMap / HashSet: iteration order is **unspecified**.  Callers must
    not assume insertion order, sorted order, or stability across runs
    or implementations; only content (keys/values/pairs as a set) is
    pinned.  (CPython dicts happen to retain insertion order today;
    this module deliberately does not promise it.)  ``Map``/``Set`` are
    aliases for the Hash flavours.  Tests therefore compare Hash
    contents order-insensitively, and BTree contents order-sensitively.

Keys: maps/sets accept i64, bool, or Str keys only, homogeneous per
collection (Nova ``K`` is one type; a mismatched key type is a type Trap,
mirroring the interpreter's mixed-type operand traps, and bool keys are
distinct from int keys).  The established key type resets when the
collection becomes empty.  Values/elements may be heterogeneous in the
host (the real checker would enforce one ``T`` statically).

All domain errors raise ``Trap`` (exit 101), never Python IndexError /
KeyError: kinds are "type", "overflow" (outside i64), "capacity",
"index-out-of-bounds", "missing-key", "none-unwrap".
"""
from __future__ import annotations
from collections.abc import Mapping

from .interpreter import Trap
from .parser import I64_MAX, I64_MIN

__all__ = [
    "Some", "NONE", "Option", "some", "is_some", "is_none",
    "Vec", "vec_with_capacity",
    "HashMap", "Map", "HashSet", "Set",
    "BTreeMap", "BTreeSet", "BTree",
]

# -- small helpers (value model shared with interpreter.py) -----------------

def _is_int(v): return type(v) is int
def _is_bool(v): return type(v) is bool


def _typename(v) -> str:
    if _is_bool(v): return "bool"
    if _is_int(v): return "i64"
    if type(v) is str: return "Str"
    if v is None: return "Unit"
    return type(v).__name__


def _check_i64(v, what):
    if v < I64_MIN or v > I64_MAX:
        raise Trap("overflow", f"{what} {v} is outside the i64 range")
    return v


def _require_i64(v, what):
    """An index/capacity/length: int (not bool) within i64, else Trap."""
    if not _is_int(v):
        raise Trap("type", f"{what} must be i64, got {_typename(v)}")
    return _check_i64(v, what)


def _validate_value(v, what="value"):
    """Reject Python values with no oracle representation (Trap type)."""
    if v is None or _is_bool(v) or type(v) is str:
        return v
    if _is_int(v):
        return _check_i64(v, what)
    if isinstance(v, (_NoneOption, Some)):
        if isinstance(v, Some):
            _validate_value(v.value, what)
        return v
    if isinstance(v, (Vec, _BaseMap, _BaseSet)):
        return v
    raise Trap("type", f"{what} of Python type {type(v).__name__} is not an "
                       "oracle value (expected i64/bool/Str/Unit/Option/collection)")


def _values_equal(a, b) -> bool:
    """Type-strict equality: bool 1 != int 1; collections compare deeply."""
    if type(a) is not type(b):
        return False
    if isinstance(a, _NoneOption):
        return True
    return a == b


# -- Option: Some(v) | NONE (FL-OPT: no null; NONE is a value, not None) ----

class Some:
    """The present variant of Option.  ``Some(v).value`` is the payload."""
    __slots__ = ("value",)

    def __init__(self, value):
        _validate_value(value, "Option payload")
        self.value = value

    def is_some(self): return True
    def is_none(self): return False
    def unwrap(self): return self.value
    def unwrap_or(self, _fallback): return self.value

    def __eq__(self, other):
        return type(other) is Some and _values_equal(self.value, other.value)

    def __hash__(self):
        # Hashable for scalar payloads; unhashable payloads (e.g. a Vec)
        # raise TypeError from the underlying hash, as Python requires.
        return hash((_typename(self.value), self.value))

    def __bool__(self): return True
    def __repr__(self): return f"Some({self.value!r})"


class _NoneOption:
    """Singleton type of NONE, the absent Option.  Distinct from None."""
    _instance = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def is_some(self): return False
    def is_none(self): return True

    def unwrap(self):
        raise Trap("none-unwrap", "unwrap of None (no payload)")

    def unwrap_or(self, fallback): return fallback

    def __eq__(self, other): return isinstance(other, _NoneOption)
    def __hash__(self): return hash(_NoneOption)
    def __bool__(self): return False
    def __repr__(self): return "NONE"


NONE = _NoneOption()
Option = (Some, _NoneOption)  # isinstance alias: an Option is Some or NONE


def some(v): return Some(v)
def is_some(o): return isinstance(o, (Some, _NoneOption)) and o.is_some()
def is_none(o): return isinstance(o, (Some, _NoneOption)) and o.is_none()


# -- Vec ---------------------------------------------------------------------

class Vec:
    """Owned contiguous sequence.  Iteration/index order = push order.

    Header semantics: collections.md ``Vec<T>`` (move-non-Copy there;
    host objects are shared references, so construction copies the
    *container* -- mutating the source iterable afterwards cannot affect
    the Vec -- but elements are shared, shallow, as oracle scalars are
    immutable).  Bare ``v[i]``/``v[i]=x`` trap out of bounds (see module
    table); use ``get`` for the checked, non-trapping form.
    """

    def __init__(self, iterable=(), *, capacity=None):
        if capacity is not None:
            _require_i64(capacity, "capacity")
            if capacity < 0:
                raise Trap("capacity", f"capacity must be >= 0, got {capacity}")
            # Host-only hint: Python lists need no preallocation and the
            # Nova vec_with_capacity Result/AllocError is not modelled.
            # Capacity never affects len or contents (tested).
        if isinstance(iterable, (str, bytes)):
            raise Trap("type", "Vec source must be an iterable of values, "
                               "not a Str (chars are a separate iteration)")
        if isinstance(iterable, Vec):
            iterable = iterable._items
        try:
            items = list(iterable)
        except TypeError:
            raise Trap("type", f"Vec source {type(iterable).__name__} is not iterable") from None
        for x in items:
            _validate_value(x, "Vec element")
        self._items = items

    @classmethod
    def with_capacity(cls, capacity):
        """Empty Vec with a validated capacity hint (len stays 0)."""
        return cls(capacity=capacity)

    # mutation
    def push(self, x):
        """Append x; returns Unit (None).  Never traps for absence."""
        _validate_value(x, "Vec element")
        self._items.append(x)
        return None

    def pop(self):
        """Remove+return last element as Option; NONE (no trap) if empty."""
        if not self._items:
            return NONE
        return Some(self._items.pop())

    def clear(self):
        self._items.clear()
        return None

    # access: get -> Option (never traps for OOB); [] -> element (traps)
    def _index(self, i, what="Vec index"):
        return _require_i64(i, what)

    def get(self, i):
        """Checked access: Some(elem) if in bounds, else NONE. No trap
        for any in-i64-range integer index, including negative (no
        Python negative wrap-around).  Non-int / out-of-i64 traps."""
        i = self._index(i)
        if 0 <= i < len(self._items):
            return Some(self._items[i])
        return NONE

    def __getitem__(self, i):
        i = self._index(i)
        if not 0 <= i < len(self._items):
            raise Trap("index-out-of-bounds",
                       f"index {i} out of bounds (length {len(self._items)})")
        return self._items[i]

    def __setitem__(self, i, x):
        i = self._index(i)
        _validate_value(x, "Vec element")
        if not 0 <= i < len(self._items):
            raise Trap("index-out-of-bounds",
                       f"index {i} out of bounds (length {len(self._items)})")
        self._items[i] = x

    def first(self): return Some(self._items[0]) if self._items else NONE
    def last(self): return Some(self._items[-1]) if self._items else NONE
    def is_empty(self): return not self._items
    def to_list(self): return list(self._items)  # copy; mutating it is safe

    def __len__(self): return len(self._items)
    def __iter__(self): return iter(self.to_list())  # snapshot, index order
    def __contains__(self, x):
        return any(_values_equal(x, e) for e in self._items)

    def __eq__(self, other):
        if type(other) is not Vec:
            return NotImplemented
        return len(self._items) == len(other._items) and all(
            _values_equal(a, b) for a, b in zip(self._items, other._items))

    def __repr__(self): return f"Vec({self._items!r})"  # host repr, not Display


def vec_with_capacity(capacity):
    """Host analogue of collections.nova's stub: an empty Vec.  The Nova
    form returns Result<_, AllocError>; no allocation failure is modelled
    here, so only a validated hint (negative/non-i64 capacity traps)."""
    return Vec.with_capacity(capacity)


# -- keys --------------------------------------------------------------------

def _key_tag(key):
    if _is_bool(key): return "bool"
    if _is_int(key):
        _check_i64(key, "key")
        return "i64"
    if type(key) is str: return "Str"
    raise Trap("type", f"map/set key must be i64, bool, or Str, got {_typename(key)}")


def _canonical_key(key):
    # (tag, value): True and 1 are different keys even though Python
    # hashes/equals them alike -- the tag makes oracle types distinct.
    return (_key_tag(key), key)


# -- Maps ---------------------------------------------------------------------

class _BaseMap:
    """Shared Map logic; subclasses differ only in iteration order."""
    _ordered = False  # HashMap: unspecified.  BTreeMap: sorted by key.

    def __init__(self, pairs=()):
        self._data = {}       # canonical key -> (key, value)
        self._key_tag = None  # established key type; None while empty
        if isinstance(pairs, _BaseMap):
            pairs = pairs.items()
        elif isinstance(pairs, Mapping):
            pairs = list(pairs.items())
        elif isinstance(pairs, (str, bytes)):
            raise Trap("type", "Map source must be (key, value) pairs, not a Str")
        else:
            try:
                pairs = list(pairs)
            except TypeError:
                raise Trap("type", f"Map source {type(pairs).__name__} is not iterable") from None
        for pair in pairs:
            try:
                k, v = pair
            except (TypeError, ValueError):
                raise Trap("type", f"Map entry {pair!r} is not a (key, value) pair") from None
            self.insert(k, v)  # duplicate keys: last wins (host choice)

    # -- key discipline --
    def _checked_key(self, key):
        canon = _canonical_key(key)
        if self._key_tag is not None and canon[0] != self._key_tag:
            raise Trap("type", f"key type {canon[0]} does not match this "
                               f"map's key type {self._key_tag}")
        return canon

    def _maybe_reset_tag(self):
        if not self._data:
            self._key_tag = None

    # -- core API: insert/get/remove return Option; bare [] traps --
    def insert(self, key, value):
        """Put key->value; returns Some(old value) or NONE if newly added."""
        canon = self._checked_key(key)
        _validate_value(value, "Map value")
        if self._key_tag is None:
            self._key_tag = canon[0]
        old = self._data.get(canon)
        self._data[canon] = (key, value)
        return NONE if old is None else Some(old[1])

    def put(self, key, value):  # dict-style alias
        return self.insert(key, value)

    def get(self, key):
        """Some(value) if present, else NONE. Never traps for absence."""
        entry = self._data.get(self._checked_key(key))
        return NONE if entry is None else Some(entry[1])

    def remove(self, key):
        """Remove key; Some(old value) if present, else NONE (no trap)."""
        canon = self._checked_key(key)
        entry = self._data.pop(canon, None)
        if entry is None:
            return NONE
        self._maybe_reset_tag()
        return Some(entry[1])

    def pop(self, key):  # dict-style alias for remove
        return self.remove(key)

    def __getitem__(self, key):
        entry = self._data.get(self._checked_key(key))
        if entry is None:
            raise Trap("missing-key", f"no value for key {key!r}")
        return entry[1]

    def __setitem__(self, key, value):
        self.insert(key, value)

    def __delitem__(self, key):
        canon = self._checked_key(key)
        if canon not in self._data:
            raise Trap("missing-key", f"no value for key {key!r}")
        del self._data[canon]
        self._maybe_reset_tag()

    def contains(self, key):
        return self._checked_key(key) in self._data

    def __contains__(self, key):
        return self.contains(key)

    def clear(self):
        self._data.clear()
        self._key_tag = None
        return None

    def is_empty(self): return not self._data
    def __len__(self): return len(self._data)

    # -- order-sensitive views --
    def _ordered_entries(self):
        entries = list(self._data.values())
        if self._ordered:
            # Homogeneous key tag (enforced above) makes this total:
            # i64 numeric / Str lexicographic / bool False<True.
            entries.sort(key=lambda kv: kv[0])
        return entries

    def keys(self): return [k for k, _ in self._ordered_entries()]
    def values(self): return [v for _, v in self._ordered_entries()]
    def items(self): return [(k, v) for k, v in self._ordered_entries()]
    def __iter__(self): return iter(self.keys())

    def __eq__(self, other):
        if type(other) is not type(self):
            return NotImplemented
        if self._data.keys() != other._data.keys():
            return False
        return all(_values_equal(v, other._data[c][1])
                   for c, (_, v) in self._data.items())

    def __repr__(self):
        return f"{type(self).__name__}({self.items()!r})"


class HashMap(_BaseMap):
    """Key->value map with **unspecified** iteration order (see module
    docstring).  Content is pinned; order is not -- never rely on it."""
    _ordered = False


class BTreeMap(_BaseMap):
    """Key->value map iterating in ascending key order, independent of
    insertion order.  Same trap/Option rules as HashMap; only order
    differs."""
    _ordered = True


Map = HashMap   # unqualified name from the task; flavour = Hash (unspecified order)
BTree = BTreeMap


# -- Sets ---------------------------------------------------------------------

class _BaseSet:
    """Shared Set logic; subclasses differ only in iteration order."""
    _ordered = False

    def __init__(self, iterable=()):
        self._data = {}       # canonical key -> key
        self._key_tag = None
        if isinstance(iterable, _BaseSet):
            iterable = iterable.to_list()
        elif isinstance(iterable, (str, bytes)):
            raise Trap("type", "Set source must be an iterable of keys, not a Str")
        else:
            try:
                iterable = list(iterable)
            except TypeError:
                raise Trap("type", f"Set source {type(iterable).__name__} is not iterable") from None
        for x in iterable:
            self.add(x)  # duplicates collapse (host choice, dict/set-like)

    def _checked_key(self, key):
        canon = _canonical_key(key)
        if self._key_tag is not None and canon[0] != self._key_tag:
            raise Trap("type", f"key type {canon[0]} does not match this "
                               f"set's key type {self._key_tag}")
        return canon

    def add(self, x):
        """Insert x; True if newly present, False if already there."""
        canon = self._checked_key(x)
        if canon in self._data:
            return False
        if self._key_tag is None:
            self._key_tag = canon[0]
        self._data[canon] = x
        return True

    def insert(self, x):  # Rust-style alias
        return self.add(x)

    def remove(self, x):
        """Remove x; Some(x) if it was present, else NONE (no trap)."""
        canon = self._checked_key(x)
        if canon not in self._data:
            return NONE
        del self._data[canon]
        if not self._data:
            self._key_tag = None
        return Some(x)

    def discard(self, x):
        """Remove x if present; True iff something was removed."""
        return self.remove(x) is not NONE

    def contains(self, x):
        return self._checked_key(x) in self._data

    def __contains__(self, x):
        return self.contains(x)

    def clear(self):
        self._data.clear()
        self._key_tag = None
        return None

    def is_empty(self): return not self._data
    def __len__(self): return len(self._data)

    def _ordered_keys(self):
        keys = list(self._data.values())
        if self._ordered:
            keys.sort()
        return keys

    def to_list(self): return self._ordered_keys()
    def __iter__(self): return iter(self._ordered_keys())

    def __eq__(self, other):
        if type(other) is not type(self):
            return NotImplemented
        return self._data.keys() == other._data.keys()

    def __repr__(self):
        return f"{type(self).__name__}({self._ordered_keys()!r})"


class HashSet(_BaseSet):
    """Set with **unspecified** iteration order (see module docstring)."""
    _ordered = False


class BTreeSet(_BaseSet):
    """Set iterating in ascending order, independent of insertion order."""
    _ordered = True


Set = HashSet  # unqualified name from the task; flavour = Hash

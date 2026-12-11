"""Tests for oracle.stdlib_collections (Python host helpers, not Nova source).

Pins: Vec push/pop/get trap-vs-Option, BTree sorted (insertion-order-
independent) iteration, HashMap/HashSet unspecified order (content only).

Run from <Nova>/:
    python3 -m unittest discover -s src/oracle/tests -v
"""
import sys
import unittest
from pathlib import Path

ORACLE_DIR = Path(__file__).resolve().parents[1]      # src/oracle/
SRC_DIR = ORACLE_DIR.parent                           # src/
sys.path.insert(0, str(SRC_DIR))

from oracle.interpreter import Trap  # noqa: E402
from oracle.stdlib_collections import (  # noqa: E402
    NONE, BTree, BTreeMap, BTreeSet, HashMap, HashSet, Map, Set, Some, Vec,
    is_none, is_some, some, vec_with_capacity,
)

__all__ = ["TestOption", "TestVec", "TestHashMap", "TestBTreeMap",
           "TestSets"]


def trap_of(fn, kind=None):
    """Run fn(); require a Trap (exit 101), optionally of `kind`."""
    try:
        fn()
    except Trap as t:
        if kind is not None:
            assert t.kind == kind, f"expected trap kind {kind!r}, got {t.kind!r}: {t}"
        assert t.exit_code == 101
        return t
    raise AssertionError(f"expected Trap({kind}), none raised")


class TestOption(unittest.TestCase):
    def test_some_none_discriminants(self):
        self.assertEqual(Some(3).unwrap(), 3)
        self.assertTrue(Some(3).is_some() and not Some(3).is_none())
        self.assertTrue(NONE.is_none() and not NONE.is_some())
        self.assertFalse(bool(NONE))
        self.assertTrue(bool(Some(0)))

    def test_unwrap_none_traps_unwrap_or_is_total(self):
        trap_of(lambda: NONE.unwrap(), "none-unwrap")
        self.assertEqual(NONE.unwrap_or(9), 9)
        self.assertEqual(Some(1).unwrap_or(9), 1)

    def test_none_is_not_python_none_and_some_is_type_strict(self):
        self.assertIsNot(NONE, None)
        self.assertNotEqual(Some(True), Some(1))   # bool is not i64
        self.assertEqual(some("a"), Some("a"))
        self.assertTrue(is_some(Some(1)) and is_none(NONE))
        self.assertFalse(is_some(None) or is_none(None))


class TestVec(unittest.TestCase):
    def test_push_pop_lifo_then_none_never_traps(self):
        v = Vec()
        self.assertIs(v.pop(), NONE)              # empty pop: Option, no trap
        self.assertIsNone(v.push(10))             # push returns Unit
        v.push(20); v.push(30)
        self.assertEqual(len(v), 3)
        self.assertEqual(v.pop(), Some(30))
        self.assertEqual(v.pop(), Some(20))
        self.assertEqual(v.pop(), Some(10))
        self.assertIs(v.pop(), NONE)
        self.assertIs(v.pop(), NONE)              # repeated empty pop stays NONE

    def test_get_is_option_bare_index_traps(self):
        v = Vec([10, 20, 30])
        self.assertEqual(v.get(0), Some(10))
        self.assertEqual(v.get(2), Some(30))
        self.assertIs(v.get(3), NONE)             # checked: absence, no trap
        self.assertIs(v.get(-1), NONE)            # no Python negative wrap
        self.assertIs(Vec().get(0), NONE)
        self.assertEqual(v[1], 20)
        t = trap_of(lambda: v[3], "index-out-of-bounds")
        self.assertIn("index 3", t.message)
        self.assertIn("length 3", t.message)      # mirrors IndexError.OutOfBounds(i, len)
        trap_of(lambda: v[-1], "index-out-of-bounds")
        trap_of(lambda: Vec()[0], "index-out-of-bounds")

    def test_setitem_traps_oob_and_bad_index_types_trap_type(self):
        v = Vec([1, 2])
        v[0] = 99
        self.assertEqual(v.to_list(), [99, 2])
        trap_of(lambda: v.__setitem__(2, 3), "index-out-of-bounds")
        trap_of(lambda: v.__setitem__(-1, 3), "index-out-of-bounds")
        for bad in (True, "0", 1.0, None):
            trap_of(lambda b=bad: v.get(b), "type")       # bool is not i64
            trap_of(lambda b=bad: v[b], "type")
        trap_of(lambda: v.get(2**63), "overflow")         # outside i64

    def test_first_last_clear_len_iteration(self):
        v = Vec()
        self.assertIs(v.first(), NONE)
        self.assertIs(v.last(), NONE)
        self.assertTrue(v.is_empty())
        v.push("b"); v.push("a")                  # Vec keeps push order...
        self.assertEqual(list(v), ["b", "a"])     # ...index order, not sorted
        self.assertEqual((v.first(), v.last()), (Some("b"), Some("a")))
        v.clear()
        self.assertEqual((len(v), v.is_empty()), (0, True))
        self.assertIs(v.pop(), NONE)

    def test_constructor_copies_and_to_list_copies(self):
        src = [1, 2]
        v = Vec(src)
        src.append(3)
        self.assertEqual(v.to_list(), [1, 2])     # source mutation: no leak
        out = v.to_list()
        out.append(4)
        self.assertEqual(len(v), 2)               # returned list: no leak back
        self.assertEqual(Vec(v), Vec([1, 2]))     # Vec(Vec) copies

    def test_with_capacity_is_hint_only(self):
        v = vec_with_capacity(3)
        self.assertEqual(len(v), 0)
        v.push(1)
        self.assertEqual(v.to_list(), [1])
        self.assertEqual(Vec.with_capacity(0).to_list(), [])
        trap_of(lambda: Vec.with_capacity(-1), "capacity")
        trap_of(lambda: Vec.with_capacity(True), "type")
        trap_of(lambda: Vec.with_capacity(2**63), "overflow")

    def test_equality_is_type_strict_and_contains_agrees(self):
        self.assertEqual(Vec([1, True]), Vec([1, True]))
        self.assertNotEqual(Vec([1]), Vec([True]))    # 1 != true (oracle types)
        self.assertNotEqual(Vec([1, 2]), Vec([2, 1])) # order matters
        self.assertNotEqual(Vec([1]), [1])            # Vec != Python list
        self.assertIn(True, Vec([1, True]))
        self.assertNotIn(True, Vec([1]))              # int 1 is not bool true here

    def test_bad_values_trap_not_coerce(self):
        trap_of(lambda: Vec([1.5]), "type")           # no float in oracle values
        trap_of(lambda: Vec([[1]]), "type")           # no Python list elements
        trap_of(lambda: Vec().push(object()), "type")
        trap_of(lambda: Vec([2**63]), "overflow")     # i64 checked on host too
        trap_of(lambda: Vec("ab"), "type")            # Str is not a Vec source


class TestHashMap(unittest.TestCase):
    def test_get_insert_remove_are_option_bare_access_traps(self):
        m = HashMap()
        self.assertIs(m.get("k"), NONE)               # absence: NONE, no trap
        self.assertIs(m.insert("k", 1), NONE)         # new key: no old value
        self.assertEqual(m.insert("k", 2), Some(1))   # overwrite returns old
        self.assertEqual(len(m), 1)
        self.assertEqual(m.get("k"), Some(2))
        self.assertEqual(m["k"], 2)
        self.assertEqual(m.remove("k"), Some(2))
        self.assertIs(m.remove("k"), NONE)            # absent remove: NONE
        self.assertIs(m.get("k"), NONE)
        trap_of(lambda: m["k"], "missing-key")        # bare access traps...
        trap_of(lambda: m.__delitem__("k"), "missing-key")  # ...unlike remove()
        m["x"] = 5                                    # __setitem__ = insert
        del m["x"]
        self.assertTrue(m.is_empty())

    def test_content_pinned_order_unspecified(self):
        # HashMap iteration order is UNSPECIFIED (module docstring): tests
        # must compare content order-insensitively, never a sequence.
        a = HashMap([(3, "c"), (1, "a"), (2, "b")])
        b = HashMap([(1, "a"), (2, "b"), (3, "c")])
        self.assertEqual(a, b)                        # same content, any order
        self.assertEqual(sorted(a.items()), [(1, "a"), (2, "b"), (3, "c")])
        self.assertEqual(sorted(a.keys()), [1, 2, 3])
        self.assertEqual(sorted(a.values()), ["a", "b", "c"])
        self.assertEqual(sorted(a), [1, 2, 3])        # __iter__ covers each key once
        self.assertIs(Map, HashMap)                   # unqualified alias = Hash flavour

    def test_key_discipline(self):
        m = HashMap([(1, "int")])
        self.assertEqual(m.get(1), Some("int"))
        trap_of(lambda: m.get(True), "type")          # bool key != i64 key (typed K)
        trap_of(lambda: m.insert("s", 2), "type")     # mixed key types rejected
        trap_of(lambda: m.insert(1.5, 2), "type")     # unsupported key type
        trap_of(lambda: HashMap([(1, 1), ("s", 2)]), "type")
        m.clear()                                     # empty resets key type
        self.assertIs(m.insert("s", 2), NONE)
        self.assertEqual(m.get("s"), Some(2))

    def test_constructor_forms_and_duplicate_pairs(self):
        self.assertEqual(HashMap({1: 2}).get(1), Some(2))
        self.assertEqual(HashMap([(1, 1), (1, 2)]).get(1), Some(2))  # last wins
        self.assertEqual(HashMap(HashMap([(1, 2)])).get(1), Some(2))
        trap_of(lambda: HashMap([1, 2]), "type")      # entries must be pairs
        trap_of(lambda: HashMap([(1, 1.5)]), "type")  # bad value type


class TestBTreeMap(unittest.TestCase):
    def test_iteration_is_sorted_regardless_of_insertion_order(self):
        # BTree contract: deterministic ascending key order; insertion
        # order must NOT leak into iteration.
        for pairs in ([(3, "c"), (1, "a"), (2, "b")],
                      [(1, "a"), (2, "b"), (3, "c")],
                      [(2, "b"), (3, "c"), (1, "a")]):
            m = BTreeMap(pairs)
            self.assertEqual(m.items(), [(1, "a"), (2, "b"), (3, "c")])
            self.assertEqual(list(m), [1, 2, 3])
            self.assertEqual(m.values(), ["a", "b", "c"])
        self.assertEqual(BTreeMap([(3, 3), (1, 1)]),
                         BTreeMap([(1, 1), (3, 3)]))    # content eq, any order
        self.assertIs(BTree, BTreeMap)

    def test_sorted_str_and_bool_keys_and_updates(self):
        self.assertEqual(list(BTreeMap([("b", 2), ("a", 1)])), ["a", "b"])
        self.assertEqual(list(BTreeMap([(True, 1), (False, 0)])), [False, True])
        m = BTreeMap([(2, "two"), (1, "one")])
        self.assertEqual(m.insert(2, "TWO"), Some("two"))  # overwrite: old value
        self.assertEqual(m.items(), [(1, "one"), (2, "TWO")])
        self.assertEqual(m.remove(1), Some("one"))
        self.assertEqual(m.items(), [(2, "TWO")])

    def test_same_trap_option_rules_as_hashmap(self):
        m = BTreeMap([(1, "a")])
        self.assertIs(m.get(9), NONE)
        trap_of(lambda: m[9], "missing-key")
        trap_of(lambda: m.insert("s", 1), "type")      # homogeneous keys still
        self.assertNotEqual(m, HashMap([(1, "a")]))    # flavour is type-strict


class TestSets(unittest.TestCase):
    def test_hashset_add_remove_contains(self):
        s = HashSet()
        self.assertIs(s.add(1), True)                  # newly present
        self.assertIs(s.add(1), False)                 # duplicate collapses
        self.assertEqual(len(s), 1)
        self.assertIn(1, s)
        self.assertNotIn(2, s)
        self.assertEqual(s.remove(1), Some(1))
        self.assertIs(s.remove(1), NONE)               # absent remove: NONE
        self.assertIs(s.discard(1), False)
        s.add(2)
        self.assertIs(s.discard(2), True)
        self.assertTrue(s.is_empty())
        self.assertIs(Set, HashSet)

    def test_hashset_content_only_order_unspecified(self):
        a, b = HashSet([3, 1, 2]), HashSet([1, 2, 3])
        self.assertEqual(a, b)
        self.assertEqual(sorted(a.to_list()), [1, 2, 3])  # content, not order

    def test_btreeset_sorted_independent_of_insertion(self):
        for xs in ([3, 1, 2], [1, 2, 3], [2, 3, 1]):
            s = BTreeSet(xs)
            self.assertEqual(s.to_list(), [1, 2, 3])
            self.assertEqual(list(s), [1, 2, 3])
        self.assertEqual(BTreeSet(["b", "a"]).to_list(), ["a", "b"])
        self.assertNotEqual(BTreeSet([1]), HashSet([1]))

    def test_set_key_discipline(self):
        s = HashSet([1])
        trap_of(lambda: s.add(True), "type")           # bool != i64 key type
        trap_of(lambda: s.add(1.5), "type")
        trap_of(lambda: 1.5 in s, "type")
        s.clear()
        self.assertIs(s.add(True), True)               # empty: type resets
        self.assertNotIn(1, s) if False else None      # (1 now traps: bool set)
        trap_of(lambda: s.contains(1), "type")


if __name__ == "__main__":
    unittest.main()

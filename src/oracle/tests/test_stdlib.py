"""Tests for oracle.stdlib (host helpers: collections re-export + numeric + text).

Pins: Vec/Map/Set/BTreeMap push/pop/get Trap-vs-Option, checked vs
saturating vs wrapping i64 ops (traps exit 101), parse_i64
(Option analogue of ParseIntError), text byte/char lengths and TX-SLICE
boundary traps.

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
from oracle.parser import I64_MAX, I64_MIN  # noqa: E402
from oracle import stdlib as host  # noqa: E402
from oracle import stdlib_collections as coll  # noqa: E402
from oracle.stdlib import (  # noqa: E402
    NONE, BTreeMap, BTreeSet, Map, Set, Some, Vec,
    add, byte_len, bytes_of, bytes_slice, char_len, chars, checked_abs,
    checked_add, checked_div, checked_mul, checked_neg, checked_rem,
    checked_sub, div, from_utf8, len_bytes, len_chars, mul, neg, parse_i64,
    parse_int, rem, saturating_abs, saturating_add,
    saturating_div, saturating_mul, saturating_neg, saturating_rem,
    saturating_sub, sub, text_len, text_slice, wrapping_abs, wrapping_add,
    wrapping_div, wrapping_mul, wrapping_neg, wrapping_rem, wrapping_sub,
)

__all__ = ["TestCollectionsSurface", "TestCheckedInt", "TestSaturatingWrapping",
           "TestParseInt", "TestText"]

MAX, MIN = I64_MAX, I64_MIN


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


class TestCollectionsSurface(unittest.TestCase):
    def test_reexport_identity_single_source(self):
        self.assertIs(host.Vec, coll.Vec)
        self.assertIs(host.Map, coll.HashMap)
        self.assertIs(host.Set, coll.HashSet)
        self.assertIs(host.BTreeMap, coll.BTreeMap)
        self.assertIs(host.Some, coll.Some)
        self.assertIs(host.NONE, coll.NONE)

    def test_vec_push_pop_get_trap_vs_option(self):
        v = Vec()
        self.assertIs(v.pop(), NONE)                 # empty pop: Option, no trap
        self.assertIsNone(v.push(10))                # push: Unit
        v.push(20)
        self.assertEqual(v.get(1), Some(20))
        self.assertIs(v.get(2), NONE)                # checked get: absence
        self.assertIs(v.get(-1), NONE)               # no Python negative wrap
        trap_of(lambda: v[2], "index-out-of-bounds") # bare index traps
        self.assertEqual(v.pop(), Some(20))
        self.assertEqual(v.pop(), Some(10))
        self.assertIs(v.pop(), NONE)

    def test_vec_bad_values_and_bad_index_types_trap(self):
        v = Vec([1])
        trap_of(lambda: v.push(1.5), "type")
        trap_of(lambda: v.push(object()), "type")
        trap_of(lambda: v.get(True), "type")         # bool is not i64
        trap_of(lambda: v.get("0"), "type")
        trap_of(lambda: v.get(2**63), "overflow")

    def test_map_insert_get_remove_trap_vs_option(self):
        m = Map()
        self.assertIs(m.get("k"), NONE)
        self.assertIs(m.insert("k", 1), NONE)        # new key: no old value
        self.assertEqual(m.insert("k", 2), Some(1))  # overwrite returns old
        self.assertEqual(m.get("k"), Some(2))
        self.assertEqual(m.pop("k"), Some(2))        # pop aliases remove
        self.assertIs(m.pop("k"), NONE)              # absent pop/remove: NONE
        self.assertIs(m.remove("k"), NONE)
        trap_of(lambda: m["k"], "missing-key")       # bare access traps

    def test_map_key_discipline_through_stdlib(self):
        m = Map([(1, "int")])
        trap_of(lambda: m.get(True), "type")         # bool key != i64 key
        trap_of(lambda: m.insert("s", 2), "type")    # homogeneous K
        self.assertIs(Set, host.HashSet)

    def test_set_add_remove_discard(self):
        s = Set()
        self.assertIs(s.add(1), True)
        self.assertIs(s.add(1), False)               # duplicate collapses
        self.assertIn(1, s)
        self.assertEqual(s.remove(1), Some(1))
        self.assertIs(s.remove(1), NONE)
        self.assertIs(s.discard(1), False)
        s.add(2)
        self.assertIs(s.discard(2), True)

    def test_btreemap_sorted_get_and_bare_trap(self):
        m = BTreeMap([(3, "c"), (1, "a"), (2, "b")])
        self.assertEqual(m.items(), [(1, "a"), (2, "b"), (3, "c")])  # sorted
        self.assertEqual(m.get(2), Some("b"))
        self.assertIs(m.get(9), NONE)
        trap_of(lambda: m[9], "missing-key")
        self.assertEqual(m.insert(2, "B"), Some("b"))
        self.assertEqual(list(BTreeSet([3, 1, 2])), [1, 2, 3])


class TestCheckedInt(unittest.TestCase):
    def test_checked_add_sub_mul_in_range(self):
        self.assertEqual(checked_add(2, 3), Some(5))
        self.assertEqual(checked_sub(2, 3), Some(-1))
        self.assertEqual(checked_mul(-4, 3), Some(-12))
        self.assertEqual(checked_add(MAX, 0), Some(MAX))
        self.assertEqual(checked_sub(MIN, 0), Some(MIN))

    def test_checked_overflow_is_none_not_trap(self):
        self.assertIs(checked_add(MAX, 1), NONE)
        self.assertIs(checked_sub(MIN, 1), NONE)
        self.assertIs(checked_mul(MAX, 2), NONE)
        self.assertIs(checked_mul(MIN, -1), NONE)
        self.assertIs(checked_add(MIN, MIN), NONE)

    def test_checked_div_rem_truncating_and_signs(self):
        self.assertEqual(checked_div(-7, 2), Some(-3))
        self.assertEqual(checked_rem(-7, 2), Some(-1))   # dividend's sign
        self.assertEqual(checked_div(7, -2), Some(-3))
        self.assertEqual(checked_rem(7, -2), Some(1))
        self.assertEqual(checked_div(MIN, 1), Some(MIN))

    def test_checked_div_rem_by_zero_and_min_div_neg1_are_none(self):
        self.assertIs(checked_div(5, 0), NONE)           # DivisionByZero Err
        self.assertIs(checked_rem(5, 0), NONE)
        self.assertIs(checked_div(MIN, -1), NONE)        # Overflow Err
        self.assertIs(checked_rem(MIN, -1), NONE)        # interpreter traps too

    def test_checked_neg_abs(self):
        self.assertEqual(checked_neg(5), Some(-5))
        self.assertEqual(checked_abs(-5), Some(5))
        self.assertEqual(checked_abs(0), Some(0))
        self.assertIs(checked_neg(MIN), NONE)
        self.assertIs(checked_abs(MIN), NONE)

    def test_checked_operand_types_trap_101(self):
        for bad in (True, "1", 1.0, None):
            trap_of(lambda b=bad: checked_add(b, 1), "type")
            trap_of(lambda b=bad: checked_add(1, b), "type")
        trap_of(lambda: checked_add(2**63, 0), "overflow")   # unrepresentable
        trap_of(lambda: checked_neg(-(2**63) - 1), "overflow")

    def test_bare_ops_trap_overflow_101(self):
        self.assertEqual((add(2, 3), sub(2, 3), mul(-4, 3), neg(5)), (5, -1, -12, -5))
        trap_of(lambda: add(MAX, 1), "overflow")
        trap_of(lambda: sub(MIN, 1), "overflow")
        trap_of(lambda: mul(MAX, 2), "overflow")
        trap_of(lambda: neg(MIN), "overflow")

    def test_bare_div_rem_trap_div0_and_min_neg1(self):
        self.assertEqual((div(-7, 2), rem(-7, 2), rem(7, -2)), (-3, -1, 1))
        trap_of(lambda: div(5, 0), "div0")
        trap_of(lambda: rem(5, 0), "div0")
        trap_of(lambda: div(MIN, -1), "overflow")
        trap_of(lambda: rem(MIN, -1), "overflow")


class TestSaturatingWrapping(unittest.TestCase):
    def test_saturating_add_sub_clamp_both_ends(self):
        self.assertEqual(saturating_add(MAX, 1), MAX)
        self.assertEqual(saturating_add(MIN, -1), MIN)
        self.assertEqual(saturating_sub(MIN, 1), MIN)
        self.assertEqual(saturating_sub(MAX, -1), MAX)
        self.assertEqual(saturating_add(2, 3), 5)

    def test_saturating_mul_clamps(self):
        self.assertEqual(saturating_mul(MAX, 2), MAX)
        self.assertEqual(saturating_mul(MIN, 2), MIN)
        self.assertEqual(saturating_mul(MAX, -2), MIN)
        self.assertEqual(saturating_mul(-4, 3), -12)

    def test_saturating_div_rem_edges(self):
        self.assertEqual(saturating_div(MIN, -1), MAX)   # clamped quotient
        self.assertEqual(saturating_rem(MIN, -1), 0)
        self.assertEqual(saturating_div(-7, 2), -3)
        self.assertEqual(saturating_rem(-7, 2), -1)

    def test_saturating_neg_abs(self):
        self.assertEqual(saturating_neg(MIN), MAX)
        self.assertEqual(saturating_abs(MIN), MAX)
        self.assertEqual(saturating_abs(-5), 5)

    def test_saturating_and_wrapping_div0_traps(self):
        trap_of(lambda: saturating_div(1, 0), "div0")
        trap_of(lambda: saturating_rem(1, 0), "div0")
        trap_of(lambda: wrapping_div(1, 0), "div0")
        trap_of(lambda: wrapping_rem(1, 0), "div0")

    def test_wrapping_add_sub_wrap_both_ends(self):
        self.assertEqual(wrapping_add(MAX, 1), MIN)
        self.assertEqual(wrapping_add(MIN, -1), MAX)
        self.assertEqual(wrapping_sub(MIN, 1), MAX)
        self.assertEqual(wrapping_sub(MAX, -1), MIN)
        self.assertEqual(wrapping_add(2, 3), 5)

    def test_wrapping_mul_wraps(self):
        self.assertEqual(wrapping_mul(MAX, 2), -2)
        self.assertEqual(wrapping_mul(2**62, 4), 0)
        self.assertEqual(wrapping_mul(MIN, -1), MIN)

    def test_wrapping_div_rem_neg_abs_edges(self):
        self.assertEqual(wrapping_div(MIN, -1), MIN)    # wrapped quotient
        self.assertEqual(wrapping_rem(MIN, -1), 0)
        self.assertEqual(wrapping_neg(MIN), MIN)
        self.assertEqual(wrapping_abs(MIN), MIN)
        self.assertEqual(wrapping_div(-7, 2), -3)

    def test_saturating_wrapping_operand_types_trap(self):
        trap_of(lambda: wrapping_add(True, 1), "type")
        trap_of(lambda: saturating_mul(1, "x"), "type")
        trap_of(lambda: wrapping_add(MAX + 1, 0), "overflow")


class TestParseInt(unittest.TestCase):
    def test_parse_i64_basic_and_signs(self):
        self.assertEqual(parse_i64("42"), Some(42))
        self.assertEqual(parse_i64("-42"), Some(-42))
        self.assertEqual(parse_i64("+42"), Some(42))
        self.assertEqual(parse_i64("007"), Some(7))      # leading zeros ok
        self.assertEqual(parse_i64("-0"), Some(0))
        self.assertEqual(parse_int("7"), Some(7))        # alias: default i64

    def test_parse_i64_empty_sign_only_whitespace_none(self):
        for s in ("", "+", "-", " 42", "42 ", "4 2", "\t42\n"):
            self.assertIs(parse_i64(s), NONE, repr(s))

    def test_parse_i64_invalid_digit_underscore_unicode_none(self):
        for s in ("12a", "a12", "1_000", "1.0", "--1", "+-1", "１２", "٣"):
            self.assertIs(parse_i64(s), NONE, repr(s))

    def test_parse_i64_range_boundaries(self):
        self.assertEqual(parse_i64(str(MAX)), Some(MAX))
        self.assertEqual(parse_i64(str(MIN)), Some(MIN))
        self.assertIs(parse_i64(str(MAX + 1)), NONE)     # Overflow Err
        self.assertIs(parse_i64(str(MIN - 1)), NONE)

    def test_parse_u64_deferred_i64_value_model(self):
        # Oracle values are i64-only: Some payloads are i64-validated
        # (stdlib_collections._validate_value), so a u64 result above
        # I64_MAX is unrepresentable and parse_u64 is deferred.
        self.assertFalse(hasattr(host, "parse_u64"))
        trap_of(lambda: Some(MAX + 1), "overflow")
        self.assertEqual(parse_i64(str(MAX)), Some(MAX))

    def test_parse_type_traps_101(self):
        for bad in (42, True, None, b"42", 1.5):
            trap_of(lambda b=bad: parse_i64(b), "type")

    def test_parse_huge_digit_string_is_none_not_crash(self):
        self.assertIs(parse_i64("9" * 5000), NONE)
        self.assertEqual(parse_i64("0" * 5000 + "1"), Some(1))


class TestText(unittest.TestCase):
    def test_byte_len_tx_len_examples(self):
        self.assertEqual(byte_len(""), 0)
        self.assertEqual(byte_len("hello"), 5)
        self.assertEqual(byte_len("héllo"), 6)           # é = 2 bytes (TX-LEN)
        self.assertEqual(byte_len("😀"), 4)
        self.assertEqual(byte_len("e\u0301"), 3)         # e + combining acute
        self.assertEqual(byte_len(b"ab"), 2)             # Bytes: byte count
        self.assertEqual(len_bytes("é"), 2)
        self.assertEqual(text_len("é"), 2)               # Nova len() = bytes

    def test_char_len_and_chars_scalars_no_normalization(self):
        self.assertEqual(char_len("héllo"), 5)
        self.assertEqual(char_len("😀"), 1)
        self.assertEqual(char_len("e\u0301"), 2)
        self.assertEqual(chars("héllo"), ["h", "é", "l", "l", "o"])
        self.assertEqual(chars("e\u0301"), ["e", "\u0301"])  # not normalized
        self.assertNotEqual(chars("é"), chars("e\u0301"))
        self.assertEqual(chars(""), [])
        self.assertEqual(len_chars("😀😀"), 2)

    def test_text_type_traps(self):
        trap_of(lambda: chars(b"ab"), "type")            # Bytes iterate as u8, not chars
        trap_of(lambda: char_len(5), "type")
        trap_of(lambda: chars(None), "type")
        trap_of(lambda: byte_len(5), "type")
        trap_of(lambda: byte_len(True), "type")
        trap_of(lambda: text_slice(b"ab", 0, 1), "type")

    def test_surrogate_str_traps_invalid_utf8(self):
        trap_of(lambda: byte_len("\ud800"), "invalid-utf8")
        trap_of(lambda: chars("\ud800"), "invalid-utf8")
        trap_of(lambda: text_slice("\ud800x", 0, 1), "invalid-utf8")
        trap_of(lambda: bytes_of("\udfff"), "invalid-utf8")

    def test_text_slice_valid_boundaries_and_open_ends(self):
        s = "héllo😀"   # bytes: h=1 é=2 l l o 😀=4 -> offsets 0,1,3,4,5,6,10
        self.assertEqual(text_slice(s, 0, 10), s)
        self.assertEqual(text_slice(s, 0, 1), "h")
        self.assertEqual(text_slice(s, 1, 3), "é")
        self.assertEqual(text_slice(s, 6, 10), "😀")
        self.assertEqual(text_slice(s, 3, 3), "")        # empty on boundary
        self.assertEqual(text_slice(s, None, 3), "hé")   # s[..b]
        self.assertEqual(text_slice(s, 6, None), "😀")   # s[a..]
        self.assertEqual(text_slice(s), s)               # s[..]
        self.assertEqual(text_slice("", 0, 0), "")

    def test_text_slice_mid_scalar_traps_boundary(self):
        s = "héllo"    # é occupies bytes 1..3
        trap_of(lambda: text_slice(s, 2, 3), "slice-boundary")   # start inside é
        trap_of(lambda: text_slice(s, 0, 2), "slice-boundary")   # end inside é
        trap_of(lambda: text_slice("😀", 0, 3), "slice-boundary")

    def test_text_slice_oob_and_bad_index_traps(self):
        s = "héllo"    # byte len 6
        trap_of(lambda: text_slice(s, 0, 7), "index-out-of-bounds")
        trap_of(lambda: text_slice(s, -1, 1), "index-out-of-bounds")
        trap_of(lambda: text_slice(s, 4, 2), "index-out-of-bounds")  # a > b
        trap_of(lambda: text_slice(s, True, 1), "type")              # bool != i64
        trap_of(lambda: text_slice(s, "0", 1), "type")
        trap_of(lambda: text_slice(s, 2**63, 1), "overflow")

    def test_bytes_slice_any_byte_then_bounds(self):
        data = bytes_of("é")                                # 2 raw bytes
        self.assertEqual(bytes_slice(data, 0, 1), b"\xc3")  # splits scalar: ok for Bytes
        self.assertEqual(bytes_slice(data, 1, 2), b"\xa9")
        self.assertEqual(bytes_slice(b"hello", 1, 3), b"el")
        self.assertEqual(bytes_slice(b"hi", None, None), b"hi")
        trap_of(lambda: bytes_slice(b"hi", 0, 3), "index-out-of-bounds")
        trap_of(lambda: bytes_slice(b"hi", 2, 1), "index-out-of-bounds")
        trap_of(lambda: bytes_slice("hi", 0, 1), "type")

    def test_bytes_of_and_from_utf8(self):
        self.assertEqual(bytes_of("héllo"), "héllo".encode("utf-8"))
        self.assertEqual(from_utf8(bytes_of("héllo😀")), Some("héllo😀"))
        self.assertEqual(from_utf8(b""), Some(""))
        self.assertIs(from_utf8(b"\xc3\x28"), NONE)         # invalid UTF-8: Err, no trap
        self.assertIs(from_utf8(b"\xff"), NONE)
        trap_of(lambda: from_utf8("héllo"), "type")
        trap_of(lambda: bytes_of(b"hi"), "type")


if __name__ == "__main__":
    unittest.main()

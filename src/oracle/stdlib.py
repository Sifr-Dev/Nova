"""Nova oracle host stdlib helpers: collections + numeric + text.

This is *host* code for the Nova oracle, not Nova source (same status as
stdlib_collections.py, interpreter.py): nothing here is wired into the
parser/interpreter, whose subset has no collection/numeric/text syntax yet
(README.md "Non-goals").  It pins, in Python, the runtime value semantics
a future integration should reuse, following stdlib/{collections,
numeric,text,error}.md + spec/text.md (TX-LEN/TX-SLICE) where they speak.

Collections come from stdlib_collections (single source; re-exported here
so the host stdlib is one import surface).  Their Trap-vs-Option table is
pinned there and re-pinned through this module by the tests:

  op                 absent / out-of-range          wrong type
  Vec.get(i)         NONE (Option)                  Trap 101
  Vec[i]             Trap 101 index-out-of-bounds   Trap 101
  Vec.pop()          NONE on empty                   n/a
  Map.get/remove(k)  NONE                            Trap 101
  Map[k]             Trap 101 missing-key           Trap 101
  Set.remove(x)      NONE                            Trap 101

(``Map``/``Set`` are the Hash flavours -- unspecified-order iteration;
``BTreeMap``/``BTreeSet`` iterate sorted by key.  ``Map.insert``/``Set.add``
are the push-analogues; ``Map.pop`` aliases ``remove``.)

Numeric -- host mapping (the oracle host has no ``Result`` type yet, so,
following stdlib_collections' Vec.get precedent, a Nova ``Err`` collapses
to ``NONE``; the *distinction* Err-vs-value is kept, the error *kind* is
not -- Overflow and DivisionByZero both yield NONE):

  checked_add/sub/mul/div/rem/neg/abs   Some(v) in range, NONE on
                                        overflow/div0/min/-1 (Nova:
                                        Result<i64, OverflowError>)
  saturating_*                          clamp to i64 range, never trap
                                        on overflow (Nova: plain i64)
  wrapping_*                            wrap modulo 2^64, never trap
                                        on overflow (Nova: plain i64)
  add/sub/mul/div/rem/neg (bare)        trap 101 on overflow/div0 --
                                        exactly the interpreter's `+`
                                        `-` `*` `/` `%` semantics
  any op, bad operand (bool/str/float)  Trap 101 "type"
  any op, operand outside i64           Trap 101 "overflow" (such a
                                        value is unrepresentable)
  wrapping_/saturating_ div/rem by 0    Trap 101 "div0" (there is no
                                        wrapped/clamped quotient; Rust
                                        panics too).  Bare div/rem by 0
                                        traps "div0" likewise.

Division truncates toward zero and `%` takes the dividend's sign
(interpreter parity).  Checked div/rem of I64_MIN by -1 is NONE
(Overflow), as the bare ops trap it "overflow" -- including rem, whose
big-int remainder would be 0.  Saturating div clamps that case to
I64_MAX; wrapping div yields I64_MIN; both rems yield 0 (host choice,
following the Rust namesakes; TX/Numerics row is silent on rem here).

Text (Nova ``Str`` is Python ``str``; invalid UTF-8 is unrepresentable,
so a Python str holding lone surrogates traps "invalid-utf8" 101):

  byte_len(s)     UTF-8 byte count (TX-LEN: len() counts bytes, never
                  scalars/graphemes); also accepts bytes/bytearray.
  char_len(s)     scalar count = len(chars(s)) (TX-LEN).
  chars(s)        list of scalars, in order, no normalization
                  ("e\\u0301" stays two chars, != "é" U+00E9).
  text_slice(s,a,b)  byte-index slice s[a..b] (None = open end, the
                  s[a..]/s[..b]/s[..] forms); a/b must be scalar
                  boundaries, else Trap 101 "slice-boundary"; OOB or
                  a>b traps 101 "index-out-of-bounds" (TX-SLICE: panic,
                  never a Result).  Empty [k..k] on a boundary is "".
  bytes_slice(b,a,b) byte-index slice of Bytes: any in-range byte
                  indices, only OOB/a>b trap (TX-SLICE).
  bytes_of(s)     s as UTF-8 bytes (TX-CONV view, copied to bytes).
  from_utf8(b)    Some(str) if valid UTF-8 else NONE (Nova:
                  Result<_, Utf8Error>, never panics/lossy).

Parse (Nova: Result<_, ParseIntError{.Empty,.InvalidDigit,.Overflow}>;
all three Err kinds collapse to NONE, as for checked_* above):

  parse_i64(s)    optional single +/- sign, then ASCII digits only,
                  result in i64 range.  Empty, sign-only, whitespace,
                  underscores, non-ASCII digits, invalid digits and
                  out-of-range all yield NONE.  Non-str traps "type".
  parse_int(s)    alias of parse_i64 (i64 is Nova's default int type).
  (parse_u64 is deliberately absent: the oracle value model is i64-only
  -- Some payloads are i64-validated in stdlib_collections -- so a u64
  result > I64_MAX is unrepresentable here; revisit with u64 values.)

All domain errors either return NONE (Option) or raise Trap (exit 101);
never Python IndexError/KeyError/ValueError.
"""
from __future__ import annotations

from .interpreter import Trap
from .parser import I64_MAX, I64_MIN
from .stdlib_collections import (  # noqa: F401  (re-exported host collections)
    NONE, BTree, BTreeMap, BTreeSet, HashMap, HashSet, Map, Option, Set,
    Some, Vec, is_none, is_some, some, vec_with_capacity,
)

__all__ = [
    # collections (stdlib_collections, re-exported)
    "Vec", "vec_with_capacity", "Map", "HashMap", "Set", "HashSet",
    "BTreeMap", "BTreeSet", "BTree",
    # Option
    "Some", "NONE", "Option", "some", "is_some", "is_none",
    # shared
    "Trap", "I64_MIN", "I64_MAX",
    # checked (Option) / saturating / wrapping / bare-trapping i64 ops
    "checked_add", "checked_sub", "checked_mul", "checked_div",
    "checked_rem", "checked_neg", "checked_abs",
    "saturating_add", "saturating_sub", "saturating_mul", "saturating_div",
    "saturating_rem", "saturating_neg", "saturating_abs",
    "wrapping_add", "wrapping_sub", "wrapping_mul", "wrapping_div",
    "wrapping_rem", "wrapping_neg", "wrapping_abs",
    "add", "sub", "mul", "div", "rem", "neg",
    # parse
    "parse_i64", "parse_int",
    # text
    "byte_len", "len_bytes", "text_len", "char_len", "len_chars", "chars",
    "text_slice", "slice_text", "bytes_slice", "bytes_of", "from_utf8",
]

# -- i64 operand discipline ---------------------------------------------------

def _typename(v):
    if type(v) is bool: return "bool"
    if type(v) is int: return "i64"
    if type(v) is str: return "Str"
    if type(v) in (bytes, bytearray): return "Bytes"
    if v is None: return "Unit"
    return type(v).__name__


def _require_i64(v, what="operand"):
    """Oracle i64 operand: int (never bool) inside the i64 range, else Trap 101."""
    if type(v) is not int:
        raise Trap("type", f"{what} must be i64, got {_typename(v)}")
    if v < I64_MIN or v > I64_MAX:
        raise Trap("overflow", f"{what} {v} is outside the i64 range")
    return v


def _binary_operands(a, b):
    return _require_i64(a, "left operand"), _require_i64(b, "right operand")


def _wrap(v):
    return ((v - I64_MIN) % 2**64) + I64_MIN


def _clamp(v):
    return I64_MIN if v < I64_MIN else I64_MAX if v > I64_MAX else v


def _trunc_divmod(a, b):
    """Big-int truncating (toward zero) divmod; rem takes dividend's sign."""
    q = abs(a) // abs(b)
    if (a < 0) != (b < 0):
        q = -q
    return q, a - q * b


def _checked_result(v):
    return Some(v) if I64_MIN <= v <= I64_MAX else NONE


# -- checked_*: Option (Nova Result Err collapses to NONE) --------------------

def checked_add(a, b):
    a, b = _binary_operands(a, b)
    return _checked_result(a + b)


def checked_sub(a, b):
    a, b = _binary_operands(a, b)
    return _checked_result(a - b)


def checked_mul(a, b):
    a, b = _binary_operands(a, b)
    return _checked_result(a * b)


def checked_div(a, b):
    a, b = _binary_operands(a, b)
    if b == 0 or (a == I64_MIN and b == -1):
        return NONE
    return Some(_trunc_divmod(a, b)[0])


def checked_rem(a, b):
    a, b = _binary_operands(a, b)
    if b == 0 or (a == I64_MIN and b == -1):
        return NONE
    return Some(_trunc_divmod(a, b)[1])


def checked_neg(a):
    return _checked_result(-_require_i64(a))


def checked_abs(a):
    a = _require_i64(a)
    return _checked_result(-a if a < 0 else a)


# -- saturating_*: clamp, never trap on overflow ------------------------------

def saturating_add(a, b):
    a, b = _binary_operands(a, b)
    return _clamp(a + b)


def saturating_sub(a, b):
    a, b = _binary_operands(a, b)
    return _clamp(a - b)


def saturating_mul(a, b):
    a, b = _binary_operands(a, b)
    return _clamp(a * b)


def _divmod_or_div0_trap(a, b, op):
    if b == 0:
        raise Trap("div0", f"integer {op} by zero")
    return _trunc_divmod(a, b)


def saturating_div(a, b):
    a, b = _binary_operands(a, b)
    return _clamp(_divmod_or_div0_trap(a, b, "/")[0])  # min/-1 -> MAX


def saturating_rem(a, b):
    a, b = _binary_operands(a, b)
    return _divmod_or_div0_trap(a, b, "%")[1]  # min % -1 -> 0


def saturating_neg(a):
    return _clamp(-_require_i64(a))


def saturating_abs(a):
    a = _require_i64(a)
    return _clamp(-a if a < 0 else a)


# -- wrapping_*: wrap modulo 2^64, never trap on overflow ---------------------

def wrapping_add(a, b):
    a, b = _binary_operands(a, b)
    return _wrap(a + b)


def wrapping_sub(a, b):
    a, b = _binary_operands(a, b)
    return _wrap(a - b)


def wrapping_mul(a, b):
    a, b = _binary_operands(a, b)
    return _wrap(a * b)


def wrapping_div(a, b):
    a, b = _binary_operands(a, b)
    return _wrap(_divmod_or_div0_trap(a, b, "/")[0])  # min/-1 -> MIN


def wrapping_rem(a, b):
    a, b = _binary_operands(a, b)
    return _divmod_or_div0_trap(a, b, "%")[1]  # min % -1 -> 0


def wrapping_neg(a):
    return _wrap(-_require_i64(a))


def wrapping_abs(a):
    a = _require_i64(a)
    return _wrap(-a if a < 0 else a)


# -- bare ops: trap 101 (interpreter `+ - * / %` semantics) -------------------

def _trapped_result(v):
    if v < I64_MIN or v > I64_MAX:
        raise Trap("overflow", f"i64 overflow ({v})")
    return v


def add(a, b):
    a, b = _binary_operands(a, b)
    return _trapped_result(a + b)


def sub(a, b):
    a, b = _binary_operands(a, b)
    return _trapped_result(a - b)


def mul(a, b):
    a, b = _binary_operands(a, b)
    return _trapped_result(a * b)


def _bare_divmod(a, b, op):
    a, b = _binary_operands(a, b)
    if b == 0:
        raise Trap("div0", f"integer {op} by zero")
    if a == I64_MIN and b == -1:
        raise Trap("overflow", "i64 min / -1 overflows")
    return _trunc_divmod(a, b)


def div(a, b):
    return _bare_divmod(a, b, "/")[0]


def rem(a, b):
    return _bare_divmod(a, b, "%")[1]


def neg(a):
    return _trapped_result(-_require_i64(a))


# -- parse int: Option (Nova ParseIntError Err collapses to NONE) -------------

def _parse_decimal(s, *, signed, lo, hi, what):
    if type(s) is not str:
        raise Trap("type", f"{what} argument must be Str, got {_typename(s)}")
    if not s:
        return NONE                                  # ParseIntError.Empty
    negative = False
    digits = s
    if s[0] in "+-":
        if s[0] == "-" and not signed:
            return NONE                              # InvalidDigit (unsigned)
        negative = s[0] == "-"
        digits = s[1:]
        if not digits:
            return NONE                              # sign only
    if any(not ("0" <= ch <= "9") for ch in digits):
        return NONE                                  # InvalidDigit (ASCII only;
        # no whitespace, underscores, or non-ASCII digits -- stricter than int())
    stripped = digits.lstrip("0")
    if len(stripped) > 20:
        return NONE                                  # Overflow (also avoids
        # Python's int max-digits limit on absurd inputs)
    value = int(stripped or "0")
    if negative:
        value = -value
    return Some(value) if lo <= value <= hi else NONE  # Overflow


def parse_i64(s):
    """Parse Str as i64: Some(v) on success, NONE on empty/invalid/overflow."""
    return _parse_decimal(s, signed=True, lo=I64_MIN, hi=I64_MAX, what="parse_i64")


def parse_int(s):
    """Alias of parse_i64 (i64 is the default integer type)."""
    return parse_i64(s)


# -- text: TX-LEN byte counts, TX-SLICE boundary slicing -----------------------

def _require_str(s, what="text"):
    if type(s) is not str:
        raise Trap("type", f"{what} must be Str, got {_typename(s)}")
    return s


def _utf8_bytes(s):
    try:
        return s.encode("utf-8")
    except UnicodeEncodeError:
        raise Trap("invalid-utf8",
                   "Str contains lone surrogates; not valid UTF-8 scalars") from None


def _check_no_surrogates(s):
    for ch in s:
        if 0xD800 <= ord(ch) <= 0xDFFF:
            raise Trap("invalid-utf8",
                       "Str contains lone surrogates; not valid UTF-8 scalars")


def byte_len(s):
    """UTF-8 byte count (TX-LEN).  Accepts Str, Bytes, or bytearray."""
    if type(s) is str:
        return len(_utf8_bytes(s))
    if type(s) in (bytes, bytearray):
        return len(s)
    raise Trap("type", f"byte_len argument must be Str or Bytes, got {_typename(s)}")


len_bytes = byte_len   # alias (name mirrors the task phrasing)
text_len = byte_len    # Nova len(x) for text is the byte count (TX-LEN)


def chars(s):
    """List of Unicode scalars in order, no normalization (TX-LEN/TX-SLICE)."""
    _require_str(s, "chars argument")
    _check_no_surrogates(s)
    return list(s)


def char_len(s):
    """Scalar count -- obtained as len(chars(s)) per TX-LEN, O(len) scan."""
    _require_str(s, "char_len argument")
    _check_no_surrogates(s)
    return len(s)


len_chars = char_len   # alias


def _slice_index(v, what):
    if type(v) is not int:
        raise Trap("type", f"{what} must be i64, got {_typename(v)}")
    if v < I64_MIN or v > I64_MAX:
        raise Trap("overflow", f"{what} {v} is outside the i64 range")
    return v


def _resolve_slice(a, b, length):
    start = 0 if a is None else _slice_index(a, "slice start")
    end = length if b is None else _slice_index(b, "slice end")
    if start < 0 or end < 0 or start > length or end > length or start > end:
        raise Trap("index-out-of-bounds",
                   f"slice [{start}..{end}] out of bounds (byte length {length})")
    return start, end


def text_slice(s, a=None, b=None):
    """Byte-index slice s[a..b] (None = open end).  start/end must lie on
    scalar boundaries; mid-scalar traps "slice-boundary" (TX-SLICE)."""
    _require_str(s, "text_slice argument")
    encoded = _utf8_bytes(s)
    start, end = _resolve_slice(a, b, len(encoded))

    def _on_boundary(i):
        # i == len is the end boundary; otherwise the byte at i must not
        # be a UTF-8 continuation byte (10xxxxxx).
        return i == len(encoded) or (encoded[i] & 0xC0) != 0x80

    if not _on_boundary(start):
        raise Trap("slice-boundary",
                   f"slice start byte {start} is inside a multi-byte scalar")
    if not _on_boundary(end):
        raise Trap("slice-boundary",
                   f"slice end byte {end} is inside a multi-byte scalar")
    return encoded[start:end].decode("utf-8")


slice_text = text_slice  # alias


def bytes_slice(b, a=None, b_end=None):
    """Byte-index slice of Bytes/[u8]: any in-range indices (TX-SLICE)."""
    if type(b) not in (bytes, bytearray):
        raise Trap("type", f"bytes_slice argument must be Bytes, got {_typename(b)}")
    data = bytes(b)
    start, end = _resolve_slice(a, b_end, len(data))
    return data[start:end]


def bytes_of(s):
    """UTF-8 bytes of a Str (TX-CONV view; here a copied bytes object)."""
    _require_str(s, "bytes_of argument")
    return _utf8_bytes(s)


def from_utf8(b):
    """Some(text) if b is valid UTF-8, else NONE -- Nova Result Err,
    never panics and never lossy (TX-CONV).  Non-Bytes traps "type"."""
    if type(b) not in (bytes, bytearray):
        raise Trap("type", f"from_utf8 argument must be Bytes, got {_typename(b)}")
    try:
        return Some(bytes(b).decode("utf-8"))
    except UnicodeDecodeError:
        return NONE

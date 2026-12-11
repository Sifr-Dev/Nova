"""Seeded fuzz tests for Nova text boundaries (src/oracle/stdlib.py).

Generates 600 deterministic seeded Unicode strings -- ASCII, precomposed
``é``, emoji, combining marks, ZWJ sequences and CJK -- and checks the
oracle text surface (``byte_len``/``text_len``, ``char_len``, ``chars``,
``text_slice``) against an independent model built from per-scalar
UTF-8 widths:

* ``byte_len(s)`` is the UTF-8 byte count, never the scalar count
  (TX-LEN: Nova ``len`` counts bytes);
* ``char_len(s) == len(chars(s))`` is the scalar count, and ``chars``
  yields scalars in order with no normalization
  (``"e\\u0301"`` stays two scalars and differs from ``"é"``);
* ``text_slice(s, a, b)`` succeeds iff the resolved byte indices are
  in range, ``start <= end``, and both lie on scalar boundaries.  It
  traps exit 101 iff an index is out of bounds (``index-out-of-bounds``,
  resolved first, as in ``stdlib._resolve_slice``) or mid-scalar
  (``slice-boundary``).  Every ``(a, b)`` pair in an expanded index
  range, plus every open-ended ``None`` form, is probed exhaustively
  per string, so the "iff" is checked in both directions.

Grapheme segmentation is stdlib-only in Nova (``std.text``;
``spec/text.md`` TX-LEN, ``stdlib/text.md``): it is never core ``len``,
never ``chars``, and never syntax.  These tests pin that core stays
scalar/byte based on strings that form single grapheme clusters
(combining sequences, ZWJ emoji, regional-indicator pairs) -- core
counts their scalars/bytes, it does not collapse them to one grapheme.

Generation depends only on ``random.Random(seed)`` (one stream per
case, derived from the case seed), so any failure reproduces from its
seed alone.  ``seed % 6`` forces a featured token (ASCII / é / emoji /
combining / ZWJ / CJK) into every non-empty case and ``seed % 20 == 0``
forces the empty string, guaranteeing category and outcome coverage
rather than hoping random draws provide it.

Run from <Nova>/:
    PYTHONPATH=src python3 -m unittest tests.test_text_boundaries_fuzz -v
    PYTHONPATH=src python3 -m pytest tests/test_text_boundaries_fuzz.py -q -s
"""

from __future__ import annotations

import random
import sys
import time
import unicodedata
import unittest
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]       # <Nova>/
SRC_DIR = ROOT / "src"                           # PYTHONPATH entry
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

import oracle as oracle_pkg  # noqa: E402
from oracle import interpreter as core_interp  # noqa: E402
from oracle.interpreter import Trap  # noqa: E402
from oracle.stdlib import (  # noqa: E402
    byte_len, char_len, chars, len_bytes, len_chars, text_len, text_slice,
)

SEED_BASE = 20261213
NUM_CASES = 600                                  # >= 500 required
TRAP_EXIT_CODE = 101

# -- generation pools -----------------------------------------------------------
# Tokens are strings of one or more scalars; multi-scalar tokens guarantee
# combining sequences, ZWJ emoji and flag pairs actually occur, instead of
# relying on two random scalars landing adjacently.

_ASCII_TOKENS = tuple("abcwxyzABCWXYZ019 \t")
_LATIN_TOKENS = ("é", "è", "ê", "à", "ü", "ß", "ñ", "λ", "Ω")
_EMOJI_TOKENS = ("😀", "😂", "🚀", "🎉", "👍", "❤", "❤️")
_COMBINING_TOKENS = (
    "\u0301", "\u0300", "\u0327", "\ufe0f",
    "e\u0301", "a\u0308", "o\u0302",
)
_ZWJ_TOKENS = (
    "\u200d",  # ZWJ U+200D alone
    "👨\u200d👩\u200d👧",
    "🧑\u200d💻",
    "🏳\ufe0f\u200d🌈",
)
_CJK_TOKENS = ("中", "文", "汉", "字", "日", "本", "語", "あ", "い")
_MIXED_TOKENS = ("héllo", "café", "中文", "🇺🇸", "日本語")

_TOKEN_POOL = (
    _ASCII_TOKENS * 4
    + _LATIN_TOKENS * 2
    + _EMOJI_TOKENS * 2
    + _COMBINING_TOKENS * 2
    + _ZWJ_TOKENS
    + _CJK_TOKENS * 2
    + _MIXED_TOKENS
)

# seed % 6 selects the forced category: ascii, é, emoji, combining, ZWJ, CJK.
_FORCED_TOKENS = ("a", "é", "😀", "e\u0301", "👨\u200d👩\u200d👧", "中")


def generate_case(seed: int) -> str:
    """One seeded random Unicode string, fully determined by ``seed``."""
    rng = random.Random(seed)
    if seed % 20 == 0:
        return ""
    tokens = [rng.choice(_TOKEN_POOL) for _ in range(rng.randint(0, 10))]
    forced = _FORCED_TOKENS[seed % len(_FORCED_TOKENS)]
    tokens.insert(rng.randrange(len(tokens) + 1), forced)
    return "".join(tokens)


# -- independent model ----------------------------------------------------------

def _scalar_boundaries(s: str) -> list[int]:
    """Byte offset of every scalar boundary, built from per-scalar widths."""
    offsets = [0]
    total = 0
    for ch in s:
        total += len(ch.encode("utf-8"))
        offsets.append(total)
    return offsets


def _expected_slice(s: str, a, b, encoded: bytes | None = None,
                    boundaries: set[int] | None = None):
    """Model of text_slice: ("ok", text) or ("trap", kind, 101).

    Order mirrors oracle/stdlib.py: bounds are resolved and checked
    (OOB, including a > b) before scalar-boundary membership, so a
    probe that is both reports ``index-out-of-bounds``.
    """
    if encoded is None:
        encoded = s.encode("utf-8")
    total = len(encoded)
    start = 0 if a is None else a
    end = total if b is None else b
    if start < 0 or end < 0 or start > total or end > total or start > end:
        return ("trap", "index-out-of-bounds", TRAP_EXIT_CODE)
    if boundaries is None:
        boundaries = set(_scalar_boundaries(s))
    if start not in boundaries or end not in boundaries:
        return ("trap", "slice-boundary", TRAP_EXIT_CODE)
    return ("ok", encoded[start:end].decode("utf-8"))


def _call_slice(s: str, a, b):
    try:
        return ("ok", text_slice(s, a, b))
    except Trap as exc:
        return ("trap", exc.kind, exc.exit_code)


def _codepoints(s: str) -> str:
    return " ".join(f"U+{ord(ch):04X}" for ch in s)


def _check_string(tc: unittest.TestCase, s: str, label: str) -> Counter:
    """Assert len/chars/slice semantics for one string; return outcome counts.

    Raises (via tc.fail / assertion) on the first mismatch, with the
    seed label, codepoints, probe indices and expected/got values.
    """
    counts: Counter = Counter()
    scalars = list(s)
    offsets = _scalar_boundaries(s)
    boundaries = set(offsets)
    encoded = s.encode("utf-8")
    total = offsets[-1]
    ctx = f"{label} s={s!r} [{_codepoints(s)}]"

    # TX-LEN: byte count (aliases agree), computed two independent ways.
    expected_bytes = len(encoded)
    tc.assertEqual(expected_bytes, total, ctx)
    tc.assertEqual(byte_len(s), expected_bytes, ctx)
    tc.assertEqual(byte_len(s), byte_len(s), f"{ctx} byte_len non-deterministic")
    tc.assertEqual(text_len(s), expected_bytes, ctx)      # Nova len() = bytes
    tc.assertEqual(len_bytes(s), expected_bytes, ctx)

    # Scalar count via chars(): order preserved, no normalization/merging.
    tc.assertEqual(char_len(s), len(scalars), ctx)
    tc.assertEqual(len_chars(s), len(scalars), ctx)
    got_chars = chars(s)
    tc.assertEqual(got_chars, scalars, ctx)
    tc.assertEqual(chars(s), got_chars, f"{ctx} chars non-deterministic")
    tc.assertEqual("".join(got_chars), s, ctx)
    tc.assertTrue(all(isinstance(c, str) and len(c) == 1 for c in got_chars), ctx)

    # TX-SLICE exhaustive probes: expanded range plus open-ended forms.
    indices = list(range(-2, total + 3))
    probes = [(a, b) for a in indices for b in indices]
    probes += [(a, None) for a in indices]
    probes += [(None, b) for b in indices]
    probes += [(None, None)]
    for a, b in probes:
        expected = _expected_slice(s, a, b, encoded, boundaries)
        try:
            got = _call_slice(s, a, b)
        except Exception as exc:  # noqa: BLE001 - any non-Trap escape is a bug
            tc.fail(
                f"{ctx} slice[{a}..{b}] raised unexpected "
                f"{type(exc).__name__}: {exc} expected={expected!r}")
        if got != expected:
            tc.fail(
                f"{ctx} slice[{a}..{b}] expected={expected!r} got={got!r} "
                f"byte_len={total} boundaries={offsets}")
        if got[0] == "ok":
            counts["ok"] += 1
            if got[1] == "":
                counts["ok_empty"] += 1
        else:
            counts[f"trap:{got[1]}"] += 1
            tc.assertEqual(got[2], TRAP_EXIT_CODE, f"{ctx} slice[{a}..{b}]")
        if a is None or b is None:
            counts["open_ended"] += 1
    return counts


# -- category detection (for coverage accounting only) ---------------------------

def _has_ascii(s: str) -> bool:
    return any(0x20 <= ord(ch) < 0x7F for ch in s)


def _has_cjk(s: str) -> bool:
    return any(
        0x3400 <= ord(ch) <= 0x4DBF
        or 0x4E00 <= ord(ch) <= 0x9FFF
        or 0x3040 <= ord(ch) <= 0x30FF
        for ch in s
    )


def _has_combining(s: str) -> bool:
    return any(
        unicodedata.combining(ch) != 0
        or unicodedata.category(ch) in ("Mn", "Mc", "Me")
        for ch in s
    )


def _has_emoji(s: str) -> bool:
    return any(ord(ch) > 0xFFFF or ord(ch) in (0x2764,) for ch in s)


def _categories(s: str) -> set[str]:
    cats = set()
    if s == "":
        cats.add("empty")
    if _has_ascii(s):
        cats.add("ascii")
    if "é" in s:  # precomposed U+00E9, required pool member
        cats.add("e_acute_precomposed")
    if _has_emoji(s):
        cats.add("emoji")
    if _has_combining(s):
        cats.add("combining")
    if "\u200d" in s:  # ZWJ U+200D
        cats.add("zwj")
    if _has_cjk(s):
        cats.add("cjk")
    return cats


class TestTextBoundariesFuzz(unittest.TestCase):
    def test_generator_seeded_deterministic(self):
        self.assertGreaterEqual(NUM_CASES, 500)
        first_pass = [generate_case(SEED_BASE + i) for i in range(NUM_CASES)]
        second_pass = [generate_case(SEED_BASE + i) for i in range(NUM_CASES)]
        self.assertEqual(first_pass, second_pass)
        self.assertEqual(len(first_pass), NUM_CASES)
        # Genuinely varied (30 empty forced cases collapse to one string,
        # so the maximum possible distinct count here is 571).
        self.assertGreater(len(set(first_pass)), 500, len(set(first_pass)))

    def test_seeded_fuzz_byte_len_scalars_slice_iff(self):
        self.assertGreaterEqual(NUM_CASES, 500)
        outcomes: Counter = Counter()
        categories: Counter = Counter()
        slice_probes = 0
        distinct = set()
        start = time.monotonic()
        for i in range(NUM_CASES):
            seed = SEED_BASE + i
            s = generate_case(seed)
            distinct.add(s)
            with self.subTest(seed=seed):
                counts = _check_string(self, s, label=f"seed={seed}")
                outcomes.update(counts)
                # Every probe lands in exactly one of these three buckets
                # (ok_empty/open_ended are overlapping sub-counts).
                slice_probes += (
                    counts["ok"] + counts["trap:slice-boundary"]
                    + counts["trap:index-out-of-bounds"])
                for cat in _categories(s):
                    categories[cat] += 1
        elapsed = time.monotonic() - start
        print(
            f"[text_boundaries_fuzz] cases={NUM_CASES} distinct={len(distinct)} "
            f"slice_probes={slice_probes} outcomes={dict(sorted(outcomes.items()))} "
            f"categories={dict(sorted(categories.items()))} elapsed={elapsed:.1f}s")

        # Non-vacuous coverage: forced tokens guarantee each category, and
        # exhaustive probes guarantee each slice outcome class. Thresholds
        # sit well below the construction guarantees (~90-400+ per class).
        for cat in ("ascii", "e_acute_precomposed", "emoji", "combining",
                    "zwj", "cjk"):
            self.assertGreaterEqual(categories[cat], 50, dict(categories))
        self.assertGreaterEqual(categories["empty"], 20, dict(categories))
        self.assertGreater(outcomes["ok"], 500, dict(outcomes))
        self.assertGreater(outcomes["ok_empty"], 0, dict(outcomes))
        self.assertGreater(outcomes["trap:slice-boundary"], 500, dict(outcomes))
        self.assertGreater(
            outcomes["trap:index-out-of-bounds"], 500, dict(outcomes))
        self.assertGreater(outcomes["open_ended"], 0, dict(outcomes))
        self.assertGreater(slice_probes, NUM_CASES * 10, slice_probes)

    def test_fixed_strings_exhaustive_slice_iff(self):
        fixed = [
            "",
            "a",
            "héllo😀",
            "é",
            "e\u0301",
            "中文a😀",
            "👨\u200d👩\u200d👧",
            "🇺🇸",
            "a\u0301b",
        ]
        for s in fixed:
            with self.subTest(s=ascii(s)):
                _check_string(self, s, label=f"fixed s={s!r}")


class TestGraphemeNotCore(unittest.TestCase):
    """Grapheme segmentation is stdlib-only (std.text), never core.

    Core `len` counts bytes and `chars` yields scalars, so strings that
    form a single grapheme cluster still count as many scalars/bytes.
    """

    # (string, scalar count, byte count) -- each forms one grapheme cluster.
    _CLUSTERS = (
        ("e\u0301", 2, 3),          # e + combining acute U+0301
        ("a\u0308\u0301", 3, 5),          # a + two combining marks
        ("👨\u200d👩\u200d👧", 5, 18),                # ZWJ emoji sequence
        ("🧑\u200d💻", 3, 11),                # ZWJ emoji sequence
        ("🏳\ufe0f\u200d🌈", 4, 14),                # flag + VS16 + ZWJ + rainbow
        ("🇺🇸", 2, 8),                 # regional-indicator pair
        ("👍🏽", 2, 8),                 # emoji + skin-tone modifier
    )

    def test_grapheme_clusters_count_as_scalars_and_bytes_in_core(self):
        for s, scalar_count, byte_count in self._CLUSTERS:
            with self.subTest(s=ascii(s)):
                # The rows really are scalars/bytes as claimed.
                self.assertEqual(len(s), scalar_count, ascii(s))
                self.assertEqual(len(s.encode("utf-8")), byte_count, ascii(s))
                # Core surface does not grapheme-collapse them to 1.
                self.assertGreater(scalar_count, 1, ascii(s))
                self.assertEqual(char_len(s), scalar_count, ascii(s))
                self.assertEqual(chars(s), list(s), ascii(s))
                self.assertEqual(byte_len(s), byte_count, ascii(s))
                self.assertEqual(text_len(s), byte_count, ascii(s))
                self.assertNotEqual(char_len(s), 1, ascii(s))

    def test_precomposed_vs_combining_no_normalization_in_core(self):
        precomposed = "é"          # U+00E9: 1 scalar, 2 bytes
        combining = "e\u0301"          # e + U+0301: 2 scalars, 3 bytes
        self.assertEqual((char_len(precomposed), byte_len(precomposed)), (1, 2))
        self.assertEqual((char_len(combining), byte_len(combining)), (2, 3))
        self.assertNotEqual(chars(precomposed), chars(combining))
        self.assertEqual(chars(combining), ["e", "\u0301"])

    def test_grapheme_absent_from_core_surface(self):
        # Core = oracle package exports + interpreter builtins. Grapheme
        # segmentation belongs to Nova std.text (stdlib-only), so no
        # grapheme-named export/builtin may appear in core; if one ever
        # does, this pin forces a deliberate spec decision.
        core_names = (
            list(getattr(oracle_pkg, "__all__", ()))
            + [n for n in dir(oracle_pkg) if not n.startswith("_")]
            + list(getattr(core_interp, "_BUILTINS", ()))
        )
        offenders = [n for n in core_names if "grapheme" in n.lower()]
        self.assertEqual(offenders, [], core_names)
        # Sanity: the core text surface this fuzz pins really is present.
        for name in ("byte_len", "char_len", "chars", "text_slice"):
            self.assertTrue(callable(globals()[name]), name)


if __name__ == "__main__":
    unittest.main()

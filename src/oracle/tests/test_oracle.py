"""Oracle tests: hello / fib / div0 (+ overflow, while, left-to-right).

Run from <Nova>/:
    python3 -m unittest discover -s src/oracle/tests -v
    python3 -m unittest tests.test_oracle -v      (shim, same tests)
"""
import os
import subprocess
import sys
import unittest
from pathlib import Path

ORACLE_DIR = Path(__file__).resolve().parents[1]      # src/oracle/
SRC_DIR = ORACLE_DIR.parent                           # src/
sys.path.insert(0, str(SRC_DIR))

from oracle import FakeWorld, ParseError, Trap, run_source  # noqa: E402
from oracle.lexer import is_xid_continue, is_xid_start, is_xid_start_strict, tokenize  # noqa: E402
from oracle.unicode17_ranges import (  # noqa: E402
    XID_CONTINUE_CODEPOINT_COUNT, XID_CONTINUE_RANGES,
    XID_START_CODEPOINT_COUNT, XID_START_RANGES)

EXAMPLES = ORACLE_DIR / "examples"
__all__ = ["TestHelloFibDiv0", "TestSemantics", "TestShifts", "TestCli"]


def run_file(name):
    return run_source((EXAMPLES / name).read_text(encoding="utf-8"))


def trap_of(source, **kw):
    try:
        run_source(source, **kw)
    except Trap as t:
        return t
    raise AssertionError(f"expected Trap, none raised for: {source!r}")


class TestHelloFibDiv0(unittest.TestCase):
    def test_hello(self):
        result = run_file("hello.nova")
        self.assertEqual(result.exit_code, 0)
        self.assertEqual(result.world.lines, ["hello"])

    def test_fib(self):
        result = run_file("fib.nova")
        self.assertEqual(result.world.lines, ["55"])  # fib(10)

    def test_div0_traps_101_and_keeps_prior_output(self):
        world = FakeWorld()
        with self.assertRaises(Trap) as cm:
            run_source((EXAMPLES / "div0.nova").read_text(encoding="utf-8"), world=world)
        self.assertEqual(cm.exception.kind, "div0")
        self.assertEqual(cm.exception.exit_code, 101)
        self.assertEqual(world.lines, ["before"])  # print after the trap never runs


class TestSemantics(unittest.TestCase):
    def test_overflow_traps_101(self):
        t = trap_of("fn main() { let x: i64 = 9223372036854775807 + 1; print(x); }")
        self.assertEqual((t.kind, t.exit_code), ("overflow", 101))
        t = trap_of("fn main() { print(-9223372036854775808 / -1); }")
        self.assertEqual(t.kind, "overflow")  # i64_min / -1

    def test_mod_by_zero_traps(self):
        self.assertEqual(trap_of("fn main() { print(5 % 0); }").kind, "div0")

    def test_while_mut_if_bool_string(self):
        src = """
        fn main() {
            let mut i: i64 = 0;
            let mut total: i64 = 0;
            while i < 5 {
                total = total + i;
                i = i + 1;
            }
            if total == 10 && "ab" + "c" == "abc" {
                print(total);
            } else {
                print("wrong");
            }
            print(true);
        }
        """
        self.assertEqual(run_source(src).world.lines, ["10", "true"])

    def test_left_to_right_operands_and_args(self):
        src = """
        fn trace(x: i64) -> i64 { print(x); return x; }
        fn add3(a: i64, b: i64, c: i64) -> i64 { return a + b + c; }
        fn main() {
            print(trace(1) + trace(2));
            print(add3(trace(3), trace(4), trace(5)));
        }
        """
        self.assertEqual(run_source(src).world.lines,
                         ["1", "2", "3", "3", "4", "5", "12"])

    def test_short_circuit_skips_div0(self):
        src = 'fn main() { if false && (1 / 0 == 0) { print("bad"); } else { print("ok"); } }'
        self.assertEqual(run_source(src).world.lines, ["ok"])

    def test_truncating_division(self):
        src = "fn main() { print(-7 / 2); print(-7 % 2); print(7 % -2); }"
        self.assertEqual(run_source(src).world.lines, ["-3", "-1", "1"])

    def test_literal_overflow_is_parse_error_not_trap(self):
        with self.assertRaises(ParseError):
            run_source("fn main() { print(9223372036854775808); }")

    def test_assign_to_immutable_traps(self):
        self.assertEqual(trap_of("fn main() { let x: i64 = 1; x = 2; }").kind, "immutable")

    def test_tail_expression_is_implicit_return(self):
        src = "fn seven() -> i64 { 7 }\nfn main() { print(seven()); }"
        self.assertEqual(run_source(src).world.lines, ["7"])


class TestShifts(unittest.TestCase):
    """`<<` / `>>` per SEMANTICS.md §4: amount in [0, 64) or Trap("bad-shift")
    exit 101; `<<` exact via _checked (overflow traps, never wraps);
    `>>` arithmetic. Precedence per GRAMMAR.md §5 (shift below additive)."""

    def lines(self, src):
        return run_source(src).world.lines

    def test_basic_values(self):
        src = ("fn main() { print(1 << 1); print(8 >> 1); print(1 << 62);"
               " print(0 << 63); print(-9223372036854775808 << 0); }")
        self.assertEqual(self.lines(src),
                         ["2", "4", "4611686018427387904", "0",
                          "-9223372036854775808"])

    def test_arithmetic_right_shift_sign_extends(self):
        src = ("fn main() { print(-8 >> 1); print(-7 >> 1); print(-1 >> 1);"
               " print(-1 >> 63); print(-9223372036854775808 >> 63);"
               " print(9223372036854775807 >> 63); }")
        self.assertEqual(self.lines(src), ["-4", "-4", "-1", "-1", "-1", "0"])

    def test_left_shift_exact_boundary(self):
        # -1 << 63 == i64 MIN exactly: in range, no trap.
        self.assertEqual(self.lines("fn main() { print(-1 << 63); }"),
                         ["-9223372036854775808"])

    def test_precedence_and_associativity(self):
        # Additive/multiplicative bind tighter than shift; comparison looser;
        # shifts are left-associative.
        src = ("fn main() { print(1 << 2 + 1); print(1 + 2 << 2);"
               " print(2 * 3 << 1); print(8 >> 1 + 1); print(1 << 2 << 1);"
               " print(16 >> 2 >> 1); print(1 << 2 < 8); print(1 << 2 == 4); }")
        self.assertEqual(self.lines(src),
                         ["8", "12", "12", "2", "8", "2", "true", "true"])

    def test_bad_shift_amount_traps_101(self):
        for amt in ("64", "-1", "9223372036854775807", "-9223372036854775808"):
            for op in ("<<", ">>"):
                t = trap_of(f"fn main() {{ let s: i64 = {amt}; print(1 {op} s); }}")
                self.assertEqual((t.kind, t.exit_code), ("bad-shift", 101), (amt, op))
        # The oracle skeleton does no constant folding, so a literal bad
        # amount traps at runtime too (full spec: CL-0 NOVA-OP004 instead).
        self.assertEqual(trap_of("fn main() { print(1 << 64); }").kind, "bad-shift")
        self.assertEqual(trap_of("fn main() { print(8 >> -1); }").kind, "bad-shift")

    def test_left_shift_overflow_traps_never_wraps(self):
        for expr in ("1 << 63", "9223372036854775807 << 1",
                     "-9223372036854775808 << 1", "3 << 62", "-2 << 63"):
            t = trap_of(f"fn main() {{ print({expr}); }}")
            self.assertEqual((t.kind, t.exit_code), ("overflow", 101), expr)

    def test_shift_amount_validated_after_operands(self):
        # Left-to-right (SM-E2): both operands evaluate before delta traps,
        # so trace prints precede the bad-shift trap and nothing is printed
        # by the trapping print itself.
        world = FakeWorld()
        src = ("fn trace(x: i64) -> i64 { print(x); return x; }\n"
               "fn main() { print(trace(8) >> trace(64)); }")
        with self.assertRaises(Trap) as cm:
            run_source(src, world=world)
        self.assertEqual(cm.exception.kind, "bad-shift")
        self.assertEqual(world.lines, ["8", "64"])

    def test_shift_operand_types_trap(self):
        for expr in ('"a" << 1', "1 << true", "true >> 1"):
            self.assertEqual(trap_of(f"fn main() {{ print({expr}); }}").kind, "type", expr)

    def test_nested_generic_close_gt_gt_not_shift(self):
        # GRAMMAR.md §1: `>>` ending nested type arguments is two closers,
        # not a shift; the type is parsed and dropped by the oracle.
        src = "fn main() { let x: Vec<Vec<i64>> = 7; print(x); }"
        self.assertEqual(self.lines(src), ["7"])


class TestCli(unittest.TestCase):
    """End-to-end: python3 -m oracle FILE -- exit 0 / 101 / 2, live output."""

    def run_cli(self, name):
        env = {**os.environ, "PYTHONPATH": str(SRC_DIR)}
        return subprocess.run(
            [sys.executable, "-m", "oracle", str(EXAMPLES / name)],
            capture_output=True, text=True, env=env, timeout=30)

    def test_cli_hello_and_fib(self):
        r = self.run_cli("hello.nova")
        self.assertEqual((r.returncode, r.stdout), (0, "hello\n"), r.stderr)
        r = self.run_cli("fib.nova")
        self.assertEqual((r.returncode, r.stdout), (0, "55\n"), r.stderr)

    def test_cli_div0_exit_101(self):
        r = self.run_cli("div0.nova")
        self.assertEqual(r.returncode, 101)
        self.assertEqual(r.stdout, "before\n")  # streamed before the trap
        self.assertIn("trap: div0", r.stderr)


class TestUnicode17Identifiers(unittest.TestCase):
    """Unicode 17.0.0 XID + NFC identifiers (GRAMMAR.md section 2.2).

    The generated tables (``oracle.unicode17_ranges``, Perl 17.0.0 UCD)
    must agree with the Rust tables of nova-parser and nova-lexer, and
    U+1E6C0 TAI YO (new in Unicode 17, unassigned in Python's Unicode
    16 unicodedata) must lex as an identifier in all three lexers.
    """

    TAI_YO = "\U0001E6C0"
    EMOJI = "\U0001F600"

    def run_lines(self, src):
        world = FakeWorld()
        run_source(src, world=world)
        return world.lines

    def test_tai_yo_u1e6c0_is_identifier(self):
        self.assertTrue(is_xid_start_strict(self.TAI_YO))
        self.assertTrue(is_xid_continue(self.TAI_YO))
        toks = tokenize(f"{self.TAI_YO}x")
        self.assertEqual([(t.kind, t.text) for t in toks[:2]],
                         [("IDENT", f"{self.TAI_YO}x"), ("EOF", "")])
        lines = self.run_lines(
            f"fn main() {{ let {self.TAI_YO} = 41; print({self.TAI_YO} + 1); }}")
        self.assertEqual(lines, ["42"])

    def test_emoji_rejected(self):
        self.assertFalse(is_xid_start(self.EMOJI))
        self.assertFalse(is_xid_continue(self.EMOJI))
        for src in (self.EMOJI, f"x{self.EMOJI}"):
            with self.assertRaises(ParseError, msg=repr(src)):
                tokenize(src)
        with self.assertRaises(ParseError):
            run_source(f"fn main() {{ let {self.EMOJI} = 1; }}")

    def test_nfc_identity(self):
        decomposed, composed = "cafe\u0301", "caf\u00e9"
        self.assertEqual(tokenize(decomposed)[0].text, composed)
        self.assertEqual(tokenize(composed)[0].text, composed)
        self.assertEqual(tokenize("a\u0301")[0].text, "\u00e1")
        # Bind with the decomposed spelling, read with the composed one.
        lines = self.run_lines(
            f"fn main() {{ let {decomposed} = 7; print({composed}); }}")
        self.assertEqual(lines, ["7"])

    def test_xid_edges(self):
        # '_' is the Nova start extension; strict XID_Start excludes it,
        # XID_Continue includes it.
        self.assertFalse(is_xid_start_strict("_"))
        self.assertTrue(is_xid_start("_"))
        self.assertTrue(is_xid_continue("_"))
        self.assertEqual(tokenize("_x1")[0].kind, "IDENT")
        # Non-ASCII decimal digits continue an identifier but cannot
        # start one (and are not integer literals: ASCII digits only).
        self.assertTrue(is_xid_continue("\u0663"))
        self.assertFalse(is_xid_start("\u0663"))
        self.assertEqual(tokenize("a\u0663")[0].text, "a\u0663")
        with self.assertRaises(ParseError):
            tokenize("\u0663")
        # U+00B2 SUPERSCRIPT TWO (No) is not XID_Continue; it must be a
        # ParseError, not a bare ValueError from int().
        self.assertFalse(is_xid_continue("\u00b2"))
        with self.assertRaises(ParseError):
            tokenize("12\u00b2")
        # A lone combining mark cannot start an identifier.
        self.assertFalse(is_xid_start("\u0301"))
        with self.assertRaises(ParseError):
            tokenize("\u0301")

    def test_identifier_255_byte_cap(self):
        self.assertEqual(tokenize("a" * 255)[0].kind, "IDENT")
        with self.assertRaises(ParseError):
            tokenize("a" * 256)
        self.assertEqual(tokenize("\u00e9" * 127)[0].kind, "IDENT")  # 254 bytes
        with self.assertRaises(ParseError):
            tokenize("\u00e9" * 128)  # 256 bytes

    def test_ranges_module_shape(self):
        import oracle.unicode17_ranges as ranges
        self.assertEqual(ranges.UNICODE_VERSION, "17.0.0")
        self.assertEqual((len(XID_START_RANGES), XID_START_CODEPOINT_COUNT),
                         (691, 145_893))
        self.assertEqual((len(XID_CONTINUE_RANGES), XID_CONTINUE_CODEPOINT_COUNT),
                         (806, 149_221))
        for rngs, count in ((XID_START_RANGES, XID_START_CODEPOINT_COUNT),
                            (XID_CONTINUE_RANGES, XID_CONTINUE_CODEPOINT_COUNT)):
            self.assertEqual(sum(hi - lo + 1 for lo, hi in rngs), count)
            self.assertTrue(all(lo <= hi for lo, hi in rngs))
            self.assertTrue(all(a[1] < b[0] for a, b in zip(rngs, rngs[1:])))

    def test_ranges_match_rust_tables(self):
        # All three lexers share the same generated XID ranges: the
        # Python module, nova-parser's table, and nova-lexer's table.
        import re
        root = Path(__file__).resolve().parents[3]

        def rust_ranges(path, const):
            text = (root / path).read_text(encoding="utf-8")
            m = re.search(rf"pub const {const}.*?=\s*&\[(.*?)\];", text, re.S)
            self.assertIsNotNone(m, path)
            return tuple((int(a, 16), int(b, 16)) for a, b in
                         re.findall(r"\(0x([0-9A-F]+), 0x([0-9A-F]+)\)", m.group(1)))

        for const, py_ranges in (("XID_START_RANGES", XID_START_RANGES),
                                 ("XID_CONTINUE_RANGES", XID_CONTINUE_RANGES)):
            self.assertEqual(rust_ranges("src/parser/src/unicode17_tables.rs", const),
                             py_ranges, const)
            self.assertEqual(rust_ranges("src/lexer/unicode17_tables.rs", const),
                             py_ranges, const)


if __name__ == "__main__":
    unittest.main()

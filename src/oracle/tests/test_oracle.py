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

EXAMPLES = ORACLE_DIR / "examples"
__all__ = ["TestHelloFibDiv0", "TestSemantics", "TestCli"]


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


if __name__ == "__main__":
    unittest.main()

"""Seeded fuzz tests for the Nova oracle (src/oracle).

For each of >=200 deterministic seeds this generates a random program in
the oracle's Nova subset -- i64 arithmetic (+ - * / %, unary -), bounded
``while`` loops, ``if``/``else``, comparisons, ``&&``/``||``/``!``, and
``print`` -- then runs it twice through the oracle CLI
(``python3 -m oracle -`` with ``PYTHONPATH=src``, i.e. the package in
``src/oracle``) feeding the source on stdin.

Per seed and run the test asserts:

* no host crash: the subprocess is not killed by a signal, does not time
  out, prints no Python traceback, and exits with a modelled code only;
* traps use exit code 101: generated programs are syntactically valid,
  so the only legal exit codes are 0 (ok) and 101 (trap), and a trap's
  stderr is exactly ``trap: <kind>: <message>`` with kind ``div0`` or
  ``overflow`` (the only traps this type/name-correct generator can
  produce: division by zero, including ``%`` by zero, and checked i64
  overflow, including ``i64_min / -1``);
* determinism: the double run is byte-identical in exit code, stdout,
  and stderr.

Generation depends only on ``random.Random(seed)`` (one instance per
program), so any failure reproduces from its seed alone.  Seed residues
modulo 24 select program shapes -- safe arithmetic, division-risky,
forced-div0, forced-overflow, and loop-heavy -- which guarantees the
240-seed run exercises both clean exits and both trap kinds, rather
than hoping random draws happen to cover them.

Run from <Nova>/:
    python3 -m unittest tests.test_oracle_fuzz -v
    python3 -m unittest discover -s tests -p test_oracle_fuzz.py -v
"""

import os
import random
import re
import subprocess
import sys
import unittest
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]          # <Nova>/
SRC_DIR = ROOT / "src"                              # PYTHONPATH entry
ORACLE_DIR = SRC_DIR / "oracle"                     # system under test

SEED_BASE = 20261211
NUM_SEEDS = 240                                     # >= 200 required
CLI_TIMEOUT_SECONDS = 10
ALLOWED_EXIT_CODES = (0, 101)
ALLOWED_TRAP_KINDS = frozenset({"div0", "overflow"})
TRAP_RE = re.compile(r"^trap: ([a-z0-9-]+): [^\n]*\n$")

_INT_VARS = ("v0", "v1", "v2", "acc")
_COUNTERS = ("i0", "j0")
_MEDIUM_LITERALS = ("100", "1000", "100000", "1000000",
                    "2147483647", "4294967295", "3037000500")
_EXTREME_LITERALS = ("9223372036854775807", "9223372036854775806",
                     "-9223372036854775807", "-9223372036854775808")
_COMPARISONS = ("<", "<=", ">", ">=", "==", "!=")


class _ProgramBuilder:
    """Builds one subset program from a single seeded RNG stream."""

    def __init__(self, seed: int):
        self.seed = seed
        self.rng = random.Random(seed)
        # Residue classes (10 seeds each in a 240-seed run):
        #   0-11  safe arithmetic/loops/ifs        -> exit 0
        #   12-15 safe prefix, then forced div0    -> trap div0
        #   16-19 risky (zero divisors, big values)-> exit 0 or div0/overflow
        #   20-21 safe prefix, then forced overflow-> trap overflow
        #   22-23 loop-heavy safe (nested loops)   -> exit 0
        self.mode = seed % 24
        self.forced_div0 = 12 <= self.mode <= 15
        self.forced_overflow = 20 <= self.mode <= 21
        self.risky = 16 <= self.mode <= 19
        self.loop_heavy = self.mode >= 22
        self._fresh = 0
        self.lines: list[str] = []

    # -- leaves and expressions --

    def _fresh_name(self, prefix: str) -> str:
        self._fresh += 1
        return f"{prefix}{self._fresh}"

    def _int_leaf(self, variables, safe: bool) -> str:
        rng = self.rng
        if safe:
            return str(rng.randint(-12, 12)) if rng.random() < 0.7 else rng.choice(variables)
        roll = rng.random()
        if roll < 0.45:
            return rng.choice(variables)
        if roll < 0.75:
            return str(rng.randint(-20, 20))
        if roll < 0.9:
            return rng.choice(_MEDIUM_LITERALS)
        return rng.choice(_EXTREME_LITERALS)

    def _safe_denominator(self, variables, depth: int) -> str:
        """Expression provably in 1..9: (x % 5) is -4..4, then +5."""
        if self.rng.random() < 0.4:
            return str(self.rng.choice((1, 2, 3, 5, 7, -3, -7)))
        inner = self._int_expr(variables, depth, safe=True)
        return f"(({inner} % 5) + 5)"

    def _int_expr(self, variables, depth: int, safe: bool) -> str:
        rng = self.rng
        if depth <= 0 or rng.random() < 0.3:
            return self._int_leaf(variables, safe)
        if rng.random() < 0.15:
            return f"(-{self._int_expr(variables, depth - 1, safe)})"
        op = rng.choice(("+", "-", "*", "/", "%", "+", "-", "*"))
        left = self._int_expr(variables, depth - 1, safe)
        if op in ("/", "%"):
            right = (self._safe_denominator(variables, depth - 1) if safe
                     else self._int_expr(variables, depth - 1, safe=False))
        else:
            right = self._int_expr(variables, depth - 1, safe)
        return f"({left} {op} {right})"

    def _bool_expr(self, variables, depth: int, safe: bool) -> str:
        rng = self.rng
        if depth <= 0 or rng.random() < 0.55:
            op = rng.choice(_COMPARISONS)
            left = self._int_expr(variables, 1, safe)
            right = self._int_expr(variables, 1, safe)
            return f"({left} {op} {right})"
        roll = rng.random()
        if roll < 0.4:
            return ("(%s && %s)" % (self._bool_expr(variables, depth - 1, safe),
                                    self._bool_expr(variables, depth - 1, safe)))
        if roll < 0.7:
            return ("(%s || %s)" % (self._bool_expr(variables, depth - 1, safe),
                                    self._bool_expr(variables, depth - 1, safe)))
        if roll < 0.85:
            return f"(!{self._bool_expr(variables, depth - 1, safe)})"
        return rng.choice(("true", "false"))

    # -- statements --

    def _emit(self, indent: str, text: str) -> None:
        self.lines.append(indent + text)

    def _assignment(self, indent: str, target: str, variables, safe: bool) -> None:
        expr = self._int_expr(variables, 2, safe)
        self._emit(indent, f"{target} = {expr};")

    def _emit_if(self, indent: str, variables, safe: bool) -> None:
        self._emit(indent, f"if {self._bool_expr(variables, 2, safe)} {{")
        body = indent + "    "
        if self.rng.random() < 0.4:
            local = self._fresh_name("t")
            self._emit(body, f"let mut {local}: i64 = {self._int_expr(variables, 1, safe)};")
            self._emit(body, f"acc = acc + {local};")
        else:
            self._assignment(body, "acc", variables, safe)
        self._emit(indent, "} else {")
        self._assignment(body, self.rng.choice(_INT_VARS), variables, safe)
        self._emit(indent, "}")

    def _emit_loop(self, indent: str, counter: str, variables, safe: bool,
                   bound: int | None = None) -> None:
        """Bounded while: the counter is only (re)set to 0 and incremented
        by 1 along every path through the body, so loops always terminate
        (a trap may still cut a risky body short)."""
        if bound is None:
            bound = self.rng.randint(2, 6) if safe else self.rng.randint(2, 9)
        body_vars = tuple(variables) + (counter,)
        self._emit(indent, f"{counter} = 0;")
        self._emit(indent, f"while {counter} < {bound} {{")
        body = indent + "    "
        for _ in range(self.rng.randint(1, 2)):
            self._assignment(body, self.rng.choice(_INT_VARS), body_vars, safe)
        if self.rng.random() < 0.8:
            self._emit_if(body, body_vars, safe)
        if self.rng.random() < 0.25:
            self._emit(body, "print(acc);")
        self._emit(body, f"{counter} = {counter} + 1;")
        self._emit(indent, "}")

    def _emit_forced_trap(self, indent: str) -> None:
        target = self._fresh_name("risky")
        if self.forced_div0:
            expr = self.rng.choice((
                "v0 / (v1 - v1)",
                "v2 / 0",
                "acc % (v0 - v0)",
                "v1 % 0",
            ))
        else:
            expr = self.rng.choice((
                "9223372036854775807 + 1",
                "3037000500 * 3037000500",
                "-9223372036854775808 / -1",
            ))
        self._emit(indent, f"let mut {target}: i64 = {expr};")
        self._emit(indent, f"print({target});")

    # -- whole program --

    def build(self) -> str:
        rng = self.rng
        safe_prefix = not self.risky
        self._emit("", "fn main() {")
        self._emit("    ", f"print({self.seed});")
        for name in _INT_VARS:
            init = rng.randint(-9, 9) if name != "acc" else 0
            self._emit("    ", f"let mut {name}: i64 = {init};")
        for counter in _COUNTERS:
            self._emit("    ", f"let mut {counter}: i64 = 0;")

        # Guaranteed division in every program (safe denominator, so it
        # executes successfully even in the risky/forced-trap shapes --
        # those trap later, on their own statements).
        denom = self._safe_denominator(_INT_VARS, 1)
        self._emit("    ", f"acc = acc + (v0 / {denom});")

        # Straight-line prefix. Risky programs get one safe assignment
        # first, then assignments that may trap div0/overflow; every
        # other shape stays in provably non-overflowing territory.
        if self.risky:
            self._assignment("    ", rng.choice(_INT_VARS), _INT_VARS, safe=True)
            for _ in range(2):
                self._assignment("    ", rng.choice(_INT_VARS), _INT_VARS, safe=False)
        else:
            for _ in range(rng.randint(1, 3)):
                self._assignment("    ", rng.choice(_INT_VARS), _INT_VARS, safe=True)

        self._emit_loop("    ", "i0", _INT_VARS, safe=safe_prefix,
                        bound=rng.randint(8, 14) if self.loop_heavy else None)
        if self.loop_heavy:
            # Nested bounded loop: j0 is reset before the inner while.
            self._emit("    ", "while i0 < 3 {")
            self._emit_loop("        ", "j0", _INT_VARS, safe=True,
                            bound=rng.randint(3, 8))
            self._emit("        ", "i0 = i0 + 1;")
            self._emit("    ", "}")
        self._emit_if("    ", _INT_VARS, safe=safe_prefix)

        if self.forced_div0 or self.forced_overflow:
            self._emit_forced_trap("    ")

        self._emit("    ", "print(acc);")
        self._emit("    ", "print(v0);")
        self._emit("    ", f"print({self._bool_expr(_INT_VARS, 1, safe=safe_prefix)});")
        self._emit("", "}")
        return "\n".join(self.lines) + "\n"


def generate_program(seed: int) -> str:
    """One random Nova-subset program, fully determined by ``seed``."""
    return _ProgramBuilder(seed).build()


def run_oracle_cli(source: str) -> subprocess.CompletedProcess:
    """Run the oracle CLI (src/oracle) on ``source`` via stdin."""
    env = dict(os.environ)
    existing = env.get("PYTHONPATH")
    env["PYTHONPATH"] = str(SRC_DIR) if not existing else str(SRC_DIR) + os.pathsep + existing
    return subprocess.run(
        [sys.executable, "-m", "oracle", "-"],
        input=source,
        capture_output=True,
        text=True,
        env=env,
        cwd=str(ROOT),
        timeout=CLI_TIMEOUT_SECONDS,
        check=False,
    )


class TestOracleFuzz(unittest.TestCase):
    """Seeded fuzz: no host crash, traps exit 101, double-run identical."""

    def test_oracle_package_present(self):
        self.assertTrue((ORACLE_DIR / "__main__.py").is_file(), ORACLE_DIR)
        self.assertTrue((ORACLE_DIR / "interpreter.py").is_file(), ORACLE_DIR)

    def test_generator_is_seeded_deterministic_and_varied(self):
        for seed in (SEED_BASE, SEED_BASE + 1, SEED_BASE + 23, 0, 1, 12345, -7):
            with self.subTest(seed=seed):
                first = generate_program(seed)
                self.assertEqual(first, generate_program(seed))
                self.assertIn("while", first)
                self.assertIn("if ", first)
                self.assertIn("print(", first)
                self.assertTrue("/" in first or "%" in first, first)
        sources = [generate_program(SEED_BASE + i) for i in range(24)]
        # The printed seed line alone makes all of these distinct.
        self.assertEqual(len(set(sources)), len(sources))

    def _run_checked(self, seed: int, source: str, run_no: int) -> subprocess.CompletedProcess:
        try:
            result = run_oracle_cli(source)
        except subprocess.TimeoutExpired as exc:
            self.fail(
                f"oracle timed out after {CLI_TIMEOUT_SECONDS}s "
                f"(seed={seed}, run={run_no})\nsource:\n{source}\n"
                f"stdout={exc.stdout!r} stderr={exc.stderr!r}")
        with self.subTest(seed=seed, run=run_no):
            # Negative returncode means killed by a signal (host crash),
            # e.g. -11 for SIGSEGV. Any other unmodelled code (1 for an
            # uncaught Python exception, 2 for a parse error in a program
            # the generator believes is valid) is also a failure.
            self.assertGreaterEqual(
                result.returncode, 0,
                f"host crash (signal {-result.returncode}) seed={seed} run={run_no}\n"
                f"source:\n{source}\nstdout={result.stdout!r} stderr={result.stderr!r}")
            self.assertIn(
                result.returncode, ALLOWED_EXIT_CODES,
                f"unexpected exit code seed={seed} run={run_no}\n"
                f"source:\n{source}\nstdout={result.stdout!r} stderr={result.stderr!r}")
            self.assertNotIn("Traceback", result.stderr,
                             f"python traceback seed={seed} run={run_no}\n"
                             f"source:\n{source}\nstderr={result.stderr!r}")
            if result.returncode == 101:
                match = TRAP_RE.match(result.stderr)
                self.assertIsNotNone(
                    match,
                    f"exit 101 without 'trap: <kind>: ...' stderr seed={seed} run={run_no}\n"
                    f"source:\n{source}\nstderr={result.stderr!r}")
                self.assertIn(
                    match.group(1), ALLOWED_TRAP_KINDS,
                    f"unexpected trap kind seed={seed} run={run_no}\n"
                    f"source:\n{source}\nstderr={result.stderr!r}")
            else:
                self.assertEqual(
                    result.stderr, "",
                    f"clean exit with stderr output seed={seed} run={run_no}\n"
                    f"source:\n{source}\nstderr={result.stderr!r}")
        return result

    def test_fuzz_seeds_no_crash_traps101_deterministic(self):
        self.assertGreaterEqual(NUM_SEEDS, 200)
        exit_counts: Counter = Counter()
        trap_counts: Counter = Counter()
        feature_counts: Counter = Counter()

        for index in range(NUM_SEEDS):
            seed = SEED_BASE + index
            source = generate_program(seed)
            if "while" in source:
                feature_counts["while"] += 1
            if "if " in source:
                feature_counts["if"] += 1
            if "/" in source or "%" in source:
                feature_counts["div_or_mod"] += 1

            first = self._run_checked(seed, source, run_no=1)
            second = self._run_checked(seed, source, run_no=2)
            with self.subTest(seed=seed, run="determinism"):
                self.assertEqual(
                    (first.returncode, first.stdout, first.stderr),
                    (second.returncode, second.stdout, second.stderr),
                    f"non-deterministic oracle output seed={seed}\n"
                    f"source:\n{source}\n"
                    f"run1=({first.returncode}, {first.stdout!r}, {first.stderr!r})\n"
                    f"run2=({second.returncode}, {second.stdout!r}, {second.stderr!r})")

            exit_counts[first.returncode] += 1
            if first.returncode == 101:
                trap_counts[TRAP_RE.match(first.stderr).group(1)] += 1

        # Coverage guaranteed by the seed-residue shapes in _ProgramBuilder:
        # 240 seeds = 10 cycles of 24 shapes. If a future generator change
        # silently stops producing a class, this fails instead of passing
        # vacuously over 240 identical trivial programs.
        self.assertEqual(feature_counts["while"], NUM_SEEDS, dict(feature_counts))
        self.assertEqual(feature_counts["if"], NUM_SEEDS, dict(feature_counts))
        self.assertGreater(feature_counts["div_or_mod"], 0, dict(feature_counts))
        self.assertGreater(exit_counts[0], 0, dict(exit_counts))
        self.assertGreater(exit_counts[101], 0, dict(exit_counts))
        self.assertEqual(sum(exit_counts.values()), NUM_SEEDS, dict(exit_counts))
        self.assertGreater(trap_counts["div0"], 0, dict(trap_counts))
        self.assertGreater(trap_counts["overflow"], 0, dict(trap_counts))


if __name__ == "__main__":
    unittest.main()

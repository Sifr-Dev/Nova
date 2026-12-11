"""Three-way differential test: oracle vs MIR interpreter vs codegen ELF.

Every program in ``CASES`` (the intersection subset both other engines
document) is run three ways and must agree exactly on stdout bytes and
process exit code:

* (a) oracle -- ``oracle.interpreter.run_source`` over a ``FakeWorld``,
  the same engine the ``python3 -m oracle`` CLI wraps
  (``src/oracle/__main__.py``).  Lines printed before a trap stand.
* (b) MIR interpreter -- ``mir.lower_source`` verified and run via
  ``mir.interp.run_module`` at O0, and again after
  ``mir.transforms.optimize_copy(level=1, verify=True)`` at O1.  The
  O0 and O1 ``ExecResult``\\ s must be fully equal (kind/value/output/
  trap) before any exit mapping is applied.
* (c) codegen ELF -- ``codegen.compile_source`` bytes written out,
  chmodded and executed as a subprocess (never a signal death).

Subset rules (outside the intersection and therefore excluded):
effect sets are declared on every fn (pure ``!{}``, printing
``!{IoWrite}`` -- the MIR verifier requires a declared set for print
effects, and oracle/codegen accept the same spelling); ``print``
takes an i64/Bool expression or a string *literal* (codegen rejects
string variables/equality); ``if`` is a statement (the oracle parses
``if`` as a value only in the checker grammar); ``main`` is either a
unit fn (falls off the end -> 0) or returns ``Result<...>``.

Result-main exit seam (the one place a raw exit cannot agree): the
spec (``spec/SEMANTICS.md`` SM-D2) and the oracle CLI treat a main
returning ``Err`` as orderly completion, exit 0 -- ``Err`` is a value.
Codegen maps ``Ok`` main -> 0 and ``Err``/``fail`` main -> 1
(``src/codegen/tests/test_result_main.py``), and the MIR interpreter
has no process exit at all.  The oracle and MIR legs therefore map
their *actual* outcomes to process exits under codegen's convention
(trap -> 101, ``fail``/``Err`` -> 1, anything else -> 0, derived from
the returned value, so a wrong Ok/Err still fails the test).
``test_oracle_cli_result_main_exit_seam`` pins the raw CLI behaviour
(exit 0) against the ELF (exit 1) so this mapping cannot hide drift.
All other cases (unit mains, traps) map to the raw CLI exits.

Run from <Nova>/:
    PYTHONPATH=src python3 -m unittest tests.test_mir_codegen_diff -v
Binary-execution tests are skipped off Linux/x86-64.
"""
import os
import platform
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent            # tests/
ROOT = TESTS_DIR.parent                                # <Nova>/
SRC_DIR = ROOT / "src"                                 # src/
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from codegen import CodegenError, ParseError as CodegenParseError  # noqa: E402
from codegen import compile_source  # noqa: E402
from mir import (  # noqa: E402
    LowerError, MirError, MirResult, lower_source, optimize_copy,
    run_module, verify_module,
)
from oracle.interpreter import (  # noqa: E402
    EnumValue, FakeWorld, ParseError as OracleParseError, Trap, run_source,
)

RUN_OK = sys.platform.startswith("linux") \
    and platform.machine() in ("x86_64", "AMD64")
ELF_TIMEOUT = 10
ENV = {**os.environ, "PYTHONPATH": str(SRC_DIR)}
__all__ = ["TestMirCodegenDiff", "CASES"]


# --------------------------------------------------------------------- cases
# name -> source.  Every fn carries an explicit effect set; helpers are
# defined before use; loops are bounded counter loops (or trap out).
CASES = {
    # -- fib / recursion ------------------------------------------------
    "fib_edges_and_10": (
        "fn fib(n: i64) -> i64 !{} { if n < 2 { return n; } "
        "return fib(n - 1) + fib(n - 2); } "
        "fn main() !{IoWrite} { print(fib(0)); print(fib(1)); "
        "print(fib(6)); print(fib(10)); }"
    ),
    "sumdown_recursion": (
        "fn sum(n: i64) -> i64 !{} { if n <= 0 { return 0; } "
        "return n + sum(n - 1); } "
        "fn main() !{IoWrite} { print(sum(100)); }"
    ),
    "factorial_recursion": (
        "fn fact(n: i64) -> i64 !{} { if n <= 1 { return 1; } "
        "return n * fact(n - 1); } "
        "fn main() !{IoWrite} { print(fact(5)); print(fact(0)); }"
    ),
    "countdown_recursion": (
        "fn countdown(n: i64) -> i64 !{} { if n <= 0 { return 0; } "
        "return 1 + countdown(n - 1); } "
        "fn main() !{IoWrite} { print(countdown(7)); }"
    ),
    # -- loopsum / while / if ------------------------------------------
    "loopsum_while_lt": (
        "fn main() !{IoWrite} { let mut i: i64 = 0; let mut s: i64 = 0; "
        "while i < 10 { s = s + i; i = i + 1; } print(s); }"
    ),
    "loopsum_while_100": (
        "fn main() !{IoWrite} { let mut i: i64 = 0; let mut s: i64 = 0; "
        "while i < 100 { s = s + i; i = i + 1; } print(s); }"
    ),
    "nested_loops": (
        "fn main() !{IoWrite} { let mut i: i64 = 0; let mut s: i64 = 0; "
        "while i < 3 { let mut j: i64 = 0; "
        "while j < 3 { s = s + i * 10 + j; j = j + 1; } i = i + 1; } "
        "print(s); }"
    ),
    "while_break_continue": (
        "fn main() !{IoWrite} { let mut i: i64 = 0; let mut s: i64 = 0; "
        "while i < 10 { i = i + 1; if i == 3 { continue; } "
        "if i == 8 { break; } s = s + i; } print(s); }"
    ),
    "while_false_body_never_runs": (
        "fn main() !{IoWrite} { let mut i: i64 = 0; "
        "while i > 0 { print(9); i = i - 1; } print(\"after\"); }"
    ),
    "loop_swap_phis": (
        "fn main() !{IoWrite} { let mut x: i64 = 1; let mut y: i64 = 2; "
        "let mut i: i64 = 0; while i < 4 { let t: i64 = x; x = y; y = t; "
        "i = i + 1; } print(x); print(y); }"
    ),
    "if_elif_else_chain": (
        "fn main() !{IoWrite} { let x: i64 = 2; "
        "if x == 1 { print(1); } else if x == 2 { print(2); } "
        "else { print(3); } }"
    ),
    "if_no_else_assign_helper": (
        "fn g(x: i64) -> i64 !{} { let mut v: i64 = x; "
        "if v > 3 { v = v * 2; } v } "
        "fn main() !{IoWrite} { print(g(5)); print(g(2)); }"
    ),
    "nested_if_stmt": (
        "fn main() !{IoWrite} { let x: i64 = 7; "
        "if x > 10 { print(1); } else { if x > 5 { print(2); } "
        "else { print(3); } } }"
    ),
    "short_circuit_guard_loop": (
        "fn main() !{IoWrite} { let mut i: i64 = 3; "
        "while i != 0 && 10 / i > 1 { print(i); i = i - 1; } "
        "print(\"end\"); }"
    ),
    # -- arithmetic / bool / strings ------------------------------------
    "arith_const_and_trunc_divmod": (
        "fn main() !{IoWrite} { print((1 + 2) * (3 + 4) - 5); "
        "print(-7 / 2); print(-7 % 2); print(7 / -2); print(7 % -2); }"
    ),
    "int64_min_valid_ops": (
        "fn main() !{IoWrite} { "
        "print((-9223372036854775807 - 1) / 1); "
        "print((-9223372036854775807 - 1) % 1); "
        "print(-9223372036854775807 + 1); }"
    ),
    "bool_ops_and_prints": (
        "fn main() !{IoWrite} { let mut b: Bool = true; b = b && false; "
        "print(b); print((1 < 2) == true); print(!(3 >= 4)); "
        "print(1 < 2); print(true); }"
    ),
    "short_circuit_skips_traps": (
        "fn main() !{IoWrite} { print(false && (1 / 0 == 0)); "
        "print(true || (1 / 0 == 0)); "
        "if false && (1 / 0 == 0) { print(1); } else { print(2); } }"
    ),
    "string_literal_prints": (
        "fn main() !{IoWrite} { print(\"hi there!\"); print(\"\"); "
        "print(\"nova\"); }"
    ),
    "cse_identities_and_dead_pure": (
        "fn f(x: i64) -> i64 !{} { let a: i64 = (x + 0) * 1; "
        "let b: i64 = a + a; return b + (x + 0) * 1; } "
        "fn main() !{IoWrite} { let dead: i64 = 40 + 2; "
        "print(f(21)); print(f(0)); }"
    ),
    "helper_calls_not_cse_d": (
        "fn g(x: i64) -> i64 !{IoWrite} { print(x); return x; } "
        "fn main() !{IoWrite} { print(g(1) + g(1)); }"
    ),
    # -- traps (exit 101 from all three; prior prints stand) ------------
    "trap_div0_after_print": (
        "fn main() !{IoWrite} { print(\"before\"); print(1 / 0); }"
    ),
    "trap_mod0_after_print": (
        "fn main() !{IoWrite} { print(\"before\"); print(5 % 0); }"
    ),
    "trap_overflow_add_const": (
        "fn main() !{IoWrite} { print(7); "
        "print(9223372036854775807 + 1); }"
    ),
    "trap_overflow_mul_var": (
        "fn f(a: i64, b: i64) -> i64 !{} { return a * b; } "
        "fn main() !{IoWrite} { print(f(4611686018427387904, 4)); }"
    ),
    "trap_overflow_sub_var": (
        "fn main() !{IoWrite} { let x: i64 = -9223372036854775807; "
        "print(x - 2); }"
    ),
    "trap_neg_int64_min": (
        "fn main() !{IoWrite} { let x: i64 = -9223372036854775807 - 1; "
        "print(-x); }"
    ),
    "trap_int64_min_div_neg1": (
        "fn main() !{IoWrite} { print(\"pre\"); "
        "print((-9223372036854775807 - 1) / -1); }"
    ),
    "trap_int64_min_mod_neg1": (
        "fn main() !{IoWrite} { print(\"pre\"); "
        "print((-9223372036854775807 - 1) % -1); }"
    ),
    "trap_in_helper": (
        "fn f(a: i64) -> i64 !{} { return a + 1; } "
        "fn main() !{IoWrite} { print(\"x\"); "
        "print(f(9223372036854775807)); }"
    ),
    "trap_in_loop_cond": (
        "fn main() !{IoWrite} { let mut i: i64 = 3; "
        "while 10 / i > 1 { print(i); i = i - 1; } print(\"done\"); }"
    ),
    "trap_dead_let": (
        "fn main() !{IoWrite} { let y: i64 = 1 / 0; print(1); }"
    ),
    "trap_zero_mul_preserves_trap": (
        "fn main() !{IoWrite} { print((1 / 0) * 0); }"
    ),
    # -- Result: ? / fail ----------------------------------------------
    "result_ok_simple_q": (
        "fn inner() -> Result<i64, str> !{} { Ok(41) } "
        "fn main() -> Result<Unit, str> !{IoWrite} { "
        "print(inner()?); Ok(()) }"
    ),
    "result_q_two_hops": (
        "fn inner(x: i64) -> Result<i64, str> !{} { "
        "if x < 0 { fail \"neg\"; } Ok(x + 1) } "
        "fn mid(x: i64) -> Result<i64, str> !{} { "
        "let v = inner(x)?; Ok(v * 2) } "
        "fn main() -> Result<Unit, str> !{IoWrite} { "
        "let v = mid(20)?; print(v); Ok(()) }"
    ),
    "result_q_on_param_ok": (
        "fn h(r: Result<i64, str>) -> Result<i64, str> !{} { "
        "let v = r?; Ok(v + 1) } "
        "fn main() -> Result<Unit, str> !{IoWrite} { "
        "print(h(Ok(41))?); Ok(()) }"
    ),
    "result_q_on_param_err": (
        "fn h(r: Result<i64, str>) -> Result<i64, str> !{} { "
        "let v = r?; Ok(v + 1) } "
        "fn main() -> Result<Unit, str> !{IoWrite} { "
        "print(h(Err(\"x\"))?); Ok(()) }"
    ),
    "result_if_fail_after_prints": (
        "fn f(x: i64) -> Result<i64, str> !{} { "
        "if x < 0 { fail \"neg\"; } Ok(x + 1) } "
        "fn main() -> Result<Unit, str> !{IoWrite} { "
        "print(\"start\"); print(f(5)?); print(f(0 - 1)?); Ok(()) }"
    ),
    "result_fail_in_main": (
        "fn main() -> Result<Unit, str> !{IoWrite} { "
        "print(\"before\"); fail \"no\"; }"
    ),
    "result_err_return_main": (
        "fn main() -> Result<Unit, str> !{IoWrite} { "
        "print(\"before\"); return Err(\"boom\"); }"
    ),
    "result_q_in_while_ok": (
        "fn f() -> Result<i64, str> !{} { Ok(1) } "
        "fn g() -> Result<i64, str> !{} { let mut s: i64 = 0; "
        "let mut i: i64 = 0; while i < 3 { let v = f()?; s = s + v; "
        "i = i + 1; } Ok(s) } "
        "fn main() -> Result<Unit, str> !{IoWrite} { "
        "print(g()?); Ok(()) }"
    ),
    "result_q_in_while_err": (
        "fn f(n: i64) -> Result<i64, str> !{} { "
        "if n < 2 { Ok(n + 10) } else { Err(\"big\") } } "
        "fn g() -> Result<i64, str> !{} { let mut s: i64 = 0; "
        "let mut i: i64 = 0; while i < 5 { let v = f(i)?; s = s + v; "
        "i = i + 1; } Ok(s) } "
        "fn main() -> Result<Unit, str> !{IoWrite} { "
        "print(g()?); Ok(()) }"
    ),
    "result_recursive_q": (
        "fn f(n: i64) -> Result<i64, str> !{} { "
        "if n <= 0 { return Ok(0); } let v = f(n - 1)?; Ok(v + 1) } "
        "fn main() -> Result<Unit, str> !{IoWrite} { "
        "print(f(5)?); Ok(()) }"
    ),
    "result_q_inside_ok": (
        "fn inner() -> Result<i64, str> !{} { Ok(41) } "
        "fn outer() -> Result<i64, str> !{} { "
        "return Ok(inner()? + 1); } "
        "fn main() -> Result<Unit, str> !{IoWrite} { "
        "print(outer()?); Ok(()) }"
    ),
    "result_discard_failed_helper": (
        "fn inner() -> Result<i64, str> !{IoWrite} { print(\"in\"); "
        "fail \"x\"; } "
        "fn main() !{IoWrite} { print(\"pre\"); inner(); "
        "print(\"post\"); }"
    ),
}


# ------------------------------------------------------------------- runners
def _run_oracle(test, source, tag):
    """(exit, stdout bytes) from the oracle interpreter.

    Exit mapping (see module docstring): Trap -> 101; a returned
    ``Err(..)`` value -> 1; anything else -> 0.
    """
    world = FakeWorld()
    try:
        result = run_source(source, world=world)
    except Trap:
        return 101, world.output.encode("utf-8")
    except OracleParseError as e:
        test.fail(f"{tag}: oracle parse error: {e}\nsource:\n{source}")
    value = result.value
    code = 1 if isinstance(value, EnumValue) and value.variant == "Err" else 0
    return code, world.output.encode("utf-8")


def _mir_exit(res) -> int:
    """ExecResult -> process exit under codegen's main convention."""
    if res.kind == "trap":
        return 101
    if res.kind == "fail":
        return 1
    if isinstance(res.value, MirResult) and not res.value.ok:
        return 1
    return 0


def _run_mir(test, source, tag):
    """(exit, stdout bytes) from MIR interp; asserts O0 == O1 exactly."""
    try:
        o0_mod = lower_source(source)
        verify_module(o0_mod)
        r0 = run_module(o0_mod)
        o1_mod = optimize_copy(o0_mod, level=1, verify=True)
        r1 = run_module(o1_mod)
    except (LowerError, MirError) as e:
        test.fail(f"{tag}: MIR lower/verify failed: {e}\nsource:\n{source}")
    except Exception as e:  # interp/internal errors need the source too
        test.fail(f"{tag}: MIR interp raised {e!r}\nsource:\n{source}")
    test.assertEqual(
        r1, r0, f"{tag}: MIR O1 result differs from O0\nsource:\n{source}")
    stdout = "".join(f"{line}\n" for line in r0.output).encode("utf-8")
    return _mir_exit(r0), stdout


def _run_elf(test, source, tag, workdir: Path):
    """(exit, stdout bytes) from the codegen ELF for `source`."""
    try:
        data = compile_source(source)
    except (CodegenError, CodegenParseError) as e:
        test.fail(f"{tag}: codegen rejected a subset program: {e}\n"
                  f"source:\n{source}")
    exe_path = workdir / f"{tag}.elf"
    exe_path.write_bytes(data)
    exe_path.chmod(0o755)
    try:
        r = subprocess.run([str(exe_path)], capture_output=True,
                           timeout=ELF_TIMEOUT)
    except subprocess.TimeoutExpired:
        test.fail(f"{tag}: ELF timed out after {ELF_TIMEOUT}s\n"
                  f"source:\n{source}")
    if r.returncode < 0:
        test.fail(f"{tag}: ELF killed by signal {-r.returncode}\n"
                  f"source:\n{source}")
    return r.returncode, r.stdout


# --------------------------------------------------------------------- tests
@unittest.skipUnless(RUN_OK, "needs a Linux x86-64 host to run the ELF")
class TestMirCodegenDiff(unittest.TestCase):

    def test_three_way_cases_match(self):
        traps = errs = oks = 0
        with tempfile.TemporaryDirectory() as d:
            workdir = Path(d)
            for tag, source in CASES.items():
                with self.subTest(case=tag):
                    oracle = _run_oracle(self, source, tag)
                    mir = _run_mir(self, source, tag)
                    elf = _run_elf(self, source, tag, workdir)
                    self.assertEqual(
                        mir, oracle,
                        f"{tag}: MIR (exit={mir[0]}, stdout={mir[1]!r}) "
                        f"!= oracle (exit={oracle[0]}, "
                        f"stdout={oracle[1]!r})\nsource:\n{source}")
                    self.assertEqual(
                        elf, oracle,
                        f"{tag}: ELF (exit={elf[0]}, stdout={elf[1]!r}) "
                        f"!= oracle (exit={oracle[0]}, "
                        f"stdout={oracle[1]!r})\nsource:\n{source}")
                    if oracle[0] == 101:
                        traps += 1
                    elif oracle[0] == 1:
                        errs += 1
                    else:
                        oks += 1
        # The corpus must actually cover all three outcomes.
        self.assertGreaterEqual(len(CASES), 30, f"only {len(CASES)} cases")
        self.assertGreaterEqual(traps, 8, f"only {traps} trapping cases")
        self.assertGreaterEqual(errs, 3, f"only {errs} Err/fail cases")
        self.assertGreaterEqual(oks, 10, f"only {oks} successful cases")

    def test_oracle_cli_result_main_exit_seam(self):
        """Pin the documented seam: oracle CLI exits 0 for an Err main
        (spec SM-D2: Err is a value), codegen ELF exits 1, stdout
        identical.  The mapped oracle/MIR legs agree with the ELF."""
        source = CASES["result_err_return_main"]
        with tempfile.TemporaryDirectory() as d:
            workdir = Path(d)
            src_path = workdir / "seam.nova"
            src_path.write_text(source, encoding="utf-8")
            cli = subprocess.run(
                [sys.executable, "-m", "oracle", str(src_path)],
                capture_output=True, timeout=ELF_TIMEOUT,
                env=ENV, cwd=ROOT)
            self.assertEqual((cli.returncode, cli.stdout), (0, b"before\n"),
                             f"oracle CLI seam changed\nsource:\n{source}")
            elf = _run_elf(self, source, "seam", workdir)
            self.assertEqual(elf, (1, b"before\n"),
                             f"ELF seam changed\nsource:\n{source}")
            self.assertEqual(_run_oracle(self, source, "seam"), elf,
                             f"mapped oracle != ELF\nsource:\n{source}")
            self.assertEqual(_run_mir(self, source, "seam"), elf,
                             f"mapped MIR != ELF\nsource:\n{source}")


if __name__ == "__main__":
    unittest.main()

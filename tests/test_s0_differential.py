"""S0-seed differential tests: O0 oracle expected vs. s0seed ELF output.

Run from <Nova>/:
    python3 -m unittest tests.test_s0_differential -v
    python3 -m pytest tests/test_s0_differential.py -v
    python3 -m unittest discover -s tests -p 'test_s0_differential.py' -v

Scope (see src/s0seed/README.md): the Rust seed in src/s0seed/ is a
pre-freeze, narrowed subset -- NOT the full F0 of spec/BOOTSTRAP.md
SS3. This module differentially tests every program the seed claims
(its examples/ plus the inline case programs of its tests/e2e.rs)
against the O0 oracle (src/oracle/), and pins the exact places where
the seed (or the oracle) is currently incomplete:

* CORE / TRAP cases: oracle and ELF must agree exactly on stdout
  bytes and exit code. Oracle expectation is derived by running the
  oracle (``run_source`` + FakeWorld), never hardcoded: Trap ->
  exit 101 with whatever was printed before the trap; success ->
  main()'s return value mapped as the ELF process exit does
  (``None`` -> 0, ``Bool`` -> 1/0, ``i64`` -> value & 0xFF,
  ``Result::Ok(v)`` -> v's mapping, ``Result::Err(..)`` -> 101; the
  oracle CLI discards the value and always exits 0, but e2e.rs pins
  the return-as-exit-code semantics the ELF implements).
* ORACLE_GAP cases: oracle *parser* cannot yet express these
  spec/seed constructs (compound assignment ``+=``..., if-*expression*,
  bare blocks). The exact e2e.rs sources are compiled by s0seed and
  checked against the stdout/exit pinned in e2e.rs. If the oracle
  learns the construct, the case graduates to a plain differential
  assertion (accepted here).
* MISSING_FEATURE cases: constructs in GRAMMAR / BOOTSTRAP SS3.1
  at or beyond the narrowed seed boundary (for-in, defer, Model B
  concurrency, >6 SysV-register params, non-i64 integer types, tuple
  types, generics, floats, sleep, ...), plus newly landed features
  retained as differential probes. For an unimplemented feature the
  invariant asserted today is fail-closed: s0seed exits 2, publishes
  no output file, and (where the diagnostic is stable) names the
  missing feature.
  If/when a feature lands, the same case must instead produce an
  ELF whose stdout/exit match the oracle (or the pinned intent
  where the oracle cannot parse the construct yet). Any third
  outcome -- silent miscompile, partial output, wrong run -- FAILs.
* KNOWN_DIVERGENCE cases: the seed's documented minimal type
  checking (README: conditions tested for non-zero, no effect
  enforcement) accepts programs the oracle traps on (exit 101), and
  its literal-brace string handling differs from oracle interpolation.
  Each case pins the current divergent ELF outcome exactly; an
  oracle-correct outcome is also accepted (checker/semantics landed),
  any other outcome FAILs. Cases to move to CORE when the seed bars
  them statically / traps them identically: non-Bool conditions,
  ``1 && 0``, ``1 == true``, assigning a parameter, and interpolated
  string braces. (``true + 1`` has graduated: the seed now rejects
  Bool arithmetic statically with exit 2 and no output; it is pinned
  as a fail-closed-or-oracle-match probe in MISSING_FEATURE_CASES.)

The s0seed binary is built fresh (``cargo build`` in src/s0seed/,
std-only, no network) unless S0SEED_BIN names a prebuilt binary or
the existing target/debug (resp. release) binary is newer than all
seed sources. A stale binary is never silently trusted. Execution
tests require Linux x86-64, like the codegen tests.
"""
import importlib.util
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT / "src"
S0SEED_DIR = SRC_DIR / "s0seed"
S0_EXAMPLES = S0SEED_DIR / "examples"
ORACLE_EXAMPLES = SRC_DIR / "oracle" / "examples"
sys.path.insert(0, str(SRC_DIR))

from oracle import (EnumValue, FakeWorld, ParseError, Trap,  # noqa: E402
                    run_source)

RUN_OK = sys.platform.startswith("linux") \
    and platform.machine() in ("x86_64", "AMD64")
COMPILE_TIMEOUT = 120
RUN_TIMEOUT = 10


def _load_tool(name, filename):
    spec = importlib.util.spec_from_file_location(name, ROOT / "tools" / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _s0seed_binary() -> Path:
    """Prebuilt binary if S0SEED_BIN/fresh, else a fresh `cargo build`."""
    override = os.environ.get("S0SEED_BIN")
    if override:
        path = Path(override)
        if not path.is_file():
            raise AssertionError(f"S0SEED_BIN does not exist: {path}")
        return path
    candidates = [S0SEED_DIR / "target" / "debug" / "s0seed",
                  S0SEED_DIR / "target" / "release" / "s0seed"]
    sources = sorted(S0SEED_DIR.glob("src/*.rs")) + \
        [S0SEED_DIR / "Cargo.toml", S0SEED_DIR / "Cargo.lock"]
    newest_src = max((p.stat().st_mtime for p in sources if p.exists()),
                     default=0)
    for cand in candidates:
        if cand.is_file() and cand.stat().st_mtime >= newest_src:
            return cand
    cargo = shutil.which("cargo")
    if cargo is None:
        raise AssertionError(
            "cargo not found and no fresh s0seed binary under "
            f"{S0SEED_DIR / 'target'}; cannot run differential tests")
    proc = subprocess.run([cargo, "build"], cwd=S0SEED_DIR,
                          capture_output=True, text=True,
                          timeout=600)
    if proc.returncode != 0:
        raise AssertionError(
            f"s0seed `cargo build` failed (exit {proc.returncode}); "
            f"refusing to test a stale binary:\n{proc.stdout}\n{proc.stderr}")
    if not candidates[0].is_file():
        raise AssertionError(f"cargo build produced no {candidates[0]}")
    return candidates[0]


def oracle_expected(source: str):
    """(stdout_bytes, exit_code) per the O0 oracle; raises ParseError."""
    world = FakeWorld()
    try:
        result = run_source(source, world=world)
    except Trap:
        return world.output.encode("utf-8"), Trap.exit_code
    value = result.value
    if (isinstance(value, EnumValue) and value.enum_name == "Result"
            and value.fields is None and len(value.args) == 1):
        if value.variant == "Err":
            return world.output.encode("utf-8"), 101
        if value.variant == "Ok":
            value = value.args[0]
    if value is None:
        code = 0
    elif type(value) is bool:            # before int: bool subclasses int
        code = 1 if value else 0
    elif type(value) is int:
        code = value & 0xFF
    else:
        raise AssertionError(f"oracle main returned unmappable {value!r}")
    return world.output.encode("utf-8"), code


# ----------------------------------------------------------------------
# Case programs. CORE/TRAP sources are the inline cases of
# src/s0seed/tests/e2e.rs (hello_matches_oracle, fib_matches_oracle,
# while_bool_and_arithmetic, checked_arithmetic_traps_101,
# return_code_and_if_expression) restated in oracle-supported
# spellings where noted, plus direct probes of the README subset.
# ----------------------------------------------------------------------

CORE_CASES = [
    ("while_loop", "fn main() { let mut s: i64 = 0; let mut i: i64 = 1; "
                   "while i <= 10 { s = s + i; i = i + 1; } print(s); }"),
    ("arithmetic", "fn main() { print(3 - 10); print(6 * 7); "
                   "print(17 % 5); print(17 / 5); }"),
    ("div_mod_negative", "fn main() { print(-7 / 2); print(-7 % 2); "
                         "print(7 / -2); print(7 % -2); }"),
    ("bool_print_and_ops",
     "fn main() { print(true); print(1 < 2); let b: Bool = false; "
     "print(b); print(!b); }"),
    ("bool_var_ops", "fn main() { let b: Bool = true; print(b && false); "
                     "print(b || false); print(!(1 < 2)); }"),
    ("comparisons_all", "fn main() { print(1 <= 1); print(2 >= 3); "
                        "print(3 != 3); print(3 == 3); }"),
    ("short_circuit", "fn main() { print(false && (1 / 0 == 0)); "
                      "print(true || (1 / 0 == 0)); }"),
    ("int_min_and_zero", "fn main() { print(0); print(0 - 5); "
                         "print(-9223372036854775807 - 1); "
                         "print(-9223372036854775808); }"),
    ("literals_bases", "fn main() { print(0x2A); print(0o52); "
                       "print(0b101010); print(1_000); }"),
    ("string_escapes_and_unicode",
     r'fn main() { print("a\tb\nc"); print("q\"z"); print("héllo"); }'),
    ("result_question",
     "fn f() -> Result<i64, str> { return Ok(1); } "
     "fn main() -> Result<Unit, str> { let x = f()?; print(x); Ok(()) }"),
    ("nested_and_forward_calls",
     "fn f(a: i64) -> i64 { return a * 2; } "
     "fn main() { print(f(f(f(3)))); print(g()); } "
     "fn g() -> i64 { return 7; }"),
    ("six_params", "fn f(a: i64, b: i64, c: i64, d: i64, e: i64, g: i64) "
                   "-> i64 { return a + b + c + d + e + g; } "
                   "fn main() { print(f(1, 2, 3, 4, 5, 6)); }"),
    ("recursion_deep", "fn cd(n: i64) -> i64 { if n <= 0 { return 0; } "
                       "return cd(n - 1); } fn main() { print(cd(100)); }"),
    ("break_continue", "fn main() { let mut i: i64 = 0; let mut s: i64 = 0; "
                       "while i < 10 { i = i + 1; if i == 3 { continue; } "
                       "if i == 6 { break; } s = s + i; } print(s); }"),
    ("else_if_stmt", "fn main() { let x: i64 = 2; if x == 1 { print(1); } "
                     "else if x == 2 { print(2); } else { print(3); } }"),
    ("if_stmt_helper", "fn add(a: i64, b: i64) -> i64 { return a + b; } "
                       "fn main() { let mut x: i64 = 0; "
                       "if add(1, 2) == 3 { x = 10; } else { x = 20; } "
                       "print(add(x, add(1, 2))); }"),
    ("tail_expr_fn", "fn f() -> i64 { 41 + 1 } fn main() { print(f()); }"),
    ("return_code_3", 'fn main() -> i64 { print("bye"); return 3; }'),
    ("return_tail_42", "fn main() -> i64 { 42 }"),
    ("return_bool_main_true", "fn main() -> Bool { return true; }"),
    ("return_bool_main_false", "fn main() -> Bool { return false; }"),
    ("return_negative_wraps_low8", "fn main() -> i64 { return -1; }"),
    ("return_256_wraps_low8", "fn main() -> i64 { return 256; }"),
    ("empty_and_unit_main", "fn main() { }"),
    ("let_type_inference", "fn main() { let x = 41; print(x + 1); }"),
    # Graduated from ORACLE_GAP_CASES: the oracle parser now accepts
    # bare blocks (verified: oracle (b"5\\n", 0) == ELF).
    ("bare_block", "fn main() { let mut x: i64 = 1; { x = 5; } print(x); }"),
]

TRAP_CASES = [  # oracle Trap (101) == ELF trap exit 101, prior prints kept
    ("trap_div0_after_print",
     'fn main() { print("before"); let x: i64 = 1 / 0; print(x); }'),
    ("trap_mod0", "fn main() { print(1 % 0); }"),
    ("trap_overflow_add", "fn main() { let x: i64 = 9223372036854775807; "
                          "print(x + 1); }"),
    ("trap_overflow_mul", "fn main() { print(9223372036854775807 * 2); }"),
    ("trap_overflow_sub", "fn main() { print(-9223372036854775807 - 2); }"),
    ("trap_min_div_neg1", "fn main() { let x: i64 = -9223372036854775807 - 1; "
                          "print(x / -1); }"),
    ("trap_min_mod_neg1", "fn main() { let x: i64 = -9223372036854775807 - 1; "
                          "print(x % -1); }"),
    ("trap_neg_min", "fn main() { let x: i64 = -9223372036854775807 - 1; "
                     "print(-x); }"),
]

# Exact e2e.rs sources the oracle *parser* rejects today (pinned
# stdout/exit are the e2e.rs expectations).
ORACLE_GAP_CASES = [
    ("while_compound_assign", "fn main() { let mut s: i64 = 0; "
     "let mut i: i64 = 1; while i <= 10 { s = s + i; i += 1; } print(s); }",
     b"55\n", 0),
    ("if_expression", "fn add(a: i64, b: i64) -> i64 { return a + b; } "
     "fn main() { let x: i64 = if add(1, 2) == 3 { 10 } else { 20 }; "
     "print(add(x, add(1, 2))); }", b"13\n", 0),
    ("compound_assign_all", "fn main() { let mut x: i64 = 10; x -= 3; "
     "x *= 2; x /= 7; x %= 4; print(x); }", b"2\n", 0),
]

# (name, source, feature, rejected_substrings, pinned_if_oracle_parse_error)
# pinned is None when the oracle judges the program (differential
# branch); substrings empty means any non-empty diagnostic.
MISSING_FEATURE_CASES = [
    ("str_value", 'fn main() { let s = "hi"; print(s); }',
     "str/String values", ["string literal is only supported"], None),
    ("str_typed_var", 'fn main() { let s: str = "hi"; print(s); }',
     "str typed variable", [], None),
    ("str_concat", 'fn main() { print("a" + "b"); }',
     "string concatenation", ["string literal is only supported"], None),
    ("str_compare", 'fn main() { print("a" < "b"); }',
     "string ordering comparisons (str ==/!= have landed)",
     ["string literal is only supported", "string ordering"], None),
    # Graduated from KNOWN_DIVERGENCE_CASES: Bool arithmetic is now
    # rejected statically (exit 2, no output, "arithmetic requires
    # i64 operands") instead of running as b"2\n". If the seed ever
    # traps it at runtime instead, the landed branch requires the
    # oracle outcome (b"", 101).
    ("bool_arithmetic", "fn main() { print(true + 1); }",
     "Bool arithmetic operands (statically rejected)",
     ["arithmetic requires integer operands"], None),
    ("print_unit_value", "fn f() { } fn main() { print(f()); }",
     "print of unit", ["unit type"], None),
    ("defer", "fn main() { defer print(1); print(2); }",
     "defer", ["`defer` is not supported"], None),
    ("chan_builtin", "fn main() { let ch = chan<i64>(capacity: 2); "
     "send(ch, 1); print(recv(ch)); }",
     "chan<T>(capacity:)", ["`chan` is not supported"], None),
    ("sleep_builtin", "fn main() { sleep(1); print(1); }",
     "sleep builtin", ["undefined fn `sleep`"], None),
    ("scope_spawn_select_concurrency",
     (ORACLE_EXAMPLES / "modelb.nova").read_text(encoding="utf-8")
     if (ORACLE_EXAMPLES / "modelb.nova").is_file() else
     "fn main() { scope { print(1); } }",
     "scope/spawn/select/shield", [], None),
    ("for_in_range", "fn main() { for i in 0..3 { print(i); } }",
     "for ... in / ranges", ["outside the S0 subset"], b"0\n1\n2\n"),
    ("match_expr", "fn main() { let x = match 1 { _ => 2 }; print(x); }",
     "match", ["`match` is not supported"], b"2\n"),
    ("struct_field", "struct P { x: i64 } fn main() { "
     "let p = P { x: 42 }; print(p.x); }",
     "struct declarations/fields", [], b"42\n"),
    ("enum_decl", "enum E { A } fn main() { print(1); }",
     "enum declarations", [], b"1\n"),
    ("const_decl", "const X: i64 = 1; fn main() { print(X); }",
     "const declarations", ["only `fn` declarations"], b"1\n"),
    ("type_alias", "type A = i64; fn main() { let x: A = 1; print(x); }",
     "type alias", ["only `fn` declarations"], b"1\n"),
    ("pub_fn", "pub fn main() { print(1); }",
     "pub visibility", ["outside the S0 subset"], None),
    ("i32_type", "fn main() { let x: i32 = 1; print(x); }",
     "non-i64 integer types (i8..i128/u8..u128)", ["`i32`"], None),
    ("tuple_type", "fn main() { let x: (i64, i64) = (1, 2); print(1); }",
     "tuple types/values", ["tuple types are not supported"], b"1\n"),
    ("indexing", "fn main() { let a = [10, 20]; print(a[0]); }",
     "array literals/indexing", [], b"10\n"),
    ("generic_fn", "fn f<T>(a: T) -> T { return a; } fn main() { print(1); }",
     "generics", [], b"1\n"),
    ("float_literal", "fn main() { print(1.5); }",
     "floats", ["float"], None),
    ("seven_params", "fn f(a: i64, b: i64, c: i64, d: i64, e: i64, "
     "g: i64, h: i64) -> i64 { return a; } "
     "fn main() { print(f(1, 2, 3, 4, 5, 6, 7)); }",
     ">6 parameters (stack args)", ["at most 6"], None),
]

# Oracle traps (101); s0seed currently diverges (missing checker, or
# literal string braces per src/s0seed/README.md).
# (name, source, current_elf_stdout, current_elf_exit)
KNOWN_DIVERGENCE_CASES = [
    ("string_brace_literal", 'fn main() { print(""); print("{not} interp"); }',
     b"\n{not} interp\n", 0),
    ("nonbool_if_cond", "fn main() { if 1 { print(9); } }", b"9\n", 0),
    ("nonbool_while_cond", "fn main() { let mut i: i64 = 3; "
     "while i { i = i - 1; } print(i); }", b"0\n", 0),
    ("int_logic_operands", "fn main() { print(1 && 0); }", b"false\n", 0),
    ("mixed_type_equality", "fn main() { print(1 == true); }", b"true\n", 0),
    ("param_assignment", "fn f(a: i64) -> i64 { a = a + 1; return a; } "
     "fn main() { print(f(1)); }", b"2\n", 0),
]


@unittest.skipUnless(RUN_OK, "needs a Linux x86-64 host to run the ELF")
class TestS0Differential(unittest.TestCase):
    bin_path = None
    elf_check = None

    @classmethod
    def setUpClass(cls):
        if not S0SEED_DIR.is_dir():
            raise unittest.SkipTest(f"s0seed not present at {S0SEED_DIR}")
        cls.bin_path = _s0seed_binary()
        try:
            cls.elf_check = _load_tool("_s0_diff_elf_check", "elf_check.py")
        except Exception:
            cls.elf_check = None  # strict-profile assert is additive only

    # -- helpers ---------------------------------------------------------
    def compile_source(self, source):
        """-> (returncode, stderr, elf_bytes|None, output_published)"""
        with tempfile.TemporaryDirectory() as d:
            src = Path(d, "prog.nova")
            out = Path(d, "prog")
            src.write_text(source, encoding="utf-8")
            proc = subprocess.run(
                [str(self.bin_path), str(src), "-o", str(out)],
                capture_output=True, text=True, timeout=COMPILE_TIMEOUT)
            published = out.exists()
            data = out.read_bytes() if published else None
            return proc.returncode, proc.stderr, data, published

    def run_elf(self, data):
        with tempfile.TemporaryDirectory() as d:
            exe = Path(d, "prog")
            exe.write_bytes(data)
            exe.chmod(0o755)
            return subprocess.run([str(exe)], capture_output=True,
                                  timeout=RUN_TIMEOUT)

    def assert_strict_elf(self, data, label):
        self.assertEqual(data[:4], b"\x7fELF", label)
        if self.elf_check is not None:
            report = self.elf_check.validate_bytes(data, strict=True)
            self.assertTrue(report.ok, f"{label}: {report.issues}")

    def assert_differential(self, label, source):
        with self.subTest(case=label):
            try:
                want_out, want_code = oracle_expected(source)
            except ParseError as e:
                self.fail(f"{label}: oracle cannot parse this case "
                          f"({e}); reclassify as ORACLE_GAP_CASES")
            rc, err, data, published = self.compile_source(source)
            self.assertEqual(rc, 0, f"{label}: s0seed rejected: {err}")
            self.assertTrue(published, f"{label}: no ELF published")
            self.assert_strict_elf(data, label)
            run = self.run_elf(data)
            self.assertEqual(run.stdout, want_out,
                             f"{label}: stdout (stderr={run.stderr!r})")
            self.assertEqual(run.returncode, want_code,
                             f"{label}: exit (stderr={run.stderr!r})")

    # -- discovered s0seed examples --------------------------------------
    # Examples whose constructs the oracle parser cannot yet express
    # (s0seed landed ahead of the oracle): pinned (stdout, exit) from
    # src/s0seed/tests/e2e.rs, used only while the oracle raises
    # ParseError; once the oracle parses them the plain differential
    # assertion takes over. The enum_match/option_match/result pins
    # (mirrors of examples/first10 02/09/01) are fallback-only: the
    # oracle currently parses all three and the differential branch
    # is primary (verified oracle == ELF: 12/75, 42/-1, 42).
    EXAMPLE_PINS = {
        "arrays.nova": (b"3\n60\n139\n2\n99\n", 0),
        "strings.nova": (b"hi\nhiab\n2\ntrue\n105\nh\n", 0),
        "structs.nova": (b"3\n7\n8\n34\n", 0),
        "enum_match.nova": (b"12\n75\n", 0),
        "option_match.nova": (b"42\n-1\n", 0),
        "result.nova": (b"42\n", 0),
        # Oracle parser cannot yet express `..=` ranges / u32(i)
        # conversions / bare Array[u8]; s0seed output pinned from its
        # own e2e expectations (verified: 10/200/55/2/1/3/999).
        "for_defer_widths.nova": (b"10\n200\n55\n2\n1\n3\n999\n", 0),
    }

    # Examples where s0seed and the oracle genuinely diverge (both pinned
    # below, so convergence in either engine fails here and prompts
    # reclassification to the plain differential branch): strings.nova
    # indexes a Str by int -- s0seed yields the byte (105) and slices
    # fine, while the oracle traps it ill-typed per TX-SLICE (101 after
    # the 4-line prefix).  Previously masked by the oracle's slice
    # ParseError falling back to the pin above.
    EXAMPLE_DIVERGENCE = {
        "strings.nova": (b"hi\nhiab\n2\ntrue\n", 101),  # oracle (stdout, exit)
    }

    def test_examples_present_and_match_oracle(self):
        examples = sorted(S0_EXAMPLES.glob("*.nova"))
        self.assertTrue(examples, f"no examples under {S0_EXAMPLES}")
        names = {p.name for p in examples}
        self.assertIn("hello.nova", names)
        self.assertIn("fib.nova", names)
        self.assertIn("enum_match.nova", names)
        self.assertIn("option_match.nova", names)
        self.assertIn("result.nova", names)
        for path in examples:
            label = f"s0seed-example:{path.name}"
            source = path.read_text(encoding="utf-8")
            pin = self.EXAMPLE_PINS.get(path.name)
            if pin is None:
                self.assert_differential(label, source)
                continue
            with self.subTest(case=label):
                rc, err, data, published = self.compile_source(source)
                self.assertEqual(rc, 0, f"{label}: s0seed rejected: {err}")
                self.assertTrue(published, f"{label}: no ELF published")
                self.assert_strict_elf(data, label)
                run = self.run_elf(data)
                got = (run.stdout, run.returncode)
                divergent = self.EXAMPLE_DIVERGENCE.get(path.name)
                if divergent is not None:
                    self.assertEqual(oracle_expected(source), divergent, label)
                    want = pin
                else:
                    try:
                        want = oracle_expected(source)
                    except ParseError:
                        want = pin
                self.assertEqual(got, want, label)

    def test_fib_variants_match_oracle(self):
        fib = (S0_EXAMPLES / "fib.nova").read_text(encoding="utf-8")
        for arg, _ in (("15", None), ("0", None)):
            self.assert_differential(f"fib({arg})",
                                     fib.replace("fib(10)", f"fib({arg})"))

    def test_oracle_div0_example_matches(self):
        path = ORACLE_EXAMPLES / "div0.nova"
        if path.is_file():
            self.assert_differential("oracle-example:div0.nova",
                                     path.read_text(encoding="utf-8"))

    # -- inline e2e.rs case programs --------------------------------------
    def test_core_cases_match_oracle(self):
        for label, source in CORE_CASES:
            self.assert_differential(label, source)

    def test_trap_cases_match_oracle(self):
        for label, source in TRAP_CASES:
            self.assert_differential(label, source)

    def test_oracle_gap_cases_pinned(self):
        for label, source, want_out, want_code in ORACLE_GAP_CASES:
            with self.subTest(case=label):
                rc, err, data, published = self.compile_source(source)
                self.assertEqual(rc, 0, f"{label}: s0seed rejected: {err}")
                self.assertTrue(published, f"{label}: no ELF published")
                self.assert_strict_elf(data, label)
                run = self.run_elf(data)
                try:
                    exp_out, exp_code = oracle_expected(source)
                except ParseError:
                    exp_out, exp_code = want_out, want_code
                self.assertEqual(run.stdout, exp_out, label)
                self.assertEqual(run.returncode, exp_code, label)

    # -- incompleteness: fail-closed now, differential when landed -------
    def test_missing_features_fail_closed_or_match(self):
        for label, source, feature, needles, pin in MISSING_FEATURE_CASES:
            with self.subTest(case=f"{label} [{feature}]"):
                rc, err, data, published = self.compile_source(source)
                if rc != 0:
                    self.assertEqual(rc, 2,
                                     f"{label}: compiler exit {rc}: {err}")
                    self.assertFalse(published, f"{label}: output published")
                    self.assertTrue(err.strip(),
                                    f"{label}: rejection without diagnostic")
                    if needles:
                        self.assertTrue(
                            any(n in err for n in needles),
                            f"{label}: stderr should name {feature!r} "
                            f"via {needles!r}, got: {err!r}")
                    continue
                # Feature landed: the ELF must now match the oracle
                # (or the pinned intent where the oracle cannot parse).
                self.assertTrue(published, f"{label}: no ELF published")
                self.assert_strict_elf(data, label)
                run = self.run_elf(data)
                try:
                    exp_out, exp_code = oracle_expected(source)
                except ParseError:
                    if pin is None:
                        self.fail(f"{label}: s0seed now compiles [{feature}] "
                                  f"but the oracle cannot parse it; add a "
                                  f"pinned (stdout, exit) for this case")
                    exp_out, exp_code = pin, 0
                self.assertEqual(run.stdout, exp_out,
                                 f"{label}: landed [{feature}] stdout")
                self.assertEqual(run.returncode, exp_code,
                                 f"{label}: landed [{feature}] exit")

    def test_known_checker_divergences(self):
        for label, source, cur_out, cur_code in KNOWN_DIVERGENCE_CASES:
            with self.subTest(case=label):
                want_out, want_code = oracle_expected(source)  # Trap -> 101
                rc, err, data, published = self.compile_source(source)
                if rc != 0:
                    # Checker landed and rejects statically: acceptable
                    # graduation (cf. immutable-let rejection in e2e.rs).
                    self.assertEqual(rc, 2, f"{label}: {err}")
                    self.assertFalse(published, label)
                    continue
                run = self.run_elf(data)
                got = (run.stdout, run.returncode)
                oracle_correct = got == (want_out, want_code)
                documented = got == (cur_out, cur_code)
                self.assertTrue(
                    oracle_correct or documented,
                    f"{label}: expected oracle {(want_out, want_code)} "
                    f"or documented divergence {(cur_out, cur_code)}, "
                    f"got {got}; update KNOWN_DIVERGENCE_CASES")


if __name__ == "__main__":
    unittest.main()

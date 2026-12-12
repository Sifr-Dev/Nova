"""Frontend-convergence differential tests (roadmap step 1).

Run from <Nova>/:
    python3 -m unittest tests.test_frontend_json -v
    python3 -m pytest tests/test_frontend_json.py -v

For each program below we compare two checker paths:

* direct: `checker.check_source(src)` (the kept Python lexer/parser), and
* JSON:   `nova-parser --json` (Rust CST) -> `checker.check_source_json`.

Invariant: the JSON path *accepts* (returns []) iff the direct path
accepts, and when both paths produce checker diagnostics their codes
must match exactly. Rejection *mode* may legitimately differ for
programs neither frontend accepts (e.g. the two parsers report
different SV codes, or the converter raises UnsupportedCstNodeError for
a construct the Python parser rejects at parse time) -- those cases
assert only "both reject".

Programs: all 10 `examples/first10/*.nova`, the first 20 (sorted)
`conformance/legal/*.nova`, plus -- as a no-cost superset check -- every
remaining legal fixture. Pinned gaps (accepted directly, unavailable
via Rust JSON) are listed in PINNED_GAPS and asserted to still be gaps,
so a gap fixed upstream fails loudly here instead of rotting silently:

* ALLOC-legal-01/02/03/04/05/07: `alloc[Domain] T(..)` -- the Python
  checker has an AllocExpr production; the Rust parser has no
  `alloc[...]` syntax (it reads `alloc[h]` as indexing and then fails
  SV201).
* TIMER-legal-07-wcet-tiers: the `wcet[...]` fn attribute -- the Rust
  parser expects the fn body `{` there (SV204).
* dynamic_comptime_reflect: square fn generic params `fn f[T, N: Nat]`
  -- the Rust parser expects `(` after the fn name (SV205); the Python
  checker accepts the square form (IX-PAT).
* (synthetic) `*r` dereference: the Python checker parses `*r`; the
  Rust parser's unary only handles `-`/`!`/`&`, so `*r` is SV205 there.

Honest coverage note: the differential value is that the JSON path
never accepts/rejects differently (outside PINNED_GAPS), and
diagnostic codes match whenever both reach the checker. first10 is
the meaningful accepted-code leg (7 accept, 3 reject with identical
codes on both paths).
"""
import json
import os
import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT / "src"
PARSER_DIR = SRC_DIR / "parser"
FIRST10_DIR = ROOT / "examples" / "first10"
LEGAL_DIR = ROOT / "conformance" / "legal"
sys.path.insert(0, str(SRC_DIR))

from checker import check_source, check_source_json
from checker.cst_json import UnsupportedCstNodeError
from checker.lexer import ParseError

BIN_CANDIDATES = [
    PARSER_DIR / "target" / "debug" / "nova-parser",
    PARSER_DIR / "target" / "release" / "nova-parser",
]

# First 20 legal fixtures (sorted filename order) -- the task's leg.
LEGAL_20 = sorted(p.name for p in LEGAL_DIR.glob("*.nova"))[:20]

# filename -> (reason-check substring in this text is documentation only;
# `mode` is asserted against the observed JSON-path rejection mode)
PINNED_GAPS = {
    "ALLOC-legal-01-scope-arena.nova": (
        "rust-parse",
        "alloc[ScopeArena] Vec<..>: Rust parser has no alloc[...] "
        "production (SV201); the Python checker accepts"),
    "ALLOC-legal-02-task-promote-join.nova": (
        "rust-parse", "alloc[TaskScope] Vec<..>: same alloc[...] gap"),
    "ALLOC-legal-03-explicit-heap.nova": (
        "rust-parse",
        ("alloc[h] Vec<..>: Rust parser has no alloc[...] production "
         "(reads alloc[h] as an index, then SV201); the Python checker "
         "parses alloc[Domain] and accepts")),
    "ALLOC-legal-04-sealed-publish.nova": (
        "rust-parse", "alloc[Shared] str(..): same alloc[...] gap"),
    "ALLOC-legal-05-shared-handles.nova": (
        "rust-parse", "alloc[Shared] Cell<..>: same alloc[...] gap"),
    "ALLOC-legal-07-quiescent-prereserve.nova": (
        "rust-parse", "alloc[Shared] Vec<..>: same alloc[...] gap"),
    "TIMER-legal-07-wcet-tiers.nova": (
        "rust-parse",
        "wcet[...] fn attribute: Rust parser expects the body `{` "
        "(SV204); the Python checker carries the tier and accepts"),
    "dynamic_comptime_reflect.nova": (
        "rust-parse",
        "square fn generic params `fn is_rect[T](..)`: Rust parser "
        "expects `(` after the fn name (SV205); the Python checker "
        "accepts the square form"),
}


def _parser_binary() -> Path:
    """Fresh-ish nova-parser binary (same policy as test_s0_differential)."""
    override = os.environ.get("NOVA_PARSER_BIN")
    if override:
        path = Path(override)
        if not path.is_file():
            raise AssertionError(f"NOVA_PARSER_BIN does not exist: {path}")
        return path
    sources = sorted(PARSER_DIR.glob("src/*.rs")) + \
        [PARSER_DIR / "Cargo.toml", PARSER_DIR / "Cargo.lock"]
    newest = max((p.stat().st_mtime for p in sources if p.exists()),
                 default=0)
    for cand in BIN_CANDIDATES:
        if cand.is_file() and cand.stat().st_mtime >= newest:
            return cand
    cargo = shutil.which("cargo")
    if cargo is None:
        raise unittest.SkipTest(
            "cargo not available and no fresh nova-parser binary under "
            "src/parser/target; JSON leg cannot run")
    proc = subprocess.run([cargo, "build"], check=False, cwd=PARSER_DIR,
                          capture_output=True, text=True, timeout=600)
    if proc.returncode != 0:
        raise AssertionError(
            f"nova-parser cargo build failed (exit {proc.returncode}):\n"
            f"{proc.stdout}\n{proc.stderr}")
    if not BIN_CANDIDATES[0].is_file():
        raise AssertionError(f"cargo build produced no {BIN_CANDIDATES[0]}")
    return BIN_CANDIDATES[0]


class _Outcome:
    """accepted: bool; mode: accept|reject|error|rust-parse|unsupported:<kind>;
    codes: diagnostic codes (reject) or (error code,) otherwise."""

    def __init__(self, accepted, mode, codes):
        self.accepted, self.mode, self.codes = accepted, mode, codes

    def __repr__(self):
        return f"<{self.mode} accepted={self.accepted} codes={self.codes}>"


class FrontendJsonBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bin_path = _parser_binary()
        cls._rust_cache = {}

    # -- outcome helpers --
    def direct_outcome(self, source: str) -> _Outcome:
        try:
            diags = check_source(source)
        except ParseError as e:
            return _Outcome(False, "error", (e.code,))
        if diags:
            return _Outcome(False, "reject", tuple(d.code for d in diags))
        return _Outcome(True, "accept", ())

    def rust_json(self, source: str):
        """(returncode, stdout, stderr) for `nova-parser --json -`, cached."""
        if source not in self._rust_cache:
            proc = subprocess.run(
                [str(self.bin_path), "--json", "-"], check=False,
                input=source, capture_output=True, text=True, timeout=60)
            self._rust_cache[source] = (proc.returncode, proc.stdout,
                                        proc.stderr)
        return self._rust_cache[source]

    def json_outcome(self, source: str) -> _Outcome:
        rc, stdout, stderr = self.rust_json(source)
        if rc != 0:
            m = re.match(r"([A-Za-z0-9-]+) \d+:\d+:", stderr.strip())
            return _Outcome(False, "rust-parse", (m.group(1) if m else "?",))
        try:
            diags = check_source_json(stdout)
        except UnsupportedCstNodeError as e:
            return _Outcome(False, f"unsupported:{e.kind}", (e.code,))
        except ParseError as e:
            return _Outcome(False, "error", (e.code,))
        if diags:
            return _Outcome(False, "reject", tuple(d.code for d in diags))
        return _Outcome(True, "accept", ())

    def assert_json_lossless(self, source: str, path: str):
        rc, stdout, _ = self.rust_json(source)
        if rc != 0:
            return  # no JSON to check; rejection mode is asserted elsewhere
        doc = json.loads(stdout)
        self.assertEqual(doc.get("format"), "nova-cst-json", path)
        self.assertEqual(doc.get("version"), 1, path)
        self.assertEqual(doc.get("source"), source, path)
        rebuilt = "".join(t.get("leading_trivia", "") + t.get("text", "")
                          for t in doc.get("tokens") or [])
        self.assertEqual(rebuilt, source, f"token losslessness: {path}")
        root = doc.get("root") or {}
        self.assertEqual(root.get("kind"), "SourceFile", path)
        for node in (root.get("items") or []):
            self.assertIn("kind", node, path)
            self.assertIn("span", node, path)
            self.assertIn("children", node, path)

    def assert_equivalent(self, path: Path, *, pinned_mode=None):
        source = path.read_text(encoding="utf-8")
        direct = self.direct_outcome(source)
        via = self.json_outcome(source)
        if pinned_mode is not None:
            self.assertTrue(direct.accepted,
                            f"{path.name}: pinned gap but direct no longer "
                            f"accepts ({direct}); pin is stale")
            self.assertFalse(via.accepted,
                             f"{path.name}: pinned gap but JSON path now "
                             f"accepts; remove the pin ({via})")
            self.assertEqual(pinned_mode, via.mode,
                             f"{path.name}: pinned gap mode changed")
            return direct, via
        self.assertEqual(
            direct.accepted, via.accepted,
            f"{path.name}: accept mismatch direct={direct} json={via}")
        if direct.mode == "reject" and via.mode == "reject":
            self.assertEqual(
                direct.codes, via.codes,
                f"{path.name}: diagnostic codes differ "
                f"direct={direct.codes} json={via.codes}")
        return direct, via


class TestFirst10(FrontendJsonBase):
    def test_first10_equivalence_and_lossless(self):
        files = sorted(FIRST10_DIR.glob("*.nova"))
        self.assertEqual(len(files), 10)
        for f in files:
            with self.subTest(file=f.name):
                self.assert_json_lossless(f.read_text(encoding="utf-8"),
                                          f.name)
                self.assert_equivalent(f)


class TestLegal20(FrontendJsonBase):
    def test_legal20_selection_is_twenty(self):
        self.assertEqual(len(LEGAL_20), 20)

    def test_legal20_equivalence_except_pinned(self):
        for name in LEGAL_20:
            with self.subTest(file=name):
                path = LEGAL_DIR / name
                self.assert_json_lossless(path.read_text(encoding="utf-8"),
                                          name)
                pin = PINNED_GAPS.get(name)
                self.assert_equivalent(
                    path, pinned_mode=pin[0] if pin else None)

    def test_all_remaining_legal_fixtures_also_equivalent(self):
        """Superset leg: every conformance/legal/*.nova (not just 20)."""
        for path in sorted(LEGAL_DIR.glob("*.nova")):
            if path.name in LEGAL_20:
                continue
            with self.subTest(file=path.name):
                pin = PINNED_GAPS.get(path.name)
                self.assert_equivalent(
                    path, pinned_mode=pin[0] if pin else None)


class TestConverterSynthetic(FrontendJsonBase):
    """Inline programs for paths the fixture legs don't exercise."""

    def outcome_pair(self, source):
        return self.direct_outcome(source), self.json_outcome(source)

    def test_no_effect_set_vs_empty_set_preserved(self):
        # has_effect_set must survive Rust CST -> JSON -> checker.
        src_no_set = "fn f() -> i64 { sleep(1); 7 }"
        src_empty = "fn f() -> i64 !{} { sleep(1); 7 }"
        d, j = self.outcome_pair(src_no_set)
        self.assertTrue(d.accepted and j.accepted, (d, j))
        d, j = self.outcome_pair(src_empty)
        self.assertFalse(d.accepted or j.accepted, (d, j))
        self.assertEqual(d.codes, j.codes)
        self.assertEqual(j.codes, ("MISSING_EFFECT",))

    def test_struct_trait_impl_roundtrip(self):
        src = """
struct P { x: i64 }
trait Show { fn show(&self) -> i64; }
impl Show for P { fn show(&self) -> i64 !{} { self.x } }
fn main() -> i64 !{} { let p = P { x: 4 }; p.show() }
"""
        d, j = self.outcome_pair(src)
        self.assertTrue(d.accepted and j.accepted, (d, j))

    def test_cast_and_closure_now_equivalent(self):
        # DY-CAST casts and pipe closures convert through CST JSON now:
        # both paths accept (numeric `as`, standalone `|x: i64|` value).
        for src in ("fn f(x: i64) -> i64 !{} { x as i64 }",
                    "fn f() -> i64 !{} { let g = |x: i64| x + 1; g(1) }"):
            d, j = self.outcome_pair(src)
            self.assertTrue(d.accepted and j.accepted, (src, d, j))

    def test_unsupported_nodes_raise_clearly(self):
        cases = {
            "float": ("fn f() -> f64 !{} { 1.5 }", "Literal"),
            "compound_assign": (
                "fn f() -> i64 !{} { let mut x: i64 = 1; x += 2; x }",
                "AssignStmt"),
        }
        for name, (src, kind) in cases.items():
            with self.subTest(case=name):
                rc, stdout, _ = self.rust_json(src)
                self.assertEqual(rc, 0, f"{name}: Rust should parse")
                d, j = self.outcome_pair(src)
                self.assertFalse(d.accepted, (name, d))
                self.assertFalse(j.accepted, (name, j))
                self.assertEqual(j.mode, f"unsupported:{kind}", (name, j))
                with self.assertRaises(UnsupportedCstNodeError) as cm:
                    check_source_json(stdout)
                self.assertEqual(cm.exception.kind, kind)

    def test_slice_and_range_roundtrip(self):
        # Slices `a[0..1]` and ranges `0..2` convert on both paths now.
        bad = "fn f(a: Array[i64, 3]) -> i64 !{} { a[0..1] }"
        d, j = self.outcome_pair(bad)
        self.assertFalse(d.accepted or j.accepted, (d, j))
        self.assertEqual(d.codes, j.codes)
        ok = "fn f(a: Array[i64, 3]) -> Array[i64, 3] !{} { a[0..1] }"
        d, j = self.outcome_pair(ok)
        self.assertTrue(d.accepted and j.accepted, (d, j))
        rng = "fn f() -> i64 !{} { let mut s: i64 = 0; for i in 0..2 { s = s + i; } s }"
        d, j = self.outcome_pair(rng)
        self.assertTrue(d.accepted and j.accepted, (d, j))

    def test_deref_is_pinned_synthetic_gap(self):
        # Python checker parses `*r`; Rust parser has no `*` unary.
        src = "fn f(r: &mut i64) -> i64 !{} { *r }"
        d, j = self.outcome_pair(src)
        self.assertTrue(d.accepted, d)
        self.assertEqual(j.mode, "rust-parse", j)
        self.assertEqual(j.codes, ("SV205",), j)

    def test_int_min_and_overflow(self):
        d, j = self.outcome_pair("fn f() -> i64 !{} { -9223372036854775808 }")
        self.assertTrue(d.accepted and j.accepted, (d, j))
        d, j = self.outcome_pair("fn f() -> i64 !{} { 9223372036854775808 }")
        self.assertFalse(d.accepted or j.accepted, (d, j))
        self.assertEqual(d.codes, j.codes)

    def test_trailing_timer_calls_equivalent(self):
        # GRAMMAR §5 trailing-closure postfix (`call-args { ... }`):
        # Rust parser now produces TrailingCall CST nodes and the
        # converter maps the timer forms to checker TrailingCall, so
        # TIMER-legal-03 (two `retry(budget:) { ... }` blocks) is
        # equivalent on both paths -- accepted, with no PINNED_GAPS
        # entry.
        self.assert_equivalent(
            LEGAL_DIR / "TIMER-legal-03-timeout-retry-budget.nova")
        cases = {
            "timeout_ok": """
        fn run() -> Result<i64, TimeError> !{ClockRead, Suspend, IoWrite} {
            let r = timeout(Duration::millis_const(10)) {
                return sleep(Duration::millis_const(1));
            };
            match r {
                .Ok(_) => print("ok"),
                .Err(_) => print("err"),
            }
            Ok(0)
        }
        """,
            "retry_ok": """
        fn run() -> Result<i64, str> !{ClockRead, IoWrite} {
            let budget = RetryBudget::new(2, Duration::millis_const(100),
                Backoff::Fixed(Duration::millis_const(1))) ?;
            let r = retry(budget: budget) { return Err("x"); };
            match r {
                .Ok(v) => print(v),
                .Err(.Failed(e)) => print(e),
                .Err(_) => print("e"),
            }
            Ok(0)
        }
        """,
            "every_ok": """
        fn run() -> i64 !{ClockRead, Suspend, IoWrite} {
            let a = every(start: now(),
                period: Duration::millis_const(10),
                policy: .SkipMissed) { |tick|
                print(tick.index);
                return Ok(());
            };
            0
        }
        """,
            "every_missing_policy": """
        fn run() -> i64 !{ClockRead, Suspend} {
            let a = every(start: now(), period: Duration::millis_const(10)) {
                return Ok(());
            };
            0
        }
        """,
        }
        for name, src in cases.items():
            with self.subTest(case=name):
                d, j = self.outcome_pair(src)
                self.assertEqual(d.accepted, j.accepted, (name, d, j))
                if not d.accepted and d.mode == j.mode == "reject":
                    self.assertEqual(d.codes, j.codes, (name, d, j))
        # A generic trailing pipe closure `par_map(...) { |x| .. }` is
        # supported on both paths now (Call + Closure argument).
        src = ("fn f() -> Result<Unit, str> !{alloc, ThreadSpawn, sync} "
               "{ let v = par_map(on: [1, 2], budget: 2) { |x| Ok(x) }; "
               "Ok(()) }")
        d, j = self.outcome_pair(src)
        self.assertTrue(d.accepted and j.accepted, (d, j))

    def test_decomposed_identifier_nfc(self):
        # e + combining acute U+0301 in both the binding and the use;
        # the Python lexer NFC-folds it and the converter must too.
        ident = "e" + chr(0x301) + "x"
        src = ("fn f() -> i64 !{} { let " + ident + ": i64 = 3; "
               + ident + " }")
        d, j = self.outcome_pair(src)
        self.assertTrue(d.accepted and j.accepted, (d, j))

    def test_malformed_and_tampered_json_rejected(self):
        with self.assertRaises(ParseError):
            check_source_json("{}")
        with self.assertRaises(ParseError):
            check_source_json("{not json")
        rc, stdout, _ = self.rust_json("fn f() -> i64 { 1 }")
        self.assertEqual(rc, 0)
        doc = json.loads(stdout)
        doc["source"] = "tampered"
        with self.assertRaises(ParseError):
            check_source_json(json.dumps(doc))


if __name__ == "__main__":
    unittest.main()

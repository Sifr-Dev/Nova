"""Direct-ELF coverage for builtin ``Option<T>`` and the cooperative
inline ``scope``/``spawn``/``Handle<T>.join()`` subset.

Option reuses the synthetic tag+payload enum machinery of Result
(Some = tag 0, None = tag 1). Scope/spawn is deliberately *not*
detached concurrency: a spawn body runs whole at its join() /
scope-exit barrier (see the subset documentation in
``compiler.py``), so these tests pin barrier order, spawn-order
auto-join at scope exit, first-undelivered-error-wins with sibling
cancellation, and the double-join trap -- not oracle fibre
interleaving (which diverges by documented design).
"""
import platform
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

CODEGEN_DIR = Path(__file__).resolve().parents[1]
SRC_DIR = CODEGEN_DIR.parent
ROOT = SRC_DIR.parent
sys.path.insert(0, str(SRC_DIR))

from codegen import CodegenError, compile_source  # noqa: E402

RUN_OK = sys.platform.startswith("linux") \
    and platform.machine() in ("x86_64", "AMD64")
FIRST10 = ROOT / "examples" / "first10"


def run_source(source, opt_level=0):
    with tempfile.TemporaryDirectory() as d:
        exe = Path(d, "prog")
        exe.write_bytes(compile_source(source, opt_level=opt_level))
        exe.chmod(0o755)
        return subprocess.run([str(exe)], capture_output=True, timeout=10)


@unittest.skipUnless(RUN_OK, "needs a Linux x86-64 host to run the ELF")
class OptionTest(unittest.TestCase):
    def assert_run(self, source, stdout, code=0, opt_level=0):
        result = run_source(source, opt_level)
        self.assertEqual(result.stdout, stdout, result.stderr)
        self.assertEqual(result.returncode, code, result.stderr)

    def test_first10_09_at_o0_and_o1(self):
        source = (FIRST10 / "09-option-match.nova").read_text(
            encoding="utf-8")
        expected = (FIRST10 / "09-option-match.out").read_bytes()
        for opt_level in (0, 1):
            with self.subTest(opt_level=opt_level):
                self.assert_run(source, expected, opt_level=opt_level)

    def test_option_params_returns_and_dotted_ctors(self):
        source = (
            'fn classify(o: Option<i64>) -> Option<i64> !{} { '
            'match o { .Some(v) => .Some(v + 1), .None => .None, } } '
            'fn main() { '
            'let a: Option<i64> = .Some(41); '
            'let b: Option<i64> = .None; '
            'match classify(a) { .Some(v) => print(v), '
            '.None => print(-1), } '
            'match classify(b) { .Some(v) => print(v), '
            '.None => print(-2), } }')
        self.assert_run(source, b"42\n-2\n")
        self.assert_run(source, b"42\n-2\n", opt_level=1)

    def test_option_bare_ctors_inferred_some(self):
        self.assert_run(
            'fn main() { let o = Some(9); '
            'match o { .Some(v) => print(v), .None => print(-1), } }',
            b"9\n")

    def test_option_nested_and_wildcard_pattern(self):
        self.assert_run(
            'fn main() { let o: Option<Option<i64>> = Some(Some(5)); '
            'match o { .Some(.Some(v)) => print(v), '
            '.Some(.None) => print(-2), .None => print(-3), } '
            'let n: Option<i64> = None; '
            'match n { .Some(_) => print(1), .None => print(2), } }',
            b"5\n2\n", opt_level=1)

    def test_option_str_and_struct_field_payloads(self):
        self.assert_run(
            'fn main() { let o: Option<str> = Some("hi"); '
            'match o { .Some(s) => print(s), .None => print("no"), } }',
            b"hi\n")
        self.assert_run(
            'struct W { o: Option<i64>, x: i64 } '
            'fn main() { let w = W { o: Some(40), x: 2 }; '
            'match w.o { .Some(v) => print(v + w.x), '
            '.None => print(-1), } }',
            b"42\n", opt_level=1)

    def test_option_rejections(self):
        for source in (
                # non-exhaustive match (missing .None)
                'fn main() { let o: Option<i64> = Some(1); '
                'match o { .Some(v) => print(v), } }',
                # bare None with no expected Option type anywhere
                'fn main() { let o = None; print(1); }',
                # Option has no Display in this subset
                'fn main() { let o: Option<i64> = Some(1); print(o); }'):
            with self.subTest(source=source):
                with self.assertRaises(CodegenError):
                    compile_source(source)


@unittest.skipUnless(RUN_OK, "needs a Linux x86-64 host to run the ELF")
class ScopeSpawnTest(unittest.TestCase):
    def assert_run(self, source, stdout, code=0, opt_level=0):
        result = run_source(source, opt_level)
        self.assertEqual(result.stdout, stdout, result.stderr)
        self.assertEqual(result.returncode, code, result.stderr)

    def test_first10_10_at_o0_and_o1(self):
        source = (FIRST10 / "10-scope-spawn-join.nova").read_text(
            encoding="utf-8")
        expected = (FIRST10 / "10-scope-spawn-join.out").read_bytes()
        for opt_level in (0, 1):
            with self.subTest(opt_level=opt_level):
                self.assert_run(source, expected, opt_level=opt_level)

    def test_spawn_body_runs_at_join_not_at_spawn(self):
        # Documented inline-barrier semantics: the body (and its
        # prints) happen at the join() point, in join order.
        source = (
            'fn main() !{ThreadSpawn, Suspend} { scope { '
            'let a = spawn { print("A"); 1 }; '
            'let b = spawn { print("B"); 2 }; '
            'print(b.join()); print(a.join()); } }')
        self.assert_run(source, b"B\n2\nA\n1\n")
        self.assert_run(source, b"B\n2\nA\n1\n", opt_level=1)

    def test_scope_auto_joins_in_spawn_order(self):
        source = (
            'fn main() -> Result<Unit, str> !{IoWrite, Suspend} { '
            'scope { let a = spawn { print("A"); 1 }; '
            'let b = spawn { print("B"); 2 }; '
            'print("host"); Ok(()) } }')
        self.assert_run(source, b"host\nA\nB\n")

    def test_scope_value_and_capture_by_place(self):
        self.assert_run(
            'fn main() { let x = scope { let h = spawn { 10 }; '
            'h.join() + 1 }; print(x); }', b"11\n", opt_level=1)
        # Captures bind places visible at spawn; the body runs at
        # the barrier, so it observes the pre-join mutation.
        self.assert_run(
            'fn main() { let mut x: i64 = 1; scope { '
            'let h = spawn { x }; x = 5; print(h.join()); } }',
            b"5\n")

    def test_double_join_traps_without_rerunning(self):
        self.assert_run(
            'fn main() !{ThreadSpawn, Suspend} { scope { '
            'let h = spawn { print("run"); 1 }; '
            'print(h.join()); print(h.join()); } }',
            b"run\n1\n", code=101)
        self.assert_run(
            'fn main() !{ThreadSpawn, Suspend} { scope { '
            'let h = spawn { print("run"); 1 }; '
            'print(h.join()); print(h.join()); } }',
            b"run\n1\n", code=101, opt_level=1)

    def test_first_undelivered_error_wins_and_cancels_siblings(self):
        # Spawn order governs delivery at scope exit: the Err from
        # the first pending Result child propagates (exit 1 for a
        # Result main) and later siblings are cancelled (no print).
        bad = 'fn bad() -> Result<i64, str> !{} { Err("boom") } '
        ok = 'fn ok() -> Result<i64, str> !{} { Ok(2) } '
        main = ('fn main() -> Result<Unit, str> !{} { scope { %s '
                'print("host"); Ok(()) } }')
        first = main % (
            'let a = spawn { bad() }; '
            'let b = spawn { print("B-ran"); ok() };')
        self.assert_run(bad + ok + first, b"host\n", code=1)
        second = main % (
            'let a = spawn { ok() }; let b = spawn { bad() }; '
            'let c = spawn { print("C-ran"); ok() };')
        self.assert_run(bad + ok + second, b"host\n", code=1,
                        opt_level=1)

    def test_explicitly_joined_error_is_delivered_at_the_join(self):
        self.assert_run(
            'fn main() { scope { '
            'let h: Handle<Result<i64, str>> = spawn { Err("x") }; '
            'match h.join() { .Ok(v) => print(v), '
            '.Err(e) => print(e), } } }',
            b"x\n")

    def test_child_trap_at_autojoin_cancels_later_siblings(self):
        self.assert_run(
            'fn main() !{Suspend} { scope { '
            'let a = spawn { print("A"); 1 / 0 }; '
            'let b = spawn { print("B"); 2 }; print("host"); } }',
            b"host\nA\n", code=101)

    def test_handle_payload_kinds(self):
        self.assert_run(
            'fn main() { scope { let h = spawn { "hi" }; '
            'print(h.join()); } }', b"hi\n")
        self.assert_run(
            'struct P { x: i64 } fn make() -> P { P { x: 42 } } '
            'fn main() { scope { let h = spawn { make() }; '
            'print(h.join().x); } }', b"42\n", opt_level=1)
        self.assert_run(
            'fn main() { scope { let h = spawn { Some(21) }; '
            'match h.join() { .Some(v) => print(v * 2), '
            '.None => print(-1), } } }', b"42\n")

    def test_scope_in_loop_and_wildcard_spawn(self):
        self.assert_run(
            'fn main() { let mut i: i64 = 0; while i < 2 { '
            'scope { let h = spawn { 40 + i }; print(h.join()); } '
            'i = i + 1; } }', b"40\n41\n")
        self.assert_run(
            'fn main() { scope { let _ = spawn { print("W"); 1 }; '
            'print("host"); } }', b"host\nW\n", opt_level=1)

    def test_scope_rejections(self):
        for source, needle in (
                ('fn main() { let h = spawn { 1 }; }',
                 "outside a scope"),
                ('fn main() { scope { scope { '
                 'let h = spawn { 1 }; } } }',
                 "nested scope"),
                ('fn main() -> i64 { scope { '
                 'let h = spawn { 1 }; return 5; } }',
                 "scope"),
                ('fn main() { scope { if true { '
                 'let h = spawn { 1 }; print(h.join()); } } }',
                 "direct"),
                ('fn main() !{Suspend} { let mut out: i64 = 0; '
                 'scope { let h = spawn { 3 }; out = h; } }',
                 "scope-bound")):
            with self.subTest(source=source):
                with self.assertRaises(CodegenError) as caught:
                    compile_source(source)
                self.assertIn(needle, str(caught.exception))


@unittest.skipUnless(RUN_OK, "needs a Linux x86-64 host to run the ELF")
class First10AllTest(unittest.TestCase):
    def test_all_first10_files_run_to_their_out_at_o0(self):
        # Counted support check: every examples/first10 program must
        # compile (at -O0 and -O1) and reproduce its .out exactly.
        names = sorted(p.stem for p in FIRST10.glob("*.nova"))
        self.assertEqual(len(names), 10)
        for name in names:
            source = (FIRST10 / f"{name}.nova").read_text(
                encoding="utf-8")
            expected = (FIRST10 / f"{name}.out").read_bytes()
            for opt_level in (0, 1):
                with self.subTest(name=name, opt_level=opt_level):
                    result = run_source(source, opt_level)
                    self.assertEqual(result.stdout, expected,
                                     result.stderr)
                    self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()

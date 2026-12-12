"""MIR optimization transform tests (spec/optimizer.md §2.2 steps 1-4).

Covers the actual rewriting passes in ``mir.transforms`` (constant
folding with checked semantics, copy propagation + phi
simplification, dominator-scoped CSE/GVN, pure-only DCE) and checks
equivalence by running both the -O0 lowering and the optimized
module in the simple MIR interpreter (``mir.interp``): fib, loops,
div-by-zero / overflow / INT64_MIN traps (including prints before
the trap), and Result/`?` paths must agree exactly.

Run from <Nova>/:
    python3 -m unittest discover -s src/mir/tests -v
    python3 -m unittest tests.test_mir -v      (shim, same tests)
"""
import copy
import sys
import unittest
from pathlib import Path

MIR_DIR = Path(__file__).resolve().parents[1]      # src/mir/
SRC_DIR = MIR_DIR.parent                           # src/
sys.path.insert(0, str(SRC_DIR))

from mir import ir as M  # noqa: E402
from mir import (  # noqa: E402
    ExecResult,
    MirResult,
    constant_fold,
    copy_propagate,
    cse,
    dead_code_eliminate,
    format_module,
    inline_module,
    is_dce_removable,
    is_licm_hoistable,
    licm,
    lower_source,
    optimize_copy,
    optimize_module,
    optimize_o1,
    run_function,
    run_module,
    simplify_phis,
    verify_module,
)
from mir.transforms import eval_binop, eval_unary  # noqa: E402,F401 (re-exported)

__all__ = ["TestConstantFolding", "TestCopyPropPhi", "TestCSE", "TestDCE",
           "TestEquivalence", "TestInterpreter", "TestPipeline",
           "TestLICM", "TestInlining", "TestO1Pipeline"]


def lower(src):
    mod = lower_source(src)
    verify_module(mod)
    return mod


def fn_of(mod, name):
    return mod.function_map()[name]


def all_instrs(fn):
    return [i for b in fn.blocks for i in b.instrs]


def of_type(fn, cls):
    return [i for i in all_instrs(fn) if isinstance(i, cls)]


def binops(fn, op=None):
    return [i for i in of_type(fn, M.BinOp) if op is None or i.op == op]


def const_values(fn):
    return [i.value for i in of_type(fn, M.Const)]


def run_both(src, entry="main", args=()):
    """(o0 module, optimized module, o0 result, opt result)."""
    o0 = lower(src)
    opt = optimize_copy(o0, level=1, verify=True)
    runner = run_module if entry == "main" else run_function
    return o0, opt, runner(o0, entry, args), runner(opt, entry, args)


class TestConstantFolding(unittest.TestCase):
    def test_literal_chain_folds_to_single_const(self):
        _, opt, r0, r1 = run_both(
            "fn f() -> i64 !{} { return (1 + 2) * (3 + 4) - 5; }", "f")
        fn = fn_of(opt, "f")
        self.assertEqual(binops(fn), [])
        self.assertEqual(const_values(fn), [16])
        self.assertEqual(r0, r1)
        self.assertEqual(r1.value, 16)

    def test_truncating_division_folds(self):
        for src, want in (("fn f() -> i64 !{} { return -7 / 2; }", -3),
                          ("fn f() -> i64 !{} { return -7 % 2; }", -1),
                          ("fn f() -> i64 !{} { return 7 / -2; }", -3),
                          ("fn f() -> i64 !{} { return 7 % -2; }", 1)):
            _, opt, r0, r1 = run_both(src, "f")
            self.assertEqual(r1.value, want, src)
            self.assertEqual(r0, r1, src)
            self.assertEqual(binops(fn_of(opt, "f")), [], src)

    def test_overflowing_ops_not_folded_and_still_trap(self):
        cases = [
            "fn f() -> i64 !{} { return 9223372036854775807 + 1; }",
            "fn f() -> i64 !{} { return -9223372036854775807 - 2; }",
            "fn f() -> i64 !{} { return 4611686018427387904 * 4; }",
            # -INT64_MIN: the negation itself must survive.
            "fn f() -> i64 !{} { let x: i64 = -9223372036854775807 - 1; "
            "return -x; }",
            # INT64_MIN / -1 (and %): trapping division, not wrapped.
            "fn f() -> i64 !{} { return (-9223372036854775807 - 1) / -1; }",
            "fn f() -> i64 !{} { return (-9223372036854775807 - 1) % -1; }",
        ]
        for src in cases:
            with self.subTest(src=src):
                _, opt, r0, r1 = run_both(src, "f")
                self.assertEqual(r0, r1)
                self.assertEqual(r1.kind, "trap")
                self.assertEqual(r1.trap, "overflow")
                # The trapping shape survives optimization unchanged
                # in kind: at least one binop/unary remains to trap.
                fn = fn_of(opt, "f")
                self.assertTrue(binops(fn) or of_type(fn, M.Unary), src)

    def test_in_range_boundary_folds(self):
        _, opt, _, r1 = run_both(
            "fn f() -> i64 !{} { return -9223372036854775807 - 1; }", "f")
        self.assertEqual(r1.value, -(2 ** 63))
        self.assertEqual(binops(fn_of(opt, "f")), [])

    def test_div_by_zero_not_folded(self):
        for src in ("fn f() -> i64 !{} { return 1 / 0; }",
                    "fn f() -> i64 !{} { return 1 % 0; }"):
            with self.subTest(src=src):
                _, opt, r0, r1 = run_both(src, "f")
                self.assertEqual(r0, r1)
                self.assertEqual(r1.trap, "div-by-zero")
                self.assertEqual(len(binops(fn_of(opt, "f"))), 1)

    def test_identities_keep_operand(self):
        for expr in ("x + 0", "0 + x", "x - 0", "x * 1", "1 * x", "x / 1"):
            with self.subTest(expr=expr):
                _, opt, r0, r1 = run_both(
                    f"fn f(x: i64) -> i64 !{{}} {{ return {expr}; }}",
                    "f", (41,))
                self.assertEqual(r0, r1)
                self.assertEqual(r1.value, 41)
                self.assertEqual(binops(fn_of(opt, "f")), [])
        _, opt, _, r1 = run_both(
            "fn f(x: i64) -> i64 !{} { return x * 0; }", "f", (41,))
        self.assertEqual(r1.value, 0)
        self.assertEqual(binops(fn_of(opt, "f")), [])
        _, opt, _, r1 = run_both(
            "fn f(x: i64) -> i64 !{} { return x % 1; }", "f", (41,))
        self.assertEqual(r1.value, 0)
        self.assertEqual(binops(fn_of(opt, "f")), [])

    def test_x_minus_x_and_self_compare(self):
        _, opt, _, r1 = run_both(
            "fn f(x: i64) -> i64 !{} { return x - x; }", "f", (9,))
        self.assertEqual(r1.value, 0)
        self.assertEqual(binops(fn_of(opt, "f")), [])
        _, opt, _, r1 = run_both(
            "fn f(x: i64) -> Bool !{} { return x == x; }", "f", (9,))
        self.assertEqual(r1.value, True)
        self.assertEqual(binops(fn_of(opt, "f")), [])

    def test_mul_zero_preserves_trapping_operand(self):
        # (1/0) * 0 folds to 0, but the division must still execute.
        _, opt, r0, r1 = run_both(
            "fn f() -> i64 !{} { return (1 / 0) * 0; }", "f")
        self.assertEqual(r0, r1)
        self.assertEqual(r1.trap, "div-by-zero")
        self.assertEqual(binops(fn_of(opt, "f"), "*"), [])
        self.assertEqual(len(binops(fn_of(opt, "f"), "/")), 1)

    def test_mul_zero_preserves_call_side_effects(self):
        src = ("fn g() -> i64 !{IoWrite} { print(9); return 5; } "
               "fn main() !{IoWrite} { print(g() * 0); print(0 * g()); }")
        _, opt, r0, r1 = run_both(src)
        self.assertEqual(r0, r1)
        self.assertEqual(r1.output, ("9", "0", "9", "0"))
        self.assertEqual(len(of_type(fn_of(opt, "main"), M.Call)), 2)

    def test_constant_if_merge_phi_folds(self):
        # Both branches are the literal 1 (distinct const SSAs): the
        # phi is known-constant and folds.
        _, opt, r0, r1 = run_both(
            "fn f(c: Bool) -> i64 !{} { if c { 1 } else { 1 } }", "f", (True,))
        self.assertEqual(r0, r1)
        self.assertEqual(r1.value, 1)
        self.assertEqual(of_type(fn_of(opt, "f"), M.Phi), [])

    def test_eval_helpers_checked_semantics(self):
        from mir.transforms import EvalTrap
        self.assertEqual(eval_binop("+", 2, 3), 5)
        self.assertEqual(eval_binop("/", -7, 2), -3)
        self.assertEqual(eval_binop("%", -7, 2), -1)
        self.assertEqual(eval_binop("==", True, 1), False)  # bool != int 1
        for op, a, b in (("+", 2 ** 63 - 1, 1), ("/", 1, 0),
                         ("/", -(2 ** 63), -1), ("%", -(2 ** 63), -1)):
            with self.assertRaises(EvalTrap):
                eval_binop(op, a, b)
        with self.assertRaises(EvalTrap):
            eval_unary("-", -(2 ** 63))
        self.assertEqual(eval_unary("!", True), False)
        # Unchecked wraps instead of trapping (folding never uses this:
        # it evaluates with checked=True and leaves overflow unfolded).
        self.assertEqual(eval_binop("+", 2 ** 63 - 1, 1, checked=False),
                         -(2 ** 63))


class TestCopyPropPhi(unittest.TestCase):
    def _chain_fn(self):
        # %1 = copy %0; %2 = copy %1; %3 = %2 + %2; return %3
        block = M.Block(id=0, instrs=[
            M.Copy(result="%1", src="%0"),
            M.Copy(result="%2", src="%1"),
            M.BinOp(result="%3", op="+", lhs="%2", rhs="%2", checked=True),
        ], terminator=M.Return(value="%3"))
        return M.Function(name="f", param_names=["x"], params=["%0"],
                          ret="i64", effects=frozenset(), blocks=[block],
                          entry=0)

    def test_copy_chain_propagates_to_ultimate_source(self):
        fn = self._chain_fn()
        self.assertGreater(copy_propagate(fn), 0)
        (bop,) = binops(fn)
        self.assertEqual((bop.lhs, bop.rhs), ("%0", "%0"))

    def test_copies_eliminated_by_full_pipeline(self):
        fn = self._chain_fn()
        mod = M.Module(name="t", functions=[fn])
        optimize_module(mod, level=1)
        verify_module(mod)
        self.assertEqual(of_type(fn, M.Copy), [])
        self.assertEqual(run_function(mod, "f", (20,)).value, 40)

    def test_copyprop_rewrites_phi_inputs(self):
        # bb1 defines %5 = copy %2; phi in bb3 reads %5 on that edge.
        fn = M.Function(
            name="f", param_names=["c"], params=["%0"], ret="i64",
            effects=frozenset(),
            blocks=[
                M.Block(id=0, instrs=[M.Const(result="%1", value=1)],
                        terminator=M.CondBr(cond="%0", then_bb=1, else_bb=2)),
                M.Block(id=1, instrs=[M.Const(result="%2", value=10),
                                      M.Copy(result="%5", src="%2")],
                        terminator=M.Br(target=3)),
                M.Block(id=2, instrs=[M.Const(result="%3", value=20)],
                        terminator=M.Br(target=3)),
                M.Block(id=3, instrs=[M.Phi(result="%4",
                                            inputs=[(1, "%5"), (2, "%3")])],
                        terminator=M.Return(value="%4")),
            ], entry=0)
        copy_propagate(fn)
        (phi,) = of_type(fn, M.Phi)
        self.assertEqual(dict(phi.inputs)[1], "%2")

    def test_identical_input_phi_simplified(self):
        fn = M.Function(
            name="f", param_names=["c"], params=["%0"], ret="i64",
            effects=frozenset(),
            blocks=[
                M.Block(id=0, instrs=[M.Const(result="%2", value=10)],
                        terminator=M.CondBr(cond="%0", then_bb=1, else_bb=2)),
                M.Block(id=1, instrs=[], terminator=M.Br(target=3)),
                M.Block(id=2, instrs=[], terminator=M.Br(target=3)),
                M.Block(id=3, instrs=[M.Phi(result="%4",
                                            inputs=[(1, "%2"), (2, "%2")])],
                        terminator=M.Return(value="%4")),
            ], entry=0)
        mod = M.Module(name="t", functions=[fn])
        self.assertEqual(simplify_phis(fn), 1)
        verify_module(mod)
        self.assertEqual(of_type(fn, M.Phi), [])
        self.assertEqual(run_function(mod, "f", (False,)).value, 10)

    def test_trivial_self_phi_simplified(self):
        # Loop header phi: entry value %1, latch value is the phi itself.
        fn = M.Function(
            name="f", param_names=["c"], params=["%0"], ret="i64",
            effects=frozenset(),
            blocks=[
                M.Block(id=0, instrs=[M.Const(result="%1", value=7)],
                        terminator=M.Br(target=1)),
                M.Block(id=1, instrs=[M.Phi(result="%2",
                                            inputs=[(0, "%1"), (1, "%2")])],
                        terminator=M.CondBr(cond="%0", then_bb=1, else_bb=2)),
                M.Block(id=2, instrs=[], terminator=M.Return(value="%2")),
            ], entry=0)
        mod = M.Module(name="t", functions=[fn])
        self.assertEqual(simplify_phis(fn), 1)
        verify_module(mod)
        self.assertEqual(run_function(mod, "f", (False,)).value, 7)
        self.assertEqual(run_function(mod, "f", (True,), max_steps=50).kind,
                         "trap")  # self-loop never exits on True


class TestCSE(unittest.TestCase):
    def test_same_block_duplicate_eliminated(self):
        _, opt, r0, r1 = run_both(
            "fn f(a: i64, b: i64) -> i64 !{} { return (a + b) + (a + b); }",
            "f", (3, 4))
        self.assertEqual(r0, r1)
        self.assertEqual(r1.value, 14)
        self.assertEqual(len(binops(fn_of(opt, "f"), "+")), 2)  # inner+outer

    def test_dominator_duplicate_across_blocks_eliminated(self):
        _, opt, r0, r1 = run_both(
            "fn f(c: Bool, x: i64) -> i64 !{} { let a: i64 = x + 1; "
            "if c { a + (x + 1) } else { 0 } }", "f", (True, 10))
        self.assertEqual(r0, r1)
        self.assertEqual(r1.value, 22)
        self.assertEqual(len(binops(fn_of(opt, "f"), "+")), 2)

    def test_sibling_branch_duplicates_kept(self):
        # Neither branch dominates the other: both x+1 must stay.
        _, opt, r0, r1 = run_both(
            "fn f(c: Bool, x: i64) -> i64 !{} { let mut y: i64 = 0; "
            "if c { y = x + 1; } else { y = x + 1; } y }", "f", (False, 10))
        self.assertEqual(r0, r1)
        self.assertEqual(r1.value, 11)
        self.assertEqual(len(binops(fn_of(opt, "f"), "+")), 2)

    def test_trapping_duplicate_dominated_eliminated_once(self):
        _, opt, r0, r1 = run_both(
            "fn f(x: i64) -> i64 !{} { return (x / x) + (x / x); }",
            "f", (0,))
        self.assertEqual(r0, r1)
        self.assertEqual(r1.trap, "div-by-zero")
        self.assertEqual(len(binops(fn_of(opt, "f"), "/")), 1)

    def test_const_duplicates_deduplicated(self):
        # fib's literal 2 is materialized in bb0 and again in bb2.
        src = ("fn fib(n: i64) -> i64 !{} { if n < 2 { return n; } "
               "return fib(n - 1) + fib(n - 2); } "
               "fn main() !{IoWrite} { print(fib(10)); }")
        _, opt, _, _ = run_both(src)
        fib = fn_of(opt, "fib")
        self.assertEqual(const_values(fib).count(2), 1)

    def test_user_calls_never_cse_d(self):
        src = ("fn g(x: i64) -> i64 !{IoWrite} { print(x); return x; } "
               "fn f() -> i64 !{IoWrite} { return g(1) + g(1); }")
        _, opt, r0, r1 = run_both(src, "f")
        self.assertEqual(r0, r1)
        self.assertEqual(r1.output, ("1", "1"))
        self.assertEqual(r1.value, 2)
        self.assertEqual(len(of_type(fn_of(opt, "f"), M.Call)), 2)

    def test_cse_pass_alone_returns_count_and_verifies(self):
        mod = lower(
            "fn f(a: i64, b: i64) -> i64 !{} { return (a + b) * (a + b); }")
        removed = cse(fn_of(mod, "f"))
        self.assertEqual(removed, 1)
        verify_module(mod)


class TestDCE(unittest.TestCase):
    def test_purity_predicate(self):
        cases = [
            (M.Const(result="%1", value=1), True),
            (M.Copy(result="%1", src="%0"), True),
            (M.Phi(result="%1", inputs=[]), True),
            (M.BinOp(result="%1", op="<", lhs="%0", rhs="%0"), True),
            (M.BinOp(result="%1", op="+", lhs="%0", rhs="%0",
                     checked=True), False),
            (M.BinOp(result="%1", op="+", lhs="%0", rhs="%0"), True),
            (M.BinOp(result="%1", op="/", lhs="%0", rhs="%0"), False),
            (M.Unary(result="%1", op="!"), True),
            (M.Unary(result="%1", op="-"), False),
            (M.IsErr(result="%1", src="%0"), True),
            (M.UnwrapOk(result="%1", src="%0"), False),
            (M.Call(result="%1", callee="Ok", args=["%0"]), True),
            (M.Call(result="%1", callee="f", args=[]), False),
            (M.Effect(result="%1", name="print", atom="IoWrite",
                      args=["%0"]), False),
        ]
        for instr, want in cases:
            self.assertEqual(is_dce_removable(instr), want, instr)

    def test_dead_pure_chain_removed_by_pipeline(self):
        _, opt, r0, r1 = run_both(
            "fn f(x: i64) -> i64 !{} { let a: Bool = x < 3; "
            "let b: Bool = !a; 7 }", "f", (100,))
        self.assertEqual(r0, r1)
        self.assertEqual(r1.value, 7)
        fn = fn_of(opt, "f")
        self.assertEqual(binops(fn), [])
        self.assertEqual(of_type(fn, M.Unary), [])

    def test_dead_checked_arithmetic_kept(self):
        # x + 1 may overflow (x = INT64_MAX): DCE must not delete it
        # even though its result is unused.
        _, opt, r0, r1 = run_both(
            "fn f(x: i64) -> i64 !{} { let y: i64 = x + 1; 42 }",
            "f", (2 ** 63 - 1,))
        self.assertEqual(r0, r1)
        self.assertEqual(r1.trap, "overflow")
        self.assertEqual(len(binops(fn_of(opt, "f"), "+")), 1)

    def test_dead_call_and_effect_kept(self):
        src = ("fn g() -> i64 !{IoWrite} { print(9); return 1; } "
               "fn main() !{IoWrite} { let x: i64 = g(); print(0); }")
        _, opt, r0, r1 = run_both(src)
        self.assertEqual(r0, r1)
        self.assertEqual(r1.output, ("9", "0"))
        self.assertEqual(len(of_type(fn_of(opt, "main"), M.Call)), 1)

    def test_dce_pass_removes_only_pure_dead(self):
        block = M.Block(id=0, instrs=[
            M.Const(result="%1", value=5),                              # dead pure
            M.BinOp(result="%2", op="<", lhs="%0", rhs="%1"),           # dead pure
            M.BinOp(result="%3", op="+", lhs="%0", rhs="%1",
                    checked=True),                                      # dead, traps
            M.Unary(result="%4", op="-", operand="%0"),                 # dead, traps
            M.Call(result="%5", callee="Ok", args=["%1"]),              # dead pure
        ], terminator=M.Return(value="%1"))
        fn = M.Function(name="f", param_names=["x"], params=["%0"],
                        ret="i64", effects=frozenset(), blocks=[block],
                        entry=0)
        removed = dead_code_eliminate(fn)
        self.assertEqual(removed, 2)  # %2 and %5; %1 stays (returned)
        remaining = {i.result for i in all_instrs(fn)}
        self.assertEqual(remaining, {"%1", "%3", "%4"})


class TestEquivalence(unittest.TestCase):
    def assert_equiv(self, src, entry="main", args=(), **kw):
        _, _, r0, r1 = run_both(src, entry, args)
        self.assertEqual(r0, r1, src)
        return r1

    def test_fib_main_and_function(self):
        src = ("fn fib(n: i64) -> i64 !{} { if n < 2 { return n; } "
               "return fib(n - 1) + fib(n - 2); } "
               "fn main() !{IoWrite} { print(fib(10)); }")
        r = self.assert_equiv(src)
        self.assertEqual(r.output, ("55",))
        for n, want in ((0, 0), (1, 1), (10, 55), (15, 610)):
            r = self.assert_equiv(src, "fib", (n,))
            self.assertEqual(r.value, want)

    def test_while_loops(self):
        r = self.assert_equiv(
            "fn f() -> i64 !{} { let mut i: i64 = 0; let mut s: i64 = 0; "
            "while i < 10 { s = s + i; i = i + 1; } s }", "f")
        self.assertEqual(r.value, 45)
        r = self.assert_equiv(
            "fn main() !{IoWrite} { let mut i: i64 = 0; let mut s: i64 = 0; "
            "while i <= 10 { s = s + i; i = i + 1; } print(s); }")
        self.assertEqual(r.output, ("55",))

    def test_traps_preserve_prior_prints(self):
        cases = [
            ("fn main() !{IoWrite} { print(1); print(1 / 0); }",
             ("1",), "div-by-zero"),
            ("fn main() !{IoWrite} { print(1); print(1 % 0); }",
             ("1",), "div-by-zero"),
            ("fn main() !{IoWrite} { print(7); "
             "print(9223372036854775807 + 1); }", ("7",), "overflow"),
            ("fn main() !{IoWrite} { print(7); "
             "print((-9223372036854775807 - 1) / -1); }", ("7",), "overflow"),
        ]
        for src, output, trap in cases:
            with self.subTest(src=src):
                r = self.assert_equiv(src)
                self.assertEqual(r.output, output)
                self.assertEqual(r.trap, trap)

    def test_trapping_cases_dump_unchanged(self):
        # Nothing here is foldable/CSE-able/DCE-able, so O0 == opt dump.
        for src in ("fn f() -> i64 !{} { return 1 / 0; }",
                    "fn f() -> i64 !{} { return 9223372036854775807 + 1; }"):
            o0 = lower(src)
            opt = optimize_copy(o0, level=1)
            self.assertEqual(format_module(o0), format_module(opt), src)

    def test_short_circuit_skips_trapping_rhs(self):
        r = self.assert_equiv(
            "fn main() !{IoWrite} { print(false && (1 / 0 == 0)); "
            "print(true || (1 / 0 == 0)); }")
        self.assertEqual(r.output, ("false", "true"))
        self.assertEqual(r.kind, "return")

    def test_result_try_ok_and_err(self):
        r = self.assert_equiv(
            "fn f() -> Result<i64, i64> !{} "
            "{ let v = Ok(41 + 1)?; Ok(v + 1) }", "f")
        self.assertEqual(r.value, MirResult(True, 43))
        # `?` on Err propagates the fail edge.
        r = self.assert_equiv(
            "fn f() -> Result<i64, i64> !{} { fail 7; } "
            "fn g() -> Result<i64, i64> !{} { let v = f()?; v }", "g")
        self.assertEqual((r.kind, r.value), ("fail", 7))
        r = self.assert_equiv(
            "fn f() -> Result<i64, i64> !{} { fail 7; }", "f")
        self.assertEqual((r.kind, r.value), ("fail", 7))

    def test_mixed_program(self):
        src = ("fn f(x: i64) -> i64 !{} { let a: i64 = (x + 0) * 1; "
               "let b: i64 = a + a; return b + (x + 0) * 1; } "
               "fn main() !{IoWrite} { print(f(21)); print(f(0)); }")
        r = self.assert_equiv(src)
        self.assertEqual(r.output, ("63", "0"))


class TestInterpreter(unittest.TestCase):
    def test_phi_assignment_is_simultaneous(self):
        # Loop swapping x/y (%3/%4) twice returns x to its start (1)
        # only if phis read the pre-phi frame; sequential assignment
        # in phi order would give 2.  %5/%6/%8 are the i-counter
        # (i+1 reuses the const %0 == 1 defined in bb0).
        fn = M.Function(
            name="swap", param_names=[], params=[], ret="i64",
            effects=frozenset(),
            blocks=[
                M.Block(id=0, instrs=[
                    M.Const(result="%0", value=1),
                    M.Const(result="%1", value=2),
                    M.Const(result="%2", value=0),
                    M.Const(result="%7", value=2),
                ], terminator=M.Br(target=1)),
                M.Block(id=1, instrs=[
                    M.Phi(result="%3", inputs=[(0, "%0"), (2, "%4")]),
                    M.Phi(result="%4", inputs=[(0, "%1"), (2, "%3")]),
                    M.Phi(result="%5", inputs=[(0, "%2"), (2, "%6")]),
                    M.BinOp(result="%8", op="<", lhs="%5", rhs="%7"),
                    M.BinOp(result="%6", op="+", lhs="%5", rhs="%0",
                            checked=True),
                ], terminator=M.CondBr(cond="%8", then_bb=2, else_bb=3)),
                M.Block(id=2, instrs=[], terminator=M.Br(target=1)),
                M.Block(id=3, instrs=[], terminator=M.Return(value="%3")),
            ], entry=0)
        mod = M.Module(name="t", functions=[fn])
        verify_module(mod)
        self.assertEqual(run_function(mod, "swap").value, 1)

    def test_step_limit_traps_instead_of_hanging(self):
        mod = lower("fn f() -> i64 !{} { while true { } 1 }")
        r = run_function(mod, "f", (), max_steps=200)
        self.assertEqual(r.kind, "trap")
        self.assertEqual(r.trap, "step-limit")

    def test_unknown_function_is_programmer_error(self):
        mod = lower("fn f() -> i64 !{} { return 1; }")
        with self.assertRaises(ValueError):
            run_function(mod, "nope")


class TestPipeline(unittest.TestCase):
    def test_level_zero_is_noop(self):
        mod = lower("fn f() -> i64 !{} { return (1 + 2) * 3; }")
        before = format_module(mod)
        stats = optimize_module(mod, level=0)
        self.assertEqual(stats.total, 0)
        self.assertEqual(format_module(mod), before)

    def test_invalid_level_rejected(self):
        mod = lower("fn f() -> i64 !{} { return 1; }")
        with self.assertRaises(ValueError):
            optimize_module(mod, level=3)

    def test_optimize_copy_does_not_mutate_input(self):
        mod = lower("fn f() -> i64 !{} { return (1 + 2) * 3; }")
        before = format_module(mod)
        opt = optimize_copy(mod, level=1, verify=True)
        self.assertEqual(format_module(mod), before)
        self.assertNotEqual(format_module(opt), before)

    def test_optimized_output_verifies_and_is_idempotent(self):
        samples = [
            'fn main() !{IoWrite} { print("hi"); print(1 + 2 * 3); }',
            "fn fib(n: i64) -> i64 !{} { if n < 2 { return n; } "
            "return fib(n - 1) + fib(n - 2); } "
            "fn main() !{IoWrite} { print(fib(10)); }",
            "fn f() -> Result<i64, i64> !{} { let v = Ok(1)?; v }",
            "fn f() -> i64 !{} { let mut i: i64 = 0; "
            "while i < 3 { i = i + 1; } i }",
            "fn f(a: Bool, b: Bool) -> Bool !{} { return a && b || a; }",
            "fn f() -> i64 !{} { return 1 / 0; }",
        ]
        for src in samples:
            with self.subTest(src=src):
                mod = lower(src)
                stats = optimize_module(mod, level=1, verify=True)
                self.assertGreaterEqual(stats.total, 0)
                dump = format_module(mod)
                again = optimize_module(mod, level=1, verify=True)
                self.assertEqual(again.total, 0)
                self.assertEqual(format_module(mod), dump)

    def test_stats_shape(self):
        mod = lower("fn f() -> i64 !{} { return (1 + 2) * (3 + 4); }")
        stats = optimize_module(mod, level=1)
        d = stats.to_dict()
        self.assertGreater(d["const_folds"], 0)
        self.assertEqual(d["total"], stats.total)
        self.assertEqual(
            d["total"],
            d["const_folds"] + d["copies_propagated"]
            + d["phis_simplified"] + d["cse_eliminated"] + d["dce_removed"])


def _o1_copy(mod, level=1):
    new = copy.deepcopy(mod)
    stats = optimize_o1(new, level=level, verify=True)
    return new, stats


def _run_o1_both(src, entry="main", args=(), level=1):
    """(o0, o1, o0 result, o1 result, stats) like run_both, full -O1."""
    o0 = lower(src)
    o1, stats = _o1_copy(o0, level)
    runner = run_module if entry == "main" else run_function
    return o0, o1, runner(o0, entry, args), runner(o1, entry, args), stats


def _calls_to(fn, name=None):
    return [i for i in of_type(fn, M.Call)
            if name is None or i.callee == name]


def _loop_shape(fn):
    """(preheader id, loop block ids, header id) for a single-loop fn."""
    from mir.transforms import _natural_loops_by_header

    loops, _dom, _reach, preds = _natural_loops_by_header(fn)
    assert len(loops) == 1, loops
    header = next(iter(loops))
    blocks = loops[header]
    outside = {p for p in preds[header] if p not in blocks}
    assert len(outside) == 1, outside
    return outside.pop(), blocks, header


def _block_containing(fn, instr):
    for b in fn.blocks:
        if any(i is instr for i in b.instrs):
            return b
    return None


class TestLICM(unittest.TestCase):
    def test_purity_predicate_pure_non_trapping_only(self):
        cases = [
            (M.Const(result="%1", value=1), True),
            (M.Copy(result="%1", src="%0"), True),
            (M.Phi(result="%1", inputs=[]), False),
            (M.BinOp(result="%1", op="<", lhs="%0", rhs="%0"), True),
            (M.BinOp(result="%1", op="==", lhs="%0", rhs="%0"), True),
            (M.BinOp(result="%1", op="+", lhs="%0", rhs="%0"), True),
            (M.BinOp(result="%1", op="+", lhs="%0", rhs="%0",
                     checked=True), False),
            (M.BinOp(result="%1", op="*", lhs="%0", rhs="%0",
                     checked=True), False),
            (M.BinOp(result="%1", op="/", lhs="%0", rhs="%0"), False),
            (M.BinOp(result="%1", op="%", lhs="%0", rhs="%0"), False),
            (M.Unary(result="%1", op="!"), True),
            (M.Unary(result="%1", op="-"), False),
            (M.IsErr(result="%1", src="%0"), True),
            (M.UnwrapOk(result="%1", src="%0"), False),
            (M.UnwrapErr(result="%1", src="%0"), False),
            (M.Call(result="%1", callee="Ok", args=["%0"]), True),
            (M.Call(result="%1", callee="f", args=[]), False),
            (M.Effect(result="%1", name="print", atom="IoWrite",
                      args=["%0"]), False),
        ]
        for instr, want in cases:
            self.assertEqual(is_licm_hoistable(instr), want, instr)

    def test_invariant_comparison_hoisted_to_preheader(self):
        src = ("fn f(n: i64, x: i64) -> i64 !{} { let mut i: i64 = 0; "
               "let mut s: i64 = 0; while (i < n) { if x < 100 { s = s + 1; } "
               "i = i + 1; } s }")
        mod = lower(src)
        fn = fn_of(mod, "f")
        pre_id, loop_blocks, _header = _loop_shape(fn)
        (inv,) = [b for b in binops(fn, "<") if b.lhs == fn.params[1]]
        self.assertIn(_block_containing(fn, inv).id, loop_blocks)

        self.assertGreater(licm(fn), 0)
        verify_module(mod)
        self.assertEqual(_block_containing(fn, inv).id, pre_id)
        self.assertEqual(run_function(mod, "f", (5, 3)).value, 5)
        self.assertEqual(run_function(mod, "f", (0, 3)).value, 0)
        self.assertEqual(run_function(mod, "f", (5, 300)).value, 0)

    def test_invariant_chain_hoists_in_dependency_order(self):
        src = ("fn f(n: i64, x: i64) -> i64 !{} { let mut i: i64 = 0; "
               "let mut s: i64 = 0; while (i < n) "
               "{ if !(x < 100) { s = s + 1; } i = i + 1; } s }")
        mod = lower(src)
        fn = fn_of(mod, "f")
        pre_id, _blocks, _header = _loop_shape(fn)
        self.assertGreater(licm(fn), 0)
        verify_module(mod)
        pre = fn.block_map[pre_id]
        (inv,) = [b for b in binops(fn, "<") if b.lhs == fn.params[1]
                  and _block_containing(fn, b) is pre]
        (neg,) = [u for u in of_type(fn, M.Unary)
                  if u.op == "!" and _block_containing(fn, u) is pre]
        self.assertEqual(neg.operand, inv.result)
        self.assertLess(pre.instrs.index(inv), pre.instrs.index(neg))
        self.assertEqual(run_function(mod, "f", (4, 300)).value, 4)
        self.assertEqual(run_function(mod, "f", (4, 3)).value, 0)

    def test_trapping_invariant_never_hoisted(self):
        src = ("fn f(n: i64, y: i64) -> i64 !{} { let mut i: i64 = 0; "
               "let mut s: i64 = 0; while (i < n) { s = s + 10 / y; "
               "i = i + 1; } s }")
        mod = lower(src)
        fn = fn_of(mod, "f")
        pre_id, loop_blocks, _header = _loop_shape(fn)
        licm(fn)  # may hoist the pure consts, never the division
        verify_module(mod)
        (div,) = binops(fn, "/")
        self.assertIn(_block_containing(fn, div).id, loop_blocks)
        self.assertNotEqual(_block_containing(fn, div).id, pre_id)
        # Zero-trip: the un-hoisted division must not trap at all;
        # entered with y == 0 it traps exactly as at -O0.
        self.assertEqual(run_function(mod, "f", (0, 0)).value, 0)
        r = run_function(mod, "f", (3, 0))
        self.assertEqual((r.kind, r.trap), ("trap", "div-by-zero"))

    def test_o1_pipeline_hoists_and_counts(self):
        src = ("fn f(n: i64, x: i64) -> i64 !{} { let mut i: i64 = 0; "
               "let mut s: i64 = 0; while (i < n) { if x < 100 { s = s + 1; } "
               "i = i + 1; } s }")
        _o0, o1, r0, r1, stats = _run_o1_both(src, "f", (7, 42))
        self.assertEqual(r0, r1)
        self.assertEqual(r1.value, 7)
        self.assertGreater(stats.licm_hoisted, 0)
        fn = fn_of(o1, "f")
        pre_id, _blocks, _header = _loop_shape(fn)
        (inv,) = [b for b in binops(fn, "<") if b.lhs == fn.params[1]]
        self.assertEqual(_block_containing(fn, inv).id, pre_id)


def _chain_module(n_binops):
    """big(x) = x + x + ... (n_binops checked adds); main returns big(1).

    Callee cost is exactly n_binops + 1 (return terminator).
    """
    instrs = []
    prev = "%0"
    for i in range(1, n_binops + 1):
        instrs.append(M.BinOp(result=f"%{i}", op="+", lhs=prev, rhs="%0",
                              checked=True))
        prev = f"%{i}"
    callee = M.Function(
        name="big", param_names=["x"], params=["%0"], ret="i64",
        effects=frozenset(),
        blocks=[M.Block(id=0, instrs=instrs,
                        terminator=M.Return(value=prev))], entry=0)
    caller = M.Function(
        name="main", param_names=[], params=[], ret="i64",
        effects=frozenset(),
        blocks=[M.Block(id=0, instrs=[
            M.Const(result="%0", value=1),
            M.Call(result="%1", callee="big", args=["%0"])],
            terminator=M.Return(value="%1"))], entry=0)
    return M.Module(name="t", functions=[callee, caller])


class SpawnInstr:
    """Stand-in for a spawn op (the IR subset has no spawn instr yet)."""

    def __init__(self, result=None):
        self.result = result


class ScopeEnterInstr:
    """Stand-in for a scope-enter op (barrier spelling check)."""

    def __init__(self, result=None):
        self.result = result


class TestInlining(unittest.TestCase):
    def test_small_helper_inlined(self):
        src = ("fn add(a: i64, b: i64) -> i64 !{} { return a + b; } "
               "fn main() !{IoWrite} { print(add(20, 22)); }")
        _o0, o1, r0, r1, stats = _run_o1_both(src)
        self.assertEqual(r0, r1)
        self.assertEqual(r1.output, ("42",))
        self.assertGreaterEqual(stats.inlined, 1)
        self.assertEqual(_calls_to(fn_of(o1, "main"), "add"), [])

    def test_multi_exit_helper_inlined(self):
        src = ("fn classify(x: i64) -> i64 !{} "
               "{ if x < 0 { return -1; } return x * 2; } "
               "fn f(x: i64) -> i64 !{} { return classify(x) + 1; }")
        for arg, want in ((-5, 0), (0, 1), (21, 43)):
            _o0, o1, r0, r1, _st = _run_o1_both(src, "f", (arg,))
            self.assertEqual(r0, r1, arg)
            self.assertEqual(r1.value, want, arg)
            self.assertEqual(_calls_to(fn_of(o1, "f"), "classify"), [],
                             arg)

    def test_loop_helper_inlined(self):
        src = ("fn sum(n: i64) -> i64 !{} { let mut i: i64 = 0; "
               "let mut s: i64 = 0; while (i < n) { s = s + i; i = i + 1; } "
               "s } fn f(n: i64) -> i64 !{} { return sum(n) * 2; }")
        _o0, o1, r0, r1, _st = _run_o1_both(src, "f", (10,))
        self.assertEqual(r0, r1)
        self.assertEqual(r1.value, 90)
        self.assertEqual(_calls_to(fn_of(o1, "f"), "sum"), [])

    def test_fail_edge_becomes_err_at_call_boundary(self):
        # Direct return: call result is Err(7), NOT a fail of f.
        src = ("fn g() -> Result<i64, i64> !{} { fail 7; } "
               "fn f() -> Result<i64, i64> !{} { let r = g(); r }")
        _o0, o1, r0, r1, _st = _run_o1_both(src, "f")
        self.assertEqual(r0, r1)
        self.assertEqual(r1.kind, "return")
        self.assertEqual(r1.value, MirResult(False, 7))
        self.assertEqual(_calls_to(fn_of(o1, "f"), "g"), [])
        # With `?`: the Err becomes f's fail edge, as at -O0.
        src2 = ("fn g() -> Result<i64, i64> !{} { fail 7; } "
                "fn f() -> Result<i64, i64> !{} { let v = g()?; v + 1 }")
        _o0, o1, r0, r1, _st = _run_o1_both(src2, "f")
        self.assertEqual(r0, r1)
        self.assertEqual((r1.kind, r1.value), ("fail", 7))
        self.assertEqual(_calls_to(fn_of(o1, "f"), "g"), [])

    def test_effectful_helper_preserves_print_order(self):
        src = ("fn g(x: i64) -> i64 !{IoWrite} { print(x); return x + 1; } "
               "fn main() !{IoWrite} { print(g(41)); }")
        _o0, o1, r0, r1, _st = _run_o1_both(src)
        self.assertEqual(r0, r1)
        self.assertEqual(r1.output, ("41", "42"))
        self.assertEqual(_calls_to(fn_of(o1, "main"), "g"), [])

    def test_inline_boundary_25_and_75(self):
        from mir.optimizer import function_cost

        cases = [  # (binops, level, inlines?) cost = binops + 1
            (24, 1, True),    # cost 25 == -O1 threshold: boundary inlines
            (25, 1, False),   # cost 26 > 25
            (25, 2, True),    # cost 26 <= 75 at -O2
            (74, 2, True),    # cost 75 == -O2 threshold: boundary inlines
            (75, 2, False),   # cost 76 > 75
            (74, 1, False),   # cost 75 > 25 at -O1
        ]
        for n_binops, level, want in cases:
            with self.subTest(cost=n_binops + 1, level=level):
                mod = _chain_module(n_binops)
                verify_module(mod)
                self.assertEqual(
                    function_cost(fn_of(mod, "big")), n_binops + 1)
                want_value = run_module(mod).value
                decisions = []
                self.assertEqual(
                    inline_module(mod, level=level,
                                  decisions=decisions),
                    1 if want else 0)
                verify_module(mod)
                self.assertEqual(
                    len(_calls_to(fn_of(mod, "main"), "big")),
                    0 if want else 1)
                self.assertEqual(run_module(mod).value, want_value)
                (decision,) = decisions
                self.assertEqual(decision.should_inline, want)
                self.assertEqual(decision.cost, n_binops + 1)
                self.assertEqual(decision.effective_threshold,
                                 (25 if level == 1 else 75)
                                 * decision.loop_factor)

    def test_recursive_callee_barrier(self):
        src = ("fn fib(n: i64) -> i64 !{} { if n < 2 { return n; } "
               "return fib(n - 1) + fib(n - 2); } "
               "fn main() !{IoWrite} { print(fib(10)); }")
        _o0, o1, r0, r1, stats = _run_o1_both(src)
        self.assertEqual(r0, r1)
        self.assertEqual(r1.output, ("55",))
        self.assertEqual(stats.inlined, 0)
        self.assertEqual(len(_calls_to(fn_of(o1, "main"), "fib")), 1)
        self.assertEqual(len(_calls_to(fn_of(o1, "fib"), "fib")), 2)

    def test_mutual_recursion_barrier(self):
        src = ("fn a(n: i64) -> i64 !{} { if n <= 0 { return 0; } "
               "return b(n - 1); } "
               "fn b(n: i64) -> i64 !{} { if n <= 0 { return 1; } "
               "return a(n - 1); } "
               "fn main() !{IoWrite} { print(a(4)); }")
        _o0, o1, r0, r1, stats = _run_o1_both(src)
        self.assertEqual(r0, r1)
        self.assertEqual(r1.output, ("0",))
        self.assertEqual(stats.inlined, 0)
        self.assertEqual(len(_calls_to(fn_of(o1, "main"), "a")), 1)

    def test_spawn_and_scope_barriers(self):
        for cls in (SpawnInstr, ScopeEnterInstr):
            with self.subTest(barrier=cls.__name__):
                callee = M.Function(
                    name="s", param_names=["x"], params=["%0"], ret="i64",
                    effects=frozenset(),
                    blocks=[M.Block(id=0, instrs=[
                        cls(result="%1"),
                        M.Copy(result="%2", src="%0")],
                        terminator=M.Return(value="%2"))], entry=0)
                caller = M.Function(
                    name="main", param_names=[], params=[], ret="i64",
                    effects=frozenset(),
                    blocks=[M.Block(id=0, instrs=[
                        M.Const(result="%0", value=3),
                        M.Call(result="%1", callee="s", args=["%0"])],
                        terminator=M.Return(value="%1"))], entry=0)
                mod = M.Module(name="t", functions=[callee, caller])
                verify_module(mod)
                decisions = []
                self.assertEqual(
                    inline_module(mod, level=1, decisions=decisions), 0)
                self.assertEqual(len(_calls_to(caller, "s")), 1)
                self.assertFalse(decisions[0].should_inline)
                self.assertEqual(decisions[0].reason, "barrier")

    def test_undeclared_effects_barrier(self):
        # g prints (IoWrite) but f declares !{}: inlining would put an
        # IoWrite effect into f and fail verification, so it is barred.
        src = ("fn g() -> i64 !{IoWrite} { print(9); return 5; } "
               "fn f() -> i64 !{} { return g(); }")
        _o0, o1, r0, r1, stats = _run_o1_both(src, "f")
        self.assertEqual(r0, r1)
        self.assertEqual((r1.value, r1.output), (5, ("9",)))
        self.assertEqual(stats.inlined, 0)
        self.assertEqual(len(_calls_to(fn_of(o1, "f"), "g")), 1)

    def test_caller_budget_bounds_inlining(self):
        # 17 calls to a cost-25 callee: -O1 caller budget is 400, so
        # exactly 16 fit (16*25 == 400); the 17th stays a call.
        mod = _chain_module(24)
        caller_instrs = [M.Const(result="%0", value=1)]
        ssa = 1
        acc = None
        for _ in range(17):
            caller_instrs.append(
                M.Call(result=f"%{ssa}", callee="big", args=["%0"]))
            callr, ssa = f"%{ssa}", ssa + 1
            if acc is None:
                acc = callr
            else:
                caller_instrs.append(
                    M.BinOp(result=f"%{ssa}", op="+", lhs=acc, rhs=callr,
                            checked=True))
                acc, ssa = f"%{ssa}", ssa + 1
        caller = fn_of(mod, "main")
        caller.blocks[0].instrs = caller_instrs
        caller.blocks[0].terminator = M.Return(value=acc)
        verify_module(mod)
        want = run_module(mod)
        self.assertEqual(inline_module(mod, level=1), 16)
        verify_module(mod)
        self.assertEqual(len(_calls_to(caller, "big")), 1)
        self.assertEqual(run_module(mod), want)

    def test_depth_cap_bounds_nested_inlining(self):
        # f1 -> f2 -> ... -> f6 (leaf).  -O1 depth cap 3: f1 expands
        # f2/f3/f4 (depths 1-3) and stops at the f5 call.
        parts = [f"fn f{i}(x: i64) -> i64 !{{}} "
                 f"{{ return f{i + 1}(x) + 1; }}" for i in range(1, 6)]
        parts.append("fn f6(x: i64) -> i64 !{} { return x + 1; }")
        src = " ".join(parts)
        _o0, o1, r0, r1, _st = _run_o1_both(src, "f1", (10,))
        self.assertEqual(r0, r1)
        self.assertEqual(r1.value, 16)
        self.assertEqual([c.callee for c in _calls_to(fn_of(o1, "f1"))],
                         ["f5"])

    def test_loop_factor_doubles_threshold(self):
        # big26 costs 26 (25 adds + return): refused outside a loop at
        # -O1 (25), inlined inside one (effective threshold 2*25=50).
        expr = " + ".join(["x"] * 26)
        src = (f"fn big26(x: i64) -> i64 !{{}} {{ return {expr}; }} "
               "fn f(n: i64, x: i64) -> i64 !{} { let mut i: i64 = 0; "
               "let mut s: i64 = 0; while (i < n) { s = s + big26(x); "
               "i = i + 1; } s }")
        mod = lower(src)
        from mir.optimizer import function_cost
        self.assertEqual(function_cost(fn_of(mod, "big26")), 26)
        decisions = []
        self.assertEqual(inline_module(mod, level=1,
                                       decisions=decisions), 1)
        verify_module(mod)
        (decision,) = [d for d in decisions if d.callee == "big26"]
        self.assertEqual((decision.loop_factor,
                          decision.effective_threshold,
                          decision.should_inline), (2, 50, True))
        self.assertEqual(run_function(mod, "f", (3, 2)).value, 3 * 52)


class TestO1Pipeline(unittest.TestCase):
    def assert_o1_equiv(self, src, entry="main", args=(), level=1):
        _o0, _o1, r0, r1, stats = _run_o1_both(src, entry, args, level)
        self.assertEqual(r0, r1, src)
        return r1, stats

    def test_o1_equals_o0_battery(self):
        cases = [
            ("fn fib(n: i64) -> i64 !{} { if n < 2 { return n; } "
             "return fib(n - 1) + fib(n - 2); } "
             "fn main() !{IoWrite} { print(fib(12)); }", "main", ()),
            ("fn f() -> i64 !{} { let mut i: i64 = 0; let mut s: i64 = 0; "
             "while i < 10 { s = s + i; i = i + 1; } s }", "f", ()),
            ("fn main() !{IoWrite} { print(7); print(1 / 0); }",
             "main", ()),
            ("fn main() !{IoWrite} { print(7); "
             "print(9223372036854775807 + 1); }", "main", ()),
            ("fn f(n: i64, y: i64) -> i64 !{} { let mut i: i64 = 0; "
             "let mut s: i64 = 0; while (i < n) { s = s + 10 / y; "
             "i = i + 1; } s }", "f", (0, 0)),
            ("fn f(n: i64, y: i64) -> i64 !{} { let mut i: i64 = 0; "
             "let mut s: i64 = 0; while (i < n) { s = s + 10 / y; "
             "i = i + 1; } s }", "f", (3, 0)),
            ("fn g() -> Result<i64, i64> !{} { Ok(41 + 1) } "
             "fn f() -> Result<i64, i64> !{} { let v = g()?; v + 1 }",
             "f", ()),
            ("fn main() !{IoWrite} { print(false && (1 / 0 == 0)); "
             "print(true || (1 / 0 == 0)); }", "main", ()),
            ("fn h(x: i64) -> i64 !{IoWrite} { print(x); return x * 3; } "
             "fn main() !{IoWrite} { print(h(2) + h(3)); }", "main", ()),
        ]
        for src, entry, args in cases:
            with self.subTest(src=src, entry=entry, args=args):
                self.assert_o1_equiv(src, entry, args)

    def test_level_zero_noop_and_invalid_level(self):
        mod = lower("fn f() -> i64 !{} { return (1 + 2) * 3; }")
        before = format_module(mod)
        stats = optimize_o1(mod, level=0)
        self.assertEqual(stats.total, 0)
        self.assertEqual(format_module(mod), before)
        with self.assertRaises(ValueError):
            optimize_o1(mod, level=3)

    def test_pipeline_flag_matches_optimize_o1(self):
        src = ("fn add(a: i64, b: i64) -> i64 !{} { return a + b; } "
               "fn main() !{IoWrite} { print(add(1, 2)); }")
        mod = lower(src)
        via_flag = copy.deepcopy(mod)
        stats_flag = optimize_module(via_flag, level=1, pipeline=True,
                                     verify=True)
        via_entry = copy.deepcopy(mod)
        stats_entry = optimize_o1(via_entry, level=1, verify=True)
        self.assertEqual(format_module(via_flag), format_module(via_entry))
        self.assertEqual(stats_flag.to_dict(), stats_entry.to_dict())
        self.assertGreater(stats_entry.inlined, 0)

    def test_optimize_copy_pipeline_keeps_o0(self):
        mod = lower("fn f(x: i64) -> i64 !{} { return (x + 0) * 1; }")
        before = format_module(mod)
        opt = optimize_copy(mod, level=1, pipeline=True, verify=True)
        self.assertEqual(format_module(mod), before)
        self.assertNotEqual(format_module(opt), before)

    def test_stats_include_licm_and_inlined(self):
        src = ("fn add(a: i64, b: i64) -> i64 !{} { return a + b; } "
               "fn f(n: i64, x: i64) -> i64 !{} { let mut i: i64 = 0; "
               "let mut s: i64 = 0; while (i < n) { if x < 100 "
               "{ s = add(s, 1); } i = i + 1; } s }")
        r1, stats = self.assert_o1_equiv(src, "f", (6, 5))
        self.assertEqual(r1.value, 6)
        d = stats.to_dict()
        self.assertGreater(d["licm_hoisted"], 0)
        self.assertGreaterEqual(d["inlined"], 1)
        self.assertEqual(
            d["total"],
            d["const_folds"] + d["copies_propagated"]
            + d["phis_simplified"] + d["cse_eliminated"]
            + d["dce_removed"] + d["licm_hoisted"] + d["inlined"])

    def test_o1_idempotent_on_simple_program(self):
        src = ("fn add(a: i64, b: i64) -> i64 !{} { return a + b; } "
               "fn f(n: i64, x: i64) -> i64 !{} { let mut i: i64 = 0; "
               "let mut s: i64 = 0; while (i < n) { if x < 100 "
               "{ s = add(s, 1); } i = i + 1; } s }")
        mod = lower(src)
        optimize_o1(mod, level=1, verify=True)
        dump = format_module(mod)
        again = optimize_o1(mod, level=1, verify=True)
        self.assertEqual(again.total, 0)
        self.assertEqual(format_module(mod), dump)

    def test_level2_pipeline_uses_75_threshold(self):
        mod = _chain_module(25)  # cost 26: refused at -O1, in at -O2
        verify_module(mod)
        want = run_module(mod)
        o1, stats_o1 = _o1_copy(mod, level=1)
        self.assertEqual(stats_o1.inlined, 0)
        self.assertEqual(run_module(o1), want)
        o2, stats_o2 = _o1_copy(mod, level=2)
        self.assertGreaterEqual(stats_o2.inlined, 1)
        self.assertEqual(run_module(o2), want)
        self.assertEqual(_calls_to(fn_of(o2, "main"), "big"), [])


if __name__ == "__main__":
    unittest.main()

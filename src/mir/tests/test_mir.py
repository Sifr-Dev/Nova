"""MIR lowering + verifier tests (spec/optimizer.md OP-M1/M2/M3/M5, T8).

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
    LowerError,
    MirError,
    format_module,
    lower_source,
    predecessor_edges,
    verify_function,
    verify_module,
)
__all__ = ["TestLowering", "TestVerifier"]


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


class TestLowering(unittest.TestCase):
    def test_hello_print_effect_and_return(self):
        mod = lower('fn main() !{IoWrite} { print("hello"); }')
        fn = fn_of(mod, "main")
        effects = of_type(fn, M.Effect)
        self.assertEqual(len(effects), 1)
        self.assertEqual((effects[0].name, effects[0].atom), ("print", "IoWrite"))
        self.assertEqual(fn.effects, frozenset({"IoWrite"}))
        self.assertIsInstance(fn.blocks[fn.entry].terminator, M.Return)
        self.assertIn("hello", format_module(mod))

    def test_checked_arithmetic_and_unchecked_compare(self):
        fn = fn_of(lower("fn add(a: i64, b: i64) -> i64 !{} { return a + b; }"), "add")
        self.assertEqual(fn.params, ["%0", "%1"])
        self.assertEqual(fn.param_names, ["a", "b"])
        (op,) = of_type(fn, M.BinOp)
        self.assertEqual((op.op, op.lhs, op.rhs, op.checked), ("+", "%0", "%1", True))
        self.assertEqual(fn.blocks[0].terminator.value, op.result)

        fn2 = fn_of(lower("fn lt(a: i64, b: i64) -> Bool !{} { return a < b; }"), "lt")
        (op2,) = of_type(fn2, M.BinOp)
        self.assertFalse(op2.checked)

    def test_let_mut_versions_straightline(self):
        fn = fn_of(lower(
            "fn f() -> i64 !{} { let mut x: i64 = 1; x = x + 1; x }"), "f")
        # x's second version is a different SSA name; tail returns it.
        binops = of_type(fn, M.BinOp)
        self.assertEqual(len(binops), 1)
        self.assertEqual(fn.blocks[0].terminator.value, binops[0].result)
        results = [i.result for i in all_instrs(fn) if i.result]
        self.assertEqual(len(results), len(set(results)))

    def test_if_else_value_phi(self):
        fn = fn_of(lower(
            "fn f(c: Bool) -> i64 !{} { if c { 1 } else { 2 } }"), "f")
        (phi,) = of_type(fn, M.Phi)
        preds = predecessor_edges(fn)
        merge = fn.block_map[fn.entry + 3] if len(fn.blocks) > 3 else None
        phi_blocks = [b.id for b in fn.blocks
                      if any(isinstance(i, M.Phi) for i in b.instrs)]
        self.assertEqual(len(phi_blocks), 1)
        self.assertEqual([p for p, _ in phi.inputs], preds[phi_blocks[0]])
        self.assertEqual(len(phi.inputs), 2)
        self.assertIsNotNone(merge)
        self.assertEqual(fn.block_map[phi_blocks[0]].terminator.value, phi.result)

    def test_if_stmt_assign_merges_phi(self):
        fn = fn_of(lower(
            "fn f(c: Bool) -> i64 !{} { let mut x: i64 = 0; if c { x = 1; } x }"), "f")
        phis = of_type(fn, M.Phi)
        self.assertTrue(any(len(p.inputs) == 2 for p in phis))

    def test_if_branch_return_no_phi_needed(self):
        fn = fn_of(lower(
            "fn f(c: Bool) -> i64 !{} { if c { return 1; } 2 }"), "f")
        returns = [b.terminator for b in fn.blocks
                   if isinstance(b.terminator, M.Return)]
        self.assertEqual(len(returns), 2)
        self.assertEqual(of_type(fn, M.Phi), [])

    def test_while_loop_carried_phi(self):
        fn = fn_of(lower(
            "fn f() -> i64 !{} { let mut i: i64 = 0; "
            "while i < 3 { i = i + 1; } i }"), "f")
        (phi,) = of_type(fn, M.Phi)
        header = next(b for b in fn.blocks if phi in b.instrs)
        self.assertEqual([p for p, _ in phi.inputs],
                         predecessor_edges(fn)[header.id])
        self.assertEqual(len(phi.inputs), 2)  # entry edge + latch edge
        # Loop exit (last BFS block) returns the phi (i) at i >= 3.
        self.assertEqual(fn.blocks[-1].terminator.value, phi.result)

    def test_while_break_and_continue(self):
        fn = fn_of(lower(
            "fn f() -> i64 !{} { let mut i: i64 = 0; while i < 10 { "
            "i = i + 1; if i == 2 { continue; } if i == 5 { break; } } i }"), "f")
        phis = of_type(fn, M.Phi)  # header phi + exit (break-merge) phi
        self.assertEqual(len(phis), 2)
        phi = next(p for p in phis if len(p.inputs) == 3)
        header = next(b for b in fn.blocks if phi in b.instrs)
        # entry + continue edge + latch edge
        self.assertEqual(len(phi.inputs), 3)
        self.assertEqual([p for p, _ in phi.inputs],
                         predecessor_edges(fn)[header.id])

    def test_try_operator_lowers_to_fail_edge(self):
        fn = fn_of(lower(
            "fn f() -> Result<i64, i64> !{} { let v = Ok(1)?; v }"), "f")
        self.assertEqual(len(of_type(fn, M.IsErr)), 1)
        self.assertEqual(len(of_type(fn, M.UnwrapOk)), 1)
        self.assertEqual(len(of_type(fn, M.UnwrapErr)), 1)
        fails = [b.terminator for b in fn.blocks if isinstance(b.terminator, M.Fail)]
        self.assertEqual(len(fails), 1)
        self.assertEqual(fails[0].value, of_type(fn, M.UnwrapErr)[0].result)

    def test_fail_statement(self):
        fn = fn_of(lower("fn f() -> Result<i64, i64> !{} { fail 3; }"), "f")
        (term,) = [b.terminator for b in fn.blocks]
        self.assertIsInstance(term, M.Fail)

    def test_user_call_and_recursion(self):
        mod = lower(
            "fn f(n: i64) -> i64 !{} { if n < 2 { return n; } "
            "return f(n - 1); }")
        fn = fn_of(mod, "f")
        (call,) = of_type(fn, M.Call)
        self.assertEqual(call.callee, "f")
        self.assertEqual(len(call.args), 1)

    def test_short_circuit_andor(self):
        for op in ("&&", "||"):
            fn = fn_of(lower(
                f"fn f(a: Bool, b: Bool) -> Bool !{{}} {{ return a {op} b; }}"), "f")
            self.assertEqual(len(of_type(fn, M.Phi)), 1, op)
            condbrs = [b for b in fn.blocks
                       if isinstance(b.terminator, M.CondBr)]
            self.assertEqual(len(condbrs), 1, op)

    def test_unary_ops(self):
        fn = fn_of(lower("fn f(x: i64) -> i64 !{} { return -x; }"), "f")
        self.assertEqual([(u.op, u.operand) for u in of_type(fn, M.Unary)],
                         [("-", "%0")])
        fn = fn_of(lower("fn f(x: Bool) -> Bool !{} { return !x; }"), "f")
        self.assertEqual([(u.op, u.operand) for u in of_type(fn, M.Unary)],
                         [("!", "%0")])

    def test_multiple_prints_in_order(self):
        fn = fn_of(lower(
            'fn main() !{IoWrite} { print("a"); print(42); print(true); }'), "main")
        effects = of_type(fn, M.Effect)
        self.assertEqual(len(effects), 3)
        consts = {i.result: i.value for i in of_type(fn, M.Const)}
        self.assertEqual([consts[e.args[0]] for e in effects], ["a", 42, True])

    def test_block_ids_bfs_renumbered(self):
        fn = fn_of(lower(
            "fn f(c: Bool) -> i64 !{} { if c { 1 } else { 2 } }"), "f")
        self.assertEqual([b.id for b in fn.blocks], list(range(len(fn.blocks))))
        self.assertEqual(fn.entry, 0)
        # BFS: entry's successors are the next two ids.
        entry_term = fn.block_map[0].terminator
        self.assertEqual((entry_term.then_bb, entry_term.else_bb), (1, 2))

    def test_deterministic_lowering(self):
        src = "fn f(c: Bool) -> i64 !{} { let mut x: i64 = 0; if c { x = 1; } x }"
        self.assertEqual(lower_source(src), lower_source(src))
        self.assertEqual(format_module(lower_source(src)),
                         format_module(lower_source(src)))

    def test_effects_undeclared_lower_but_fail_verify(self):
        mod = lower_source('fn main() { print("hi"); }')  # no !{...}
        self.assertIsNone(fn_of(mod, "main").effects)
        with self.assertRaises(MirError) as cm:
            verify_module(mod)
        self.assertIn("NOVA-O006", str(cm.exception))
        self.assertIn("IoWrite", str(cm.exception))

    def test_subset_rejections(self):
        cases = [
            ("fn f() -> i64 !{} { let r = &x; r }", "Borrow"),
            ("fn f(h: i64) -> i64 !{} { h.join() }", "join"),
            ("fn f() -> i64 !{} { return (1, 2); }", "TupleExpr"),
            ("fn f() -> i64 !{} { return y; }", "unbound"),
            ("fn f() -> i64 !{} { y = 1; 0 }", "unbound"),
        ]
        for src, word in cases:
            with self.assertRaises(LowerError) as cm:
                lower_source(src)
            self.assertIn(word, str(cm.exception), src)

    def test_parse_errors_propagate(self):
        from mir import lower as _lower  # noqa: PLC0415
        with self.assertRaises(_lower.ParseError):
            lower_source('fn main() { print("hi") print("bye"); }')


def _valid_fn() -> M.Function:
    """Hand-built valid fn: if/else merge with a phi."""
    return M.Function(
        name="f", param_names=["c"], params=["%0"], ret="i64",
        effects=frozenset(),
        blocks=[
            M.Block(id=0, instrs=[M.Const(result="%1", value=1)],
                    terminator=M.CondBr(cond="%0", then_bb=1, else_bb=2)),
            M.Block(id=1, instrs=[M.Const(result="%2", value=10)],
                    terminator=M.Br(target=3)),
            M.Block(id=2, instrs=[M.Const(result="%3", value=20)],
                    terminator=M.Br(target=3)),
            M.Block(id=3, instrs=[M.Phi(result="%4", inputs=[(1, "%2"), (2, "%3")])],
                    terminator=M.Return(value="%4")),
        ],
        entry=0,
    )


class TestVerifier(unittest.TestCase):
    def assert_mir_error(self, fn_or_mod, *words):
        fn_check = (lambda: verify_module(fn_or_mod)
                    if isinstance(fn_or_mod, M.Module)
                    else verify_function(fn_or_mod))
        with self.assertRaises(MirError) as cm:
            fn_check()
        self.assertIn("NOVA-O006", str(cm.exception))
        self.assertIn("f", str(cm.exception))
        for w in words:
            self.assertIn(w, str(cm.exception))
        return cm.exception

    def test_valid_handbuilt_passes(self):
        self.assertTrue(verify_function(_valid_fn()))

    def test_undefined_use(self):
        fn = copy.deepcopy(_valid_fn())
        fn.blocks[3].terminator = M.Return(value="%99")
        self.assert_mir_error(fn, "%99")

    def test_use_before_def_same_block(self):
        fn = M.Function(
            name="f", param_names=[], params=[], ret="i64", effects=frozenset(),
            blocks=[M.Block(id=0, instrs=[
                M.BinOp(result="%0", op="+", lhs="%1", rhs="%1"),
                M.Const(result="%1", value=1)],
                terminator=M.Return(value="%0"))],
            entry=0)
        self.assert_mir_error(fn, "%1")

    def test_duplicate_definition(self):
        fn = copy.deepcopy(_valid_fn())
        fn.blocks[1].instrs.append(M.Const(result="%2", value=99))
        self.assert_mir_error(fn, "more than once")

    def test_phi_arity_mismatch(self):
        fn = copy.deepcopy(_valid_fn())
        fn.blocks[3].instrs[0].inputs = [(1, "%2")]  # missing bb2 edge
        self.assert_mir_error(fn, "predecessor")

    def test_phi_wrong_predecessor(self):
        fn = copy.deepcopy(_valid_fn())
        fn.blocks[3].instrs[0].inputs = [(1, "%2"), (0, "%3")]
        self.assert_mir_error(fn, "predecessor")

    def test_phi_not_at_head(self):
        fn = copy.deepcopy(_valid_fn())
        phi = fn.blocks[3].instrs.pop(0)
        fn.blocks[3].instrs = [M.Const(result="%5", value=0), phi]
        self.assert_mir_error(fn, "head")

    def test_dominance_violation(self):
        # Merge block uses %2 (defined only in the then-branch) directly.
        fn = copy.deepcopy(_valid_fn())
        fn.blocks[3].instrs = []
        fn.blocks[3].terminator = M.Return(value="%2")
        self.assert_mir_error(fn, "dominate")

    def test_effect_atom_not_declared(self):
        mod = lower_source('fn main() !{IoWrite} { print("hi"); }')
        fn = fn_of(mod, "main")
        of_type(fn, M.Effect)[0].atom = "FsRead"
        self.assert_mir_error(mod, "FsRead")

    def test_unknown_callee_and_arity(self):
        mod = lower_source(
            "fn g(a: i64) -> i64 !{} { return a; } "
            "fn f() -> i64 !{} { return g(1); }")
        of_type(fn_of(mod, "f"), M.Call)[0].callee = "nope"
        fn_of(mod, "f").name = "f"
        with self.assertRaises(MirError) as cm:
            verify_module(mod)
        self.assertIn("nope", str(cm.exception))

        mod = lower_source(
            "fn g(a: i64) -> i64 !{} { return a; } "
            "fn f() -> i64 !{} { return g(1, 2); }")
        with self.assertRaises(MirError) as cm:
            verify_module(mod)
        self.assertIn("argument", str(cm.exception))

    def test_missing_terminator_and_bad_successor(self):
        fn = copy.deepcopy(_valid_fn())
        fn.blocks[1].terminator = None
        self.assert_mir_error(fn, "terminator")
        fn = copy.deepcopy(_valid_fn())
        fn.blocks[1].terminator = M.Br(target=99)
        self.assert_mir_error(fn, "99")

    def test_bad_binop_and_duplicate_blocks(self):
        fn = copy.deepcopy(_valid_fn())
        fn.blocks[0].instrs.append(
            M.BinOp(result="%9", op="^^", lhs="%1", rhs="%1"))
        fn.blocks[0].terminator = M.Return(value="%9")  # keep shape simple
        fn.blocks = fn.blocks[:1]
        self.assert_mir_error(fn, "^^")

        fn = copy.deepcopy(_valid_fn())
        fn.blocks.append(copy.deepcopy(fn.blocks[1]))
        self.assert_mir_error(fn, "duplicate")

    def test_lowered_programs_all_verify(self):
        samples = [
            'fn main() !{IoWrite} { print("hello"); }',
            "fn f(n: i64) -> i64 !{} { if n < 2 { return n; } return f(n - 1); }",
            "fn f() -> Result<i64, i64> !{} { let v = Ok(1)?; v }",
            "fn f() -> i64 !{} { let mut i: i64 = 0; while i < 3 { i = i + 1; } i }",
        ]
        for src in samples:
            self.assertTrue(verify_module(lower_source(src)), src)


if __name__ == "__main__":
    unittest.main()

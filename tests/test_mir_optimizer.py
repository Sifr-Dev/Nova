"""Tests for mir.optimizer: cost model, escape, SRA, vector predicates.

Boundary rule under pin (spec §3.3 rule 2): a callsite inlines iff
``callee_cost <= per_callsite_max * loop_factor`` -- cost exactly at
the threshold inlines, threshold+1 does not.  Thresholds here are
25 (-O1) / 75 (-O2); 0 at -O0.

Run: python3 -m pytest tests/test_mir_optimizer.py -q
"""
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from mir import ir as M  # noqa: E402
from mir import lower_source, verify_module  # noqa: E402
from mir.optimizer import (  # noqa: E402
    INLINE_THRESHOLDS, EscapeClass, SraCandidate, VectorCandidate,
    check_s1, check_s2, check_s3, check_s4, check_s5,
    check_v1, check_v2, check_v3, check_v4, check_v5,
    check_v6, check_v7, check_v8, check_v9,
    cost_breakdown, escape_analysis, escape_class, first_failed_vector_predicate,
    function_cost, inline_decision, instruction_cost, is_vectorizable,
    is_vector_legal, should_inline, sra_eligible, sra_eligible_for_value,
    sra_rejection_reason, summarize_module, terminator_cost,
    vector_factor, vectorization_verdict,
)


def cost_fn(name: str, target_cost: int) -> M.Function:
    """Verifiable MIR fn whose function_cost is exactly target_cost (>=1).

    Shape: const (0) + (target-1) binops (1 each) + return (1).
    """
    n_binops = target_cost - 1
    assert n_binops >= 0
    instrs = [M.Const(result="%0", value=1)]
    for i in range(1, n_binops + 1):
        instrs.append(M.BinOp(result=f"%{i}", op="+",
                              lhs=f"%{i - 1}", rhs="%0"))
    last = f"%{n_binops}" if n_binops else "%0"
    block = M.Block(id=0, instrs=instrs, terminator=M.Return(value=last))
    return M.Function(name=name, param_names=[], params=[],
                      effects=frozenset(), blocks=[block], entry=0)


def simple_fn(name, instrs, terminator, params=("%0",)):
    block = M.Block(id=0, instrs=list(instrs), terminator=terminator)
    return M.Function(name=name, param_names=list(params),
                      params=list(params), effects=frozenset(),
                      blocks=[block], entry=0)


class TestWeights(unittest.TestCase):
    def test_instruction_weights(self):
        self.assertEqual(instruction_cost(M.Const(result="%1", value=1)), 0)
        self.assertEqual(instruction_cost(M.Copy(result="%1", src="%0")), 0)
        self.assertEqual(instruction_cost(M.Phi(result="%1", inputs=[])), 0)
        self.assertEqual(instruction_cost(
            M.BinOp(result="%1", op="+", lhs="%0", rhs="%0", checked=True)), 1)
        self.assertEqual(instruction_cost(
            M.Unary(result="%1", op="-", operand="%0")), 1)
        self.assertEqual(instruction_cost(
            M.Call(result="%1", callee="f", args=["%0"])), 10)
        self.assertEqual(instruction_cost(
            M.Effect(result="%1", name="print", atom="IoWrite",
                     args=["%0"])), 15)

    def test_terminator_weights(self):
        for term in (M.Br(target=0), M.CondBr(cond="%0", then_bb=0, else_bb=0),
                     M.Return(value="%0"), M.Fail(value="%0"),
                     M.Trap(kind="unreachable")):
            self.assertEqual(terminator_cost(term), 1, term)
        self.assertEqual(terminator_cost(None), 0)

    def test_backedge_cost(self):
        # bb0 -> bb1 (header) -> bb2 -> bb1 (backedge) / bb3 exit.
        blocks = [
            M.Block(id=0, instrs=[], terminator=M.Br(target=1)),
            M.Block(id=1, instrs=[M.Const(result="%0", value=True)],
                    terminator=M.CondBr(cond="%0", then_bb=2, else_bb=3)),
            M.Block(id=2, instrs=[], terminator=M.Br(target=1)),
            M.Block(id=3, instrs=[], terminator=M.Return(value="%0")),
        ]
        fn = M.Function(name="loop", param_names=[], params=[],
                        effects=frozenset(), blocks=blocks, entry=0)
        # br1 + const0 + condbr1 + br1 + return1 = 4, +2 for one header.
        self.assertEqual(function_cost(fn), 6)
        self.assertEqual(cost_breakdown(fn)["backedge"], 2)


class TestInlineBoundary(unittest.TestCase):
    def test_threshold_values(self):
        self.assertEqual(INLINE_THRESHOLDS, {0: 0, 1: 25, 2: 75})

    def test_pure_cost_boundary_each_level(self):
        for level, threshold in ((1, 25), (2, 75)):
            with self.subTest(level=level):
                at = should_inline(threshold, level)
                self.assertTrue(at.should_inline, at)
                self.assertEqual(at.reason, "within-threshold")
                over = should_inline(threshold + 1, level)
                self.assertFalse(over.should_inline, over)
                self.assertEqual(over.reason, "cost")
        # -O0: threshold 0 and depth cap 0 -- nothing inlines, even a
        # hypothetical cost-0 callee (rule 5), and cost 1 fails rule 2.
        self.assertFalse(should_inline(0, 0).should_inline)
        self.assertEqual(should_inline(1, 0).reason, "cost")

    def test_mir_function_cost_boundary(self):
        for level, threshold in ((1, 25), (2, 75)):
            for cost, expected in ((threshold, True), (threshold + 1, False)):
                with self.subTest(level=level, cost=cost):
                    fn = cost_fn("callee", cost)
                    self.assertEqual(function_cost(fn), cost)
                    verify_module(M.Module(name="t", functions=[fn]))
                    d = inline_decision(fn, level)
                    self.assertEqual(d.should_inline, expected, d)
                    self.assertEqual(d.effective_threshold, threshold)

    def test_loop_factor_boundary(self):
        # loop_depth >= 1 doubles the effective threshold (spec §3.2).
        at = should_inline(50, 1, loop_depth=1)
        self.assertTrue(at.should_inline)
        self.assertEqual(at.effective_threshold, 50)
        self.assertFalse(should_inline(51, 1, loop_depth=1).should_inline)
        self.assertFalse(should_inline(50, 1).should_inline)  # no loop

    def test_cumulative_budgets_and_hints(self):
        # Caller budget at -O1 is 400 (spec §2.5): 400 + 25 exceeds it.
        d = should_inline(25, 1, caller_growth=400)
        self.assertFalse(d.should_inline)
        self.assertEqual(d.reason, "budget-caller")
        d = should_inline(25, 1, unit_growth=4_000)
        self.assertEqual(d.reason, "budget-unit")
        # Always waives soft budgets, never a hard barrier; Never refuses.
        self.assertTrue(should_inline(999, 1, hint="always").should_inline)
        self.assertFalse(
            should_inline(1, 1, hint="always", hard_barrier=True).should_inline)
        self.assertEqual(
            should_inline(1, 1, hint="never").reason, "never")
        with self.assertRaises(ValueError):
            should_inline(1, 3)


class TestEscape(unittest.TestCase):
    def test_local_and_returned_from_lowering(self):
        mod = lower_source("fn f(x: i64) -> i64 { x + 1 }")
        fn = mod.functions[0]
        classes = escape_analysis(fn, mod)
        self.assertEqual(classes["%0"], EscapeClass.LOCAL)      # param: binop use
        self.assertEqual(classes["%2"], EscapeClass.RETURNED)   # binop result

    def test_copy_and_phi_transitivity(self):
        fn = simple_fn("copyfn",
                       [M.Copy(result="%1", src="%0")],
                       M.Return(value="%1"))
        classes = escape_analysis(fn)
        self.assertEqual(classes["%0"], EscapeClass.RETURNED)
        self.assertEqual(classes["%1"], EscapeClass.RETURNED)

        entry = M.Block(id=0, instrs=[], terminator=M.Br(target=1))
        merge = M.Block(id=1,
                        instrs=[M.Phi(result="%1", inputs=[(0, "%0")])],
                        terminator=M.Return(value="%1"))
        phi_fn = M.Function(name="phifn", param_names=["x"], params=["%0"],
                            effects=frozenset(), blocks=[entry, merge],
                            entry=0)
        classes = escape_analysis(phi_fn)
        self.assertEqual(classes["%0"], EscapeClass.RETURNED)
        self.assertEqual(classes["%1"], EscapeClass.RETURNED)

    def test_global_via_effect_and_unknown_call(self):
        mod = lower_source(
            'fn f(x: i64) !{IoWrite} { print(x); }')
        self.assertEqual(escape_class(mod.functions[0], "%0", mod),
                         EscapeClass.GLOBAL)

        fn = simple_fn("callfn",
                       [M.Call(result="%1", callee="mystery", args=["%0"])],
                       M.Return(value="%1"))
        classes = escape_analysis(fn)  # no module: callee unproven
        self.assertEqual(classes["%0"], EscapeClass.GLOBAL)
        self.assertEqual(classes["%1"], EscapeClass.RETURNED)

    def test_borrowed_vs_returned_through_known_callee(self):
        mod = lower_source(
            "fn id(a: i64) -> i64 { a } "
            "fn use(a: i64) -> i64 { a + 1 } "
            "fn g(x: i64) -> i64 { use(x) } "
            "fn h(x: i64) -> i64 { id(x) }")
        by_name = mod.function_map()
        # use() only consumes its param locally -> g's arg stays Local.
        self.assertEqual(escape_class(by_name["g"], "%0", mod),
                         EscapeClass.LOCAL)
        # id() returns its param -> h's arg aliases the returned call.
        self.assertEqual(escape_class(by_name["h"], "%0", mod),
                         EscapeClass.RETURNED)

    def test_unknown_and_dead(self):
        fn = simple_fn("dead",
                       [M.Const(result="%1", value=7),
                        M.Const(result="%2", value=8)],
                       M.Return(value="%2"))
        self.assertEqual(escape_class(fn, "%99"), EscapeClass.UNKNOWN)
        self.assertEqual(escape_class(fn, "%1"), EscapeClass.LOCAL)  # dead


class TestSra(unittest.TestCase):
    def test_default_candidate_eligible(self):
        self.assertTrue(sra_eligible(SraCandidate(slot_sizes=(8, 8))))

    def test_each_rejection_reason(self):
        cases = [
            (dict(escape=EscapeClass.RETURNED), "escaping"),
            (dict(escape=EscapeClass.GLOBAL), "escaping"),
            (dict(escape=EscapeClass.UNKNOWN), "escaping"),
            (dict(fields_non_escaping=False), "escaping"),
            (dict(has_runtime_index=True), "runtime-index"),
            (dict(address_taken=True), "address-taken"),
            (dict(passed_to_callee=True), "address-taken"),
            (dict(identity_compared=True), "address-taken"),
            (dict(slot_sizes=(4,) * 17), "slot-budget"),       # 17 slots
            (dict(slot_sizes=(17,)), "slot-budget"),           # slot > 16B
            (dict(slot_sizes=(16, 16, 16, 16, 1)), "slot-budget"),  # 65B
            (dict(definite_assignment=False), "uninitialised-field"),
        ]
        for kw, reason in cases:
            with self.subTest(reason=reason, kw=kw):
                cand = SraCandidate(**kw)
                self.assertFalse(sra_eligible(cand))
                self.assertEqual(sra_rejection_reason(cand), reason)

    def test_slot_budget_boundary_passes(self):
        # Exactly 16 slots / 16B each would be 256B total, so the
        # binding boundary is 4x16B = 64B: eligible; 65B is not (above).
        self.assertTrue(sra_eligible(SraCandidate(slot_sizes=(16, 16, 16, 16))))
        self.assertTrue(sra_eligible(SraCandidate(slot_sizes=(4,) * 16)))

    def test_escape_driven_for_value(self):
        mod = lower_source("fn f(x: i64) -> i64 { x + 1 }")
        fn = mod.functions[0]
        # %0 (param) is Local; %2 (result) is Returned -> no SRA.
        self.assertTrue(sra_eligible_for_value(fn, "%0", mod,
                                               slot_sizes=(8,)))
        self.assertFalse(sra_eligible_for_value(fn, "%2", mod,
                                                slot_sizes=(8,)))


class TestVectorPredicates(unittest.TestCase):
    def test_vf_table(self):
        for ty, vf in (("u8", 16), ("i8", 16), ("bool", 16), ("u16", 8),
                       ("i16", 8), ("u32", 4), ("i32", 4), ("f32", 4),
                       ("u64", 2), ("i64", 2), ("f64", 2)):
            self.assertEqual(vector_factor(ty), vf, ty)
        for ty in ("i128", "u128", "f16", "&i32", "str"):
            self.assertIsNone(vector_factor(ty), ty)

    def test_canonical_candidate_passes_all(self):
        c = VectorCandidate()
        for pred in (check_v1, check_v2, check_v3, check_v4, check_v5,
                     check_v6, check_v7, check_v8, check_v9,
                     check_s1, check_s2, check_s3, check_s4, check_s5):
            self.assertTrue(pred(c), pred.__name__)
        self.assertTrue(is_vector_legal(c))
        self.assertTrue(is_vectorizable(c))
        verdict = vectorization_verdict(c)
        self.assertTrue(verdict.vectorizable)
        self.assertEqual(verdict.vf, 4)
        self.assertIsNone(verdict.first_failed)

    def test_each_predicate_fails_in_isolation(self):
        cases = [
            (dict(element_type="i128"), "V1"),
            (dict(packed_semantics_identical=False), "V1"),
            (dict(has_i128_or_f16_arith=True), "V1"),
            (dict(alias_proven_disjoint=False), "V2"),
            (dict(has_trapping_ops=True, checks_before_stores=False), "V3"),
            (dict(has_trapping_ops=True, bounds_proven=False), "V3"),
            (dict(has_call=True), "V4"),
            (dict(has_effect=True), "V4"),
            (dict(has_alloc=True), "V4"),
            (dict(has_checkpoint=True), "V4"),
            (dict(has_spawn_select_scope=True), "V4"),
            (dict(has_result_edge=True), "V4"),
            (dict(canonical_counted_loop=False), "V5"),
            (dict(const_stride=False), "V5"),
            (dict(kind="slp", isomorphic=False), "V5"),
            (dict(kind="slp", identical_operand_order=False), "V5"),
            (dict(has_loop_carried_reduction=True), "V6"),
            (dict(elementwise_only=False), "V6"),
            (dict(index_overflow_proven=False), "V7"),
            (dict(unit_stride=False), "V8"),
            (dict(has_gather_scatter=True), "V8"),
            (dict(store_load_alias_same_chunk=True), "V9"),
            (dict(dependence_distance=1), "V9"),   # i32 VF=4: 1 < 4
            (dict(dependence_distance=3), "V9"),
            (dict(trip_count=3), "S1"),            # i32 VF=4: 3 < 4
            (dict(kind="slp", slp_lanes=1), "S1"),
            (dict(packed_cost=10, scalar_cost=10), "S2"),  # tie -> scalar
            (dict(versioning_required=True, guard_comparisons=9), "S3"),
            (dict(fits_unit_budget=False), "S4"),
            (dict(wcet_verified=True), "S5"),
        ]
        for kw, failed in cases:
            with self.subTest(failed=failed, kw=kw):
                c = VectorCandidate(**kw)
                self.assertEqual(first_failed_vector_predicate(c), failed)
                self.assertFalse(is_vectorizable(c))

    def test_versioning_and_dependence_boundaries_pass(self):
        # V2 runtime-checkable is fine for loops, never for SLP.
        self.assertTrue(check_v2(VectorCandidate(
            alias_proven_disjoint=False, alias_runtime_checkable=True)))
        self.assertFalse(check_v2(VectorCandidate(
            kind="slp", alias_proven_disjoint=False,
            alias_runtime_checkable=True)))
        # V9: distance == VF passes; V7 versionable passes.
        self.assertTrue(check_v9(VectorCandidate(dependence_distance=4)))
        self.assertTrue(check_v7(VectorCandidate(
            index_overflow_proven=False, index_overflow_versionable=True)))
        # S2 strict inequality; S3 guard at the 8-comparison cap with
        # guard cost below (VF-1)*body passes.
        self.assertTrue(check_s2(VectorCandidate(packed_cost=9,
                                                 scalar_cost=10)))
        self.assertTrue(check_s3(VectorCandidate(
            versioning_required=True, guard_comparisons=8, guard_cost=3,
            body_scalar_ops=2)))  # 3 < (4-1)*2
        self.assertFalse(check_s3(VectorCandidate(
            versioning_required=True, guard_comparisons=8, guard_cost=6,
            body_scalar_ops=2)))  # 6 !< 6

    def test_fp_reduction_is_v6(self):
        c = VectorCandidate(element_type="f64",
                            has_loop_carried_reduction=True)
        self.assertEqual(first_failed_vector_predicate(c), "V6")
        self.assertFalse(is_vector_legal(c))

    def test_dict_candidate(self):
        c = {"element_type": "f64", "kind": "slp", "slp_lanes": 2}
        self.assertTrue(is_vectorizable(c))
        self.assertEqual(vectorization_verdict(c).vf, 2)


class TestModuleReport(unittest.TestCase):
    def _module(self, n_binops: int):
        expr = "x" + " + 1" * n_binops
        return lower_source(
            f"fn callee(x: i64) -> i64 {{ {expr} }} "
            "fn caller(x: i64) -> i64 { callee(x) }")

    def test_lowered_cost_boundary_25(self):
        # 24 binops (24) + return (1) = cost 25 == -O1 threshold.
        mod = self._module(24)
        verify_module(mod)
        callee = mod.function_map()["callee"]
        self.assertEqual(function_cost(callee), 25)
        report = summarize_module(mod, level=1)
        json.dumps(report)  # JSON-serializable, no enums leak
        self.assertEqual(report["threshold"], 25)
        self.assertEqual(report["functions"]["callee"]["cost"], 25)
        (decision,) = report["decisions"]
        self.assertEqual(decision["site"], "caller#bb0.i0")
        self.assertTrue(decision["should_inline"])

    def test_lowered_cost_26_not_inlined_at_o1_but_at_o2(self):
        mod = self._module(25)  # cost 26
        self.assertEqual(function_cost(mod.function_map()["callee"]), 26)
        (d1,) = summarize_module(mod, level=1)["decisions"]
        self.assertFalse(d1["should_inline"])
        self.assertEqual(d1["reason"], "cost")
        (d2,) = summarize_module(mod, level=2)["decisions"]
        self.assertTrue(d2["should_inline"])
        # Escape section is present and deterministic-shaped.
        esc = summarize_module(mod, level=1)["escape"]
        self.assertEqual(set(esc), {"callee", "caller"})


if __name__ == "__main__":
    unittest.main()

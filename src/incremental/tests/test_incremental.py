"""Incremental CAS cache tests.

Run from <Nova>/:
    PYTHONPATH=src python3 -m unittest discover -s src/incremental/tests -v
    python3 -m unittest discover -s tests   (via the tests/ shim)

No wall-clock assertions anywhere: selectivity is asserted on query
execution counts, which are deterministic.
"""
import random
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from incremental import (ContentAddressedStore, IncrementalChecker,
                         QueryCycleError, QueryEngine, QueryKey,
                         canonical_bytes, clean_check, fingerprint,
                         make_corpus, random_corpus_edit)
from incremental.engine import PoisonedResult


def computed_keys(engine):
    return set(engine.stats.computed_keys)


class TestCanonicalAndCas(unittest.TestCase):
    def test_fingerprint_invariant_to_dict_order_and_shape(self):
        a = {"b": 1, "a": [1, (2, 3)], "s": {3, 1, 2}}
        b = {"s": {2, 3, 1}, "a": [1, (2, 3)], "b": 1}
        self.assertEqual(fingerprint(a), fingerprint(b))
        self.assertEqual(len(fingerprint(a)), 64)
        # tuple/list/set tags keep shapes distinct in the encoding
        self.assertNotEqual(fingerprint((1, 2)), fingerprint([1, 2]))
        self.assertNotEqual(fingerprint({1, 2}), fingerprint([1, 2]))
        self.assertNotEqual(fingerprint({"a": 1}), fingerprint({"a": 2}))

    def test_canonical_rejects_floats_and_non_str_keys(self):
        with self.assertRaises(TypeError):
            canonical_bytes(1.5)
        with self.assertRaises(TypeError):
            canonical_bytes({1: "x"})

    def test_cas_roundtrip_sharing_and_poison(self):
        store = ContentAddressedStore()
        d1 = store.put({"x": [1, (2, 3)]})
        d2 = store.put({"x": [1, (2, 3)]})
        self.assertEqual(d1, d2)               # content-addressed
        self.assertEqual(store.blob_count, 1)  # identical values share
        self.assertEqual(store.get(d1), {"x": [1, (2, 3)]})
        self.assertIsNone(store.get("0" * 64))
        store.link("in-fp", d1)
        self.assertEqual(store.lookup("in-fp"), d1)
        store.put_poison("bad-fp", "Boom: x")
        self.assertEqual(store.poison_for("bad-fp"), "Boom: x")
        self.assertEqual(store.poison_count, 1)


def _toy_engine():
    """parity(n) -> n % 2 ; wrapped(n) -> parity(n) * 10 (cutoff shape)."""
    engine = QueryEngine()
    calls = {"parity": 0, "wrapped": 0}

    def parity_exec(e, key):
        n = int(key.args[0])
        def compute():
            calls["parity"] += 1
            return {"value": n % 2}
        return e.resolve(key, {"n": n}, compute)

    def wrapped_exec(e, key):
        n = key.args[0]
        dep = e.get(QueryKey("parity", (n,)))
        def compute():
            calls["wrapped"] += 1
            return {"value": dep.value["value"] * 10}
        return e.resolve(key, {"parity_fp": dep.fingerprint}, compute)

    engine.register("parity", parity_exec)
    engine.register("wrapped", wrapped_exec)
    return engine, calls


class TestEngine(unittest.TestCase):
    def test_memoized_second_demand(self):
        engine, calls = _toy_engine()
        engine.new_round()
        r1 = engine.get(QueryKey("wrapped", ("4",)))
        engine.new_round()
        r2 = engine.get(QueryKey("wrapped", ("4",)))
        self.assertEqual(r1.value, {"value": 0})
        self.assertEqual(r2.value, {"value": 0})
        self.assertEqual(calls, {"parity": 1, "wrapped": 1})
        self.assertTrue(r2.from_cache)

    def test_cutoff_counter_and_cas_survives_memo_clear(self):
        # a one-file-style graph: leaf reads src, top reads leaf's fp
        src = {"n": 4}
        engine2 = QueryEngine()
        ran = []
        def leaf(e, key):
            return e.resolve(key, {"src": src["n"]},
                             lambda: ran.append("leaf") or {"v": src["n"] % 2})
        def top(e, key):
            dep = e.get(QueryKey("leaf"))
            return e.resolve(key, {"leaf_fp": dep.fingerprint},
                             lambda: ran.append("top") or {"v": dep.value["v"]})
        engine2.register("leaf", leaf)
        engine2.register("top", top)
        engine2.new_round()
        engine2.get(QueryKey("top"))
        self.assertEqual(ran, ["leaf", "top"])
        # body-style edit: leaf recomputes, output fingerprint unchanged
        src["n"] = 6
        engine2.new_round()
        before = engine2.stats.snapshot()
        engine2.get(QueryKey("top"))
        delta = engine2.stats.delta(before)
        self.assertEqual(ran, ["leaf", "top", "leaf"])  # top did not rerun
        self.assertEqual((delta.computed, delta.cutoffs), (1, 1))
        # clearing the memo: still a CAS hit (content addressing), but
        # no longer a cutoff (no previous memo to compare against)
        engine2.clear_memo()
        engine2.new_round()
        before = engine2.stats.snapshot()
        engine2.get(QueryKey("top"))
        delta = engine2.stats.delta(before)
        self.assertEqual(delta.computed, 0)
        self.assertEqual(delta.cutoffs, 0)
        self.assertEqual(ran.count("top"), 1)

    def test_poison_caching_generic(self):
        engine = QueryEngine()
        calls = {"n": 0}
        def boom(e, key):
            def compute():
                calls["n"] += 1
                raise PoisonedResult("Boom: always")
            return e.resolve(key, {"args": list(key.args)}, compute)
        engine.register("boom", boom)
        engine.new_round()
        r1 = engine.get(QueryKey("boom", ("x",)))
        self.assertTrue(r1.poisoned)
        self.assertEqual(r1.error, "Boom: always")
        engine.new_round()
        before = engine.stats.snapshot()
        r2 = engine.get(QueryKey("boom", ("x",)))
        delta = engine.stats.delta(before)
        self.assertTrue(r2.poisoned)
        self.assertEqual(calls["n"], 1)            # not re-executed
        self.assertEqual(delta.poison_hits, 1)
        self.assertEqual(delta.computed, 0)
        # different inputs are a different poison entry: executes again
        engine.new_round()
        engine.get(QueryKey("boom", ("y",)))
        self.assertEqual(calls["n"], 2)

    def test_shared_cas_across_engines(self):
        store = ContentAddressedStore()
        e1, _ = _toy_engine()
        e1.store = store
        e1.new_round()
        e1.get(QueryKey("wrapped", ("4",)))
        e2, calls2 = _toy_engine()
        e2.store = store
        e2.new_round()
        r = e2.get(QueryKey("wrapped", ("4",)))
        self.assertEqual(r.value, {"value": 0})
        self.assertEqual(calls2, {"parity": 0, "wrapped": 0})

    def test_cycle_detection(self):
        engine = QueryEngine()
        def self_exec(e, key):
            dep = e.get(key)
            return e.resolve(key, {}, lambda: dep.value)
        engine.register("selfish", self_exec)
        engine.new_round()
        with self.assertRaises(QueryCycleError):
            engine.get(QueryKey("selfish"))


class TestRoundMemoization(unittest.TestCase):
    def test_repeat_demand_within_round_runs_executor_once(self):
        # Regression for the O(N^2) shape: a shared sub-query demanded
        # by many parents in one round must execute (and resolve) once.
        engine, calls = _toy_engine()
        engine.new_round()
        engine.get(QueryKey("wrapped", ("4",)))
        engine.get(QueryKey("wrapped", ("4",)))
        before = engine.stats.snapshot()
        r = engine.get(QueryKey("wrapped", ("4",)))
        delta = engine.stats.delta(before)
        self.assertTrue(r.from_cache)
        self.assertEqual(delta.computed, 0)
        self.assertEqual(calls, {"parity": 1, "wrapped": 1})
        # a new round re-resolves through the CAS (still no compute)
        engine.new_round()
        engine.get(QueryKey("wrapped", ("4",)))
        self.assertEqual(calls, {"parity": 1, "wrapped": 1})


class TestIncrementalChecker(unittest.TestCase):
    def setUp(self):
        self.sources = make_corpus(seed=0)
        self.inc = IncrementalChecker(self.sources)
        self.first = self.inc.check_all()

    def test_clean_corpus_all_ok_and_equivalent(self):
        clean = clean_check(self.sources)
        self.assertEqual(self.first, clean)
        for path, result in self.first.items():
            self.assertEqual(result.status, "ok", f"{path}: {result}")

    def test_noop_rebuild_computes_nothing(self):
        before = self.inc.engine.stats.snapshot()
        again = self.inc.check_all()
        delta = self.inc.engine.stats.delta(before)
        self.assertEqual(delta.computed, 0)
        self.assertEqual(again, self.first)

    def test_body_only_edit_rechecks_only_edited_file(self):
        edited = dict(self.sources)
        edited["base.nova"] = edited["base.nova"].replace("x + 7", "x + 42")
        self.assertNotEqual(edited["base.nova"], self.sources["base.nova"])
        self.inc.set_sources(edited)
        before = self.inc.engine.stats.snapshot()
        results = self.inc.check_all()
        delta = self.inc.engine.stats.delta(before)
        # exactly: base's interface recomputes (source changed), its
        # fingerprint is unchanged, so only check(base) executes.
        self.assertEqual(dict(delta.computed_by_kind),
                         {"interface": 1, "check": 1})
        self.assertEqual(set(delta.computed_keys),
                         {"interface(base.nova)", "check(base.nova)"})
        self.assertGreaterEqual(delta.cutoffs, 1)
        self.assertEqual(results, clean_check(edited))

    def test_signature_edit_propagates_to_direct_dependents_only(self):
        edited = dict(self.sources)
        edited["base.nova"] = edited["base.nova"].replace(
            "pub fn base(x: i64) -> i64 !{} { x + 7 }",
            "pub fn base(x: i64) -> Bool !{} { true }")
        self.assertIn("-> Bool", edited["base.nova"])
        self.inc.set_sources(edited)
        before = self.inc.engine.stats.snapshot()
        results = self.inc.check_all()
        delta = self.inc.engine.stats.delta(before)
        self.assertEqual(set(delta.computed_keys), {
            "interface(base.nova)", "index",
            "check(base.nova)", "check(mid1.nova)", "check(mid2.nova)"})
        # dependents see the new signature: mid1 adds Bool + 1
        self.assertEqual(results["mid1.nova"].status, "diagnostics")
        self.assertIn("TYPE_MISMATCH", results["mid1.nova"].codes())
        # grand-dependents cut off: mid2's own interface is unchanged
        self.assertEqual(results["leaf.nova"].status, "ok")
        self.assertEqual(results, clean_check(edited))

    def test_poison_parse_error_and_replay(self):
        broken = dict(self.sources)
        broken["leaf.nova"] += "pub fn broken( {\n"
        self.inc.set_sources(broken)
        before = self.inc.engine.stats.snapshot()
        results = self.inc.check_all()
        delta = self.inc.engine.stats.delta(before)
        self.assertEqual(results["leaf.nova"].status, "poisoned")
        self.assertTrue(results["leaf.nova"].error.startswith("ParseError:"))
        # the dependent is poison-propagated, naming the unresolved name
        self.assertEqual(results["top.nova"].status, "poisoned")
        self.assertIn("DependencyPoisoned", results["top.nova"].error)
        self.assertIn("leaf", results["top.nova"].error)
        # unrelated files still check fine
        self.assertEqual(results["lone.nova"].status, "ok")
        self.assertEqual(results["side1.nova"].status, "ok")
        self.assertGreaterEqual(delta.poison_stores, 2)
        self.assertEqual(results, clean_check(broken))
        # repeat with no edit: poison replays, nothing executes
        before = self.inc.engine.stats.snapshot()
        again = self.inc.check_all()
        delta = self.inc.engine.stats.delta(before)
        self.assertEqual(delta.computed, 0)
        self.assertGreaterEqual(delta.poison_hits, 1)
        self.assertEqual(again, results)

    def test_heal_after_poison(self):
        broken = dict(self.sources)
        broken["leaf.nova"] += "pub fn broken( {\n"
        self.inc.set_sources(broken)
        self.inc.check_all()
        self.inc.set_sources(self.sources)
        healed = self.inc.check_all()
        self.assertEqual(healed, clean_check(self.sources))
        self.assertEqual(healed, self.first)

    def test_unresolved_callee_without_poison_is_diagnostic(self):
        edited = dict(self.sources)
        edited["mid1.nova"] = edited["mid1.nova"].replace(
            "base(x)", "nosuch_fn(x)")
        self.inc.set_sources(edited)
        results = self.inc.check_all()
        self.assertEqual(results["mid1.nova"].status, "diagnostics")
        self.assertIn("UNKNOWN_NAME", results["mid1.nova"].codes())
        self.assertEqual(results, clean_check(edited))

    def test_add_and_remove_file(self):
        with_extra = dict(self.sources)
        with_extra["extra.nova"] = \
            "pub fn extra(x: i64) -> i64 !{} { x + 3 }\n"
        self.inc.set_sources(with_extra)
        results = self.inc.check_all()
        self.assertEqual(results["extra.nova"].status, "ok")
        self.assertEqual(results, clean_check(with_extra))
        self.inc.remove_source("extra.nova")
        back = self.inc.check_all()
        self.assertNotIn("extra.nova", back)
        self.assertEqual(back, clean_check(self.sources))

    def test_demand_shape_is_linear_not_quadratic(self):
        # Regression for bench/INCREMENTAL-RESULTS (the 15x slowdown):
        # at N=100 the old design issued 10,300 demands/round because
        # every check re-demanded the index, which re-demanded every
        # interface.  Now the index is built once per revision
        # (demanding only changed files), repeat demands in a round
        # hit the per-round memo, and an unchanged revision demands
        # nothing at all.
        n = 30
        sources = {f"f{i:02d}.nova": f"pub fn f{i}(x: i64) -> i64 !{{}} {{ x + {i} }}\n"
                   for i in range(n)}
        inc = IncrementalChecker(sources)
        self.assertEqual(inc.check_all(), clean_check(sources))

        before = inc.engine.stats.snapshot()
        self.assertEqual(inc.check_all(), clean_check(sources))
        warm = inc.engine.stats.delta(before)
        self.assertEqual(warm.demands, 0)
        self.assertEqual(warm.computed, 0)

        edited = dict(sources)
        edited["f15.nova"] = edited["f15.nova"].replace("x + 15", "x + 99")
        inc.set_sources(edited)
        before = inc.engine.stats.snapshot()
        self.assertEqual(inc.check_all(), clean_check(edited))
        delta = inc.engine.stats.delta(before)
        self.assertEqual(set(delta.computed_keys),
                         {"interface(f15.nova)", "check(f15.nova)"})
        self.assertLessEqual(delta.demands, 4 * n)
        # Exact shape: n top-level checks + n index demands (one per
        # check, served from the per-round memo after the first) + the
        # 1 changed interface demanded by the index build.  Own
        # interfaces are reused from the index cache for the identical
        # source text, not re-demanded per check.
        self.assertEqual(delta.demands, 2 * n + 1)

    def test_random_edit_sequences_match_clean(self):
        for seed in (42, 7, 1234):
            with self.subTest(seed=seed):
                rng = random.Random(seed)
                current = make_corpus(seed=seed % 5)
                original = dict(current)
                checker = IncrementalChecker(current)
                self.assertEqual(checker.check_all(), clean_check(current))
                for step in range(30):
                    current, desc = random_corpus_edit(current, rng, original)
                    checker.set_sources(current)
                    got = checker.check_all()
                    want = clean_check(current)
                    self.assertEqual(got, want, f"step {step}: {desc}")
                    # idempotence: an immediate rebuild executes nothing
                    before = checker.engine.stats.snapshot()
                    self.assertEqual(checker.check_all(), want)
                    self.assertEqual(
                        checker.engine.stats.delta(before).computed, 0,
                        f"step {step} ({desc}): noop rebuild computed")

    def test_demo_equivalence(self):
        from incremental.demo import run_demo
        _report, ok = run_demo()
        self.assertTrue(ok)


if __name__ == "__main__":
    unittest.main()

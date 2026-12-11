"""bench_harness tests: fake samples only, stdlib unittest.

No real timing anywhere: every sample list below is fabricated, and
the one timing-path test injects a fake monotonic clock.

Run:  python3 -m unittest tests.test_bench_harness
  or: python3 -m unittest discover -s tests
"""
import hashlib
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "tools" / "bench_harness.py"

_spec = importlib.util.spec_from_file_location("bench_harness", TOOL)
bench = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = bench  # dataclasses need the registered module
_spec.loader.exec_module(bench)


def fake_payload(**overrides):
    """One passing-shape fake benchmark; override keys per test."""
    bench_item = {
        "id": "fake-run",
        "budget_id": "PERF-RUN",
        "samples_ms": [1.0, 2.0, 3.0, 4.0],
        "ceiling_ms": 10.0,
        "unknown_heap": {"sites": 0, "bytes": 0},
    }
    bench_item.update(overrides)
    payload = {"target": dict(bench.REF1_TARGET),
               "corpus": {"id": "fake-corpus", "sha256": "ab" * 32},
               "benchmarks": [bench_item]}
    return payload


def only_result(payload, **kw):
    return bench.evaluate_samples(payload, **kw)["results"][0]


class TestP95NearestRank(unittest.TestCase):
    def test_known_ranks(self):
        # n=20: ceil(0.95*20)=19 -> 19th smallest
        self.assertEqual(bench.p95_nearest_rank(list(range(1, 21))), 19)
        # n=100: ceil(95)=95 -> 95th
        self.assertEqual(bench.p95_nearest_rank(list(range(1, 101))), 95)
        # n=4: ceil(3.8)=4 -> max
        self.assertEqual(bench.p95_nearest_rank([4, 1, 3, 2]), 4)
        self.assertEqual(bench.p95_nearest_rank([7.5]), 7.5)

    def test_no_interpolation_and_no_mutation(self):
        data = [10.0, 1.0, 1.0, 1.0]
        self.assertEqual(bench.p95_nearest_rank(data), 10.0)  # rank 4 of 4
        self.assertEqual(data, [10.0, 1.0, 1.0, 1.0])

    def test_generic_percentile_nearest_rank(self):
        self.assertEqual(bench.nearest_rank([1, 2, 3, 4], 50), 2)   # ceil(2)
        self.assertEqual(bench.nearest_rank([1, 2, 3, 4], 100), 4)
        self.assertEqual(bench.percentile_nearest_rank([1, 2, 3, 4], 25), 1)

    def test_rejects_empty_and_bad_percentile_and_bad_samples(self):
        with self.assertRaises(ValueError):
            bench.p95_nearest_rank([])
        for bad_p in (0, -5, 100.1):
            with self.assertRaises(ValueError):
                bench.nearest_rank([1.0], bad_p)
        with self.assertRaises(ValueError):
            bench.p95_nearest_rank([1.0, float("inf")])
        with self.assertRaises(TypeError):
            bench.p95_nearest_rank([1.0, True])

    def test_measure_samples_with_fake_clock(self):
        ticks = iter(range(0, 10**12, 1_000_000))  # +1 per call -> 1.0 each
        calls = []
        out = bench.measure_samples(lambda: calls.append(1), iterations=3,
                                    warmup=1, clock_ns=lambda: next(ticks))
        self.assertEqual(out, [1.0, 1.0, 1.0])
        self.assertEqual(len(calls), 4)


class TestPerfBudgetTable(unittest.TestCase):
    def test_exactly_the_four_spec_ids(self):
        self.assertEqual(set(bench.PERF_BUDGET_IDS),
                         {"PERF-INC", "PERF-COLD", "PERF-COMP", "PERF-RUN"})
        for bid in bench.PERF_BUDGET_IDS:
            self.assertTrue(bid.startswith("PERF-"))

    def test_no_invented_ceilings(self):
        # SPEC-0001 names the IDs but publishes no numeric ceilings;
        # the table must say so rather than invent numbers.
        for entry in bench.BUDGETS.values():
            self.assertIsNone(entry.ceiling_ms)
            self.assertEqual(entry.ceiling_source, "unpublished-in-spec")
            self.assertIn("SPEC-0001", entry.spec_ref)

    def test_suffix_lookup_and_normalization(self):
        self.assertEqual(bench.budget_entry("INC").budget_id, "PERF-INC")
        self.assertIsNone(bench.budget_entry("PERF-NOPE"))
        self.assertEqual(bench.normalize_budget_id("RUN"), "PERF-RUN")


class TestUnknownHeapGate(unittest.TestCase):
    def test_zero_passes(self):
        g = bench.unknown_heap_gate(0, 0)
        self.assertTrue(g.ok)
        self.assertEqual(bench.format_unknown_heap(0, 0),
                         "UnknownHeap sites=0 bytes=0")

    def test_nonzero_sites_or_bytes_fail(self):
        self.assertFalse(bench.unknown_heap_gate(1, 0).ok)
        self.assertFalse(bench.unknown_heap_gate(0, 64).ok)
        self.assertFalse(bench.unknown_heap_gate(2, 64).ok)
        self.assertIn("NOVA-A012", bench.unknown_heap_gate(1, 0).reasons[0])

    def test_missing_counter_fails_closed(self):
        # AL-A4: absence of classification is failure, never a pass.
        self.assertFalse(bench.unknown_heap_gate(None, None).ok)
        self.assertFalse(bench.gate_unknown_heap(None).ok)
        self.assertFalse(bench.gate_unknown_heap({}).ok)
        self.assertFalse(bench.gate_unknown_heap({"unknown_heap": None}).ok)

    def test_counter_class_tagged_vs_untagged(self):
        c = bench.UnknownHeapCounter()
        c.record_allocation(128, tagged=True)
        self.assertTrue(c.gate().ok)
        c.record_allocation(64, tagged=False)
        self.assertFalse(c.gate().ok)
        self.assertEqual(c.snapshot(), {"sites": 1, "bytes": 64})
        self.assertEqual(c.totals_line(), "UnknownHeap sites=1 bytes=64")
        c.record_free(64, tagged=False)
        self.assertTrue(c.gate().ok)
        self.assertTrue(bool(c))

    def test_gate_accepts_counter_and_flat_keys(self):
        c = bench.UnknownHeapCounter(sites=0, bytes=0)
        self.assertTrue(bench.gate_unknown_heap(c).ok)
        self.assertTrue(bench.gate_unknown_heap(
            {"unknown_heap_sites": 0, "unknown_heap_bytes": 0}).ok)
        self.assertFalse(bench.gate_unknown_heap(
            {"unknown_heap_sites": 3, "unknown_heap_bytes": 0}).ok)


class TestGateWithFakeSamples(unittest.TestCase):
    def test_demo_fake_samples_all_pass(self):
        report = bench.evaluate_samples(bench.demo_samples())
        self.assertEqual(report["overall"], "PASS")
        self.assertEqual({r.budget_id for r in report["results"]},
                         set(bench.PERF_BUDGET_IDS))
        for r in report["results"]:
            self.assertEqual(r.verdict, "PASS", r.to_dict())
            self.assertEqual(r.ceiling_source, "caller-supplied")

    def test_p95_over_caller_ceiling_fails(self):
        r = only_result(fake_payload(samples_ms=[1.0] * 19 + [50.0],
                                     ceiling_ms=10.0))
        # n=20, rank 19 -> sorted[18] == 1.0 passes p95; worst flagged.
        self.assertEqual(r.p95_ms, 1.0)
        self.assertTrue(r.worst_exceeds_ceiling)
        self.assertEqual(r.verdict, "PASS")  # p95 is the gate statistic

        r2 = only_result(fake_payload(samples_ms=[20.0] * 20, ceiling_ms=10.0))
        self.assertEqual(r2.verdict, "FAIL")
        self.assertTrue(any("exceeds ceiling" in x for x in r2.reasons))

    def test_unknownheap_nonzero_fails_even_when_fast(self):
        r = only_result(fake_payload(
            unknown_heap={"sites": 1, "bytes": 32}))
        self.assertEqual(r.verdict, "FAIL")
        self.assertTrue(any("NOVA-A012" in x for x in r.reasons))

    def test_missing_unknownheap_counter_fails(self):
        payload = fake_payload()
        del payload["benchmarks"][0]["unknown_heap"]
        r = only_result(payload)
        self.assertEqual(r.verdict, "FAIL")
        self.assertIsNone(r.unknown_heap_sites)

    def test_spec_id_without_ceiling_is_unverified_not_pass(self):
        payload = fake_payload()
        del payload["benchmarks"][0]["ceiling_ms"]
        r = only_result(payload)
        self.assertEqual(r.verdict, "UNVERIFIED")
        self.assertIsNone(r.ceiling_ms)
        self.assertEqual(r.ceiling_source, "unpublished-in-spec")
        report = bench.evaluate_samples(payload)
        self.assertEqual(report["overall"], "FAIL")

    def test_unknown_budget_id_fails(self):
        r = only_result(fake_payload(budget_id="PERF-ZIP"))
        self.assertEqual(r.verdict, "FAIL")
        self.assertTrue(any("unknown PERF" in x for x in r.reasons))

    def test_non_ref1_target_fails(self):
        payload = fake_payload()
        payload["target"] = {**bench.REF1_TARGET, "arch": "aarch64"}
        r = only_result(payload)
        self.assertEqual(r.verdict, "FAIL")
        self.assertTrue(any("not REF-1" in x for x in r.reasons))

    def test_parse_errors_are_value_errors(self):
        with self.assertRaises(ValueError):
            bench.parse_samples({"benchmarks": [{"id": "x"}]})  # no samples/budget
        with self.assertRaises(ValueError):
            bench.parse_samples({"benchmarks": [
                {"id": "x", "budget_id": "PERF-RUN", "samples_ms": []}]})
        with self.assertRaises(ValueError):
            bench.parse_samples({"nope": []})


class TestManifestRecording(unittest.TestCase):
    def test_deterministic_digest_and_ref1_record(self):
        report = bench.evaluate_samples(bench.demo_samples())
        m1 = bench.build_manifest(report)
        m2 = bench.build_manifest(bench.evaluate_samples(bench.demo_samples()))
        self.assertEqual(bench.canonical_bytes(m1), bench.canonical_bytes(m2))
        self.assertEqual(m1["format"], "nova-bench-manifest/1")
        self.assertEqual(m1["target"]["id"], "REF-1")
        self.assertEqual(m1["target"]["vector_width_bits"], 128)
        self.assertEqual(m1["corpus"]["id"], "fake-demo-corpus")  # TC-V4 corpus id
        ids = [e["id"] for e in m1["entries"]]
        self.assertEqual(ids, sorted(ids))
        # digest verifies against the canonical core
        core = {k: v for k, v in m1.items() if k != "digest"}
        self.assertEqual(m1["digest"],
                         hashlib.sha256(bench.canonical_bytes(core)).hexdigest())
        self.assertNotIn("timestamp", json.dumps(m1).lower())

    def test_write_roundtrip(self):
        report = bench.evaluate_samples(bench.demo_samples())
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "sub" / "bench-manifest.json"
            manifest = bench.record_manifest(report, out)
            loaded = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(loaded["digest"], manifest["digest"])
            self.assertEqual(loaded["summary"]["overall"], "PASS")


class TestBareMsLint(unittest.TestCase):
    def test_bare_claim_flagged(self):
        findings = bench.lint_bare_ms("It runs in 5 ms, trust me")  # bench-harness:allow-bare-ms
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].code, "BARE-MS")
        self.assertEqual(findings[0].line_no, 1)

    def test_glued_and_word_forms_flagged(self):
        self.assertEqual(len(bench.lint_bare_ms("5ms flat")), 1)  # bench-harness:allow-bare-ms
        self.assertEqual(len(bench.lint_bare_ms("took 12.5 milliseconds")), 1)  # bench-harness:allow-bare-ms

    def test_citing_perf_id_on_same_line_is_compliant(self):
        self.assertEqual(
            bench.lint_bare_ms("p95 within PERF-RUN ceiling: 5 ms on REF-1"), [])

    def test_rule_statement_without_number_is_not_a_claim(self):
        self.assertEqual(bench.lint_bare_ms("Cite budget ID, never bare ms"), [])

    def test_field_names_are_not_claims(self):
        self.assertEqual(bench.lint_bare_ms('{"p95_ms": 3, "ceiling_ms": 9}'), [])

    def test_allow_marker_suppresses(self):
        line = "example: 9 ms  <-- bench-harness:allow-bare-ms"
        self.assertEqual(bench.lint_bare_ms(line), [])

    def test_line_numbers_across_lines(self):
        findings = bench.lint_bare_ms("ok PERF-INC 3 ms\nbad 4 ms\nfine")
        self.assertEqual([f.line_no for f in findings], [2])

    def test_lint_file(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "claim.md"
            p.write_text("fast: 42 ms\n", encoding="utf-8")  # bench-harness:allow-bare-ms
            findings = bench.lint_file(p)
            self.assertEqual(len(findings), 1)
            self.assertIn(str(p), str(findings[0]))


class TestCli(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run([sys.executable, str(TOOL), *args],
                              capture_output=True, text=True)

    def test_budgets_lists_four_ids(self):
        r = self.run_cli("budgets")
        self.assertEqual(r.returncode, 0, r.stderr)
        for bid in ("PERF-INC", "PERF-COLD", "PERF-COMP", "PERF-RUN"):
            self.assertIn(bid, r.stdout)
        doc = json.loads(self.run_cli("budgets", "--json").stdout)
        self.assertEqual(set(doc), set(bench.PERF_BUDGET_IDS))
        self.assertIsNone(doc["PERF-RUN"]["ceiling_ms"])

    def test_bare_invocation_is_demo_report(self):
        r = self.run_cli()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("overall=PASS", r.stdout)

    def test_demo_report_passes_and_records_digest(self):
        r = self.run_cli("report", "--demo")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("overall=PASS", r.stdout)
        self.assertIn("manifest digest=", r.stdout)
        doc = json.loads(self.run_cli("report", "--demo", "--json").stdout)
        self.assertEqual(doc["summary"]["overall"], "PASS")
        self.assertEqual(doc["manifest"]["digest"],
                         bench.build_manifest(
                             bench.evaluate_samples(bench.demo_samples()))["digest"])

    def test_report_from_samples_file_and_manifest_out(self):
        with tempfile.TemporaryDirectory() as d:
            samples = Path(d) / "samples.json"
            samples.write_text(json.dumps(fake_payload(
                unknown_heap={"sites": 2, "bytes": 16})), encoding="utf-8")
            man = Path(d) / "manifest.json"
            r = self.run_cli("report", "--samples", str(samples),
                             "--manifest-out", str(man))
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            self.assertIn("overall=FAIL", r.stdout)
            self.assertIn("UnknownHeap sites=2 bytes=16", r.stdout)
            self.assertTrue(man.is_file())

    def test_bad_samples_exit_2(self):
        with tempfile.TemporaryDirectory() as d:
            bad = Path(d) / "bad.json"
            bad.write_text('{"benchmarks": [{"id": "x"}]}', encoding="utf-8")
            self.assertEqual(
                self.run_cli("report", "--samples", str(bad)).returncode, 2)
            self.assertEqual(
                self.run_cli("report", "--samples", str(Path(d, "missing"))).returncode, 2)

    def test_lint_subcommand_exit_codes(self):
        with tempfile.TemporaryDirectory() as d:
            bad = Path(d) / "bad.md"
            bad.write_text("runs in 8 ms\n", encoding="utf-8")  # bench-harness:allow-bare-ms
            good = Path(d) / "good.md"
            good.write_text("within PERF-COMP on REF-1: 8 ms\n", encoding="utf-8")
            self.assertEqual(self.run_cli("lint", str(bad)).returncode, 1)
            self.assertEqual(self.run_cli("lint", str(good)).returncode, 0)
            doc = json.loads(self.run_cli("lint", "--json", str(bad)).stdout)
            self.assertEqual(doc[0]["code"], "BARE-MS")


if __name__ == "__main__":
    unittest.main()

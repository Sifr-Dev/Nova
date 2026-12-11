"""Executable conformance-index checks for spec/timers.md (text-only slice).

The .nova fixtures are schematic (no Nova compiler exists yet), so these
tests pin what *can* be checked today: fixture <-> spec cross-references,
diagnostic-code coverage, verdict headers, and bracket sanity. Run:
    python3 -m unittest discover -s tests -v
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SPEC = ROOT / "spec" / "timers.md"
LEGAL = ROOT / "conformance" / "legal"
ILLEGAL = ROOT / "conformance" / "illegal"
EXAMPLE = ROOT / "examples" / "timers-periodic.nova"


def strip_strings_comments(src: str) -> str:
    out, i, n = [], 0, len(src)
    while i < n:
        if src.startswith("//", i):
            while i < n and src[i] != "\n":
                i += 1
        elif src[i] == '"':
            i += 1
            while i < n and src[i] != '"':
                i += 2 if src[i] == "\\" else 1
            i += 1
        elif src[i] == "'":
            i += 1
            while i < n and src[i] != "'":
                i += 2 if src[i] == "\\" else 1
            i += 1
        else:
            out.append(src[i])
            i += 1
    return "".join(out)


class TimersConformanceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.spec = SPEC.read_text()
        cls.legal = sorted(LEGAL.glob("TIMER-legal-*.nova"))
        cls.illegal = sorted(ILLEGAL.glob("TIMER-illegal-*.nova"))

    def test_spec_exists_and_covers_topics(self):
        for needle in [
            "Min-inheritance", "generation", "RetryBudget", ".SkipMissed",
            ".Coalesce", ".CatchUp(", ".Fail", "Single owner", "WCET-0",
            "WCET-1", "WCET-2", "watchdog", "ManualClock",
        ]:
            self.assertIn(needle, self.spec, needle)

    def test_diagnostic_table_is_t001_to_t010(self):
        codes = re.findall(r"^\| NOVA-T(\d{3}) \|", self.spec, re.M)
        self.assertEqual([f"{i:03d}" for i in range(1, 11)], codes)

    def test_illegal_fixtures_cover_t001_to_t009_once(self):
        primaries = []
        for f in self.illegal:
            head = f.read_text().splitlines()[0:3]
            text = "\n".join(head)
            m = re.search(r"EXPECT: illegal primary=NOVA-T(\d{3})", text)
            self.assertIsNotNone(m, f.name)
            primaries.append(m.group(1))
            inv = re.search(r"invariant=(\S+)", text)
            self.assertIsNotNone(inv, f.name)
            for tok in inv.group(1).split(","):
                self.assertIn(tok, self.spec, f"{f.name} cites unknown {tok}")
        self.assertEqual([f"{i:03d}" for i in range(1, 10)], sorted(primaries))

    def test_legal_headers_and_t010_runtime_pin(self):
        for f in self.legal:
            text = f.read_text()
            self.assertIn("EXPECT: legal", text.splitlines()[0] + text.splitlines()[1], f.name)
        stale = (LEGAL / "TIMER-legal-08-watchdog-stale-feed.nova").read_text()
        self.assertIn("expect: runtime Err(.StaleGeneration)", stale)
        self.assertIn("NOVA-T010", stale)

    def test_spec_table_matches_files_on_disk(self):
        listed = set(re.findall(r"`((?:legal|illegal)/TIMER-[\w-]+\.nova)`", self.spec))
        on_disk = {f"legal/{f.name}" for f in self.legal} | {
            f"illegal/{f.name}" for f in self.illegal
        }
        self.assertEqual(listed, on_disk)

    def test_fixture_tc_references_exist_in_spec(self):
        defined = set(re.findall(r"\bTC-[A-Z]?\d+(?:\.\d+)?\b", self.spec))
        # definitions are written e.g. "TC-D3", "TC-0.1"; collect all mentions
        for f in self.legal + self.illegal:
            for ref in set(re.findall(r"\bTC-[A-Z]?\d+(?:\.\d+)?\b", f.read_text())):
                self.assertIn(ref, defined, f"{f.name} cites {ref}, absent from spec")

    def test_brackets_balanced_and_no_banned_constructs(self):
        for f in self.legal + self.illegal + [EXAMPLE]:
            code = strip_strings_comments(f.read_text())
            for open_c, close_c in [("{", "}"), ("(", ")"), ("[", "]")]:
                self.assertEqual(
                    code.count(open_c), code.count(close_c),
                    f"{f.name}: unbalanced {open_c}{close_c}",
                )
            for banned in [r"\btry\b", r"\bcatch\b", r"\bthrow\b", r"\braise\b"]:
                self.assertIsNone(re.search(banned, code), f"{f.name}: uses {banned}")

    def test_example_listed_in_spec(self):
        self.assertTrue(EXAMPLE.exists())
        self.assertIn("examples/timers-periodic.nova", self.spec)


if __name__ == "__main__":
    unittest.main()

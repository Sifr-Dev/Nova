"""Tests for tools/extract_examples.py: stdlib unittest, no third-party deps.

Run:  python3 -m unittest discover -s tests   (or: pytest tests/test_docs_extract.py)
"""
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "tools" / "extract_examples.py"

_spec = importlib.util.spec_from_file_location("extract_examples", TOOL)
ex = importlib.util.module_from_spec(_spec)
sys.modules["extract_examples"] = ex  # dataclasses look the module up by name
_spec.loader.exec_module(ex)

ALPHA = """\
// Concept: alpha counts things.
fn alpha() -> i64 !{} {
    let a = 1;
    let b = 2;
    let c = a + b;
    c + 39
}
"""
BETA = """\
// Concept: beta spells words.
fn beta() -> i64 !{} {
    let w = 7;
    w * 6
}
"""
ALPHA_CONCEPT = "alpha counts things."
BETA_CONCEPT = "beta spells words."

BOOK = """\
# Book

[Reference](reference.md) [Top](#book) [Again](#missing--planned)

## Chapter 1 — Alpha

> Concept: alpha counts things.

Example: [`01-alpha.nova`](../examples/first10/01-alpha.nova) ·
expected output: [`.out`](../examples/first10/01-alpha.out)

## Chapter 2 — Beta

> Concept: beta spells words.

Example: [`02-beta.nova`](../examples/first10/02-beta.nova) ·
expected output: [`.out`](../examples/first10/02-beta.out)

## Missing / planned

Nothing here yet.
"""

REFERENCE = """\
# Reference

[Book](book.md)

## First-ten examples

| # | Example | Expected output | Concept (verbatim) |
|---|---|---|---|
| 1 | [`01-alpha.nova`](../examples/first10/01-alpha.nova) | [`.out`](../examples/first10/01-alpha.out) | alpha counts things. |
| 2 | [`02-beta.nova`](../examples/first10/02-beta.nova) | [`.out`](../examples/first10/02-beta.out) | beta spells words. |

## Extraction gate

See [Missing / planned](#missing--planned).

## Missing / planned

Nothing here yet.
"""


def make_root(base: Path) -> Path:
    first10 = base / "examples" / "first10"
    first10.mkdir(parents=True)
    (first10 / "01-alpha.nova").write_text(ALPHA)
    (first10 / "01-alpha.out").write_text("42\n")
    (first10 / "02-beta.nova").write_text(BETA)
    (first10 / "02-beta.out").write_text("42\n")
    docs = base / "docs"
    docs.mkdir()
    (docs / "book.md").write_text(BOOK)
    (docs / "reference.md").write_text(REFERENCE)
    return base


class Fixture(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = make_root(Path(self._tmp.name))
        self.book = self.root / "docs" / "book.md"
        self.ref = self.root / "docs" / "reference.md"

    def tearDown(self):
        self._tmp.cleanup()

    def check(self):
        return ex.check_docs(self.root)

    def mutate_book(self, old, new):
        text = self.book.read_text()
        self.assertIn(old, text)
        self.book.write_text(text.replace(old, new, 1))

    def mutate_ref(self, old, new):
        text = self.ref.read_text()
        self.assertIn(old, text)
        self.ref.write_text(text.replace(old, new, 1))

    def problems_containing(self, report, *subs):
        return [p for p in report.problems
                if all(s in p for s in subs)]


class TestMarkdownHelpers(unittest.TestCase):
    def test_slugify(self):
        self.assertEqual(ex.slugify_heading("Missing / planned"),
                         "missing--planned")
        self.assertEqual(
            ex.slugify_heading("Extraction gate: examples are the single source"),
            "extraction-gate-examples-are-the-single-source")
        self.assertEqual(ex.slugify_heading("Spec index (`spec/`)"),
                         "spec-index-spec")
        self.assertEqual(ex.slugify_heading("Chapter 1 — Alpha"),
                         "chapter-1--alpha")

    def test_heading_slugs_duplicate_suffixes(self):
        text = "# Top\n\n## Repeat\n\n## Repeat\n\n```\n# Not A Heading\n```\n"
        self.assertEqual(ex.heading_slugs(text),
                         ["top", "repeat", "repeat-1"])

    def test_parse_fenced_blocks(self):
        text = ("before\n```nova\nfn f() {}\n```\n"
                "~~~text\nhi\n~~~\n```\nunclosed\n")
        blocks = ex.parse_fenced_blocks(text)
        self.assertEqual([(b.lang, b.start_line, b.end_line) for b in blocks],
                         [("nova", 2, 4), ("text", 5, 7), ("", 8, 9)])
        self.assertEqual(blocks[0].content, "fn f() {}\n")

    def test_extract_links_ignores_fences_and_strips_title(self):
        text = ("[ok](a.md) [titled](b.md \"Title\") [ext](https://example.com)\n"
                "```\n[no](missing.md)\n```\n")
        links = ex.extract_links(text)
        self.assertEqual([l.target for l in links],
                         ["a.md", "b.md", "https://example.com"])

    def test_link_regex_stops_before_prose_paren(self):
        # Regression: "(see [x](y.md))" must not yield target "y.md)".
        text = "(see [Missing](#missing--planned)) and [Dir](../examples/)\n"
        self.assertEqual([l.target for l in ex.extract_links(text)],
                         ["#missing--planned", "../examples/"])

    def test_normalize_lines(self):
        self.assertEqual(ex.normalize_lines("\n  a  \nb\t\n\n\n"), ["  a", "b"])

    def test_concept_of_example(self):
        self.assertEqual(ex.concept_of_example(ALPHA), ALPHA_CONCEPT)
        self.assertIsNone(ex.concept_of_example("fn f() {}\n"))


class TestValidFixture(Fixture):
    def test_clean(self):
        rep = self.check()
        self.assertTrue(rep.ok, rep.problems)
        self.assertEqual(rep.counts["examples"], 2)
        self.assertEqual(rep.counts["concepts_checked"], 4)
        self.assertEqual(rep.counts["docs_checked"], 2)
        self.assertGreater(rep.counts["links_checked"], 0)

    def test_external_link_ignored(self):
        self.book.write_text(self.book.read_text()
                             + "\n[Site](https://example.com/x)\n")
        rep = self.check()
        self.assertTrue(rep.ok, rep.problems)
        self.assertEqual(rep.counts["external_links_skipped"], 1)


class TestFencedCopies(Fixture):
    def append_book(self, text):
        self.book.write_text(self.book.read_text() + "\n" + text)

    def test_exact_nova_copy_flagged(self):
        self.append_book("```nova\n" + ALPHA + "```\n")
        rep = self.check()
        self.assertFalse(rep.ok)
        hits = self.problems_containing(rep, "fenced", "copy", "01-alpha.nova")
        self.assertTrue(hits, rep.problems)

    def test_exact_copy_flagged_in_any_language(self):
        self.append_book("```text\n" + ALPHA + "```\n")
        rep = self.check()
        self.assertTrue(
            self.problems_containing(rep, "fenced", "01-alpha.nova"),
            rep.problems)

    def test_diverging_copy_flagged(self):
        diverged = ALPHA.replace("let c = a + b;", "let c = a - b;")
        self.append_book("```nova\n" + diverged + "```\n")
        rep = self.check()
        hits = self.problems_containing(rep, "diverging", "01-alpha.nova")
        self.assertTrue(hits, rep.problems)

    def test_trailing_whitespace_copy_still_flagged(self):
        padded = "\n".join(ln + "  " for ln in ALPHA.splitlines()) + "\n"
        self.append_book("```nova\n" + padded + "```\n")
        rep = self.check()
        self.assertTrue(
            self.problems_containing(rep, "fenced", "01-alpha.nova"),
            rep.problems)

    def test_whole_file_prefix_flagged(self):
        prefix = "\n".join(ALPHA.splitlines()[:3]) + "\n"
        self.append_book("```nova\n" + prefix + "```\n")
        rep = self.check()
        self.assertTrue(
            self.problems_containing(rep, "prefix", "01-alpha.nova"),
            rep.problems)

    def test_small_snippet_and_unrelated_nova_are_legal(self):
        self.append_book("```nova\n// Concept: alpha counts things.\n"
                         "fn alpha() -> i64 !{} {\n```\n"
                         "```nova\nfn unrelated() -> i64 !{} {\n    0\n}\n```\n")
        rep = self.check()
        self.assertTrue(rep.ok, rep.problems)


class TestConcepts(Fixture):
    def test_book_concept_edited(self):
        self.mutate_book("> Concept: alpha counts things.",
                         "> Concept: alpha counts stuff.")
        rep = self.check()
        hits = self.problems_containing(rep, "concept", "01-alpha.nova")
        self.assertTrue(hits, rep.problems)

    def test_book_concepts_swapped_between_chapters(self):
        # explicit swap of the two blockquote lines
        text = self.book.read_text()
        text = text.replace(f"> Concept: {ALPHA_CONCEPT}", "> Concept: TMP")
        text = text.replace(f"> Concept: {BETA_CONCEPT}",
                            f"> Concept: {ALPHA_CONCEPT}")
        text = text.replace("> Concept: TMP", f"> Concept: {BETA_CONCEPT}")
        self.book.write_text(text)
        rep = self.check()
        self.assertFalse(rep.ok)
        self.assertTrue(self.problems_containing(rep, "01-alpha.nova"), rep.problems)
        self.assertTrue(self.problems_containing(rep, "02-beta.nova"), rep.problems)

    def test_reference_concept_edited(self):
        self.mutate_ref("| alpha counts things. |", "| alpha counts stuff. |")
        rep = self.check()
        hits = self.problems_containing(rep, "concept", "01-alpha.nova")
        self.assertTrue(hits, rep.problems)

    def test_book_concept_missing(self):
        self.mutate_book("> Concept: beta spells words.\n", "")
        rep = self.check()
        hits = self.problems_containing(rep, "concept", "02-beta.nova")
        self.assertTrue(hits, rep.problems)


class TestLinks(Fixture):
    def test_broken_file_link(self):
        self.book.write_text(self.book.read_text()
                             + "\n[Gone](../examples/first10/99-gone.nova)\n")
        rep = self.check()
        hits = self.problems_containing(rep, "broken link", "99-gone.nova")
        self.assertTrue(hits, rep.problems)

    def test_broken_anchor_same_file(self):
        self.mutate_book("[Top](#book)", "[Top](#no-such-heading)")
        rep = self.check()
        hits = self.problems_containing(rep, "broken anchor", "no-such-heading")
        self.assertTrue(hits, rep.problems)

    def test_broken_anchor_other_file(self):
        self.book.write_text(self.book.read_text()
                             + "\n[Ref](reference.md#nope)\n")
        rep = self.check()
        hits = self.problems_containing(rep, "broken anchor", "reference.md#nope")
        self.assertTrue(hits, rep.problems)

    def test_valid_anchor_other_file_ok(self):
        self.book.write_text(self.book.read_text()
                             + "\n[Gate](reference.md#extraction-gate)\n")
        rep = self.check()
        self.assertTrue(rep.ok, rep.problems)

    def test_example_not_linked_from_reference(self):
        self.mutate_ref(
            "| 2 | [`02-beta.nova`](../examples/first10/02-beta.nova) | "
            "[`.out`](../examples/first10/02-beta.out) | beta spells words. |\n",
            "| 2 | beta | .out | beta spells words. |\n")
        rep = self.check()
        hits = self.problems_containing(rep, "02-beta.nova", "not linked")
        self.assertTrue(hits, rep.problems)

    def test_missing_out_file(self):
        (self.root / "examples" / "first10" / "02-beta.out").unlink()
        rep = self.check()
        hits = self.problems_containing(rep, "02-beta.out", "missing")
        self.assertTrue(hits, rep.problems)


class TestExtraction(Fixture):
    def test_render_replaces_region_verbatim(self):
        text = ("# Doc\n\n<!-- extract: ../examples/first10/01-alpha.nova -->\n"
                "stale\n<!-- /extract -->\n\ntail\n")
        doc = self.root / "docs" / "render.md"
        out = ex.render_extractions(text, doc)
        self.assertIn(ALPHA.rstrip("\n"), out)
        self.assertNotIn("stale", out)
        self.assertTrue(out.endswith("tail\n"))

    def test_render_ignores_markers_inside_fences(self):
        text = ("```text\n<!-- extract: ../examples/first10/01-alpha.nova -->\n"
                "<!-- /extract -->\n```\n")
        doc = self.root / "docs" / "render.md"
        self.assertEqual(ex.render_extractions(text, doc), text)
        self.assertEqual(ex.find_extraction_sites(text, doc), [])

    def test_render_unpaired_and_missing_source_raise(self):
        doc = self.root / "docs" / "render.md"
        with self.assertRaises(ValueError):
            ex.render_extractions(
                "<!-- extract: ../examples/first10/01-alpha.nova -->\n", doc)
        with self.assertRaises(ValueError):
            ex.render_extractions(
                "<!-- extract: ../examples/first10/99-gone.nova -->\n"
                "<!-- /extract -->\n", doc)
        with self.assertRaises(ValueError):
            ex.render_extractions("<!-- /extract -->\n", doc)

    def test_stale_extract_region_flagged_by_check(self):
        self.book.write_text(self.book.read_text()
                             + "\n<!-- extract: ../examples/first10/01-alpha.nova -->\n"
                               "stale\n<!-- /extract -->\n")
        rep = self.check()
        hits = self.problems_containing(rep, "extract region diverges")
        self.assertTrue(hits, rep.problems)
        self.assertEqual(rep.counts["extraction_sites"], 1)

    def test_correct_extract_region_passes_check(self):
        self.book.write_text(self.book.read_text()
                             + "\n<!-- extract: ../examples/first10/01-alpha.nova -->\n"
                             + ALPHA + "<!-- /extract -->\n")
        rep = self.check()
        self.assertTrue(rep.ok, rep.problems)


class TestRepoDocs(unittest.TestCase):
    def test_real_docs_and_examples_are_clean(self):
        rep = ex.check_docs(ROOT)
        self.assertEqual(rep.problems, [])
        self.assertEqual(rep.counts["docs_checked"], 2)
        self.assertEqual(rep.counts["examples"], 10)
        self.assertEqual(rep.counts["concepts_checked"], 20)
        # book.md shows an extract: marker pair inside a ```text fence:
        # prose, not an extraction site.
        self.assertEqual(rep.counts["extraction_sites"], 0)
        self.assertGreater(rep.counts["links_checked"], 100)
        for info in rep.examples:
            self.assertEqual(len(info["linked_in"]), 2, info)
            self.assertEqual(len(info["concept_ok_in"]), 2, info)


class TestCli(Fixture):
    def run_cli(self, *args, cwd=None):
        return subprocess.run(
            [sys.executable, str(TOOL), *args],
            capture_output=True, text=True, cwd=cwd or self.root,
            timeout=60)

    def test_cli_ok_and_json(self):
        r = self.run_cli("--root", str(self.root))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("examples=2", r.stdout)
        self.assertIn("concepts_checked=4", r.stdout)
        r = self.run_cli("--root", str(self.root), "--json")
        self.assertEqual(r.returncode, 0, r.stderr)
        payload = json.loads(r.stdout)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["counts"]["examples"], 2)
        self.assertEqual(len(payload["examples"]), 2)

    def test_cli_positional_docs_and_failure_exit(self):
        self.book.write_text(self.book.read_text() + "\n[Gone](gone.md)\n")
        r = self.run_cli("docs/book.md", "docs/reference.md")
        self.assertEqual(r.returncode, 1)
        self.assertIn("broken link", r.stdout)

    def test_cli_write_renders_extraction(self):
        self.book.write_text(self.book.read_text()
                             + "\n<!-- extract: ../examples/first10/02-beta.nova -->\n"
                               "stale\n<!-- /extract -->\n")
        r = self.run_cli("--root", str(self.root), "--write")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(BETA.rstrip("\n"), self.book.read_text())
        self.assertNotIn("stale", self.book.read_text())
        # rendered docs now pass the check
        self.assertTrue(self.check().ok, self.check().problems)

    def test_cli_real_repo(self):
        r = subprocess.run([sys.executable, str(TOOL)],
                           capture_output=True, text=True, cwd=ROOT,
                           timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("examples=10", r.stdout)
        self.assertIn("concepts_checked=20", r.stdout)
        self.assertIn("ok=yes", r.stdout)


if __name__ == "__main__":
    unittest.main()

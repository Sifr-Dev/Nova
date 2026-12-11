"""Tests for tools/build_site.py: stdlib unittest, no third-party deps.

Run:  python3 -m unittest tests.test_build_site
      PYTHONPATH=src python3 -m unittest discover -s tests
"""
import importlib.util
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "tools" / "build_site.py"

_spec = importlib.util.spec_from_file_location("build_site", TOOL)
bs = importlib.util.module_from_spec(_spec)
sys.modules["build_site"] = bs  # dataclasses look the module up by name
_spec.loader.exec_module(bs)

README = """\
# Home

Welcome to **Nova**. See the [Book](docs/book.md) and the
[Reference](docs/reference.md#ref-heading), or jump to [Top](#home)
and [Install](#install).

## Install

- first step
- second step with `code`
  - nested item
- third step

```bash
python3 -m nova_conformance verify
```

> A quoted note with a [spec link](spec/spec.md).

1. one
2. two
"""

BOOK = """\
# Book

Back to [Home](../README.md). Continue to the
[Reference](reference.md). The governing text is
[`spec/spec.md`](../spec/spec.md#spec-heading); an external
[site](https://example.com/docs) is not fetched.

## Chapter 1 — Alpha

Text with *italic*, **bold**, and a <script> attempt.

| Name | Value |
|---|---|
| alpha | [`01-alpha.nova`](../examples/first10/01-alpha.nova) |
"""

REFERENCE = """\
# Reference

## Ref Heading

See [Chapter 1](book.md#chapter-1--alpha) in the book and
[Home](book.md) wrongly named, plus the real [home](../README.md).
"""

SPEC = """\
# Spec

## Spec Heading

Normative text.
"""


def make_root(base: Path) -> Path:
    (base / "docs").mkdir(parents=True)
    (base / "spec").mkdir()
    (base / "examples" / "first10").mkdir(parents=True)
    (base / "README.md").write_text(README)
    (base / "docs" / "book.md").write_text(BOOK)
    (base / "docs" / "reference.md").write_text(REFERENCE)
    (base / "spec" / "spec.md").write_text(SPEC)
    (base / "examples" / "first10" / "01-alpha.nova").write_text("fn main() {}\n")
    return base


class Fixture(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = make_root(Path(self._tmp.name))
        self.out = self.root / "dist" / "site"

    def tearDown(self):
        self._tmp.cleanup()

    def build(self):
        return bs.build_site(self.root, self.out)

    def problems_containing(self, report, *subs):
        return [p for p in report.problems
                if all(s in p for s in subs)]


class TestMarkdownHelpers(unittest.TestCase):
    def test_slugify(self):
        self.assertEqual(bs.slugify_heading("Missing / planned"),
                         "missing--planned")
        self.assertEqual(bs.slugify_heading("Status (honest)"), "status-honest")
        self.assertEqual(bs.slugify_heading("Spec index (`spec/`)"),
                         "spec-index-spec")
        self.assertEqual(bs.slugify_heading("Chapter 1 — Alpha"),
                         "chapter-1--alpha")

    def test_heading_slugs_duplicates_and_fences(self):
        text = "# Top\n\n## Repeat\n\n## Repeat\n\n```\n# Not A Heading\n```\n"
        self.assertEqual(bs.heading_slugs(text), ["top", "repeat", "repeat-1"])

    def test_extract_title(self):
        self.assertEqual(bs.extract_title("# Hello *World*\n\n## Sub\n"),
                         "Hello World")
        self.assertEqual(bs.extract_title("no heading\n", "fallback"),
                         "fallback")

    def test_extract_links_skips_fences(self):
        text = "[ok](a.md)\n```\n[no](missing.md)\n```\n[ext](https://x.test)\n"
        links = bs.extract_links(text)
        self.assertEqual([l.target for l in links], ["a.md", "https://x.test"])
        self.assertEqual([l.line for l in links], [1, 5])

    def test_is_external(self):
        self.assertTrue(bs.is_external("https://example.com"))
        self.assertTrue(bs.is_external("mailto:a@example.com"))
        self.assertTrue(bs.is_external("//example.com/x"))
        self.assertFalse(bs.is_external("docs/book.md#x"))
        self.assertFalse(bs.is_external("#anchor"))


class TestRenderMarkdown(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = make_root(Path(self._tmp.name))
        self.out = self.root / "dist" / "site"
        self.page_outputs = {
            bs._norm(self.root / "README.md"): "index.html",
            bs._norm(self.root / "docs" / "book.md"): "book.html",
            bs._norm(self.root / "docs" / "reference.md"): "reference.html",
        }

    def tearDown(self):
        self._tmp.cleanup()

    def render(self, text, source):
        return bs.render_markdown(
            text, source_path=self.root / source, root=self.root,
            out_dir=self.out, page_outputs=self.page_outputs)

    def test_headings_get_slug_ids(self):
        html = self.render("# Top\n\n## Repeat\n\n## Repeat\n", "README.md")
        self.assertIn('<h1 id="top">Top</h1>', html)
        self.assertIn('<h2 id="repeat">Repeat</h2>', html)
        self.assertIn('<h2 id="repeat-1">Repeat</h2>', html)

    def test_converted_and_repo_links_rewritten(self):
        html = self.render(
            "[Book](docs/book.md) [Ref](docs/reference.md#ref-heading) "
            "[Spec](spec/spec.md#spec-heading) [Self](#top) "
            "[Ext](https://example.com)\n", "README.md")
        self.assertIn('href="book.html"', html)
        self.assertIn('href="reference.html#ref-heading"', html)
        self.assertIn('href="../../spec/spec.md#spec-heading"', html)
        self.assertIn('href="#top"', html)
        self.assertIn('href="https://example.com"', html)

    def test_inline_formatting_and_escaping(self):
        html = self.render("A **bold** *italic* `x < y` and <tag>.\n",
                           "README.md")
        self.assertIn("<strong>bold</strong>", html)
        self.assertIn("<em>italic</em>", html)
        self.assertIn("<code>x &lt; y</code>", html)
        self.assertIn("&lt;tag&gt;", html)
        self.assertNotIn("<tag>", html)

    def test_code_fence_escaped_with_language(self):
        html = self.render("```nova\nif a < b {\n    go();\n}\n```\n",
                           "README.md")
        self.assertIn('<pre><code class="language-nova">', html)
        self.assertIn("a &lt; b", html)
        self.assertNotIn("<!--", html.split("</pre>")[0])

    def test_unclosed_fence_runs_to_eof(self):
        html = self.render("before\n\n```\nopen\n", "README.md")
        self.assertIn("<pre><code>open\n</code></pre>", html)

    def test_lists_nesting_and_order(self):
        html = self.render(
            "- one\n- two\n  - nested\n- three\n\n1. first\n2. second\n",
            "README.md")
        self.assertIn("<ul>", html)
        self.assertIn("<li>two", html)
        self.assertIn("<ul>\n<li>nested</li>", html)
        self.assertIn("<li>three</li>", html)
        self.assertIn("<ol>\n<li>first</li>\n<li>second</li>\n</ol>", html)

    def test_blockquote_table_and_hr(self):
        html = self.render(
            "> quoted **text**\n\n---\n\n| A | B |\n|---|---|\n| 1 | 2 |\n",
            "README.md")
        self.assertIn("<blockquote>", html)
        self.assertIn("<strong>text</strong>", html)
        self.assertIn("<hr>", html)
        self.assertIn("<th>A</th>", html)
        self.assertIn("<td>2</td>", html)


class TestBuildSite(Fixture):
    def test_build_ok_pages_and_titles(self):
        rep = self.build()
        self.assertTrue(rep.ok, rep.problems)
        self.assertEqual(rep.counts["pages"], 3)
        self.assertEqual([p["output"] for p in rep.pages],
                         ["index.html", "book.html", "reference.html"])
        self.assertEqual([p["title"] for p in rep.pages],
                         ["Home", "Book", "Reference"])
        for page in rep.pages:
            path = self.out / page["output"]
            self.assertTrue(path.is_file(), path)
            self.assertEqual(page["bytes"], path.stat().st_size)
            self.assertGreater(page["bytes"], 0)

    def test_index_is_readme_and_nav_links_all_pages(self):
        rep = self.build()
        self.assertTrue(rep.ok, rep.problems)
        index = (self.out / "index.html").read_text()
        self.assertIn("<title>Home</title>", index)
        for name in ("index.html", "book.html", "reference.html"):
            self.assertIn(f'href="{name}"', index)

    def test_no_external_resources(self):
        rep = self.build()
        self.assertTrue(rep.ok, rep.problems)
        for page in rep.pages:
            text = (self.out / page["output"]).read_text()
            self.assertIsNone(re.search(
                r"<(script|link|iframe)\b[^>]*\b(?:src|href)\s*=\s*\"https?://",
                text, re.IGNORECASE), page["output"])
            self.assertNotIn("cdn", text.lower())

    def test_generated_internal_links_resolve(self):
        rep = self.build()
        self.assertTrue(rep.ok, rep.problems)
        for page in rep.pages:
            text = (self.out / page["output"]).read_text()
            for href in re.findall(r'href="([^"]*)"', text):
                if bs.is_external(href) or href.startswith("#"):
                    continue
                target = href.partition("#")[0]
                if target.endswith(".html"):
                    self.assertTrue((self.out / target).is_file(),
                                    f"{page['output']} -> {href}")
        # the one external <a> in book.md is kept, not fetched/verified
        book = (self.out / "book.html").read_text()
        self.assertIn('href="https://example.com/docs"', book)

    def test_deterministic_output(self):
        first = self.build()
        self.assertTrue(first.ok, first.problems)
        snapshot = {p["output"]: (self.out / p["output"]).read_bytes()
                    for p in first.pages}
        second = self.build()
        self.assertTrue(second.ok, second.problems)
        for name, data in snapshot.items():
            self.assertEqual(data, (self.out / name).read_bytes(), name)


class TestBrokenLinks(Fixture):
    def append_readme(self, text):
        path = self.root / "README.md"
        path.write_text(path.read_text() + text)

    def test_missing_file_link(self):
        self.append_readme("\n[Gone](spec/99-gone.md)\n")
        rep = self.build()
        self.assertFalse(rep.ok)
        self.assertTrue(self.problems_containing(
            rep, "README.md", "broken link", "99-gone.md"), rep.problems)

    def test_broken_anchor_same_page(self):
        self.append_readme("\n[Nope](#no-such-heading)\n")
        rep = self.build()
        self.assertFalse(rep.ok)
        self.assertTrue(self.problems_containing(
            rep, "broken anchor", "no-such-heading"), rep.problems)

    def test_broken_anchor_other_converted_page(self):
        self.append_readme("\n[Nope](docs/book.md#nope)\n")
        rep = self.build()
        self.assertFalse(rep.ok)
        self.assertTrue(self.problems_containing(
            rep, "broken anchor", "docs/book.md#nope"), rep.problems)

    def test_broken_anchor_other_markdown_file(self):
        self.append_readme("\n[Nope](spec/spec.md#nope)\n")
        rep = self.build()
        self.assertFalse(rep.ok)
        self.assertTrue(self.problems_containing(
            rep, "broken anchor", "spec/spec.md#nope"), rep.problems)

    def test_missing_source_reported(self):
        rep = bs.build_site(self.root, self.out, pages=(
            bs.PageSpec("README.md", "index.html"),
            bs.PageSpec("docs/missing.md", "missing.html"),
        ))
        self.assertFalse(rep.ok)
        self.assertTrue(self.problems_containing(
            rep, "docs/missing.md", "source not found"), rep.problems)


class TestRepoSite(unittest.TestCase):
    def test_real_repo_builds_clean_to_temp_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "site"
            rep = bs.build_site(ROOT, out)
            self.assertEqual(rep.problems, [], rep.problems[:20])
            self.assertTrue(rep.ok)
            self.assertEqual(rep.counts["pages"], 3)
            self.assertGreater(rep.counts["links_checked"], 100)
            self.assertEqual([p["output"] for p in rep.pages],
                             ["index.html", "book.html", "reference.html"])
            for page in rep.pages:
                self.assertGreater(page["bytes"], 1000, page)


class TestCli(Fixture):
    def run_cli(self, *args, cwd=None):
        return subprocess.run(
            [sys.executable, str(TOOL), *args],
            capture_output=True, text=True, cwd=cwd or self.root,
            timeout=60)

    def test_cli_default_out_and_text_report(self):
        r = self.run_cli("--root", str(self.root))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("pages=3", r.stdout)
        self.assertIn("page index.html", r.stdout)
        self.assertIn("ok=yes", r.stdout)
        self.assertTrue((self.root / "dist" / "site" / "index.html").is_file())

    def test_cli_json_report(self):
        r = self.run_cli("--root", str(self.root), "--out", str(self.out),
                         "--json")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        payload = json.loads(r.stdout)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["counts"]["pages"], 3)
        self.assertEqual(len(payload["pages"]), 3)
        self.assertEqual(payload["pages"][0]["source"], "README.md")

    def test_cli_broken_link_exit_1(self):
        path = self.root / "README.md"
        path.write_text(path.read_text() + "\n[Gone](gone.md)\n")
        r = self.run_cli("--root", str(self.root), "--out", str(self.out))
        self.assertEqual(r.returncode, 1)
        self.assertIn("broken link", r.stdout)
        self.assertIn("ok=no", r.stdout)

    def test_cli_real_repo(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = self.run_cli("--root", str(ROOT), "--out",
                             str(Path(tmp) / "site"))
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("pages=3", r.stdout)
            self.assertIn("ok=yes", r.stdout)


if __name__ == "__main__":
    unittest.main()

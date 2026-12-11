#!/usr/bin/env python3
"""Docs/example drift gate + ``extract:`` renderer for the Nova book.

The ten files in ``examples/first10/*.nova`` (with sibling ``*.out``
files) are the single source of truth for example code.  ``docs/book.md``
and ``docs/reference.md`` must therefore hold no hand-copied example
code.  This tool verifies, for those two docs:

1. **Links exist.**  Every inline Markdown link resolves (relative to
   the doc) to an existing file/directory; ``#anchor`` fragments are
   checked against the target file's heading slugs (GitHub style).
   Links inside fenced code blocks are prose, not links, and skipped.
   Every first-ten ``.nova`` must be linked from *both* docs, and its
   sibling ``.out`` must exist and be linked from both docs.
2. **Concept lines are verbatim.**  Each ``.nova`` file starts with
   ``// Concept: <text>``.  In ``book.md`` the blockquote under each
   chapter heading must repeat that text for *that chapter's* example;
   in ``reference.md`` the table row linking an example must contain
   the text verbatim.  Swapped or edited concepts fail.
3. **No fenced copies.**  No fenced block may reproduce a first-ten
   example: exact copies (any fence language), whole-file prefixes,
   blocks containing a whole file, and -- for ``nova``/untagged
   fences -- diverging copies whose lines are >= 80% similar to an
   example (``difflib`` ratio, trailing-whitespace-insensitive).
   Small unrelated snippets stay legal.
4. **Extraction integrity.**  ``<!-- extract: PATH -->`` ...
   ``<!-- /extract -->`` marker pairs (outside fenced blocks; the
   example in ``book.md`` is inside a fence and is prose) must enclose
   the named source file byte for byte, modulo one final LF.  With
   ``--write`` the enclosed regions are replaced by the verbatim
   source contents -- extraction, never hand-copying.

Usage:
    python3 tools/extract_examples.py [--root DIR] [--json] [--write]
                                      [DOC ...]

With no DOC arguments, ``docs/book.md`` and ``docs/reference.md``
under the root are checked.  Exit 0 when clean (counts printed),
1 with one line per problem (``path:line: problem``) otherwise.
``--write`` renders extraction markers in place instead of checking.
"""
from __future__ import annotations

import argparse
import difflib
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote

SIMILARITY_THRESHOLD = 0.80
MIN_COPY_LINES = 3

_FENCE_RE = re.compile(r"^(\s{0,3})(`{3,}|~{3,})([^`~]*)$")
_LINK_RE = re.compile(r"!?\[[^\]]*\]\(\s*(<[^>]+>|[^()\s]+)(?:\s+[\"'][^\"']*[\"'])?\s*\)")
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_CONCEPT_RE = re.compile(r"^//\s*Concept:\s*(.*?)\s*$")
_BOOK_CONCEPT_RE = re.compile(r"^>\s*Concept:\s*(.*?)\s*$")
_CHAPTER_RE = re.compile(r"^##\s+Chapter\s+\d+\b")
_EXTRACT_OPEN_RE = re.compile(r"<!--\s*extract:\s*(\S+)\s*-->")
_EXTRACT_CLOSE_RE = re.compile(r"<!--\s*/extract\s*-->")
_EXTERNAL_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")
_NOVA_LANGS = {"nova", "nv", ""}


# --------------------------------------------------------------------------
# small data types

@dataclass(frozen=True)
class FencedBlock:
    lang: str
    start_line: int  # 1-based opening fence
    end_line: int    # 1-based closing fence (or last line if unclosed)
    content: str


@dataclass(frozen=True)
class Link:
    target: str
    line: int


@dataclass
class ExtractionSite:
    source_raw: str
    source_path: Path
    open_line: int
    close_line: int | None
    enclosed: str  # text between marker lines, "" if unclosed


@dataclass
class Report:
    root: Path
    doc_paths: list[Path]
    problems: list[str] = field(default_factory=list)
    counts: dict = field(default_factory=dict)
    examples: list[dict] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems


# --------------------------------------------------------------------------
# markdown scanning helpers

def parse_fenced_blocks(text: str) -> list[FencedBlock]:
    """All ``` / ~~~ fenced blocks, in order, with 1-based line spans."""
    lines = text.splitlines()
    blocks: list[FencedBlock] = []
    i = 0
    while i < len(lines):
        m = _FENCE_RE.match(lines[i])
        if not m:
            i += 1
            continue
        marker, info = m.group(2), m.group(3).strip()
        lang = info.split()[0].lower() if info else ""
        start = i + 1
        body: list[str] = []
        j = i + 1
        end = len(lines)
        while j < len(lines):
            cm = _FENCE_RE.match(lines[j])
            if cm and cm.group(2)[0] == marker[0] \
                    and len(cm.group(2)) >= len(marker) \
                    and not cm.group(3).strip():
                end = j + 1
                break
            body.append(lines[j])
            j += 1
        blocks.append(FencedBlock(
            lang=lang, start_line=start, end_line=end,
            content="".join(ln + "\n" for ln in body)))
        i = j + 1
    return blocks


def _fenced_line_numbers(text: str) -> set[int]:
    out: set[int] = set()
    for b in parse_fenced_blocks(text):
        out.update(range(b.start_line, b.end_line + 1))
    return out


def outside_fence_lines(text: str) -> list[tuple[int, str]]:
    """(1-based lineno, line) pairs for lines not inside any fence."""
    fenced = _fenced_line_numbers(text)
    return [(n, ln) for n, ln in enumerate(text.splitlines(), 1)
            if n not in fenced]


def slugify_heading(heading: str) -> str:
    """GitHub-style anchor slug for one heading's text."""
    s = re.sub(r"!\[([^\]]*)\]\([^)]*\)", r"\1", heading)
    s = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", s)
    s = re.sub(r"<[^>]+>", "", s)
    s = s.replace("`", "").replace("*", "")
    s = s.strip().lower()
    s = re.sub(r"[^\w\s-]", "", s, flags=re.UNICODE)
    s = re.sub(r"\s", "-", s)
    return s


def heading_slugs(text: str) -> list[str]:
    """Anchor slugs of all headings outside fences (dupes get -1, -2...)."""
    slugs: list[str] = []
    seen: dict[str, int] = {}
    for _n, line in outside_fence_lines(text):
        m = _HEADING_RE.match(line)
        if not m:
            continue
        base = slugify_heading(m.group(2))
        count = seen.get(base, 0)
        seen[base] = count + 1
        slugs.append(base if count == 0 else f"{base}-{count}")
    return slugs


def extract_links(text: str) -> list[Link]:
    """Inline links outside fenced blocks, with 1-based line numbers."""
    links: list[Link] = []
    for n, line in outside_fence_lines(text):
        for m in _LINK_RE.finditer(line):
            raw = m.group(1)
            if raw.startswith("<") and raw.endswith(">"):
                raw = raw[1:-1]
            links.append(Link(target=raw, line=n))
    return links


def normalize_lines(text: str) -> list[str]:
    """Lines rstripped, leading/trailing blank lines dropped."""
    lines = [ln.rstrip() for ln in text.splitlines()]
    while lines and lines[0] == "":
        lines.pop(0)
    while lines and lines[-1] == "":
        lines.pop()
    return lines


def concept_of_example(text: str) -> str | None:
    """Concept text from a .nova file's first_line, or None."""
    first = text.splitlines()[0] if text.splitlines() else ""
    m = _CONCEPT_RE.match(first.rstrip())
    return m.group(1) if m else None


def _rel(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


# --------------------------------------------------------------------------
# fenced-copy detection

def find_fenced_copies(blocks: list[FencedBlock],
                       examples: dict[str, str]) -> list[tuple[FencedBlock, str, str]]:
    """(block, example_name, kind) for each block copying an example.

    kind is one of ``copy``, ``prefix copy``, ``contains whole file``,
    ``diverging copy``.  At most one hit per block (first matching
    example).  Exact copies are flagged in any fence language;
    prefix/containment/similarity hits only for nova/untagged fences.
    """
    ex_lines = {name: normalize_lines(txt) for name, txt in examples.items()}
    hits: list[tuple[FencedBlock, str, str]] = []
    for block in blocks:
        blines = normalize_lines(block.content)
        if not blines:
            continue
        for name in sorted(ex_lines):
            elines = ex_lines[name]
            if blines == elines:
                hits.append((block, name, "copy"))
                break
            if block.lang not in _NOVA_LANGS:
                continue
            if len(blines) >= MIN_COPY_LINES and len(blines) < len(elines) \
                    and elines[:len(blines)] == blines:
                hits.append((block, name, "prefix copy"))
                break
            if len(elines) >= MIN_COPY_LINES \
                    and elines == blines[:len(elines)]:
                hits.append((block, name, "contains whole file"))
                break
            if len(blines) >= MIN_COPY_LINES:
                ratio = difflib.SequenceMatcher(
                    None, blines, elines).ratio()
                if ratio >= SIMILARITY_THRESHOLD:
                    hits.append((block, name,
                                 f"diverging copy (similarity {ratio:.2f})"))
                    break
    return hits


# --------------------------------------------------------------------------
# extraction markers

def find_extraction_sites(text: str, doc_path: Path) -> list[ExtractionSite]:
    """Marker pairs outside fenced blocks. Unpaired markers are sites
    with close_line=None (callers turn those into problems)."""
    lines = text.splitlines()
    fenced = _fenced_line_numbers(text)
    doc_dir = Path(doc_path).parent
    sites: list[ExtractionSite] = []
    open_idx: int | None = None
    open_src = ""
    for idx, line in enumerate(lines):
        if idx + 1 in fenced:
            continue
        mo = _EXTRACT_OPEN_RE.search(line)
        mc = _EXTRACT_CLOSE_RE.search(line)
        if mo and open_idx is None:
            open_idx, open_src = idx, mo.group(1)
        elif mo and open_idx is not None:
            # nested open: close out previous site as unclosed
            sites.append(ExtractionSite(
                open_src, doc_dir / open_src, open_idx + 1, None,
                "".join(ln + "\n" for ln in lines[open_idx + 1:idx])))
            open_idx, open_src = idx, mo.group(1)
        elif mc and open_idx is not None:
            sites.append(ExtractionSite(
                open_src, doc_dir / open_src, open_idx + 1, idx + 1,
                "".join(ln + "\n" for ln in lines[open_idx + 1:idx])))
            open_idx, open_src = None, ""
        elif mc and open_idx is None:
            sites.append(ExtractionSite("", doc_dir, idx + 1, idx + 1, ""))
    if open_idx is not None:
        sites.append(ExtractionSite(
            open_src, doc_dir / open_src, open_idx + 1, None,
            "".join(ln + "\n" for ln in lines[open_idx + 1:])))
    return sites


def _minus_one_lf(s: str) -> str:
    return s[:-1] if s.endswith("\n") else s


def extraction_matches(enclosed: str, source_text: str) -> bool:
    """Byte-for-byte equality modulo one final LF on either side."""
    return _minus_one_lf(enclosed) == _minus_one_lf(source_text)


def render_extractions(text: str, doc_path: Path) -> str:
    """Replace every extraction region with its source file verbatim.

    Marker lines are kept.  Markers inside fenced blocks are prose
    and left untouched.  Raises ValueError on unpaired markers or a
    missing source file.
    """
    lines = text.splitlines()
    fenced = _fenced_line_numbers(text)
    out: list[str] = []
    i = 0
    had_trailing_nl = text.endswith("\n")
    while i < len(lines):
        line = lines[i]
        mo = _EXTRACT_OPEN_RE.search(line) if i + 1 not in fenced else None
        if not mo:
            if _EXTRACT_CLOSE_RE.search(line) and i + 1 not in fenced:
                raise ValueError(
                    f"{doc_path}:{i + 1}: /extract without extract:")
            out.append(line)
            i += 1
            continue
        src = Path(doc_path).parent / mo.group(1)
        if not src.is_file():
            raise ValueError(
                f"{doc_path}:{i + 1}: extract source not found: {mo.group(1)}")
        j = i + 1
        while j < len(lines) and not (
                _EXTRACT_CLOSE_RE.search(lines[j]) and j + 1 not in fenced):
            if _EXTRACT_OPEN_RE.search(lines[j]) and j + 1 not in fenced:
                raise ValueError(f"{doc_path}:{j + 1}: nested extract:")
            j += 1
        if j >= len(lines):
            raise ValueError(f"{doc_path}:{i + 1}: extract: without /extract")
        out.append(line)
        out.extend(src.read_text(encoding="utf-8").splitlines())
        out.append(lines[j])
        i = j + 1
    result = "\n".join(out)
    if had_trailing_nl and result:
        result += "\n"
    return result


# --------------------------------------------------------------------------
# the check

def check_docs(root: Path, doc_paths: list[Path] | None = None,
               examples_dir: Path | None = None) -> Report:
    root = Path(root).resolve()
    if doc_paths is None:
        doc_paths = [root / "docs" / "book.md", root / "docs" / "reference.md"]
    else:
        doc_paths = [Path(p) for p in doc_paths]
    if examples_dir is None:
        examples_dir = root / "examples" / "first10"
    else:
        examples_dir = Path(examples_dir)

    problems: list[str] = []
    counts = {
        "docs_checked": 0, "links_checked": 0, "external_links_skipped": 0,
        "examples": 0, "concepts_checked": 0, "fenced_blocks_checked": 0,
        "extraction_sites": 0,
    }

    # ---- load examples -------------------------------------------------
    example_texts: dict[str, str] = {}
    concepts: dict[str, str | None] = {}
    if examples_dir.is_dir():
        for p in sorted(examples_dir.glob("*.nova")):
            txt = p.read_text(encoding="utf-8")
            example_texts[p.name] = txt
            concepts[p.name] = concept_of_example(txt)
            if concepts[p.name] is None:
                problems.append(
                    f"{_rel(p, root)}:1: missing '// Concept:' first line")
    else:
        problems.append(
            f"{_rel(examples_dir, root)}: examples directory not found")
    counts["examples"] = len(example_texts)

    example_info: dict[str, dict] = {}
    for name in sorted(example_texts):
        example_info[name] = {
            "file": _rel(examples_dir / name, root),
            "concept": concepts[name],
            "linked_in": [],
            "concept_ok_in": [],
        }

    slug_cache: dict[Path, set[str]] = {}

    def slugs_for(path: Path) -> set[str]:
        key = path.resolve()
        if key not in slug_cache:
            slug_cache[key] = set(heading_slugs(
                path.read_text(encoding="utf-8")))
        return slug_cache[key]

    # ---- per-doc checks ------------------------------------------------
    for doc_path in doc_paths:
        doc_rel = _rel(doc_path, root)
        if not doc_path.is_file():
            problems.append(f"{doc_rel}: doc not found")
            continue
        counts["docs_checked"] += 1
        text = doc_path.read_text(encoding="utf-8")
        outside = outside_fence_lines(text)

        # links: existence + anchors; remember resolved targets
        linked_targets: set[Path] = set()
        for link in extract_links(text):
            raw = link.target
            if raw.startswith("//") or _EXTERNAL_RE.match(raw):
                counts["external_links_skipped"] += 1
                continue
            counts["links_checked"] += 1
            path_part, _, frag = raw.partition("#")
            path_part = unquote(path_part.partition("?")[0])
            if path_part:
                target = (doc_path.parent / path_part)
                # normalize without requiring existence
                import os.path as _osp
                target = Path(_osp.normpath(str(target)))
                linked_targets.add(target.resolve()
                                   if target.exists() else
                                   Path(str(target)).absolute())
                if not target.exists():
                    problems.append(
                        f"{doc_rel}:{link.line}: broken link '{raw}' "
                        f"(target does not exist)")
                    continue
            else:
                target = doc_path
            if frag and target.is_file() and target.suffix == ".md":
                if unquote(frag) not in slugs_for(target):
                    problems.append(
                        f"{doc_rel}:{link.line}: broken anchor '#{frag}' "
                        f"in '{raw}'")

        # fenced copies
        blocks = parse_fenced_blocks(text)
        counts["fenced_blocks_checked"] += len(blocks)
        for block, name, kind in find_fenced_copies(blocks, example_texts):
            problems.append(
                f"{doc_rel}:{block.start_line}: fenced {kind} of "
                f"{_rel(examples_dir / name, root)} in fenced block "
                f"lines {block.start_line}-{block.end_line} "
                f"(lang={block.lang or '?'!r})")

        # extraction sites
        for site in find_extraction_sites(text, doc_path):
            counts["extraction_sites"] += 1
            if not site.source_raw:
                problems.append(
                    f"{doc_rel}:{site.open_line}: /extract without extract:")
                continue
            if site.close_line is None:
                problems.append(
                    f"{doc_rel}:{site.open_line}: extract: without /extract "
                    f"for '{site.source_raw}'")
                continue
            if not site.source_path.is_file():
                problems.append(
                    f"{doc_rel}:{site.open_line}: extract source not found: "
                    f"'{site.source_raw}'")
                continue
            src_text = site.source_path.read_text(encoding="utf-8")
            if not extraction_matches(site.enclosed, src_text):
                problems.append(
                    f"{doc_rel}:{site.open_line}: extract region diverges "
                    f"from '{site.source_raw}'")

        # example + .out link coverage in this doc
        for name in sorted(example_texts):
            for suffix in (".nova", ".out"):
                sib = examples_dir / (Path(name).with_suffix(suffix).name
                                      if suffix == ".out" else name)
                sib_key = sib.resolve() if sib.exists() else \
                    Path(str(sib)).absolute()
                if suffix == ".out" and not sib.exists():
                    if doc_path is doc_paths[0]:
                        problems.append(
                            f"{_rel(sib, root)}: missing sibling .out file "
                            f"for example '{name}'")
                    continue
                if sib_key in linked_targets:
                    if suffix == ".nova":
                        example_info[name]["linked_in"].append(doc_rel)
                elif suffix == ".nova":
                    problems.append(
                        f"{doc_rel}: example '{_rel(sib, root)}' "
                        f"not linked from this doc")
                else:
                    problems.append(
                        f"{doc_rel}: expected-output '{_rel(sib, root)}' "
                        f"not linked from this doc")

        # concept lines, associated per doc kind
        validated: set[str] = set()

        def _note(name: str) -> None:
            if name not in example_info[name]["concept_ok_in"] \
                    and doc_rel not in example_info[name]["concept_ok_in"]:
                example_info[name]["concept_ok_in"].append(doc_rel)

        if doc_path.name == "book.md":
            chapters: list[dict] = []
            cur: dict | None = None
            for n, line in outside:
                if line.startswith("## "):
                    if cur is not None:
                        chapters.append(cur)
                    cur = {"line": n, "concepts": [], "examples": []} \
                        if _CHAPTER_RE.match(line) else None
                    if cur is None:
                        continue
                if cur is None:
                    continue
                cm = _BOOK_CONCEPT_RE.match(line)
                if cm:
                    cur["concepts"].append((n, cm.group(1)))
                for lm in _LINK_RE.finditer(line):
                    raw = lm.group(1).strip("<>")
                    base = Path(unquote(raw.partition("#")[0])).name
                    if base in example_texts and base not in cur["examples"]:
                        cur["examples"].append(base)
            if cur is not None:
                chapters.append(cur)
            if chapters:
                for ch in chapters:
                    if not ch["examples"]:
                        problems.append(
                            f"{doc_rel}:{ch['line']}: chapter without a "
                            f"first10 example link")
                        continue
                    if not ch["concepts"]:
                        problems.append(
                            f"{doc_rel}:{ch['line']}: chapter for "
                            f"'{ch['examples'][0]}' missing its verbatim "
                            f"concept blockquote ('> Concept: ...')")
                        continue
                    for name in ch["examples"]:
                        expected = concepts.get(name)
                        if expected is None:
                            continue
                        counts["concepts_checked"] += 1
                        for ln, got in ch["concepts"]:
                            if got == expected:
                                validated.add(name)
                                _note(name)
                            elif len(ch["examples"]) == 1:
                                problems.append(
                                    f"{doc_rel}:{ln}: concept line diverges "
                                    f"from '{name}': got '{got}', "
                                    f"expected '{expected}'")
            else:
                # no chapter structure: verbatim presence fallback
                present = {m.group(1) for _n, ln in outside
                           for m in [_BOOK_CONCEPT_RE.match(ln)] if m}
                for name, expected in sorted(concepts.items()):
                    if expected is None:
                        continue
                    counts["concepts_checked"] += 1
                    if expected in present:
                        validated.add(name)
                        _note(name)
                    else:
                        problems.append(
                            f"{doc_rel}: missing verbatim concept line for "
                            f"'{name}': expected '> Concept: {expected}'")
        else:
            row_seen: set[str] = set()
            for n, line in outside:
                if not line.strip().startswith("|"):
                    continue
                for lm in _LINK_RE.finditer(line):
                    raw = lm.group(1).strip("<>")
                    base = Path(unquote(raw.partition("#")[0])).name
                    if base not in example_texts:
                        continue
                    row_seen.add(base)
                    expected = concepts.get(base)
                    if expected is None:
                        continue
                    counts["concepts_checked"] += 1
                    if expected in line.rstrip():
                        validated.add(base)
                        _note(base)
                    else:
                        problems.append(
                            f"{doc_rel}:{n}: concept line diverges from "
                            f"'{base}' in reference row: expected verbatim "
                            f"'{expected}'")
            for name, expected in sorted(concepts.items()):
                if expected is None or name in row_seen:
                    continue
                counts["concepts_checked"] += 1
                if expected in text:
                    validated.add(name)
                    _note(name)
                else:
                    problems.append(
                        f"{doc_rel}: missing verbatim concept line for "
                        f"'{name}': expected '{expected}'")

    report = Report(root=root, doc_paths=list(doc_paths),
                    problems=problems, counts=counts,
                    examples=[example_info[k] for k in sorted(example_info)])
    return report


# --------------------------------------------------------------------------
# reporting / CLI

def format_text(report: Report) -> str:
    c = report.counts
    lines = [
        f"root={report.root}",
        f"docs_checked={c['docs_checked']} links_checked={c['links_checked']} "
        f"external_links_skipped={c['external_links_skipped']} "
        f"examples={c['examples']} concepts_checked={c['concepts_checked']} "
        f"fenced_blocks_checked={c['fenced_blocks_checked']} "
        f"extraction_sites={c['extraction_sites']}",
    ]
    for ex in report.examples:
        lines.append(
            f"example {ex['file']} linked_in={len(ex['linked_in'])} "
            f"concept_ok_in={len(ex['concept_ok_in'])} "
            f"concept={ex['concept']!r}")
    if report.problems:
        lines.append("problems:")
        lines.extend(f"  {p}" for p in report.problems)
    lines.append(f"ok={'yes' if report.ok else 'no'} "
                 f"problems={len(report.problems)}")
    return "\n".join(lines) + "\n"


def format_json(report: Report) -> str:
    payload = {
        "root": str(report.root),
        "ok": report.ok,
        "counts": report.counts,
        "docs": [_rel(p, report.root) for p in report.doc_paths],
        "examples": report.examples,
        "problems": report.problems,
    }
    return json.dumps(payload, indent=2, sort_keys=True) + "\n"


def _default_root() -> Path:
    here = Path(__file__).resolve().parent.parent
    if (here / "docs").is_dir():
        return here
    cwd = Path.cwd().resolve()
    if (cwd / "docs").is_dir():
        return cwd
    return here


def _resolve_arg(p: Path, root: Path) -> Path:
    if p.is_absolute():
        return p
    cwd_p = Path.cwd() / p
    if cwd_p.exists():
        return cwd_p
    return root / p


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Verify docs/book.md + docs/reference.md against "
                    "examples/first10/*.nova (no fenced copies, verbatim "
                    "concept lines, existing links, extract: integrity) "
                    "and optionally render extract: markers.")
    ap.add_argument("docs", nargs="*", type=Path,
                    help="docs to check (default: docs/book.md "
                         "docs/reference.md under --root)")
    ap.add_argument("--root", type=Path, default=None,
                    help="repo root (default: parent of tools/)")
    ap.add_argument("--examples-dir", type=Path, default=None,
                    help="first-ten examples dir (default: "
                         "ROOT/examples/first10)")
    ap.add_argument("--json", action="store_true",
                    help="emit the report as JSON")
    ap.add_argument("--write", action="store_true",
                    help="render extract: regions in place (instead of "
                         "checking) and print per-doc site counts")
    args = ap.parse_args(argv)

    root = args.root.resolve() if args.root else _default_root()
    doc_paths = ([_resolve_arg(p, root) for p in args.docs]
                 if args.docs else
                 [root / "docs" / "book.md", root / "docs" / "reference.md"])
    examples_dir = (_resolve_arg(args.examples_dir, root)
                    if args.examples_dir else
                    root / "examples" / "first10")

    if args.write:
        rc = 0
        for doc in doc_paths:
            rel = _rel(doc, root)
            if not doc.is_file():
                print(f"{rel}: doc not found")
                rc = 1
                continue
            text = doc.read_text(encoding="utf-8")
            sites = find_extraction_sites(text, doc)
            try:
                rendered = render_extractions(text, doc)
            except ValueError as e:
                print(str(e))
                rc = 1
                continue
            if rendered != text:
                doc.write_text(rendered, encoding="utf-8")
            print(f"{rel}: extraction_sites={len(sites)} "
                  f"changed={'yes' if rendered != text else 'no'}")
        return rc

    report = check_docs(root, doc_paths, examples_dir)
    sys.stdout.write(format_json(report) if args.json
                     else format_text(report))
    return 0 if report.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())

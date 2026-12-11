#!/usr/bin/env python3
"""Stdlib-only static HTML site generator for the Nova docs.

Converts the three top-level Markdown documents

    README.md          -> index.html
    docs/book.md       -> book.html
    docs/reference.md  -> reference.html

into ``dist/site/*.html`` (all pages flat in one output directory, with
``index.html`` as the site entry page and a shared nav linking every page).
No third-party dependencies: only the Python standard library is used, and
the generated pages load no external resources (no CDN scripts, styles,
fonts, or images -- styling is one inline ``<style>`` block).

Markdown subset supported (deliberately small, see ``render_markdown``):

* ATX headings ``#`` .. ``######`` with GitHub-style anchor slugs
  (duplicates get ``-1``, ``-2``, ... suffixes);
* paragraphs, inline code, bold/italic, inline links and images;
* unordered (``-``/``*``/``+``) and ordered (``1.``) lists, including
  one+ level of indentation-based nesting and continuation lines;
* fenced code blocks (``` ``` ``` / ``~~~``, optional language);
* blockquotes, horizontal rules, and simple pipe tables;
* HTML comments are dropped.

Anything outside the subset degrades to (escaped) paragraph text rather
than failing.

Link handling and verification
-------------------------------
Every inline link in the sources is checked before rendering:

* external links (``scheme:`` / ``//``) are kept as-is and not fetched;
* ``#anchor`` links must match a heading slug in the same document;
* relative links must resolve (relative to the source file) to an
  existing file/directory, and ``file.md#anchor`` fragments must match a
  heading slug in that Markdown file.

Links *to one of the three converted pages* are rewritten to the flat
``*.html`` output name (e.g. ``docs/book.md`` -> ``book.html#anchor``).
Links to other repository files are rewritten to the correct relative
path from the output directory (e.g. ``../../spec/SPEC-0001.md`` from
``dist/site/``), so they still resolve on disk in a repo checkout.

After writing, the generated HTML is verified again: every internal
``href`` (``#anchor``, ``*.html``, or a relative repo path) must resolve
to an existing file and, for ``.html`` targets, an existing ``id``.
Broken links are reported one per line as ``path:line: problem`` (source
phase) or ``page.html: problem`` (generated phase); the CLI exits 1.

Usage:
    python3 tools/build_site.py [--root DIR] [--out DIR] [--json]

With no arguments, builds ``<root>/dist/site`` where ``<root>`` defaults
to the repository root (the parent of ``tools/``).  A relative ``--out``
is resolved relative to ``--root``.  Output is deterministic: no
timestamps are emitted, so identical inputs give identical bytes.
"""
from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote

# --------------------------------------------------------------------------
# page selection
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class PageSpec:
    """One source document and the flat HTML file it is written to."""

    source: str  # repo-relative Markdown path, posix style
    output: str  # flat file name inside the output directory


DEFAULT_PAGES: tuple[PageSpec, ...] = (
    PageSpec("README.md", "index.html"),
    PageSpec("docs/book.md", "book.html"),
    PageSpec("docs/reference.md", "reference.html"),
)


@dataclass
class Link:
    target: str
    line: int  # 1-based


@dataclass
class BuildReport:
    root: Path
    out_dir: Path
    pages: list[dict] = field(default_factory=list)  # source/output/title/bytes
    problems: list[str] = field(default_factory=list)
    counts: dict = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not self.problems


# --------------------------------------------------------------------------
# markdown scanning helpers (headings, fences, links)
# --------------------------------------------------------------------------

_FENCE_RE = re.compile(r"^(\s{0,3})(`{3,}|~{3,})([^`~]*)$")
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_LINK_RE = re.compile(r"!?\[[^\]]*\]\(\s*(<[^>]+>|[^()\s]+)(?:\s+[\"'][^\"']*[\"'])?\s*\)")
_EXTERNAL_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")
_LIST_RE = re.compile(r"^(\s*)([-*+]|\d+[.)])\s+(.*)$")
_HR_RE = re.compile(r"^\s{0,3}((-\s*){3,}|(\*\s*){3,}|(_\s*){3,})$")
_HTML_COMMENT_RE = re.compile(r"^\s{0,3}<!--.*-->\s*$")


def _norm(path: Path) -> Path:
    """Normalised absolute path without requiring existence."""
    return Path(os.path.normpath(str(Path(path).absolute())))


def _rel(path: Path, root: Path) -> str:
    try:
        return _norm(path).relative_to(_norm(root)).as_posix()
    except ValueError:
        return Path(path).as_posix()


def is_external(target: str) -> bool:
    return target.startswith("//") or bool(_EXTERNAL_RE.match(target))


def plain_text(md: str) -> str:
    """Inline Markdown reduced to its visible text (for slugs/titles)."""
    s = re.sub(r"!\[([^\]]*)\]\([^)]*\)", r"\1", md)
    s = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", s)
    s = re.sub(r"<[^>]+>", "", s)
    s = s.replace("`", "").replace("*", "")
    return s.strip()


def slugify_heading(heading: str) -> str:
    """GitHub-style anchor slug for one heading's text."""
    s = plain_text(heading).lower()
    s = re.sub(r"[^\w\s-]", "", s, flags=re.UNICODE)
    s = re.sub(r"\s", "-", s)
    return s


def _next_slug(base: str, seen: dict[str, int]) -> str:
    count = seen.get(base, 0)
    seen[base] = count + 1
    return base if count == 0 else f"{base}-{count}"


def parse_fenced_blocks(text: str) -> list[tuple[str, int, int, str]]:
    """(lang, start_line, end_line, content) for each fenced block."""
    lines = text.splitlines()
    blocks: list[tuple[str, int, int, str]] = []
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
        blocks.append((lang, start, end, "".join(ln + "\n" for ln in body)))
        i = j + 1
    return blocks


def _fenced_line_numbers(text: str) -> set[int]:
    out: set[int] = set()
    for _lang, start, end, _content in parse_fenced_blocks(text):
        out.update(range(start, end + 1))
    return out


def outside_fence_lines(text: str) -> list[tuple[int, str]]:
    """(1-based lineno, line) pairs for lines not inside any fence."""
    fenced = _fenced_line_numbers(text)
    return [(n, ln) for n, ln in enumerate(text.splitlines(), 1)
            if n not in fenced]


def heading_slugs(text: str) -> list[str]:
    """Anchor slugs of all headings outside fences (dupes get -1, -2...)."""
    slugs: list[str] = []
    seen: dict[str, int] = {}
    for _n, line in outside_fence_lines(text):
        m = _HEADING_RE.match(line)
        if m:
            slugs.append(_next_slug(slugify_heading(m.group(2)), seen))
    return slugs


def extract_title(text: str, fallback: str = "") -> str:
    """Visible text of the first H1 outside fences, else ``fallback``."""
    for _n, line in outside_fence_lines(text):
        m = _HEADING_RE.match(line)
        if m and len(m.group(1)) == 1:
            title = plain_text(m.group(2))
            if title:
                return title
    return fallback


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


# --------------------------------------------------------------------------
# link rewriting
# --------------------------------------------------------------------------


def rewrite_href(raw: str, *, source_path: Path, root: Path, out_dir: Path,
                 page_outputs: dict[Path, str]) -> str:
    """Map a source Markdown link target to the href used in the HTML.

    ``page_outputs`` maps normalised absolute source paths of converted
    pages to their flat output file name.  External and pure-anchor
    links are returned unchanged.
    """
    raw = raw.strip()
    if is_external(raw) or raw.startswith("#") or not raw:
        return raw
    path_part, _, frag = raw.partition("#")
    path_part = unquote(path_part.partition("?")[0])
    if not path_part:
        return raw
    target = _norm(Path(source_path).parent / path_part)
    suffix = f"#{frag}" if frag else ""
    if target in page_outputs:
        return f"{page_outputs[target]}{suffix}"
    rel = os.path.relpath(str(target), str(_norm(out_dir)))
    if path_part.endswith("/") and not rel.endswith("/"):
        rel += "/"
    return rel.replace(os.sep, "/") + suffix


# --------------------------------------------------------------------------
# inline rendering
# --------------------------------------------------------------------------

_CODE_RE = re.compile(r"(`+)(.+?)\1", re.DOTALL)
_INLINE_LINK_RE = re.compile(
    r"(!?)\[([^\]]*)\]\(\s*(<[^>]+>|[^()\s]+)(?:\s+[\"'][^\"']*[\"'])?\s*\)")
_AUTOLINK_RE = re.compile(r"<((?:[a-zA-Z][a-zA-Z0-9+.-]*:[^>\s]+))>")
_BOLD_RE = re.compile(r"\*\*(.+?)\*\*", re.DOTALL)
_ITALIC_RE = re.compile(r"\*([^*\n]+)\*")


def render_inline(text: str, rewrite) -> str:
    """Render the inline subset (code, links, bold, italic) to HTML.

    ``rewrite`` is a callable mapping a link target to its href.
    Everything else is HTML-escaped, so raw markup in the source can
    never inject tags into the output.
    """
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        m = _CODE_RE.match(text, i)
        if m:
            out.append(f"<code>{html.escape(m.group(2))}</code>")
            i = m.end()
            continue
        m = _INLINE_LINK_RE.match(text, i)
        if m:
            bang, inner, raw = m.group(1), m.group(2), m.group(3)
            if raw.startswith("<") and raw.endswith(">"):
                raw = raw[1:-1]
            href = html.escape(rewrite(raw), quote=True)
            if bang == "!":
                alt = html.escape(plain_text(inner), quote=True)
                out.append(f'<img alt="{alt}" src="{href}">')
            else:
                out.append(f'<a href="{href}">{render_inline(inner, rewrite)}</a>')
            i = m.end()
            continue
        m = _AUTOLINK_RE.match(text, i)
        if m:
            href = html.escape(m.group(1), quote=True)
            out.append(f'<a href="{href}">{html.escape(m.group(1))}</a>')
            i = m.end()
            continue
        m = _BOLD_RE.match(text, i)
        if m:
            out.append(f"<strong>{render_inline(m.group(1), rewrite)}</strong>")
            i = m.end()
            continue
        m = _ITALIC_RE.match(text, i)
        if m:
            out.append(f"<em>{render_inline(m.group(1), rewrite)}</em>")
            i = m.end()
            continue
        out.append(html.escape(text[i]))
        i += 1
    return "".join(out)


# --------------------------------------------------------------------------
# block rendering
# --------------------------------------------------------------------------


def _split_table_row(line: str) -> list[str]:
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not s.endswith("\\|"):
        s = s[:-1]
    return [cell.strip() for cell in s.replace("\\|", "|").split("|")]


def _is_table_separator(line: str) -> bool:
    if "|" not in line:
        return False
    cells = _split_table_row(line)
    return bool(cells) and all(re.fullmatch(r":?-{1,}:?", c) for c in cells)


def _render_table(header: list[str], rows: list[list[str]], inline) -> str:
    width = len(header)

    def cells(tag: str, row: list[str]) -> str:
        row = (row + [""] * width)[:width]
        return "".join(f"<{tag}>{inline(c)}</{tag}>" for c in row)

    parts = ["<table>", "<thead>",
             f"<tr>{cells('th', header)}</tr>", "</thead>"]
    if rows:
        parts.append("<tbody>")
        for row in rows:
            parts.append(f"<tr>{cells('td', row)}</tr>")
        parts.append("</tbody>")
    parts.append("</table>")
    return "\n".join(parts)


@dataclass
class _ListEntry:
    indent: int
    ordered: bool
    number: int
    text: str


def _render_list_level(entries: list[_ListEntry], pos: int, base_indent: int,
                       inline) -> tuple[str, int]:
    """Render one <ul>/<ol> level; return (html, next unconsumed index)."""
    if pos >= len(entries):
        return "", pos
    ordered = entries[pos].ordered
    start_number = entries[pos].number
    tag = "ol" if ordered else "ul"
    items: list[str] = []
    while pos < len(entries) and entries[pos].indent >= base_indent:
        entry = entries[pos]
        if entry.indent == base_indent and entry.ordered != ordered:
            break  # a different list kind follows; caller renders it next
        if entry.indent > base_indent and items:
            # nested entries belong to the previous item
            child_html, pos = _render_list_level(entries, pos,
                                                 entry.indent, inline)
            items[-1] = items[-1].replace("</li>", f"{child_html}</li>", 1) \
                if child_html else items[-1]
            continue
        if entry.indent > base_indent:
            break
        pos += 1
        children = ""
        while pos < len(entries) and entries[pos].indent > base_indent:
            child_html, new_pos = _render_list_level(
                entries, pos, entries[pos].indent, inline)
            if new_pos == pos:  # pragma: no cover - progress guard
                break
            pos = new_pos
            children += child_html
        items.append(f"<li>{inline(entry.text)}{children}</li>")
    if not items:
        return "", pos
    attr = f' start="{start_number}"' if ordered and start_number != 1 else ""
    return f"<{tag}{attr}>\n" + "\n".join(items) + f"\n</{tag}>", pos


def _starts_block(line: str) -> bool:
    """True if ``line`` begins a heading/fence/quote/list/hr/table."""
    if _FENCE_RE.match(line) or _HEADING_RE.match(line) or _HR_RE.match(line):
        return True
    if line.lstrip().startswith(">"):
        return True
    if _LIST_RE.match(line):
        return True
    return False


def render_markdown(text: str, *, source_path: Path, root: Path,
                    out_dir: Path, page_outputs: dict[Path, str] | None = None,
                    ) -> str:
    """Render the Markdown subset in ``text`` to an HTML body fragment.

    ``source_path`` is the (absolute) path of the source document, used
    to resolve relative links; ``page_outputs`` maps converted source
    paths to their output file names (see ``rewrite_href``).
    """
    if page_outputs is None:
        page_outputs = {}
    source_path = _norm(Path(source_path))

    def rewrite(raw: str) -> str:
        return rewrite_href(raw, source_path=source_path, root=Path(root),
                            out_dir=Path(out_dir), page_outputs=page_outputs)

    def inline(s: str) -> str:
        return render_inline(s, rewrite)

    lines = text.splitlines()
    seen_slugs: dict[str, int] = {}
    out: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        if not line.strip():
            i += 1
            continue
        # fenced code ---------------------------------------------------
        fence = _FENCE_RE.match(line)
        if fence:
            marker, info = fence.group(2), fence.group(3).strip()
            lang = info.split()[0].lower() if info else ""
            body: list[str] = []
            i += 1
            while i < len(lines):
                cm = _FENCE_RE.match(lines[i])
                if cm and cm.group(2)[0] == marker[0] \
                        and len(cm.group(2)) >= len(marker) \
                        and not cm.group(3).strip():
                    i += 1
                    break
                body.append(lines[i])
                i += 1
            code = html.escape("".join(ln + "\n" for ln in body))
            cls = ""
            if re.fullmatch(r"[a-z0-9_+.-]+", lang):
                cls = f' class="language-{lang}"'
            out.append(f"<pre><code{cls}>{code}</code></pre>")
            continue
        # heading -------------------------------------------------------
        m = _HEADING_RE.match(line)
        if m:
            level = len(m.group(1))
            slug = _next_slug(slugify_heading(m.group(2)), seen_slugs)
            out.append(f'<h{level} id="{slug}">{inline(m.group(2))}</h{level}>')
            i += 1
            continue
        # horizontal rule ------------------------------------------------
        if _HR_RE.match(line):
            out.append("<hr>")
            i += 1
            continue
        # HTML comment ---------------------------------------------------
        if _HTML_COMMENT_RE.match(line):
            i += 1
            continue
        # table ----------------------------------------------------------
        if "|" in line and i + 1 < len(lines) and _is_table_separator(lines[i + 1]):
            header = _split_table_row(line)
            i += 2
            rows: list[list[str]] = []
            while i < len(lines) and lines[i].strip() and "|" in lines[i]:
                rows.append(_split_table_row(lines[i]))
                i += 1
            out.append(_render_table(header, rows, inline))
            continue
        # blockquote -----------------------------------------------------
        if line.lstrip().startswith(">"):
            paras: list[list[str]] = [[]]
            while i < len(lines) and lines[i].lstrip().startswith(">"):
                content = lines[i].lstrip()[1:]
                if content.startswith(" "):
                    content = content[1:]
                if content.strip():
                    paras[-1].append(content.strip())
                elif paras[-1]:
                    paras.append([])
                i += 1
            inner = "\n".join(
                f"<p>{inline(' '.join(p))}</p>" for p in paras if p)
            out.append(f"<blockquote>\n{inner}\n</blockquote>")
            continue
        # list -----------------------------------------------------------
        lm = _LIST_RE.match(line)
        if lm:
            base_indent = len(lm.group(1).expandtabs(4))
            entries: list[_ListEntry] = []
            while i < len(lines):
                entry_match = _LIST_RE.match(lines[i])
                if entry_match:
                    indent = len(entry_match.group(1).expandtabs(4))
                    marker = entry_match.group(2)
                    ordered = marker[0].isdigit()
                    number = int(re.match(r"\d+", marker).group()) if ordered else 1
                    entries.append(_ListEntry(indent, ordered, number,
                                              entry_match.group(3).strip()))
                    i += 1
                    continue
                if not lines[i].strip():
                    # Blank: this list continues only if a same-kind list
                    # item at <= this indent follows; a different kind
                    # (ordered vs unordered) starts a new list block.
                    j = i + 1
                    while j < len(lines) and not lines[j].strip():
                        j += 1
                    following = _LIST_RE.match(lines[j]) if j < len(lines) else None
                    if following and entries and (
                            following.group(2)[0].isdigit()
                            == entries[0].ordered):
                        i = j
                        continue
                    # Different kind: collect it too so the renderer
                    # below emits both lists in one pass.
                    i = j
                    if following:
                        continue
                    break
                if entries and len(lines[i]) - len(lines[i].lstrip()) > base_indent:
                    entries[-1].text = (entries[-1].text + " "
                                        + lines[i].strip()).strip()
                    i += 1
                    continue
                break
            pos = 0
            while pos < len(entries):
                list_html, new_pos = _render_list_level(
                    entries, pos, entries[pos].indent, inline)
                if new_pos == pos:  # pragma: no cover - progress guard
                    break
                pos = new_pos
                if list_html:
                    out.append(list_html)
            continue
        # paragraph -------------------------------------------------------
        para: list[str] = []
        while i < len(lines) and lines[i].strip() \
                and not _starts_block(lines[i]) \
                and not _HTML_COMMENT_RE.match(lines[i]) \
                and not ("|" in lines[i] and i + 1 < len(lines)
                         and _is_table_separator(lines[i + 1])):
            para.append(lines[i].strip())
            i += 1
        if para:
            out.append(f"<p>{inline(' '.join(para))}</p>")
        else:  # pragma: no cover - defensive, blank lines handled above
            i += 1
    return "\n".join(out) + ("\n" if out else "")


# --------------------------------------------------------------------------
# page template
# --------------------------------------------------------------------------

_CSS = """\
body { font-family: system-ui, -apple-system, "Segoe UI", sans-serif; \
line-height: 1.6; max-width: 56rem; margin: 0 auto; padding: 1rem 1.25rem 3rem; \
color: #1a1a1a; background: #fff; }
nav { display: flex; flex-wrap: wrap; gap: 0.75rem; padding: 0.75rem 0; \
border-bottom: 1px solid #d8d8d8; margin-bottom: 1.5rem; }
nav a { color: #0645ad; text-decoration: none; }
nav a.active { font-weight: 700; color: #1a1a1a; }
a { color: #0645ad; }
code { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; \
font-size: 0.92em; background: #f2f2f2; padding: 0.1em 0.3em; border-radius: 3px; }
pre { background: #f6f6f6; padding: 0.9rem 1rem; overflow-x: auto; border-radius: 6px; }
pre code { background: transparent; padding: 0; }
blockquote { border-left: 3px solid #c8c8c8; margin-left: 0; \
padding-left: 1rem; color: #444; }
table { border-collapse: collapse; margin: 1rem 0; }
th, td { border: 1px solid #c8c8c8; padding: 0.35rem 0.6rem; text-align: left; }
footer { border-top: 1px solid #d8d8d8; margin-top: 2.5rem; padding-top: 0.75rem; \
font-size: 0.88em; color: #666; }"""


def render_page(title: str, body: str, *, nav_items: list[tuple[str, str]],
                current_output: str, source_rel: str) -> str:
    """Wrap a body fragment in a complete, self-contained HTML page."""
    nav = "\n".join(
        '<a href="{href}"{active}>{label}</a>'.format(
            href=html.escape(href, quote=True),
            active=' class="active" aria-current="page"'
            if href == current_output else "",
            label=html.escape(label))
        for href, label in nav_items)
    return (
        "<!DOCTYPE html>\n"
        '<html lang="en">\n'
        "<head>\n"
        '<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>{html.escape(title)}</title>\n"
        f"<style>\n{_CSS}\n</style>\n"
        "</head>\n"
        "<body>\n"
        f"<header>\n<nav>\n{nav}\n</nav>\n</header>\n"
        "<main>\n"
        f"{body}"
        "</main>\n"
        f"<footer>Generated by <code>tools/build_site.py</code> "
        f"(stdlib only) from <code>{html.escape(source_rel)}</code>.</footer>\n"
        "</body>\n"
        "</html>\n"
    )


# --------------------------------------------------------------------------
# verification
# --------------------------------------------------------------------------


def _verify_source_links(root: Path, sources: list[tuple[PageSpec, Path, str]],
                         slug_cache: dict[Path, set[str]],
                         counts: dict) -> list[str]:
    problems: list[str] = []

    def slugs_for(path: Path) -> set[str]:
        key = _norm(path)
        if key not in slug_cache:
            slug_cache[key] = set(heading_slugs(
                Path(key).read_text(encoding="utf-8")))
        return slug_cache[key]

    for _spec, source_path, text in sources:
        rel = _rel(source_path, root)
        for link in extract_links(text):
            raw = link.target
            if is_external(raw):
                counts["external_links_skipped"] += 1
                continue
            counts["links_checked"] += 1
            path_part, _, frag = raw.partition("#")
            path_part = unquote(path_part.partition("?")[0])
            if path_part:
                target = _norm(Path(source_path).parent / path_part)
                if not target.exists():
                    problems.append(
                        f"{rel}:{link.line}: broken link '{raw}' "
                        f"(target does not exist)")
                    continue
            else:
                target = _norm(source_path)
            if frag and target.is_file() and target.suffix == ".md":
                counts["anchors_checked"] += 1
                if unquote(frag) not in slugs_for(target):
                    problems.append(
                        f"{rel}:{link.line}: broken anchor '#{frag}' "
                        f"in '{raw}'")
    return problems


_HREF_RE = re.compile(r'href="([^"]*)"')
_ID_RE = re.compile(r'id="([^"]*)"')
_EXTERNAL_RESOURCE_RE = re.compile(
    r"<(script|link|iframe|source)\b[^>]*\b(?:src|href)\s*=\s*\"(https?:)?//",
    re.IGNORECASE)


def verify_generated_site(out_dir: Path, page_files: list[Path],
                          counts: dict) -> list[str]:
    """Check internal hrefs/anchors in the written HTML pages."""
    problems: list[str] = []
    seen_problems: set[str] = set()
    id_cache: dict[Path, set[str]] = {}

    def ids_for(path: Path) -> set[str]:
        key = _norm(path)
        if key not in id_cache:
            id_cache[key] = set(_ID_RE.findall(
                Path(key).read_text(encoding="utf-8")))
        return id_cache[key]

    def add(problem: str) -> None:
        if problem not in seen_problems:
            seen_problems.add(problem)
            problems.append(problem)

    for page_file in page_files:
        rel = Path(page_file).name
        text = Path(page_file).read_text(encoding="utf-8")
        for m in _EXTERNAL_RESOURCE_RE.finditer(text):
            add(f"{rel}: external resource <{m.group(1).lower()}> "
                f"(generated pages must have no external dependencies)")
        own_ids = ids_for(page_file)
        for href in _HREF_RE.findall(text):
            if is_external(href):
                counts["external_links_skipped"] += 1
                continue
            counts["html_links_checked"] += 1
            if href.startswith("#"):
                frag = unquote(href[1:])
                if frag and frag not in own_ids:
                    add(f"{rel}: broken anchor '#{frag}'")
                continue
            path_part, _, frag = href.partition("#")
            path_part = unquote(path_part.partition("?")[0])
            if not path_part:
                continue
            target = _norm(Path(page_file).parent / path_part)
            if not target.exists():
                add(f"{rel}: broken link '{href}' (target does not exist)")
                continue
            if frag and target.is_file() and target.suffix == ".html":
                counts["anchors_checked"] += 1
                if unquote(frag) not in ids_for(target):
                    add(f"{rel}: broken anchor '#{frag}' in '{href}'")
    return problems


# --------------------------------------------------------------------------
# build
# --------------------------------------------------------------------------


def build_site(root: Path, out_dir: Path | None = None,
               pages: tuple[PageSpec, ...] | None = None) -> BuildReport:
    """Build the site under ``root``; return a report (never raises
    for missing sources or broken links -- those become problems)."""
    root = _norm(Path(root))
    if out_dir is None:
        out = root / "dist" / "site"
    else:
        out_path = Path(out_dir)
        out = _norm(out_path if out_path.is_absolute() else root / out_path)
    specs = tuple(pages) if pages is not None else DEFAULT_PAGES
    page_outputs: dict[Path, str] = {
        _norm(root / spec.source): spec.output for spec in specs
    }
    counts = {
        "pages": 0, "sources_checked": 0, "links_checked": 0,
        "html_links_checked": 0, "anchors_checked": 0,
        "external_links_skipped": 0,
    }
    problems: list[str] = []
    sources: list[tuple[PageSpec, Path, str]] = []
    titles: dict[str, str] = {}
    for spec in specs:
        source_path = _norm(root / spec.source)
        if not source_path.is_file():
            problems.append(f"{spec.source}: source not found")
            continue
        text = source_path.read_text(encoding="utf-8")
        sources.append((spec, source_path, text))
        titles[spec.output] = extract_title(
            text, fallback=Path(spec.output).stem)
    counts["sources_checked"] = len(sources)

    # 1. verify the source Markdown links
    problems.extend(_verify_source_links(root, sources, {}, counts))

    # 2. render + write the pages
    nav_items = [(spec.output, titles.get(spec.output, spec.output))
                 for spec, _path, _text in sources]
    page_infos: list[dict] = []
    written: list[Path] = []
    out.mkdir(parents=True, exist_ok=True)
    for spec, source_path, text in sources:
        body = render_markdown(text, source_path=source_path, root=root,
                               out_dir=out, page_outputs=page_outputs)
        page_html = render_page(
            titles[spec.output], body, nav_items=nav_items,
            current_output=spec.output, source_rel=spec.source)
        target = out / spec.output
        target.write_text(page_html, encoding="utf-8")
        written.append(target)
        page_infos.append({
            "source": spec.source,
            "output": spec.output,
            "title": titles[spec.output],
            "bytes": target.stat().st_size,
        })
    counts["pages"] = len(page_infos)

    # 3. verify the generated site's internal links
    if written:
        problems.extend(verify_generated_site(out, written, counts))

    return BuildReport(root=root, out_dir=out, pages=page_infos,
                       problems=problems, counts=counts)


# --------------------------------------------------------------------------
# reporting / CLI
# --------------------------------------------------------------------------


def format_text(report: BuildReport) -> str:
    c = report.counts
    lines = [
        f"root={report.root}",
        f"out={report.out_dir}",
        f"pages={c.get('pages', 0)} sources_checked={c.get('sources_checked', 0)} "
        f"links_checked={c.get('links_checked', 0)} "
        f"html_links_checked={c.get('html_links_checked', 0)} "
        f"anchors_checked={c.get('anchors_checked', 0)} "
        f"external_links_skipped={c.get('external_links_skipped', 0)}",
    ]
    for page in report.pages:
        lines.append(
            f"page {page['output']} source={page['source']} "
            f"title={page['title']!r} bytes={page['bytes']}")
    if report.problems:
        lines.append("problems:")
        lines.extend(f"  {p}" for p in report.problems)
    lines.append(f"ok={'yes' if report.ok else 'no'} "
                 f"problems={len(report.problems)}")
    return "\n".join(lines) + "\n"


def format_json(report: BuildReport) -> str:
    payload = {
        "root": str(report.root),
        "out": str(report.out_dir),
        "ok": report.ok,
        "counts": report.counts,
        "pages": report.pages,
        "problems": report.problems,
    }
    return json.dumps(payload, indent=2, sort_keys=True) + "\n"


def _default_root() -> Path:
    here = Path(__file__).resolve().parent.parent
    if (here / "README.md").is_file():
        return here
    return Path.cwd().resolve()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Build the Nova docs site (README.md, docs/book.md, "
                    "docs/reference.md) as static HTML under dist/site/, "
                    "verifying every internal link. Stdlib only, no "
                    "external dependencies in the output.")
    ap.add_argument("--root", type=Path, default=None,
                    help="repo root (default: parent of tools/)")
    ap.add_argument("--out", type=Path, default=None,
                    help="output directory (default: ROOT/dist/site; "
                         "relative paths are resolved against --root)")
    ap.add_argument("--json", action="store_true",
                    help="emit the report as JSON")
    args = ap.parse_args(argv)

    root = args.root.resolve() if args.root else _default_root()
    report = build_site(root, args.out)
    sys.stdout.write(format_json(report) if args.json else format_text(report))
    return 0 if report.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())

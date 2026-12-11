#!/usr/bin/env python3
"""Generate disguise variants of Nova conformance fixtures.

Materialises semantics-preserving rewrites of fixtures (by default the
``conformance/legal/*.nova`` corpus) under ``conformance/disguised/``,
one file per (fixture, variant), plus a hash-chained manifest
(``conformance/disguised/manifest.json``).  This is the on-disk
counterpart of the runner-side disguise transforms in
``src/nova_conformance/normalize.py`` (spec/CONFORMANCE.md CR-7):
the disguise gate requires the (verdict, primary_code) pair to be
invariant under every variant, so a variant that cannot be *proved*
to preserve the fixture's ``// EXPECT:`` contract through the real
manifest parser (``nova_conformance.manifest.parse_expectation``)
is never emitted.

Variants (default set):

  * ``ws``          -- comments stripped from the body and horizontal
                       whitespace runs outside literals collapsed to one
                       space (CR-7 ``ws``).
  * ``comments``    -- ``//`` comments stripped from the body.
  * ``blank``       -- leading blank lines added (CR-7); the file
                       still ends with exactly one LF, the canonical
                       EOF discipline ``tools/nova_fmt.py`` enforces.
  * ``rename``      -- conservative whole-file alpha-renaming of
                       ``let``-bound locals and top-level non-``main``
                       functions (see ``rename_identifiers``).
  * ``rename-file`` -- identical bytes under a ``disguise-`` filename
                       (CR-7: the path must not matter).

Also accepted: ``bom`` and ``crlf`` (byte-level, as in CR-7).

The leading comment block is the fixture's machine-readable contract
(``EXPECT:`` verdict/primary, ``CL-<n>``, invariants, ``expect-output:``
golden lines, ``UnknownHeap`` audit pin).  It is therefore preserved
*verbatim* by every text transform -- stripping it (as the runner's
in-memory ``comments``/``ws`` transforms do for candidate runs, where
no manifest re-parse happens) would destroy the very expectation this
tool verifies.  Only the body after the header is rewritten, and
string/char literal contents are never altered.

Verification (fail-closed): every generated variant is re-parsed with
``parse_expectation`` and must reproduce the source fixture's full
expectation -- verdict, primary_code, level, invariants, output_lines,
panic flag and audit -- and must keep the source's literal segments
byte-for-byte.  A failing variant is dropped, reported, and makes the
run exit 1; a source fixture whose own header does not parse makes
the run exit 2.

Manifest: canonical JSON (sorted keys, compact separators, trailing
LF -- same bytes discipline as ``conformance/manifest.json``), no
wall-clock fields, entries sorted by path.  Chain:

    GENESIS  = sha256("nova-disguised-manifest/1\\n")
    digest_i = sha256(bytes(digest_{i-1}) || canonical(entry_i))

The manifest is UNSIGNED by default ("signed-ish"): the sha256 chain
gives integrity, not authenticity.  Pass ``--key-file`` (or set the
``NOVA_DISGUISED_KEY`` env var / ``--key-env``) to attach an
HMAC-SHA256 signature over ``"nova-disguised-manifest/1\\n<head>\\n<count>\\n"``
in the same style as the conformance manifest.  No key material is
ever committed by this tool; a signature made with a dev key is
unauthenticated -- see the manifest's ``signature_note``.

``conformance/disguised/`` is generated output with its own manifest;
``nova_conformance.manifest`` excludes that subtree when scanning the
source corpus, so materialised variants are never mistaken for new
fixtures.

Usage:
    python3 tools/disguise_gen.py [--root DIR] [--out DIR]
                                  [--kind legal|illegal|all]
                                  [--variants ws,comments,...]
                                  [--force] [--dry-run] [--list] [--json]
    python3 tools/disguise_gen.py --verify [--key-file K]
                                  [--require-signature]

Exit status: 0 ok, 1 verification/variant failure, 2 corpus/usage/IO
error, 3 signing failure (verify mode).  Stdlib only, plus the repo's
own ``nova_conformance`` package from ``src/`` (located relative to
``--root`` or to this file; no ``PYTHONPATH`` setup needed).
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import re
import sys
from pathlib import Path

FORMAT = "nova-disguised-manifest/1"
VERSION = 1
GENESIS = hashlib.sha256(b"nova-disguised-manifest/1\n").hexdigest()
GENERATOR = "tools/disguise_gen.py"
DEFAULT_VARIANTS = ["ws", "comments", "blank", "rename", "rename-file"]
SUPPORTED_VARIANTS = ("ws", "comments", "blank", "rename", "rename-file",
                      "bom", "crlf")
SIGNATURE_NOTE = (
    "UNSIGNED by default: dev manifest protected only by its sha256 "
    "chain (integrity, not authenticity). No key material is committed "
    "by tools/disguise_gen.py; pass --key-file/--key-env to attach an "
    "HMAC-SHA256 signature over the chain head. A signature made with "
    "a dev/default key is unauthenticated.")
DEFAULT_MANIFEST_NAME = "manifest.json"

# --------------------------------------------------------------------------
# nova_conformance imports (lazy; src/ located from --root or this file)

_MANIFEST = None
_NORMALIZE = None


def _load_conformance(root: Path | None = None):
    global _MANIFEST, _NORMALIZE
    if _MANIFEST is not None:
        return _MANIFEST, _NORMALIZE
    candidates = []
    if root is not None:
        candidates.append(Path(root) / "src")
    candidates.append(Path(__file__).resolve().parent.parent / "src")
    for cand in candidates:
        if cand.is_dir() and str(cand) not in sys.path:
            sys.path.insert(0, str(cand))
    try:
        from nova_conformance import manifest as man
        from nova_conformance import normalize as nor
    except Exception as e:  # fail closed: verification needs the parser
        raise RuntimeError(
            f"cannot import nova_conformance from src/ under "
            f"{[str(c) for c in candidates]}: {e}") from e
    _MANIFEST, _NORMALIZE = man, nor
    return man, nor


def canonical_bytes(obj) -> bytes:
    return (json.dumps(obj, sort_keys=True, separators=(",", ":"),
                       ensure_ascii=False) + "\n").encode("utf-8")


def signature_value(head: str, count: int, key: bytes) -> str:
    msg = f"nova-disguised-manifest/1\n{head}\n{count}\n".encode()
    return hmac.new(key, msg, hashlib.sha256).hexdigest()


def compute_chain(entries: list[dict]) -> str:
    """Set each entry['digest'] in place; return the chain head."""
    prev = GENESIS
    for entry in entries:
        core = {k: v for k, v in entry.items() if k != "digest"}
        prev = hashlib.sha256(
            bytes.fromhex(prev) + canonical_bytes(core)).hexdigest()
        entry["digest"] = prev
    return prev


# --------------------------------------------------------------------------
# header split / masking / identifier rename

def split_header(text: str) -> tuple[str, str]:
    """Split source into (leading-comment header, body).

    Mirrors ``manifest._leading_comments``: blank lines and ``//``
    lines belong to the header; the first other line starts the body.
    Either part may be empty.
    """
    lines = text.splitlines(True)
    idx = 0
    for i, line in enumerate(lines):
        s = line.strip()
        if s.startswith("//") or s == "":
            idx = i + 1
        else:
            break
    else:
        idx = len(lines)
    return "".join(lines[:idx]), "".join(lines[idx:])


def mask_code(text: str) -> str:
    """Blank literal and comment contents, preserving length/newlines.

    Same masking discipline as ``tools/nova_fmt.py``: the result has
    exactly the input's length, so identifier offsets found in the
    mask apply directly to the original text.  String interpolation
    holes are masked too (conservative: identifiers only ever appear
    in real code here).
    """
    out: list[str] = []
    i, n = 0, len(text)
    state = "code"  # code | line | block | str | char
    while i < n:
        c = text[i]
        two = text[i:i + 2]
        if state == "line":
            out.append(c if c == "\n" else " ")
            if c == "\n":
                state = "code"
            i += 1
        elif state == "block":
            if two == "*/":
                out.append("  ")
                i += 2
                state = "code"
            else:
                out.append(c if c == "\n" else " ")
                i += 1
        elif state in ("str", "char"):
            quote = '"' if state == "str" else "'"
            out.append(" ")
            i += 1
            if c == "\\" and i < n:
                out.append(" " if text[i] != "\n" else "\n")
                i += 1
            elif c == quote:
                state = "code"
            elif c == "\n":
                state = "code"  # unterminated literal: resync at EOL
        else:  # code
            if two == "//":
                out.append("  ")
                i += 2
                state = "line"
            elif two == "/*":
                out.append("  ")
                i += 2
                state = "block"
            elif c == '"':
                out.append(" ")
                i += 1
                state = "str"
            elif c == "'":
                out.append(" ")
                i += 1
                state = "char"
            else:
                out.append(c)
                i += 1
    return "".join(out)


_KEYWORDS = frozenset("""
    let mut fn pub if else while for match return break continue struct
    enum trait impl use type const true false self Self super crate mod in
    as where defer scope spawn select shield fail comptime async await move
    ref inout when and or not loop dyn abstract override final virtual
""".split())
_TYPE_NAMES = frozenset("""
    i8 i16 i32 i64 i128 u8 u16 u32 u64 u128 f16 f32 f64 bool str String
    char byte bytes u8s
""".split())
_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_LET_RE = re.compile(r"\blet\s+(?:mut\s+)?([a-z_][A-Za-z0-9_]*)")
_FN_RE = re.compile(r"\bfn\s+([a-z_][A-Za-z0-9_]*)")


def _prev_nonws(s: str, i: int) -> str:
    j = i - 1
    while j >= 0 and s[j] in " \t\r\n":
        j -= 1
    return s[j] if j >= 0 else ""


def _next_nonws(s: str, i: int) -> tuple[str, int]:
    j = i
    while j < len(s) and s[j] in " \t\r\n":
        j += 1
    return (s[j] if j < len(s) else ""), j


def _brace_depths(masked: str) -> list[int]:
    """depth[i] = brace depth just before offset i (masked text)."""
    depths = [0] * (len(masked) + 1)
    d = 0
    for i, c in enumerate(masked):
        depths[i] = d
        if c == "{":
            d += 1
        elif c == "}" and d > 0:
            d -= 1
    depths[len(masked)] = d
    return depths


def rename_identifiers(body: str) -> tuple[str, dict[str, str]]:
    """Conservatively alpha-rename local bindings in a fixture body.

    Candidates: ``let``/``let mut`` names (exactly one declaration)
    and top-level ``fn`` names other than ``main`` (exactly one
    declaration at brace depth 0, no same-named method declaration,
    and only in files that define ``fn main`` -- slices without a
    ``main`` use a lone entry ``fn`` by harness convention, and
    renaming the entry point would break a real candidate).  A candidate is rejected when any occurrence is a
    field/label/struct-key position (preceded by ``.``, or followed
    by a lone ``:`` other than its own ``let`` type ascription, or a
    shorthand ``{name}``/``,name,`` field position), when the name is
    a keyword/type, when it appears inside a string/char literal
    (interpolation hole), or when a ``let`` name is used before its
    declaration.  Renames apply only to non-dotted occurrences and
    the replacement (``<name>_disguised``, suffixed on collision) is
    guaranteed absent from the body, so shadowing structure is
    preserved.  Returns (new_body, {old: new}).
    """
    masked = mask_code(body)
    if len(masked) != len(body):
        raise ValueError("mask_code length drift (internal error)")
    _man, nor = _load_conformance()
    lit_texts = nor.literal_segments(body)
    idents = [(m.group(), m.start(), m.end())
              for m in _IDENT_RE.finditer(masked)]
    by_name: dict[str, list[tuple[int, int]]] = {}
    for name, a, b in idents:
        by_name.setdefault(name, []).append((a, b))
    depths = _brace_depths(masked)

    let_decls: dict[str, list[tuple[int, int, int]]] = {}
    for m in _LET_RE.finditer(masked):
        let_decls.setdefault(m.group(1), []).append(
            (m.start(), m.start(1), m.end(1)))
    fn_decls: dict[str, list[tuple[int, int, int]]] = {}
    fn_total: dict[str, int] = {}
    for m in _FN_RE.finditer(masked):
        fn_total[m.group(1)] = fn_total.get(m.group(1), 0) + 1
        if depths[m.start()] == 0:
            fn_decls.setdefault(m.group(1), []).append(
                (m.start(), m.start(1), m.end(1)))
    # Slices without fn main use a lone entry fn (run/total/...) by
    # harness convention; renaming the entry would break a real
    # candidate even though the EXPECT header still parses.  Only
    # rename functions in files that define main, and never when a
    # same-named fn also exists at depth > 0 (trait/impl method).
    has_main = "main" in fn_decls
    if not has_main:
        fn_decls = {}

    def reject(name, decls, is_fn) -> bool:
        if name in _KEYWORDS or name in _TYPE_NAMES or name == "main":
            return True
        if is_fn and fn_total.get(name, 0) != len(decls):
            return True  # same-named method decl elsewhere: never rename
        if name.startswith("_") or len(decls) != 1:
            return True
        if any(re.search(rf"\b{re.escape(name)}\b", lit)
               for lit in lit_texts):
            return True
        decl_span = {(a, b) for _s, a, b in decls}
        decl_at = decls[0][0]
        for a, b in by_name.get(name, []):
            prev = _prev_nonws(masked, a)
            nxt, npos = _next_nonws(masked, b)
            is_decl = (a, b) in decl_span
            if prev == ".":
                if is_fn:
                    return True  # dotted call: method, never rename
                continue
            if not is_decl:
                if not is_fn and a < decl_at:
                    return True  # use before let-declaration
                if nxt == ":" and masked[npos + 1:npos + 2] != ":":
                    return True  # label / struct key / pattern ascription
                if prev in "{," and nxt in ",}":
                    return True  # shorthand field init / pattern field
        return False

    renames: dict[str, str] = {}
    taken = set(by_name)
    spans: list[tuple[int, int, str]] = []
    plan = ([(n, d, False) for n, d in let_decls.items()]
            + [(n, d, True) for n, d in fn_decls.items()])
    for name, decls, is_fn in sorted(plan, key=lambda t: t[0]):
        if reject(name, decls, is_fn):
            continue
        new = f"{name}_disguised"
        k = 2
        while new in taken or new in renames.values():
            new = f"{name}_disguised_{k}"
            k += 1
        renames[name] = new
        for a, b in by_name.get(name, []):
            if _prev_nonws(masked, a) == ".":
                continue
            spans.append((a, b, new))
    if not spans:
        return body, {}
    out = body
    for a, b, new in sorted(spans, reverse=True):
        out = out[:a] + new + out[b:]
    return out, renames


# --------------------------------------------------------------------------
# variant transforms

def _ensure_final_lf(text: str) -> str:
    return text.rstrip("\n") + "\n" if text.strip("\n") else text


def apply_variant(name: str, text: str, raw: bytes) -> tuple[bytes, dict]:
    """Apply one variant to fixture (text, raw bytes).

    ``text`` is the BOM-stripped source.  Returns (bytes, renames);
    renames is {} except for ``rename``.  Header preserved verbatim
    for every text variant (see module docstring).
    """
    _man, nor = _load_conformance()
    if name in ("bom", "crlf"):
        return nor.disguise_bytes(name, raw), {}
    if name == "rename-file":
        return raw, {}
    header, body = split_header(text)
    sep = header if (not header or header.endswith("\n")) else header + "\n"
    renamed: dict[str, str] = {}
    if name == "ws":
        new_body = _ensure_final_lf(nor.collapse_ws(body)) if body else ""
    elif name == "comments":
        stripped = nor.strip_comments(body)
        stripped = "\n".join(ln.rstrip(" \t")
                             for ln in stripped.split("\n"))
        new_body = _ensure_final_lf(stripped) if body else ""
    elif name == "blank":
        # Leading blank lines are the disguise; EOF must end with
        # exactly one LF.  A trailing blank line ("\n\n" at EOF) is
        # stripped by nova_fmt.format_text, so materialised blank
        # variants would never be formatter fixed points.
        core = text.strip("\n")
        if not core.strip("\n"):
            return b"\n", {}
        return (("\n\n" + core + "\n").encode("utf-8")), {}
    elif name == "rename":
        new_body, renamed = rename_identifiers(body)
        new_body = _ensure_final_lf(new_body) if new_body else ""
    else:
        raise ValueError(f"unknown disguise variant: {name}")
    return (sep + new_body).encode("utf-8"), renamed


def expectation_snapshot(exp) -> dict:
    return {
        "verdict": exp.verdict,
        "primary_code": exp.primary_code,
        "level": exp.level,
        "invariants": list(exp.invariants),
        "output_lines": (list(exp.output_lines)
                         if exp.output_lines is not None else None),
        "panic": bool(exp.panic),
        "audit": exp.audit,
    }


def verify_variant(source_text: str, source_exp, variant_bytes: bytes,
                   kind_dir: str) -> list[str]:
    """Re-parse a variant with the manifest parser; [] = preserved."""
    man, nor = _load_conformance()
    try:
        vtext = variant_bytes.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        return [f"variant is not valid UTF-8: {e}"]
    try:
        vexp = man.parse_expectation(vtext, kind_dir)
    except (ValueError, UnicodeDecodeError) as e:
        return [f"variant header no longer parses: {e}"]
    errors = []
    want, got = (expectation_snapshot(source_exp),
                 expectation_snapshot(vexp))
    for key in want:
        if want[key] != got[key]:
            errors.append(f"EXPECT drift on {key}: source {want[key]!r} "
                          f"vs variant {got[key]!r}")
    if nor.literal_segments(vtext) != nor.literal_segments(source_text):
        errors.append("literal segments changed")
    return errors


# --------------------------------------------------------------------------
# corpus scan / entry building

def _kinds(kind_arg: str) -> list[str]:
    return ["legal", "illegal"] if kind_arg == "all" else [kind_arg]


def _variant_filename(stem: str, variant: str) -> str:
    if variant == "rename-file":
        return f"disguise-{stem}.nova"
    return f"{stem}--{variant}.nova"


def build_plan(root: Path, kinds: list[str], variants: list[str]):
    """Scan sources; return (entries_without_digest, report, errors).

    Pure: writes nothing.  Entries carry ``_bytes`` payloads stripped
    by the caller before manifest serialisation.
    """
    man, nor = _load_conformance(root)
    root = Path(root).resolve()
    entries: list[dict] = []
    failures: list[str] = []
    sources_scanned = sources_ok = 0
    per_variant = {v: {"planned": 0, "emitted": 0, "failed": 0,
                       "renamed_fixtures": 0} for v in variants}
    renamed_total = 0
    for kind in kinds:
        cdir = root / "conformance" / kind
        files = (sorted(cdir.glob("*.nova")) if cdir.is_dir() else [])
        for path in files:
            sources_scanned += 1
            rel = path.relative_to(root).as_posix()
            raw = path.read_bytes()
            try:
                text = raw.decode("utf-8-sig")
                exp = man.parse_expectation(text, kind)
            except (UnicodeDecodeError, ValueError) as e:
                failures.append(f"{rel}: source header does not parse: {e}")
                continue
            if kind == "legal" and exp.verdict == "illegal":
                failures.append(f"{rel}: EXPECT illegal inside legal/")
                continue
            if kind == "illegal" and exp.verdict != "illegal":
                failures.append(f"{rel}: EXPECT {exp.verdict} inside illegal/")
                continue
            sources_ok += 1
            snap = expectation_snapshot(exp)
            for vname in variants:
                per_variant[vname]["planned"] += 1
                try:
                    data, renamed = apply_variant(vname, text, raw)
                except Exception as e:
                    per_variant[vname]["failed"] += 1
                    failures.append(f"{rel} [{vname}]: transform failed: {e}")
                    continue
                verrs = verify_variant(text, exp, data, kind)
                if verrs:
                    per_variant[vname]["failed"] += 1
                    failures.append(f"{rel} [{vname}]: "
                                    + "; ".join(verrs))
                    continue
                per_variant[vname]["emitted"] += 1
                if renamed:
                    per_variant[vname]["renamed_fixtures"] += 1
                    renamed_total += len(renamed)
                fname = _variant_filename(path.stem, vname)
                entries.append({
                    "id": f"{path.stem}--{vname}",
                    "source_id": path.stem,
                    "source_path": rel,
                    "source_sha256": hashlib.sha256(raw).hexdigest(),
                    "kind": kind,
                    "variant": vname,
                    "file": f"{kind}/{fname}",
                    "path": f"conformance/disguised/{kind}/{fname}",
                    "sha256": hashlib.sha256(data).hexdigest(),
                    "expect": {
                        "verdict": snap["verdict"],
                        "primary_code": snap["primary_code"],
                        "level": snap["level"],
                        "invariants": snap["invariants"],
                    },
                    "panic": snap["panic"],
                    "audit": snap["audit"],
                    "renamed": renamed,
                    "verified": True,
                    "_bytes": data,
                })
    entries.sort(key=lambda e: e["path"])
    report = {
        "sources_scanned": sources_scanned,
        "sources_ok": sources_ok,
        "sources_failed": sources_scanned - sources_ok,
        "variants": per_variant,
        "planned": sum(v["planned"] for v in per_variant.values()),
        "emitted": sum(v["emitted"] for v in per_variant.values()),
        "failed_variants": sum(v["failed"] for v in per_variant.values()),
        "renamed_identifiers": renamed_total,
        "failures": failures,
    }
    return entries, report


def _public_entries(entries: list[dict]) -> list[dict]:
    return [{k: v for k, v in e.items() if not k.startswith("_")}
            for e in entries]


def _manifest_dict(entries: list[dict], kinds: list[str],
                   variants: list[str], source_count: int,
                   key: bytes | None, key_id: str) -> dict:
    pub = _public_entries(entries)
    head = compute_chain(pub)
    signed = None
    if key:
        signed = {"alg": "hmac-sha256", "key_id": key_id,
                  "value": signature_value(head, len(pub), key)}
    return {
        "format": FORMAT,
        "version": VERSION,
        "generator": GENERATOR,
        "kinds": list(kinds),
        "variants": list(variants),
        "source_count": source_count,
        "entries": pub,
        "chain": {"head": head, "count": len(pub), "genesis": GENESIS},
        "signature": signed,
        "signature_note": SIGNATURE_NOTE,
    }


# --------------------------------------------------------------------------
# generate / verify

def _managed_files(out_dir: Path) -> list[Path]:
    """Files a previous manifest under out_dir claims (bounded cleanup)."""
    mpath = out_dir / DEFAULT_MANIFEST_NAME
    got: list[Path] = []
    if mpath.is_file():
        try:
            old = json.loads(mpath.read_bytes().decode("utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return got
        for e in old.get("entries", []):
            rel = e.get("file", "")
            if rel and ".." not in Path(rel).parts:
                got.append(out_dir / rel)
    return got


def generate(root: Path, out_dir: Path, *, kinds: list[str],
             variants: list[str], force: bool = False,
             key: bytes | None = None, key_id: str = "dev") -> dict:
    """Generate + write variants and manifest.  Returns report dict.

    Raises FileExistsError when out_dir already holds generated files
    and ``force`` is false.  With ``force``, only files recorded in
    the previous manifest (or this run's targets) are removed/overwritten.
    """
    root = Path(root).resolve()
    out_dir = Path(out_dir).resolve()
    entries, report = build_plan(root, kinds, variants)
    if report["sources_failed"]:
        report["manifest"] = None
        report["chain"] = {"head": None, "count": 0}
        report["signature"] = "unsigned"
        report["entries"] = []
        return report
    manifest_path = out_dir / DEFAULT_MANIFEST_NAME
    existing = [p for p in _managed_files(out_dir) if p.is_file()]
    targets = [out_dir / e["file"] for e in entries]
    clashes = [p for p in targets if p.is_file()]
    if manifest_path.is_file() or clashes:
        if not force:
            raise FileExistsError(
                f"{out_dir} already holds generated disguised files "
                f"(use --force to regenerate)")
    if force:
        for p in existing + clashes:
            try:
                p.unlink()
            except FileNotFoundError:
                pass
    out_dir.mkdir(parents=True, exist_ok=True)
    for e in entries:
        dest = out_dir / e["file"]
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(e["_bytes"])
    manifest = _manifest_dict(entries, kinds, variants,
                              report["sources_ok"], key, key_id)
    manifest_path.write_bytes(canonical_bytes(manifest))
    report["manifest"] = manifest_path.as_posix()
    report["chain"] = dict(manifest["chain"])
    report["signature"] = (f"signed key_id={key_id}" if key else "unsigned")
    report["entries"] = manifest["entries"]
    return report


def verify_generated(root: Path, out_dir: Path, *,
                     key: bytes | None = None,
                     require_signature: bool = False) -> tuple[list[str], dict]:
    """Verify an emitted disguised tree.  Returns (errors, report)."""
    man, _nor = _load_conformance(root)
    root = Path(root).resolve()
    out_dir = Path(out_dir).resolve()
    errors: list[str] = []
    mpath = out_dir / DEFAULT_MANIFEST_NAME
    report = {"entries": 0, "chain": {"head": None, "count": 0},
              "signature": "unsigned", "sources": 0}
    if not mpath.is_file():
        return [f"manifest missing: {mpath}"], report
    try:
        manifest = json.loads(mpath.read_bytes().decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        return [f"{mpath}: manifest is not valid JSON: {e}"], report
    if manifest.get("format") != FORMAT:
        errors.append(f"format must be {FORMAT!r}")
        return errors, report
    if manifest.get("version") != VERSION:
        errors.append(f"version must be {VERSION}")
    entries = manifest.get("entries")
    if not isinstance(entries, list):
        errors.append("entries must be a list")
        return errors, report
    paths = [e.get("path", "") for e in entries]
    if paths != sorted(paths):
        errors.append("entries are not sorted by path")
    if len(set(paths)) != len(paths):
        errors.append("duplicate entry path")

    prev = GENESIS
    for entry in entries:
        core = {k: v for k, v in entry.items() if k != "digest"}
        want = hashlib.sha256(
            bytes.fromhex(prev) + canonical_bytes(core)).hexdigest()
        if entry.get("digest") != want:
            errors.append(f"{entry.get('id')}: chain digest mismatch")
            break
        prev = want
    chain = manifest.get("chain", {})
    if chain.get("head") != prev:
        errors.append("chain head does not match recomputed chain")
    if chain.get("count") != len(entries):
        errors.append("chain count does not match entries")
    sig = manifest.get("signature")
    if sig is None:
        report["signature"] = "unsigned"
        if require_signature:
            errors.append("manifest is unsigned (signature required)")
    else:
        report["signature"] = "signed"
        if sig.get("alg") != "hmac-sha256" or not sig.get("value"):
            errors.append("signature must be hmac-sha256 with a value")
        elif key is None:
            errors.append("manifest is signed but no key supplied to verify")
        elif not hmac.compare_digest(
                sig["value"],
                signature_value(chain.get("head", ""), len(entries), key)):
            errors.append("signature does not verify under supplied key")

    known_files = set()
    sources_seen = set()
    for entry in entries:
        eid = entry.get("id")
        rel_file = entry.get("file", "")
        known_files.add(rel_file)
        sources_seen.add(entry.get("source_path"))
        vpath = out_dir / rel_file
        if not vpath.is_file():
            errors.append(f"{eid}: variant file missing: {rel_file}")
            continue
        data = vpath.read_bytes()
        if hashlib.sha256(data).hexdigest() != entry.get("sha256"):
            errors.append(f"{eid}: variant sha256 mismatch ({rel_file})")
            continue
        spath = root / entry.get("source_path", "")
        if not spath.is_file():
            errors.append(f"{eid}: source missing: {entry.get('source_path')}")
            continue
        sraw = spath.read_bytes()
        if hashlib.sha256(sraw).hexdigest() != entry.get("source_sha256"):
            errors.append(f"{eid}: source sha256 mismatch "
                          f"({entry.get('source_path')})")
            continue
        kind = entry.get("kind")
        try:
            stext = sraw.decode("utf-8-sig")
            sexp = man.parse_expectation(stext, kind)
            vexp = man.parse_expectation(data.decode("utf-8-sig"), kind)
        except (UnicodeDecodeError, ValueError) as e:
            errors.append(f"{eid}: header no longer parses: {e}")
            continue
        if expectation_snapshot(sexp) != expectation_snapshot(vexp):
            errors.append(f"{eid}: EXPECT drift vs source "
                          f"(source {expectation_snapshot(sexp)} vs "
                          f"variant {expectation_snapshot(vexp)})")
        ex = entry.get("expect", {})
        snap = expectation_snapshot(vexp)
        if (ex.get("verdict"), ex.get("primary_code"), ex.get("level"),
                list(ex.get("invariants", []))) != (
                snap["verdict"], snap["primary_code"], snap["level"],
                snap["invariants"]):
            errors.append(f"{eid}: manifest expect drift vs variant header")
    if out_dir.is_dir():
        for p in sorted(out_dir.rglob("*.nova")):
            rel = p.relative_to(out_dir).as_posix()
            if rel not in known_files:
                errors.append(f"unlisted variant file: {rel}")
    report["entries"] = len(entries)
    report["sources"] = len(sources_seen)
    report["chain"] = {"head": chain.get("head"), "count": len(entries)}
    report["manifest"] = mpath.as_posix()
    report["entries_list"] = entries
    return errors, report


# --------------------------------------------------------------------------
# CLI

def _default_root() -> Path:
    here = Path(__file__).resolve().parent.parent
    if (here / "conformance").is_dir():
        return here
    cwd = Path.cwd().resolve()
    if (cwd / "conformance").is_dir():
        return cwd
    return here


def _resolve_key(args) -> bytes | None:
    if getattr(args, "key_file", None):
        data = Path(args.key_file).read_bytes().strip()
        return data or None
    env = getattr(args, "key_env", None) or "NOVA_DISGUISED_KEY"
    value = os.environ.get(env)
    return value.encode() if value else None


def _format_text(mode: str, root: Path, out_dir: Path, report: dict,
                 errors: list[str], *, list_entries: bool) -> str:
    lines = [f"mode={mode}", f"root={root}", f"out={out_dir}"]
    if mode == "verify":
        lines.append(f"entries={report.get('entries', 0)} "
                     f"sources={report.get('sources', 0)}")
    else:
        lines.append(
            f"sources scanned={report.get('sources_scanned', 0)} "
            f"ok={report.get('sources_ok', 0)} "
            f"failed={report.get('sources_failed', 0)}")
        for vname, v in (report.get("variants") or {}).items():
            extra = (f" renamed_fixtures={v['renamed_fixtures']}"
                     if vname == "rename" else "")
            lines.append(f"variant {vname} planned={v['planned']} "
                         f"emitted={v['emitted']} failed={v['failed']}{extra}")
        lines.append(f"planned={report.get('planned', 0)} "
                     f"emitted={report.get('emitted', 0)} "
                     f"variant_failures={report.get('failed_variants', 0)} "
                     f"renamed_identifiers={report.get('renamed_identifiers', 0)}")
    chain = report.get("chain") or {}
    lines.append(f"chain head={chain.get('head')} count={chain.get('count')}")
    lines.append(f"signature={report.get('signature', 'unsigned')}"
                 + ("" if report.get("signature", "").startswith("signed")
                    else " (sha256 chain only; unsigned dev manifest"
                         " -- see signature_note)"))
    if report.get("manifest"):
        lines.append(f"manifest={report['manifest']}")
    for e in errors:
        lines.append(f"ERROR {e}")
    if list_entries:
        for e in report.get("entries_list") or report.get("entries") or []:
            ex = e.get("expect", {})
            lines.append(f"{e.get('id')} kind={e.get('kind')} "
                         f"variant={e.get('variant')} "
                         f"verdict={ex.get('verdict')} "
                         f"primary={ex.get('primary_code') or '-'} "
                         f"path={e.get('path')}")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="disguise_gen",
        description="Generate whitespace/comment/rename disguise "
                    "variants of conformance fixtures (default: legal/), "
                    "verify EXPECT verdict+code preservation via the "
                    "manifest parser, and emit a sha256-chained manifest.")
    ap.add_argument("--root", type=Path, default=None,
                    help="repo root (default: parent of tools/, else cwd)")
    ap.add_argument("--out", type=Path, default=None,
                    help="output dir (default: <root>/conformance/disguised)")
    ap.add_argument("--kind", choices=["legal", "illegal", "all"],
                    default="legal",
                    help="source corpus (default: legal)")
    ap.add_argument("--variants", default=None,
                    help="comma-separated variants from "
                         + ",".join(SUPPORTED_VARIANTS)
                         + f" (default: {','.join(DEFAULT_VARIANTS)})")
    ap.add_argument("--force", action="store_true",
                    help="regenerate over an existing disguised tree "
                         "(removes only manifest-recorded files)")
    ap.add_argument("--dry-run", action="store_true",
                    help="plan + verify in memory; write nothing")
    ap.add_argument("--verify", "--check", action="store_true",
                    dest="verify",
                    help="verify an existing disguised tree; write nothing")
    ap.add_argument("--key-file", default=None,
                    help="HMAC key file (enables signing / signature check)")
    ap.add_argument("--key-env", default=None,
                    help="env var holding the HMAC key "
                         "(default: NOVA_DISGUISED_KEY)")
    ap.add_argument("--key-id", default="dev",
                    help="key_id recorded in a signature (default: dev)")
    ap.add_argument("--require-signature", action="store_true",
                    help="verify mode: fail when the manifest is unsigned")
    ap.add_argument("--list", action="store_true",
                    help="list emitted entries")
    ap.add_argument("--json", action="store_true",
                    help="emit the report as JSON")
    args = ap.parse_args(argv)

    variants = (args.variants.split(",") if args.variants
                else list(DEFAULT_VARIANTS))
    variants = [v.strip() for v in variants if v.strip()]
    unknown = [v for v in variants if v not in SUPPORTED_VARIANTS]
    if unknown or not variants or len(set(variants)) != len(variants):
        ap.error(f"invalid --variants {args.variants!r}: choose a "
                 f"non-empty subset of {','.join(SUPPORTED_VARIANTS)}")

    root = args.root.resolve() if args.root else _default_root()
    out_dir = (args.out.resolve() if args.out
               else root / "conformance" / "disguised")
    if not (root / "conformance").is_dir():
        print(f"error: no conformance/ directory under {root}",
              file=sys.stderr)
        return 2
    try:
        _load_conformance(root)
        key = _resolve_key(args)
    except (RuntimeError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2

    errors: list[str] = []
    report: dict = {}
    mode = "verify" if args.verify else ("dry-run" if args.dry_run
                                         else "generate")
    try:
        if args.verify:
            errors, report = verify_generated(
                root, out_dir, key=key,
                require_signature=args.require_signature)
        elif args.dry_run:
            kinds = _kinds(args.kind)
            entries, report = build_plan(root, kinds, variants)
            errors = list(report["failures"])
            manifest = _manifest_dict(entries, kinds, variants,
                                      report["sources_ok"], None, "dev")
            report["chain"] = dict(manifest["chain"])
            report["signature"] = "unsigned"
            report["manifest"] = None
            report["entries_list"] = manifest["entries"]
        else:
            kinds = _kinds(args.kind)
            report = generate(root, out_dir, kinds=kinds, variants=variants,
                              force=args.force, key=key,
                              key_id=args.key_id)
            errors = list(report["failures"])
            report["entries_list"] = report.get("entries") or []
    except (FileExistsError, OSError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2

    if args.json:
        payload = {"mode": mode, "root": str(root), "out": str(out_dir),
                   "report": {k: v for k, v in report.items()
                              if k != "entries_list"},
                   "errors": errors}
        if args.list:
            payload["entries"] = (report.get("entries_list")
                                  or report.get("entries") or [])
        print(json.dumps(payload, indent=2, sort_keys=True, default=str))
    else:
        sys.stdout.write(_format_text(mode, root, out_dir, report, errors,
                                      list_entries=args.list))
    if errors:
        sig_only = all("signature" in e or "signed" in e for e in errors)
        return 3 if (args.verify and sig_only) else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

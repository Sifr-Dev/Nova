#!/usr/bin/env python3
"""Scan Nova conformance fixtures, read EXPECT headers, report counts
and the manifest hash chain.

Scans ``conformance/legal/*.nova`` and ``conformance/illegal/*.nova``
(recursively, sorted by repo-relative path -- the same order used by
``src/nova_conformance/manifest.py``).  For each fixture the leading
``// EXPECT:`` header is parsed with
``nova_conformance.manifest.parse_expectation`` when it matches the
strict ``legal|illegal|panic`` form; fixtures whose headers are prose
(actors/par slices: "EXPECT: ask(...) = ..." / "EXPECT: checker
rejection ...") or lowercase-only ("// expect: panic" /
"// expect-output:") fall back to directory + header cues, and are
reported as ``inferred`` rather than errors.

Manifest entries mirror ``manifest.build_manifest`` exactly
(id/path/sha256/kind/level/expect/execution/diagnostics/audit/
disguise), so the chain is:

    digest_0 = sha256(GENESIS || canonical(entry_0))
    digest_i = sha256(bytes(digest_{i-1}) || canonical(entry_i))

with ``GENESIS = sha256(b"nova-conformance-manifest/1\\n")`` and
canonical JSON (sorted keys, compact separators, trailing LF).

Usage:
    python3 tools/run_conformance.py [--root DIR] [--list]
                                     [--json] [--manifest-out PATH]

Exit status is 0 when every fixture parses (strictly or by inference)
and no verdict/directory mismatch is found, 1 otherwise.  The Gate0
50+50 minimum is reported informationally only.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections import Counter
from pathlib import Path

FORMAT = "nova-conformance-manifest/1"
VERSION = 1
GENESIS = hashlib.sha256(b"nova-conformance-manifest/1\n").hexdigest()
DEFAULT_VARIANTS = ["blank", "bom", "comments", "crlf", "rename-file", "ws"]
_LEVEL_STAGE = {
    "NOVA-A001": "CL-1", "NOVA-A002": "CL-1", "NOVA-A003": "CL-1",
    "NOVA-A004": "CL-1", "NOVA-A005": "CL-1", "NOVA-A006": "CL-1",
    "NOVA-A007": "CL-1", "NOVA-A008": "CL-1", "NOVA-A009": "CL-1",
    "NOVA-A010": "CL-1", "NOVA-A011": "CL-1", "NOVA-A012": "CL-2",
}
GATE0_LEGAL_MIN = 50
GATE0_ILLEGAL_MIN = 50

_RE_PRIMARY = re.compile(r"primary=(NOVA-[A-Z0-9]+)")
_RE_EXPECT_VERDICT = re.compile(r"EXPECT:\s*(legal|illegal|panic)\b", re.I)
_RE_EXPECT_PANIC = re.compile(r"expect:\s*panic\b", re.I)
_RE_INVARIANT_EQ = re.compile(
    r"invariant=([A-Z0-9]+(?:-[A-Z0-9]+)*(?:,[A-Z0-9]+(?:-[A-Z0-9]+)*)*)")
_RE_INV_TOKEN = re.compile(r"\b(TX-[A-Z0-9]+|AL-[A-Z0-9]+)\b")
_RE_CL = re.compile(r"\bCL-([0-3])\b")
_RE_AUDIT = re.compile(r"UnknownHeap sites=(\d+) bytes=(\d+)")
_RE_PINS = re.compile(r"Pins\s+(.+?)(?::|$)")


# --------------------------------------------------------------------------
# header parsing (fallback mirrors manifest.parse_expectation)

def _leading_comments(text: str) -> list[str]:
    out = []
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("//"):
            out.append(line)
        elif s == "":
            continue
        else:
            break
    return out


def _output_lines(comments: list[str]) -> list[str] | None:
    for idx, line in enumerate(comments):
        if line.strip() == "// expect-output:":
            out: list[str] = []
            for follow in comments[idx + 1:]:
                if follow.startswith("//   "):
                    out.append(follow[5:])
                elif follow.strip() == "//":
                    out.append("")
                else:
                    break
            return out
    return None


def _parse_fallback(text: str, kind_dir: str) -> dict:
    """Infer an expectation for prose/lowercase EXPECT headers."""
    comments = _leading_comments(text)
    if not comments:
        raise ValueError("fixture has no leading '//' header comments")
    exp_line = next((l for l in comments if "EXPECT:" in l.upper()
                     and "expect-output" not in l.lower()), None)
    joined = "\n".join(comments)
    panic = verdict_m = None
    if exp_line is not None:
        m = _RE_EXPECT_VERDICT.search(exp_line)
        if m:
            verdict_m = m.group(1).lower()
    panic = bool(_RE_EXPECT_PANIC.search(joined))
    if verdict_m is not None:
        verdict = verdict_m
    elif panic:
        verdict = "panic"
    elif kind_dir == "illegal":
        verdict = "illegal"
    else:
        verdict = "legal"
    panic = panic or verdict == "panic"

    primary = None
    if exp_line is not None:
        pm = _RE_PRIMARY.search(exp_line)
        primary = pm.group(1) if pm else None

    level = None
    for line in comments:
        lm = _RE_CL.search(line)
        if lm:
            level = f"CL-{lm.group(1)}"
            break
    if level is None:
        level = _LEVEL_STAGE.get(primary or "", "CL-1")

    invariants: list[str] = []
    im = _RE_INVARIANT_EQ.search(exp_line) if exp_line else None
    if im:
        invariants = im.group(1).split(",")
    else:
        haystacks = [exp_line] if exp_line else []
        for line in comments:
            pins = _RE_PINS.search(line)
            if pins:
                haystacks.append(pins.group(1))
        for h in haystacks:
            for tok in _RE_INV_TOKEN.findall(h):
                if tok not in invariants:
                    invariants.append(tok)

    audit = None
    for line in comments:
        am = _RE_AUDIT.search(line)
        if am:
            audit = {"unknown_heap_sites": int(am.group(1)),
                     "unknown_heap_bytes": int(am.group(2))}
            break
    return {
        "verdict": verdict,
        "primary_code": primary,
        "level": level,
        "invariants": invariants,
        "output_lines": _output_lines(comments),
        "panic": panic,
        "audit": audit,
    }


def _execution_for(exp: dict, golden_rel: str | None,
                   golden: bytes | None) -> dict:
    if exp["verdict"] == "illegal":
        stage, exit_code = "check", None
    elif exp["panic"]:
        stage, exit_code = "run", 101
    elif exp["output_lines"] is not None:
        stage, exit_code = "run", 0
    else:
        stage, exit_code = "accept", 0
    return {
        "stage": stage,
        "exit_code": exit_code,
        "expect_panic": bool(exp["panic"]),
        "observations": None,
        "stdout_golden": golden_rel,
        "stdout_sha256": (hashlib.sha256(golden).hexdigest()
                          if golden is not None else None),
    }


def _golden_bytes(exp: dict, manifest_mod, root: Path) -> bytes | None:
    if manifest_mod is not None:
        try:
            from nova_conformance.manifest import Expectation
            obj = Expectation(
                verdict=exp["verdict"], primary_code=exp["primary_code"],
                level=exp["level"], invariants=exp["invariants"],
                output_lines=exp["output_lines"], panic=exp["panic"],
                audit=exp["audit"])
            return manifest_mod.golden_bytes_for(obj, roots=[root])
        except Exception:
            pass
    if manifest_mod is not None and hasattr(manifest_mod, "golden_bytes_for"):
        try:
            return manifest_mod.golden_bytes_for(exp, roots=[root])  # type: ignore[arg-type]
        except Exception:
            pass
    if exp["panic"]:
        return b""
    if exp["output_lines"] is None:
        return None
    return "".join(ln + "\n" for ln in exp["output_lines"]).encode("utf-8")


def canonical_bytes(obj) -> bytes:
    return (json.dumps(obj, sort_keys=True, separators=(",", ":"),
                       ensure_ascii=False) + "\n").encode("utf-8")


def compute_chain(entries: list[dict], manifest_mod=None) -> str:
    if manifest_mod is not None and hasattr(manifest_mod, "compute_chain"):
        return manifest_mod.compute_chain(entries)
    prev = GENESIS
    for entry in entries:
        core = {k: v for k, v in entry.items() if k != "digest"}
        prev = hashlib.sha256(
            bytes.fromhex(prev) + canonical_bytes(core)).hexdigest()
        entry["digest"] = prev
    return prev


# --------------------------------------------------------------------------
# corpus scan

def _load_manifest_mod(root: Path):
    src = root / "src"
    if src.is_dir() and str(src) not in sys.path:
        sys.path.insert(0, str(src))
    try:
        from nova_conformance import manifest as mod
        return mod
    except Exception:
        return None


def scan_corpus(root: Path) -> dict:
    root = Path(root).resolve()
    conf = root / "conformance"
    mod = _load_manifest_mod(root)
    fmt = getattr(mod, "FORMAT", FORMAT) if mod else FORMAT
    version = getattr(mod, "VERSION", VERSION) if mod else VERSION
    genesis = getattr(mod, "GENESIS", GENESIS) if mod else GENESIS
    variants = list(getattr(mod, "DEFAULT_VARIANTS", DEFAULT_VARIANTS)) \
        if mod else list(DEFAULT_VARIANTS)

    files: list[Path] = []
    for kind_dir in ("legal", "illegal"):
        d = conf / kind_dir
        if d.is_dir():
            files.extend(p for p in d.rglob("*.nova") if p.is_file())
    files.sort(key=lambda p: p.relative_to(root).as_posix())

    entries: list[dict] = []
    goldens: dict[str, bytes] = {}
    errors: list[str] = []
    parse_source: dict[str, str] = {}
    seen_ids: dict[str, str] = {}

    for path in files:
        rel = path.relative_to(root).as_posix()
        kind_dir = path.parent.name
        raw = path.read_bytes()
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError as e:
            errors.append(f"{rel}: not valid UTF-8: {e}")
            continue
        exp: dict | None = None
        source = "inferred"
        if mod is not None:
            try:
                e = mod.parse_expectation(text)
                exp = {"verdict": e.verdict, "primary_code": e.primary_code,
                       "level": e.level, "invariants": list(e.invariants),
                       "output_lines": e.output_lines, "panic": e.panic,
                       "audit": e.audit}
                source = "strict"
            except Exception:
                exp = None
        if exp is None:
            try:
                exp = _parse_fallback(text, kind_dir)
            except ValueError as e:
                errors.append(f"{rel}: {e}")
                continue
        # verdict/directory consistency (mirrors manifest.build_manifest)
        if kind_dir == "legal" and exp["verdict"] == "illegal":
            errors.append(f"{rel}: EXPECT illegal inside legal/")
            continue
        if kind_dir == "illegal" and exp["verdict"] != "illegal":
            errors.append(f"{rel}: EXPECT {exp['verdict']} inside illegal/")
            continue
        if path.stem in seen_ids:
            errors.append(
                f"{rel}: duplicate fixture id {path.stem!r} "
                f"(already {seen_ids[path.stem]})")
            continue
        seen_ids[path.stem] = rel
        parse_source[path.stem] = source

        golden = _golden_bytes(exp, mod, root)
        golden_rel = None
        if golden is not None:
            golden_rel = f"conformance/golden/{path.stem}.out"
            goldens[golden_rel] = golden
        entries.append({
            "id": path.stem,
            "path": rel,
            "sha256": hashlib.sha256(raw).hexdigest(),
            "kind": kind_dir,
            "level": exp["level"],
            "expect": {
                "verdict": exp["verdict"],
                "primary_code": exp["primary_code"],
                "invariants": exp["invariants"],
            },
            "execution": _execution_for(exp, golden_rel, golden),
            "diagnostics": {
                "require_at_least_one": exp["verdict"] == "illegal",
                "allow_additional": True,
            },
            "audit": exp["audit"],
            "disguise": {"group": path.stem, "variants": list(variants)},
        })

    head = compute_chain(entries, mod)
    manifest = {"format": fmt, "version": version, "entries": entries,
                "chain": {"head": head, "count": len(entries)},
                "signature": None}
    return {
        "root": root,
        "files_scanned": len(files),
        "entries": entries,
        "goldens": goldens,
        "errors": errors,
        "parse_source": parse_source,
        "manifest": manifest,
        "genesis": genesis,
        "head": head,
    }


def summarize(result: dict) -> dict:
    entries = result["entries"]
    by_kind = Counter(e["kind"] for e in entries)
    by_verdict = Counter(e["expect"]["verdict"] for e in entries)
    by_level = Counter(e["level"] for e in entries)
    by_primary = Counter(e["expect"]["primary_code"] for e in entries
                         if e["expect"]["primary_code"])
    by_parse = Counter(result["parse_source"].values())
    return {
        "total_nova": result["files_scanned"],
        "entries": len(entries),
        "legal_dir": by_kind.get("legal", 0),
        "illegal_dir": by_kind.get("illegal", 0),
        "verdicts": dict(sorted(by_verdict.items())),
        "levels": {k: by_level.get(k, 0) for k in ("CL-0", "CL-1", "CL-2", "CL-3")},
        "primary_codes": dict(sorted(by_primary.items())),
        "primary_pinned": sum(by_primary.values()),
        "parse": {"strict": by_parse.get("strict", 0),
                  "inferred": by_parse.get("inferred", 0),
                  "errors": len(result["errors"])},
        "goldens": len(result["goldens"]),
        "output_pinned": sum(
            1 for e in entries
            if e["execution"].get("stdout_golden") is not None
            and not e["execution"].get("expect_panic")),
        "panic": by_verdict.get("panic", 0),
        "audit_pinned": sum(1 for e in entries if e.get("audit") is not None),
        "errors": list(result["errors"]),
        "manifest_format": result["manifest"]["format"],
        "manifest_version": result["manifest"]["version"],
        "genesis": result["genesis"],
        "chain_head": result["head"],
        "chain_count": len(entries),
        "gate0": {
            "legal_min": GATE0_LEGAL_MIN,
            "illegal_min": GATE0_ILLEGAL_MIN,
            "met": (by_kind.get("legal", 0) >= GATE0_LEGAL_MIN
                    and by_kind.get("illegal", 0) >= GATE0_ILLEGAL_MIN),
        },
    }


def format_text(result: dict, counts: dict, *, list_entries: bool) -> str:
    lines = [
        f"root={result['root']}",
        f"scanned .nova total={counts['total_nova']} "
        f"legal_dir={counts['legal_dir']} illegal_dir={counts['illegal_dir']}",
        f"entries={counts['entries']} errors={counts['parse']['errors']}",
        "verdicts " + " ".join(f"{k}={v}" for k, v in counts["verdicts"].items()),
        "levels " + " ".join(f"{k}={v}" for k, v in counts["levels"].items()),
        f"EXPECT parsing strict={counts['parse']['strict']} "
        f"inferred={counts['parse']['inferred']} errors={counts['parse']['errors']}",
        f"primary_codes pinned={counts['primary_pinned']} "
        f"distinct={len(counts['primary_codes'])}",
    ]
    if counts["primary_codes"]:
        lines.append("primary " + " ".join(
            f"{k}={v}" for k, v in counts["primary_codes"].items()))
    lines += [
        f"goldens={counts['goldens']} output_pinned={counts['output_pinned']} "
        f"panic={counts['panic']} audit_pinned={counts['audit_pinned']}",
        f"gate0 minimum legal={counts['legal_dir']}/{GATE0_LEGAL_MIN} "
        f"illegal={counts['illegal_dir']}/{GATE0_ILLEGAL_MIN} "
        f"met={'yes' if counts['gate0']['met'] else 'no'}",
        f"manifest format={counts['manifest_format']} "
        f"version={counts['manifest_version']} entries={counts['chain_count']}",
        f"manifest genesis={counts['genesis']}",
        f"manifest chain head={counts['chain_head']} count={counts['chain_count']}",
    ]
    if counts["errors"]:
        lines.append("errors:")
        lines.extend(f"  {e}" for e in counts["errors"])
    if list_entries:
        lines.append("-- entries (id kind verdict level primary sha256[:12] "
                     "digest[:12] parse) --")
        for e in result["entries"]:
            primary = e["expect"]["primary_code"] or "-"
            lines.append(
                f"{e['id']} kind={e['kind']} verdict={e['expect']['verdict']} "
                f"level={e['level']} primary={primary} "
                f"sha256={e['sha256'][:12]} digest={e.get('digest', '')[:12]} "
                f"parse={result['parse_source'].get(e['id'], '?')} path={e['path']}")
    return "\n".join(lines) + "\n"


def format_json(result: dict, counts: dict) -> str:
    payload = {
        "root": str(result["root"]),
        "counts": counts,
        "manifest": {
            "format": counts["manifest_format"],
            "version": counts["manifest_version"],
            "genesis": counts["genesis"],
            "chain": {"head": counts["chain_head"],
                      "count": counts["chain_count"]},
        },
        "entries": [
            {
                "id": e["id"], "path": e["path"], "kind": e["kind"],
                "level": e["level"],
                "verdict": e["expect"]["verdict"],
                "primary_code": e["expect"]["primary_code"],
                "invariants": e["expect"]["invariants"],
                "sha256": e["sha256"], "digest": e.get("digest"),
                "parse": result["parse_source"].get(e["id"]),
                "execution": e["execution"], "audit": e["audit"],
            }
            for e in result["entries"]
        ],
        "goldens": sorted(result["goldens"].keys()),
        "errors": counts["errors"],
    }
    return json.dumps(payload, indent=2, sort_keys=True) + "\n"


def _default_root() -> Path:
    here = Path(__file__).resolve().parent.parent
    if (here / "conformance").is_dir():
        return here
    cwd = Path.cwd().resolve()
    if (cwd / "conformance").is_dir():
        return cwd
    return here


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        description="Scan conformance .nova fixtures, read EXPECT "
                    "headers, report counts and manifest hash chain.")
    p.add_argument("--root", type=Path, default=None,
                   help="repo root (default: parent of tools/, else cwd)")
    p.add_argument("--list", action="store_true",
                   help="list every fixture entry")
    p.add_argument("--json", action="store_true",
                   help="emit the full report as JSON")
    p.add_argument("--manifest-out", type=Path, default=None,
                   help="also write the manifest JSON to this path")
    args = p.parse_args(argv)

    root = (args.root.resolve() if args.root else _default_root())
    if not (root / "conformance").is_dir():
        print(f"error: no conformance/ directory under {root}",
              file=sys.stderr)
        return 1
    result = scan_corpus(root)
    counts = summarize(result)
    if args.manifest_out is not None:
        out = Path(args.manifest_out)
        if not out.is_absolute():
            out = root / out
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(canonical_bytes(result["manifest"]))
    sys.stdout.write(format_json(result, counts) if args.json
                     else format_text(result, counts,
                                      list_entries=args.list))
    return 1 if result["errors"] else 0


if __name__ == "__main__":
    raise SystemExit(main())

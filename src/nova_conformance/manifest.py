"""Conformance manifest: build, canonical form, hash chain, signature.

Manifest format is normative in spec/CONFORMANCE.md (CR-MAN).  The
entry digest chain is:

    digest_0 = sha256(GENESIS || canonical(entry_0))
    digest_i = sha256(bytes(digest_{i-1}) || canonical(entry_i))

where canonical(x) is UTF-8 JSON with sorted keys, compact separators
and a trailing LF, excluding the entry's own ``digest`` field.
The head signature (HMAC-SHA256, or Ed25519 -- see
``sign_manifest_ed25519``; both sign the same head/count message) is over
``nova-conformance-manifest/1\\n<head>\\n<count>\\n``.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from . import ed25519 as _ed25519
from .normalize import KNOWN_VARIANTS, normalize_text

FORMAT = "nova-conformance-manifest/1"
VERSION = 1
GENESIS = hashlib.sha256(b"nova-conformance-manifest/1\n").hexdigest()
DEFAULT_VARIANTS = ["blank", "bom", "comments", "crlf", "rename-file", "ws"]
_LEVEL_STAGE = {  # SPEC-ALLOCATORS.md diagnostic stage column
    "NOVA-A001": "CL-1", "NOVA-A002": "CL-1", "NOVA-A003": "CL-1",
    "NOVA-A004": "CL-1", "NOVA-A005": "CL-1", "NOVA-A006": "CL-1",
    "NOVA-A007": "CL-1", "NOVA-A008": "CL-1", "NOVA-A009": "CL-1",
    "NOVA-A010": "CL-1", "NOVA-A011": "CL-1", "NOVA-A012": "CL-2",
}

_RE_EXPECT = re.compile(r"EXPECT:\s*(legal|illegal|panic)\b(.*)$")
_RE_PRIMARY = re.compile(r"primary=(NOVA-[A-Z0-9]+)")
_RE_INVARIANT_EQ = re.compile(r"invariant=([A-Z0-9]+(?:-[A-Z0-9]+)*"
                              r"(?:,[A-Z0-9]+(?:-[A-Z0-9]+)*)*)")
_RE_INV_TOKEN = re.compile(r"\b((?:TX|AL|TC|IX)-[A-Z0-9]+(?:\.[0-9]+)?)\b")
_RE_EXPECT_WORD = re.compile(r"\bCL-[0-3]\s+(legal|illegal)\b")
_RE_CL = re.compile(r"\bCL-([0-3])\b")
_RE_AUDIT = re.compile(r"UnknownHeap sites=(\d+) bytes=(\d+)")
_RE_PINS = re.compile(r"Pins\s+(.+?)(?::|$)")


@dataclass
class Expectation:
    verdict: str  # legal | illegal | panic
    primary_code: str | None = None
    level: str = "CL-1"
    invariants: list[str] = field(default_factory=list)
    output_lines: list[str] | None = None  # None = no run-output pinned
    panic: bool = False
    audit: dict[str, int] | None = None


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


def parse_expectation(text: str, kind_dir: str | None = None) -> Expectation:
    """Parse the header-comment contract of one .nova fixture.

    Header dialects in the corpus (all normative, spec/CONFORMANCE.md):
    ``EXPECT: legal|illegal|panic`` (optionally ``primary=`` /
    ``invariant=``), ``EXPECT: checker rejection`` (illegal),
    ``EXPECT: <prose outcome>`` (legal, directory decides), no EXPECT
    line at all (``CL-<n> legal|illegal`` first line and/or directory
    decide; ``expect-output:`` / ``expect: panic`` pin execution).
    """
    comments = _leading_comments(text)
    exp_lines = [l for l in comments if "EXPECT:" in l]
    verdict: str | None = None
    primary: str | None = None
    for line in exp_lines:
        pm = _RE_PRIMARY.search(line)
        if pm and primary is None:
            primary = pm.group(1)
    if exp_lines:
        first = exp_lines[0]
        m = _RE_EXPECT.search(first)
        if m:
            verdict = m.group(1)
        elif re.search(r"EXPECT:\s*checker rejection", first):
            verdict = "illegal"
        elif kind_dir in ("legal", "illegal"):
            verdict = kind_dir  # prose EXPECT outcome
    panic = verdict == "panic" or any(
        re.search(r"expect:\s*panic", l, re.IGNORECASE) for l in comments)
    if panic and verdict != "illegal":
        verdict = "panic"
    if verdict is None:
        head = "\n".join(comments)
        wm = _RE_EXPECT_WORD.search(head)
        if wm:
            verdict = wm.group(1)
        elif kind_dir in ("legal", "illegal"):
            verdict = kind_dir
        else:
            raise ValueError("fixture has no parseable EXPECT/CL header line")

    output_lines: list[str] | None = None
    for idx, line in enumerate(comments):
        if line.strip() == "// expect-output:":
            output_lines = []
            for follow in comments[idx + 1:]:
                if follow.startswith("//   "):
                    output_lines.append(follow[5:])
                elif follow.strip() == "//":
                    output_lines.append("")
                else:
                    break
            break

    level = None
    for line in comments:
        lm = _RE_CL.search(line)
        if lm:
            level = f"CL-{lm.group(1)}"
            break
    if level is None:
        if panic or output_lines is not None:
            level = "CL-2"
        else:
            level = _LEVEL_STAGE.get(primary or "", "CL-1")

    invariants: list[str] = []
    im = None
    for line in exp_lines:
        im = _RE_INVARIANT_EQ.search(line)
        if im:
            break
    if im:
        invariants = im.group(1).split(",")
    else:
        haystacks = list(exp_lines)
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
    return Expectation(verdict=verdict, primary_code=primary, level=level,
                       invariants=invariants, output_lines=output_lines,
                       panic=panic, audit=audit)


def golden_bytes_for(exp: Expectation, roots=()) -> bytes | None:
    if exp.panic and exp.output_lines is None:
        return b""
    if exp.output_lines is None:
        return None
    text = "".join(ln + "\n" for ln in exp.output_lines)
    return normalize_text(text, roots).encode("utf-8")


def _execution_for(exp: Expectation, golden_rel: str | None,
                   golden: bytes | None) -> dict:
    if exp.verdict == "illegal":
        stage, exit_code = "check", None
    elif exp.panic:
        stage, exit_code = "run", 101
    elif exp.output_lines is not None:
        stage, exit_code = "run", 0
    else:
        stage, exit_code = "accept", 0
    return {
        "stage": stage,
        "exit_code": exit_code,
        "expect_panic": bool(exp.panic),
        "observations": None,
        "stdout_golden": golden_rel,
        "stdout_sha256": (hashlib.sha256(golden).hexdigest()
                          if golden is not None else None),
    }


def entry_core(entry: dict) -> dict:
    return {k: v for k, v in entry.items() if k != "digest"}


def canonical_bytes(obj) -> bytes:
    return (json.dumps(obj, sort_keys=True, separators=(",", ":"),
                       ensure_ascii=False) + "\n").encode("utf-8")


def compute_chain(entries: list[dict]) -> str:
    """Set each entry['digest'] in place; return the chain head."""
    prev = GENESIS
    for entry in entries:
        prev = hashlib.sha256(
            bytes.fromhex(prev) + canonical_bytes(entry_core(entry))
        ).hexdigest()
        entry["digest"] = prev
    return prev


def signing_message(head: str, count: int) -> bytes:
    """Bytes signed for the manifest head (both HMAC and Ed25519)."""
    return f"nova-conformance-manifest/1\n{head}\n{count}\n".encode()


def signature_value(head: str, count: int, key: bytes) -> str:
    return hmac.new(key, signing_message(head, count),
                    hashlib.sha256).hexdigest()


def ed25519_signature_value(head: str, count: int, private_seed: bytes) -> str:
    """Hex Ed25519 signature over :func:`signing_message`."""
    return _ed25519.sign(private_seed, signing_message(head, count)).hex()


def _corpus_files(root: Path) -> list[Path]:
    """Source fixtures under conformance/ (the generated
    conformance/disguised/ variants tree has its own manifest and is
    excluded -- it is derived output, never a source fixture)."""
    conf = Path(root) / "conformance"
    return sorted(
        [p for p in conf.rglob("*.nova") if p.is_file()
         and p.relative_to(conf).parts[0] != "disguised"],
        key=lambda p: p.relative_to(root).as_posix())


def build_manifest(root: Path) -> tuple[dict, dict[str, bytes]]:
    """Build the manifest + golden files from the corpus under root.

    Returns (manifest, goldens) where goldens maps repo-relative
    posix paths to bytes the caller may write.  Raises ValueError
    listing every fixture whose header cannot be parsed.
    """
    root = Path(root)
    files = _corpus_files(root)
    entries: list[dict] = []
    goldens: dict[str, bytes] = {}
    errors: list[str] = []
    for path in files:
        rel = path.relative_to(root).as_posix()
        kind_dir = path.parent.name
        if kind_dir not in ("legal", "illegal"):
            errors.append(f"{rel}: fixture directory must be legal/ or illegal/")
            continue
        raw = path.read_bytes()
        try:
            text = raw.decode("utf-8-sig")
            exp = parse_expectation(text, kind_dir)
        except (UnicodeDecodeError, ValueError) as e:
            errors.append(f"{rel}: {e}")
            continue
        if kind_dir == "legal" and exp.verdict == "illegal":
            errors.append(f"{rel}: EXPECT illegal inside legal/")
            continue
        if kind_dir == "illegal" and exp.verdict != "illegal":
            errors.append(f"{rel}: EXPECT {exp.verdict} inside illegal/")
            continue
        golden = golden_bytes_for(exp, roots=[root])
        golden_rel = None
        if golden is not None:
            golden_rel = f"conformance/golden/{path.stem}.out"
            goldens[golden_rel] = golden
        entries.append({
            "id": path.stem,
            "path": rel,
            "sha256": hashlib.sha256(raw).hexdigest(),
            "kind": kind_dir,
            "level": exp.level,
            "expect": {
                "verdict": exp.verdict,
                "primary_code": exp.primary_code,
                "invariants": exp.invariants,
            },
            "execution": _execution_for(exp, golden_rel, golden),
            "diagnostics": {
                "require_at_least_one": exp.verdict == "illegal",
                "allow_additional": True,
            },
            "audit": exp.audit,
            "disguise": {"group": path.stem,
                         "variants": list(DEFAULT_VARIANTS)},
        })
    if errors:
        raise ValueError("corpus build failed:\n" + "\n".join(errors))
    head = compute_chain(entries)
    manifest = {"format": FORMAT, "version": VERSION, "entries": entries,
                "chain": {"head": head, "count": len(entries)},
                "signature": None}
    return manifest, goldens


def sign_manifest(manifest: dict, key: bytes, key_id: str) -> dict:
    signed = json.loads(json.dumps(manifest))
    head = signed["chain"]["head"]
    signed["signature"] = {
        "alg": "hmac-sha256",
        "key_id": key_id,
        "value": signature_value(head, len(signed["entries"]), key),
    }
    return signed


def sign_manifest_ed25519(manifest: dict, private_seed: bytes,
                          key_id: str) -> dict:
    """Return a copy signed with Ed25519 over the chain head.

    ``private_seed`` is the raw 32-byte seed; the private key itself
    is never stored in the manifest (only its public half, for
    identification -- verification must use a trusted public key
    supplied out-of-band, see :func:`verify_manifest`)."""
    signed = json.loads(json.dumps(manifest))
    head = signed["chain"]["head"]
    count = len(signed["entries"])
    signed["signature"] = {
        "alg": "ed25519",
        "key_id": key_id,
        "value": ed25519_signature_value(head, count, private_seed),
        "public_key": _ed25519.public_key(private_seed).hex(),
    }
    return signed


def load_manifest(path: Path) -> dict:
    raw = Path(path).read_bytes()
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise ValueError(f"{path}: manifest is not valid JSON: {e}") from e


def manifest_bytes(manifest: dict) -> bytes:
    return canonical_bytes(manifest)


_KINDS_STAGE = {"check", "accept", "run"}


def verify_manifest(root: Path, manifest: dict, *, key: bytes | None = None,
                    pubkey: bytes | None = None,
                    require_signature: bool = False) -> list[str]:
    """Validate format, chain, fixture/golden hashes, signature, and
    drift between manifest and fixture headers.  Returns error strings
    (empty list = valid)."""
    root = Path(root)
    errors: list[str] = []
    if manifest.get("format") != FORMAT:
        errors.append(f"format must be {FORMAT!r}")
        return errors
    if manifest.get("version") != VERSION:
        errors.append(f"version must be {VERSION}")
    entries = manifest.get("entries")
    if not isinstance(entries, list):
        errors.append("entries must be a list")
        return errors
    paths = [e.get("path", "") for e in entries]
    if paths != sorted(paths):
        errors.append("entries are not sorted by path")
    ids = [e.get("id", "") for e in entries]
    if len(ids) != len(set(ids)):
        errors.append("duplicate entry id")
    if len(paths) != len(set(paths)):
        errors.append("duplicate entry path")
    on_disk = {p.relative_to(root).as_posix() for p in _corpus_files(root)}
    for missing in sorted(on_disk - set(paths)):
        errors.append(f"fixture not in manifest: {missing} (run init --force)")
    for stale in sorted(set(paths) - on_disk):
        errors.append(f"manifest entry has no fixture: {stale}")

    prev = GENESIS
    for entry in entries:
        want = hashlib.sha256(
            bytes.fromhex(prev) + canonical_bytes(entry_core(entry))
        ).hexdigest()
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
    if require_signature and sig is None:
        errors.append("manifest is unsigned (signature required)")
    if sig is not None:
        if sig.get("alg") == "hmac-sha256" and sig.get("value"):
            if key is None:
                errors.append("manifest is signed but no key supplied to verify"
                              " (signature unverifiable)")
            elif not hmac.compare_digest(
                    sig["value"],
                    signature_value(chain.get("head", ""), len(entries), key)):
                errors.append("signature does not verify under supplied key")
        elif sig.get("alg") == "ed25519" and sig.get("value"):
            # The embedded public_key is not a trust anchor: a trusted
            # key must be supplied out-of-band via ``pubkey``.
            if pubkey is None:
                errors.append("manifest is signed but no public key supplied "
                              "to verify (signature unverifiable)")
            elif sig.get("public_key") and \
                    sig["public_key"].lower() != pubkey.hex():
                errors.append("signature public_key does not match supplied "
                              "public key")
            else:
                try:
                    sig_bytes = bytes.fromhex(sig["value"])
                except ValueError:
                    sig_bytes = b""
                if not _ed25519.verify(
                        pubkey,
                        signing_message(chain.get("head", ""), len(entries)),
                        sig_bytes):
                    errors.append("signature does not verify under supplied "
                                  "public key")
        else:
            errors.append("signature must be hmac-sha256 or ed25519 "
                          "with a value")

    known = set(KNOWN_VARIANTS)
    for entry in entries:
        eid, rel = entry.get("id"), entry.get("path", "")
        fpath = root / rel
        if not fpath.is_file():
            errors.append(f"{eid}: fixture missing: {rel}")
            continue
        raw = fpath.read_bytes()
        if hashlib.sha256(raw).hexdigest() != entry.get("sha256"):
            errors.append(f"{eid}: fixture sha256 mismatch ({rel})")
            continue
        try:
            exp = parse_expectation(raw.decode("utf-8-sig"), Path(rel).parent.name)
        except (UnicodeDecodeError, ValueError) as e:
            errors.append(f"{eid}: header no longer parses: {e}")
            continue
        ex = entry.get("expect", {})
        if ex.get("verdict") != exp.verdict:
            errors.append(f"{eid}: EXPECT verdict drift "
                          f"(manifest {ex.get('verdict')} vs header {exp.verdict})")
        if ex.get("primary_code") != exp.primary_code:
            errors.append(f"{eid}: primary_code drift "
                          f"(manifest {ex.get('primary_code')} vs header {exp.primary_code})")
        if entry.get("level") != exp.level:
            errors.append(f"{eid}: level drift "
                          f"(manifest {entry.get('level')} vs header {exp.level})")
        if list(ex.get("invariants", [])) != exp.invariants:
            errors.append(f"{eid}: invariants drift")
        if entry.get("audit") != exp.audit:
            errors.append(f"{eid}: audit drift")
        audit = entry.get("audit")
        if audit is not None and (audit.get("unknown_heap_sites", 0) != 0
                                  or audit.get("unknown_heap_bytes", 0) != 0):
            errors.append(f"{eid}: UnknownHeap audit is nonzero (AL-A3 gate)")
        exe = entry.get("execution", {})
        if exe.get("stage") not in _KINDS_STAGE:
            errors.append(f"{eid}: execution.stage invalid: {exe.get('stage')!r}")
        golden = golden_bytes_for(exp, roots=[root])
        golden_rel = exe.get("stdout_golden")
        if golden is None and golden_rel is not None:
            errors.append(f"{eid}: manifest pins a golden but header pins none")
        if golden is not None:
            if golden_rel is None:
                errors.append(f"{eid}: header pins output but manifest has no golden")
            else:
                gpath = root / golden_rel
                if not gpath.is_file():
                    errors.append(f"{eid}: golden missing: {golden_rel}")
                else:
                    graw = gpath.read_bytes()
                    if graw != golden:
                        errors.append(f"{eid}: golden content drift ({golden_rel})")
                    if hashlib.sha256(graw).hexdigest() != exe.get("stdout_sha256"):
                        errors.append(f"{eid}: golden sha256 mismatch ({golden_rel})")
        variants = entry.get("disguise", {}).get("variants", [])
        if not variants or not set(variants) <= known:
            errors.append(f"{eid}: disguise.variants invalid: {variants}")
        if entry.get("kind") not in ("legal", "illegal"):
            errors.append(f"{eid}: kind invalid: {entry.get('kind')!r}")
        elif Path(rel).parent.name != entry["kind"]:
            errors.append(f"{eid}: kind disagrees with directory")
    return errors

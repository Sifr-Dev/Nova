"""Bundle writer and levelled verifier.

A bundle is a directory::

    trace.nvif        canonical text (authoritative)
    trace.nvif.bin    derived binary (optional cache, regenerable)
    manifest.json     commit record, published last and atomically
    blobs/<sha256>    spilled values, content-addressed and immutable

Publishing writes every file to a ``.tmp-*`` sibling, fsyncs, then
renames. ``manifest.json`` is renamed last: its rename is the commit
point, so readers that check the manifest never observe a half-written
bundle. Leftover ``.tmp-*`` files from a crash are ignored.

Verify levels: 0 structure (canonical text), 1 chain (+ hash chain,
scope stacks, ordering), 2 deep (+ manifest, blobs, derived binary).
"""
from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path

from .binary import decode_binary, encode_binary
from .errors import NvifError
from .model import Trace
from .text import (BLOB_LIMIT, EncodedTrace, ParsedTrace, check_chain,
                   encode_trace, parse_text)

LEVEL_NAMES = {0: "structure", 1: "chain", 2: "deep"}
TEXT_NAME = "trace.nvif"
BIN_NAME = "trace.nvif.bin"
MANIFEST_NAME = "manifest.json"
BLOBS_DIR = "blobs"


def parse_level(value) -> int:
    if isinstance(value, int) and value in LEVEL_NAMES:
        return value
    for num, name in LEVEL_NAMES.items():
        if str(value).lower() == name or str(value) == str(num):
            return num
    raise NvifError("E100", f"unknown verify level: {value!r}")


@dataclass
class Report:
    level: int
    trace_id: str
    trace_digest: str
    segments: int
    events: int
    blobs: int = 0
    manifest_digest: str | None = None

    def __str__(self):
        s = (f"ok level={LEVEL_NAMES[self.level]} trace={self.trace_id} "
             f"digest={self.trace_digest} segments={self.segments} "
             f"events={self.events} blobs={self.blobs}")
        if self.manifest_digest:
            s += f" manifest={self.manifest_digest}"
        return s


def _fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic_write(dest: Path, data: bytes) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".tmp-{dest.name}-{os.getpid()}")
    try:
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, dest)
        _fsync_dir(dest.parent)
    finally:
        tmp.unlink(missing_ok=True)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _segment_meta(seg) -> dict:
    return {"digest": seg.digest, "events": len(seg.events), "id": seg.id,
            "kind": seg.kind, "length": seg.length,
            "offset": seg.offset, "parents": list(seg.parents), "scope": seg.scope}


def build_manifest(encoded: EncodedTrace, binary: bytes | None) -> dict:
    return {
        "binary": None if binary is None else {
            "path": BIN_NAME, "sha256": _sha(binary), "size": len(binary)},
        "blobs": [{"path": f"{BLOBS_DIR}/{d}", "sha256": d, "size": len(b)}
                  for d, b in sorted(encoded.blobs.items())],
        "events": encoded.event_count,
        "format": "NVIF/1",
        "segments": [_segment_meta(s) for s in encoded.segments],
        "segments_count": len(encoded.segments),
        "trace": {"path": TEXT_NAME, "sha256": encoded.digest,
                  "size": len(encoded.text)},
        "trace_id": encoded.trace_id,
        "version": 1,
    }


def canonical_manifest_bytes(manifest: dict) -> bytes:
    return (json.dumps(manifest, sort_keys=True, separators=(",", ":"),
                       ensure_ascii=True) + "\n").encode("utf-8")


def write_bundle(dest: str | Path, trace: Trace | EncodedTrace, *,
                 with_binary: bool = True) -> dict:
    encoded = trace if isinstance(trace, EncodedTrace) else encode_trace(trace)
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    for digest, raw in sorted(encoded.blobs.items()):
        blob_path = dest / BLOBS_DIR / digest
        if blob_path.exists() and _sha(blob_path.read_bytes()) == digest:
            continue  # content-addressed and immutable: already stored
        atomic_write(blob_path, raw)
    binary = None
    parsed = None
    if with_binary:
        parsed = parse_text(encoded.text)
        binary = encode_binary(parsed)
    manifest = build_manifest(encoded, binary)
    atomic_write(dest / TEXT_NAME, encoded.text)
    if binary is not None:
        atomic_write(dest / BIN_NAME, binary)
    elif (dest / BIN_NAME).exists():
        (dest / BIN_NAME).unlink()
    atomic_write(dest / MANIFEST_NAME, canonical_manifest_bytes(manifest))
    return manifest


# ------------------------------------------------------------------ verify

def verify_text(data: bytes, level=0) -> Report:
    """Verify bare trace text. Level 2 is accepted but behaves as 1:
    deep checks need the surrounding bundle (use verify_path)."""
    lvl = parse_level(level)
    parsed = parse_text(data)
    if lvl >= 1:
        check_chain(parsed)
    return Report(min(lvl, 1), parsed.id, parsed.digest, len(parsed.segments),
                  parsed.event_count, len(parsed.blob_refs))


def _check_blobs(parsed: ParsedTrace, blobs_dir: Path) -> None:
    for ref in sorted(parsed.blob_refs):
        path = blobs_dir / ref
        if not path.is_file():
            raise NvifError("E111", f"missing blob {ref}")
        raw = path.read_bytes()
        if _sha(raw) != ref:
            raise NvifError("E111", f"blob {ref} content hash mismatch")
        if len(raw) <= BLOB_LIMIT:
            raise NvifError(
                "E114", f"blob {ref} is {len(raw)} bytes; values up to "
                f"{BLOB_LIMIT} bytes must be inline")


def _check_binary(parsed: ParsedTrace, path: Path) -> bytes:
    raw = path.read_bytes()
    expected = encode_binary(parsed)
    decode_binary(raw)
    if raw != expected:
        raise NvifError("E112", "derived binary differs from regeneration "
                                "from the canonical text (stale or corrupt)")
    return raw


def _verify_file(path: Path, level: int) -> Report:
    try:
        data = path.read_bytes()
    except OSError as e:
        raise NvifError("E100", f"cannot read {path}: {e}") from e
    parsed = parse_text(data)
    if level >= 1:
        check_chain(parsed)
    if level >= 2:
        if parsed.blob_refs:
            _check_blobs(parsed, path.parent / BLOBS_DIR)
        bin_path = path.with_name(path.name + ".bin")
        if bin_path.is_file():
            _check_binary(parsed, bin_path)
    return Report(level, parsed.id, parsed.digest, len(parsed.segments),
                  parsed.event_count, len(parsed.blob_refs))


def _verify_bundle(directory: Path, level: int) -> Report:
    text_path = directory / TEXT_NAME
    if not text_path.is_file():
        raise NvifError("E113", f"bundle {directory} has no {TEXT_NAME}")
    try:
        data = text_path.read_bytes()
    except OSError as e:
        raise NvifError("E100", f"cannot read {text_path}: {e}") from e
    parsed = parse_text(data)
    if level >= 1:
        check_chain(parsed)
    report = Report(level, parsed.id, parsed.digest, len(parsed.segments),
                    parsed.event_count, len(parsed.blob_refs))
    if level < 2:
        return report

    manifest_path = directory / MANIFEST_NAME
    if not manifest_path.is_file():
        raise NvifError("E113", "manifest.json is missing; bundle is not committed")
    raw_manifest = manifest_path.read_bytes()
    report.manifest_digest = _sha(raw_manifest)
    try:
        manifest = json.loads(raw_manifest.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise NvifError("E113", f"manifest is not valid JSON: {e}") from e
    if canonical_manifest_bytes(manifest) != raw_manifest:
        raise NvifError("E113", "manifest is not in canonical form")

    def bad(msg):
        raise NvifError("E113", f"manifest mismatch: {msg}")

    if manifest.get("format") != "NVIF/1" or manifest.get("version") != 1:
        bad("unsupported format/version")
    if manifest.get("trace_id") != parsed.id:
        bad("trace_id")
    if manifest.get("trace") != {"path": TEXT_NAME, "sha256": parsed.digest,
                                  "size": len(data)}:
        bad("trace entry (text digest/size)")
    if manifest.get("segments_count") != len(parsed.segments) or \
            manifest.get("events") != parsed.event_count:
        bad("segment/event counts")
    if manifest.get("segments") != [_segment_meta(s) for s in parsed.segments]:
        bad("segment table")

    _check_blobs(parsed, directory / BLOBS_DIR)
    listed = [b.get("sha256") for b in manifest.get("blobs", [])]
    if sorted(listed) != sorted(parsed.blob_refs):
        bad("blob inventory does not match blob references in the text")
    for entry in manifest.get("blobs", []):
        path = directory / entry.get("path", "")
        if entry.get("path") != f"{BLOBS_DIR}/{entry.get('sha256')}" or \
                not path.is_file() or path.stat().st_size != entry.get("size"):
            raise NvifError("E111", f"blob entry damaged: {entry}")

    bin_path = directory / BIN_NAME
    bin_entry = manifest.get("binary")
    if bin_entry is None:
        if bin_path.exists():
            bad("binary file present but manifest lists none")
    else:
        if not bin_path.is_file():
            raise NvifError("E112", "derived binary listed in manifest is missing")
        raw_bin = _check_binary(parsed, bin_path)
        if bin_entry != {"path": BIN_NAME, "sha256": _sha(raw_bin),
                         "size": len(raw_bin)}:
            bad("binary entry (digest/size)")

    allowed = {TEXT_NAME, BIN_NAME, MANIFEST_NAME}
    for p in sorted(directory.rglob("*")):
        if p.is_dir() or p.name.startswith(".tmp-"):
            continue
        rel = p.relative_to(directory).as_posix()
        if rel not in allowed and not (rel.startswith(f"{BLOBS_DIR}/")
                                       and "/" not in rel[len(BLOBS_DIR) + 1:]):
            raise NvifError("E113", f"unexpected file in bundle: {rel}")
    return report


def verify_path(path: str | Path, level=0) -> Report:
    lvl = parse_level(level)
    p = Path(path)
    if p.is_dir():
        return _verify_bundle(p, lvl)
    if p.is_file():
        return _verify_file(p, lvl)
    raise NvifError("E100", f"no such file or directory: {p}")

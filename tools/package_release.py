#!/usr/bin/env python3
"""Deterministic Nova release tarball (``.tar.gz``), stdlib only.

Builds a gzipped tar archive of the release tree whose bytes are a pure
function of the file *contents*:

* included by default (repo-relative): ``spec/``, ``src/``, ``tools/``,
  ``tests/``, ``conformance/``, ``examples/``, ``docs/``, ``stdlib/``,
  ``proofs/``, ``bench/`` and ``README.md`` (an include entry of
  ``README`` is accepted as an alias for ``README.md``);
* excluded anywhere in the tree: any path component named ``target``,
  ``__pycache__``, ``.git`` or ``dist``, any ``*.key`` file, and core
  dumps (``core`` / ``core.<pid>`` -- note that legitimate sources such
  as ``stdlib/core.md`` are *not* core dumps and are kept);
* entries are sorted by archive name (directory entries included, so
  empty directories survive);
* every tar header is normalised: ``mtime=0``, ``uid=0``, ``gid=0``,
  empty ``uname``/``gname``, and mode ``0755`` for directories and
  executable files, ``0644`` otherwise (source modes only contribute
  their executable bit, so umask variations cannot leak in);
* the gzip wrapper uses ``mtime=0`` and no embedded filename, at a
  fixed compression level.

The archive also contains a generated ``manifest.json`` at its root
(kept in sorted position with the other entries; it does not list
itself).  Its format is::

    {"format": "nova-release-manifest/1",
     "files": [{"path": "README.md", "sha256": "<hex>", "size": 123},
               ...]}

with ``files`` sorted by ``path`` and one entry per regular file in
the archive (symlinks carry an extra ``"type": "symlink"`` field and
the SHA-256 of their target path).  The JSON is emitted with sorted
keys, so identical inputs give identical manifest bytes.

Usage:
    python3 tools/package_release.py [--root DIR] [--out FILE]
                                     [--include DIR-OR-FILE ...] [--json]

``--root`` defaults to the repository root (the parent of ``tools/``).
``--out`` defaults to ``<root>/dist/nova-release.tar.gz``; a relative
``--out`` is resolved against ``--root``.  ``--include`` may be repeated
to replace (not extend) the default include list.  If the output file
lies inside the included tree it is excluded from the archive, so a
rebuild can never package its previous output.

Exit codes: 0 ok, 4 usage/IO (missing root/include, unsupported file
type, unwritable output).
"""
from __future__ import annotations

import argparse
import fnmatch
import gzip
import hashlib
import io
import json
import os
import re
import sys
import tarfile
from dataclasses import dataclass, field
from pathlib import Path

MANIFEST_FORMAT = "nova-release-manifest/1"
MANIFEST_NAME = "manifest.json"
DEFAULT_OUT_NAME = "nova-release.tar.gz"
GZIP_COMPRESSLEVEL = 9

EXIT_OK, EXIT_USAGE = 0, 4

DEFAULT_INCLUDE: tuple[str, ...] = (
    "spec",
    "src",
    "tools",
    "tests",
    "conformance",
    "examples",
    "docs",
    "stdlib",
    "proofs",
    "bench",
    "README.md",
)

# Any path component with one of these names is pruned, at any depth.
EXCLUDED_DIR_NAMES = frozenset({"target", "__pycache__", ".git", "dist"})
# Basename patterns for excluded files.
EXCLUDED_FILE_PATTERNS: tuple[str, ...] = ("*.key",)
# Core dumps: "core" or "core.<pid>" (e.g. core.709725).  Deliberately
# not "core.*": stdlib/core.md and stdlib/core.nova are sources.
_CORE_DUMP_RE = re.compile(r"core(?:\.\d+)?")


def is_excluded(rel_posix: str) -> bool:
    """True if a repo-relative posix path is excluded from the release.

    Excluded: any component in :data:`EXCLUDED_DIR_NAMES`, a ``*.key``
    basename, or a core-dump basename (``core`` / ``core.<digits>``).
    """
    parts = [p for p in rel_posix.split("/") if p not in ("", ".")]
    if not parts:
        return True
    if any(part in EXCLUDED_DIR_NAMES for part in parts):
        return True
    name = parts[-1]
    if _CORE_DUMP_RE.fullmatch(name):
        return True
    return any(fnmatch.fnmatchcase(name, pat)
               for pat in EXCLUDED_FILE_PATTERNS)


def _norm(path: Path) -> Path:
    """Normalised absolute path without requiring existence."""
    return Path(os.path.normpath(str(Path(path).absolute())))


def sha256_file(path: Path) -> str:
    """SHA-256 hex digest of a file, read in fixed-size chunks."""
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


@dataclass(frozen=True)
class CollectedEntry:
    """One archive entry: a directory, regular file, or symlink."""

    arcname: str  # repo-relative posix path, no trailing slash
    kind: str  # "dir" | "file" | "symlink"
    size: int = 0
    sha256: str | None = None  # regular files; for symlinks, of the target
    executable: bool = False
    linkname: str = ""


@dataclass(frozen=True)
class PackageResult:
    root: Path
    out: Path
    sha256: str  # of the finished .tar.gz
    size: int  # of the finished .tar.gz
    entries: tuple[CollectedEntry, ...] = ()
    manifest: dict = field(default_factory=dict)

    @property
    def files(self) -> tuple[CollectedEntry, ...]:
        """Manifest-listed (non-directory) entries, in sorted order."""
        return tuple(e for e in self.entries if e.kind != "dir")

    @property
    def file_count(self) -> int:
        return len(self.files)


# --------------------------------------------------------------------------
# collection
# --------------------------------------------------------------------------


def _valid_include(root: Path, inc: str) -> tuple[Path, str]:
    """Resolve one include entry to (absolute path, archive name)."""
    if not inc or inc == ".":
        raise ValueError(f"invalid include entry: {inc!r}")
    if os.path.isabs(inc) or inc == ".." or inc.startswith("../"):
        raise ValueError(f"include entry must be repo-relative: {inc!r}")
    candidate = root / inc
    arcname = inc
    if not os.path.lexists(candidate):
        # "README" is shorthand for the repo's README.md.
        md_candidate = root / (inc + ".md")
        if md_candidate.is_file():
            return md_candidate, inc + ".md"
        raise FileNotFoundError(f"include path not found: {inc}")
    return candidate, arcname


def collect_entries(root: Path, include: tuple[str, ...] = DEFAULT_INCLUDE,
                    exclude_path: Path | None = None,
                    ) -> tuple[CollectedEntry, ...]:
    """Collect the sorted archive entries under ``root``.

    ``exclude_path`` (normally the output file) is skipped if it lies
    inside the included tree.  Raises ``FileNotFoundError`` for a
    missing include entry and ``ValueError`` for an entry that is
    neither a regular file, directory, nor symlink.
    """
    root = _norm(Path(root))
    skip = _norm(exclude_path) if exclude_path is not None else None
    found: dict[str, CollectedEntry] = {}

    def add(entry: CollectedEntry) -> None:
        found[entry.arcname] = entry

    def add_file(abs_path: Path, arcname: str) -> None:
        if skip is not None and _norm(abs_path) == skip:
            return
        st = os.lstat(abs_path)
        add(CollectedEntry(
            arcname=arcname, kind="file", size=st.st_size,
            sha256=sha256_file(abs_path),
            executable=bool(st.st_mode & 0o111)))

    def add_symlink(abs_path: Path, arcname: str) -> None:
        target = os.readlink(abs_path)
        add(CollectedEntry(
            arcname=arcname, kind="symlink", size=0,
            sha256=hashlib.sha256(target.encode("utf-8")).hexdigest(),
            linkname=target))

    def walk(abs_dir: Path, arcname: str) -> None:
        with os.scandir(abs_dir) as it:
            children = sorted(it, key=lambda e: e.name)
        for child in children:
            child_arc = f"{arcname}/{child.name}" if arcname else child.name
            if is_excluded(child_arc):
                continue
            child_path = Path(child.path)
            if child.is_symlink():
                add_symlink(child_path, child_arc)
            elif child.is_dir(follow_symlinks=False):
                add(CollectedEntry(arcname=child_arc, kind="dir"))
                walk(child_path, child_arc)
            elif child.is_file(follow_symlinks=False):
                add_file(child_path, child_arc)
            else:
                raise ValueError(
                    f"unsupported file type (not file/dir/symlink): "
                    f"{child_arc}")

    for inc in include:
        abs_path, arcname = _valid_include(root, inc)
        if is_excluded(arcname):
            continue
        if abs_path.is_symlink():
            add_symlink(abs_path, arcname)
        elif abs_path.is_dir():
            add(CollectedEntry(arcname=arcname, kind="dir"))
            walk(abs_path, arcname)
        elif abs_path.is_file():
            add_file(abs_path, arcname)
        else:
            raise ValueError(
                f"unsupported file type (not file/dir/symlink): {arcname}")

    return tuple(sorted(found.values(), key=lambda e: e.arcname))


# --------------------------------------------------------------------------
# manifest
# --------------------------------------------------------------------------


def build_manifest(files: tuple[CollectedEntry, ...]
                   | list[CollectedEntry]) -> dict:
    """Manifest dict for the given non-directory entries (sorted)."""
    entries = []
    for e in sorted(files, key=lambda x: x.arcname):
        item: dict = {"path": e.arcname, "sha256": e.sha256, "size": e.size}
        if e.kind == "symlink":
            item["type"] = "symlink"
        entries.append(item)
    return {"format": MANIFEST_FORMAT, "files": entries}


def manifest_bytes(manifest: dict) -> bytes:
    """Canonical manifest JSON bytes (sorted keys, trailing newline)."""
    text = json.dumps(manifest, indent=2, sort_keys=True,
                      ensure_ascii=False) + "\n"
    return text.encode("utf-8")


# --------------------------------------------------------------------------
# archive writing
# --------------------------------------------------------------------------


def _tarinfo_for(entry: CollectedEntry) -> tarfile.TarInfo:
    """A fully normalised TarInfo: no host, time, or umask leakage."""
    info = tarfile.TarInfo(name=entry.arcname)
    info.mtime = 0
    info.uid = 0
    info.gid = 0
    info.uname = ""
    info.gname = ""
    if entry.kind == "dir":
        info.name = entry.arcname + "/"
        info.type = tarfile.DIRTYPE
        info.mode = 0o755
        info.size = 0
    elif entry.kind == "symlink":
        info.type = tarfile.SYMTYPE
        info.linkname = entry.linkname
        info.mode = 0o777
        info.size = 0
    else:
        info.type = tarfile.REGTYPE
        info.mode = 0o755 if entry.executable else 0o644
        info.size = entry.size
    return info


def build_package(root: Path,
                  out_path: Path | None = None,
                  include: tuple[str, ...] = DEFAULT_INCLUDE,
                  ) -> PackageResult:
    """Write the deterministic ``.tar.gz`` and return its result.

    ``out_path`` defaults to ``<root>/dist/nova-release.tar.gz``; a
    relative ``out_path`` is resolved against ``root``.
    """
    root = Path(root).resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"repo root not found: {root}")
    if out_path is None:
        out = root / "dist" / DEFAULT_OUT_NAME
    else:
        out = Path(out_path)
        out = out.resolve() if out.is_absolute() else _norm(root / out)

    entries = collect_entries(root, include, exclude_path=out)
    if any(e.arcname == MANIFEST_NAME for e in entries):
        raise ValueError(
            f"generated {MANIFEST_NAME} would collide with an included "
            "file of the same name")
    files = tuple(e for e in entries if e.kind != "dir")
    manifest = build_manifest(files)
    data = manifest_bytes(manifest)
    manifest_entry = CollectedEntry(
        arcname=MANIFEST_NAME, kind="file", size=len(data),
        sha256=hashlib.sha256(data).hexdigest())
    everything = sorted((*entries, manifest_entry),
                        key=lambda e: e.arcname)

    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "wb") as raw:
        with gzip.GzipFile(filename="", mode="wb",
                           compresslevel=GZIP_COMPRESSLEVEL, mtime=0,
                           fileobj=raw) as gz:
            with tarfile.open(fileobj=gz, mode="w",
                              format=tarfile.PAX_FORMAT) as tf:
                for entry in everything:
                    info = _tarinfo_for(entry)
                    if entry.arcname == MANIFEST_NAME:
                        tf.addfile(info, io.BytesIO(data))
                    elif entry.kind == "file":
                        with open(root / entry.arcname, "rb") as fh:
                            tf.addfile(info, fh)
                    else:  # dir / symlink: header only
                        tf.addfile(info)
    return PackageResult(root=root, out=out, sha256=sha256_file(out),
                         size=out.stat().st_size, entries=entries,
                         manifest=manifest)


# Backwards-friendly alias.
build_release = build_package


# --------------------------------------------------------------------------
# reporting / CLI
# --------------------------------------------------------------------------


def format_text(result: PackageResult) -> str:
    lines = [
        f"out={result.out}",
        f"files={result.file_count} bytes={result.size}",
        f"sha256={result.sha256}",
        f"manifest={MANIFEST_NAME}",
        "ok=yes",
    ]
    return "\n".join(lines) + "\n"


def format_json(result: PackageResult) -> str:
    payload = {
        "root": str(result.root),
        "out": str(result.out),
        "ok": True,
        "sha256": result.sha256,
        "size": result.size,
        "file_count": result.file_count,
        "manifest": MANIFEST_NAME,
        "format": MANIFEST_FORMAT,
        "files": result.manifest.get("files", []),
    }
    return json.dumps(payload, indent=2, sort_keys=True,
                      ensure_ascii=False) + "\n"


def _default_root() -> Path:
    here = Path(__file__).resolve().parent.parent
    if (here / "README.md").is_file():
        return here
    return Path.cwd().resolve()


class _Parser(argparse.ArgumentParser):
    def error(self, message):  # argparse exits 2 by default; use usage=4
        self.print_usage(sys.stderr)
        print(f"{self.prog}: error: {message}", file=sys.stderr)
        raise SystemExit(EXIT_USAGE)


def main(argv: list[str] | None = None) -> int:
    ap = _Parser(prog="package_release",
                 description="Build the deterministic Nova release "
                             "tarball (sorted entries, mtime/uid/gid 0, "
                             "gzip mtime 0, manifest.json with SHA-256 "
                             "per file). Stdlib only.")
    ap.add_argument("--root", type=Path, default=None,
                    help="repo root (default: parent of tools/)")
    ap.add_argument("--out", "-o", type=Path, default=None,
                    help="output .tar.gz (default: ROOT/dist/"
                         + DEFAULT_OUT_NAME + "; relative paths are "
                         "resolved against --root)")
    ap.add_argument("--include", action="append", default=None,
                    metavar="PATH",
                    help="repo-relative dir/file to include; repeatable, "
                         "replaces the default include list "
                         "(" + ", ".join(DEFAULT_INCLUDE) + ")")
    ap.add_argument("--json", action="store_true",
                    help="emit the report as JSON")
    args = ap.parse_args(argv)

    root = args.root.resolve() if args.root else _default_root()
    include = tuple(args.include) if args.include else DEFAULT_INCLUDE
    try:
        result = build_package(root, args.out, include)
    except (OSError, ValueError, tarfile.TarError) as e:
        print(f"ERROR {e}", file=sys.stderr)
        return EXIT_USAGE
    sys.stdout.write(format_json(result) if args.json
                     else format_text(result))
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())

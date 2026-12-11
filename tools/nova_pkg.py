#!/usr/bin/env python3
"""Nova package manifest validator and deterministic lockfile tool.

Manifest schema (``nova.toml``, v1)
-----------------------------------
A Cargo-inspired schema; this tool is its current reference validator.

    [package]                  required table
    name    = "my-pkg"         required, ^[a-z]([a-z0-9]|[-_](?=[a-z0-9]))*$
    version = "0.1.0"          required, strict SemVer core (+pre/+build)
    edition = "2021"           required, one of SUPPORTED_EDITIONS
    description / license      optional strings
    publish                    optional bool

    [lib]                      optional table {name?, path?}
    [[bin]]                    optional table or array of tables {name?, path?}
                               path: non-empty relative path string

    [dependencies]             optional table, name -> version req string
                               or table {version?, path?, git?, package?,
                                         features?, optional?,
                                         default-features?}
                               path+git are mutually exclusive; at least
                               one of version/path/git is required.
                               ``path`` points at a directory containing
                               nova.toml (or at the nova.toml file itself).
                               ``package`` renames the dependency.

    [features]                 optional table, name -> list of refs:
                               "other-feature" | "dep:<dep>" |
                               "<dep>/<feature>"

Unknown keys at the top level or in package/lib/bin/dependency tables
are errors (PKG007 / PKG008 / PKG009), so typos cannot slip through.
A package with neither ``[lib]`` nor ``[[bin]]`` is valid, as is one
with only a ``[lib]``.

Lockfile (``nova.lock``)
------------------------
Generated deterministically: packages sorted by (name, version, source),
dependencies and features sorted, checksums are SHA-256 of the canonical
JSON of each package entry, and there are no timestamps or host paths
(path sources are relative to the root manifest directory).  Generating
twice from equivalent manifests (any declaration order) yields identical
bytes.  There is no registry/index access: a version-only dependency is
resolved to the lowest version, derived from the requirements
themselves, that satisfies every requirement placed on it (the diamond
case); git dependencies without a version resolve to 0.0.0.

``--locked`` compares the lockfile byte-for-byte with a fresh
generation: LOCK001 when the lockfile is missing, LOCK002 when it
differs (stale, hand-edited, or non-canonical formatting).

Resolution unifies a dependency reached along several paths (diamond)
into a single package: requested features are unioned, the default
feature is enabled when any requirer does not disable it, and a
conflicting source/version is PKG013.  Optional dependencies are
included only when an enabled feature enables them (``dep:<name>`` or
``<name>/<feature>``).  Dependency cycles are PKG012.

Usage:
    python3 tools/nova_pkg.py [--manifest PATH] [--json]
    python3 tools/nova_pkg.py --resolve     [--manifest PATH] [--json]
    python3 tools/nova_pkg.py --lock        [--lockfile PATH] [--json]
    python3 tools/nova_pkg.py --locked      [--lockfile PATH] [--json]

Exit status: 0 = ok, 1 = validation/lock failure, 2 = I/O or usage error.
Stdlib only (tomllib, Python 3.11+).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

SUPPORTED_EDITIONS = ("2021", "2024")
LOCKFILE_NAME = "nova.lock"
MANIFEST_NAME = "nova.toml"
LOCK_FORMAT_VERSION = 1

_NAME_RE = re.compile(r"^[a-z](?:[a-z0-9]|[-_](?=[a-z0-9]))*$")
_NAME_MAX = 64
_FEATURE_RE = re.compile(r"^[a-z][a-z0-9_-]*$")
_SEMVER_RE = re.compile(
    r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:-((?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*)"
    r"(?:\.(?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*))*))?"
    r"(?:\+([0-9a-zA-Z-]+(?:\.[0-9a-zA-Z-]+)*))?$")
_REQ_PART_RE = re.compile(
    r"^\s*(>=|<=|=|>|<|~|\^)?\s*"
    r"(0|[1-9]\d*)(?:\.(0|[1-9]\d*))?(?:\.(0|[1-9]\d*))?"
    r"(?:-([0-9a-zA-Z-]+(?:\.[0-9a-zA-Z-]+)*))?"
    r"(?:\+([0-9a-zA-Z-]+(?:\.[0-9a-zA-Z-]+)*))?\s*$")

_TOP_KEYS = {"package", "lib", "bin", "dependencies", "features"}
_PACKAGE_KEYS = {"name", "version", "edition", "description", "license",
                 "publish"}
_TARGET_KEYS = {"name", "path"}
_DEP_KEYS = {"version", "path", "git", "package", "features", "optional",
             "default-features"}


# --------------------------------------------------------------------------
# Versions and version requirements

@dataclass(frozen=True)
class Version:
    core: tuple[int, int, int]
    prerelease: tuple[str, ...] = ()
    build: str = ""

    def __str__(self) -> str:
        s = ".".join(str(n) for n in self.core)
        if self.prerelease:
            s += "-" + ".".join(self.prerelease)
        if self.build:
            s += "+" + self.build
        return s

    def without_build(self) -> "Version":
        return Version(self.core, self.prerelease, "")


def _pre_key(pre: tuple[str, ...]):
    # No prerelease sorts after any prerelease; numeric identifiers
    # sort before alphanumeric ones and compare numerically.
    if not pre:
        return (1,)
    out = []
    for ident in pre:
        if ident.isdigit():
            out.append((0, int(ident), ""))
        else:
            out.append((1, 0, ident))
    return (0, tuple(out))


def version_key(v: Version):
    return (v.core, _pre_key(v.prerelease))


def cmp_version(a: Version, b: Version) -> int:
    ka, kb = version_key(a), version_key(b)
    return (ka > kb) - (ka < kb)


def parse_version(text) -> Version | None:
    """Strict SemVer parse; None when invalid (or not a string)."""
    if not isinstance(text, str):
        return None
    m = _SEMVER_RE.match(text)
    if not m:
        return None
    core = (int(m.group(1)), int(m.group(2)), int(m.group(3)))
    pre = tuple(m.group(4).split(".")) if m.group(4) else ()
    return Version(core, pre, m.group(5) or "")


@dataclass(frozen=True)
class Comparator:
    op: str                       # "", ^, ~, =, >=, <=, >, <
    core: tuple[int, int, int]    # zero-padded
    precision: int                # 1..3 components actually written
    prerelease: tuple[str, ...] = ()

    def bound(self) -> Version:
        return Version(self.core, self.prerelease)


def parse_version_req(text) -> list[Comparator] | None:
    """Parse a comma-separated requirement; None when invalid/empty."""
    if not isinstance(text, str) or not text.strip():
        return None
    out: list[Comparator] = []
    for part in text.split(","):
        m = _REQ_PART_RE.match(part)
        if not m:
            return None
        nums = [g for g in m.groups()[1:4]]
        precision = 1 + sum(1 for g in nums[1:] if g is not None)
        core = tuple(int(g) if g is not None else 0 for g in nums)
        pre = tuple(m.group(5).split(".")) if m.group(5) else ()
        out.append(Comparator(m.group(1) or "", core, precision, pre))
    return out or None


def _caret_upper(c: Comparator) -> Version:
    a, b, d = c.core
    if c.precision == 1:
        return Version((a + 1, 0, 0))
    if c.precision == 2:
        return Version((a + 1, 0, 0) if a > 0 else (0, b + 1, 0))
    if a > 0:
        return Version((a + 1, 0, 0))
    if b > 0:
        return Version((0, b + 1, 0))
    return Version((0, 0, d + 1))


def _next_at_precision(core: tuple[int, int, int], precision: int):
    if precision == 1:
        return (core[0] + 1, 0, 0)
    if precision == 2:
        return (core[0], core[1] + 1, 0)
    return None


def _satisfies_one(v: Version, c: Comparator) -> bool:
    bound = c.bound()
    if c.op in ("", "^"):
        return cmp_version(v, bound) >= 0 and \
            cmp_version(v, _caret_upper(c)) < 0
    if c.op == "~":
        upper = Version((c.core[0] + 1, 0, 0)) if c.precision == 1 \
            else Version((c.core[0], c.core[1] + 1, 0))
        return cmp_version(v, bound) >= 0 and cmp_version(v, upper) < 0
    if c.op == "=":
        if c.precision == 3:
            return cmp_version(v, bound) == 0
        nxt = _next_at_precision(c.core, c.precision)
        return cmp_version(v, bound) >= 0 and \
            cmp_version(v, Version(nxt)) < 0
    if c.op == ">=":
        return cmp_version(v, bound) >= 0
    if c.op == "<=":
        if c.precision == 3:
            return cmp_version(v, bound) <= 0
        nxt = _next_at_precision(c.core, c.precision)
        return cmp_version(v, Version(nxt)) < 0
    if c.op == ">":
        if c.precision == 3:
            return cmp_version(v, bound) > 0
        nxt = _next_at_precision(c.core, c.precision)
        return cmp_version(v, Version(nxt)) >= 0
    if c.op == "<":
        return cmp_version(v, bound) < 0
    return False


def satisfies_req(v: Version, comparators: list[Comparator]) -> bool:
    return all(_satisfies_one(v, c) for c in comparators)


def version_satisfies_req(version_text: str, req_text: str) -> bool:
    v, req = parse_version(version_text), parse_version_req(req_text)
    return v is not None and req is not None and satisfies_req(v, req)


def minimal_satisfying(
        reqs: list[list[Comparator]]) -> Version | None:
    """Lowest candidate (from the reqs themselves) satisfying all reqs."""
    candidates = {Version((0, 0, 0))}
    for req in reqs:
        for c in req:
            candidates.add(c.bound())
    for cand in sorted(candidates, key=version_key):
        if all(satisfies_req(cand, r) for r in reqs):
            return cand.without_build()
    return None


# --------------------------------------------------------------------------
# Issues and manifest model

@dataclass
class Issue:
    severity: str                 # "error" | "warning"
    code: str
    message: str
    source: str | None = None

    def to_dict(self) -> dict:
        return {"severity": self.severity, "code": self.code,
                "message": self.message, "source": self.source}


@dataclass
class DepSpec:
    alias: str
    actual_name: str
    version_req_raw: str | None = None
    comparators: list[Comparator] | None = None
    path: str | None = None
    git: str | None = None
    features: tuple[str, ...] = ()
    optional: bool = False
    default_features: bool = True

    def signature(self) -> tuple:
        return (self.alias, self.actual_name, self.version_req_raw,
                self.path, self.git, self.features, self.optional,
                self.default_features)


@dataclass
class ManifestInfo:
    path: Path
    name: str | None = None
    version: Version | None = None
    edition: str | None = None
    description: str | None = None
    license: str | None = None
    lib: dict | None = None                # {"name": str, "path": str|None}
    bins: list[dict] = field(default_factory=list)
    deps: dict[str, DepSpec] = field(default_factory=dict)
    features: dict[str, list[str]] = field(default_factory=dict)
    # feature -> list of ("feature", name) | ("dep", alias) |
    #                    ("depfeature", alias, feature)
    feature_refs: dict[str, list[tuple]] = field(default_factory=dict)
    issues: list[Issue] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not any(i.severity == "error" for i in self.issues)

    @property
    def version_str(self) -> str | None:
        return str(self.version) if self.version else None

    def to_dict(self) -> dict:
        return {
            "path": str(self.path),
            "name": self.name,
            "version": self.version_str,
            "edition": self.edition,
            "lib": self.lib,
            "bins": [dict(b) for b in self.bins],
            "dependencies": sorted(self.deps),
            "features": sorted(self.features),
        }


def _valid_name(text) -> bool:
    return isinstance(text, str) and len(text) <= _NAME_MAX and \
        bool(_NAME_RE.match(text))


def _valid_feature(text) -> bool:
    return isinstance(text, str) and len(text) <= _NAME_MAX and \
        bool(_FEATURE_RE.match(text)) and \
        not text.endswith(("-", "_"))


def _check_target(raw, *, kind: str, source: str,
                  issues: list[Issue]) -> dict | None:
    """Validate one lib/bin table {name?, path?}; best-effort dict out."""
    if not isinstance(raw, dict):
        issues.append(Issue("error", "PKG008",
                            f"[{kind}] must be a table", source))
        return None
    bad = False
    for key in sorted(raw):
        if key not in _TARGET_KEYS:
            issues.append(Issue("error", "PKG008",
                                f"[{kind}] unknown key {key!r}", source))
            bad = True
    entry: dict = {"name": None, "path": None}
    if "name" in raw:
        if _valid_name(raw["name"]):
            entry["name"] = raw["name"]
        else:
            issues.append(Issue(
                "error", "PKG008",
                f"[{kind}] name {raw['name']!r} is not a valid name",
                source))
            bad = True
    if "path" in raw:
        p = raw["path"]
        if isinstance(p, str) and p.strip() and "\x00" not in p and \
                not os.path.isabs(p):
            entry["path"] = p
        else:
            issues.append(Issue(
                "error", "PKG008",
                f"[{kind}] path {p!r} must be a non-empty relative path",
                source))
            bad = True
    return None if bad and entry == {"name": None, "path": None} else entry


def _parse_feature_ref(ref: str) -> tuple | None:
    if ref.startswith("dep:"):
        dep = ref[4:]
        return ("dep", dep) if _valid_feature(dep) else None
    if "/" in ref:
        parts = ref.split("/")
        if len(parts) == 2 and _valid_feature(parts[0]) and \
                _valid_feature(parts[1]):
            return ("depfeature", parts[0], parts[1])
        return None
    return ("feature", ref) if _valid_feature(ref) else None


def _find_feature_cycle(features: dict[str, list[tuple]]) -> list[str] | None:
    """Return one plain-feature cycle (e.g. [a, b, a]) or None."""
    state: dict[str, int] = {}   # 1 = on stack, 2 = done
    stack: list[str] = []

    def visit(node: str) -> list[str] | None:
        state[node] = 1
        stack.append(node)
        for ref in features.get(node, []):
            if ref[0] != "feature" or ref[1] not in features:
                continue
            nxt = ref[1]
            if state.get(nxt) == 1:
                return stack[stack.index(nxt):] + [nxt]
            if state.get(nxt, 0) == 0:
                found = visit(nxt)
                if found:
                    return found
        stack.pop()
        state[node] = 2
        return None

    for name in sorted(features):
        if state.get(name, 0) == 0:
            found = visit(name)
            if found:
                return found
    return None


def validate_manifest_data(data, *, path: Path, source: str) -> ManifestInfo:
    """Schema-validate parsed TOML data. Collects all issues found."""
    info = ManifestInfo(path=path)
    issues = info.issues

    def err(code: str, msg: str) -> None:
        issues.append(Issue("error", code, msg, source))

    if not isinstance(data, dict):
        err("PKG001", "manifest root is not a TOML table")
        return info

    for key in sorted(data):
        if key not in _TOP_KEYS:
            err("PKG007", f"unknown top-level key {key!r} "
                          f"(allowed: {', '.join(sorted(_TOP_KEYS))})")

    # --- [package] ------------------------------------------------------
    pkg = data.get("package")
    if pkg is None:
        err("PKG002", "missing [package] table")
        pkg = {}
    elif not isinstance(pkg, dict):
        err("PKG002", "[package] must be a table")
        pkg = {}

    for key in sorted(pkg):
        if key not in _PACKAGE_KEYS:
            err("PKG006", f"[package] unknown key {key!r}")

    if "name" not in pkg:
        err("PKG003", "[package] name is required")
    elif _valid_name(pkg["name"]):
        info.name = pkg["name"]
    else:
        err("PKG003", f"[package] name {pkg['name']!r} is invalid "
                      f"(want ^[a-z]([a-z0-9]|[-_](?=[a-z0-9]))*$, "
                      f"<= {_NAME_MAX} chars)")

    if "version" not in pkg:
        err("PKG004", "[package] version is required")
    else:
        info.version = parse_version(pkg["version"])
        if info.version is None:
            err("PKG004", f"[package] version {pkg['version']!r} is not "
                          f"a valid SemVer version (want X.Y.Z)")

    if "edition" not in pkg:
        err("PKG005", "[package] edition is required")
    elif isinstance(pkg["edition"], str) and \
            pkg["edition"] in SUPPORTED_EDITIONS:
        info.edition = pkg["edition"]
    else:
        err("PKG005", f"[package] edition {pkg['edition']!r} is "
                      f"unsupported (want one of "
                      f"{', '.join(SUPPORTED_EDITIONS)}, as a string)")

    for key in ("description", "license"):
        if key in pkg:
            if isinstance(pkg[key], str) and pkg[key].strip():
                setattr(info, key, pkg[key])
            else:
                err("PKG006", f"[package] {key} must be a non-empty string")
    if "publish" in pkg and not isinstance(pkg["publish"], bool):
        err("PKG006", "[package] publish must be a boolean")

    # --- [lib] / [[bin]] -------------------------------------------------
    if "lib" in data:
        lib = _check_target(data["lib"], kind="lib", source=source,
                            issues=issues)
        if lib is not None:
            lib["name"] = lib["name"] or info.name
            info.lib = lib

    if "bin" in data:
        raw_bin = data["bin"]
        entries = raw_bin if isinstance(raw_bin, list) else [raw_bin]
        if not entries:
            err("PKG008", "[[bin]] must declare at least one binary")
        seen: dict[str, int] = {}
        for idx, raw in enumerate(entries):
            entry = _check_target(raw, kind="bin", source=source,
                                  issues=issues)
            if entry is None:
                continue
            entry["name"] = entry["name"] or info.name
            if entry["name"] is None:
                err("PKG008",
                    f"[[bin]] #{idx} has no name and [package] name "
                    f"is missing/invalid")
                continue
            if entry["name"] in seen:
                err("PKG008", f"duplicate [[bin]] name "
                              f"{entry['name']!r} (entries "
                              f"#{seen[entry['name']]} and #{idx})")
                continue
            seen[entry["name"]] = idx
            info.bins.append(entry)

    # --- [dependencies] --------------------------------------------------
    raw_deps = data.get("dependencies", {})
    if raw_deps is None:
        raw_deps = {}
    if not isinstance(raw_deps, dict):
        err("PKG009", "[dependencies] must be a table")
        raw_deps = {}

    for alias in sorted(raw_deps):
        raw = raw_deps[alias]
        if not _valid_name(alias):
            err("PKG009", f"dependency name {alias!r} is invalid")
            continue
        spec = DepSpec(alias=alias, actual_name=alias)
        where = f"[dependencies] {alias}"
        if isinstance(raw, str):
            spec.comparators = parse_version_req(raw)
            if spec.comparators is None:
                err("PKG009", f"{where}: version requirement {raw!r} "
                              f"is invalid")
                continue
            spec.version_req_raw = raw
        elif isinstance(raw, dict):
            bad = False
            for key in sorted(raw):
                if key not in _DEP_KEYS:
                    err("PKG009", f"{where}: unknown key {key!r}")
                    bad = True
            if "package" in raw:
                if _valid_name(raw["package"]):
                    spec.actual_name = raw["package"]
                else:
                    err("PKG009", f"{where}: package {raw['package']!r} "
                                  f"is not a valid name")
                    bad = True
            if "version" in raw:
                spec.comparators = parse_version_req(raw["version"])
                if spec.comparators is None:
                    err("PKG009", f"{where}: version requirement "
                                  f"{raw['version']!r} is invalid")
                    bad = True
                spec.version_req_raw = raw["version"] \
                    if isinstance(raw["version"], str) else None
            if "path" in raw:
                if isinstance(raw["path"], str) and raw["path"].strip() \
                        and "\x00" not in raw["path"]:
                    spec.path = raw["path"]
                else:
                    err("PKG009", f"{where}: path must be a non-empty "
                                  f"string")
                    bad = True
            if "git" in raw:
                if isinstance(raw["git"], str) and raw["git"].strip():
                    spec.git = raw["git"]
                else:
                    err("PKG009", f"{where}: git must be a non-empty "
                                  f"string")
                    bad = True
            if spec.path is not None and spec.git is not None:
                err("PKG009", f"{where}: path and git are mutually "
                              f"exclusive")
                bad = True
            if spec.comparators is None and spec.path is None and \
                    spec.git is None:
                err("PKG009", f"{where}: one of version, path or git "
                              f"is required")
                bad = True
            if "features" in raw:
                feats = raw["features"]
                if not isinstance(feats, list) or \
                        any(not _valid_feature(f) for f in feats):
                    err("PKG009", f"{where}: features must be a list "
                                  f"of feature names")
                    bad = True
                elif len(set(feats)) != len(feats):
                    err("PKG009", f"{where}: duplicate feature names")
                    bad = True
                else:
                    spec.features = tuple(feats)
            for key, attr in (("optional", "optional"),
                              ("default-features", "default_features")):
                if key in raw:
                    if isinstance(raw[key], bool):
                        setattr(spec, attr, raw[key])
                    else:
                        err("PKG009", f"{where}: {key} must be a boolean")
                        bad = True
            if bad and spec.comparators is None and spec.path is None \
                    and spec.git is None:
                continue
        else:
            err("PKG009", f"{where}: must be a version string or a table")
            continue
        info.deps[alias] = spec

    # --- [features] -------------------------------------------------------
    raw_feats = data.get("features", {})
    if raw_feats is None:
        raw_feats = {}
    if not isinstance(raw_feats, dict):
        err("PKG010", "[features] must be a table")
        raw_feats = {}

    for fname in sorted(raw_feats):
        raw = raw_feats[fname]
        if not _valid_feature(fname):
            err("PKG010", f"feature name {fname!r} is invalid")
            continue
        if not isinstance(raw, list) or \
                any(not isinstance(r, str) for r in raw):
            err("PKG010", f"[features] {fname}: must be a list of strings")
            continue
        if len(set(raw)) != len(raw):
            err("PKG010", f"[features] {fname}: duplicate entries")
            continue
        refs: list[tuple] = []
        bad = False
        for ref in raw:
            parsed = _parse_feature_ref(ref)
            if parsed is None:
                err("PKG010", f"[features] {fname}: invalid reference "
                              f"{ref!r} (want feature, dep:<dep> or "
                              f"<dep>/<feature>)")
                bad = True
                continue
            if parsed[0] == "feature" and parsed[1] not in raw_feats:
                err("PKG010", f"[features] {fname}: unknown feature "
                              f"{parsed[1]!r}")
                bad = True
            if parsed[0] in ("dep", "depfeature") and \
                    parsed[1] not in info.deps:
                err("PKG010", f"[features] {fname}: {ref!r} refers to "
                              f"unknown dependency {parsed[1]!r}")
                bad = True
            refs.append(parsed)
        if not bad:
            info.features[fname] = list(raw)
            info.feature_refs[fname] = refs

    cycle = _find_feature_cycle(info.feature_refs)
    if cycle:
        err("PKG011", "feature cycle: " + " -> ".join(cycle))

    return info


@dataclass
class Report:
    manifest_path: Path
    info: ManifestInfo | None = None
    issues: list[Issue] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not any(i.severity == "error" for i in self.issues)

    def codes(self) -> list[str]:
        return [i.code for i in self.issues]


def load_manifest(path: Path, *, source: str | None = None) -> Report:
    """Read + TOML-parse + schema-validate one nova.toml.

    Raises OSError for I/O problems; a TOML syntax error is reported
    as PKG001 instead.
    """
    p = Path(path)
    src = source if source is not None else str(p)
    raw = p.read_bytes()
    try:
        data = tomllib.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        return Report(p, None,
                      [Issue("error", "PKG001",
                             f"manifest is not valid TOML: {exc}", src)])
    info = validate_manifest_data(data, path=p, source=src)
    return Report(p, info, list(info.issues))


def validate_manifest(path) -> Report:
    return load_manifest(Path(path))


def resolve_manifest_path(given: str | Path | None) -> Path:
    """Positional/--manifest value -> nova.toml path (dir aware)."""
    p = Path(given) if given is not None else Path("nova.toml")
    if p.is_dir():
        p = p / MANIFEST_NAME
    return p


# --------------------------------------------------------------------------
# Resolution (path/registry/git deps, diamond unification)

@dataclass
class ResolvedPackage:
    name: str
    version: Version
    source: str                    # display form stored in the lockfile
    kind: str                      # "path" | "registry" | "git"
    manifest: ManifestInfo | None = None
    canonical_key: str | None = None       # resolved manifest path (path)
    git_url: str | None = None
    requirers: set[str] = field(default_factory=set)
    dep_names: set[str] = field(default_factory=set)
    requested_features: set[str] = field(default_factory=set)
    default_enabled: bool = False
    features_enabled: set[str] = field(default_factory=set)
    version_reqs: list[list[Comparator]] = field(default_factory=list)


@dataclass
class Resolution:
    root: ManifestInfo
    root_dir: Path
    packages: dict[str, ResolvedPackage] = field(default_factory=dict)
    issues: list[Issue] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not any(i.severity == "error" for i in self.issues)

    def sorted_packages(self) -> list[ResolvedPackage]:
        return sorted(self.packages.values(),
                      key=lambda p: (p.name, str(p.version), p.source))


def _expand_features(info: ManifestInfo, seed: set[str]):
    """Feature closure -> (enabled features, enabled dep aliases,
    forwarded {dep alias: {feature, ...}})."""
    enabled: set[str] = set()
    enabled_deps: set[str] = set()
    forwarded: dict[str, set[str]] = {}

    def visit(fname: str, stack: tuple[str, ...]) -> None:
        if fname in enabled or fname in stack:
            return
        if fname not in info.feature_refs:
            return
        enabled.add(fname)
        for ref in info.feature_refs[fname]:
            if ref[0] == "feature":
                visit(ref[1], stack + (fname,))
            elif ref[0] == "dep":
                enabled_deps.add(ref[1])
            else:  # depfeature
                enabled_deps.add(ref[1])
                forwarded.setdefault(ref[1], set()).add(ref[2])

    for name in sorted(seed):
        visit(name, ())
    return enabled, enabled_deps, forwarded


class Resolver:
    def __init__(self, root: ManifestInfo, root_dir: Path):
        self.root = root
        self.root_dir = Path(root_dir)
        self.issues: list[Issue] = list(root.issues)
        self.packages: dict[str, ResolvedPackage] = {}
        self._manifest_cache: dict[str, ManifestInfo] = {}
        self._processed_reqs: set[tuple] = set()
        self._reported_cycles: set[tuple[str, ...]] = set()
        root_key = str(Path(root.path).resolve())
        self._manifest_cache[root_key] = root
        root_pkg = ResolvedPackage(
            name=root.name or "", version=root.version or Version((0, 0, 0)),
            source="path:.", kind="path", manifest=root,
            canonical_key=root_key, default_enabled=True)
        if root.name:
            self.packages[root.name] = root_pkg

    # -- helpers ---------------------------------------------------------
    def _source(self, path: Path) -> str:
        try:
            return path.relative_to(self.root_dir).as_posix()
        except ValueError:
            return os.path.relpath(path, self.root_dir).replace(os.sep, "/")

    def _err(self, code: str, msg: str, source: str | None = None) -> None:
        self.issues.append(Issue("error", code, msg, source))

    def _load_path_manifest(self, manifest_path: Path,
                            requirer: str) -> ManifestInfo | None:
        key = str(manifest_path.resolve())
        if key in self._manifest_cache:
            return self._manifest_cache[key]
        src = self._source(manifest_path)
        if not manifest_path.is_file():
            self._err("PKG014",
                      f"dependency of {requirer!r}: no manifest at "
                      f"{src}", src)
            # Cache a stub so repeated requests do not re-report.
            stub = ManifestInfo(path=manifest_path)
            self._manifest_cache[key] = stub
            return None
        try:
            report = load_manifest(manifest_path, source=src)
        except OSError as exc:
            self._err("PKG014",
                      f"dependency of {requirer!r}: cannot read {src}: "
                      f"{exc.strerror or exc}", src)
            return None
        self.issues.extend(report.issues)
        if report.info is None:
            self._manifest_cache[key] = ManifestInfo(path=manifest_path)
            return None
        self._manifest_cache[key] = report.info
        return report.info

    def _snapshot(self):
        return tuple(
            (name, str(p.version), p.source, p.kind,
             tuple(sorted(p.requirers)),
             tuple(sorted(p.requested_features)), p.default_enabled,
             tuple(sorted(p.dep_names)),
             tuple(sorted(p.features_enabled)))
            for name, p in sorted(self.packages.items()))

    # -- requirement merging ---------------------------------------------
    def _merge_req(self, spec: DepSpec, requirer: ResolvedPackage,
                   requirer_dir: Path) -> str | None:
        """Merge one dependency requirement; return actual name or None."""
        req_key = (requirer.name, spec.signature())
        already = req_key in self._processed_reqs
        self._processed_reqs.add(req_key)
        actual = spec.actual_name
        existing = self.packages.get(actual)

        if spec.path is not None:
            target = Path(spec.path)
            if not target.is_absolute():
                target = requirer_dir / target
            manifest_path = target if target.suffix == ".toml" \
                else target / MANIFEST_NAME
            manifest_path = Path(os.path.normpath(manifest_path))
            info = self._load_path_manifest(manifest_path, requirer.name)
            if info is None or info.name is None or info.version is None:
                if not already:
                    self._err(
                        "PKG014",
                        f"[dependencies] {spec.alias} of "
                        f"{requirer.name!r}: path manifest at "
                        f"{self._source(manifest_path)} has no valid "
                        f"[package] name/version",
                        self._source(manifest_path))
                return None
            if info.name != actual:
                if not already:
                    self._err(
                        "PKG013",
                        f"[dependencies] {spec.alias} of "
                        f"{requirer.name!r}: path manifest is package "
                        f"{info.name!r}, not {actual!r}",
                        self._source(manifest_path))
                return None
            if spec.comparators is not None and \
                    not satisfies_req(info.version, spec.comparators):
                if not already:
                    self._err(
                        "PKG013",
                        f"[dependencies] {spec.alias} of "
                        f"{requirer.name!r}: version "
                        f"{info.version} does not satisfy "
                        f"{spec.version_req_raw!r}",
                        self._source(manifest_path))
                return None
            if not already:
                for feat in spec.features:
                    if feat != "default" and feat not in info.features:
                        self._err(
                            "PKG010",
                            f"[dependencies] {spec.alias} of "
                            f"{requirer.name!r}: package {actual!r} has "
                            f"no feature {feat!r}",
                            self._source(manifest_path))
            rel_dir = os.path.relpath(
                manifest_path.parent, self.root_dir).replace(os.sep, "/")
            source = f"path:{rel_dir}"
            key = str(manifest_path.resolve())
            if existing is not None:
                if existing.kind != "path" or \
                        existing.canonical_key != key:
                    if not already:
                        self._err(
                            "PKG013",
                            f"conflicting sources for package "
                            f"{actual!r}: {existing.source!r} vs "
                            f"{source!r} (required by "
                            f"{requirer.name!r})")
                    return None
                if existing.version != info.version:
                    if not already:
                        self._err(
                            "PKG013",
                            f"conflicting versions for package "
                            f"{actual!r}: {existing.version} vs "
                            f"{info.version}")
                    return None
            else:
                existing = ResolvedPackage(
                    name=actual, version=info.version, source=source,
                    kind="path", manifest=info, canonical_key=key)
                self.packages[actual] = existing
        elif spec.git is not None:
            source = f"git:{spec.git}"
            if existing is not None and (existing.kind != "git" or
                                         existing.git_url != spec.git):
                if not already:
                    self._err(
                        "PKG013",
                        f"conflicting sources for package {actual!r}: "
                        f"{existing.source!r} vs {source!r} "
                        f"(required by {requirer.name!r})")
                return None
            if existing is None:
                version = Version((0, 0, 0))
                if spec.comparators is not None:
                    version = minimal_satisfying([spec.comparators]) \
                        or Version((0, 0, 0))
                existing = ResolvedPackage(
                    name=actual, version=version, source=source,
                    kind="git", git_url=spec.git)
                self.packages[actual] = existing
        else:  # registry / version-only
            if existing is not None and existing.kind != "registry":
                if not already:
                    self._err(
                        "PKG013",
                        f"conflicting sources for package {actual!r}: "
                        f"{existing.source!r} vs 'registry' "
                        f"(required by {requirer.name!r})")
                return None
            if existing is None:
                existing = ResolvedPackage(
                    name=actual, version=Version((0, 0, 0)),
                    source="registry", kind="registry")
                self.packages[actual] = existing
            if spec.comparators is not None and not already:
                existing.version_reqs.append(list(spec.comparators))
            if existing.version_reqs:
                merged = minimal_satisfying(existing.version_reqs)
                if merged is None:
                    if not already:
                        reqs = ", ".join(
                            spec.version_req_raw or "?"
                            for spec in [spec])
                        self._err(
                            "PKG013",
                            f"package {actual!r}: no version satisfies "
                            f"all requirements (latest from "
                            f"{requirer.name!r}: {reqs})")
                    return None
                existing.version = merged

        existing.requirers.add(requirer.name)
        existing.requested_features.update(spec.features)
        if spec.default_features:
            existing.default_enabled = True
        requirer.dep_names.add(actual)
        return actual

    # -- main fixpoint -----------------------------------------------------
    def resolve(self) -> Resolution:
        if not self.root.name or self.root.version is None:
            return Resolution(self.root, self.root_dir,
                              self.packages, self.issues)

        for _ in range(100):
            before = self._snapshot()

            # Phase A: feature closures for every resolved package that
            # has a manifest; remember forwarding per package.
            expansions: dict[str, tuple[set[str], set[str],
                                        dict[str, set[str]]]] = {}
            for name in sorted(self.packages):
                pkg = self.packages[name]
                if pkg.manifest is None:
                    pkg.features_enabled = set(pkg.requested_features)
                    continue
                seed = set(pkg.requested_features)
                if pkg.default_enabled and \
                        "default" in pkg.manifest.features:
                    seed.add("default")
                enabled, enabled_deps, forwarded = _expand_features(
                    pkg.manifest, seed)
                pkg.features_enabled = set(enabled)
                expansions[name] = (enabled, enabled_deps, forwarded)

            # Phase B: merge included dependencies, then apply
            # forwarded feature requests to the (now existing) targets.
            pending_forward: list[tuple[str, set[str]]] = []
            for name in sorted(self.packages):
                pkg = self.packages[name]
                if pkg.manifest is None:
                    continue
                _, enabled_deps, forwarded = expansions[name]
                pkg_dir = pkg.manifest.path.parent
                for alias in sorted(pkg.manifest.deps):
                    spec = pkg.manifest.deps[alias]
                    if spec.optional and alias not in enabled_deps:
                        continue
                    actual = self._merge_req(spec, pkg, pkg_dir)
                    if actual is not None and alias in forwarded:
                        pending_forward.append(
                            (actual, set(forwarded[alias])))
            for actual, feats in pending_forward:
                target = self.packages.get(actual)
                if target is not None:
                    target.requested_features.update(feats)

            if self._snapshot() == before:
                break

        self._check_dep_cycles()
        self._check_forwarded_features()
        return Resolution(self.root, self.root_dir,
                          self.packages, self.issues)

    def _check_dep_cycles(self) -> None:
        state: dict[str, int] = {}
        stack: list[str] = []

        def visit(node: str) -> None:
            state[node] = 1
            stack.append(node)
            for nxt in sorted(self.packages[node].dep_names):
                if nxt not in self.packages:
                    continue
                if state.get(nxt) == 1:
                    cycle = tuple(stack[stack.index(nxt):] + [nxt])
                    if cycle not in self._reported_cycles:
                        self._reported_cycles.add(cycle)
                        self._err("PKG012", "dependency cycle: " +
                                  " -> ".join(cycle))
                elif state.get(nxt, 0) == 0:
                    visit(nxt)
            stack.pop()
            state[node] = 2

        for name in sorted(self.packages):
            if state.get(name, 0) == 0:
                visit(name)

    def _check_forwarded_features(self) -> None:
        """<dep>/<feature> refs must name features of path deps."""
        for name in sorted(self.packages):
            pkg = self.packages[name]
            if pkg.manifest is None:
                continue
            for fname in sorted(pkg.manifest.feature_refs):
                for ref in pkg.manifest.feature_refs[fname]:
                    if ref[0] != "depfeature":
                        continue
                    spec = pkg.manifest.deps.get(ref[1])
                    if spec is None:
                        continue
                    target = self.packages.get(spec.actual_name)
                    if target is None or target.manifest is None:
                        continue  # registry/git: features are opaque
                    if ref[2] not in target.manifest.features:
                        self._err(
                            "PKG010",
                            f"[features] {fname} of {name!r} enables "
                            f"{ref[1]}/{ref[2]}, but {spec.actual_name!r} "
                            f"has no feature {ref[2]!r}",
                            self._source(pkg.manifest.path))


def resolve_manifest(root: ManifestInfo, root_dir: Path) -> Resolution:
    return Resolver(root, root_dir).resolve()


# --------------------------------------------------------------------------
# Lockfile rendering (deterministic: sorted, checksummed, no timestamps)

def package_entry(pkg: ResolvedPackage,
                  packages: dict[str, ResolvedPackage]) -> dict:
    deps = sorted(f"{d} {packages[d].version}"
                  for d in pkg.dep_names if d in packages)
    return {
        "name": pkg.name,
        "version": str(pkg.version),
        "source": pkg.source,
        "dependencies": deps,
        "features": sorted(pkg.features_enabled),
    }


def entry_checksum(entry: dict) -> str:
    canon = json.dumps(entry, sort_keys=True, separators=(",", ":"),
                       ensure_ascii=False) + "\n"
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()


def build_lock_bytes(resolution: Resolution) -> bytes:
    lines = [
        "# nova lockfile v1",
        "# Generated by tools/nova_pkg.py. Do not edit by hand.",
        "# Deterministic: sorted packages.",
        "",
        f"version = {LOCK_FORMAT_VERSION}",
        "",
    ]
    ordered = resolution.sorted_packages()
    for pkg in ordered:
        entry = package_entry(pkg, resolution.packages)
        checksum = entry_checksum(entry)
        dep_str = ", ".join(json.dumps(d, ensure_ascii=False)
                            for d in entry["dependencies"])
        feat_str = ", ".join(json.dumps(f, ensure_ascii=False)
                             for f in entry["features"])
        lines += [
            "[[package]]",
            f"name = {json.dumps(pkg.name, ensure_ascii=False)}",
            f"version = {json.dumps(str(pkg.version), ensure_ascii=False)}",
            f"source = {json.dumps(pkg.source, ensure_ascii=False)}",
            f"dependencies = [{dep_str}]",
            f"features = [{feat_str}]",
            f"checksum = {json.dumps(checksum, ensure_ascii=False)}",
            "",
        ]
    return ("\n".join(lines)).encode("utf-8")


# --------------------------------------------------------------------------
# Reporting / CLI

def _format_text_issues(issues: list[Issue]) -> list[str]:
    out = []
    for i in issues:
        where = f" ({i.source})" if i.source else ""
        out.append(f"  {i.severity.upper():5} {i.code} {i.message}{where}")
    return out


def _report_payload(*, ok: bool, manifest_path: Path,
                    info: ManifestInfo | None, issues: list[Issue],
                    mode: str, resolution: Resolution | None = None,
                    lock_path: Path | None = None,
                    lock_bytes: bytes | None = None,
                    locked_status: str | None = None) -> dict:
    payload: dict = {
        "ok": ok,
        "mode": mode,
        "manifest": (info.to_dict() if info else
                     {"path": str(manifest_path), "name": None,
                      "version": None, "edition": None, "lib": None,
                      "bins": [], "dependencies": [], "features": []}),
        "issues": [i.to_dict() for i in issues],
    }
    if resolution is not None:
        payload["packages"] = [
            dict(package_entry(p, resolution.packages),
                 checksum=entry_checksum(
                     package_entry(p, resolution.packages)))
            for p in resolution.sorted_packages()
        ]
    if lock_path is not None:
        payload["lockfile"] = {
            "path": str(lock_path),
            "exists": lock_path.is_file(),
            "status": locked_status,   # ok | LOCK001 | LOCK002 | generated
            "sha256": (hashlib.sha256(lock_bytes).hexdigest()
                       if lock_bytes is not None else None),
        }
    return payload


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="nova_pkg",
        description="Validate a Nova nova.toml manifest and manage its "
                    "deterministic lockfile (nova.lock).")
    ap.add_argument("manifest", nargs="?", default=None,
                    help="path to nova.toml (or its directory); "
                         "default ./nova.toml")
    ap.add_argument("--manifest-path", dest="manifest_path", default=None,
                    help="same as the positional argument")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--resolve", action="store_true",
                      help="resolve dependencies (incl. transitive path "
                           "manifests) without writing a lockfile")
    mode.add_argument("--lock", "--generate-lock", dest="generate_lock",
                      action="store_true",
                      help="resolve and write the lockfile")
    mode.add_argument("--locked", action="store_true",
                      help="fail LOCK001 if the lockfile is missing, "
                           "LOCK002 if it differs from a fresh resolution")
    ap.add_argument("--lockfile", default=None,
                    help=f"lockfile path (default: <manifest dir>/"
                         f"{LOCKFILE_NAME})")
    ap.add_argument("--json", action="store_true",
                    help="emit a JSON report instead of text")
    ap.add_argument("-q", "--quiet", action="store_true",
                    help="suppress the OK line (failures still printed)")
    args = ap.parse_args(argv)

    if args.manifest and args.manifest_path:
        ap.error("manifest given both positionally and via --manifest-path")

    manifest_path = resolve_manifest_path(
        args.manifest_path or args.manifest)
    mode_name = ("lock" if args.generate_lock else
                 "locked" if args.locked else
                 "resolve" if args.resolve else "validate")
    lock_path = Path(args.lockfile) if args.lockfile else \
        manifest_path.parent / LOCKFILE_NAME
    if not lock_path.is_absolute():
        lock_path = (Path.cwd() / lock_path)

    def emit(payload_ok, issues, info=None, resolution=None,
             lock_bytes=None, locked_status=None, text_lines=None,
             returncode=1):
        if args.json:
            print(json.dumps(
                _report_payload(
                    ok=payload_ok, manifest_path=manifest_path, info=info,
                    issues=issues, mode=mode_name, resolution=resolution,
                    lock_path=(lock_path if mode_name in ("lock", "locked")
                               else None),
                    lock_bytes=lock_bytes, locked_status=locked_status),
                indent=2, sort_keys=True))
        elif text_lines is not None:
            print("\n".join(text_lines))
        return returncode

    # --- load root manifest ----------------------------------------------
    try:
        report = load_manifest(manifest_path)
    except OSError as exc:
        msg = exc.strerror or str(exc)
        print(f"nova_pkg: {manifest_path}: {msg}", file=sys.stderr)
        if args.json:
            issue = Issue("error", "PKG001",
                          f"cannot read manifest: {msg}",
                          str(manifest_path))
            print(json.dumps(_report_payload(
                ok=False, manifest_path=manifest_path, info=None,
                issues=[issue], mode=mode_name), indent=2, sort_keys=True))
        return 2

    info = report.info
    if mode_name == "validate":
        if info is None or not report.ok:
            lines = [f"FAIL {manifest_path}"]
            lines += _format_text_issues(report.issues)
            return emit(False, report.issues, info=info, text_lines=lines)
        if not args.quiet and not args.json:
            lib_s = info.lib["name"] if info.lib else "-"
            bins_s = ",".join(b["name"] for b in info.bins) or "-"
            print(f"OK {manifest_path}: package {info.name} "
                  f"{info.version} edition={info.edition} lib={lib_s} "
                  f"bins={bins_s} deps={len(info.deps)} "
                  f"features={len(info.features)}")
        return emit(True, [], info=info, returncode=0)

    # --- resolution modes --------------------------------------------------
    if info is None or not report.ok:
        lines = [f"FAIL {manifest_path}"]
        lines += _format_text_issues(report.issues)
        return emit(False, report.issues, info=info, text_lines=lines)

    resolution = resolve_manifest(info, manifest_path.resolve().parent)
    if not resolution.ok:
        lines = [f"FAIL {manifest_path}"]
        lines += _format_text_issues(resolution.issues)
        return emit(False, resolution.issues, info=info,
                    resolution=resolution, text_lines=lines)

    lock_bytes = build_lock_bytes(resolution)
    lock_sha = hashlib.sha256(lock_bytes).hexdigest()
    pkg_lines = [f"  {p.name} {p.version} source={p.source}"
                 for p in resolution.sorted_packages()]

    if mode_name == "resolve":
        if not args.quiet and not args.json:
            print(f"OK {manifest_path}: package {info.name} "
                  f"{info.version} edition={info.edition} "
                  f"resolved={len(resolution.packages)}")
            print("\n".join(pkg_lines))
        return emit(True, [], info=info, resolution=resolution,
                    returncode=0)

    if mode_name == "lock":
        try:
            lock_path.parent.mkdir(parents=True, exist_ok=True)
            lock_path.write_bytes(lock_bytes)
        except OSError as exc:
            print(f"nova_pkg: {lock_path}: {exc.strerror or exc}",
                  file=sys.stderr)
            return 2
        if not args.quiet and not args.json:
            print(f"LOCK {lock_path}: packages="
                  f"{len(resolution.packages)} sha256={lock_sha}")
            print("\n".join(pkg_lines))
        return emit(True, [], info=info, resolution=resolution,
                    lock_bytes=lock_bytes, locked_status="generated",
                    returncode=0)

    # --locked
    if not lock_path.is_file():
        issue = Issue("error", "LOCK001",
                      f"lockfile {lock_path} is missing; generate it "
                      f"with --lock", str(lock_path))
        lines = [f"FAIL {manifest_path}"] + _format_text_issues([issue])
        return emit(False, [issue], info=info, resolution=resolution,
                    lock_bytes=lock_bytes, locked_status="LOCK001",
                    text_lines=lines)
    try:
        actual = lock_path.read_bytes()
    except OSError as exc:
        print(f"nova_pkg: {lock_path}: {exc.strerror or exc}",
              file=sys.stderr)
        return 2
    if actual != lock_bytes:
        issue = Issue("error", "LOCK002",
                      f"lockfile {lock_path} is out of date (differs "
                      f"from a fresh deterministic resolution of "
                      f"{manifest_path}); regenerate it with --lock",
                      str(lock_path))
        lines = [f"FAIL {manifest_path}"] + _format_text_issues([issue])
        return emit(False, [issue], info=info, resolution=resolution,
                    lock_bytes=lock_bytes, locked_status="LOCK002",
                    text_lines=lines)
    if not args.quiet and not args.json:
        print(f"LOCK OK {lock_path}: packages="
              f"{len(resolution.packages)} sha256={lock_sha}")
    return emit(True, [], info=info, resolution=resolution,
                lock_bytes=lock_bytes, locked_status="ok", returncode=0)


if __name__ == "__main__":
    raise SystemExit(main())

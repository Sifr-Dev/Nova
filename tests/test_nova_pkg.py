"""nova_pkg tests: manifest schema, deterministic lockfile, diamond deps.

Run:  python3 -m unittest tests.test_nova_pkg
  or: python3 -m unittest discover -s tests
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
TOOL = ROOT / "tools" / "nova_pkg.py"

_spec = importlib.util.spec_from_file_location("nova_pkg", TOOL)
nova_pkg = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = nova_pkg  # dataclasses need the registered module
_spec.loader.exec_module(nova_pkg)


def write_manifest(dirpath: Path, text: str, name="nova.toml") -> Path:
    dirpath.mkdir(parents=True, exist_ok=True)
    p = dirpath / name
    p.write_text(text, encoding="utf-8")
    return p


def base_manifest(name="app", version="0.1.0", edition="2021", extra=""):
    return (f'[package]\nname = "{name}"\nversion = "{version}"\n'
            f'edition = "{edition}"\n{extra}')


class TempDirCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def validate_text(self, text, filename="nova.toml"):
        p = write_manifest(self.dir, text, filename)
        return nova_pkg.validate_manifest(p)

    def codes(self, text):
        return self.validate_text(text).codes()


class TestSchema(TempDirCase):
    def test_valid_minimal_and_full(self):
        r = self.validate_text(base_manifest())
        self.assertTrue(r.ok, r.issues)
        self.assertEqual(r.info.name, "app")

        full = base_manifest(extra="""
[lib]
path = "src/lib.nova"

[[bin]]
name = "app"
path = "src/main.nova"

[dependencies]

[features]
default = []
""")
        r = self.validate_text(full)
        self.assertTrue(r.ok, r.issues)
        self.assertEqual(r.info.bins[0]["name"], "app")
        self.assertEqual(r.info.lib["path"], "src/lib.nova")

    def test_missing_package_and_fields(self):
        self.assertIn("PKG002", self.codes('[dependencies]\n'))
        self.assertIn("PKG003", self.codes(
            '[package]\nversion = "1.0.0"\nedition = "2021"\n'))
        self.assertIn("PKG004", self.codes(
            '[package]\nname = "app"\nedition = "2021"\n'))
        self.assertIn("PKG005", self.codes(
            '[package]\nname = "app"\nversion = "1.0.0"\n'))

    def test_bad_name_version_edition(self):
        for bad in ("App", "-app", "app-", "app--x", "1app", "", 3):
            text = base_manifest(name=bad) if isinstance(bad, str) else \
                '[package]\nname = 3\nversion = "1.0.0"\nedition = "2021"\n'
            self.assertIn("PKG003", self.codes(text), bad)
        for bad in ("1.0", "01.0.0", "1.0.0.0", "v1.0.0", "1.x.0", 1):
            text = base_manifest(version=bad) if isinstance(bad, str) else \
                '[package]\nname = "app"\nversion = 1\nedition = "2021"\n'
            self.assertIn("PKG004", self.codes(text), bad)
        for bad_text in (
                '[package]\nname = "app"\nversion = "1.0.0"\n'
                'edition = "2015"\n',
                '[package]\nname = "app"\nversion = "1.0.0"\n'
                'edition = 2021\n'):
            self.assertIn("PKG005", self.codes(bad_text), bad_text)

    def test_unknown_keys_and_bad_optionals(self):
        self.assertIn("PKG007", self.codes(base_manifest(extra="\n[bogus]\n")))
        text = base_manifest() + 'bogus = 1\n'
        # bogus key lands in [package]:
        self.assertIn("PKG006", self.codes(text))
        bad = self.codes('[package]\nname = "app"\nversion = "1.0.0"\n'
                         'edition = "2021"\ndescription = 5\npublish = "no"\n')
        self.assertIn("PKG006", bad)

    def test_lib_bin_validation(self):
        self.assertIn("PKG008", self.codes(base_manifest(extra='\n[lib]\npath = 3\n')))
        self.assertIn("PKG008", self.codes(base_manifest(
            extra='\n[lib]\npath = "/abs/lib.nova"\n')))
        self.assertIn("PKG008", self.codes(base_manifest(
            extra='\n[lib]\nwhee = true\n')))
        dup = base_manifest(extra='''
[[bin]]
name = "app"
path = "a.nova"

[[bin]]
name = "app"
path = "b.nova"
''')
        self.assertIn("PKG008", self.codes(dup))
        # [bin] collapsed table form is accepted
        ok = self.codes(base_manifest(extra='\n[bin]\npath = "main.nova"\n'))
        self.assertNotIn("PKG008", ok)

    def test_dependency_shape_validation(self):
        cases = [
            ('\n[dependencies]\nd = ""\n', "PKG009"),
            ('\n[dependencies]\nd = {path = "../d", git = "https://x/y"}\n',
             "PKG009"),
            ('\n[dependencies]\nd = {features = []}\n', "PKG009"),
            ('\n[dependencies]\nd = {version = ">= 1.0,, < 2"}\n', "PKG009"),
            ('\n[dependencies]\nd = {version = "1.0.0", bogus = 1}\n',
             "PKG009"),
            ('\n[dependencies]\nd = {version = "1.0.0", optional = "yes"}\n',
             "PKG009"),
            ('\n[dependencies]\nd = {version = "1.0.0", features = "x"}\n',
             "PKG009"),
            ('\n[dependencies]\nBad = "1.0.0"\n', "PKG009"),
            ('\n[dependencies]\nd = 7\n', "PKG009"),
        ]
        for extra, code in cases:
            self.assertIn(code, self.codes(base_manifest(extra=extra)), extra)

        ok = self.codes(base_manifest(extra='''
[dependencies]
ext = "^1.2.0"
pd = {path = "../pd", features = ["x"]}
'''))
        self.assertNotIn("PKG009", ok)

    def test_features_validation(self):
        self.assertIn("PKG010", self.codes(base_manifest(extra='''
[dependencies]
d = "1.0.0"

[features]
default = ["nope"]
''')))
        self.assertIn("PKG010", self.codes(base_manifest(extra='''
[features]
default = ["dep:ghost"]
''')))
        self.assertIn("PKG010", self.codes(base_manifest(extra='''
[features]
a = "b"
''')))
        self.assertIn("PKG011", self.codes(base_manifest(extra='''
[features]
a = ["b"]
b = ["a"]
''')))
        self.assertIn("PKG011", self.codes(base_manifest(extra='''
[features]
a = ["a"]
''')))
        ok = self.codes(base_manifest(extra='''
[dependencies]
d = {version = "1.0.0", optional = true}

[features]
default = []
extra = ["dep:d"]
'''))
        self.assertNotIn("PKG010", ok)
        self.assertNotIn("PKG011", ok)

    def test_broken_toml_is_pkg001(self):
        r = self.validate_text("[package\nname = ")
        self.assertIn("PKG001", r.codes())
        self.assertFalse(r.ok)


class TestVersionReqs(unittest.TestCase):
    def test_satisfies(self):
        cases = [
            ("1.2.3", "1.2.3", True), ("1.2.4", "1.2.3", True),
            ("2.0.0", "1.2.3", False), ("0.2.9", "0.2.3", True),
            ("0.3.0", "0.2.3", False), ("0.0.3", "0.0.3", True),
            ("0.0.4", "0.0.3", False), ("1.9.9", "^1.2", True),
            ("1.3.0", "~1.2.3", False), ("1.2.9", "~1.2.3", True),
            ("1.2.0", "=1.2", True), ("1.3.0", "=1.2", False),
            ("1.5.0", ">=1.0, <2.0", True), ("2.0.0", ">=1.0, <2.0", False),
            ("1.0.0", ">0.9", True), ("1.2.9", "<=1.2", True),
            ("1.3.0", "<=1.2", False),
        ]
        for ver, req, want in cases:
            self.assertIs(nova_pkg.version_satisfies_req(ver, req), want,
                          (ver, req))

    def test_minimal_satisfying_and_conflicts(self):
        req = lambda s: nova_pkg.parse_version_req(s)  # noqa: E731
        got = nova_pkg.minimal_satisfying([req(">=1.0, <2.0"), req("^1.2")])
        self.assertEqual(str(got), "1.2.0")
        self.assertIsNone(nova_pkg.minimal_satisfying(
            [req("=1.0.0"), req("=2.0.0")]))


def build_diamond(base: Path, *, d_version_req_b='"0.1.0"',
                  d_version_req_c='"0.1.0"', reverse=False) -> Path:
    """app -> {b, c} -> d (shared path dep), with feature requests."""
    app = base / "app"
    vendor = base / "vendor"
    b_dir, c_dir, d_dir = vendor / "b", vendor / "c", vendor / "d"

    write_manifest(d_dir, base_manifest(name="d", extra='''
[lib]
path = "src/lib.nova"

[features]
x = []
y = []
'''))

    def dep_block(name, req, feats):
        return (f'{name} = {{path = "../d", version = {req}, '
                f'features = [{feats}]}}\n')

    b_deps = dep_block("d", d_version_req_b, '"x"')
    c_deps = dep_block("d", d_version_req_c, '"y"')
    if reverse:
        b_deps = dep_block("d", d_version_req_b, '"x"')
        c_deps = dep_block("d", d_version_req_c, '"y"')
    write_manifest(b_dir, base_manifest(name="b", extra=f'''
[dependencies]
{b_deps}'''))
    write_manifest(c_dir, base_manifest(name="c", extra=f'''
[dependencies]
{c_deps}'''))

    # app declares c before b when `reverse` (declaration order must not
    # affect the generated lockfile).
    order = ('c', 'b') if reverse else ('b', 'c')
    paths = {"b": "../vendor/b", "c": "../vendor/c"}
    deps = "".join(f'{n} = {{path = "{paths[n]}"}}\n' for n in order)
    return write_manifest(app, base_manifest(name="app", extra=f'''
[dependencies]
{deps}'''))


class TestDiamond(TempDirCase):
    def test_diamond_unifies_to_single_package(self):
        manifest = build_diamond(self.dir)
        res = nova_pkg.resolve_manifest(
            nova_pkg.validate_manifest(manifest).info, self.dir / "app")
        self.assertTrue(res.ok, res.issues)
        names = sorted(res.packages)
        self.assertEqual(names, ["app", "b", "c", "d"])
        d = res.packages["d"]
        self.assertEqual(d.version_str if hasattr(d, "version_str")
                         else str(d.version), "0.1.0")
        # features requested along both edges are unioned
        self.assertEqual(sorted(d.features_enabled), ["x", "y"])
        self.assertEqual(sorted(d.requirers), ["b", "c"])
        for parent in ("b", "c"):
            self.assertEqual(res.packages[parent].dep_names, {"d"})

    def test_diamond_lock_entries_and_checksums(self):
        manifest = build_diamond(self.dir)
        res = nova_pkg.resolve_manifest(
            nova_pkg.validate_manifest(manifest).info, self.dir / "app")
        lock = nova_pkg.build_lock_bytes(res).decode()
        parsed = __import__("tomllib").loads(lock)
        pkgs = parsed["package"]
        self.assertEqual([p["name"] for p in pkgs], ["app", "b", "c", "d"])
        self.assertEqual(sum(1 for p in pkgs if p["name"] == "d"), 1)
        by_name = {p["name"]: p for p in pkgs}
        self.assertEqual(by_name["b"]["dependencies"], ["d 0.1.0"])
        self.assertEqual(by_name["c"]["dependencies"], ["d 0.1.0"])
        self.assertEqual(by_name["d"]["features"], ["x", "y"])
        self.assertEqual(by_name["d"]["source"], "path:../vendor/d")
        for p in pkgs:
            self.assertRegex(p["checksum"], r"^[0-9a-f]{64}$")

    def test_diamond_version_conflict(self):
        manifest = build_diamond(
            self.dir, d_version_req_b='"^1.0.0"',
            d_version_req_c='"^2.0.0"')
        res = nova_pkg.resolve_manifest(
            nova_pkg.validate_manifest(manifest).info, self.dir / "app")
        self.assertFalse(res.ok)
        self.assertIn("PKG013", [i.code for i in res.issues])

    def test_registry_diamond_conflict(self):
        write_manifest(self.dir / "b", base_manifest(name="b", extra='''
[dependencies]
d = "=1.0.0"
'''))
        write_manifest(self.dir / "c", base_manifest(name="c", extra='''
[dependencies]
d = "=2.0.0"
'''))
        write_manifest(self.dir / "app", base_manifest(name="app", extra='''
[dependencies]
b = {path = "../b"}
c = {path = "../c"}
'''))
        root = nova_pkg.validate_manifest(self.dir / "app" / "nova.toml").info
        res = nova_pkg.resolve_manifest(root, self.dir / "app")
        self.assertFalse(res.ok)
        self.assertIn("PKG013", [i.code for i in res.issues])

    def test_registry_diamond_merges(self):
        write_manifest(self.dir / "b", base_manifest(name="b", extra='''
[dependencies]
d = "^1.0.0"
'''))
        write_manifest(self.dir / "c", base_manifest(name="c", extra='''
[dependencies]
d = ">=1.2.0, <2.0.0"
'''))
        root = write_manifest(self.dir / "app", base_manifest(
            name="app", extra='''
[dependencies]
b = {path = "../b"}
c = {path = "../c"}
'''))
        res = nova_pkg.resolve_manifest(
            nova_pkg.validate_manifest(root).info, self.dir / "app")
        self.assertTrue(res.ok, res.issues)
        self.assertEqual(str(res.packages["d"].version), "1.2.0")
        self.assertEqual(sorted(res.packages["d"].requirers), ["b", "c"])

    def test_dependency_cycle(self):
        write_manifest(self.dir / "a", base_manifest(name="a", extra='''
[dependencies]
b = {path = "../b"}
'''))
        write_manifest(self.dir / "b", base_manifest(name="b", extra='''
[dependencies]
a = {path = "../a"}
'''))
        root = nova_pkg.validate_manifest(self.dir / "a" / "nova.toml")
        res = nova_pkg.resolve_manifest(root.info, self.dir / "a")
        self.assertFalse(res.ok)
        self.assertIn("PKG012", [i.code for i in res.issues])

    def test_unknown_feature_on_path_dep(self):
        write_manifest(self.dir / "d", base_manifest(name="d"))
        root = write_manifest(self.dir / "app", base_manifest(extra='''
[dependencies]
d = {path = "../d", features = ["nope"]}
'''))
        res = nova_pkg.resolve_manifest(
            nova_pkg.validate_manifest(root).info, self.dir / "app")
        self.assertFalse(res.ok)
        self.assertIn("PKG010", [i.code for i in res.issues])

    def test_optional_dep_feature_gating(self):
        write_manifest(self.dir / "e", base_manifest(name="e"))
        write_manifest(self.dir / "d", base_manifest(name="d", extra='''
[dependencies]
e = {path = "../e", optional = true}

[features]
extra = ["dep:e"]
'''))
        for feats, want_e in (("", False),
                              (', features = ["extra"]', True)):
            root = write_manifest(self.dir / "app", base_manifest(extra=f'''
[dependencies]
d = {{path = "../d"{feats}}}
'''))
            res = nova_pkg.resolve_manifest(
                nova_pkg.validate_manifest(root).info, self.dir / "app")
            self.assertTrue(res.ok, res.issues)
            self.assertIs("e" in res.packages, want_e, feats)


class TestLockfileDeterminism(TempDirCase):
    def test_no_timestamps_and_stable_bytes(self):
        m1 = build_diamond(self.dir / "one")
        m2 = build_diamond(self.dir / "two", reverse=True)
        locks = []
        for m in (m1, m2):
            res = nova_pkg.resolve_manifest(
                nova_pkg.validate_manifest(m).info, m.parent)
            self.assertTrue(res.ok, res.issues)
            locks.append(nova_pkg.build_lock_bytes(res))
        # differing declaration order -> identical bytes
        self.assertEqual(locks[0], locks[1])
        text = locks[0].decode()
        self.assertNotIn("timestamp", text.lower())
        self.assertNotIn("generated_at", text.lower())
        self.assertIsNone(re.search(r"\b\d{4}-\d{2}-\d{2}[T ]", text))
        self.assertIsNone(re.search(r"\b\d{2}:\d{2}:\d{2}\b", text))
        # packages sorted by name in the file
        pos = [text.index(f'name = "{n}"') for n in ("app", "b", "c", "d")]
        self.assertEqual(pos, sorted(pos))


class TestCli(TempDirCase):
    def run_cli(self, *args):
        return subprocess.run([sys.executable, str(TOOL), *args],
                              capture_output=True, text=True)

    def test_validate_lock_locked_flow(self):
        manifest = build_diamond(self.dir)
        lock = self.dir / "app" / "nova.lock"

        r = self.run_cli(str(manifest))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("OK", r.stdout)
        self.assertFalse(lock.exists(), "validate must not write a lock")

        r = self.run_cli("--locked", str(manifest))
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("LOCK001", r.stdout)

        r = self.run_cli("--locked", "--json", str(manifest))
        self.assertEqual(r.returncode, 1)
        self.assertEqual(json.loads(r.stdout)["lockfile"]["status"],
                         "LOCK001")

        r = self.run_cli("--lock", str(manifest))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(lock.exists())
        first = lock.read_bytes()

        r = self.run_cli("--locked", str(manifest))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("LOCK OK", r.stdout)
        self.assertEqual(lock.read_bytes(), first,
                         "--locked must not modify the lockfile")

        # second generation is byte-identical
        r = self.run_cli("--lock", str(manifest))
        self.assertEqual(r.returncode, 0)
        self.assertEqual(lock.read_bytes(), first)

        # tampering -> LOCK002
        lock.write_bytes(first + b"# tampered\n")
        r = self.run_cli("--locked", str(manifest))
        self.assertEqual(r.returncode, 1)
        self.assertIn("LOCK002", r.stdout)

        # regenerate, then make the manifest stale -> LOCK002
        self.assertEqual(self.run_cli("--lock", str(manifest)).returncode, 0)
        text = manifest.read_text()
        manifest.write_text(text.replace('version = "0.1.0"',
                                         'version = "0.2.0"'))
        r = self.run_cli("--locked", str(manifest))
        self.assertEqual(r.returncode, 1)
        self.assertIn("LOCK002", r.stdout)

    def test_lock_json_and_resolve(self):
        manifest = build_diamond(self.dir)
        r = self.run_cli("--resolve", "--json", str(manifest))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        doc = json.loads(r.stdout)
        self.assertTrue(doc["ok"])
        self.assertEqual(doc["manifest"]["name"], "app")
        self.assertEqual([p["name"] for p in doc["packages"]],
                         ["app", "b", "c", "d"])
        d = doc["packages"][-1]
        self.assertEqual(d["features"], ["x", "y"])
        self.assertRegex(d["checksum"], r"^[0-9a-f]{64}$")

        r = self.run_cli("--lock", "--json", str(manifest))
        doc = json.loads(r.stdout)
        self.assertEqual(doc["lockfile"]["status"], "generated")
        self.assertTrue(doc["lockfile"]["exists"])

    def test_exit_codes(self):
        self.assertEqual(
            self.run_cli(str(self.dir / "missing.toml")).returncode, 2)
        bad = write_manifest(self.dir, base_manifest(name="Bad Name"))
        r = self.run_cli(str(bad))
        self.assertEqual(r.returncode, 1)
        self.assertIn("PKG003", r.stdout)
        # directory form works too
        good = write_manifest(self.dir / "pkg", base_manifest())
        self.assertEqual(self.run_cli(str(good.parent)).returncode, 0)

    def test_failed_resolution_writes_no_lock(self):
        manifest = build_diamond(
            self.dir, d_version_req_b='"^1.0.0"',
            d_version_req_c='"^2.0.0"')
        r = self.run_cli("--lock", str(manifest))
        self.assertEqual(r.returncode, 1)
        self.assertIn("PKG013", r.stdout)
        self.assertFalse((self.dir / "app" / "nova.lock").exists())


if __name__ == "__main__":
    unittest.main()

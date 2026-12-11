"""Tests for tools/ci_gates.py (local CI gate runner).

Covers the gate list (original five plus the cargo / conformance /
disguise gates), the conditional cargo-gate semantics (absent crate
directory -> SKIP-not-fail; existing directory without Cargo.toml ->
FAIL with a clear missing-manifest detail), the conformance_verify
signing-key fallback (unset env -> documented default
``~/.config/nova/signing.key.pub`` for that gate's subprocess only,
pinned-fingerprint and embedded-key checks, fail-closed otherwise),
and the summary table / exit-status treatment of skips.  No real
cargo or corpus run is invoked: the cargo tests stop at the precheck
(or its None result) and the conformance tests mock subprocess.run.

Run:  python3 -m unittest discover -s tests   (or: pytest tests/test_ci_gates.py)
"""
from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
TOOL = ROOT / "tools" / "ci_gates.py"

_spec = importlib.util.spec_from_file_location("ci_gates", TOOL)
ci_gates = importlib.util.module_from_spec(_spec)
sys.modules["ci_gates"] = ci_gates  # dataclasses look the module up by name
_spec.loader.exec_module(ci_gates)

ORIGINAL_GATES = [
    "unittest_discover",
    "run_conformance",
    "elf_check_bin_true_negative",
    "fmt_examples",
    "migrate_lint_conformance",
]
NEW_GATES = [
    "cargo_test_lexer",
    "cargo_test_parser",
    "cargo_test_s0seed",
    "conformance_verify",
    "disguise_verify",
]


def _by_name(root: Path) -> dict[str, ci_gates.Gate]:
    return {g.name: g for g in ci_gates.build_gates(root)}


class TestGateList(unittest.TestCase):
    def test_gate_names_and_order(self):
        gates = ci_gates.build_gates(ROOT)
        self.assertEqual([g.name for g in gates], ORIGINAL_GATES + NEW_GATES)
        self.assertEqual(len({g.name for g in gates}), len(gates))

    def test_cargo_gate_commands_and_manifests(self):
        gates = _by_name(ROOT)
        for name, crate in ci_gates.CARGO_CRATES:
            with self.subTest(gate=name):
                gate = gates[name]
                manifest = ROOT / "src" / crate / "Cargo.toml"
                self.assertEqual(
                    gate.cmd,
                    ("cargo", "test", "--manifest-path", str(manifest)),
                )
                self.assertEqual(gate.manifest, manifest)
                self.assertFalse(gate.expect_fail)

    def test_conformance_verify_command(self):
        gate = _by_name(ROOT)["conformance_verify"]
        # `python3 -m nova_conformance --root ROOT verify` (--root is a
        # top-level cli.py option, so it must precede the subcommand).
        self.assertEqual(
            gate.cmd,
            (sys.executable, "-m", "nova_conformance",
             "--root", str(ROOT), "verify"),
        )

    def test_disguise_verify_command(self):
        gate = _by_name(ROOT)["disguise_verify"]
        self.assertEqual(
            gate.cmd,
            (sys.executable, str(ROOT / "tools" / "disguise_gen.py"),
             "--verify", "--root", str(ROOT)),
        )

    def test_only_known_gates_are_unconditional_except_cargo(self):
        for gate in ci_gates.build_gates(ROOT):
            if gate.name.startswith("cargo_test_"):
                self.assertIsNotNone(gate.manifest)
            else:
                self.assertIsNone(gate.manifest)


class TestCargoConditional(unittest.TestCase):
    def _s0seed_gate(self, root: Path) -> ci_gates.Gate:
        return _by_name(root)["cargo_test_s0seed"]

    def test_absent_crate_dir_is_skip_not_fail(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)  # no src/s0seed at all
            result = ci_gates.run_gate(self._s0seed_gate(root), root, 10)
            self.assertTrue(result.skipped)
            self.assertFalse(result.passed)
            self.assertIsNone(result.returncode)
            self.assertIn("not present", result.detail)
            self.assertIn("src/s0seed", result.detail)
            self.assertIn("SKIP", result.output)

    def test_existing_dir_without_manifest_fails_clearly(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "src" / "s0seed").mkdir(parents=True)  # no Cargo.toml
            result = ci_gates.run_gate(self._s0seed_gate(root), root, 10)
            self.assertFalse(result.skipped)
            self.assertFalse(result.passed)
            self.assertIsNone(result.returncode)
            self.assertIn("missing manifest", result.detail)
            self.assertIn("src/s0seed/Cargo.toml", result.detail)
            self.assertIn("FAIL", result.output)
            self.assertIn("missing manifest", result.output)

    def test_present_manifest_proceeds_to_run(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            crate = root / "src" / "s0seed"
            crate.mkdir(parents=True)
            (crate / "Cargo.toml").write_text("[package]\n", encoding="utf-8")
            gate = self._s0seed_gate(root)
            # Precheck must not skip/fail; actually invoking cargo on
            # this stub manifest is out of scope for this unit test.
            self.assertIsNone(ci_gates._cargo_precheck(gate, root))

    def test_all_cargo_crates_follow_same_rule(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            gates = _by_name(root)
            for name, _crate in ci_gates.CARGO_CRATES:
                with self.subTest(gate=name):
                    result = ci_gates.run_gate(gates[name], root, 10)
                    self.assertTrue(result.skipped)


class TestConformanceVerifyPubkeyFallback(unittest.TestCase):
    """conformance_verify: implicit trusted-key fallback, fail-closed.

    The subprocess is mocked; what is asserted is the env handed to
    it and whether it is run at all.  HOME is pointed at a temp dir
    so the real ``~/.config/nova/signing.key.pub`` is never read.
    """

    OTHER_HEX = "00" * 32  # valid 32-byte key, wrong fingerprint

    def _write_manifest(self, root: Path, signature) -> Path:
        cdir = root / "conformance"
        cdir.mkdir(parents=True, exist_ok=True)
        mpath = cdir / "manifest.json"
        mpath.write_text(json.dumps({"signature": signature}),
                         encoding="utf-8")
        return mpath

    def _ed25519_sig(self, embedded: str) -> dict:
        return {"alg": "ed25519", "key_id": "ci",
                "public_key": embedded, "value": "00" * 64}

    def _make_home(self, td: str, pubkey_data: bytes) -> Path:
        home = Path(td) / "home"
        pub = home / ".config" / "nova" / "signing.key.pub"
        pub.parent.mkdir(parents=True, exist_ok=True)
        pub.write_bytes(pubkey_data)
        return pub

    def _run_mocked(self, gate, root, home, *, env_extra=None, rc=0):
        """run_gate with subprocess.run mocked out.

        Returns (result, run_mock, captured_env, leaked) where
        ``leaked`` says whether NOVA_SIGN_PUBKEY_FILE ended up in
        the real process env (it never must)."""
        with mock.patch.dict(os.environ, {"HOME": str(home)},
                             clear=False):
            os.environ.pop("NOVA_SIGN_PUBKEY_FILE", None)
            os.environ.pop("NOVA_SIGN_KEY_FILE", None)
            os.environ.update(env_extra or {})
            with mock.patch.object(ci_gates.subprocess, "run") as run:
                run.return_value = subprocess.CompletedProcess(
                    args=list(gate.cmd), returncode=rc, stdout="mocked\n")
                result = ci_gates.run_gate(gate, root, 10)
                captured = (run.call_args.kwargs.get("env")
                            if run.called else None)
                leaked = ("NOVA_SIGN_PUBKEY_FILE" in os.environ
                          and not (env_extra
                                   and "NOVA_SIGN_PUBKEY_FILE" in env_extra))
        return result, run, captured, leaked

    def test_pinned_constants_match_spec_values(self):
        self.assertEqual(
            ci_gates.PINNED_SIGN_PUBKEY_HEX,
            "d857ec6afef749d6bef5ff1b9931661e2e8c9eaad8ce5ac6c11c0b2823119fa8")
        self.assertEqual(
            ci_gates.PINNED_SIGN_PUBKEY_FINGERPRINT,
            "65d3f9c1f3fe442c868f3bb948e0a592c86bd92a52f2f4962a1b3c53a3d03b85")
        self.assertEqual(
            hashlib.sha256(
                bytes.fromhex(ci_gates.PINNED_SIGN_PUBKEY_HEX)).hexdigest(),
            ci_gates.PINNED_SIGN_PUBKEY_FINGERPRINT)

    def test_fallback_set_when_env_unset_and_default_exists(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "root"
            self._write_manifest(
                root, self._ed25519_sig(ci_gates.PINNED_SIGN_PUBKEY_HEX))
            pub = self._make_home(
                td, (ci_gates.PINNED_SIGN_PUBKEY_HEX + "\n").encode())
            gate = _by_name(root)["conformance_verify"]
            result, run, captured, leaked = self._run_mocked(
                gate, root, pub.parent.parent.parent)
            self.assertTrue(run.called)
            self.assertTrue(result.passed)
            self.assertEqual(captured["NOVA_SIGN_PUBKEY_FILE"], str(pub))
            self.assertFalse(leaked)  # subprocess env only, never ours

    def test_explicit_pubkey_env_not_overridden(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "root"
            self._write_manifest(
                root, self._ed25519_sig(ci_gates.PINNED_SIGN_PUBKEY_HEX))
            pub = self._make_home(
                td, (ci_gates.PINNED_SIGN_PUBKEY_HEX + "\n").encode())
            explicit = str(Path(td) / "explicit.pub")
            gate = _by_name(root)["conformance_verify"]
            result, run, captured, _leaked = self._run_mocked(
                gate, root, pub.parent.parent.parent,
                env_extra={"NOVA_SIGN_PUBKEY_FILE": explicit})
            self.assertTrue(result.passed)
            self.assertEqual(captured["NOVA_SIGN_PUBKEY_FILE"], explicit)

    def test_key_file_env_leaves_pubkey_unset(self):
        # $NOVA_SIGN_KEY_FILE already supplies a trusted key (the CLI
        # derives the public half); the implicit fallback must not
        # shadow it with the default .pub file.
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "root"
            self._write_manifest(
                root, self._ed25519_sig(ci_gates.PINNED_SIGN_PUBKEY_HEX))
            pub = self._make_home(
                td, (ci_gates.PINNED_SIGN_PUBKEY_HEX + "\n").encode())
            gate = _by_name(root)["conformance_verify"]
            result, _run, captured, _leaked = self._run_mocked(
                gate, root, pub.parent.parent.parent,
                env_extra={"NOVA_SIGN_KEY_FILE": "/some/signing.key"})
            self.assertTrue(result.passed)
            self.assertNotIn("NOVA_SIGN_PUBKEY_FILE", captured)

    def test_neither_env_nor_default_is_fail_closed(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "root"
            self._write_manifest(
                root, self._ed25519_sig(ci_gates.PINNED_SIGN_PUBKEY_HEX))
            home = Path(td) / "empty-home"  # no .config/nova at all
            home.mkdir()
            gate = _by_name(root)["conformance_verify"]
            # Mock the real subprocess outcome for a signed manifest
            # with no trusted key: exit 3 -> gate FAIL, env untouched.
            result, run, captured, _leaked = self._run_mocked(
                gate, root, home, rc=3)
            self.assertTrue(run.called)
            self.assertFalse(result.passed)
            self.assertEqual(result.returncode, 3)
            self.assertNotIn("NOVA_SIGN_PUBKEY_FILE", captured)
            # The helper itself adds nothing and raises no error:
            # fail-closed means deferring to that exit 3, not
            # trusting the embedded key or fabricating a pass.
            prepared, error = ci_gates._prepare_conformance_verify_env(
                {}, root, default_pubkey=home / "missing.pub")
            self.assertIsNone(error)
            self.assertNotIn("NOVA_SIGN_PUBKEY_FILE", prepared)

    def test_default_pubkey_wrong_fingerprint_fails_without_running(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "root"
            self._write_manifest(
                root, self._ed25519_sig(ci_gates.PINNED_SIGN_PUBKEY_HEX))
            pub = self._make_home(td, (self.OTHER_HEX + "\n").encode())
            gate = _by_name(root)["conformance_verify"]
            result, run, _captured, _leaked = self._run_mocked(
                gate, root, pub.parent.parent.parent)
            self.assertFalse(run.called)
            self.assertFalse(result.passed)
            self.assertIsNone(result.returncode)
            self.assertIn("fingerprint mismatch", result.detail)
            self.assertIn("refusing to trust", result.detail)
            self.assertIn("FAIL", result.output)

    def test_unparseable_default_pubkey_fails_closed(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "root"
            self._write_manifest(
                root, self._ed25519_sig(ci_gates.PINNED_SIGN_PUBKEY_HEX))
            bad = Path(td) / "signing.key.pub"
            bad.write_text("not-a-key\n", encoding="utf-8")
            prepared, error = ci_gates._prepare_conformance_verify_env(
                {}, root, default_pubkey=bad)
            self.assertIsNotNone(error)
            self.assertIn("unparseable", error)
            self.assertNotIn("NOVA_SIGN_PUBKEY_FILE", prepared)

    def test_embedded_pubkey_mismatch_pinned_fails_without_running(self):
        # Even with an explicit trusted-key env var, an Ed25519
        # manifest whose embedded public_key is not the pinned key
        # fails closed before the subprocess runs.
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "root"
            self._write_manifest(root, self._ed25519_sig(self.OTHER_HEX))
            home = Path(td) / "home"
            home.mkdir()
            gate = _by_name(root)["conformance_verify"]
            result, run, _captured, _leaked = self._run_mocked(
                gate, root, home,
                env_extra={"NOVA_SIGN_PUBKEY_FILE": "/some/trusted.pub"})
            self.assertFalse(run.called)
            self.assertFalse(result.passed)
            self.assertIn("embedded manifest public key", result.detail)
            self.assertIn(ci_gates.PINNED_SIGN_PUBKEY_FINGERPRINT,
                          result.detail)

    def test_raw_binary_default_pubkey_accepted(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "root"
            self._write_manifest(root, None)
            pub = Path(td) / "signing.key.pub"
            pub.write_bytes(bytes.fromhex(ci_gates.PINNED_SIGN_PUBKEY_HEX))
            prepared, error = ci_gates._prepare_conformance_verify_env(
                {}, root, default_pubkey=pub)
            self.assertIsNone(error)
            self.assertEqual(prepared["NOVA_SIGN_PUBKEY_FILE"], str(pub))

    def test_unsigned_and_hmac_manifests_skip_embedded_pin(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "root"
            pub = Path(td) / "signing.key.pub"
            pub.write_text(ci_gates.PINNED_SIGN_PUBKEY_HEX + "\n",
                           encoding="utf-8")
            for label, signature in [
                ("unsigned", None),
                ("hmac", {"alg": "hmac-sha256", "value": "ab" * 32}),
            ]:
                with self.subTest(manifest=label):
                    self._write_manifest(root, signature)
                    prepared, error = \
                        ci_gates._prepare_conformance_verify_env(
                            {}, root, default_pubkey=pub)
                    self.assertIsNone(error)
                    self.assertEqual(
                        prepared["NOVA_SIGN_PUBKEY_FILE"], str(pub))

    def test_other_gates_do_not_get_fallback(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "root"
            root.mkdir()
            pub = self._make_home(
                td, (ci_gates.PINNED_SIGN_PUBKEY_HEX + "\n").encode())
            gate = _by_name(root)["disguise_verify"]
            result, run, captured, _leaked = self._run_mocked(
                gate, root, pub.parent.parent.parent)
            self.assertTrue(run.called)
            self.assertTrue(result.passed)
            self.assertNotIn("NOVA_SIGN_PUBKEY_FILE", captured)


class TestTableAndMain(unittest.TestCase):
    def _result(self, name, *, passed=True, skipped=False, rc=0, detail="exit 0"):
        return ci_gates.GateResult(
            name=name, passed=passed, returncode=rc, output="",
            duration=0.0, detail=detail, skipped=skipped,
        )

    def test_table_skip_does_not_fail_run(self):
        results = [
            self._result("unittest_discover"),
            self._result("cargo_test_s0seed", passed=False, skipped=True,
                         rc=None, detail="skipped: src/s0seed not present"),
        ]
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            overall = ci_gates.print_table(results, ROOT)
        out = buf.getvalue()
        self.assertTrue(overall)
        self.assertIn("SKIP", out)
        self.assertIn("OVERALL: PASS (1/2 gates passed, 1 skipped)", out)

    def test_table_fail_excludes_skips_from_failed_list(self):
        results = [
            self._result("cargo_test_s0seed", passed=False, skipped=True, rc=None),
            self._result("conformance_verify", passed=False, rc=3,
                         detail="exit 3"),
        ]
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            overall = ci_gates.print_table(results, ROOT)
        out = buf.getvalue()
        self.assertFalse(overall)
        self.assertIn("OVERALL: FAIL", out)
        self.assertIn("failed: conformance_verify", out)
        self.assertNotIn("failed: cargo_test_s0seed", out)

    def test_main_only_absent_cargo_gate_exits_zero(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "conformance").mkdir()
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = ci_gates.main(
                    ["--root", str(root), "--only", "cargo_test_s0seed"])
            self.assertEqual(rc, 0)
            self.assertIn("cargo_test_s0seed: SKIP", buf.getvalue())

    def test_main_unknown_gate_is_usage_error(self):
        buf = io.StringIO()
        with contextlib.redirect_stderr(buf):
            with self.assertRaises(SystemExit) as cm:
                ci_gates.main(["--only", "no_such_gate"])
        self.assertEqual(cm.exception.code, 2)
        self.assertIn("unknown gate", buf.getvalue())


if __name__ == "__main__":
    unittest.main()

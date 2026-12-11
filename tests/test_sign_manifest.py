"""Tests for Ed25519 manifest signing: tools/sign_manifest.py, the
pure-Python RFC 8032 fallback in nova_conformance.ed25519, and the
``signed`` gate integration in nova_conformance.

Private keys exist only inside per-test temporary directories
(under /tmp); nothing here writes a key into the repository.

Run: PYTHONPATH=src python3 -m pytest tests/test_sign_manifest.py -q
"""
from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(REPO / "tools"))
sys.path.insert(0, str(REPO / "tests"))

from nova_conformance import ed25519 as pure_ed
from nova_conformance.cli import main as cli_main
from nova_conformance.manifest import (load_manifest, manifest_bytes,
                                       sign_manifest_ed25519,
                                       signing_message, verify_manifest)
import sign_manifest as smtool
from test_conformance_runner import make_corpus

try:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import (
        Ed25519PrivateKey)
    HAVE_CRYPTO = True
except Exception:
    HAVE_CRYPTO = False

# RFC 8032 section 7.1, TEST 1 (empty message).
RFC1_SEED = bytes.fromhex(
    "9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60")
RFC1_PUB = bytes.fromhex(
    "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a")
RFC1_SIG = bytes.fromhex(
    "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901555fb"
    "8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b")


def fixed_seed(n: int) -> bytes:
    import hashlib
    return hashlib.sha256(f"nova-test-seed-{n}".encode()).digest()


class PureEd25519Tests(unittest.TestCase):
    def test_rfc8032_vector1(self):
        self.assertEqual(pure_ed.public_key(RFC1_SEED), RFC1_PUB)
        self.assertEqual(pure_ed.sign(RFC1_SEED, b""), RFC1_SIG)
        self.assertTrue(pure_ed.verify(RFC1_PUB, b"", RFC1_SIG))
        self.assertFalse(pure_ed.verify(RFC1_PUB, b"x", RFC1_SIG))
        self.assertFalse(pure_ed.verify(RFC1_PUB, b"", RFC1_SIG[:-1] + b"\x00"))

    def test_roundtrip_and_bad_lengths(self):
        seed = fixed_seed(1)
        pub = pure_ed.public_key(seed)
        sig = pure_ed.sign(seed, b"nova-conformance-manifest/1\nabc\n3\n")
        self.assertTrue(pure_ed.verify(pub, b"nova-conformance-manifest/1\nabc\n3\n", sig))
        self.assertFalse(pure_ed.verify(pub, b"other", sig))
        self.assertFalse(pure_ed.verify(b"short", b"m", sig))
        self.assertFalse(pure_ed.verify(pub, b"m", b"short"))
        with self.assertRaises(ValueError):
            pure_ed.public_key(b"short")

    @unittest.skipUnless(HAVE_CRYPTO, "cryptography not installed")
    def test_matches_cryptography(self):
        for i in range(5):
            seed = fixed_seed(10 + i)
            msg = f"message-{i}".encode()
            key = Ed25519PrivateKey.from_private_bytes(seed)
            self.assertEqual(pure_ed.public_key(seed),
                             key.public_key().public_bytes_raw())
            self.assertEqual(pure_ed.sign(seed, msg), key.sign(msg))
            self.assertTrue(pure_ed.verify(
                key.public_key().public_bytes_raw(), msg, key.sign(msg)))

    def test_tool_backends_agree(self):
        seed = fixed_seed(2)
        msg = signing_message("ab" * 32, 7)
        self.assertEqual(smtool.sign_message(seed, msg, backend="pure"),
                         smtool.sign_message(seed, msg))
        self.assertEqual(smtool.pubkey_from_seed(seed, backend="pure"),
                         smtool.pubkey_from_seed(seed))
        sig = smtool.sign_message(seed, msg, backend="pure")
        self.assertTrue(smtool.verify_message(
            smtool.pubkey_from_seed(seed, backend="pure"), msg, sig,
            backend="pure"))

    def test_key_parsing(self):
        seed = fixed_seed(3)
        pub = pure_ed.public_key(seed)
        for parse_priv, parse_pub in (
                (pure_ed.parse_private_seed, pure_ed.parse_public_key),
                (smtool.parse_private_seed, smtool.parse_public_key)):
            self.assertEqual(parse_priv(seed), seed)
            self.assertEqual(parse_priv(seed.hex().encode() + b"\n"), seed)
            self.assertEqual(parse_priv(seed + pub), seed)  # seed||pub
            self.assertEqual(parse_pub(pub), pub)
            self.assertEqual(parse_pub(pub.hex().encode()), pub)
            with self.assertRaises(ValueError):
                parse_priv(b"nope")
            with self.assertRaises(ValueError):
                parse_pub(b"nope")

    @unittest.skipUnless(HAVE_CRYPTO, "cryptography not installed")
    def test_pem_parsing(self):
        from cryptography.hazmat.primitives import serialization
        key = Ed25519PrivateKey.from_private_bytes(fixed_seed(4))
        priv_pem = key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption())
        pub_pem = key.public_key().public_bytes(
            serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo)
        self.assertEqual(smtool.parse_private_seed(priv_pem), fixed_seed(4))
        self.assertEqual(smtool.parse_public_key(pub_pem),
                         key.public_key().public_bytes_raw())
        # PEM private also yields its public half for pubkey parsing.
        self.assertEqual(pure_ed.parse_public_key(priv_pem),
                         key.public_key().public_bytes_raw())


class ManifestGateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir="/tmp")
        self.root = Path(self.tmp.name)
        self.manifest = make_corpus(self.root)
        self.seed = fixed_seed(5)
        self.pub = pure_ed.public_key(self.seed)

    def tearDown(self):
        self.tmp.cleanup()

    def test_sign_verify_roundtrip(self):
        signed = sign_manifest_ed25519(self.manifest, self.seed, "unit")
        self.assertEqual(signed["signature"]["alg"], "ed25519")
        self.assertEqual(signed["signature"]["public_key"], self.pub.hex())
        self.assertEqual(len(signed["signature"]["value"]), 128)
        self.assertEqual(verify_manifest(self.root, signed, pubkey=self.pub),
                         [])
        self.assertEqual(verify_manifest(
            self.root, signed, pubkey=self.pub, require_signature=True), [])
        # private key never appears in the signed manifest
        self.assertNotIn(self.seed.hex(),
                         manifest_bytes(signed).decode("utf-8"))

    def test_wrong_or_missing_pubkey_fails_closed(self):
        signed = sign_manifest_ed25519(self.manifest, self.seed, "unit")
        errs = verify_manifest(self.root, signed)
        self.assertTrue(any("no public key" in e for e in errs), errs)
        wrong = pure_ed.public_key(fixed_seed(6))
        errs = verify_manifest(self.root, signed, pubkey=wrong)
        self.assertTrue(any("signature" in e for e in errs), errs)
        # tampered signature value (public_key still matches)
        bad = json.loads(json.dumps(signed))
        v = bad["signature"]["value"]
        bad["signature"]["value"] = v[:-1] + ("0" if v[-1] != "0" else "1")
        errs = verify_manifest(self.root, bad, pubkey=self.pub)
        self.assertTrue(any("does not verify" in e for e in errs), errs)
        # embedded public_key is not a trust anchor: swapping it (and the
        # value) to an attacker's key still fails against the trusted pub.
        atk_seed = fixed_seed(7)
        atk = sign_manifest_ed25519(self.manifest, atk_seed, "attacker")
        errs = verify_manifest(self.root, atk, pubkey=self.pub)
        self.assertTrue(any("does not match" in e for e in errs), errs)

    def test_tool_obj_roundtrip(self):
        signed = smtool.sign_manifest_obj(self.manifest, self.seed, "tool")
        self.assertTrue(smtool.verify_manifest_obj(signed, self.pub))
        self.assertTrue(smtool.verify_manifest_obj(signed, self.pub,
                                                   backend="pure"))
        self.assertFalse(smtool.verify_manifest_obj(
            signed, pure_ed.public_key(fixed_seed(8))))


class ToolCliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir="/tmp")
        self.root = Path(self.tmp.name)
        self.manifest = make_corpus(self.root)
        self.priv = self.root / "sign.key"
        self.pubfile = self.root / "sign.pub"
        env = unittest.mock.patch.dict(os.environ, {}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("NOVA_SIGN_KEY_FILE", None)
        os.environ.pop("NOVA_SIGN_PUBKEY_FILE", None)
        os.environ.pop("NOVA_CONFORMANCE_KEY", None)

    def tearDown(self):
        self.tmp.cleanup()

    def genkey(self):
        rc = smtool.main(["genkey", "--out-priv", str(self.priv),
                          "--out-pub", str(self.pubfile)])
        self.assertEqual(rc, 0)
        seed = smtool.parse_private_seed(self.priv.read_bytes())
        return seed, smtool.parse_public_key(self.pubfile.read_bytes())

    def test_genkey_modes_and_refuses_repo(self):
        seed, pub = self.genkey()
        self.assertEqual(stat.S_IMODE(self.priv.stat().st_mode), 0o600)
        self.assertEqual(pub, pure_ed.public_key(seed))
        # refusing to write a private key inside the repo tree
        inside = REPO / "should-not-be-created.key"
        rc = smtool.main(["genkey", "--out-priv", str(inside)])
        self.assertEqual(rc, 4)
        self.assertFalse(inside.exists())
        # refuse to clobber without --force
        self.assertEqual(smtool.main(
            ["genkey", "--out-priv", str(self.priv)]), 4)

    def test_sign_verify_via_env_key_and_gate(self):
        seed, pub = self.genkey()
        os.environ["NOVA_SIGN_KEY_FILE"] = str(self.priv)
        rc = smtool.main(["--root", str(self.root), "sign",
                          "--key-id", "env-test"])
        self.assertEqual(rc, 0)
        loaded = load_manifest(self.root / "conformance/manifest.json")
        self.assertEqual(loaded["signature"]["alg"], "ed25519")
        self.assertNotIn(seed.hex(), manifest_bytes(loaded).decode("utf-8"))
        # tool verify with trusted pubkey file
        self.assertEqual(smtool.main(
            ["verify", "--root", str(self.root),
             "--pubkey-file", str(self.pubfile)]), 0)
        # nova_conformance gate accepts it with the pubkey, fails without
        self.assertEqual(cli_main(
            ["--root", str(self.root), "gate", "--gate", "signed",
             "--pubkey-file", str(self.pubfile)]), 0)
        # with $NOVA_SIGN_KEY_FILE still set the gate derives the pubkey
        self.assertEqual(cli_main(
            ["--root", str(self.root), "gate", "--gate", "signed"]), 0)
        del os.environ["NOVA_SIGN_KEY_FILE"]
        self.assertEqual(cli_main(
            ["--root", str(self.root), "gate", "--gate", "signed"]), 3)
        self.assertEqual(cli_main(
            ["--root", str(self.root), "verify", "--require-signature",
             "--pubkey-file", str(self.pubfile)]), 0)
        # pubkey subcommand prints the .pub contents
        os.environ["NOVA_SIGN_KEY_FILE"] = str(self.priv)
        self.assertEqual(smtool.main(["pubkey"]), 0)

    def test_verify_failures(self):
        seed, pub = self.genkey()
        os.environ["NOVA_SIGN_KEY_FILE"] = str(self.priv)
        self.assertEqual(smtool.main(
            ["sign", "--root", str(self.root)]), 0)
        # wrong trusted pubkey -> signing failure (3)
        self.priv2 = self.root / "other.key"
        self.assertEqual(smtool.main(
            ["genkey", "--out-priv", str(self.priv2),
             "--out-pub", str(self.root / "other.pub")]), 0)
        self.assertEqual(smtool.main(
            ["verify", "--root", str(self.root),
             "--pubkey-file", str(self.root / "other.pub")]), 3)
        # tampered entry -> chain mismatch (2), even though sig is over head
        bad = load_manifest(self.root / "conformance/manifest.json")
        bad["entries"][0]["level"] = "CL-9"
        bad_path = self.root / "tampered.json"
        bad_path.write_bytes(manifest_bytes(bad))
        self.assertEqual(smtool.main(
            ["verify", "--manifest", str(bad_path),
             "--pubkey-file", str(self.pubfile)]), 2)
        # unsigned manifest -> signing failure (3)
        (self.root / "conformance/manifest.json").write_bytes(
            manifest_bytes(self.manifest))
        self.assertEqual(smtool.main(
            ["verify", "--root", str(self.root),
             "--pubkey-file", str(self.pubfile)]), 3)

    def test_sign_without_key_fails(self):
        self.assertEqual(smtool.main(["sign", "--root", str(self.root)]), 3)
        self.assertEqual(smtool.main(["pubkey"]), 3)

    def test_cli_sign_ed25519_flag(self):
        seed, pub = self.genkey()
        os.environ["NOVA_SIGN_KEY_FILE"] = str(self.priv)
        self.assertEqual(cli_main(
            ["--root", str(self.root), "sign", "--ed25519",
             "--key-id", "cli-ed"]), 0)
        loaded = load_manifest(self.root / "conformance/manifest.json")
        self.assertEqual(loaded["signature"]["key_id"], "cli-ed")
        self.assertEqual(verify_manifest(self.root, loaded, pubkey=pub), [])

    def test_subprocess_end_to_end(self):
        tool = str(REPO / "tools/sign_manifest.py")
        env = dict(os.environ)
        env.pop("NOVA_SIGN_KEY_FILE", None)
        env.pop("NOVA_SIGN_PUBKEY_FILE", None)
        r = subprocess.run(
            [sys.executable, tool, "genkey", "--out-priv", str(self.priv),
             "--out-pub", str(self.pubfile)],
            capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        env["NOVA_SIGN_KEY_FILE"] = str(self.priv)
        r = subprocess.run(
            [sys.executable, tool, "sign", "--root", str(self.root),
             "--key-id", "subprocess"],
            capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        r = subprocess.run(
            [sys.executable, tool, "verify", "--root", str(self.root),
             "--pubkey-file", str(self.pubfile)],
            capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("signature OK", r.stdout)


if __name__ == "__main__":
    unittest.main()

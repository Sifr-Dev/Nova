# Conformance signing note

Normative contract: [`spec/CONFORMANCE.md`](../spec/CONFORMANCE.md)
(CR-2/CR-3 manifest and signing chain, CR-9 gates). This note records
the currently provisioned local Ed25519 signer for
`conformance/manifest.json`.

## Current signer (2026-12-11)

- Algorithm / key id: `ed25519` / `ci`
- Signed head: `222345c589ad75d7090a2edebefebb2d129a4be314777c129b15a85ea681d03c`
  (count 113)
- Public key (32-byte hex):
  `d857ec6afef749d6bef5ff1b9931661e2e8c9eaad8ce5ac6c11c0b2823119fa8`
- Public-key fingerprint (SHA-256 of the raw 32-byte public key, hex):
  `65d3f9c1f3fe442c868f3bb948e0a592c86bd92a52f2f4962a1b3c53a3d03b85`

The private key is held **outside** this repository at
`~/.config/nova/signing.key` (file mode `0600`, directory mode
`0700`), generated with
`python3 tools/sign_manifest.py genkey --out-priv ~/.config/nova/signing.key`
and supplied out-of-band via `NOVA_SIGN_KEY_FILE`. Never copy the
private key (or its hex form) into this repo. The embedded
`signature.public_key` in the manifest is identification only; the
trusted public key above (or the `.pub` file beside the private key)
is the verification anchor.

## Verify

```bash
python3 tools/sign_manifest.py verify \
    --pubkey-file ~/.config/nova/signing.key.pub
PYTHONPATH=src python3 -m nova_conformance verify \
    --require-signature \
    --pubkey-file ~/.config/nova/signing.key.pub
PYTHONPATH=src python3 -m nova_conformance gate --gate signed \
    --pubkey-file ~/.config/nova/signing.key.pub   # GATE signed PASS
PYTHONPATH=src python3 -m nova_conformance gate --gate gate0 \
    --pubkey-file ~/.config/nova/signing.key.pub   # GATE gate0 PASS
```

Rotating the key requires re-signing the manifest, updating the
fingerprint above and the signing note in `spec/CONFORMANCE.md`
(CR-3), and re-running the verify/gate commands.

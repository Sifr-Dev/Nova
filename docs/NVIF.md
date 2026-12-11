# Using NVIF traces

Normative format: [`spec/NVIF.md`](../spec/NVIF.md). Everything here
is the Python reference implementation in `src/nvif/` (stdlib only,
Python 3.11+). Run it with `PYTHONPATH=src` from the Nova root.

## Build a trace

```python
from nvif import Builder, encode_trace

b = Builder("demo")
b.data(events=[(100, "start", "boot ok")], seg_id="g")
o = b.open("app", seg_id="o1")
a = b.data("app", events=[(110, "work", "left")], seg_id="a1")
c = b.data("app", parents=(o,), events=[(115, "work", "right")], seg_id="b1")  # fork
m = b.data("app", parents=(a, c), events=[(130, "join", "done")], seg_id="m1")  # merge
b.close("app", parents=(m,), seg_id="c1")

enc = encode_trace(b.build())
print(enc.digest)        # SHA-256 of the canonical text
print(enc.text.decode()) # the .nvif file
```

`parents=None` (the default) chains to the last added segment;
pass `parents=()` for a new root, one id as a string, or a tuple
for forks/merges. Event values are `str` or `bytes`; anything over
16384 bytes spills to a blob automatically (`enc.blobs`).

## Write and verify a bundle

```python
from nvif import write_bundle, verify_path

write_bundle("demo-bundle", trace)   # text + derived binary + blobs + manifest
print(verify_path("demo-bundle", 2)) # deep: manifest, blobs, binary regeneration
```

The manifest is published last and atomically (see spec §6):
consumers should verify before trusting a bundle directory.

## Verify levels

```python
from nvif import verify_text

verify_text(data, 0)  # structure: canonical bytes + grammar
verify_text(data, 1)  # chain: digest DAG, scopes, seq/ts order (default)
verify_path(path, 2)  # deep: + manifest, blob hashes, derived binary
```

Failures raise `NvifError` with a stable code (`E105` = broken hash
chain, `E111` = missing/corrupt blob, `E112` = stale binary), or
exit 1 from the CLI.

## CLI

```bash
PYTHONPATH=src python3 -m nvif digest trace.nvif        # canonical text digest
PYTHONPATH=src python3 -m nvif verify --level deep bundle/
PYTHONPATH=src python3 -m nvif derive trace.nvif trace.nvif.bin
```

The derived binary can be deleted and regenerated at any time with
`derive`; it is a cache, never a source of truth.

## Tests

```bash
python3 -m unittest discover -s tests
```

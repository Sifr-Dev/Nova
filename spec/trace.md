# Nova traces — `.nvif` consolidated specification (NVIF/1)

Consolidated trace specification: canonical text and its digest, physical
and scope segments, the hash-chain fork DAG, 16 KiB blob spill, the derived
binary, the atomic bundle manifest, and verify/replay levels.

This file consolidates the byte-level format in [`NVIF.md`](NVIF.md) with the
lifecycle semantics implemented by the reference implementation in
`src/nvif/` (Python 3.11+, stdlib only). `NVIF.md` remains the original
byte-format statement (grammar, `NVIFB1` layout, error table); where prose
here and `NVIF.md` appear to conflict, the conformance corpus and
`src/nvif/` behavior for v1 are ground truth and this file should be
corrected. Conformance corpus: `conformance/legal/*.nvif`,
`conformance/illegal/*.nvif` (illegal filenames carry the expected error
code, e.g. `crlf.E101.nvif`). Tests: `tests/test_nvif.py` (§12).

Normative keywords MUST / MUST NOT / SHOULD are used as in RFC 2119.

## 0. Authority model

A `.nvif` trace has exactly one authoritative form:

| Artifact | Role | Trusted? |
|---|---|---|
| canonical text (`trace.nvif`) | Sole authority. Its SHA-256 is the trace digest; segment digests chain over it. | Yes, after verification at the required level (§9). |
| derived binary (`trace.nvif.bin`, `NVIFB1`) | Deterministic cache/index regenerated from the text (§7). | Never on its own; only as byte-equal to regeneration. |
| blobs (`blobs/<sha256>`) | Content-addressed spilled values (§6). | Only after re-hashing the bytes (§9, level 2). |
| manifest (`manifest.json`) | Commit record describing text, segments, blobs, binary (§8). | Only if canonical and consistent with the text (level 2). |

Nothing binary is ever trusted over the text. Deleting the derived binary
loses nothing; deleting a blob loses payload bytes that the text references
but does not contain; deleting the manifest makes a bundle *uncommitted*
(§8) even if the text is present.

## 1. Canonical text and the trace digest

The writer (`encode_trace`, `src/nvif/text.py`) produces exactly this form;
the parser (`parse_text`) rejects anything else instead of normalizing
silently.

* UTF-8, LF line endings, exactly one final LF. No BOM, no blank lines, no
  trailing whitespace, no control characters (`E101`).
* Single-space field separators; fields in the fixed order shown in the
  grammar. Numbers are decimal without leading zeros (`-0` forbidden);
  timestamps are int64 (`E102` on malformed numbers).
* Segments appear in **canonical order** (§3): a topological order of the
  parent DAG (parents before children) with ties broken by segment id.
* Parent lists are `-` (genesis) or comma-separated `id@digest` entries
  sorted by segment id, no duplicates. Digests are lowercase hex SHA-256.

```
trace-file    = "NVIF/1" LF
                "trace id=" trace-id LF
                *( data-segment / scope-segment )
                "endtrace segments=" n-segments " events=" n-events LF
data-segment  = "seg " seg-id " scope=" scope " parents=" plist LF
                *event-line
                "endseg " seg-id LF
scope-segment = "scope " seg-id ("open" / "close") " " scope " parents=" plist LF
                "endseg " seg-id LF
event-line    = "ev " seq " " ts " " kind " " value-token LF
plist         = "-" / parent-ref *("," parent-ref)
parent-ref    = seg-id "@" hex64
value-token   = blob-ref / inline-token
blob-ref      = "blob:" hex64
inline-token  = "~" / 1*( literal / "%" HEXDIG )
```

Identifiers (trace id, segment id, each scope path component) match
`[A-Za-z0-9][A-Za-z0-9_.-]*`. A scope is `-` (root) or `/`-joined
identifiers (`app`, `app/db`, …). Event kinds match `[a-z][a-z0-9_.-]*`.

### 1.1 Trace digest

```
trace_digest = SHA-256( canonical text bytes )     (lowercase hex, 64 chars)
```

The digest covers every byte: header, escaping choices, parent citations,
segment order and the `endtrace` counts. Any byte change changes the digest,
even a change the structure level accepts (§9). `nvif digest FILE` prints
this value; note it parses at level 0 only (§9.3) — it names the bytes, it
does not chain-verify them. Consumers pinning a trace SHOULD record the
digest beside the file (the bundle manifest does, §8).

### 1.2 Inline values and escaping

An event value is a byte string. Inline, it is percent-escaped: bytes in
`[A-Za-z0-9-._]` are literal, every other byte is `%XX` with uppercase hex;
the empty value is the token `~`. Escaping is minimal and checked by
re-encoding: decoding then re-encoding a token MUST reproduce it exactly
(lowercase `%2f`, or escaping a literal byte, is `E110`). A literal value
whose bytes start with `blob:` cannot collide with a blob reference: the
colon is not a literal byte, so it is escaped (`blob%3A…`).

## 2. Segments: physical blocks and scope effects

Every segment is simultaneously:

* a **physical block** — the contiguous byte span in the canonical text from
  its header line (`seg …` / `scope …`) through its `endseg` line inclusive,
  each line LF-terminated. The span is recorded as `offset` (byte offset of
  the header line) and `length` (span length in bytes) in the manifest and
  the derived binary, and is the unit hashed in §3; and
* a **logical DAG node** — with an id, a kind, a scope effect (§2.2), and a
  parent set (§3).

Counts: `endtrace segments=` counts *all* segments, scope segments
included; `endtrace events=` counts `ev` lines only. Mismatches are `E109`.

### 2.1 Segment kinds

| Kind | Header | Events | Scope field means |
|---|---|---|---|
| `data` | `seg <id> scope=<scope> parents=<plist>` | zero or more `ev` lines | the scope the events occur in (`-` = root) |
| `open` | `scope <id> open <path> parents=<plist>` | none | the path pushed |
| `close` | `scope <id> close <path> parents=<plist>` | none | the path popped |

Scope segments are physical segments in every respect — own id, parent
citations, digest, offset/length — but carry no events. A data segment MAY
carry zero events.

Event `seq` numbers are assigned globally **in file (canonical) order**
across all data segments: `0, 1, …, n-1` (§4). Because canonical order
interleaves fork branches deterministically (§3), `seq` is a presentation
order, not a causal order.

### 2.2 Scope stack (logical view)

Scopes form a stack per root-to-segment path in the DAG. The stack is
*derived*, never stored: each segment has an outgoing stack computed from
its parents' outgoing stacks.

* Genesis (no parents): incoming stack is empty; top is `-`.
* Merge rule: all parents MUST hand over the *identical* outgoing stack,
  otherwise the merge would have ambiguous scope (`E107`). The incoming
  stack is that shared stack.
* `open P` requires the stack top to be `P`'s parent path (`-` for a
  top-level scope, else `P` minus its last component), then pushes `P`.
* `close P` requires `P` to be the stack top, then pops it. `open`/`close`
  paths MUST NOT be `-`.
* A data segment's declared scope MUST equal the stack top (`-` at root);
  its outgoing stack is unchanged.

Violations are `E107`. There is no rule that a trace end with an empty
stack: ending inside an open scope is representable and accepted by the
reference implementation. Note the stack is per-path: sibling branches may
hold different stacks simultaneously (that is exactly what the merge rule
polices at join points). Replay MUST therefore carry one stack per segment
(§10), not one global stack walked in file order.

## 3. Hash-chain fork DAG

Each segment (data and scope segments alike) is a node in a directed acyclic
graph; `parents=` lists its predecessors.

```
block(seg)         = bytes from the seg/scope header line through the
                     endseg line, inclusive, each LF-terminated
digest(seg)        = SHA-256( || raw_digest(p) for p in parents(seg),
                             sorted by parent id  ||  block(seg) )
trace_digest       = SHA-256( canonical text bytes )
```

A header cites each parent's digest (`id@digest`); chain verification
recomputes every digest in file order and compares the citations (`E105` on
mismatch). Genesis segments hash their block alone. Forks are segments
sharing a parent; merges are segments with two or more parents. A merge's
digest prefix concatenates parent digests sorted by parent id, regardless
of builder argument order.

Structural rules:

* Segment ids are unique (`E104`); parents must be defined earlier in the
  file, so cycles are unrepresentable in text (`E104` for a self- or
  later-reference; `E106` is builder-side only, when a model graph is
  cyclic or a segment is its own parent).
* File order must equal the **canonical order** (`E103`): Kahn topological
  order (parents first) with the ready set always popped by smallest
  segment id. This order is a pure function of the DAG — builder insertion
  order does not affect the text (except through event order within a
  segment and the builder's default `parents=None` chaining, §11).
* Parent lists must be sorted by segment id (`E103`); duplicate parent
  citations are `E102`.

**Anchoring caveat.** A segment's digest is anchored in the text only by
its *children's* citations. Recomputing a leaf segment (no children)
changes its digest but nothing in the text compares it — chain verification
(level 1) alone does not detect leaf tampering. Leaves are anchored by the
trace digest (expected digest, or the manifest's segment table at level 2,
or a regenerated binary). A tamper in a non-leaf segment is detected at
level 1 because its children cite the original digest (`E105`).

### 3.1 Worked example

The demo trace (`examples/build_nvif_demo.py`, one spilled value; digests
abbreviated):

```
NVIF/1
trace id=demo
seg g scope=- parents=-
ev 0 100 start boot%20ok
endseg g
scope o1 open app parents=g@2631d0fd…a19c13e
endseg o1
seg a1 scope=app parents=o1@df3e90fd…1b683aa4a43464384d79d2081f53f39b9d
ev 1 110 work left
ev 2 120 blob blob:42e8bc96b8eec8c4e5d503483ba0cb843ce95243c8ca8575ffc69cd25d12c61c
endseg a1
seg b1 scope=app parents=o1@df3e90fd…1b683aa4a43464384d79d2081f53f39b9d
ev 3 115 work right
endseg b1
seg m1 scope=app parents=a1@230243da…46081459ddd08cfff8a48f57ef4,b1@87cffeb0…99dab245438ce3
ev 4 130 join done
endseg m1
scope c1 close app parents=m1@be7c9dc9…c6abb211e
endseg c1
endtrace segments=6 events=5
```

Trace digest `1179b7ee59c2772d641a51a6931ea15b7b18bee1e1bb1371a5acf4db889efa8f`;
6 segments (4 data, 2 scope), 5 events. `a1`/`b1` fork from `o1`; canonical
order places `a1` before `b1` (id tie-break). `m1` merges them (both hand
over stack `(app,)`). Physical spans start at offsets 21, 79, 182, 388,
511, 701. Note `b1`'s timestamp 115 follows `a1`'s 120 in file order —
allowed, because monotonicity is per path (§4), and `seq` 3 simply records
the presentation position.

## 4. Event ordering: seq and timestamps

* `seq` is `0, 1, …, n-1` in file order (`E108` on any break).
* Timestamps are non-decreasing **along every parent path** (`E108`):
  walking from a segment, its last event timestamp (or, for an eventless
  segment, the inherited maximum of its parents' effective timestamps)
  lower-bounds every event in the segment, in order. Unrelated branches
  interleave freely and may go backwards relative to each other in file
  order (see `b1` above).

## 5. Event lines

Each `ev` line inside a data segment is one event record:
`ev <seq> <ts> <kind> <value-token>`, where `seq` is the global presentation
index (§2.1, §4), `ts` an int64 timestamp, `kind` as in §1, and the value
token is inline-escaped bytes (§1.2) or a blob reference (§6). Events
within a segment replay in line order; segments replay in canonical order
(§10).

## 6. Blob spill (16 KiB)

A value whose raw bytes exceed **16384 bytes** MUST NOT be inline; the token
is `blob:<sha256(value)>` and the bytes live in the blob store at
`blobs/<sha256>` (content-addressed, immutable, no extension). Values of
16384 bytes or fewer MUST be inline.

| Raw value size | Required form | Violation |
|---|---|---|
| ≤ 16384 | inline token | `E114` if found as a blob (level 2) |
| > 16384 | `blob:…` reference | `E114` if inline (level 0) |

Identical spilled values deduplicate to one blob (the store key is the
content hash). The text records only the digest — not the size — so size
and content are established only at deep verification by reading the blob
and re-hashing (`E111` missing/hash mismatch, `E114` small blob). A blob
reference to a missing or small blob passes levels 0–1; it fails only at
level 2 (§9). In the parsed model a spilled event has `value = None` and
`blob = <digest>`; an inline event has the raw bytes and `blob = None`.

## 7. Derived binary (NVIFB1)

`encode_binary` renders a deterministic binary cache from the parsed text —
same text in, same bytes out, always. It is **derived, never canonical**:
deleting it loses nothing, and a stale or tampered copy is detected at deep
verification by regeneration and byte comparison (`E112`), not by trusting
its contents. `encode_binary` itself runs the chain check first, so a
binary cannot be derived from a chain-broken text. `decode_binary` is
structural only (magic, trailer checksum, field consumption, counts); only
regeneration establishes semantic equality with the text.

Layout (big-endian; `lp(s)` = u16 byte-length + UTF-8 bytes):

```
magic        "NVIFB1\0\0"                       (8 bytes)
text_len     u64be
text_digest  sha256(canonical text)             (32 bytes, raw)
seg_count    u32be     ev_count  u32be
per segment, in canonical order:
  kind_code  u8 (0 data, 1 open, 2 close)
  id         lp        scope  lp
  parents    u8 count; per parent: lp(id) + digest (32 bytes)
  digest     32 bytes
  offset     u64be     length u64be   (physical block span, §2)
  events     u32be count; per event:
               seq u64be, ts i64be, kind lp,
               flag u8: 0 -> u32be len + raw bytes (inline value)
                        1 -> digest (32 bytes, blob reference)
trailer      sha256(all preceding bytes)        (32 bytes)
```

The binary mirrors the physical view (offsets/lengths) for indexing into
the text and the logical view (digests, parents, blob references) for
chain consumers, but it contains no spilled bytes and no information not
derivable from the text plus the blob digests.

## 8. Bundles and the atomic manifest

A bundle is a directory:

```
trace.nvif        canonical text (authoritative)
trace.nvif.bin    derived binary (optional)
manifest.json     commit record
blobs/<sha256>    spilled values
```

`manifest.json` is canonical JSON (sorted keys, compact separators,
`ensure_ascii`, one trailing LF) with exactly these fields:

| Field | Content |
|---|---|
| `format`, `version` | `"NVIF/1"`, `1` |
| `trace_id` | trace id from the text header |
| `trace` | `{path: "trace.nvif", sha256: <trace digest>, size: <text bytes>}` |
| `segments` | per-segment `{id, kind, scope, parents, digest, offset, length, events}` in canonical order |
| `segments_count`, `events` | totals (scope segments included in the former) |
| `blobs` | `[{path: "blobs/<sha256>", sha256, size}]` sorted by digest |
| `binary` | `{path: "trace.nvif.bin", sha256, size}` or `null` if absent |

### 8.1 Publishing protocol (`write_bundle`)

Every file is written by the same atomic primitive: write a
`.tmp-<name>-<pid>` sibling in the *same* directory, fsync the file,
`os.replace` onto the destination, fsync the directory.

1. Write new blobs (sorted by digest; an existing blob whose content
   already hashes to its name is kept untouched).
2. Derive the binary in memory (`with_binary`); build the manifest object.
3. Atomically replace `trace.nvif`, then `trace.nvif.bin` (if the binary is
   disabled, an existing `trace.nvif.bin` is unlinked at this point).
4. Atomically replace `manifest.json` **last** — this rename is the commit
   point.

### 8.2 Crash semantics

* Crash during any single file write: the destination keeps its previous
  complete contents; a `.tmp-*` leftover may remain and MUST be ignored by
  readers/verifiers.
* Crash before the manifest rename, with a previous bundle present: the old
  manifest still describes the old text. Any already-replaced file
  (text/binary) no longer matches it and is detected at level 2 (`E113`
  manifest/text mismatch is checked before binary regeneration).
* Crash before the manifest rename, with no previous bundle: the directory
  may hold a complete-looking `trace.nvif` (+ binary/blobs) but no
  manifest. There is **no committed bundle**: deep verification fails
  `E113` ("manifest.json is missing; bundle is not committed").
* Crash after unlinking a disabled binary but before the manifest rename:
  the old manifest lists a binary that is now missing — detectable at
  level 2 (`E112`) until the commit lands.

The contract is therefore *detectability at the commit point*, not
invisibility of intermediate files: a reader that skips deep verification
can observe a half-published directory, which is why replay gates (§10)
require the manifest check before trusting bundle contents. Rule for
consumers: **no manifest, no committed bundle; manifest present but
inconsistent with the text, not committed either.**

## 9. Verification levels

Levels are cumulative. `nvif verify [--level 0|1|2|structure|chain|deep] PATH`
(default 1); failures print `E1xx: message` to stderr and exit 1.

| Level | Name | Checks | Failure codes |
|---|---|---|---|
| 0 | structure | byte-canonical form (§1), grammar, escaping, parent-defined-earlier, duplicate ids, canonical segment order, parent-list order, `endtrace` counts, inline spill limit | E101–E104, E109, E110, E114 (inline) |
| 1 | chain | + segment-digest chain vs header citations, scope-stack discipline incl. merge rule, `seq` `0..n-1`, per-path timestamp monotonicity | E105, E107, E108 |
| 2 | deep | + manifest present, canonical and consistent with the text (format/version, trace id, trace digest/size, segment table, counts); every blob reference present with matching hash and size > 16384; manifest blob inventory == text references, with correct paths/sizes; listed derived binary present and byte-equal to regeneration (`E112`); no unexpected bundle files (`.tmp-*` ignored, `blobs/*` single-level allowed) | E111–E114 |

### 9.1 What "deep" means off-bundle

* Bundle directory (level 2): full §8/§9 checks above.
* Lone `.nvif` file (level 2): sibling `blobs/` store is checked for the
  file's references (if any) and a sibling `<file>.bin` is checked if
  present. There is no manifest to check.
* `verify_text(bytes, level)`: levels 0–1 operate on bare text. Level 2 is
  accepted but behaves as level 1 (deep checks need the surrounding bundle;
  use `verify_path`).

### 9.2 Level boundaries (what each level deliberately does not see)

* A canonical-but-tampered text passes level 0 and fails level 1 (`E105`)
  when the tampered segment has children (§3 anchoring caveat).
* Missing blobs and stale binaries pass levels 0–1 and fail level 2
  (`E111`/`E112`).
* A bundle below level 2 is verified on its text alone: manifest, blobs
  and binary are ignored (the directory must still contain `trace.nvif`).

### 9.3 CLI

`nvif digest FILE` (level-0 parse, prints trace digest), `nvif verify`
(default level 1), `nvif derive FILE OUT.bin` (parse + chain check, then
write the derived binary atomically). Exit status 1 with `E1xx: …` on
stderr for verification failures; `E100` for I/O / unknown level / missing
path.

## 10. Replay

Verification produces a trustworthy *representation*; replay is the
consumer protocol that walks it deterministically. The reference library
exposes the primitives (`parse_text`, `check_chain` via level ≥ 1,
`ParsedTrace.blob_refs`, the blob store layout) but no `replay()` function
or CLI subcommand in v1 — replay below is normative for consumers.

### 10.1 Replay gates

| Gate | Minimum verify level | What replay may rely on |
|---|---|---|
| Structural | 0 | bytes are canonical text; nothing semantic (digests/scopes/timestamps unchecked) — suitable only for untrusted rendering/diagnostics |
| Chain | 1 | DAG topology, scope stacks, seq/ts ordering, hash chain (non-leaf anchored) — suitable for causal/topology replay |
| Deep | 2 | + committed manifest, hydrated blob payloads (re-hashed, > 16 KiB), derived binary if relied upon — required whenever payload bytes or bundle state are consumed |

### 10.2 Replay algorithm

1. Verify at the gate level (§9) before replaying anything.
2. Walk segments in canonical (file) order — a valid topological
   linearization: every parent is replayed before its children. `seq`
   enumerates this presentation order; it is NOT causal order across fork
   branches, and timestamps need not be globally monotonic (§4). Causal
   consumers follow parent edges per path; a merge replays after all its
   parents on every path.
3. Maintain the scope stack **per segment**: a segment's incoming stack is
   its parents' shared outgoing stack (level 1 guarantees agreement);
   `open` pushes, `close` pops, `data` events render under the declared
   scope. Do not use a single global stack in file order — fork branches
   legitimately hold different stacks simultaneously (§2.2).
4. Hydrate values: inline events carry raw bytes; blob events carry only a
   digest — resolve `blobs/<digest>`, re-hash, and enforce > 16384 bytes
   (level 2, or equivalently at hydration time). At chain gate a blob event
   replays as a reference with no payload.
5. Determinism: replaying the same trace digest MUST yield the same
   segment/event sequence, scope attribution, and blob references; the
   derived binary, if consulted, MUST first be regeneration-checked (§7).

Trap: rebuilding a model trace from a parsed trace (`to_model`) replaces
spilled values with empty bytes — their bytes live in the store, not the
text. Re-encoding such a model without restoring blob bytes produces a
*different* (wrong) trace. Restore payloads from the store before any
re-encode; never round-trip spilled events through the model blind.

## 11. Reference implementation map (`src/nvif/`)

| Module | Contents |
|---|---|
| `model.py` | `Event`, `Segment`, `Trace`, `Builder` (`parents=None` chains to last added, `()` = new root, string = one parent, tuple = explicit fork/merge set), `canonical_order` (Kahn + id tie-break) |
| `text.py` | `BLOB_LIMIT = 16384`, `encode_trace`, `parse_text` (level 0), `check_chain`/`check_scopes` (level 1), escaping, `segment_digest`, `ParsedTrace`/`ParsedSegment`/`ParsedEvent` |
| `binary.py` | `MAGIC`, `encode_binary` (runs chain check), `decode_binary` (structural) |
| `bundle.py` | `write_bundle`, `verify_text`, `verify_path`, `parse_level`, `canonical_manifest_bytes`, `atomic_write`, `Report` |
| `errors.py` | `NvifError` with stable `.code` (`E1xx`), optional line |
| `cli.py` | `digest` / `verify` / `derive` subcommands |

`NvifError` codes: `E100` I/O / unknown level / missing path; `E101`
non-canonical bytes; `E102` grammar; `E103` non-canonical ordering; `E104`
duplicate id / unknown or later parent; `E105` parent-digest citation
mismatch; `E106` cycle (builder-side); `E107` scope-stack violation;
`E108` seq/timestamp ordering; `E109` endtrace counts; `E110`
non-canonical escaping; `E111` blob missing/hash mismatch; `E112` derived
binary malformed/stale; `E113` manifest missing/non-canonical/inconsistent
or stray bundle files; `E114` spill rule violated.

### 11.1 Reference alignment notes (non-normative)

Behavior below is what v1 `src/nvif/` actually does; consumers MUST NOT
assume stronger checks than §9 lists:

* `verify_text(…, 2)` silently caps to level 1 (§9.1).
* Deep verification checks the manifest blob *inventory* against text
  references and the stray-file scan permits any single-level `blobs/*`
  file; an orphan on-disk blob not listed in the manifest is tolerated.
  Empty stray directories are likewise ignored.
* `encode_trace` enforces canonical order, parents, and scope discipline,
  but does NOT enforce per-path timestamp monotonicity — a backwards
  timestamp encodes fine and fails level-1 verification (`E108`). The
  level-0 parser likewise does not bound timestamps to int64 (the model
  builder does; the binary encoder requires i64).
* `nvif digest` is level 0 only (§9.3).

## 12. Conformance and tests

From the Nova root:

```bash
python3 -m unittest discover -s tests          # all tests (incl. test_nvif.py)
PYTHONPATH=src python3 -m nvif verify --level deep <bundle-or-file>
PYTHONPATH=src python3 examples/build_nvif_demo.py [bundle-dir]
```

`tests/test_nvif.py` (12 tests) coverage map:

| Test | Property pinned |
|---|---|
| `test_roundtrip_manual_digests` | segment digests recomputed independently from raw text slices + parent refs; trace digest = SHA-256(text) |
| `test_canonical_order_ignores_insertion` | canonical order is a function of the DAG, not insertion order |
| `test_escaping_roundtrip` | tricky bytes, empty value (`~`), and literal `blob:x` round-trip; raw bytes never appear inline |
| `test_tamper_passes_structure_fails_chain` | canonical tamper: level 0 passes, level 1 `E105` |
| `test_inline_over_limit_rejected` | inline value > 16384 bytes → `E114` at parse |
| `test_scope_merge_mismatch` | merge of parents with differing stacks → `E107` |
| `test_spill_boundary` | exactly 16384 inline / 16385 spilled; deep verify counts blobs |
| `test_binary_is_derived_and_deterministic` | regeneration is byte-stable; flipped byte → `E112` at deep |
| `test_missing_blob_deep_only` | missing blob passes level 1, fails level 2 `E111` |
| `test_manifest_is_the_commit_point` | `.tmp-*` leftovers ignored; replacement bundle commits; new text + old manifest → `E113` |
| `test_conformance_fixtures` | every `conformance/legal/*.nvif` verifies at level 1; every `conformance/illegal/*.nvif` fails with the code in its filename (`crlf.E101`, `trailing-ws.E101`, `segment-order.E103`, `duplicate-id.E104`, `unknown-parent.E104`, `scope-close.E107`, `bad-escape.E110`, `counts.E109`) |
| `test_cli_digest_verify_derive` | CLI digest == SHA-256(file bytes); `derive` output == `encode_binary(parse)`; tampered file → exit 1, `E105` |

# NVIF/1 — Nova trace interchange format

A `.nvif` trace file is **text only**. The canonical text is the sole
authority: its SHA-256 is the trace digest, every segment digest is
chained over its parents, and all other artifacts (derived binary,
manifest, blob files) are either regenerable from the text or
content-addressed by digest. Nothing binary is ever trusted over the
text.

Reference implementation: `src/nvif/` (Python 3.11+, stdlib only).
Conformance corpus: `conformance/legal/*.nvif`,
`conformance/illegal/*.nvif` (illegal filenames carry the expected
error code, e.g. `crlf.E101.nvif`).

## 1. Canonical text

* UTF-8, LF line endings, exactly one final LF. No BOM, no blank
  lines, no trailing whitespace, no control characters.
* Single-space field separators; fields in the fixed order shown in
  the grammar. Numbers are decimal without leading zeros (`-0`
  forbidden); timestamps are int64.
* Segments appear in **canonical order**: a topological order of the
  parent DAG (parents before children) with ties broken by segment id.
* Parent lists are `-` (genesis) or comma-separated `id@digest`
  entries sorted by segment id. Digests are lowercase hex SHA-256.
* The writer (`encode_trace`) produces exactly this form; the parser
  rejects anything else instead of normalizing silently.

### Grammar

```
trace-file  = "NVIF/1" LF
              "trace id=" trace-id LF
              *( data-segment / scope-segment )
              "endtrace segments=" n-segments " events=" n-events LF
data-segment= "seg " seg-id " scope=" scope " parents=" plist LF
              *event-line
              "endseg " seg-id LF
scope-segment = "scope " seg-id ("open" / "close") " " scope " parents=" plist LF
              "endseg " seg-id LF
event-line  = "ev " seq " " ts " " kind " " value-token LF
plist       = "-" / parent-ref *("," parent-ref)
parent-ref  = seg-id "@" hex64
value-token = blob-ref / inline-token
blob-ref    = "blob:" hex64
inline-token= "~" / 1*( literal / "%" HEXDIG )
```

Identifiers match `[A-Za-z0-9][A-Za-z0-9_.-]*`. A scope is `-` (root)
or `/`-joined identifiers (`app`, `app/db`, …). Event kinds match
`[a-z][a-z0-9_.-]*`.

### Inline values and escaping

An event value is a byte string. Inline, it is percent-escaped:
bytes in `[A-Za-z0-9-._]` are literal, every other byte is `%XX`
with uppercase hex; the empty value is the token `~`. Escaping is
minimal and checked by re-encoding: decoding then re-encoding a
token must reproduce it exactly (lowercase `%2f`, or escaping a
literal byte, is `E110`).

## 2. Digests and the hash-chain DAG

Each segment (data and scope segments alike) is a node in a directed
acyclic graph; `parents=` lists its predecessors.

```
block(seg)         = bytes from the seg/scope header line through the
                     endseg line, inclusive, each LF-terminated
digest(seg)        = SHA-256( || raw_digest(p) for p in parents(seg),
                              sorted by parent id  ||  block(seg) )
trace_digest       = SHA-256( canonical text bytes )
```

A header cites each parent's digest (`id@digest`); the chain check
recomputes every digest and compares the citations (`E105` on
mismatch). Forks are segments sharing a parent; merges are segments
with two or more parents.

Structural rules (level 0/1):

* Segment ids are unique (`E104`); parents must be defined earlier in
  the file, so cycles are unrepresentable (`E104`/`E106`).
* File order must equal the canonical topological order (`E103`).
* Event `seq` is `0,1,…,n-1` in file order (`E108`).
* Timestamps are non-decreasing along every parent path (`E108`);
  unrelated branches may interleave freely.
* `endtrace` counts must match the actual segment/event totals
  (`E109`).

## 3. Segments and scopes

Data segments carry events under a declared scope. Scope segments
(`open`/`close`) push and pop the scope stack and carry no events.
Rules, evaluated per root-to-segment path in the DAG:

* `open P` requires the current stack top to be `P`'s parent path
  (`-` for a top-level scope), then pushes `P`.
* `close P` requires `P` to be the stack top, then pops it.
* A data segment's declared scope must equal the stack top (`-` at
  root).
* A merge segment's parents must all hand over the *identical*
  stack; otherwise the merge would have ambiguous scope (`E107`).

Violations are `E107`.

## 4. Blob spill (16 KiB)

A value whose raw bytes exceed **16384 bytes** must not be inline;
the token is `blob:<sha256(value)>` and the bytes live in the blob
store at `blobs/<sha256>` (content-addressed, immutable). Values of
16384 bytes or fewer must be inline — an inline token decoding to
more than 16384 bytes is `E114`, and so is a blob of ≤16384 bytes
found at deep verification. Blob content is verified by re-hashing
(`E111`).

## 5. Derived binary (NVIFB1)

`encode_binary` renders a deterministic binary cache from the parsed
text — same text in, same bytes out, always. It is **derived, never
canonical**: deleting it loses nothing, and a stale or tampered copy
is detected at deep verification by regeneration and byte comparison
(`E112`), not by trusting its contents.

Layout (big-endian; `lp(s)` = u16 byte-length + UTF-8):

```
magic        "NVIFB1\0\0"                       (8 bytes)
text_len     u64bea
text_digest  sha256(canonical text)             (32 bytes)
seg_count    u32be     ev_count  u32be
per segment, in canonical order:
  kind_code  u8 (0 data, 1 open, 2 close)
  id         lp        scope  lp
  parents    u8 count; per parent: lp(id) + digest (32 bytes)
  digest     32 bytes
  offset     u64be     length u64be   (block span in the text)
  events     u32be count; per event:
               seq u64be, ts i64be, kind lp,
               flag u8: 0 -> u32be len + raw bytes (inline value)
                        1 -> digest (32 bytes, blob reference)
trailer      sha256(all preceding bytes)        (32 bytes)
```

## 6. Bundles and the atomic manifest

A bundle is a directory:

```
trace.nvif        canonical text (authoritative)
trace.nvif.bin    derived binary (optional)
manifest.json     commit record
blobs/<sha256>    spilled values
```

`manifest.json` is canonical JSON (sorted keys, compact separators,
one trailing LF) recording format/version, trace id, the text digest
and size, per-segment `{id, kind, scope, parents, digest, offset,
length, events}`, counts, the blob inventory (`{path, sha256,
size}`), and the binary entry (`null` if absent).

Publishing protocol (`write_bundle`):

1. Write new blobs (content-addressed; existing identical blobs are
   kept) via temp-file + rename.
2. Write text, binary and manifest each to a `.tmp-<name>-<pid>`
   sibling in the same directory, fsync the file.
3. `os.replace` text, then binary, then **manifest last**, fsyncing
   the directory after each rename.

The manifest rename is the commit point. A crash before it leaves
the previous committed bundle (or none) intact and at most ignored
`.tmp-*` leftovers; readers must check the manifest first. A text
file replaced without its manifest is detectable at deep level as a
manifest mismatch (`E113`) — that is the visibility contract: no
manifest, no committed bundle.

## 7. Verification levels

| Level | Name | Checks | Failure codes |
|---|---|---|---|
| 0 | structure | byte-canonical form, grammar, escaping, parent-defined-earlier, canonical order, endtrace counts | E101–E104, E109, E110, E114 (inline) |
| 1 | chain | + segment digest chain vs header citations, scope-stack discipline incl. merge rule, seq `0..n-1`, per-path timestamp monotonicity | E105, E107, E108 |
| 2 | deep | + manifest present, canonical and consistent with the text; every blob present with matching hash and size >16384; blob inventory == references; derived binary regenerates byte-equal; no unexpected files (`.tmp-*` ignored) | E111–E114 |

Level 2 on a lone `.nvif` file (no directory) checks the sibling
`blobs/` store for any references and a sibling `<file>.bin` if
present; manifest checks apply to bundle directories.

CLI: `nvif verify [--level 0|1|2|structure|chain|deep] PATH`
(default 1), `nvif digest FILE`, `nvif derive FILE OUT.bin`.
Exit status 1 with `E1xx: message` on stderr for verification
failures.

## 8. Error codes

| Code | Meaning |
|---|---|
| E100 | I/O error / unknown level / missing path |
| E101 | not byte-canonical (BOM, CR, blank line, trailing space, missing final LF, control char, non-UTF-8) |
| E102 | grammar violation (line forms, field order, malformed ids/numbers/parent refs) |
| E103 | non-canonical ordering (segment order, parent list order) |
| E104 | duplicate segment id, unknown or later parent |
| E105 | parent digest citation != recomputed segment digest |
| E106 | cycle in the segment graph (builder-side; unrepresentable in text) |
| E107 | scope-stack violation, incl. merge with differing stacks |
| E108 | event sequence or per-path timestamp ordering |
| E109 | endtrace count mismatch |
| E110 | non-canonical percent-escaping |
| E111 | blob missing or hash mismatch |
| E112 | derived binary malformed, stale, or differs from regeneration |
| E113 | manifest missing, non-canonical, inconsistent, or stray bundle files |
| E114 | spill rule violated (value inline/blob on the wrong side of 16 KiB) |

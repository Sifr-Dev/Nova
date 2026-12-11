# Nova Builtin I/O — frozen compiler surface (v1; target spec, no implementation)

Status: frozen subset spec for the S1/F0 compiler itself. This is the
Stage-0 freeze requested as Q1/Q3/Q8-slice in `src/s1/README.md` (B3: "Builtin
I/O surface does not exist as a spec") — names, signatures, effects, error
channels, ordering, and exit codes below are **frozen**: changing any of them
is a DLOG event followed by an S0 refreeze and a fresh fixpoint (BOOTSTRAP
BS-P3/§3.4 rule, applied here). No code exists for this surface today and no
generation exists (BOOTSTRAP status discipline: S0/S1 are planned artifacts);
"frozen" claims spec stability, never implementation. This document contains
no implementation; signature blocks are the normative surface.

Cites, restated nowhere divergently: `spec/GRAMMAR.md` (§3.1 functions, §3.2
closed effect atoms, §3.3 angle generics), `spec/BOOTSTRAP.md` (§3.1 F0
effect whitelist, §3.2 minimal runtime, §4.3 determinism, §6 gate exits,
§8 syscall tiers BS-S), `spec/SPEC-0001.md` (Stdlib row: modules include
`fs`/`process`/`env`/`console` — design intent, most not yet declared;
Errors row: `Result<T,E>` + `?` + `fail`, traps exit 101), `spec/text.md`
(TX-OWN/TX-LEN/TX-CONV: `Str`/`String`/`Bytes`/`[u8]`, byte counts),
`spec/SPEC-ALLOCATORS.md` (AL-D1 `ScopeArena`, AL-P3 `Err(AllocError)`),
`spec/SEMANTICS.md` (§4 traps, §10 classification), `spec/scope-cleanup.md`
(SC-U trap unwind), `spec/DIAGNOSTICS.md` (§2 candidate schema, §3 sort,
§4 `explain` exits), `spec/CONFORMANCE.md` (CR-9 gate exits), and the
stdlib skeletons (`stdlib/README.md` stub policy, `stdlib/error.md` error
homes, `stdlib/text.md` signature conventions).

**Alignment with the stdlib `fs` spec.** There is no `stdlib/fs.md` in tree
today (`stdlib/` declares only core/collections/text/numeric/error;
SPEC-0001 lists `fs` among modules "not yet even declared as signatures").
This file is therefore the aligning authority for the frozen subset: when
`stdlib/fs.md` lands, every name in §3 below MUST be adopted with identical
spelling, parameter/return types, `Result` error type, and effect set, or
both files MUST be amended together by DLOG. The full `fs` surface may add
names freely; it may not silently change these. Where the F1 `fs` spec
later splits effect atoms this subset cannot charge (FsCreate/FsDelete —
§2), that split is recorded as a stage divergence on the same signatures,
not as a rename.

Local IDs `BIO-*`. No new `NOVA-*` diagnostic codes are registered here
(`spec/DIAGNOSTICS.md` owns the registry); `FsError`/`ArgvError` values are
ordinary `Result` payloads, never diagnostics.

## 0. Principles (`BIO-P*`)

- BIO-P1 Smallest surface that starts a compiler. Only what the S1/F0
  compiler process itself needs is frozen: argv in, files in/out, diagnostics
  to stderr, one bump arena, trap 101, exit codes. Everything else (directory
  enumeration, metadata queries, seek, env vars, clock, spawn) is F1 surface
  and is **absent**, not stubbed (§8).
- BIO-P2 One spelling per operation, free-function form. F0 has no
  traits/impls (BOOTSTRAP §3.3), so builtin *methods* (`file.read(..)`) are
  not Source-F0-expressible; the frozen forms are free functions over opaque
  builtin types, matching the stdlib skeleton convention (`from_utf8(b)`,
  `len(v)`). Method aliases are not frozen and MUST NOT be accepted as
  synonyms in F0.
- BIO-P3 Errors are values; traps are not. Every fallible builtin returns
  `Result<T,E>` (must-use, `?`/`fail` per GRAMMAR §8.3). Operating-system
  failures map to the frozen `FsError` classes (§3.4) — never to host
  `strerror` text, errno numbers, or locale strings, which would leak host
  variance into stderr goldens. Traps (checked arithmetic, bounds, arena
  contract) are never `Result`s (§6).
- BIO-P4 Determinism is observable here. Argv order is preserved verbatim
  by the builtin layer; sorting, dedup, and pipeline order are frozen driver
  rules (§7). Arena offsets are a pure function of the call sequence (§5).
  Diagnostics are sorted before any byte is written (§4).
- BIO-P5 No hidden syscall authority. Each builtin maps to BOOT-tier
  syscalls only (BOOTSTRAP §8.1); internal syscalls of a composite builtin
  (e.g. the `fstat` dir-check inside `fs_open_read`) are charged as that
  builtin's declared set, with no extra atom. No `execve`, no `chmod`
  (creation mode comes from `openat`, §3.2), no `clone`/`futex`, no sockets,
  no threads — matching BS-S for compiler processes.

## 1. Types (`BIO-T*`)

```nova
pub struct File {
    // opaque: one open descriptor; move-non-Copy; owns the descriptor
    // until fs_close consumes it or drop closes it (§3.5)
}

pub enum FsError {
    .NotFound,            // ENOENT class
    .PermissionDenied,    // EACCES / EPERM class
    .AlreadyExists,       // EEXIST class
    .IsDirectory,         // EISDIR class (open/read of a directory)
    .NotDirectory,        // ENOTDIR class (path component not a directory)
    .InvalidPath,         // empty path or embedded NUL; rejected pre-syscall
    .InvalidArgument,     // OS EINVAL class; also read/write mode mismatch (§3.3)
    .Closed,              // operation on a drop-closed handle (forged handles only)
    .IoError,             // any other OS failure in the class (incl. EXDEV on rename)
    .OutOfMemory,         // ENOMEM class; allocation failure inside the builtin
}

pub enum ArgvError {
    .OutOfBounds(i64, i64),   // (index attempted, argv_len)
    .InvalidUtf8(i64),        // index whose OS bytes are not valid UTF-8
}
```

- BIO-T1 `File` mode is runtime state, not type state (F0 has no indexed
  mode parameter). A read-opened file rejects `fs_write*` with
  `Err(.InvalidArgument)` and vice versa — deterministically, before any
  syscall transfer.
- BIO-T2 `FsError` class mapping is by failure *class* (above), evaluated
  in the order listed is NOT required; the class is a function of the OS
  error only. `.InvalidPath` is decided pre-syscall (empty `Str`, or a `Str`
  containing U+0000) and takes precedence over any OS class. `.OutOfMemory`
  here is the `FsError` projection of `AllocError.OutOfMemory`
  (`stdlib/error.md`): a direct `From<AllocError> for FsError` exists, so
  `?` composes; no transitive conversion is added.
- BIO-T3 `Str` vs `str`: canonical spelling is `Str` (text.md TX-OWN;
  GRAMMAR §2.3's lowercase `str` is the standing spelling DLOG). These
  signatures use `Str`; if that DLOG flips the spelling, it flips
  mechanically everywhere and changes no verdict (SPEC-ALLOCATORS header
  precedent).

## 2. Effect charging (`BIO-E*`)

Charging follows GRAMMAR §3.2 (closed atoms; inferred ⊆ declared). Two
freezes need explicit justification against BOOTSTRAP §3.1, whose F0
whitelist is exactly `{alloc, panic, sync, log, Suspend, IoRead, IoWrite,
FsRead, FsWrite, FsMetadata}`:

- BIO-E1 **Create/rename/unlink charge `FsWrite`, not `FsCreate`/`FsDelete`.**
  Those atoms exist in GRAMMAR §3.2 but are outside the F0 whitelist, so
  Source-F0 (S1's own source, compiled by S0) cannot declare them. The
  frozen signatures below therefore charge `FsWrite` for
  `fs_open_write`/`fs_rename`/`fs_unlink`/`fs_write_file`. When the F1
  `fs` spec splits atoms, it MUST record this as a stage divergence on
  identical signatures (§0 alignment), or amend BOOTSTRAP §3.1 by DLOG —
  it MUST NOT rename the functions.
- BIO-E2 **Argv access is `!{}` (pure).** Arguments are fixed at process
  entry, immutable for the run, and background data like literals; `EnvRead`
  is reserved for the F1 `std.env` mutable-environment surface (getenv).
  Charging `EnvRead` would also break the F0 whitelist. (Alternative —
  charge `EnvRead` and amend BOOTSTRAP §3.1 — rejected for both reasons;
  recorded here so the DLOG that ratifies F0 sees the choice.)
- BIO-E3 `fs_close` is `!{}`. Descriptor release transfers no bytes; BOOT
  tier `close` is ungated; drop-close (§3.5) is the same release. Writeback
  failure on close surfaces as `Err(.IoError)` from the explicit call only.
- BIO-E4 No frozen builtin charges `sync`, `log`, `Suspend`, `ClockRead`,
  `RandomRead`, `ThreadSpawn`, any `Net*`, or `Process*`. The S1 driver
  declares exactly the union it uses (expected:
  `!{alloc, panic, IoRead, IoWrite, FsRead, FsWrite}` plus `FsMetadata`
  never — no frozen builtin charges it; it stays F1).

## 3. Argument and file surface (`BIO-ARGV*`, `BIO-FS*`)

### 3.0 Arguments

```nova
pub fn argv_len() -> i64 !{};
pub fn argv_get(i: i64) -> Result<Str, ArgvError> !{};
```

- BIO-ARGV1 `argv_len()` is the OS argument count, `>= 0` (an `execve`
  with an empty argv list yields 0 — legal at this layer; the driver
  treats it as usage, §7.3). Index 0 is the program name as invoked.
  Order is the OS order, preserved verbatim; this layer sorts nothing
  (driver rules, §7.3).
- BIO-ARGV2 `argv_get(i)` is a checked accessor in the `Vec::get`
  precedent (`stdlib/collections.md`): out-of-range is
  `Err(.OutOfBounds(i, argv_len()))`, never a trap and never a sentinel
  string. OS bytes that are not valid UTF-8 yield
  `Err(.InvalidUtf8(i))` (TX-CONV: `Str` constructors validate; there is
  no lossy path) — deterministic, host-independent, first-accessed
  index only (access is lazy per index; untouched invalid arguments
  never error).
- BIO-ARGV3 Both are `!{}` views over immutable entry data (BIO-E2):
  no copy, no allocation, no failure channel beyond BIO-ARGV2, stable
  across repeated calls. There is no argv mutation surface.

### 3.1 Files — the frozen `std.fs` subset

Signatures (home module when `stdlib/fs.md` lands: `fs`):

```nova
pub fn fs_open_read(path: Str) -> Result<File, FsError> !{FsRead};
pub fn fs_open_write(path: Str, executable: Bool) -> Result<File, FsError> !{FsWrite};
pub fn fs_read(file: &File, buf: &mut [u8]) -> Result<i64, FsError> !{FsRead};
pub fn fs_write(file: &File, buf: &[u8]) -> Result<i64, FsError> !{FsWrite};
pub fn fs_write_all(file: &File, buf: &[u8]) -> Result<Unit, FsError> !{FsWrite};
pub fn fs_close(file: File) -> Result<Unit, FsError> !{};
pub fn fs_read_all(path: Str) -> Result<Bytes, FsError> !{FsRead, alloc};
pub fn fs_read_stdin_all() -> Result<Bytes, FsError> !{IoRead, alloc};
pub fn fs_write_file(path: Str, data: &[u8], executable: Bool) -> Result<Unit, FsError> !{FsWrite};
pub fn fs_rename(tmp: Str, dst: Str) -> Result<Unit, FsError> !{FsWrite};
pub fn fs_unlink(path: Str) -> Result<Unit, FsError> !{FsWrite};
```

(`&mut [u8]` / `&[u8]` slice-view spellings follow indexed.md/text.md
slice-view types; their exact surface spelling is provisional pending the
GRAMMAR slice-type reconciliation — semantics here are frozen regardless:
buffers are filled/ read in place from index 0, no copy, no bounds trap
beyond the caller's own slicing rules, TX-SLICE.)

### 3.2 Open

- BIO-FS1 `fs_open_read` opens an existing regular file read-only, offset 0
  (`openat` BOOT tier). Missing → `.NotFound`; directory →
  `Err(.IsDirectory)` (internal `fstat` check, fd closed before return);
  non-regular files (fifo/device/socket) → `.InvalidArgument` (frozen:
  the compiler only ever reads regular files; a fifo would make read order
  host-timing-dependent).
- BIO-FS2 `fs_open_write` creates-or-truncates, writable, offset 0.
  Creation mode is `0o777 & ~umask` if `executable` else `0o666 & ~umask`
  (BOOT tier has no `chmod`; mode comes from `openat`). Existing file:
  truncated, mode unchanged. The `executable` bit is how the driver
  publishes runnable ELF artifacts; mode bits never enter artifact bytes.

### 3.3 Read / write primitives

- BIO-FS3 `fs_read` transfers at most `len(buf)` bytes into `buf[0..n]`,
  returns `n` (`0` = EOF). Short reads are legal and MUST be looped over by
  the caller. `len(buf) == 0` returns `Ok(0)` without a syscall.
- BIO-FS4 `fs_write` transfers a prefix of `buf`, returns the count
  accepted (may be short). `fs_write_all` loops `fs_write` (retrying
  interruption internally — EINTR never surfaces) until all bytes are
  accepted or an OS error occurs; on `Err`, the file holds a prefix of
  `buf` whose length is unspecified (observable only on direct
  non-temp writes; the publish protocol in §3.6 makes this unobservable
  in artifacts).
- BIO-FS5 No buffering anywhere in the frozen surface: every successful
  write/fill is syscall-complete before the call returns. Bytes emitted
  before a trap are therefore preserved verbatim (§6).
- BIO-FS6 `fs_read_all` = open + loop-read to EOF + close, returning owned
  `Bytes` in file order. Growth failure → `Err(.OutOfMemory)`, file closed,
  partial buffer discarded. `fs_read_stdin_all` is the same loop over
  stdin (`IoRead`); the *driver* maps the path `"-"` to stdin (§7.3) — the
  fs layer never special-cases `"-"`. UTF-8 validation is the caller's
  next step (`from_utf8`, TX-CONV); the fs layer returns bytes only, and
  BOM stripping is the lexer's (BOOTSTRAP §3.1), not this layer's.
- BIO-FS7 `fs_write_file` = `fs_open_write` + `fs_write_all` + `fs_close`,
  non-atomic convenience for scratch/temp outputs. On any `Err` the file
  is closed and left as-is (prefix rule BIO-FS4); callers needing atomicity
  use §3.6.

### 3.4 Errors

All `Err` values are `FsError` classes (BIO-T2). No builtin traps on OS
failure; no OS failure is silently swallowed except drop-close (§3.5) and
the driver's best-effort temp cleanup (§3.6), both stated there.

### 3.5 Ownership

- BIO-FS8 `File` is move-non-Copy. `fs_read`/`fs_write*` borrow `&File`
  (repeated use legal, sequential only — F0 is single-threaded,
  BOOTSTRAP §3.1). `fs_close` consumes by move; use after `fs_close` is a
  checker move error, unreachable at runtime. A forged/closed handle
  (only reachable by contract violation invisible to the checker) yields
  `Err(.Closed)`.
- BIO-FS9 Dropping an unclosed `File` closes the descriptor at scope exit
  in LIFO drop order (scope-cleanup unified stack). Drop-close failure is
  swallowed (no `Err` channel exists at drop, and trapping in cleanup is
  the double-trap path, §6) and recorded only in audit metadata. Explicit
  `fs_close` is still the required path on every success/error path the
  driver controls — drop-close is the safety net, not the protocol.

### 3.6 Atomic publish protocol (driver rule over frozen primitives)

The compiler never writes an artifact in place. Frozen sequence, using
only §3 signatures: `fs_write_file(dst ++ ".tmp", bytes, executable)` →
`fs_rename(dst ++ ".tmp", dst)` (renameat is the commit point,
BOOTSTRAP §8.1). On any `Err` before commit: close best-effort, then
`fs_unlink(dst ++ ".tmp")` best-effort, destination untouched (absent or
previous bytes verbatim — absence/unchanged output on rejection is the
observable S1 test, `src/s1/README.md` §7). Temp name is the literal
fixed suffix `".tmp"` in the destination directory: deterministic, and
the single-writer assumption is stated (bootstrap builds are sequential;
two compilers publishing to one `dst` concurrently is outside the model).
Rename across filesystems → `Err(.IoError)` (EXDEV class); temp cleanup
then applies as above.

## 4. Console output and diagnostics (`BIO-OUT*`)

```nova
pub enum IoError {
    .WriteFailed,
}

pub fn print_str(s: Str) -> Result<Unit, IoError> !{IoWrite};
pub fn eprint_str(s: Str) -> Result<Unit, IoError> !{IoWrite};
```

- BIO-OUT1 `print_str` writes to stdout, `eprint_str` to stderr. Neither
  adds a newline or any framing; the caller owns every byte including
  line terminators (`\n`). Both are write-loop complete (BIO-FS5) and
  retry interruption internally. `IoError` is a singleton class: the OS
  error detail is deliberately unobservable (host variance; the driver
  cannot act on it differently — §7.2).
- BIO-OUT2 The existing target-program `print(x)` (Display argument,
  `IoWrite`, `stdlib/core.md`) is **not** this surface: it is the frozen
  emitted-program runtime spelling and stays as-is for target
  compatibility. The frozen defect it carries today — single unchecked
  `write` (`src/s1/README.md` B3) — is recorded as a target-runtime
  alignment item (MUST become write-loop; failure there is a trap-path
  question owned by the codegen spec, not by this file). S1's own source
  uses `print_str`/`eprint_str` only.
- BIO-OUT3 **Channel discipline (compiler process):** stdout is never
  written by the compiler binary (always empty); artifacts are files,
  reports are stderr. All diagnostics, usage text, and IO-failure lines
  (§7) go to stderr only. (Host wrappers that emit candidate JSON for the
  conformance protocol are runner-side, not the S1 binary — CONFORMANCE
  CR-CAND.)
- BIO-OUT4 **Diagnostic ordering:** the driver collects diagnostics and
  writes them sorted by DIAGNOSTICS §3.1 (`stage_rank, path, start_line,
  start_col, code`), one rendered diagnostic per `eprint_str` call, in
  that order, after checking completes for the batch — never in
  discovery order, never interleaved with stdout (there is none).
  Rendering format itself is owned by DIAGNOSTICS; this spec freezes
  channel, sort-before-write, and per-call atomicity (single-threaded
  F0: no interleaving is possible).
- BIO-OUT5 `Bytes`/`[u8]` do not implement `Display` (TX-DISP) and have no
  frozen console builtin: diagnostic text is built as `String`/`Str`
  first. Binary dumps are not diagnostic output.

## 5. Bump arena (`BIO-ALLOC*`)

The F0-expressible concrete form of AL-D1 `ScopeArena` (SPEC-ALLOCATORS
spellings `alloc[Domain]` are provisional grammar there; semantics —
bump, wholesale reset, no individual free — are normative and frozen
here as free functions, BIO-P2):

```nova
pub struct Arena {
    // opaque: chunk-chain bump storage; domain per AL-D6 inference
    // at the arena_new site (ScopeArena in fn activation / scope{})
}

pub fn arena_new() -> Result<Arena, AllocError> !{alloc};
pub fn arena_alloc(arena: &mut Arena, bytes: i64) -> Result<i64, AllocError> !{alloc, panic};
pub fn arena_reset(arena: &mut Arena) -> Unit !{};
```

- BIO-ALLOC1 `arena_alloc` returns the byte **offset** of a fresh range
  (records-by-offset is the S1 arena design, `src/s1/README.md` §3).
  Offsets start at 0, increase monotonically within a reset epoch, never
  overlap a live range of the same epoch, and each allocation is aligned
  up to 8 bytes (returned offset ≡ 0 mod 8; the *consumed* span includes
  padding — callers serialise their own record layouts inside ranges).
  `bytes == 0` returns the current offset without advancing.
  `bytes < 0` is a contract violation → **trap** (§6; hence `panic` in
  the effect set, `unwrap`-precedent `stdlib/flow.md`). Checked
  offset+size overflow likewise traps (never wraps — SPEC-0001 Numerics).
- BIO-ALLOC2 Exhaustion (chunk growth would exceed the runtime cap) →
  `Err(.OutOfMemory)` with the arena **unchanged**: offset, contents, and
  capacity identical to before the call (strong guarantee; a retry after
  `arena_reset` is well-defined). Chunk sizes/growth policy are runtime
  internals (BOOT tier `brk`/`mmap`, AL-Q2 append-only chain) and are
  unobservable except through this guarantee.
- BIO-ALLOC3 The offset sequence is a pure function of the call sequence
  (sizes + resets) — no addresses, ASLR, or host sizes leak. This is what
  makes S1/S2/S3 byte equality (BS-P4) provable over arena-backed state.
- BIO-ALLOC4 `arena_reset` sets the next offset to 0 and invalidates all
  ranges of the finished epoch (capacity is retained; no shrink — AL-Q6).
  It cannot fail and charges `!{}`. It does not change the arena's domain.
  Dropping an `Arena` at scope exit releases the chunk chain wholesale
  (AL-D1); there is no per-range free (NOVA-A006 governs attempts).
- BIO-ALLOC5 Region inference cannot track raw `i64` offsets: keeping an
  offset across `arena_reset`, or across the arena's scope exit, is a
  caller contract violation, checker-invisible (SEMANTICS §10 UNSPEC
  zone — memory safety still holds; record contents are unspecified).
  S1 source discipline (offsets never outlive their epoch/scope) is a
  driver-internal rule, stated here so the checker is never blamed for
  not catching it.
- BIO-ALLOC6 Ordinary allocation outside the arena (e.g. `Bytes`/`String`
  growth inside `fs_read_all`, `from_utf8`) keeps the stdlib convention:
  `!{alloc}`, failure `Err(AllocError)` (AL-P3), domain by AL-D6
  inference. `UnknownHeap=0` audit obligation is unchanged (AL-A;
  BS-G3) — arena sites are `ScopeArena`-classified, never exempt.

## 6. Trap 101 (`BIO-TRAP*`)

There is no callable trap builtin and no `panic(...)` expression
(GRAMMAR §9; `panic` exists only as an effect atom). Trap 101 is frozen
as a mechanism:

- BIO-TRAP1 **Trigger set** (compiler process and compiled programs
  alike): checked-arithmetic overflow, division/remainder by zero, bad
  shift, runtime OOB index, OOB or mid-scalar slice (SEMANTICS §10 table
  governs exhaustively — this file adds no triggers and removes none),
  plus the BIO-ALLOC1 contract violations. Constant instances are
  compile errors (`NOVA-NUM007` etc.), never runtime traps.
- BIO-TRAP2 **Charging:** any fn whose body may trap infers the `panic`
  atom and MUST declare it (inferred ⊆ declared). Frozen builtins that
  can trap declare it explicitly (`arena_alloc`); all other §3–§4
  builtins are trap-free by construction (OS failure → `Err`), and a
  caller-visible trap inside them is an implementation defect, not a
  spec outcome. The `unwrap`-family precedent (`!{panic}`,
  `stdlib/flow.md`) is the same rule.
- BIO-TRAP3 **Semantics:** a trap unwinds activation `defer`/drop stacks
  LIFO to the process root (scope-cleanup SC-U; the trap reason becomes
  primary; a trap inside cleanup during trap-unwind aborts immediately —
  double-panic, still exit exactly 101, SM-U2), then the process exits
  **101**. It is never converted to `Err`, never caught, never seen by
  `?`. A trap at comptime is a compile error, never runtime 101 (SC-CT4).
- BIO-TRAP4 **Observability:** exit status exactly 101; stdout/stderr
  bytes already written survive verbatim (BIO-FS5 unbuffered rule); the
  trap path itself writes nothing (no frozen trap message — any runtime
  banner would be host-shaped, so goldens pin *absence* of trap output);
  in the compiler process, no artifact commit has happened (publish is
  rename-last, §3.6; a temp orphaned by double-trap abort is the single
  stated exception and is audit-visible). Internal emitted trap stubs
  live under the reserved `__nova_` name prefix (codegen precedent).
- BIO-TRAP5 A trap in the *compiler itself* (S1 binary) is a compiler
  bug verdict: exit 101 under §7's map, distinct from user-program
  rejection (1) and from the compiled program's own trap 101 at its run
  stage. Corpus comparison must never conflate compiler-101 with
  candidate-101.

## 7. Exit codes and driver ordering (`BIO-EXIT*`, `BIO-ORD*`)

§7.1 is the Q3 reconciliation, frozen here. Three pre-existing maps meet
in the S1 binary: BOOTSTRAP §3.2 (`0` success / `101` trap / `1`
compiler-rejection with `BS-*` on stderr), CONFORMANCE CR-9 (`0/1/2/3/4`
for gate drivers), DIAGNOSTICS §4 (`explain`: usage → 2, unknown code →
1). Frozen ruling: **CR-9 governs gate/conformance drivers (host tools);
the table below governs the compiler process (S1 binary and every
program it compiles, with trap 101 shared).** BOOTSTRAP §3.2's `BS-*`
reasoning line is subsumed: exit 1 carries `NOVA-*` diagnostics (§4);
`BS-*` lines remain build-driver output outside the compiler process.

### 7.1 Compiler-process exit map

| Code | Meaning | Observable contract |
|---|---|---|
| 0 | Success | Artifact published atomically (§3.6) or clean check; no artifact when not requested. Warnings may appear on stderr (DIAGNOSTICS §2) without changing the code. |
| 1 | Rejection | Input illegal: sorted diagnostics on stderr (BIO-OUT4), **no artifact published** (destination absent or byte-unchanged), no usage line. |
| 2 | Usage | Argv malformed (unknown flag, missing flag value, zero inputs, `argv_len() == 0`): exactly one usage line on stderr, no files read or written. |
| 4 | IO failure | First input read failure (sorted order) or publish failure: exactly one stderr line `error: cannot read <path>: <FsError-variant>` resp. `error: cannot publish <path>: <FsError-variant>` (path verbatim from argv; variant spelled as in §1); destination untouched / temp removed (§3.6). |
| 101 | Trap | Compiler bug / arena contract (BIO-TRAP5). Defers run; no commit. Overrides any in-flight phase outcome. |

Never emitted by the compiler process: 3 (reserved — signing failure,
CR-9 conformance driver only), and any other code. `fn main() -> i64`
return values outside this table are a driver defect (corpus-auditable).
Mixed-failure precedence is by phase order (§7.3), with trap 101
overriding at any point: `101 > 2 > 4 > 1 > 0` as events occur in
pipeline order (2 precludes 4/1 by construction; 4 precludes 1 because
reads complete before checking starts).

### 7.2 Reporting failures never change the code

If `eprint_str` itself fails (`Err(.WriteFailed)`) while emitting
diagnostics, usage, or the IO line, the exit code is unchanged — the
verdict is already fixed by the phase that produced it. There is no
fallback channel and no escalation to 101 for output failure.

### 7.3 Deterministic driver ordering (builtin-adjacent rules)

Argv and file builtins preserve input order; the *driver* freezes:

1. **Parse argv** left-to-right over `argv_get(1..)` (index 0 is the
   program name as invoked; it is skipped, and never interpolated into
   any output line — host-path variance). First malformed element →
   exit 2 before any file access. `argv_get` errors (`.OutOfBounds` /
   `.InvalidUtf8`) are driver usage failures (exit 2), checked in index
   order.
2. **Sort input paths** bytewise (`Str` byte order = TX-CONV ordering)
   into a copy; duplicates collapse to their first occurrence. Argv
   order otherwise has no effect on module order, diagnostics order, or
   artifact bytes (BS §4.3: shuffled file list ⇒ identical artifact).
3. **Read all inputs in sorted order** (`fs_read_all`; `"-"` → stdin via
   `fs_read_stdin_all`, read exactly once — a second `"-"` is a duplicate
   and collapses). First failure in sorted order → exit 4, nothing
   compiled. Reads complete before checking begins (hence `4 > 1`).
4. **Compile** (lex/parse/check/emit/self-check). First diagnostic
   batch, sorted per BIO-OUT4 → exit 1. Emit-self-check failure
   (BS-E10) is a compiler-integrity trap → 101, never 1.
5. **Publish** per §3.6 in sorted destination order (single output in
   S1 v1). Failure → exit 4 after temp cleanup; destination untouched.

### 7.4 Compiled-program exits (for contrast; owned by GRAMMAR/SEMANTICS)

A compiled program's `main` returning `i64` `n` exits with status
`n mod 256` (kernel low-byte rule, stated so goldens are portable);
a trap exits exactly 101 (BIO-TRAP3). The compiler-process map above
never leaks into target programs, and target codes never feed back
into compiler verdicts except as corpus goldens.

### 7.5 No `exit()` builtin

Process termination is `main`'s `i64` return under §7.1/§7.4 — there is
no frozen `exit(code)` call (it would bypass defer discipline and
duplicate the return channel with a second, divergent semantics).
Mid-pipeline abort is `return`/`fail` propagation; the only non-local
exit is trap 101. (Deliberate non-goal, recorded: an `exit_process`
builtin is F1 stdlib surface if a DLOG ever wants it.)

## 8. Exclusions (absent from F0 by freeze, not by omission)

Directory enumeration (`getdents64` stays BOOT-tier-internal; no Nova
surface — the file list is explicit, BS §4.3); public metadata
(`fs_metadata` — internal `fstat` inside builtins only); seek/tell;
append mode; buffered reader/writer types; a stdout/stderr `File` handle;
stdin writing; symlink-resolution policy (kernel follows links; results
classify through §1 classes); env-var access (`std.env`, F1, `EnvRead`);
clock/random; process spawn/control; chmod/umask control; delete/rename
of directories; multi-writer publish. Each is F1 `std.fs`/`std.env`/
`std.process` surface requiring its own DLOG increment (BOOTSTRAP §5.2
discipline), and under this freeze S0/S1 MUST reject uses of these names
in F0 mode with a bootstrap rejection (BOOTSTRAP §3 preamble), never
miscompile them.

## 9. Conformance (fixtures to pin, per owning-slice discipline)

Proposed fixtures (harness/corpus land with Stage 2, `src/s1/README.md`
§6; levels per CONFORMANCE): CL-2 round-trip `fs_write_file`→
`fs_read_all` byte equality incl. empty file and exact-chunk-boundary
sizes; mode-mismatch read/write → `.InvalidArgument`; directory open →
`.IsDirectory`; missing path → `.NotFound`; embedded-NUL/empty path →
`.InvalidPath`; short-write loop (`fs_write` partial counts sum via
`fs_write_all`); arena offset sequence + reset epochs + exhaustion
strong-guarantee (offset unchanged after `Err`); negative arena size →
trap 101; trap after stdout write preserves prefix bytes, exit 101, no
artifact; compiler exits: illegal input → 1 + sorted stderr + destination
absent; bad argv → 2 + single usage line; unreadable sorted-first input →
4 + frozen line shape; shuffled argv file list ⇒ identical artifact sha;
publish failure ⇒ destination byte-unchanged and `.tmp` absent.
Verdicts name exactly one primary code where DIAGNOSTICS applies
(Gate0 rule); exit/stdout/stderr expectations pin this file's BIO IDs.

## 10. DLOG proposals raised (not edited here)

1. Ratify BIO-E2 (argv pure) vs charging `EnvRead` + BOOTSTRAP §3.1
   amendment; ratify BIO-E1 charging or amend §3.1 to admit
   `FsCreate`/`FsDelete` in F0 (either ruling keeps §3 signatures).
2. Adopt this file's §3 signatures verbatim into the future
   `stdlib/fs.md` (alignment clause, §0), including the
   `FsCreate`/`FsDelete` stage-divergence note.
3. Confirm the Q3 exit reconciliation (§7.1) against CR-9 and correct
   the DIAGNOSTICS §2 illustrative `exit_code: 2` for illegal candidates
   (compiler candidates mirror §7.1: rejection = 1).
4. Confirm syscall-tier-internal `fstat` charging (BIO-P5) and the
   non-regular-file rejection (BIO-FS1) with REF-1 hosts.
5. Decide whether `Arena` graduates to an F1 stdlib home (`alloc`) or
   stays compiler-builtin; spelling/semantics frozen either way.
6. Register `BIO-*` IDs in the diagnostics/CLI registry index
   (DIAGNOSTICS §9 script discipline) without minting `NOVA-*` codes.

## 11. References

GRAMMAR §3.1–§3.3, §8.3, §9; BOOTSTRAP §3.1–§3.4, §4.3, §6, §8.1–§8.3,
§11; SPEC-0001 Errors/Effects/Numerics/Stdlib rows; text.md TX-OWN/LEN/
SLICE/CONV/DISP; SPEC-ALLOCATORS AL-D1/D5/D6/D8, AL-P3, AL-Q2/Q6, AL-A;
SEMANTICS §4, §10 (SM-K), §1 (SM-0.3); scope-cleanup SC-U/SC-G3;
DIAGNOSTICS §2–§4; CONFORMANCE CR-9; stdlib README/error/text/flow/core
skeletons; `src/s1/README.md` §§1–3, 5 (B3/B17/B20), 6 Stage 2, 7–9
(Q1/Q3/Q8).

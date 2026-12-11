# DLOG-FREEZE — Proposed freeze resolutions for Q1–Q10 / B1–B24 (Stage 0)

**Status: Proposed — NOT Accepted.** This file is a proposal package for a
future append-only DLOG entry. It is not canonical, MUST NOT be cited as a
decision, and authorises no code change, no gate PASS claim, and no
"frozen" label for any artifact. Acceptance requires a DLOG entry in
`spec/SPEC-0001.md` (append-only, with test deltas — `spec/SPEC-0001.md:39-40`)
plus, where stated, amendments to `spec/DIAGNOSTICS.md`, the F0 lists in
`spec/BOOTSTRAP.md`, and the conformance manifest. Until then every
Stage 1+ result produced against the widened seed is a labelled rehearsal
(`src/s1/README.md:31-60,265-278`).

Sources read for this proposal (normative order per `src/s1/README.md:24-29`
and `spec/SPEC-0001.md:3` — GRAMMAR §9 / DIAGNOSTICS govern conflicts until
SPEC-0001 is reconciled):

- `src/s1/README.md` — blockers B1–B24 (§5, lines 231–256), staged plan
  (§6), differential methodology (§7), open questions Q1–Q10 (§8–§9).
- `spec/BOOTSTRAP.md` — F0 (§3), S0 (§4), S1 (§5), gates BS-G0..G6 (§6),
  ELF BS-E (§7), syscall tiers BS-S (§8), budgets BS-B (§9), Thompson
  mitigations BS-M (§10), standing DLOG proposals 1–8 (§11).
- `spec/SPEC-0001.md` — DLOG-0001 accepted rows only (:5-27); the
  DLOG-0002 appendix (:31-37) is provisional input, not authority.
- Consulted for mappings only: `spec/DIAGNOSTICS.md` (registry),
  `spec/scope-cleanup.md` (SC-* semantics, E-SCOPE-* aliases),
  `spec/text.md` (TX-* semantics). Where a proposal below touches those
  files it says so; this file edits none of them.

## Global rules assumed by every proposal below

1. **Freeze = lists + source + pin + corpus head, together** (BOOTSTRAP
   §3.4). No partial freeze: accepting Q1 without B1's signing/pin, or a
   layout table without its layout goldens, is not acceptance.
2. **Fail closed** (BS-P5): absent signature/audit/hash is FAIL, never a
   default PASS. BS-G5 budgets report UNVERIFIED while ceilings are
   unpublished (BOOT §9), never PASS.
3. **One primary code per illegal fixture** (SPEC-0001 Gate0;
   DIAGNOSTICS §3.2 specificity order). Every "diagnosed" below names
   the proposed primary or the allocation that would create it.
4. **Unlisted delta = FAIL** (BS-G1, BOOT §6). Pre-freeze rehearsals may
   carry a known-delta allowlist only if each entry names a removing
   stage (`src/s1/README.md:420-426`); an entry without a removing
   stage is a spec bug, not a waiver.
5. **Surface spellings here are provisional; the semantics are the
   proposal** (BOOTSTRAP preamble, lines 23-26). Renaming a builtin at
   acceptance does not re-open its charges/exits/layout, but *is* a
   test-delta-bearing amendment.

## Index: Q/B → stage → gate

| Item | Stage that lands it | Primary gate(s) |
|---|---|---|
| Q1 builtin I/O, B3, B4 (ops) | 0 freeze, 2 driver, 5c runtime | BS-G0/G1/G3 |
| Q2 modules/files, B2 | 0 freeze, 3 parser, 4 checker | BS-G1 (CL-0/CL-1 slice) |
| Q3 exit map, B1 (driver codes) | 0 freeze, 2 driver | BS-G1/G3; gate driver CR-9 |
| Q4 layout/ABI, B5, B16 | 0 freeze, 4 checker, 5a/5b codegen | BS-G1/G2/G3/G4 |
| Q5 `for` set, B10 | 0 freeze, 5a | BS-G1 (CL-2 slice) |
| Q6 scope codes, B9 (codes) | 0 freeze, 4 checker, 5e | BS-G1 (CL-1/CL-2) |
| Q7 Unicode/caps, B18, B1 (caps) | 0 freeze, 2 lexer | BS-G1/G5 |
| Q8 effect charges, B20 | 0 freeze, 4 checker | BS-G1 (CL-1) |
| Q9 MIR, B23 | 0 freeze (defer), 7 only | BS-G4 (when levels exist) |
| Q10 signed-record home, B1 | 0 freeze, 8 promotion | BS-G0/G6 |
| B6 `match`, B7 `Result` | 4 checker, 5b codegen | BS-G1 |
| B8 refs/places | 4 checker, 5d codegen | BS-G1 |
| B11 widths, B12 bitwise/shift | 4b checker, 5d codegen | BS-G1 |
| B13 literals, B14 interpolation | 2 lexer, 7 execution (B14) | BS-G1 |
| B15 comptime/const | 4 checker const-eval | BS-G1/G5 |
| B17 ELF/memory | 1b emitter, 5c heap | BS-E10, BS-G2/G3 |
| B19 diagnostic mapping | 0 table, 2–4 landing | BS-G1 primary equality |
| B21 containers | 1 buffer, 3–5 use | determinism (BS-P7), BS-G4 |
| B22 Model B, B24 F1 surface | 4 charges, 7 execution | BS-G4 (CL-3, Stage 7 only) |

---

## Part I — Q1–Q10

### Q1 — Builtin I/O surface (names, signatures, effects, failure modes)

**Decision (proposed).** Freeze exactly this minimal, compiler-known
builtin surface for F0 (BOOT §3.2 tier; no stdlib fs/process/env modules
in F0). Type spelled `str`/`Str` per GRAMMAR at acceptance; semantics
below are spelling-independent. All fallible operations return
`Result<_, IoError>` except `print` (see below); `IoError` is a builtin
enum with variants `.OpenFailed .ReadFailed .WriteFailed .CloseFailed
.RenameFailed .InvalidArg`, and argv lookup adds `.OutOfRange`.

| Builtin | Signature (proposed) | Effects | Failure mode |
|---|---|---|---|
| `args_len` | `fn args_len() -> i64` | `IoRead` | none (infallible) |
| `arg_at` | `fn arg_at(i: i64) -> Result<Bytes, IoError> !{IoRead, alloc}` | as shown | `i` out of range → `Err(.OutOfRange)`; result is a *copy* (no view into argv stack) |
| `read_stdin_all` | `fn read_stdin_all() -> Result<Bytes, IoError> !{IoRead, alloc}` | as shown | read error → `Err(.ReadFailed)`; EOF (`read`→0) ends loop; `-EINTR` retried |
| `read_file_all` | `fn read_file_all(path: &[u8]) -> Result<Bytes, IoError> !{FsRead, alloc}` | as shown | `openat` fail → `Err(.OpenFailed)`; path is bytes (non-UTF-8 argv paths stay legal); always `close` after successful open |
| `write_all_stdout` | `fn write_all_stdout(data: &[u8]) -> Result<Unit, IoError> !{IoWrite}` | as shown | loops over partial writes; `-EINTR` retried; 0-progress or other negative → `Err(.WriteFailed)` |
| `write_all_stderr` | same, fd 2 | `IoWrite` | same — the driver-diagnostics channel |
| `publish_file` | `fn publish_file(path: &[u8], data: &[u8], executable: Bool) -> Result<Unit, IoError> !{FsWrite, FsCreate, FsDelete}` | as shown (**proposed F0-list amendment**, see Rationale) | temp = `path ++ ".nova-tmp"` in same directory; stale temp `unlinkat`-ed first; `openat(O_CREAT\|O_EXCL\|O_WRONLY, mode)` with mode `0o755` if `executable` else `0o644` (no `chmod` — BOOT tier has none); write-loop; `close` fail → error; `renameat` is the commit point; any pre-rename error unlinks temp and leaves destination untouched |
| `print` | existing builtin, kept for target compatibility | `IoWrite` only (Q8) | renders `Display` args (`i64`/`Bool`/`str` in F0) via the write loop; write failure traps 101 after any partial stdout (preserves trap-fixture stdout) |

Allocation failure inside any runtime helper (checked size arithmetic,
`mmap`/`brk` failure) traps 101 and publishes nothing; it is never an
`Err` variant. No `exit` builtin is Nova-visible in F0: process exit is
`main` return (Q3) or the trap path. No env/clock/random builtin exists
in F0, so none can leak into an artifact (BS-P7).

**Rationale.** Stage 2 cannot start without reading input (B3 is P0),
and the BOOT tier (§8.1) already fixes the syscall vocabulary
(`openat/read/write/close/unlinkat/renameat`, `mmap/brk`); Q1 only
names the Nova-visible layer over it. `Result` forms (not traps) for
driver IO because missing input files and publish failures are
expected driver outcomes with Q3 exits, not user-program traps.
Returning `Bytes` copies from `arg_at` avoids inventing a
process-lifetime view type in F0 (no lifetime syntax exists). The
FsCreate/FsDelete charges force one explicit amendment: BOOT §3.1
allows F0 only 10 atoms and omits both, yet atomic publish is
BOOT-mandated (§8.1 `renameat` "rename is the commit point"). Either
the F0 list grows by exactly these two atoms *for this builtin*, or
publish silently under-charges — the proposal chooses the visible
amendment. `argv` charges `IoRead` (process input, like stdin) rather
than `EnvRead` (host-configured environment state), keeping EnvRead
out of F0 entirely.

**Rejected alternative.** (a) Host-language CLIs / libc via FFI —
SPEC-0001 Stdlib row: no FFI v1; also unobservable to the syscall
audit. (b) Single-`write` `print` semantics generalised (unchecked
return, `src/s0seed/src/codegen.rs:715-723`) — partial writes to
pipes/files are the norm, not the exception. (c) Exposing raw partial
`read`/`write` counts as the primary API — every caller reimplementing
the loop is a divergence farm; the loop belongs in the emitted
runtime, once. (d) `chmod` after create for the executable bit — not
in the BOOT tier, and leaves a non-executable window. (e) PID-keyed
temp names — no `getpid` in the BOOT tier and nondeterministic names
for zero gain in a single-threaded compiler. (f) Buffering stdout —
interleaving/flush-order nondeterminism against trap fixtures.

**Test/gate.** Stage 2 exit fixtures: file input and `-`/stdin form;
missing input → Q3 exit 2, `BS-*` line on stderr, output path
absent/unchanged; compile error after a previous success → previous
artifact byte-identical (temp+rename observability); temp file absent
after success *and* after failure; executable bit set iff requested;
partial-write pump (restricted pipe) still completes via loop;
BOOT-tier-only syscall audit (`strace`-class, §8.3) on the driver;
BS-G3 `UnknownHeap=0` record. No Stage-2 code may be written before
this is Accepted — until frozen S0 emits this runtime, Stage-2 S1
code compiles under nothing (B3 sequencing).

### Q2 — Module/file mapping (`pub`/`use`, resolution order)

**Decision (proposed).** F0 keeps BOOT §3.1 literally: **one module
per compilation unit (CU)**. The CU is the explicit argv file list,
canonicalised by sorting the supplied path byte-strings bytewise
(duplicates after sorting = driver usage error, Q3); no directory
discovery, no `realpath` (not in the BOOT tier), no filesystem
enumeration reaching semantics (BS-P7/§4.3). All files' top-level
items merge into the single CU module namespace; processing order is
(sorted path, source offset), and codegen emission order is sorted
item name within the module (BOOT §4.3 sorted-IDs rule), so shuffled
argv yields byte-identical artifacts. Consequences:

- Duplicate item name anywhere in the CU → `NOVA-TYPE003`.
- `use <path>;` / `use <path> as <name>;` in F0 resolves only within
  the CU (including nested `mod name {}` submodules); unresolvable
  target → `NOVA-TYPE002`; a `use` cycle → proposed allocation
  `NOVA-TYPE015` (cyclic definition, Part IV).
- `mod name {}` creates a submodule *inside* the CU. `pub` at CU
  level exports from the CU module; `pub` inside a submodule exports
  to its containing module's reach; non-`pub` items are reachable
  only in their defining module subtree (SPEC-0001 Visibility row:
  module-boundary `pub` only, no tiers). Reach violation →
  `NOVA-TYPE006`.
- Name resolution is two-pass (all signatures declared before bodies
  checked): forward calls and cross-file mutual recursion are legal.
- Exactly one root `fn main` per CU (merged namespace enforces this
  via TYPE003); signature per Q3.

**Rationale.** The filesystem is the worst possible module namer:
same-stem files in different directories collide, path-derived names
need canonicalisation syscalls the BOOT tier does not offer, and
BOOT §4.3 already mandates "explicit list, sorted before use". The
merged-CU reading is also the only one consistent with S1's own
layout (`src/s1/README.md:144-157`: sibling `.nova` files calling
each other's free functions) and with hello's bare top-level `main`.
Per-file modules with cross-file `pub`-reach are real language
surface the F0 checker does not need to bootstrap itself; they can
arrive as an F1 increment (B24) without invalidating F0 CUs, because
a merged CU is a degenerate case of a multi-module CU.

**Rejected alternative.** (a) Module name = file stem — collisions,
silent merges. (b) Module name = path segments — needs
canonicalisation, breaks on `./`/symlinks/`..`, and leaks host layout
into semantics. (c) Argv order as semantics — violates §4.3 and
fails the shuffled-argv determinism check (`src/s1/README.md:432-434`).
(d) Recursive directory discovery via `getdents64` — BOOT permits the
syscall only "sorted immediately; enumeration order never reaches
artifacts"; discovery makes the input set itself host-dependent.
(e) Per-file modules in F0 — doubles checker surface before Stage 4
exists, for a consumer (S1 source) that does not need it.

**Test/gate.** Shuffled argv → identical SHA-256; duplicate item
across two files → TYPE003, no artifact; `use` cycle, unknown `use`
target, pub-reach violation fixtures → pinned primaries above;
cross-file mutual recursion compiles and runs; BS-G1 CL-0/CL-1 slice
at Stages 3–4 with zero false rejects on the legal corpus.

### Q3 — Exit-code map (S1 process vs compiled programs vs gate driver)

**Decision (proposed).** Three processes, three maps — stated once,
never conflated:

| Process | 0 | 1 | 2 | 3 | 101 |
|---|---|---|---|---|---|
| **Compiled program** (S0/S1 output) | success; `main -> i64` value mod 256, `main -> Unit` ⇒ 0 | — | — | — | trap/panic, after unwind (B9) |
| **S1 compiler process** | success, artifact published | source rejected (illegal verdict; `NOVA-*` primaries on stderr; nothing published) | driver usage/IO (bad flags, unreadable input, publish failure; `BS-*` line, no `NOVA-*` primary) | internal error / ELF self-check failure (BS-E10) | never a valid compiler verdict — a trap inside S1 is a defect; gate treats candidate exit 101 as FAIL, not as a verdict |
| **Bootstrap gate driver** (host tooling, not S1) | CR-9 unchanged: 0 pass, 1 gate failure, 2 corpus/manifest invalid, 3 signing, 4 usage/IO; precedence 2>3>1>0 (BOOT §6) | | | | |

Precedence inside the S1 process is phase order, deterministic:
argv parse (→2) before reading inputs (→2), reading before
lex/parse/check (→1), check before self-check (→3). Invalid UTF-8
*source bytes* are a source rejection (diagnosed `NOVA-LEX010`, exit 1),
not driver IO — the file was read fine; its contents are illegal.
The conformance candidate protocol (CR-4/CR-5) is driven through a
host adapter that maps (verdict, primary, exit) into candidate JSON;
the S1 binary's own exit code is not the verdict carrier.

**Rationale.** The three historical maps collide because they were
written for three different processes: BOOT §3.2's "rejection = 1"
describes the compiler process, the seed's exit 2 describes a Rust
host CLI with one undifferentiated error channel, and CR-9 describes
the gate driver (manifest/signing codes are meaningless for a
compiler that never sees a manifest). Trap 101 must stay reserved to
compiled programs or trap fixtures become indistinguishable from
compiler bugs (BS-G1 compares exit codes exactly). `main -> i64`
mod 256 is what the kernel reports anyway; pinning it removes the
question.

**Rejected alternative.** (a) CR-9 verbatim for S1 (2 = manifest
invalid) — S1 has no manifest role; importing it only confuses the
adapter. (b) Seed exit 2 for everything — conflates "your source is
illegal" with "you invoked me wrong", breaking candidate-protocol
expectation that rejection is informative. (c) Exit 1 for IO errors —
hides driver defects as source verdicts. (d) Exit 101 for compiler
rejection — collides with trap semantics. (e) 256+ exit values from
`main` — unobservable past the kernel's 8-bit truncation; pinning
mod-256 is the honest semantics.

**Test/gate.** Table-driven fixtures per cell of the S1 row; on
exits 1/2/3 the output path is absent-or-unchanged (fail-closed
publish, §7 of s1 README); compiled-program trap fixtures exit
exactly 101 with pre-trap stdout preserved; BS-G1/G3 run records cite
this map. GATE driver codes verified separately via `nova_conformance`
(unchanged CR-9).

### Q4 — Layout & ABI (sizes, alignments, aggregates, calls)

**Decision (proposed).** One layout table, owned by the checker and
consumed verbatim by codegen (single source; in the merged CU of Q2
both live in the same namespace). Target: x86-64 SysV LP64.

Scalar size/align (bytes): `i8/u8/Bool` 1/1 · `i16/u16` 2/2 ·
`i32/u32/char` 4/4 (`char` = one scalar, stored as u32) · `i64/u64`,
all `&T`/`&mut T`, and `f64` 8/8 · `i128/u128` 16/16 ·
`f16` 2/2 (storage only, F1) · `Unit` 0/1. `Bool` is exactly 0/1.

| Type | Layout |
|---|---|
| tuple/struct | fields in declaration order, each offset aligned up to its alignment; composite align = max field align; size rounded up to composite align. No reordering, no packing attributes in v1 |
| enum | tag slot (8 bytes, `u64` values 0.. in declaration order) at offset 0; payload after the tag at its own alignment; size/align from tag+payload max. `Result<T,E>` = enum with `.Ok`=0, `.Err`=1 |
| `str` / `[u8]` view | (ptr, byte-len) — 16 bytes |
| `String` / `Bytes` | (ptr, byte-len, byte-cap) — 24 bytes, owned buffer |
| `char` in a register | zero-extended u32 in one 64-bit slot |

Call ABI (internal; see Rationale for why it may diverge from pure
SysV): every parameter occupies `ceil(size/8)` slots (min 1, `Unit`
0). Slots fill SysV integer registers `RDI RSI RDX RCX R8 R9` in
order, then the SysV stack-arg area (`[rbp+16]`, `[rbp+24]`, …).
Sub-64-bit scalars are extended by the caller (sign-extend signed,
zero-extend unsigned/`Bool`/`char`); padding slots of aggregates are
zeroed by the caller. `i128/u128` takes two consecutive slots
(low, high). Returns: scalar ≤8 bytes in `RAX`; 128-bit in
`RAX:RDX`; **every aggregate return (struct/tuple/enum/`Result`/
`String`/`Bytes`/views) goes through a hidden consumer slot**
(SC-R4): caller allocates the destination place, passes its pointer
as an implicit first slot, callee writes the sealed value there and
returns the pointer in `RAX`. Frame: locals homed in `[rbp-slot]`
slots (seed shape, 8-byte-rounded, declaration order), no red-zone
use, `rsp` 16-byte aligned at every `call`. Entry contract is only
`_start`/syscall boundary — there is no FFI in v1 (SPEC-0001 Stdlib),
so no external caller ever sees this ABI.

**Rationale.** The seed's `[rbp-slot]` + register machine is proven
for scalars (Stage 5a starting shape, s1 README §4 row 5); Q4 extends
it with the minimum new machinery: stack slots (needed the moment a
7th parameter appears, B16) and one uniform aggregate-return path.
A single sret rule for all aggregates is what makes SC-R4
("the slot belongs to the consumer", scope-cleanup §4) implementable
at all: the callee seals into storage it does not own, so cleanup in
the callee can never drop the return value. Uniformity beats SysV
eightbyte classification, whose complexity (per-eightbyte register/
memory assignment, `__int128` rules, SSE up-convert) is exactly the
kind of trusted-surface growth BS-P6 forbids in a seed. Declaration-
order struct layout with no packing keeps offsets computable by
hand in fixtures — the auditability BS-M1 demands.

**Rejected alternative.** (a) Full SysV aggregate classification —
maximal spec surface for zero bootstrap gain given no FFI.
(b) All-stack ABI (no register args) — simpler, but discards the
seed's working register machine and slows every Stage-5 slice;
stack slots are needed anyway past 6 args. (c) Packed/`u8`-tag enums
— misaligned payloads and a second addressing mode everywhere an
enum is touched, to save bytes nobody budgeted. (d) Per-component
layouts (checker≠codegen) — the classic divergence BS-G1 exists to
catch; one table, consumed twice, is the point. (e) Field reordering
for size — nondeterministic-looking layouts, breaks hand-audit.

**Test/gate.** Layout goldens: probe programs serialise
struct/enum/`Result` fields into a `Bytes` buffer and compare exact
bytes (offsets, tag placement, padding zeros); 7- and 13-parameter
call fixtures (register+stack boundary); aggregate-return fixtures
asserting drop-exactly-once through the consumer slot (SC-R4 traces);
`i128/u128` pair passing; BS-G2/G3 (frozen S0 must emit this ABI for
S1 to compile at all), BS-G4 byte equality is the ultimate check —
any layout change anywhere restarts the chain (§5.3).

### Q5 — `for…in` iterable set and desugaring

**Decision (proposed).** F0 `for` accepts exactly three iterable
forms; everything else is diagnosed, never desugared silently:

1. Integer ranges `a..b` / `a..=b` where `a`,`b` are `i64`
   (other widths: F1, diagnosed). `..` = `[a,b)`, `..=` = `[a,b]`,
   step +1, empty when `a` ≥ bound (resp. `a` > bound) — **no
   descending ranges**. Endpoints evaluated once, left-to-right,
   before the loop. Inclusive loop must not compute `b+1` (overflow
   at `i64::MAX` is a trap-101 bug, not semantics): test-before-step.
2. `Bytes` / `[u8]` — yields `u8` by index `0..len`, length
   snapshotted in the loop-head frame (mutation during iteration is
   already `NOVA-BORROW003` via TX-OWN live-view rules, so snapshot
   ≡ live length; the checked index still traps 101 if proven wrong).
3. `chars(s)` over `str`/`String` — yields `char`, advancing by
   scalar byte length (valid UTF-8 invariant, TX-CHAR).

Direct `for c in s` over `str`/`String` is **rejected** in F0 (use
`chars(s)`); ranges are not first-class values in F0 (no stored
`Range` type); chained ranges → existing `NOVA-OP003`. Desugaring is
to a counter loop with SC-LP semantics: fresh iteration frame per
iteration (SC-LP1), loop variable is a fresh immutable binding per
iteration (assignment → `NOVA-BORROW002`; moving the element out
before iteration end is the legal escape, SC-LP2), iterator state
(bound/len/offset) lives in the loop-head frame outside iteration
frames and drops **last**; `continue` unwinds the iteration frame
then steps (SC-LP4), `break` likewise then exits (SC-LP5),
`return`/`fail`/`?`/trap unwind every crossed frame (SC-LP6).

**Rationale.** Ranges+bytes+`chars` cover every loop S1's own source
needs (Stage 5a can stay `while`-only until this is pinned, then may
use `for`); each has an obvious counter desugaring whose cleanup
behaviour SC-LP already specifies. Rejecting bare `str` iteration
removes the bytes-vs-scalars ambiguity TX-SLICE exists to forbid
(`str[i]` ill-typed, TEXT001) at the exact place it would re-enter.

**Rejected alternative.** (a) Descending/stepped ranges — silent
empty-vs-reverse ambiguity, extra syntax surface. (b) First-class
range objects — a type, layout, and ownership story bought for
nothing F0 does. (c) Re-evaluating `len`/bound per iteration —
termination and trap behaviour become body-dependent. (d) Desugaring
without per-iteration frames — wrong defer/drop counts are
observable stdout, i.e. a semantics bug, not an optimisation.
(e) `b+1` inclusive emulation — traps at `i64::MAX` on a program
that should simply terminate.

**Test/gate.** Boundary fixtures: empty/singleton ranges, `..=` at
`i64::MAX`/`i64::MIN` edges (no trap, exact iteration count),
endpoint side-effect order/count = 1, mutation-during-iteration
illegal (BORROW003), defer-per-iteration + break/continue/return
traces hand-pinned (no oracle executes `for` today — goldens are
authored per s1 README §7 and become the BS-G1 CL-2 slice at
Stage 5a).

### Q6 — Diagnostic home for scope/cleanup codes (E-SCOPE-*)

**Decision (proposed).** `spec/DIAGNOSTICS.md` remains the single
registry (its §0/§9 discipline: append-only, glued `NOVA-*` codes,
uniqueness script). `E-SCOPE-001..014` (`spec/scope-cleanup.md:551-568`)
become **aliases, never emitted primaries after freeze** — the same
treatment SV201/E2001 already have (DIAGNOSTICS §7.4). Each trigger
maps to the most specific existing code; the few with no fit take the
next free number in their family (Part IV consolidated table):

| E-SCOPE | Proposed primary | Why this code |
|---|---|---|
| 001 capture escapes block; 004 exit value borrows dropped place; 008 loop binding past iteration | `NOVA-BORROW004` | borrowed value escapes owner region — exact |
| 002 defer capture invalidated (moved/overwritten/mutably borrowed) | `NOVA-BORROW005` | move while (defer-)borrowed; related: BORROW003 |
| 003 control exits a `defer` body | **new `NOVA-BORROW007`** | no existing code owns cleanup-control exit |
| 005 spawn outside scope | `NOVA-SYNC001` | existing exact row |
| 006 handle escapes / double-join | `NOVA-SYNC002` (escape) / `NOVA-LIN001` (re-join) | trigger-split; E-SCOPE-006 conflates two |
| 007 forward/self capture | `NOVA-TYPE002` | no binding declared at that point — unbound name |
| 009 comptime violation | `NOVA-EFFECT008` (effectful op) / `NOVA-TYPE013` family rules per trigger | split like 006; `reflect` runtime stays TYPE013 |
| 010 comptime fuel/depth/alloc/trap | `NOVA-TYPE014` | comptime limit exceeded — exact |
| 011 global read-before-seal / init cycle | **new `NOVA-TYPE015`** (cyclic definition; shared with Q2 use-cycles) | no cycle code exists |
| 012 global initializer effect | **new `NOVA-EFFECT009`** | forbidden-context effect; EFFECT002 means "missing atom", wrong direction |
| 013 scope-join error has no channel | **new `NOVA-SYNC007`** | join-delivery failure, not a form error |
| 014 control crosses task boundary | **new `NOVA-SYNC008`** | spawn-crossing control; SYNC001 is about spawn's own placement |

Until acceptance, scope fixtures keep their provisional E-SCOPE
labels and are **excluded from Gate0-pinned primaries** (they cannot
be BS-G1 evidence yet). Allocation numbers are "next free at
acceptance time" — if the registry grows first, numbers shift and
that is fine; the trigger→family assignments are the proposal.

**Rationale.** Two registries is how codes drift: the conformance
runner regex (`NOVA-[A-Z0-9]+`, DIAGNOSTICS §0) cannot even see
`E-SCOPE-*` as a primary. Most scope triggers already *are* borrow/
sync/type errors wearing scope clothes; DIAGNOSTICS §3.2 specificity
("specific beats generic") only works if checkers emit the specific
family code. Four genuinely new triggers get four append-only codes,
which is the registry's normal growth mechanism (§9 script), not a
second namespace.

**Rejected alternative.** (a) Keep E-SCOPE as a parallel registry —
violates DIAGNOSTICS' single-registry rule and the runner grammar.
(b) A new `SCOPE` family with 14 fresh codes — duplicates
BORROW/SYNC/TYPE meanings, breaks every existing alias intuition,
churns fixtures for no semantic gain. (c) Map everything to
`NOVA-TYPE001` — legal to emit, useless as a primary; fails the
specificity rule and makes fixtures indistinguishable.

**Test/gate.** One illegal fixture per E-SCOPE trigger pinning the
proposed primary (CL-1 slice, Stage 4); `explain E-SCOPE-001`
resolves via alias `see:` line (DIAGNOSTICS §4 contract);
registry uniqueness script passes with row count growing by exactly
the allocation count (136 + 4 at current registry state); BS-G1
primary-code equality on the slice, disguise-invariant.

### Q7 — Unicode tables vs placeholder + seed size caps

**Decision (proposed).** Freeze the **Rust lexer crate's placeholder
semantics** as the single F0 approximation (not the seed's third
approximation, `char::is_alphanumeric`): ASCII XID behaviour exact;
non-ASCII identifier acceptance per the crate's documented
placeholder ranges; identifier identity = exact UTF-8 byte equality
(no NFC folding in F0 — NFC-equivalent distinct byte sequences are
distinct identifiers in F0, an explicitly listed known delta).
Length cap is 255 **bytes** (`NOVA-LEX008` at 256). Full Unicode
17.0.0 tables are an approved *swap-in* for the S0 freeze candidate
only if the measured candidate satisfies the provisional caps
(BS-B3: S0 source ≤ 15,000 lines, binary ≤ 4 MiB, BOOT §9) under
BS-G5 recording; otherwise placeholder semantics freeze for F0 and
full tables become a Stage-7 S1 increment (S1 source is uncapped;
its own identifiers stay in the placeholder/ASCII subset forever,
BS §5.1). Either way the label stays honest: 17.0.0 conformance is
**UNVERIFIED** until a table-backed candidate passes the identifier
corpus — placeholder freeze must never be reported as a pass.

**Rationale.** Three approximations (seed `is_alphanumeric`, Rust
crate placeholder, full tables) is two too many — every pairwise
divergence is an unlisted BS-G1 delta waiting to happen. The crate
placeholder is the one already documented with known over/under-
acceptance (`src/lexer/README.md:96-115` per s1 README B18) and is
S1-lexer's differential reference at Stage 2. The size question is
empirical, not ideological: generated range tables have wildly
different source-line costs depending on encoding, and BS-S0C makes
exceeding the cap a BS-G5 FAIL requiring reduction or a DLOG-raised
cap — so the freeze decision must be gated on measurement of an
actual candidate, which is why this proposal is conditional rather
than absolute. ASCII-exactness covers every identifier in the
current corpora and all of S1's own source.

**Rejected alternative.** (a) Seed `is_alphanumeric` — a third,
undocumented, toolchain-version-dependent approximation.
(b) ASCII-only identifiers in F0 — silently narrower than GRAMMAR
§2; would need its own DLOG + corpus delta. (c) Freeze full tables
unmeasured and blow BS-B3 — or raise caps by fiat before measuring.
(d) Claim 17.0.0 conformance for placeholder behaviour — SPEC-0001
Unicode row already marks this UNVERIFIED (REVIEW P-07); the freeze
must not launder it.

**Test/gate.** Identifier probes: ASCII XID edges (underscore start,
digit start rejected), combining-mark continuation, 255-byte accept /
256-byte reject, NFC-pair delta fixture on the allowlist with
removing stage = table swap (Stage 7 or freeze-candidate swap);
token-stream parity vs `nova-lexer` over the repo `.nova` sweep
(Stage 2); source-line/binary-size records at BS-G5 with
`caller-supplied` provenance until ceilings publish (B1).

### Q8 — Effect charge table (`alloc` especially)

**Decision (proposed).** Freeze these charge rules (resolving the
DLOG-0002 appendix conflict in `spec/SPEC-0001.md:35-36` in favour of
its provisional text, now proposed for acceptance):

- **Subset rule:** inferred ⊆ declared. Over-declaration allowed;
  unused declared atom → `NOVA-EFFECT003` **warning**, never an
  illegal primary (already the registry rule).
- **`alloc`** charged iff the operation may allocate/grow owned
  storage: `Bytes`/`String` `push` and growth, `to_owned`,
  `from_utf8`, `from_char`, interpolation result, `arg_at` copy,
  `read_*_all`, list-literal materialisation into owned `Bytes`.
  Charge is *potentially-allocating*, not capacity-precise (no
  capacity analysis in the F0 checker). **Not** charged: `len`,
  indexing/slicing views, `chars` steps, scalar arithmetic,
  comparisons, `print` of a view/scalar, `args_len`.
- **`panic` NOT charged** for implicit trap paths (overflow/div0/bad
  shift, index/slice bounds, conversion range, print write failure):
  trap 101 is ambient language semantics, like allocation failure.
  `panic` is charged only by explicit panicking operations if F1
  introduces any (none in F0); declaring it is always permitted
  (then EFFECT003-unused may fire). *Acceptance falsifier:* if a
  corpus audit finds any legal fixture pinning a missing-`panic`
  illegal verdict, this bullet fails and must be re-proposed —
  see Test/gate.
- `sync`: join/recv/send/select/scope-exit checkpoints (SPEC-0001
  Async row). `Suspend`: suspension points (join etc.), specific
  codes EFFECT005/006/007 beating generic EFFECT002; missing
  `ClockRead` for timer ops is `NOVA-T008`, not EFFECT002.
- IO/file charges exactly per Q1 signatures, including the proposed
  FsCreate/FsDelete F0 amendment for `publish_file`. `log` is
  charged only by a future log builtin (none in F0 — diagnostics use
  `write_all_stderr`/`IoWrite`, not `log`).
- Comptime contexts: any effectful op → `NOVA-EFFECT008`; comptime
  allocation counts against the 64 MiB cap (B15), not the `alloc`
  atom.
- Unknown atom → `NOVA-EFFECT001`. User-fn calls charge the callee's
  *declared* set (contract), as the current checker does.

Worked consequence: S1's `main` declares
`!{IoRead, IoWrite, FsRead, FsWrite, FsCreate, FsDelete, alloc}`
(plus `panic` only if it ever calls an explicit panicking op) — and
`src/s1/main.nova`'s current `!{IoWrite}` stays correct for `print`.

**Rationale.** "Allocating-op" charging is the only rule that is
both static (checker-decidable without capacity proof) and honest
(public signatures are contracts — the appendix's own argument for
keeping over-declaration legal). Capacity-precise charging would
make legality depend on buffer history, i.e. different verdicts for
the same fn signature. The no-charge-for-`panic` bullet is forced
by corpus reality: the current checker charges `print`→`IoWrite`
only (`src/checker/checker.py:222`), the seed requires only
`IoWrite` for hello, and legal corpus programs perform trapping
arithmetic without declaring `panic` — retroactive charging would
false-reject the Gate0 legal corpus wholesale. `text.md`'s
"(trap, effect `panic`)" phrasing is thereby proposed to be read as
naming the trap mechanism, and flagged for a clarifying amendment.

**Rejected alternative.** (a) Exact-set equality (over-declaration
illegal) — appendix provisional text rejects it; breaks fn contracts
under refactoring. (b) `alloc` charged for all collection ops incl.
views — `len`/index become effectful, absurd. (c) `alloc` never
charged for pure collections (the conflicting DLOG-0002 sections) —
owned-storage growth is the paradigmatic allocation; hiding it
voids the atom. (d) Capacity-sensitive alloc inference — verdicts
depend on runtime history. (e) Charging `panic` for every trap path
— see Rationale; also makes hello's signature wrong.

**Test/gate.** Per-builtin charge probes (minimal set accepts; drop
each atom → pinned EFFECT code); unused-atom warning fixture
(legal verdict, no primary); corpus audit for the panic falsifier
above (grep legal corpus for `panic` declarations + any
missing-panic illegal fixture) as an acceptance precondition;
Stage 4 dogfood: all `src/s1/*.nova` pass S1's own checker with
honest declarations (BS-G1 CL-1 slice).

### Q9 — MIR in S1, or direct codegen forever

**Decision (proposed).** **No MIR in the bootstrap path.** S1 ships
direct AST→asm codegen at S0's faithful single level (`-O0`-
equivalent) for the entire F0/fixpoint claim. An optimiser/MIR
decision is deferred to a separate Stage-7 DLOG (BOOT §11-adjacent),
and if ever adopted it enters only with the BS-G4 optimiser
differential (identical stdout/exit at `-O0/-O1/-O2`) and a full
refixpoint. The Python `-O1` wrapping folder is permanently rejected
as semantics (B23).

**Rationale.** There is nothing to lower *to*: `src/mir/lower.py`
raises on tuples/borrows/deref/field/method/spawn and
`optimizer.py` rewrites nothing (s1 README §4) — an MIR now would
be a second, speculative compiler layered under the first, doubling
the trusted surface BS-P6 says to minimise, before the semantics it
would optimise (layouts B5, cleanup B9, places B8) are even frozen.
Direct codegen is also the seed's proven shape; every Stage-5 slice
reuses it incrementally. Deferring is not forbidding: Q9 records
*where* the decision must be re-taken (Stage 7, with differential
evidence), which is what a DLOG is for.

**Rejected alternative.** (a) MIR now — abstraction without a
consumer. (b) Port Python folds — wraps on overflow
(`src/codegen/folding.py:12-15`), semantics-divergent from SPEC
Numerics (trap 101, never wrap). (c) LLVM — rejected normative path
(BS-P1). (d) "Direct forever, no Stage-7 reconsideration" —
unfounded permanent commitment; performance ceilings (B1) may
legitimately force the question later.

**Test/gate.** Stages 5–6 pass with no MIR (exit criteria as
written); double-emission SHA determinism per slice; any future
`-O1+` proposal must attach optimizer-differential fixtures and
re-run BS-G4 — absence of levels is reported claim-for-claim in the
gate report (§5.2 increments), never silently assumed.

### Q10 — Signed-record chain home

**Decision (proposed).** Bootstrap records form a **sibling signed
chain**, cross-referenced by head hash from the conformance
manifest — not a new manifest entry kind. Genesis record contains:
F0 list hashes (this freeze, once Accepted), S0 source file
SHA-256 list, toolchain pin (name+version+flags, B1), corpus
manifest head hash, ELF validator identity/version, syscall
whitelist version (BOOT §8 tables), PERF ceiling provenance, gate
reports to date. Each later record hash-chains the previous head
(CR-3 style, BS-M6); verification failure is exit 3.

**Rationale.** The manifest chain's job is corpus integrity (Gate0:
counts, signature, disguise — CR-9). Bootstrap records are *build*
provenance (who built what, from which sources, under which pin,
BS-G6). Folding build outcomes into the corpus chain lets a
compilation result mutate the corpus-trust chain and vice versa;
the sibling design keeps both independently verifiable and the
cross-reference (manifest head inside genesis) binds them at
exactly one auditable point. BOOT §11 item 6 poses this as an open
either/or; this proposal picks the side that preserves Gate0's
meaning.

**Rejected alternative.** (a) New manifest entry kind — conflates
corpus trust with build trust; `signed` Gate0 checks would start
depending on compiler outputs. (b) Unsigned local record files —
BS-M6/BS-G6 require signed provenance; hash equality without
provenance promotes nothing. (c) One mega-chain including corpus +
build — same conflation as (a), larger blast radius.

**Test/gate.** BS-G0 `signed` PASS is a precondition (verify+gate
same run, B1); chain-verification script (hash link + signature)
with one-byte-tamper probe → FAIL; cross-check genesis manifest
head == `nova_conformance verify` head; BS-G6 completeness fields
present per record (source hashes, pin, gate reports, budget
records, validator version, syscall-audit digest).

---

## Part II — B1–B24

### B1 — Gate0 signing, S0 language/toolchain pin, PERF ceilings, F0 ratification (P0, Stage 0)

**Decision (proposed).** (i) Provision `NOVA_CONFORMANCE_KEY`
out-of-band (never committed), regenerate+sign the manifest, run
`verify`+`gate` in one run and record the head in the Q10 genesis
record. (ii) S0's language is **Rust**, single pinned toolchain
(name + exact version + deterministic flags, no network, no mixed
C/Rust trusted path — BS-S0A/B); the other language must not appear
in S0's trusted build. (iii) PERF-BS-* provisional ceilings
(BOOT §9) are adopted only as `caller-supplied` records; BS-G5
continues to report UNVERIFIED until SPEC-0001 publishes numeric
ceilings (BOOT §11 item 2 deferred explicitly, not silently passed).
(iv) Seed size caps stay provisional (Q7). (v) BOOT §11 item 7:
adopt BOOT §1's reading (O0 = oracle stage) by clarifying DLOG
amending the SPEC-0001 Bootstrap row's "O0 transient C seed"
wording append-only; until then §1 governs BOOTSTRAP only and must
not be cited as amending SPEC-0001. (vi) This package (Q1–Q10) is
the F0-boundary ratification proposal (BOOT §11 item 3).

**Rationale.** Rust is the only choice with an existing narrowing
seed and lexer/parser design input — and BS-O5 already handles the
trust hygiene (prototypes inform, never become S0 code; ports are
rewrites). C would restart the seed from zero for no stated gain.
Adopting unpublished ceilings as PASS would violate SPEC-0001's
Performance row ("UNVERIFIED until measured against a published
ceiling"); honest deferral with recorded statistics is the
spec-compliant state. Signing is P0 because BS-G0's `signed`
conjunct gates every PASS claim downstream.

**Rejected alternative.** (a) C seed for minimal toolchain —
speculative purity, discards the working seed line. (b) Mixed
C-emitter/Rust-driver — explicitly BS-S0A-forbidden (doubled
Thompson surface). (c) Publish invented PERF numbers to make BS-G5
pass — bare-ms claims are SPEC-forbidden. (d) Waive Gate0 counts/
signature — BOOT §6: "Abort; fix corpus, never waive counts".

**Test/gate.** `nova_conformance verify` + `gate --gate gate0`
signed PASS same run (BS-G0); toolchain pin recorded and
rebuild-from-source byte-identical (BS-G2, later); budget records
cite PERF-BS IDs with p95 + worst sample, verdict UNVERIFIED.
Until BS-G0 PASSes, all stage reports carry rehearsal labels.

### B2 — Multi-file modules (P1, Stage 3+)

**Decision (proposed).** Adopt Q2 wholesale (merged CU module,
sorted explicit file list, two-pass resolution, TYPE002/003/006/015
diagnostics). S1's driver (Stage 2) already takes the explicit
list; parser/checker land the semantics at Stages 3–4.

**Rationale.** See Q2. The driver being single-file through Stage 2
is preserved: merging is a checker property, not a driver property.

**Rejected alternative.** Per-file module mapping derived from
paths (Q2 rejected (a)/(b)); deferring the decision past Stage 3 —
parser AST shape (arena records, §3 of s1 README) depends on
whether item identity includes a module segment, so late decisions
rewrite Stage 3.

**Test/gate.** Q2 fixtures; Stage 3 exit (legal corpus parses
across files); Stage 4 exit (CL-0/CL-1 slice, allowlist empty);
BS-G3 includes S1 passing the F0 corpus identically to BS-G1.

### B3 — Builtin I/O surface (P0, Stage 2)

**Decision (proposed).** Adopt Q1. Sequencing is part of the
decision: Q1 Accepted → frozen S0 emits the runtime → Stage-2 S1
code (driver+lexer) is written against it. Stage 1 (asm/elf over
in-memory buffers) explicitly does not need Q1 and may rehearse
against the widened seed meanwhile.

**Rationale.** A compiler that cannot read its input cannot start;
conversely, writing Stage-2 source against un-frozen signatures
guarantees a rewrite at freeze (every source edit restarts BS-G3).
The in-memory Stage-1 carve-out keeps critical-path work unblocked
without pretending the driver exists.

**Rejected alternative.** (a) Invent signatures in Nova now, freeze
later — un-compilable source, restart cost at the worst moment.
(b) Host-Rust driver shelling to a Nova core — process-spawn inside
the trusted path, unobservable to BOOT audit, BS-P1-adjacent trust
growth. (c) `print`-only IO (current seed shape) — unchecked single
write, no read side at all.

**Test/gate.** Q1 test set at Stage 2 exit (driver end-to-end:
`s1 hello.nova -o out`, run ⇒ `hello`, strict PASS, reading the
file itself); BS-G1/G3 syscall audit BOOT-tier-only.

### B4 — `Bytes`/`String`/`str`/`char` operations (P1, Stages 1/5c)

**Decision (proposed).** Freeze the TX-* operation table as builtin
type operations (compiler-known surface, not user impls):
`len` = stored byte count (TX-LEN); `Bytes.push(u8)`, `b[i]=v`,
`b[i]→u8` checked (trap 101); `str[i]`/`String[i]` ill-typed
(`NOVA-TEXT001`); slicing = no-copy views, text slicing on scalar
boundaries only (runtime trap 101; constant interior/OOB →
`NOVA-TEXT002`); `chars(s)` scalar iteration; `to_owned()` copies
(`alloc`, Q8); `bytes_of(s)` view; `from_utf8(b) ->
Result<String, Utf8Error>` validates, never lossy
(`NOVA-TEXT006` for lossy spellings); `from_char(c)` encodes.
S1's own code wraps these in free functions over its concrete
`Buffer` struct (`fn buf_push(b: &mut Buffer, x: u8)` shape) — user
methods are F1 (traits), builtin type ops are not impls. Buffer
growth rides the emitted runtime's bump arena over `mmap`
(B17), every allocation site domain-classified (`UnknownHeap=0`
audit, BS-G3).

**Rationale.** text.md already pins the semantics normatively; B4 is
an emission gap, not a design gap. Free-function wrappers are
forced by F0 (no impls) and match s1 README §3's arena design
(offset-addressed records in one growable `Bytes`). Domain
classification at compile time is what makes the `UnknownHeap=0`
audit a checkable record instead of a runtime hope (AL-A).

**Rejected alternative.** (a) Methods via premature trait/impl
surface in F0 — contradicts §3.3. (b) Raw-pointer/memory intrinsics —
no FFI/raw pointers in v1, and unchecked bounds void trap 101.
(c) Grapheme-based `len` — graphemes are stdlib-only (SPEC Unicode
row). (d) Lossy UTF-8 conversion — TEXT006 forbids it in v1.

**Test/gate.** Per-TX-row fixtures incl. `len("héllo")=6`, mid-scalar
slice trap with stdout preserved, `Bytes`≠`String` equality illegal
(TEXT010), mutation-while-view-live illegal (BORROW003); Stage 5c
oracle-differential on the oracle-covered subset (concat/iteration)
plus hand goldens beyond it; alloc audit record per artifact.

### B5 — Composite layouts (P1, Stages 4/5b)

**Decision (proposed).** Adopt Q4's layout table as the single
source consumed by checker (Stage 4b) and codegen (Stage 5b).
Checker and codegen MUST NOT carry separate copies; in S1 source the
table is constants in the merged CU (Q2) referenced by both.

**Rationale.** Layout is a semantic contract (field offsets are
observable through serialisation and through every aggregate
operation); two implementations of it is two opportunities for the
divergence BS-G1 exists to catch. Q4's uniform tag+payload and
sret rules minimise the table's size.

**Rejected alternative.** (a) Codegen-local layout (seed-style
single-word assumption extended ad hoc) — struct/enum values simply
do not fit one word. (b) Oracle-shaped layout (Python objects) —
oracle pins *values*, never machine layout. (c) Layout by
host-language precedent (Rust/C repr) — imports foreign rules the
spec never adopted, and C/Rust are not in the artifact path.

**Test/gate.** Q4 layout goldens (byte-exact serialisation probes);
checker/codegen agreement is enforced structurally (one table) and
empirically by BS-G4: S1 compiled by S0 then by itself must agree
byte-for-byte, which is impossible if the two layout owners drift.

### B6 — `match` execution + exhaustiveness (P1, Stages 4/5b)

**Decision (proposed).** Checker: exhaustiveness over enum
variants, `Bool`, and tuple products (no float patterns —
`NOVA-PARSE014`); missing/redundant coverage → `NOVA-TYPE011` with
the witness (missing variant/scalar) named in the diagnostic
message; guard type ≠ `Bool` → `NOVA-TYPE012`. Execution order
(frozen): arms tried in source order; within an arm, patterns
left-to-right (`|` alternatives), then `@`/pattern bindings are
placed, then the `when` guard evaluates — guard false falls through
to the next arm with bindings discarded; `fail e` arm seals `Err`
(SC-R5). Codegen: ordered chain of tag/literal tests against the
Q4 layout; scrutinee is a sealed consumer temporary (SC-R4), so
binding modes (`&`/borrowed vs move) follow whether the scrutinee
place is borrowed or owned — pinned by checker fixtures at Stage 4
before any 5b emission.

**Rationale.** Order is observable (guards and bindings can have
effects), so it must be frozen, not emergent from a compiler's
dispatch-table choice. Guards-after-bindings is forced: `when`
expressions legitimately reference `@` and pattern bindings
(GRAMMAR §5.1). The witness requirement is what makes TYPE011
actionable rather than a generic rejection.

**Rejected alternative.** (a) Hash/jump-table dispatch — iteration
order becomes implementation-defined; guard side effects reorder.
(b) Guard-before-bindings — guards referencing bindings become
unhttpable. (c) Wildcard-substitutes-exhaustiveness shortcuts —
masks genuinely missing variants the witness exists to name.

**Test/gate.** Hand-pinned goldens (no executor exists to diff
against): guard side-effect trace proving order, fallthrough after
false guard, `@` binding value, `fail` arm sealing, redundancy and
each witness shape (enum/Bool/tuple-product) as illegal fixtures;
BS-G1 CL-1 (exhaustiveness) + CL-2 (execution) slices at Stages 4/5b.

### B7 — `Result<T,E>` machinery (P1, Stages 4/5b)

**Decision (proposed).** Layout per Q4 (`.Ok`=0/`.Err`=1).
`?` in F0: operand error type must **equal** the enclosing fn's
error type exactly (identity-as-`From`, matching the current
checker skeleton); mismatch → `NOVA-ERROR004`; a claimed transitive
chain → `NOVA-ERROR005` (only reachable once traits exist in F1 —
in F0 any non-identity mismatch is ERROR004). `fail e;` outside a
`Result` context → `NOVA-ERROR006`; payload type mismatch →
`NOVA-ERROR007`. Must-use: statement/tail/binding discard →
`NOVA-ERROR001/002/003` respectively. `?` lowers to tag test +
seal error into the consumer slot (SC-R5) + unwind; until Stage 5e
(B9) `?` is restricted to defer-free frames and that restriction is
a gate-report claim, not a silent limitation.

**Rationale.** SPEC-0001 Errors row: "`?` direct `From<E1> for E2`
only, no transitive — planned; the checker skeleton implements it
as equality only (REVIEW P-04)". F0 has no traits, so identity *is*
the direct-From rule in F0; pretending otherwise invents impl
resolution the language cannot yet express. The ERROR001–007 split
already exists in DIAGNOSTICS §6.6 — B7 just lands it.

**Rejected alternative.** (a) Transitive From closure in F0 —
requires the trait system (F1) to state. (b) Equality-by-coercion
(lowercase/approx conversions) — horizon-matching has no spec basis.
(c) `_ = expr;` discard spelling for Results — must-use exists
precisely to forbid silent drops; binding-and-ignore is ERROR002.
(d) Exceptions/try-catch — SPEC-rejected outright.

**Test/gate.** One illegal fixture per ERROR001–007 code; `?`
success/error propagation fixtures with defers absent (5b) then
present (5e, B9 traces); oracle does not execute `?` today, so
goldens are hand-pinned + BS-G1 CL-1/CL-2 slices.

### B8 — References/places/borrows (P1, Stages 4/5d)

**Decision (proposed).** Places grammar: `x`, `*r`, `place.field`,
`place[index]`, composable chains. Assignment/`&mut` require a
place (`NOVA-OP005` otherwise) and mutability (`NOVA-BORROW002`
immutable assign; `NOVA-BORROW006` mutable borrow of immutable).
Borrow liveness in the F0 checker: **last-use** (deterministic
structured liveness over places; still no lifetime syntax —
region inference stays invisible). Conflicts: live `&mut` vs any
borrow, mutation while a derived view is live → `NOVA-BORROW003`;
move while borrowed → `NOVA-BORROW005`; use after move →
`NOVA-BORROW001`; escape → `NOVA-BORROW004`. Moves are places-aware:
moving a field out of a non-`Copy` struct partial-moves invalidate
the parent place (checker tracks place states, not just variables).
S1's own `&mut Buffer` params are the first-class consumer — buffer
fixtures precede checker completion.

**Rationale.** The current checker's block-end liveness is a
documented over-approximation (`src/checker/README.md:94-100`) that
false-rejects legal programs (borrow dead, block still open) — and
BS-G1/Stage-4 exit requires **zero false rejects** on the legal
corpus. Last-use liveness over a structured AST is deterministic,
syntax-invisible, and implementable in the arena AST; block-end may
serve as a Stage-4a rehearsal milestone but is labelled as such and
cannot freeze. Field/index places are unavoidable: `buf` records
and byte buffers *are* field/index places, and a checker blind to
them (today's `x`/`*r` only) cannot dogfood S1 source.

**Rejected alternative.** (a) Lifetime annotations — SPEC-rejected
(no lifetime syntax user-facing). (b) Raw pointers — no FFI v1.
(c) Freeze block-end liveness — corpus false rejects; legal
programs rejected is a BS-G1 FAIL by definition. (d) Runtime borrow
checks (oracle traps immutable assign at runtime) — verdicts are
static per corpus headers (BS-O1: headers outrank O0 leniency).

**Test/gate.** Illegal fixture per BORROW001–006 code over
field/index places (not just variables); legal early-end-of-borrow
fixture proving last-use (would fail block-end); mutation-through-
`&mut`-param fixtures mirroring the buffer API; Stage 4 exit =
CL-1 slice allowlist empty.

### B9 — `defer` + unified LIFO cleanup incl. trap unwinding (P1, Stage 5e)

**Decision (proposed).** Adopt scope-cleanup SC-P/L/R/U as the
normative target (Q6 supplies its codes). Codegen: per-frame
cleanup entry chains (deferred code + drop glue interleaved LIFO
per scope, SC-P1/P2); seal-before-cleanup on every value exit
(SC-R1: `return`/`fail`/`?` seal into the consumer slot, *then*
frames pop; cleanup cannot observe sealed places, E-SCOPE-002/004 →
Q6 codes); trap handling replaces the immediate-exit stub with
structured unwind — first trap converts reason to `Trap(site)`,
remaining entries in all frames keep popping LIFO, exit 101 only at
the root (SC-U1/U3); a second trap during unwind aborts immediately
with no further entries running, also exit 101 (SC-U2 — distinguish-
able only in audit traces, never in exit code); loop iterations get
fresh frames (SC-LP, Q5). Globals are not dropped on trap paths
(SC-G3).

**Rationale.** The oracle already implements per-frame LIFO defer
including trap conversion — it is the only executable reference,
and BS-O1 makes corpus+oracle the target semantics. The seed/Python
immediate trap stub is observably wrong the moment any cleanup is
observable (stdout traces differ), so B9 is a correctness blocker,
not polish. Seal-first (SC-R) is what lets `?`/`return` coexist
with defers at all: without it, cleanup could drop the very value
being returned.

**Rejected alternative.** (a) Defer-on-normal-exit only (Go-like
without trap path) — contradicts SC-U1 and oracle behaviour.
(b) Immediate trap exit (status quo) — wrong traces. (c) Catchable
panics/recovery — no try/catch in the language (SC-P6). (d) Reverse-
order-by-registration-hash or any non-LIFO order — SC-P7
determinism forbids.

**Test/gate.** Probe corpus pinned as stdout traces: defer order on
fallthrough/`return`/`?`/`fail`/trap/double-trap (second trap stops
the trace immediately), loop-iteration frames, seal-invisibility
(cleanup trace cannot print the return value), partial stdout
preserved before trap 101; oracle run-vs-run differential wherever
the oracle covers the probe; Stage 5e exit = no observable-cleanup
program exits via the old stub; BS-G1 CL-2 slice.

### B10 — `for…in` + ranges (P1, Stage 5a)

**Decision (proposed).** Adopt Q5 (closed iterable set, counter
desugaring, per-iteration frames). S1 source may use `for` only
after Q5 acceptance; `while`+index remains the fallback spelling
and is what Stages 1–4 source uses.

**Rationale.** See Q5. Pinning before use is the whole point:
`for` appears in S1 source the moment loops get long, and an
unpinned desugaring baked into S1 source would freeze semantics by
accident.

**Rejected alternative.** Q5's list (descending ranges, first-class
ranges, per-iteration `len`, frameless desugar, `b+1` inclusive).

**Test/gate.** Q5 fixture set at Stage 5a; traces become BS-G1
CL-2 evidence once landed (hand-pinned until an oracle executes
`for`).

### B11 — Integer widths & conversions (P1, Stages 4/5d)

**Decision (proposed).** Checker gains the real width lattice
first (Stage 4b, diagnostics need no emission): `i8..i128`,
`u8..u128`, `char` distinct; **no implicit conversions** between
distinct widths in assignment/binary ops (mismatch → generic/type
codes per DIAGNOSTICS specificity); explicit conversion call
`u8(x)` checks range — constant out-of-range is a compile error
(`NOVA-NUM001`), runtime out-of-range traps 101; unconstrained
literals default `i64` and must fit the target type (`NOVA-NUM001`);
`isize`/`usize` named → `NOVA-NUM003`; `char` has no arithmetic
(`NOVA-OP001`). Codegen order: `u8, i32, u64` (compiler byte/index
work) → `i8, i16, u16, u32` → `i128/u128` via two-slot multi-reg
helpers (Q4). Floats: `f16` storage only (`NOVA-NUM004` on
arithmetic/use in F0 where the type is diagnosed at all, B13);
`f32/f64` arithmetic is F1.

**Rationale.** SPEC Numerics: ascription or conversion call, no
suffixes, default `i64`, literal overflow = compile error, runtime
overflow = trap 101 "implemented today only for the oracle i64
subset (REVIEW P-06)". The checker's current collapse of all widths
to one `i64` kind makes every width diagnostic un-emittable; fixing
the lattice before emission is what lets Stage 4 pin NUM codes
while Stage 5d still owes 128-bit helpers. No-implicit-conversion
is the SPEC's ascription model taken seriously.

**Rejected alternative.** (a) Keep collapse-to-`i64` — silently
accepts `u8(300)`-class programs the spec makes errors.
(b) C-style usual arithmetic conversions — silent narrowing/widening
surprises, contradicts ascription model. (c) Literal suffixes —
SPEC-rejected. (d) Wrapping sub-64 ops via truncation — "never
wrap" is normative.

**Test/gate.** Boundary fixtures per width (min/max accepted,
max+1 → NUM001; `u8(255)` ok, `u8(256)` const-error, runtime
conversion trap 101); NUM003/NUM004 fixtures; oracle differential
for `i64` spans, hand goldens for other widths; BS-G1 CL-0/CL-1
(literal) + CL-2 (runtime trap) slices.

### B12 — Bitwise/shift/range operators (P1, Stages 3/5d)

**Decision (proposed).** One slice across parser+checker+asm+
codegen: `& | ^ << >>` (+ unary `~` per GRAMMAR precedence) and the
range operators of Q5. Rules: bitwise ops require same-type integer
operands (result = operand type, two's-complement bits; for signed
`<<`, bits shifted out that change the mathematical value →
overflow trap 101 — never wrap; unsigned `<<` overflow likewise
traps). Shifts: result type = left operand; right operand any
integer type, interpreted as an unsigned count; constant
negative/≥width → `NOVA-OP004`; runtime negative/≥width → trap 101.
The emitter MUST range-check the count before executing `shl/shr/
sar` by `CL` — x86 masks counts to 6 bits in hardware, and relying
on that is a silent semantics change. `>>` is arithmetic for signed,
logical for unsigned. Ranges non-associative (`NOVA-OP003`);
`>>` in type-argument position splits per lexer-crate ruling
(Stage 3 parser fixtures).

**Rationale.** SPEC Numerics' "overflow/div0/bad shift trap 101,
never wrap" leaves no wrapping-shift corner to hide in. Explicit
count checks are the only way the emitted code implements the spec
rather than the CPU's default. Precedence is GRAMMAR §5's chain —
already normative, B12 just stops the seed parser from lacking the
operators entirely.

**Rejected alternative.** (a) Hardware-masked shifts — wrong
answers for counts ≥64 with no diagnostic. (b) Wrapping shifts
(Java-style) — SPEC-forbidden wrap. (c) Signed-shift-result-by-bits
without overflow check — `1i8 << 8` silently becoming 0/edge values.
(d) Invented precedence — GRAMMAR §5 exists.

**Test/gate.** Precedence probes (incl. `>>` type-arg split); shift
trap fixtures (negative const → OP004 illegal; negative/oversize
runtime → 101 with stdout preserved); asm inventory additions
(reg-reg `and/or/xor`, `shl/shr/sar` by `CL`) byte-pinned vs
`elf_emitter.py` vectors; BS-G1 slices at Stages 3 (parse) and 5d
(emit).

### B13 — Char/byte/float literals (P1, Stage 2)

**Decision (proposed).** Lexer adopts the Rust crate's behaviour as
the reference table (Stage 2): `char` exactly one scalar
(`NOVA-LEX006`); escapes per GRAMMAR §2 incl. `\xHH` and `\u{…}`
(1–6 hex, scalar range, no surrogates; violations `NOVA-LEX007`);
byte strings `b"…"`: ASCII + `\xNN` escapes only (non-ASCII →
LEX007); int-literal spelling faults → `NOVA-LEX003` (range faults
→ `NOVA-NUM001`, distinct codes); suffixes → `NOVA-LEX004`; float
spelling validated (`NOVA-LEX005`) but a well-spelled float literal
in F0 mode is rejected with proposed allocation `NOVA-NUM008`
(float outside F1 — no existing code fits; Part IV). Reserved word
as identifier → `NOVA-LEX009`; invalid UTF-8 source → `NOVA-LEX010`.

**Rationale.** The Rust lexer already implements the full token set
(`src/lexer/README.md:61-81` per s1 README) — B13 is adopting its
*behaviour* (rewritten in Nova, BS-O5) plus one honest F0 boundary:
F0 lexes floats only to diagnose them (BOOT §3.3). NUM008 exists
because NUM002 means "unrepresentable in target type", which a
well-spelled `1.5` in F0 is not.

**Rejected alternative.** (a) Seed lexer extensions ad hoc (reject
`.` after digits etc.) — third dialect of literals. (b) Emit float
values in F0 mode — SSE/strict-IEEE is F1 (OP-F); half-emitted
floats are miscompiles. (c) Reject float spelling at lex time with
LEX005 — conflates malformed with well-spelled-but-F1.

**Test/gate.** `nova-lexer` token parity over the repo `.nova`
sweep + conformance corpus (Stage 2 exit); one probe per
LEX003–010/NUM008 code; float-acceptance fixtures reserved for
Stage 7 (F1 float increment), where NUM002 replaces NUM008 per
target type.

### B14 — String interpolation (P1 Stage 2 reject; F1 Stage 7 execute)

**Decision (proposed).** F0: the lexer tokenises string parts and
holes (never literal `{`); the checker rejects *any* well-formed
hole in F0 mode with proposed allocation `NOVA-TEXT011`
(interpolation execution outside F0; Part IV) — holes are malformed
per existing codes first (empty/unmatched → `NOVA-TEXT009`; format
spec → `NOVA-TEXT007`; in char/byte literal → `NOVA-TEXT008`).
`{{`/`}}` are literal braces in both modes (legal F0 `str`).
Execution (owned `String`, `alloc`, hole effects left-to-right,
`Display` required else `NOVA-TEXT005`) lands only at Stage 7.

**Rationale.** BOOT §3.1: holes "may be lexed, must be rejected if
evaluated" — and a hole in a checked literal is always evaluated
if reached, so checker-level rejection in F0 mode is the faithful
reading. The seed's literal-`{` treatment is silently wrong vs
GRAMMAR (the `"a {x} b"` fixture); freezing *that* would canonise a
mislex. TEXT011 exists because TEXT005 means "type lacks Display"
and TEXT009 means "malformed" — neither describes a well-formed
hole in an F0 compilation.

**Rejected alternative.** (a) Seed literal treatment — wrong
answers, no diagnostic. (b) Lex holes and ignore them — silent
acceptance, BS-P5 violation. (c) Sub-parse+execute holes in F0 —
that's the Stage-7 feature arriving early without Display/layout
support (B5).

**Test/gate.** Divergence fixture `"a {x} b"` (seed vs grammar)
tracked on the known-delta allowlist until Stage 2 removes it;
`{{x}}` legal-literal fixture; TEXT007/008/009/011 probes;
Stage 7 execution fixtures (effect charges per hole, left-to-right
trace) remove TEXT011 from F0-mode use.

### B15 — `comptime`/`const` (P1, Stage 4)

**Decision (proposed).** Minimal const evaluator at Stage 4:
`const` initialisers and pure `comptime fn` calls over constants —
literals, checked arithmetic (const overflow → `NOVA-NUM007`, never
runtime trap), references to *earlier* consts (forward reference →
`NOVA-TYPE002`; cycles → proposed `NOVA-TYPE015`, Q6), calls to pure
comptime fns only (effectful op → `NOVA-EFFECT008`; runtime-place
use → Q6-mapped codes). Caps enforced exactly: fuel 1,000,000,
depth 256, ≤64 MiB/eval (SPEC-0001 Comptime) — exceedance →
`NOVA-TYPE014`. `reflect<T>`: rejected in F0 everywhere
(`NOVA-TYPE013` runtime meaning extends by proposal to "reflect
outside F1 comptime support"; flagged as a meaning-stretch to
confirm at acceptance — alternative is a TEXT/F1 allocation, Part IV
note). First consumer is literal-range diagnostics (B11), not
general comptime programs. Comptime traps unwind comptime frames
as compile errors (SC-U4), never runtime aborts.

**Rationale.** Caps and purity are already normative numbers;
B15's job is the smallest evaluator that makes them (and const
decls, channel-capacity-style consts at F1) checkable. Restricting
Stage-4 comptime to const-initialiser duty keeps the evaluator
from becoming a second interpreter with its own semantics — the
Q9 anti-MIR argument applied at compile time.

**Rejected alternative.** (a) Full comptime execution in codegen
before checker evaluator — two evaluators, divergent verdicts.
(b) Macros — SPEC: no macros v1. (c) Unbounded const-eval — fuel/
depth/alloc caps are SPEC values, widening is a SPEC/DLOG change
(BOOT §9). (d) `reflect` silently ignored — TYPE013 exists.

**Test/gate.** Const fixtures: arithmetic, earlier-const chains,
forward-ref/cycle illegal, fuel/depth/alloc exceedance probes
(pinned TYPE014), `reflect` illegal; literal-range fixtures (B11)
rely on this evaluator — BS-G1 CL-0/CL-1 slices at Stage 4.

### B16 — ABI edges: >6 args, multi-slot returns, recursion caps (P1, Stage 5a)

**Decision (proposed).** Adopt Q4 (register slots then SysV stack
args; sret aggregate returns; 128-bit register pairs). Parser
depth: nesting (blocks/expressions) capped at **256** in S1's
recursive-descent parser; exceedance → proposed allocation
`NOVA-PARSE021` (nesting depth exceeded; Part IV) emitted as a
diagnostic — never a segfault on adversarial nesting. Runtime call
recursion in compiled programs: no artificial cap (host stack
limit governs; exhaustion is host SIGSEGV, documented undefined —
not trap 101, not a diagnostic). Mutual recursion across files is
legal via Q2 two-pass resolution.

**Rationale.** >6 parameters arrive with the first real compiler
function (driver/lexer state threading); designing S1 source
around ≤6 params forever would distort every signature to dodge a
convention SysV already specifies. The parser cap 256 mirrors the
comptime depth cap's magnitude and converts an unbounded-crash
surface (compiler reading untrusted source) into a diagnostic —
the seed-crate robustness bar applies to S1-the-compiler most of
all. Honest scoping: a *runtime* stack cap cannot be enforced
without signal handling (absent from BOOT tier), so none is claimed.

**Rejected alternative.** (a) ≤6-param house rule as permanent ABI
— exports a wart into the language's practical surface.
(b) Uncapped parser recursion — segfault = GIGO failure on the
seed's own robustness terms. (c) Fake runtime depth cap via counter
+ trap 101 — invents semantics (and a new trap cause) no spec
states; also breaks legitimately deep recursion. (d) Tail-call
requirement — no spec basis.

**Test/gate.** 7/13-param fixtures crossing the register/stack
boundary (Q4); aggregate-return fixtures; nesting fixtures at
255/256/257 depth (diagnostic exactly at cap+1); cross-file mutual
recursion runs; BS-G4 byte equality subsumes emission agreement.

### B17 — ELF/memory reality (P1, Stages 1b/5c)

**Decision (proposed).** S1's ELF version (Stage 1b, before any
target program beyond hello/fib): **multi-load instance of the
existing profile** (no profile-version change — BS-E already admits
multi-load, BOOT §7): load 1 `R+X` (headers+code+rodata, base
0x400000), load 2 `RW` (`filesz` ≤ `memsz`, BSS zero-fill past
`filesz`, BS-E7/E9 zero padding), one `PT_GNU_STACK` RW (BS-E8).
Writable statics (runtime arena state) live in load 2; string
literals stay read-only in load 1. Heap: emitted runtime bump arena
over anonymous `mmap` (`PROT_READ|WRITE`, `MAP_PRIVATE|ANONYMOUS`),
growth by checked doubling, allocation failure traps 101;
`munmap` never (arena dies at exit). Normative validator remains
`tools/elf_check.py --strict`; the seed's fixed-layout
`validate_strict` is a Stage-1a replica tool only. BS-E10
self-check (run strict validator over own output, publish nothing
on failure) applies from Stage 1b.

**Rationale.** Single `R+X` whole-file layout cannot express a
writable arena cursor, let alone a heap; it was correct for
hello/fib-shaped programs and explicitly temporary. `mmap` over
`brk`: explicit failure return fits the checked-trap discipline,
sizing is exact, and ASLR of the mapping cannot enter artifacts
(pointers are runtime values, never serialised — content is what
corpus compares). Multi-load is *already conforming*, so 1b is an
emitter change, not a profile negotiation.

**Rejected alternative.** (a) Single-load forever — no writable
state. (b) All-data-in-RW (code writable too) — W^X hygiene loss,
no benefit. (c) Sections/`PT_NOTE` conveniences — BS-E4/E5 hard
errors. (d) Trusting the seed validator for general layouts — it
accepts only its own layout (false rejects conforming ELF).

**Test/gate.** Strict-validator probes: writable static mutated at
runtime, BSS reads zero, heap buffer larger than file, nonzero-
padding rejection (E020-class), corrupted-byte self-check probes
(seed's own tests ported); `UnknownHeap=0` + syscall-audit records
per artifact (BS-G3); BS-G2 strict clean for S0 itself.

### B18 — Unicode 17.0.0 XID/NFC (P1, Stage 2)

**Decision (proposed).** Adopt Q7 (single placeholder reference,
byte-equality identity, conditional measured swap to full tables,
honest UNVERIFIED labelling).

**Rationale.** See Q7. One approximation, documented deltas,
measured caps — vs three approximations or an unmeasured freeze.

**Rejected alternative.** Q7's list (seed `is_alphanumeric`,
ASCII-only, unmeasured full tables, laundered conformance claims).

**Test/gate.** Q7 identifier probes + Stage-2 token parity sweep;
BS-G5 size records; NFC-pair delta on allowlist with removing
stage named (table swap) per §7 rule 3.

### B19 — Diagnostic registry mapping (P1, Stages 2–4)

**Decision (proposed).** One mapping table, landed at Stage 0 as a
spec appendix in the acceptance DLOG, owned thereafter by
`diag.nova` constants + a checked-in conformance test. Sources map
by *trigger*, never by numeric identity:

- Legacy aliases → DIAGNOSTICS §7.4 canonicals (SV201/202/203 →
  PARSE003/004/005 as split there; E2001→PARSE006; E2002→PARSE007;
  E2003→PARSE008; E2004-class→SYNC001).
- Python-checker local strings → registry by trigger
  (`TYPE_MISMATCH`→TYPE001 unless a specific TEXT/I/A/T/EFFECT code
  wins per §3.2; `MISSING_EFFECT`→EFFECT002 generic, or
  EFFECT005/006/007/T008 when the missing atom is specific).
- Rust `LEX00x`/`SV20x` → LEX/PARSE codes per trigger table (Stage 2
  delivers one conformance probe per row).
- Seed free-text errors → mapped per trigger at the site that
  replaces them (Stages 2–4), never carried into `diag.nova` text.
- E-SCOPE-* → Q6 table. New allocations (Part IV): TEXT011, NUM008,
  PARSE021, TYPE015, BORROW007, EFFECT009, SYNC007, SYNC008 —
  each only where no existing code fits, numbers = next-free at
  acceptance.

**Rationale.** BS-G1 requires primary-code equality on pinned
fixtures; a mapping that lives in three implementations' heads
guarantees unlisted deltas. Trigger-based (not number-based)
mapping survives renumbering — which is precisely how the
registry already renumbered NOVA-E001..E007 → ERROR001..007 once.
Consolidating Q6's allocations here keeps the registry amendment a
single reviewable diff (§9 uniqueness script as its test).

**Rejected alternative.** (a) Numeric-identity mapping of `LEX00x`
— the crates' numbers were never assigned against DIAGNOSTICS;
identity mapping silently mislabels triggers. (b) Per-stage
ad-hoc tables — divergence by construction. (c) Emitting alias
spellings (SV/E2001) as primaries — §7.4: aliases resolve in
`explain`, checkers never emit them. (d) Generic TYPE001/PARSE001
everywhere — fails specificity, makes illegal fixtures
indistinguishable.

**Test/gate.** One probe fixture per mapped code; BS-G1
primary-code equality (unlisted delta FAILs); `explain` alias
resolution per code; registry §9 script green (no duplicates;
every fixture-pinned primary registered); mapping table is part of
the Q10 genesis record hashes.

### B20 — Effect enforcement + `alloc` charging (P1, Stage 4)

**Decision (proposed).** Adopt Q8's charge table wholesale;
enforcement lands at Stage 4 (seed whitelist-only and checker
partial tables are rehearsal behaviour, labelled as such). S1
source declares effects honestly from its first file; dogfood rule
from Stage 4: every `src/s1/*.nova` passes S1's own checker.

**Rationale.** See Q8. Enforcement is the point at which charges
stop being documentation: BS-G1 CL-1 fixtures pin missing-atom
verdicts, so the table must freeze before the checker that
enforces it is written (Stage 0 → Stage 4 sequencing, B3 pattern).

**Rejected alternative.** Q8's list (exact-set equality, alloc-for-
views, alloc-never, capacity-precise, panic-for-traps), plus:
enforce-then-freeze (checker tables fossilise into spec by
accident) and whitelist-only forever (declared effects become
advisory — violates inferred ⊆ declared, GRAMMAR §3.2).

**Test/gate.** Q8 charge probes; CL-1 illegal slice (EFFECT001/
002/005/006/007/008 + warning-only EFFECT003 fixture); legal
corpus zero false rejects; Stage 4 dogfood exit.

### B21 — Deterministic containers without generics (P1, Stage 1)

**Decision (proposed).** S1 source uses the §3 arena design
(s1 README): one concrete growable `Buffer` (`Bytes`+len/cap),
typed records at `i64` offsets, checked get/set helpers, absence
as `-1` sentinels/`Bool` flags (no `Option` in own source),
`while`+index iteration. Ordered structures (fn table, module
items) are sorted arrays keyed bytewise; insertion order never
depends on hash iteration (hash maps are forbidden in S1 source
and in S0's trusted path — audit-greppable), filesystem order, or
argv order (Q2 sorting first). Insertion sort + linear scan v1
(fixture sizes are compiler-corpus-sized); a merge-sort upgrade is
a later increment only if PERF-BS records force it.

**Rationale.** F0 has no `Vec<T>` (generics are F1) and stdlib
collections are `fail .Todo;` stubs — concrete arenas are not a
stylistic choice but the only expressible one. Sorted linear
structures are deterministic by construction (BS §4.3), trivially
drop-safe (one owned buffer per arena — no per-node move
choreography before move semantics freeze, B8), and auditable.
Bytewise key order equals scalar order for valid UTF-8 (TX-CONV),
so sorting needs no string machinery beyond byte compares.

**Rejected alternative.** (a) HashMap-backed tables — iteration
order leaks into emission order; BS-P7 violation by design.
(b) Recursive enum-tree ASTs as primary store — makes `?`/`defer`/
move semantics load-bearing in S1 source before B7/B9 freeze;
arena-first defers that dependency. (c) Python/Rust dict semantics
ported by analogy — host-language iteration orders are not spec.
(d) Stdlib `Vec<T>` stub usage — generic F1 surface, unusable in F0
source even where stub syntax parses.

**Test/gate.** Shuffled-argv/filesystem-order determinism (identical
SHA); sorting fixtures vs host `sorted` on byte keys (test harness,
not S1 source); source audit grep for hash-iteration constructs at
each stage exit; BS-G4 triad equality is the backstop.

### B22 — Model B runtime (F1, Stage 7)

**Decision (proposed).** Two-phase honesty: from Stage 4, S1's
parser/checker *accept and validate* `scope/spawn/select/shield/
chan` forms and charge `ThreadSpawn`/`Suspend`/`sync` (SYNC001–006
form codes; spawn outside scope → SYNC001), but execution is
registered **unsupported** in the gate report claim-for-claim
(§5.2 increment discipline) and the driver fails closed with a
`BS-*` internal-unsupported line (Q3 exit 3) — never a silent accept,
never a miscompile, never a fake `NOVA-*` verdict for legal F1
source. The Stage-7 increment emits the single-worker cooperative
scheduler (SPEC-0001 Concurrency row): no `clone`/`futex` syscalls
(BOOT §8.2 deliberate absence), spawn-order join semantics, first
undelivered child error wins.

**Rationale.** Model B is user-visible language (GRAMMAR §6), so
the front end must speak it early; the runtime is a large increment
that must not be faked early. The BS-*-not-NOVA-* distinction
matters: an illegal-verdict code would falsely pin legal F1
programs as illegal fixtures. Deterministic single-worker
scheduling is *the* SPEC choice (work-stealing rejected pending a
replay-determinism proof) and what makes fixpoint byte-equality
attainable at all for concurrent programs.

**Rejected alternative.** (a) OS threads/`clone`+`futex` — both
deliberately absent from BOOT tiers; nondeterministic scheduling
voids BS-P4. (b) Work-stealing v1 — SPEC-rejected pending proof.
(c) Parse-and-ignore (no-op spawn) — silent miscompile, the exact
failure §3.3/§5.2 forbid. (d) Rejecting Model B spellings at the
checker forever — legal F1 programs must eventually compile;
Stage 7 is where the claim becomes BS-G4-testable (CL-3).

**Test/gate.** Stage 4: form/charge fixtures (SYNC codes) +
unsupported-registry entry present. Stage 7: oracle-differential
(`src/oracle/examples/modelb.nova` → `42` class fixtures),
deterministic trace fixtures (spawn-order wins, cancellation at
checkpoints only), strace audit proving no `clone`/`futex`;
CL-3 slice joins BS-G1 only when the increment lands.

### B23 — Optimiser/MIR for `-O1/-O2` + strict FP (F1, Stage 7)

**Decision (proposed).** Adopt Q9: bootstrap claim is `-O0`-faithful
only. Python codegen's `-O1` constant folding (wraps literal
arithmetic) is a documented known-delta, permanently rejected as
semantics. Any future `-O1/-O2` (MIR or not) requires its own DLOG
with proof that checked-op semantics hold (overflow still traps
101, no reassociation — OP-F strict FP once floats exist in F1).

**Rationale.** BS-G4 includes an optimizer differential at every
level that exists; claiming levels that don't exist, or worse
inheriting wrapping folds, breaks the differential in the worst
way (silently different exit codes on overflow fixtures). S0's
single-level discipline (BOOT §4.2) is the model: trustworthy
emission first, speed as a later, separately-gated increment.

**Rejected alternative.** (a) Port Python folds — divergent
semantics (B23 current gap). (b) MIR speculative build — Q9.
(c) `-O2` via host optimiser flags on emitted asm — no assembler
stage exists in the normative path (BS-P1).

**Test/gate.** `-O0` corpus identity (BS-G1/G4 as applicable);
`-O1` divergence fixture stays on the allowlist with removing
stage = "never; folds rejected" — recorded as a *rejected*
semantics, not a pending delta (allowlist rule: an entry without a
removing stage is a spec bug; here the removing action is the
rejection DLOG itself). Future levels: differential fixtures at
each level, identical stdout/exit.

### B24 — Generics/traits/closures/`dyn`/indexed/floats/timers/stdlib (F1, Stage 7)

**Decision (proposed).** Each BOOT §3.3 item enters as one §5.2
increment in s1-README Stage-7 dependency order (interpolation
execution → generics+monomorphisation → traits/impls/assoc-types/
projections → closures → indexed types → float arithmetic →
Model B (B22) → timers/actors → `dyn`/`Erased` → stdlib promotion
replacing each `fail .Todo;` → optimiser only per Q9/B23). Until an
increment emits: parser/checker accept+diagnose the surface per
GRAMMAR/registry (coherence TYPE007, projection TYPE008/009,
bounds TYPE010, float-pattern PARSE014, etc.), execution reports
unsupported via `BS-*` (B22 pattern), and the gate report's
unsupported-registry lists it claim-for-claim. Generics
monomorphise with deterministic mangling over a *sorted*
instantiation graph (B21 discipline — no hash order). Closures
extend Q4's ABI by a separate increment DLOG (env capture layout)
before any emission. Backward invariant (§5.1): S1's *own* source
never uses any of this; widening S1-the-compiler must not widen
Source-F0.

**Rationale.** §5.2 increments are the spec's own mechanism:
legal+illegal fixtures per feature, differential vs O0 where
covered, honest unsupported states elsewhere. Monomorphisation +
sorted instantiation keeps F1 emission inside the BS-P7
determinism envelope that byte-equality fixpoint requires — a
generic runtime with hash-ordered instantiation would make BS-G4
unattainable in principle. The §5.1 invariant is the bootstrap's
load-bearing wall: the moment S1 source needs F1, the chain needs
a second seed (B1's whole cost) for zero user benefit.

**Rejected alternative.** (a) Big-bang F1 (all surface at once) —
unattributable failures, unfalsifiable claims. (b) Parser-only
acceptance presented as support (Rust CST crates are acceptance
oracles, not implementations) — silent-accept = stage failure
(s1 README B24). (c) Type-erased generic runtime — instantiation
order becomes runtime data order; determinism and layout (Q4)
both suffer. (d) Growing Source-F0 opportunistically ("just this
one closure in S1 source") — invalidates BS-G3 by construction.

**Test/gate.** Per increment: legal+illegal fixtures with pinned
verdict+primary, oracle differential where covered, unsupported-
registry entry removed only on emitted pass, fixpoint re-run per
batch (BS-G4 claimable only when Stage 6 re-runs green on the full
F0+F1 corpus, Stage 7 complete). Silence/miscompile on any row =
that increment's stage failure.

---

## Part III — BOOTSTRAP §11 standing proposals: disposition map

| BOOT §11 item | Proposal here | Where |
|---|---|---|
| 1. S0 language + pin format | Rust, single pinned toolchain | B1 |
| 2. PERF numeric ceilings | Adopt provisional as caller-supplied; BS-G5 UNVERIFIED until SPEC publishes | B1, Q7 |
| 3. F0 boundary ratification | Q1/Q2/Q5/Q7/Q8 + B13/B14 (float diag, interpolation reject, concurrency forms, §3.2 runtime) | Part I |
| 4. BOOT/USER syscall split (execve gating, no clone/futex) | Confirm as written; execve USER-only under ProcessSpawn/ProcessControl; BOOT never execve | B3, B22 (no change proposed) |
| 5. BS-G* registry + CR-9 exit reuse for gate driver | Confirm for gate driver; S1-process map differs (BS-* reasons, Q3) | Q3 |
| 6. Fixpoint record home | Sibling chain, cross-referenced by head | Q10 |
| 7. SPEC-0001 Bootstrap-row wording (O0 C seed) | Clarifying append-only DLOG; BOOT §1 reading governs BOOTSTRAP meanwhile | B1 |
| 8. Seed size caps; S1 surface budget | Caps provisional, measured at freeze; no S1 cap in v1 (growth gate-visible) | Q7, B1 |

## Part IV — Consolidated proposed registry allocations

All numbers are *next-free at acceptance* (DIAGNOSTICS §9
append-only rule); families/triggers are the proposal, numbers
follow if the registry is unchanged.

| Proposed code | Trigger | Replaces / alias |
|---|---|---|
| `NOVA-BORROW007` | control exit from a `defer` body (return/fail/break/continue/`?` targeting outside) | E-SCOPE-003 |
| `NOVA-TYPE015` | cyclic definition: `use` cycle, global init cycle | E-SCOPE-011 (+ Q2) |
| `NOVA-EFFECT009` | non-startup-safe effect in a global initializer | E-SCOPE-012 |
| `NOVA-SYNC007` | scope-join error has no delivery channel | E-SCOPE-013 |
| `NOVA-SYNC008` | control crosses a task (`spawn`) boundary | E-SCOPE-014 |
| `NOVA-TEXT011` | well-formed interpolation hole executed in F0 mode | B14 |
| `NOVA-NUM008` | float literal in F0 mode (well-spelled) | B13 |
| `NOVA-PARSE021` | parser nesting depth exceeded (256) | B16 |

Note on `NOVA-TYPE013` (`reflect`): B15 stretches its trigger to
cover F0-mode `reflect` generally. If acceptance prefers not to
stretch, allocate the next free TYPE number for "reflect outside
F1 comptime" instead — decide in the acceptance DLOG, fixture
either way.

Verification for the whole package: DIAGNOSTICS §9 script (unique
rows; all fixture-pinned primaries registered) with row count
136 → 144 at current state.

## Part V — Acceptance checklist (what "Accepted" would require)

No item below is done by this file. Acceptance is a single
append-only DLOG entry (or a short ordered set) that:

1. Signs the conformance manifest; BS-G0 PASS in the same run;
   genesis sibling-chain record created (Q10/B1).
2. Amends BOOT F0 effect list (+FsCreate/FsDelete for `publish_file`,
   Q1/Q8) and confirms §8 syscall split + size caps/provisional
   PERF posture (B1).
3. Amends DIAGNOSTICS.md with Part IV allocations + Q6 mapping +
   §7.4 alias lines for E-SCOPE-*; registry script green.
4. Clarifies SPEC-0001 Bootstrap row (O0 oracle reading, B1) and
   text.md "(effect panic)" phrasing (Q8) — append-only.
5. Lands the §7 harness + `src/s1/tests/` fixture layout with the
   known-delta allowlist (each entry: fixture, both behaviours,
   removing stage) — tooling, not S1 source, excluded from the
   signed source list.
6. Runs the Q8 panic falsifier audit (legal corpus grep) and the
   Q7 size measurement on the first full-F0 seed candidate.

Until 1–6 are recorded, correct reporting is: *proposed freeze,
rehearsals labelled, no gate PASS for any artifact that does not
exist* (BOOTSTRAP §6 preamble; s1 README honesty rules). Any later
change to F0, layout, ABI, charges, or this DLOG's accepted text
restarts the chain at BS-G1 (BS-P3/§3.4) — there is no F0.5.

*End of proposal. Proposed — NOT Accepted.*

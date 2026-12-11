# Nova Bootstrap — O0 → S0 → S1 → Fixpoint (planned roadmap, text-only section, v1; zero generations produced — UNVERIFIED)

Status: section text for SPEC-0001 synthesis. Cites SPEC-0001 (Bootstrap row:
direct deterministic ELF only v0/v1 **as a planned target, not achieved**:
O0 transient seed → S0 ELF seed frozen
subset F0 → S1 self-hosted → target fixpoint S1==S2==S3 SHA256 (planned, not
achieved; no S0/S1 generation exists today, REVIEW P-09), x86-64 Linux static,
no interp/dynamic/build-id, LLVM rejected as normative artifact;
Conformance levels CL-0..CL-3 and Gate0; Effects, Numerics, Unicode,
Ownership, Comptime, Keywords, Stdlib, and Performance rows),
`spec/GRAMMAR.md` (canonical surface syntax: §2 lexical, §3.2 closed effect
atoms, §3.3 angle generics, §4 `;` termination SV201/SV202/SV203, §5–§5.1
expressions and `match`, §6 Model B concurrency, §8 semantic constraints,
§9 rejected forms), `spec/CONFORMANCE.md` (CR-2 manifest, CR-3 signing chain,
CR-9 gates and exit codes), `spec/SPEC-ALLOCATORS.md` (AL-A `UnknownHeap=0`
audit), `spec/optimizer.md` (OP-0.2 determinism, OP-F strict-FP contract),
and `spec/DIAGNOSTICS.md` (registry discipline). This section does NOT
restate their values divergently. Local IDs `BS-*` (`BS-F` frozen subset,
`BS-G` gates, `BS-E` ELF profile, `BS-S` syscalls, `BS-B` budgets, `BS-T`
Thompson risks, `BS-M` mitigations); gate-failure codes `BS-E0xx`-style
identifiers below are build-driver codes, not `NOVA-*` user diagnostics
(bootstrap rejection of a compiler artifact is never attributed to the
user program; cf. optimizer `OP-M5`/`NOVA-O006` precedent for internal
errors). Surface spellings for driver flags are provisional; stage order,
freeze rule, ELF rules, whitelist membership, verdicts, and hash
comparisons are normative regardless of spelling. This document contains
no implementation.

Current-state honesty: there is no Nova compiler in this repo yet
(`spec/CONFORMANCE.md` status note). What exists today is the O0 oracle
stage (§2), the conformance runner, and ELF profile tooling
(`tools/elf_check.py`, `tools/elf_emitter.py`). S0 and S1 below are
specified future artifacts; no gate in §7 may be reported PASS for an
artifact that does not exist.

## 0. Principles (`BS-P*`)

- BS-P1 Direct ELF only. Every bootstrap artifact (S0, S1, S2, S3) and
  every program any of them emits MUST be a hand-emitted deterministic
  static x86-64 Linux ELF satisfying the strict profile in §7
  (BS-E). No interpreter (`PT_INTERP`), no dynamic linking
  (`PT_DYNAMIC`), no GNU build-id note, no section headers in the
  canonical layout. LLVM is rejected in the normative path
  (SPEC-0001 Bootstrap row): LLVM output may be used offline for
  differential testing only and MUST NOT be a bootstrap artifact,
  a fixpoint input, or a published binary at any stage.
- BS-P2 Stages are distinct artifacts with distinct trust. O0 is an
  oracle, not a compiler (§2). S0 is the only seed compiler (§4).
  S1 is the first self-hosted compiler (§5). Promotion requires every
  gate in §6 to PASS for that transition; a later stage never
  retroactively validates an earlier one.
- BS-P3 Frozen subset, then freeze. S0 accepts exactly the frozen
  subset F0 (§3) and rejects everything else fail-closed. F0 changes
  only by DLOG entry (§11) followed by a full rebuild of the chain
  and a fresh fixpoint. There is no "F0 plus a quiet extension".
- BS-P4 Fixpoint is byte equality. The bootstrap is complete for a
  given source tree iff S1, S2, and S3 (§5.3) are pairwise
  byte-identical (SHA-256 equal) and each passes the strict ELF
  profile, the syscall audit, and the corpus verdicts. Hash equality
  over anything less than the full ELF bytes does not count.
- BS-P5 Fail closed everywhere. Absent artifact, absent hash, absent
  signature, absent audit counter, timeout, or non-whitelisted syscall
  is a FAIL, never a default PASS (allocator AL-A4 precedent;
  conformance CR-3 precedent). `UnknownHeap sites=0 bytes=0`
  (SPEC-0001 Performance row, AL-A2/AL-A3) MUST hold for every S1+
  build artifact audit; absence of the audit record is a failure,
  not zero.
- BS-P6 Smallest trusted base wins. Thompson mitigations (§10) are
  sized to the seed: minimize S0 source, minimize S0's syscall
  surface, keep the ELF emitter auditable byte-by-byte, and never
  widen the trusted path (extra host toolchains, linkers, loaders)
  without a DLOG entry recording the added trust.
- BS-P7 Reproducibility is a property of inputs, not hosts. Same
  source bytes + same target (REF-1 class, §8) + same stage options
  MUST produce byte-identical artifacts and byte-identical gate
  reports on any conforming host (optimizer OP-0.2 discipline:
  no timestamps, host paths, hash-iteration order, or wall-clock
  values in artifacts). Variance that cannot be eliminated is a
  gate failure to investigate, not a tolerance to absorb.

## 1. Stage model

| Stage | Artifact | Written in | Compiled / produced by | Emits | Trusted as |
|---|---|---|---|---|---|
| O0 | Oracle stage: interpreter + checker skeleton + Rust lexer/parser prototypes + conformance runner | Python / Rust (prototypes) | Host Python/Rust toolchains (untrusted build convenience) | Verdicts, goldens, diagnostics (reference behavior only) | Semantic reference via differential testing only; never a shipped compiler, never a fixpoint member |
| S0 | Seed compiler | Exactly one of C or Rust (§4.1), chosen by DLOG before freeze | Pinned host toolchain for that one language (recorded in the signed record, §6 BS-G6) | Strict-profile ELF for F0 programs only | Bootstrap root: smallest trusted compiler binary |
| S1 | Self-hosted compiler v1 | Nova F0 source (the subset S0 accepts) | S0 | Strict-profile ELF for full GRAMMAR v1 programs (F1) | First self-hosted compiler |
| S2 | S1 rebuilt by S1 | Same Nova source bytes as S1 | S1 | Same as S1 | Fixpoint generation 2 |
| S3 | S1 rebuilt by S2 | Same Nova source bytes as S1 | S2 | Same as S1 | Fixpoint generation 3 (confirmation) |

Stage order is fixed: O0 → S0 → S1 → S2 → S3. No stage may be skipped,
merged, or substituted (in particular no LLVM stage, no host-linker
stage; SPEC-0001 Bootstrap row):
the only permitted producers of a normative ELF byte stream are the
direct ELF emitters inside S0 and S1 themselves (BS-E). Reading of the
SPEC-0001 Bootstrap row ("O0 transient C seed → S0 ELF seed"): O0 in
that row covers the transient prototype work; this section defines
O0 normatively as the oracle stage (§2) whose reference behavior S0
and S1 must match differentially on F0/F1 corpora. Any residual
wording conflict is a DLOG proposal (§11), not a license to diverge.

## 2. O0 — oracle stage (reference, transient)

- BS-O1 Role. O0 is the executable reference for later stages:
  the Python tree-walk interpreter (`src/oracle/`), the Python
  checker skeleton (`src/checker/`), the Rust lexer (`src/lexer/`)
  and Rust CST parser (`src/parser/`), plus the conformance runner
  (`src/nova_conformance/`, `spec/CONFORMANCE.md`). Its job is to
  pin verdicts (legal/illegal/panic), primary diagnostic codes,
  trap behavior (exit 101; SPEC-0001 Numerics/Errors rows), and
  golden stdout before any seed compiler exists. O0 components
  DISCARd or leniently accept items a real checker rejects (oracle
  README non-goals; checker/README subset notes); where O0 is
  lenient, the corpus header verdict plus GRAMMAR/SPEC-0001 — not
  O0 leniency — is normative, and the differential gate (BS-G1)
  records the known deltas explicitly instead of papering over
  them.
- BS-O2 Non-goals. O0 MUST NOT be presented as a compiler, MUST NOT
  emit normative ELF artifacts, and MUST NOT participate in the
  fixpoint. The existing `tools/elf_emitter.py` (write-and-exit
  demonstrator) and `tools/elf_check.py` (profile validator) are
  profile tooling, not S0: a two-syscall emitter proves the ELF
  shape is emittable by hand; it compiles no Nova source and
  satisfies no BS-G3 condition.
- BS-O3 Semantics O0 already pins (normative targets for S0/S1):
  checked `i64` arithmetic with traps exit 101 and never wrap
  (SPEC-0001 Numerics; GRAMMAR §5 note), left-to-right evaluation
  with `&&`/`||` short-circuit, `;` termination as a parse concern
  (GRAMMAR §4, SV201/SV202/SV203 — never a checker diagnostic),
  closed effect atoms with inferred ⊆ declared (GRAMMAR §3.2),
  and the conformance candidate protocol (CR-4/CR-5) through
  which O0, S0, and S1 are all driven identically.
- BS-O4 Oracle limits that S0 must exceed, explicitly: O0's subset
  omits interpolation holes, `Result`/`?`/`fail` execution,
  `match`, collections, closures, floats, `scope`/`spawn`
  execution, and general effect/borrow enforcement. Each omission
  is closed by F0 (§3) or F1 (§5.2) before the corresponding gate
  may PASS; an O0 "unsupported" outcome is never evidence about
  a full-grammar program.
- BS-O5 Retirement. When BS-G4 (fixpoint) first PASSes, O0 is
  retired to differential-oracle duty only. O0 code MUST NOT be
  copied into S0's trusted path or S1's source tree as compiler
  implementation; ports are rewrites judged by corpus verdicts,
  not by code identity.

## 3. Frozen subset F0 (`BS-F*`)

F0 is the complete input language of S0 and therefore the complete
implementation language available for writing S1's source. F0 is a
strict subset of GRAMMAR v1: every F0 program is a legal GRAMMAR v1
program, and every GRAMMAR spelling rule (braces mandatory, `;`
after simple statements only, angle generics where generics appear,
trailing `!{...}` effects, leading-dot constructors, Model B
concurrency spellings where used) applies unchanged. Constructs
outside F0 MUST be rejected by S0 with a bootstrap rejection naming
the missing F0 feature — never silently miscompiled, never
partially accepted. F0 membership below cites GRAMMAR sections;
where GRAMMAR later evolves, F0 evolution is a DLOG event (BS-P3).

### 3.1 In F0

| Area | F0 includes | Anchor |
|---|---|---|
| Lexical | Comments (line + non-nested block), XID/NFC identifiers ≤ 255 bytes, Unicode 17.0.0 pin with BOM strip, integer literals (decimal/`0x`/`0o`/`0b` lowercase, `_` between digits only, no suffixes), char/string/byte-string literals with GRAMMAR escapes; string interpolation holes excluded from F0 execution (may be lexed, must be rejected if evaluated) | GRAMMAR §2; SPEC-0001 Unicode/Numerics |
| Declarations | `pub` module-boundary visibility only; `use ...;`; non-generic `fn` (including `comptime` qualifier only as const-folded pure calls, §3.2); `struct` with named fields; `enum` with leading-dot variants; `type` alias; `const ... : T = ...;`; single module per compilation unit plus explicit `use` file list (no recursive directory discovery) | GRAMMAR §3, §3.4 |
| Types | Builtin integers `i8 i16 i32 i64 i128 u8 u16 u32 u64 u128` (no `isize`/`usize`), `Bool`, `Unit`, `char`, `str` borrowed view, owned `String`/`Bytes` minimal surface needed for compiler I/O (§3.2), tuples, `&T`/`&mut T` (no lifetime syntax anywhere), `Result<T,E>` + `Ok`/`Err` + postfix `?` + `fail e;`, function types excluded (no first-class functions in F0) | GRAMMAR §2.3, §3.3, §5 |
| Statements | Blocks with mandatory braces; `let`/`let mut` with patterns per §3.2; assignment and compound assignment; `if`/`else`, `while`, `for ... in`, `return`, `break`, `continue`, `defer expr` and `defer {}` (unified LIFO drop+`defer` per scope); `;` rules SV201/SV202/SV203 enforced as parse errors | GRAMMAR §4; SPEC-0001 Ownership |
| Expressions | Precedence chain of GRAMMAR §5 for the included operators; calls to named functions; field access; index/slice on compiler-owned byte/text buffers with checked bounds (trap exit 101); list literals over `u8` for byte buffers; struct literals; `match` with `.Ctor(..)` patterns, `\|` alternatives, `when` guards, `@` binds, `fail e` arms, exhaustiveness witness errors; no float patterns (GRAMMAR §5.1 has none) | GRAMMAR §5, §5.1 |
| Effects | Trailing `!{...}` only, closed GRAMMAR §3.2 atom set; F0 programs may declare only `alloc`, `panic`, `sync`, `log`, `Suspend` (checker-charged where applicable), `IoRead`, `IoWrite`, `FsRead`, `FsWrite`, `FsMetadata`; subset rule inferred ⊆ declared | GRAMMAR §3.2; SPEC-0001 Effects (GRAMMAR §3.2 resolves the retained-atom list: `Suspend`, not `async`) |
| Numerics | Checked arithmetic everywhere in F0 (overflow/div0/bad shift trap exit 101, never wrap; explicit `checked_`/`wrapping_`/`saturating_` forms are F1 stdlib surface, §5.2); literal range errors are compile errors; unconstrained integer default `i64` | SPEC-0001 Numerics; GRAMMAR §2.3 |
| Concurrency | None executed: single-threaded deterministic compilation. `scope`/`spawn`/`select`/`shield`/`chan` spellings MUST be rejected by S0 as outside F0 (with the §6 diagnostic discipline), not ignored | GRAMMAR §6 (F1 surface) |
| Comptime | Constant evaluation only for `const` declarations and channel-capacity-style const parameters if they appear in F1-bound sources; fuel/depth/alloc caps unchanged (SPEC-0001 Comptime: fuel 1,000,000, depth 256, ≤64MiB/eval). `reflect<T>` rejected in F0 runtime code | SPEC-0001 Comptime |

### 3.2 Minimal runtime surface F0 depends on

S0's emitted F0 programs link only this runtime surface, all of it
inside the emitted ELF (no dynamic anything, BS-E): bump/arena-free
explicit buffer ownership sufficient for lexer/parser/checker/
emitter state (every allocation site domain-classified per
ALLOCATORS AL-D/AL-A even in F0 binaries; `UnknownHeap=0` audits
apply to S1+ builds, and F0 corpus programs run under O0/S0 are
audited where the harness pins them); UTF-8 validation and scalar
iteration for `str`/`String` (text.md TX-CHAR/TX-OWN/TX-LEN
semantics: `len` counts bytes, slicing on scalar boundaries);
checked integer helpers for the trap paths; file read/write and
stdout/stderr write via the BOOT syscall tier (§8); process exit
with codes 0 (success), 101 (trap/panic), and compiler-rejection
exit 1 with `BS-*` reasoning on stderr (driver-level, distinct
from user-program trap 101). No FFI (`extern`/raw pointers do not
exist in v1; SPEC-0001 Stdlib row), no threads, no sockets, no
process spawn inside F0 programs.

### 3.3 Outside F0 (deferred to F1 / S1)

Generics with bounds and projections (`<T as Trait<Args>>::Assoc`
shorthand rules, GRAMMAR §3.3), trait/impl declarations beyond
none, associated-type machinery, closures and trailing closures,
`dyn Trait`/`Erased` erasure and casts (dynamic.md DY-*),
indexed-type generality beyond F0 buffers (`Array[T,N]`/
`Tensor[T,S]`/`Bytes[N]` full IX-* surface, indexed.md),
floating-point arithmetic (`f16` storage-only and strict-IEEE
`f32`/`f64` rules apply in F1; F0 lexes float literals only to
diagnose them), full stdlib module set (SPEC-0001 Stdlib row:
core/collections/text/numeric/error/hash/random/time/fs/process/
env/net/console/test/log — F0 uses only the §3.2 slice), Model B
concurrency execution (GRAMMAR §6: `scope{}`, `spawn { block }`,
`Handle<T>.join() !{Suspend}`, bounded `chan<T>(capacity: N>0
const)`, fair `select`, `shield{}`), timers/deadlines (timers.md
TC-*), actors/parallel constructs, and string-interpolation
execution. S1's parser/checker MUST accept and diagnose these per
GRAMMAR even where S1's codegen passes them through untouched in
early revisions; "not yet implemented" is a gate-visible state
(§6), never a silent accept.

### 3.4 Freeze rule

Freezing F0 means: the §3.1/§3.2/§3.3 lists, the S0 source tree,
the pinned S0 toolchain identity (BS-G6), and the F0 corpus
manifest head (CR-3 chain) are recorded together in the signed
bootstrap record. Any change to any of them invalidates every
downstream PASS and restarts the chain at BS-G1. F0 expansion
after S1 exists is exactly the F1 step (§5.2); there is no F0.5.

## 4. S0 — seed compiler (`BS-S0*`)

### 4.1 Language and toolchain pin

- BS-S0A Exactly one implementation language, C xor Rust, chosen by
  DLOG before freeze and recorded in the signed record. The other
  language MUST NOT appear anywhere in S0's trusted build path
  (no mixed build, no "C emitter linked from Rust"): two host
  toolchains double the Thompson surface for zero bootstrap gain.
  (Existing O0 Rust lexer/parser prototypes may inform the Rust
  choice as design input; they do not thereby become S0 code,
  BS-O5.)
- BS-S0B The host toolchain (compiler name + exact version +
  deterministic flag set) is pinned in the signed record. Builds
  use no network, no package downloads beyond the pinned toolchain,
  no absolute host paths in artifacts (BS-P7), and locale/timezone-
  independent behavior. A toolchain change is a refreeze event.
- BS-S0C Size budget (Thompson surface control, BS-B3 in §9):
  S0 trusted source and binary are capped; exceeding the cap is a
  BS-G5 FAIL requiring either a size reduction or a DLOG-recorded
  cap increase with audit rationale. Generated code does not count
  toward the source cap; handwritten seed code does.

### 4.2 Function

S0 MUST: lex and parse F0 source per GRAMMAR (including SV201/
SV202/SV203 as parse errors and E2001–E2003-class migration
diagnostics for `async`/`await`/`Task` spellings where the front
end encounters them, GRAMMAR §9); check F0 types, `Result`
must-use discipline (NOVA-E001..E007 family as renumbered by
DIAGNOSTICS.md ERROR family), closed-set effect subsetting, and
lexical borrow rules (region inference invisible; no lifetime
syntax); lower checked operations with trap paths (exit 101);
emit strict-profile ELF directly (BS-E) with no assembler/linker/
loader stage and no LLVM anywhere in the path; self-check every
emitted artifact against the strict profile before reporting
success (fail-closed: a self-check failure aborts the build and
publishes nothing). S0 runs at exactly one optimization level —
its own faithful `-O0`-equivalent (optimizer §2.1: MIR-verified,
no transforms beyond checker-folded constants) — because the seed's
job is trustworthy emission, not speed; S0 MUST NOT grow inline/
vectorize passes (optimizer OP-L budgets are S1 surface).

### 4.3 Determinism inside S0

Every iteration is over sorted IDs (module path, item, block,
instruction; optimizer OP-M2 discipline applied at seed scale);
hash-map iteration order, filesystem enumeration order, and
environment variables MUST NOT influence output bytes. The file
list is explicit (driver argument), sorted before use, and its
hashes are recorded in the build record. Rebuilding S0 from the
same source on the same pinned toolchain MUST reproduce the S0
binary byte-for-byte, or BS-G2 FAILs as a reproducibility defect
in the seed itself.

## 5. S1 — self-hosted compiler (`BS-S1*`)

### 5.1 Source constraint

S1's source is Nova source in F0 (§3) only. This is the bootstrap
invariant that makes S0 sufficient: if S1's source needed a
construct S0 rejects, the chain would need a second seed. S1
source files are individually listed in the signed record with
SHA-256 per file; editing any of them restarts BS-G3.

### 5.2 Language S1 accepts (F1)

S1 MUST accept full GRAMMAR v1 (F1 = GRAMMAR v1 surface plus the
slice specs that cite it: allocator domains/modes, indexed types,
timers, dynamic erasure boundary, optimizer levels `-O0`/`-O1`/
`-O2` with OP-F strict-FP) and MUST emit strict-profile ELF for
F1 programs with the same self-check duty as BS-S0. F1 features
enter S1 in corpus-gated increments (each increment: legal +
illegal fixtures with verdict + primary code pinned per Gate0,
differential vs O0 where O0 covers the feature, honest
"unsupported-but-diagnosed" states registered in the gate report
where not yet emitted). S1 MUST NOT accept any spelling GRAMMAR
§9 rejects; migration diagnostics E2001–E2003 and the §8 semantic
constraints (spawn outside `scope{}`, unbounded `chan`, `Result`
discard, non-exhaustive `match`, effect escape) are S1 verdicts,
checked identically in S2/S3.

### 5.3 Generations and fixpoint procedure

Let `src(S1)` be the signed F0 source list. Then, exactly:

1. S1_bin := S0(src(S1)) — BS-G3 build.
2. S2_bin := S1_bin(src(S1)) — S1 compiles its own source. (S1
   compiling F0 source with an F1 compiler is expected; S1 MUST
   accept F0 as a subset without special-casing.)
3. S3_bin := S2_bin(src(S1)) — confirmation generation.

Fixpoint PASS (BS-G4) iff SHA-256(S1_bin) == SHA-256(S2_bin) ==
SHA-256(S3_bin), all three pass strict ELF validation, all three
produce identical verdicts/stdout/exit codes on the full corpus
(F0 + F1 fixtures at their pinned CLs, disguise variants CR-7
invariant), and the syscall audit (§8) is clean for all three.
Equality of two generations is NOT a fixpoint (self-confirmation
by a single buggy emitter is exactly the failure BS-P4/BS-T1
guard against); three generations with the middle one produced
by a self-hosted binary is the minimum. Any source, toolchain,
or flag change after a PASS restarts from step 1.

## 6. Gates (`BS-G*`)

Driver exit discipline mirrors conformance CR-9 (0 pass, 1 gate
failure, 2 corpus/manifest invalid, 3 signing failure, 4 usage/IO;
mixed failures resolve 2 > 3 > 1 > 0). Every gate is fail-closed
and reports deterministic text lines (no timestamps/durations in
the report body; durations live only in budget records, §9). A
stage transition requires all lower gates PASS on the artifacts
being promoted; gate reports join the signed record (CR-3 chain
style: hash-chained, signature required for promotion).

| Gate | Transition guarded | Pass condition (all conjuncts) | On FAIL |
|---|---|---|---|
| BS-G0 Corpus | any | Conformance `corpus` + `count` + `signed` + `disguise` PASS (CR-9): manifest chain verifies, legal ≥ 50 and illegal ≥ 50, signature valid, disguise variants listed (and invariant where a candidate has run). F0 corpus subset separately counted and pinned for differential use | Abort; fix corpus, never waive counts |
| BS-G1 O0 differential | O0 → S0 | For every F0 corpus entry: S0 verdict == O0/manifest verdict, primary code equal where pinned, run-stage stdout (CR-8 normalized) and exit code (0 / 101) equal, disguise variants invariant. Known O0-leniency deltas (BS-O1) enumerated in the report; an unlisted delta FAILs | Abort; S0 is wrong until proven aligned or corpus is corrected by DLOG |
| BS-G2 S0 integrity | S0 freeze | S0 binary passes strict ELF validation; S0 source audit recorded (BS-G6); S0 rebuild-from-source byte-identical (BS-S0/§4.3); pinned toolchain identity recorded; S0 rejects every non-F0 probe fixture (one per §3.3 bullet) and every GRAMMAR §9 rejected form it encounters | Abort; no freeze, no S1 build |
| BS-G3 S1 build | S0 → S1 | S0(src(S1)) succeeds; S1_bin strict-ELF clean; syscall audit clean (§8 BOOT tier); `UnknownHeap=0` audit record present and zero; S1 passes F0 corpus with verdicts identical to BS-G1; S1's F1 support state (§5.2 increments) matches the gate report claim-for-claim | Abort; S1 not promoted, S0 retained as latest trusted artifact |
| BS-G4 Fixpoint | S1 → S2 → S3 | §5.3 procedure completes with three-way SHA-256 equality, per-generation strict ELF + syscall + corpus equality. Includes optimizer differential: identical stdout/exit at `-O0`/`-O1`/`-O2` for legal fixtures (optimizer T1) | Abort promotion; diagnose first divergence by generation, never average or vote |
| BS-G5 Budget | every promotion | All §9 PERF-BS ceilings held (p95 nearest-rank per bench harness, worst sample also ≤ ceiling — a passing p95 never hides a slow tail), step/fuel caps held, seed size caps held, comptime caps held (SPEC-0001 Comptime) | Abort promotion; performance defect, not a waiver candidate |
| BS-G6 Thompson audit | S0 freeze + every fixpoint | Diverse double-compilation (§10 BS-M2) agrees; independent-host rebuild (§10 BS-M3) agrees byte-for-byte; signed record complete (source hashes, toolchain pin, gate reports, budget records, ELF validator version, syscall audit digest). Signature verification failure is exit 3 | Abort; trust claim withdrawn until audit re-passes |

Promotion rule: the artifact produced at a transition is trusted
only to the depth of gates PASSed on it. In particular S1_bin is
never trusted to judge its own BS-G3 PASS — S0 and the corpus do.

## 7. ELF profile (`BS-E*`, normative)

Applies to S0, S1, S2, S3, and every program they emit. The
normative validator is `tools/elf_check.py --strict` (hard rules
always errors; strict tier errors on canonical-layout violations).
A conforming artifact MUST satisfy all of:

| # | Rule | Value / constraint |
|---|---|---|
| BS-E1 | Identity | Magic `7F 45 4C 46`; `EI_CLASS`=ELFCLASS64 (2); `EI_DATA`=ELFDATA2LSB (1); `EI_VERSION`=EV_CURRENT (1); `EI_OSABI`=SYSV (0); `EI_ABIVERSION`=0; `EI_PAD` all zero; `e_ehsize`=64; `e_phentsize`=56; `e_version`=EV_CURRENT; `e_flags`=0 |
| BS-E2 | Type/machine | `e_type`=ET_EXEC (2) — no ET_DYN/PIE; `e_machine`=EM_X86_64 (62). x86-64 Linux REF-1 only |
| BS-E3 | Layout | `e_phoff`=64 (phdrs immediately after ELF header); no extended numbering (`e_phnum` ≠ PN_XNUM, `e_shstrndx` ≠ SHN_XINDEX) |
| BS-E4 | Sections | None: `e_shoff`=0, `e_shnum`=0, `e_shentsize` ∈ {0, 64}. Section headers are a strict-mode error, not a style preference |
| BS-E5 | Program headers | Only PT_LOAD and PT_GNU_STACK permitted. PT_INTERP, PT_DYNAMIC, PT_NOTE (including any GNU build-id note) are hard errors at every tier |
| BS-E6 | Image base | Implied base exactly 0x400000; no PT_LOAD below base; entry point inside an executable PT_LOAD file range; at least one executable PT_LOAD exists |
| BS-E7 | Loads | `p_align`=0x1000 (strict tier); `p_paddr`==`p_vaddr`; `p_vaddr`/`p_offset` congruent mod `p_align`; `filesz ≤ memsz`; ranges within file; virtual ranges non-overlapping, non-wrapping, in ascending `p_vaddr` order; flags subset of {R, W, X} |
| BS-E8 | Stack | PT_GNU_STACK non-executable (RW), `filesz`=0, `memsz`=0 — exactly one, or an absent GNU_STACK only if the validator's strict tier accepts the host default; executable-stack requests are errors |
| BS-E9 | Deterministic padding | Every file byte is accounted for (headers, phdr table, PT_LOAD contents); every padding/gap byte is zero. Nonzero padding (validator E020) means the emitter leaked host memory or uninitialized state into the artifact: hard fail |
| BS-E10 | Self-check | Emitter MUST run the strict validator over its own output before returning success and MUST publish nothing on failure (BS-S0/§4.2 duty applies to S1 identically) |

Multi-LOAD and single-LOAD layouts are both conforming iff BS-E1–
BS-E10 hold (the `tools/elf_emitter.py` single-R+X-LOAD whole-file
layout is one conforming instance, not a mandated shape). Any
future relaxation (sections admitted, notes admitted, different
base) is a profile-version change requiring DLOG + validator
version bump + full refixpoint; artifacts from different profile
versions MUST NOT be hash-compared as a fixpoint.

## 8. Syscall whitelist (`BS-S*`, normative)

x86-64 Linux syscall numbers only. Two tiers exist because the
compiler process and the compiled program have different needs:
the compiler emits code that performs effects; it does not
perform them itself. Effect atoms map to the USER tier exactly as
the language declares them (GRAMMAR §3.2 closed set; inferred ⊆
declared): a program whose declared set excludes an atom MUST NOT
execute the syscalls gated by that atom, and the syscall audit
(BS-G3/BS-G4) enforces this by observation, not by trust in the
emitter.

### 8.1 BOOT tier (compiler processes S0/S1/S2/S3 plus gate drivers)

| Nr | Syscall | Purpose |
|---|---|---|
| 0 | read | Source/corpus input |
| 1 | write | Stdout/stderr reports; artifact file bytes |
| 3 | close | Descriptor hygiene |
| 5 | fstat | Input metadata (size checks) |
| 8 | lseek | Input positioning / output sizing |
| 9 | mmap | Compiler working buffers (also user-tier `alloc`) |
| 10 | mprotect | Guard pages / sealed regions where used |
| 11 | munmap | Buffer release |
| 12 | brk | Heap growth (`alloc` backing) |
| 35 | nanosleep | Timer/watchdog waits in F1 runtime harnesses only; gated by `ClockRead`/`Suspend` declarations |
| 60 | exit | Success/compile-rejection termination paths per §3.2 exit discipline (driver level) |
| 217 | getdents64 | Directory listing for explicit file-list drivers (sorted immediately; enumeration order never reaches artifacts, §4.3) |
| 228 | clock_gettime | `ClockRead`: budget measurement and monotonic timers. Measured values MUST NOT enter artifacts or gate verdict logic except BS-G5 budget comparison |
| 231 | exit_group | Program termination after traps/cleanup joins (user programs); compiler-driver termination symmetric to 60 |
| 257 | openat | Source read, artifact write (output via temp + rename, CR/NVIF publish discipline) |
| 262 | newfstatat | Path metadata (`FsMetadata`) |
| 263 | unlinkat | Temp-file cleanup (`FsDelete`) |
| 264 | renameat | Atomic artifact/record publish (rename is the commit point) |
| 318 | getrandom | `RandomRead` where a seeded/test mode requires it; bootstrap builds run with recorded fixed seeds — entropy self-seeding in a compiler process is a BS-G6 finding |

### 8.2 USER tier additions (emitted programs only, effect-gated)

| Nr | Syscall | Gating effect(s) |
|---|---|---|
| 41 | socket | `NetConnect`/`NetListen` |
| 42 | connect | `NetConnect` |
| 43 | accept | `NetListen` |
| 44 | sendto / 45 recvfrom | `NetSend` / `NetRecv` |
| 48 | shutdown | `NetSend`/`NetRecv` teardown |
| 49 | bind | `NetListen` |
| 50 | listen | `NetListen` |
| 54 | setsockopt | `NetConnect`/`NetListen` (option setting only; no new authority) |
| 59 | execve | `ProcessSpawn`/`ProcessControl` only. The BOOT tier NEVER includes execve-family calls: compilation must not spawn subprocesses whose behavior the gates cannot observe |

Deliberately absent from both tiers in v1: `clone`/`clone3`,
`fork`/`vfork`, and `futex` — SPEC-0001 Concurrency mandates a
deterministic single-worker cooperative scheduler in v1
(work-stealing rejected precisely because it breaks
fixpoint/replay), so `ThreadSpawn` is cooperative task creation
inside `scope{}`, not OS threads; no OS-thread syscall is needed
or permitted. OS-level process creation beyond the gated
`execve` above is out of v1 USER surface.

### 8.3 Never whitelisted v1

`ptrace`, `init_module`/`delete_module`, `mount`/`umount2`,
`kexec_load`, `io_uring_setup` and friends, `personality`,
`modify_ldt`, `setns`/`unshare`, `open_by_handle_at`,
`name_to_handle_at`, `bpf`, `perf_event_open`, checkpoint/restore
syscalls, and any syscall number not listed in §8.1/§8.2. The
audit method is observation: bootstrap builds run under tracing
(`strace`-class) and target enforcement (seccomp-class filter
generated from this table); a single unlisted syscall number in
any generation FAILs BS-G3/BS-G4 and the artifact is not promoted.
Kernel/config variance that renumbers or removes a listed call is
a REF-1 definition change (DLOG), not a whitelist edit by stealth.

## 9. Time and resource budgets (`BS-B*`, provisional ceilings on REF-1 — spec ceilings unpublished, so UNVERIFIED)

Budgets are ceilings on REF-1 (x86-64 Linux, 128-bit SSE2-class
baseline; optimizer §6, bench harness REF-1 target), cited by PERF
budget ID and never as bare numbers without one (SPEC-0001
Performance row). SPEC-0001 currently publishes no numeric
ceilings for the four PERF IDs (PERF-INC/PERF-COLD/PERF-COMP/
PERF-RUN; bench harness records them as unpublished-in-spec), so
the PERF-BS ceilings below are PROVISIONAL caller-supplied ceilings
in bench-harness terms until a DLOG publishes them as spec values;
a build measured against them is recorded
`caller-supplied`, and BS-G5 reports UNVERIFIED (never PASS) for
any ceiling the spec has not published — the gate statistic is
always computed and recorded (nearest-rank p95, worst sample
alongside; bench harness discipline). Wall-clock values are
measurement, never artifact content (BS-P7): budget records carry
digest + samples + ceiling provenance, artifacts carry none of it.

| Budget ID | Stage / operation | Provisional ceiling (REF-1) | Provenance |
|---|---|---|---|
| PERF-BS-O0DIFF | BS-G1 full F0 differential suite (O0 vs S0, all entries + disguise) | ≤ 600 s per suite run (PERF-BS-O0DIFF) | caller-supplied, provisional |
| PERF-BS-S0COLD | Cold S0 build of S1 source (BS-G3 step 1) | ≤ 120 s (PERF-BS-S0COLD) | caller-supplied, provisional |
| PERF-BS-S1COLD | Cold S1 build of a Gate0-size program (PERF-COMP class) | ≤ 120 s (PERF-BS-S1COLD) | caller-supplied, provisional |
| PERF-BS-FIX | Full §5.3 three-generation fixpoint sequence | ≤ 600 s total (PERF-BS-FIX) | caller-supplied, provisional |
| PERF-BS-INC | Incremental rebuild with unchanged inputs (PERF-INC class) | ≤ 10 s (PERF-BS-INC) | caller-supplied, provisional |

Deterministic work budgets (normative now, independent of the
provisional wall ceilings): comptime fuel 1,000,000 / depth 256 /
≤64MiB per eval already bound evaluation work (SPEC-0001
Comptime); O0 step fuel (1,000,000 steps in the oracle) bounds
differential runs; optimizer fixpoint caps (optimizer §2.4: ≤4
rounds at `-O2`, ≤2 at `-O1`) bound S1 emissions and MUST hold
identically in S2/S3 (hash equality subsumes fixpoint-round
equality, but the cap itself is a BS-G5 check, not an inference).
No bootstrap stage may widen any of these caps for its own
convenience; widening is a SPEC-0001/DLOG change.

Size budgets (BS-B3, Thompson surface): S0 handwritten source
≤ 15,000 lines and S0 binary ≤ 4 MiB, provisional caps recorded
with the freeze; S1 source/hash list size uncapped here (growth
is corpus- and gate-visible), but every S1 source file enters the
signed record. Exceeding a size cap FAILs BS-G5 until reduced or
DLOG-raised with audit rationale.

## 10. Thompson risks and mitigations (`BS-T*` / `BS-M*`)

The reference threat is Thompson's trusting-trust attack: a
compiler (or its toolchain) that inserts a payload into compiled
output — including into itself when recompiling its own source —
such that source audit shows clean code while binaries carry the
payload forever. A self-compilation fixpoint (BS-G4, planned — no
generation exists) would prove self-consistency of S1/S2/S3 if achieved; it would NOT prove absence of a
self-reproducing payload. This section states the risks plainly
and the mitigations that bound them; residual risk BS-R is the
honest remainder.

| ID | Risk | Mitigation |
|---|---|---|
| BS-T1 | Seed compiler compromised (source or host toolchain): S0 emits payloads, including payloads that reinsert themselves into S1's codegen | BS-M1 Minimal auditable seed (§4: one language, size caps, no linker/loader stage, direct emission inspectable byte-by-byte). BS-M2 Diverse double-compilation (below) |
| BS-T2 | Opaque seed binary with no corresponding audited source (binary-only trust) | BS-M4 Source/binary correspondence: freeze records S0 source hashes with the binary hash; BS-G2 requires rebuild-from-source byte equality on the pinned toolchain; binary-only artifacts are never trusted |
| BS-T3 | Host nondeterminism silently absorbed (timestamps, paths, build-ids, hash order) masking real divergence or faking fixpoint | BS-P7 + BS-E (zero padding, no build-id, no sections): the strict validator makes the common nondeterminism channels hard errors; rebuilds on a second host (BS-M3) expose the rest |
| BS-T4 | Normative-path contamination by LLVM/host linker defaults (interp, dynamic, notes, randomized layout) | BS-P1: LLVM offline-differential only; BS-E5/BS-E9 validator hard-fails every listed contaminant; no host linker exists in the normative path to contaminate |
| BS-T5 | Single-host/single-implementer reproducibility illusion: one machine agrees with itself trivially | BS-M3 Independent rebuild: second host, second operator, independently obtained pinned toolchain; byte equality required, environment recorded in the signed record |
| BS-T6 | Oracle capture: O0 bugs canonized as truth because S0/S1 are only ever checked against O0 | BS-O1: corpus headers + GRAMMAR/SPEC-0001 outrank O0 leniency; illegal fixtures name primary codes independently of any implementation (Gate0 verdict rule); differential deltas are enumerated, and F1 increments add spec-anchored fixtures O0 cannot judge |

- BS-M2 Diverse double-compilation (DDC), normative procedure at
  BS-G6: using an independent compiler for the seed's language
  (different vendor/implementation than the pinned toolchain,
  independently sourced), compile S0's audited source to S0';
  compile S0 source again with S0' to S0''; require S0'' to behave
  identically to S0 on the F0 probe corpus and (§5.3 with S0'
  substituted as stage-1 producer) to yield a matching fixpoint
  hash chain for S1. DDC agreement is strong evidence against
  BS-T1 payloads keyed to source patterns; DDC disagreement is a
  BS-G6 FAIL requiring forensic diffing of emitted bytes before
  any retry. DDC personnel/toolchain independence MUST be
  recorded; same-operator same-machine "DDC" is not DDC.
- BS-M5 Observable execution: syscall audit (§8.3) + strict ELF
  validation run on every generation, so a payload must hide in
  plain sight — correct ELF shape, whitelisted syscalls only,
  corpus-identical behavior — which is the strongest practical
  narrowing available without formal verification of the seed.
- BS-M6 Signed provenance: every freeze/fixpoint record is
  hash-chained and HMAC-signed in CR-3 style (key out-of-band,
  never committed). Hash equality without provenance (who built
  what, from which sources, under which toolchain pin) does not
  promote anything.
- BS-R Residual risk (explicit): even with BS-M1–BS-M6 passing, a
  sufficiently careful trusting-trust payload in the pinned host
  toolchain, the kernel, or the CPU/microcode substrate could in
  principle survive every check here. Bootstrap trust is therefore
  always relative ("trusted to the depth of BS-G6 evidence"),
  never absolute; claims MUST cite the gate evidence set, never
  bare "self-hosted, therefore trustworthy".

## 11. DLOG proposals raised by this slice (not edited here)

1. Choose S0's implementation language (C xor Rust) and pin the
   toolchain identity recording format (BS-S0A/BS-S0B).
2. Publish numeric ceilings for PERF-INC/PERF-COLD/PERF-COMP/
   PERF-RUN and adopt or replace the provisional PERF-BS-*
   ceilings (§9) so BS-G5 can report PASS against spec values
   instead of UNVERIFIED.
3. Ratify or amend the F0 boundary (§3.1–§3.3), in particular:
   float-literal handling, `str` interpolation exclusion,
   concurrency-spelling rejection shape, and the §3.2 runtime
   surface list.
4. Confirm the BOOT/USER syscall split (§8), especially
   `execve` gating under `ProcessSpawn` and the v1 exclusion of
   `clone`/`futex` consistent with the single-worker scheduler.
5. Register `BS-G*` gate IDs and the bootstrap driver spellings
   in the diagnostics/CLI registry; confirm exit-code reuse of
   the CR-9 scheme (§6).
6. Decide whether fixpoint records join the conformance manifest
   chain (CR-3) as a new entry kind or form a sibling signed
   chain cross-referenced by head hash.
7. Reconcile the SPEC-0001 Bootstrap row wording ("O0 transient
   C seed") with the O0-oracle stage definition (§1/§2) by a
   clarifying DLOG entry; until then §1's reading governs this
   section and MUST NOT be cited as amending SPEC-0001.
8. Confirm seed size caps (BS-B3) and whether S1 source growth
   needs a similar surface budget once S1's file list firms up.

Verdict discipline restated: illegal corpus fixtures name exactly
one primary code (SPEC-0001 Gate0; CONFORMANCE CR-5). Bootstrap
gate failures are build failures with `BS-*` reasons — they never
rewrite a fixture verdict, and a fixture PASS never substitutes
for a gate PASS.

## 12. References

SPEC-0001 Bootstrap/Conformance/Effects/Numerics/Unicode/
Ownership/Comptime/Performance rows; GRAMMAR §2–§9; CONFORMANCE
CR-2/CR-3/CR-4/CR-5/CR-7/CR-8/CR-9; SPEC-ALLOCATORS AL-D/AL-A
(`UnknownHeap=0`); optimizer OP-0.2/OP-F/§2 levels; DIAGNOSTICS
registry discipline; `tools/elf_check.py` (strict profile
validator, BS-E), `tools/elf_emitter.py` (profile demonstrator,
BS-O2), `tools/bench_harness.py` (REF-1, PERF IDs, p95
nearest-rank, §9); `src/oracle/README.md`, `src/checker/README.md`,
`src/lexer/README.md`, `src/parser/README.md` (O0 components,
§2). Thompson, "Reflections on Trusting Trust" (1984) — threat
model for §10; Wheeler diverse double-compiling — mitigation
BS-M2.

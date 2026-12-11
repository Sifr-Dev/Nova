# Nova Allocators / Heap Domains (text-only section, v1)

Status: section text for SPEC-0001 synthesis. Cites SPEC-0001 (braces/`;`/effects/
ownership/scope rows) and does NOT restate its values divergently. Local IDs
`AL-D*` (domain), `AL-M*` (mode), `AL-Q*` (quiescence/growth), `AL-A*` (audit),
diagnostics `NOVA-A001..A012` are provisional pending DLOG renumbering into the
NC/INV registry. Surface spellings `alloc[Domain]`, `seal(x)`, `promote[D](x)`,
handle wrappers `SendOwner<T>`/`Shared<T>`/`Sealed<T>`, `grow(h,n)`, `free(h)` are
provisional grammar; semantics and diagnostics are normative regardless of spelling
(a grammar rename is mechanical and MUST NOT change verdicts). Conventions used in
fixtures: `alloc[D] T(...)` and `promote[D](x)`, `grow`, `free`, `destroy_heap` are
fallible (`Result<_, AllocError>`, use `?`/must-use per SPEC-0001); `seal(x)` and
`clone_handle(x)` (SendOwner→Shared conversion, AL-M4) are infallible.

## 0. Principles

- AL-P1 Total classification. Every heap allocation site (user, stdlib, compiler-
  generated) belongs to exactly one heap domain. `UnknownHeap` is a diagnostic
  sentinel only (encoding 0, AL-A4), never a selectable domain. v1 gate:
  `UnknownHeap sites=0, bytes=0` (SPEC-0001 Performance row).
- AL-P2 No GC (SPEC-0001 Ownership row). Reclamation is deterministic: arena
  wholesale reset, explicit free, last-handle drop, or epoch reclaim at
  quiescence. No tracing collector, no finalizer resurrection.
- AL-P3 Allocation requires the `alloc` effect (SPEC-0001 Effects row: closed
  atom set includes `alloc`, `sync`, `spawn`). A fn that allocates, frees,
  grows, seals, promotes, or creates `Shared<T>` handles declares `!{alloc}`;
  cross-task `Shared<T>` access additionally requires `sync`. Exported fns MUST
  annotate (SPEC-0001). Allocation failure is `Err(AllocError)` via
  `Result<T, AllocError>`; it is never a silent null, never a wrap.
- AL-P4 Domain is fixed at the allocation site. A value's backing never migrates
  domains in place; crossing a domain boundary is `promote` (new allocation in
  the target domain + move/copy of contents + release of source per source
  rules) or the pinned join move-out (AL-D2). Promotion is explicit in source
  except the AL-D2 join move-out, which the checker still records as a site.

## 1. Domains (`AL-D*`)

Canonical domain identifiers (contextual, in `alloc[...]` / `promote[...]` position):
`ScopeArena`, `TaskScope`, `ExplicitHeap`, `Shared`, `RuntimeHeap`.

| ID | Domain | Owner / lifetime | Individual free | Escape |
|---|---|---|---|---|
| AL-D1 | `ScopeArena` | Lexical `scope{}` / fn activation; bump arena, freed wholesale at scope exit after join (SPEC-0001: join before cleanup, LIFO drop stack) | No (`free` = NOVA-A006) | Never out of its scope: not returned, not stored in a longer-lived heap, not retained past exit (NOVA-A004). Cross-task use inside the same scope only as borrows that end before join. |
| AL-D2 | `TaskScope` | One spawned task inside `scope{}`; lives spawn→join | No (NOVA-A006) | Heap-backed `Task[T]` result crosses join only via explicit promotion before return, or as a non-heap/Copy result. Raw `TaskScope` backing escaping join = NOVA-A004. Task bookkeeping itself is `RuntimeHeap` (AL-D5). |
| AL-D3 | `ExplicitHeap` | An explicit heap value/instance created in source; region-bound to that instance (region inference, no lifetime syntax per SPEC-0001) | Yes, by the owning handle only: `free(h)` | Handles may move/return only while the heap instance outlives them; heap destroyed before join of tasks holding its handles = NOVA-A011. Destroying the heap frees all remaining allocations deterministically. |
| AL-D4 | `Shared` | Cross-task heap; backing freed when the last handle drops (deterministic, AL-P2) | No direct free of backing; dropping handles is the release. Last drop frees | Handles (`SendOwner` sole or `Shared` co-owned, AL-M) may cross task/channel boundaries subject to AL-M rules. Cycles in the Shared handle graph are illegal v1 (checker error where provable; CL-2 audit leak otherwise, AL-A3). |
| AL-D5 | `RuntimeHeap` | Compiler/runtime and stdlib internals: task control blocks, `scope{}` frames, `chan` buffers, select queues, runtime strings/error payloads | Never by user code | User code cannot name it at an allocation site (NOVA-A009). Sites exist and MUST be enumerated for audit (AL-A2); user-visible allocations routed here by the stdlib are attributed to the stdlib site, not to the user call site. |

Rules:

- AL-D6 Inference, never default-to-unknown. If no domain is written, the checker
  MUST infer exactly one: inside `scope{}` ⇒ `ScopeArena`; in a spawned task body
  ⇒ `TaskScope`; allocation through an `ExplicitHeap` receiver ⇒ `ExplicitHeap`;
  allocation whose handle is published as a `Shared`/`Sealed` cross-task handle
  ⇒ `Shared`; compiler/stdlib-internal ⇒ `RuntimeHeap`. If inference is ambiguous
  or impossible, the site is `UnknownHeap` ⇒ compile error NOVA-A001 (it blocks
  the AL-A gate; it is never silently assigned to `RuntimeHeap`).
- AL-D7 Stack, register, and immediate (non-escaping) storage are non-heap and are
  excluded from site enumeration by name (`nonheap`), never counted as
  `UnknownHeap`. Comptime evaluation allocations (≤64MiB/eval, SPEC-0001 Comptime
  row) are charged to `RuntimeHeap` with origin `comptime` and the comptime site
  as the site id — classified, not exempt.
- AL-D8 No user `alloc[RuntimeHeap]`; no `free`/`grow`/mode operation targeted at
  `RuntimeHeap` from user code (NOVA-A009). RuntimeHeap growth follows AL-Q4 only.

## 2. Sharing modes (`AL-M*`) — canonical names and legacy reconciliation

Canonical mode identifiers (handle-wrapper position): `SendOwner`, `Shared`, `Sealed`.
Note `Shared` is both a domain (AL-D4, in `alloc[...]` position) and a mode (in
`T` wrapper position, `Shared<T>`). Position disambiguates; the two namespaces
MUST NOT be unified (mode answers "who may hold/access", domain answers "where
the backing lives and who reclaims it").

Legacy reconciliation (normative rename):

| Legacy spelling | Canonical | Why the legacy name is rejected |
|---|---|---|
| `Transfer[T]` | `SendOwner<T>` | "Transfer" implies a copy/serialization operation. The semantics are a move of unique ownership with no copy and no retained alias (AL-M1). Naming it SendOwner ties it to the send rule, not to a data-movement mechanism. |
| `Share[T]` | `Shared<T>` | "Share" (imperative verb) implies unrestricted aliasing, including `&mut`. The semantics are synchronized co-ownership only (AL-M2); mutable escape across tasks stays illegal. |

`Transfer`/`Share` in mode position are compile errors NOVA-A002 with a rename
hint to `SendOwner`/`Shared`. They remain ordinary identifiers elsewhere
(contextual, SPEC-0001 Keywords row) — only the mode-position use is diagnosed.
`Sealed` has no legacy alias and no alias MUST be added.

Mode semantics:

- AL-M1 `SendOwner<T>` — exactly one owner. Sending (spawn argument, `chan` send,
  return, assignment across a boundary) MOVES it: source invalidated, no copy,
  no alias or borrow retained at the send point (violation = NOVA-A010, specialized
  move/borrow error). The receiver is sole owner and may `&`/`&mut` freely.
  Default mode for fresh heap allocations and for `Task[T]` results.
- AL-M2 `Shared<T>` — multiple co-owners of one backing (AL-D4 backing, or
  AL-D3 backing from a heap that outlives all holders, AL-D3). Handles are
  cloned explicitly; each clone/drop adjusts the deterministic handle count.
  Cross-task mutable access only through synchronized stdlib types and only in
  fns declaring `sync`; sending `&mut` into `Shared` contents across a task
  boundary, or unsynchronized mutable access, = NOVA-A008. Last drop frees
  (AL-D4) or, for AL-D3, is bounded by heap destruction.
- AL-M3 `Sealed<T>` — immutable after publication. Obtained by `seal(x)` from a
  `SendOwner<T>` (consumes the owner handle, irreversible). Thereafter: freely
  `&`-readable and clonable across tasks with no `sync` requirement (contents
  never change); any `&mut`, write, unseal, or `free` of backing = NOVA-A007 /
  NOVA-A006. Sealing freezes contents; it does not by itself change domain
  (sealing a `ScopeArena` value still cannot escape its scope, AL-D1).
- AL-M4 Transitions. `SendOwner --seal--> Sealed`; `SendOwner --handle-clone-->
  Shared` (AL-D4/AL-D3 only); `Sealed -->` nothing. `Shared --> Sealed` is NOT a
  v1 transition (sealing requires sole ownership; co-owners must first quiesce
  to a sole `SendOwner`, AL-Q1, then seal). `Sealed` handles clone as `Sealed`.
  No transition resurrects a dropped handle or reopens a sealed value.

Domain × mode matrix (✗ = NOVA-A003 unless a more specific code applies):

| Domain | `SendOwner` | `Shared` | `Sealed` |
|---|---|---|---|
| `ScopeArena` | ✓ local only (AL-D1 escape ban) | ✗ (use `promote[Shared]`) | ✓ local only; escape still banned |
| `TaskScope` | ✓ (AL-D2 join rule) | ✗ (promote before publishing) | ✓ until join; escape past join banned |
| `ExplicitHeap` | ✓ | ✓ iff heap outlives all holders + join-before-destroy (AL-D3) | ✓ |
| `Shared` | ✓ sole handle | ✓ | ✓ |
| `RuntimeHeap` | internal only | internal only | internal only; user direct use = NOVA-A009 |

## 3. Quiescence and growth (`AL-Q*`)

Growth = allocating a new chunk or extending capacity of a heap/backing
(`grow(h,n)`, collection append past capacity, heap-instance resize, runtime
arena extension). Bump allocation inside existing capacity is not growth.

- AL-Q1 Quiescence (w.r.t. a heap) = a point where exclusivity is required to be proven by the future checker (unimplemented; no allocator/audit exists in the compiler path today, REVIEW P-20): (a) the
  heap's sole owner is the acting task and no borrow/handle to it is live in any
  other task (`LocalOwnership`); (b) a `scope{}` join barrier after which all
  tasks that could reach the heap have been awaited (`ScopeJoin`); (c) `scope{}`
  entry / `ExplicitHeap` checkpoint before any task that can reach the heap is
  spawned (`ScopeEntry`/`HeapCheckpoint`); (d) runtime epoch boundary / startup
  with no tasks running (`EpochIdle`/`Startup`). Every growth event in the audit
  record carries exactly one quiescence kind (AL-A3); growth with no provable
  kind is a compile error NOVA-A005, and its runtime occurrence (dynamic alias
  proof failure) is a CL-2 trap, exit 101 profile per SPEC-0001 Numerics row
  (runtime-check failure), never silent in-place growth.
- AL-Q2 Local arenas (`ScopeArena`, `TaskScope`): chunk-chain growth is permitted
  at allocation points where the arena is exclusively owned by the allocating
  task (AL-Q1a). Handing arena borrows to a live sibling task suspends chunk
  growth by the owner until those borrows end (growth then is NOVA-A005).
  Chunks are never moved/compacted under live borrows; the chain is append-only
  until wholesale reset.
- AL-Q3 `ExplicitHeap` / `Shared` backing: growth only at AL-Q1(b/c) — after the
  join of every task holding a handle, or at a checkpoint before such tasks are
  spawned. Growth while any `Shared<T>` handle or cross-task borrow is live is
  NOVA-A005. A growth request that arrives mid-flight is DEFERRED (recorded,
  applied at the next quiescence point); until applied, capacity is frozen and
  allocations past capacity fail `Err(AllocError)` (AL-P3) — they never trigger
  inline growth.
- AL-Q4 `RuntimeHeap`: grows ONLY at quiescence (AL-Q1b/c/d). Runtime capacity
  for a scope (task blocks, channel buffers, select queues) is reserved at
  `scope{}` entry; `spawn` itself MUST NOT grow `RuntimeHeap`. Exhaustion
  mid-scope fails the requesting allocation with `Err(AllocError)`; memory is
  returned/shrunk only at epoch quiescence. This makes steady-state allocation
  perform its growth at predictable barriers, not on hot paths.
- AL-Q5 `Sealed` backing never grows. Needing more room after sealing means a new
  allocation + new `seal` (the old sealed value is untouched).
- AL-Q6 Shrinking/release: `ScopeArena`/`TaskScope` release wholesale at scope
  exit/join (AL-D1/D2). `ExplicitHeap` shrink at checkpoints only (AL-Q1c).
  `Shared` backing is never shrunk under live handles; shrink happens by
  freeing whole backings at last drop. `RuntimeHeap` returns memory only at
  epoch quiescence (AL-Q4).
- AL-Q7 Growth is auditable and bounded by budget: every growth event logs
  site, domain, old→new capacity, quiescence kind (AL-A3). Performance claims
  cite PERF budget IDs on REF-1 (SPEC-0001), never bare ms and never an
  unlogged growth.

## 4. `UnknownHeap=0` audit (`AL-A*`)

- AL-A1 Static audit (CL-1). The compiler emits a heap-audit record per allocation
  site reachable in the build: user sites (explicit `alloc[D]` and inferred,
  AL-D6), stdlib sites reachable from used APIs (attributed to the stdlib site),
  compiler-generated sites (task blocks/`Task[T]` control — `RuntimeHeap` backing
  per AL-D2 note, scope frames, `chan` buffers, select queues — `RuntimeHeap`),
  and comptime sites (`RuntimeHeap`/origin `comptime`, AL-D7). Each record:
  `site_id, domain, mode, declared|inferred, growth_policy`. A site whose domain the
  future checker (unimplemented) cannot prove is recorded as `UnknownHeap` and fails the build (NOVA-A001);
  there are NO exempt sites in v1 (stack/immediates are `nonheap`, AL-D7, a
  different category, not an exemption).
- AL-A2 Runtime audit (CL-2; requirement for a future compiler audit — unimplemented, REVIEW P-20). Instrumented builds maintain per-domain counters:
  sites, live bytes, cumulative bytes, growth events (with AL-Q kinds). At every
  quiescence snapshot and at exit, `UnknownHeap sites=0 ∧ bytes=0` MUST hold in a
  conforming implementation; today `UnknownHeap=0` is gated only by a manifest
  regex on paper records (the bench harness counter is explicitly a fake-side
  model), so it is UNVERIFIED for this tree, not a measured property.
  Any live allocation whose record lacks a domain tag (see AL-A4) counts as
  `UnknownHeap>0` ⇒ NOVA-A012 (conformance failure, not a user diagnostic).
- AL-A3 Reports and leaks. The audit report is planned as part of the signed conformance
  manifest chain (SPEC-0001 Gate0; Gate0 NOT MET — manifest unsigned today, P-12). `Shared` cycles (AL-D4) and live allocations
  at heap destruction are reported as leaks with site ids; classified leaks are
  not `UnknownHeap`, but a leak in a Gate0 corpus program fails that program's
  audit line. Totals line format: `UnknownHeap sites=<n> bytes=<b>` (both 0 to pass).
- AL-A4 Zero-tag hazard. `UnknownHeap=0` is the zero value: zero-initialized or
  unwritten audit metadata reads as `UnknownHeap`. Therefore (i) domain tags in
  audit/runtime records MUST be written explicitly before the allocation is
  reachable, (ii) encodings: `UnknownHeap=0, ScopeArena=1, TaskScope=2,
  ExplicitHeap=3, Shared=4, RuntimeHeap=5`, and `0` in a persisted manifest is
  rejected by the manifest verifier, (iii) a record with the "uninitialized"
  shadow bit set counts as `UnknownHeap` even if its tag byte is nonzero. Failing
  closed is intentional: absence of classification is failure, never `RuntimeHeap`.

## 5. Diagnostics (`NOVA-A*`)

| Code | Meaning | Stage |
|---|---|---|
| NOVA-A001 | Allocation site classified `UnknownHeap` (ambiguous/uninferable domain, AL-D6) | CL-1 |
| NOVA-A002 | Legacy mode name `Transfer`/`Share` in mode position; rename hint `SendOwner`/`Shared` (§2) | CL-0/CL-1 |
| NOVA-A003 | Domain × mode combination rejected by the §2 matrix | CL-1 |
| NOVA-A004 | `ScopeArena`/`TaskScope` escape past scope/join (AL-D1/AL-D2) | CL-1 |
| NOVA-A005 | Growth without provable quiescence (AL-Q1/Q3) | CL-1 (CL-2 trap if dynamic) |
| NOVA-A006 | Illicit `free`: arena/`Sealed`/`RuntimeHeap` backing, double-free, free of borrowed handle | CL-1 (CL-2 trap if dynamic) |
| NOVA-A007 | Mutation of `Sealed` (write/`&mut`/unseal) (AL-M3) | CL-1 |
| NOVA-A008 | Unsynchronized/`&mut` cross-task access to `Shared` contents; missing `sync` | CL-1 |
| NOVA-A009 | User code naming `RuntimeHeap` at an allocation/growth/free site (AL-D5/D8) | CL-1 |
| NOVA-A010 | `SendOwner` sent while an alias/borrow is retained (AL-M1) | CL-1 |
| NOVA-A011 | `ExplicitHeap` destroyed/freed before join of tasks holding its handles (AL-D3) | CL-1 |
| NOVA-A012 | Runtime audit: `UnknownHeap>0` at a quiescence snapshot or exit (AL-A2) | CL-2 |

Verdict rule for the Gate0 corpus (SPEC-0001: verdict + primary code): illegal
fixtures below name exactly one primary code; a checker emitting a different
primary code, or accepting the program, fails that fixture.

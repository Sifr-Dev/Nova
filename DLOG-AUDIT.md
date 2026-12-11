# DLOG Audit — spec/*.md + conformance fixtures vs SPEC-0001

Snapshot: 2026-12-10 15:37–15:41 EET (+02:00), `/home/sifr/sifr-dev/Nova`.
Scope audited: `spec/*.md` (see Appendix C — parallel swarm was adding files
during the audit; stable-slice line numbers below are against the snapshot
hashes in Appendix C) and `conformance/**/*.nova|.nvif|.md`.
Canonical anchors: `spec/SPEC-0001.md:11-27` (DLOG rows) as resolved by
`spec/GRAMMAR.md` (angle generics §3.3 `GRAMMAR.md:269-272`, closed atoms
§3.2 `GRAMMAR.md:213-239`, Model B §6 `GRAMMAR.md:561-605`, rejected forms
§9 `GRAMMAR.md:649-668`). `SPEC-0001.md:3`: "Later sections MUST cite NC/INV
IDs, MUST NOT restate values divergently. Conflicts resolved by this file."

Canonical forms audited against:

| # | Decision | Canonical | Source |
|---|---|---|---|
| 1 | Async Model B | NO `async fn`, NO prefix/postfix `await`, NO builtin `Task[T]`/`Future`; only `spawn { block }` in `scope{}`, `Handle<T>.join() !{Suspend}`; `async`/`await`/`Task` reserved for E2001–E2003 | `SPEC-0001.md:16`; `GRAMMAR.md:18,561-605,656-659` |
| 2 | Effects | Trailing `!{...}` only; closed atoms: 18 granular (`ClockRead…ThreadSpawn`) + `alloc panic sync log Suspend`; `spawn` charges `ThreadSpawn`; coarse `io/fs/net/clock/env/async/spawn` atoms rejected | `SPEC-0001.md:12`; `GRAMMAR.md:217-239,667` |
| 3 | Generics | Angle everywhere: `Result<T,E>`, `Handle<T>`, `Chan<T>`, `<T,…>` param lists; `[` is index/slice/list only | `SPEC-0001.md:11,26`; `GRAMMAR.md:198,252-254,269-272,660` |
| 4 | Numerics/no suffix | No literal suffixes, no `isize`/`usize`; ascription `let x: u8 = 255;` or `u8(255)` | `SPEC-0001.md:18`; `GRAMMAR.md:117-126,668` |
| 5 | Unicode | Pin **17.0.0** | `SPEC-0001.md:19`; `GRAMMAR.md:69`; `spec/text.md:3` |
| 6 | Formatter | Indent **4**, width **100** scalars | `SPEC-0001.md:20` |
| 7 | Visibility pub-only | `pub` = module export, absence = unexported; NO `pub(crate)`/`pub(super)` | `SPEC-0001.md:21`; `GRAMMAR.md:157,173-177,662` |

Severity: **BLOCKER** = legal fixture (header `EXPECT: legal`) or normative
API signature written in a rejected form — a DLOG-conforming front end
rejects it, so the Gate-0 legal corpus / signature is false as written.
**MAJOR** = normative spec prose mandates/assumes a rejected form, or an
*illegal* fixture embeds a rejected form beyond its single named primary
code (violates the verdict rule `SPEC-0001.md:32`, `SPEC-ALLOCATORS.md:218-220`:
a checker emitting a different primary fails the fixture). **MINOR** =
citation shorthand, prose residue, or unspecified-formatting drift.
**OK** = grep-clean / rejected-mention only.

False-positive rule applied throughout: a rejected form named *as rejected*
(GRAMMAR §9 table, SPEC-0001 rejected column, DIAGNOSTICS diagnostic rows,
statements of the form "not `async fn`s") is **not** a conflict and is
listed only in Appendix B. Mitigation noted where a slice pre-declares its
surface provisional (`SPEC-ALLOCATORS.md:7-10`, `indexed.md:6-10`,
`timers.md:11-14`, `actors.md:8-10`, `parallel.md:9-10` — "semantics …
normative regardless of spelling"): that downgrades spec-prose findings to
MAJOR (mechanical rename still owed; `GRAMMAR.md:7-8` "this file wins"),
but does **not** help conformance fixtures, which are executable corpus.

---

## 1. Async — Model B conflicts

### 1.1 BLOCKER — legal fixtures use `async fn` + prefix `await` + spawn-call form

Canonical replacement for every row: plain `fn`, `let h = spawn { … };`
inside `scope{}`, `h.join()` charged `Suspend` (plus `sync` where it
suspends, `GRAMMAR.md:582-605`). Spawn-call `spawn f(args)` has no
production (`spawn-expr = "spawn" block`, `GRAMMAR.md:565,574-577`).

| File | `async fn` | spawn-call (rejected form) | `await` |
|---|---|---|---|
| `conformance/legal/ALLOC-legal-02-task-promote-join.nova` | :3 | :12 `spawn work(7)` | :13 `await t` |
| `conformance/legal/ALLOC-legal-04-sealed-publish.nova` | :3 | :11 `spawn reader(sealed)` | :12 `await t` |
| `conformance/legal/ALLOC-legal-05-shared-handles.nova` | :3 | :12 `spawn bump(h1)` | :13 `await t` |
| `conformance/legal/ALLOC-legal-06-runtime-sites.nova` | :3 | :11 `spawn ping(…)` | :13 `await t` |
| `conformance/legal/TIMER-legal-06-watchdog-single-owner.nova` | :10 | :22 `spawn feeder(wd)` | :23 `await t` |

Fix (all five): drop `async`, inline the callee body into
`let t = spawn { … };`, replace `await t` with `t.join()` and add
`Suspend` to the caller's effect set (see §2).

### 1.2 MAJOR — illegal fixtures embed Model-A forms beyond their primary code

A Model-B checker diagnoses E2001/E2002 (`GRAMMAR.md:656-657`) before the
fixture's named `NOVA-A*` primary; per the verdict rule these fixtures
fail for the wrong reason. Fix: same rewrite as §1.1, preserving the
allocator illegality being pinned.

| File | lines |
|---|---|
| `conformance/illegal/ALLOC-illegal-05-taskscope-shared.nova` | :3 `async fn work` |
| `conformance/illegal/ALLOC-illegal-07-grow-not-quiescent.nova` | :3 `async fn`, :11 `spawn grower(h)`, :12 `await t` |
| `conformance/illegal/ALLOC-illegal-09-sendowner-alias.nova` | :3 `async fn`, :11 `spawn sink(buf)`, :12 `await t` |
| `conformance/illegal/ALLOC-illegal-11-heap-destroyed-before-join.nova` | :3 `async fn`, :11 `spawn user(a)`, :13 `await t` |
| `conformance/illegal/ALLOC-illegal-12-shared-mut-escape.nova` | :3 `async fn`, :9 `spawn writer(…)`, :10 `await t` |

### 1.3 MAJOR — spec prose assumes `await` as a construct/checkpoint

| File:line | Evidence | Fix |
|---|---|---|
| `spec/timers.md:5` | header: "await/select only" checkpoint summary + "`clock` atom" | checkpoints are join/recv/send/sleep/select/scope-exit (`GRAMMAR.md:586-588`); rewrite |
| `spec/timers.md:100-104` | TC-D4 "`await task`: the awaiter's effective deadline governs the *await*… `await` yields…" (normative rule stated over `await`) | restate over `handle.join()`/timer `wait()` suspension (`Suspend`) |
| `spec/timers.md:122-123` | TC-C1 checkpoints: "`await` (task or timer), `sleep`…" | replace `await` with `join()`/timer-wait `Suspend` checkpoints |
| `spec/timers.md:431-432` | TC-V2: "blocked in `await`/`select`/blocking `chan` ops" | same rename |
| `spec/timers.md:437-438` | TC-V3 Verified subset: "no blocking `await`/`select` waits" | same rename |
| `spec/SPEC-ALLOCATORS.md:44` | AL-D2: "Heap-backed `Task[T]` result crosses join…" | `Handle<T>` result (Model B, `GRAMMAR.md:658`) |
| `spec/SPEC-ALLOCATORS.md:92` | AL-M1: "Default mode for fresh heap allocations and for `Task[T]` results" | `Handle<T>` |
| `spec/SPEC-ALLOCATORS.md:175` | AL-A1: "task blocks/`Task[T]` control" sites | `spawn`/`Handle<T>` control blocks |

### 1.4 MAJOR — SPEC-0001 itself is internally split on the async atom

| File:line | Evidence | Fix |
|---|---|---|
| `spec/SPEC-0001.md:12` | Effects row: 18-atom list (no `Suspend`) "plus `alloc`/`panic`/`sync`/`async`/`log` retained atoms in DLOG-0002" — lists `async` as retained | closed set is `…+ alloc panic sync log Suspend` (`GRAMMAR.md:217-225,228-233`); delete `async`, add `Suspend` |
| `spec/SPEC-0001.md:15` | DLOG-0002 provisional: "if `async fn` adopted, suspension is charged as `async` atom; if spawn/join model adopted, `sync` charges join/recv/select. Final async tiebreak pending" | contradicts the tiebreak-winner row directly below at :16; strike/mark superseded by :16 |
| `spec/SPEC-0001.md:17` | Concurrency row shorthand `chan[T](capacity: N>0 const)` | `chan<T>(…)` per `GRAMMAR.md:598` (see also §3.4) |

### 1.5 MINOR — Model-A prose residue

| File:line | Evidence | Fix |
|---|---|---|
| `spec/actors.md:74-75` | "Calling them from async code requires the `sync` effect and blocks an executor thread" — there is no async code/executor under Model B (first clause at :74, "not `async fn`s and take no `await`", is a correct negation, Appendix B) | "Calling them requires `sync` (+`Suspend` where the call suspends)" |
| `spec/parallel.md:142` | `ParallelSafe` rule lists "`async, clock, env, fs, io, log, net, process, rand`" as disqualifying effect names — none of these is a canonical atom except `log` | rename to canonical atoms (§2.3) |

No `Task[T]`/`Future`/`.await`/`task{}` *type* uses remain in fixtures
(grep §A); the `TaskScope` domain **name** (`SPEC-ALLOCATORS.md:39,44-45`,
fixtures `alloc[TaskScope]`) is a domain identifier, not the builtin
`Task[T]` type — not counted, but see §3.5 on its missing grammar production.

---

## 2. Effects — trailing `!{}` form is right, atom spellings are wrong

The `!{...}` trailing placement itself is consistent everywhere
(`GRAMMAR.md:208-211`); no `effects {}`/`effects []`/`Cap[…]`/`requires`
spellings occur outside rejected-mentions (Appendix B). The conflicts are
atom names. Canonical set: `GRAMMAR.md:217-225`. Atom inventory over
spec+conformance `!{…}` sets (snapshot): `alloc`×67 ✓, `sync`×41 ✓ —
both retained canonical atoms, **not** conflicts — vs `spawn`×42 ✗,
`clock`×26 ✗, `async`×4 ✗, `io`×2 ✗ (1 code line), `Suspend`×4 (only in
GRAMMAR/SPEC-0001), `ThreadSpawn`×1 (only `GRAMMAR.md:673`).

| Used atom | Canonical replacement | Authority |
|---|---|---|
| `spawn` (atom position) | `ThreadSpawn` (the `spawn{}` construct charges it) | `GRAMMAR.md:235-236,603` |
| `clock` | `ClockRead` | `GRAMMAR.md:218,229-231` |
| `async` (atom) | `Suspend` | `GRAMMAR.md:236-237` |
| `io` | `IoRead`/`IoWrite` (whichever the op does) | `GRAMMAR.md:222,667` |

### 2.1 BLOCKER — legal fixtures declare non-canonical atoms

`spawn` atom (42 `!{…}` grep hits total; legal-fixture lines):

| File | lines with `spawn` atom |
|---|---|
| `conformance/legal/ALLOC-legal-02-task-promote-join.nova` | :10 |
| `conformance/legal/ALLOC-legal-04-sealed-publish.nova` | :7 |
| `conformance/legal/ALLOC-legal-05-shared-handles.nova` | :8 (`alloc, spawn, sync`) |
| `conformance/legal/ALLOC-legal-06-runtime-sites.nova` | :8 |
| `conformance/legal/TIMER-legal-06-watchdog-single-owner.nova` | :19 (`clock, spawn` — both wrong) |
| `conformance/legal/actors-ask-failure-pending.nova` | :29 |
| `conformance/legal/actors-ask-no-reply.nova` | :19 |
| `conformance/legal/actors-handler-uses-par-map.nova` | :15, :22 |
| `conformance/legal/actors-mailbox-full-post.nova` | :24 |
| `conformance/legal/actors-post-send-ask-order.nova` | :18 |
| `conformance/legal/actors-send-blocks-backpressure.nova` | :26 |
| `conformance/legal/actors-stop-semantics.nova` | :23 |
| `conformance/legal/par-map-budget-order.nova` | :11 |
| `conformance/legal/par-map-lowest-index-error.nova` | :15 |
| `conformance/legal/par-nested-helping-progress.nova` | :9, :13 |
| `conformance/legal/par-reduce-canonical-tree.nova` | :14 |
| `conformance/legal/par-reduce-init-empty.nova` | :15 |
| `conformance/legal/par-reduce-lowest-index-error.nova` | :16 |
| `conformance/legal/par-trailing-closure-form.nova` | :7 |

`clock` atom (legal): `TIMER-legal-01…08` — `01:10, 02:9, 03:9,18,
04:13, 05:14, 06:10,19, 08:10` (08 = `TIMER-legal-08-watchdog-stale-feed.nova:10`).

`async` atom (legal): `conformance/legal/TIMER-legal-04-periodic-skip-and-coalesce.nova:13`,
`conformance/legal/TIMER-legal-05-periodic-catchup-and-fail.nova:14` (`!{clock, async}` — both atoms wrong).

Fix (all): mechanical atom rename per table above; callers that join
tasks additionally gain `Suspend` (and keep `sync`).

### 2.2 MAJOR — illegal fixtures + spec signatures declare non-canonical atoms

Same rename; in illegal fixtures the rename preserves the pinned primary
except where noted.

- `spawn` atom, illegal fixtures (1 line each): `ALLOC-illegal-07:9,
  09:7, 11:7, 12:7`; `actors-ask-wrong-message-type:18,
  actors-capacity-nonconst:17, actors-capacity-zero:15,
  actors-spawn-outside-scope:16, actors-supervision-v1:17`;
  `par-budget-negative:10, par-budget-zero:10,
  par-element-asks-actor:17, par-element-effectful-io:12,
  par-element-mutates-capture:7, par-method-form:10, par-on-not-sequence:10`
  (full paths `conformance/illegal/…`).
- `clock` atom, illegal fixtures: `TIMER-illegal-01:4, 02:4, 03:4, 04:4,
  05:4, 06:5, 09:4` — **except** `TIMER-illegal-08-missing-clock-effect.nova:5`
  which correctly declares `!{}` (the missing-effect illegality is the
  point; only its comment :2-4 names `clock`, MINOR).
- `async` atom, illegal: `conformance/illegal/TIMER-illegal-05-periodic-no-policy.nova:4`.
- `io` atom, illegal: `conformance/illegal/par-element-effectful-io.nova:7`
  (`fn noisy … !{io}`; comment :2). **MAJOR conflation:** `io` is a
  nonexistent atom, so a checker fires unknown-atom (DIAGNOSTICS
  `NOVA-EFFECT001`, `spec/DIAGNOSTICS.md:450` snapshot) instead of the
  pinned `ParallelSafe` rejection. Fix: `!{IoWrite}` (a real atom that
  still disqualifies under `ParallelSafe`).
- Spec signatures/prose: `spec/actors.md:42` (`spawn_actor … !{spawn}`),
  `:77`, `:174` (`!{alloc, spawn, sync}`); `spec/parallel.md:38,42`
  (`par_map`/`par_reduce` signatures), prose `:48-49` ("must hold the
  `spawn` and `sync` effects"), `:140-144` (§6 rule 1), `:201`;
  `spec/timers.md:36-39` (TC-0.4 "`clock` effect… additionally requires
  `spawn`"), signatures `:51,52,169,170,171,172,213(comment),357,358,359`;
  `spec/SPEC-ALLOCATORS.md:24-25` ("closed atom set includes `alloc`,
  `sync`, `spawn`" — `spawn` is not in the closed set).

### 2.3 MAJOR — `parallel.md` ParallelSafe disqualifier list uses coarse names

`spec/parallel.md:140-145`: subset `{alloc, panic}` ✓ canonical, but the
disqualifier enumeration "`async, clock, env, fs, io, log, net, process,
rand`" mixes nonexistent/coarse names. Fix: "`Suspend`, `ClockRead`,
`EnvRead`/`EnvWrite`, `Fs*`, `Io*`, `Net*`, `Process*`, `RandomRead`,
`log`, and `ThreadSpawn`/`sync` arising from anything but a nested
`par_*` join" (`log` stays — it is a real atom that correctly
disqualifies). Same fix at `spec/parallel.md:48,141,144,201` for
"the `spawn`/`sync` effects" → "`ThreadSpawn`/`Suspend`/`sync`".

### 2.4 MINOR — `wcet[…]` annotation sits between return type and `!{}`

`spec/timers.md:417-418` (spelling table), `spec/timers.md:525-527`
(self-flagged: "Confirm `wcet[…]` annotation placement … against the
effects trailing-annotation convention"); fixtures
`conformance/legal/TIMER-legal-07-wcet-tiers.nova:8,12,18`,
`conformance/illegal/TIMER-illegal-07-wcet-verified-recursion.nova:4`
(`-> i64 wcet[…] !{}`). GRAMMAR `fn-head` (`GRAMMAR.md:188-192`) has no
`wcet` slot; the effect set is present but no longer immediately trailing
the return type. Fix: DLOG must either add a `wcet` production to
GRAMMAR (adopt) or move the annotation (e.g. after `!{…}`); until then
legal-fixture consumers cannot parse it — treat as BLOCKER-in-fixture
under §3.5's umbrella, MINOR as a spec-placement question already queued
by timers.md itself.

---

## 3. Generics — square brackets everywhere except GRAMMAR/SPEC-0001

Canonical: `Result<T,E>` and angle brackets for **all** type arguments
and parameter lists (`GRAMMAR.md:198,252-254,269-272,660`). Grep:
`Result<` occurs only in `GRAMMAR.md` (canonical) and SPEC-0001;
`Result[` occurs on 275 spec+conformance lines (incl. rejected-mentions,
dispositioned below). Split by construction:

### 3.1 BLOCKER — legal fixtures (square type arguments)

Every line below must become angle form (`Result[…]`→`Result<…>`,
`Option[…]`→`Option<…>`, `Vec/List/Shared/SendOwner/Sealed/Cell/
ActorRef/Array/Tensor/Bytes/chan[…]` likewise; note ALLOC fixtures
already mix forms, e.g. `Shared[Cell<i64>]` ALLOC-legal-05:3 — outer
must flip too).

| File (`conformance/legal/…`) | square-type lines |
|---|---|
| `ALLOC-legal-01-scope-arena.nova` | 3, 5 |
| `ALLOC-legal-02-task-promote-join.nova` | 3, 4, 10 |
| `ALLOC-legal-03-explicit-heap.nova` | 3, 5, 6 |
| `ALLOC-legal-04-sealed-publish.nova` | 3, 7 |
| `ALLOC-legal-05-shared-handles.nova` | 3, 8 |
| `ALLOC-legal-06-runtime-sites.nova` | 3, 8, 10 |
| `ALLOC-legal-07-quiescent-prereserve.nova` | 3, 4 |
| `TIMER-legal-01-min-inheritance.nova` | 10 |
| `TIMER-legal-02-scoped-timer-generation.nova` | 9 |
| `TIMER-legal-03-timeout-retry-budget.nova` | 9, 18 |
| `TIMER-legal-06-watchdog-single-owner.nova` | 10, 19 |
| `TIMER-legal-08-watchdog-stale-feed.nova` | 10 |
| `actors-ask-failure-pending.nova` | 20, 29 |
| `actors-ask-no-reply.nova` | 12, 19 |
| `actors-handler-uses-par-map.nova` | 7, 11, 15, 22 |
| `actors-mailbox-full-post.nova` | 16, 24 |
| `actors-post-send-ask-order.nova` | 11, 18 |
| `actors-send-blocks-backpressure.nova` | 18, 26 |
| `actors-stop-semantics.nova` | 16, 23 |
| `indexed_array_literal.nova` | 8 |
| `indexed_bytes_fixed.nova` | 1 (comment), 8, 11 |
| `indexed_generic_shape.nova` | 4, 5, 8, 9 |
| `indexed_oob_panics.nova` | 2 (comment), 4 |
| `indexed_reshape.nova` | 7, 8, 10, 12 |
| `indexed_reshape_checked.nova` | 6, 10, 14, 16 |
| `indexed_successor.nova` | 7, 11, 13, 15 |
| `indexed_tensor_shape.nova` | 8 |
| `par-map-budget-order.nova` | 7, 11 |
| `par-map-lowest-index-error.nova` | 7, 15 |
| `par-nested-helping-progress.nova` | 9, 13 |
| `par-reduce-canonical-tree.nova` | 10, 14 |
| `par-reduce-init-empty.nova` | 7, 11, 15 |
| `par-reduce-lowest-index-error.nova` | 9, 16 |
| `par-trailing-closure-form.nova` | 7 |

Clean legal fixtures (no square type): all `text_*.nova`,
`TIMER-legal-04/05/07` (07 has §2.4/§3.5 forms), `dynamic_*` except
`dynamic_comptime_reflect.nova:7` (`comptime fn is_rect[T]()` — BLOCKER,
square *parameter list*, §3.3; its body already uses angle
`type_id<T>()` at :8).

### 3.2 MAJOR — illegal fixtures (square type arguments beyond primary code)

Same mechanical rename; verdicts unchanged. Lines per file
(`conformance/illegal/…`): `ALLOC-illegal-01:3,4; 02:3(code; :2 comment
names legacy Transfer[T] intentionally for NOVA-A002 — name OK, brackets
not); 03:3 (+:2); 04:3,5; 05:3,4(+:2 comment promote[Shared], §3.5);
06:3(+:2); 07:3,9; 08:3,5; 09:3,7,9; 10:3,4; 11:3,7,9; 12:7(+:2)`;
`TIMER-illegal-01:4; 02:4; 03:4; 06:5(+:2 Shared[Watchdog] comment)`;
`actors-ask-wrong-message-type:11,18(+:2); actors-capacity-nonconst:11,17;
actors-capacity-zero:9,15; actors-spawn-outside-scope:10,16;
actors-supervision-v1:11,17`;
`indexed_const_oob:4; indexed_dependent_runtime:3;
indexed_implicit_conversion:4,5; indexed_kind_mismatch:4;
indexed_nonconst_index:4,6; indexed_ragged_tensor:4;
indexed_reshape_elem_type:4,5; indexed_reshape_mismatch:4,5;
indexed_reshape_unprovable:3,4; indexed_symbolic_arith:3`;
`par-budget-negative:6,10; par-budget-zero:6,10;
par-element-asks-actor:11,17; par-element-effectful-io:7,12;
par-element-mutates-capture:7; par-method-form:6,10; par-on-not-sequence:6,10`;
`text_bytes_to_string_implicit:5` (comment `Result[..]` shorthand — MINOR,
code line itself is the pinned implicit-conversion illegality).

### 3.3 MAJOR — spec normative signatures/prose (square type arguments)

Excluding rejected-mentions (Appendix B) and pure citation shorthands
marked (c). All slices pre-declare spelling provisional (see header
mitigation); rename is mechanical and verdict-preserving per their own
disclaimers.

| File | square-type lines (normative) | (c) citation shorthand |
|---|---|---|
| `spec/SPEC-ALLOCATORS.md` | 8 (`SendOwner[T]/Shared[T]/Sealed[T]`), 12, 26, 27, 29, 70, 88, 93, 100, 101, 147; legacy table 78-79 right-hand column | 78-79 left-hand (`Transfer[T]`/`Share[T]`) = intentional legacy names for NOVA-A002 |
| `spec/actors.md` | 42, 43, 45, 46, 48, 49, 51, 52, 54, 63 (`enum AskError[E]`), 119, 196 | 4, 38 (`Result[T,E]` citing S1), 6/84 (`chan[T]` precedent) |
| `spec/parallel.md` | 37, 38, 39, 41, 42, 43, 51, 69 | 6 |
| `spec/timers.md` | 53, 54, 56, 108, 110, 169, 171, 172, 212-214, 245, 247-249, 294, 297, 357, 358, 368 | — |
| `spec/indexed.md` | 1, 20, 21, 22, 24, 27, 31, 32, 35, 36, 71, 72, 74, 99, 117, 125, 154, 155, 166, 168, 169, 173, 174, 179, 184, 199-201, 215, 220, 226, 241, 249, 258, 259, 268, 273, 276, 279; tables 293, 297, 322 (322-324: `Bytes[N]` vs dynamic `Bytes` distinction) | 6 (provisional-spelling disclaimer itself), 81 (`chan[T]` precedent) |
| `spec/text.md` | 81 (`Result[String, Utf8Error]`) | 5 (`Result[T,E]` citing Errors row) |
| `spec/race.md` (swarm-added, App. C) | 234, 235 (`Mutex::new -> Result[Mutex<T>,…]`, `lock -> Result[Guard<T>,…]`) | 67-68 legacy table (canonical side already angle) |
| `spec/dynamic.md` (App. C) | 379 code example `is_rect[T]()` (see §3.4) | — |
| `spec/optimizer.md` (App. C) | 12, 350: `Bytes[N]` survives amid otherwise-angle `Array<T,N>`/`Tensor<T,S>` | — |
| `spec/scope-cleanup.md` (App. C) | 240 cross-ref mention `Sealed[T]` (allocator slice's mode) — MINOR | — |

### 3.4 MAJOR — square generic *parameter lists* and `chan[…]` constructors

Canonical `<T,…>` (`GRAMMAR.md:198`) / `chan<T>(capacity: N)`
(`GRAMMAR.md:597-601`). Spec: `spec/actors.md:41,45,48,51,54`
(`spawn_actor[S,M,R,E]`, `post/send/ask/stop[M,R,E]`) and `:63`;
`spec/parallel.md:37,41` (`par_map[A,B,E,F]`, `par_reduce[B,E,G]`);
`spec/timers.md:214,249,297` (`enum TimeoutError[E]`, `RetryError[E]`,
`PeriodicError[E]`); `spec/indexed.md:154-156`
(`first[T,N:Nat]`, `skip_first[…]`, `is_zero[N:Nat]` — also §3.3);
`spec/dynamic.md:379`. Fixtures (legal=BLOCKER, illegal=MAJOR):
`indexed_dependent_runtime:3, indexed_gadt:3 (enum MyVec[N:Nat]),
indexed_nonexhaustive_succ:3, indexed_reshape_unprovable:3,
indexed_symbolic_arith:3` (illegal) and
`indexed_generic_shape:4, indexed_successor:7,
dynamic_comptime_reflect:7` (legal). `chan[` constructor form: legal
`ALLOC-legal-06:3,10`; prose `spec/actors.md:6,84`, `spec/indexed.md:81`,
`spec/SPEC-0001.md:17` (§1.4). Fix: angle everywhere; kind annotations
become `fn first<T, N: Nat>(…)` (grammar `generic-param` already allows
`: bound-list`, `GRAMMAR.md:198-199`).

### 3.5 MAJOR (spec) / BLOCKER (legal fixtures) — square annotation forms with no grammar production

Not type generics, but square-bracket forms GRAMMAR does not contain
(`[` is index/slice/list only, `GRAMMAR.md:269-272,660`):
`alloc[Domain]`, `promote[Domain]`, `reshape[Target]`/
`reshape_checked[Target]`, `wcet[…]`.
Spec sites: `spec/SPEC-ALLOCATORS.md:7,11,38,63,116,173` (+:69-70 domain
namespace note); `spec/indexed.md:218,241` (+:7 disclaimer);
`spec/timers.md:12,417-418,525`; `conformance/ALLOC-MANIFEST.md:27,34`.
Legal-fixture sites: `alloc[…]` in ALLOC-legal-01:5, 02:4, 03:5-6,
04:9, 05:10, 07:4; `promote[Shared]` ALLOC-legal-02:6;
`reshape[…]` indexed_bytes_fixed:11, indexed_generic_shape:5,
indexed_reshape:8,10,12; `reshape_checked[…]` indexed_reshape_checked:10,16;
`wcet[…]` TIMER-legal-07:8,12,18 (§2.4). Illegal-fixture sites are
conflated the same way (e.g. `ALLOC-illegal-04:5, 05:4, 08:5, 09:9,
10:4, 11:9`). Fix: one DLOG decision — either adopt these as named
GRAMMAR productions (they are used as if canonical) or rename to a
decided form; do not leave fixtures depending on productions that do
not exist. Until decided, mechanical angle-ification (`alloc<Domain>`,
`reshape<Target>(x)`) is *not* obviously correct for `alloc`, whose
operand is a domain value, not a type — flag for the grammar owner,
don't guess.

---

## 4. No-suffix numerics — OK

Grep `\b\d[\d_]*(i8|i16|…|u64|f32|f64|isize|usize)\b` and
`\d[\d_]*_(i8|u8|…)\b` over spec+conformance: **0 hits** in code or
prose examples. `isize`/`usize` word hits (5) are all canonical
negations: `spec/GRAMMAR.md:126,668`, `spec/SPEC-0001.md:18`,
`spec/indexed.md:320-321`, `spec/text.md:6` (Appendix B). The one
suffixed literal in the corpus is inside a *diagnostic definition*
describing the error (`255u8` example, DIAGNOSTICS snapshot App. C) —
not a conflict. Fixtures correctly use bare literals + typed contexts
(e.g. `capacity: 8`, `let a: Array[i64, 3]` pre-rename §3).

## 5. Unicode 17 — OK (one MINOR naming drift)

Grep `Unicode\s*\d|16\.0\.0|17\.0\.0`: only canonical 17.0.0 pins —
`spec/SPEC-0001.md:19`, `spec/GRAMMAR.md:69`, `spec/text.md:3`. No
16.0.0/15.x pin anywhere in spec or fixtures. MINOR:
`spec/text.md:7-8,51` puts grapheme segmentation in "`std.text` only",
whereas DLOG says stdlib-only (`std.unicode`)
(`spec/SPEC-0001.md:19`) — module-name drift, not a pin conflict; align
the name in one place. (Adjacent, out of the seven audited topics:
`spec/text.md:6-7` deliberately respells `str` as `Str` vs
`GRAMMAR.md:126` `str` — noted, not scored here.)

## 6. Formatter 4/100 — OK in substance

No normative "indent 2 / width 120" anywhere; the only hit is the
rejected column `spec/SPEC-0001.md:20`. GRAMMAR defers numerically to
that row (`GRAMMAR.md:43-46`). Measured over `conformance/**/*.nova`:
leading-space counts are exclusively multiples of 4
(`{4:475, 8:215, 12:17, 16:2}` lines, 0 tabs) — fixtures are already
4-indent. No *code* line exceeds 100 chars. MINOR: 30 comment lines
exceed 100 (all `//` header/EXPECT comments, e.g.
`conformance/illegal/ALLOC-illegal-01-unknown-site.nova:2` len 193;
full list reproducible via Appendix A command) — whether the formatter
rewraps comments is unspecified by SPEC-0001/GRAMMAR; either exempt
comments explicitly or rewrap fixture headers when the formatter lands.
Not a blocker: no fixture *code* violates 4/100.

## 7. Visibility pub-only — OK

Grep `pub\s*\(`: 3 hits, all canonical negations —
`spec/GRAMMAR.md:177,662`, `spec/SPEC-0001.md:21`. No `pub(crate)`/
`pub(super)`/`pub(self)`/`pub(in …)` use in any spec signature or
fixture. Plain `pub` uses are conforming (`spec/actors.md:41-54`,
`spec/parallel.md:37-43`, `spec/timers.md:47-57,167-172,242-245,354-358`);
conformance fixtures use no `pub` at all (0 hits), consistent with
absence = module-private schematic entry points. No fix.

---

## Appendix A — grep evidence (reproducible)

Run from `/home/sifr/sifr-dev/Nova`. Python inventories used for the
tables above are equivalent to these shell patterns (line-disposition
by hand per §header false-positive rule):

```sh
# Model B (57 hits snapshot incl. rejected-mentions; dispositioned §1/App.B)
grep -rnE '\b(async|await)\b|Task[[]|Task<|\bFuture\b' spec/*.md conformance/
grep -rnE '\bspawn +[A-Za-z_][A-Za-z0-9_]*\(' conformance/        # spawn-call form: 9 hits (§1.1/1.2)
# Effects atoms (42 spawn / 26 clock / 4 async / 2 io in !{...}; §2)
grep -rnE '!\{[^}]*\b(spawn|clock|async|io)\b' spec/*.md conformance/
# Square generics (275 spec+conformance lines matching the type-name set; §3)
grep -rnE '\b(Result|Option|Vec|List|Shared|SendOwner|Sealed|Cell|ActorRef|Array|Tensor|Bytes|chan|AskError|TimeoutError|RetryError|PeriodicError|Transfer|Share|Handle|Chan)[[]' spec/*.md conformance/
grep -rnE 'Result<' spec/*.md   # angle: GRAMMAR/SPEC-0001 (+swarm specs) only
grep -rnE '\b\d[\d_]*(i8|i16|i32|i64|i128|u8|u16|u32|u64|u128|f16|f32|f64|isize|usize)\b' spec/*.md conformance/  # §4: 0 code hits
grep -rnE 'Unicode *[0-9]|16\.0\.0|17\.0\.0' spec/*.md conformance/  # §5: 17.0.0 only
grep -rnE 'pub[ ]?\(' spec/*.md conformance/   # §7: rejected-mentions only
python3 -c "import pathlib; [print(p, len(l)) for p in pathlib.Path('conformance').rglob('*.nova') for i,l in enumerate(p.read_text().splitlines(),1) if len(l)>100]"  # §6: comments only
```

## Appendix B — checked, NOT conflicts (rejected-mentions / canonical negations)

- `spec/GRAMMAR.md`: :85-87 (reserved async/await/effects for E2001-E2003),
  :118-126, :177, :236-237, :656-668 (§9 rejected-forms table incl.
  `Task[T]`, square `Result[T,E]`, `pub(crate)`, suffixes, coarse atoms),
  :673 worked example is fully canonical. (Trivial doc drift: checklist
  cites effects as "§3.4" at :17; the section is §3.2 at :213 — MINOR,
  unscored.)
- `spec/SPEC-0001.md`: :11 rejected column (`T !E`, try/catch…), :16
  "NO `async fn`…`Task[T]`/`Future`" phrasing, :26 `Result[T,E]` angle.
- `spec/actors.md:74` first clause + `:79` ("no `await` inside a v1
  handler") — correct negations (residue is only :74-75 "async code").
- `spec/SPEC-ALLOCATORS.md:78-83` legacy `Transfer`/`Share` names as
  NOVA-A002 diagnostics (brackets still §3.2).
- `spec/flow.md:7,50,63,386` (App. C): all hits critique older
  `Option[T]` spellings — compliant in substance.
- `spec/DIAGNOSTICS.md` (App. C): PARSE006-011/EFFECT001/NUM003 rows
  *define* the migration diagnostics for exactly these rejected forms.
- `spec/race.md:19-21,29` (App. C): declares Model B + atom mapping —
  compliant framing; only :234-235 square signatures conflict (§3.3).
- `spec/NVIF.md` + all `.nvif` fixtures: no audited-topic forms present.
- `sync`/`alloc` atoms (§2): retained canonical atoms — their frequency
  is not a finding.

## Appendix C — snapshot & concurrent-addition caveat

The swarm was still writing during this audit: `spec/DIAGNOSTICS.md`,
`dynamic.md`, `flow.md`, `optimizer.md`, `race.md`, `scope-cleanup.md`,
`trace.md` and `conformance/legal/dynamic_*.nova` appeared mid-audit,
and `spec/timers.md` gained a line near TC-D4 (line numbers in §1.3/§2.2
are post-shift). Snapshot at 15:37 EET: SPEC-0001 35 lines
sha256[:10]=`8b720c4279`, GRAMMAR 700 `8ea07ffd70`, actors 196
`7536c932cd`, parallel 228 `31d7b25dbf`, SPEC-ALLOCATORS 220
`b480adaed9`, indexed 332 `3300037cf6`, text 142 `014f67ad1d`,
timers 528 `acce06233b`, NVIF 213 `45706926d4`. Findings for the
swarm-added files are marked (App. C) and limited to grep-verifiable
code lines; re-run Appendix A after the swarm settles and refresh lines
before acting on App.-C rows. The seven-topic verdicts for the original
nine-file slice set do not depend on those files.

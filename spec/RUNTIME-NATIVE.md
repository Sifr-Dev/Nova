# Nova Native Runtime — Stackful Cooperative Tasks (v1 design)

Status: **design only for the native emitter**. This file specifies how the
Model B concurrency semantics (`spec/SEMANTICS.md` §6–§8, `spec/race.md`)
map onto a native x86-64 Linux runtime emitted by the S1 codegen. It does
not claim any native runtime exists today (§1 is the implemented/design
ledger). Local IDs `RN-*`. Normative neighbours win on conflict:
`SEMANTICS.md` (abstract machine), `race.md` (HB/WFG), `timers.md`
(deadlines/clock), `BOOTSTRAP.md` §8 (frozen syscall whitelist),
`SPEC-ALLOCATORS.md` (heap domains). Where the Python simulator
(`src/runtime/scheduler.py`) diverges from SEMANTICS, this file says so
explicitly and follows SEMANTICS (§1.2), except one listed point (§5.4).

## 0. Key decisions (summary)

| # | Decision | Rationale / authority |
|---|---|---|
| RN-D1 | **One OS thread, stackful tasks.** Each Nova task owns a private stack; switching is a cooperative `call` at checkpoint stubs only. No preemption, no signals, no async callbacks in v1. | Deterministic single-worker scheduler, SEMANTICS SM-C1 (571-597); work-stealing/OS threads rejected v1 (`DLOG-FREEZE.md:1353-1364`). |
| RN-D2 | **No `clone`/`clone3`/`futex`/`fork` syscalls, ever in v1 runtime.** Task creation is `mmap`+context initialisation on the existing thread. | Frozen whitelist deliberate absence, `BOOTSTRAP.md:430-437`; audit obligation `DLOG-FREEZE.md:1366-1371`. |
| RN-D3 | **Retain-head stamp queue**, not naive FIFO re-enqueue per checkpoint. A non-blocking checkpoint does not reschedule the head task. | SEMANTICS SM-C1 step 2 (583-588). Sim's segment/FIFO shape differs observably (§1.2a). |
| RN-D4 | **Cancellation/deadline delivered as ordinary `Err` values** at checkpoints (SM-X2), never as exceptions/longjmp. | SEMANTICS SM-X2 (532-547), SM-C3 flattening (702-725). Sim raises Python exceptions (§1.2b). |
| RN-D5 | **Λ (cleanup stack) lives in a per-task RuntimeHeap vector**, not on the task stack; trap unwind runs on the trapping task's own stack. | Pops must survive Ξ discard and run as sub-computations, SM-R1/R8 (339-371, 487-522); §8 trap machine (847-885). |
| RN-D6 | **Two clock builds.** Default conformance/replay build: virtual clock, zero clock syscalls. Live build: `clock_gettime(CLOCK_MONOTONIC)` + `nanosleep` park — **contingent on a DLOG amending BOOT nr35** (§9.3). | TC-0.3 fake clock (`timers.md:31-36`); BOOT nr35 is harness-only today (`BOOTSTRAP.md:405`). |
| RN-D7 | **WFG abort = youngest victim only**, survivors keep running. The simulator's abort-all is a known delta to be aligned or fixture-pinned (§7.4). | SM-C6 (823-845), `race.md` RC-WFG (435-505). |
| RN-D8 | **Task stacks are fixed-size, cached, never grown.** Overflow is a guard-page SIGSEGV in v1 — an honestly recorded gap, not a trap (§8.4). | No signal-handler syscall is whitelisted; depth caps are unpinned in S1 too (`src/s1/README.md:393`). |

## 1. Implemented vs designed-only

### 1.1 Implemented today

| Piece | Where | What exists |
|---|---|---|
| Abstract semantics | `spec/SEMANTICS.md` | SM-C1 scheduler, SM-C2 spawn/outcomes, SM-C3 scope/join protocol, SM-C4 channels, SM-C5 select, SM-C6 shield/WFG (571-845); SM-X cancellation (524-559); trap machine (847-885). Determinism is a conditional sketch, SM-D1/D2 (891-980). |
| Race/WFG spec | `spec/race.md` | RC-CW wait graph (370-433), RC-WFG youngest-victim abort (435-505), RC-HB edges (137-236). Conjectures conditional on A1–A7, none discharged (507-591). |
| Python simulator | `src/runtime/scheduler.py` (1369 lines) | Generator-based tasks, FIFO ready deque (866), virtual clock with `(deadline, seq)` firing (1111-1140), scope/spawn/join (472-558), shield + latch checkpoints (676-686), bounded `Chan` cap≥1 (265-276), fair select with tie-only cursor (782-830, 1321-1369), timer generation guards (328-373), audit `trace` list of `(name,event)` (876). |
| Simulator tests | `tests/test_scheduler.py` | Spawn-order determinism, ABAB select, cancel/shield LIFO cleanup, first-error sibling cancel, virtual-timer order, bounded handoff, join-cycle/blocked-recv deadlock (loose assertions, §1.2c). |
| Native asm encoder subset | `src/s1/asm.nova` | `asm_push_r64`/`asm_pop_r64` incl. R8–R15 forms (220-242); Stage-5a extensions ([base+disp], cmp/test, leave) per header (1-10). |
| Native codegen skeleton | `src/s1/codegen.nova` | SysV ≤6 register args, `[rbp-8*slot]` locals, RAX/RCX expression machine (27-39). **No concurrency, no heap/`mmap` runtime, trap stub exits 101 immediately** (77-89). |
| Frozen syscall whitelist | `spec/BOOTSTRAP.md:380-451` | BOOT + USER tiers; nr 9/10/11/12 mmap-family, 228 clock, 35 nanosleep (harness-only), 231 exit_group. |
| Stage plan | `spec/DLOG-FREEZE.md:1336-1371` (B22, *proposed*) | Stage 4: accept+charge Model B, execution registry-unsupported. Stage 7: emit scheduler, strace audit no clone/futex. |

### 1.2 Simulator deltas the native runtime must NOT inherit

These are recorded so differential tests (§12) pin them consciously:

- **(a) Ready discipline.** Sim runs one generator segment per dequeue and
  re-appends on every yielded op (`_run_segment` 982-1002; buffered send
  re-enqueues the sender, `_op_send` 1231-1237), so another ready task can
  run between a committed send and the sender's next observable action.
  SM-C1 retains the head until block/finish (583-588). Native: RN-D3.
- **(b) Delivery forms.** Sim raises `Cancelled`/`DeadlineExceeded`/
  `TaskFailed`/`DeadlockError` exceptions (`_checkpoint` 676-686, `join`
  732-751). SEMANTICS delivers `Err(.Cancelled)`/`.Cycle` as values and
  `FailErr` only where no `Result` slot exists (SM-X2, SM-C3). Native: RN-D4.
- **(c) Deadlock.** Sim detects only join cycles at block time (1176-1201)
  and otherwise `_abort_all`s every task with `DeadlockError` (977-980,
  1037-1045). SEMANTICS/race require closed-set computation and
  youngest-victim abort with survivors proceeding (SM-C6; RC-WFG1-4).
  Sim tests accept `(DeadlockError, TaskFailed)` loosely
  (`test_scheduler.py:419-420,430-431`).
- **(d) Scope winner.** Sim `_scope_winner` applies a global class order
  trap > deadline > non-cancel > cancelled (`scheduler.py:592-606`).
  SM-C3 primary selection is slot-dependent: `InMotion(FailErr)` beats
  child errors; `Trapping` beats all; under a tentative value the first
  undelivered error **in spawn order** wins (649-664). Native follows SM-C3.
- **(e) Select losing payloads.** Sim disarms losing timer arms only
  (812-816); payload drop glue does not exist in Python. Native: losing
  `send` payloads drop in reverse arm order at commit (SM-C5 step 2).
- **(f) Anti-barging holes (latent).** Sim `_op_send` appends to a
  non-full buffer without checking `sendQ` empty (1231), and `_case_ready`
  for send ignores queued plain senders (1324-1326). Under sim's
  invariants (sendQ nonempty ⇒ buffer full, SM-C4 730-731) this is
  unreachable today; native makes the check explicit (§6) so
  cancel/select-deregistration paths cannot create a barging window.
- **(g) Cleanup granularity.** Sim `defers` is a flat per-task list run
  only at completion (`_complete` 1019-1028). SEMANTICS pops Λ entries at
  every block/statement/loop boundary and during any unwind (SM-R1-R3).
  Native Λ is the full interleaved stack (§8.1); sim is observably wrong
  for mid-task defer ordering and is not the model here.

### 1.3 Designed only (this file)

Native stackful contexts and switch asm (§3–§4); stamp-order ready queue
and scheduler loop (§2); checkpoint stubs delivering values (§5);
intrusive FIFO wait queues with anti-barging (§6); provider registry and
WFG abort-unwind mode (§7); heap Λ + `rt_unwind`/`rt_trap_enter` (§8);
clock-mode split and syscall usage table (§9); trace/replay harness (§12).
Nothing in §2–§12 exists in `src/s1/` today; B22 records "no emitter
exists" (`src/s1/README.md:399`).

## 2. Deterministic scheduler (native)

### 2.1 State

Scheduler struct (RuntimeHeap, sole instance):

```
u64 stamp_counter, spawn_counter (= next spawnSeq), reg_seq, block_counter
Task* current, ready_head, ready_tail        // FIFO == stamp order, see below
Task** tasks_by_spawnseq (growable vec)      // spawnSeq is the index
TimerHeap timer_heap                         // min-heap keyed (deadline_ns, reg_seq)
u64 vnow_ns                                  // virtual clock (replay) / last sampled (live)
u8  clock_mode                               // 0=replay/virtual, 1=live/monotonic
u8  exit_code, trace_enabled
TaskCtx* stack_cache[128] ..                 // §3.2, LIFO
```

`Task` returns to §3.3 for the full layout. Key counters mirror sim
(`_task_seq/_reg_seq`, `scheduler.py:871-874`) but `spawnSeq` (root = 0,
SEMANTICS SM-C1 595-597) is the identity used for WFG victim choice and
scope handle order; sim's per-scope `spawn_index` (383-388) is retained
only as the scope-local position.

### 2.2 Ready order = stamp order = queue order

Stamps are assigned from `stamp_counter` at the transition that makes a
task ready (spawn, wake, timer fire, oracle deliver), strictly
increasing, never tied — SM-C1 (573-576). Because stamps are minted in
enqueue order, sorting by `(stamp, spawnSeq)` is exactly FIFO append
order. The running task is **not** in the queue and retains its stamp
(RN-D3); it remains the logical head until it blocks, finishes,
join-waits, or executes explicit `yield_now` (sim spelling
`scheduler.py:689-693`, a voluntary checkpoint; SEMANTICS core has no
`yield_now` — native treats it as `sleep(0)`-class checkpoint and
re-stamps to the tail). This is the one deliberate native extension of
the SM-C1 step rule: the abstract "one micro-step then re-pick head"
collapses to "run until block/finish/yield" because micro-steps between
checkpoints are unobservable to other tasks under single-worker
execution (cf. sim header 5-9).

### 2.3 Main loop

```
loop:
  if stop_requested: exit_group(exit_code)          // root done / double trap
  if current not in READY/RUNNING:                   // pick head
      current = dequeue_ready_head()                 // smallest stamp
  run current until it calls rt_block(rt_switch) or rt_finish
      (checkpoint stubs that commit without blocking return in place)
  on block/finish/yield: mark state, switch (or exit if no next)
  if ready empty and current blocked/done:
      if timer_heap has valid reg: advance clock (§9.3) to earliest
          deadline, fire due in (deadline, reg_seq) order -> wake (fresh stamps)
      else if blocked tasks exist: WFG step (§7)     // may abort victim
      else: halt                                     // quiescent-terminal
```

Scope-protocol steps (SM-C1 rule 4, 591-593) execute atomically inside
the triggering task's finish/block transition — never as a separate
switch — matching sim's `finish()` running inside the host segment
(`scheduler.py:510-558`) in effect, but with SM-C3 primary selection
(§1.2d). Timer-heap validation mirrors sim `_reg_valid` (1085-1099):
registrations carry `(task, block_id, generation)` and stale entries are
dropped silently (TC-S2 generation guard, sim `Timer` 328-373).

### 2.4 Oracle step

External effects/timer wakeups enter only through the Ω step (SM-C1
rule 1, 578-582): in replay builds Ω timers are derived from the virtual
clock (deterministic, nothing to record); in live builds each wakeup
decision is trace-recorded (§12.3) so replay can feed it back. No other
input channel reaches the scheduler: user `read`/IO builtins execute in
the running task's segment as ordinary blocking BOOT-tier ops (§9.4),
exactly as sim's injected effects do.

## 3. Stackful task frames

### 3.1 Stack allocation

Per task, one `mmap` (nr 9, `MAP_PRIVATE|MAP_ANONYMOUS`, `PROT_READ|WRITE`):

```
total = GUARD_PAGE (4096, PROT_NONE via mprotect nr 10) + USABLE (1 MiB)
layout (low -> high addresses):
  [base, base+4096)            guard page, PROT_NONE
  [base+4096, top)             usable stack, grows down from top
  top-8                        Task* slot (trampoline arg, §3.4)
  top-8-56 .. top-16           saved-reg image + resume RIP (§4.1)
```

Page size is the REF-1 x86-64 Linux constant 4096 (BOOT §9 baseline;
`mmap` returns page-aligned base regardless). The 1 MiB usable size is a
REF-1 tuning constant, recorded in the build manifest (§12.3), not a
language promise: programs must not observe it (no stack introspection
in core). Stacks are `RuntimeHeap` allocations for domain accounting —
compiler-generated task-block backing is RuntimeHeap
(`SPEC-ALLOCATORS.md:174-176`); `mmap` failure at spawn is
`Err(AllocError)` abortive delivery at the spawn site (§9.2), per
allocation-failure classification (SEMANTICS §10, 1022).

Finished stacks go to a LIFO cache (cap 128; excess `munmap` nr 11 at
deterministic eviction points). Reuse is safe only after the finish
protocol (§5.2) has copied the outcome out and emptied Λ — a cached
stack may be handed to a new task whose spawnSeq is unrelated; nothing
observable may reference the old contents (§10).

### 3.2 TaskCtx (switch save area)

```
offset  size  field
+0      8     saved_rsp        // authoritative; points at saved-r15 slot, §4
+8      256   xmm_save[16]     // xmm0..15, 16B each, movups
+264    8     (padding to 16-alignment)
sizeof = 272, align 16
```

`TaskCtx` is embedded at offset 0 of `Task`. Callee-saved integer
registers are **not** stored here: they live in the task-stack image
(§4.1), single authoritative copy. XMM registers are stored here because
pushing 256B on-stack per switch buys nothing in v1 and the ctx block
makes abort/debug inspection trivial. FP control (MXCSR/x87): global to
the sole OS thread, SSE2-baseline codegen never changes it per task —
no per-task FP environment in v1 (recorded non-goal; float ops follow
SEMANTICS §4 strict-IEEE with no FMA/reassociation, SM-0.3).

### 3.3 Task struct (scheduler metadata, RuntimeHeap)

```
TaskCtx ctx;                       // +0, §3.2
u64 spawn_seq, ready_stamp, block_id;
u64 stack_base, stack_top, stack_total;
u8  state;        // READY RUNNING BLOCKED JOINWAIT DONE ABORTING
u8  block_kind;   // NONE JOIN SEND RECV SELECT SLEEP TIMER SCOPE
u8  latch_cancel, trap_mode;       // trap_mode: 0 normal 1 trapping
u8  in_abort_unwind, in_trap_unwind;
u32 shield_depth;
Task *ready_next;                  // intrusive ready queue
WaitNode wait;                     // embedded single-block wait record, §6.1
Task *parent; ScopeState *scope;   // owning scope (null for root)
u64 *deadline_stack, n_deadlines;  // effective = min, TC-D3 (timers slice)
ΛEntry *lambda, n_lambda, cap_lambda;   // §8.1
SelectCursor *cursors, n_cursors;       // (site_id -> u32), §5.4
ScopeState **scope_stack;               // dynamic extent, topmost = spawn target
Outcome outcome;                   // tag + sealed value slot, §5.2
u64 wake_reason;                   // EVENT CANCEL DEADLINE DEADLOCK ABORT
TrapSite pending_trap_site;
... payload_slot for blocked send (§6.3)
```

This mirrors sim `_Task` (421-450: `shield_depth`, `deadline_stack`,
`scope_stack`, `defers`, `block_id`, `waiting_on`, `wake_reason`) plus the
SEMANTICS A record fields (SM-E1 166-185: Ξ is the native stack itself,
Λ, ρ is `[rbp-slot]`s, κ cursors, shieldN, latch, trapMode, status).

### 3.4 Fresh-task image and trampoline

At spawn, after `mmap`/`mprotect`:

```
top = base + total
[top-8] = Task*                        // trampoline argument slot
rsp = top - 8 - 56                     // 7 slots below it, §4.1 image
[rsp+0 .. rsp+47] = 0                  // r15 r14 r13 r12 rbx rbp images
[rsp+48] = &task_trampoline            // resume RIP slot
ctx.saved_rsp = rsp; ctx.xmm_save = 0; // callee-saved regs enter as 0
```

`task_trampoline` (internal ABI, entered by `ret` from the switch
epilogue, so `[rsp] = Task*`):

```
task_trampoline:                       // rsp -> Task* slot
  mov rdi, [rsp]; add rsp, 8           // rdi = Task*
  mov [rel current_task], rdi
  call task_body_entry                 // compiled spawn block; Task* in rdi,
                                       // captures already placed by spawner code
  // returns only via task_finish in normal flow; if it returns:
  jmp rt_task_finished_from_trampoline // seals outcome, switches away, never ret
```

Alignment: `top` is page-aligned; `rsp=top-64` at trampoline entry is
16-aligned after the `ret`+slot pop sequence above (entry rsp ≡ 0 mod
16), and `task_body_entry` is called with the usual SysV entry
convention by inserting it as a normal `call` from the trampoline. The
trampoline is hand-emitted asm in the runtime (new encoder helpers
needed: `movups` load/store, `[rel]` global access — the current encoder
covers push/pop/call/ret/syscall and [base+disp] forms,
`src/s1/asm.nova:1-10,220-256`; `movups` and RIP-relative global store
are Stage-7 encoder additions, §11).

## 4. Context-switch asm plan

### 4.1 Routine

Signature (internal ABI): `nova_ctx_switch(prev: TaskCtx* in rdi,
next: TaskCtx* in rsi)`. Called only from checkpoint/finish stubs.
Entered with the return address to the stub's resume point on prev's
stack. Exits by `ret` into next's resume point (or trampoline).

```
nova_ctx_switch:
    push rbp
    push rbx
    push r12
    push r13
    push r14
    push r15
    mov  [rdi], rsp              ; saved_rsp -> r15 image slot
    movups [rdi+8],   xmm0       ; ... xmm1..xmm15 at +24, +40, ... +248
    ...
    mov  rsp, [rsi]
    movups xmm0, [rsi+8]         ; ... all 16
    ...
    pop  r15
    pop  r14
    pop  r13
    pop  r12
    pop  rbx
    pop  rbp
    ret                            ; pops resume RIP / trampoline addr
```

Stack image at switch-out (prev), ascending addresses from saved_rsp:

```
+0 r15  +8 r14  +16 r13  +24 r12  +32 rbx  +40 rbp  +48 resume RIP
```

Correctness: the six pushes put callee-saved state below the `call`
return address; `saved_rsp` captures the post-push rsp; restoring pops
in reverse and `ret` consumes the resume RIP — exactly the image §3.4
preloads for a fresh task (there, the pushes are faked with zeros and
the RIP slot holds the trampoline). Caller-saved registers
(rax rcx rdx rsi rdi r8–r11, all xmm by SysV) need no save *provided*
the codegen contract in §4.2 holds; xmm are saved anyway (§3.2) so user
float code has no extra spill burden across checkpoints.

No other machine state exists to save in v1: no TLS (no
`set_thread_area` in whitelist — emitted code must not use TLS), no
signal masks (no signal handlers), FS/GS unused, direction flag clear
by SysV convention and never set by emitted code.

### 4.2 Codegen contract at checkpoint call sites

A checkpoint is a real `call` to a stub (§5.1); the SysV caller-saved
set is dead across the call. Compiler obligations:

1. Any value live across a checkpoint must reside in a stack slot
   (`[rbp-8*slot]`, current codegen shape `codegen.nova:27-39`), a
   callee-saved register if the allocator assigns one (current skeleton
   assigns none — rbx/r12–r15 are encoder-available but unused by user
   code today), or in xmm (saved by the switch, §4.1). The current
   RAX-result/RCX-scratch expression machine must spill or reload
   around checkpoint calls — pushes around the call are sufficient
   (seed style already pushes args/results, `codegen.nova:28-31`).
2. Red zone: at the `call`, bytes below rsp are dead (the call makes
   the function non-leaf); the switch's pushes may overwrite them.
   No live red-zone data may cross a checkpoint call.
3. `rbp` chain describes *user* frames only; the switch pops the saved
   image and `ret`s, so no frame-pointer surgery is needed. (Current
   codegen uses `[rbp-slot]` locals with `leave; ret` epilogues,
   `codegen.nova:21-22` — compatible unchanged.)
4. Checkpoint stubs preserve all callee-saved registers they use
   (ordinary SysV callee obligation); the switch itself is the only
   place rbx/r12–r15 images are written.

If a future allocator assigns user values to rbx/r12–r15, the plan is
unchanged (they are saved/restored); if it later wants caller-saved
values live across checkpoints without spills, the switch would need to
save rax/rcx/rdx/rsi/rdi/r8–r11 too — rejected for v1 (spills are the
simpler, auditable rule).

## 5. Checkpoint protocol: spawn/join/scope/select/shield/cancel

### 5.1 Generic checkpoint stub order (SM-X2)

Every checkpoint op (send/recv/join/select/sleep/timer-wait) compiles to
a call sequence in this exact order (SM-X2 532-547):

```
1. evaluate descriptors L-to-R (SM-E2); for send/select-send, move the
   payload into an op descriptor slot (source place disarmed, §10)
2. try_commit: if the op is already satisfiable -> commit atomically,
   return the Ok/value form; cancellation is NOT delivered for this op
3. else if latch_cancel && shield_depth==0 && trap_mode==Normal
        && !in_abort_unwind:  ->  return/deliver Err(.Cancelled) form
        (deadline analogue: effective deadline <= now, TC-D5, if the
         timers slice is in the build; deadline check after ready poll,
         timers.md:114-121)
4. else if in_abort_unwind:   ->  return Err(.Cycle) immediately (§7.3)
5. else: register wait (block_id++), state=BLOCKED, rt_block_and_switch
```

Step 4 placement: abort-unwind is checked before blocking but after
commit/cancel semantics of the *host* outcome — the victim's op must
never block or re-register (SM-C6 step 2, RC-GC7 `race.md:354-358`).
Trap unwind sets the equivalent suppression for cancellation (SM-X4,
557-559): step 3 is skipped while `trap_mode != Normal`; commit attempts
in trap cleanup still run normally (cleanup code is ordinary code,
SM-U1) except they may not *recover* the trap outcome.

### 5.2 Spawn and finish

`spawn{}` (SM-C2 601-614), parent segment, no switch:

1. Evaluate captures per checker κenv; move-captures write the child's
   capture slots and disarm+poison parent places (debug, §10).
2. Allocate `Task` (RuntimeHeap) + stack (§3.1). `mmap` failure →
   `FailErr(AllocError)` at the spawn site (§9.2); no handle minted.
3. `spawn_seq = spawn_counter++`; build §3.4 image; outcome slot
   allocated sized to the block tail type T.
4. Append handle to the enclosing `ScopeState.handles` (topmost
   `ScopeM` in *this* task's Λ — spawn is lexically inside `scope{}`
   or a statically rejected program, SM-C2/NOVA-SYNC001).
5. Fresh stamp, enqueue ready tail. Deliver `Handle<T>` (a RuntimeHeap
   record `{task, scope, spawn_index, delivered=false}`; sim analogue
   `Handle` 380-406). Parent keeps running (RN-D3).

Child finish (`rt_finish(task, outcome_kind, sealed_value)`), called
from trampoline return or from unwind completion:

1. Copy sealed value bytes into `outcome` slot (value already sealed
   into the outcome slot by code before Λ pops, SM-R1 sealing
   351-357 — finish must not touch the task stack after this).
2. Wake join/select-join waiters in registration order (valid
   `block_id` only), fresh stamps in that order (sim `_complete`
   1030-1035 analogue).
3. If this was the last unfinished child of a `JoinWait` scope, mark
   the host ready (fresh stamp); join completion itself runs when the
   host resumes (§5.3 step 5), as a sub-computation on the host stack.
4. Push stack to cache, state=DONE, switch to head. Never returns.

### 5.3 Scope exit and explicit join (SM-C3)

Scope entry pushes `ScopeM` + `BlockM` on Λ and allocates
`ScopeState{handles=[], phase=Body, slot}` (SM-C3 633-637). Scope exit
runs entirely in the host task:

1. **Close.** Seal pending outcome (`Tentative(v)` / `InMotion(ω)` /
   `Trapping(site)`) into the scope slot; phase := Joining. (643-648)
2. **Primary selection** — pure function of slot + stored child
   outcomes, implemented verbatim from SM-C3 step 2 (649-664): Trapping
   highest; `InMotion(FailErr)` next (child errors audit-only);
   tentative/`Ret` scans handles **in spawn order** for the first
   undelivered error (`Failed`, `Done(Err)`, `Deadlocked`→`.Cycle`);
   `Cancelled` ranks last. Replacement of a tentative slot schedules
   its drop (step 5). (Sim's `_scope_winner` is superseded, §1.2d.)
3. **Sibling latch.** If primary is an error/trap/`FailErr`: set
   `latch_cancel` on every unfinished child; wake each blocked
   unshielded child with reason CANCEL so it delivers at its current
   checkpoint (SM-X2 rule 2 via §5.1 step 3); shielded children keep
   running and deliver after shield exit. (673-679; sim `Scope.cancel`
   496-507 analogue, but delivery is by value-form not exception.)
4. **Auto-join.** Host state := JOINWAIT(scope), block; resumed only
   when every child is DONE (Λ empty; a Trapped child counts done only
   after its §8 unwind completes). (680-685)
5. **Completion** (host resumes; one scheduler-serialised sequence):
   replacement drop if any (host sub-computation), pop host `BlockM`
   entries LIFO, remove `ScopeM`, deliver primary ω (699-697 text:
   `Val` resumes Ξ; `Ret`/`FailErr`/`Brk`/`Cont` continue SM-R8 unwind;
   `Trapping` resumes trap unwind below ScopeM). Host-frame cleanup
   observes a quiesced scope; children's Λ never pop parent entries
   (SC-J4, 699-700).

Explicit `handle.join()` (SM-C3 702-725) at §5.1 order:

| Child state | Result |
|---|---|
| `Done(v)`, T=`Result<T',E>` | consume h; value `v` (so `Done(Err e)` → ordinary `Err(e)`, caller decides via `?`) |
| `Done(v)`, T other | consume h; value `v` |
| `Failed(e)`/`Cancelled`/`Deadlocked` | consume h; T=`Result` → `Err(e)`/`.Cancelled`/`.Cycle` value; T non-Result → abortive `FailErr(e)` into joiner (static channel required, else ill-formed) |
| `Trapped(site)` | consume h; joiner enters `rt_trap_enter` (§8) — never flattened |
| unfinished, latch deliverable | `Err(.Cancelled)` form; h consumed iff joiner resumes normally with the value, retained for auto-join iff the delivery propagates abortively (717-722) |
| unfinished otherwise | block JOIN (AND-edge provider = child, §7.1); wake on finish/latch/WFG |

Second join / use-after-scope-exit is static (linear handle,
NOVA-LIN001/NOVA-SYNC002), never a runtime step.

### 5.4 Select

Per SM-C5 (759-811), native shape:

1. **Entry poll.** Evaluate descriptors L-to-R into a heap SelectRecord
   (payloads moved into the record). Compute ready set R with §6.2
   readiness predicates. Polling registers nothing, creates no HB edge
   (RC-HB5).
2. **Commit.** If R≠∅: rotate R from per-(task, site) cursor κ (cursor
   storage §3.3; site ids are static compile-time numbers — SM-D
   precondition "same static site numbering", 915-917). Choose first
   ready in rotation; **advance κ past winner iff |R|≥2** (tie-only,
   775-776 — sim 803-811 identical). Commit that arm as one §6 step;
   drop losing send payloads in **reverse arm order** on the selecting
   task's stack, *before* the winner arm-result evaluates (780-782).
3. **Cancel vs default (reconciliation).** If R=∅: cancellation/deadline
   test (§5.1 step 3) **before** the `_` default arm. Authority:
   timers TC-D5 ready-poll-then-check order (`timers.md:114-121`) and
   sim test pinning default-does-not-suppress
   (`test_scheduler.py:172-207`; sim code 818-825). SM-C5 step 3 text
   (788-791) is ambiguous against SM-X2; this file adopts
   ready > cancel/deadline > default and raises a DLOG confirmation
   (§13). Inside `shield{}` the cancel test is suppressed and default
   commits normally.
4. **Block.** Register one SelectReg per armed chan in each chan's
   select-waiter FIFO (§6.1), atomically with the block step; state
   BLOCKED/SELECT. Any commit on an armed chan wakes the selector
   (fresh stamp). On resume, re-poll steps 1–2 over the **frozen**
   descriptors (no re-evaluation), deregistering all arms atomically
   with the commit (798-804). A wakeup racing a latch delivery resolves
   to exactly one outcome by scheduler serialisation (SM-X2).

Fairness lemma (SM-C5 step 5, 805-811) is inherited unchanged: tie-only
rotation bounds bypass; sole-ready commits never advance κ.

### 5.5 Shield and latch sources

`shield{}` pushes `ShieldM`, `shieldN++` on entry; any exit path pops
and decrements (SM-X3 548-556, SM-C6 815-819). Native: a Λ mark +
counter in Task (§3.3); zero switch cost. Delivery rule is entirely
§5.1 step 3's `shield_depth==0` test. Latch setters: scope protocol
(§5.3 step 3), timeout-family constructs (timers slice, above core),
watchdog (outside core). Tasks cannot latch each other directly
(SM-C6 820-822). Latch is sticky until task end (SM-X2 544-547).

## 6. Bounded channels: anti-barging

### 6.1 Runtime structures

`Chan<T>` is monomorphised per T (slot size + `drop_fn`):

```
Chan { u32 cap; u32 len; Slot *buf (ring, RuntimeHeap);
       WaitNode *send_head,*send_tail;      // FIFO plain senders
       WaitNode *recv_head,*recv_tail;      // FIFO plain receivers
       SelectReg *sel_head,*sel_tail;       // FIFO selectors, §5.4
       HolderVec send_holders, recv_holders;// §7.1 provider registry
       drop_payload fn }
WaitNode { Task* task; u64 block_id; Slot *payload; // send only, heap copy
           WaitNode *next,*prev; }          // doubly-linked: O(1) cancel removal
SelectReg { Task* task; u64 block_id; u32 arm; Chan* chan; *next,*prev; }
```

WaitNode is embedded in Task for plain send/recv (one outstanding block
per task, §3.3); payload slot is a separate RuntimeHeap copy so the
sender's stack temp can be disarmed at registration (SM-C4 732-733).
SelectReg records are per-block heap records owned by the selector's
SelectRecord. All queues are mutated only by the running task
(single-thread invariant, §10) — no internal locks exist.

### 6.2 Readiness predicates (single definitions, used by send/recv/select)

```
recv_ready(ch)  := len>0  OR  sendQ nonempty
send_ready(ch)  := recvQ nonempty(head valid)                       // direct handoff
                OR (len<cap AND sendQ empty)                      // ANTI-BARGE 1
                OR (len<cap there is no plain sender ahead)       // same as above
send_ready(ch) for select additionally requires: no earlier FIFO waiter.
```

Invariants (SM-C4 730-731): `len>0 ⇒ recvQ empty`; `sendQ nonempty ⇒
len==cap`. Native maintains them at every commit/deregistration point
and asserts them in debug builds (§12). Anti-barging rules:

- **AB-1 (plain send).** A send may use a free buffer slot only if
  `sendQ` is empty. If `sendQ` is nonempty it appends to the FIFO tail
  even if a slot is momentarily free (defensive; under the invariant
  this cannot differ, but cancel-deregistration between a recv-commit
  and sender-wake must never let a newcomer jump the queue — sim lacks
  this check, §1.2f).
- **AB-2 (select send).** A select send arm is ready only under
  `send_ready` above — never merely `len<cap`. A selector blocked on
  other arms does not reserve slots.
- **AB-3 (head-only admission).** Buffer admission after a dequeue
  admits exactly the `sendQ` head; receiver matching pops exactly the
  `recvQ` head (`_pop_valid_*` sim 1276-1292 shape, plus block_id
  validity). No scan-ahead for a "more ready" waiter.
- **AB-4 (selector wake ≠ commit).** Commits on a chan wake registered
  selectors (fresh stamps, registration order) but payloads move only
  when the selector itself runs and commits (§5.4 step 4). A plain
  sender arriving while a selector is merely *ready-to-run* follows
  AB-1 against the queues as they are at its own commit step —
  deterministic because commits are serialised (RN-D1).

### 6.3 Operations

`send(ch,v)` (§5.1 order; SM-C4 736-746):

1. Descriptors evaluated; payload moved to op slot, source disarmed.
2. If `recvQ` head valid: pop it, hand payload directly (`Ok(v)` value
   to its recv, wake fresh stamp), return `Ok(())`. (Select recv
   waiters are *not* handed payloads here; they are woken to commit —
   SM-C4 names only the plain-recv path; the buffer path below covers
   the slot case, and step 4 wake covers the rest.)
3. Else if `send_ready` (AB-1): enqueue to buffer ring, wake select
   waiters on ch, return `Ok(())`. Buffered send creates no edge to
   sender's later accesses (RC-HB4, `race.md:179-183`) — payload
   visibility is via the recv dequeue only.
4. Else (§5.1 step 3/4 first): block — append `(task,payload)` to
   `sendQ` tail, wake select waiters (a blocked sender makes recv arms
   ready), switch.

Cancellation/WFG-abort while in `sendQ`: unlink node; payload is
dropped by drop glue **on the victim task's stack** during its unwind
(recorded as `pending_payload_drop` in Task; executed at victim resume
before the `Err` value is delivered — no half-commit, SM-C4 743-746).

`recv(ch)` (SM-C4 747-757):

1. If `len>0`: pop head `v`; admit `sendQ` head only (AB-3): its
   payload moves to buffer tail (or direct if ring empty — same slot
   move), sender wakes `Ok(())`. Wake select waiters. Return `Ok(v)`.
2. Else if `sendQ` nonempty: take head payload directly, wake sender.
3. Else §5.1 steps 3–5: block on `recvQ` tail.

There is no close/EOF in core: empty recv with no live sender blocks
and is WFG-aborted if the wait closes (§7) — never `None`/`Err(Closed)`
(SM-C4 755-757).

## 7. WFG deadlock abort (native)

### 7.1 Provider registry

SM-C6/RC-CW1 need, per blocked task, its provider set. AND-edges are
singletons recorded at block time (`waiting_on` Task* for JOIN,
`waiting_scope` for JOINWAIT — sim `waiting_on` 443 analogue). OR-edges
need registrations: each `Chan` keeps `send_holders`/`recv_holders`
vectors of tasks that currently hold a usable endpoint (updated at
spawn capture, chan creation, handle move/send of a chan value, and
task finish). This is sound only under endpoint confinement (RC-CW4
`race.md:412-419`: endpoints exchange only within one structured scope
tree, NOVA-SYNC002 otherwise) — the checker duty that makes the runtime
registry complete (assumption A6, `race.md:531-533`). Mutex holders
(RC-LO) are outside the core subset (SEMANTICS §0, 33-37); if `std.sync`
lands later, its holder is one more registered provider kind.

Provider function (live = not DONE, excluding self unless self-loop):

```
providers(task):
  JOIN(child)        -> {child} if child unfinished
  JOINWAIT(scope)    -> {unfinished children}
  SEND(ch) blocked   -> recvQ waiters ∪ select-recv waiters(ch) ∪ recv_holders(ch)
  RECV(ch) blocked   -> sendQ waiters ∪ select-send waiters(ch) ∪ send_holders(ch)
  SELECT(record)     -> ∪ over arms of the arm's providers (any one suffices)
  SLEEP/TIMER        -> {oracle}   // pending wakeup, never closed
```

A task also has an *open* exit if its wait is satisfiable from buffered
state (`recv_ready`/`send_ready` true — should not be blocked, but
select re-poll races make the check load-bearing) or it has a pending
deliverable wakeup: valid timer registration, or latch set with
`shield_depth==0` and unblocked delivery (such a task is woken by
latch-setting itself, §5.3 step 3, so it is normally READY not BLOCKED).

### 7.2 Closed-set computation

Trigger (SM-C1 rule 3 / SM-C6 823-826): ready queue empty, blocked
nonempty, no valid timer registration (timer pending ⇒ advance clock,
never abort). Compute S by least-fixed-point removal (RC-WFG1
`race.md:442-450`): start S = all blocked tasks; repeatedly remove any
task with a live provider ∉ S, a buffered satisfying state, or a
pending wakeup (terminated providers count as closed). Remainder S≠∅
is closed. Cost O(tasks × providers) per round; rounds are rare
(no-ready instants only) and each abort strictly reduces live tasks
(RC-WFG4), so total work is bounded — no incremental cycle detection
at block time (contrast sim's join-cycle check, §1.2c; native detects
all wait kinds uniformly here).

Victim = max `spawn_seq` in S (unique; RC-WFG2 `race.md:451-457`).
With disjoint closed sets the global youngest goes first; recompute
after its abort completes (SM-C6 843-845).

### 7.3 Abort step

Atomic w.r.t. scheduler state, before any other task runs (SM-C6
831-845):

1. Unlink victim from every queue (send/recv/select/join-waiters);
   remove it from chan holder vectors. Its pending op commits nothing:
   blocked send payload → `pending_payload_drop`, blocked recv/select
   dequeues nothing, blocked join consumes nothing.
2. Victim state := ABORTING, `in_abort_unwind=1`, outcome preset
   `Deadlocked`. It becomes ready-head eligible (fresh stamp — it is
   the only runnable task by the trigger condition, so stamp order is
   moot) and the scheduler switches to it.
3. Victim unwinds Λ LIFO on its own stack (guards/defers/drops;
   `shield{}` does not prevent this, RC-GC7). Every checkpoint attempt
   during the unwind returns `Err(.Cycle)` immediately via §5.1 step 4
   — never blocks, never re-registers, never delivers cancellation
   (outcome already fixed; a trap in cleanup supersedes → §8).
4. Λ empty → outcome `Deadlocked` sealed (§5.2), joiners/scope woken
   (delivered as `.Cycle` per SM-C3), stack cached. Scheduler resumes;
   WFG re-runs if it closes again.

HB of abort (RC-WFG6 `race.md:501-505`): victim events up to abort
happen-before joiner/scope observers; committed messages are never
retracted (RC-WFG3 step 3 `race.md:472-473`).

### 7.4 Simulator delta

Sim aborts **all** tasks with one `DeadlockError` (§1.2c). Native
youngest-only abort changes observable traces (survivors complete,
victim's scope gets `.Cycle`). Differential fixtures for deadlock must
either align the sim first or pin the delta (§12.2). Conformance pin:
NOVA-R011 runtime outcome (`race.md:607-608`, SM §10 row 1010).

## 8. Trap unwinding and Λ (native)

### 8.1 Λ representation

Per-task heap vector (§3.3), entries:

```
kind=DROP  {drop_fn, place_ptr}          // run δdrop on value at place_ptr
kind=DEFER {defer_fn, cap_ptr}           // run body under captured places ρcap
kind=MARK  {mark_kind, aux}              // BLOCK STMT LOOP SCOPE SHIELD FN TASK
```

Registration/popping follow SM-R1 verbatim (push at materialisation,
pop-then-run, moved-from = no-op, reverse field order in drop glue).
Codegen emits `rt_lambda_push_*` calls at the same points the abstract
machine pushes (block entry, let/pattern binding, temp materialisation,
defer statement — which evaluates nothing, SM-R4 422-426). Λ is on the
heap so trap unwind can discard Ξ (native call frames) without losing
cleanup state, and so a blocking cleanup entry can switch away and
resume mid-pop (Λ progress is pop-then-run ≤1 entry in flight).

### 8.2 Structured unwind

Abrupt completions (`Ret/FailErr/Brk/Cont`, SM-R8 487-522) compile to:
seal payload into the destination slot **first** (SM-R1, 351-355),
then `call rt_unwind_to(task, PRED)`. The helper pops Λ entries —
calling drop/defer fns as ordinary calls on the current stack (their
frames sit above the current rsp; abandoned Ξ frames below are dead
-bytes, never returned to) — until the topmost matching mark, then
returns a code the caller branches on. Handler search is a function of
(ω, Λ) (SM-R8 518-522); helper is the native image of that function.
ScopeM crossing intercepts into §5.3 join completion before popping
below it (SM-R8 514-516).

### 8.3 Trap entry

Checked ops that can trap (SEMANTICS §4 δ table) jump to a per-function
trap stub that calls `rt_trap_enter(task, site_id)` on the *current*
stack (contrast today's immediate-exit stub, `codegen.nova:20,86-87` —
the B9 gap, `src/s1/README.md:386`):

```
rt_trap_enter(task, site):
  if task.trap_mode == TRAPPING: rt_double_panic_abort(site)   // §8.3a
  task.trap_mode = TRAPPING; task.pending_trap_site = site
  cancel suppression on (SM-X4)  // via trap_mode test in §5.1
  // discard Ξ: never return to trapping frames. Loop:
  while Λ nonempty:
     entry = pop_head(Λ)                  // pop-then-run
     if entry is ScopeM: join-protocol intercept (§5.3, Trapping)
     run entry (DROP/DEFER call)          // trap inside -> rt_trap_enter again
  rt_finish(task, Trapped(site))           // §5.2; switches away, never ret
```

(a) **Double panic** (SM-U2 862-868): second trap while TRAPPING →
write audit record (`DoublePanicAbort` both sites), `exit_group(101)`
immediately — no further cleanup in any task, committed chan messages
stand. Single-trap completion also exits 101 only after the *root*
task's Λ empties (SM-U3 869-877); a child trap propagates via
join/scope primary (§5.3) and enters the parent's trap unwind there.
Trap in cleanup during a *structured* unwind converts mode
Normal→TRAPPING and continues popping (SM-U1 first row); ordinary
`Err` from cleanup never replaces the primary (SM-U4 881-885).

Entry calls from inside `rt_trap_enter`/`rt_unwind_to` re-enter safely:
pop-then-run means the trapping entry is already consumed (SM-R1
365-366); the inner `rt_trap_enter` either (trapping) aborts the
process or (structured→trap conversion) continues the same pop loop
and finishes the task without returning — stack frames of the outer
helper invocation are abandoned bytes, which is sound because helpers
hold no state except Λ (heap) and Task fields.

### 8.4 Stack overflow (known gap, RN-D8)

Fixed 1 MiB stacks (§3.1) overflow into the guard page → SIGSEGV → OS
kills the process. There is no SEMANTICS outcome for this (no stack
clause in §4/§10), no whitelisted syscall to install a SIGSEGV handler
(`rt_sigaction` absent from BOOT §8), and no depth cap pinned anywhere
(B16, `src/s1/README.md:393`). V1 position, honestly stated: stack
overflow is **unspecified crash death**, excluded from conformance;
mitigations are (i) a compile-time stack-depth lint for obviously
recursive shapes (diagnostic TBD), (ii) debug-build high-water scan of
the stack at finish to report usage in the audit (§12), (iii) a future
REF-1 DLOG must choose: growable stacks (extra `mmap`/`mprotect` window
machinery), handler-based trap 101 (whitelist amendment), or a static
depth proof obligation. Until then, tests must not pin overflow
behaviour beyond "dies by signal" if exercised at all (§12.2).

## 9. Syscalls (frozen whitelist vs cooperative-only v1)

### 9.1 Rule

The native runtime is emitted-program code (USER side) plus runtime
helpers that must stay inside the frozen tables (`BOOTSTRAP.md:380-451`).
Effect gating applies as written there: a syscall gated by an atom may
execute only in programs declaring that atom (386-390). The scheduler
itself needs **no** atom beyond what the triggering op already charged
(`ThreadSpawn` on spawn, `sync`+`Suspend` on suspending ops — SM-C
audit metadata 567-569): internal scheduler mutations are not
user-visible effects, but the *syscalls* below are audited by
observation (strace-class, §12.4) regardless.

### 9.2 Table: runtime use in v1

| Nr | Syscall | Runtime use | Gating / mode |
|---|---|---|---|
| 9 | `mmap` | Task stacks (§3.1), RuntimeHeap arenas (chan buffers, Λ vecs, records) growing bump-style over mmap | `alloc`/`ThreadSpawn` sites; failure → `Err(AllocError)` at allocating op (§3.1) |
| 10 | `mprotect` | Stack guard page → `PROT_NONE` after mmap | runtime-internal, spawn path |
| 11 | `munmap` | Stack-cache eviction beyond 128 (§3.1); arena teardown never in v1 | runtime-internal |
| 12 | `brk` | **Not used** by native runtime v1 (mmap-only growth; kept whitelisted for seed heap) | — |
| 35 | `nanosleep` | Live-clock idle park only (§9.3) | `ClockRead`+`Suspend` — **DLOG-contingent** |
| 228 | `clock_gettime` | Live mode: sample `CLOCK_MONOTONIC` at idle/firing | live builds only; replay builds must not emit it (§9.3) |
| 231 | `exit_group` | Process exit: 0 orderly (incl. main `Err` return), 101 trap/double-panic after unwind rules (§8.3) | terminal only |
| 1 | `write` | Builtin `log`/print; instrumented trace dump to fd 2 at exit (§12.3) | `log`/`IoWrite` for user writes; trace is harness-gated |
| 0,3,5,8,257,262,263,264 etc. | BOOT file tier | Only via builtin IO ops executed in a running segment (§9.4); scheduler never issues them | per-builtin effect gating, BIO-P5 |

Allocation sites for all of the above (task stacks, chan buffers,
select queues, scope frames) are `RuntimeHeap` per
`SPEC-ALLOCATORS.md:174-176`; `UnknownHeap=0` audit (AL-A2) remains
UNVERIFIED tree-wide today and this design does not claim it (§13).

### 9.3 Clock modes and the nanosleep contingency

- **Replay/conformance build (default, RN-D6).** `vnow_ns` lives in the
  Scheduler; when idle, `rt_advance_to(deadline)` sets it to the
  earliest valid registration deadline and fires due timers in
  `(deadline, reg_seq)` order — no syscall, no wall time, byte-identical
  traces across runs/machines. Mirrors sim `_loop` clock advance
  (972-976) + `_fire_due` (1111-1140) and TC-0.3.
- **Live build.** Sample `clock_gettime(CLOCK_MONOTONIC=1)` (BOOT nr228
  purpose already includes "monotonic timers", `BOOTSTRAP.md:408`);
  when idle with timers pending, `nanosleep` until the earliest
  deadline, then re-sample and fire what is due (at-or-after, TC-0.1
  `timers.md:23-26`); spurious EINTR/early return just re-loops (no
  signal handlers exist to interrupt with — §4.1). **Conflict to
  resolve by DLOG before shipping live mode:** BOOT nr35 restricts
  `nanosleep` to "F1 runtime harnesses only" (`BOOTSTRAP.md:405`).
  Proposed amendment: add nr35 to the USER/runtime tier gated
  `ClockRead`+`Suspend`, purpose "scheduler idle park". Until ratified,
  live mode is designed-only; replay mode is the shippable v1.
  Without any park syscall a live build could only spin on
  `clock_gettime` (burns a core, still correct-ordered) — noted as the
  fallback if the DLOG refuses, with the CPU cost recorded.

Determinism note (SM-D preconditions 914-920): live-mode runs are
*not* replay-identical by wall time; replay of a live run means feeding
its recorded wakeup schedule as Ω (§12.3). Same binary + replay clock +
same Ω inputs ⇒ same trace, which is the only replay claim made.

### 9.4 Explicitly forbidden / not used in v1

`clone` (56), `clone3` (435), `futex` (202), `fork`/`vfork` (57/58) —
absent from both tiers by design (`BOOTSTRAP.md:430-437`): OS threads
would void the single-linearisation determinism the whole design rests
on, and cooperative stackful tasks need none of them (all scheduler
state is touched only by the running task, §10). `execve` (59) stays
USER-tier gated `ProcessSpawn`/`ProcessControl` for user builtins and
must never be used as a task mechanism. `io_uring_*`, `poll`/`ppoll`,
`epoll_*`, `rt_sigaction`, `set_thread_area` are unlisted ⇒ never
whitelisted v1 (§8.3, 439-451); consequently there is no async-IO
readiness: blocking IO builtins run to completion inside the head
task's segment and can stall the scheduler (accepted v1 limitation,
§13). Any future addition is a REF-1 profile-version DLOG + validator
bump (`BOOTSTRAP.md:450-451`), never a runtime edit by stealth. A
future multi-worker design would additionally need futex-class leaf
locks for scheduler state (RC-LO2 reserved-rank discipline,
`race.md:266-269`) and a new determinism proof — both out of scope.

## 10. Thread-safety rules (no aliasing across tasks)

Physical concurrency is zero (RN-D1: one OS thread, switch only at
checkpoints) — there are no data races in the hardware sense. The
rules below are the *logical* aliasing discipline that keeps the
sequentialised execution a faithful model of SEMANTICS/race HB, and
that a future parallel build would need. Enforcement is primarily
static (checker, CL-1); runtime duties are marked [rt].

- **TS-1 Single-runner invariant.** At any instant exactly one task's
  stack is "live" (the current); all scheduler/chan/heap state is
  mutated only by that task or by scheduler code it called. No atomics,
  no futex, no leaf locks needed — every state transition is a
  serialised step (A2, `race.md:518-522`). Checkpoint/do-not-switch
  points are exhaustive: switch instructions exist only in
  `nova_ctx_switch`, `rt_block_and_switch`, `rt_finish`, abort/trap
  entry (§4, §7.3, §8.3). [rt: audit by code inspection + §12 tests]
- **TS-2 Moves across tasks disarm the source.** Spawn captures, chan
  payloads (buffered, handoff, and select-descriptor), select losing
  payloads, and join outcomes all *move* bytes: compiler emits a
  disarm of the source place at registration/enqueue (SM-C2 step 1,
  SM-C4 732-733, SM-C5 766-767). A cancelled blocked send drops its
  payload with the descriptor; the source is **not** restored (§6.3).
  [rt debug: poison disarmed slots with a sentinel; a read of sentinel
  is an internal-error trap with audit site — SEMANTICS classifies
  forged moved-reads ILL/checker-bug (1026 context, SM-V3 138-141),
  so poison-hit ⇒ exit 3 BS-class in harness builds, 101 in release
  must never happen; pick per §13]
- **TS-3 No retained alias to transferred places.** Sending a
  `SendOwner<T>` moves it; retaining any borrow/alias is NOVA-A010
  (RC-T3 `race.md:93-97`). `&mut T` send = move of the borrow
  (RC-T5 `race.md:130-135`). `&T` publication ends at its region end,
  statically before join/scope-exit for cross-task borrows (SM-R1
  borrow-escape rejection 360-362).
- **TS-4 Shared/Sealed contents.** `Shared<T>` handle clone/drop
  refcounts are scheduler-serialised steps needing no `sync` from the
  holder (RC-HB10 `race.md:232-236`); contents access still needs
  RC-HB9 classification. `Sealed<T>` is immutable after publication —
  concurrent logical reads are fine, physically sequential anyway.
  Runtime must never mutate sealed contents (mode transition is
  checker/codegen only, AL-M3).
- **TS-5 Stack confinement.** A task may reference only its own stack
  plus heap objects reachable via HB edges (spawn capture slots —
  owned by child frame, parent accesses forbidden by region rules;
  chan payloads — heap slots; outcome slot — heap). The finish
  copy-out (§5.2 step 1) is the last access to a child stack; after
  that the stack enters the cache (§3.1) and no live pointer to it may
  exist (scope barrier SM-C3 + checker regions). [rt debug: cache
  stacks poison-filled on push, verified on pop in harness builds]
- **TS-6 Outcomes cross only at join.** Child writes to its outcome
  slot are invisible to the parent until the join/scope delivery step
  (HB2 `race.md:153-164`); codegen must not emit parent reads of
  `outcome` before the §5.3 delivery point. Scope exit is a full
  quiescence barrier for allocator growth too (AL-Q1b).
- **TS-7 Guards (future Mutex).** Core v1 has no Mutex (SEMANTICS §0
  exclusions). If `std.sync` is added, guard confinement RC-GC1–GC7
  (`race.md:301-368`) applies on top: no guard across checkpoints
  except higher-rank lock, no guard send/store. The native scheduler
  needs no lock primitive for itself (TS-1).
- **TS-8 Endpoints are scope-confined.** Handle/Chan values never
  escape their scope tree (SM-C2/C4, RC-CW4); this is what makes the
  §7.1 provider registry complete. [rt: holder vectors updated at
  every endpoint move; a move the registry misses is a WFG
  false-positive risk — §12 tests cover capture/send/churn paths]

Checker-invisible aliasing (`ParallelSafe` violated invisibly, forged
`Erased` alias) remains the sole UNSPEC zone (SEMANTICS §10, 1026):
memory safety still holds (no raw pointers/FFI in emitted code — all
pointers are compiler-generated to typed slots), results unspecified.
Native adds no new aliasing channel beyond those the checker already
permits.

## 11. Codegen obligations checklist (Stage-7 emitter work)

Design-only items the S1 emitter must grow, in dependency order:

1. **Encoder:** `movups` load/store (xmm↔mem), RIP-relative global
   load/store for `current_task`/scheduler fields, `sub/add rsp,imm`
   already present via ALU-imm (asm.nova:216-218); emit
   `nova_ctx_switch` + `task_trampoline` byte sequences (§3.4, §4.1)
   as runtime template blobs linked into every emitted program.
2. **Runtime templates:** Scheduler/Task/Chan/ScopeState allocators over
   the mmap RuntimeHeap arena; ready/timer/wait queues; checkpoint
   stubs per §5.1/§6.3; `rt_unwind_to`, `rt_trap_enter`, WFG (§7);
   virtual-clock advance (§9.3). All RuntimeHeap-domain sites (AL-A1
   records; adoption gated on the same unverified audit as §9.2).
3. **Per-fn emission:** Λ push/pop calls at SM-R1 points; seal-before-
   unwind moves (SM-R1/R8); checkpoint call sites with §4.2 spill
   discipline; move-disarm (+debug poison, TS-2) at capture/send/
   enqueue/commit points; static select site ids (per-site numbering
   stable across builds — 64-bit hash of (fn-site) truncated? No:
   sequential ids in emission order, recorded in the manifest);
   outcome-slot sizing per spawn tail type; chan monomorphisation
   (slot size/drop fn per `Chan<T>` instantiation).
4. **Unsupported-construct honesty:** until (1)–(3) land for a given
   construct, codegen must fail closed with BS-class errors (DLOG B22
   two-phase honesty, `DLOG-FREEZE.md:1336-1347`) — never emit a
   parse-and-ignore spawn (rejected alternative (c), 1361-1362).

## 12. Test and replay plan

### 12.1 Differential fixtures (native vs sim vs oracle)

For every fixture: same stdout + exit code + normalised trace (§12.3)
from (a) Python sim, (b) native replay build, (c) oracle interpreter
where it covers the construct. Known sim deltas (§1.2) are excluded or
explicitly delta-pinned per fixture until the sim is aligned; aligning
sim to SM-C1/C3/WFG is preferred (sim is a simulator, not an oracle).

Port from `tests/test_scheduler.py` (native `.nova` twins):
spawn-order interleaving + fresh-run equality (29-55); join values in
spawn order not completion order (57-75); select ABAB fairness
(94-114) and sole-ready-no-cursor-advance (116-138); select blocks
until producer (140-161); default arm (163-170); default-does-not-
suppress-cancel (172-207; pins §5.4 decision); cancel cleanup order +
shield + LIFO defers (211-244); sticky latch (246-272); first-error
sibling cancel with cleanup (274-295, as SM-C3 primary case);
shield-never-suppresses-trap exit 101 (297-314); timer firing order
(318-336); deadline at checkpoint / min-inheritance (338-373 — timers
slice, native only if built); bounded handoff (377-398); capacity>0
(400-402, checker fixture); join-cycle and blocked-recv deadlock
(404-431, **strengthened** to §12.2 WFG expectations, not sim's loose
tuple).

New native-only fixtures (SEMANTICS-pinned, sim cannot express):
retain-head buffered-send ordering (send commits, sender's next log
line precedes a ready consumer's recv-return — RN-D3 regression);
losing select-send payload drop order (drop side-effect trace ==
reverse arm order, before winner arm result); scope primary:
tentative value replaced by first-spawn-order child error, and
`InMotion(FailErr)` beating a child error (SM-C3 step 2); trap in
defer during structured unwind → remaining defers run, exit 101;
double trap in cleanup → immediate 101, later defers in *other* tasks
do not run (SM-U2); explicit join on trapped child traps the joiner
(SM-U3); cancelled blocked send drops payload exactly once and never
enqueues (§6.3); chan FIFO under contention: cap-1, two blocked
senders, payload order == queue order (AB-1/AB-3).

Oracle-differential anchors: `src/oracle/examples/modelb.nova` → `42`
class fixtures (per B22 gate text, `DLOG-FREEZE.md:1367-1370`).

### 12.2 Native unit tests

- **Context switch:** hand asm test program (s1 asm-test style):
  poison rbx/r12–r15 + xmm0–15 with sentinel patterns, switch A→B→A at
  a checkpoint, verify preservation in A and B independently; fresh
  task trampoline entry with captures; abort-unwind switch (§7.3);
  1000-task spawn churn through the 128-stack cache verifying outcome
  copy-out before reuse (TS-5 poison check).
- **WFG:** AND 3-cycle aborts youngest only, survivors complete with
  values, victim scope receives `.Cycle` (RACE-legal-10 shape,
  `race.md:640`); OR-select with one runnable provider never aborts;
  timer-pending waiter never aborts (clock advances instead);
  latch-pending waiter excluded from S; two disjoint cycles abort
  global youngest first then recompute; sole blocked recv aborts
  itself. Assert victim `spawn_seq` in trace.
- **Anti-barging:** §6 AB-1..AB-4 scenarios above; plus selector-vs-
  plain-sender serialisation: freed slot goes to `sendQ` head before
  any selector commit (assert payload order).
- **Stack (§8.4 gap):** deep recursion fixture is run only in a
  subprocess expecting death-by-SIGSEGV (documents the gap); not a
  conformance verdict. High-water audit output checked in debug build.

### 12.3 Trace format and replay

Instrumented builds maintain the trace as structured records
(generalising sim's `(name,event)` list, `scheduler.py:876`):

```
(u64 seq, u64 spawn_seq, u8 kind, u64 arg1, u64 arg2, u64 vnow_ns)
kind ∈ {spawn, run_start, block, wake, commit_send, commit_recv,
        select_commit(site,arm), join_deliver, finish, wfg_victim,
        trap(site), double_panic, timer_fire(deadline,reg_seq),
        scope_primary(class), alloc_fail}
```

Records append to a RuntimeHeap buffer; at exit (harness builds) the
buffer is hashed (simple FNV-1a over the byte image — manifest-grade
hashing is a later gate concern) and optionally dumped via `write` to
fd 2. Replay claim (bounded, honest): re-running the *same binary* in
replay-clock mode reproduces the byte-identical trace (sim's second-
fresh-scheduler pattern, `test_scheduler.py:52-55`, lifted to native).
Replay of a *live-mode* run: the trace's `timer_fire`/wakeup records
are the Ω schedule; a replay harness binary (host-side driver linking
the same runtime objects with an Ω-file source replaced in the §2.4
oracle step, reading the trace file through host IO — not emitted-
program syscalls) must reproduce the trace modulo `vnow_ns` fields.
Until that harness exists, live traces are diagnostic only — stated
plainly so no one over-claims replay.

Manifest records `clock_mode`, syscall-whitelist version, stack size,
and stack-cache cap alongside binary hash (whitelist-version field
already anticipated, `DLOG-FREEZE.md:603-604`).

### 12.4 Syscall audit

Per BS-G3/§8.3 method (`BOOTSTRAP.md:446-449`) and B22 gate
(`DLOG-FREEZE.md:1370`): run §12.1 fixtures under `strace -f -e
trace=%syscall`, assert observed set ⊆ §9.2 table for the build's clock
mode and `clone/clone3/futex` counts == 0. Replay builds additionally
assert nr228/nr35 counts == 0.

### 12.5 Determinism soak

Each §12.1 fixture × 50 runs of the native replay binary: byte-compare
stdout, exit code, trace hash. Any divergence fails (hash-map
iteration, pointer-ordered queues, and uninitialised reads are the
expected bug classes; TS-5 poisoning catches the last in debug).

## 13. Open points requiring DLOG / ratification

1. **Select default vs cancel order** (§5.4 step 3): timers+sim say
   cancel first; SM-C5 step 3 wording is ambiguous. Confirm or fix text.
2. **`nanosleep` in USER tier** (§9.3): BOOT nr35 says harness-only;
   live clock needs it (or spin fallback). Whitelist amendment = REF-1.
3. **Spawn/chan-create alloc failure form** (§9.2): chosen abortive
   `FailErr(AllocError)`; `Handle<T>`/`Chan<T>` have no `Result` slot —
   confirm delivery channel statically (cf. SM-C3 non-Result rule).
4. **Poison-hit class** (TS-2): ILL/checker-bug ⇒ BS exit 3 (harness) —
   confirm release-build behaviour (must be unreachable; trap 101
   would falsely blame the program).
5. **Stack overflow outcome** (§8.4): growable stacks vs handler-trap
   (whitelist) vs static depth proof. Currently unspecified crash.
6. **Sim alignment** (§1.2): bring `scheduler.py` to SM-C1 retain-head,
   SM-C3 primary, value-form delivery, and WFG youngest-abort, or
   formally pin deltas per fixture. Until then native follows SEMANTICS.
7. **Blocking IO in segments** (§9.4): no readiness syscall whitelisted;
   a blocking `read` in the head task stalls all tasks. Accept for v1
   or require buffered/stdin-only builtins in schedulable contexts.
8. **RuntimeHeap audit** (§9.2): AL-A2 `UnknownHeap=0` is unverified
   tree-wide (`SPEC-ALLOCATORS.md:182-189`); native runtime sites need
   the same manifest discipline before any Gate0 claim.
9. **`yield_now` in core grammar?** Sim has it; SEMANTICS checkpoint
   class is closed without it (§5.2/RN-D3 treats it as sleep(0)-class).
   Confirm spelling or drop from sim surface.

*End of design. No native runtime code exists yet for anything in
§2–§12; §1.1 is the complete implemented ledger as of this writing.*

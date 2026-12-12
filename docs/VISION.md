# Nova — The North Star

**If a Nova program fails, you can prove exactly why. If it builds, you can
prove what it will do. If it changes, you know exactly what it costs.**

Nova is not a faster Rust, a compiled Python, or a friendlier borrow checker.
It is an attempt to make **deterministic, verifiable systems programming the
easy path**, rather than the expensive path.

The prize is not "best at every microbenchmark." It is to become the best
language for building systems whose behavior you can actually trust.

## The compounding flywheel

Each piece exists to make the others stronger, not as an isolated feature:

1. **One semantics** — total, enumerated failure; strict numerics; no safe-code
   undefined behavior. This is the root that everything else must agree on.
2. **Deterministic execution** — scopes own resources/tasks/cleanup; structured
   concurrency only; cooperative cancellation; bounded channels; fair select;
   virtual time and replay. A failure is a reproducible test case, not a
   heisenbug.
3. **Declared capabilities** — `!{...}` says what code may do. Effects are
   machine-checked, never ambient. Tests use FakeWorld. Security is by
   construction, not by auditing after the fact.
4. **A trustworthy compiler** — one frontend, an interpreter oracle, direct
   deterministic ELF, self-hosting with `S1 == S2 == S3`. Anyone can rebuild
   the same bytes without trusting an opaque toolchain.
5. **A public proof surface** — signed conformance, exhaustive numeric
   proofs, differential tests, explicit assumptions. Correctness is evidence,
   not marketing.
6. **Developer experience** — one syntax, one formatter, useful diagnostics,
   incremental CAS builds, LSP, checkpointed REPL, honest benchmarks. Rigor
   without friction.
7. **Performance earned last** — optimized codegen only after semantic
   convergence. Speed is measured with PERF IDs and REF-1 caveats, never
   asserted by adjectives.

The flywheel is: semantics makes replay possible; replay makes concurrency
debuggable; capabilities make effects auditable; auditability makes the
compiler trustworthy; the trustworthy compiler makes proofs practical;
proofs make the language pleasant to adopt; adoption funds performance;
performance makes the whole package matter.

## Non-negotiables

- No detached concurrency and no ambient authority.
- No safe-code undefined behavior, hidden integer wrap, or implicit
  exception channel.
- No "fastest/best" claims without executable evidence and caveats.
- No second implementation of the same subsystem when convergence is possible.
- No feature work that weakens these invariants to look broader.

## What must ship to earn the claim

- A single frontend and checker covering the conformance corpus.
- Structured concurrency with deterministic replay in normal tests.
- A complete S0→S1 bootstrap with byte-identical `S1 == S2 == S3`.
- Signed Gate0/Gate1 artifacts and executable proof artifacts for the core.
- One optimized production backend with honest, measured performance.
- A first-ten-programs path that runs unchanged on every supported engine.

Only then does "supernova" mean something: not another language with more
features, but a language whose programs are *provable in practice*.

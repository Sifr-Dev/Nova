# Allocator conformance manifest (text-only corpus)

Normative section: `spec/SPEC-ALLOCATORS.md` (AL-D*/AL-M*/AL-Q*/AL-A*, NOVA-A001..A012).
Header line of each fixture is authoritative for its expected verdict; this table
indexes the same expectations for the Gate0 manifest chain (SPEC-0001). Fixtures use
the provisional spellings declared in SPEC-ALLOCATORS §0; a grammar rename updates
fixture text mechanically and MUST NOT change any verdict below.

## Legal corpus

| Fixture | Domains | Modes | Growth / quiescence | Audit expectation |
|---|---|---|---|---|
| ALLOC-legal-01-scope-arena.nova | ScopeArena | SendOwner | AL-Q2 local chunk growth | UnknownHeap sites=0 bytes=0 |
| ALLOC-legal-02-task-promote-join.nova | TaskScope→Shared | SendOwner | none (promote before join, AL-D2) | UnknownHeap 0/0 |
| ALLOC-legal-03-explicit-heap.nova | ExplicitHeap | SendOwner | AL-Q3 HeapCheckpoint grow after free, no live tasks | UnknownHeap 0/0 |
| ALLOC-legal-04-sealed-publish.nova | Shared | Sealed | AL-Q5 none after seal | UnknownHeap 0/0 |
| ALLOC-legal-05-shared-handles.nova | Shared | SendOwner→Shared | none | UnknownHeap 0/0 |
| ALLOC-legal-06-runtime-sites.nova | RuntimeHeap (compiler sites only) | n/a | AL-Q4 reserve at ScopeEntry | UnknownHeap 0/0, RuntimeHeap sites enumerated |
| ALLOC-legal-07-quiescent-prereserve.nova | Shared | Sealed | AL-Q1a grow pre-publication, AL-Q5 freeze | UnknownHeap 0/0 |

## Illegal corpus (verdict + primary code must match exactly)

| Fixture | Primary code | Invariant | Rejected construct |
|---|---|---|---|
| ALLOC-illegal-01-unknown-site.nova | NOVA-A001 | AL-D6, AL-A1 | Unclassifiable allocation site (erased to `Erased`); no silent RuntimeHeap default |
| ALLOC-illegal-02-legacy-transfer.nova | NOVA-A002 | AL-M1 | Legacy mode `Transfer[T]`; canonical is `SendOwner[T]` |
| ALLOC-illegal-03-legacy-share.nova | NOVA-A002 | AL-M2 | Legacy mode `Share[T]`; canonical is `Shared[T]` (domain `alloc[Shared]` unaffected) |
| ALLOC-illegal-04-arena-escape.nova | NOVA-A004 | AL-D1 | ScopeArena backing returned out of scope without `promote` |
| ALLOC-illegal-05-taskscope-shared.nova | NOVA-A003 | AL-D2, AL-M2 | `Shared[T]` mode over TaskScope backing (matrix ✗) |
| ALLOC-illegal-06-mutate-sealed.nova | NOVA-A007 | AL-M3 | `&mut` write through `Sealed[T]` |
| ALLOC-illegal-07-grow-not-quiescent.nova | NOVA-A005 | AL-Q1, AL-Q3 | `grow` of Shared backing inside task while parent holds a handle |
| ALLOC-illegal-08-free-arena.nova | NOVA-A006 | AL-D1 | Individual `free` of ScopeArena allocation |
| ALLOC-illegal-09-sendowner-alias.nova | NOVA-A010 | AL-M1 | SendOwner sent to task while sender retains a live borrow |
| ALLOC-illegal-10-user-runtimeheap.nova | NOVA-A009 | AL-D5, AL-D8 | User `alloc[RuntimeHeap]` |
| ALLOC-illegal-11-heap-destroyed-before-join.nova | NOVA-A011 | AL-D3 | `destroy_heap` before join of task holding its handle |
| ALLOC-illegal-12-shared-mut-escape.nova | NOVA-A008 | AL-M2 | `&mut` into Shared contents sent across task boundary |

## Audit assertions attached to every fixture

- Static (AL-A1): every allocation site in the fixture (incl. compiler/stdlib sites
  reached by `spawn`/`chan`) has exactly one domain record; totals line reads
  `UnknownHeap sites=0 bytes=0` for legal fixtures.
- Runtime (AL-A2): at each quiescence snapshot and exit, UnknownHeap live bytes = 0;
  every growth event carries one AL-Q1 kind (ScopeEntry/ScopeJoin/HeapCheckpoint/
  LocalOwnership/EpochIdle/Startup). Violation = NOVA-A012 conformance failure.

# Lexer losslessness and formatter idempotence — theorems, sketches, evidence

Status: **empirically verified over the full in-repo corpus; proof
sketches are by-implementation invariants, not machine-checked proofs.**
One genuine boundary counterexample was found (double BOM, for
both formatters — the LSP formatter delegates to `nova_fmt`) and is
stated as part of the theorem scope below rather than hidden.

| Artifact | Role |
|---|---|
| `src/lexer/lib.rs` | Rust lexer ("lossless, trivia-preserving, fail-fast", module docs lines 37–57). `LexedFile::reconstruct` at l.1876, `verify_lossless` at l.1886. |
| `src/lexer/tests/lexer_tests.rs` | Pre-existing `cargo test` suite: 29 unit + 3 integration tests, incl. `corpus_lexes_losslessly` (non-recursive sweep: top-level `examples/*.nova` + `conformance/legal/*.nova` = 53 files). |
| `src/oracle/lexer.py` | Python oracle lexer. **Not** a losslessness witness (see §1.3). |
| `tools/nova_fmt.py` | Formatter/checker. `format_text` at l.1459, `is_idempotent` at l.1489. Explicitly a *heuristic line checker*, not the lossless CST formatter (docstring ll.60–95). |
| `tools/lsp_server.py` | LSP server formatter. `format_text` at l.441 delegates to `nova_fmt.format_text` (byte-identical when `nova_fmt` loads); the local heuristic (`_format_text_fallback`, l.588) is only a fallback. |
| `tests/test_lexer_formatter_props.py` | Executable property tests for everything below (16 tests). |

Corpus (recursive, `*.nova`, excluding `target/`): **137 files** =
`examples/` 13 (10 in `examples/first10/` + 3 top-level),
`conformance/legal/` 50, `conformance/illegal/` 63, `stdlib/` 5,
`src/codegen/examples/` 3, `src/oracle/examples/` 3.

Reproduce:

```sh
cd /home/sifr/sifr-dev/Nova
python3 -m pytest tests/test_lexer_formatter_props.py -v   # 16 passed
python3 -m unittest tests.test_lexer_formatter_props        # 16 OK
(cd src/lexer && cargo test)                                # 29 + 3 passed
```

The Python suite builds a throwaway Rust harness crate in a temp
directory (path dependency on `src/lexer`, zero registry deps,
`CARGO_NET_OFFLINE=true`) that runs `lex_bytes` (default config) and
`lex_with_config(split_gt_gt=false)` over file arguments and reports
`SUMMARY ok=… lexerr=… lossy=… readerr=…`. If `cargo` is absent the
Rust tests skip loudly; they never pass silently.

---

## 1. T1 — Lexer losslessness (conditional on successful lex)

### 1.1 Statement

> **T1.** For every source `s` that is valid UTF-8 and every
> `LexerConfig` (`split_gt_gt ∈ {true, false}`): if
> `lex_with_config(s, cfg) = Ok(f)` then
> `f.reconstruct() == s` (byte-for-byte) and `f.verify_lossless()`.
>
> *Corpus corollary.* All 137 `*.nova` fixtures satisfy the premise
> (lex succeeds) in **both** configurations — 274/274 checks lossless,
> 0 lex errors. Synthetic valid edges (empty, whitespace/comments
> only, single BOM, CRLF/tabs, `>>` generics, all literal kinds,
> interpolation, Unicode identifiers, trailing trivia) also round-trip;
> synthetic invalid inputs are always `LEXERR`, never `LOSSY`.

### 1.2 Proof sketch (partition invariant)

`reconstruct()` (lib.rs:1876–1885) concatenates, for each token in
order, `leading_trivia` span texts then the token span text, all sliced
from the original source. So T1 reduces to: **the emitted trivia and
token spans form a partition of `[0, len(s))`** — contiguous, gapless,
non-overlapping, in order. Invariant induction over `next_token`
(lib.rs:1053) with cursor `pos`:

1. *Trivia step* (`skip_trivia`, lib.rs:965): every consumed byte is
   appended as exactly one trivia span — a leading BOM at offset 0
   only (`TriviaKind::Bom`), a maximal whitespace run (space/tab/CR/LF),
   a `//` comment up to (excluding) LF/EOF, or a `/*…*/` block comment
   to the first `*/` (non-nesting). Error exits (mid-file BOM or
   forbidden control → LEX002; unterminated block comment → LEX013)
   return `Err` and emit no token. Hence on success trivia spans tile
   `[pos, token_start)`.
2. *Token step*: each scanner advances `pos` character-by-character
   over exactly the lexeme and the token span is `[token_start, pos)`
   (lib.rs:1080–1084): identifiers/keywords, punctuation by
   longest-match (`>>` tiles as two adjacent `>` spans in split mode,
   one `Shr` span otherwise — lib.rs:1143, module docs ll.48–57),
   numbers (based/decimal/float loops), char/string/byte-string
   scanners. Decoding is payload-only: escapes and interpolation holes
   mutate the decoded `StrPart` values (lib.rs:1605ff), `_`/base are
   stripped from numeric *values*, but the *span* always covers the raw
   lexeme. `reconstruct` reads spans, never re-prints payloads — this
   is exactly why decoded-payload lossiness cannot break T1.
3. *EOF*: the final token has an empty span at `len(s)` and carries
   all trailing trivia as leading trivia (lib.rs:1059–1066), tiling
   `[pos, len(s))`.

Concatenating the tiles in emission order yields `s[0..len)` = `s`. ∎
(sketch over the implementation as written; the iterator==batch
property is additionally pinned by the existing Rust test
`iterator_matches_batch`.)

Failure/validity notes: invalid UTF-8 bytes ⇒ LEX001 from `lex_bytes`
(lib.rs:1934), no `LexedFile`; LEX002–LEX013 are fail-fast `Err`s, so
T1 is vacuous there (the test harness asserts invalid inputs classify
as LEXERR, never LOSSY). The XID/NFC placeholder tables (lib.rs:11–35)
affect *acceptance* of identifiers, not the partition property: a
rejected identifier is an `Err`, not a lossy token.

### 1.3 Why the witness is Rust, not the Python oracle

`src/oracle/lexer.py` is lossy by construction: it emits no
whitespace/comment tokens (ll.50–61 `continue`), sets string token
`text` to `""` (l.117), and strips *all* leading BOMs via `lstrip`
(l.32). Measured: token-text concatenation over
`examples/first10/01-result-propagation.nova` is 144 chars vs 269
source chars. (Earlier the oracle also rejected closure-`|`/char-literal
fixtures; it now tokenises all repo `.nova` files but remains lossy.)
The property tests pin both facts as negative tests
(`TestOracleLexerIsNotLossless`).

---

## 2. T2 — Formatter idempotence (scoped)

Let `F_n` = `nova_fmt.format_text`, `F_l` = `lsp.format_text`.

### 2.1 Statement (as verified)

> **T2a (examples).** For every `x` under `examples/**/*.nova` (13 files)
> and `F ∈ {F_n, F_l}`: `F(F(x)) = F(x)`. Stronger, also verified:
> `F(x) = x` — the examples are fixed points of both formatters.
>
> **T2b (whole corpus + mutations).** For every `*.nova` fixture in the
> repo (137 files at verification time; the suite pins `>= 137`):
> `F(F(x)) = F(x)` for both formatters. Additionally `F_n(x) = x` on
> the canonical fixtures (the generated disguised corpus excluded,
> as pinned in the suite); `F_l` now delegates to `F_n`
> (`tools/lsp_server.py:441`), so `F_l(x) = F_n(x)` whenever
> `nova_fmt` loads — the former first-pass difference between the
> two formatters no longer applies. All 9 deterministic mutations
> (CRLF, CR-only, single-BOM prefix, over-indent, tab-indent, trailing
> whitespace, missing/extra final newlines, doubled blank lines) of
> every example are idempotent under both formatters (117 cases each),
> as are 16 synthetic edge inputs (empty, single-BOM, messy/missing
> semicolons, delimiters in strings/comments, over-width wrappable and
> unwrappable lines, tail expressions, match arms).

### 2.2 Boundary counterexample (why the domain is scoped)

> **Unconditional `∀x. F(F(x)) = F(x)` is false for both formatters.**
> Both strip at most **one** leading BOM per pass (`F_n`:
> `tools/nova_fmt.py:1471`, `text[1:]` if the text starts with a BOM;
> `F_l` delegates to `F_n`, `tools/lsp_server.py:441`). For
> `x = "\ufeff\ufefffn f() {}\n"`, `F_n(x) = F_l(x) =
> "\ufefffn f() {}\n"` and `F(F(x)) = "fn f() {}\n" ≠ F(x)`
> (convergence needs one pass per BOM — a triple BOM needs three).
> Such input is LEX002-invalid Nova (a BOM is trivia only at
> offset 0; the T1 harness classifies the double-BOM synthetic case
> as LEXERR), so it lies outside T2's domain of lex-valid sources
> with ≤ 1 leading BOM. The boundary is exact and pinned in
> `test_double_bom_boundary_is_outside_t2_domain`: a single BOM is
> stripped in one pass and idempotent thereafter, while ≥ 2 BOMs
> are not idempotent after a single pass but converge, one BOM per
> pass, to the same clean fixed point. No `∀ strings` theorem is
> claimed for either formatter: both are heuristic line-based
> rewriters, and a proof for arbitrary strings would require
> reasoning over their full state machines.

Warning: idempotence ≠ correctness. `F_n` wraps over-width lines only
where a comma/operator break point exists (lines without one are
left as-is and still reported) and guesses statement boundaries
heuristically; `F_l` mirrors `F_n` by delegation (its standalone
fallback inserts no missing `;`). `F(F(x)) = F(x)` says the output
is a fixed point of the rewriter, not that it is clean or canonical.

### 2.3 Proof sketch (image ⊆ fixed points, per formatter)

`F_n` is built as a composition of normalisations that are each the
identity on their own output, applied to features computed from
*masked* text (string/char/comment interiors blanked
length-preservingly), so re-running the analysis on formatted output
recomputes the same verdicts; `F_l` delegates to `F_n`:

* `F_n` (`tools/nova_fmt.py:1459`): strip ≤1 BOM (l.1471); LF-normalise
  (`_normalize`, l.1312 — output is CR-free); per line, delete exactly
  the stray `;`s `_analyze` flagged (l.384; survivors re-analyse as
  properly terminated: a `;` clears the pending statement),
  insert exactly the missing `;` at the recorded position; rstrip
  trailing whitespace; blank lines → `""`, trailing blank lines popped,
  exactly one final LF; re-indent to `_analyze`'s expected level,
  which depends only on masked-token delimiter/continuation state —
  invariant under the whitespace/indent changes just made. The
  line fixes iterate to a fixpoint within the call (bounded loop,
  l.1476), and over-width lines are wrapped where a break point
  exists or passed through untouched where none does — both stable
  on re-entry. Hence `image(F_n)` (within the ≤1-BOM domain) is
  contained in `Fix(F_n)`, modulo the heuristic statement classifier
  agreeing with itself — which is where the sketch ends and
  corpus/mutation evidence (§2.1, 137 + 117 + 16 cases, zero
  failures) carries the claim.
* `F_l` (`tools/lsp_server.py:441`): delegates to
  `nova_fmt.format_text`, so `image(F_l) ⊆ Fix(F_l)` carries over
  from `F_n` whenever `nova_fmt` loads (the path taken in this
  repo, where both modules are loaded from `tools/`). The former
  standalone line heuristic survives only as `_format_text_fallback`
  (l.588), used when `nova_fmt` is unavailable or raises.

Existing suites corroborate independently: `tests/test_nova_fmt.py`
asserts idempotence over all repo samples, `tests/test_lsp_server.py`
asserts the first-10 examples are LSP fixed points with no diagnostics.

---

## 3. Test evidence (this session)

| Check | Result |
|---|---|
| Existing Rust suite `cargo test` in `src/lexer` | 29 unit + 3 integration passed |
| Rust harness, all fixtures, both `split_gt_gt` configs | `SUMMARY ok=274 lexerr=0 lossy=0 readerr=0` (137 files × 2) |
| Rust harness, 18 synthetic cases (12 valid / 6 invalid) | valid: lossless both configs; invalid: LEXERR both configs; `lossy=0` throughout |
| Rust harness, `F(messy)` outputs (cross-check T1∘T2) | lossless, lex-ok, both configs |
| Python oracle over corpus (negative evidence) | accepts 128/137, rejects 9; token concat 144 ≠ 269 chars on `01-result-propagation.nova` |
| `F_n`, `F_l` on `examples/` (13) | idempotent **and** identity, both |
| `F_n`, `F_l` on all fixtures (137) | idempotent, both; `F_n` identity on the canonical fixtures; `F_l` = `F_n` by delegation |
| Mutations of examples (9 × 13) + synthetic edges (16) | idempotent under both formatters, all cases |
| Double-BOM boundary | both non-idempotent (1 BOM/pass, LEX002-invalid input); converge one pass per BOM; single BOM idempotent |
| `tests/test_lexer_formatter_props.py` | **16 passed** (pytest; also 16 OK under `unittest`) |

Test-to-theorem map: `TestRustLexerLosslessness` → T1 (premise: all
fixtures lex; conclusion: `reconstruct == source`, both configs;
synthetic invalid inputs never lossy). `TestOracleLexerIsNotLossless`
→ §1.3. `TestFormatterIdempotence` → T2a/T2b, fixed points, mutations,
synthetics, and the §2.2 boundary.

## 4. Limitations

1. Neither theorem is machine-checked (no Coq/Lean/Agda artefact);
   T1's sketch is an invariant argument over the Rust scanner and
   T2's over two heuristic Python rewriters. Confidence comes from
   exhaustive in-repo corpus coverage plus mutation/synthetic cases.
2. T2 is scoped to lex-valid inputs with ≤1 leading BOM; the
   double-BOM counterexample (§2.2) is real for both formatters on
   arbitrary strings (`F_l` via delegation to `F_n`), and no
   `∀ strings` idempotence proof is claimed for either.
3. The Rust lexer's Unicode 17 XID/NFC tables are placeholders
   (lib.rs:11–35); this does not affect losslessness (rejected input
   is an `Err`) but does affect which identifiers lex successfully.
4. Both formatters are line-based heuristics, not the lossless CST
   formatter of SPEC-0001 (`tools/nova_fmt.py` docstring ll.60–95);
   idempotence observed here does not imply spec-canonical output.

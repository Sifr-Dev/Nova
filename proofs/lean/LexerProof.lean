/-
# LexerProof — simplified token/trivia span-partition theorem

Simplified model only: a source text is a `List Char`, and a lexing result
is a list of lexemes, each carrying exactly two segments in order — leading
`trivia` (whitespace/comments in the real lexer) followed by token `text` —
together with explicit spans `[triviaStart, tokenStart)` and
`[tokenStart, tokenStop)`. This mirrors the *shape* of the real Rust lexer
(`src/parser/src/lexer.rs`): whitespace/comments accumulate as
`leading_trivia` on the following token and trailing trivia lands on the
EOF token, so `concat(trivia ++ text)` over all tokens should reproduce the
source. Here that claim is proved for an abstract list of lexemes satisfying
the partition hypotheses below.

Definitions: `SliceEq src a t` says the source slice starting at `a` of
length `t.length` equals `t`. `LexemeWellFormed src l` says both segments of
`l` slice-match the source and their spans have exactly the segment lengths.
`LexemeEndsAt 0 ls src.length` says the lexemes chain consecutively from
offset `0` and the last stop is the source length (`EndsAt` on the expanded
segment list `segsOf ls` is the same statement one level down).

Main theorem (`lexeme_partition`, by induction over the lexeme/segment
list): under those hypotheses,

* reconstruction: `concatLexemes ls = src` — concatenating each lexeme's
  trivia then text, in order, reproduces the source;
* coverage: every index `i < src.length` lies in some segment
  (`s.start ≤ i < s.stop` for a segment `s ∈ segsOf ls`);
* non-overlap: segments are pairwise ordered-disjoint
  (`List.Pairwise (fun a b => a.stop ≤ b.start) (segsOf ls)`);
* length accounting: the segment text lengths sum to `src.length`.

Scope limits versus the real Rust lexer (`src/parser/src/lexer.rs`,
`src/parser/src/cst.rs` `Span`, plus the oracle/checker lexers):

* Positions here are `List Char` indices (one per `Char`). The Rust lexer's
  spans are *byte* offsets into a UTF-8 `String` (`Span { start, end }`
  byte range; multi-byte scalars advance `pos` by `len_utf8()`), and its
  `line`/`col` tracking has no counterpart here.
* There is no tokenize/scanning function in this file and no theorem that
  any real lexer produces a lexeme list satisfying the hypotheses. The
  slice-matching and chaining conditions are *assumed*, not derived from a
  scanning loop. Nothing here covers: token-kind classification
  (`TokenKind`, keywords), longest-match operators, `as?`/`as!` attachment,
  identifier rules (Unicode 17 XID_Start/XID_Continue tables, the leading
  `_` extension, the 255-byte cap), numeric/string/char/byte-string lexing
  and escapes, whitespace/comment recognition, BOM handling, unterminated
  literal/comment errors, or unexpected-character errors. Segment contents
  are arbitrary `List Char`s; `SegKind` records only the trivia/token
  distinction made when expanding a lexeme.
* EOF is not modelled as a distinct token kind: a trailing EOF lexeme with
  empty `text` (and any trailing trivia) fits the model, as does an empty
  lexeme list for the empty source, but neither is required or singled out.
* No Unicode normalization (NFC), grapheme, or byte-length semantics.

Build (core Lean 4 only, no Mathlib): `~/.elan/bin/lean LexerProof.lean`
from `proofs/lean/`, or `lake build` from `proofs/lean/`.
-/

/-- Whether a segment is a lexeme's leading trivia or its token text.
Only this distinction is retained from the real lexer's `TokenKind`. -/
inductive SegKind
  | trivia
  | token
deriving DecidableEq, Repr

/-- One source segment: a piece of text occupying `[start, stop)`. -/
structure Seg where
  kind : SegKind
  text : List Char
  start : Nat
  stop : Nat
deriving DecidableEq, Repr

/-- One lexeme: leading trivia followed by token text, with the trivia span
`[triviaStart, tokenStart)` and the token span `[tokenStart, tokenStop)`. -/
structure Lexeme where
  trivia : List Char
  text : List Char
  triviaStart : Nat
  tokenStart : Nat
  tokenStop : Nat
deriving DecidableEq, Repr

/-- The source slice of length `t.length` starting at `a` is exactly `t`. -/
def SliceEq (src : List Char) (a : Nat) (t : List Char) : Prop :=
  (src.drop a).take t.length = t

/-- A segment is well formed against `src` iff its span length equals its
text length and its text is the corresponding source slice. -/
def SegWellFormed (src : List Char) (s : Seg) : Prop :=
  s.start + s.text.length = s.stop ∧ SliceEq src s.start s.text

/-- A lexeme is well formed against `src` iff both its trivia and its text
slice-match the source and both spans have exactly the segment lengths. -/
def LexemeWellFormed (src : List Char) (l : Lexeme) : Prop :=
  l.triviaStart + l.trivia.length = l.tokenStart ∧
  l.tokenStart + l.text.length = l.tokenStop ∧
  SliceEq src l.triviaStart l.trivia ∧
  SliceEq src l.tokenStart l.text

/-- The segment list `segs` chains consecutively starting at `pos` and ends
at `fin`: the first segment starts at `pos`, each next segment starts where
the previous one stopped, and the last stop (`pos` itself if the list is
empty) is `fin`. -/
def EndsAt (pos : Nat) : List Seg → Nat → Prop
  | [], fin => pos = fin
  | s :: ss, fin => s.start = pos ∧ EndsAt s.stop ss fin

/-- The lexeme list `ls` chains consecutively starting at `pos` and ends at
`fin`: each lexeme's trivia starts where the previous lexeme stopped. -/
def LexemeEndsAt (pos : Nat) : List Lexeme → Nat → Prop
  | [], fin => pos = fin
  | l :: ls, fin => l.triviaStart = pos ∧ LexemeEndsAt l.tokenStop ls fin

/-- The two segments of one lexeme, trivia first, then token text. -/
def lexemeSegs (l : Lexeme) : List Seg :=
  [⟨SegKind.trivia, l.trivia, l.triviaStart, l.tokenStart⟩,
   ⟨SegKind.token, l.text, l.tokenStart, l.tokenStop⟩]

/-- Expand every lexeme into its trivia and token segments, in order. -/
def segsOf (ls : List Lexeme) : List Seg :=
  ls.flatMap lexemeSegs

/-- Concatenate segment texts in order. -/
def concatSegs (segs : List Seg) : List Char :=
  (segs.map Seg.text).flatten

/-- Concatenate, for each lexeme in order, its trivia then its token text. -/
def concatLexemes (ls : List Lexeme) : List Char :=
  ls.flatMap (fun l => l.trivia ++ l.text)

/-! ## Basic slice and chaining lemmas -/

/-- If the slice at `a` is `t`, the source suffix at `a` splits as
`t` followed by the suffix after the slice. -/
theorem drop_eq_append_of_slice {src : List Char} {a : Nat} {t : List Char}
    (h : SliceEq src a t) :
    src.drop a = t ++ src.drop (a + t.length) := by
  unfold SliceEq at h
  have hsplit := List.take_append_drop t.length (src.drop a)
  rw [h, List.drop_drop] at hsplit
  exact hsplit.symm

theorem endsAt_pos_le_fin {pos fin : Nat} {segs : List Seg}
    (h : EndsAt pos segs fin) (hmono : ∀ s ∈ segs, s.start ≤ s.stop) :
    pos ≤ fin := by
  induction segs generalizing pos with
  | nil => exact Nat.le_of_eq h
  | cons s ss ih =>
    obtain ⟨hstart, htail⟩ := h
    have hs : s.start ≤ s.stop := hmono s (by simp)
    have htailmono : ∀ t ∈ ss, t.start ≤ t.stop :=
      fun t ht => hmono t (List.mem_cons_of_mem s ht)
    have hle := ih htail htailmono
    omega

/-- Every segment in a chain starting at `pos` starts at or after `pos`. -/
theorem endsAt_start_le_of_mem {pos fin : Nat} {segs : List Seg} {s : Seg}
    (h : EndsAt pos segs fin) (hmono : ∀ t ∈ segs, t.start ≤ t.stop)
    (hmem : s ∈ segs) : pos ≤ s.start := by
  induction segs generalizing pos with
  | nil => simp at hmem
  | cons a ss ih =>
    obtain ⟨hstart, htail⟩ := h
    have ha : a.start ≤ a.stop := hmono a (by simp)
    have htailmono : ∀ t ∈ ss, t.start ≤ t.stop :=
      fun t ht => hmono t (List.mem_cons_of_mem a ht)
    rcases List.mem_cons.mp hmem with rfl | hmem
    · omega
    · have hle := ih htail htailmono hmem
      omega

/-- Every segment in a chain ending at `fin` stops at or before `fin`. -/
theorem endsAt_stop_le_fin_of_mem {pos fin : Nat} {segs : List Seg} {s : Seg}
    (h : EndsAt pos segs fin) (hmono : ∀ t ∈ segs, t.start ≤ t.stop)
    (hmem : s ∈ segs) : s.stop ≤ fin := by
  induction segs generalizing pos with
  | nil => simp at hmem
  | cons a ss ih =>
    obtain ⟨hstart, htail⟩ := h
    have htailmono : ∀ t ∈ ss, t.start ≤ t.stop :=
      fun t ht => hmono t (List.mem_cons_of_mem a ht)
    rcases List.mem_cons.mp hmem with rfl | hmem
    · exact endsAt_pos_le_fin htail htailmono
    · exact ih htail htailmono hmem

/-- The final stop of a chain is the start offset plus the total segment
text length (given each span length equals its text length). -/
theorem endsAt_length {pos fin : Nat} {segs : List Seg}
    (h : EndsAt pos segs fin)
    (hlen : ∀ s ∈ segs, s.start + s.text.length = s.stop) :
    fin = pos + (concatSegs segs).length := by
  induction segs generalizing pos with
  | nil =>
    have : pos = fin := h
    simp [concatSegs]
    omega
  | cons s ss ih =>
    obtain ⟨hstart, htail⟩ := h
    have hslen : s.start + s.text.length = s.stop := hlen s (by simp)
    have htaillen : ∀ t ∈ ss, t.start + t.text.length = t.stop :=
      fun t ht => hlen t (List.mem_cons_of_mem s ht)
    have iht := ih htail htaillen
    have hconcat : concatSegs (s :: ss) = s.text ++ concatSegs ss := rfl
    rw [hconcat, List.length_append]
    omega

theorem length_concatSegs (segs : List Seg) :
    (concatSegs segs).length = (segs.map (fun s => s.text.length)).sum := by
  simp [concatSegs, List.length_flatten, List.map_map, Function.comp_def]

/-- Chaining appends: a chain followed by a chain starting where the first
ended is a chain over the concatenated segment lists. -/
theorem endsAt_append {pos mid fin : Nat} {a b : List Seg}
    (h1 : EndsAt pos a mid) (h2 : EndsAt mid b fin) :
    EndsAt pos (a ++ b) fin := by
  induction a generalizing pos with
  | nil =>
    have : pos = mid := h1
    subst this
    exact h2
  | cons s ss ih =>
    obtain ⟨hstart, htail⟩ := h1
    exact ⟨hstart, ih htail⟩

/-! ## Segment-level partition theorem (induction over the segment list) -/

/-- Reconstruction at a general starting offset: if `segs` chains from `pos`
to exactly the source length and every segment slice-matches the source,
the source suffix at `pos` is the concatenation of the segment texts. -/
theorem drop_eq_concatSegs_of_endsAt {src : List Char} {pos : Nat}
    {segs : List Seg}
    (hchain : EndsAt pos segs src.length)
    (hwell : ∀ s ∈ segs, SegWellFormed src s) :
    src.drop pos = concatSegs segs := by
  induction segs generalizing pos with
  | nil =>
    have hpos : pos = src.length := hchain
    have hdrop : src.drop pos = [] := by
      rw [List.drop_eq_nil_iff]
      omega
    rw [hdrop]
    rfl
  | cons s ss ih =>
    obtain ⟨hstart, htail⟩ := hchain
    obtain ⟨hlen, hslice⟩ := hwell s (by simp)
    have htailwell : ∀ t ∈ ss, SegWellFormed src t :=
      fun t ht => hwell t (List.mem_cons_of_mem s ht)
    have ih' := ih htail htailwell
    have hsplit := drop_eq_append_of_slice hslice
    rw [hlen] at hsplit
    have hconcat : concatSegs (s :: ss) = s.text ++ concatSegs ss := rfl
    rw [hconcat, ← ih', ← hstart]
    exact hsplit

/-- Reconstruction: concatenating the segment texts of a partition of
`src` (chaining from `0` to `src.length`, every segment slice-matching)
reproduces `src`. -/
theorem concatSegs_eq_src_of_partition {src : List Char} {segs : List Seg}
    (hchain : EndsAt 0 segs src.length)
    (hwell : ∀ s ∈ segs, SegWellFormed src s) :
    concatSegs segs = src := by
  have h := drop_eq_concatSegs_of_endsAt hchain hwell
  rw [List.drop_zero] at h
  exact h.symm

/-- Coverage: under the same hypotheses, every source index lies in some
segment of the chain. -/
theorem covered_of_endsAt {src : List Char} {pos : Nat} {segs : List Seg}
    {i : Nat}
    (hchain : EndsAt pos segs src.length)
    (hpos : pos ≤ i) (hi : i < src.length) :
    ∃ s ∈ segs, s.start ≤ i ∧ i < s.stop := by
  induction segs generalizing pos with
  | nil =>
    have hpos' : pos = src.length := hchain
    omega
  | cons s ss ih =>
    obtain ⟨hstart, htail⟩ := hchain
    by_cases hlt : i < s.stop
    · exact ⟨s, by simp, by omega, hlt⟩
    · have hge : s.stop ≤ i := Nat.le_of_not_lt hlt
      obtain ⟨t, htmem, ht1, ht2⟩ := ih htail hge
      exact ⟨t, List.mem_cons_of_mem s htmem, ht1, ht2⟩

/-- Non-overlap: segments of a chain are pairwise ordered-disjoint, i.e.
each earlier segment stops at or before every later segment starts. -/
theorem pairwise_disjoint_of_endsAt {pos fin : Nat} {segs : List Seg}
    (hchain : EndsAt pos segs fin)
    (hmono : ∀ s ∈ segs, s.start ≤ s.stop) :
    segs.Pairwise (fun a b => a.stop ≤ b.start) := by
  induction segs generalizing pos with
  | nil => exact List.Pairwise.nil
  | cons s ss ih =>
    obtain ⟨hstart, htail⟩ := hchain
    have htailmono : ∀ t ∈ ss, t.start ≤ t.stop :=
      fun t ht => hmono t (List.mem_cons_of_mem s ht)
    apply List.Pairwise.cons
    · intro t ht
      exact endsAt_start_le_of_mem htail htailmono ht
    · exact ih htail htailmono

/-- Length accounting: the segment text lengths of a partition of `src`
sum to `src.length`. -/
theorem sum_text_lengths_eq_of_partition {src : List Char} {segs : List Seg}
    (hchain : EndsAt 0 segs src.length)
    (hwell : ∀ s ∈ segs, SegWellFormed src s) :
    (segs.map (fun s => s.text.length)).sum = src.length := by
  have hlen : ∀ s ∈ segs, s.start + s.text.length = s.stop :=
    fun s hs => (hwell s hs).1
  have h1 := endsAt_length hchain hlen
  rw [length_concatSegs] at h1
  omega

/-! ## From lexemes to segments -/

/-- The two segments of a lexeme chain from its trivia start to its token
stop, by construction of the spans. -/
theorem endsAt_lexemeSegs (l : Lexeme) :
    EndsAt l.triviaStart (lexemeSegs l) l.tokenStop :=
  ⟨rfl, rfl, rfl⟩

/-- Lexeme-level chaining transfers to the expanded segment list. -/
theorem lexemeEndsAt_segsOf {pos fin : Nat} {ls : List Lexeme}
    (h : LexemeEndsAt pos ls fin) : EndsAt pos (segsOf ls) fin := by
  induction ls generalizing pos with
  | nil =>
    have : pos = fin := h
    subst this
    rfl
  | cons l ls ih =>
    obtain ⟨hstart, htail⟩ := h
    have happ := endsAt_append (endsAt_lexemeSegs l) (ih htail)
    have hsegs : segsOf (l :: ls) = lexemeSegs l ++ segsOf ls := rfl
    rw [hsegs, ← hstart]
    exact happ

/-- Expanding lexemes into segments and concatenating gives the lexeme
concatenation (trivia then text, per lexeme, in order). -/
theorem concatSegs_segsOf (ls : List Lexeme) :
    concatSegs (segsOf ls) = concatLexemes ls := by
  induction ls with
  | nil => rfl
  | cons l ls ih =>
    have h1 : segsOf (l :: ls) = lexemeSegs l ++ segsOf ls := rfl
    have h2 : concatLexemes (l :: ls) = (l.trivia ++ l.text) ++ concatLexemes ls := rfl
    rw [h1, h2, ← ih]
    simp [lexemeSegs, concatSegs, List.append_assoc]

/-- Every expanded segment of a well-formed lexeme list is well formed
against the source. -/
theorem segWellFormed_of_mem_segsOf {src : List Char} {ls : List Lexeme}
    (hwell : ∀ l ∈ ls, LexemeWellFormed src l) :
    ∀ s ∈ segsOf ls, SegWellFormed src s := by
  intro s hs
  obtain ⟨l, hl, hls⟩ := List.mem_flatMap.mp hs
  obtain ⟨h1, h2, h3, h4⟩ := hwell l hl
  simp [lexemeSegs] at hls
  rcases hls with rfl | rfl
  · exact ⟨h1, h3⟩
  · exact ⟨h2, h4⟩

/-- A well-formed lexeme's two spans are ordered:
`triviaStart ≤ tokenStart ≤ tokenStop`. -/
theorem lexemeWellFormed_bounds {src : List Char} {l : Lexeme}
    (h : LexemeWellFormed src l) :
    l.triviaStart ≤ l.tokenStart ∧ l.tokenStart ≤ l.tokenStop := by
  obtain ⟨h1, h2, -, -⟩ := h
  omega

/-- Every index in a lexeme's combined span lies in its trivia span or in
its token span. -/
theorem lexeme_interval_cover {l : Lexeme} {i : Nat}
    (h1 : l.triviaStart ≤ i) (h2 : i < l.tokenStop) :
    (l.triviaStart ≤ i ∧ i < l.tokenStart) ∨
    (l.tokenStart ≤ i ∧ i < l.tokenStop) := by
  by_cases h : i < l.tokenStart
  · exact Or.inl ⟨h1, h⟩
  · exact Or.inr ⟨Nat.le_of_not_lt h, h2⟩

/-! ## Main lexeme partition theorem -/

/-- **Token/trivia span partition.** If lexemes slice-match `src`, have
span lengths equal to their segment lengths, chain consecutively from `0`,
and end exactly at `src.length`, then:

* concatenating trivia+text over the lexemes in order reconstructs `src`;
* the expanded segments cover `[0, src.length)`;
* the expanded segments are pairwise ordered-disjoint (non-overlapping);
* the expanded segment text lengths sum to `src.length`. -/
theorem lexeme_partition {src : List Char} {ls : List Lexeme}
    (hchain : LexemeEndsAt 0 ls src.length)
    (hwell : ∀ l ∈ ls, LexemeWellFormed src l) :
    concatLexemes ls = src ∧
    (∀ i, i < src.length →
      ∃ s ∈ segsOf ls, s.start ≤ i ∧ i < s.stop) ∧
    (segsOf ls).Pairwise (fun a b => a.stop ≤ b.start) ∧
    ((segsOf ls).map (fun s => s.text.length)).sum = src.length := by
  have hsegchain := lexemeEndsAt_segsOf hchain
  have hsegwell := segWellFormed_of_mem_segsOf hwell
  have hmono : ∀ s ∈ segsOf ls, s.start ≤ s.stop := by
    intro s hs
    have h := (hsegwell s hs).1
    omega
  refine ⟨?_, ?_, ?_, ?_⟩
  · rw [← concatSegs_segsOf]
    exact concatSegs_eq_src_of_partition hsegchain hsegwell
  · intro i hi
    exact covered_of_endsAt hsegchain (Nat.zero_le i) hi
  · exact pairwise_disjoint_of_endsAt hsegchain hmono
  · exact sum_text_lengths_eq_of_partition hsegchain hsegwell

/-- Reconstruction corollary, stated directly about lexemes. -/
theorem concatLexemes_eq_src_of_partition {src : List Char} {ls : List Lexeme}
    (hchain : LexemeEndsAt 0 ls src.length)
    (hwell : ∀ l ∈ ls, LexemeWellFormed src l) :
    concatLexemes ls = src :=
  (lexeme_partition hchain hwell).1

/-- Coverage corollary, stated directly about the expanded segments. -/
theorem segsOf_cover_of_partition {src : List Char} {ls : List Lexeme}
    (hchain : LexemeEndsAt 0 ls src.length)
    (hwell : ∀ l ∈ ls, LexemeWellFormed src l) :
    ∀ i, i < src.length → ∃ s ∈ segsOf ls, s.start ≤ i ∧ i < s.stop :=
  (lexeme_partition hchain hwell).2.1

/-- Non-overlap corollary: the expanded segments, in order, are pairwise
ordered-disjoint. -/
theorem segsOf_pairwise_disjoint_of_partition {src : List Char}
    {ls : List Lexeme}
    (hchain : LexemeEndsAt 0 ls src.length)
    (hwell : ∀ l ∈ ls, LexemeWellFormed src l) :
    (segsOf ls).Pairwise (fun a b => a.stop ≤ b.start) :=
  (lexeme_partition hchain hwell).2.2.1

/-! ## Concrete example: `let x = 1` -/

/-- Example source text: `let x = 1` (9 characters). -/
def exampleSrc : List Char :=
  ['l', 'e', 't', ' ', 'x', ' ', '=', ' ', '1']

/-- Example lexemes for `exampleSrc`: `let`, `x`, `=`, `1`, each preceded
by its leading trivia (empty for the first). -/
def exampleLexemes : List Lexeme :=
  [⟨[], ['l', 'e', 't'], 0, 0, 3⟩,
   ⟨[' '], ['x'], 3, 4, 5⟩,
   ⟨[' '], ['='], 5, 6, 7⟩,
   ⟨[' '], ['1'], 7, 8, 9⟩]

theorem exampleSrc_length : exampleSrc.length = 9 := by decide

theorem exampleLexemes_wellFormed :
    ∀ l ∈ exampleLexemes, LexemeWellFormed exampleSrc l := by
  intro l hl
  simp [exampleLexemes] at hl
  rcases hl with rfl | rfl | rfl | rfl <;>
    (unfold LexemeWellFormed SliceEq; decide)

theorem exampleLexemes_chain :
    LexemeEndsAt 0 exampleLexemes exampleSrc.length :=
  ⟨rfl, rfl, rfl, rfl, exampleSrc_length.symm⟩

theorem example_concatLexemes : concatLexemes exampleLexemes = exampleSrc := by
  decide

/-- The example satisfies the full partition theorem. -/
theorem example_let_x_eq_one_partition :
    concatLexemes exampleLexemes = exampleSrc ∧
    (∀ i, i < exampleSrc.length →
      ∃ s ∈ segsOf exampleLexemes, s.start ≤ i ∧ i < s.stop) ∧
    (segsOf exampleLexemes).Pairwise (fun a b => a.stop ≤ b.start) ∧
    ((segsOf exampleLexemes).map (fun s => s.text.length)).sum =
      exampleSrc.length :=
  lexeme_partition exampleLexemes_chain exampleLexemes_wellFormed

/-- The empty source with no lexemes is a (vacuous) partition. -/
theorem empty_partition :
    concatLexemes ([] : List Lexeme) = ([] : List Char) ∧
    LexemeEndsAt 0 ([] : List Lexeme) ([] : List Char).length :=
  ⟨rfl, rfl⟩

#print axioms drop_eq_append_of_slice
#print axioms endsAt_length
#print axioms concatSegs_eq_src_of_partition
#print axioms covered_of_endsAt
#print axioms pairwise_disjoint_of_endsAt
#print axioms sum_text_lengths_eq_of_partition
#print axioms lexemeEndsAt_segsOf
#print axioms concatSegs_segsOf
#print axioms segWellFormed_of_mem_segsOf
#print axioms lexeme_partition
#print axioms concatLexemes_eq_src_of_partition
#print axioms segsOf_cover_of_partition
#print axioms segsOf_pairwise_disjoint_of_partition
#print axioms example_let_x_eq_one_partition
#print axioms exampleLexemes_wellFormed

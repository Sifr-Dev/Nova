/-
# NumericTraps — scratch-`Int` i64 overflow/trap characterizations

Scratch model only: unbounded `Int` arithmetic with the i64 range predicate
below. This is not Nova/oracle/codegen semantics. Operations covered:
addition, subtraction, multiplication, negation, the div/mod trap
*condition* (`b = 0` or `MIN / -1`, matching `proofs/NUMERIC-TRAPS.md` /
spec SEMANTICS §4), and shift-amount bounds (`0 ≤ s < 64`) together with
the exact left-shift overflow predicate at a natural shift amount.
Other widths, floats, truncating-quotient/right-shift *values*, and
wrapping/checked/saturating forms are out of scope.

Claims proved here:

* Universal add: for all integers `a b`,
  `AddOverflows a b ↔ a + b < I64Min ∨ I64Max < a + b`, i.e. overflow iff
  the exact sum is outside `[I64Min, I64Max]`; non-overflow iff the exact
  sum is in range. Sign-specialized corollaries for non-negative and
  non-positive operands are also proved.
* Universal sub: `SubOverflows a b ↔ a - b < I64Min ∨ I64Max < a - b`.
* Negation (in-range operand): `NegOverflows a ↔ a = I64Min`.
* Multiplication (in particular for in-range operands): `MulOverflows a b`
  iff the exact product is outside `[I64Min, I64Max]`.
* Div/mod traps: `DivTraps a b` and `ModTraps a b` are both defined as
  `b = 0 ∨ (a = I64Min ∧ b = -1)` (the `MIN % -1` trap is oracle-pinned
  even though the mathematical remainder is `0`); the two trap kinds
  (div-by-zero vs. `MIN / -1` overflow) are disjoint.
* Shifts: `BadShiftAmount s ↔ s < 0 ∨ 64 ≤ s`, equivalently
  `¬ ValidShiftAmount s` where `ValidShiftAmount s := 0 ≤ s ∧ s < 64`;
  every amount is bad or valid, and a valid amount is in i64 range.
  For a natural shift amount, `ShlOverflows a s` iff the exact product
  `a * 2^s` is outside `[I64Min, I64Max]`.
* Boundary corpus: the 7 values
  `{MIN, MAX, -1, 0, 1, MIN+1, MAX-1}` (same order as
  `proofs/NUMERIC-TRAPS.md`). Kernel-checked Boolean computations verify
  the formulations above on the corpus — add: 12 overflowing of 49 pairs;
  sub: 13 of 49; mul: 18 of 49; neg: 1 of 7; div and mod traps: 8 of 49
  each (7 div-by-zero + `MIN / -1`); bad shift amounts: 5 of 7 — matching
  the corresponding rows of `NUMERIC-TRAPS.md`. Bridge lemmas connect the
  Boolean computations to the propositional definitions for arbitrary
  operands.
* Pivotal instances: `MAX+1`, `MIN+(-1)`, `MAX+MAX`, `MIN+MIN` overflow;
  `MIN+MAX = -1`, `MIN+1`, `MAX+(-1)` do not overflow; `MIN-1` and
  `MAX-(-1)` overflow; `-MIN` overflows (only `MIN` negates with
  overflow); `MIN*(-1)`, `MAX*MAX`, `3037000500^2` overflow while
  `3037000499^2 ≤ MAX` does not; `MIN / -1` and `MIN%-1` trap; shift
  amounts `-1` and `64` are bad, `0` and `63` are valid.

Build (core Lean 4 only, no Mathlib):
`lake build` from `proofs/lean/`, or
`lean proofs/lean/NumericTraps.lean` from the Nova root.
-/

/-- Minimum i64 value as an unbounded integer: `-2^63`. -/
def I64Min : Int := -(2 ^ 63)

/-- Maximum i64 value as an unbounded integer: `2^63 - 1`. -/
def I64Max : Int := 2 ^ 63 - 1

/-- An unbounded integer is representable as i64 iff it lies in range. -/
def InI64 (n : Int) : Prop := I64Min ≤ n ∧ n ≤ I64Max

/-- Scratch-model add overflow: the exact sum is not representable. -/
def AddOverflows (a b : Int) : Prop := ¬ InI64 (a + b)

/-- Scratch-model sub overflow: the exact difference is not representable. -/
def SubOverflows (a b : Int) : Prop := ¬ InI64 (a - b)

/-- Scratch-model mul overflow: the exact product is not representable. -/
def MulOverflows (a b : Int) : Prop := ¬ InI64 (a * b)

/-- Scratch-model negation overflow: the exact negation is not representable. -/
def NegOverflows (a : Int) : Prop := ¬ InI64 (-a)

/-- Scratch-model div trap condition, matching the spec
(`proofs/NUMERIC-TRAPS.md`, SEMANTICS §4): division traps iff `b = 0`
(div-by-zero kind) or `a = I64Min ∧ b = -1` (overflow kind, since the
quotient `2^63` is unrepresentable). -/
def DivTraps (a b : Int) : Prop := b = 0 ∨ (a = I64Min ∧ b = -1)

/-- Scratch-model mod trap condition: remainder traps under exactly the
same condition as division (`b = 0`, or `MIN % -1` whose quotient is
unrepresentable — oracle-pinned, even though the remainder would be `0`). -/
def ModTraps (a b : Int) : Prop := b = 0 ∨ (a = I64Min ∧ b = -1)

/-- A shift amount is valid iff `0 ≤ s < 64` (i64 width). -/
def ValidShiftAmount (s : Int) : Prop := 0 ≤ s ∧ s < 64

/-- A shift amount is bad iff it lies outside `[0, 64)`. -/
def BadShiftAmount (s : Int) : Prop := s < 0 ∨ 64 ≤ s

/-- Scratch-model left-shift overflow at a natural amount `s`: the exact
result `a * 2^s` is not representable. (Amount validity for an `Int`
amount is `ValidShiftAmount`/`BadShiftAmount` above.) -/
def ShlOverflows (a : Int) (s : Nat) : Prop := ¬ InI64 (a * 2 ^ s)

/-- The 7-value boundary corpus, in the order used by `NUMERIC-TRAPS.md`. -/
def boundaryValues : List Int :=
  [I64Min, I64Max, -1, 0, 1, I64Min + 1, I64Max - 1]

/-- Boolean range test: `true` iff `n` is in the i64 range. -/
def inI64Bool (n : Int) : Bool :=
  decide (I64Min ≤ n) && decide (n ≤ I64Max)

/-- Boolean add-overflow test, range formulation. -/
def addOverflowsBool (a b : Int) : Bool :=
  !(inI64Bool (a + b))

/-- Boolean add-overflow test, out-of-range formulation. -/
def addOutOfRangeBool (a b : Int) : Bool :=
  decide (a + b < I64Min) || decide (I64Max < a + b)

/-- Boolean sub-overflow test, range formulation. -/
def subOverflowsBool (a b : Int) : Bool :=
  !(inI64Bool (a - b))

/-- Boolean mul-overflow test, range formulation. -/
def mulOverflowsBool (a b : Int) : Bool :=
  !(inI64Bool (a * b))

/-- Boolean negation-overflow test, range formulation. -/
def negOverflowsBool (a : Int) : Bool :=
  !(inI64Bool (-a))

/-- Boolean div-trap test: `b = 0` or `a = I64Min ∧ b = -1`. -/
def divTrapsBool (a b : Int) : Bool :=
  decide (b = 0) || (decide (a = I64Min) && decide (b = -1))

/-- Boolean mod-trap test: same condition as `divTrapsBool`. -/
def modTrapsBool (a b : Int) : Bool :=
  divTrapsBool a b

/-- Boolean bad-shift-amount test. -/
def badShiftAmountBool (s : Int) : Bool :=
  decide (s < 0) || decide (64 ≤ s)

/-- `I64Min` is `-9223372036854775808`. -/
theorem i64Min_eq : I64Min = -9223372036854775808 := by decide

/-- `I64Max` is `9223372036854775807`. -/
theorem i64Max_eq : I64Max = 9223372036854775807 := by decide

theorem i64Min_lt_i64Max : I64Min < I64Max := by decide

theorem i64Min_in_range : InI64 I64Min := by
  unfold InI64
  decide

theorem i64Max_in_range : InI64 I64Max := by
  unfold InI64
  decide

theorem boundaryValues_length : boundaryValues.length = 7 := by decide

/-! ## Universal characterization -/

/-- Universal add-overflow characterization (all integers `a b`, no range
hypothesis needed): overflow iff the exact sum is below `I64Min` or above
`I64Max`. -/
theorem add_overflow_iff (a b : Int) :
    AddOverflows a b ↔ a + b < I64Min ∨ I64Max < a + b := by
  unfold AddOverflows InI64
  omega

/-- In-range operands version of the universal characterization. -/
theorem add_overflow_iff_of_in_range (a b : Int)
    (_ha : InI64 a) (_hb : InI64 b) :
    AddOverflows a b ↔ a + b < I64Min ∨ I64Max < a + b :=
  add_overflow_iff a b

/-- Non-overflow iff the exact sum is in the i64 range, in which case the
exact sum is the (in-range) result. -/
theorem not_add_overflow_iff (a b : Int) :
    ¬ AddOverflows a b ↔ InI64 (a + b) := by
  unfold AddOverflows
  simp

theorem not_add_overflow_in_range (a b : Int)
    (h : ¬ AddOverflows a b) : InI64 (a + b) :=
  (not_add_overflow_iff a b).mp h

theorem add_overflow_of_lt (a b : Int) (h : a + b < I64Min) :
    AddOverflows a b :=
  (add_overflow_iff a b).mpr (Or.inl h)

theorem add_overflow_of_gt (a b : Int) (h : I64Max < a + b) :
    AddOverflows a b :=
  (add_overflow_iff a b).mpr (Or.inr h)

/-- For non-negative operands, overflow is exactly exceeding `I64Max`
(the sum cannot fall below `I64Min`). -/
theorem add_overflow_iff_of_nonneg (a b : Int)
    (ha : 0 ≤ a) (_hb : 0 ≤ b) (_ha' : InI64 a) (_hb' : InI64 b) :
    AddOverflows a b ↔ I64Max < a + b := by
  unfold AddOverflows InI64 at *
  omega

/-- For non-positive operands, overflow is exactly falling below `I64Min`
(the sum cannot exceed `I64Max`). -/
theorem add_overflow_iff_of_nonpos (a b : Int)
    (ha : a ≤ 0) (_hb : b ≤ 0) (_ha' : InI64 a) (_hb' : InI64 b) :
    AddOverflows a b ↔ a + b < I64Min := by
  unfold AddOverflows InI64 at *
  omega

/-- Adding zero never overflows an in-range operand. -/
theorem not_add_overflow_zero (a : Int) (ha : InI64 a) :
    ¬ AddOverflows a 0 := by
  unfold AddOverflows InI64 at *
  omega

/-- Add overflow is symmetric in the operands. -/
theorem add_overflow_comm (a b : Int) :
    AddOverflows a b ↔ AddOverflows b a := by
  unfold AddOverflows InI64
  omega

/-! ## Boolean bridges -/

theorem inI64Bool_eq_true_iff (n : Int) :
    inI64Bool n = true ↔ InI64 n := by
  simp [inI64Bool, InI64]

theorem addOverflowsBool_eq_true_iff (a b : Int) :
    addOverflowsBool a b = true ↔ AddOverflows a b := by
  unfold addOverflowsBool AddOverflows
  rw [Bool.not_eq_true', Bool.eq_false_iff]
  exact not_congr (inI64Bool_eq_true_iff (a + b))

theorem addOutOfRangeBool_eq_true_iff (a b : Int) :
    addOutOfRangeBool a b = true ↔ a + b < I64Min ∨ I64Max < a + b := by
  simp [addOutOfRangeBool]

/-- The two Boolean overflow formulations agree with each other and with
the propositional characterization, for arbitrary operands. -/
theorem add_overflow_bool_correct (a b : Int) :
    (addOverflowsBool a b = true ↔ AddOverflows a b) ∧
    (addOutOfRangeBool a b = true ↔ AddOverflows a b) := by
  refine ⟨addOverflowsBool_eq_true_iff a b, ?_⟩
  rw [addOutOfRangeBool_eq_true_iff]
  exact (add_overflow_iff a b).symm

/-! ## Boundary corpus (7 values, all 49 add pairs) -/

/-- Kernel check over the whole boundary corpus: the range formulation
and the out-of-range formulation of add overflow agree on every one of
the 49 operand pairs. -/
theorem boundary_add_bool_agree :
    boundaryValues.all (fun a => boundaryValues.all (fun b =>
      addOverflowsBool a b == addOutOfRangeBool a b)) = true := by
  decide

/-- Exactly 12 of the 49 boundary add pairs overflow (the `+` row of
`NUMERIC-TRAPS.md`: 49 cases, 12 trap-overflow). -/
theorem boundary_add_overflow_count :
    (boundaryValues.flatMap (fun a =>
      boundaryValues.filter (fun b => addOverflowsBool a b))).length = 12 := by
  decide

/-- Exactly 37 of the 49 boundary add pairs do not overflow. -/
theorem boundary_add_no_overflow_count :
    (boundaryValues.flatMap (fun a =>
      boundaryValues.filter (fun b => !addOverflowsBool a b))).length = 37 := by
  decide

/-- Propositional form of the boundary-corpus characterization: for every
pair of boundary values, overflow (propositionally) is equivalent to the
exact sum being out of range. The kernel-checked content behind "every
pair" is `boundary_add_bool_agree` together with the universal bridge
lemmas `addOverflowsBool_eq_true_iff` / `addOutOfRangeBool_eq_true_iff`
and `add_overflow_iff`. -/
theorem boundary_add_characterization (a b : Int)
    (_ha : a ∈ boundaryValues) (_hb : b ∈ boundaryValues) :
    AddOverflows a b ↔ a + b < I64Min ∨ I64Max < a + b :=
  add_overflow_iff a b

/-! ## Pivotal instances -/

theorem max_add_one_overflows : AddOverflows I64Max 1 := by
  unfold AddOverflows InI64
  decide

theorem min_add_neg_one_overflows : AddOverflows I64Min (-1) := by
  unfold AddOverflows InI64
  decide

theorem max_add_max_overflows : AddOverflows I64Max I64Max := by
  unfold AddOverflows InI64
  decide

theorem min_add_min_overflows : AddOverflows I64Min I64Min := by
  unfold AddOverflows InI64
  decide

theorem min_add_max_no_overflow :
    ¬ AddOverflows I64Min I64Max ∧ I64Min + I64Max = -1 := by
  unfold AddOverflows InI64
  decide

theorem min_add_one_no_overflow :
    ¬ AddOverflows I64Min 1 ∧ I64Min + 1 = -9223372036854775807 := by
  unfold AddOverflows InI64
  decide

theorem max_add_neg_one_no_overflow :
    ¬ AddOverflows I64Max (-1) ∧ I64Max + (-1) = 9223372036854775806 := by
  unfold AddOverflows InI64
  decide

theorem min_add_zero_no_overflow : ¬ AddOverflows I64Min 0 :=
  not_add_overflow_zero I64Min i64Min_in_range

theorem max_add_zero_no_overflow : ¬ AddOverflows I64Max 0 :=
  not_add_overflow_zero I64Max i64Max_in_range

/-! ## Universal sub / mul / neg characterizations -/

/-- `-I64Min = I64Max + 1 = 2^63`: negating `I64Min` exceeds `I64Max` by one. -/
theorem neg_i64Min_eq : -I64Min = I64Max + 1 := by decide

theorem i64Min_nonpos : I64Min ≤ 0 := by decide

theorem zero_le_i64Max : 0 ≤ I64Max := by decide

theorem sixtyfour_le_i64Max : 64 ≤ I64Max := by decide

/-- Universal sub-overflow characterization (all integers `a b`): overflow
iff the exact difference is below `I64Min` or above `I64Max`. -/
theorem sub_overflow_iff (a b : Int) :
    SubOverflows a b ↔ a - b < I64Min ∨ I64Max < a - b := by
  unfold SubOverflows InI64
  omega

/-- In-range operands version of the universal sub characterization. -/
theorem sub_overflow_iff_of_in_range (a b : Int)
    (_ha : InI64 a) (_hb : InI64 b) :
    SubOverflows a b ↔ a - b < I64Min ∨ I64Max < a - b :=
  sub_overflow_iff a b

/-- Non-overflow iff the exact difference is in the i64 range. -/
theorem not_sub_overflow_iff (a b : Int) :
    ¬ SubOverflows a b ↔ InI64 (a - b) := by
  unfold SubOverflows
  simp

theorem sub_overflow_of_lt (a b : Int) (h : a - b < I64Min) :
    SubOverflows a b :=
  (sub_overflow_iff a b).mpr (Or.inl h)

theorem sub_overflow_of_gt (a b : Int) (h : I64Max < a - b) :
    SubOverflows a b :=
  (sub_overflow_iff a b).mpr (Or.inr h)

/-- Subtracting zero never overflows an in-range operand. -/
theorem not_sub_overflow_zero (a : Int) (ha : InI64 a) :
    ¬ SubOverflows a 0 := by
  unfold SubOverflows InI64 at *
  omega

/-- Subtracting an operand from itself always yields `0`, never overflows. -/
theorem not_sub_overflow_self (a : Int) :
    ¬ SubOverflows a a := by
  have h : a - a = 0 := by omega
  unfold SubOverflows InI64
  rw [h]
  decide

/-- Universal mul-overflow characterization (all integers `a b`): overflow
iff the exact product is below `I64Min` or above `I64Max`. -/
theorem mul_overflow_iff (a b : Int) :
    MulOverflows a b ↔ a * b < I64Min ∨ I64Max < a * b := by
  unfold MulOverflows InI64
  omega

/-- In-range-operands version of the mul characterization: for `a b` in
the i64 range, overflow iff the exact product lies outside `[I64Min, I64Max]`
(and non-overflow iff the exact product is in range). -/
theorem mul_overflow_iff_of_in_range (a b : Int)
    (_ha : InI64 a) (_hb : InI64 b) :
    MulOverflows a b ↔ a * b < I64Min ∨ I64Max < a * b :=
  mul_overflow_iff a b

/-- Non-overflow iff the exact product is in the i64 range. -/
theorem not_mul_overflow_iff (a b : Int) :
    ¬ MulOverflows a b ↔ InI64 (a * b) := by
  unfold MulOverflows
  simp

/-- For non-negative in-range operands, mul overflow is exactly exceeding
`I64Max` (the product cannot fall below `I64Min`). -/
theorem mul_overflow_iff_of_nonneg (a b : Int)
    (ha : 0 ≤ a) (hb : 0 ≤ b) (_ha' : InI64 a) (_hb' : InI64 b) :
    MulOverflows a b ↔ I64Max < a * b := by
  have hprod : 0 ≤ a * b := Int.mul_nonneg ha hb
  have hmin : I64Min ≤ 0 := i64Min_nonpos
  unfold MulOverflows InI64 at *
  omega

/-- Multiplying by zero always yields `0`, never overflows. -/
theorem not_mul_overflow_zero_right (a : Int) :
    ¬ MulOverflows a 0 := by
  have h : a * 0 = 0 := by omega
  unfold MulOverflows InI64
  rw [h]
  decide

/-- Mul overflow is symmetric in the operands. -/
theorem mul_overflow_comm (a b : Int) :
    MulOverflows a b ↔ MulOverflows b a := by
  unfold MulOverflows
  rw [Int.mul_comm a b]

/-- Universal non-overflow for negation: no overflow iff `-a` is in range. -/
theorem not_neg_overflow_iff (a : Int) :
    ¬ NegOverflows a ↔ InI64 (-a) := by
  unfold NegOverflows
  simp

/-- Negation overflow characterization for an in-range operand: `-a`
overflows iff `a = I64Min` (then `-a = I64Max + 1`). This also applies
to `a * -1`: see `mul_neg_one_overflow_iff_of_in_range`. -/
theorem neg_overflow_iff (a : Int) (ha : InI64 a) :
    NegOverflows a ↔ a = I64Min := by
  have h1 : -I64Min = I64Max + 1 := neg_i64Min_eq
  have h2 : I64Min ≤ 0 := i64Min_nonpos
  unfold NegOverflows InI64 at *
  omega

/-- Named in-range form of `neg_overflow_iff`. -/
theorem neg_overflow_iff_of_in_range (a : Int) (ha : InI64 a) :
    NegOverflows a ↔ a = I64Min :=
  neg_overflow_iff a ha

/-- For an in-range operand different from `I64Min`, negation is safe and
the exact negation is in range. -/
theorem not_neg_overflow_of_ne_min (a : Int) (ha : InI64 a)
    (hne : a ≠ I64Min) : ¬ NegOverflows a :=
  fun h => hne ((neg_overflow_iff a ha).mp h)

/-- Multiplying an in-range operand by `-1` overflows iff it is `I64Min`
(the `MIN * -1` case). -/
theorem mul_neg_one_overflow_iff_of_in_range (a : Int) (ha : InI64 a) :
    MulOverflows a (-1) ↔ a = I64Min := by
  have h : MulOverflows a (-1) ↔ NegOverflows a := by
    unfold MulOverflows NegOverflows
    rw [show a * -1 = -a by omega]
  rw [h]
  exact neg_overflow_iff a ha

/-! ## Div / mod trap predicates (matching the spec condition) -/

/-- Div traps decompose into the div-by-zero case and the `MIN / -1` case. -/
theorem div_traps_iff (a b : Int) :
    DivTraps a b ↔ b = 0 ∨ (a = I64Min ∧ b = -1) :=
  Iff.rfl

/-- Mod traps decompose into the div-by-zero case and the `MIN / -1` case:
the same condition as division. -/
theorem mod_traps_iff (a b : Int) :
    ModTraps a b ↔ b = 0 ∨ (a = I64Min ∧ b = -1) :=
  Iff.rfl

/-- Div and mod trap under exactly the same condition. -/
theorem div_traps_iff_mod_traps (a b : Int) :
    DivTraps a b ↔ ModTraps a b :=
  Iff.rfl

/-- A divisor of zero always traps both div and mod. -/
theorem div_traps_of_b_eq_zero (a : Int) : DivTraps a 0 :=
  Or.inl rfl

theorem mod_traps_of_b_eq_zero (a : Int) : ModTraps a 0 :=
  Or.inl rfl

/-- `MIN / -1` traps (overflow kind): the quotient `2^63` is unrepresentable. -/
theorem div_traps_min_div_neg_one : DivTraps I64Min (-1) :=
  Or.inr ⟨rfl, rfl⟩

/-- `MIN % -1` traps (overflow kind, oracle-pinned). -/
theorem mod_traps_min_div_neg_one : ModTraps I64Min (-1) :=
  Or.inr ⟨rfl, rfl⟩

/-- The div-by-zero and `MIN / -1` cases are disjoint (`b` cannot be both
`0` and `-1`). -/
theorem div_traps_cases_disjoint (a b : Int) :
    ¬ (b = 0 ∧ (a = I64Min ∧ b = -1)) := by
  omega

/-- Non-trapping (div) iff the divisor is nonzero and the pair is not
`MIN / -1`. -/
theorem not_div_traps_iff (a b : Int) :
    ¬ DivTraps a b ↔ b ≠ 0 ∧ ¬ (a = I64Min ∧ b = -1) := by
  simp [DivTraps]

/-- Non-trapping (mod) iff the divisor is nonzero and the pair is not
`MIN % -1`. -/
theorem not_mod_traps_iff (a b : Int) :
    ¬ ModTraps a b ↔ b ≠ 0 ∧ ¬ (a = I64Min ∧ b = -1) := by
  simp [ModTraps]

/-- The exact quotient for `MIN / -1` would be `-I64Min = I64Max + 1`,
which is out of i64 range — hence the overflow trap. -/
theorem min_div_neg_one_quotient_not_in_range :
    ¬ InI64 (-I64Min) := by
  unfold InI64
  decide

/-- `MIN % -1` traps even though the (Lean `Int`) remainder is `0`:
the trap is driven by the unrepresentable quotient, matching the
oracle-pinned spec condition, not by the remainder value. -/
theorem mod_min_neg_one_traps_despite_zero_remainder :
    ModTraps I64Min (-1) ∧ I64Min % -1 = 0 :=
  ⟨mod_traps_min_div_neg_one, by decide⟩

/-! ## Shift amount bounds -/

/-- Bad amount iff not valid amount: `s < 0 ∨ 64 ≤ s ↔ ¬ (0 ≤ s ∧ s < 64)`. -/
theorem bad_shift_amount_iff (s : Int) :
    BadShiftAmount s ↔ ¬ ValidShiftAmount s := by
  unfold BadShiftAmount ValidShiftAmount
  omega

/-- Valid amount unfolds to `0 ≤ s < 64`. -/
theorem valid_shift_amount_iff (s : Int) :
    ValidShiftAmount s ↔ 0 ≤ s ∧ s < 64 :=
  Iff.rfl

/-- Not bad iff valid. -/
theorem not_bad_shift_amount_iff (s : Int) :
    ¬ BadShiftAmount s ↔ ValidShiftAmount s := by
  unfold BadShiftAmount ValidShiftAmount
  omega

/-- Every shift amount is bad or valid (exhaustive dichotomy). -/
theorem bad_or_valid_shift_amount (s : Int) :
    BadShiftAmount s ∨ ValidShiftAmount s := by
  unfold BadShiftAmount ValidShiftAmount
  omega

/-- A valid shift amount (`0 ≤ s < 64`) is itself in the i64 range. -/
theorem valid_shift_amount_in_range (s : Int)
    (hs : ValidShiftAmount s) : InI64 s := by
  unfold ValidShiftAmount at hs
  have h1 : I64Min ≤ 0 := i64Min_nonpos
  have h2 : 64 ≤ I64Max := sixtyfour_le_i64Max
  unfold InI64
  omega

/-- Left-shift overflow at a natural amount: overflow iff the exact
result `a * 2^s` is below `I64Min` or above `I64Max`. -/
theorem shl_overflow_iff (a : Int) (s : Nat) :
    ShlOverflows a s ↔ a * 2 ^ s < I64Min ∨ I64Max < a * 2 ^ s := by
  unfold ShlOverflows InI64
  omega

/-- Shifting left by `0` never overflows an in-range operand. -/
theorem not_shl_overflow_zero (a : Int) (ha : InI64 a) :
    ¬ ShlOverflows a 0 := by
  simpa [ShlOverflows] using ha

/-! ## Boolean bridges for sub / mul / neg / div / mod / shift amounts -/

theorem subOverflowsBool_eq_true_iff (a b : Int) :
    subOverflowsBool a b = true ↔ SubOverflows a b := by
  unfold subOverflowsBool SubOverflows
  rw [Bool.not_eq_true', Bool.eq_false_iff]
  exact not_congr (inI64Bool_eq_true_iff (a - b))

theorem mulOverflowsBool_eq_true_iff (a b : Int) :
    mulOverflowsBool a b = true ↔ MulOverflows a b := by
  unfold mulOverflowsBool MulOverflows
  rw [Bool.not_eq_true', Bool.eq_false_iff]
  exact not_congr (inI64Bool_eq_true_iff (a * b))

theorem negOverflowsBool_eq_true_iff (a : Int) :
    negOverflowsBool a = true ↔ NegOverflows a := by
  unfold negOverflowsBool NegOverflows
  rw [Bool.not_eq_true', Bool.eq_false_iff]
  exact not_congr (inI64Bool_eq_true_iff (-a))

theorem divTrapsBool_eq_true_iff (a b : Int) :
    divTrapsBool a b = true ↔ DivTraps a b := by
  simp [divTrapsBool, DivTraps]

theorem modTrapsBool_eq_true_iff (a b : Int) :
    modTrapsBool a b = true ↔ ModTraps a b := by
  simp [modTrapsBool, divTrapsBool, ModTraps]

theorem badShiftAmountBool_eq_true_iff (s : Int) :
    badShiftAmountBool s = true ↔ BadShiftAmount s := by
  simp [badShiftAmountBool, BadShiftAmount]

/-! ## Boundary corpus counts for sub / mul / neg / div / mod / shift amounts -/

/-- Exactly 13 of the 49 boundary sub pairs overflow (the `-` row of
`NUMERIC-TRAPS.md`: 49 cases, 13 trap-overflow). -/
theorem boundary_sub_overflow_count :
    (boundaryValues.flatMap (fun a =>
      boundaryValues.filter (fun b => subOverflowsBool a b))).length = 13 := by
  decide

/-- Exactly 18 of the 49 boundary mul pairs overflow (the `*` row of
`NUMERIC-TRAPS.md`: 49 cases, 18 trap-overflow). -/
theorem boundary_mul_overflow_count :
    (boundaryValues.flatMap (fun a =>
      boundaryValues.filter (fun b => mulOverflowsBool a b))).length = 18 := by
  decide

/-- Exactly 1 of the 7 boundary values overflows under negation (`MIN`). -/
theorem boundary_neg_overflow_count :
    (boundaryValues.filter (fun a => negOverflowsBool a)).length = 1 := by
  decide

/-- Exactly 8 of the 49 boundary div pairs trap (7 div-by-zero + `MIN / -1`). -/
theorem boundary_div_traps_count :
    (boundaryValues.flatMap (fun a =>
      boundaryValues.filter (fun b => divTrapsBool a b))).length = 8 := by
  decide

/-- Exactly 8 of the 49 boundary mod pairs trap (7 div-by-zero + `MIN / -1`). -/
theorem boundary_mod_traps_count :
    (boundaryValues.flatMap (fun a =>
      boundaryValues.filter (fun b => modTrapsBool a b))).length = 8 := by
  decide

/-- Exactly 5 of the 7 boundary shift amounts are bad (`MIN`, `MIN+1`,
`-1`, `MAX-1`, `MAX`); `0` and `1` are valid. -/
theorem boundary_bad_shift_amount_count :
    (boundaryValues.filter (fun s => badShiftAmountBool s)).length = 5 := by
  decide

/-! ## Pivotal instances for sub / mul / neg / div / mod / shifts -/

theorem min_sub_one_overflows : SubOverflows I64Min 1 := by
  unfold SubOverflows InI64
  decide

theorem max_sub_neg_one_overflows : SubOverflows I64Max (-1) := by
  unfold SubOverflows InI64
  decide

theorem min_mul_neg_one_overflows : MulOverflows I64Min (-1) := by
  unfold MulOverflows InI64
  decide

theorem max_mul_max_overflows : MulOverflows I64Max I64Max := by
  unfold MulOverflows InI64
  decide

/-- `3037000499 = floor(sqrt(I64Max))`: its square is in range. -/
theorem sqrt_max_sq_no_overflow :
    ¬ MulOverflows 3037000499 3037000499 ∧
    3037000499 * 3037000499 = 9223372030926249001 := by
  unfold MulOverflows InI64
  decide

/-- `3037000500^2 > I64Max`: its square overflows. -/
theorem sqrt_max_plus_one_sq_overflows :
    MulOverflows 3037000500 3037000500 := by
  unfold MulOverflows InI64
  decide

theorem zero_mul_min_no_overflow : ¬ MulOverflows 0 I64Min := by
  unfold MulOverflows InI64
  decide

theorem min_neg_overflows : NegOverflows I64Min :=
  (neg_overflow_iff I64Min i64Min_in_range).mpr rfl

theorem max_neg_no_overflow :
    ¬ NegOverflows I64Max ∧ -I64Max = -9223372036854775807 := by
  unfold NegOverflows InI64
  decide

theorem neg_one_mul_max_no_overflow :
    ¬ MulOverflows (-1) I64Max := by
  unfold MulOverflows InI64
  decide

theorem bad_shift_amount_neg_one : BadShiftAmount (-1) := by
  unfold BadShiftAmount
  decide

theorem bad_shift_amount_sixtyfour : BadShiftAmount 64 := by
  unfold BadShiftAmount
  decide

theorem bad_shift_amount_min : BadShiftAmount I64Min := by
  unfold BadShiftAmount
  decide

theorem bad_shift_amount_max : BadShiftAmount I64Max := by
  unfold BadShiftAmount
  decide

theorem valid_shift_amount_zero : ValidShiftAmount 0 := by
  unfold ValidShiftAmount
  decide

theorem valid_shift_amount_sixtythree : ValidShiftAmount 63 := by
  unfold ValidShiftAmount
  decide

theorem not_bad_shift_amount_sixtythree :
    ¬ BadShiftAmount 63 ∧ ¬ BadShiftAmount 0 := by
  unfold BadShiftAmount
  decide

/-- `1 << 63 = 2^63 = I64Max + 1` overflows at amount `63`. -/
theorem one_shl_sixtythree_overflows : ShlOverflows 1 63 := by
  unfold ShlOverflows InI64
  decide

/-- `1 << 62 = 2^62` is in range. -/
theorem one_shl_sixtytwo_no_overflow : ¬ ShlOverflows 1 62 := by
  unfold ShlOverflows InI64
  decide

/-- `(-1) << 63 = -2^63 = I64Min` is in range. -/
theorem neg_one_shl_sixtythree_no_overflow : ¬ ShlOverflows (-1) 63 := by
  unfold ShlOverflows InI64
  decide

theorem shl_zero_min_no_overflow : ¬ ShlOverflows I64Min 0 :=
  not_shl_overflow_zero I64Min i64Min_in_range

#print axioms add_overflow_iff
#print axioms add_overflow_iff_of_nonneg
#print axioms boundary_add_bool_agree
#print axioms boundary_add_overflow_count
#print axioms sub_overflow_iff
#print axioms sub_overflow_iff_of_in_range
#print axioms neg_overflow_iff
#print axioms neg_overflow_iff_of_in_range
#print axioms mul_overflow_iff
#print axioms mul_overflow_iff_of_in_range
#print axioms mul_overflow_iff_of_nonneg
#print axioms mul_neg_one_overflow_iff_of_in_range
#print axioms div_traps_iff
#print axioms mod_traps_iff
#print axioms not_div_traps_iff
#print axioms bad_shift_amount_iff
#print axioms not_bad_shift_amount_iff
#print axioms bad_or_valid_shift_amount
#print axioms valid_shift_amount_in_range
#print axioms shl_overflow_iff
#print axioms boundary_sub_overflow_count
#print axioms boundary_mul_overflow_count
#print axioms boundary_neg_overflow_count
#print axioms boundary_div_traps_count
#print axioms boundary_mod_traps_count
#print axioms boundary_bad_shift_amount_count

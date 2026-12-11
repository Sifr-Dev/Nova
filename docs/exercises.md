# Nova exercises — 20 hands-on extensions of the first ten

Twenty small exercises that build, two at a time, on the ten concept
programs in [`examples/first10/`](../examples/first10/). Each exercise
gives a **goal**, a **starter hint**, a complete starter snippet, the
**expected output**, and the governing **spec chapter**.

## How to run an exercise

Save a snippet to a file (for example `ex01.nova`) and, from the
repository root, check it with the Rust parser and run it with the
Python oracle:

```bash
cargo run --quiet --manifest-path src/parser/Cargo.toml -- ex01.nova
PYTHONPATH=src python3 -m oracle ex01.nova
```

- The Rust parser prints a CST and exits 0 when the snippet **parses**
  (exit 2 on a parse error). It makes no type/effect claim.
- The oracle ([`src/oracle/README.md`](../src/oracle/README.md)) is a
  subset interpreter: types and effect sets are parsed and discarded.
  "Runnable" below means only that the oracle exits 0 and its stdout
  exactly matches the stated expected output. It is not a checker or
  compiler pass — no exercise here claims `check` or `build` success.
- Parser background: [`src/parser/README.md`](../src/parser/README.md).

### Status labels (verified against this checkout)

- **Runnable** — Rust parser: pass (exit 0); oracle: pass, stdout
  exactly matches Expected output. (18 exercises.)
- **Runnable in the oracle; schematic for the Rust parser today** —
  oracle: pass, stdout matches; Rust parser: fail with `SV205` at the
  normative `reshape_checked[Target]` call spelling. The square
  brackets are intentional: the documented indexed exception in
  [`spec/GRAMMAR.md`](../spec/GRAMMAR.md) §3.3 and
  [`spec/indexed.md`](../spec/indexed.md) says these spellings must
  not be converted to angle brackets. The Rust parser rejects the
  same spelling in `examples/first10/08` today; the snippet is kept
  in the normative spelling and labelled honestly rather than
  rewritten. (Exercises 15–16.)

Related spelling note for Exercises 11–14: the normative indexed
spellings are `Array[T, N]` / `Tensor[T, S]` (square brackets, same
exception), but the current Rust parser rejects a square-bracket
type in a `let` (`SV205`, as in first10 `06`/`07`). Those snippets
therefore omit the type ascription and use a bare list literal,
which both engines accept; the ascription form is pointed out in
their starter hints as a predict-and-observe experiment.

## Base examples (first ten)

- [`01-result-propagation.nova`](../examples/first10/01-result-propagation.nova) ([`.out`](../examples/first10/01-result-propagation.out)) — Concept: Result propagation with ? and fail.
- [`02-enum-match.nova`](../examples/first10/02-enum-match.nova) ([`.out`](../examples/first10/02-enum-match.out)) — Concept: enum values matched with dotted ctor patterns.
- [`03-loop-mutation.nova`](../examples/first10/03-loop-mutation.nova) ([`.out`](../examples/first10/03-loop-mutation.out)) — Concept: let mut places updated inside a for loop.
- [`04-text-len-chars.nova`](../examples/first10/04-text-len-chars.nova) ([`.out`](../examples/first10/04-text-len-chars.out)) — Concept: len counts UTF-8 bytes, chars yields scalars.
- [`05-string-interpolation.nova`](../examples/first10/05-string-interpolation.nova) ([`.out`](../examples/first10/05-string-interpolation.out)) — Concept: interpolation builds an owned String.
- [`06-array-fixed.nova`](../examples/first10/06-array-fixed.nova) ([`.out`](../examples/first10/06-array-fixed.out)) — Concept: fixed-size Array, len, indexing, mutation.
- [`07-tensor-index.nova`](../examples/first10/07-tensor-index.nova) ([`.out`](../examples/first10/07-tensor-index.out)) — Concept: Tensor shape, row-major indexing, len as numel.
- [`08-reshape-checked.nova`](../examples/first10/08-reshape-checked.nova) ([`.out`](../examples/first10/08-reshape-checked.out)) — Concept: reshape_checked crosses dynamic to fixed, or reports mismatch.
- [`09-option-match.nova`](../examples/first10/09-option-match.nova) ([`.out`](../examples/first10/09-option-match.out)) — Concept: Option matched with .Some and .None patterns.
- [`10-scope-spawn-join.nova`](../examples/first10/10-scope-spawn-join.nova) ([`.out`](../examples/first10/10-scope-spawn-join.out)) — Concept: structured scope, spawn blocks, joining handles.

## Summary

| # | Exercise | Spec |
|---|---|---|
| 1 | Chain two `?` propagations | [`spec/SPEC-0001.md`](../spec/SPEC-0001.md) (Errors); [`spec/GRAMMAR.md`](../spec/GRAMMAR.md) §5 |
| 2 | Match on `Err` and print the message | [`spec/SPEC-0001.md`](../spec/SPEC-0001.md) (Errors); [`spec/GRAMMAR.md`](../spec/GRAMMAR.md) §5.1 |
| 3 | Add unit variants to an enum | [`spec/GRAMMAR.md`](../spec/GRAMMAR.md) §3.4, §5.1 |
| 4 | Guarded enum patterns with `when` | [`spec/GRAMMAR.md`](../spec/GRAMMAR.md) §5.1 |
| 5 | `while` + `continue`: sum the evens | [`spec/GRAMMAR.md`](../spec/GRAMMAR.md) §4, §7 |
| 6 | Nested `while` loops mutating one total | [`spec/GRAMMAR.md`](../spec/GRAMMAR.md) §4; [`spec/scope-cleanup.md`](../spec/scope-cleanup.md) SC-LP |
| 7 | Count vowels over `chars(s)` | [`spec/text.md`](../spec/text.md) TX-CHAR, TX-LEN |
| 8 | `len` before and after concatenation | [`spec/text.md`](../spec/text.md) TX-LEN, TX-OWN |
| 9 | Interpolation with an arithmetic hole | [`spec/text.md`](../spec/text.md) TX-INTERP, TX-DISP |
| 10 | Interpolation, then `push_str` | [`spec/text.md`](../spec/text.md) TX-INTERP, TX-OWN; [`stdlib/text.md`](../stdlib/text.md) |
| 11 | Sum a fixed array by index | [`spec/indexed.md`](../spec/indexed.md) IX-TYPE, IX-OPS |
| 12 | Swap two array elements | [`spec/indexed.md`](../spec/indexed.md) IX-OPS |
| 13 | Flat row-major tensor indexing | [`spec/indexed.md`](../spec/indexed.md) IX-TYPE, IX-OPS |
| 14 | Map flat indices to rows | [`spec/indexed.md`](../spec/indexed.md) IX-IDX, IX-OPS |
| 15 | `reshape_checked` rejects a wrong size | [`spec/indexed.md`](../spec/indexed.md) IX-CONV |
| 16 | `reshape_checked` to `Tensor` | [`spec/indexed.md`](../spec/indexed.md) IX-CONV |
| 17 | Chain an `Option` transform twice | [`spec/flow.md`](../spec/flow.md) FL-OPT |
| 18 | Guarded `Option` match (three outcomes) | [`spec/flow.md`](../spec/flow.md) FL-OPT, FL-REF |
| 19 | Join spawned handles in reverse order | [`spec/GRAMMAR.md`](../spec/GRAMMAR.md) §6; [`spec/scope-cleanup.md`](../spec/scope-cleanup.md) SC-J |
| 20 | Bounded chan + `shield` send + `recv` | [`spec/GRAMMAR.md`](../spec/GRAMMAR.md) §6; [`spec/scope-cleanup.md`](../spec/scope-cleanup.md) SC-J, SC-X |

## Exercises

### Exercise 1 — Chain two `?` propagations

Builds on [`01-result-propagation.nova`](../examples/first10/01-result-propagation.nova) ([`.out`](../examples/first10/01-result-propagation.out)).

- **Goal:** Propagate through two fallible calls in sequence: the
  result of the first `?` feeds the second call.
- **Starter hint:** Start from first10/01's `checked_add_one`. Apply
  your helper twice before printing, bind the intermediate result,
  and only then print. Predict what happens if you pass a negative
  price to the first call.

```nova
fn discounted(price: i64) -> Result<i64, str> !{} {
    if price < 0 {
        fail "negative price";
    }
    Ok(price - 5)
}

fn main() -> Result<Unit, str> !{IoWrite} {
    let a = discounted(52)?;
    let b = discounted(a)?;
    print(b);
    Ok(())
}
```

- **Expected output:**

```text
42
```

- **Spec:** [`spec/SPEC-0001.md`](../spec/SPEC-0001.md) (Errors — `Result`, `?`, `fail`); [`spec/GRAMMAR.md`](../spec/GRAMMAR.md) §5 (expressions, postfix `?`).
- **Status: runnable.** Rust parser: pass. Oracle: pass, stdout matches.

### Exercise 2 — Match on `Err` and print the message

Builds on [`01-result-propagation.nova`](../examples/first10/01-result-propagation.nova) ([`.out`](../examples/first10/01-result-propagation.out)).

- **Goal:** Handle both outcomes with `match` instead of `?`, and
  print the error string itself on the `Err` arm.
- **Starter hint:** Bind the error payload (`e`) in the `.Err(e)` arm
  and print the binding. Try a negative input and a positive input
  and predict both lines before running.

```nova
fn halved(x: i64) -> Result<i64, str> !{} {
    if x < 0 {
        fail "cannot halve a negative";
    }
    Ok(x / 2)
}

fn main() -> Result<Unit, str> !{IoWrite} {
    match halved(-8) {
        .Ok(n) => print(n),
        .Err(e) => print(e),
    }
    match halved(81) {
        .Ok(n) => print(n),
        .Err(e) => print(e),
    }
    Ok(())
}
```

- **Expected output:**

```text
cannot halve a negative
40
```

- **Spec:** [`spec/SPEC-0001.md`](../spec/SPEC-0001.md) (Errors); [`spec/GRAMMAR.md`](../spec/GRAMMAR.md) §5.1 (`match` and dotted-constructor patterns).
- **Status: runnable.** Rust parser: pass. Oracle: pass, stdout matches.

### Exercise 3 — Add unit variants to an enum

Builds on [`02-enum-match.nova`](../examples/first10/02-enum-match.nova) ([`.out`](../examples/first10/02-enum-match.out)).

- **Goal:** Declare an enum whose variants carry no payload, match
  them exhaustively, and construct values with the dotted spelling.
- **Starter hint:** Compare with first10/02's payload variants: a
  unit variant is written `.Green` with no parentheses, both in the
  declaration and at the use site.

```nova
enum Light {
    .Red,
    .Amber,
    .Green,
}

fn wait_seconds(l: Light) -> i64 !{} {
    match l {
        .Red => 45,
        .Amber => 10,
        .Green => 0,
    }
}

fn main() -> Result<Unit, str> !{IoWrite} {
    print(wait_seconds(.Green));
    print(wait_seconds(.Red));
    Ok(())
}
```

- **Expected output:**

```text
0
45
```

- **Spec:** [`spec/GRAMMAR.md`](../spec/GRAMMAR.md) §3.4 (composite types: `enum` declarations, leading-dot variants); [`spec/GRAMMAR.md`](../spec/GRAMMAR.md) §5.1 (patterns).
- **Status: runnable.** Rust parser: pass. Oracle: pass, stdout matches.

### Exercise 4 — Guarded enum patterns with `when`

Builds on [`02-enum-match.nova`](../examples/first10/02-enum-match.nova) ([`.out`](../examples/first10/02-enum-match.out)).

- **Goal:** Split one payload variant into several arms with `when`
  guards, ending in a catch-all arm for the same variant.
- **Starter hint:** Each guard arm re-binds the payload (`v`). The
  final `.C(_)` arm has no guard, so the match stays exhaustive for
  every other value. Try removing it and predict what the checker
  would say (the oracle traps `match-non-exhaustive` at runtime
  instead).

```nova
enum Temp {
    .C(i64),
}

fn label(t: Temp) -> i64 !{} {
    match t {
        .C(v) when v < 0 => -1,
        .C(v) when v == 0 => 0,
        .C(_) => 1,
    }
}

fn main() -> Result<Unit, str> !{IoWrite} {
    print(label(.C(-12)));
    print(label(.C(0)));
    print(label(.C(25)));
    Ok(())
}
```

- **Expected output:**

```text
-1
0
1
```

- **Spec:** [`spec/GRAMMAR.md`](../spec/GRAMMAR.md) §5.1 (`match` patterns and `when` guards).
- **Status: runnable.** Rust parser: pass. Oracle: pass, stdout matches.

### Exercise 5 — `while` + `continue`: sum the evens

Builds on [`03-loop-mutation.nova`](../examples/first10/03-loop-mutation.nova) ([`.out`](../examples/first10/03-loop-mutation.out)).

- **Goal:** Accumulate into a `let mut` place inside a `while` loop,
  skipping odd values with `continue`.
- **Starter hint:** Increment the counter *before* the `continue`
  test, or the loop never advances past an odd number. Check:
  2 + 4 + 6 + 8 + 10 = 30.

```nova
fn main() -> Result<Unit, str> !{IoWrite} {
    let mut total: i64 = 0;
    let mut i: i64 = 0;
    while i < 10 {
        i = i + 1;
        if i % 2 == 1 {
            continue;
        }
        total = total + i;
    }
    print(total);
    Ok(())
}
```

- **Expected output:**

```text
30
```

- **Spec:** [`spec/GRAMMAR.md`](../spec/GRAMMAR.md) §4 (statements: `while`, `break`, `continue`); [`spec/GRAMMAR.md`](../spec/GRAMMAR.md) §7 (ownership-visible syntax: `let mut` places).
- **Status: runnable.** Rust parser: pass. Oracle: pass, stdout matches.

### Exercise 6 — Nested `while` loops mutating one total

Builds on [`03-loop-mutation.nova`](../examples/first10/03-loop-mutation.nova) ([`.out`](../examples/first10/03-loop-mutation.out)).

- **Goal:** Multiply by repeated addition: an outer and an inner
  `while` loop both mutate the same accumulator.
- **Starter hint:** The inner counter must be re-initialised on
  every outer iteration, inside the outer block. Count the inner
  trips: 8 × 7 = 56 increments.

```nova
fn main() -> Result<Unit, str> !{IoWrite} {
    let mut total: i64 = 0;
    let mut i: i64 = 0;
    while i < 8 {
        i = i + 1;
        let mut j: i64 = 0;
        while j < 7 {
            j = j + 1;
            total = total + 1;
        }
    }
    print(total);
    Ok(())
}
```

- **Expected output:**

```text
56
```

- **Spec:** [`spec/GRAMMAR.md`](../spec/GRAMMAR.md) §4 (statements and blocks); [`spec/scope-cleanup.md`](../spec/scope-cleanup.md) SC-LP (loop-iteration scope).
- **Status: runnable.** Rust parser: pass. Oracle: pass, stdout matches.

### Exercise 7 — Count vowels over `chars(s)`

Builds on [`04-text-len-chars.nova`](../examples/first10/04-text-len-chars.nova) ([`.out`](../examples/first10/04-text-len-chars.out)).

- **Goal:** Iterate the Unicode scalars of a text value with
  `chars(s)` and compare each `char` against char literals.
- **Starter hint:** `chars` yields `char` scalars, so compare with
  single-quoted literals (`'o'`), not strings. `"nova"` contains
  two vowels.

```nova
fn main() -> Result<Unit, str> !{IoWrite} {
    let s = "nova";
    let mut vowels: i64 = 0;
    for c in chars(s) {
        if c == 'o' || c == 'a' {
            vowels = vowels + 1;
        }
    }
    print(vowels);
    Ok(())
}
```

- **Expected output:**

```text
2
```

- **Spec:** [`spec/text.md`](../spec/text.md) TX-CHAR (`char` scalars and literals); [`spec/text.md`](../spec/text.md) TX-LEN (scalar count via `chars(s)` iteration).
- **Status: runnable.** Rust parser: pass. Oracle: pass, stdout matches.

### Exercise 8 — `len` before and after concatenation

Builds on [`04-text-len-chars.nova`](../examples/first10/04-text-len-chars.nova) ([`.out`](../examples/first10/04-text-len-chars.out)).

- **Goal:** See that `len` counts UTF-8 bytes (the `è` is one scalar
  but two bytes) and that `+` on text produces a new value whose
  byte length grows accordingly.
- **Starter hint:** Predict the byte count by hand first: `c`, `r`,
  `è` (2 bytes), `m`, `e` = 6 bytes, 5 scalars. Appending `"!"`
  adds exactly one byte.

```nova
fn main() -> Result<Unit, str> !{IoWrite} {
    let s = "crème";
    let joined = s + "!";
    print(len(s));
    print(len(joined));
    print(joined);
    Ok(())
}
```

- **Expected output:**

```text
6
7
crème!
```

- **Spec:** [`spec/text.md`](../spec/text.md) TX-LEN (`len` counts bytes, `len("héllo") = 6`); [`spec/text.md`](../spec/text.md) TX-OWN (owned vs borrowed text).
- **Status: runnable.** Rust parser: pass. Oracle: pass, stdout matches.

### Exercise 9 — Interpolation with an arithmetic hole

Builds on [`05-string-interpolation.nova`](../examples/first10/05-string-interpolation.nova) ([`.out`](../examples/first10/05-string-interpolation.out)).

- **Goal:** Interpolate a full expression (`n * n`), not just a
  variable, and print the resulting owned `String`.
- **Starter hint:** A hole is `{expr}`: any expression is evaluated
  left-to-right and formatted with `Display` (no quotes added).
  Try `{n + 1}` next and predict the new output.

```nova
fn main() -> Result<Unit, str> !{alloc, IoWrite} {
    let n: i64 = 6;
    let msg = "n squared is {n * n}";
    print(msg);
    Ok(())
}
```

- **Expected output:**

```text
n squared is 36
```

- **Spec:** [`spec/text.md`](../spec/text.md) TX-INTERP (interpolation holes are arbitrary expressions); [`spec/text.md`](../spec/text.md) TX-DISP (`Display` formatting, never adds quotes).
- **Status: runnable.** Rust parser: pass. Oracle: pass, stdout matches.

### Exercise 10 — Interpolation, then `push_str`

Builds on [`05-string-interpolation.nova`](../examples/first10/05-string-interpolation.nova) ([`.out`](../examples/first10/05-string-interpolation.out)).

- **Goal:** Build an owned `String` by interpolation, then mutate it
  in place with `push_str` through a `let mut` binding.
- **Starter hint:** Interpolation results are owned `String` values,
  so they can be bound with `let mut` and mutated. The signature
  in [`stdlib/text.md`](../stdlib/text.md) declares `push_str` on
  `String`; first10/05 uses the same statement form.

```nova
fn main() -> Result<Unit, str> !{alloc, IoWrite} {
    let who = "Ada";
    let mut note: String = "{who} scored";
    note.push_str(" 9");
    print(note);
    Ok(())
}
```

- **Expected output:**

```text
Ada scored 9
```

- **Spec:** [`spec/text.md`](../spec/text.md) TX-INTERP (result type is owned `String`, effect `alloc`); [`spec/text.md`](../spec/text.md) TX-OWN (`String` mutators `push`/`push_str`); [`stdlib/text.md`](../stdlib/text.md) (`String::push_str` signature).
- **Status: runnable.** Rust parser: pass. Oracle: pass, stdout matches.

### Exercise 11 — Sum a fixed array by index

Builds on [`06-array-fixed.nova`](../examples/first10/06-array-fixed.nova) ([`.out`](../examples/first10/06-array-fixed.out)).

- **Goal:** Walk a fixed-size array with an index counter and
  accumulate its elements; confirm its length is the fixed size.
- **Starter hint:** The literal `[4, 7, 9, 2]` is the fixed array;
  loop while `i < len(a)`. Experiment: add the normative
  ascription `let a: Array[i64, 4] = [4, 7, 9, 2];` (see
  IX-TYPE) and observe that the current Rust parser rejects the
  square-bracket type with `SV205` — that is why the starter omits
  the ascription.

```nova
fn main() -> Result<Unit, str> !{IoWrite} {
    let a = [4, 7, 9, 2];
    let mut total: i64 = 0;
    let mut i: i64 = 0;
    while i < len(a) {
        total = total + a[i];
        i = i + 1;
    }
    print(total);
    print(len(a));
    Ok(())
}
```

- **Expected output:**

```text
22
4
```

- **Spec:** [`spec/indexed.md`](../spec/indexed.md) IX-TYPE (`Array[T, N]`: exactly `N` elements); [`spec/indexed.md`](../spec/indexed.md) IX-OPS (construction, indexing, `len`).
- **Status: runnable.** Rust parser: pass. Oracle: pass, stdout matches.

### Exercise 12 — Swap two array elements

Builds on [`06-array-fixed.nova`](../examples/first10/06-array-fixed.nova) ([`.out`](../examples/first10/06-array-fixed.out)).

- **Goal:** Mutate indexed places of a `let mut` array: save one
  element in a temporary, then write both places.
- **Starter hint:** Save `a[0]` *before* overwriting it — after
  `a[0] = a[2];` the original value is gone. Predict both printed
  values before running.

```nova
fn main() -> Result<Unit, str> !{IoWrite} {
    let mut a = [5, 9, 1];
    let tmp = a[0];
    a[0] = a[2];
    a[2] = tmp;
    print(a[0]);
    print(a[2]);
    Ok(())
}
```

- **Expected output:**

```text
1
5
```

- **Spec:** [`spec/indexed.md`](../spec/indexed.md) IX-OPS (indexing and mutation of indexed places); [`spec/indexed.md`](../spec/indexed.md) IX-TYPE (fixed length `N`).
- **Status: runnable.** Rust parser: pass. Oracle: pass, stdout matches.

### Exercise 13 — Flat row-major tensor indexing

Builds on [`07-tensor-index.nova`](../examples/first10/07-tensor-index.nova) ([`.out`](../examples/first10/07-tensor-index.out)).

- **Goal:** Read tensor elements by their flat row-major index and
  confirm `len` is the total element count (`numel`).
- **Starter hint:** A `2 × 2` tensor stores four elements in
  row-major order, so flat index 0 is the top-left corner and 3 is
  the bottom-right. As in Exercise 11, the normative
  `Tensor[i64, (2, 2)]` ascription is omitted because the current
  Rust parser rejects it (`SV205`, as in first10/07).

```nova
fn main() -> Result<Unit, str> !{IoWrite} {
    let t = [[3, 4], [5, 6]];
    print(t[0] + t[3]);
    print(len(t));
    Ok(())
}
```

- **Expected output:**

```text
9
4
```

- **Spec:** [`spec/indexed.md`](../spec/indexed.md) IX-TYPE (`Tensor[T, S]`: row-major, `len` = `numel`); [`spec/indexed.md`](../spec/indexed.md) IX-OPS (construction and indexing).
- **Status: runnable.** Rust parser: pass. Oracle: pass, stdout matches.

### Exercise 14 — Map flat indices to rows

Builds on [`07-tensor-index.nova`](../examples/first10/07-tensor-index.nova) ([`.out`](../examples/first10/07-tensor-index.out)).

- **Goal:** Reason about the row-major layout: flat index 2 of a
  `2 × 2` tensor is the first element of the second row.
- **Starter hint:** Draw the four slots in order and label each
  with its `(row, column)`. Experiment: the per-dimension spelling
  `t[1, 0]` is the normative form (IX-OPS) and the oracle accepts
  it, but the current Rust parser rejects the comma index with
  `SV205` (the same failure as first10/07's indexing line) — the
  starter uses the flat form both engines accept.

```nova
fn main() -> Result<Unit, str> !{IoWrite} {
    let t = [[3, 4], [5, 6]];
    print(t[2]);
    print(t[3] - t[0]);
    Ok(())
}
```

- **Expected output:**

```text
5
3
```

- **Spec:** [`spec/indexed.md`](../spec/indexed.md) IX-IDX (index kinds, flat versus per-dimension indices); [`spec/indexed.md`](../spec/indexed.md) IX-OPS (row-major indexing).
- **Status: runnable.** Rust parser: pass. Oracle: pass, stdout matches.

### Exercise 15 — `reshape_checked` rejects a wrong size

Builds on [`08-reshape-checked.nova`](../examples/first10/08-reshape-checked.nova) ([`.out`](../examples/first10/08-reshape-checked.out)).

- **Goal:** Push four elements into a `Vec`, then ask for a checked
  reshape to a 2-element array: the sizes disagree, so the `Err`
  arm runs.
- **Starter hint:** A checked reshape only succeeds when the source
  length equals the target `numel`. Change the target to
  `Array[i64, 4]` and predict that the `Ok` arm prints `a[1] = 20`.

```nova
fn main() -> Result<Unit, str> !{alloc, IoWrite} {
    let mut v: Vec<i64> = Vec<i64>(capacity: 4);
    v.push(10);
    v.push(20);
    v.push(30);
    v.push(40);
    match reshape_checked[Array[i64, 2]](v) {
        .Ok(a) => print(a[1]),
        .Err(_) => print(-1),
    }
    Ok(())
}
```

- **Expected output:**

```text
-1
```

- **Spec:** [`spec/indexed.md`](../spec/indexed.md) IX-CONV (runtime-checked reshape: applying `reshape_checked[Target]` to a value returns `Result<Target, ReshapeError>`).
- **Status: runnable in the oracle; schematic for the Rust parser today.** Oracle: pass, stdout matches. Rust parser: fail, `SV205` at the `reshape_checked[Target]` call — the same failure as first10/08; keep the normative square-bracket spelling (GRAMMAR §3.3 indexed exception).

### Exercise 16 — `reshape_checked` to `Tensor`

Builds on [`08-reshape-checked.nova`](../examples/first10/08-reshape-checked.nova) ([`.out`](../examples/first10/08-reshape-checked.out)).

- **Goal:** Reshape the same 4-element `Vec` to a `Tensor[i64, (2, 2)]`:
  `numel` matches (2 × 2 = 4), so the `Ok` arm reads element
  `(1, 1)` in row-major order.
- **Starter hint:** Count the target first: a `(2, 2)` shape has
  `numel` 4, exactly the pushed length. Flat position of `(1, 1)`
  is the last element pushed, 40.

```nova
fn main() -> Result<Unit, str> !{alloc, IoWrite} {
    let mut v: Vec<i64> = Vec<i64>(capacity: 4);
    v.push(10);
    v.push(20);
    v.push(30);
    v.push(40);
    match reshape_checked[Tensor[i64, (2, 2)]](v) {
        .Ok(t) => print(t[1, 1]),
        .Err(_) => print(-1),
    }
    Ok(())
}
```

- **Expected output:**

```text
40
```

- **Spec:** [`spec/indexed.md`](../spec/indexed.md) IX-CONV (checked reshape to a closed `Tensor` target; shape equality is structural, IX-IDX).
- **Status: runnable in the oracle; schematic for the Rust parser today.** Oracle: pass, stdout matches. Rust parser: fail, `SV205` at the `reshape_checked[Target]` call — same known gap as Exercise 15 and first10/08.

### Exercise 17 — Chain an `Option` transform twice

Builds on [`09-option-match.nova`](../examples/first10/09-option-match.nova) ([`.out`](../examples/first10/09-option-match.out)).

- **Goal:** Apply an `Option`-to-`Option` function twice: each call
  adds 2 inside `Some`, and `None` would propagate unchanged.
- **Starter hint:** Nest the calls — `bumped(bumped(Some(7)))` —
  and match once at the end. Then predict the `None` case:
  `bumped(None)` stays `None`, so the print is `-1`.

```nova
fn bumped(x: Option<i64>) -> Option<i64> !{} {
    match x {
        .Some(v) => Some(v + 2),
        .None => None,
    }
}

fn main() -> Result<Unit, str> !{IoWrite} {
    match bumped(bumped(Some(7))) {
        .Some(n) => print(n),
        .None => print(-1),
    }
    Ok(())
}
```

- **Expected output:**

```text
11
```

- **Spec:** [`spec/flow.md`](../spec/flow.md) FL-OPT (`Option<T>`: some/none is the only absence).
- **Status: runnable.** Rust parser: pass. Oracle: pass, stdout matches.

### Exercise 18 — Guarded `Option` match (three outcomes)

Builds on [`09-option-match.nova`](../examples/first10/09-option-match.nova) ([`.out`](../examples/first10/09-option-match.out)).

- **Goal:** Distinguish “high `Some`” from “low `Some`” from
  `None` with a guarded `.Some` arm, a plain `.Some(_)` arm, and
  `.None`.
- **Starter hint:** Arms are tried top to bottom: the guard
  `n >= 90` only fires for high values, otherwise control falls
  through to `.Some(_)`. The payload binding `n` exists only in
  the first arm (see FL-REF).

```nova
fn grade(x: Option<i64>) -> i64 !{} {
    match x {
        .Some(n) when n >= 90 => 1,
        .Some(_) => 0,
        .None => -1,
    }
}

fn main() -> Result<Unit, str> !{IoWrite} {
    print(grade(Some(95)));
    print(grade(Some(10)));
    print(grade(None));
    Ok(())
}
```

- **Expected output:**

```text
1
0
-1
```

- **Spec:** [`spec/flow.md`](../spec/flow.md) FL-REF (`match` refinement: arm-local payload binding; guards add facts only within their arm); [`spec/flow.md`](../spec/flow.md) FL-OPT.
- **Status: runnable.** Rust parser: pass. Oracle: pass, stdout matches.

### Exercise 19 — Join spawned handles in reverse order

Builds on [`10-scope-spawn-join.nova`](../examples/first10/10-scope-spawn-join.nova) ([`.out`](../examples/first10/10-scope-spawn-join.out)).

- **Goal:** Spawn two tasks in a `scope`, then `join` them in the
  opposite order to spawning and print each result as it arrives.
- **Starter hint:** The second handle `b` is joined first, so its
  value (23) prints before `a`'s (13), regardless of spawn order.
  The signature declares `ThreadSpawn` for `spawn` and `Suspend` /
  `sync` for the join checkpoints (GRAMMAR §6).

```nova
fn plus_three(x: i64) -> i64 !{} {
    x + 3
}

fn main() -> Result<Unit, str> !{ThreadSpawn, Suspend, sync, IoWrite} {
    scope {
        let a: Handle<i64> = spawn { plus_three(10) };
        let b: Handle<i64> = spawn { plus_three(20) };
        print(b.join());
        print(a.join());
        Ok(())
    }
}
```

- **Expected output:**

```text
23
13
```

- **Spec:** [`spec/GRAMMAR.md`](../spec/GRAMMAR.md) §6 (Model B concurrency: `scope`, `spawn`, `Handle<T>.join()`); [`spec/scope-cleanup.md`](../spec/scope-cleanup.md) SC-J (`scope{}` join).
- **Status: runnable.** Rust parser: pass. Oracle: pass, stdout matches.

### Exercise 20 — Bounded chan + `shield` send + `recv`

Builds on [`10-scope-spawn-join.nova`](../examples/first10/10-scope-spawn-join.nova) ([`.out`](../examples/first10/10-scope-spawn-join.out)).

- **Goal:** Send one value over a bounded channel from a spawned,
  shielded task, receive it in the parent, and join the sender.
- **Starter hint:** `chan<i64>(capacity: 1)` is bounded with
  capacity > 0, so the single send cannot block. Inside `shield`,
  cancellation delivery is suspended until the next checkpoint
  (SC-X3); removing `shield` changes behaviour only under
  cancellation, not in this run — predict both cases.

```nova
fn main() -> Result<Unit, str> !{ThreadSpawn, Suspend, sync, IoWrite} {
    scope {
        let ch: Chan<i64> = chan<i64>(capacity: 1);
        let t = spawn {
            shield {
                send(ch, 17);
            }
            0
        };
        print(recv(ch) + 13);
        print(t.join());
        Ok(())
    }
}
```

- **Expected output:**

```text
30
0
```

- **Spec:** [`spec/GRAMMAR.md`](../spec/GRAMMAR.md) §6 (construction: `scope`/`spawn`/`shield`, bounded `chan`, `send`/`recv`, `join`); [`spec/scope-cleanup.md`](../spec/scope-cleanup.md) SC-J (scope join) and SC-X (cancellation checkpoints; SC-X3 `shield{}` interaction).
- **Status: runnable.** Rust parser: pass. Oracle: pass, stdout matches.

# nova-lexer

Lossless Rust lexer for Nova, implementing `spec/GRAMMAR.md` §2 and the
lexical rows of `spec/SPEC-0001.md` (Unicode pin 17.0.0, UTF-8 + BOM strip,
XID/NFC identifiers ≤ 255 bytes, no literal suffixes) plus `spec/text.md`
TX-CHAR/TX-OWN/TX-INTERP. Zero dependencies; `cargo test` works offline.

```sh
cargo test --manifest-path src/lexer/Cargo.toml
```

## API

| Entry point | Returns |
|---|---|
| `lex_str(src)`, `lex(src)`, `tokenize(src)` | `Result<LexedFile, LexError>` |
| `lex_bytes(&[u8])` | same; invalid UTF-8 is LEX001 |
| `lex_with_config(src, LexerConfig)` | same, with options (e.g. `>>` mode) |
| `Lexer::new(src)` + `next_token()` / `Iterator` | streaming, fail-fast |
| `lex_fragment(source, hole_span)` | re-lexes one `{expr}` hole body |

`LexedFile { source, tokens }` — tokens include a final `Eof` token.
`significant()` drops only that Eof token. `reconstruct()` / `verify_lossless()`
rebuild the input from trivia + token spans (always equal to `source`).

## Lossless trivia

Whitespace (` space \t \r \n` runs) and comments (`//…` to LF, and
non-nested `/*…*/` where the first `*/` closes) are attached as
`Token::leading_trivia`; trailing trivia at EOF rides on the Eof token.
A leading BOM is stripped semantically — it is `TriviaKind::Bom` on the
first token, never a token — so reconstruction is still byte-exact.
A BOM elsewhere is LEX002. Newlines are insignificant (no ASI here;
statement termination is the parser's SV201–203 business).

## Keywords

Hard reserved words are exactly GRAMMAR.md §2.2's list (31):
`pub use fn let mut const struct enum trait impl type if else while for in
match when return fail break continue defer where as scope spawn select
shield true false` — lexed as `TokenKind::Keyword`.

Contextual words (`comptime move inout self Self async await effects`)
lex as ordinary `Ident`s; use `contextual_of(text)` / `TokenKind::as_contextual`.
`async`/`await`/`effects` are **not** lexer errors (migration diagnostics
E2001–E2003 belong to later stages). `mod` (used as a terminal in
`module-decl` but absent from the reserved list) is treated the same way.
Banned-construct spellings (`try catch throw class new`) are plain
identifiers. Primitive type names (`i64`, `u8`, `str`, …) are identifiers.

## Numbers

Decimal integers, lowercase-only `0x`/`0o`/`0b` based integers, and floats
*requiring* a fraction (`1.5`, `1.5e-3`; so `1..3` is range, `1.foo` is
field access, and `1e5`'s `e5` is an adjacent identifier). `_` only
between digits. **No suffixes**: `255u8`, `1.0f32`, `123abc` are LEX011.
Integer payload is the `u128` magnitude (`IntLit { base, value }`); above
`u128::MAX` is LEX012. Float payload is `f64`; overflow to infinity is
LEX012. Type-range checking (`let x: u8 = 255`) is semantic, not lexical.

## Strings, chars, bytes, interpolation

- Escapes are exactly GRAMMAR.md §2.3: `\" \\ \n \r \t \0 \xHH \u{…}`
  (`\xHH` is U+00HH in text, the byte value in bytes). There is **no**
  `\'` escape — write `'\u{27}'`. `\u{…}` takes 1–6 hex digits and must be
  a Unicode scalar (surrogate / > U+10FFFF is LEX007).
- `char` literal: exactly one scalar; `''` and `'ab'` are LEX008.
- Byte string `b"…"` : raw chars must be ASCII (`\xNN` for the rest),
  never interpolates. Non-ASCII raw char is LEX009.
- String literal: raw newlines allowed (GRAMMAR §2.3 "any char except
  `\"`, `\`, interpolation-open"); EOF before the closing quote is LEX005.
  Decoded text and holes come back as `StrLit { parts }` with
  `StrPart::Text(String)` / `StrPart::Hole { span, text }`. `{{`/`}}` fold
  to literal braces (in the decoded text only — source spans stay raw).
  Lone `}`, empty/blank `{}`, and EOF inside a hole are LEX005. Hole bodies
  are brace-matched honouring nested string/char/byte literals; re-lex a
  hole with `lex_fragment` to get its expression tokens with spans offset
  into the original file. `{expr:spec}` format specifiers are *not*
  diagnosed here (TX-INTERP reserves them for the parser).
- `'` never starts a lifetime (Nova has none): `&'a` lexes as `&` plus a
  char-literal attempt and fails as LEX008, which is the desired outcome.

## Operators and the `>>` rule

Exactly GRAMMAR.md §2.4: `-> => :: .. ..= == != <= >= && || << >> += -=
*= /= %=` and single-char `| & ^ < > = + - * / % ! ? . , ; : @ ( ) [ ] { }`.
(`~`, `$`, `#`, backtick, `\` outside literals are LEX002.)

`>>` needs a decision because the lexer is context-free and GRAMMAR.md §1
forbids tokenising `>>` as one operator inside type-argument lists.
Default (`LexerConfig { split_gt_gt: true }`): every `>>` is two `>`
tokens; an expression parser merges trivia-free adjacent `>` `>` into
shift. With `split_gt_gt: false` you get one `Shr` token and the type
parser splits it. Either way the token stream is lossless.

## Unicode 17: XID + NFC placeholders (documented deviation)

Std has no XID tables and no NFC, and this crate is dependency-free, so:

- `is_xid_start(c)` = `c == '_' || c.is_alphabetic()`
- `is_xid_continue(c)` = `c == '_' || c.is_alphanumeric() || <combining-mark ranges>`
- `nfc_placeholder(s)` folds a handwritten table of Latin
  base+mark canonical compositions (`compose_pair`); identifiers whose
  placeholder-NFC ≠ source are rejected (LEX004); `nfc_identity` is the
  comparison form parsers should use for symbol identity.

Known gaps vs Unicode 17.0.0: XID over-accepts some Other_Alphabetic at
start and under-accepts most Mn/Mc/Pc continue codepoints outside the
listed ranges; NFC misses Hangul jamo composition, non-Latin scripts,
canonical reordering, and compositions of precomposed bases. Acceptances
the placeholder *does* make are real compositions, so there are no false
LEX004 rejections from the table. Swapping in generated tables later only
touches `is_xid_start`, `is_xid_continue`, `is_combining_mark_placeholder`,
and `nfc_placeholder`/`compose_pair`.

Identifiers are limited to **255 UTF-8 bytes** (LEX003). `_` alone is an
ordinary identifier token (the pattern wildcard is a parser reading).

## Diagnostic codes

Fail-fast: `lex_*` returns the first error. `LexError` carries the code,
byte span, 1-based line, and scalar column.

| Code | Meaning | Trigger examples |
|---|---|---|
| LEX001 | Invalid UTF-8 | `lex_bytes(&[0xFF])` |
| LEX002 | Illegal character | `#`, `$`, `~`, stray `\`, mid-file BOM, control chars, non-Nova whitespace |
| LEX003 | Identifier > 255 bytes | 256 × `a`; 128 × `é` |
| LEX004 | Identifier not NFC | `e` + U+0301 (placeholder-known) |
| LEX005 | Unterminated string / bad hole | `"abc`, `b"ab␊`, `"a}b"`, `"{}"`, `"{x` |
| LEX006 | Invalid escape | `"\q"`, `"\x1"`, `"\u12"`, `"\'"` |
| LEX007 | Bad `\u{…}` scalar | `"\u{D800}"`, `"\u{110000}"`, `"\u{}"`, 7+ digits |
| LEX008 | Invalid char literal | `''`, `'ab'`, `'a` |
| LEX009 | Invalid byte-string content | `b"é"`, `b"\u{1F600}"` |
| LEX010 | Invalid numeric literal | `0x`, `0XFF`, `0b102`, `1__000`, `1_`, `1.5e` |
| LEX011 | Suffix literal forbidden | `255u8`, `1.0f32`, `0xFFi64` |
| LEX012 | Numeric overflow | integer > `u128::MAX`, `1.0e400` |
| LEX013 | Unterminated block comment | `/* abc` |

Precedence notes: escape errors (LEX006/LEX007) inside a char literal win
over char-shape errors (LEX008); a bad digit for a base (LEX010) is
distinguished from a letter suffix (LEX011) by whether the offending
character is a decimal digit; underscore-rule violations are LEX010 even
when a suffix follows.

## Verification

`cargo test` runs unit tests (one per LEX code, keyword/contextual sets,
punctuator inventory, interpolation holes + fragment re-lexing, `>>`
modes, BOM/trivia losslessness) and an integration corpus sweep that
lexes every file in `examples/` and `conformance/legal/` and asserts
byte-exact reconstruction for each.

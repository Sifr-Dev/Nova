//! Nova lexer — lossless, trivia-preserving, fail-fast.
//!
//! Normative source: `spec/GRAMMAR.md` §2 (lexical structure) and
//! `spec/SPEC-0001.md` (Unicode pin 17.0.0, UTF-8 source with BOM strip,
//! identifiers XID + NFC identity at most 255 bytes, no literal suffixes,
//! bases `0x`/`0o`/`0b` lowercase, `_` between digits only) plus
//! `spec/text.md` TX-CHAR / TX-OWN / TX-INTERP for `char`, byte-string and
//! interpolation details. Where GRAMMAR.md and older slice specs disagree,
//! GRAMMAR.md wins (its own preamble says so).
//!
//! # Unicode 17.0.0 tables (generated -- no longer placeholders)
//!
//! Rust's standard library exposes no XID tables and no NFC normalization,
//! and this crate deliberately has **zero dependencies** (buildable offline
//! with `cargo test`), so the tables are checked in as generated data:
//! [`unicode17_tables`] (see that module's header for provenance).
//!
//! **Exact source vs required version.** SPEC-0001 pins Unicode **17.0.0**.
//! The tables were generated offline by `gen_unicode17_tables.pl` from
//! Perl's `Unicode::UCD` database on this machine, which reports
//! `UnicodeVersion() = 17.0.0` -- an exact match, so the version delta
//! against the pin is **empty**. The other local candidate was rejected as
//! a source: `python3` here is 16.0.0 (`unicodedata.unidata_version`), so
//! Python-derived tables would silently miss every Unicode 17 addition
//! (e.g. U+1E6C0 is unassigned/Cn under Python 16, Tai Yo under 17).
//! Node 26 / ICU 78.3 on this machine also reports Unicode 17.0, but Perl
//! was used because its UCD exposes the DerivedCoreProperties XID sets,
//! canonical combining classes and decomposition mappings directly.
//!
//! **What's in the tables.** XID_Start / XID_Continue ranges, nonzero
//! canonical-combining-class ranges, one-step canonical decompositions
//! (compatibility mappings excluded; Hangul syllables algorithmic), and
//! the primary composition pair table. [`nfc`] implements the full
//! Unicode NFC algorithm (recursive canonical decomposition, canonical
//! ordering by combining class, then composition including algorithmic
//! Hangul L+V / LV+T). An identifier whose NFC differs from its source
//! text is rejected with LEX004.
//!
//! **Unicode 17 additions now covered** (Present_In = 17.0 in the source
//! database; 4,647 new XID_Start and 52 new XID_Continue-only codepoints,
//! dominated by CJK Extension J): the four new scripts Beria Erfe
//! (U+16EA0...), Sidetic (U+10940...), Tai Yo (U+1E6C0...) and Tolong Siki
//! (U+11DB0...), plus additions in Arabic Extended-B/C, Latin Extended-D
//! (U+A7CE...), Sharada Supplement, Tangut (incl. Tangut Components
//! Supplement), Combining Diacritical Marks Extended, and archaic
//! Kannada/Telugu U+0CDC/U+0C5C, among others. Tests pin representatives
//! of each of these; see the `unicode17_*` tests.
//!
//! **One deliberate Nova extension.** Strict Unicode XID_Start does not
//! contain `_` (U+005F), but Nova identifiers have always admitted a
//! leading underscore (`_x1`, the `_` wildcard arm in GRAMMAR's worked
//! example), so [`is_xid_start`] is strict XID_Start plus `_`.
//! [`is_xid_start_strict`] exposes the unextended Unicode property.
//! The legacy names [`nfc_placeholder`] / [`is_nfc_placeholder`] are kept
//! as aliases of the real NFC functions for compatibility; they are no
//! longer placeholders.
//!
//! # Lossless trivia
//!
//! Whitespace and comments are never dropped. Each [`Token`] carries the
//! [`Trivia`] that preceded it (`leading_trivia`); trailing trivia at EOF
//! is attached to the synthetic [`TokenKind::Eof`] token. Concatenating
//! every token's leading trivia and text reproduces the input exactly
//! ([`LexedFile::reconstruct`]). A leading UTF-8 BOM is *stripped*
//! semantically — it becomes [`TriviaKind::Bom`] trivia on the first
//! token, never a token — so losslessness above still holds byte-for-byte.
//! A BOM anywhere else is LEX002.
//!
//! # `>>` and generics
//!
//! GRAMMAR.md §1 requires that `>>` not be tokenised as one operator inside
//! type-argument lists. A context-free lexer cannot know which lists are
//! type lists, so by default ([`LexerConfig::split_gt_gt`] = `true`) this
//! lexer *always* emits two `>` tokens for `>>`; an expression parser that
//! wants right-shift merges two adjacent `>` tokens (adjacent = no trivia
//! between them). Set `split_gt_gt: false` for a single
//! [`TokenKind::Shr`] token and let the type parser split it instead. Both
//! modes are lossless.
//!
//! # Diagnostics
//!
//! Fail-fast: the first error is returned as a [`LexError`] carrying one of
//! LEX001–LEX013 (see [`LexCode`]). Spans are byte offsets into the source;
//! [`LexError::line`] / [`LexError::column`] are 1-based and the column
//! counts Unicode scalars.

use std::fmt;

pub mod unicode17_tables;

// ---------------------------------------------------------------------------
// Constants
// ---------------------------------------------------------------------------

/// Unicode version pinned by SPEC-0001; the generated tables in
/// [`unicode17_tables`] are exactly this version (see module docs).
pub const UNICODE_VERSION: &str = "17.0.0";

/// Version of the generated tables in [`unicode17_tables`].
/// Must always equal [`UNICODE_VERSION`]; a test asserts this.
pub const UNICODE_TABLE_VERSION: &str = "17.0.0";

/// Maximum identifier length in UTF-8 bytes (SPEC-0001 Unicode row).
pub const MAX_IDENT_BYTES: usize = 255;

/// Maximum nesting depth of string interpolations inside interpolations.
pub const MAX_INTERP_DEPTH: usize = 128;

// ---------------------------------------------------------------------------
// Spans
// ---------------------------------------------------------------------------

/// Byte-offset span `[start, end)` into the source text.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub struct Span {
    pub start: usize,
    pub end: usize,
}

impl Span {
    pub const fn new(start: usize, end: usize) -> Self {
        Span { start, end }
    }
    pub fn len(&self) -> usize {
        self.end - self.start
    }
    pub fn is_empty(&self) -> bool {
        self.start == self.end
    }
    /// Slice `source` at this span. Panics if the span is not valid for
    /// `source` (spans produced by this crate always are).
    pub fn text<'a>(&self, source: &'a str) -> &'a str {
        &source[self.start..self.end]
    }
}

/// 1-based (line, column) of byte offset `pos` in `source`.
/// Column counts Unicode scalars since the last `\n`.
pub fn line_col(source: &str, pos: usize) -> (usize, usize) {
    let mut line = 1usize;
    let mut col = 1usize;
    for ch in source[..pos.min(source.len())].chars() {
        if ch == '\n' {
            line += 1;
            col = 1;
        } else {
            col += 1;
        }
    }
    (line, col)
}

// ---------------------------------------------------------------------------
// Diagnostic codes LEX001–LEX013
// ---------------------------------------------------------------------------

/// Lexical diagnostic codes. Each code is produced by exactly the scanner
/// path named in its description; see README.md for the full table.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum LexCode {
    /// Source bytes are not valid UTF-8.
    InvalidUtf8,
    /// Character has no token in Nova (stray BOM, control character,
    /// `$`, `#`, backtick, `~`, stray backslash, non-Nova whitespace, …).
    IllegalCharacter,
    /// Identifier longer than 255 bytes.
    IdentifierTooLong,
    /// Identifier not in NFC (Unicode 17.0.0 NFC; see [`nfc`]).
    IdentifierNotNfc,
    /// String / byte-string literal unterminated (EOF or raw newline in a
    /// byte string), or malformed interpolation (`{}`, lone `}`, EOF in hole).
    UnterminatedString,
    /// Malformed escape sequence (`\q`, `\'`, `\x` with ≠2 hex digits,
    /// `\u` without `{…}`, backslash at EOF, …).
    InvalidEscape,
    /// `\u{…}` escape with empty / >6 hex digits, a surrogate value, or a
    /// value above U+10FFFF.
    InvalidUnicodeEscape,
    /// Char literal empty, multi-scalar, or unterminated.
    InvalidCharLiteral,
    /// Byte-string literal contains a raw non-ASCII character, or a
    /// `\u{…}` escape above U+00FF.
    InvalidByteLiteral,
    /// Malformed number: missing digits after `0x`/`0o`/`0b`,
    /// wrong-case base prefix (`0X`), digit invalid for the base,
    /// `_` not between digits, missing exponent digits.
    InvalidNumericLiteral,
    /// Literal suffix — an identifier glued directly to a numeric literal
    /// (`255u8`, `1.0f32`, `0xFFi64`). Nova has no suffix literals.
    SuffixLiteral,
    /// Integer literal above `u128::MAX`, or float literal overflowing f64.
    NumericOverflow,
    /// Block comment not closed by `*/` before EOF.
    UnterminatedBlockComment,
}

impl LexCode {
    pub fn as_str(&self) -> &'static str {
        match self {
            LexCode::InvalidUtf8 => "LEX001",
            LexCode::IllegalCharacter => "LEX002",
            LexCode::IdentifierTooLong => "LEX003",
            LexCode::IdentifierNotNfc => "LEX004",
            LexCode::UnterminatedString => "LEX005",
            LexCode::InvalidEscape => "LEX006",
            LexCode::InvalidUnicodeEscape => "LEX007",
            LexCode::InvalidCharLiteral => "LEX008",
            LexCode::InvalidByteLiteral => "LEX009",
            LexCode::InvalidNumericLiteral => "LEX010",
            LexCode::SuffixLiteral => "LEX011",
            LexCode::NumericOverflow => "LEX012",
            LexCode::UnterminatedBlockComment => "LEX013",
        }
    }
    pub fn description(&self) -> &'static str {
        match self {
            LexCode::InvalidUtf8 => "invalid UTF-8 in source",
            LexCode::IllegalCharacter => "illegal character",
            LexCode::IdentifierTooLong => "identifier exceeds 255 bytes",
            LexCode::IdentifierNotNfc => "identifier is not in NFC",
            LexCode::UnterminatedString => "unterminated string literal",
            LexCode::InvalidEscape => "invalid escape sequence",
            LexCode::InvalidUnicodeEscape => "invalid \\u{...} scalar value",
            LexCode::InvalidCharLiteral => "invalid char literal",
            LexCode::InvalidByteLiteral => "invalid byte-string literal",
            LexCode::InvalidNumericLiteral => "invalid numeric literal",
            LexCode::SuffixLiteral => "literal suffixes are forbidden",
            LexCode::NumericOverflow => "numeric literal overflow",
            LexCode::UnterminatedBlockComment => "unterminated block comment",
        }
    }
    pub fn all() -> [LexCode; 13] {
        [
            LexCode::InvalidUtf8,
            LexCode::IllegalCharacter,
            LexCode::IdentifierTooLong,
            LexCode::IdentifierNotNfc,
            LexCode::UnterminatedString,
            LexCode::InvalidEscape,
            LexCode::InvalidUnicodeEscape,
            LexCode::InvalidCharLiteral,
            LexCode::InvalidByteLiteral,
            LexCode::InvalidNumericLiteral,
            LexCode::SuffixLiteral,
            LexCode::NumericOverflow,
            LexCode::UnterminatedBlockComment,
        ]
    }
}

/// A single lexical error.
#[derive(Debug, Clone, PartialEq)]
pub struct LexError {
    pub code: LexCode,
    pub span: Span,
    /// 1-based line of `span.start`.
    pub line: usize,
    /// 1-based scalar column of `span.start`.
    pub column: usize,
    pub message: String,
}

impl LexError {
    pub fn code_str(&self) -> &'static str {
        self.code.as_str()
    }
}

impl fmt::Display for LexError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(
            f,
            "{}: {} at {}:{} (bytes {}..{})",
            self.code.as_str(),
            self.message,
            self.line,
            self.column,
            self.span.start,
            self.span.end
        )
    }
}
impl std::error::Error for LexError {}

// ---------------------------------------------------------------------------
// Keywords (GRAMMAR.md §2.2 — exactly the reserved list) and contextual words
// ---------------------------------------------------------------------------

/// Hard reserved keywords: exactly the 31 words of GRAMMAR.md §2.2.
/// (`mod` appears as a terminal in the `module-decl` production but is
/// absent from the reserved list; it is therefore lexed as an ordinary
/// identifier and recognised contextually by the parser — see
/// [`contextual_of`].)
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum Keyword {
    Pub,
    Use,
    Fn,
    Let,
    Mut,
    Const,
    Struct,
    Enum,
    Trait,
    Impl,
    Type,
    If,
    Else,
    While,
    For,
    In,
    Match,
    When,
    Return,
    Fail,
    Break,
    Continue,
    Defer,
    Where,
    As,
    Scope,
    Spawn,
    Select,
    Shield,
    True,
    False,
}

impl Keyword {
    pub fn as_str(&self) -> &'static str {
        match self {
            Keyword::Pub => "pub",
            Keyword::Use => "use",
            Keyword::Fn => "fn",
            Keyword::Let => "let",
            Keyword::Mut => "mut",
            Keyword::Const => "const",
            Keyword::Struct => "struct",
            Keyword::Enum => "enum",
            Keyword::Trait => "trait",
            Keyword::Impl => "impl",
            Keyword::Type => "type",
            Keyword::If => "if",
            Keyword::Else => "else",
            Keyword::While => "while",
            Keyword::For => "for",
            Keyword::In => "in",
            Keyword::Match => "match",
            Keyword::When => "when",
            Keyword::Return => "return",
            Keyword::Fail => "fail",
            Keyword::Break => "break",
            Keyword::Continue => "continue",
            Keyword::Defer => "defer",
            Keyword::Where => "where",
            Keyword::As => "as",
            Keyword::Scope => "scope",
            Keyword::Spawn => "spawn",
            Keyword::Select => "select",
            Keyword::Shield => "shield",
            Keyword::True => "true",
            Keyword::False => "false",
        }
    }
    /// All 31 hard keywords, in GRAMMAR.md order.
    pub fn all() -> [Keyword; 31] {
        use Keyword::*;
        [
            Pub, Use, Fn, Let, Mut, Const, Struct, Enum, Trait, Impl, Type, If, Else, While,
            For, In, Match, When, Return, Fail, Break, Continue, Defer, Where, As, Scope,
            Spawn, Select, Shield, True, False,
        ]
    }
}

/// Exact-spelling hard-keyword lookup for an identifier's source text.
pub fn keyword_of(text: &str) -> Option<Keyword> {
    Some(match text {
        "pub" => Keyword::Pub,
        "use" => Keyword::Use,
        "fn" => Keyword::Fn,
        "let" => Keyword::Let,
        "mut" => Keyword::Mut,
        "const" => Keyword::Const,
        "struct" => Keyword::Struct,
        "enum" => Keyword::Enum,
        "trait" => Keyword::Trait,
        "impl" => Keyword::Impl,
        "type" => Keyword::Type,
        "if" => Keyword::If,
        "else" => Keyword::Else,
        "while" => Keyword::While,
        "for" => Keyword::For,
        "in" => Keyword::In,
        "match" => Keyword::Match,
        "when" => Keyword::When,
        "return" => Keyword::Return,
        "fail" => Keyword::Fail,
        "break" => Keyword::Break,
        "continue" => Keyword::Continue,
        "defer" => Keyword::Defer,
        "where" => Keyword::Where,
        "as" => Keyword::As,
        "scope" => Keyword::Scope,
        "spawn" => Keyword::Spawn,
        "select" => Keyword::Select,
        "shield" => Keyword::Shield,
        "true" => Keyword::True,
        "false" => Keyword::False,
        _ => return None,
    })
}

/// Contextual keywords (GRAMMAR.md §2.2): lexed as ordinary identifiers,
/// recognised by the parser only in the positions that use them.
/// `async` / `await` / `effects` exist solely so the front end can emit
/// migration diagnostics E2001–E2003; the lexer never errors on them.
/// `mod` is included here because the grammar uses it as a terminal in
/// `module-decl` while omitting it from the reserved list.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum ContextualKeyword {
    Comptime,
    Move,
    Inout,
    SelfKw,
    SelfType,
    Async,
    Await,
    Effects,
    Mod,
}

impl ContextualKeyword {
    pub fn as_str(&self) -> &'static str {
        match self {
            ContextualKeyword::Comptime => "comptime",
            ContextualKeyword::Move => "move",
            ContextualKeyword::Inout => "inout",
            ContextualKeyword::SelfKw => "self",
            ContextualKeyword::SelfType => "Self",
            ContextualKeyword::Async => "async",
            ContextualKeyword::Await => "await",
            ContextualKeyword::Effects => "effects",
            ContextualKeyword::Mod => "mod",
        }
    }
    pub fn all() -> [ContextualKeyword; 9] {
        use ContextualKeyword::*;
        [
            Comptime, Move, Inout, SelfKw, SelfType, Async, Await, Effects, Mod,
        ]
    }
}

/// Contextual-keyword lookup for an identifier's exact source text.
/// Returns `None` for ordinary identifiers — including the banned-construct
/// spellings `try`, `catch`, `throw`, `class`, `new`, whose *forms* are
/// diagnosed by later stages but which are legal identifiers here.
pub fn contextual_of(text: &str) -> Option<ContextualKeyword> {
    Some(match text {
        "comptime" => ContextualKeyword::Comptime,
        "move" => ContextualKeyword::Move,
        "inout" => ContextualKeyword::Inout,
        "self" => ContextualKeyword::SelfKw,
        "Self" => ContextualKeyword::SelfType,
        "async" => ContextualKeyword::Async,
        "await" => ContextualKeyword::Await,
        "effects" => ContextualKeyword::Effects,
        "mod" => ContextualKeyword::Mod,
        _ => return None,
    })
}

// ---------------------------------------------------------------------------
// XID / NFC (Unicode 17.0.0 generated tables -- see module docs)
// ---------------------------------------------------------------------------

use unicode17_tables::{
    CANONICAL_DECOMPOSITIONS, CCC_RANGES, COMPOSITION_PAIRS, XID_CONTINUE_RANGES,
    XID_START_RANGES,
};

fn scalar_in_ranges(ranges: &[(u32, u32)], cp: u32) -> bool {
    ranges
        .binary_search_by(|&(lo, hi)| {
            if cp < lo {
                std::cmp::Ordering::Greater
            } else if cp > hi {
                std::cmp::Ordering::Less
            } else {
                std::cmp::Ordering::Equal
            }
        })
        .is_ok()
}

/// Strict Unicode 17.0.0 XID_Start (DerivedCoreProperties), *without* the
/// Nova `_` extension. Most callers want [`is_xid_start`].
pub fn is_xid_start_strict(c: char) -> bool {
    scalar_in_ranges(XID_START_RANGES, c as u32)
}

/// Nova identifier-start: strict Unicode 17.0.0 XID_Start plus `_`
/// (U+005F). The underscore extension is deliberate and pre-dates the
/// generated tables: GRAMMAR's worked example uses `_` as a pattern arm
/// and identifiers such as `_x1` have always lexed. Strict XID_Start
/// itself excludes `_`; use [`is_xid_start_strict`] for the pure property.
pub fn is_xid_start(c: char) -> bool {
    c == '_' || is_xid_start_strict(c)
}

/// Unicode 17.0.0 XID_Continue (DerivedCoreProperties). Note this already
/// contains `_` (U+005F), digits, and combining marks (Mn/Mc/...).
pub fn is_xid_continue(c: char) -> bool {
    scalar_in_ranges(XID_CONTINUE_RANGES, c as u32)
}

/// Canonical combining class (ccc) of `c`; 0 for starters and for every
/// scalar absent from the nonzero table.
pub fn canonical_combining_class(c: char) -> u8 {
    let cp = c as u32;
    let idx = CCC_RANGES.partition_point(|&(lo, _, _)| lo <= cp);
    if idx == 0 {
        return 0;
    }
    let (lo, hi, value) = CCC_RANGES[idx - 1];
    if cp <= hi {
        value
    } else {
        debug_assert!(lo <= cp);
        0
    }
}

/// Legacy name for the old placeholder combining-mark subset check.
/// Now means: `c` has a nonzero canonical combining class. Prefer
/// [`canonical_combining_class`] / [`is_xid_continue`] directly.
pub fn is_combining_mark_placeholder(c: char) -> bool {
    canonical_combining_class(c) != 0
}

// Hangul syllable decomposition/composition constants (Unicode Standard,
// Hangul Syllable Decomposition). Algorithmic; no table entries exist for
// Hangul syllables in CANONICAL_DECOMPOSITIONS / COMPOSITION_PAIRS.
const HANGUL_SBASE: u32 = 0xAC00;
const HANGUL_LBASE: u32 = 0x1100;
const HANGUL_VBASE: u32 = 0x1161;
const HANGUL_TBASE: u32 = 0x11A7;
const HANGUL_LCOUNT: u32 = 19;
const HANGUL_VCOUNT: u32 = 21;
const HANGUL_TCOUNT: u32 = 28;
const HANGUL_NCOUNT: u32 = HANGUL_VCOUNT * HANGUL_TCOUNT;
const HANGUL_SCOUNT: u32 = HANGUL_LCOUNT * HANGUL_NCOUNT;

fn hangul_decompose(cp: u32) -> Option<[u32; 3]> {
    if !(HANGUL_SBASE..HANGUL_SBASE + HANGUL_SCOUNT).contains(&cp) {
        return None;
    }
    let s_index = cp - HANGUL_SBASE;
    let l = HANGUL_LBASE + s_index / HANGUL_NCOUNT;
    let v = HANGUL_VBASE + (s_index % HANGUL_NCOUNT) / HANGUL_TCOUNT;
    let t = HANGUL_TBASE + s_index % HANGUL_TCOUNT;
    Some([l, v, t])
}

fn hangul_compose(first: u32, second: u32) -> Option<u32> {
    // L + V -> LV syllable
    if (HANGUL_LBASE..HANGUL_LBASE + HANGUL_LCOUNT).contains(&first)
        && (HANGUL_VBASE..HANGUL_VBASE + HANGUL_VCOUNT).contains(&second)
    {
        let l_index = first - HANGUL_LBASE;
        let v_index = second - HANGUL_VBASE;
        return Some(
            HANGUL_SBASE + (l_index * HANGUL_VCOUNT + v_index) * HANGUL_TCOUNT,
        );
    }
    // LV syllable (no trailing jamo yet) + T -> LVT syllable
    if (HANGUL_SBASE..HANGUL_SBASE + HANGUL_SCOUNT).contains(&first)
        && (first - HANGUL_SBASE) % HANGUL_TCOUNT == 0
        && (HANGUL_TBASE + 1..HANGUL_TBASE + HANGUL_TCOUNT).contains(&second)
    {
        return Some(first + (second - HANGUL_TBASE));
    }
    None
}

/// One-step canonical decomposition lookup by codepoint:
/// `Some((first, second))`, second == 0 for singleton decompositions.
/// Hangul syllables return `None` here (they are algorithmic).
fn canonical_decomposition_of(cp: u32) -> Option<(u32, u32)> {
    CANONICAL_DECOMPOSITIONS
        .binary_search_by_key(&cp, |entry| entry.0)
        .ok()
        .map(|i| (CANONICAL_DECOMPOSITIONS[i].1, CANONICAL_DECOMPOSITIONS[i].2))
}

/// Canonical composition of an ordered pair, if one exists in Unicode
/// 17.0.0: a primary composition pair from the generated table, or an
/// algorithmic Hangul L+V / LV+T composition. `mark` need not have a
/// nonzero combining class (Hangul V/T jamo and some Indic vowel signs
/// have ccc == 0 but still compose). Full composition exclusions and
/// compatibility decompositions correctly never compose.
pub fn compose_pair(base: char, mark: char) -> Option<char> {
    if let Some(cp) = hangul_compose(base as u32, mark as u32) {
        return char::from_u32(cp);
    }
    let key = (base as u32, mark as u32);
    COMPOSITION_PAIRS
        .binary_search_by(|&(a, b, _)| (a, b).cmp(&key))
        .ok()
        .and_then(|i| char::from_u32(COMPOSITION_PAIRS[i].2))
}

fn decompose_into(out: &mut Vec<char>, c: char) {
    let cp = c as u32;
    if let Some(jamo) = hangul_decompose(cp) {
        let [l, v, t] = jamo;
        out.push(char::from_u32(l).unwrap());
        out.push(char::from_u32(v).unwrap());
        if t != HANGUL_TBASE {
            out.push(char::from_u32(t).unwrap());
        }
        return;
    }
    if let Some((first, second)) = canonical_decomposition_of(cp) {
        decompose_into(out, char::from_u32(first).unwrap());
        if second != 0 {
            decompose_into(out, char::from_u32(second).unwrap());
        }
        return;
    }
    out.push(c);
}

/// Unicode 17.0.0 NFC normalization: recursive canonical decomposition,
/// stable canonical ordering by combining class, then canonical
/// composition (primary pairs + algorithmic Hangul), honoring the
/// blocking rule. Compatibility decompositions are *not* applied (that
/// would be NFKC).
pub fn nfc(s: &str) -> String {
    // Step 1: fully decompose.
    let mut decomposed: Vec<char> = Vec::with_capacity(s.len());
    for c in s.chars() {
        decompose_into(&mut decomposed, c);
    }
    // Step 2: canonical ordering -- stable insertion sort on ccc. A
    // combining character moves left only past characters with a strictly
    // greater nonzero ccc, so equal classes keep their relative order and
    // nothing crosses a starter (ccc == 0).
    let mut ordered: Vec<char> = Vec::with_capacity(decomposed.len());
    for c in decomposed {
        ordered.push(c);
        let cc = canonical_combining_class(c);
        if cc == 0 {
            continue;
        }
        let mut i = ordered.len() - 1;
        while i > 0 {
            let prev_cc = canonical_combining_class(ordered[i - 1]);
            if prev_cc == 0 || prev_cc <= cc {
                break;
            }
            ordered.swap(i - 1, i);
            i -= 1;
        }
    }
    // Step 3: canonical composition. `last_cc` is the ccc of the last
    // character appended after the current starter (0 immediately after a
    // starter). A character C composes with the last starter unless it is
    // blocked: last_cc != 0 && last_cc >= ccc(C). When composition occurs
    // last_cc is left unchanged; in particular composing a mark removes
    // it from between the (new) starter and the next character, so the
    // next character is unblocked by it, as the standard requires.
    let mut out: Vec<char> = Vec::with_capacity(ordered.len());
    let mut last_starter: Option<usize> = None;
    let mut last_cc: u8 = 0;
    for c in ordered {
        let cc = canonical_combining_class(c);
        let composed = match last_starter {
            Some(si) if last_cc == 0 || last_cc < cc => compose_pair(out[si], c),
            _ => None,
        };
        if let Some(composite) = composed {
            let si = last_starter.unwrap();
            out[si] = composite;
        } else {
            if cc == 0 {
                last_starter = Some(out.len());
                last_cc = 0;
            } else {
                last_cc = cc;
            }
            out.push(c);
        }
    }
    out.into_iter().collect()
}

/// Legacy alias of [`nfc`] (kept for source compatibility; the
/// implementation is the real Unicode 17.0.0 NFC, not a placeholder).
pub fn nfc_placeholder(s: &str) -> String {
    nfc(s)
}

/// Identifier identity for Nova is NFC identity (SPEC-0001).
pub fn nfc_identity(s: &str) -> String {
    nfc(s)
}

/// True iff `s` is already in Unicode 17.0.0 NFC.
pub fn is_nfc(s: &str) -> bool {
    // nfc() == s exactly when s is already in composed form; just run it
    // (identifiers are <= 255 bytes here, so this stays cheap).
    nfc(s) == s
}

/// Legacy alias of [`is_nfc`] (see [`nfc_placeholder`]).
pub fn is_nfc_placeholder(s: &str) -> bool {
    is_nfc(s)
}

// ---------------------------------------------------------------------------
// Tokens, trivia, literals
// ---------------------------------------------------------------------------

/// Numeric base of an integer literal. Floats are always decimal
/// (GRAMMAR.md §2.3: based literals have no fraction/exponent form).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum Base {
    Decimal,
    Hex,
    Octal,
    Binary,
}

impl Base {
    pub fn radix(&self) -> u32 {
        match self {
            Base::Decimal => 10,
            Base::Hex => 16,
            Base::Octal => 8,
            Base::Binary => 2,
        }
    }
}

/// One piece of a string literal: decoded text or an interpolation hole.
#[derive(Debug, Clone, PartialEq)]
pub enum StrPart {
    /// Decoded literal text (`{{`/`}}` already folded to `{`/`}`,
    /// escapes already decoded).
    Text(String),
    /// `{expr}` hole. `span` covers the expression source *between* the
    /// braces; `text` is that source slice. Re-lex it with
    /// [`lex_fragment`] (spans come back offset into the original source).
    Hole { span: Span, text: String },
}

/// Token payload. Literal payloads are decoded values; the raw source
/// text is always available as `token.span.text(source)`.
#[derive(Debug, Clone, PartialEq)]
pub enum TokenKind {
    Ident(String),
    Keyword(Keyword),
    IntLit { base: Base, value: u128 },
    FloatLit { value: f64 },
    CharLit { value: char },
    StrLit { parts: Vec<StrPart> },
    ByteStrLit { bytes: Vec<u8> },
    // Punctuation / operators (GRAMMAR.md §2.4, exactly).
    Arrow,    // ->
    FatArrow, // =>
    DoubleColon,
    DotDot,   // ..
    DotDotEq, // ..=
    EqEq,
    NotEq,
    LtEq,
    GtEq,
    AndAnd,
    OrOr,
    Shl, // <<  (>> is Shr only when split_gt_gt == false; see module docs)
    Shr, // >>  (single-token mode only)
    PlusEq,
    MinusEq,
    StarEq,
    SlashEq,
    PercentEq,
    Pipe,
    Amp,
    Caret,
    Lt,
    Gt,
    Eq,
    Plus,
    Minus,
    Star,
    Slash,
    Percent,
    Bang,
    Question,
    Dot,
    Comma,
    Semi,
    Colon,
    At,
    LParen,
    RParen,
    LBracket,
    RBracket,
    LBrace,
    RBrace,
    Eof,
}

impl TokenKind {
    pub fn is_eof(&self) -> bool {
        matches!(self, TokenKind::Eof)
    }
    pub fn as_keyword(&self) -> Option<Keyword> {
        match self {
            TokenKind::Keyword(k) => Some(*k),
            _ => None,
        }
    }
    /// If this token is an identifier, its contextual keyword, if any.
    pub fn as_contextual(&self) -> Option<ContextualKeyword> {
        match self {
            TokenKind::Ident(s) => contextual_of(s),
            _ => None,
        }
    }
}

/// Trivia class. Trivia is significant for losslessness/formatting only;
/// parsers ignore it.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum TriviaKind {
    /// Run of space / tab / CR / LF (the only whitespace GRAMMAR.md §1
    /// admits between tokens).
    Whitespace,
    /// `//` through (not including) the next LF or EOF.
    LineComment,
    /// `/* … */`, non-nested: the first `*/` closes.
    BlockComment,
    /// Leading UTF-8 BOM (U+FEFF at offset 0), semantically stripped.
    Bom,
}

/// A span of trivia: its text is `span.text(source)`.
#[derive(Debug, Clone, PartialEq)]
pub struct Trivia {
    pub kind: TriviaKind,
    pub span: Span,
}

impl Trivia {
    pub fn text<'a>(&self, source: &'a str) -> &'a str {
        self.span.text(source)
    }
}

/// One token plus the trivia that preceded it.
#[derive(Debug, Clone, PartialEq)]
pub struct Token {
    pub kind: TokenKind,
    /// Span of the token text itself (excludes leading trivia).
    pub span: Span,
    pub leading_trivia: Vec<Trivia>,
}

impl Token {
    pub fn text<'a>(&self, source: &'a str) -> &'a str {
        self.span.text(source)
    }
    pub fn is_eof(&self) -> bool {
        self.kind.is_eof()
    }
}

// ---------------------------------------------------------------------------
// Lexer configuration
// ---------------------------------------------------------------------------

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct LexerConfig {
    /// See module docs: default `true` splits every `>>` into two `>`
    /// tokens (GRAMMAR.md §1 compliance for type-argument lists).
    /// `false` emits one [`TokenKind::Shr`] token.
    pub split_gt_gt: bool,
}

impl Default for LexerConfig {
    fn default() -> Self {
        LexerConfig { split_gt_gt: true }
    }
}

// ---------------------------------------------------------------------------
// The lexer
// ---------------------------------------------------------------------------

/// Stateful scanner over one source slice. `next_token` yields tokens
/// (including a final [`TokenKind::Eof`]) and is fail-fast: after an
/// `Err` the caller should stop.
pub struct Lexer<'a> {
    src: &'a str,
    pos: usize,
    /// Added to every produced span (non-zero only for fragments).
    base: usize,
    cfg: LexerConfig,
    emitted_eof: bool,
}

impl<'a> Lexer<'a> {
    pub fn new(src: &'a str) -> Self {
        Lexer::with_config(src, LexerConfig::default())
    }
    pub fn with_config(src: &'a str, cfg: LexerConfig) -> Self {
        Lexer {
            src,
            pos: 0,
            base: 0,
            cfg,
            emitted_eof: false,
        }
    }
    /// Lexer over a fragment of a larger source; spans are offset by
    /// `base` so they index into the original source. BOM handling is
    /// disabled (a fragment never starts a file).
    pub fn new_fragment(src: &'a str, base: usize) -> Self {
        Lexer {
            src,
            pos: 0,
            base,
            cfg: LexerConfig::default(),
            emitted_eof: false,
        }
    }
    pub fn config(&self) -> LexerConfig {
        self.cfg
    }
    /// Current byte offset (relative to this lexer's slice).
    pub fn pos(&self) -> usize {
        self.pos
    }

    fn err(&self, code: LexCode, start: usize, end: usize, message: impl Into<String>) -> LexError {
        let (line, column) = line_col(self.src, start);
        LexError {
            code,
            span: Span::new(self.base + start, self.base + end),
            line,
            column,
            message: message.into(),
        }
    }
    fn span(&self, start: usize, end: usize) -> Span {
        Span::new(self.base + start, self.base + end)
    }
    fn peek(&self) -> Option<char> {
        self.src[self.pos..].chars().next()
    }
    /// Second char from `pos` (i.e. char after `peek`).
    fn peek2(&self) -> Option<char> {
        let mut it = self.src[self.pos..].chars();
        it.next()?;
        it.next()
    }
    /// Char immediately before `pos`, if any. Used only for hole
    /// brace-matching: a `b` that continues an identifier is not the
    /// start of a byte-string token.
    fn prev_char(&self) -> Option<char> {
        self.src[..self.pos].chars().next_back()
    }
    fn bump(&mut self) -> Option<char> {
        let c = self.peek()?;
        self.pos += c.len_utf8();
        Some(c)
    }
    fn starts_with(&self, s: &str) -> bool {
        self.src[self.pos..].starts_with(s)
    }
    fn eat(&mut self, s: &str) -> bool {
        if self.starts_with(s) {
            self.pos += s.len();
            true
        } else {
            false
        }
    }

    /// Collect trivia up to the next token. LEX002 for a mid-file BOM or a
    /// forbidden control character; LEX013 for an unterminated block comment.
    fn skip_trivia(&mut self) -> Result<Vec<Trivia>, LexError> {
        let mut trivia = Vec::new();
        loop {
            // BOM: only at offset 0 of a whole-file lex (base == 0).
            if self.pos == 0 && self.base == 0 && self.starts_with("\u{FEFF}") {
                let start = self.pos;
                self.pos += '\u{FEFF}'.len_utf8();
                trivia.push(Trivia {
                    kind: TriviaKind::Bom,
                    span: self.span(start, self.pos),
                });
                continue;
            }
            let Some(c) = self.peek() else { break };
            match c {
                ' ' | '\t' | '\r' | '\n' => {
                    let start = self.pos;
                    while matches!(self.peek(), Some(' ' | '\t' | '\r' | '\n')) {
                        self.bump();
                    }
                    trivia.push(Trivia {
                        kind: TriviaKind::Whitespace,
                        span: self.span(start, self.pos),
                    });
                }
                '/' if self.peek2() == Some('/') => {
                    let start = self.pos;
                    self.pos += 2;
                    while let Some(ch) = self.peek() {
                        if ch == '\n' {
                            break;
                        }
                        self.bump();
                    }
                    trivia.push(Trivia {
                        kind: TriviaKind::LineComment,
                        span: self.span(start, self.pos),
                    });
                }
                '/' if self.peek2() == Some('*') => {
                    let start = self.pos;
                    self.pos += 2;
                    match self.src[self.pos..].find("*/") {
                        Some(rel) => {
                            self.pos += rel + 2;
                            trivia.push(Trivia {
                                kind: TriviaKind::BlockComment,
                                span: self.span(start, self.pos),
                            });
                        }
                        None => {
                            self.pos = self.src.len();
                            return Err(self.err(
                                LexCode::UnterminatedBlockComment,
                                start,
                                self.pos,
                                "unterminated block comment (first */ closes; block comments do not nest)",
                            ));
                        }
                    }
                }
                '\u{FEFF}' => {
                    let start = self.pos;
                    self.bump();
                    return Err(self.err(
                        LexCode::IllegalCharacter,
                        start,
                        self.pos,
                        "BOM (U+FEFF) is only allowed at the start of the source",
                    ));
                }
                _ if is_forbidden_control(c) => {
                    let start = self.pos;
                    self.bump();
                    return Err(self.err(
                        LexCode::IllegalCharacter,
                        start,
                        self.pos,
                        format!("illegal control character U+{:04X}", c as u32),
                    ));
                }
                _ => break,
            }
        }
        Ok(trivia)
    }

    /// Next token, or `None` after the Eof token has been yielded.
    pub fn next_token(&mut self) -> Result<Option<Token>, LexError> {
        if self.emitted_eof {
            return Ok(None);
        }
        let leading_trivia = self.skip_trivia()?;
        let start = self.pos;
        let Some(c) = self.peek() else {
            self.emitted_eof = true;
            return Ok(Some(Token {
                kind: TokenKind::Eof,
                span: self.span(start, start),
                leading_trivia,
            }));
        };
        let kind = match c {
            '"' => self.scan_string_kind(0)?,
            'b' if self.peek2() == Some('"') => {
                self.bump(); // 'b'
                TokenKind::ByteStrLit {
                    bytes: self.scan_byte_string(start)?,
                }
            }
            '\'' => self.scan_char_literal()?,
            '0'..='9' => self.scan_number()?,
            _ if is_xid_start(c) => self.scan_ident_or_keyword()?,
            _ => self.scan_punct()?,
        };
        Ok(Some(Token {
            kind,
            span: self.span(start, self.pos),
            leading_trivia,
        }))
    }

    fn scan_ident_or_keyword(&mut self) -> Result<TokenKind, LexError> {
        let start = self.pos;
        self.bump();
        while matches!(self.peek(), Some(ch) if is_xid_continue(ch)) {
            self.bump();
        }
        let text = &self.src[start..self.pos];
        if text.len() > MAX_IDENT_BYTES {
            return Err(self.err(
                LexCode::IdentifierTooLong,
                start,
                self.pos,
                format!(
                    "identifier is {} bytes (maximum {MAX_IDENT_BYTES})",
                    text.len()
                ),
            ));
        }
        if !is_nfc(text) {
            return Err(self.err(
                LexCode::IdentifierNotNfc,
                start,
                self.pos,
                "identifier is not in NFC (its composed form differs)",
            ));
        }
        Ok(match keyword_of(text) {
            Some(k) => TokenKind::Keyword(k),
            None => TokenKind::Ident(text.to_string()),
        })
    }

    fn scan_punct(&mut self) -> Result<TokenKind, LexError> {
        let start = self.pos;
        // Multi-character operators (GRAMMAR.md §2.4), longest first.
        let multi: &[(&str, TokenKind)] = &[
            ("->", TokenKind::Arrow),
            ("=>", TokenKind::FatArrow),
            ("::", TokenKind::DoubleColon),
            ("..=", TokenKind::DotDotEq),
            ("..", TokenKind::DotDot),
            ("==", TokenKind::EqEq),
            ("!=", TokenKind::NotEq),
            ("<=", TokenKind::LtEq),
            (">=", TokenKind::GtEq),
            ("&&", TokenKind::AndAnd),
            ("||", TokenKind::OrOr),
            ("<<", TokenKind::Shl),
            ("+=", TokenKind::PlusEq),
            ("-=", TokenKind::MinusEq),
            ("*=", TokenKind::StarEq),
            ("/=", TokenKind::SlashEq),
            ("%=", TokenKind::PercentEq),
        ];
        // ">>" is handled separately (split mode): one Shr token only when
        // the caller opted out of splitting.
        if !self.cfg.split_gt_gt && self.eat(">>") {
            return Ok(TokenKind::Shr);
        }
        for (s, kind) in multi {
            if self.eat(s) {
                return Ok(kind.clone());
            }
        }
        let c = self.bump().expect("peeked char");
        let kind = match c {
            '|' => TokenKind::Pipe,
            '&' => TokenKind::Amp,
            '^' => TokenKind::Caret,
            '<' => TokenKind::Lt,
            '>' => TokenKind::Gt,
            '=' => TokenKind::Eq,
            '+' => TokenKind::Plus,
            '-' => TokenKind::Minus,
            '*' => TokenKind::Star,
            '/' => TokenKind::Slash,
            '%' => TokenKind::Percent,
            '!' => TokenKind::Bang,
            '?' => TokenKind::Question,
            '.' => TokenKind::Dot,
            ',' => TokenKind::Comma,
            ';' => TokenKind::Semi,
            ':' => TokenKind::Colon,
            '@' => TokenKind::At,
            '(' => TokenKind::LParen,
            ')' => TokenKind::RParen,
            '[' => TokenKind::LBracket,
            ']' => TokenKind::RBracket,
            '{' => TokenKind::LBrace,
            '}' => TokenKind::RBrace,
            _ => {
                return Err(self.err(
                    LexCode::IllegalCharacter,
                    start,
                    self.pos,
                    format!("illegal character {c:?} (U+{:04X})", c as u32),
                ))
            }
        };
        Ok(kind)
    }

    /// Digits-and-underscores run validation shared by every numeric part:
    /// `_` only between digits — no leading, no trailing, no doubles.
    fn underscore_ok(run: &str) -> bool {
        !run.starts_with('_') && !run.ends_with('_') && !run.contains("__")
    }

    fn scan_number(&mut self) -> Result<TokenKind, LexError> {
        let start = self.pos;
        // Wrong-case base prefixes: bases are lowercase only.
        if self.starts_with("0X") || self.starts_with("0O") || self.starts_with("0B") {
            self.pos += 2;
            while matches!(self.peek(), Some(ch) if ch.is_ascii_alphanumeric() || ch == '_') {
                self.bump();
            }
            return Err(self.err(
                LexCode::InvalidNumericLiteral,
                start,
                self.pos,
                "base prefixes are lowercase only (0x, 0o, 0b)",
            ));
        }
        if matches!(self.peek2(), Some('x' | 'o' | 'b')) && self.peek() == Some('0') {
            return self.scan_based(start);
        }
        self.scan_decimal_or_float(start)
    }

    fn scan_based(&mut self, start: usize) -> Result<TokenKind, LexError> {
        // pos is at '0'.
        self.bump(); // 0
        let base = match self.bump().unwrap() {
            'x' => Base::Hex,
            'o' => Base::Octal,
            _ => Base::Binary,
        };
        let radix = base.radix();
        let digits_start = self.pos;
        // Consume the *valid* digit/underscore run only; whatever follows
        // (bad digit, suffix letter) is classified below.
        while let Some(ch) = self.peek() {
            if ch_is_valid_digit(ch, radix) || ch == '_' {
                self.bump();
            } else {
                break;
            }
        }
        let run = &self.src[digits_start..self.pos];
        let valid_end = self.pos;
        // What follows the valid run?
        match self.peek() {
            // A decimal digit that is invalid for this base (0b102, 0o8):
            // consume the alnum run for the span, then LEX010.
            Some(ch) if ch.is_ascii_digit() => {
                while matches!(self.peek(), Some(c2) if c2.is_ascii_alphanumeric() || c2 == '_') {
                    self.bump();
                }
                return Err(self.err(
                    LexCode::InvalidNumericLiteral,
                    start,
                    self.pos,
                    format!("digit {ch:?} is not valid in base {radix}"),
                ));
            }
            // A letter (or non-ASCII identifier start / `_` already eaten):
            // identifier glued to the literal = suffix.
            Some(ch) if is_xid_start(ch) && !ch_is_valid_digit(ch, radix) => {
                self.bump();
                while matches!(self.peek(), Some(c2) if is_xid_continue(c2)) {
                    self.bump();
                }
                return Err(self.err(
                    LexCode::SuffixLiteral,
                    start,
                    self.pos,
                    "literal suffixes are forbidden (use ascription or a conversion call)",
                ));
            }
            _ => {}
        }
        if run.is_empty() || !Self::underscore_ok(run) {
            return Err(self.err(
                LexCode::InvalidNumericLiteral,
                start,
                valid_end,
                "based literal needs at least one digit, with '_' only between digits",
            ));
        }
        let cleaned: String = run.chars().filter(|&c| c != '_').collect();
        let mut value: u128 = 0;
        for ch in cleaned.chars() {
            let d = ch.to_digit(radix).unwrap() as u128;
            value = match value
                .checked_mul(radix as u128)
                .and_then(|v| v.checked_add(d))
            {
                Some(v) => v,
                None => {
                    return Err(self.err(
                        LexCode::NumericOverflow,
                        start,
                        valid_end,
                        "integer literal exceeds u128::MAX",
                    ))
                }
            };
        }
        Ok(TokenKind::IntLit { base, value })
    }

    fn scan_decimal_or_float(&mut self, start: usize) -> Result<TokenKind, LexError> {
        // Integer part (shared by ints and floats).
        let int_start = self.pos;
        while matches!(self.peek(), Some(ch) if ch.is_ascii_digit() || ch == '_') {
            self.bump();
        }
        let int_run = &self.src[int_start..self.pos];
        if !Self::underscore_ok(int_run) {
            return Err(self.err(
                LexCode::InvalidNumericLiteral,
                start,
                self.pos,
                "'_' must appear only between digits",
            ));
        }
        // Fraction: GRAMMAR.md's float-literal requires "." digit+.
        // `1..3` and `1.foo` therefore stay Int + DotDot/Dot + …
        let is_float = self.peek() == Some('.')
            && matches!(self.peek2(), Some(ch) if ch.is_ascii_digit());
        if is_float {
            self.bump(); // '.'
            let frac_start = self.pos;
            while matches!(self.peek(), Some(ch) if ch.is_ascii_digit() || ch == '_') {
                self.bump();
            }
            let frac_run = &self.src[frac_start..self.pos];
            if !Self::underscore_ok(frac_run) {
                return Err(self.err(
                    LexCode::InvalidNumericLiteral,
                    start,
                    self.pos,
                    "'_' must appear only between digits",
                ));
            }
            // Optional exponent.
            if matches!(self.peek(), Some('e' | 'E')) {
                self.bump();
                if matches!(self.peek(), Some('+' | '-')) {
                    self.bump();
                }
                if !matches!(self.peek(), Some(ch) if ch.is_ascii_digit()) {
                    return Err(self.err(
                        LexCode::InvalidNumericLiteral,
                        start,
                        self.pos,
                        "exponent needs at least one digit",
                    ));
                }
                let exp_start = self.pos;
                while matches!(self.peek(), Some(ch) if ch.is_ascii_digit() || ch == '_') {
                    self.bump();
                }
                if !Self::underscore_ok(&self.src[exp_start..self.pos]) {
                    return Err(self.err(
                        LexCode::InvalidNumericLiteral,
                        start,
                        self.pos,
                        "'_' must appear only between digits",
                    ));
                }
            }
        }
        // Suffix: an identifier starting immediately after the numeric core
        // (covers `255u8`, `1.0f32`, and — because a fraction is mandatory —
        // `1e5`, whose `e5` is an adjacent identifier, not an exponent).
        if let Some(ch) = self.peek() {
            if is_xid_start(ch) {
                self.bump();
                while matches!(self.peek(), Some(c2) if is_xid_continue(c2)) {
                    self.bump();
                }
                return Err(self.err(
                    LexCode::SuffixLiteral,
                    start,
                    self.pos,
                    "literal suffixes are forbidden (use ascription or a conversion call)",
                ));
            }
        }
        let text = &self.src[start..self.pos];
        if is_float {
            let cleaned: String = text.chars().filter(|&c| c != '_').collect();
            // `cleaned` is always a valid f64 literal shape here.
            let value: f64 = cleaned.parse().unwrap_or(f64::INFINITY);
            if value.is_infinite() || value.is_nan() {
                return Err(self.err(
                    LexCode::NumericOverflow,
                    start,
                    self.pos,
                    "float literal overflows f64",
                ));
            }
            Ok(TokenKind::FloatLit { value })
        } else {
            let cleaned: String = text.chars().filter(|&c| c != '_').collect();
            let mut value: u128 = 0;
            for ch in cleaned.chars() {
                let d = ch.to_digit(10).unwrap() as u128;
                value = match value.checked_mul(10).and_then(|v| v.checked_add(d)) {
                    Some(v) => v,
                    None => {
                        return Err(self.err(
                            LexCode::NumericOverflow,
                            start,
                            self.pos,
                            "integer literal exceeds u128::MAX",
                        ))
                    }
                };
            }
            Ok(TokenKind::IntLit {
                base: Base::Decimal,
                value,
            })
        }
    }

    /// Decode one escape at `pos` (which points at `\`), advancing past it.
    /// Escape set is exactly GRAMMAR.md §2.3 — notably there is no `\'`.
    fn scan_escape(&mut self) -> Result<char, LexError> {
        let start = self.pos;
        self.bump(); // '\'
        let Some(c) = self.peek() else {
            return Err(self.err(
                LexCode::InvalidEscape,
                start,
                self.pos,
                "backslash at end of input",
            ));
        };
        match c {
            '"' => {
                self.bump();
                Ok('"')
            }
            '\\' => {
                self.bump();
                Ok('\\')
            }
            'n' => {
                self.bump();
                Ok('\n')
            }
            'r' => {
                self.bump();
                Ok('\r')
            }
            't' => {
                self.bump();
                Ok('\t')
            }
            '0' => {
                self.bump();
                Ok('\0')
            }
            'x' => {
                self.bump();
                let mut val: u32 = 0;
                let mut n = 0;
                while n < 2 {
                    match self.peek() {
                        Some(ch) if ch.is_ascii_hexdigit() => {
                            val = val * 16 + ch.to_digit(16).unwrap();
                            self.bump();
                            n += 1;
                        }
                        _ => break,
                    }
                }
                if n != 2 {
                    return Err(self.err(
                        LexCode::InvalidEscape,
                        start,
                        self.pos,
                        "\\x needs exactly two hex digits",
                    ));
                }
                Ok(char::from_u32(val).unwrap())
            }
            'u' => {
                self.bump();
                if self.peek() != Some('{') {
                    return Err(self.err(
                        LexCode::InvalidEscape,
                        start,
                        self.pos,
                        "\\u needs {…} (e.g. \\u{1F600})",
                    ));
                }
                self.bump(); // '{'
                let digits_start = self.pos;
                while matches!(self.peek(), Some(ch) if ch.is_ascii_hexdigit()) {
                    self.bump();
                }
                let digits = &self.src[digits_start..self.pos];
                if self.peek() != Some('}') {
                    return Err(self.err(
                        LexCode::InvalidEscape,
                        start,
                        self.pos,
                        "\\u{…} escape is not closed",
                    ));
                }
                self.bump(); // '}'
                if digits.is_empty() || digits.len() > 6 {
                    return Err(self.err(
                        LexCode::InvalidUnicodeEscape,
                        start,
                        self.pos,
                        "\\u{…} needs 1..6 hex digits",
                    ));
                }
                let val = u32::from_str_radix(digits, 16).unwrap();
                match char::from_u32(val) {
                    Some(ch) => Ok(ch),
                    None => Err(self.err(
                        LexCode::InvalidUnicodeEscape,
                        start,
                        self.pos,
                        format!("\\u{{{digits}}} is not a Unicode scalar value (surrogate or above U+10FFFF)"),
                    )),
                }
            }
            _ => {
                self.bump();
                Err(self.err(
                    LexCode::InvalidEscape,
                    start,
                    self.pos,
                    format!("invalid escape \\{c}"),
                ))
            }
        }
    }

    fn scan_char_literal(&mut self) -> Result<TokenKind, LexError> {
        let start = self.pos;
        self.bump(); // '\''
        match self.peek() {
            None | Some('\n' | '\r') => {
                return Err(self.err(
                    LexCode::InvalidCharLiteral,
                    start,
                    self.pos,
                    "unterminated char literal",
                ))
            }
            Some('\'') => {
                self.bump();
                return Err(self.err(
                    LexCode::InvalidCharLiteral,
                    start,
                    self.pos,
                    "empty char literal ''",
                ));
            }
            _ => {}
        }
        let value = if self.peek() == Some('\\') {
            self.scan_escape()?
        } else {
            let c = self.bump().unwrap();
            if is_forbidden_control(c) {
                return Err(self.err(
                    LexCode::InvalidCharLiteral,
                    start,
                    self.pos,
                    format!("illegal control character U+{:04X} in char literal", c as u32),
                ));
            }
            c
        };
        match self.peek() {
            Some('\'') => {
                self.bump();
                Ok(TokenKind::CharLit { value })
            }
            None | Some('\n' | '\r') => Err(self.err(
                LexCode::InvalidCharLiteral,
                start,
                self.pos,
                "unterminated char literal",
            )),
            Some(_) => {
                // Multi-scalar: consume through the closing quote (if any)
                // so the error span covers the whole attempt.
                while let Some(ch) = self.peek() {
                    if ch == '\n' || ch == '\r' {
                        break;
                    }
                    self.bump();
                    if ch == '\'' {
                        break;
                    }
                }
                Err(self.err(
                    LexCode::InvalidCharLiteral,
                    start,
                    self.pos,
                    "char literal must contain exactly one scalar",
                ))
            }
        }
    }

    /// Scan a `"…"` literal starting at `pos`. `depth` counts enclosing
    /// interpolation holes (recursion guard).
    fn scan_string_kind(&mut self, depth: usize) -> Result<TokenKind, LexError> {
        let start = self.pos;
        self.bump(); // '"'
        let mut parts: Vec<StrPart> = Vec::new();
        let mut text = String::new();
        let mut saw_hole = false;
        loop {
            let Some(c) = self.peek() else {
                return Err(self.err(
                    LexCode::UnterminatedString,
                    start,
                    self.pos,
                    "unterminated string literal",
                ));
            };
            match c {
                '"' => {
                    self.bump();
                    break;
                }
                '\\' => {
                    let ch = self.scan_escape()?;
                    text.push(ch);
                }
                '{' if self.peek2() == Some('{') => {
                    self.bump();
                    self.bump();
                    text.push('{');
                }
                '{' => {
                    saw_hole = true;
                    if !text.is_empty() {
                        parts.push(StrPart::Text(std::mem::take(&mut text)));
                    }
                    let hole = self.scan_hole(depth)?;
                    parts.push(hole);
                }
                '}' if self.peek2() == Some('}') => {
                    self.bump();
                    self.bump();
                    text.push('}');
                }
                '}' => {
                    let at = self.pos;
                    self.bump();
                    return Err(self.err(
                        LexCode::UnterminatedString,
                        at,
                        self.pos,
                        "lone '}' in string literal (write '}}' for a literal brace)",
                    ));
                }
                _ if is_forbidden_control(c) => {
                    let at = self.pos;
                    self.bump();
                    return Err(self.err(
                        LexCode::IllegalCharacter,
                        at,
                        self.pos,
                        format!("illegal control character U+{:04X} in string literal", c as u32),
                    ));
                }
                _ => {
                    self.bump();
                    text.push(c);
                }
            }
        }
        if saw_hole {
            if !text.is_empty() {
                parts.push(StrPart::Text(text));
            }
        } else {
            parts.push(StrPart::Text(text));
        }
        Ok(TokenKind::StrLit { parts })
    }

    /// Scan one `{expr}` hole; `pos` is at the opening `{`.
    /// The expression is brace-matched (honouring nested string / char /
    /// byte-string literals and `//` / `/* … */` comments, so braces
    /// inside comments do not count) but not tokenised here — see
    /// [`lex_fragment`]. A `b` that continues an identifier is not a
    /// byte-string start (token-boundary rule, as in `next_token`).
    fn scan_hole(&mut self, depth: usize) -> Result<StrPart, LexError> {
        let open = self.pos;
        if depth >= MAX_INTERP_DEPTH {
            return Err(self.err(
                LexCode::UnterminatedString,
                open,
                open + 1,
                "string interpolation nested too deeply",
            ));
        }
        self.bump(); // '{'
        let content_start = self.pos;
        if self.peek() == Some('}') {
            self.bump();
            return Err(self.err(
                LexCode::UnterminatedString,
                open,
                self.pos,
                "empty interpolation hole {}",
            ));
        }
        let mut braces: usize = 1;
        loop {
            let Some(c) = self.peek() else {
                return Err(self.err(
                    LexCode::UnterminatedString,
                    open,
                    self.pos,
                    "unterminated interpolation hole (string literal never closed)",
                ));
            };
            match c {
                '"' => {
                    self.scan_string_kind(depth + 1)?;
                }
                '\'' => {
                    self.scan_char_literal()?;
                }
                '/' if self.peek2() == Some('/') => {
                    // Line comment to LF (excluded) or EOF: braces and
                    // quotes inside it must not affect hole matching.
                    self.pos += 2;
                    while let Some(ch) = self.peek() {
                        if ch == '\n' {
                            break;
                        }
                        self.bump();
                    }
                }
                '/' if self.peek2() == Some('*') => {
                    // Block comment, first `*/` closes (non-nested, as
                    // in `skip_trivia`).
                    let cstart = self.pos;
                    self.pos += 2;
                    match self.src[self.pos..].find("*/") {
                        Some(rel) => {
                            self.pos += rel + 2;
                        }
                        None => {
                            self.pos = self.src.len();
                            return Err(self.err(
                                LexCode::UnterminatedBlockComment,
                                cstart,
                                self.pos,
                                "unterminated block comment (first */ closes; block comments do not nest)",
                            ));
                        }
                    }
                }
                'b' if self.peek2() == Some('"')
                    && !matches!(self.prev_char(), Some(p) if is_xid_continue(p)) =>
                {
                    let bpos = self.pos;
                    self.bump(); // 'b'
                    self.scan_byte_string(bpos)?;
                }
                '{' => {
                    braces += 1;
                    self.bump();
                }
                '}' => {
                    braces -= 1;
                    if braces == 0 {
                        let content_end = self.pos;
                        self.bump(); // '}'
                        let text = &self.src[content_start..content_end];
                        if text.trim().is_empty() {
                            return Err(self.err(
                                LexCode::UnterminatedString,
                                open,
                                self.pos,
                                "empty interpolation hole",
                            ));
                        }
                        return Ok(StrPart::Hole {
                            span: self.span(content_start, content_end),
                            text: text.to_string(),
                        });
                    }
                    self.bump();
                }
                _ => {
                    self.bump();
                }
            }
        }
    }

    /// Scan a byte string; `pos` is at the opening `"` (the `b` was
    /// already consumed), `tok_start` is the position of that `b`.
    /// Byte strings never interpolate: `{`/`}` are ordinary bytes.
    fn scan_byte_string(&mut self, tok_start: usize) -> Result<Vec<u8>, LexError> {
        self.bump(); // '"'
        let mut bytes = Vec::new();
        loop {
            let Some(c) = self.peek() else {
                return Err(self.err(
                    LexCode::UnterminatedString,
                    tok_start,
                    self.pos,
                    "unterminated byte-string literal",
                ));
            };
            match c {
                '"' => {
                    self.bump();
                    break;
                }
                '\n' | '\r' => {
                    return Err(self.err(
                        LexCode::UnterminatedString,
                        tok_start,
                        self.pos,
                        "unterminated byte-string literal (raw newline)",
                    ));
                }
                '\\' => {
                    let esc_start = self.pos;
                    let ch = self.scan_escape()?;
                    let v = ch as u32;
                    if v > 0xFF {
                        return Err(self.err(
                            LexCode::InvalidByteLiteral,
                            esc_start,
                            self.pos,
                            "escape in byte-string literal is above U+00FF",
                        ));
                    }
                    bytes.push(v as u8);
                }
                _ if (c as u32) > 0x7F => {
                    let at = self.pos;
                    self.bump();
                    return Err(self.err(
                        LexCode::InvalidByteLiteral,
                        at,
                        self.pos,
                        "non-ASCII character in byte-string literal (use \\xNN escapes)",
                    ));
                }
                _ if is_forbidden_control(c) => {
                    let at = self.pos;
                    self.bump();
                    return Err(self.err(
                        LexCode::IllegalCharacter,
                        at,
                        self.pos,
                        format!("illegal control character U+{:04X} in byte-string literal", c as u32),
                    ));
                }
                _ => {
                    self.bump();
                    bytes.push(c as u8);
                }
            }
        }
        Ok(bytes)
    }
}

impl Iterator for Lexer<'_> {
    type Item = Result<Token, LexError>;
    fn next(&mut self) -> Option<Self::Item> {
        match self.next_token() {
            Ok(Some(tok)) => Some(Ok(tok)),
            Ok(None) => None,
            Err(e) => Some(Err(e)),
        }
    }
}

fn ch_is_valid_digit(c: char, radix: u32) -> bool {
    c.is_ascii_alphanumeric() && c.to_digit(radix).is_some()
}

/// Cc controls other than the whitespace the grammar admits (\t \r \n).
fn is_forbidden_control(c: char) -> bool {
    c.is_control() && !matches!(c, '\t' | '\r' | '\n')
}

// ---------------------------------------------------------------------------
// Whole-file API
// ---------------------------------------------------------------------------

/// A fully lexed source file: the original text plus every token
/// (including the final Eof token carrying trailing trivia).
#[derive(Debug, Clone, PartialEq)]
pub struct LexedFile {
    pub source: String,
    pub tokens: Vec<Token>,
}

impl LexedFile {
    /// Significant tokens only (everything except the Eof token).
    /// Trivia lives on the tokens; this view does not remove it.
    pub fn significant(&self) -> &[Token] {
        match self.tokens.last() {
            Some(t) if t.kind.is_eof() => &self.tokens[..self.tokens.len() - 1],
            _ => &self.tokens,
        }
    }
    /// Rebuild the source from trivia + token text. Always equals
    /// `self.source` for output of this crate (the losslessness contract).
    pub fn reconstruct(&self) -> String {
        let mut out = String::with_capacity(self.source.len());
        for tok in &self.tokens {
            for triv in &tok.leading_trivia {
                out.push_str(triv.span.text(&self.source));
            }
            out.push_str(tok.span.text(&self.source));
        }
        out
    }
    pub fn verify_lossless(&self) -> bool {
        self.reconstruct() == self.source
    }
    /// Source text of token `i` (by span).
    pub fn token_text<'a>(&'a self, tok: &Token) -> &'a str {
        tok.span.text(&self.source)
    }
    /// Raw texts of all significant tokens, in order.
    pub fn token_texts(&self) -> Vec<&str> {
        self.significant().iter().map(|t| t.text(&self.source)).collect()
    }
}

/// Lex a whole `&str` source. The source is valid UTF-8 by construction,
/// so LEX001 cannot occur here.
pub fn lex_str(source: &str) -> Result<LexedFile, LexError> {
    lex_with_config(source, LexerConfig::default())
}

pub fn lex_with_config(source: &str, cfg: LexerConfig) -> Result<LexedFile, LexError> {
    let mut lexer = Lexer::with_config(source, cfg);
    let mut tokens = Vec::new();
    while let Some(tok) = lexer.next_token()? {
        let done = tok.kind.is_eof();
        tokens.push(tok);
        if done {
            break;
        }
    }
    Ok(LexedFile {
        source: source.to_string(),
        tokens,
    })
}

/// Alias for [`lex_str`].
pub fn lex(source: &str) -> Result<LexedFile, LexError> {
    lex_str(source)
}

/// Alias for [`lex_str`] returning the [`LexedFile`].
pub fn tokenize(source: &str) -> Result<LexedFile, LexError> {
    lex_str(source)
}

/// Lex UTF-8 source bytes. Invalid UTF-8 is LEX001 with the span of the
/// first invalid sequence. A leading BOM (EF BB BF) is accepted and
/// becomes trivia, exactly as in [`lex_str`].
pub fn lex_bytes(bytes: &[u8]) -> Result<LexedFile, LexError> {
    match std::str::from_utf8(bytes) {
        Ok(s) => lex_str(s),
        Err(e) => {
            let start = e.valid_up_to();
            let bad_len = e.error_len().unwrap_or(1);
            // Rebuild a &str view of the valid prefix for line/col only.
            let prefix = std::str::from_utf8(&bytes[..start]).unwrap_or("");
            let (line, column) = line_col(prefix, start);
            Err(LexError {
                code: LexCode::InvalidUtf8,
                span: Span::new(start, (start + bad_len).min(bytes.len())),
                line,
                column,
                message: format!(
                    "invalid UTF-8 sequence ({} byte{})",
                    bad_len,
                    if bad_len == 1 { "" } else { "s" }
                ),
            })
        }
    }
}

/// Re-lex one interpolation hole body. `source` is the original file
/// text and `span` is the hole's content span (see [`StrPart::Hole`]);
/// returned token spans are offset into `source`. The hole text itself
/// is lexed as ordinary Nova tokens (expressions); a trailing Eof token
/// (with any surrounding trivia as leading trivia) is included.
pub fn lex_fragment(source: &str, span: Span) -> Result<Vec<Token>, LexError> {
    let frag = span.text(source);
    let mut lexer = Lexer::new_fragment(frag, span.start);
    let mut tokens = Vec::new();
    while let Some(tok) = lexer.next_token()? {
        let done = tok.kind.is_eof();
        tokens.push(tok);
        if done {
            break;
        }
    }
    Ok(tokens)
}

// ---------------------------------------------------------------------------
// Tests
// ---------------------------------------------------------------------------

#[cfg(test)]
mod tests {
    use super::*;

    fn kinds(src: &str) -> Vec<TokenKind> {
        lex_str(src).unwrap().significant().iter().map(|t| t.kind.clone()).collect()
    }
    fn code_of(src: &str) -> LexCode {
        lex_str(src).unwrap_err().code
    }
    fn lossless(src: &str) {
        let f = lex_str(src).unwrap();
        assert!(f.verify_lossless(), "not lossless for {src:?}");
        assert_eq!(f.reconstruct(), src);
    }

    #[test]
    fn basic_tokens_and_lossless() {
        let src = "pub fn main() -> Result<i64, str> !{alloc} {\n    let mut x: i64 = 40 + 2;\n    Ok(x)\n}\n";
        lossless(src);
        let ks = kinds(src);
        assert_eq!(ks[0], TokenKind::Keyword(Keyword::Pub));
        assert_eq!(ks[1], TokenKind::Keyword(Keyword::Fn));
        assert!(ks.contains(&TokenKind::IntLit { base: Base::Decimal, value: 40 }));
        assert!(ks.contains(&TokenKind::Bang));
        assert!(ks.contains(&TokenKind::LBrace));
    }

    #[test]
    fn grammar_worked_example() {
        let src = "pub fn fetch_pair(ch: Chan<i64>) -> Result<i64, str> !{ThreadSpawn, Suspend, sync} {\n    scope {\n        let handle: Handle<i64> = spawn {\n            shield {\n                recv(ch)\n            }\n        };\n        let total = select {\n            recv(ch) => Ok(handle.join()),\n            _ => Err(\"timeout\"),\n        }?;\n        Ok(total)\n    }\n}\n";
        lossless(src);
        let ks = kinds(src);
        assert!(ks.contains(&TokenKind::Keyword(Keyword::Scope)));
        assert!(ks.contains(&TokenKind::Keyword(Keyword::Select)));
        assert!(ks.contains(&TokenKind::Keyword(Keyword::Shield)));
        assert!(ks.contains(&TokenKind::Question));
        assert!(ks.contains(&TokenKind::FatArrow));
    }

    #[test]
    fn bom_is_trivia_not_a_token() {
        let src = "\u{FEFF}let x = 1;";
        let f = lex_str(src).unwrap();
        assert!(f.verify_lossless());
        let first = &f.tokens[0];
        assert_eq!(first.leading_trivia[0].kind, TriviaKind::Bom);
        assert_eq!(first.leading_trivia[0].text(src), "\u{FEFF}");
        assert_eq!(first.kind, TokenKind::Keyword(Keyword::Let));
        // BOM bytes via lex_bytes behave the same.
        let f2 = lex_bytes("\u{FEFF}let x = 1;".as_bytes()).unwrap();
        assert_eq!(f2.tokens[0].leading_trivia[0].kind, TriviaKind::Bom);
        assert!(f2.verify_lossless());
    }

    #[test]
    fn trivia_comments_preserved_in_order() {
        let src = "// head\nlet /* mid */ x = 1; // tail";
        let f = lex_str(src).unwrap();
        assert!(f.verify_lossless());
        let let_tok = &f.tokens[0];
        // Line comment, then the newline that terminated it, as separate
        // trivia entries in source order.
        assert_eq!(let_tok.leading_trivia.len(), 2);
        assert_eq!(let_tok.leading_trivia[0].kind, TriviaKind::LineComment);
        assert_eq!(let_tok.leading_trivia[1].kind, TriviaKind::Whitespace);
        // trailing comment rides on the Eof token
        let eof = f.tokens.last().unwrap();
        assert!(eof.kind.is_eof());
        assert!(eof.leading_trivia.iter().any(|t| t.kind == TriviaKind::LineComment));
        let kinds: Vec<&TriviaKind> = f.tokens.iter().flat_map(|t| t.leading_trivia.iter().map(|v| &v.kind)).collect();
        assert!(kinds.contains(&&TriviaKind::BlockComment));
    }

    #[test]
    fn block_comment_does_not_nest() {
        // First */ closes, so `c` is code after the comment.
        let src = "/* a /* b */ c";
        // After the comment, `c` is an identifier.
        let f = lex_str(src).unwrap();
        assert!(f.verify_lossless());
        assert_eq!(f.significant()[0].kind, TokenKind::Ident("c".to_string()));
    }

    #[test]
    fn keywords_exact_set_and_contextual() {
        assert_eq!(Keyword::all().len(), 31);
        for kw in Keyword::all() {
            assert_eq!(keyword_of(kw.as_str()), Some(kw), "{}", kw.as_str());
            assert_eq!(kinds(kw.as_str()), vec![TokenKind::Keyword(kw)]);
        }
        // Contextual words lex as identifiers.
        for cw in ContextualKeyword::all() {
            assert_eq!(contextual_of(cw.as_str()), Some(cw), "{}", cw.as_str());
            assert_eq!(
                kinds(cw.as_str()),
                vec![TokenKind::Ident(cw.as_str().to_string())],
                "{}",
                cw.as_str()
            );
            assert_eq!(keyword_of(cw.as_str()), None);
        }
        // Banned-construct spellings and other lookalikes are plain idents.
        for w in ["try", "catch", "throw", "class", "new", "loop", "isize", "usize", "finally", "whereabouts"] {
            assert_eq!(contextual_of(w), None, "{w}");
            assert_eq!(kinds(w), vec![TokenKind::Ident(w.to_string())], "{w}");
        }
    }

    #[test]
    fn punctuators() {
        let src = "-> => :: .. ..= == != <= >= && || << += -= *= /= %= | & ^ < > = + - * / % ! ? . , ; : @ ( ) [ ] { }";
        lossless(src);
        let ks = kinds(src);
        let expect = [
            TokenKind::Arrow, TokenKind::FatArrow, TokenKind::DoubleColon, TokenKind::DotDot,
            TokenKind::DotDotEq, TokenKind::EqEq, TokenKind::NotEq, TokenKind::LtEq,
            TokenKind::GtEq, TokenKind::AndAnd, TokenKind::OrOr, TokenKind::Shl,
            TokenKind::PlusEq, TokenKind::MinusEq, TokenKind::StarEq, TokenKind::SlashEq,
            TokenKind::PercentEq, TokenKind::Pipe, TokenKind::Amp, TokenKind::Caret,
            TokenKind::Lt, TokenKind::Gt, TokenKind::Eq, TokenKind::Plus, TokenKind::Minus,
            TokenKind::Star, TokenKind::Slash, TokenKind::Percent, TokenKind::Bang,
            TokenKind::Question, TokenKind::Dot, TokenKind::Comma, TokenKind::Semi,
            TokenKind::Colon, TokenKind::At, TokenKind::LParen, TokenKind::RParen,
            TokenKind::LBracket, TokenKind::RBracket, TokenKind::LBrace, TokenKind::RBrace,
        ];
        assert_eq!(ks.as_slice(), expect.as_slice());
    }

    #[test]
    fn gt_gt_split_default_and_single_mode() {
        let src = "Vec<Vec<i64>>";
        let ks = kinds(src);
        assert_eq!(ks[ks.len() - 2..], [TokenKind::Gt, TokenKind::Gt]);
        let cfg = LexerConfig { split_gt_gt: false };
        let f = lex_with_config(src, cfg).unwrap();
        assert!(f.verify_lossless());
        let ks2: Vec<TokenKind> = f.significant().iter().map(|t| t.kind.clone()).collect();
        assert_eq!(ks2[ks2.len() - 1], TokenKind::Shr);
        // `>=` still one token in split mode.
        assert_eq!(kinds("a >= b")[1], TokenKind::GtEq);
    }

    #[test]
    fn numbers_valid() {
        assert_eq!(kinds("0"), vec![TokenKind::IntLit { base: Base::Decimal, value: 0 }]);
        assert_eq!(kinds("01"), vec![TokenKind::IntLit { base: Base::Decimal, value: 1 }]);
        assert_eq!(kinds("1_000"), vec![TokenKind::IntLit { base: Base::Decimal, value: 1000 }]);
        assert_eq!(kinds("0xFF_FF"), vec![TokenKind::IntLit { base: Base::Hex, value: 0xFFFF }]);
        assert_eq!(kinds("0o777"), vec![TokenKind::IntLit { base: Base::Octal, value: 0o777 }]);
        assert_eq!(kinds("0b1010"), vec![TokenKind::IntLit { base: Base::Binary, value: 10 }]);
        assert_eq!(kinds("0.3"), vec![TokenKind::FloatLit { value: 0.3 }]);
        assert_eq!(kinds("1.5e-3"), vec![TokenKind::FloatLit { value: 0.0015 }]);
        assert_eq!(kinds("1_0.5e1_0"), vec![TokenKind::FloatLit { value: 10.5e10 }]);
        // ranges and field access are not floats
        assert_eq!(
            kinds("1..3"),
            vec![
                TokenKind::IntLit { base: Base::Decimal, value: 1 },
                TokenKind::DotDot,
                TokenKind::IntLit { base: Base::Decimal, value: 3 },
            ]
        );
        assert_eq!(kinds("1.foo")[1], TokenKind::Dot);
        lossless("let x = 0xDEAD_BEEF + 1_000_000 + 2.5e+10;");
    }

    #[test]
    fn strings_chars_bytes() {
        assert_eq!(
            kinds(r#""a\n\x41\u{42}""#),
            vec![TokenKind::StrLit { parts: vec![StrPart::Text("a\nAB".to_string())] }]
        );
        assert_eq!(kinds("'a'"), vec![TokenKind::CharLit { value: 'a' }]);
        assert_eq!(kinds(r"'\n'"), vec![TokenKind::CharLit { value: '\n' }]);
        assert_eq!(kinds(r"'\u{1F600}'"), vec![TokenKind::CharLit { value: '\u{1F600}' }]);
        assert_eq!(kinds("'é'"), vec![TokenKind::CharLit { value: 'é' }]);
        assert_eq!(kinds(r#"b"hi\xFF""#), vec![TokenKind::ByteStrLit { bytes: vec![b'h', b'i', 0xFF] }]);
        // byte strings do not interpolate
        assert_eq!(
            kinds(r#"b"{x}""#),
            vec![TokenKind::ByteStrLit { bytes: b"{x}".to_vec() }]
        );
        // plain identifier b is not a byte-string prefix
        assert_eq!(kinds("b")[0], TokenKind::Ident("b".to_string()));
    }

    #[test]
    fn interpolation_parts_and_fragment() {
        // The nested string writes its literal brace as }} (TX-INTERP).
        let src = r#""hello {name}, {{ok}} {f("}}")} end""#;
        let f = lex_str(src).unwrap();
        assert!(f.verify_lossless());
        let TokenKind::StrLit { parts } = &f.significant()[0].kind else { panic!("not a string") };
        assert_eq!(parts.len(), 5, "{parts:?}");
        assert_eq!(parts[0], StrPart::Text("hello ".to_string()));
        assert_eq!(parts[2], StrPart::Text(", {ok} ".to_string()));
        assert_eq!(parts[4], StrPart::Text(" end".to_string()));
        let (hspan, htext) = match (&parts[1], &parts[3]) {
            (StrPart::Hole { span: s1, text: t1 }, StrPart::Hole { span: s2, text: t2 }) => {
                assert_eq!(t1, "name");
                assert_eq!(t2, r#"f("}}")"#);
                assert_eq!(s2.text(src), t2);
                (*s1, t1.clone())
            }
            other => panic!("expected holes, got {other:?}"),
        };
        let _ = htext;
        // fragment re-lex: spans offset into the original source
        let toks = lex_fragment(src, hspan).unwrap();
        assert_eq!(toks[0].kind, TokenKind::Ident("name".to_string()));
        assert_eq!(toks[0].span.text(src), "name");
        assert!(toks.last().unwrap().kind.is_eof());
    }

    #[test]
    fn unicode_identifiers() {
        assert_eq!(kinds("café")[0], TokenKind::Ident("café".to_string()));
        assert_eq!(kinds("_x1")[0], TokenKind::Ident("_x1".to_string()));
        assert_eq!(kinds("_")[0], TokenKind::Ident("_".to_string()));
        lossless("let café = \"héllo\";");
    }

    // --- one test per diagnostic code -------------------------------------

    #[test]
    fn lex001_invalid_utf8() {
        let e = lex_bytes(&[b'l', b'e', b't', b' ', 0xFF, 0xFE]).unwrap_err();
        assert_eq!(e.code, LexCode::InvalidUtf8);
        assert_eq!(e.code_str(), "LEX001");
        assert_eq!(e.span.start, 4);
    }

    #[test]
    fn lex002_illegal_character() {
        assert_eq!(code_of("let x = #;"), LexCode::IllegalCharacter);
        assert_eq!(code_of("a $ b"), LexCode::IllegalCharacter);
        assert_eq!(code_of("a ~ b"), LexCode::IllegalCharacter);
        assert_eq!(code_of("let x = 1;\u{01}"), LexCode::IllegalCharacter);
        assert_eq!(code_of("let\u{FEFF}x"), LexCode::IllegalCharacter);
        assert_eq!(code_of("a\\b"), LexCode::IllegalCharacter);
    }

    #[test]
    fn lex003_identifier_too_long() {
        let ok = "a".repeat(255);
        assert!(lex_str(&ok).is_ok());
        let bad = "a".repeat(256);
        assert_eq!(code_of(&bad), LexCode::IdentifierTooLong);
        // 255 *bytes*, not scalars: 128 × 'é' = 256 bytes.
        let bad2 = "é".repeat(128);
        assert_eq!(code_of(&bad2), LexCode::IdentifierTooLong);
    }

    #[test]
    fn lex004_identifier_not_nfc() {
        // e + combining acute U+0301 composes to é — not NFC as written.
        assert_eq!(code_of("let e\u{0301} = 1;"), LexCode::IdentifierNotNfc);
        // The precomposed spelling is fine.
        assert!(lex_str("let \u{00E9} = 1;").is_ok());
        assert_eq!(nfc("e\u{0301}"), "\u{00E9}");
        assert!(is_nfc("\u{00E9}"));
        assert!(!is_nfc("e\u{0301}"));
    }

    #[test]
    fn lex005_unterminated_string_and_holes() {
        assert_eq!(code_of("\"abc"), LexCode::UnterminatedString);
        assert_eq!(code_of("b\"abc"), LexCode::UnterminatedString);
        assert_eq!(code_of("b\"ab\ncd\""), LexCode::UnterminatedString);
        assert_eq!(code_of("\"a}b\""), LexCode::UnterminatedString); // lone }
        assert_eq!(code_of("\"{}\""), LexCode::UnterminatedString); // empty hole
        assert_eq!(code_of("\"{ }\""), LexCode::UnterminatedString); // blank hole
        assert_eq!(code_of("\"{x\""), LexCode::UnterminatedString); // EOF in hole
    }

    #[test]
    fn lex006_invalid_escape() {
        assert_eq!(code_of(r#""\q""#), LexCode::InvalidEscape);
        assert_eq!(code_of(r#""\x1""#), LexCode::InvalidEscape);
        assert_eq!(code_of(r#""\xZZ""#), LexCode::InvalidEscape);
        assert_eq!(code_of(r#""\u12""#), LexCode::InvalidEscape);
        assert_eq!(code_of(r"'\''"), LexCode::InvalidEscape); // \' not in the grammar's escape set
        assert_eq!(code_of(r#""\"#), LexCode::InvalidEscape); // backslash then EOF
    }

    #[test]
    fn lex007_invalid_unicode_escape() {
        assert_eq!(code_of(r#""\u{D800}""#), LexCode::InvalidUnicodeEscape);
        assert_eq!(code_of(r#""\u{DFFF}""#), LexCode::InvalidUnicodeEscape);
        assert_eq!(code_of(r#""\u{110000}""#), LexCode::InvalidUnicodeEscape);
        assert_eq!(code_of(r#""\u{}""#), LexCode::InvalidUnicodeEscape);
        assert_eq!(code_of(r#""\u{1234567}""#), LexCode::InvalidUnicodeEscape); // 7 digits
        // Inside a char literal the same bad scalar is still LEX007
        // (escape errors take precedence over char-literal shape errors).
        assert_eq!(code_of(r"'\u{D800}'"), LexCode::InvalidUnicodeEscape);
        assert!(lex_str(r"'\u{10FFFF}'").is_ok());
    }

    #[test]
    fn lex008_invalid_char_literal() {
        assert_eq!(code_of("''"), LexCode::InvalidCharLiteral);
        assert_eq!(code_of("'ab'"), LexCode::InvalidCharLiteral);
        assert_eq!(code_of("'a"), LexCode::InvalidCharLiteral);
        assert_eq!(code_of("'"), LexCode::InvalidCharLiteral);
        assert_eq!(code_of("'a\n'"), LexCode::InvalidCharLiteral);
        assert!(lex_str(r"'\u{10FFFF}'").is_ok());
    }

    #[test]
    fn lex009_invalid_byte_literal() {
        assert_eq!(code_of("b\"é\""), LexCode::InvalidByteLiteral);
        assert_eq!(code_of(r#"b"\u{1F600}""#), LexCode::InvalidByteLiteral);
        assert!(lex_str(r#"b"\xFF""#).is_ok());
    }

    #[test]
    fn lex010_invalid_numeric() {
        assert_eq!(code_of("0x"), LexCode::InvalidNumericLiteral);
        assert_eq!(code_of("0x_FF"), LexCode::InvalidNumericLiteral);
        assert_eq!(code_of("0XFF"), LexCode::InvalidNumericLiteral);
        assert_eq!(code_of("0B101"), LexCode::InvalidNumericLiteral);
        assert_eq!(code_of("0b102"), LexCode::InvalidNumericLiteral);
        assert_eq!(code_of("0o8"), LexCode::InvalidNumericLiteral);
        assert_eq!(code_of("1__000"), LexCode::InvalidNumericLiteral);
        assert_eq!(code_of("1_"), LexCode::InvalidNumericLiteral);
        assert_eq!(code_of("1_.5"), LexCode::InvalidNumericLiteral);
        assert_eq!(code_of("1.5e"), LexCode::InvalidNumericLiteral);
        assert_eq!(code_of("1.5e+"), LexCode::InvalidNumericLiteral);
    }

    #[test]
    fn lex011_suffix_literals_forbidden() {
        assert_eq!(code_of("255u8"), LexCode::SuffixLiteral);
        assert_eq!(code_of("1i64"), LexCode::SuffixLiteral);
        assert_eq!(code_of("1.0f32"), LexCode::SuffixLiteral);
        assert_eq!(code_of("0xFFi64"), LexCode::SuffixLiteral);
        assert_eq!(code_of("0b101u8"), LexCode::SuffixLiteral);
        // No fraction -> not a float; `e5` is an adjacent identifier (suffix form).
        assert_eq!(code_of("1e5"), LexCode::SuffixLiteral);
        let e = lex_str("255u8").unwrap_err();
        assert_eq!(e.span, Span::new(0, 5));
    }

    #[test]
    fn lex012_numeric_overflow() {
        // 2^128 > u128::MAX
        assert_eq!(code_of("340282366920938463463374607431768211456"), LexCode::NumericOverflow);
        assert!(lex_str("340282366920938463463374607431768211455").is_ok());
        assert_eq!(kinds("340282366920938463463374607431768211455")[0], TokenKind::IntLit { base: Base::Decimal, value: u128::MAX });
        assert_eq!(code_of("1.0e400"), LexCode::NumericOverflow);
        assert!(lex_str("1.0e300").is_ok());
    }

    #[test]
    fn lex013_unterminated_block_comment() {
        assert_eq!(code_of("/* abc"), LexCode::UnterminatedBlockComment);
        assert_eq!(code_of("let x = 1; /* tail"), LexCode::UnterminatedBlockComment);
        assert!(lex_str("/* abc */ let x = 1;").is_ok());
    }

    #[test]
    fn all_codes_documented_and_distinct() {
        let mut strs: Vec<&str> = LexCode::all().iter().map(|c| c.as_str()).collect();
        strs.sort();
        // LEX001..LEX013, each exactly once.
        let expect: Vec<String> = (1..=13).map(|i| format!("LEX{i:03}")).collect();
        let got: Vec<String> = strs.iter().map(|s| s.to_string()).collect();
        assert_eq!(got, expect);
    }

    #[test]
    fn iterator_matches_batch() {
        let src = "fn f() { let s = \"{x + 'y'}\"; }";
        let mut lx = Lexer::new(src);
        let mut toks = Vec::new();
        while let Some(t) = lx.next_token().unwrap() {
            let done = t.kind.is_eof();
            toks.push(t);
            if done {
                break;
            }
        }
        let batched = lex_str(src).unwrap();
        assert_eq!(toks, batched.tokens);
        // Iterator-for-Lexer form yields the same prefix successfully.
        let mut lx2 = Lexer::new(src);
        assert!(lx2.by_ref().take_while(|r| r.is_ok()).count() == toks.len());
    }

    #[test]
    fn crlf_and_tabs_lossless() {
        lossless("let x = 1;\r\n\tlet y = 2; // done\r\n");
        lossless("");
        lossless("   \n\t  ");
        lossless("// only a comment");
        lossless("/* only\na block */");
    }

    #[test]
    fn error_positions() {
        let e = lex_str("let x = 1;\nlet y = #;").unwrap_err();
        assert_eq!(e.code, LexCode::IllegalCharacter);
        assert_eq!(e.line, 2);
        assert_eq!(e.column, 9);
        let shown = e.to_string();
        assert!(shown.starts_with("LEX002:"), "{shown}");
        assert!(shown.contains("2:9"), "{shown}");
    }
}

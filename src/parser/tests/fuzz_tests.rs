//! Fuzz-style robustness tests for [`nova_parser::parse`].
//!
//! Deterministic, seeded fuzzing (no external crates, no `cargo-fuzz`):
//!
//! - seeded random **token soups** (vocabulary of keywords, idents,
//!   literals, punctuation, partial/invalid lexemes and Unicode
//!   fragments), sometimes wrapped in a declaration prefix and/or a
//!   closing suffix so statement/expression paths are exercised too;
//! - seeded random **char soups** from a curated pool (ASCII punct,
//!   control chars, BOM, emoji, Unicode-17 identifiers, combining
//!   marks) to stress the lexer;
//! - **truncated prefixes** of every `.nova` corpus file under
//!   `conformance/legal/`, `stdlib/` and `examples/` (found via
//!   `CARGO_MANIFEST_DIR`), cut at many byte offsets that are always
//!   char boundaries (every 7th char boundary plus seeded random
//!   boundaries, always including 0 and the full length);
//! - exhaustive tiny inputs (all singles/pairs of a small vocabulary,
//!   joined with and without a separator) for EOF/peek edge cases.
//!
//! The invariant under test is robustness, not acceptance: for every
//! generated input the parser must return `Ok`/`Err` and must never
//! panic, a returned `Err` must carry a non-empty code, a line >= 1
//! and an in-bounds, char-boundary span, and whenever a CST is
//! available (`Ok`) the lossless round-trip must hold:
//! `reconstruct() == src`. `catch_unwind` is used only to attach the
//! offending (seed, case, source) to the failure message; a panic
//! still fails the test.
//!
//! Everything is driven by the fixed [`SEED`] below via a tiny
//! xorshift64* PRNG implemented in this file, so runs are exactly
//! reproducible on any platform. Change the seed to explore other
//! soups. Case counts are printed (`--nocapture`) and asserted
//! non-vacuous (some `Ok` and some `Err` in each test).

use nova_parser::parse;
use std::panic::{catch_unwind, AssertUnwindSafe};
use std::path::PathBuf;

/// Fixed fuzz seed: ASCII "NovaFuzz" = 0x4E6F7661_46555A5A.
const SEED: u64 = 0x4E6F_7661_4655_5A5A;

const SOUP_CASES: usize = 2_500;
const CHAR_SOUP_CASES: usize = 1_000;
const RANDOM_PREFIXES_PER_FILE: usize = 16;
const PREFIX_STRIDE_CHARS: usize = 7;

// ---------------------------------------------------------------- PRNG

/// xorshift64* PRNG. Small, dependency-free, fully deterministic for a
/// given seed (wrapping u64 arithmetic only).
struct Rng(u64);

impl Rng {
    fn new(seed: u64) -> Self {
        // Zero is a fixed point of xorshift; never allow it.
        Self(if seed == 0 {
            0x9E37_79B9_7F4A_7C15
        } else {
            seed
        })
    }

    fn next_u64(&mut self) -> u64 {
        let mut x = self.0;
        x ^= x >> 12;
        x ^= x << 25;
        x ^= x >> 27;
        self.0 = x;
        x.wrapping_mul(0x2545_F491_4F6C_DD1D)
    }

    /// Uniform-enough value in `0..n` (modulo bias is irrelevant here).
    fn below(&mut self, n: usize) -> usize {
        assert!(n > 0, "below(0)");
        (self.next_u64() % n as u64) as usize
    }

    fn pick<'a, T>(&mut self, xs: &'a [T]) -> &'a T {
        &xs[self.below(xs.len())]
    }
}

// ------------------------------------------------------------- checking

#[derive(Default)]
struct Counts {
    total: usize,
    ok: usize,
    err: usize,
}

/// Parse `src` asserting: no panic, sane error shape on `Err`, and
/// lossless round-trip whenever a CST is available (`Ok`).
fn check_no_panic(src: &str, label: &str, counts: &mut Counts) {
    counts.total += 1;
    let outcome = catch_unwind(AssertUnwindSafe(|| parse(src)));
    let file = match outcome {
        Ok(Ok(f)) => {
            counts.ok += 1;
            f
        }
        Ok(Err(e)) => {
            counts.err += 1;
            assert!(
                !e.code.is_empty(),
                "error must carry a code (label={label}, src={src:?}): {e}"
            );
            assert!(
                e.line >= 1,
                "error must carry a 1-based line (label={label}, src={src:?}): {e}"
            );
            assert!(
                e.span.start <= e.span.end
                    && e.span.end <= src.len()
                    && src.is_char_boundary(e.span.start)
                    && src.is_char_boundary(e.span.end),
                "error span must be in-bounds and on char boundaries \
                 (label={label}, src={src:?}): {e:?}"
            );
            return;
        }
        Err(_) => panic!("parser panicked (seed={SEED:#x}, label={label}, src={src:?})"),
    };
    assert_eq!(
        file.reconstruct(),
        src,
        "lossless round-trip failed (seed={SEED:#x}, label={label}, src={src:?})"
    );
}

fn assert_non_vacuous(counts: &Counts, what: &str) {
    assert!(counts.total > 0, "{what}: no cases ran");
    assert!(counts.ok > 0, "{what}: no Ok case exercised round-trip");
    assert!(counts.err > 0, "{what}: no Err case exercised");
}

// ---------------------------------------------------------- token soups

/// Complete and partial lexemes alike: keywords, identifiers, types,
/// literals, operators, comments, unterminated fragments, and
/// non-ASCII / invalid-identifier chars.
const VOCAB: &[&str] = &[
    // declarations & keywords
    "fn",
    "pub",
    "struct",
    "enum",
    "trait",
    "impl",
    "mod",
    "type",
    "const",
    "let",
    "mut",
    "return",
    "if",
    "else",
    "while",
    "for",
    "in",
    "match",
    "when",
    "where",
    "as",
    "as?",
    "as!",
    "self",
    "Self",
    "fail",
    "scope",
    "spawn",
    "shield",
    "select",
    "recv",
    "dyn",
    "is",
    // identifiers & types
    "f",
    "x",
    "y",
    "foo",
    "handle",
    "Vec",
    "Handle",
    "Chan",
    "Result",
    "Option",
    "i64",
    "str",
    "Bool",
    "str",
    "T",
    "Shape",
    "_",
    // literals
    "0",
    "1",
    "42",
    "1_000",
    "0xFF",
    "3.14",
    "\"hi\"",
    "\"\"",
    "\"a\\nb\"",
    // punctuation & operators
    "(",
    ")",
    "{",
    "}",
    "[",
    "]",
    "<",
    ">",
    ">>",
    "<<",
    "->",
    "=>",
    "..",
    "..=",
    "::",
    ",",
    ";",
    ":",
    ".",
    "?",
    "!",
    "!{}",
    "+",
    "-",
    "*",
    "/",
    "%",
    "==",
    "!=",
    "<=",
    ">=",
    "&&",
    "||",
    "&",
    "|",
    "^",
    "=",
    "+=",
    "-=",
    "@",
    "#",
    "$",
    "...",
    // comments, fragments, non-ASCII
    "//c\n",
    "/*x*/",
    "/*",
    "\"unterminated",
    "'",
    "\\",
    "`",
    "~",
    "\u{1F600}",
    "\u{1E6C0}",
    "\u{4E2D}",
    "\u{00E9}",
    "\u{0301}",
    "\u{00B2}",
    "\u{FEFF}",
    "\t",
    "\r\n",
];

const SEPS: &[&str] = &["", " ", "\n", "  ", "\t", "\r\n"];

/// Declaration prefixes: soups inside a body exercise statement and
/// expression parsing, not just top-level dispatch.
const WRAPPERS: &[&str] = &[
    "fn f() { ",
    "fn f() -> i64 { ",
    "fn f(x: i64) -> i64 { match x { ",
    "pub fn f<T>(x: T) -> T { ",
    "struct S { ",
    "trait T { ",
    "impl T for S { ",
    "mod m { ",
    "pub fn f(ch: Chan<i64>) -> Result<i64, str> !{sync} { ",
];

const CLOSERS: &[&str] = &["", "}", "}}", "}}}", ");", ";\n}", ")"];

fn token_soup(rng: &mut Rng) -> String {
    let n = 1 + rng.below(40); // 1..=40 tokens: deep enough, stack-safe
    let mut s = String::new();
    if rng.below(3) == 0 {
        s.push_str(rng.pick(WRAPPERS));
    }
    for _ in 0..n {
        s.push_str(rng.pick(SEPS));
        s.push_str(rng.pick(VOCAB));
    }
    if rng.below(3) == 0 {
        s.push_str(rng.pick(CLOSERS));
    }
    if rng.below(8) == 0 {
        s.push('\n');
    }
    s
}

/// Known-valid programs fed through the same check, guaranteeing the
/// `Ok` round-trip path is exercised even if random soups rarely parse.
const KNOWN_VALID: &[&str] = &[
    "",
    "\n",
    "// only a comment\n",
    "\u{FEFF}fn f() {}\n",
    "fn f() {}\n",
    "fn f() -> i64 {\n    let mut x: i64 = 1;\n    x += 2;\n    x\n}\n",
    "pub trait T { fn m(&self) -> i64; }\n",
    "fn f() -> i64 { let \u{1E6C0} = 41; \u{1E6C0} + 1 }\n",
];

#[test]
fn fuzz_token_soups_never_panic_and_roundtrip() {
    let mut counts = Counts::default();
    for (i, src) in KNOWN_VALID.iter().enumerate() {
        check_no_panic(src, &format!("known-valid#{i}"), &mut counts);
    }
    let mut rng = Rng::new(SEED);
    for case in 0..SOUP_CASES {
        let src = token_soup(&mut rng);
        check_no_panic(&src, &format!("token-soup#{case}"), &mut counts);
    }
    assert_eq!(counts.total, KNOWN_VALID.len() + SOUP_CASES);
    assert_non_vacuous(&counts, "token soups");
    eprintln!(
        "fuzz token soups: {} cases ({} ok, {} err)",
        counts.total, counts.ok, counts.err
    );
}

// ----------------------------------------------------------- char soups

const CHAR_POOL: &[char] = &[
    'a',
    'Z',
    '0',
    '_',
    ' ',
    '\n',
    '\t',
    '\r',
    '{',
    '}',
    '(',
    ')',
    '[',
    ']',
    '<',
    '>',
    ';',
    ',',
    ':',
    '.',
    '?',
    '!',
    '+',
    '-',
    '*',
    '/',
    '%',
    '=',
    '&',
    '|',
    '^',
    '"',
    '\'',
    '\\',
    '`',
    '#',
    '$',
    '@',
    '~',
    '\0',
    '\u{FEFF}',
    '\u{1F600}',
    '\u{1E6C0}',
    '\u{0301}',
    '\u{00B2}',
    '\u{00E9}',
    '\u{4E2D}',
];

#[test]
fn fuzz_char_soups_never_panic_and_roundtrip() {
    let mut counts = Counts::default();
    let mut rng = Rng::new(SEED ^ 0xC0FF_EE0D);
    for case in 0..CHAR_SOUP_CASES {
        let n = rng.below(97); // 0..=96 chars
        let mut src = String::with_capacity(n);
        for _ in 0..n {
            src.push(*rng.pick(CHAR_POOL));
        }
        check_no_panic(&src, &format!("char-soup#{case}"), &mut counts);
    }
    assert_eq!(counts.total, CHAR_SOUP_CASES);
    assert_non_vacuous(&counts, "char soups");
    eprintln!(
        "fuzz char soups: {} cases ({} ok, {} err)",
        counts.total, counts.ok, counts.err
    );
}

// ------------------------------------------------------- truncated corpus

fn collect_nova(dir: &std::path::Path, out: &mut Vec<PathBuf>) {
    let Ok(rd) = std::fs::read_dir(dir) else {
        return;
    };
    for entry in rd.flatten() {
        let path = entry.path();
        if path.is_dir() {
            collect_nova(&path, out);
        } else if path.extension().is_some_and(|e| e == "nova") {
            out.push(path);
        }
    }
}

/// Every `.nova` file in the valid corpus: `conformance/legal/`,
/// `stdlib/` and `examples/` (recursive), relative to this crate
/// (`src/parser` -> repo root), sorted and de-duplicated.
fn corpus_files() -> Vec<PathBuf> {
    let root = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../..");
    let mut files = Vec::new();
    for sub in ["conformance/legal", "stdlib", "examples"] {
        collect_nova(&root.join(sub), &mut files);
    }
    files.sort();
    files.dedup();
    files
}

#[test]
fn fuzz_truncated_corpus_prefixes_never_panic_and_roundtrip() {
    let files = corpus_files();
    assert!(
        files.len() >= 20,
        "corpus discovery must find the .nova corpus (>=20 files), \
         found {} under {}",
        files.len(),
        PathBuf::from(env!("CARGO_MANIFEST_DIR"))
            .join("../..")
            .display()
    );

    let mut counts = Counts::default();
    for (file_idx, path) in files.iter().enumerate() {
        let src = std::fs::read_to_string(path)
            .unwrap_or_else(|e| panic!("read corpus {}: {e}", path.display()));
        // Byte offsets that are char boundaries (plus the full length).
        let mut boundaries: Vec<usize> = src.char_indices().map(|(b, _)| b).collect();
        boundaries.push(src.len());

        let mut offsets: Vec<usize> = boundaries
            .iter()
            .copied()
            .enumerate()
            .filter_map(|(char_idx, b)| (char_idx % PREFIX_STRIDE_CHARS == 0).then_some(b))
            .collect();
        if offsets.last() != Some(&src.len()) {
            offsets.push(src.len());
        }
        // Plus seeded irregular offsets, independently seeded per file.
        let mut rng =
            Rng::new(SEED ^ 0x5052_4553 ^ (file_idx as u64).wrapping_mul(0x9E37_79B9_7F4A_7C15));
        for _ in 0..RANDOM_PREFIXES_PER_FILE {
            offsets.push(boundaries[rng.below(boundaries.len())]);
        }
        offsets.sort_unstable();
        offsets.dedup();

        for (n, off) in offsets.iter().enumerate() {
            let prefix = &src[..*off]; // char boundary by construction
            check_no_panic(
                prefix,
                &format!("{} prefix#{n} byte {off}", path.display()),
                &mut counts,
            );
        }
    }
    assert!(
        counts.total >= 1_000,
        "prefix corpus must be substantial, got {} cases",
        counts.total
    );
    assert_non_vacuous(&counts, "truncated corpus prefixes");
    eprintln!(
        "fuzz truncated corpus prefixes: {} cases ({} ok, {} err) from {} files",
        counts.total,
        counts.ok,
        counts.err,
        files.len()
    );
}

// ------------------------------------------------------------ tiny inputs

const SMALL: &[&str] = &[
    "fn",
    "x",
    "1",
    "{",
    "}",
    "(",
    ")",
    ";",
    "\"s\"",
    "\u{1F600}",
    "//c\n",
    "/*",
    "*",
    "->",
    "let",
];

#[test]
fn fuzz_tiny_inputs_never_panic_and_roundtrip() {
    let mut counts = Counts::default();
    check_no_panic("", "tiny#empty", &mut counts);
    for (i, a) in SMALL.iter().enumerate() {
        check_no_panic(a, &format!("tiny#single{i}"), &mut counts);
        for (j, b) in SMALL.iter().enumerate() {
            for sep in ["", " "] {
                let src = format!("{a}{sep}{b}");
                check_no_panic(&src, &format!("tiny#pair{i},{j} sep={sep:?}"), &mut counts);
            }
        }
    }
    // 1 + 15 singles + 15*15 pairs * 2 separators = 466 by construction.
    assert_eq!(
        counts.total,
        1 + SMALL.len() + 2 * SMALL.len() * SMALL.len()
    );
    assert_non_vacuous(&counts, "tiny inputs");
    eprintln!(
        "fuzz tiny inputs: {} cases ({} ok, {} err)",
        counts.total, counts.ok, counts.err
    );
}

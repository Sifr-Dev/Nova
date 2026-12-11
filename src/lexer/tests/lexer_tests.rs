//! Integration tests: public API smoke tests plus a corpus sweep that
//! lexes every Nova example and every legal conformance fixture and
//! asserts the losslessness contract on each.

use nova_lexer::*;
use std::path::PathBuf;

#[test]
fn public_api_smoke() {
    let src = "pub fn main() -> Result<i64, str> !{alloc} { Ok(3) }";
    for f in [
        lex_str(src).unwrap(),
        lex(src).unwrap(),
        tokenize(src).unwrap(),
        lex_bytes(src.as_bytes()).unwrap(),
    ] {
        assert!(f.verify_lossless());
        assert_eq!(f.reconstruct(), src);
        assert_eq!(f.significant().last().unwrap().kind, TokenKind::RBrace);
    }
    // Stateful iterator reaches the same tokens.
    let mut lx = Lexer::new(src);
    let mut count = 0;
    for tok in lx.by_ref() {
        tok.unwrap();
        count += 1;
    }
    assert_eq!(count, lex_str(src).unwrap().tokens.len());
}

#[test]
fn lex_error_display_and_codes() {
    let e = lex_bytes(&[0xFF, 0x41]).unwrap_err();
    assert_eq!(e.code, LexCode::InvalidUtf8);
    assert_eq!(e.code_str(), "LEX001");
    assert!(e.to_string().starts_with("LEX001: "));
    assert_eq!(LexCode::all().len(), 13);
}

fn corpus_files(subdir: &str) -> Vec<PathBuf> {
    let root = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../..").join(subdir);
    let mut out = Vec::new();
    if let Ok(rd) = std::fs::read_dir(&root) {
        for entry in rd.flatten() {
            let p = entry.path();
            if p.extension().map(|e| e == "nova").unwrap_or(false) {
                out.push(p);
            }
        }
    }
    out.sort();
    out
}

#[test]
fn corpus_lexes_losslessly() {
    let mut checked = 0usize;
    for subdir in ["examples", "conformance/legal"] {
        for path in corpus_files(subdir) {
            let src = std::fs::read_to_string(&path)
                .unwrap_or_else(|e| panic!("read {}: {e}", path.display()));
            let f = lex_str(&src).unwrap_or_else(|e| {
                panic!("lex {} failed: {e}", path.display())
            });
            assert!(
                f.verify_lossless(),
                "{} did not round-trip losslessly",
                path.display()
            );
            assert_eq!(f.reconstruct(), src, "{}", path.display());
            checked += 1;
        }
    }
    assert!(checked >= 45, "corpus sweep found too few files: {checked}");
}

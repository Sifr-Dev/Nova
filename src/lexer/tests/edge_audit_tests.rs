//! Edge-case audit probes: prints actual lexer behaviour for candidate
//! divergences. Replaced/pinned by assertions once audited.
use nova_lexer::*;

fn show(label: &str, src: &str) {
    match lex_str(src) {
        Ok(f) => {
            let sig: Vec<String> = f.significant().iter().map(|t| format!("{:?}", t.kind)).collect();
            println!("PROBE {label}: OK lossless={} sig={sig:?}", f.verify_lossless());
        }
        Err(e) => println!("PROBE {label}: ERR {} span={:?} msg={}", e.code_str(), e.span, e.message),
    }
}

#[test]
fn probe() {
    // BOM variants
    show("bom-only", "\u{FEFF}");
    show("bom-ws", "\u{FEFF}  \n");
    show("double-bom", "\u{FEFF}\u{FEFF}x");
    show("ws-then-bom", " \u{FEFF}x");
    show("bom-in-string", "\"a\u{FEFF}b\"");
    show("bom-in-line-comment", "//\u{FEFF}\nx");
    show("bom-in-block-comment", "/*\u{FEFF}*/x");
    show("bom-before-comment", "\u{FEFF}//c\nx");
    // string parts shapes
    show("empty-string", "\"\"");
    show("hole-only", "\"{x}\"");
    show("two-holes-adjacent", "\"{x}{y}\"");
    show("empty-text-between", "\"a{x}{y}b\"");
    // holes with comments (candidate bug)
    show("hole-block-comment-brace", "\"{x /* } */ + y}\"");
    show("hole-line-comment-brace", "\"{x // }\n + y}\"");
    show("hole-block-comment-unterminated", "\"{x /* abc }\"");
    show("hole-line-comment-eof", "\"{x // abc\"");
    show("hole-normal-comment", "\"{x /* c */ + y}\"");
    show("hole-slash-star-mult", "\"{a /* b}\"");
    // holes with nested literals
    show("hole-char-brace", "\"{'}'}\"");
    show("hole-char-lbrace", "\"{'{'}\"");
    show("hole-bytestr-brace", "\"{b\"}\"}\"");
    show("hole-nested-str-brace", "\"{f(\"}\")}\"");
    show("hole-format-spec", "\"{x:spec}\"");
    show("hole-ab-bytestr", "\"{ab\"}\"}\"");
    show("hole-ident-b-then-str", "\"{b}\"");
    // depth
    let mut deep = String::from("\"");
    for _ in 0..200 { deep.push_str("{\""); }
    deep.push('x');
    for _ in 0..200 { deep.push_str("\"}"); }
    deep.push('"');
    show("deep-nested-holes-200", &deep);
    // numbers
    for s in ["0xG", "0x", "0b2", "0o8", "1.foo", "1..3", "1.5e-3", "1_000.5", "1.0e-400", "00xFF", "1_0x", "0x_FF", "1._5", "1.5_", "1.5e5x", "0XFF", "1e5", "1.5E5", "0b101u8", "123\u{0301}"] {
        show(&format!("num {s:?}"), s);
    }
    // chars
    for s in [r"'\u{27}'", r"'\''", "'\"'", "'\\''", r"'\x41'", "'e\u{0301}'", "'\u{01}'", "'\u{7F}'"] {
        show(&format!("char {s:?}"), s);
    }
    // strings controls
    show("str-raw-tab", "\"a\tb\"");
    show("str-raw-crlf", "\"a\r\nb\"");
    show("str-raw-del", "\"a\u{7F}b\"");
    show("str-raw-nul-word", "\"a\u{0}b\"");
    show("str-esc-nul", r#""a\0b""#);
    show("str-u0", r#""\u{0}""#);
    show("str-x414", r#""\x414""#);
    // byte strings
    show("byte-raw-tab", "b\"a\tb\"");
    show("byte-del-escape", r#"b"\x7F""#);
    show("byte-raw-del", "b\"a\u{7F}b\"");
    show("byte-uFF", r#"b"\u{FF}""#);
    show("byte-u100", r#"b"\u{100}""#);
    // whitespace oddities between tokens
    show("nbsp-between", "let\u{00A0}x");
    show("vt-between", "let\u{000B}x");
    show("ff-between", "let\u{000C}x");
    show("u2028-between", "let\u{2028}x");
    show("nel-between", "let\u{0085}x");
    show("u2003-between", "let\u{2003}x");
    // operators
    for s in ["a>>=b", "a>>b", "a>=b", "a...b", "a..=b", "a---b", "a->b"] {
        show(&format!("op {s:?}"), s);
    }
    // comments
    show("block-comment-slash", "/*/ */x");
    show("block-comment-empty", "/**/x");
    show("block-comment-slashonly", "/*/");
    show("line-comment-cr-only", "// foo\rlet x = 1;");
    show("line-comment-to-eof", "x // end");
    // identifiers
    show("ident-255-multibyte", &format!("{}a", "\u{00E9}".repeat(127)));
    show("ident-256-multibyte", &format!("{}ab", "\u{00E9}".repeat(127)));
    show("ident-256-non-nfc", &format!("{}\u{0301}", "e".repeat(255)));
    show("ident-zwj", "a\u{200D}b");
    show("ident-superscript2", "a\u{00B2}");
    show("ident-ohm", "\u{2126}");
    // invalid utf8 spans via lex_bytes
    for (label, bytes) in [
        ("utf8-truncated", vec![0x61, 0xC3]),
        ("utf8-overlong", vec![0xC0, 0xAF]),
        ("utf8-surrogate", vec![0xED, 0xA0, 0x80]),
        ("utf8-invalid-cont", vec![0x61, 0x80]),
        ("utf8-bom-only-bytes", vec![0xEF, 0xBB, 0xBF]),
    ] {
        match lex_bytes(&bytes) {
            Ok(f) => println!("PROBE {label}: OK lossless={} ntoks={}", f.verify_lossless(), f.tokens.len()),
            Err(e) => println!("PROBE {label}: ERR {} span={:?} line={} col={}", e.code_str(), e.span, e.line, e.column),
        }
    }
    // fragment with leading trivia / comments
    let src = "\"{ x /* } */ + y }\"";
    if let Ok(f) = lex_str(src) {
        if let TokenKind::StrLit { parts } = &f.significant()[0].kind {
            for p in parts { println!("PROBE frag-src part: {p:?}"); }
        }
    }
    // hole with many braces
    let many = format!("\"{{{}}}}}\"", "{".repeat(5000));
    show("hole-5000-braces", &many);
}

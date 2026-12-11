//! Lexer for the Nova minimal subset (spec/GRAMMAR.md §2).
//!
//! Whitespace and comments become `leading_trivia` on the following token
//! (trailing trivia lands on the EOF token), so `concat(trivia + text)` over
//! all tokens reproduces the source. Identifiers are strict Unicode 17.0.0
//! XID_Start/XID_Continue (generated tables in
//! [`crate::unicode17_tables`], Perl 17.0.0 UCD via
//! `tools/gen_unicode17_xid_ranges.pl`) plus the Nova leading-`_`
//! extension, capped at 255 bytes. This crate does not check NFC: Rust std
//! exposes no normalization and the CST preserves source text verbatim, so
//! a non-NFC identifier lexes here while nova-lexer rejects it (LEX004)
//! and the Python oracle folds it to NFC -- a documented divergence.
//! String interpolation holes are kept inside the string token in
//! this minimal subset; they are not sub-parsed.

use crate::cst::Span;
use crate::error::{ParseError, Result};
use crate::unicode17_tables::{XID_CONTINUE_RANGES, XID_START_RANGES};

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum TokenKind {
    Ident,
    Int,
    Float,
    Str,
    CharLit,
    ByteStr,
    // hard keywords (GRAMMAR §2.2) + `mod` (used by §3 module-decl)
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
    TypeKw,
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
    // `as?` / `as!` cast operators (dynamic.md DY-CAST/DY-GRAMMAR): lexed as
    // single tokens only when the `?`/`!` is attached to `as`.
    AsQuestion,
    AsBang,
    Scope,
    Spawn,
    Select,
    Shield,
    True,
    False,
    Mod,
    // contextual keywords recognised as tokens in this subset
    Comptime,
    Inout,
    Move,
    // punctuation / operators (GRAMMAR §2.4)
    Arrow,
    FatArrow,
    DoubleColon,
    Dot,
    DotDot,
    DotDotEq,
    Eq,
    EqEq,
    NotEq,
    Lt,
    Gt,
    LtEq,
    GtEq,
    AndAnd,
    OrOr,
    Shl,
    Shr,
    PlusEq,
    MinusEq,
    StarEq,
    SlashEq,
    PercentEq,
    Plus,
    Minus,
    Star,
    Slash,
    Percent,
    Bang,
    Question,
    Amp,
    Pipe,
    Caret,
    Tilde,
    Comma,
    Semi,
    Colon,
    At,
    Hash,
    LParen,
    RParen,
    LBracket,
    RBracket,
    LBrace,
    RBrace,
    Eof,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Token {
    pub kind: TokenKind,
    pub text: String,
    pub span: Span,
    pub line: usize,
    pub col: usize,
    pub leading_trivia: String,
}

impl Token {
    pub fn is_ident(&self, s: &str) -> bool {
        self.kind == TokenKind::Ident && self.text == s
    }
}

fn keyword(word: &str) -> Option<TokenKind> {
    Some(match word {
        "pub" => TokenKind::Pub,
        "use" => TokenKind::Use,
        "fn" => TokenKind::Fn,
        "let" => TokenKind::Let,
        "mut" => TokenKind::Mut,
        "const" => TokenKind::Const,
        "struct" => TokenKind::Struct,
        "enum" => TokenKind::Enum,
        "trait" => TokenKind::Trait,
        "impl" => TokenKind::Impl,
        "type" => TokenKind::TypeKw,
        "if" => TokenKind::If,
        "else" => TokenKind::Else,
        "while" => TokenKind::While,
        "for" => TokenKind::For,
        "in" => TokenKind::In,
        "match" => TokenKind::Match,
        "when" => TokenKind::When,
        "return" => TokenKind::Return,
        "fail" => TokenKind::Fail,
        "break" => TokenKind::Break,
        "continue" => TokenKind::Continue,
        "defer" => TokenKind::Defer,
        "where" => TokenKind::Where,
        "as" => TokenKind::As,
        "scope" => TokenKind::Scope,
        "spawn" => TokenKind::Spawn,
        "select" => TokenKind::Select,
        "shield" => TokenKind::Shield,
        "true" => TokenKind::True,
        "false" => TokenKind::False,
        "mod" => TokenKind::Mod,
        "comptime" => TokenKind::Comptime,
        "inout" => TokenKind::Inout,
        "move" => TokenKind::Move,
        _ => return None,
    })
}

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
/// (U+005F), the pre-existing Nova extension (`_x1`, the `_` pattern arm).
/// Strict XID_Start itself excludes `_`; see [`is_xid_start_strict`].
pub fn is_xid_start(c: char) -> bool {
    c == '_' || is_xid_start_strict(c)
}

/// Unicode 17.0.0 XID_Continue (DerivedCoreProperties). Note this already
/// contains `_` (U+005F), digits, and combining marks.
pub fn is_xid_continue(c: char) -> bool {
    scalar_in_ranges(XID_CONTINUE_RANGES, c as u32)
}

struct Lexer<'a> {
    src: &'a str,
    bytes: &'a [u8],
    pos: usize, // byte offset
    line: usize,
    col: usize, // in chars
}

impl<'a> Lexer<'a> {
    fn peek_char(&self) -> Option<char> {
        self.src[self.pos..].chars().next()
    }
    fn peek2(&self) -> &'a str {
        // First two *chars* (not bytes): slicing pos..pos+2 panics inside
        // a multi-byte scalar such as U+1E6C0 (4 bytes) or U+00B2 (2 bytes
        // at an odd offset). Callers only compare against the ASCII
        // two-char operators "//" / "/*", so a longer slice never matches.
        let rest = &self.src[self.pos..];
        let end: usize = rest.chars().take(2).map(|c| c.len_utf8()).sum();
        &rest[..end]
    }
    fn bump(&mut self) -> Option<char> {
        let c = self.peek_char()?;
        self.pos += c.len_utf8();
        if c == '\n' {
            self.line += 1;
            self.col = 1;
        } else {
            self.col += 1;
        }
        Some(c)
    }
    fn err(&self, msg: String, span: Span, line: usize, col: usize) -> ParseError {
        ParseError::new("SV100", msg, span, line, col)
    }
}

pub fn tokenize<'a>(source: &'a str) -> Result<Vec<Token>> {
    let mut lx = Lexer {
        src: source,
        bytes: source.as_bytes(),
        pos: 0,
        line: 1,
        col: 1,
    };
    let mut toks = Vec::new();
    let mut trivia = String::new();
    // Preserve a BOM as trivia of the first token so round-trip is lossless.
    if source.starts_with('\u{feff}') {
        trivia.push('\u{feff}');
        lx.bump();
    }
    loop {
        // trivia: whitespace + comments
        while let Some(c) = lx.peek_char() {
            if c.is_whitespace() {
                trivia.push(c);
                lx.bump();
            } else if lx.peek2() == "//" {
                while let Some(ch) = lx.peek_char() {
                    if ch == '\n' {
                        break;
                    }
                    trivia.push(ch);
                    lx.bump();
                }
            } else if lx.peek2() == "/*" {
                let (sl, sc, sp) = (lx.line, lx.col, lx.pos);
                trivia.push_str("/*");
                lx.bump();
                lx.bump();
                let mut closed = false;
                while let Some(ch) = lx.peek_char() {
                    if lx.peek2() == "*/" {
                        trivia.push_str("*/");
                        lx.bump();
                        lx.bump();
                        closed = true;
                        break;
                    }
                    trivia.push(ch);
                    lx.bump();
                }
                if !closed {
                    return Err(lx.err(
                        "unterminated block comment".into(),
                        Span {
                            start: sp,
                            end: lx.pos,
                        },
                        sl,
                        sc,
                    ));
                }
            } else {
                break;
            }
        }
        let (start, line, col) = (lx.pos, lx.line, lx.col);
        let mk = |kind: TokenKind, lx: &Lexer<'a>, trivia: &mut String| Token {
            kind,
            text: lx.src[start..lx.pos].to_string(),
            span: Span { start, end: lx.pos },
            line,
            col,
            leading_trivia: std::mem::take(trivia),
        };
        let Some(c) = lx.peek_char() else {
            toks.push(Token {
                kind: TokenKind::Eof,
                text: String::new(),
                span: Span { start, end: start },
                line,
                col,
                leading_trivia: std::mem::take(&mut trivia),
            });
            break;
        };
        // byte string b"..."
        if c == 'b' && lx.src[lx.pos + 1..].starts_with('"') {
            lx.bump(); // b
            lex_quoted(&mut lx, '"', start, line, col)?;
            toks.push(mk(TokenKind::ByteStr, &lx, &mut trivia));
            continue;
        }
        if is_xid_start(c) {
            while let Some(ch) = lx.peek_char() {
                if is_xid_continue(ch) {
                    lx.bump();
                } else {
                    break;
                }
            }
            let word = &lx.src[start..lx.pos];
            if word.len() > 255 {
                return Err(lx.err(
                    "identifier exceeds 255 bytes".to_string(),
                    Span { start, end: lx.pos },
                    line,
                    col,
                ));
            }
            // `as?`/`as!` are single cast tokens (dynamic.md DY-GRAMMAR);
            // a spaced `as ?` stays `As` + `Question`. `dyn`/`is` are
            // contextual and remain plain identifiers at this stage.
            let kind = if word == "as" && lx.peek_char() == Some('?') {
                lx.bump();
                TokenKind::AsQuestion
            } else if word == "as" && lx.peek_char() == Some('!') {
                lx.bump();
                TokenKind::AsBang
            } else {
                keyword(word).unwrap_or(TokenKind::Ident)
            };
            toks.push(mk(kind, &lx, &mut trivia));
            continue;
        }
        if c.is_ascii_digit() {
            lex_number(&mut lx, start, line, col)?;
            let text = &lx.src[start..lx.pos];
            let kind = if text.contains('.') || text.contains(['e', 'E']) && !text.starts_with("0x")
            {
                // `e` only counts for decimal floats; hex digits contain e too.
                if is_float_text(text) {
                    TokenKind::Float
                } else {
                    TokenKind::Int
                }
            } else {
                TokenKind::Int
            };
            toks.push(mk(kind, &lx, &mut trivia));
            continue;
        }
        if c == '"' {
            lex_quoted(&mut lx, '"', start, line, col)?;
            toks.push(mk(TokenKind::Str, &lx, &mut trivia));
            continue;
        }
        if c == '\'' {
            lex_quoted(&mut lx, '\'', start, line, col)?;
            toks.push(mk(TokenKind::CharLit, &lx, &mut trivia));
            continue;
        }
        // longest-match operators
        let rest = &lx.src[lx.pos..];
        let multi: &[(&str, TokenKind)] = &[
            ("..=", TokenKind::DotDotEq),
            ("->", TokenKind::Arrow),
            ("=>", TokenKind::FatArrow),
            ("::", TokenKind::DoubleColon),
            ("..", TokenKind::DotDot),
            ("==", TokenKind::EqEq),
            ("!=", TokenKind::NotEq),
            ("<=", TokenKind::LtEq),
            (">=", TokenKind::GtEq),
            ("&&", TokenKind::AndAnd),
            ("||", TokenKind::OrOr),
            ("<<", TokenKind::Shl),
            (">>", TokenKind::Shr),
            ("+=", TokenKind::PlusEq),
            ("-=", TokenKind::MinusEq),
            ("*=", TokenKind::StarEq),
            ("/=", TokenKind::SlashEq),
            ("%=", TokenKind::PercentEq),
        ];
        if let Some((s, kind)) = multi.iter().find(|(s, _)| rest.starts_with(s)) {
            for _ in 0..s.len() {
                lx.bump();
            }
            toks.push(mk(*kind, &lx, &mut trivia));
            continue;
        }
        let single = match c {
            '<' => Some(TokenKind::Lt),
            '>' => Some(TokenKind::Gt),
            '=' => Some(TokenKind::Eq),
            '+' => Some(TokenKind::Plus),
            '-' => Some(TokenKind::Minus),
            '*' => Some(TokenKind::Star),
            '/' => Some(TokenKind::Slash),
            '%' => Some(TokenKind::Percent),
            '!' => Some(TokenKind::Bang),
            '?' => Some(TokenKind::Question),
            '.' => Some(TokenKind::Dot),
            ',' => Some(TokenKind::Comma),
            ';' => Some(TokenKind::Semi),
            ':' => Some(TokenKind::Colon),
            '@' => Some(TokenKind::At),
            '#' => Some(TokenKind::Hash),
            '(' => Some(TokenKind::LParen),
            ')' => Some(TokenKind::RParen),
            '[' => Some(TokenKind::LBracket),
            ']' => Some(TokenKind::RBracket),
            '{' => Some(TokenKind::LBrace),
            '}' => Some(TokenKind::RBrace),
            '&' => Some(TokenKind::Amp),
            '|' => Some(TokenKind::Pipe),
            '^' => Some(TokenKind::Caret),
            '~' => Some(TokenKind::Tilde),
            _ => None,
        };
        match single {
            Some(kind) => {
                lx.bump();
                toks.push(mk(kind, &lx, &mut trivia));
            }
            None => {
                return Err(lx.err(
                    format!("unexpected character {c:?}"),
                    Span {
                        start,
                        end: start + c.len_utf8(),
                    },
                    line,
                    col,
                ));
            }
        }
        let _ = lx.bytes;
    }
    Ok(toks)
}

fn is_float_text(t: &str) -> bool {
    // decimal digits with '.' followed by digit, optional exponent
    let mut chars = t.chars();
    let mut seen_dot = false;
    let mut seen_exp = false;
    let mut prev_dot = false;
    for ch in chars.by_ref() {
        match ch {
            '_' => {}
            '0'..='9' => prev_dot = false,
            '.' if !seen_dot && !seen_exp => {
                seen_dot = true;
                prev_dot = true;
            }
            'e' | 'E' if !seen_exp => {
                seen_exp = true;
            }
            '+' | '-' if seen_exp => {}
            _ => return false,
        }
        let _ = prev_dot;
    }
    seen_dot || seen_exp
}

fn lex_quoted(lx: &mut Lexer, quote: char, start: usize, line: usize, col: usize) -> Result<()> {
    lx.bump(); // opening quote
    loop {
        match lx.peek_char() {
            None => {
                let what = if quote == '"' { "string" } else { "char" };
                return Err(lx.err(
                    format!("unterminated {what} literal"),
                    Span { start, end: lx.pos },
                    line,
                    col,
                ));
            }
            Some('\n') if quote == '"' => {
                return Err(lx.err(
                    "unterminated string literal".into(),
                    Span { start, end: lx.pos },
                    line,
                    col,
                ));
            }
            Some('\\') => {
                lx.bump();
                match lx.bump() {
                    None => {
                        return Err(lx.err(
                            "unterminated escape".into(),
                            Span { start, end: lx.pos },
                            line,
                            col,
                        ))
                    }
                    Some('u') => {
                        if lx.peek_char() == Some('{') {
                            lx.bump();
                            while let Some(ch) = lx.peek_char() {
                                lx.bump();
                                if ch == '}' {
                                    break;
                                }
                            }
                        }
                    }
                    Some(_) => {}
                }
            }
            Some(c) if c == quote => {
                lx.bump();
                return Ok(());
            }
            Some(_) => {
                lx.bump();
            }
        }
    }
}

fn lex_number(lx: &mut Lexer, start: usize, line: usize, col: usize) -> Result<()> {
    let bad = |lx: &Lexer| {
        lx.err(
            format!("malformed numeric literal {:?}", &lx.src[start..lx.pos]),
            Span { start, end: lx.pos },
            line,
            col,
        )
    };
    let rest = &lx.src[lx.pos..];
    if rest.starts_with("0x") || rest.starts_with("0o") || rest.starts_with("0b") {
        let valid: fn(char) -> bool = if rest.starts_with("0x") {
            |c: char| c.is_ascii_hexdigit() || c == '_'
        } else if rest.starts_with("0o") {
            |c: char| ('0'..='7').contains(&c) || c == '_'
        } else {
            |c: char| c == '0' || c == '1' || c == '_'
        };
        lx.bump();
        lx.bump();
        let dstart = lx.pos;
        while let Some(c) = lx.peek_char() {
            if valid(c) {
                lx.bump();
            } else {
                break;
            }
        }
        let digits = &lx.src[dstart..lx.pos];
        if digits.is_empty()
            || digits.starts_with('_')
            || digits.ends_with('_')
            || digits.contains("__")
        {
            return Err(bad(lx));
        }
        return Ok(());
    }
    while let Some(c) = lx.peek_char() {
        if c.is_ascii_digit() || c == '_' {
            lx.bump();
        } else {
            break;
        }
    }
    // float: '.' digit (not '..')
    if lx.peek_char() == Some('.') {
        let after = lx.src[lx.pos + 1..].chars().next();
        if after.is_some_and(|d| d.is_ascii_digit()) {
            lx.bump();
            while let Some(c) = lx.peek_char() {
                if c.is_ascii_digit() || c == '_' {
                    lx.bump();
                } else {
                    break;
                }
            }
        }
    }
    if matches!(lx.peek_char(), Some('e') | Some('E')) {
        // exponent only if digits follow (after optional sign)
        let mut look = lx.pos + 1;
        if matches!(lx.src[look..].chars().next(), Some('+') | Some('-')) {
            look += 1;
        }
        if lx.src[look..]
            .chars()
            .next()
            .is_some_and(|d| d.is_ascii_digit())
        {
            lx.bump(); // e
            if matches!(lx.peek_char(), Some('+') | Some('-')) {
                lx.bump();
            }
            while let Some(c) = lx.peek_char() {
                if c.is_ascii_digit() || c == '_' {
                    lx.bump();
                } else {
                    break;
                }
            }
        }
    }
    let text = &lx.src[start..lx.pos];
    if text.ends_with('_') || text.contains("__") {
        return Err(bad(lx));
    }
    Ok(())
}

//! Lexer for the narrowed S0 subset (see `README.md`).
//!
//! Integer literals: decimal / `0x` / `0o` / `0b`, `_` between digits
//! only, no suffixes; magnitude must fit `<= u64::MAX` (the bare
//! `2^63` case is only meaningful after unary `-` or in a `u64`
//! position, and values in `(i64::MAX, u64::MAX]` lex as `u64`
//! magnitudes that only `u64`-typed positions accept; range checks
//! happen at the parser/typing sites). String literals support
//! `\n \r \t \\ \" \' \0 \xNN` and `\u{...}` escapes and TX-INTERP
//! interpolation holes `{expr}` (`{{`/`}}` are literal braces; a lone
//! `}` and an empty hole `{}` are errors — hole sources are recorded
//! raw on the `StrInterp` token and sub-parsed by the parser). Char
//! literals `'x'` lex to a `Char` token holding one Unicode scalar
//! (escape or raw; `''`/multi-scalar are errors). Byte-string
//! literals (`b"..."`, GRAMMAR SS2.3) lex to a `ByteStr` token with
//! decoded bytes and never interpolate. Line (`//`) and non-nested
//! block (`/* */`) comments are skipped. A leading BOM is stripped.

use crate::{parse_error, CompileError, Result};

/// One segment of an interpolated string literal: literal text
/// (escapes already decoded, `{{`/`}}` collapsed) or a hole's raw
/// source (sub-parsed as an expression by the parser, TX-INTERP).
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum StrPart {
    Lit(String),
    Hole(String),
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Kind {
    Ident(String),
    Int(u64),
    Str(String),
    /// String literal containing at least one `{expr}` hole.
    StrInterp(Vec<StrPart>),
    /// `b"..."` byte-string literal (decoded bytes, no holes).
    ByteStr(Vec<u8>),
    /// `'x'` char literal (one Unicode scalar).
    Char(char),
    Fn,
    Let,
    Mut,
    If,
    Else,
    While,
    For,
    In,
    Defer,
    Return,
    Break,
    Continue,
    TrueLit,
    FalseLit,
    StructKw,
    EnumKw,
    PubKw,
    UseKw,
    AsKw,
    MatchKw,
    WhenKw,
    FailKw,
    Question,
    Pipe,
    FatArrow,
    At,
    LBracket,
    RBracket,
    Dot,
    DotDot,
    DotDotEq,
    LParen,
    RParen,
    LBrace,
    RBrace,
    Comma,
    Semi,
    Colon,
    Plus,
    Minus,
    Star,
    Slash,
    Percent,
    Eq,
    EqEq,
    Bang,
    Ne,
    Lt,
    Le,
    Gt,
    Ge,
    AndAnd,
    OrOr,
    Arrow,
    Eof,
}

#[derive(Debug, Clone, PartialEq)]
pub struct Token {
    pub kind: Kind,
    /// Char offset in the source (for diagnostics only; never
    /// incorporated into emitted bytes).
    pub pos: usize,
}

impl Kind {
    pub fn describe(&self) -> String {
        match self {
            Kind::Ident(s) => format!("identifier `{s}`"),
            Kind::Int(n) => format!("integer `{n}`"),
            Kind::Str(_) => "string literal".to_string(),
            Kind::StrInterp(_) => "interpolated string literal".to_string(),
            Kind::ByteStr(_) => "byte-string literal".to_string(),
            Kind::Char(_) => "char literal".to_string(),
            Kind::Fn => "`fn`".to_string(),
            Kind::Let => "`let`".to_string(),
            Kind::Mut => "`mut`".to_string(),
            Kind::If => "`if`".to_string(),
            Kind::Else => "`else`".to_string(),
            Kind::While => "`while`".to_string(),
            Kind::For => "`for`".to_string(),
            Kind::In => "`in`".to_string(),
            Kind::Defer => "`defer`".to_string(),
            Kind::Return => "`return`".to_string(),
            Kind::Break => "`break`".to_string(),
            Kind::Continue => "`continue`".to_string(),
            Kind::TrueLit => "`true`".to_string(),
            Kind::FalseLit => "`false`".to_string(),
            Kind::StructKw => "`struct`".to_string(),
            Kind::EnumKw => "`enum`".to_string(),
            Kind::PubKw => "`pub`".to_string(),
            Kind::UseKw => "`use`".to_string(),
            Kind::AsKw => "`as`".to_string(),
            Kind::MatchKw => "`match`".to_string(),
            Kind::WhenKw => "`when`".to_string(),
            Kind::FailKw => "`fail`".to_string(),
            Kind::Question => "`?`".to_string(),
            Kind::Pipe => "`|`".to_string(),
            Kind::FatArrow => "`=>`".to_string(),
            Kind::At => "`@`".to_string(),
            Kind::LBracket => "`[`".to_string(),
            Kind::RBracket => "`]`".to_string(),
            Kind::Dot => "`.`".to_string(),
            Kind::DotDot => "`..`".to_string(),
            Kind::DotDotEq => "`..=`".to_string(),
            Kind::LParen => "`(`".to_string(),
            Kind::RParen => "`)`".to_string(),
            Kind::LBrace => "`{`".to_string(),
            Kind::RBrace => "`}`".to_string(),
            Kind::Comma => "`,`".to_string(),
            Kind::Semi => "`;`".to_string(),
            Kind::Colon => "`:`".to_string(),
            Kind::Plus => "`+`".to_string(),
            Kind::Minus => "`-`".to_string(),
            Kind::Star => "`*`".to_string(),
            Kind::Slash => "`/`".to_string(),
            Kind::Percent => "`%`".to_string(),
            Kind::Eq => "`=`".to_string(),
            Kind::EqEq => "`==`".to_string(),
            Kind::Bang => "`!`".to_string(),
            Kind::Ne => "`!=`".to_string(),
            Kind::Lt => "`<`".to_string(),
            Kind::Le => "`<=`".to_string(),
            Kind::Gt => "`>`".to_string(),
            Kind::Ge => "`>=`".to_string(),
            Kind::AndAnd => "`&&`".to_string(),
            Kind::OrOr => "`||`".to_string(),
            Kind::Arrow => "`->`".to_string(),
            Kind::Eof => "end of input".to_string(),
        }
    }
}

const MAX_MAGNITUDE: u64 = u64::MAX;

/// Result of decoding one escape sequence (see `decode_escape`).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum EscapeOut {
    Ch(char),
    Byte(u8),
}

struct Lexer {
    chars: Vec<char>,
    i: usize,
}

impl Lexer {
    fn peek(&self) -> Option<char> {
        self.chars.get(self.i).copied()
    }
    fn peek2(&self) -> Option<char> {
        self.chars.get(self.i + 1).copied()
    }
    fn bump(&mut self) -> Option<char> {
        let c = self.peek();
        if c.is_some() {
            self.i += 1;
        }
        c
    }
    fn err(&self, msg: impl Into<String>) -> CompileError {
        parse_error(msg, self.i)
    }

    fn skip_trivia(&mut self) -> Result<()> {
        loop {
            match self.peek() {
                Some(c) if c.is_whitespace() => {
                    self.i += 1;
                }
                Some('/') if self.peek2() == Some('/') => {
                    while let Some(c) = self.peek() {
                        if c == '\n' {
                            break;
                        }
                        self.i += 1;
                    }
                }
                Some('/') if self.peek2() == Some('*') => {
                    let start = self.i;
                    self.i += 2;
                    let mut closed = false;
                    while let Some(c) = self.peek() {
                        if c == '*' && self.peek2() == Some('/') {
                            self.i += 2;
                            closed = true;
                            break;
                        }
                        self.i += 1;
                    }
                    if !closed {
                        return Err(parse_error("unterminated block comment", start));
                    }
                }
                _ => return Ok(()),
            }
        }
    }

    fn lex_ident(&mut self) -> Result<Token> {
        let start = self.i;
        let mut name = String::new();
        let mut bytes = 0usize;
        while let Some(c) = self.peek() {
            if c.is_alphanumeric() || c == '_' {
                bytes += c.len_utf8();
                if bytes > 255 {
                    return Err(self.err("identifier exceeds 255 bytes"));
                }
                name.push(c);
                self.i += 1;
            } else {
                break;
            }
        }
        let kind = match name.as_str() {
            "fn" => Kind::Fn,
            "let" => Kind::Let,
            "mut" => Kind::Mut,
            "if" => Kind::If,
            "else" => Kind::Else,
            "while" => Kind::While,
            "for" => Kind::For,
            "in" => Kind::In,
            "defer" => Kind::Defer,
            "return" => Kind::Return,
            "break" => Kind::Break,
            "continue" => Kind::Continue,
            "true" => Kind::TrueLit,
            "false" => Kind::FalseLit,
            "struct" => Kind::StructKw,
            "enum" => Kind::EnumKw,
            "pub" => Kind::PubKw,
            "use" => Kind::UseKw,
            "as" => Kind::AsKw,
            "match" => Kind::MatchKw,
            "when" => Kind::WhenKw,
            "fail" => Kind::FailKw,
            _ => Kind::Ident(name),
        };
        Ok(Token { kind, pos: start })
    }

    fn lex_int(&mut self) -> Result<Token> {
        let start = self.i;
        let (radix, mut value): (u64, u64) =
            if self.peek() == Some('0') && matches!(self.peek2(), Some('x' | 'o' | 'b')) {
                let radix = match self.peek2().unwrap() {
                    'x' => 16,
                    'o' => 8,
                    _ => 2,
                };
                self.i += 2;
                (radix, 0)
            } else {
                (10, 0)
            };
        let mut prev_digit = false;
        let mut any_digit = false;
        while let Some(c) = self.peek() {
            if c == '_' {
                let next_ok = self
                    .peek2()
                    .map(|n| n.to_digit(radix as u32).is_some())
                    .unwrap_or(false);
                if !prev_digit || !next_ok {
                    return Err(self.err("`_` in integer literal must be between digits"));
                }
                self.i += 1;
                prev_digit = false;
                continue;
            }
            match c.to_digit(radix as u32) {
                Some(d) => {
                    value = value
                        .checked_mul(radix)
                        .and_then(|v| v.checked_add(d as u64))
                        .ok_or_else(|| self.err("integer literal out of range"))?;
                    if value > MAX_MAGNITUDE {
                        return Err(self.err("integer literal out of range"));
                    }
                    any_digit = true;
                    prev_digit = true;
                    self.i += 1;
                }
                None => break,
            }
        }
        if !any_digit {
            return Err(self.err("invalid integer literal (no digits)"));
        }
        if let Some(c) = self.peek() {
            if c == '.' && self.peek2() != Some('.') {
                // `1..3` (slice/range) lexes as Int DotDot Int; a
                // lone `.` after digits is a float/method spelling.
                return Err(self.err(
                    "`.` after an integer literal is outside the S0 subset (floats/ranges/methods not supported)",
                ));
            }
            if c.is_alphanumeric() || c == '_' {
                return Err(self.err("invalid integer literal (suffixes are not supported)"));
            }
        }
        Ok(Token {
            kind: Kind::Int(value),
            pos: start,
        })
    }

    /// Decode one escape at the current `\`. `\xNN` yields
    /// `EscapeOut::Byte` (a raw byte for `b"..."`; string/char
    /// contexts read it as the scalar U+00NN); every other escape
    /// yields a scalar char.
    fn decode_escape(&mut self, start: usize) -> Result<EscapeOut> {
        self.i += 1; // backslash
        let e = self
            .bump()
            .ok_or_else(|| parse_error("unterminated escape", start))?;
        Ok(match e {
            'n' => EscapeOut::Ch('\n'),
            'r' => EscapeOut::Ch('\r'),
            't' => EscapeOut::Ch('\t'),
            '\\' => EscapeOut::Ch('\\'),
            '"' => EscapeOut::Ch('"'),
            '\'' => EscapeOut::Ch('\''),
            '0' => EscapeOut::Ch('\0'),
            'x' => {
                let mut val: u32 = 0;
                for _ in 0..2 {
                    let h = self
                        .bump()
                        .ok_or_else(|| self.err("unterminated `\\xNN` escape"))?;
                    let d = h
                        .to_digit(16)
                        .ok_or_else(|| self.err("invalid hex digit in `\\xNN` escape"))?;
                    val = val * 16 + d;
                }
                EscapeOut::Byte(val as u8)
            }
            'u' => {
                if self.bump() != Some('{') {
                    return Err(self.err("expected `{` after `\\u` in string escape"));
                }
                let mut val: u32 = 0;
                let mut digits = 0usize;
                loop {
                    match self.bump() {
                        Some('}') => break,
                        Some(h) if digits < 6 => {
                            let d = h
                                .to_digit(16)
                                .ok_or_else(|| self.err("invalid hex digit in `\\u{...}` escape"))?;
                            val = val * 16 + d;
                            digits += 1;
                        }
                        _ => return Err(self.err("unterminated/invalid `\\u{...}` escape")),
                    }
                }
                if digits == 0 {
                    return Err(self.err("empty `\\u{}` escape"));
                }
                EscapeOut::Ch(char::from_u32(val).ok_or_else(|| {
                    self.err("`\\u{...}` escape is not a Unicode scalar value")
                })?)
            }
            _ => return Err(self.err(format!("invalid string escape `\\{e}`"))),
        })
    }

    fn skip_escape_raw(&mut self) {
        self.i += 1; // backslash
        match self.bump() {
            Some('u') if self.peek() == Some('{') => {
                self.i += 1;
                while let Some(c) = self.peek() {
                    self.i += 1;
                    if c == '}' {
                        break;
                    }
                }
            }
            _ => {}
        }
    }

    /// Inside a hole, at a nested `"` opening quote: consume the
    /// whole nested string (its holes included, recursively).
    fn skip_string_raw(&mut self, start: usize) -> Result<()> {
        self.i += 1; // opening quote
        loop {
            match self.peek() {
                None | Some('\n') => {
                    return Err(parse_error("unterminated string literal", start))
                }
                Some('"') => {
                    self.i += 1;
                    return Ok(());
                }
                Some('\\') => self.skip_escape_raw(),
                Some('{') if self.peek2() == Some('{') => self.i += 2,
                Some('{') => {
                    self.i += 1;
                    self.scan_hole(start)?;
                }
                Some('}') if self.peek2() == Some('}') => self.i += 2,
                Some(_) => self.i += 1,
            }
        }
    }

    /// Inside a hole, at a nested `'` opening quote.
    fn skip_char_raw(&mut self, start: usize) -> Result<()> {
        self.i += 1; // opening quote
        loop {
            match self.peek() {
                None | Some('\n') => {
                    return Err(parse_error("unterminated char literal", start))
                }
                Some('\\') => self.skip_escape_raw(),
                Some('\'') => {
                    self.i += 1;
                    return Ok(());
                }
                Some(_) => self.i += 1,
            }
        }
    }

    /// At just past a hole's `{`: consume through the matching `}`
    /// at brace depth 0 (nested strings/chars/comments respected)
    /// and return the raw hole source between the braces.
    fn scan_hole(&mut self, start: usize) -> Result<String> {
        let hole_start = self.i;
        let mut depth = 0usize;
        loop {
            match self.peek() {
                None | Some('\n') => {
                    return Err(parse_error("unterminated interpolation hole", start))
                }
                Some('"') => self.skip_string_raw(start)?,
                Some('\'') => self.skip_char_raw(start)?,
                Some('\\') => self.skip_escape_raw(),
                Some('{') => {
                    depth += 1;
                    self.i += 1;
                }
                Some('}') => {
                    if depth == 0 {
                        let src: String = self.chars[hole_start..self.i].iter().collect();
                        self.i += 1;
                        return Ok(src);
                    }
                    depth -= 1;
                    self.i += 1;
                }
                Some('/') if self.peek2() == Some('*') => {
                    self.i += 2;
                    let mut closed = false;
                    while let Some(c) = self.peek() {
                        if c == '*' && self.peek2() == Some('/') {
                            self.i += 2;
                            closed = true;
                            break;
                        }
                        self.i += 1;
                    }
                    if !closed {
                        return Err(parse_error("unterminated interpolation hole", start));
                    }
                }
                Some('/') if self.peek2() == Some('/') => {
                    while let Some(c) = self.peek() {
                        if c == '\n' {
                            break;
                        }
                        self.i += 1;
                    }
                }
                Some(_) => self.i += 1,
            }
        }
    }

    fn lex_string(&mut self, byte: bool) -> Result<Token> {
        let start = self.i;
        self.i += 1; // opening quote
        if byte {
            // `b"..."`: decoded bytes, never interpolates (GRAMMAR
            // SS2.3). Raw non-ASCII chars contribute their UTF-8
            // bytes (lenient; spec text.md pins ASCII + `\xNN`).
            let mut out: Vec<u8> = Vec::new();
            loop {
                match self.peek() {
                    None | Some('\n') => {
                        return Err(parse_error("unterminated byte-string literal", start))
                    }
                    Some('"') => {
                        self.i += 1;
                        break;
                    }
                    Some('\\') => match self.decode_escape(start)? {
                        EscapeOut::Byte(b) => out.push(b),
                        EscapeOut::Ch(c) => {
                            let mut buf = [0u8; 4];
                            out.extend_from_slice(c.encode_utf8(&mut buf).as_bytes());
                        }
                    },
                    Some(c) => {
                        self.i += 1;
                        let mut buf = [0u8; 4];
                        out.extend_from_slice(c.encode_utf8(&mut buf).as_bytes());
                    }
                }
            }
            return Ok(Token {
                kind: Kind::ByteStr(out),
                pos: start,
            });
        }
        let mut parts: Vec<StrPart> = Vec::new();
        let mut cur = String::new();
        let mut has_hole = false;
        loop {
            match self.peek() {
                None | Some('\n') => {
                    return Err(parse_error("unterminated string literal", start))
                }
                Some('"') => {
                    self.i += 1;
                    break;
                }
                Some('\\') => match self.decode_escape(start)? {
                    EscapeOut::Byte(b) => cur.push(char::from_u32(b as u32).unwrap()),
                    EscapeOut::Ch(c) => cur.push(c),
                },
                Some('{') if self.peek2() == Some('{') => {
                    cur.push('{');
                    self.i += 2;
                }
                Some('{') => {
                    self.i += 1;
                    has_hole = true;
                    if !cur.is_empty() {
                        parts.push(StrPart::Lit(std::mem::take(&mut cur)));
                    }
                    let src = self.scan_hole(start)?;
                    if src.trim().is_empty() {
                        return Err(parse_error(
                            "empty interpolation hole {} is not allowed",
                            start,
                        ));
                    }
                    parts.push(StrPart::Hole(src));
                }
                Some('}') if self.peek2() == Some('}') => {
                    cur.push('}');
                    self.i += 2;
                }
                Some('}') => {
                    return Err(parse_error(
                        "unmatched `}` in string literal (use `}}` for a literal brace)",
                        start,
                    ))
                }
                Some(c) => {
                    cur.push(c);
                    self.i += 1;
                }
            }
        }
        if has_hole {
            if !cur.is_empty() {
                parts.push(StrPart::Lit(cur));
            }
            return Ok(Token {
                kind: Kind::StrInterp(parts),
                pos: start,
            });
        }
        Ok(Token {
            kind: Kind::Str(cur),
            pos: start,
        })
    }

    fn lex_char(&mut self) -> Result<Token> {
        let start = self.i;
        self.i += 1; // opening quote
        match self.peek() {
            None | Some('\n') => return Err(parse_error("unterminated char literal", start)),
            Some('\'') => return Err(parse_error("empty char literal ''", start)),
            _ => {}
        }
        let scalar = if self.peek() == Some('\\') {
            match self.decode_escape(start)? {
                EscapeOut::Byte(b) => char::from_u32(b as u32).unwrap(),
                EscapeOut::Ch(c) => c,
            }
        } else {
            self.bump().unwrap()
        };
        if self.peek() != Some('\'') {
            return Err(parse_error(
                "char literal must contain exactly one scalar",
                start,
            ));
        }
        self.i += 1;
        Ok(Token {
            kind: Kind::Char(scalar),
            pos: start,
        })
    }
}

pub fn lex(source: &str) -> Result<Vec<Token>> {
    let mut lx = Lexer {
        chars: source.chars().collect(),
        i: 0,
    };
    if lx.peek() == Some('\u{feff}') {
        lx.i += 1; // BOM strip (BOOTSTRAP SS3.1 lexical rules)
    }
    let mut tokens = Vec::new();
    loop {
        lx.skip_trivia()?;
        let start = lx.i;
        let c = match lx.peek() {
            None => break,
            Some(c) => c,
        };
        let kind = match c {
            '(' => {
                lx.i += 1;
                Kind::LParen
            }
            ')' => {
                lx.i += 1;
                Kind::RParen
            }
            '[' => {
                lx.i += 1;
                Kind::LBracket
            }
            ']' => {
                lx.i += 1;
                Kind::RBracket
            }
            '.' => {
                lx.i += 1;
                if lx.peek() == Some('.') {
                    lx.i += 1;
                    if lx.peek() == Some('=') {
                        lx.i += 1;
                        Kind::DotDotEq
                    } else {
                        Kind::DotDot
                    }
                } else {
                    Kind::Dot
                }
            }
            '{' => {
                lx.i += 1;
                Kind::LBrace
            }
            '}' => {
                lx.i += 1;
                Kind::RBrace
            }
            ',' => {
                lx.i += 1;
                Kind::Comma
            }
            ';' => {
                lx.i += 1;
                Kind::Semi
            }
            ':' => {
                lx.i += 1;
                Kind::Colon
            }
            '+' => {
                lx.i += 1;
                Kind::Plus
            }
            '*' => {
                lx.i += 1;
                Kind::Star
            }
            '%' => {
                lx.i += 1;
                Kind::Percent
            }
            '-' => {
                lx.i += 1;
                if lx.peek() == Some('>') {
                    lx.i += 1;
                    Kind::Arrow
                } else {
                    Kind::Minus
                }
            }
            '/' => {
                lx.i += 1;
                Kind::Slash
            }
            '=' => {
                lx.i += 1;
                if lx.peek() == Some('=') {
                    lx.i += 1;
                    Kind::EqEq
                } else if lx.peek() == Some('>') {
                    lx.i += 1;
                    Kind::FatArrow
                } else {
                    Kind::Eq
                }
            }
            '?' => {
                lx.i += 1;
                Kind::Question
            }
            '@' => {
                lx.i += 1;
                Kind::At
            }
            '!' => {
                lx.i += 1;
                if lx.peek() == Some('=') {
                    lx.i += 1;
                    Kind::Ne
                } else {
                    Kind::Bang
                }
            }
            '<' => {
                lx.i += 1;
                if lx.peek() == Some('=') {
                    lx.i += 1;
                    Kind::Le
                } else {
                    Kind::Lt
                }
            }
            '>' => {
                lx.i += 1;
                if lx.peek() == Some('=') {
                    lx.i += 1;
                    Kind::Ge
                } else {
                    Kind::Gt
                }
            }
            '&' => {
                if lx.peek2() == Some('&') {
                    lx.i += 2;
                    Kind::AndAnd
                } else {
                    return Err(lx.err("unexpected character `&` (did you mean `&&`?)"));
                }
            }
            '|' => {
                if lx.peek2() == Some('|') {
                    lx.i += 2;
                    Kind::OrOr
                } else {
                    lx.i += 1;
                    Kind::Pipe
                }
            }
            'b' if lx.peek2() == Some('"') => {
                lx.i += 1; // `b` prefix; lex_string consumes the quote
                tokens.push(lx.lex_string(true)?);
                continue;
            }
            '"' => {
                tokens.push(lx.lex_string(false)?);
                continue;
            }
            '\'' => {
                tokens.push(lx.lex_char()?);
                continue;
            }
            c if c.is_ascii_digit() => {
                tokens.push(lx.lex_int()?);
                continue;
            }
            c if c.is_alphabetic() || c == '_' => {
                tokens.push(lx.lex_ident()?);
                continue;
            }
            _ => {
                return Err(lx.err(format!(
                    "unexpected character `{c}` (outside the S0 subset)"
                )))
            }
        };
        tokens.push(Token { kind, pos: start });
    }
    tokens.push(Token {
        kind: Kind::Eof,
        pos: lx.i,
    });
    Ok(tokens)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn kinds(src: &str) -> Vec<Kind> {
        lex(src).unwrap().into_iter().map(|t| t.kind).collect()
    }

    #[test]
    fn integers_bases_underscores() {
        assert_eq!(
            kinds("42 0x2A 0o17 0b101 1_000"),
            vec![
                Kind::Int(42),
                Kind::Int(42),
                Kind::Int(15),
                Kind::Int(5),
                Kind::Int(1000),
                Kind::Eof
            ]
        );
    }

    #[test]
    fn int_rejections() {
        // `_1` is an identifier, not an int literal; it is rejected
        // downstream as an undeclared variable unless declared.
        for src in ["1__0", "1_", "123abc", "1.5", "0x", "18446744073709551616"] {
            assert!(
                lex(&format!("fn main() {{ print({src}); }}")).is_err(),
                "{src}"
            );
        }
    }

    #[test]
    fn comments_and_strings() {
        let toks = lex("// hi\n/* block */ fn main() { print(\"a\\nb\\u{41}\"); }").unwrap();
        let strs: Vec<_> = toks
            .iter()
            .filter_map(|t| match &t.kind {
                Kind::Str(s) => Some(s.clone()),
                _ => None,
            })
            .collect();
        assert_eq!(strs, vec!["a\nbA".to_string()]);
        assert!(lex("/* unterminated").is_err());
        assert!(lex("\"unterminated").is_err());
    }
}

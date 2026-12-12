//! Lexer for the narrowed S0 subset (see `README.md`).
//!
//! Integer literals: decimal / `0x` / `0o` / `0b`, `_` between digits
//! only, no suffixes; magnitude must fit `<= u64::MAX` (the bare
//! `2^63` case is only meaningful after unary `-` or in a `u64`
//! position, and values in `(i64::MAX, u64::MAX]` lex as `u64`
//! magnitudes that only `u64`-typed positions accept; range checks
//! happen at the parser/typing sites). String
//! literals support `\n \r \t \\ \" \0` and `\u{...}` escapes; there
//! are no interpolation holes in this subset (a `{` in a string is a
//! literal character). Byte-string literals (`b"..."`, GRAMMAR SS2.3)
//! lex to the same `Str` token in this narrowed subset (documented
//! conflation; there is no distinct `Bytes` value yet). Line (`//`)
//! and non-nested block (`/* */`) comments are skipped. A leading
//! BOM is stripped.

use crate::{parse_error, CompileError, Result};

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Kind {
    Ident(String),
    Int(u64),
    Str(String),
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

    fn lex_string(&mut self) -> Result<Token> {
        let start = self.i;
        self.i += 1; // opening quote
        let mut out = String::new();
        loop {
            let c = match self.bump() {
                Some(c) => c,
                None => return Err(parse_error("unterminated string literal", start)),
            };
            match c {
                '"' => break,
                '\n' => return Err(parse_error("unterminated string literal", start)),
                '\\' => {
                    let e = self
                        .bump()
                        .ok_or_else(|| parse_error("unterminated string literal", start))?;
                    match e {
                        'n' => out.push('\n'),
                        'r' => out.push('\r'),
                        't' => out.push('\t'),
                        '\\' => out.push('\\'),
                        '"' => out.push('"'),
                        '0' => out.push('\0'),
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
                                        let d = h.to_digit(16).ok_or_else(|| {
                                            self.err("invalid hex digit in `\\u{...}` escape")
                                        })?;
                                        val = val * 16 + d;
                                        digits += 1;
                                    }
                                    _ => {
                                        return Err(
                                            self.err("unterminated/invalid `\\u{...}` escape")
                                        )
                                    }
                                }
                            }
                            if digits == 0 {
                                return Err(self.err("empty `\\u{}` escape"));
                            }
                            out.push(char::from_u32(val).ok_or_else(|| {
                                self.err("`\\u{...}` escape is not a Unicode scalar value")
                            })?);
                        }
                        _ => return Err(self.err(format!("invalid string escape `\\{e}`"))),
                    }
                }
                _ => out.push(c),
            }
        }
        Ok(Token {
            kind: Kind::Str(out),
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
                tokens.push(lx.lex_string()?);
                continue;
            }
            '"' => {
                tokens.push(lx.lex_string()?);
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

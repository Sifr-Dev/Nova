//! Parse errors with stable codes.
//!
//! Termination codes are normative (spec/GRAMMAR.md §4, SV201/SV202/SV203):
//! - `SV201` missing `;` after a simple statement (no ASI; newline insignificant)
//! - `SV202` empty statement (a lone `;`)
//! - `SV203` `;` after a block statement (forbidden)
//!
//! Local (minimal-parser) codes:
//! - `SV100` lexical error, `SV204` braces mandatory / expected a block,
//!   `SV205` other expected-token error, `SV200` construct outside the
//!   covered subset (retained; `trait`/`impl`/`mod` bodies and projection
//!   types are covered and no longer raise it).
//!
//! Codes from spec/dynamic.md emitted here (CL-0 forms only; the CL-1
//! checker rules E-DYN003/005/006/007/009/010 are not diagnosed here):
//! - `E-DYN004` malformed `dyn` type: bare `dyn`, multi-trait
//!   `dyn A + B`, or an associated-type binding inside `dyn Trait<...>`.
//! - `E-DYN008` chained casts in one expression (the cast grammar is
//!   non-associative; spec stages this CL-1, rejected here at parse).

use crate::cst::Span;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ParseError {
    pub code: &'static str,
    pub message: String,
    pub span: Span,
    pub line: usize,
    pub col: usize,
}

impl ParseError {
    pub fn new(
        code: &'static str,
        message: impl Into<String>,
        span: Span,
        line: usize,
        col: usize,
    ) -> Self {
        Self {
            code,
            message: message.into(),
            span,
            line,
            col,
        }
    }
}

impl std::fmt::Display for ParseError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(
            f,
            "{} {}:{}: {}",
            self.code, self.line, self.col, self.message
        )
    }
}

impl std::error::Error for ParseError {}

pub type Result<T> = std::result::Result<T, ParseError>;

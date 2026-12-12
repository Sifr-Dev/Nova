//! Minimal recursive-descent parser + CST for the Nova subset
//! (spec/GRAMMAR.md §3–§6). See README.md in this directory.
// CST node size is irrelevant here; keeping variants unboxed keeps the API simple.
#![allow(clippy::large_enum_variant)]

pub mod cst;
pub mod error;
pub mod json_cst;
pub mod lexer;
pub mod parser;
pub mod unicode17_tables;

pub use error::{ParseError, Result};
pub use json_cst::to_json;
pub use parser::parse;

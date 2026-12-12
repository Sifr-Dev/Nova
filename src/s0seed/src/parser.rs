//! Recursive-descent parser for the narrowed S0 subset.
//!
//! Grammar (subset of GRAMMAR v1; anything else is a parse error
//! naming the missing feature):
//!
//! ```text
//! program  := (use_decl | fn_decl | struct_decl | enum_decl)*
//! use_decl := ["pub"] "use" path ["as" ident] ";"
//! path     := ident (("." | "::") ident)*
//! fn_decl  := ["pub"] "fn" ident "(" [param ("," param)*] ")"
//!             ["->" ty] ["!{" ident ("," ident)* "}"] block
//! struct_decl := "struct" ident "{" field ("," field)* [","] "}"
//! param    := ident ":" ty
//! ty       := "i64" | "Bool" | "bool" | "()" | "str" | "String"
//!           | "Array[" ty ["," int] "]" | struct-name | other (rejected)
//! block    := "{" stmt* [expr] "}"
//! stmt     := "let" ["mut"] ident [":" ty] "=" expr ";"
//!           | place ("="|"+="|"-="|"*="|"/="|"%=") expr ";"
//!           | "return" [expr] ";" | "while" expr block
//!           | "for" ident "in" expr block (ranges `lo..hi`/`lo..=hi`
//!             parsed only here, explicit bounds required)
//!           | "defer" expr ";" | "defer" block
//!           | "break" ";" | "continue" ";" | expr [";"]
//! expr     := "||" / "&&" / "==" "!=" / "<" "<=" ">" ">=" / "+" "-"
//!             / "*" "/" "%" / unary "-" "!" / postfix
//! postfix  := primary { "." ident | "[" expr "]" | "[" [expr] ".." [expr] "]" }
//! primary  := int | bool | string | ident | call | struct-lit
//!           | "[" [expr ("," expr)*] "]" | "(" expr ")" | if-expr | block
//! ```
//!
//! `;` termination follows GRAMMAR SS4 (SV201): simple statements
//! require `;`; a final expression before `}` is the block tail;
//! block-like expressions (`if`/block) need no `;` as statements.

use crate::lexer::{Kind, Token};
use crate::{parse_error, CompileError, Result};

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Ty {
    I64,
    /// Integer widths other than `i64`: `i8`/`i16`/`i32` (signed)
    /// and `u8`/`u16`/`u32`/`u64` (unsigned). Width 64 signed is
    /// represented by `Ty::I64`, not by `Int { signed: true, .. }`.
    Int { signed: bool, width: u8 },
    Bool,
    Unit,
    /// `str` (also spelled `String` in this narrowed subset; both
    /// names denote the same header-prefixed byte-buffer value).
    Str,
    /// `char`: one Unicode scalar (TX-CHAR), distinct from `str`.
    Char,
    /// `Bytes[N]`-less plain `Bytes`: owned byte buffer (TX-OWN),
    /// same header layout as `str` but a distinct type.
    Bytes,
    /// `Array[elem, N]` indexed spelling (GRAMMAR SS3.3 exception);
    /// `len == None` is `Array[elem]` with a runtime length.
    Array {
        elem: Box<Ty>,
        len: Option<usize>,
    },
    /// Builtin `Result<T, E>` (angle generics, GRAMMAR SS3.3).
    Result { ok: Box<Ty>, err: Box<Ty> },
    /// Builtin `Option<T>` (angle generics).
    Option { elem: Box<Ty> },
    Other(String),
}

impl Ty {
    pub fn name(&self) -> String {
        match self {
            Ty::I64 => "i64".to_string(),
            Ty::Int { signed, width } => {
                format!("{}{width}", if *signed { "i" } else { "u" })
            }
            Ty::Bool => "Bool".to_string(),
            Ty::Unit => "()".to_string(),
            Ty::Str => "str".to_string(),
            Ty::Char => "char".to_string(),
            Ty::Bytes => "Bytes".to_string(),
            Ty::Array { elem, len } => match len {
                Some(n) => format!("Array[{}, {n}]", elem.name()),
                None => format!("Array[{}]", elem.name()),
            },
            Ty::Result { ok, err } => format!("Result<{}, {}>", ok.name(), err.name()),
            Ty::Option { elem } => format!("Option<{}>", elem.name()),
            Ty::Other(s) => s.clone(),
        }
    }
}

#[derive(Debug, Clone, PartialEq)]
pub struct StructDecl {
    pub name: String,
    pub fields: Vec<(String, Ty)>,
    /// `pub` prefix: exported from the containing module.
    pub is_pub: bool,
    /// Dotted module this item was declared in (file-derived in a
    /// multi-file compilation; `""` for a single root source).
    pub module: String,
}

#[derive(Debug, Clone, PartialEq)]
pub enum VariantPayload {
    Unit,
    Tuple(Vec<Ty>),
    Struct(Vec<(String, Ty)>),
}

#[derive(Debug, Clone, PartialEq)]
pub struct EnumVariant {
    pub name: String,
    pub payload: VariantPayload,
}

#[derive(Debug, Clone, PartialEq)]
pub struct EnumDecl {
    pub name: String,
    pub variants: Vec<EnumVariant>,
    /// `pub` prefix: exported from the containing module.
    pub is_pub: bool,
    /// Dotted module this item was declared in (file-derived in a
    /// multi-file compilation; `""` for a single root source).
    pub module: String,
}

/// A `use a.b;` / `use a::b as x;` declaration (GRAMMAR SS3):
/// `path` is the dotted/`::` module (or module+item) path in
/// segments; `alias` is an optional `as` name. Resolution against
/// the compilation unit's modules happens in codegen.
#[derive(Debug, Clone, PartialEq)]
pub struct UseDecl {
    pub path: Vec<String>,
    pub alias: Option<String>,
    /// `[pub] use`: parsed; in this narrowed seed it behaves as a
    /// plain `use` (no re-export facade beyond the item's own `pub`).
    pub is_pub: bool,
    /// Dotted module of the file containing this declaration.
    pub module: String,
}

/// Payload/argument form of a constructor expression.
#[derive(Debug, Clone, PartialEq)]
pub enum CtorArgs {
    Unit,
    Tuple(Vec<Expr>),
    Struct(Vec<(String, Expr)>),
}

/// Payload form of a constructor pattern.
#[derive(Debug, Clone, PartialEq)]
pub enum PatternCtorArgs {
    Unit,
    Tuple(Vec<Pattern>),
    Struct {
        fields: Vec<(String, Pattern)>,
        rest: bool,
    },
}

#[derive(Debug, Clone, PartialEq)]
pub enum Pattern {
    Wildcard,
    Bind(String),
    Int(i64),
    Bool(bool),
    Str(String),
    Char(char),
    Unit,
    Ctor { name: String, args: PatternCtorArgs },
    Struct {
        name: String,
        fields: Vec<(String, Pattern)>,
        rest: bool,
    },
    /// `name @ subpattern`
    At { name: String, sub: Box<Pattern> },
    /// Nested alternatives (rejected in codegen; arm-level `|` is
    /// flattened into `MatchArm::alternatives` by the parser).
    Or(Vec<Pattern>),
}

#[derive(Debug, Clone, PartialEq)]
pub struct MatchArm {
    pub alternatives: Vec<Pattern>,
    pub guard: Option<Box<Expr>>,
    pub result: Box<Expr>,
}

#[derive(Debug, Clone, PartialEq)]
pub struct Param {
    pub name: String,
    pub ty: Ty,
}

#[derive(Debug, Clone, PartialEq)]
pub struct FnDecl {
    pub name: String,
    pub params: Vec<Param>,
    pub ret: Option<Ty>,
    /// `pub` prefix: exported from the containing module.
    pub is_pub: bool,
    /// Dotted module this item was declared in (file-derived in a
    /// multi-file compilation; `""` for a single root source).
    pub module: String,
    /// Effect atoms from a trailing `!{...}` (empty when omitted or
    /// `!{}` is written). Membership in the closed GRAMMAR SS3.2 atom
    /// set is checked in codegen; inferred effects are enforced
    /// against this set only when `has_effect_set` is true (an omitted
    /// clause is unchecked, mirroring the checker).
    pub effects: Vec<String>,
    /// True iff a `!{...}` clause was written (even `!{}`): only then
    /// is inferred-subset-of-declared enforced for this fn.
    pub has_effect_set: bool,
    pub body: Block,
}

#[derive(Debug, Clone, PartialEq)]
pub struct Block {
    pub stmts: Vec<Stmt>,
    pub tail: Option<Box<Expr>>,
}

#[derive(Debug, Clone, PartialEq)]
pub enum Stmt {
    Let {
        name: String,
        mutable: bool,
        ty: Option<Ty>,
        value: Expr,
    },
    /// Assignment to a place expression (`x`, `p.x`, `a[i]`).
    /// `op == None` is plain `=`; otherwise compound (`+=` etc.).
    Assign {
        place: Expr,
        op: Option<BinOp>,
        value: Expr,
    },
    Return(Option<Expr>),
    While {
        cond: Expr,
        body: Block,
    },
    For {
        name: String,
        iterable: Expr,
        body: Block,
    },
    Defer(DeferBody),
    Break,
    Continue,
    ExprStmt(Expr),
}

#[derive(Debug, Clone, PartialEq)]
pub enum DeferBody {
    Expr(Expr),
    Block(Block),
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum BinOp {
    Add,
    Sub,
    Mul,
    Div,
    Mod,
    Eq,
    Ne,
    Lt,
    Le,
    Gt,
    Ge,
    And,
    Or,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum UnaryOp {
    Neg,
    Not,
}

#[derive(Debug, Clone, PartialEq)]
pub enum Else {
    Block(Block),
    If(Box<Expr>),
}

/// One segment of an interpolated string (see `Expr::Interp`).
#[derive(Debug, Clone, PartialEq)]
pub enum InterpPart {
    Lit(String),
    Hole(Box<Expr>),
}

#[derive(Debug, Clone, PartialEq)]
pub enum Expr {
    Int(i64),
    /// Integer literal in `(i64::MAX, u64::MAX]`; only valid where
    /// the expected/result type is `u64` (typing sites reject it
    /// elsewhere).
    UInt(u64),
    Bool(bool),
    Unit,
    /// `fail e`
    Fail(Box<Expr>),
    /// `e?` (Result try operator)
    Try(Box<Expr>),
    /// Explicit-bounds range, parsed only as a `for` iterable.
    Range {
        lo: Box<Expr>,
        hi: Box<Expr>,
        inclusive: bool,
    },
    /// `.Ctor`, `.Ctor(args)`, `.Ctor { fields }`
    Ctor { name: String, args: CtorArgs },
    Match {
        scrutinee: Box<Expr>,
        arms: Vec<MatchArm>,
    },
    /// Plain string literal (no interpolation holes).
    Str(String),
    /// `'x'` char literal: one Unicode scalar (TX-CHAR).
    Char(char),
    /// `b"..."` byte-string literal: distinct `Bytes` value.
    Bytes(Vec<u8>),
    /// Interpolated string `"...{expr}..."` (TX-INTERP): parts in
    /// source order; holes evaluate left-to-right with Display.
    Interp(Vec<InterpPart>),
    Var(String),
    /// `base.field` (struct field access).
    Field {
        base: Box<Expr>,
        name: String,
    },
    /// `base[index]` on an array (i64 element) or string (byte value).
    Index {
        base: Box<Expr>,
        index: Box<Expr>,
    },
    /// `base[lo..hi]` / `[lo..]` / `[..hi]` byte/element slice.
    /// `..=` (inclusive) is rejected at parse time in this subset.
    Slice {
        base: Box<Expr>,
        lo: Option<Box<Expr>>,
        hi: Option<Box<Expr>>,
    },
    /// `[e0, e1, ...]` list literal (GRAMMAR SS5).
    ArrayLit(Vec<Expr>),
    /// `Name { f: e, ... }` struct literal; fields may be shorthand
    /// (`Name { f }` means `f: f`).
    StructLit {
        name: String,
        fields: Vec<(String, Expr)>,
    },
    Call {
        name: String,
        args: Vec<Expr>,
    },
    Unary {
        op: UnaryOp,
        expr: Box<Expr>,
    },
    Binary {
        op: BinOp,
        left: Box<Expr>,
        right: Box<Expr>,
    },
    If {
        cond: Box<Expr>,
        then: Block,
        els: Option<Else>,
    },
    Block(Block),
}

#[derive(Debug, Clone, PartialEq)]
pub struct Program {
    pub fns: Vec<FnDecl>,
    pub structs: Vec<StructDecl>,
    pub enums: Vec<EnumDecl>,
    /// All `use` declarations merged from the compilation unit's
    /// files (each tagged with its importing module).
    pub uses: Vec<UseDecl>,
    /// Every module in the compilation unit (set by the multi-file
    /// driver in `lib.rs`; empty for a directly parsed program, in
    /// which case modules are inferred from item owners). Keeps a
    /// file with no items (e.g. comments only) a known module.
    pub modules: Vec<String>,
}

/// Identifiers that are keywords/features outside this subset; using
/// one as a value is rejected with a feature-naming error instead of
/// being silently treated as a variable.
const OUTSIDE_SUBSET_IDENTS: &[&str] = &[
    "impl", "trait", "type", "const",
    "scope", "spawn", "select", "shield", "chan", "async", "await", "loop", "unsafe",
    "extern", "dyn", "where", "ref", "move",
];

struct Parser {
    toks: Vec<Token>,
    pos: usize,
    /// Names declared by `struct` items anywhere in the file
    /// (pre-scanned so struct literals parse regardless of
    /// declaration order, and so `if flag { .. }` is not misread:
    /// only a known struct name followed by `{` starts a literal).
    struct_names: Vec<String>,
}

impl Parser {
    fn peek(&self) -> &Kind {
        &self.toks[self.pos.min(self.toks.len() - 1)].kind
    }
    fn peek_at(&self, n: usize) -> &Kind {
        let idx = (self.pos + n).min(self.toks.len() - 1);
        &self.toks[idx].kind
    }
    fn token_at(&self, idx: usize) -> &Kind {
        &self.toks[idx.min(self.toks.len() - 1)].kind
    }
    fn offset(&self) -> usize {
        self.toks[self.pos.min(self.toks.len() - 1)].pos
    }
    fn err(&self, msg: impl Into<String>) -> CompileError {
        parse_error(msg, self.offset())
    }
    fn eat(&mut self, kind: &Kind) -> bool {
        if self.peek() == kind {
            self.pos += 1;
            true
        } else {
            false
        }
    }
    fn expect(&mut self, kind: &Kind, what: &str) -> Result<()> {
        if self.eat(kind) {
            Ok(())
        } else {
            Err(self.err(format!(
                "expected {}, found {}",
                what,
                self.peek().describe()
            )))
        }
    }
    fn ident(&mut self) -> Result<String> {
        match self.peek().clone() {
            Kind::Ident(s) => {
                self.pos += 1;
                Ok(s)
            }
            other => Err(self.err(format!("expected identifier, found {}", other.describe()))),
        }
    }

    fn parse_program(&mut self) -> Result<Program> {
        let mut fns = Vec::new();
        let mut structs = Vec::new();
        let mut enums = Vec::new();
        let mut uses = Vec::new();
        while self.peek() != &Kind::Eof {
            let is_pub = self.eat(&Kind::PubKw);
            match self.peek().clone() {
                Kind::UseKw => uses.push(self.parse_use(is_pub)?),
                Kind::StructKw => structs.push(self.parse_struct(is_pub)?),
                Kind::EnumKw => enums.push(self.parse_enum(is_pub)?),
                Kind::Fn => fns.push(self.parse_fn(is_pub)?),
                _ => {
                    if is_pub {
                        return Err(self.err(format!(
                            "expected `use`, `fn`, `struct`, or `enum` after `pub`, found {}",
                            self.peek().describe()
                        )));
                    }
                    fns.push(self.parse_fn(false)?);
                }
            }
        }
        Ok(Program {
            fns,
            structs,
            enums,
            uses,
            modules: Vec::new(),
        })
    }

    /// `use` path segments separated by `.` or `::` (both spell the
    /// same dotted module path in this seed).
    fn parse_module_path(&mut self) -> Result<Vec<String>> {
        let mut segs = vec![self.ident()?];
        loop {
            if self.eat(&Kind::Dot) {
                segs.push(self.ident()?);
            } else if *self.peek() == Kind::Colon && self.peek_at(1) == &Kind::Colon {
                self.pos += 2;
                segs.push(self.ident()?);
            } else {
                break;
            }
        }
        Ok(segs)
    }

    fn parse_use(&mut self, is_pub: bool) -> Result<UseDecl> {
        self.expect(&Kind::UseKw, "`use`")?;
        let path = self.parse_module_path()?;
        let alias = if self.eat(&Kind::AsKw) {
            Some(self.ident()?)
        } else {
            None
        };
        self.expect(&Kind::Semi, "`;` after `use` declaration")?;
        Ok(UseDecl {
            path,
            alias,
            is_pub,
            module: String::new(),
        })
    }

    fn parse_enum(&mut self, is_pub: bool) -> Result<EnumDecl> {
        self.expect(&Kind::EnumKw, "`enum`")?;
        let name = self.ident()?;
        if self.peek() == &Kind::Lt {
            return Err(self.err(format!(
                "outside the S0 subset: generic enum `{name}<...>` is not supported (only non-generic user enums plus builtin Result<T,E>/Option<T>)"
            )));
        }
        self.expect(&Kind::LBrace, "`{` after enum name")?;
        let mut variants = Vec::new();
        while self.peek() != &Kind::RBrace {
            if self.peek() == &Kind::Eof {
                return Err(self.err("unterminated enum declaration"));
            }
            self.expect(&Kind::Dot, "`.` before enum variant name")?;
            let vname = self.ident()?;
            let payload = if self.eat(&Kind::LParen) {
                let mut tys = Vec::new();
                if self.peek() != &Kind::RParen {
                    loop {
                        tys.push(self.parse_ty()?);
                        if !self.eat(&Kind::Comma) {
                            break;
                        }
                        if self.peek() == &Kind::RParen {
                            break;
                        }
                    }
                }
                self.expect(&Kind::RParen, "`)` after enum variant payload types")?;
                if tys.is_empty() {
                    VariantPayload::Unit
                } else {
                    VariantPayload::Tuple(tys)
                }
            } else if self.peek() == &Kind::LBrace {
                self.pos += 1;
                let mut fields = Vec::new();
                if self.peek() != &Kind::RBrace {
                    loop {
                        let fname = self.ident()?;
                        self.expect(&Kind::Colon, "`:` after struct-variant field name")?;
                        let ty = self.parse_ty()?;
                        fields.push((fname, ty));
                        if !self.eat(&Kind::Comma) {
                            break;
                        }
                        if self.peek() == &Kind::RBrace {
                            break;
                        }
                    }
                }
                self.expect(&Kind::RBrace, "`}` after struct-variant fields")?;
                if fields.is_empty() {
                    return Err(self.err(format!(
                        "enum variant `{vname}` has an empty struct payload in enum `{name}` (use a unit variant instead)"
                    )));
                }
                VariantPayload::Struct(fields)
            } else {
                VariantPayload::Unit
            };
            variants.push(EnumVariant {
                name: vname,
                payload,
            });
            if !self.eat(&Kind::Comma) {
                break;
            }
        }
        self.expect(&Kind::RBrace, "`}` after enum variants")?;
        if variants.is_empty() {
            return Err(self.err(format!(
                "enum `{name}` has no variants (empty enums are outside the S0 subset)"
            )));
        }
        Ok(EnumDecl {
            name,
            variants,
            is_pub,
            module: String::new(),
        })
    }

    fn parse_struct(&mut self, is_pub: bool) -> Result<StructDecl> {
        self.expect(&Kind::StructKw, "`struct`")?;
        let name = self.ident()?;
        self.expect(&Kind::LBrace, "`{` after struct name")?;
        let mut fields = Vec::new();
        if self.peek() != &Kind::RBrace {
            loop {
                let fname = self.ident()?;
                self.expect(&Kind::Colon, "`:` after field name")?;
                let ty = self.parse_ty()?;
                fields.push((fname, ty));
                if !self.eat(&Kind::Comma) {
                    break;
                }
                if self.peek() == &Kind::RBrace {
                    break;
                }
            }
        }
        self.expect(&Kind::RBrace, "`}` after struct fields")?;
        if fields.is_empty() {
            return Err(self.err(format!(
                "struct `{name}` has no fields (empty structs are outside the S0 subset)"
            )));
        }
        Ok(StructDecl {
            name,
            fields,
            is_pub,
            module: String::new(),
        })
    }

    fn parse_fn(&mut self, is_pub: bool) -> Result<FnDecl> {
        if !self.eat(&Kind::Fn) {
            return Err(self.err(format!(
                "outside the S0 subset: only `fn` declarations are supported, found {}",
                self.peek().describe()
            )));
        }
        let name = self.ident()?;
        self.expect(&Kind::LParen, "`(`")?;
        let mut params = Vec::new();
        if self.peek() != &Kind::RParen {
            loop {
                let pname = self.ident()?;
                self.expect(&Kind::Colon, "`:` after parameter name")?;
                let ty = self.parse_ty()?;
                params.push(Param { name: pname, ty });
                if !self.eat(&Kind::Comma) {
                    break;
                }
                if self.peek() == &Kind::RParen {
                    break; // trailing comma tolerated
                }
            }
        }
        self.expect(&Kind::RParen, "`)` after parameters")?;
        let ret = if self.eat(&Kind::Arrow) {
            Some(self.parse_ty()?)
        } else {
            None
        };
        let mut effects = Vec::new();
        let has_effect_set = self.eat(&Kind::Bang);
        if has_effect_set {
            self.expect(&Kind::LBrace, "`{` after `!` (effect set)")?;
            if self.peek() != &Kind::RBrace {
                loop {
                    effects.push(self.ident()?);
                    if !self.eat(&Kind::Comma) {
                        break;
                    }
                    if self.peek() == &Kind::RBrace {
                        break;
                    }
                }
            }
            self.expect(&Kind::RBrace, "`}` after effect set")?;
        }
        let body = self.parse_block()?;
        Ok(FnDecl {
            name,
            params,
            ret,
            is_pub,
            module: String::new(),
            effects,
            has_effect_set,
            body,
        })
    }

    fn parse_ty(&mut self) -> Result<Ty> {
        if self.eat(&Kind::LParen) {
            if self.eat(&Kind::RParen) {
                return Ok(Ty::Unit);
            }
            return Err(self.err(
                "outside the S0 subset: tuple types are not supported (only `i64`, `Bool`, `()`, `str`, `Array[...]`)",
            ));
        }
        let mut name = self.ident()?;
        if name == "Array" && self.peek() == &Kind::LBracket {
            self.pos += 1;
            let elem = self.parse_ty()?;
            let len = if self.eat(&Kind::Comma) {
                match self.peek().clone() {
                    Kind::Int(v) => {
                        self.pos += 1;
                        Some(v as usize)
                    }
                    other => {
                        return Err(self.err(format!(
                            "Array length must be an integer literal in the S0 subset, found {}",
                            other.describe()
                        )))
                    }
                }
            } else {
                None
            };
            self.expect(&Kind::RBracket, "`]` after Array element type")?;
            return Ok(Ty::Array {
                elem: Box::new(elem),
                len,
            });
        }
        if name == "Result" && self.peek() == &Kind::Lt {
            self.pos += 1;
            let ok = self.parse_ty()?;
            self.expect(&Kind::Comma, "`,` between `Result<T, E>` type arguments")?;
            let err = self.parse_ty()?;
            self.expect(&Kind::Gt, "`>` after `Result<T, E>` type arguments")?;
            return Ok(Ty::Result {
                ok: Box::new(ok),
                err: Box::new(err),
            });
        }
        if name == "Bytes" && self.peek() == &Kind::LBracket {
            return Err(self.err(
                "outside the S0 subset: sized `Bytes[N]` is not supported (only the plain `Bytes` type; byte strings from `b\"...\"` are length-checked at runtime)",
            ));
        }
        if name == "Option" && self.peek() == &Kind::Lt {
            self.pos += 1;
            let elem = self.parse_ty()?;
            self.expect(&Kind::Gt, "`>` after `Option<T>` type argument")?;
            return Ok(Ty::Option {
                elem: Box::new(elem),
            });
        }
        if self.peek() == &Kind::Lt {
            return Err(self.err(format!(
                "outside the S0 subset: generic type `{name}<...>` is not supported (only Result<T, E> and Option<T> angle generics)"
            )));
        }
        // Qualified type path: `a::b::Point` and dotted `a.b.Point`
        // both canonicalise to the `::` spelling.
        loop {
            if self.peek() == &Kind::Colon && self.peek_at(1) == &Kind::Colon {
                let seg = match self.peek_at(2).clone() {
                    Kind::Ident(s) => s,
                    _ => return Err(self.err("expected identifier after `::` in type")),
                };
                self.pos += 3;
                name.push_str("::");
                name.push_str(&seg);
            } else if self.peek() == &Kind::Dot {
                match self.peek_at(1).clone() {
                    Kind::Ident(s) => {
                        self.pos += 2;
                        name.push_str("::");
                        name.push_str(&s);
                    }
                    _ => break,
                }
            } else {
                break;
            }
        }
        Ok(match name.as_str() {
            "i64" => Ty::I64,
            "i8" => Ty::Int { signed: true, width: 8 },
            "i16" => Ty::Int { signed: true, width: 16 },
            "i32" => Ty::Int { signed: true, width: 32 },
            "u8" => Ty::Int { signed: false, width: 8 },
            "u16" => Ty::Int { signed: false, width: 16 },
            "u32" => Ty::Int { signed: false, width: 32 },
            "u64" => Ty::Int { signed: false, width: 64 },
            "Bool" | "bool" => Ty::Bool,
            "Unit" => Ty::Unit,
            // `Str` (BUILTIN-IO BIO-T3 canonical spelling) is an
            // alias of the seed's single `str` type, like `String`.
            "str" | "String" | "Str" => Ty::Str,
            "char" => Ty::Char,
            "Bytes" => Ty::Bytes,
            _ => Ty::Other(name),
        })
    }

    fn parse_block(&mut self) -> Result<Block> {
        self.expect(&Kind::LBrace, "`{`")?;
        let mut stmts = Vec::new();
        loop {
            match self.peek().clone() {
                Kind::RBrace => {
                    self.pos += 1;
                    return Ok(Block { stmts, tail: None });
                }
                Kind::Eof => return Err(self.err("unterminated block (expected `}`)")),
                Kind::Let => stmts.push(self.parse_let()?),
                Kind::Return => stmts.push(self.parse_return()?),
                Kind::While => stmts.push(self.parse_while()?),
                Kind::For => stmts.push(self.parse_for()?),
                Kind::Defer => stmts.push(self.parse_defer()?),
                Kind::Break => {
                    self.pos += 1;
                    self.expect(&Kind::Semi, "`;` after `break` (SV201)")?;
                    stmts.push(Stmt::Break);
                }
                Kind::Continue => {
                    self.pos += 1;
                    self.expect(&Kind::Semi, "`;` after `continue` (SV201)")?;
                    stmts.push(Stmt::Continue);
                }
                _ => {
                    // Assignment to a place (`x`, `p.x`, `a[i]`): try a
                    // postfix place parse first; if an assignment
                    // operator follows, commit, else rewind and parse
                    // a general expression statement below.
                    let save = self.pos;
                    if let Ok(place) = self.parse_postfix() {
                        if let Some((op, ntoks)) = self.assign_op() {
                            self.pos += ntoks;
                            let value = self.parse_expr()?;
                            self.expect(&Kind::Semi, "`;` after assignment (SV201)")?;
                            stmts.push(Stmt::Assign { place, op, value });
                            continue;
                        }
                    }
                    self.pos = save;
                    let expr = self.parse_expr()?;
                    let block_like = matches!(
                        expr,
                        Expr::If { .. } | Expr::Block(_) | Expr::Match { .. }
                    );
                    if self.eat(&Kind::Semi) {
                        stmts.push(Stmt::ExprStmt(expr));
                        continue;
                    }
                    if self.peek() == &Kind::RBrace {
                        self.pos += 1;
                        return Ok(Block {
                            stmts,
                            tail: Some(Box::new(expr)),
                        });
                    }
                    if block_like {
                        // Block-like expression statement: no `;` needed.
                        stmts.push(Stmt::ExprStmt(expr));
                        continue;
                    }
                    return Err(self.err(format!(
                        "expected `;` after statement (SV201), found {}",
                        self.peek().describe()
                    )));
                }
            }
        }
    }

    /// If the tokens at `pos` form `=` or a compound assignment
    /// operator, return `(op, token_count)`.
    fn assign_op(&self) -> Option<(Option<BinOp>, usize)> {
        match (self.peek_at(0), self.peek_at(1)) {
            (Kind::Eq, _) => Some((None, 1)),
            (Kind::Plus, Kind::Eq) => Some((Some(BinOp::Add), 2)),
            (Kind::Minus, Kind::Eq) => Some((Some(BinOp::Sub), 2)),
            (Kind::Star, Kind::Eq) => Some((Some(BinOp::Mul), 2)),
            (Kind::Slash, Kind::Eq) => Some((Some(BinOp::Div), 2)),
            (Kind::Percent, Kind::Eq) => Some((Some(BinOp::Mod), 2)),
            _ => None,
        }
    }

    fn parse_let(&mut self) -> Result<Stmt> {
        self.expect(&Kind::Let, "`let`")?;
        let mutable = self.eat(&Kind::Mut);
        let name = self.ident()?;
        let ty = if self.eat(&Kind::Colon) {
            Some(self.parse_ty()?)
        } else {
            None
        };
        self.expect(&Kind::Eq, "`=` in `let` binding")?;
        let value = self.parse_expr()?;
        self.expect(&Kind::Semi, "`;` after `let` statement (SV201)")?;
        Ok(Stmt::Let {
            name,
            mutable,
            ty,
            value,
        })
    }

    fn parse_return(&mut self) -> Result<Stmt> {
        self.expect(&Kind::Return, "`return`")?;
        if self.eat(&Kind::Semi) {
            return Ok(Stmt::Return(None));
        }
        if self.peek() == &Kind::RBrace {
            return Err(self.err("expected `;` or expression after `return` (SV201)"));
        }
        let value = self.parse_expr()?;
        self.expect(&Kind::Semi, "`;` after `return` statement (SV201)")?;
        Ok(Stmt::Return(Some(value)))
    }

    fn parse_while(&mut self) -> Result<Stmt> {
        self.expect(&Kind::While, "`while`")?;
        let cond = self.parse_expr()?;
        let body = self.parse_block()?;
        Ok(Stmt::While { cond, body })
    }

    fn parse_for(&mut self) -> Result<Stmt> {
        self.expect(&Kind::For, "`for`")?;
        let name = self.ident()?;
        self.expect(&Kind::In, "`in` after for-loop binding")?;
        let first = self.parse_or()?;
        let iterable = if self.eat(&Kind::DotDot) || self.eat(&Kind::DotDotEq) {
            let inclusive = self.toks[self.pos - 1].kind == Kind::DotDotEq;
            if matches!(self.peek(), Kind::LBrace | Kind::Eof) {
                return Err(self.err("for ranges in the S0 subset require explicit lower and upper bounds"));
            }
            let hi = self.parse_or()?;
            Expr::Range {
                lo: Box::new(first),
                hi: Box::new(hi),
                inclusive,
            }
        } else {
            if matches!(first, Expr::Block(_) | Expr::StructLit { .. }) {
                return Err(self.err("for iterable must be an array or an explicit-bounds range in the S0 subset"));
            }
            first
        };
        let body = self.parse_block()?;
        Ok(Stmt::For {
            name,
            iterable,
            body,
        })
    }

    fn parse_defer(&mut self) -> Result<Stmt> {
        self.expect(&Kind::Defer, "`defer`")?;
        if *self.peek() == Kind::LBrace {
            return Ok(Stmt::Defer(DeferBody::Block(self.parse_block()?)));
        }
        let expr = self.parse_expr()?;
        self.expect(&Kind::Semi, "`;` after defer expression (SV201)")?;
        Ok(Stmt::Defer(DeferBody::Expr(expr)))
    }

    fn parse_expr(&mut self) -> Result<Expr> {
        self.parse_or()
    }

    fn parse_or(&mut self) -> Result<Expr> {
        let mut left = self.parse_and()?;
        while self.eat(&Kind::OrOr) {
            let right = self.parse_and()?;
            left = Expr::Binary {
                op: BinOp::Or,
                left: Box::new(left),
                right: Box::new(right),
            };
        }
        Ok(left)
    }

    fn parse_and(&mut self) -> Result<Expr> {
        let mut left = self.parse_eq()?;
        while self.eat(&Kind::AndAnd) {
            let right = self.parse_eq()?;
            left = Expr::Binary {
                op: BinOp::And,
                left: Box::new(left),
                right: Box::new(right),
            };
        }
        Ok(left)
    }

    fn parse_eq(&mut self) -> Result<Expr> {
        let mut left = self.parse_cmp()?;
        loop {
            let op = if self.eat(&Kind::EqEq) {
                BinOp::Eq
            } else if self.eat(&Kind::Ne) {
                BinOp::Ne
            } else {
                break;
            };
            let right = self.parse_cmp()?;
            left = Expr::Binary {
                op,
                left: Box::new(left),
                right: Box::new(right),
            };
        }
        Ok(left)
    }

    fn parse_cmp(&mut self) -> Result<Expr> {
        let mut left = self.parse_add()?;
        loop {
            let op = if self.eat(&Kind::Lt) {
                BinOp::Lt
            } else if self.eat(&Kind::Le) {
                BinOp::Le
            } else if self.eat(&Kind::Gt) {
                BinOp::Gt
            } else if self.eat(&Kind::Ge) {
                BinOp::Ge
            } else {
                break;
            };
            let right = self.parse_add()?;
            left = Expr::Binary {
                op,
                left: Box::new(left),
                right: Box::new(right),
            };
        }
        Ok(left)
    }

    fn parse_add(&mut self) -> Result<Expr> {
        let mut left = self.parse_mul()?;
        loop {
            let op = if self.eat(&Kind::Plus) {
                BinOp::Add
            } else if self.eat(&Kind::Minus) {
                BinOp::Sub
            } else {
                break;
            };
            let right = self.parse_mul()?;
            left = Expr::Binary {
                op,
                left: Box::new(left),
                right: Box::new(right),
            };
        }
        Ok(left)
    }

    fn parse_mul(&mut self) -> Result<Expr> {
        let mut left = self.parse_unary()?;
        loop {
            let op = if self.eat(&Kind::Star) {
                BinOp::Mul
            } else if self.eat(&Kind::Slash) {
                BinOp::Div
            } else if self.eat(&Kind::Percent) {
                BinOp::Mod
            } else {
                break;
            };
            let right = self.parse_unary()?;
            left = Expr::Binary {
                op,
                left: Box::new(left),
                right: Box::new(right),
            };
        }
        Ok(left)
    }

    fn parse_unary(&mut self) -> Result<Expr> {
        if self.eat(&Kind::Minus) {
            // Fold `-<int literal>` at parse time so that
            // `-9223372036854775808` (i64::MIN) is representable;
            // the bare magnitude 2^63 is rejected in primary.
            if let Kind::Int(mag) = self.peek().clone() {
                self.pos += 1;
                if mag > 9_223_372_036_854_775_808 {
                    // Magnitude fits `u64` but not `-i64::MIN..=0`:
                    // keep it a runtime unary negation of a `u64`
                    // literal (traps for unsigned operands unless
                    // the operand is 0).
                    return Ok(Expr::Unary {
                        op: UnaryOp::Neg,
                        expr: Box::new(Expr::UInt(mag)),
                    });
                }
                let v = -(mag as i128);
                if v < i64::MIN as i128 {
                    return Err(self.err("integer literal out of range"));
                }
                return Ok(Expr::Int(v as i64));
            }
            let operand = self.parse_unary()?;
            return Ok(Expr::Unary {
                op: UnaryOp::Neg,
                expr: Box::new(operand),
            });
        }
        if self.eat(&Kind::Bang) {
            let operand = self.parse_unary()?;
            return Ok(Expr::Unary {
                op: UnaryOp::Not,
                expr: Box::new(operand),
            });
        }
        self.parse_postfix()
    }

    /// Primary expression followed by field/index/slice postfixes.
    fn parse_postfix(&mut self) -> Result<Expr> {
        let mut e = self.parse_primary()?;
        loop {
            if self.eat(&Kind::Question) {
                e = Expr::Try(Box::new(e));
            } else if self.eat(&Kind::Dot) {
                let name = self.ident()?;
                e = Expr::Field {
                    base: Box::new(e),
                    name,
                };
            } else if self.eat(&Kind::LBracket) {
                if self.eat(&Kind::DotDot) {
                    // `[..hi]` / `[..]`
                    let hi = if self.peek() == &Kind::RBracket {
                        None
                    } else {
                        Some(Box::new(self.parse_expr()?))
                    };
                    self.expect(&Kind::RBracket, "`]` after slice")?;
                    e = Expr::Slice {
                        base: Box::new(e),
                        lo: None,
                        hi,
                    };
                } else {
                    let first = self.parse_expr()?;
                    if self.eat(&Kind::DotDot) {
                        let hi = if self.peek() == &Kind::RBracket {
                            None
                        } else {
                            Some(Box::new(self.parse_expr()?))
                        };
                        self.expect(&Kind::RBracket, "`]` after slice")?;
                        e = Expr::Slice {
                            base: Box::new(e),
                            lo: Some(Box::new(first)),
                            hi,
                        };
                    } else if self.peek() == &Kind::DotDotEq {
                        return Err(self.err(
                            "inclusive slice `..=` is outside the S0 subset (use `..hi` with hi exclusive)",
                        ));
                    } else {
                        self.expect(&Kind::RBracket, "`]` after index")?;
                        e = Expr::Index {
                            base: Box::new(e),
                            index: Box::new(first),
                        };
                    }
                }
            } else {
                return Ok(e);
            }
        }
    }

    /// Sub-parse one interpolation hole's raw source as a single
    /// expression (TX-INTERP); trailing tokens (e.g. a format spec
    /// `{expr:...}`) are rejected.
    fn parse_hole(&self, src: &str) -> Result<Expr> {
        let wrap = |e: CompileError| parse_error(format!("bad interpolation hole {{{src}}}: {}", e.0), 0);
        let toks = crate::lexer::lex(src).map_err(wrap)?;
        let mut sub = Parser {
            toks,
            pos: 0,
            struct_names: self.struct_names.clone(),
        };
        let expr = sub.parse_expr().map_err(wrap)?;
        if sub.peek() != &Kind::Eof {
            return Err(parse_error(
                format!(
                    "bad interpolation hole {{{src}}}: unexpected {} (format specifiers are not supported)",
                    sub.peek().describe()
                ),
                0,
            ));
        }
        Ok(expr)
    }

    fn parse_interpolated(&self, parts: &[crate::lexer::StrPart]) -> Result<Expr> {
        let mut out: Vec<InterpPart> = Vec::new();
        for part in parts {
            match part {
                crate::lexer::StrPart::Lit(s) => out.push(InterpPart::Lit(s.clone())),
                crate::lexer::StrPart::Hole(src) => {
                    out.push(InterpPart::Hole(Box::new(self.parse_hole(src)?)))
                }
            }
        }
        Ok(Expr::Interp(out))
    }

    /// Scan `ident (("." | "::") ident)*` starting at token index
    /// `start` (which must hold the first segment) without moving
    /// `pos`. Returns `(segments, index_after_last)`.
    fn scan_path_segments(&self, start: usize) -> Option<(Vec<String>, usize)> {
        let first = match self.token_at(start).clone() {
            Kind::Ident(s) => s,
            _ => return None,
        };
        let mut segs = vec![first];
        let mut i = start + 1;
        loop {
            if *self.token_at(i) == Kind::Dot {
                match self.token_at(i + 1).clone() {
                    Kind::Ident(s) => {
                        segs.push(s);
                        i += 2;
                    }
                    _ => break,
                }
            } else if *self.token_at(i) == Kind::Colon
                && *self.token_at(i + 1) == Kind::Colon
            {
                match self.token_at(i + 2).clone() {
                    Kind::Ident(s) => {
                        segs.push(s);
                        i += 3;
                    }
                    _ => break,
                }
            } else {
                break;
            }
        }
        Some((segs, i))
    }

    /// Call arguments after the opening `(` has been consumed.
    fn parse_call_args(&mut self) -> Result<Vec<Expr>> {
        let mut args = Vec::new();
        if self.peek() != &Kind::RParen {
            loop {
                args.push(self.parse_expr()?);
                if !self.eat(&Kind::Comma) {
                    break;
                }
                if self.peek() == &Kind::RParen {
                    break;
                }
            }
        }
        self.expect(&Kind::RParen, "`)` after call arguments")?;
        Ok(args)
    }

    /// Struct-literal fields after the opening `{` has been consumed.
    fn parse_struct_lit_fields(
        &mut self,
    ) -> Result<Vec<(String, Expr)>> {
        let mut fields = Vec::new();
        if self.peek() != &Kind::RBrace {
            loop {
                let fname = self.ident()?;
                let fexpr = if self.eat(&Kind::Colon) {
                    self.parse_expr()?
                } else {
                    Expr::Var(fname.clone()) // shorthand
                };
                fields.push((fname, fexpr));
                if !self.eat(&Kind::Comma) {
                    break;
                }
                if self.peek() == &Kind::RBrace {
                    break;
                }
            }
        }
        self.expect(&Kind::RBrace, "`}` after struct literal fields")?;
        Ok(fields)
    }

    fn parse_primary(&mut self) -> Result<Expr> {
        match self.peek().clone() {
            Kind::Int(mag) => {
                self.pos += 1;
                // Magnitudes in `(i64::MAX, u64::MAX]` (including
                // exactly `2^63`) parse as `u64` literals; typing
                // sites reject them unless the expected type is
                // `u64`. `-9223372036854775808` never reaches here:
                // unary minus folds it in `parse_unary`.
                if mag > i64::MAX as u64 {
                    Ok(Expr::UInt(mag))
                } else {
                    Ok(Expr::Int(mag as i64))
                }
            }
            Kind::Str(s) => {
                self.pos += 1;
                Ok(Expr::Str(s))
            }
            Kind::StrInterp(parts) => {
                self.pos += 1;
                self.parse_interpolated(&parts)
            }
            Kind::ByteStr(bytes) => {
                self.pos += 1;
                Ok(Expr::Bytes(bytes))
            }
            Kind::Char(c) => {
                self.pos += 1;
                Ok(Expr::Char(c))
            }
            Kind::TrueLit => {
                self.pos += 1;
                Ok(Expr::Bool(true))
            }
            Kind::FalseLit => {
                self.pos += 1;
                Ok(Expr::Bool(false))
            }
            Kind::Ident(name) => {
                if OUTSIDE_SUBSET_IDENTS.contains(&name.as_str()) {
                    return Err(self.err(format!(
                        "outside the S0 subset: `{name}` is not supported (only i64/Bool/fn/if/while/return/print)"
                    )));
                }
                self.pos += 1;
                // Qualified path `a.b::item(...)` / `a.b::Struct { .. }`:
                // only committed when the path is followed by `(` (call)
                // or by `{` after a known struct name (struct literal);
                // otherwise rewind so plain field access (`p.x`) parses
                // as before.
                if let Some((segs, after)) = self.scan_path_segments(self.pos - 1) {
                    if segs.len() > 1 {
                        let joined = segs.join("::");
                        let last = segs.last().unwrap().clone();
                        if *self.token_at(after) == Kind::LBrace
                            && self.struct_names.contains(&last)
                        {
                            self.pos = after + 1; // consume `{`
                            let fields = self.parse_struct_lit_fields()?;
                            return Ok(Expr::StructLit { name: joined, fields });
                        }
                        if *self.token_at(after) == Kind::LParen {
                            self.pos = after + 1; // consume `(`
                            let args = self.parse_call_args()?;
                            return Ok(Expr::Call { name: joined, args });
                        }
                    }
                }
                if self.struct_names.contains(&name) && self.peek() == &Kind::LBrace {
                    self.pos += 1; // `{`
                    let fields = self.parse_struct_lit_fields()?;
                    return Ok(Expr::StructLit { name, fields });
                }
                if self.eat(&Kind::LParen) {
                    let args = self.parse_call_args()?;
                    Ok(Expr::Call { name, args })
                } else {
                    Ok(Expr::Var(name))
                }
            }
            Kind::Dot => {
                self.pos += 1;
                let name = self.ident()?;
                if self.eat(&Kind::LParen) {
                    let mut args = Vec::new();
                    if self.peek() != &Kind::RParen {
                        loop {
                            args.push(self.parse_expr()?);
                            if !self.eat(&Kind::Comma) {
                                break;
                            }
                            if self.peek() == &Kind::RParen {
                                break;
                            }
                        }
                    }
                    self.expect(&Kind::RParen, "`)` after constructor arguments")?;
                    Ok(Expr::Ctor {
                        name,
                        args: CtorArgs::Tuple(args),
                    })
                } else if self.peek() == &Kind::LBrace {
                    self.pos += 1;
                    let mut fields = Vec::new();
                    if self.peek() != &Kind::RBrace {
                        loop {
                            let fname = self.ident()?;
                            let fexpr = if self.eat(&Kind::Colon) {
                                self.parse_expr()?
                            } else {
                                Expr::Var(fname.clone())
                            };
                            fields.push((fname, fexpr));
                            if !self.eat(&Kind::Comma) {
                                break;
                            }
                            if self.peek() == &Kind::RBrace {
                                break;
                            }
                        }
                    }
                    self.expect(&Kind::RBrace, "`}` after constructor fields")?;
                    Ok(Expr::Ctor {
                        name,
                        args: CtorArgs::Struct(fields),
                    })
                } else {
                    Ok(Expr::Ctor {
                        name,
                        args: CtorArgs::Unit,
                    })
                }
            }
            Kind::FailKw => {
                self.pos += 1;
                let value = self.parse_expr()?;
                Ok(Expr::Fail(Box::new(value)))
            }
            Kind::MatchKw => self.parse_match(),
            Kind::LParen => {
                self.pos += 1;
                if self.eat(&Kind::RParen) {
                    return Ok(Expr::Unit);
                }
                let e = self.parse_expr()?;
                if self.peek() == &Kind::Comma {
                    return Err(self.err(
                        "outside the S0 subset: tuple expressions are not supported (only `()` grouping/unit)",
                    ));
                }
                self.expect(&Kind::RParen, "`)`")?;
                Ok(e)
            }
            Kind::LBracket => {
                self.pos += 1;
                let mut elems = Vec::new();
                if self.peek() != &Kind::RBracket {
                    loop {
                        elems.push(self.parse_expr()?);
                        if !self.eat(&Kind::Comma) {
                            break;
                        }
                        if self.peek() == &Kind::RBracket {
                            break;
                        }
                    }
                }
                self.expect(&Kind::RBracket, "`]` after array literal")?;
                Ok(Expr::ArrayLit(elems))
            }
            Kind::If => self.parse_if(),
            Kind::LBrace => Ok(Expr::Block(self.parse_block()?)),
            other => Err(self.err(format!("expected expression, found {}", other.describe()))),
        }
    }

    fn parse_match(&mut self) -> Result<Expr> {
        self.expect(&Kind::MatchKw, "`match`")?;
        let scrutinee = self.parse_expr()?;
        self.expect(&Kind::LBrace, "`{` after match scrutinee")?;
        let mut arms = Vec::new();
        while self.peek() != &Kind::RBrace {
            if self.peek() == &Kind::Eof {
                return Err(self.err("unterminated match (expected `}`)"));
            }
            let mut alternatives = vec![self.parse_pattern_single()?];
            while self.eat(&Kind::Pipe) {
                alternatives.push(self.parse_pattern_single()?);
            }
            let guard = if self.eat(&Kind::WhenKw) {
                Some(Box::new(self.parse_expr()?))
            } else {
                None
            };
            self.expect(&Kind::FatArrow, "`=>` after match pattern/guard")?;
            let result = if self.eat(&Kind::FailKw) {
                Expr::Fail(Box::new(self.parse_expr()?))
            } else {
                self.parse_expr()?
            };
            arms.push(MatchArm {
                alternatives,
                guard,
                result: Box::new(result),
            });
            if !self.eat(&Kind::Comma) {
                if self.peek() != &Kind::RBrace {
                    return Err(self.err(format!(
                        "expected `,` after match arm, found {}",
                        self.peek().describe()
                    )));
                }
            }
        }
        self.expect(&Kind::RBrace, "`}` after match arms")?;
        Ok(Expr::Match {
            scrutinee: Box::new(scrutinee),
            arms,
        })
    }

    fn parse_pattern_sub(&mut self) -> Result<Pattern> {
        let p = self.parse_pattern_single()?;
        if self.peek() == &Kind::Pipe {
            return Err(self.err(
                "outside the S0 subset: nested pattern alternatives (`|` inside a constructor/struct pattern) are not supported (arm-level `|` only)",
            ));
        }
        Ok(p)
    }

    fn parse_pattern_single(&mut self) -> Result<Pattern> {
        // `name @ pattern`
        if let Kind::Ident(name) = self.peek().clone() {
            if name != "_" && self.peek_at(1) == &Kind::At {
                self.pos += 2;
                let sub = self.parse_pattern_single()?;
                return Ok(Pattern::At {
                    name,
                    sub: Box::new(sub),
                });
            }
        }
        self.parse_pattern_core()
    }

    fn parse_struct_pattern_fields(&mut self) -> Result<(Vec<(String, Pattern)>, bool)> {
        self.expect(&Kind::LBrace, "`{`")?;
        let mut fields = Vec::new();
        let mut rest = false;
        while self.peek() != &Kind::RBrace {
            if self.peek() == &Kind::Eof {
                return Err(self.err("unterminated struct pattern"));
            }
            if self.eat(&Kind::DotDot) {
                rest = true;
                self.eat(&Kind::Comma);
                continue;
            }
            let fname = self.ident()?;
            let pat = if self.eat(&Kind::Colon) {
                self.parse_pattern_sub()?
            } else if fname == "_" {
                Pattern::Wildcard
            } else {
                Pattern::Bind(fname.clone())
            };
            fields.push((fname, pat));
            if !self.eat(&Kind::Comma) {
                break;
            }
        }
        self.expect(&Kind::RBrace, "`}` after struct pattern")?;
        Ok((fields, rest))
    }

    fn parse_pattern_core(&mut self) -> Result<Pattern> {
        match self.peek().clone() {
            Kind::Dot => {
                self.pos += 1;
                let name = self.ident()?;
                if self.eat(&Kind::LParen) {
                    let mut subs = Vec::new();
                    if self.peek() != &Kind::RParen {
                        loop {
                            subs.push(self.parse_pattern_sub()?);
                            if !self.eat(&Kind::Comma) {
                                break;
                            }
                            if self.peek() == &Kind::RParen {
                                break;
                            }
                        }
                    }
                    self.expect(&Kind::RParen, "`)` after constructor pattern arguments")?;
                    Ok(Pattern::Ctor {
                        name,
                        args: PatternCtorArgs::Tuple(subs),
                    })
                } else if self.peek() == &Kind::LBrace {
                    let (fields, rest) = self.parse_struct_pattern_fields()?;
                    Ok(Pattern::Ctor {
                        name,
                        args: PatternCtorArgs::Struct { fields, rest },
                    })
                } else {
                    Ok(Pattern::Ctor {
                        name,
                        args: PatternCtorArgs::Unit,
                    })
                }
            }
            Kind::Int(mag) => {
                self.pos += 1;
                if mag > i64::MAX as u64 {
                    Err(self.err(
                        "integer literal out of range (9223372036854775808 is only allowed as `-9223372036854775808`)",
                    ))
                } else {
                    Ok(Pattern::Int(mag as i64))
                }
            }
            Kind::Minus => {
                self.pos += 1;
                match self.peek().clone() {
                    Kind::Int(mag) => {
                        self.pos += 1;
                        let v = -(mag as i128);
                        if v < i64::MIN as i128 {
                            return Err(self.err("integer literal out of range"));
                        }
                        Ok(Pattern::Int(v as i64))
                    }
                    other => Err(self.err(format!(
                        "expected integer literal after `-` in pattern, found {}",
                        other.describe()
                    ))),
                }
            }
            Kind::Str(s) => {
                self.pos += 1;
                Ok(Pattern::Str(s))
            }
            Kind::Char(c) => {
                self.pos += 1;
                Ok(Pattern::Char(c))
            }
            Kind::StrInterp(_) => Err(self.err(
                "string interpolation is not allowed in a pattern in the S0 subset",
            )),
            Kind::ByteStr(_) => Err(self.err(
                "byte-string literals are not allowed in a pattern in the S0 subset (no `Bytes` patterns)",
            )),
            Kind::TrueLit => {
                self.pos += 1;
                Ok(Pattern::Bool(true))
            }
            Kind::FalseLit => {
                self.pos += 1;
                Ok(Pattern::Bool(false))
            }
            Kind::LParen => {
                self.pos += 1;
                if self.eat(&Kind::RParen) {
                    return Ok(Pattern::Unit);
                }
                let p = self.parse_pattern_single()?;
                if self.peek() == &Kind::Comma {
                    return Err(self.err(
                        "outside the S0 subset: tuple patterns are not supported (only `()`/grouped patterns)",
                    ));
                }
                self.expect(&Kind::RParen, "`)` after pattern")?;
                Ok(p)
            }
            Kind::Ident(name) => {
                self.pos += 1;
                if name == "_" {
                    return Ok(Pattern::Wildcard);
                }
                // Qualified `a.b::Struct { ... }` pattern.
                if let Some((segs, after)) = self.scan_path_segments(self.pos - 1) {
                    if segs.len() > 1
                        && *self.token_at(after) == Kind::LBrace
                        && self.struct_names.contains(segs.last().unwrap())
                    {
                        self.pos = after;
                        let (fields, rest) = self.parse_struct_pattern_fields()?;
                        return Ok(Pattern::Struct {
                            name: segs.join("::"),
                            fields,
                            rest,
                        });
                    }
                }
                if self.struct_names.contains(&name) && self.peek() == &Kind::LBrace {
                    let (fields, rest) = self.parse_struct_pattern_fields()?;
                    return Ok(Pattern::Struct { name, fields, rest });
                }
                Ok(Pattern::Bind(name))
            }
            other => Err(self.err(format!(
                "expected pattern, found {}",
                other.describe()
            ))),
        }
    }

    fn parse_if(&mut self) -> Result<Expr> {
        self.expect(&Kind::If, "`if`")?;
        let cond = self.parse_expr()?;
        let then = self.parse_block()?;
        let els = if self.eat(&Kind::Else) {
            if self.peek() == &Kind::If {
                Some(Else::If(Box::new(self.parse_if()?)))
            } else {
                Some(Else::Block(self.parse_block()?))
            }
        } else {
            None
        };
        Ok(Expr::If {
            cond: Box::new(cond),
            then,
            els,
        })
    }
}

pub fn parse(tokens: Vec<Token>) -> Result<Program> {
    parse_with_known_struct_names(tokens, &[])
}

/// Like [`parse`], but additionally aware of struct names declared
/// in *other* files of the same compilation unit, so a cross-file
/// struct literal/pattern (`Point { .. }`, `helper::Point { .. }`)
/// parses in the file that uses (not declares) the struct.
pub fn parse_with_known_struct_names(
    tokens: Vec<Token>,
    extra_struct_names: &[String],
) -> Result<Program> {
    let mut struct_names: Vec<String> = extra_struct_names.to_vec();
    for w in tokens.windows(2) {
        if w[0].kind == Kind::StructKw {
            if let Kind::Ident(n) = &w[1].kind {
                if !struct_names.contains(n) {
                    struct_names.push(n.clone());
                }
            }
        }
    }
    let mut p = Parser {
        toks: tokens,
        pos: 0,
        struct_names,
    };
    p.parse_program()
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::lexer::lex;

    fn parse_src(src: &str) -> Result<Program> {
        parse(lex(src)?)
    }

    #[test]
    fn fib_parses() {
        let prog = parse_src(
            "fn fib(n: i64) -> i64 { if n < 2 { return n; } \
             return fib(n - 1) + fib(n - 2); } fn main() { print(fib(10)); }",
        )
        .unwrap();
        assert_eq!(prog.fns.len(), 2);
        assert_eq!(prog.fns[0].name, "fib");
    }

    #[test]
    fn precedence_and_tail() {
        let prog = parse_src("fn main() -> i64 { 1 + 2 * 3 }").unwrap();
        match &prog.fns[0].body.tail.as_deref() {
            Some(Expr::Binary {
                op: BinOp::Add,
                right,
                ..
            }) => {
                assert!(matches!(
                    right.as_ref(),
                    Expr::Binary { op: BinOp::Mul, .. }
                ));
            }
            other => panic!("unexpected tail: {other:?}"),
        }
    }

    #[test]
    fn pub_and_use_parse() {
        let prog = parse_src(
            "use helper; use util::math as m; pub use a.b::Thing as T; \
             pub fn f(x: i64) -> i64 { return x; } \
             pub struct P { x: i64 } pub enum E { .A } \
             fn main() { print(helper::f(1)); print(a.b::f(2)); \
                         let p: m::P = m::P { x: 1 }; print(p.x); }",
        )
        .unwrap();
        assert_eq!(prog.uses.len(), 3);
        assert_eq!(prog.uses[0].path, vec!["helper".to_string()]);
        assert_eq!(prog.uses[1].path, vec!["util".to_string(), "math".to_string()]);
        assert_eq!(prog.uses[1].alias.as_deref(), Some("m"));
        assert!(prog.uses[2].is_pub);
        assert!(prog.fns[0].is_pub);
        assert!(prog.structs[0].is_pub);
        assert!(prog.enums[0].is_pub);
        // Qualified call names canonicalise to `::` spelling.
        match &prog.fns[1].body.stmts[0] {
            Stmt::ExprStmt(Expr::Call { args, .. }) => match &args[0] {
                Expr::Call { name, .. } => assert_eq!(name, "helper::f"),
                other => panic!("unexpected arg: {other:?}"),
            },
            other => panic!("unexpected stmt: {other:?}"),
        }
        assert!(parse_src("pub let x: i64 = 1; fn main() { }").is_err());
        assert!(parse_src("use helper fn main() { }").is_err());
    }

    #[test]
    fn missing_semicolon_is_parse_error() {
        assert!(parse_src("fn main() { let x: i64 = 1 print(x); }").is_err());
        assert!(parse_src("fn main() { print(1) print(2); }").is_err());
    }

    #[test]
    fn int_min_literal() {
        let prog = parse_src("fn main() { print(-9223372036854775808); }").unwrap();
        assert!(
            matches!(&prog.fns[0].body.stmts[0], Stmt::ExprStmt(Expr::Call{args, ..}) if matches!(&args[0], Expr::Int(i64::MIN)))
        );
        // Bare `2^63` parses as a `u64` magnitude; codegen rejects it
        // in unconstrained/`i64` positions (see e2e width tests).
        let prog = parse_src("fn main() { print(9223372036854775808); }").unwrap();
        assert!(matches!(
            &prog.fns[0].body.stmts[0],
            Stmt::ExprStmt(Expr::Call { args, .. }) if matches!(&args[0], Expr::UInt(9223372036854775808))
        ));
    }
}

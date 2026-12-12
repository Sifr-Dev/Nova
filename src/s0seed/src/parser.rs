//! Recursive-descent parser for the narrowed S0 subset.
//!
//! Grammar (subset of GRAMMAR v1; anything else is a parse error
//! naming the missing feature):
//!
//! ```text
//! program  := (fn_decl | struct_decl)*
//! fn_decl  := "fn" ident "(" [param ("," param)*] ")"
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
    /// Effect atoms from a trailing `!{...}`, if present. Parsed here;
    /// membership in the F0 atom whitelist is checked in codegen and
    /// effects are otherwise not enforced (documented limitation).
    pub effects: Vec<String>,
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
    /// Plain string / byte-string literal (no interpolation holes in
    /// this subset; `{` is a literal character).
    Str(String),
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
}

/// Identifiers that are keywords/features outside this subset; using
/// one as a value is rejected with a feature-naming error instead of
/// being silently treated as a variable.
const OUTSIDE_SUBSET_IDENTS: &[&str] = &[
    "impl", "trait", "type", "use", "pub", "const",
    "scope", "spawn", "select", "shield", "chan", "async", "await", "loop", "unsafe",
    "extern", "dyn", "as", "where", "ref", "move",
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
        while self.peek() != &Kind::Eof {
            if self.peek() == &Kind::StructKw {
                structs.push(self.parse_struct()?);
            } else if self.peek() == &Kind::EnumKw {
                enums.push(self.parse_enum()?);
            } else {
                fns.push(self.parse_fn()?);
            }
        }
        Ok(Program {
            fns,
            structs,
            enums,
        })
    }

    fn parse_enum(&mut self) -> Result<EnumDecl> {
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
        Ok(EnumDecl { name, variants })
    }

    fn parse_struct(&mut self) -> Result<StructDecl> {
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
        Ok(StructDecl { name, fields })
    }

    fn parse_fn(&mut self) -> Result<FnDecl> {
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
        if self.eat(&Kind::Bang) {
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
            effects,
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
        while self.peek() == &Kind::Colon && self.peek_at(1) == &Kind::Colon {
            let seg = match self.peek_at(2).clone() {
                Kind::Ident(s) => s,
                _ => return Err(self.err("expected identifier after `::` in type")),
            };
            self.pos += 3;
            name.push_str("::");
            name.push_str(&seg);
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
            "str" | "String" => Ty::Str,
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
                if self.struct_names.contains(&name) && self.peek() == &Kind::LBrace {
                    self.pos += 1; // `{`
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
                    return Ok(Expr::StructLit { name, fields });
                }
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
                    self.expect(&Kind::RParen, "`)` after call arguments")?;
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
    let mut struct_names = Vec::new();
    for w in tokens.windows(2) {
        if w[0].kind == Kind::StructKw {
            if let Kind::Ident(n) = &w[1].kind {
                struct_names.push(n.clone());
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

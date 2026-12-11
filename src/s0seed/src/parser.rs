//! Recursive-descent parser for the narrowed S0 subset.
//!
//! Grammar (subset of GRAMMAR v1; anything else is a parse error
//! naming the missing feature):
//!
//! ```text
//! program  := fn_decl*
//! fn_decl  := "fn" ident "(" [param ("," param)*] ")"
//!             ["->" ty] ["!{" ident ("," ident)* "}"] block
//! param    := ident ":" ty
//! ty       := "i64" | "Bool" | "bool" | "()" | other-ident (rejected in codegen)
//! block    := "{" stmt* [expr] "}"
//! stmt     := "let" ["mut"] ident [":" ty] "=" expr ";"
//!           | ident ("="|"+="|"-="|"*="|"/="|"%=") expr ";"
//!           | "return" [expr] ";" | "while" expr block
//!           | "break" ";" | "continue" ";" | expr [";"]
//! expr     := "||" / "&&" / "==" "!=" / "<" "<=" ">" ">=" / "+" "-"
//!             / "*" "/" "%" / unary "-" "!" / call / primary
//! primary  := int | bool | string | ident | ident "(" args ")"
//!           | "(" expr ")" | if-expr | block
//! if-expr  := "if" expr block ["else" (if-expr | block)]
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
    Bool,
    Unit,
    Other(String),
}

impl Ty {
    pub fn name(&self) -> String {
        match self {
            Ty::I64 => "i64".to_string(),
            Ty::Bool => "Bool".to_string(),
            Ty::Unit => "()".to_string(),
            Ty::Other(s) => s.clone(),
        }
    }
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
    /// `op == None` is plain `=`; otherwise compound (`+=` etc.).
    Assign {
        name: String,
        op: Option<BinOp>,
        value: Expr,
    },
    Return(Option<Expr>),
    While {
        cond: Expr,
        body: Block,
    },
    Break,
    Continue,
    ExprStmt(Expr),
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
    Bool(bool),
    /// Plain string literal (no interpolation holes in this subset).
    /// Only accepted as a `print(...)` argument (enforced in codegen).
    Str(String),
    Var(String),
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
}

/// Identifiers that are keywords/features outside this subset; using
/// one as a value is rejected with a feature-naming error instead of
/// being silently treated as a variable.
const OUTSIDE_SUBSET_IDENTS: &[&str] = &[
    "for", "in", "match", "struct", "enum", "impl", "trait", "type", "use", "pub", "const",
    "scope", "spawn", "select", "shield", "chan", "defer", "async", "await", "loop", "unsafe",
    "extern", "dyn", "as", "where", "ref", "move",
];

struct Parser {
    toks: Vec<Token>,
    pos: usize,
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
        while self.peek() != &Kind::Eof {
            fns.push(self.parse_fn()?);
        }
        Ok(Program { fns })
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
                "outside the S0 subset: tuple types are not supported (only `i64`, `Bool`, `()`)",
            ));
        }
        let mut name = self.ident()?;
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
            "Bool" | "bool" => Ty::Bool,
            "Unit" => Ty::Unit,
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
                    // Assignment / compound assignment starting with a name.
                    if let Kind::Ident(name) = self.peek().clone() {
                        if let Some(op) = self.compound_op() {
                            self.pos += 1; // name
                            self.pos += op.1; // operator tokens
                            let value = self.parse_expr()?;
                            self.expect(&Kind::Semi, "`;` after assignment (SV201)")?;
                            stmts.push(Stmt::Assign {
                                name: name.clone(),
                                op: op.0,
                                value,
                            });
                            continue;
                        }
                    }
                    let expr = self.parse_expr()?;
                    let block_like = matches!(expr, Expr::If { .. } | Expr::Block(_));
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

    /// If the tokens after an identifier at `pos` form `=` or a
    /// compound assignment operator, return `(op, token_count)`.
    fn compound_op(&self) -> Option<(Option<BinOp>, usize)> {
        match (self.peek_at(1), self.peek_at(2)) {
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
        self.parse_primary()
    }

    fn parse_primary(&mut self) -> Result<Expr> {
        match self.peek().clone() {
            Kind::Int(mag) => {
                self.pos += 1;
                if mag > i64::MAX as u64 {
                    Err(self.err(
                        "integer literal out of range (9223372036854775808 is only allowed as `-9223372036854775808`)",
                    ))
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
            Kind::LParen => {
                self.pos += 1;
                let e = self.parse_expr()?;
                self.expect(&Kind::RParen, "`)`")?;
                Ok(e)
            }
            Kind::If => self.parse_if(),
            Kind::LBrace => Ok(Expr::Block(self.parse_block()?)),
            other => Err(self.err(format!("expected expression, found {}", other.describe()))),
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
    let mut p = Parser {
        toks: tokens,
        pos: 0,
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
        assert!(parse_src("fn main() { print(9223372036854775808); }").is_err());
    }
}

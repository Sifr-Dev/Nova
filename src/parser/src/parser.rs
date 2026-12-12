//! Recursive-descent parser for the Nova minimal subset
//! (spec/GRAMMAR.md §3–§6). See README.md for the covered subset and the
//! SV201/SV202/SV203 `;` rules implemented in [`Parser::parse_block_item`].

use crate::cst::*;
use crate::error::{ParseError, Result};
use crate::lexer::{tokenize, Token, TokenKind};

pub fn parse(source: &str) -> Result<SourceFile> {
    let toks = tokenize(source)?;
    let mut p = Parser::new(toks);
    p.parse_source_file()
}

/// Effect atoms (GRAMMAR §3.2, closed set).
const EFFECT_ATOMS: &[&str] = &[
    "alloc",
    "panic",
    "sync",
    "log",
    "Suspend",
    "ClockRead",
    "EnvRead",
    "EnvWrite",
    "FsCreate",
    "FsDelete",
    "FsMetadata",
    "FsRead",
    "FsWrite",
    "IoRead",
    "IoWrite",
    "NetConnect",
    "NetListen",
    "NetRecv",
    "NetSend",
    "ProcessControl",
    "ProcessSpawn",
    "RandomRead",
    "ThreadSpawn",
];

enum BlockItem {
    Stmt(Stmt),
    Tail(Expr),
}

pub struct Parser {
    toks: Vec<Token>,
    pos: usize,
    /// Set while parsing an `if`/`while`/`for` condition or a `match`
    /// scrutinee: a `{` there opens the body block, not a struct literal.
    no_struct_lit: bool,
}

impl Parser {
    pub fn new(toks: Vec<Token>) -> Self {
        Parser {
            toks,
            pos: 0,
            no_struct_lit: false,
        }
    }

    // -- token helpers ---------------------------------------------------
    fn peek(&self) -> &Token {
        &self.toks[self.pos.min(self.toks.len() - 1)]
    }
    fn peek_at(&self, k: usize) -> &Token {
        &self.toks[(self.pos + k).min(self.toks.len() - 1)]
    }
    fn peek_kind(&self) -> TokenKind {
        self.peek().kind
    }
    fn at(&self, kind: TokenKind) -> bool {
        self.peek_kind() == kind
    }
    fn at_ident(&self, s: &str) -> bool {
        self.peek().is_ident(s)
    }
    fn bump(&mut self) -> Token {
        let t = self.peek().clone();
        if self.pos < self.toks.len() - 1 {
            self.pos += 1;
        }
        t
    }
    fn eat(&mut self, kind: TokenKind) -> bool {
        if self.at(kind) {
            self.bump();
            true
        } else {
            false
        }
    }
    fn eat_tok(&mut self, kind: TokenKind) -> Option<Token> {
        if self.at(kind) {
            Some(self.bump())
        } else {
            None
        }
    }
    fn err(&self, code: &'static str, msg: impl Into<String>) -> ParseError {
        let t = self.peek();
        ParseError::new(code, msg, t.span, t.line, t.col)
    }
    fn expect_kind(&mut self, kind: TokenKind, want: &str) -> Result<Token> {
        if self.at(kind) {
            Ok(self.bump())
        } else {
            Err(self.err(
                "SV205",
                format!(
                    "expected {want}, got {:?} ({:?})",
                    self.peek().kind,
                    self.peek().text
                ),
            ))
        }
    }
    fn expect_ident(&mut self, want: &str) -> Result<Token> {
        if self.at(TokenKind::Ident) {
            Ok(self.bump())
        } else {
            Err(self.err(
                "SV205",
                format!(
                    "expected {want}, got {:?} ({:?})",
                    self.peek().kind,
                    self.peek().text
                ),
            ))
        }
    }
    /// `>>` closes two `<` generics (GRAMMAR §1): split it in type context.
    fn eat_close_angle(&mut self) -> Result<Token> {
        if self.at(TokenKind::Gt) {
            return Ok(self.bump());
        }
        if self.at(TokenKind::Shr) {
            // Split `>>` into two single `>` tokens (GRAMMAR §1): the first
            // keeps the `>>` token's leading trivia, the second gets none,
            // so reconstruction stays lossless. Both halves must have kind
            // `Gt` or the *next* nested closer mistakes the second half for
            // a fresh `>>` (e.g. `Trait<Vec<T>>>::A` needs three closes).
            let orig = self.peek().clone();
            let mut first = orig.clone();
            first.kind = TokenKind::Gt;
            first.text = ">".into();
            first.span.end = orig.span.start + 1;
            let mut second = orig;
            second.kind = TokenKind::Gt;
            second.text = ">".into();
            second.leading_trivia.clear();
            second.span = Span {
                start: first.span.end,
                end: second.span.end,
            };
            second.col += 1;
            let idx = self.pos;
            self.toks[idx] = first;
            self.toks.insert(idx + 1, second);
            return Ok(self.bump());
        }
        Err(self.err(
            "SV205",
            format!(
                "expected `>` to close type arguments, got {:?}",
                self.peek().text
            ),
        ))
    }

    // -- `;` rules (GRAMMAR §4) -------------------------------------------
    fn expect_semi(&mut self, ctx: &str) -> Result<Token> {
        if self.at(TokenKind::Semi) {
            Ok(self.bump())
        } else {
            Err(self.err(
                "SV201",
                format!("missing `;` after {ctx} (SV201): `;` is required after simple statements; newline is insignificant (no ASI)"),
            ))
        }
    }
    fn forbid_semi_after_block(&mut self) -> Result<()> {
        if self.at(TokenKind::Semi) {
            Err(self.err("SV203", "forbidden `;` after block statement (SV203): `;` terminates only simple statements"))
        } else {
            Ok(())
        }
    }
    fn expect_block(&mut self, ctx: &str) -> Result<Block> {
        if !self.at(TokenKind::LBrace) {
            return Err(self.err(
                "SV204",
                format!(
                    "braces are mandatory: expected `{{` to open the {ctx} block, got {:?}",
                    self.peek().text
                ),
            ));
        }
        self.parse_block()
    }

    fn with_no_struct<T>(&mut self, f: impl FnOnce(&mut Self) -> Result<T>) -> Result<T> {
        let old = self.no_struct_lit;
        self.no_struct_lit = true;
        let r = f(self);
        self.no_struct_lit = old;
        r
    }

    // -- source file / declarations ---------------------------------------
    pub fn parse_source_file(&mut self) -> Result<SourceFile> {
        let mut items = Vec::new();
        while !self.at(TokenKind::Eof) {
            items.push(self.parse_decl()?);
        }
        let span = Span {
            start: 0,
            end: self.peek().span.end,
        };
        Ok(SourceFile {
            span,
            tokens: std::mem::take(&mut self.toks),
            items: {
                // `self.toks` was drained only after items stopped borrowing; restore below.
                items
            },
        })
    }

    fn parse_decl(&mut self) -> Result<Decl> {
        let visibility = self.eat_tok(TokenKind::Pub);
        match self.peek_kind() {
            TokenKind::Use => self.parse_use(visibility),
            TokenKind::Fn | TokenKind::Comptime => {
                let f = self.parse_fn(visibility)?;
                Ok(Decl::Fn(Box::new(f)))
            }
            TokenKind::Struct => self.parse_struct(visibility),
            TokenKind::Enum => self.parse_enum(visibility),
            TokenKind::TypeKw => self.parse_type_alias(visibility),
            TokenKind::Const => self.parse_const(visibility),
            TokenKind::Trait => self.parse_trait(visibility),
            TokenKind::Impl => self.parse_impl(visibility),
            TokenKind::Mod => self.parse_mod(visibility),
            _ => Err(self.err(
                "SV205",
                format!(
                    "expected a declaration, got {:?} ({:?})",
                    self.peek().kind,
                    self.peek().text
                ),
            )),
        }
    }

    fn parse_use(&mut self, visibility: Option<Token>) -> Result<Decl> {
        let kw = self.bump();
        let mut path = vec![self.expect_ident("a path after `use`")?];
        while self.eat(TokenKind::DoubleColon) {
            path.push(self.expect_ident("a path segment after `::`")?);
        }
        let alias = if self.eat(TokenKind::As) {
            Some(self.expect_ident("an identifier after `as`")?)
        } else {
            None
        };
        let semi = self.expect_semi("use declaration")?;
        let span = visibility
            .as_ref()
            .map(|t| t.span)
            .unwrap_or(kw.span)
            .join(semi.span);
        Ok(Decl::Use {
            span,
            visibility,
            kw,
            path,
            alias,
            semi,
        })
    }

    fn parse_generics(&mut self) -> Result<Vec<GenericParam>> {
        if !self.eat(TokenKind::Lt) {
            return Ok(Vec::new());
        }
        let mut out = Vec::new();
        loop {
            let name = self.expect_ident("a generic parameter name")?;
            let mut bounds = Vec::new();
            if self.eat(TokenKind::Colon) {
                bounds = self.parse_bound_list()?;
            }
            let span = bounds
                .last()
                .map(|b| name.span.join(b.span()))
                .unwrap_or(name.span);
            out.push(GenericParam { span, name, bounds });
            if !self.eat(TokenKind::Comma) {
                break;
            }
            if self.at(TokenKind::Gt) || self.at(TokenKind::Shr) {
                break;
            }
            if self.at(TokenKind::Eof) {
                break;
            }
        }
        self.eat_close_angle()?;
        Ok(out)
    }

    /// `bound-list = bound { "+" bound }`, `bound = trait-ref` (GRAMMAR §3.3).
    fn parse_bound_list(&mut self) -> Result<Vec<TraitRef>> {
        let mut out = vec![self.parse_trait_ref()?];
        while self.eat(TokenKind::Plus) {
            out.push(self.parse_trait_ref()?);
        }
        Ok(out)
    }

    /// `trait-ref = path-type | fn-trait-ref` (GRAMMAR §3.3): a path type
    /// (`Clone`, `From<E>`) or `Fn(types) [-> T] [!{effects}]`. The capital
    /// `Fn` form is a trait reference, distinct from the lowercase `fn`
    /// function *type* handled by [`Self::parse_type`]; a bare `Fn` with no
    /// following `(` is an ordinary path type.
    fn parse_trait_ref(&mut self) -> Result<TraitRef> {
        if self.at_ident("Fn") && self.peek_at(1).kind == TokenKind::LParen {
            let kw = self.bump();
            self.bump(); // (
            let mut params = Vec::new();
            if !self.at(TokenKind::RParen) {
                loop {
                    params.push(self.parse_type()?);
                    if !self.eat(TokenKind::Comma) {
                        break;
                    }
                    if self.at(TokenKind::RParen) {
                        break;
                    }
                }
            }
            let rp = self.expect_kind(TokenKind::RParen, "`)` in `Fn` trait reference")?;
            let ret = if self.eat(TokenKind::Arrow) {
                Some(Box::new(self.parse_type()?))
            } else {
                None
            };
            let (effects, _has_effect_set) = self.parse_effects()?;
            let end = effects
                .last()
                .map(|t| t.span.end)
                .unwrap_or_else(|| ret.as_ref().map(|r| r.span().end).unwrap_or(rp.span.end));
            return Ok(TraitRef::Fn {
                span: Span {
                    start: kw.span.start,
                    end,
                },
                kw,
                params,
                ret,
                effects,
            });
        }
        match self.parse_path_type()? {
            TypeExpr::Path {
                span,
                segments,
                args,
            } => Ok(TraitRef::Path {
                span,
                segments,
                args,
            }),
            other => Err(ParseError::new(
                "SV205",
                "expected a trait reference (path type or `Fn(...)`)",
                other.span(),
                self.peek().line,
                self.peek().col,
            )),
        }
    }

    fn parse_where(&mut self) -> Result<Vec<WhereBound>> {
        if !self.eat(TokenKind::Where) {
            return Ok(Vec::new());
        }
        let mut out = Vec::new();
        loop {
            let ty = self.parse_type()?;
            self.expect_kind(TokenKind::Colon, "`:` in where-bound")?;
            let bounds = self.parse_bound_list()?;
            let span = bounds
                .last()
                .map(|b| ty.span().join(b.span()))
                .unwrap_or_else(|| ty.span());
            out.push(WhereBound { span, ty, bounds });
            if self.eat(TokenKind::Comma) {
                if self.at(TokenKind::LBrace) || self.at(TokenKind::Semi) || self.at(TokenKind::Eof)
                {
                    break;
                }
            } else {
                break;
            }
        }
        Ok(out)
    }

    /// Returns `(atoms, set_was_written)`: `!{}` yields `(vec![], true)`,
    /// no `!{...}` yields `(vec![], false)` -- the distinction the checker
    /// needs (undeclared vs declared-empty effect sets).
    fn parse_effects(&mut self) -> Result<(Vec<Token>, bool)> {
        if !self.at(TokenKind::Bang) {
            return Ok((Vec::new(), false));
        }
        self.bump();
        self.expect_kind(TokenKind::LBrace, "`{` after `!` in effect set")?;
        let mut out = Vec::new();
        while !self.at(TokenKind::RBrace) {
            if self.at(TokenKind::Eof) {
                return Err(self.err("SV205", "unterminated effect set: expected `}`"));
            }
            let atom = self.expect_ident("an effect atom")?;
            if !EFFECT_ATOMS.contains(&atom.text.as_str()) {
                return Err(ParseError::new(
                    "SV205",
                    format!(
                        "unknown effect atom {:?} (GRAMMAR §3.2 closed set)",
                        atom.text
                    ),
                    atom.span,
                    atom.line,
                    atom.col,
                ));
            }
            out.push(atom);
            if !self.eat(TokenKind::Comma) {
                break;
            }
        }
        self.expect_kind(TokenKind::RBrace, "`}` to close effect set")?;
        Ok((out, true))
    }

    fn parse_fn(&mut self, visibility: Option<Token>) -> Result<FnDecl> {
        let comptime = self.eat_tok(TokenKind::Comptime);
        let head = self.parse_fn_head_rest()?;
        let body = self.expect_block("function body")?;
        let start = visibility
            .as_ref()
            .map(|t| t.span.start)
            .unwrap_or_else(|| {
                comptime
                    .as_ref()
                    .map(|t| t.span.start)
                    .unwrap_or(head.kw.span.start)
            });
        Ok(FnDecl {
            span: Span {
                start,
                end: body.span.end,
            },
            visibility,
            comptime,
            kw: head.kw,
            name: head.name,
            generics: head.generics,
            params: head.params,
            ret: head.ret,
            effects: head.effects,
            has_effect_set: head.has_effect_set,
            where_bounds: head.where_bounds,
            body,
        })
    }

    /// `fn-head` after any `[comptime]`: `fn` name generics params
    /// `[-> T] [!{effects}] [where ...]` (GRAMMAR §3.1). The caller owns
    /// what follows: a `{ body }` block (fn/impl) or a `;` (trait item).
    fn parse_fn_head_rest(&mut self) -> Result<FnHead> {
        let kw = self.expect_kind(TokenKind::Fn, "`fn`")?;
        let name = self.expect_ident("a function name")?;
        let generics = self.parse_generics()?;
        self.expect_kind(TokenKind::LParen, "`(` after function name")?;
        let mut params = Vec::new();
        if !self.at(TokenKind::RParen) {
            loop {
                params.push(self.parse_param()?);
                if !self.eat(TokenKind::Comma) {
                    break;
                }
                if self.at(TokenKind::RParen) {
                    break;
                }
            }
        }
        let rp = self.expect_kind(TokenKind::RParen, "`)` after parameters")?;
        let ret = if self.eat(TokenKind::Arrow) {
            Some(self.parse_type()?)
        } else {
            None
        };
        let (effects, has_effect_set) = self.parse_effects()?;
        let where_bounds = self.parse_where()?;
        let end = where_bounds
            .last()
            .map(|b| b.span.end)
            .or_else(|| effects.last().map(|t| t.span.end))
            .or_else(|| ret.as_ref().map(|r| r.span().end))
            .unwrap_or(rp.span.end);
        Ok(FnHead {
            span: Span {
                start: kw.span.start,
                end,
            },
            kw,
            name,
            generics,
            params,
            ret,
            effects,
            has_effect_set,
            where_bounds,
        })
    }

    fn parse_param(&mut self) -> Result<Param> {
        // receiver: [& [mut]] self
        if self.at(TokenKind::Amp) || self.at_ident("self") {
            let amp = self.eat_tok(TokenKind::Amp);
            let mutable = if amp.is_some() {
                self.eat_tok(TokenKind::Mut)
            } else {
                None
            };
            if !self.at_ident("self") {
                return Err(self.err("SV205", "expected `self` receiver parameter"));
            }
            let self_tok = self.bump();
            let start = amp
                .as_ref()
                .map(|t| t.span.start)
                .unwrap_or(self_tok.span.start);
            return Ok(Param::Receiver {
                span: Span {
                    start,
                    end: self_tok.span.end,
                },
                amp,
                mutable,
                self_tok,
            });
        }
        let mutable = self.eat_tok(TokenKind::Mut);
        let pattern = self.parse_pattern()?;
        self.expect_kind(TokenKind::Colon, "`:` before parameter type")?;
        let ty = self.parse_type()?;
        let const_tok = self.eat_tok(TokenKind::Const);
        let start = mutable
            .as_ref()
            .map(|t| t.span.start)
            .unwrap_or(pattern.span().start);
        let end = const_tok
            .as_ref()
            .map(|t| t.span.end)
            .unwrap_or(ty.span().end);
        Ok(Param::Named {
            span: Span { start, end },
            mutable,
            pattern,
            ty,
            const_tok,
        })
    }

    fn parse_field_decls_until_rbrace(&mut self) -> Result<Vec<FieldDecl>> {
        let mut fields = Vec::new();
        while !self.at(TokenKind::RBrace) {
            if self.at(TokenKind::Eof) {
                return Err(self.err("SV205", "unterminated field list: expected `}`"));
            }
            let name = self.expect_ident("a field name")?;
            self.expect_kind(TokenKind::Colon, "`:` after field name")?;
            let ty = self.parse_type()?;
            fields.push(FieldDecl {
                span: name.span.join(ty.span()),
                name,
                ty,
            });
            if !self.eat(TokenKind::Comma) {
                break;
            }
        }
        Ok(fields)
    }

    fn parse_struct(&mut self, visibility: Option<Token>) -> Result<Decl> {
        let kw = self.bump();
        let name = self.expect_ident("a struct name")?;
        let generics = self.parse_generics()?;
        let where_bounds = self.parse_where()?;
        if !self.at(TokenKind::LBrace) {
            return Err(self.err(
                "SV204",
                "braces are mandatory: expected `{` for struct body",
            ));
        }
        self.bump();
        let fields = self.parse_field_decls_until_rbrace()?;
        let rbrace = self.expect_kind(TokenKind::RBrace, "`}` to close struct body")?;
        let start = visibility
            .as_ref()
            .map(|t| t.span.start)
            .unwrap_or(kw.span.start);
        Ok(Decl::Struct {
            span: Span {
                start,
                end: rbrace.span.end,
            },
            visibility,
            kw,
            name,
            generics,
            where_bounds,
            fields,
        })
    }

    fn parse_enum(&mut self, visibility: Option<Token>) -> Result<Decl> {
        let kw = self.bump();
        let name = self.expect_ident("an enum name")?;
        let generics = self.parse_generics()?;
        let where_bounds = self.parse_where()?;
        if !self.at(TokenKind::LBrace) {
            return Err(self.err("SV204", "braces are mandatory: expected `{` for enum body"));
        }
        self.bump();
        let mut variants = Vec::new();
        while !self.at(TokenKind::RBrace) {
            if self.at(TokenKind::Eof) {
                return Err(self.err("SV205", "unterminated enum body: expected `}`"));
            }
            let dot = self.expect_kind(TokenKind::Dot, "leading `.` before enum variant name")?;
            let vname = self.expect_ident("a variant name")?;
            let mut vend = vname.span.end;
            let payload = if self.at(TokenKind::LParen) {
                self.bump();
                let mut tys = Vec::new();
                if !self.at(TokenKind::RParen) {
                    loop {
                        tys.push(self.parse_type()?);
                        if !self.eat(TokenKind::Comma) {
                            break;
                        }
                        if self.at(TokenKind::RParen) {
                            break;
                        }
                    }
                }
                let rp = self.expect_kind(TokenKind::RParen, "`)` after variant types")?;
                vend = rp.span.end;
                Some(VariantPayload::Tuple(tys))
            } else if self.at(TokenKind::LBrace) {
                self.bump();
                let fields = self.parse_field_decls_until_rbrace()?;
                let rb = self.expect_kind(TokenKind::RBrace, "`}` after variant fields")?;
                vend = rb.span.end;
                Some(VariantPayload::Struct(fields))
            } else {
                None
            };
            variants.push(Variant {
                span: Span {
                    start: dot.span.start,
                    end: vend,
                },
                dot,
                name: vname,
                payload,
            });
            if !self.eat(TokenKind::Comma) {
                break;
            }
        }
        let rbrace = self.expect_kind(TokenKind::RBrace, "`}` to close enum body")?;
        let start = visibility
            .as_ref()
            .map(|t| t.span.start)
            .unwrap_or(kw.span.start);
        Ok(Decl::Enum {
            span: Span {
                start,
                end: rbrace.span.end,
            },
            visibility,
            kw,
            name,
            generics,
            where_bounds,
            variants,
        })
    }

    fn parse_type_alias(&mut self, visibility: Option<Token>) -> Result<Decl> {
        let kw = self.bump();
        let name = self.expect_ident("a type alias name")?;
        let generics = self.parse_generics()?;
        let where_bounds = self.parse_where()?;
        self.expect_kind(TokenKind::Eq, "`=` in type alias")?;
        let ty = self.parse_type()?;
        let semi = self.expect_semi("type alias")?;
        let start = visibility
            .as_ref()
            .map(|t| t.span.start)
            .unwrap_or(kw.span.start);
        Ok(Decl::TypeAlias {
            span: Span {
                start,
                end: semi.span.end,
            },
            visibility,
            kw,
            name,
            generics,
            where_bounds,
            ty,
            semi,
        })
    }

    /// `const-decl` fields (shared by top-level `Decl::Const` and trait
    /// items, GRAMMAR §3.4/§3.5): `const` name `:` type `=` expr `;`.
    /// Returns `(span, kw, name, ty, eq, value, semi)`.
    #[allow(clippy::type_complexity)]
    fn parse_const_parts(
        &mut self,
        visibility: Option<Token>,
    ) -> Result<(Span, Token, Token, TypeExpr, Token, Expr, Token)> {
        let kw = self.bump(); // const
        let name = self.expect_ident("a const name")?;
        self.expect_kind(TokenKind::Colon, "`:` after const name")?;
        let ty = self.parse_type()?;
        let eq = self.expect_kind(TokenKind::Eq, "`=` in const declaration")?;
        let value = self.parse_expr()?;
        let semi = self.expect_semi("const declaration")?;
        let start = visibility
            .as_ref()
            .map(|t| t.span.start)
            .unwrap_or(kw.span.start);
        let span = Span {
            start,
            end: semi.span.end,
        };
        Ok((span, kw, name, ty, eq, value, semi))
    }

    fn parse_const(&mut self, visibility: Option<Token>) -> Result<Decl> {
        let (span, kw, name, ty, eq, value, semi) = self.parse_const_parts(visibility.clone())?;
        Ok(Decl::Const {
            span,
            visibility,
            kw,
            name,
            ty,
            eq,
            value,
            semi,
        })
    }

    /// `trait Name [generics] [: bounds] [where ...] { trait-items }`
    /// (GRAMMAR §3.5).
    fn parse_trait(&mut self, visibility: Option<Token>) -> Result<Decl> {
        let kw = self.bump(); // trait
        let name = self.expect_ident("a trait name")?;
        let generics = self.parse_generics()?;
        let supertraits = if self.eat(TokenKind::Colon) {
            self.parse_bound_list()?
        } else {
            Vec::new()
        };
        let where_bounds = self.parse_where()?;
        if !self.at(TokenKind::LBrace) {
            return Err(self.err(
                "SV204",
                format!(
                    "braces are mandatory: expected `{{` for trait body, got {:?}",
                    self.peek().text
                ),
            ));
        }
        self.bump(); // {
        let mut items = Vec::new();
        while !self.at(TokenKind::RBrace) {
            if self.at(TokenKind::Eof) {
                return Err(self.err("SV205", "unterminated trait body: expected `}`"));
            }
            items.push(self.parse_trait_item()?);
        }
        let rbrace = self.expect_kind(TokenKind::RBrace, "`}` to close trait body")?;
        let start = visibility
            .as_ref()
            .map(|t| t.span.start)
            .unwrap_or(kw.span.start);
        Ok(Decl::Trait {
            span: Span {
                start,
                end: rbrace.span.end,
            },
            visibility,
            kw,
            name,
            generics,
            supertraits,
            where_bounds,
            items,
        })
    }

    /// One trait item (GRAMMAR §3.5): a body-less `fn-head ;`, an
    /// associated `type Name [generics];` (no `= Type` default), or a
    /// `const-decl`. A fn body in a trait is SV205; a missing `;` SV201.
    fn parse_trait_item(&mut self) -> Result<TraitItem> {
        match self.peek_kind() {
            TokenKind::Fn => {
                let head = self.parse_fn_head_rest()?;
                if self.at(TokenKind::LBrace) {
                    return Err(self.err(
                        "SV205",
                        "trait fn items have no body: expected `;` after the fn head (GRAMMAR §3.5, no default body)",
                    ));
                }
                let semi = self.expect_semi("trait fn item")?;
                let span = Span {
                    start: head.span.start,
                    end: semi.span.end,
                };
                Ok(TraitItem::Fn {
                    span,
                    head: Box::new(head),
                    semi,
                })
            }
            TokenKind::TypeKw => {
                let kw = self.bump();
                let name = self.expect_ident("an associated type name")?;
                let generics = self.parse_generics()?;
                if self.at(TokenKind::Eq) {
                    return Err(self.err(
                        "SV205",
                        "associated types in a trait have no `= Type` default (GRAMMAR §3.5)",
                    ));
                }
                let semi = self.expect_semi("associated type declaration")?;
                let span = Span {
                    start: kw.span.start,
                    end: semi.span.end,
                };
                Ok(TraitItem::AssocType {
                    span,
                    kw,
                    name,
                    generics,
                    semi,
                })
            }
            TokenKind::Const => {
                let (span, kw, name, ty, eq, value, semi) = self.parse_const_parts(None)?;
                Ok(TraitItem::Const {
                    span,
                    visibility: None,
                    kw,
                    name,
                    ty,
                    eq,
                    value,
                    semi,
                })
            }
            TokenKind::Pub => {
                // `pub` is grammatical only on a trait `const-decl`.
                let vis = self.bump();
                if self.at(TokenKind::Const) {
                    let (span, kw, name, ty, eq, value, semi) =
                        self.parse_const_parts(Some(vis.clone()))?;
                    return Ok(TraitItem::Const {
                        span,
                        visibility: Some(vis),
                        kw,
                        name,
                        ty,
                        eq,
                        value,
                        semi,
                    });
                }
                Err(self.err(
                    "SV205",
                    "expected a trait item (`fn` head, `type`, or `const`) after `pub`",
                ))
            }
            _ => Err(self.err(
                "SV205",
                format!(
                    "expected a trait item (`fn` head, `type`, or `const`), got {:?} ({:?})",
                    self.peek().kind,
                    self.peek().text
                ),
            )),
        }
    }

    /// `impl [generics] [trait-ref for] type [where ...] { impl-items }`
    /// (GRAMMAR §3.5). The leading type is first read as a trait-ref
    /// candidate: a following `for` makes it the trait; otherwise (path
    /// types only) it is the inherent `Self` type. A candidate of any other
    /// type form is read directly as the `Self` type.
    fn parse_impl(&mut self, visibility: Option<Token>) -> Result<Decl> {
        let kw = self.bump(); // impl
        let generics = self.parse_generics()?;
        let mut trait_ref: Option<Box<TraitRef>> = None;
        let mut for_tok: Option<Token> = None;
        let ty: TypeExpr = if self.at(TokenKind::Ident) {
            let cand = self.parse_trait_ref()?;
            if self.at(TokenKind::For) {
                for_tok = Some(self.bump());
                trait_ref = Some(Box::new(cand));
                self.parse_type()?
            } else if matches!(cand, TraitRef::Fn { .. }) {
                return Err(self.err(
                    "SV205",
                    "expected `for` after the `Fn` trait reference in impl declaration",
                ));
            } else if self.at(TokenKind::LBrace)
                || self.at(TokenKind::Where)
                || self.at(TokenKind::Semi)
                || self.at(TokenKind::RBrace)
                || self.at(TokenKind::Eof)
            {
                // Inherent impl: the `{`-or-`where` check below reports
                // SV204 when the body braces are missing entirely.
                match cand {
                    TraitRef::Path {
                        span,
                        segments,
                        args,
                    } => TypeExpr::Path {
                        span,
                        segments,
                        args,
                    },
                    TraitRef::Fn { .. } => unreachable!("rejected above"),
                }
            } else {
                return Err(self.err(
                    "SV205",
                    format!(
                        "expected `for`, `where`, or `{{` after impl type, got {:?}",
                        self.peek().text
                    ),
                ));
            }
        } else {
            self.parse_type()?
        };
        let ty_box = Box::new(ty);
        let where_bounds = self.parse_where()?;
        if !self.at(TokenKind::LBrace) {
            return Err(self.err(
                "SV204",
                format!(
                    "braces are mandatory: expected `{{` for impl body, got {:?}",
                    self.peek().text
                ),
            ));
        }
        self.bump(); // {
        let mut items = Vec::new();
        while !self.at(TokenKind::RBrace) {
            if self.at(TokenKind::Eof) {
                return Err(self.err("SV205", "unterminated impl body: expected `}`"));
            }
            items.push(self.parse_impl_item()?);
        }
        let rbrace = self.expect_kind(TokenKind::RBrace, "`}` to close impl body")?;
        let start = visibility
            .as_ref()
            .map(|t| t.span.start)
            .unwrap_or(kw.span.start);
        Ok(Decl::Impl {
            span: Span {
                start,
                end: rbrace.span.end,
            },
            visibility,
            kw,
            generics,
            trait_ref,
            for_tok,
            ty: ty_box,
            where_bounds,
            items,
        })
    }

    /// One impl item (GRAMMAR §3.5): `[pub] [comptime] fn-head block`, or
    /// an associated-type binding `type Name [generics] = Type;`.
    fn parse_impl_item(&mut self) -> Result<ImplItem> {
        match self.peek_kind() {
            TokenKind::Fn | TokenKind::Comptime | TokenKind::Pub => {
                let visibility = self.eat_tok(TokenKind::Pub);
                let f = self.parse_fn(visibility)?;
                Ok(ImplItem::Fn(Box::new(f)))
            }
            TokenKind::TypeKw => {
                let kw = self.bump();
                let name = self.expect_ident("an associated type name")?;
                let generics = self.parse_generics()?;
                let eq = self.expect_kind(TokenKind::Eq, "`=` in associated type binding")?;
                let ty = self.parse_type()?;
                let semi = self.expect_semi("associated type binding")?;
                let span = Span {
                    start: kw.span.start,
                    end: semi.span.end,
                };
                Ok(ImplItem::AssocType {
                    span,
                    kw,
                    name,
                    generics,
                    eq,
                    ty,
                    semi,
                })
            }
            _ => Err(self.err(
                "SV205",
                format!(
                    "expected an impl item (`fn` or associated `type` binding), got {:?} ({:?})",
                    self.peek().kind,
                    self.peek().text
                ),
            )),
        }
    }

    /// `[pub] mod name { items }` (GRAMMAR §3). The body holds
    /// declarations (via [`Self::parse_decl`], so nesting works), not
    /// statements; it ends at `}` and takes no `;`.
    fn parse_mod(&mut self, visibility: Option<Token>) -> Result<Decl> {
        let kw = self.bump(); // mod
        let name = self.expect_ident("a module name")?;
        if !self.at(TokenKind::LBrace) {
            return Err(self.err(
                "SV204",
                format!(
                    "braces are mandatory: expected `{{` for module body, got {:?}",
                    self.peek().text
                ),
            ));
        }
        self.bump(); // {
        let mut items = Vec::new();
        while !self.at(TokenKind::RBrace) {
            if self.at(TokenKind::Eof) {
                return Err(self.err("SV205", "unterminated module body: expected `}`"));
            }
            items.push(self.parse_decl()?);
        }
        let rbrace = self.expect_kind(TokenKind::RBrace, "`}` to close module body")?;
        let start = visibility
            .as_ref()
            .map(|t| t.span.start)
            .unwrap_or(kw.span.start);
        Ok(Decl::Mod {
            span: Span {
                start,
                end: rbrace.span.end,
            },
            visibility,
            kw,
            name,
            items,
        })
    }

    // -- types -------------------------------------------------------------
    pub fn parse_type(&mut self) -> Result<TypeExpr> {
        match self.peek_kind() {
            TokenKind::Amp => {
                let amp = self.bump();
                let mutable = self.eat_tok(TokenKind::Mut);
                let inner = self.parse_type()?;
                let span = amp.span.join(inner.span());
                Ok(TypeExpr::Ref {
                    span,
                    amp,
                    mutable,
                    inner: Box::new(inner),
                })
            }
            TokenKind::Fn => {
                let kw = self.bump();
                self.expect_kind(TokenKind::LParen, "`(` in fn type")?;
                let mut params = Vec::new();
                if !self.at(TokenKind::RParen) {
                    loop {
                        params.push(self.parse_type()?);
                        if !self.eat(TokenKind::Comma) {
                            break;
                        }
                        if self.at(TokenKind::RParen) {
                            break;
                        }
                    }
                }
                self.expect_kind(TokenKind::RParen, "`)` in fn type")?;
                let ret = if self.eat(TokenKind::Arrow) {
                    Some(Box::new(self.parse_type()?))
                } else {
                    None
                };
                let (effects, _has_effect_set) = self.parse_effects()?;
                let end = effects
                    .last()
                    .map(|t| t.span.end)
                    .unwrap_or_else(|| ret.as_ref().map(|r| r.span().end).unwrap_or(kw.span.end));
                Ok(TypeExpr::Fn {
                    span: Span {
                        start: kw.span.start,
                        end,
                    },
                    params,
                    ret,
                    effects,
                })
            }
            TokenKind::LParen => {
                let lp = self.bump();
                let mut elems = Vec::new();
                if !self.at(TokenKind::RParen) {
                    loop {
                        elems.push(self.parse_type()?);
                        if !self.eat(TokenKind::Comma) {
                            break;
                        }
                        if self.at(TokenKind::RParen) {
                            break;
                        }
                    }
                }
                let rp = self.expect_kind(TokenKind::RParen, "`)` in tuple type")?;
                Ok(TypeExpr::Tuple {
                    span: lp.span.join(rp.span),
                    elems,
                })
            }
            TokenKind::Lt => {
                // projection-type = "<" type "as" trait-ref ">" "::" identifier
                let lt = self.bump();
                let self_ty = Box::new(self.parse_type()?);
                let as_tok = self.expect_kind(TokenKind::As, "`as` in projection type")?;
                let trait_ref = Box::new(self.parse_trait_ref()?);
                let gt = self.eat_close_angle()?;
                let double_colon = self.expect_kind(
                    TokenKind::DoubleColon,
                    "`::` after projection type qualifier",
                )?;
                let assoc = self.expect_ident("an associated type name after `::`")?;
                let span = lt.span.join(assoc.span);
                Ok(TypeExpr::Projection {
                    span,
                    lt,
                    self_ty,
                    as_tok,
                    trait_ref,
                    gt,
                    double_colon,
                    assoc,
                })
            }
            // `dyn` is a contextual keyword: special only in type position
            // here, an ordinary identifier everywhere else.
            TokenKind::Ident if self.at_ident("dyn") => self.parse_dyn_type(),
            TokenKind::Ident => self.parse_path_type(),
            _ => Err(self.err(
                "SV205",
                format!("expected a type, got {:?}", self.peek().text),
            )),
        }
    }

    /// `dyn-type = "dyn" trait-ref` (dynamic.md DY-DYN/DY-GRAMMAR):
    /// exactly one trait reference in v1. Bare `dyn`, multi-trait
    /// `dyn A + B`, and associated-type bindings in the trait arguments
    /// are malformed `dyn` forms, rejected here with E-DYN004 (CL-0) —
    /// use a supertrait (`dyn Both`) instead of a `+` chain, and erase
    /// to `Erased` when the concrete associated type matters. Whether a
    /// generic trait is *fully* applied (and dyn-eligibility of the
    /// trait) is semantic (CL-1, E-DYN005), not checked here.
    fn parse_dyn_type(&mut self) -> Result<TypeExpr> {
        let kw = self.bump(); // `dyn` (contextual identifier)
        let trait_ref: Box<TraitRef> = if self.at_ident("Fn")
            && self.peek_at(1).kind == TokenKind::LParen
        {
            Box::new(self.parse_trait_ref()?)
        } else {
            if !self.at(TokenKind::Ident) {
                return Err(self.err(
                        "E-DYN004",
                        "malformed `dyn` type (E-DYN004): `dyn` must be followed by exactly one trait reference (e.g. `dyn Shape`)",
                    ));
            }
            let mut segments = vec![self.expect_ident("a trait name after `dyn`")?];
            while self.eat(TokenKind::DoubleColon) {
                segments.push(self.expect_ident("a trait path segment after `::`")?);
            }
            let mut args = Vec::new();
            let mut end = segments.last().unwrap().span.end;
            if self.eat(TokenKind::Lt) {
                loop {
                    if self.at(TokenKind::Ident) && self.peek_at(1).kind == TokenKind::Eq {
                        return Err(self.err(
                                "E-DYN004",
                                "malformed `dyn` type (E-DYN004): associated-type bindings do not appear in a `dyn` type",
                            ));
                    }
                    args.push(self.parse_type_arg()?);
                    if self.at(TokenKind::Eq) {
                        return Err(self.err(
                                "E-DYN004",
                                "malformed `dyn` type (E-DYN004): associated-type bindings do not appear in a `dyn` type",
                            ));
                    }
                    if !self.eat(TokenKind::Comma) {
                        break;
                    }
                    if self.at(TokenKind::Gt) || self.at(TokenKind::Shr) {
                        break;
                    }
                }
                let gt = self.eat_close_angle()?;
                end = gt.span.end;
            }
            Box::new(TraitRef::Path {
                span: Span {
                    start: segments[0].span.start,
                    end,
                },
                segments,
                args,
            })
        };
        if self.at(TokenKind::Plus) {
            return Err(self.err(
                "E-DYN004",
                "malformed `dyn` type (E-DYN004): `dyn` takes exactly one trait in v1 (no `dyn A + B`); declare a supertrait and erase to it instead",
            ));
        }
        let span = kw.span.join(trait_ref.span());
        Ok(TypeExpr::Dyn {
            span,
            kw,
            trait_ref,
        })
    }

    /// `path-type = identifier { "::" identifier } [ "<" args ">" ]`
    /// (GRAMMAR §3.3); assumes the current token is an identifier. The
    /// shorthand `T::Assoc` parses here as a two-segment path — legality
    /// when unambiguous is semantic (§3.3), not syntactic.
    ///
    /// Indexed exception (GRAMMAR §3.3, spec/indexed.md IX-TYPE): when the
    /// final segment is one of the closed indexed builtins `Array`,
    /// `Tensor`, `Bytes`, a square-bracket argument list is accepted
    /// instead of the angle list — `Array[T, N]`, `Tensor[T, S]`,
    /// `Bytes[N]`. The element argument (first, for `Array`/`Tensor`) is
    /// an ordinary type argument; the remaining arguments (the only one,
    /// for `Bytes`) are index terms ([`Self::parse_index_term`]). Square
    /// brackets on any other path type remain an error (`[ ... ]` in
    /// type position is indexing/list syntax only, GRAMMAR §9), and the
    /// angle spelling of the indexed names is still accepted here
    /// (kind/arity checking is semantic). Bare `Bytes` (no brackets)
    /// keeps its dynamic meaning unchanged. The square list shares the
    /// `TypeExpr::Path` CST node, so `>>` splitting of nested angle
    /// arguments around an indexed argument is unaffected.
    fn parse_path_type(&mut self) -> Result<TypeExpr> {
        let mut segments = vec![self.expect_ident("a type path segment")?];
        while self.eat(TokenKind::DoubleColon) {
            segments.push(self.expect_ident("a type path segment after `::`")?);
        }
        let mut args = Vec::new();
        let mut end = segments.last().unwrap().span.end;
        let head = segments.last().unwrap().text.clone();
        let indexed = matches!(head.as_str(), "Array" | "Tensor" | "Bytes");
        if indexed && self.at(TokenKind::LBracket) {
            self.bump(); // [
            let mut pos = 0usize;
            loop {
                if pos == 0 && head != "Bytes" {
                    args.push(self.parse_type_arg()?);
                } else {
                    args.push(TypeArg::Index(Box::new(self.parse_index_term()?)));
                }
                pos += 1;
                if !self.eat(TokenKind::Comma) {
                    break;
                }
                if self.at(TokenKind::RBracket) {
                    break;
                }
            }
            let rb = self.expect_kind(
                TokenKind::RBracket,
                "`]` to close the indexed type arguments",
            )?;
            end = rb.span.end;
        } else if self.eat(TokenKind::Lt) {
            loop {
                args.push(self.parse_type_arg()?);
                if !self.eat(TokenKind::Comma) {
                    break;
                }
                if self.at(TokenKind::Gt) || self.at(TokenKind::Shr) {
                    break;
                }
            }
            let gt = self.eat_close_angle()?;
            end = gt.span.end;
        }
        let span = Span {
            start: segments[0].span.start,
            end,
        };
        Ok(TypeExpr::Path {
            span,
            segments,
            args,
        })
    }

    /// One index term (spec/indexed.md IX-IDX) in `Array[T, <here>]` /
    /// `Tensor[T, <here>]` / `Bytes[<here>]`: an integer literal (incl.
    /// the `-1` const-expr spelling), `true`/`false`, a `.Ctor`, a binder
    /// identifier, `Succ(term)`, or a Shape — a `(...)` tuple (`()`,
    /// `(N)`, `(2, 3)`) or a `[...]` list (`[2, 3]`). No infix operators:
    /// `N + 1` stops at `N` and the caller then fails on `+`. Kind
    /// checking (`Tensor[T, 3]`, negative/float/runtime terms) is
    /// semantic (NOVA-I001/I002/I005), not done here beyond what
    /// tokenizes as a term.
    fn parse_index_term(&mut self) -> Result<IndexTerm> {
        match self.peek_kind() {
            TokenKind::Int => {
                let t = self.bump();
                Ok(IndexTerm::Const {
                    span: t.span,
                    text: t.text.clone(),
                })
            }
            TokenKind::Minus if self.peek_at(1).kind == TokenKind::Int => {
                let m = self.bump();
                let n = self.bump();
                Ok(IndexTerm::Const {
                    span: m.span.join(n.span),
                    text: format!("{}{}", m.text, n.text),
                })
            }
            TokenKind::True | TokenKind::False => {
                let t = self.bump();
                Ok(IndexTerm::Const {
                    span: t.span,
                    text: t.text.clone(),
                })
            }
            TokenKind::Dot => {
                let dot = self.bump();
                let name = self.expect_ident("an enum index name after `.`")?;
                Ok(IndexTerm::Const {
                    span: dot.span.join(name.span),
                    text: format!(".{}", name.text),
                })
            }
            TokenKind::LParen | TokenKind::LBracket => {
                let open = self.bump();
                let bracketed = open.kind == TokenKind::LBracket;
                let close = if bracketed {
                    TokenKind::RBracket
                } else {
                    TokenKind::RParen
                };
                let mut elems = Vec::new();
                if !self.at(close) {
                    loop {
                        elems.push(self.parse_index_term()?);
                        if !self.eat(TokenKind::Comma) {
                            break;
                        }
                        if self.at(close) {
                            break;
                        }
                    }
                }
                let close_tok = self.expect_kind(
                    close,
                    if bracketed {
                        "`]` to close the shape"
                    } else {
                        "`)` to close the shape"
                    },
                )?;
                Ok(IndexTerm::Shape {
                    span: open.span.join(close_tok.span),
                    elems,
                })
            }
            TokenKind::Ident
                if self.at_ident("Succ") && self.peek_at(1).kind == TokenKind::LParen =>
            {
                let kw = self.bump();
                self.bump(); // (
                let inner = self.parse_index_term()?;
                let rp = self.expect_kind(TokenKind::RParen, "`)` after `Succ(..)`")?;
                Ok(IndexTerm::Succ {
                    span: kw.span.join(rp.span),
                    kw,
                    inner: Box::new(inner),
                })
            }
            TokenKind::Ident => {
                let tok = self.bump();
                Ok(IndexTerm::Binder {
                    span: tok.span,
                    tok,
                })
            }
            _ => Err(self.err(
                "SV205",
                format!(
                    "expected an index term (literal, binder, `Succ(..)`, or shape), got {:?}",
                    self.peek().text
                ),
            )),
        }
    }

    fn parse_type_arg(&mut self) -> Result<TypeArg> {
        if self.at(TokenKind::Int) {
            let t = self.bump();
            return Ok(TypeArg::Const {
                span: t.span,
                text: t.text.clone(),
            });
        }
        if self.at(TokenKind::Minus) && self.peek_at(1).kind == TokenKind::Int {
            let m = self.bump();
            let n = self.bump();
            return Ok(TypeArg::Const {
                span: m.span.join(n.span),
                text: format!("{}{}", m.text, n.text),
            });
        }
        Ok(TypeArg::Type(Box::new(self.parse_type()?)))
    }

    /// Speculatively parse `[ type {',' type} [','] ]` at the current `[`
    /// for a square-bracket generic *call* (`reshape[Target](x)`,
    /// `reshape_checked[Target](x)`; GRAMMAR §3.3 indexed exception,
    /// spec/indexed.md IX-CONV). Kept only when a genuine type argument
    /// was parsed and a call `(` follows the `]`; otherwise the token
    /// stream (including any `>>` splits made while parsing the target)
    /// and the position are restored and `None` returned, so `[` keeps
    /// its indexing meaning (`reshape[0](x)` stays index-then-call).
    fn try_square_type_args(&mut self) -> Option<Vec<TypeArg>> {
        let save_toks = self.toks.clone();
        let save = self.pos;
        let restore = |p: &mut Self| {
            p.toks = save_toks.clone();
            p.pos = save;
        };
        self.bump(); // [
        let mut args = Vec::new();
        loop {
            match self.parse_type_arg() {
                Ok(a) => args.push(a),
                Err(_) => {
                    restore(self);
                    return None;
                }
            }
            if !self.eat(TokenKind::Comma) {
                break;
            }
            if self.at(TokenKind::RBracket) {
                break;
            }
        }
        if self.expect_kind(TokenKind::RBracket, "`]`").is_err()
            || !self.at(TokenKind::LParen)
            || !args.iter().any(|a| matches!(a, TypeArg::Type(_)))
        {
            restore(self);
            return None;
        }
        Some(args)
    }

    /// Speculatively parse `< type-arg {',' type-arg} [','] >` at the current
    /// `<`. On any failure the token position is restored and `None` returned,
    /// so callers can reinterpret `<` as the comparison operator.
    fn try_type_args(&mut self) -> Option<Vec<TypeArg>> {
        let save = self.pos;
        self.bump(); // <
        let mut args = Vec::new();
        loop {
            match self.parse_type_arg() {
                Ok(a) => args.push(a),
                Err(_) => {
                    self.pos = save;
                    return None;
                }
            }
            if !self.eat(TokenKind::Comma) {
                break;
            }
            if self.at(TokenKind::Gt) || self.at(TokenKind::Shr) {
                break;
            }
        }
        match self.eat_close_angle() {
            Ok(_) => Some(args),
            Err(_) => {
                self.pos = save;
                None
            }
        }
    }

    // -- blocks & statements ------------------------------------------------
    pub fn parse_block(&mut self) -> Result<Block> {
        let lbrace = self.expect_kind(TokenKind::LBrace, "`{`")?;
        self.parse_block_after_lbrace(lbrace)
    }

    /// Block contents after an already-consumed `{` (shared by
    /// [`Self::parse_block`] and trailing-call blocks, whose optional
    /// `|params|` header sits between the brace and the contents).
    fn parse_block_after_lbrace(&mut self, lbrace: Token) -> Result<Block> {
        let mut stmts = Vec::new();
        let mut tail: Option<Box<Expr>> = None;
        loop {
            if self.at(TokenKind::RBrace) {
                break;
            }
            if self.at(TokenKind::Eof) {
                return Err(self.err("SV205", "unterminated block: expected `}`"));
            }
            if self.at(TokenKind::Semi) {
                return Err(self.err("SV202", "empty statement: a lone `;` is invalid (SV202)"));
            }
            match self.parse_block_item()? {
                BlockItem::Stmt(s) => stmts.push(s),
                BlockItem::Tail(e) => {
                    tail = Some(Box::new(e));
                    break;
                }
            }
        }
        let rbrace = self.expect_kind(TokenKind::RBrace, "`}` to close block")?;
        Ok(Block {
            span: lbrace.span.join(rbrace.span),
            lbrace,
            stmts,
            tail,
            rbrace,
        })
    }

    fn parse_block_item(&mut self) -> Result<BlockItem> {
        match self.peek_kind() {
            TokenKind::Let => Ok(BlockItem::Stmt(self.parse_let()?)),
            TokenKind::Return => {
                let kw = self.bump();
                if self.at(TokenKind::Semi) {
                    let semi = self.bump();
                    let span = kw.span.join(semi.span);
                    return Ok(BlockItem::Stmt(Stmt::Return {
                        span,
                        kw,
                        value: None,
                        semi,
                    }));
                }
                if self.at(TokenKind::RBrace) {
                    return Err(self.err("SV201", "missing `;` after `return` (SV201)"));
                }
                let value = self.parse_expr()?;
                let semi = self.expect_semi("return statement")?;
                let span = kw.span.join(semi.span);
                Ok(BlockItem::Stmt(Stmt::Return {
                    span,
                    kw,
                    value: Some(value),
                    semi,
                }))
            }
            TokenKind::Fail => {
                let kw = self.bump();
                let value = self.parse_expr()?;
                let semi = self.expect_semi("`fail` statement")?;
                let span = kw.span.join(semi.span);
                Ok(BlockItem::Stmt(Stmt::Fail {
                    span,
                    kw,
                    value,
                    semi,
                }))
            }
            TokenKind::Break | TokenKind::Continue => {
                let kw = self.bump();
                let is_break = kw.kind == TokenKind::Break;
                let semi = self.expect_semi(if is_break {
                    "`break` statement"
                } else {
                    "`continue` statement"
                })?;
                let span = kw.span.join(semi.span);
                Ok(BlockItem::Stmt(if is_break {
                    Stmt::Break { span, kw, semi }
                } else {
                    Stmt::Continue { span, kw, semi }
                }))
            }
            TokenKind::Defer => {
                let kw = self.bump();
                if self.at(TokenKind::LBrace) {
                    let body = self.parse_block()?;
                    self.forbid_semi_after_block()?;
                    let span = Span {
                        start: kw.span.start,
                        end: body.span.end,
                    };
                    return Ok(BlockItem::Stmt(Stmt::DeferBlock {
                        span,
                        kw,
                        body: Box::new(body),
                    }));
                }
                let value = self.parse_expr()?;
                let semi = self.expect_semi("`defer` statement")?;
                let span = kw.span.join(semi.span);
                Ok(BlockItem::Stmt(Stmt::DeferExpr {
                    span,
                    kw,
                    value,
                    semi,
                }))
            }
            _ => {
                let expr = self.parse_expr()?;
                // assignment: place assign-op expr ;
                if matches!(
                    self.peek_kind(),
                    TokenKind::Eq
                        | TokenKind::PlusEq
                        | TokenKind::MinusEq
                        | TokenKind::StarEq
                        | TokenKind::SlashEq
                        | TokenKind::PercentEq
                ) {
                    let op = self.bump();
                    let value = self.parse_expr()?;
                    let semi = self.expect_semi("assignment statement")?;
                    let span = expr.span().join(semi.span);
                    return Ok(BlockItem::Stmt(Stmt::Assign {
                        span,
                        place: expr,
                        op,
                        value,
                        semi,
                    }));
                }
                if expr.is_block_headed() {
                    self.forbid_semi_after_block()?;
                    if self.at(TokenKind::RBrace) {
                        return Ok(BlockItem::Tail(expr));
                    }
                    return Ok(BlockItem::Stmt(Stmt::BlockStmt(expr)));
                }
                if self.at(TokenKind::Semi) {
                    let semi = self.bump();
                    let span = expr.span().join(semi.span);
                    return Ok(BlockItem::Stmt(Stmt::ExprStmt { span, expr, semi }));
                }
                if self.at(TokenKind::RBrace) {
                    return Ok(BlockItem::Tail(expr));
                }
                Err(self.err(
                    "SV201",
                    "missing `;` after expression statement (SV201): `;` is required after simple statements; newline is insignificant (no ASI)",
                ))
            }
        }
    }

    fn parse_let(&mut self) -> Result<Stmt> {
        let kw = self.bump(); // let
        let mutable = self.eat_tok(TokenKind::Mut);
        let pattern = self.parse_pattern()?;
        let ty = if self.eat(TokenKind::Colon) {
            Some(self.parse_type()?)
        } else {
            None
        };
        let eq = self.expect_kind(TokenKind::Eq, "`=` in let statement")?;
        let value = self.parse_expr()?;
        let semi = self.expect_semi("let statement")?;
        let start = kw.span.start;
        Ok(Stmt::Let {
            span: Span {
                start,
                end: semi.span.end,
            },
            kw,
            mutable,
            pattern,
            ty,
            eq,
            value,
            semi,
        })
    }

    // -- patterns ------------------------------------------------------------
    pub fn parse_pattern(&mut self) -> Result<Pattern> {
        match self.peek_kind() {
            TokenKind::Amp | TokenKind::Inout | TokenKind::Move => {
                let mode_tok = self.bump();
                let mode = match mode_tok.kind {
                    TokenKind::Amp => PatternMode::Ref,
                    TokenKind::Inout => PatternMode::Inout,
                    _ => PatternMode::Move,
                };
                let inner = self.parse_pattern()?;
                let span = mode_tok.span.join(inner.span());
                Ok(Pattern::Mode {
                    span,
                    mode,
                    mode_tok,
                    inner: Box::new(inner),
                })
            }
            _ => self.parse_pattern_core_with_bind(),
        }
    }

    fn parse_pattern_core_with_bind(&mut self) -> Result<Pattern> {
        let core = self.parse_pattern_core()?;
        if self.at(TokenKind::At) {
            return match core {
                Pattern::Binding { tok, .. } => {
                    self.bump(); // @
                    let inner = self.parse_pattern()?;
                    let span = tok.span.join(inner.span());
                    Ok(Pattern::Bind {
                        span,
                        name: tok,
                        inner: Box::new(inner),
                    })
                }
                other => Err(ParseError::new(
                    "SV205",
                    format!(
                        "@ binding needs a plain identifier before `@`, got pattern at {:?}",
                        other.span()
                    ),
                    other.span(),
                    self.peek().line,
                    self.peek().col,
                )),
            };
        }
        Ok(core)
    }

    fn parse_pattern_core(&mut self) -> Result<Pattern> {
        match self.peek_kind() {
            TokenKind::Dot => {
                let dot = self.bump();
                let name = self.expect_ident("a constructor name after `.`")?;
                let mut end = name.span.end;
                let args = if self.at(TokenKind::LParen) {
                    let lp = self.bump();
                    let mut elems = Vec::new();
                    if !self.at(TokenKind::RParen) {
                        loop {
                            elems.push(self.parse_pattern_or_rest()?);
                            if !self.eat(TokenKind::Comma) {
                                break;
                            }
                            if self.at(TokenKind::RParen) {
                                break;
                            }
                        }
                    }
                    let rp = self.expect_kind(
                        TokenKind::RParen,
                        "`)` after constructor pattern arguments",
                    )?;
                    end = rp.span.end;
                    Some(CtorArgs::Tuple {
                        span: lp.span.join(rp.span),
                        elems,
                    })
                } else if self.at(TokenKind::LBrace) {
                    let (fields, rest, fspan) = self.parse_struct_pat_fields()?;
                    end = fspan.end;
                    Some(CtorArgs::Struct {
                        span: fspan,
                        fields,
                        rest,
                    })
                } else {
                    None
                };
                Ok(Pattern::Ctor {
                    span: Span {
                        start: dot.span.start,
                        end,
                    },
                    dot,
                    name,
                    args,
                })
            }
            TokenKind::LParen => {
                let lp = self.bump();
                let mut elems = Vec::new();
                if !self.at(TokenKind::RParen) {
                    loop {
                        elems.push(self.parse_pattern()?);
                        if !self.eat(TokenKind::Comma) {
                            break;
                        }
                        if self.at(TokenKind::RParen) {
                            break;
                        }
                    }
                }
                let rp = self.expect_kind(TokenKind::RParen, "`)` after tuple pattern")?;
                Ok(Pattern::Tuple {
                    span: lp.span.join(rp.span),
                    elems,
                })
            }
            TokenKind::Int
            | TokenKind::Str
            | TokenKind::CharLit
            | TokenKind::True
            | TokenKind::False => {
                let tok = self.bump();
                Ok(Pattern::Literal {
                    span: tok.span,
                    tok,
                })
            }
            TokenKind::Float => {
                Err(self.err("SV205", "float literals are not patterns (GRAMMAR §5.1)"))
            }
            TokenKind::Ident => {
                if self.at_ident("_") {
                    let tok = self.bump();
                    return Ok(Pattern::Wildcard {
                        span: tok.span,
                        tok,
                    });
                }
                let mut path = vec![self.bump()];
                while self.eat(TokenKind::DoubleColon) {
                    path.push(self.expect_ident("a path segment after `::`")?);
                }
                if self.at(TokenKind::LBrace) {
                    let (fields, rest, fspan) = self.parse_struct_pat_fields()?;
                    let span = path[0].span.join(fspan);
                    return Ok(Pattern::Struct {
                        span,
                        path,
                        fields,
                        rest,
                    });
                }
                if path.len() == 1 {
                    let tok = path.remove(0);
                    return Ok(Pattern::Binding {
                        span: tok.span,
                        tok,
                    });
                }
                Err(self.err(
                    "SV205",
                    "multi-segment pattern path needs `.Ctor` form or struct fields `{ ... }`",
                ))
            }
            _ => Err(self.err(
                "SV205",
                format!("expected a pattern, got {:?}", self.peek().text),
            )),
        }
    }

    fn parse_pattern_or_rest(&mut self) -> Result<Pattern> {
        if self.at(TokenKind::DotDot) {
            let tok = self.bump();
            return Ok(Pattern::Wildcard {
                span: tok.span,
                tok,
            });
        }
        self.parse_pattern()
    }

    /// Parses `{ field patterns [,] [..] }`; assumes current token is `{`.
    fn parse_struct_pat_fields(&mut self) -> Result<(Vec<StructPatField>, bool, Span)> {
        let lb = self.expect_kind(TokenKind::LBrace, "`{`")?;
        let mut fields = Vec::new();
        let mut rest = false;
        loop {
            if self.at(TokenKind::RBrace) {
                break;
            }
            if self.at(TokenKind::Eof) {
                return Err(self.err("SV205", "unterminated struct pattern: expected `}`"));
            }
            if self.at(TokenKind::DotDot) {
                self.bump();
                rest = true;
                self.eat(TokenKind::Comma);
                break;
            }
            let (name, pattern) =
                if self.at(TokenKind::Ident) && self.peek_at(1).kind == TokenKind::Colon {
                    let n = self.bump();
                    self.bump(); // :
                    let p = self.parse_pattern()?;
                    (Some(n), p)
                } else {
                    (None, self.parse_pattern()?)
                };
            let start = name
                .as_ref()
                .map(|t| t.span.start)
                .unwrap_or(pattern.span().start);
            fields.push(StructPatField {
                span: Span {
                    start,
                    end: pattern.span().end,
                },
                name,
                pattern,
            });
            if !self.eat(TokenKind::Comma) {
                break;
            }
        }
        let rb = self.expect_kind(TokenKind::RBrace, "`}` to close struct pattern")?;
        Ok((fields, rest, lb.span.join(rb.span)))
    }

    // -- expressions ---------------------------------------------------------
    pub fn parse_expr(&mut self) -> Result<Expr> {
        self.parse_range()
    }

    fn can_start_expr(&self) -> bool {
        !matches!(
            self.peek_kind(),
            TokenKind::RBrace
                | TokenKind::RParen
                | TokenKind::RBracket
                | TokenKind::Comma
                | TokenKind::Semi
                | TokenKind::FatArrow
                | TokenKind::Colon
                | TokenKind::Eof
        )
    }

    fn parse_range(&mut self) -> Result<Expr> {
        if self.at(TokenKind::DotDot) || self.at(TokenKind::DotDotEq) {
            let op = self.bump();
            let inclusive = op.kind == TokenKind::DotDotEq;
            let end = if self.can_start_expr() {
                Some(Box::new(self.parse_logic_or()?))
            } else {
                None
            };
            let span = end
                .as_ref()
                .map(|e| op.span.join(e.span()))
                .unwrap_or(op.span);
            return Ok(Expr::Range {
                span,
                start: None,
                end,
                inclusive,
                op,
            });
        }
        let left = self.parse_logic_or()?;
        if self.at(TokenKind::DotDot) || self.at(TokenKind::DotDotEq) {
            let op = self.bump();
            let inclusive = op.kind == TokenKind::DotDotEq;
            let end = if self.can_start_expr() {
                Some(Box::new(self.parse_logic_or()?))
            } else {
                None
            };
            let span = end
                .as_ref()
                .map(|e| left.span().join(e.span()))
                .unwrap_or_else(|| left.span().join(op.span));
            return Ok(Expr::Range {
                span,
                start: Some(Box::new(left)),
                end,
                inclusive,
                op,
            });
        }
        Ok(left)
    }

    fn binary_left(
        &mut self,
        mut sub: impl FnMut(&mut Self) -> Result<Expr>,
        ops: &[TokenKind],
    ) -> Result<Expr> {
        let mut left = sub(self)?;
        while ops.contains(&self.peek_kind()) {
            let op = self.bump();
            let right = sub(self)?;
            let span = left.span().join(right.span());
            left = Expr::Binary {
                span,
                op,
                left: Box::new(left),
                right: Box::new(right),
            };
        }
        Ok(left)
    }

    fn parse_logic_or(&mut self) -> Result<Expr> {
        self.binary_left(Self::parse_logic_and, &[TokenKind::OrOr])
    }
    fn parse_logic_and(&mut self) -> Result<Expr> {
        self.binary_left(Self::parse_equality, &[TokenKind::AndAnd])
    }
    fn parse_equality(&mut self) -> Result<Expr> {
        let left = self.parse_bitwise_or()?;
        if matches!(
            self.peek_kind(),
            TokenKind::EqEq
                | TokenKind::NotEq
                | TokenKind::Lt
                | TokenKind::LtEq
                | TokenKind::Gt
                | TokenKind::GtEq
        ) {
            let op = self.bump();
            let right = self.parse_bitwise_or()?;
            if matches!(
                self.peek_kind(),
                TokenKind::EqEq
                    | TokenKind::NotEq
                    | TokenKind::Lt
                    | TokenKind::LtEq
                    | TokenKind::Gt
                    | TokenKind::GtEq
            ) {
                return Err(self.err(
                    "SV205",
                    "comparison operators are non-associative (GRAMMAR §5)",
                ));
            }
            let span = left.span().join(right.span());
            return Ok(Expr::Binary {
                span,
                op,
                left: Box::new(left),
                right: Box::new(right),
            });
        }
        Ok(left)
    }
    fn parse_bitwise_or(&mut self) -> Result<Expr> {
        self.binary_left(Self::parse_bitwise_xor, &[TokenKind::Pipe])
    }
    fn parse_bitwise_xor(&mut self) -> Result<Expr> {
        self.binary_left(Self::parse_bitwise_and, &[TokenKind::Caret])
    }
    fn parse_bitwise_and(&mut self) -> Result<Expr> {
        self.binary_left(Self::parse_shift, &[TokenKind::Amp])
    }
    fn parse_shift(&mut self) -> Result<Expr> {
        self.binary_left(Self::parse_additive, &[TokenKind::Shl, TokenKind::Shr])
    }
    fn parse_additive(&mut self) -> Result<Expr> {
        self.binary_left(
            Self::parse_multiplicative,
            &[TokenKind::Plus, TokenKind::Minus],
        )
    }
    fn parse_multiplicative(&mut self) -> Result<Expr> {
        self.binary_left(
            Self::parse_cast,
            &[TokenKind::Star, TokenKind::Slash, TokenKind::Percent],
        )
    }

    /// The cast operator at the current token, if any (dynamic.md
    /// DY-CAST): `is` is a contextual identifier, `as`/`as?`/`as!` are
    /// dedicated tokens.
    fn cast_op_at_peek(&self) -> Option<CastOp> {
        match self.peek_kind() {
            TokenKind::As => Some(CastOp::As),
            TokenKind::AsQuestion => Some(CastOp::AsQuestion),
            TokenKind::AsBang => Some(CastOp::AsBang),
            TokenKind::Ident if self.at_ident("is") => Some(CastOp::Is),
            _ => None,
        }
    }

    /// Cast level (dynamic.md DY-CAST): `postfix/unary-expr cast-op type`.
    /// Sits above unary (so `&rect as dyn Shape` casts the whole `&rect`)
    /// and below multiplicative/binary; the source already consumed any
    /// call/index/field/`?` postfixes. Non-associative: a second cast
    /// operator in the same expression is E-DYN008 (spec stages it CL-1
    /// for the checker; the chained form is rejected here instead).
    fn parse_cast(&mut self) -> Result<Expr> {
        let expr = self.parse_unary()?;
        let Some(op) = self.cast_op_at_peek() else {
            return Ok(expr);
        };
        let op_tok = self.bump();
        let ty = self.parse_type()?;
        if self.cast_op_at_peek().is_some() {
            return Err(self.err(
                "E-DYN008",
                "chained casts are not allowed (E-DYN008): casts do not chain; use an intermediate binding",
            ));
        }
        let span = expr.span().join(ty.span());
        Ok(Expr::Cast {
            span,
            expr: Box::new(expr),
            op,
            op_tok,
            ty: Box::new(ty),
        })
    }

    fn parse_unary(&mut self) -> Result<Expr> {
        match self.peek_kind() {
            TokenKind::Minus | TokenKind::Bang => {
                let op = self.bump();
                let operand = self.parse_unary()?;
                let span = op.span.join(operand.span());
                Ok(Expr::Unary {
                    span,
                    op,
                    mutable: None,
                    operand: Box::new(operand),
                })
            }
            TokenKind::Amp => {
                let op = self.bump();
                let mutable = self.eat_tok(TokenKind::Mut);
                let operand = self.parse_unary()?;
                let span = op.span.join(operand.span());
                Ok(Expr::Unary {
                    span,
                    op,
                    mutable,
                    operand: Box::new(operand),
                })
            }
            _ => self.parse_postfix(),
        }
    }

    fn parse_postfix(&mut self) -> Result<Expr> {
        let mut expr = self.parse_primary()?;
        loop {
            match self.peek_kind() {
                TokenKind::LParen => {
                    self.bump();
                    let mut args = Vec::new();
                    if !self.at(TokenKind::RParen) {
                        loop {
                            args.push(self.parse_call_arg()?);
                            if !self.eat(TokenKind::Comma) {
                                break;
                            }
                            if self.at(TokenKind::RParen) {
                                break;
                            }
                        }
                    }
                    let rp = self.expect_kind(TokenKind::RParen, "`)` after call arguments")?;
                    let span = expr.span().join(rp.span);
                    expr = Expr::Call {
                        span,
                        callee: Box::new(expr),
                        args,
                    };
                }
                // Trailing closure (GRAMMAR §5 postfix-op =
                // `call-args [trailing-closure]`): only a just-parsed
                // call may take a following `{...}` block — never a
                // bare primary, field, index, or group. While
                // `no_struct_lit` is set (an if/while/for condition or
                // match scrutinee) the `{` opens the following body /
                // arms instead, so it is left unconsumed here.
                TokenKind::LBrace if matches!(expr, Expr::Call { .. }) && !self.no_struct_lit => {
                    expr = self.parse_trailing_call(expr)?;
                }
                TokenKind::LBracket => {
                    self.bump();
                    if self.at(TokenKind::DotDot) || self.at(TokenKind::DotDotEq) {
                        let op = self.bump();
                        let inclusive = op.kind == TokenKind::DotDotEq;
                        let end = if self.at(TokenKind::RBracket) {
                            None
                        } else {
                            Some(Box::new(self.parse_logic_or()?))
                        };
                        let rb = self.expect_kind(TokenKind::RBracket, "`]` after slice")?;
                        let span = expr.span().join(rb.span);
                        expr = Expr::Slice {
                            span,
                            base: Box::new(expr),
                            start: None,
                            end,
                            inclusive,
                        };
                    } else {
                        let first = self.parse_logic_or()?;
                        if self.at(TokenKind::DotDot) || self.at(TokenKind::DotDotEq) {
                            let op = self.bump();
                            let inclusive = op.kind == TokenKind::DotDotEq;
                            let end = if self.at(TokenKind::RBracket) {
                                None
                            } else {
                                Some(Box::new(self.parse_logic_or()?))
                            };
                            let rb = self.expect_kind(TokenKind::RBracket, "`]` after slice")?;
                            let span = expr.span().join(rb.span);
                            expr = Expr::Slice {
                                span,
                                base: Box::new(expr),
                                start: Some(Box::new(first)),
                                end,
                                inclusive,
                            };
                        } else if self.at(TokenKind::Comma) {
                            // Multi-dimensional index `t[i, j, ...]`
                            // (spec/indexed.md IX-OPS; needed by
                            // first10/07 and exercises 15-16).
                            let mut indices = vec![first];
                            while self.eat(TokenKind::Comma) {
                                if self.at(TokenKind::RBracket) {
                                    break;
                                }
                                indices.push(self.parse_logic_or()?);
                            }
                            let rb = self.expect_kind(TokenKind::RBracket, "`]` after index")?;
                            let span = expr.span().join(rb.span);
                            expr = Expr::MultiIndex {
                                span,
                                base: Box::new(expr),
                                indices,
                            };
                        } else {
                            let rb = self.expect_kind(TokenKind::RBracket, "`]` after index")?;
                            let span = expr.span().join(rb.span);
                            expr = Expr::Index {
                                span,
                                base: Box::new(expr),
                                index: Box::new(first),
                            };
                        }
                    }
                }
                TokenKind::Dot => {
                    let dot = self.bump();
                    if !matches!(self.peek_kind(), TokenKind::Ident | TokenKind::Int) {
                        return Err(self.err(
                            "SV205",
                            format!(
                                "expected a field/method name after `.`, got {:?}",
                                self.peek().text
                            ),
                        ));
                    }
                    let name = self.bump();
                    // `.m<T>(...)` method type arguments (GRAMMAR §5): keep only
                    // when the following token can continue an expression,
                    // otherwise `<` is a comparison (backtrack).
                    let mut type_args = Vec::new();
                    let mut end = name.span.end;
                    if self.at(TokenKind::Lt) {
                        let save = self.pos;
                        if let Some(args) = self.try_type_args() {
                            let follows = !matches!(
                                self.peek_kind(),
                                TokenKind::Ident
                                    | TokenKind::Int
                                    | TokenKind::Float
                                    | TokenKind::Str
                                    | TokenKind::CharLit
                                    | TokenKind::ByteStr
                                    | TokenKind::True
                                    | TokenKind::False
                            );
                            if follows {
                                end = self.toks[self.pos - 1].span.end;
                                type_args = args;
                            } else {
                                self.pos = save;
                            }
                        }
                    }
                    let span = Span {
                        start: expr.span().start,
                        end,
                    };
                    expr = Expr::Field {
                        span,
                        base: Box::new(expr),
                        dot,
                        name,
                        type_args,
                    };
                }
                TokenKind::Question => {
                    let question = self.bump();
                    let span = expr.span().join(question.span);
                    expr = Expr::Try {
                        span,
                        expr: Box::new(expr),
                        question,
                    };
                }
                _ => break,
            }
        }
        Ok(expr)
    }

    fn parse_call_arg(&mut self) -> Result<ExprCallArg> {
        let label = if self.at(TokenKind::Ident) && self.peek_at(1).kind == TokenKind::Colon {
            let l = self.bump();
            self.bump(); // :
            Some(l)
        } else {
            None
        };
        let start = label.as_ref().map(|t| t.span.start);
        let expr = self.parse_expr()?;
        let span = Span {
            start: start.unwrap_or_else(|| expr.span().start),
            end: expr.span().end,
        };
        Ok(CallArg { span, label, expr })
    }

    fn parse_primary(&mut self) -> Result<Expr> {
        match self.peek_kind() {
            TokenKind::Int
            | TokenKind::Float
            | TokenKind::Str
            | TokenKind::CharLit
            | TokenKind::ByteStr
            | TokenKind::True
            | TokenKind::False => {
                let tok = self.bump();
                Ok(Expr::Literal {
                    span: tok.span,
                    tok,
                })
            }
            TokenKind::Ident => {
                let path = self.parse_path_expr(None)?;
                if self.at(TokenKind::LBrace) && !self.no_struct_lit {
                    return self.parse_struct_lit(path);
                }
                Ok(Expr::Path(path))
            }
            TokenKind::Dot => {
                let dot = self.bump();
                let path = self.parse_path_expr(Some(dot))?;
                Ok(Expr::Path(path))
            }
            TokenKind::LParen => {
                let lp = self.bump();
                if self.at(TokenKind::RParen) {
                    let rp = self.bump();
                    return Ok(Expr::Unit {
                        span: lp.span.join(rp.span),
                    });
                }
                let first = self.parse_expr()?;
                if self.eat(TokenKind::Comma) {
                    let mut elems = vec![first];
                    if !self.at(TokenKind::RParen) {
                        loop {
                            elems.push(self.parse_expr()?);
                            if !self.eat(TokenKind::Comma) {
                                break;
                            }
                            if self.at(TokenKind::RParen) {
                                break;
                            }
                        }
                    }
                    let rp = self.expect_kind(TokenKind::RParen, "`)` after tuple")?;
                    return Ok(Expr::Tuple {
                        span: lp.span.join(rp.span),
                        elems,
                    });
                }
                let rp = self.expect_kind(TokenKind::RParen, "`)` after grouping")?;
                Ok(Expr::Group {
                    span: lp.span.join(rp.span),
                    inner: Box::new(first),
                })
            }
            TokenKind::LBracket => {
                let lb = self.bump();
                let mut elems = Vec::new();
                if !self.at(TokenKind::RBracket) {
                    loop {
                        elems.push(self.parse_expr()?);
                        if !self.eat(TokenKind::Comma) {
                            break;
                        }
                        if self.at(TokenKind::RBracket) {
                            break;
                        }
                    }
                }
                let rb = self.expect_kind(TokenKind::RBracket, "`]` after list literal")?;
                Ok(Expr::List {
                    span: lb.span.join(rb.span),
                    elems,
                })
            }
            TokenKind::LBrace => Ok(Expr::BlockExpr(Box::new(self.parse_block()?))),
            TokenKind::If => self.parse_if(),
            TokenKind::While => {
                let kw = self.bump();
                let cond = self.with_no_struct(|p| p.parse_expr())?;
                let body = self.expect_block("while")?;
                let span = kw.span.join(body.span);
                Ok(Expr::While {
                    span,
                    cond: Box::new(cond),
                    body: Box::new(body),
                })
            }
            TokenKind::For => {
                let kw = self.bump();
                let pattern = self.parse_pattern()?;
                self.expect_kind(TokenKind::In, "`in` in for statement")?;
                let iter = self.with_no_struct(|p| p.parse_expr())?;
                let body = self.expect_block("for")?;
                let span = kw.span.join(body.span);
                Ok(Expr::For {
                    span,
                    pattern: Box::new(pattern),
                    iter: Box::new(iter),
                    body: Box::new(body),
                })
            }
            TokenKind::Match => self.parse_match(),
            TokenKind::Scope => {
                let kw = self.bump();
                let body = self.expect_block("scope")?;
                let span = kw.span.join(body.span);
                Ok(Expr::Scope {
                    span,
                    kw,
                    body: Box::new(body),
                })
            }
            TokenKind::Spawn => {
                let kw = self.bump();
                let body = self.expect_block("spawn")?;
                let span = kw.span.join(body.span);
                Ok(Expr::Spawn {
                    span,
                    kw,
                    body: Box::new(body),
                })
            }
            TokenKind::Shield => {
                let kw = self.bump();
                let body = self.expect_block("shield")?;
                let span = kw.span.join(body.span);
                Ok(Expr::Shield {
                    span,
                    kw,
                    body: Box::new(body),
                })
            }
            TokenKind::Select => self.parse_select(),
            TokenKind::Pipe => self.parse_closure(),
            _ => Err(self.err(
                "SV205",
                format!(
                    "expected an expression, got {:?} ({:?})",
                    self.peek().kind,
                    self.peek().text
                ),
            )),
        }
    }

    /// One path segment already consumed if `leading_dot` walk: segment list
    /// starts at the current Ident (after a leading `.` when given).
    fn parse_path_expr(&mut self, leading_dot: Option<Token>) -> Result<PathExpr> {
        let first = self.expect_ident("an identifier in path")?;
        let mut segments = vec![first];
        while self.eat(TokenKind::DoubleColon) {
            segments.push(self.expect_ident("a path segment after `::`")?);
        }
        let start = leading_dot
            .as_ref()
            .map(|t| t.span.start)
            .unwrap_or(segments[0].span.start);
        let mut end = segments.last().unwrap().span.end;
        let mut type_args = Vec::new();
        if self.at(TokenKind::Lt) {
            // `chan<i64>(...)`: keep `<...>` only when a call/struct-lit follows,
            // otherwise `<` is the comparison operator (backtrack).
            let save = self.pos;
            if let Some(args) = self.try_type_args() {
                if self.at(TokenKind::LParen) || (self.at(TokenKind::LBrace) && !self.no_struct_lit)
                {
                    end = self.toks[self.pos - 1].span.end;
                    type_args = args;
                } else {
                    self.pos = save;
                }
            }
        }
        if type_args.is_empty()
            && leading_dot.is_none()
            && segments.len() == 1
            && matches!(segments[0].text.as_str(), "reshape" | "reshape_checked")
            && self.at(TokenKind::LBracket)
        {
            // `reshape[Target](...)` / `reshape_checked[Target](...)`
            // (GRAMMAR §3.3 indexed exception, IX-CONV): square-bracket
            // generic call on the bare builtin names only, speculatively,
            // so ordinary indexing on any other base is untouched.
            if let Some(args) = self.try_square_type_args() {
                end = self.toks[self.pos - 1].span.end;
                type_args = args;
            }
        }
        let span = Span { start, end };
        Ok(PathExpr {
            span,
            leading_dot,
            segments,
            type_args,
        })
    }

    fn parse_struct_lit(&mut self, path: PathExpr) -> Result<Expr> {
        self.bump(); // {
        let mut fields = Vec::new();
        while !self.at(TokenKind::RBrace) {
            if self.at(TokenKind::Eof) {
                return Err(self.err("SV205", "unterminated struct literal: expected `}`"));
            }
            let name = self.expect_ident("a field name in struct literal")?;
            let (value, end) = if self.eat(TokenKind::Colon) {
                let e = self.parse_expr()?;
                let en = e.span().end;
                (Some(Box::new(e)), en)
            } else {
                (None, name.span.end)
            };
            fields.push(FieldInit {
                span: Span {
                    start: name.span.start,
                    end,
                },
                name,
                value,
            });
            if !self.eat(TokenKind::Comma) {
                break;
            }
        }
        let rb = self.expect_kind(TokenKind::RBrace, "`}` to close struct literal")?;
        Ok(Expr::StructLit {
            span: path.span.join(rb.span),
            path,
            fields,
        })
    }

    fn parse_if(&mut self) -> Result<Expr> {
        let kw = self.bump(); // if
        let cond = self.with_no_struct(|p| p.parse_expr())?;
        let then_block = self.expect_block("if")?;
        let mut end = then_block.span.end;
        let els = if self.eat(TokenKind::Else) {
            if self.at(TokenKind::If) {
                let inner = self.parse_if()?;
                end = inner.span().end;
                Some(Else::If(Box::new(inner)))
            } else {
                let b = self.expect_block("else")?;
                end = b.span.end;
                Some(Else::Block(Box::new(b)))
            }
        } else {
            None
        };
        Ok(Expr::If {
            span: Span {
                start: kw.span.start,
                end,
            },
            cond: Box::new(cond),
            then_block: Box::new(then_block),
            els,
        })
    }

    fn parse_arm_result(&mut self) -> Result<ArmResult> {
        if self.at(TokenKind::Fail) {
            let fail_tok = self.bump();
            let e = self.parse_expr()?;
            let span = fail_tok.span.join(e.span());
            return Ok(ArmResult::Fail {
                span,
                fail_tok,
                expr: Box::new(e),
            });
        }
        Ok(ArmResult::Expr(Box::new(self.parse_expr()?)))
    }

    fn parse_match(&mut self) -> Result<Expr> {
        let kw = self.bump(); // match
        let scrutinee = self.with_no_struct(|p| p.parse_expr())?;
        if !self.at(TokenKind::LBrace) {
            return Err(self.err(
                "SV204",
                "braces are mandatory: expected `{` to open match arms",
            ));
        }
        self.bump();
        let mut arms = Vec::new();
        while !self.at(TokenKind::RBrace) {
            if self.at(TokenKind::Eof) {
                return Err(self.err("SV205", "unterminated match: expected `}`"));
            }
            let start = self.peek().span.start;
            // pattern-alternatives (empty allowed for guard-only arms)
            let mut patterns = Vec::new();
            if !self.at(TokenKind::When) && !self.at(TokenKind::FatArrow) {
                loop {
                    patterns.push(self.parse_pattern()?);
                    if !self.eat(TokenKind::Pipe) {
                        break;
                    }
                }
            }
            let guard = if self.eat(TokenKind::When) {
                Some(Box::new(self.parse_expr()?))
            } else {
                None
            };
            self.expect_kind(TokenKind::FatArrow, "`=>` in match arm")?;
            let result = self.parse_arm_result()?;
            let comma = self.expect_kind(TokenKind::Comma, "`,` terminating match arm")?;
            arms.push(MatchArm {
                span: Span {
                    start,
                    end: comma.span.end,
                },
                patterns,
                guard,
                result,
                comma,
            });
        }
        let rb = self.expect_kind(TokenKind::RBrace, "`}` to close match")?;
        Ok(Expr::Match {
            span: kw.span.join(rb.span),
            scrutinee: Box::new(scrutinee),
            arms,
        })
    }

    fn parse_select(&mut self) -> Result<Expr> {
        let kw = self.bump(); // select
        if !self.at(TokenKind::LBrace) {
            return Err(self.err(
                "SV204",
                "braces are mandatory: expected `{` to open select arms",
            ));
        }
        self.bump();
        let mut arms = Vec::new();
        while !self.at(TokenKind::RBrace) {
            if self.at(TokenKind::Eof) {
                return Err(self.err("SV205", "unterminated select: expected `}`"));
            }
            let start = self.peek().span.start;
            let scrutinee = if self.at_ident("_") {
                self.bump();
                None
            } else {
                Some(Box::new(self.parse_expr()?))
            };
            self.expect_kind(TokenKind::FatArrow, "`=>` in select arm")?;
            let result = self.parse_arm_result()?;
            let comma = self.expect_kind(TokenKind::Comma, "`,` terminating select arm")?;
            arms.push(SelectArm {
                span: Span {
                    start,
                    end: comma.span.end,
                },
                scrutinee,
                result,
                comma,
            });
        }
        if arms.is_empty() {
            return Err(self.err("SV205", "select requires at least one arm"));
        }
        let rb = self.expect_kind(TokenKind::RBrace, "`}` to close select")?;
        Ok(Expr::Select {
            span: kw.span.join(rb.span),
            kw,
            arms,
        })
    }

    /// `| [closure-param {',' closure-param} [',']] |` at the current
    /// `|`; returns `(opening pipe, params, closing pipe)`. Shared by
    /// closure expressions and trailing-call headers.
    fn parse_pipe_params(&mut self) -> Result<(Token, Vec<ClosureParam>, Token)> {
        let lp = self.bump(); // |
        let mut params = Vec::new();
        if !self.at(TokenKind::Pipe) {
            loop {
                let mutable = self.eat_tok(TokenKind::Mut);
                let pattern = self.parse_pattern()?;
                let ty = if self.eat(TokenKind::Colon) {
                    Some(self.parse_type()?)
                } else {
                    None
                };
                let start = mutable
                    .as_ref()
                    .map(|t| t.span.start)
                    .unwrap_or(pattern.span().start);
                let end = ty
                    .as_ref()
                    .map(|t| t.span().end)
                    .unwrap_or(pattern.span().end);
                params.push(ClosureParam {
                    span: Span { start, end },
                    mutable,
                    pattern,
                    ty,
                });
                if !self.eat(TokenKind::Comma) {
                    break;
                }
                if self.at(TokenKind::Pipe) {
                    break;
                }
            }
        }
        let rp = self.expect_kind(TokenKind::Pipe, "closing `|` of closure parameters")?;
        Ok((lp, params, rp))
    }

    /// Trailing closure/block after a call (GRAMMAR §5): at the `{`
    /// following a call's `)`. An optional `|params|` header may
    /// intervene (`every(...) { |tick| ... }`,
    /// `par_map(...) { |x| ... }`); the rest is a statement block
    /// (`timeout(d) { ... }`, `retry(budget: b) { ... }`).
    fn parse_trailing_call(&mut self, call: Expr) -> Result<Expr> {
        let lbrace = self.bump(); // {
        let (lpipe, params, rpipe) = if self.at(TokenKind::Pipe) {
            let (lp, ps, rp) = self.parse_pipe_params()?;
            (Some(lp), ps, Some(rp))
        } else {
            (None, Vec::new(), None)
        };
        let block = self.parse_block_after_lbrace(lbrace)?;
        let span = call.span().join(block.span);
        Ok(Expr::TrailingCall {
            span,
            call: Box::new(call),
            lpipe,
            params,
            rpipe,
            block: Box::new(block),
        })
    }

    fn parse_closure(&mut self) -> Result<Expr> {
        let (lp, params, _rp) = self.parse_pipe_params()?;
        let body = if self.at(TokenKind::LBrace) {
            Expr::BlockExpr(Box::new(self.parse_block()?))
        } else {
            self.parse_expr()?
        };
        let span = lp.span.join(body.span());
        Ok(Expr::Closure {
            span,
            params,
            body: Box::new(body),
        })
    }
}

type ExprCallArg = CallArg;

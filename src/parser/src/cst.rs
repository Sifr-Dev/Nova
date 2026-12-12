//! Concrete syntax tree (CST) for the Nova minimal subset.
//!
//! Unlike a desugared AST, nodes keep spans plus the terminals that matter
//! syntactically (operators, `?`, `;`, `,`, braces on blocks, keywords for
//! `spawn`/`fail`/etc.). The full token stream (with leading trivia) is kept
//! on [`SourceFile`], so the source round-trips losslessly. Spans are byte
//! ranges into the original source; [`Span::slice`] recovers the text.

use crate::lexer::Token;

#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
pub struct Span {
    pub start: usize,
    pub end: usize,
}

impl Span {
    pub fn slice<'a>(&self, source: &'a str) -> &'a str {
        &source[self.start..self.end]
    }
    pub fn join(self, other: Span) -> Span {
        Span {
            start: self.start.min(other.start),
            end: self.end.max(other.end),
        }
    }
}

fn sp(t: &Token) -> Span {
    t.span
}

// ---------------------------------------------------------------- types

#[derive(Debug, Clone, PartialEq)]
pub enum TypeArg {
    Type(Box<TypeExpr>),
    Const {
        span: Span,
        text: String,
    },
    /// An index term in an indexed square-bracket argument
    /// (`Array[T, N]`, `Tensor[T, S]`, `Bytes[N]`; GRAMMAR §3.3 indexed
    /// exception, spec/indexed.md IX-IDX): a Nat literal/binder/`Succ(..)`,
    /// a Shape (tuple `(2, 3)` / `(N)` / `()`, or bracket list `[2, 3]`),
    /// or a Bool/enum const (kind checking is semantic, not syntactic).
    Index(Box<IndexTerm>),
}

/// One index term (spec/indexed.md IX-IDX). No arithmetic exists in an
/// index term: `N + 1` does not parse here (write `Succ(N)`); kind
/// mismatches (`Tensor[T, 3]`, `Array[T, (2, 3)]`) parse and are
/// diagnosed semantically (NOVA-I001), as are non-const terms.
#[derive(Debug, Clone, PartialEq)]
pub enum IndexTerm {
    /// Integer literal (incl. `-1` spelling), `true`/`false`, or `.Ctor`.
    Const { span: Span, text: String },
    /// A binder name (`N`, `S`, `B`, ...).
    Binder { span: Span, tok: Token },
    /// `Succ(inner)` — the sole Nat successor constructor.
    Succ {
        span: Span,
        kw: Token,
        inner: Box<IndexTerm>,
    },
    /// A Shape: `(...)` tuple (`()`, `(N)`, `(2, 3)`) or `[...]` list
    /// (`[2, 3]`); the span text preserves which spelling was written.
    Shape { span: Span, elems: Vec<IndexTerm> },
}

impl IndexTerm {
    pub fn span(&self) -> Span {
        match self {
            IndexTerm::Const { span, .. }
            | IndexTerm::Binder { span, .. }
            | IndexTerm::Succ { span, .. }
            | IndexTerm::Shape { span, .. } => *span,
        }
    }
}

/// A trait reference (GRAMMAR §3.3): a path type (`Clone`, `Trait<Args>`)
/// or an `Fn(...)` trait reference with optional `-> ret` and effect set.
/// Used in bounds, `where` clauses, trait supertraits, `impl ... for`,
/// and the qualifier of a projection type.
#[derive(Debug, Clone, PartialEq)]
pub enum TraitRef {
    Path {
        span: Span,
        segments: Vec<Token>,
        args: Vec<TypeArg>,
    },
    Fn {
        span: Span,
        kw: Token,
        params: Vec<TypeExpr>,
        ret: Option<Box<TypeExpr>>,
        effects: Vec<Token>,
    },
}

impl TraitRef {
    pub fn span(&self) -> Span {
        match self {
            TraitRef::Path { span, .. } | TraitRef::Fn { span, .. } => *span,
        }
    }
}

#[derive(Debug, Clone, PartialEq)]
pub enum TypeExpr {
    /// `Ident (:: Ident)* [< args >]` — also covers `Result<T,E>`, `Handle<T>`.
    Path {
        span: Span,
        segments: Vec<Token>,
        args: Vec<TypeArg>,
    },
    /// `& [mut] Type` (no lifetimes exist in Nova).
    Ref {
        span: Span,
        amp: Token,
        mutable: Option<Token>,
        inner: Box<TypeExpr>,
    },
    /// `( )` unit, `(T, ...)` tuple.
    Tuple { span: Span, elems: Vec<TypeExpr> },
    /// `fn(T,...) [-> T] [!{...}]`
    Fn {
        span: Span,
        params: Vec<TypeExpr>,
        ret: Option<Box<TypeExpr>>,
        effects: Vec<Token>,
    },
    /// `dyn TraitRef` (dynamic.md DY-DYN/DY-GRAMMAR): exactly one trait
    /// reference, fully applied (e.g. `dyn Shape`, `dyn Store<i64>`).
    /// Multi-trait `dyn A + B` is rejected at parse time with E-DYN004.
    Dyn {
        span: Span,
        kw: Token,
        trait_ref: Box<TraitRef>,
    },
    /// `<Type as TraitRef>::Assoc` (GRAMMAR §3.3 projection-type).
    /// The `>` is the token that closed the `as` qualifier: in
    /// `... Trait<X>>::A` it is the second half of a split `>>`.
    Projection {
        span: Span,
        lt: Token,
        self_ty: Box<TypeExpr>,
        as_tok: Token,
        trait_ref: Box<TraitRef>,
        gt: Token,
        double_colon: Token,
        assoc: Token,
    },
}

impl TypeExpr {
    pub fn span(&self) -> Span {
        match self {
            TypeExpr::Path { span, .. }
            | TypeExpr::Ref { span, .. }
            | TypeExpr::Tuple { span, .. }
            | TypeExpr::Fn { span, .. }
            | TypeExpr::Dyn { span, .. }
            | TypeExpr::Projection { span, .. } => *span,
        }
    }
}

// ---------------------------------------------------------------- patterns

#[derive(Debug, Clone, PartialEq)]
pub enum PatternMode {
    Ref,   // &
    Inout, // inout
    Move,  // move
}

#[derive(Debug, Clone, PartialEq)]
pub struct StructPatField {
    pub span: Span,
    /// `Some(name)` for `name: pat`, `None` for shorthand `name`.
    pub name: Option<Token>,
    pub pattern: Pattern,
}

#[derive(Debug, Clone, PartialEq)]
pub enum Pattern {
    Wildcard {
        span: Span,
        tok: Token,
    },
    Binding {
        span: Span,
        tok: Token,
    },
    Literal {
        span: Span,
        tok: Token,
    },
    /// `.Ctor`, `.Ctor(pats)`, `.Ctor { fields }` — leading dot mandatory.
    Ctor {
        span: Span,
        dot: Token,
        name: Token,
        args: Option<CtorArgs>,
    },
    /// `Path { fields }` struct pattern.
    Struct {
        span: Span,
        path: Vec<Token>,
        fields: Vec<StructPatField>,
        rest: bool,
    },
    Tuple {
        span: Span,
        elems: Vec<Pattern>,
    },
    /// `name @ pattern`
    Bind {
        span: Span,
        name: Token,
        inner: Box<Pattern>,
    },
    Mode {
        span: Span,
        mode: PatternMode,
        mode_tok: Token,
        inner: Box<Pattern>,
    },
}

#[derive(Debug, Clone, PartialEq)]
pub enum CtorArgs {
    Tuple {
        span: Span,
        elems: Vec<Pattern>,
    },
    Struct {
        span: Span,
        fields: Vec<StructPatField>,
        rest: bool,
    },
}

impl Pattern {
    pub fn span(&self) -> Span {
        match self {
            Pattern::Wildcard { span, .. }
            | Pattern::Binding { span, .. }
            | Pattern::Literal { span, .. }
            | Pattern::Ctor { span, .. }
            | Pattern::Struct { span, .. }
            | Pattern::Tuple { span, .. }
            | Pattern::Bind { span, .. }
            | Pattern::Mode { span, .. } => *span,
        }
    }
}

// ---------------------------------------------------------------- expressions

#[derive(Debug, Clone, PartialEq)]
pub struct PathExpr {
    pub span: Span,
    pub leading_dot: Option<Token>,
    pub segments: Vec<Token>,
    /// Trailing `<...>` type arguments, e.g. `chan<i64>(capacity: 4)`.
    pub type_args: Vec<TypeArg>,
}

#[derive(Debug, Clone, PartialEq)]
pub struct FieldInit {
    pub span: Span,
    pub name: Token,
    pub value: Option<Box<Expr>>, // None = shorthand `name`
}

#[derive(Debug, Clone, PartialEq)]
pub struct CallArg {
    pub span: Span,
    pub label: Option<Token>,
    pub expr: Expr,
}

#[derive(Debug, Clone, PartialEq)]
pub enum Else {
    Block(Box<Block>),
    If(Box<Expr>),
}

#[derive(Debug, Clone, PartialEq)]
pub struct MatchArm {
    pub span: Span,
    /// Empty for guard-only arms (`when g => ...`).
    pub patterns: Vec<Pattern>,
    pub guard: Option<Box<Expr>>,
    pub result: ArmResult,
    pub comma: Token,
}

#[derive(Debug, Clone, PartialEq)]
pub struct SelectArm {
    pub span: Span,
    /// `None` for the `_` default arm.
    pub scrutinee: Option<Box<Expr>>,
    pub result: ArmResult,
    pub comma: Token,
}

#[derive(Debug, Clone, PartialEq)]
pub enum ArmResult {
    Fail {
        span: Span,
        fail_tok: Token,
        expr: Box<Expr>,
    },
    Expr(Box<Expr>),
}

#[derive(Debug, Clone, PartialEq)]
pub struct ClosureParam {
    pub span: Span,
    pub mutable: Option<Token>,
    pub pattern: Pattern,
    pub ty: Option<TypeExpr>,
}

/// Cast operators (dynamic.md DY-CAST): `is` type test, plain `as`
/// upcast, `as?` checked cast, `as!` trapping checked cast.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum CastOp {
    Is,
    As,
    AsQuestion,
    AsBang,
}

#[derive(Debug, Clone, PartialEq)]
pub enum Expr {
    Literal {
        span: Span,
        tok: Token,
    },
    Path(PathExpr),
    Unit {
        span: Span,
    },
    Tuple {
        span: Span,
        elems: Vec<Expr>,
    },
    Group {
        span: Span,
        inner: Box<Expr>,
    },
    List {
        span: Span,
        elems: Vec<Expr>,
    },
    StructLit {
        span: Span,
        path: PathExpr,
        fields: Vec<FieldInit>,
    },
    Closure {
        span: Span,
        params: Vec<ClosureParam>,
        body: Box<Expr>,
    },
    If {
        span: Span,
        cond: Box<Expr>,
        then_block: Box<Block>,
        els: Option<Else>,
    },
    While {
        span: Span,
        cond: Box<Expr>,
        body: Box<Block>,
    },
    For {
        span: Span,
        pattern: Box<Pattern>,
        iter: Box<Expr>,
        body: Box<Block>,
    },
    Match {
        span: Span,
        scrutinee: Box<Expr>,
        arms: Vec<MatchArm>,
    },
    Scope {
        span: Span,
        kw: Token,
        body: Box<Block>,
    },
    Spawn {
        span: Span,
        kw: Token,
        body: Box<Block>,
    },
    Shield {
        span: Span,
        kw: Token,
        body: Box<Block>,
    },
    Select {
        span: Span,
        kw: Token,
        arms: Vec<SelectArm>,
    },
    BlockExpr(Box<Block>),
    Unary {
        span: Span,
        op: Token,
        mutable: Option<Token>,
        operand: Box<Expr>,
    },
    Binary {
        span: Span,
        op: Token,
        left: Box<Expr>,
        right: Box<Expr>,
    },
    Range {
        span: Span,
        start: Option<Box<Expr>>,
        end: Option<Box<Expr>>,
        inclusive: bool,
        op: Token,
    },
    Call {
        span: Span,
        callee: Box<Expr>,
        args: Vec<CallArg>,
    },
    /// Call with a trailing closure/block (GRAMMAR §5 postfix-op =
    /// `call-args [trailing-closure]`): `f(args) { ... }`, optionally
    /// with a `|params|` header inside the braces
    /// (`f(args) { |x| ... }`, `every(...) { |tick| ... }`). Only a
    /// call's closing `)` may take a trailing block — a bare primary
    /// followed by `{` is a struct literal / block, never this node —
    /// so `call` is always an [`Expr::Call`]. `lpipe`/`rpipe` are
    /// `Some` exactly when a pipe header was written (the plain timer
    /// block form `timeout(d) { ... }` has none); `block` holds the
    /// statements/tail after any header, and its span (with `call`'s)
    /// bounds this node's span, pipes included.
    TrailingCall {
        span: Span,
        call: Box<Expr>,
        lpipe: Option<Token>,
        params: Vec<ClosureParam>,
        rpipe: Option<Token>,
        block: Box<Block>,
    },
    Field {
        span: Span,
        base: Box<Expr>,
        dot: Token,
        name: Token,
        /// Method type arguments `.m<T>(...)` (GRAMMAR §5 postfix-op); empty if none.
        type_args: Vec<TypeArg>,
    },
    Index {
        span: Span,
        base: Box<Expr>,
        index: Box<Expr>,
    },
    /// Multi-dimensional index `t[i, j, ...]` (spec/indexed.md IX-OPS):
    /// one bracket pair with more than one index expression. The
    /// single-index form stays [`Expr::Index`].
    MultiIndex {
        span: Span,
        base: Box<Expr>,
        indices: Vec<Expr>,
    },
    Slice {
        span: Span,
        base: Box<Expr>,
        start: Option<Box<Expr>>,
        end: Option<Box<Expr>>,
        inclusive: bool,
    },
    /// Cast (dynamic.md DY-CAST): `expr is T`, `expr as T`,
    /// `expr as? T`, `expr as! T`. Binds looser than the postfix
    /// call/index/field/`?` operators and tighter than binary
    /// operators (so `&rect as dyn Shape` casts the whole `&rect`);
    /// non-associative (a chained cast is E-DYN008 at parse time).
    Cast {
        span: Span,
        expr: Box<Expr>,
        op: CastOp,
        op_tok: Token,
        ty: Box<TypeExpr>,
    },
    /// Postfix `?` (GRAMMAR §5): `expr?`
    Try {
        span: Span,
        expr: Box<Expr>,
        question: Token,
    },
}

impl Expr {
    pub fn span(&self) -> Span {
        match self {
            Expr::Literal { span, .. }
            | Expr::Tuple { span, .. }
            | Expr::List { span, .. }
            | Expr::StructLit { span, .. }
            | Expr::Closure { span, .. }
            | Expr::If { span, .. }
            | Expr::While { span, .. }
            | Expr::For { span, .. }
            | Expr::Match { span, .. }
            | Expr::Scope { span, .. }
            | Expr::Spawn { span, .. }
            | Expr::Shield { span, .. }
            | Expr::Select { span, .. }
            | Expr::Unary { span, .. }
            | Expr::Binary { span, .. }
            | Expr::Range { span, .. }
            | Expr::Call { span, .. }
            | Expr::TrailingCall { span, .. }
            | Expr::Field { span, .. }
            | Expr::Index { span, .. }
            | Expr::MultiIndex { span, .. }
            | Expr::Slice { span, .. }
            | Expr::Cast { span, .. }
            | Expr::Try { span, .. }
            | Expr::Unit { span, .. }
            | Expr::Group { span, .. } => *span,
            Expr::Path(p) => p.span,
            Expr::BlockExpr(b) => b.span,
        }
    }

    /// True when the expression root is a block-headed form. Such a
    /// statement takes no `;` (SV203) and, as the last item of a block,
    /// is the block's tail value.
    pub fn is_block_headed(&self) -> bool {
        matches!(
            self,
            Expr::If { .. }
                | Expr::While { .. }
                | Expr::For { .. }
                | Expr::Match { .. }
                | Expr::Scope { .. }
                | Expr::Spawn { .. }
                | Expr::Shield { .. }
                | Expr::Select { .. }
                | Expr::TrailingCall { .. }
                | Expr::BlockExpr(_)
        )
    }
}

// ---------------------------------------------------------------- statements / blocks

#[derive(Debug, Clone, PartialEq)]
pub enum Stmt {
    Let {
        span: Span,
        kw: Token,
        mutable: Option<Token>,
        pattern: Pattern,
        ty: Option<TypeExpr>,
        eq: Token,
        value: Expr,
        semi: Token,
    },
    Assign {
        span: Span,
        place: Expr,
        op: Token,
        value: Expr,
        semi: Token,
    },
    ExprStmt {
        span: Span,
        expr: Expr,
        semi: Token,
    },
    Return {
        span: Span,
        kw: Token,
        value: Option<Expr>,
        semi: Token,
    },
    Fail {
        span: Span,
        kw: Token,
        value: Expr,
        semi: Token,
    },
    Break {
        span: Span,
        kw: Token,
        semi: Token,
    },
    Continue {
        span: Span,
        kw: Token,
        semi: Token,
    },
    DeferExpr {
        span: Span,
        kw: Token,
        value: Expr,
        semi: Token,
    },
    DeferBlock {
        span: Span,
        kw: Token,
        body: Box<Block>,
    },
    /// Block-headed expression used as a statement (no `;` allowed).
    BlockStmt(Expr),
}

impl Stmt {
    pub fn span(&self) -> Span {
        match self {
            Stmt::Let { span, .. }
            | Stmt::Assign { span, .. }
            | Stmt::ExprStmt { span, .. }
            | Stmt::Return { span, .. }
            | Stmt::Fail { span, .. }
            | Stmt::Break { span, .. }
            | Stmt::Continue { span, .. }
            | Stmt::DeferExpr { span, .. }
            | Stmt::DeferBlock { span, .. } => *span,
            Stmt::BlockStmt(e) => e.span(),
        }
    }
}

#[derive(Debug, Clone, PartialEq)]
pub struct Block {
    pub span: Span,
    pub lbrace: Token,
    pub stmts: Vec<Stmt>,
    /// Final expression without `;` (GRAMMAR §4 tail-expression), if any.
    pub tail: Option<Box<Expr>>,
    pub rbrace: Token,
}

// ---------------------------------------------------------------- declarations

#[derive(Debug, Clone, PartialEq)]
pub struct GenericParam {
    pub span: Span,
    pub name: Token,
    pub bounds: Vec<TraitRef>,
}

#[derive(Debug, Clone, PartialEq)]
pub struct WhereBound {
    pub span: Span,
    pub ty: TypeExpr,
    pub bounds: Vec<TraitRef>,
}

#[derive(Debug, Clone, PartialEq)]
pub enum Param {
    Receiver {
        span: Span,
        amp: Option<Token>,
        mutable: Option<Token>,
        self_tok: Token,
    },
    Named {
        span: Span,
        mutable: Option<Token>,
        pattern: Pattern,
        ty: TypeExpr,
        const_tok: Option<Token>,
    },
}

#[derive(Debug, Clone, PartialEq)]
pub struct FieldDecl {
    pub span: Span,
    pub name: Token,
    pub ty: TypeExpr,
}

#[derive(Debug, Clone, PartialEq)]
pub enum VariantPayload {
    Tuple(Vec<TypeExpr>),
    Struct(Vec<FieldDecl>),
}

#[derive(Debug, Clone, PartialEq)]
pub struct Variant {
    pub span: Span,
    pub dot: Token,
    pub name: Token,
    pub payload: Option<VariantPayload>,
}

#[derive(Debug, Clone, PartialEq)]
pub struct FnDecl {
    pub span: Span,
    pub visibility: Option<Token>,
    pub comptime: Option<Token>,
    pub kw: Token,
    pub name: Token,
    pub generics: Vec<GenericParam>,
    pub params: Vec<Param>,
    pub ret: Option<TypeExpr>,
    pub effects: Vec<Token>,
    /// True when a `!{...}` set was written (even `!{}`); distinguishes
    /// "no effect set" (effects unchecked downstream) from empty-declared.
    pub has_effect_set: bool,
    pub where_bounds: Vec<WhereBound>,
    pub body: Block,
}

/// A function signature without a body (GRAMMAR §3.1 `fn-head`):
/// `fn name [generics] (params) [-> T] [!{effects}] [where ...]`.
/// Trait items use this form terminated by `;` (no default body, §3.5);
/// `comptime`/visibility live on the enclosing declaration, not the head.
#[derive(Debug, Clone, PartialEq)]
pub struct FnHead {
    pub span: Span,
    pub kw: Token,
    pub name: Token,
    pub generics: Vec<GenericParam>,
    pub params: Vec<Param>,
    pub ret: Option<TypeExpr>,
    pub effects: Vec<Token>,
    /// See [`FnDecl::has_effect_set`].
    pub has_effect_set: bool,
    pub where_bounds: Vec<WhereBound>,
}

/// One item inside a `trait { ... }` body (GRAMMAR §3.5).
/// Associated types have NO `= Type` default and fn items NO body.
#[derive(Debug, Clone, PartialEq)]
pub enum TraitItem {
    Fn {
        span: Span,
        head: Box<FnHead>,
        semi: Token,
    },
    /// `type Name [generics];` — an associated-type declaration.
    AssocType {
        span: Span,
        kw: Token,
        name: Token,
        generics: Vec<GenericParam>,
        semi: Token,
    },
    Const {
        span: Span,
        visibility: Option<Token>,
        kw: Token,
        name: Token,
        ty: TypeExpr,
        eq: Token,
        value: Expr,
        semi: Token,
    },
}

impl TraitItem {
    pub fn span(&self) -> Span {
        match self {
            TraitItem::Fn { span, .. }
            | TraitItem::AssocType { span, .. }
            | TraitItem::Const { span, .. } => *span,
        }
    }
}

/// One item inside an `impl { ... }` body (GRAMMAR §3.5).
#[derive(Debug, Clone, PartialEq)]
pub enum ImplItem {
    /// `[pub] [comptime] fn ... { body }` — a full function declaration.
    Fn(Box<FnDecl>),
    /// `type Name [generics] = Type;` — an associated-type binding.
    AssocType {
        span: Span,
        kw: Token,
        name: Token,
        generics: Vec<GenericParam>,
        eq: Token,
        ty: TypeExpr,
        semi: Token,
    },
}

impl ImplItem {
    pub fn span(&self) -> Span {
        match self {
            ImplItem::Fn(f) => f.span,
            ImplItem::AssocType { span, .. } => *span,
        }
    }
}

#[derive(Debug, Clone, PartialEq)]
pub enum Decl {
    Use {
        span: Span,
        visibility: Option<Token>,
        kw: Token,
        path: Vec<Token>,
        alias: Option<Token>,
        semi: Token,
    },
    Fn(Box<FnDecl>),
    Struct {
        span: Span,
        visibility: Option<Token>,
        kw: Token,
        name: Token,
        generics: Vec<GenericParam>,
        where_bounds: Vec<WhereBound>,
        fields: Vec<FieldDecl>,
    },
    Enum {
        span: Span,
        visibility: Option<Token>,
        kw: Token,
        name: Token,
        generics: Vec<GenericParam>,
        where_bounds: Vec<WhereBound>,
        variants: Vec<Variant>,
    },
    TypeAlias {
        span: Span,
        visibility: Option<Token>,
        kw: Token,
        name: Token,
        generics: Vec<GenericParam>,
        where_bounds: Vec<WhereBound>,
        ty: TypeExpr,
        semi: Token,
    },
    Const {
        span: Span,
        visibility: Option<Token>,
        kw: Token,
        name: Token,
        ty: TypeExpr,
        eq: Token,
        value: Expr,
        semi: Token,
    },
    /// `[pub] trait Name [generics] [: supertraits] [where ...] { items }`
    /// (GRAMMAR §3.5). A block-bodied item: ends at `}`, takes no `;`.
    Trait {
        span: Span,
        visibility: Option<Token>,
        kw: Token,
        name: Token,
        generics: Vec<GenericParam>,
        supertraits: Vec<TraitRef>,
        where_bounds: Vec<WhereBound>,
        items: Vec<TraitItem>,
    },
    /// `impl [generics] [TraitRef for] Type [where ...] { items }`
    /// (GRAMMAR §3.5; `trait_ref`/`for_tok` are `None` for inherent impls).
    /// A block-bodied item: ends at `}`, takes no `;`.
    Impl {
        span: Span,
        visibility: Option<Token>,
        kw: Token,
        generics: Vec<GenericParam>,
        trait_ref: Option<Box<TraitRef>>,
        for_tok: Option<Token>,
        ty: Box<TypeExpr>,
        where_bounds: Vec<WhereBound>,
        items: Vec<ImplItem>,
    },
    /// `[pub] mod name { items }` (GRAMMAR §3): the body holds top-level
    /// declarations, recursively (including nested `mod`/`trait`/`impl`).
    /// A block-bodied item: ends at `}`, takes no `;`.
    Mod {
        span: Span,
        visibility: Option<Token>,
        kw: Token,
        name: Token,
        items: Vec<Decl>,
    },
}

impl Decl {
    pub fn span(&self) -> Span {
        match self {
            Decl::Use { span, .. }
            | Decl::Struct { span, .. }
            | Decl::Enum { span, .. }
            | Decl::TypeAlias { span, .. }
            | Decl::Const { span, .. }
            | Decl::Trait { span, .. }
            | Decl::Impl { span, .. }
            | Decl::Mod { span, .. } => *span,
            Decl::Fn(f) => f.span,
        }
    }
}

#[derive(Debug, Clone, PartialEq)]
pub struct SourceFile {
    pub span: Span,
    /// Full token stream (incl. leading trivia + EOF): lossless round-trip.
    pub tokens: Vec<Token>,
    pub items: Vec<Decl>,
}

impl SourceFile {
    /// Reconstruct the source from trivia+text of every token.
    pub fn reconstruct(&self) -> String {
        let mut s = String::new();
        for t in &self.tokens {
            s.push_str(&t.leading_trivia);
            s.push_str(&t.text);
        }
        s
    }
}

pub fn token_span(t: &Token) -> Span {
    sp(t)
}

//! Lossless CST -> JSON serialization (roadmap step 1: frontend convergence).
//!
//! No external crates are used (this crate has zero dependencies), so the
//! JSON writer is hand-rolled here. Shape (version 1):
//!
//! ```json
//! {
//!   "format": "nova-cst-json",
//!   "version": 1,
//!   "lossless": true,
//!   "source": "<full source, reconstructed from tokens>",
//!   "tokens": [ <Token nodes> ],
//!   "root":   { "kind": "SourceFile", "span": {"start":0,"end":N},
//!               "items": [ <Decl nodes> ], "tokens": [ <Token nodes> ],
//!               "children": [ <Decl nodes> ] }
//! }
//! ```
//!
//! Every CST node is an object with `kind`, `span` (`start`/`end` byte
//! offsets), `children` (direct child nodes/tokens in source order), plus
//! variant-specific fields. Token nodes (`kind: "Token"`) additionally carry
//! `token_kind` (the Rust `TokenKind` variant name), `text`, `line`, `col`
//! and `leading_trivia`. Concatenating `leading_trivia + text` over the
//! token stream reproduces the source exactly (lossless), which is also
//! emitted verbatim under `source` for convenience.
//!
//! Kind names (stable within version 1):
//! - Decl: `UseDecl`, `FnDecl`, `StructDecl`, `EnumDecl`, `TypeAliasDecl`,
//!   `ConstDecl`, `TraitDecl`, `ImplDecl`, `ModDecl` (`FnDecl` is also used
//!   for impl methods; trait method heads are `FnHead` nodes).
//! - Types: `TypePath`, `TypeRef`, `TypeTuple`, `TypeFn`, `TypeDyn`,
//!   `TypeProjection`; args `TypeArgType`/`TypeArgConst`/`TypeArgIndex`;
//!   index terms `IndexConst`/`IndexBinder`/`IndexSucc`/`IndexShape`;
//!   trait refs `TraitRefPath`/`TraitRefFn`.
//! - Patterns: `PatternWildcard`, `PatternBinding`, `PatternLiteral`,
//!   `PatternCtor`, `PatternStruct`, `PatternTuple`, `PatternBind`,
//!   `PatternMode`; `CtorArgsTuple`/`CtorArgsStruct`, `StructPatField`.
//! - Exprs: `Literal`, `Path`, `Unit`, `Tuple`, `Group`, `List`,
//!   `StructLit`, `Closure`, `If`, `While`, `For`, `Match`, `Scope`,
//!   `Spawn`, `Shield`, `Select`, `BlockExpr`, `Unary`, `Binary`, `Range`,
//!   `Call`, `TrailingCall`, `Field`, `Index`, `MultiIndex`, `Slice`,
//!   `Cast`, `Try`.
//! - Stmts: `LetStmt`, `AssignStmt`, `ExprStmt`, `ReturnStmt`, `FailStmt`,
//!   `BreakStmt`, `ContinueStmt`, `DeferExprStmt`, `DeferBlockStmt`,
//!   `BlockStmt`; blocks are `Block`.
//! - Helpers: `FnHead`, `GenericParam`, `WhereBound`, `ParamReceiver`,
//!   `ParamNamed`, `FieldDecl`, `Variant`, `VariantPayloadTuple`,
//!   `VariantPayloadStruct`, `TraitItemFn`, `TraitItemAssocType`,
//!   `TraitItemConst`, `ImplItemAssocType`, `PathExpr`, `FieldInit`,
//!   `CallArg`, `ElseBlock`, `ElseIf`, `MatchArm`, `SelectArm`,
//!   `ArmResultFail`, `ArmResultExpr`, `ClosureParam`.
//!
//! `FnDecl`/`FnHead` nodes carry `has_effect_set` (true even for `!{}`),
//! preserved from [`super::cst`] so consumers can tell "no set written"
//! apart from "declared-empty set".

use crate::cst::*;
use crate::lexer::Token;

#[derive(Debug, Clone, PartialEq)]
enum Json {
    Null,
    Bool(bool),
    Num(u64),
    Str(String),
    Arr(Vec<Json>),
    Obj(Vec<(String, Json)>),
}

impl Json {
    fn render(&self, out: &mut String, indent: usize) {
        match self {
            Json::Null => out.push_str("null"),
            Json::Bool(b) => out.push_str(if *b { "true" } else { "false" }),
            Json::Num(n) => out.push_str(&n.to_string()),
            Json::Str(s) => escape_into(s, out),
            Json::Arr(items) => {
                if items.is_empty() {
                    out.push_str("[]");
                    return;
                }
                out.push_str("[\n");
                for (i, item) in items.iter().enumerate() {
                    out.push_str(&"  ".repeat(indent + 1));
                    item.render(out, indent + 1);
                    if i + 1 < items.len() {
                        out.push(',');
                    }
                    out.push('\n');
                }
                out.push_str(&"  ".repeat(indent));
                out.push(']');
            }
            Json::Obj(pairs) => {
                if pairs.is_empty() {
                    out.push_str("{}");
                    return;
                }
                out.push_str("{\n");
                for (i, (k, v)) in pairs.iter().enumerate() {
                    out.push_str(&"  ".repeat(indent + 1));
                    escape_into(k, out);
                    out.push_str(": ");
                    v.render(out, indent + 1);
                    if i + 1 < pairs.len() {
                        out.push(',');
                    }
                    out.push('\n');
                }
                out.push_str(&"  ".repeat(indent));
                out.push('}');
            }
        }
    }
}

fn escape_into(s: &str, out: &mut String) {
    out.push('"');
    for c in s.chars() {
        match c {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            '\u{08}' => out.push_str("\\b"),
            '\u{0c}' => out.push_str("\\f"),
            c if (c as u32) < 0x20 => {
                out.push_str(&format!("\\u{:04x}", c as u32));
            }
            c => out.push(c),
        }
    }
    out.push('"');
}

fn s(v: impl Into<String>) -> Json {
    Json::Str(v.into())
}

fn span_json(span: Span) -> Json {
    Json::Obj(vec![
        ("start".into(), Json::Num(span.start as u64)),
        ("end".into(), Json::Num(span.end as u64)),
    ])
}

fn node(kind: &str, span: Span, mut fields: Vec<(String, Json)>, children: Vec<Json>) -> Json {
    let mut pairs = vec![
        ("kind".to_string(), s(kind)),
        ("span".to_string(), span_json(span)),
    ];
    pairs.append(&mut fields);
    pairs.push(("children".to_string(), Json::Arr(children)));
    Json::Obj(pairs)
}

fn token_json(t: &Token) -> Json {
    Json::Obj(vec![
        ("kind".to_string(), s("Token")),
        ("token_kind".to_string(), s(format!("{:?}", t.kind))),
        ("text".to_string(), s(t.text.clone())),
        ("span".to_string(), span_json(t.span)),
        ("line".to_string(), Json::Num(t.line as u64)),
        ("col".to_string(), Json::Num(t.col as u64)),
        ("leading_trivia".to_string(), s(t.leading_trivia.clone())),
        ("children".to_string(), Json::Arr(Vec::new())),
    ])
}

fn opt_tok(t: &Option<Token>) -> Json {
    match t {
        Some(tok) => token_json(tok),
        None => Json::Null,
    }
}

fn tok_arr(toks: &[Token]) -> Json {
    Json::Arr(toks.iter().map(token_json).collect())
}

fn arr_of<T>(items: &[T], f: impl Fn(&T) -> Json) -> Json {
    Json::Arr(items.iter().map(f).collect())
}

// --------------------------------------------------------------- top level

/// Serialize a parsed [`SourceFile`] as version-1 CST JSON (pretty-printed).
pub fn to_json(file: &SourceFile) -> String {
    let value = wrapper_json(file);
    let mut out = String::new();
    value.render(&mut out, 0);
    out.push('\n');
    out
}

fn wrapper_json(file: &SourceFile) -> Json {
    let tokens = tok_arr(&file.tokens);
    Json::Obj(vec![
        ("format".to_string(), s("nova-cst-json")),
        ("version".to_string(), Json::Num(1)),
        ("lossless".to_string(), Json::Bool(true)),
        ("source".to_string(), s(file.reconstruct())),
        ("tokens".to_string(), tokens.clone()),
        ("root".to_string(), source_file_json(file)),
    ])
}

fn source_file_json(file: &SourceFile) -> Json {
    let items: Vec<Json> = file.items.iter().map(decl_json).collect();
    node(
        "SourceFile",
        file.span,
        vec![
            ("items".to_string(), Json::Arr(items.clone())),
            ("tokens".to_string(), tok_arr(&file.tokens)),
        ],
        items,
    )
}

// ------------------------------------------------------------------ decls

fn decl_json(d: &Decl) -> Json {
    match d {
        Decl::Use {
            span,
            visibility,
            kw,
            path,
            alias,
            semi,
        } => {
            let mut children = vec![token_json(kw)];
            children.extend(path.iter().map(token_json));
            if let Some(a) = alias {
                children.push(token_json(a));
            }
            children.push(token_json(semi));
            if let Some(v) = visibility {
                children.insert(0, token_json(v));
            }
            node(
                "UseDecl",
                *span,
                vec![
                    ("visibility".into(), opt_tok(visibility)),
                    ("kw".into(), token_json(kw)),
                    ("path".into(), tok_arr(path)),
                    ("alias".into(), opt_tok(alias)),
                    ("semi".into(), token_json(semi)),
                ],
                children,
            )
        }
        Decl::Fn(f) => fn_decl_json(f),
        Decl::Struct {
            span,
            visibility,
            kw,
            name,
            generics,
            where_bounds,
            fields,
        } => {
            let mut children = vec![token_json(kw), token_json(name)];
            children.extend(generics.iter().map(generic_param_json));
            children.extend(where_bounds.iter().map(where_bound_json));
            children.extend(fields.iter().map(field_decl_json));
            node(
                "StructDecl",
                *span,
                vec![
                    ("visibility".into(), opt_tok(visibility)),
                    ("kw".into(), token_json(kw)),
                    ("name".into(), token_json(name)),
                    ("generics".into(), arr_of(generics, generic_param_json)),
                    (
                        "where_bounds".into(),
                        arr_of(where_bounds, where_bound_json),
                    ),
                    ("fields".into(), arr_of(fields, field_decl_json)),
                ],
                children,
            )
        }
        Decl::Enum {
            span,
            visibility,
            kw,
            name,
            generics,
            where_bounds,
            variants,
        } => {
            let mut children = vec![token_json(kw), token_json(name)];
            children.extend(generics.iter().map(generic_param_json));
            children.extend(where_bounds.iter().map(where_bound_json));
            children.extend(variants.iter().map(variant_json));
            node(
                "EnumDecl",
                *span,
                vec![
                    ("visibility".into(), opt_tok(visibility)),
                    ("kw".into(), token_json(kw)),
                    ("name".into(), token_json(name)),
                    ("generics".into(), arr_of(generics, generic_param_json)),
                    (
                        "where_bounds".into(),
                        arr_of(where_bounds, where_bound_json),
                    ),
                    ("variants".into(), arr_of(variants, variant_json)),
                ],
                children,
            )
        }
        Decl::TypeAlias {
            span,
            visibility,
            kw,
            name,
            generics,
            where_bounds,
            ty,
            semi,
        } => {
            let mut children = vec![token_json(kw), token_json(name)];
            children.extend(generics.iter().map(generic_param_json));
            children.extend(where_bounds.iter().map(where_bound_json));
            children.push(type_json(ty));
            children.push(token_json(semi));
            node(
                "TypeAliasDecl",
                *span,
                vec![
                    ("visibility".into(), opt_tok(visibility)),
                    ("kw".into(), token_json(kw)),
                    ("name".into(), token_json(name)),
                    ("generics".into(), arr_of(generics, generic_param_json)),
                    (
                        "where_bounds".into(),
                        arr_of(where_bounds, where_bound_json),
                    ),
                    ("ty".into(), type_json(ty)),
                    ("semi".into(), token_json(semi)),
                ],
                children,
            )
        }
        Decl::Const {
            span,
            visibility,
            kw,
            name,
            ty,
            eq,
            value,
            semi,
        } => node(
            "ConstDecl",
            *span,
            vec![
                ("visibility".into(), opt_tok(visibility)),
                ("kw".into(), token_json(kw)),
                ("name".into(), token_json(name)),
                ("ty".into(), type_json(ty)),
                ("eq".into(), token_json(eq)),
                ("value".into(), expr_json(value)),
                ("semi".into(), token_json(semi)),
            ],
            vec![
                token_json(kw),
                token_json(name),
                type_json(ty),
                token_json(eq),
                expr_json(value),
                token_json(semi),
            ],
        ),
        Decl::Trait {
            span,
            visibility,
            kw,
            name,
            generics,
            supertraits,
            where_bounds,
            items,
        } => {
            let mut children = vec![token_json(kw), token_json(name)];
            children.extend(generics.iter().map(generic_param_json));
            children.extend(supertraits.iter().map(trait_ref_json));
            children.extend(where_bounds.iter().map(where_bound_json));
            children.extend(items.iter().map(trait_item_json));
            node(
                "TraitDecl",
                *span,
                vec![
                    ("visibility".into(), opt_tok(visibility)),
                    ("kw".into(), token_json(kw)),
                    ("name".into(), token_json(name)),
                    ("generics".into(), arr_of(generics, generic_param_json)),
                    ("supertraits".into(), arr_of(supertraits, trait_ref_json)),
                    (
                        "where_bounds".into(),
                        arr_of(where_bounds, where_bound_json),
                    ),
                    ("items".into(), arr_of(items, trait_item_json)),
                ],
                children,
            )
        }
        Decl::Impl {
            span,
            visibility,
            kw,
            generics,
            trait_ref,
            for_tok,
            ty,
            where_bounds,
            items,
        } => {
            let mut children = vec![token_json(kw)];
            children.extend(generics.iter().map(generic_param_json));
            if let Some(tr) = trait_ref {
                children.push(trait_ref_json(tr));
            }
            children.push(type_json(ty));
            children.extend(where_bounds.iter().map(where_bound_json));
            children.extend(items.iter().map(impl_item_json));
            node(
                "ImplDecl",
                *span,
                vec![
                    ("visibility".into(), opt_tok(visibility)),
                    ("kw".into(), token_json(kw)),
                    ("generics".into(), arr_of(generics, generic_param_json)),
                    (
                        "trait_ref".into(),
                        match trait_ref {
                            Some(tr) => trait_ref_json(tr),
                            None => Json::Null,
                        },
                    ),
                    ("for_tok".into(), opt_tok(for_tok)),
                    ("ty".into(), type_json(ty)),
                    (
                        "where_bounds".into(),
                        arr_of(where_bounds, where_bound_json),
                    ),
                    ("items".into(), arr_of(items, impl_item_json)),
                ],
                children,
            )
        }
        Decl::Mod {
            span,
            visibility,
            kw,
            name,
            items,
        } => node(
            "ModDecl",
            *span,
            vec![
                ("visibility".into(), opt_tok(visibility)),
                ("kw".into(), token_json(kw)),
                ("name".into(), token_json(name)),
                ("items".into(), arr_of(items, decl_json)),
            ],
            {
                let mut c = vec![token_json(kw), token_json(name)];
                c.extend(items.iter().map(decl_json));
                c
            },
        ),
    }
}

fn fn_decl_json(f: &FnDecl) -> Json {
    let mut children = Vec::new();
    if let Some(v) = &f.visibility {
        children.push(token_json(v));
    }
    if let Some(c) = &f.comptime {
        children.push(token_json(c));
    }
    children.push(token_json(&f.kw));
    children.push(token_json(&f.name));
    children.extend(f.generics.iter().map(generic_param_json));
    children.extend(f.params.iter().map(param_json));
    if let Some(r) = &f.ret {
        children.push(type_json(r));
    }
    children.extend(f.effects.iter().map(token_json));
    children.extend(f.where_bounds.iter().map(where_bound_json));
    children.push(block_json(&f.body));
    node(
        "FnDecl",
        f.span,
        vec![
            ("visibility".into(), opt_tok(&f.visibility)),
            ("comptime".into(), opt_tok(&f.comptime)),
            ("kw".into(), token_json(&f.kw)),
            ("name".into(), token_json(&f.name)),
            ("name_text".into(), s(f.name.text.clone())),
            ("generics".into(), arr_of(&f.generics, generic_param_json)),
            ("params".into(), arr_of(&f.params, param_json)),
            (
                "ret".into(),
                match &f.ret {
                    Some(r) => type_json(r),
                    None => Json::Null,
                },
            ),
            ("effects".into(), tok_arr(&f.effects)),
            (
                "effect_texts".into(),
                Json::Arr(f.effects.iter().map(|t| s(t.text.clone())).collect()),
            ),
            ("has_effect_set".into(), Json::Bool(f.has_effect_set)),
            (
                "where_bounds".into(),
                arr_of(&f.where_bounds, where_bound_json),
            ),
            ("body".into(), block_json(&f.body)),
        ],
        children,
    )
}

fn fn_head_json(h: &FnHead) -> Json {
    let mut children = vec![token_json(&h.kw), token_json(&h.name)];
    children.extend(h.generics.iter().map(generic_param_json));
    children.extend(h.params.iter().map(param_json));
    if let Some(r) = &h.ret {
        children.push(type_json(r));
    }
    children.extend(h.effects.iter().map(token_json));
    children.extend(h.where_bounds.iter().map(where_bound_json));
    node(
        "FnHead",
        h.span,
        vec![
            ("kw".into(), token_json(&h.kw)),
            ("name".into(), token_json(&h.name)),
            ("name_text".into(), s(h.name.text.clone())),
            ("generics".into(), arr_of(&h.generics, generic_param_json)),
            ("params".into(), arr_of(&h.params, param_json)),
            (
                "ret".into(),
                match &h.ret {
                    Some(r) => type_json(r),
                    None => Json::Null,
                },
            ),
            ("effects".into(), tok_arr(&h.effects)),
            (
                "effect_texts".into(),
                Json::Arr(h.effects.iter().map(|t| s(t.text.clone())).collect()),
            ),
            ("has_effect_set".into(), Json::Bool(h.has_effect_set)),
            (
                "where_bounds".into(),
                arr_of(&h.where_bounds, where_bound_json),
            ),
        ],
        children,
    )
}

fn generic_param_json(g: &GenericParam) -> Json {
    let mut children = vec![token_json(&g.name)];
    children.extend(g.bounds.iter().map(trait_ref_json));
    node(
        "GenericParam",
        g.span,
        vec![
            ("name".into(), token_json(&g.name)),
            ("name_text".into(), s(g.name.text.clone())),
            ("bounds".into(), arr_of(&g.bounds, trait_ref_json)),
        ],
        children,
    )
}

fn where_bound_json(w: &WhereBound) -> Json {
    let mut children = vec![type_json(&w.ty)];
    children.extend(w.bounds.iter().map(trait_ref_json));
    node(
        "WhereBound",
        w.span,
        vec![
            ("ty".into(), type_json(&w.ty)),
            ("bounds".into(), arr_of(&w.bounds, trait_ref_json)),
        ],
        children,
    )
}

fn param_json(p: &Param) -> Json {
    match p {
        Param::Receiver {
            span,
            amp,
            mutable,
            self_tok,
        } => node(
            "ParamReceiver",
            *span,
            vec![
                ("amp".into(), opt_tok(amp)),
                ("mutable".into(), opt_tok(mutable)),
                ("self_tok".into(), token_json(self_tok)),
            ],
            {
                let mut c = Vec::new();
                if let Some(a) = amp {
                    c.push(token_json(a));
                }
                if let Some(m) = mutable {
                    c.push(token_json(m));
                }
                c.push(token_json(self_tok));
                c
            },
        ),
        Param::Named {
            span,
            mutable,
            pattern,
            ty,
            const_tok,
        } => node(
            "ParamNamed",
            *span,
            vec![
                ("mutable".into(), opt_tok(mutable)),
                ("pattern".into(), pattern_json(pattern)),
                ("ty".into(), type_json(ty)),
                ("const_tok".into(), opt_tok(const_tok)),
            ],
            {
                let mut c = Vec::new();
                if let Some(m) = mutable {
                    c.push(token_json(m));
                }
                c.push(pattern_json(pattern));
                c.push(type_json(ty));
                if let Some(ct) = const_tok {
                    c.push(token_json(ct));
                }
                c
            },
        ),
    }
}

fn field_decl_json(f: &FieldDecl) -> Json {
    node(
        "FieldDecl",
        f.span,
        vec![
            ("name".into(), token_json(&f.name)),
            ("name_text".into(), s(f.name.text.clone())),
            ("ty".into(), type_json(&f.ty)),
        ],
        vec![token_json(&f.name), type_json(&f.ty)],
    )
}

fn variant_json(v: &Variant) -> Json {
    let (payload, payload_children): (Json, Vec<Json>) = match &v.payload {
        None => (Json::Null, Vec::new()),
        Some(VariantPayload::Tuple(tys)) => {
            let span = match (tys.first(), tys.last()) {
                (Some(a), Some(b)) => a.span().join(b.span()),
                _ => Span {
                    start: v.name.span.end,
                    end: v.name.span.end,
                },
            };
            let items = arr_of(tys, type_json);
            let node_json = node(
                "VariantPayloadTuple",
                span,
                vec![("elems".into(), items.clone())],
                tys.iter().map(type_json).collect(),
            );
            (node_json.clone(), vec![node_json])
        }
        Some(VariantPayload::Struct(fields)) => {
            let span = match (fields.first(), fields.last()) {
                (Some(a), Some(b)) => a.span.join(b.span),
                _ => Span {
                    start: v.name.span.end,
                    end: v.name.span.end,
                },
            };
            let items = arr_of(fields, field_decl_json);
            let node_json = node(
                "VariantPayloadStruct",
                span,
                vec![("fields".into(), items.clone())],
                fields.iter().map(field_decl_json).collect(),
            );
            (node_json.clone(), vec![node_json])
        }
    };
    let mut children = vec![token_json(&v.dot), token_json(&v.name)];
    children.extend(payload_children);
    node(
        "Variant",
        v.span,
        vec![
            ("dot".into(), token_json(&v.dot)),
            ("name".into(), token_json(&v.name)),
            ("name_text".into(), s(v.name.text.clone())),
            ("payload".into(), payload),
        ],
        children,
    )
}

fn trait_item_json(it: &TraitItem) -> Json {
    match it {
        TraitItem::Fn { span, head, semi } => node(
            "TraitItemFn",
            *span,
            vec![
                ("head".into(), fn_head_json(head)),
                ("semi".into(), token_json(semi)),
            ],
            vec![fn_head_json(head), token_json(semi)],
        ),
        TraitItem::AssocType {
            span,
            kw,
            name,
            generics,
            semi,
        } => node(
            "TraitItemAssocType",
            *span,
            vec![
                ("kw".into(), token_json(kw)),
                ("name".into(), token_json(name)),
                ("name_text".into(), s(name.text.clone())),
                ("generics".into(), arr_of(generics, generic_param_json)),
                ("semi".into(), token_json(semi)),
            ],
            {
                let mut c = vec![token_json(kw), token_json(name)];
                c.extend(generics.iter().map(generic_param_json));
                c.push(token_json(semi));
                c
            },
        ),
        TraitItem::Const {
            span,
            visibility,
            kw,
            name,
            ty,
            eq,
            value,
            semi,
        } => node(
            "TraitItemConst",
            *span,
            vec![
                ("visibility".into(), opt_tok(visibility)),
                ("kw".into(), token_json(kw)),
                ("name".into(), token_json(name)),
                ("name_text".into(), s(name.text.clone())),
                ("ty".into(), type_json(ty)),
                ("eq".into(), token_json(eq)),
                ("value".into(), expr_json(value)),
                ("semi".into(), token_json(semi)),
            ],
            vec![
                token_json(kw),
                token_json(name),
                type_json(ty),
                token_json(eq),
                expr_json(value),
                token_json(semi),
            ],
        ),
    }
}

fn impl_item_json(it: &ImplItem) -> Json {
    match it {
        ImplItem::Fn(f) => fn_decl_json(f),
        ImplItem::AssocType {
            span,
            kw,
            name,
            generics,
            eq,
            ty,
            semi,
        } => node(
            "ImplItemAssocType",
            *span,
            vec![
                ("kw".into(), token_json(kw)),
                ("name".into(), token_json(name)),
                ("name_text".into(), s(name.text.clone())),
                ("generics".into(), arr_of(generics, generic_param_json)),
                ("eq".into(), token_json(eq)),
                ("ty".into(), type_json(ty)),
                ("semi".into(), token_json(semi)),
            ],
            {
                let mut c = vec![token_json(kw), token_json(name)];
                c.extend(generics.iter().map(generic_param_json));
                c.push(token_json(eq));
                c.push(type_json(ty));
                c.push(token_json(semi));
                c
            },
        ),
    }
}

// ------------------------------------------------------------------ types

fn type_json(ty: &TypeExpr) -> Json {
    match ty {
        TypeExpr::Path {
            span,
            segments,
            args,
        } => node(
            "TypePath",
            *span,
            vec![
                ("segments".into(), tok_arr(segments)),
                (
                    "segment_texts".into(),
                    Json::Arr(segments.iter().map(|t| s(t.text.clone())).collect()),
                ),
                ("args".into(), arr_of(args, type_arg_json)),
            ],
            {
                let mut c: Vec<Json> = segments.iter().map(token_json).collect();
                c.extend(args.iter().map(type_arg_json));
                c
            },
        ),
        TypeExpr::Ref {
            span,
            amp,
            mutable,
            inner,
        } => node(
            "TypeRef",
            *span,
            vec![
                ("amp".into(), token_json(amp)),
                ("mutable".into(), opt_tok(mutable)),
                ("inner".into(), type_json(inner)),
            ],
            {
                let mut c = vec![token_json(amp)];
                if let Some(m) = mutable {
                    c.push(token_json(m));
                }
                c.push(type_json(inner));
                c
            },
        ),
        TypeExpr::Tuple { span, elems } => node(
            "TypeTuple",
            *span,
            vec![("elems".into(), arr_of(elems, type_json))],
            elems.iter().map(type_json).collect(),
        ),
        TypeExpr::Fn {
            span,
            params,
            ret,
            effects,
        } => node(
            "TypeFn",
            *span,
            vec![
                ("params".into(), arr_of(params, type_json)),
                (
                    "ret".into(),
                    match ret {
                        Some(r) => type_json(r),
                        None => Json::Null,
                    },
                ),
                ("effects".into(), tok_arr(effects)),
                (
                    "effect_texts".into(),
                    Json::Arr(effects.iter().map(|t| s(t.text.clone())).collect()),
                ),
            ],
            {
                let mut c: Vec<Json> = params.iter().map(type_json).collect();
                if let Some(r) = ret {
                    c.push(type_json(r));
                }
                c.extend(effects.iter().map(token_json));
                c
            },
        ),
        TypeExpr::Dyn {
            span,
            kw,
            trait_ref,
        } => node(
            "TypeDyn",
            *span,
            vec![
                ("kw".into(), token_json(kw)),
                ("trait_ref".into(), trait_ref_json(trait_ref)),
            ],
            vec![token_json(kw), trait_ref_json(trait_ref)],
        ),
        TypeExpr::Projection {
            span,
            lt,
            self_ty,
            as_tok,
            trait_ref,
            gt,
            double_colon,
            assoc,
        } => node(
            "TypeProjection",
            *span,
            vec![
                ("lt".into(), token_json(lt)),
                ("self_ty".into(), type_json(self_ty)),
                ("as_tok".into(), token_json(as_tok)),
                ("trait_ref".into(), trait_ref_json(trait_ref)),
                ("gt".into(), token_json(gt)),
                ("double_colon".into(), token_json(double_colon)),
                ("assoc".into(), token_json(assoc)),
                ("assoc_text".into(), s(assoc.text.clone())),
            ],
            vec![
                token_json(lt),
                type_json(self_ty),
                token_json(as_tok),
                trait_ref_json(trait_ref),
                token_json(gt),
                token_json(double_colon),
                token_json(assoc),
            ],
        ),
    }
}

fn type_arg_json(a: &TypeArg) -> Json {
    match a {
        TypeArg::Type(ty) => node(
            "TypeArgType",
            ty.span(),
            vec![("ty".into(), type_json(ty))],
            vec![type_json(ty)],
        ),
        TypeArg::Const { span, text } => node(
            "TypeArgConst",
            *span,
            vec![
                ("text".into(), s(text.clone())),
                ("token_text".into(), s(text.clone())),
            ],
            Vec::new(),
        ),
        TypeArg::Index(term) => node(
            "TypeArgIndex",
            term.span(),
            vec![("index".into(), index_term_json(term))],
            vec![index_term_json(term)],
        ),
    }
}

fn index_term_json(t: &IndexTerm) -> Json {
    match t {
        IndexTerm::Const { span, text } => node(
            "IndexConst",
            *span,
            vec![
                ("text".into(), s(text.clone())),
                ("token_text".into(), s(text.clone())),
            ],
            Vec::new(),
        ),
        IndexTerm::Binder { span, tok } => node(
            "IndexBinder",
            *span,
            vec![
                ("tok".into(), token_json(tok)),
                ("name_text".into(), s(tok.text.clone())),
            ],
            vec![token_json(tok)],
        ),
        IndexTerm::Succ { span, kw, inner } => node(
            "IndexSucc",
            *span,
            vec![
                ("kw".into(), token_json(kw)),
                ("inner".into(), index_term_json(inner)),
            ],
            vec![token_json(kw), index_term_json(inner)],
        ),
        IndexTerm::Shape { span, elems } => node(
            "IndexShape",
            *span,
            vec![("elems".into(), arr_of(elems, index_term_json))],
            elems.iter().map(index_term_json).collect(),
        ),
    }
}

fn trait_ref_json(tr: &TraitRef) -> Json {
    match tr {
        TraitRef::Path {
            span,
            segments,
            args,
        } => node(
            "TraitRefPath",
            *span,
            vec![
                ("segments".into(), tok_arr(segments)),
                (
                    "segment_texts".into(),
                    Json::Arr(segments.iter().map(|t| s(t.text.clone())).collect()),
                ),
                ("args".into(), arr_of(args, type_arg_json)),
            ],
            {
                let mut c: Vec<Json> = segments.iter().map(token_json).collect();
                c.extend(args.iter().map(type_arg_json));
                c
            },
        ),
        TraitRef::Fn {
            span,
            kw,
            params,
            ret,
            effects,
        } => node(
            "TraitRefFn",
            *span,
            vec![
                ("kw".into(), token_json(kw)),
                ("params".into(), arr_of(params, type_json)),
                (
                    "ret".into(),
                    match ret {
                        Some(r) => type_json(r),
                        None => Json::Null,
                    },
                ),
                ("effects".into(), tok_arr(effects)),
                (
                    "effect_texts".into(),
                    Json::Arr(effects.iter().map(|t| s(t.text.clone())).collect()),
                ),
            ],
            {
                let mut c = vec![token_json(kw)];
                c.extend(params.iter().map(type_json));
                if let Some(r) = ret {
                    c.push(type_json(r));
                }
                c.extend(effects.iter().map(token_json));
                c
            },
        ),
    }
}

// --------------------------------------------------------------- patterns

fn pattern_json(p: &Pattern) -> Json {
    match p {
        Pattern::Wildcard { span, tok } => node(
            "PatternWildcard",
            *span,
            vec![("tok".into(), token_json(tok))],
            vec![token_json(tok)],
        ),
        Pattern::Binding { span, tok } => node(
            "PatternBinding",
            *span,
            vec![
                ("tok".into(), token_json(tok)),
                ("name_text".into(), s(tok.text.clone())),
            ],
            vec![token_json(tok)],
        ),
        Pattern::Literal { span, tok } => node(
            "PatternLiteral",
            *span,
            vec![
                ("tok".into(), token_json(tok)),
                ("token_text".into(), s(tok.text.clone())),
            ],
            vec![token_json(tok)],
        ),
        Pattern::Ctor {
            span,
            dot,
            name,
            args,
        } => node(
            "PatternCtor",
            *span,
            vec![
                ("dot".into(), token_json(dot)),
                ("name".into(), token_json(name)),
                ("name_text".into(), s(name.text.clone())),
                (
                    "args".into(),
                    match args {
                        Some(a) => ctor_args_json(a),
                        None => Json::Null,
                    },
                ),
            ],
            {
                let mut c = vec![token_json(dot), token_json(name)];
                if let Some(a) = args {
                    c.push(ctor_args_json(a));
                }
                c
            },
        ),
        Pattern::Struct {
            span,
            path,
            fields,
            rest,
        } => node(
            "PatternStruct",
            *span,
            vec![
                ("path".into(), tok_arr(path)),
                (
                    "segment_texts".into(),
                    Json::Arr(path.iter().map(|t| s(t.text.clone())).collect()),
                ),
                ("fields".into(), arr_of(fields, struct_pat_field_json)),
                ("rest".into(), Json::Bool(*rest)),
            ],
            {
                let mut c: Vec<Json> = path.iter().map(token_json).collect();
                c.extend(fields.iter().map(struct_pat_field_json));
                c
            },
        ),
        Pattern::Tuple { span, elems } => node(
            "PatternTuple",
            *span,
            vec![("elems".into(), arr_of(elems, pattern_json))],
            elems.iter().map(pattern_json).collect(),
        ),
        Pattern::Bind { span, name, inner } => node(
            "PatternBind",
            *span,
            vec![
                ("name".into(), token_json(name)),
                ("name_text".into(), s(name.text.clone())),
                ("inner".into(), pattern_json(inner)),
            ],
            vec![token_json(name), pattern_json(inner)],
        ),
        Pattern::Mode {
            span,
            mode,
            mode_tok,
            inner,
        } => node(
            "PatternMode",
            *span,
            vec![
                (
                    "mode".into(),
                    s(match mode {
                        PatternMode::Ref => "Ref",
                        PatternMode::Inout => "Inout",
                        PatternMode::Move => "Move",
                    }),
                ),
                ("mode_tok".into(), token_json(mode_tok)),
                ("inner".into(), pattern_json(inner)),
            ],
            vec![token_json(mode_tok), pattern_json(inner)],
        ),
    }
}

fn ctor_args_json(a: &CtorArgs) -> Json {
    match a {
        CtorArgs::Tuple { span, elems } => node(
            "CtorArgsTuple",
            *span,
            vec![("elems".into(), arr_of(elems, pattern_json))],
            elems.iter().map(pattern_json).collect(),
        ),
        CtorArgs::Struct { span, fields, rest } => node(
            "CtorArgsStruct",
            *span,
            vec![
                ("fields".into(), arr_of(fields, struct_pat_field_json)),
                ("rest".into(), Json::Bool(*rest)),
            ],
            fields.iter().map(struct_pat_field_json).collect(),
        ),
    }
}

fn struct_pat_field_json(f: &StructPatField) -> Json {
    node(
        "StructPatField",
        f.span,
        vec![
            ("name".into(), opt_tok(&f.name)),
            (
                "name_text".into(),
                match &f.name {
                    Some(n) => s(n.text.clone()),
                    None => Json::Null,
                },
            ),
            ("pattern".into(), pattern_json(&f.pattern)),
        ],
        {
            let mut c = Vec::new();
            if let Some(n) = &f.name {
                c.push(token_json(n));
            }
            c.push(pattern_json(&f.pattern));
            c
        },
    )
}

// ------------------------------------------------------------ expressions

fn path_expr_json(p: &PathExpr) -> Json {
    let mut children = Vec::new();
    if let Some(d) = &p.leading_dot {
        children.push(token_json(d));
    }
    children.extend(p.segments.iter().map(token_json));
    children.extend(p.type_args.iter().map(type_arg_json));
    node(
        "PathExpr",
        p.span,
        vec![
            ("leading_dot".into(), opt_tok(&p.leading_dot)),
            ("segments".into(), tok_arr(&p.segments)),
            (
                "segment_texts".into(),
                Json::Arr(p.segments.iter().map(|t| s(t.text.clone())).collect()),
            ),
            ("type_args".into(), arr_of(&p.type_args, type_arg_json)),
        ],
        children,
    )
}

fn field_init_json(f: &FieldInit) -> Json {
    node(
        "FieldInit",
        f.span,
        vec![
            ("name".into(), token_json(&f.name)),
            ("name_text".into(), s(f.name.text.clone())),
            (
                "value".into(),
                match &f.value {
                    Some(v) => expr_json(v),
                    None => Json::Null,
                },
            ),
        ],
        {
            let mut c = vec![token_json(&f.name)];
            if let Some(v) = &f.value {
                c.push(expr_json(v));
            }
            c
        },
    )
}

fn call_arg_json(a: &CallArg) -> Json {
    node(
        "CallArg",
        a.span,
        vec![
            ("label".into(), opt_tok(&a.label)),
            (
                "label_text".into(),
                match &a.label {
                    Some(l) => s(l.text.clone()),
                    None => Json::Null,
                },
            ),
            ("expr".into(), expr_json(&a.expr)),
        ],
        {
            let mut c = Vec::new();
            if let Some(l) = &a.label {
                c.push(token_json(l));
            }
            c.push(expr_json(&a.expr));
            c
        },
    )
}

fn else_json(e: &Else) -> Json {
    match e {
        Else::Block(b) => node(
            "ElseBlock",
            b.span,
            vec![("block".into(), block_json(b))],
            vec![block_json(b)],
        ),
        Else::If(inner) => node(
            "ElseIf",
            inner.span(),
            vec![("expr".into(), expr_json(inner))],
            vec![expr_json(inner)],
        ),
    }
}

fn match_arm_json(a: &MatchArm) -> Json {
    node(
        "MatchArm",
        a.span,
        vec![
            ("patterns".into(), arr_of(&a.patterns, pattern_json)),
            (
                "guard".into(),
                match &a.guard {
                    Some(g) => expr_json(g),
                    None => Json::Null,
                },
            ),
            ("result".into(), arm_result_json(&a.result)),
            ("comma".into(), token_json(&a.comma)),
        ],
        {
            let mut c: Vec<Json> = a.patterns.iter().map(pattern_json).collect();
            if let Some(g) = &a.guard {
                c.push(expr_json(g));
            }
            c.push(arm_result_json(&a.result));
            c.push(token_json(&a.comma));
            c
        },
    )
}

fn select_arm_json(a: &SelectArm) -> Json {
    node(
        "SelectArm",
        a.span,
        vec![
            (
                "scrutinee".into(),
                match &a.scrutinee {
                    Some(scr) => expr_json(scr),
                    None => Json::Null,
                },
            ),
            ("result".into(), arm_result_json(&a.result)),
            ("comma".into(), token_json(&a.comma)),
        ],
        {
            let mut c = Vec::new();
            if let Some(scr) = &a.scrutinee {
                c.push(expr_json(scr));
            }
            c.push(arm_result_json(&a.result));
            c.push(token_json(&a.comma));
            c
        },
    )
}

fn arm_result_json(r: &ArmResult) -> Json {
    match r {
        ArmResult::Fail {
            span,
            fail_tok,
            expr,
        } => node(
            "ArmResultFail",
            *span,
            vec![
                ("fail_tok".into(), token_json(fail_tok)),
                ("expr".into(), expr_json(expr)),
            ],
            vec![token_json(fail_tok), expr_json(expr)],
        ),
        ArmResult::Expr(e) => node(
            "ArmResultExpr",
            e.span(),
            vec![("expr".into(), expr_json(e))],
            vec![expr_json(e)],
        ),
    }
}

fn closure_param_json(p: &ClosureParam) -> Json {
    node(
        "ClosureParam",
        p.span,
        vec![
            ("mutable".into(), opt_tok(&p.mutable)),
            ("pattern".into(), pattern_json(&p.pattern)),
            (
                "ty".into(),
                match &p.ty {
                    Some(t) => type_json(t),
                    None => Json::Null,
                },
            ),
        ],
        {
            let mut c = Vec::new();
            if let Some(m) = &p.mutable {
                c.push(token_json(m));
            }
            c.push(pattern_json(&p.pattern));
            if let Some(t) = &p.ty {
                c.push(type_json(t));
            }
            c
        },
    )
}

fn expr_json(e: &Expr) -> Json {
    match e {
        Expr::Literal { span, tok } => node(
            "Literal",
            *span,
            vec![
                ("tok".into(), token_json(tok)),
                ("token_text".into(), s(tok.text.clone())),
            ],
            vec![token_json(tok)],
        ),
        Expr::Path(p) => {
            let pe = path_expr_json(p);
            // Flatten PathExpr fields onto the Expr node for direct consumers;
            // the nested `path` node keeps the CST shape explicit.
            let mut fields: Vec<(String, Json)> = vec![
                ("leading_dot".into(), opt_tok(&p.leading_dot)),
                ("segments".into(), tok_arr(&p.segments)),
                (
                    "segment_texts".into(),
                    Json::Arr(p.segments.iter().map(|t| s(t.text.clone())).collect()),
                ),
                ("type_args".into(), arr_of(&p.type_args, type_arg_json)),
                ("path".into(), pe.clone()),
            ];
            let children = match pe {
                Json::Obj(pairs) => pairs
                    .into_iter()
                    .find(|(k, _)| k == "children")
                    .map(|(_, v)| match v {
                        Json::Arr(a) => a,
                        _ => Vec::new(),
                    })
                    .unwrap_or_default(),
                _ => Vec::new(),
            };
            fields.retain(|(k, _)| k != "children");
            node("Path", p.span, fields, children)
        }
        Expr::Unit { span } => node("Unit", *span, Vec::new(), Vec::new()),
        Expr::Tuple { span, elems } => node(
            "Tuple",
            *span,
            vec![("elems".into(), arr_of(elems, expr_json))],
            elems.iter().map(expr_json).collect(),
        ),
        Expr::Group { span, inner } => node(
            "Group",
            *span,
            vec![("inner".into(), expr_json(inner))],
            vec![expr_json(inner)],
        ),
        Expr::List { span, elems } => node(
            "List",
            *span,
            vec![("elems".into(), arr_of(elems, expr_json))],
            elems.iter().map(expr_json).collect(),
        ),
        Expr::StructLit { span, path, fields } => node(
            "StructLit",
            *span,
            vec![
                ("path".into(), path_expr_json(path)),
                ("fields".into(), arr_of(fields, field_init_json)),
            ],
            {
                let mut c = vec![path_expr_json(path)];
                c.extend(fields.iter().map(field_init_json));
                c
            },
        ),
        Expr::Closure { span, params, body } => node(
            "Closure",
            *span,
            vec![
                ("params".into(), arr_of(params, closure_param_json)),
                ("body".into(), expr_json(body)),
            ],
            {
                let mut c: Vec<Json> = params.iter().map(closure_param_json).collect();
                c.push(expr_json(body));
                c
            },
        ),
        Expr::If {
            span,
            cond,
            then_block,
            els,
        } => node(
            "If",
            *span,
            vec![
                ("cond".into(), expr_json(cond)),
                ("then_block".into(), block_json(then_block)),
                (
                    "els".into(),
                    match els {
                        Some(el) => else_json(el),
                        None => Json::Null,
                    },
                ),
            ],
            {
                let mut c = vec![expr_json(cond), block_json(then_block)];
                if let Some(el) = els {
                    c.push(else_json(el));
                }
                c
            },
        ),
        Expr::While { span, cond, body } => node(
            "While",
            *span,
            vec![
                ("cond".into(), expr_json(cond)),
                ("body".into(), block_json(body)),
            ],
            vec![expr_json(cond), block_json(body)],
        ),
        Expr::For {
            span,
            pattern,
            iter,
            body,
        } => node(
            "For",
            *span,
            vec![
                ("pattern".into(), pattern_json(pattern)),
                ("iter".into(), expr_json(iter)),
                ("body".into(), block_json(body)),
            ],
            vec![pattern_json(pattern), expr_json(iter), block_json(body)],
        ),
        Expr::Match {
            span,
            scrutinee,
            arms,
        } => node(
            "Match",
            *span,
            vec![
                ("scrutinee".into(), expr_json(scrutinee)),
                ("arms".into(), arr_of(arms, match_arm_json)),
            ],
            {
                let mut c = vec![expr_json(scrutinee)];
                c.extend(arms.iter().map(match_arm_json));
                c
            },
        ),
        Expr::Scope { span, kw, body } => node(
            "Scope",
            *span,
            vec![
                ("kw".into(), token_json(kw)),
                ("body".into(), block_json(body)),
            ],
            vec![token_json(kw), block_json(body)],
        ),
        Expr::Spawn { span, kw, body } => node(
            "Spawn",
            *span,
            vec![
                ("kw".into(), token_json(kw)),
                ("body".into(), block_json(body)),
            ],
            vec![token_json(kw), block_json(body)],
        ),
        Expr::Shield { span, kw, body } => node(
            "Shield",
            *span,
            vec![
                ("kw".into(), token_json(kw)),
                ("body".into(), block_json(body)),
            ],
            vec![token_json(kw), block_json(body)],
        ),
        Expr::Select { span, kw, arms } => node(
            "Select",
            *span,
            vec![
                ("kw".into(), token_json(kw)),
                ("arms".into(), arr_of(arms, select_arm_json)),
            ],
            {
                let mut c = vec![token_json(kw)];
                c.extend(arms.iter().map(select_arm_json));
                c
            },
        ),
        Expr::BlockExpr(b) => node(
            "BlockExpr",
            b.span,
            vec![("block".into(), block_json(b))],
            vec![block_json(b)],
        ),
        Expr::Unary {
            span,
            op,
            mutable,
            operand,
        } => node(
            "Unary",
            *span,
            vec![
                ("op".into(), token_json(op)),
                ("op_text".into(), s(op.text.clone())),
                ("mutable".into(), opt_tok(mutable)),
                ("operand".into(), expr_json(operand)),
            ],
            {
                let mut c = vec![token_json(op)];
                if let Some(m) = mutable {
                    c.push(token_json(m));
                }
                c.push(expr_json(operand));
                c
            },
        ),
        Expr::Binary {
            span,
            op,
            left,
            right,
        } => node(
            "Binary",
            *span,
            vec![
                ("op".into(), token_json(op)),
                ("op_text".into(), s(op.text.clone())),
                ("left".into(), expr_json(left)),
                ("right".into(), expr_json(right)),
            ],
            vec![token_json(op), expr_json(left), expr_json(right)],
        ),
        Expr::Range {
            span,
            start,
            end,
            inclusive,
            op,
        } => node(
            "Range",
            *span,
            vec![
                (
                    "start".into(),
                    match start {
                        Some(x) => expr_json(x),
                        None => Json::Null,
                    },
                ),
                (
                    "end".into(),
                    match end {
                        Some(x) => expr_json(x),
                        None => Json::Null,
                    },
                ),
                ("inclusive".into(), Json::Bool(*inclusive)),
                ("op".into(), token_json(op)),
                ("op_text".into(), s(op.text.clone())),
            ],
            {
                let mut c = Vec::new();
                if let Some(x) = start {
                    c.push(expr_json(x));
                }
                if let Some(x) = end {
                    c.push(expr_json(x));
                }
                c.push(token_json(op));
                c
            },
        ),
        Expr::Call { span, callee, args } => node(
            "Call",
            *span,
            vec![
                ("callee".into(), expr_json(callee)),
                ("args".into(), arr_of(args, call_arg_json)),
            ],
            {
                let mut c = vec![expr_json(callee)];
                c.extend(args.iter().map(call_arg_json));
                c
            },
        ),
        Expr::TrailingCall {
            span,
            call,
            lpipe,
            params,
            rpipe,
            block,
        } => node(
            "TrailingCall",
            *span,
            vec![
                ("call".into(), expr_json(call)),
                ("lpipe".into(), opt_tok(lpipe)),
                ("params".into(), arr_of(params, closure_param_json)),
                ("rpipe".into(), opt_tok(rpipe)),
                ("block".into(), block_json(block)),
            ],
            {
                let mut c = vec![expr_json(call)];
                if let Some(lp) = lpipe {
                    c.push(token_json(lp));
                }
                c.extend(params.iter().map(closure_param_json));
                if let Some(rp) = rpipe {
                    c.push(token_json(rp));
                }
                c.push(block_json(block));
                c
            },
        ),
        Expr::Field {
            span,
            base,
            dot,
            name,
            type_args,
        } => node(
            "Field",
            *span,
            vec![
                ("base".into(), expr_json(base)),
                ("dot".into(), token_json(dot)),
                ("name".into(), token_json(name)),
                ("name_text".into(), s(name.text.clone())),
                ("type_args".into(), arr_of(type_args, type_arg_json)),
            ],
            {
                let mut c = vec![expr_json(base), token_json(dot), token_json(name)];
                c.extend(type_args.iter().map(type_arg_json));
                c
            },
        ),
        Expr::Index { span, base, index } => node(
            "Index",
            *span,
            vec![
                ("base".into(), expr_json(base)),
                ("index".into(), expr_json(index)),
            ],
            vec![expr_json(base), expr_json(index)],
        ),
        Expr::MultiIndex {
            span,
            base,
            indices,
        } => node(
            "MultiIndex",
            *span,
            vec![
                ("base".into(), expr_json(base)),
                ("indices".into(), arr_of(indices, expr_json)),
            ],
            {
                let mut c = vec![expr_json(base)];
                c.extend(indices.iter().map(expr_json));
                c
            },
        ),
        Expr::Slice {
            span,
            base,
            start,
            end,
            inclusive,
        } => node(
            "Slice",
            *span,
            vec![
                ("base".into(), expr_json(base)),
                (
                    "start".into(),
                    match start {
                        Some(x) => expr_json(x),
                        None => Json::Null,
                    },
                ),
                (
                    "end".into(),
                    match end {
                        Some(x) => expr_json(x),
                        None => Json::Null,
                    },
                ),
                ("inclusive".into(), Json::Bool(*inclusive)),
            ],
            {
                let mut c = vec![expr_json(base)];
                if let Some(x) = start {
                    c.push(expr_json(x));
                }
                if let Some(x) = end {
                    c.push(expr_json(x));
                }
                c
            },
        ),
        Expr::Cast {
            span,
            expr,
            op,
            op_tok,
            ty,
        } => node(
            "Cast",
            *span,
            vec![
                ("expr".into(), expr_json(expr)),
                (
                    "op".into(),
                    s(match op {
                        CastOp::Is => "Is",
                        CastOp::As => "As",
                        CastOp::AsQuestion => "AsQuestion",
                        CastOp::AsBang => "AsBang",
                    }),
                ),
                ("op_tok".into(), token_json(op_tok)),
                ("ty".into(), type_json(ty)),
            ],
            vec![expr_json(expr), token_json(op_tok), type_json(ty)],
        ),
        Expr::Try {
            span,
            expr,
            question,
        } => node(
            "Try",
            *span,
            vec![
                ("expr".into(), expr_json(expr)),
                ("question".into(), token_json(question)),
            ],
            vec![expr_json(expr), token_json(question)],
        ),
    }
}

// ------------------------------------------------------------- statements

fn block_json(b: &Block) -> Json {
    node(
        "Block",
        b.span,
        vec![
            ("lbrace".into(), token_json(&b.lbrace)),
            ("stmts".into(), arr_of(&b.stmts, stmt_json)),
            (
                "tail".into(),
                match &b.tail {
                    Some(t) => expr_json(t),
                    None => Json::Null,
                },
            ),
            ("rbrace".into(), token_json(&b.rbrace)),
        ],
        {
            let mut c = vec![token_json(&b.lbrace)];
            c.extend(b.stmts.iter().map(stmt_json));
            if let Some(t) = &b.tail {
                c.push(expr_json(t));
            }
            c.push(token_json(&b.rbrace));
            c
        },
    )
}

fn stmt_json(st: &Stmt) -> Json {
    match st {
        Stmt::Let {
            span,
            kw,
            mutable,
            pattern,
            ty,
            eq,
            value,
            semi,
        } => node(
            "LetStmt",
            *span,
            vec![
                ("kw".into(), token_json(kw)),
                ("mutable".into(), opt_tok(mutable)),
                ("pattern".into(), pattern_json(pattern)),
                (
                    "ty".into(),
                    match ty {
                        Some(t) => type_json(t),
                        None => Json::Null,
                    },
                ),
                ("eq".into(), token_json(eq)),
                ("value".into(), expr_json(value)),
                ("semi".into(), token_json(semi)),
            ],
            {
                let mut c = vec![token_json(kw)];
                if let Some(m) = mutable {
                    c.push(token_json(m));
                }
                c.push(pattern_json(pattern));
                if let Some(t) = ty {
                    c.push(type_json(t));
                }
                c.push(token_json(eq));
                c.push(expr_json(value));
                c.push(token_json(semi));
                c
            },
        ),
        Stmt::Assign {
            span,
            place,
            op,
            value,
            semi,
        } => node(
            "AssignStmt",
            *span,
            vec![
                ("place".into(), expr_json(place)),
                ("op".into(), token_json(op)),
                ("op_text".into(), s(op.text.clone())),
                ("value".into(), expr_json(value)),
                ("semi".into(), token_json(semi)),
            ],
            vec![
                expr_json(place),
                token_json(op),
                expr_json(value),
                token_json(semi),
            ],
        ),
        Stmt::ExprStmt { span, expr, semi } => node(
            "ExprStmt",
            *span,
            vec![
                ("expr".into(), expr_json(expr)),
                ("semi".into(), token_json(semi)),
            ],
            vec![expr_json(expr), token_json(semi)],
        ),
        Stmt::Return {
            span,
            kw,
            value,
            semi,
        } => node(
            "ReturnStmt",
            *span,
            vec![
                ("kw".into(), token_json(kw)),
                (
                    "value".into(),
                    match value {
                        Some(v) => expr_json(v),
                        None => Json::Null,
                    },
                ),
                ("semi".into(), token_json(semi)),
            ],
            {
                let mut c = vec![token_json(kw)];
                if let Some(v) = value {
                    c.push(expr_json(v));
                }
                c.push(token_json(semi));
                c
            },
        ),
        Stmt::Fail {
            span,
            kw,
            value,
            semi,
        } => node(
            "FailStmt",
            *span,
            vec![
                ("kw".into(), token_json(kw)),
                ("value".into(), expr_json(value)),
                ("semi".into(), token_json(semi)),
            ],
            vec![token_json(kw), expr_json(value), token_json(semi)],
        ),
        Stmt::Break { span, kw, semi } => node(
            "BreakStmt",
            *span,
            vec![
                ("kw".into(), token_json(kw)),
                ("semi".into(), token_json(semi)),
            ],
            vec![token_json(kw), token_json(semi)],
        ),
        Stmt::Continue { span, kw, semi } => node(
            "ContinueStmt",
            *span,
            vec![
                ("kw".into(), token_json(kw)),
                ("semi".into(), token_json(semi)),
            ],
            vec![token_json(kw), token_json(semi)],
        ),
        Stmt::DeferExpr {
            span,
            kw,
            value,
            semi,
        } => node(
            "DeferExprStmt",
            *span,
            vec![
                ("kw".into(), token_json(kw)),
                ("value".into(), expr_json(value)),
                ("semi".into(), token_json(semi)),
            ],
            vec![token_json(kw), expr_json(value), token_json(semi)],
        ),
        Stmt::DeferBlock { span, kw, body } => node(
            "DeferBlockStmt",
            *span,
            vec![
                ("kw".into(), token_json(kw)),
                ("body".into(), block_json(body)),
            ],
            vec![token_json(kw), block_json(body)],
        ),
        Stmt::BlockStmt(e) => node(
            "BlockStmt",
            e.span(),
            vec![("expr".into(), expr_json(e))],
            vec![expr_json(e)],
        ),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::parse;

    fn tokens_of(value: &Json) -> Vec<&Json> {
        match value {
            Json::Obj(pairs) => {
                if pairs.iter().any(|(k, _)| k == "token_kind") {
                    return vec![value];
                }
                let mut out = Vec::new();
                for (_, v) in pairs {
                    out.extend(tokens_of(v));
                }
                out
            }
            Json::Arr(items) => items.iter().flat_map(tokens_of).collect(),
            _ => Vec::new(),
        }
    }

    fn get<'a>(value: &'a Json, key: &str) -> Option<&'a Json> {
        match value {
            Json::Obj(pairs) => pairs.iter().find(|(k, _)| k == key).map(|(_, v)| v),
            _ => None,
        }
    }

    fn obj_str<'a>(value: &'a Json, key: &str) -> Option<&'a str> {
        match get(value, key) {
            Some(Json::Str(s)) => Some(s.as_str()),
            _ => None,
        }
    }

    #[test]
    fn lossless_tokens_reconstruct_source() {
        let src = "// hi\nfn main() -> i64 !{} {\n    let x: i64 = 1 + 2;\n    x\n}\n";
        let file = parse(src).expect("valid");
        let whole = wrapper_json(&file);
        assert_eq!(obj_str(&whole, "format"), Some("nova-cst-json"));
        assert_eq!(get(&whole, "version"), Some(&Json::Num(1)));
        assert_eq!(get(&whole, "lossless"), Some(&Json::Bool(true)));
        assert_eq!(obj_str(&whole, "source"), Some(src));
        let root = get(&whole, "root").expect("root");
        assert_eq!(obj_str(root, "kind"), Some("SourceFile"));
        // Token stream (top-level) concatenates losslessly.
        let toks = match get(&whole, "tokens") {
            Some(Json::Arr(a)) => a.clone(),
            _ => panic!("tokens must be an array"),
        };
        let mut rebuilt = String::new();
        for t in &toks {
            rebuilt.push_str(obj_str(t, "leading_trivia").unwrap_or(""));
            rebuilt.push_str(obj_str(t, "text").unwrap());
        }
        assert_eq!(rebuilt, src);
        // Every token node also appears under root->tokens (nested walk finds them).
        assert!(!tokens_of(root).is_empty());
    }

    #[test]
    fn every_node_has_kind_span_children() {
        let src =
            "fn f(x: i64) -> Result<i64, str> !{Suspend} { if x < 0 { fail \"neg\"; } Ok(x) }";
        let file = parse(src).expect("valid");
        let root = source_file_json(&file);
        fn walk(v: &Json, count: &mut usize) {
            match v {
                Json::Obj(pairs) => {
                    // Span objects ({start,end}) are not CST nodes; every
                    // other object must be a node with kind/span/children.
                    let is_span = pairs.iter().all(|(k, _)| k == "start" || k == "end");
                    if !is_span {
                        assert!(
                            pairs.iter().any(|(k, _)| k == "kind"),
                            "node without kind: {pairs:?}"
                        );
                        assert!(get(v, "span").is_some(), "node without span");
                        assert!(get(v, "children").is_some(), "node without children");
                    }
                    *count += 1;
                    for (_, child) in pairs {
                        walk(child, count);
                    }
                }
                Json::Arr(items) => {
                    for item in items {
                        walk(item, count);
                    }
                }
                _ => {}
            }
        }
        let mut count = 0;
        walk(&root, &mut count);
        assert!(count > 50, "expected a rich CST, got {count} objects");
    }

    #[test]
    fn has_effect_set_distinguishes_empty_set_from_absent() {
        let with_set = parse("fn f() -> i64 !{} { 1 }").expect("valid");
        let without = parse("fn f() -> i64 { 1 }").expect("valid");
        let get_fn = |f: &SourceFile| match get(&source_file_json(f), "items") {
            Some(Json::Arr(items)) => items[0].clone(),
            _ => panic!("items"),
        };
        assert_eq!(
            get(&get_fn(&with_set), "has_effect_set"),
            Some(&Json::Bool(true))
        );
        assert_eq!(
            get(&get_fn(&without), "has_effect_set"),
            Some(&Json::Bool(false))
        );
        // Rendered JSON carries the flag textually too.
        assert!(to_json(&with_set).contains("\"has_effect_set\": true"));
        assert!(to_json(&without).contains("\"has_effect_set\": false"));
    }

    #[test]
    fn string_escaping_is_valid_json() {
        // Source contains a string token with escaped quote/backslash/newline.
        let src = r#"fn f() -> str { "a\"b\\c\nd" }"#;
        let file = parse(src).expect("valid");
        let text = to_json(&file);
        assert!(text.contains("\\\""), "quote must be escaped: {text}");
        assert!(text.contains("\\\\"), "backslash must be escaped: {text}");
        assert!(
            text.contains("\\n"),
            "newline escape in source is two chars, kept escaped: {text}"
        );
        // No raw control characters inside the JSON text.
        assert!(!text.chars().any(|c| (c as u32) < 0x20 && c != '\n'));
    }
}

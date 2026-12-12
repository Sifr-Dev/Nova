//! Valid programs per spec/GRAMMAR.md §10/§5.1/§6 plus SV201/SV202/SV203/SV204.

use nova_parser::cst::*;
use nova_parser::parse;

fn ok(src: &str) -> nova_parser::cst::SourceFile {
    parse(src).unwrap_or_else(|e| panic!("expected valid parse, got {e} for:\n{src}"))
}
fn err_code(src: &str) -> String {
    match parse(src) {
        Ok(_) => panic!("expected parse error for:\n{src}"),
        Err(e) => {
            assert!(
                !e.code.is_empty() && e.line >= 1,
                "error must carry code+position: {e}"
            );
            e.code.to_string()
        }
    }
}

/// GRAMMAR §10 worked example: pub fn, angle generics, trailing
/// `!{...}`, scope/spawn/shield/select blocks, `Handle<T>.join()`, `?`.
const WORKED: &str = r#"pub fn fetch_pair(ch: Chan<i64>) -> Result<i64, str> !{ThreadSpawn, Suspend, sync} {
    scope {
        let handle: Handle<i64> = spawn {
            shield {
                recv(ch)
            }
        };
        let total = select {
            recv(ch) => Ok(handle.join()),
            _ => Err("timeout"),
        }?;
        Ok(total)
    }
}
"#;

#[test]
fn worked_example_spawns_and_joins() {
    let f = ok(WORKED);
    assert_eq!(f.items.len(), 1);
    let Decl::Fn(func) = &f.items[0] else {
        panic!("expected fn, got {:?}", f.items[0])
    };
    assert_eq!(func.name.text, "fetch_pair");
    assert_eq!(
        func.effects
            .iter()
            .map(|t| t.text.as_str())
            .collect::<Vec<_>>(),
        ["ThreadSpawn", "Suspend", "sync"]
    );
    // body tail is the `scope { ... }` block
    let tail = func.body.tail.as_deref().expect("scope tail expression");
    let Expr::Scope {
        body: scope_body, ..
    } = tail
    else {
        panic!("expected scope, got {tail:?}")
    };
    assert_eq!(scope_body.stmts.len(), 2);
    // let handle: Handle<i64> = spawn { ... };
    let Stmt::Let {
        pattern, ty, value, ..
    } = &scope_body.stmts[0]
    else {
        panic!("expected let")
    };
    assert!(matches!(pattern, Pattern::Binding { tok, .. } if tok.text == "handle"));
    assert!(matches!(ty, Some(TypeExpr::Path { segments, .. }) if segments[0].text == "Handle"));
    let spawn = value;
    assert!(matches!(spawn, Expr::Spawn { .. }), "got {spawn:?}");
    assert!(spawn.span().slice(WORKED).starts_with("spawn {"));
    // let total = select { ... }?;
    let Stmt::Let { value, .. } = &scope_body.stmts[1] else {
        panic!("expected let")
    };
    assert!(
        matches!(value, Expr::Try { .. }),
        "select must be under postfix ?: {value:?}"
    );
    // lossless round-trip
    assert_eq!(f.reconstruct(), WORKED);
}

#[test]
fn match_dot_ctor_when_and_alternatives() {
    // GRAMMAR §10 match form + fail arm.
    let src = r#"fn handle(msg: Msg) -> Result<i64, str> {
    match msg {
        .Inc(n) when n > 0 => Ok(n),
        .Inc(_) | .Get => Ok(0),
        _ => fail "bad",
    }
}
"#;
    let f = ok(src);
    let Decl::Fn(func) = &f.items[0] else {
        panic!("expected fn")
    };
    let Expr::Match { arms, .. } = func.body.tail.as_deref().expect("match tail") else {
        panic!("expected match tail")
    };
    assert_eq!(arms.len(), 3);
    // arm 1: .Inc(n) when n > 0
    assert!(matches!(&arms[0].patterns[0], Pattern::Ctor { name, .. } if name.text == "Inc"));
    let guard = arms[0].guard.as_deref().expect("when guard");
    assert_eq!(guard.span().slice(src), "n > 0");
    // arm 2: alternatives .Inc(_) | .Get
    assert_eq!(arms[1].patterns.len(), 2);
    assert!(matches!(&arms[1].patterns[1], Pattern::Ctor { name, .. } if name.text == "Get"));
    // arm 3: fail arm
    assert!(matches!(&arms[2].result, ArmResult::Fail { .. }));
}

#[test]
fn fail_and_question_postfix() {
    let src = r#"fn g() -> Result<i64, str> {
    let x = may()?;
    if x < 0 {
        fail "neg";
    }
    Ok(x)
}
"#;
    let f = ok(src);
    let Decl::Fn(func) = &f.items[0] else {
        panic!("expected fn")
    };
    let Stmt::Let { value, .. } = &func.body.stmts[0] else {
        panic!("let")
    };
    assert!(matches!(value, Expr::Try { .. }), "postfix ? : {value:?}");
    let Stmt::BlockStmt(Expr::If { then_block, .. }) = &func.body.stmts[1] else {
        panic!("if stmt")
    };
    assert!(
        matches!(&then_block.stmts[0], Stmt::Fail { .. }),
        "fail statement needs its ; (present)"
    );
}

#[test]
fn bind_and_mode_patterns() {
    let src = r#"fn h(v: Int) -> i64 {
    match v {
        whole @ .One(n) => n,
        &whole2 @ .Two => 2,
        _ => 0,
    }
}
"#;
    let f = ok(src);
    let Decl::Fn(func) = &f.items[0] else {
        panic!("expected fn")
    };
    let Expr::Match { arms, .. } = func.body.tail.as_deref().unwrap() else {
        panic!("match")
    };
    assert!(matches!(&arms[0].patterns[0], Pattern::Bind { name, .. } if name.text == "whole"));
    assert!(matches!(
        &arms[1].patterns[0],
        Pattern::Mode {
            mode: PatternMode::Ref,
            ..
        }
    ));
}

#[test]
fn simple_statements_and_spans() {
    let src = "fn f() -> i64 {\n    let mut x: i64 = 1;\n    x += 2;\n    x\n}\n";
    let f = ok(src);
    let Decl::Fn(func) = &f.items[0] else {
        panic!("fn")
    };
    assert_eq!(func.body.stmts.len(), 2);
    assert!(matches!(&func.body.stmts[1], Stmt::Assign { .. }));
    // tail is `x` with no ;
    assert!(matches!(func.body.tail.as_deref(), Some(Expr::Path(p)) if p.segments[0].text == "x"));
}

#[test]
fn sv201_missing_semicolon_after_let() {
    assert_eq!(err_code("fn f() { let x = 1\n let y = 2; }"), "SV201");
}

#[test]
fn sv201_missing_semicolon_after_expr_stmt() {
    assert_eq!(err_code("fn f() { foo()\nbar(); }"), "SV201");
}

#[test]
fn sv201_missing_semicolon_after_fail_and_return() {
    assert_eq!(err_code("fn f() { fail \"x\" }"), "SV201");
    assert_eq!(err_code("fn f() { return 1 }"), "SV201");
    assert_eq!(err_code("fn f() { return; return }"), "SV201");
}

#[test]
fn sv202_empty_semicolon() {
    assert_eq!(err_code("fn f() { ; }"), "SV202");
    assert_eq!(err_code("fn f() { let x = 1;; }"), "SV202");
}

#[test]
fn sv203_semicolon_after_block_statement() {
    assert_eq!(err_code("fn f() { if true { } ; }"), "SV203");
    assert_eq!(err_code("fn f() { scope { }; }"), "SV203");
    // ...but a `;` terminating the enclosing simple statement is required and ok:
    ok("fn f() { let h = spawn { work() }; }");
}

#[test]
fn sv204_braces_are_mandatory() {
    assert_eq!(err_code("fn f() { if true return 1; }"), "SV204");
    assert_eq!(err_code("fn f() { let h = spawn work(); }"), "SV204");
    assert_eq!(err_code("fn f() let x = 1;"), "SV204");
}

#[test]
fn valid_newline_insignificant_and_multiline_statement() {
    // One simple statement split across lines still has exactly one `;`.
    ok("fn f() -> i64 {\n    let x =\n        40 +\n        2;\n    x\n}\n");
}

#[test]
fn unknown_effect_atom_and_float_pattern_rejected() {
    assert_eq!(err_code("fn f() !{io} { }"), "SV205");
    assert_eq!(
        err_code("fn f(x: f64) -> i64 { match x { 1.5 => 1, _ => 0 } }"),
        "SV205"
    );
}

#[test]
fn generic_call_and_comparison_backtracking() {
    // `chan<T>(capacity: N)` is canonical (GRAMMAR §6); `<` here is not comparison.
    let f = ok("fn f() { let c = chan<i64>(capacity: 4); let s = c.sum<i64>()?; }");
    let Decl::Fn(func) = &f.items[0] else {
        panic!("fn")
    };
    let Stmt::Let { value, .. } = &func.body.stmts[0] else {
        panic!("let")
    };
    assert!(
        matches!(value, Expr::Call { callee, .. } if matches!(callee.as_ref(), Expr::Path(p) if !p.type_args.is_empty()))
    );
    // plain comparison chain must not be eaten as type arguments
    ok("fn f() -> Bool { let a = 1 < 2; a }");
}

#[test]
fn trait_decl_with_items_bounds_and_where() {
    // GRAMMAR §3.5: supertrait bound-list, where clause, associated
    // `type ...;` (no default), trait `const`, body-less fn heads.
    let src = r#"pub trait Container<T>: Clone + Debug where T: Ord {
    type Item;
    const CAP: i64 = 16;
    fn get(&self) -> Self::Item;
    fn size(&self) -> i64 !{alloc};
}
"#;
    let f = ok(src);
    let Decl::Trait {
        name,
        visibility,
        generics,
        supertraits,
        where_bounds,
        items,
        ..
    } = &f.items[0]
    else {
        panic!("expected trait, got {:?}", f.items[0])
    };
    assert_eq!(name.text, "Container");
    assert!(visibility.is_some());
    assert_eq!(generics.len(), 1);
    assert_eq!(generics[0].name.text, "T");
    let super_names: Vec<&str> = supertraits
        .iter()
        .map(|b| match b {
            TraitRef::Path { segments, .. } => segments[0].text.as_str(),
            other => panic!("bound must be a path, got {other:?}"),
        })
        .collect();
    assert_eq!(super_names, ["Clone", "Debug"]);
    assert_eq!(where_bounds.len(), 1);
    assert!(
        matches!(&where_bounds[0].ty, TypeExpr::Path { segments, .. } if segments[0].text == "T")
    );
    assert_eq!(items.len(), 4);
    // type Item;
    assert!(matches!(&items[0], TraitItem::AssocType { name, .. } if name.text == "Item"));
    // const CAP: i64 = 16;
    let TraitItem::Const {
        name, ty, value, ..
    } = &items[1]
    else {
        panic!("expected trait const, got {:?}", items[1])
    };
    assert_eq!(name.text, "CAP");
    assert!(matches!(ty, TypeExpr::Path { segments, .. } if segments[0].text == "i64"));
    assert!(matches!(value, Expr::Literal { tok, .. } if tok.text == "16"));
    // fn get(&self) -> Self::Item;  (shorthand projection parses as a path)
    let TraitItem::Fn { head, .. } = &items[2] else {
        panic!("expected trait fn, got {:?}", items[2])
    };
    assert_eq!(head.name.text, "get");
    assert!(
        matches!(&head.ret, Some(TypeExpr::Path { segments, .. }) if segments.len() == 2 && segments[0].text == "Self" && segments[1].text == "Item")
    );
    // fn size(&self) -> i64 !{alloc};
    let TraitItem::Fn { head, .. } = &items[3] else {
        panic!("expected trait fn, got {:?}", items[3])
    };
    assert_eq!(head.name.text, "size");
    assert_eq!(
        head.effects
            .iter()
            .map(|t| t.text.as_str())
            .collect::<Vec<_>>(),
        ["alloc"]
    );
    assert_eq!(f.items[0].span().slice(src), src.trim_end_matches('\n'));
    assert_eq!(f.reconstruct(), src);
}

#[test]
fn trait_stdlib_display_form_and_empty_bodies() {
    // Verbatim stdlib/core.nova trait forms (body-less trait items).
    let src = "pub trait Display {\n    fn to_display(self) -> Str !{};\n}\n\npub trait ParallelSafe {\n}\n";
    let f = ok(src);
    assert_eq!(f.items.len(), 2);
    let Decl::Trait { items, .. } = &f.items[0] else {
        panic!("trait")
    };
    let TraitItem::Fn { head, .. } = &items[0] else {
        panic!("trait fn")
    };
    assert_eq!(head.name.text, "to_display");
    assert!(
        matches!(&head.ret, Some(TypeExpr::Path { segments, .. }) if segments[0].text == "Str")
    );
    let Decl::Trait { items, .. } = &f.items[1] else {
        panic!("trait")
    };
    assert!(items.is_empty(), "empty trait body is legal");
    // Empty impl body is legal too (grammar allows zero impl items).
    ok("trait T {} impl T {}");
}

#[test]
fn inherent_impl_with_pub_and_consuming_methods() {
    // GRAMMAR §3.5 inherent impl (no `for`) + stdlib/collections shape.
    let src = r#"impl<T> Vec<T> {
    pub fn push(&mut self, x: T) -> Result<Unit, AllocError> !{alloc} {
        fail .Todo;
    }
}
"#;
    let f = ok(src);
    let Decl::Impl {
        generics,
        trait_ref,
        for_tok,
        ty,
        where_bounds,
        items,
        ..
    } = &f.items[0]
    else {
        panic!("expected impl, got {:?}", f.items[0])
    };
    assert!(trait_ref.is_none() && for_tok.is_none(), "inherent impl");
    assert_eq!(generics.len(), 1);
    assert!(where_bounds.is_empty());
    assert!(
        matches!(ty.as_ref(), TypeExpr::Path { segments, args, .. } if segments[0].text == "Vec" && args.len() == 1)
    );
    let ImplItem::Fn(method) = &items[0] else {
        panic!("expected impl fn, got {:?}", items[0])
    };
    assert_eq!(method.name.text, "push");
    assert!(method.visibility.is_some(), "`pub` lives on the impl fn");
    assert!(matches!(&method.body.stmts[0], Stmt::Fail { .. }));
    // Consuming-self inherent impl (conformance/legal/linear_token_commit).
    let f2 = ok("impl CommitToken { fn commit(self) -> i64 !{} { return self.staged + 1; } }");
    assert!(matches!(
        &f2.items[0],
        Decl::Impl {
            trait_ref: None,
            ..
        }
    ));
}

#[test]
fn trait_impl_for_with_assoc_binding() {
    let src = r#"impl<T> Container<T> for Vec<T> where T: Clone {
    type Item = T;
    fn get(&self) -> Self::Item { fail .Todo; }
}
"#;
    let f = ok(src);
    let Decl::Impl {
        trait_ref,
        for_tok,
        ty,
        where_bounds,
        items,
        ..
    } = &f.items[0]
    else {
        panic!("expected impl, got {:?}", f.items[0])
    };
    let tr = trait_ref.as_deref().expect("trait ref");
    assert!(
        matches!(tr, TraitRef::Path { segments, args, .. } if segments[0].text == "Container" && args.len() == 1)
    );
    assert_eq!(for_tok.as_ref().unwrap().text, "for");
    assert!(matches!(ty.as_ref(), TypeExpr::Path { segments, .. } if segments[0].text == "Vec"));
    assert_eq!(where_bounds.len(), 1);
    assert_eq!(items.len(), 2);
    let ImplItem::AssocType { name, ty, .. } = &items[0] else {
        panic!("expected assoc binding, got {:?}", items[0])
    };
    assert_eq!(name.text, "Item");
    assert!(matches!(ty, TypeExpr::Path { segments, .. } if segments[0].text == "T"));
    assert!(matches!(&items[1], ImplItem::Fn(m) if m.name.text == "get"));
    // Plain (non-generic) trait impl, as in conformance dyn_trait cases.
    let f2 = ok("impl Shape for Rect { fn area(&self) -> i64 { return self.w * self.h; } }");
    let Decl::Impl { trait_ref, ty, .. } = &f2.items[0] else {
        panic!("impl")
    };
    assert!(
        matches!(trait_ref.as_deref(), Some(TraitRef::Path { segments, .. }) if segments[0].text == "Shape")
    );
    assert!(matches!(ty.as_ref(), TypeExpr::Path { segments, .. } if segments[0].text == "Rect"));
}

#[test]
fn projection_type_in_return_let_and_alias() {
    // GRAMMAR §3.3: `<T as Trait<Args>>::Assoc`.
    let src = "fn f<T: Iterator>(v: T) -> <T as Iterator>::Item {\n    let out: <T as Iterator>::Item = v.next();\n    out\n}\n";
    let f = ok(src);
    let Decl::Fn(func) = &f.items[0] else {
        panic!("fn")
    };
    let ret = func.ret.as_ref().expect("projection return type");
    let TypeExpr::Projection {
        self_ty,
        trait_ref,
        assoc,
        ..
    } = ret
    else {
        panic!("expected projection ret, got {ret:?}")
    };
    assert!(matches!(self_ty.as_ref(), TypeExpr::Path { segments, .. } if segments[0].text == "T"));
    assert!(
        matches!(trait_ref.as_ref(), TraitRef::Path { segments, .. } if segments[0].text == "Iterator")
    );
    assert_eq!(assoc.text, "Item");
    assert_eq!(ret.span().slice(src), "<T as Iterator>::Item");
    let Stmt::Let { ty, .. } = &func.body.stmts[0] else {
        panic!("let")
    };
    assert!(matches!(ty, Some(TypeExpr::Projection { .. })));
    // Projection is a type everywhere `type` appears (alias, field).
    ok("type Alias<T> = <T as Trait>::Out;");
    ok("struct S<T> { x: <T as Trait>::Out }");
}

#[test]
fn projection_nested_angle_close_and_roundtrip() {
    // `Trait<Vec<str>>>` needs three closes: Vec<str>, Trait<...>, and
    // the projection `<...>`; `>>` must split without corrupting trivia.
    let src = "fn nested() -> <Vec<i64> as Trait<Vec<str>>>::Out { fail .Todo; }\n";
    let f = ok(&src);
    let Decl::Fn(func) = &f.items[0] else {
        panic!("fn")
    };
    let TypeExpr::Projection { trait_ref, .. } = func.ret.as_ref().unwrap() else {
        panic!("projection ret");
    };
    assert!(
        matches!(trait_ref.as_ref(), TraitRef::Path { segments, args, .. } if segments[0].text == "Trait" && args.len() == 1)
    );
    assert_eq!(f.reconstruct(), src);
    // Plain nested generics ending in `>>` (regression: split halves
    // must both be `>` tokens or the second close misfires).
    let src2 = "fn g() -> Result<Vec<Vec<i64>>, str> { fail \"x\"; }\n";
    let f2 = ok(src2);
    assert_eq!(f2.reconstruct(), src2);
    // Trivia before a split `>>` survives exactly once.
    let src3 = "fn h() -> Result<Vec<Vec<i64>> , str> { fail \"x\"; }\n";
    assert_eq!(ok(src3).reconstruct(), src3);
}

#[test]
fn fn_trait_ref_bounds_and_projection() {
    // `Fn(...)` trait-refs (capital) in bounds and projections, GRAMMAR §3.3.
    let src =
        "fn h<F: Fn(i64) -> Bool + Clone>(f: F) -> <F as Fn(i64) -> Bool>::Out { fail .Todo; }";
    let f = ok(src);
    let Decl::Fn(func) = &f.items[0] else {
        panic!("fn")
    };
    assert_eq!(func.generics.len(), 1);
    let bounds = &func.generics[0].bounds;
    assert_eq!(bounds.len(), 2);
    let TraitRef::Fn { params, ret, .. } = &bounds[0] else {
        panic!("expected Fn bound, got {:?}", bounds[0])
    };
    assert_eq!(params.len(), 1);
    assert!(matches!(&params[0], TypeExpr::Path { segments, .. } if segments[0].text == "i64"));
    assert!(
        matches!(ret.as_deref(), Some(TypeExpr::Path { segments, .. }) if segments[0].text == "Bool")
    );
    assert!(matches!(&bounds[1], TraitRef::Path { segments, .. } if segments[0].text == "Clone"));
    let TypeExpr::Projection {
        trait_ref, assoc, ..
    } = func.ret.as_ref().unwrap()
    else {
        panic!("projection ret");
    };
    assert!(matches!(trait_ref.as_ref(), TraitRef::Fn { .. }));
    assert_eq!(assoc.text, "Out");
}

#[test]
fn mod_nested_declarations() {
    // GRAMMAR §3: a mod body holds declarations (recursively), not
    // statements; nested mod/trait/impl all nest through parse_decl.
    let src = r#"pub mod outer {
    pub struct S { x: i64 }
    mod inner { pub fn f() -> i64 { 1 } }
    pub trait T { fn m(&self); }
    impl T for S { fn m(&self) { } }
}
"#;
    let f = ok(src);
    let Decl::Mod {
        visibility,
        name,
        items,
        ..
    } = &f.items[0]
    else {
        panic!("expected mod, got {:?}", f.items[0])
    };
    assert!(visibility.is_some());
    assert_eq!(name.text, "outer");
    assert_eq!(items.len(), 4);
    assert!(matches!(&items[0], Decl::Struct { name, .. } if name.text == "S"));
    let Decl::Mod {
        name, items: inner, ..
    } = &items[1]
    else {
        panic!("inner mod")
    };
    assert_eq!(name.text, "inner");
    assert!(matches!(&inner[0], Decl::Fn(m) if m.name.text == "f"));
    assert!(matches!(&items[2], Decl::Trait { name, .. } if name.text == "T"));
    assert!(matches!(
        &items[3],
        Decl::Impl {
            trait_ref: Some(_),
            ..
        }
    ));
    assert_eq!(f.reconstruct(), src);
    ok("pub mod empty { }");
}

#[test]
fn trait_impl_mod_braces_mandatory_sv204() {
    assert_eq!(err_code("trait T;"), "SV204");
    assert_eq!(err_code("impl<T> Vec<T>;"), "SV204");
    assert_eq!(err_code("pub mod m;"), "SV204");
    assert_eq!(err_code("impl Shape for Rect"), "SV204");
}

#[test]
fn trait_item_rejections() {
    // A default body in a trait fn is SV205 (expected the `;` of fn-head).
    assert_eq!(
        err_code("trait T { fn f(&self) -> i64 { return 1; } }"),
        "SV205"
    );
    // Associated-type defaults do not exist (§3.5).
    assert_eq!(err_code("trait T { type Item = i64; }"), "SV205");
    // Garbage items and a bare supertrait colon are SV205.
    assert_eq!(err_code("trait T { let x = 1; }"), "SV205");
    assert_eq!(err_code("trait T: { }"), "SV205");
    // Missing `;` after body-less items is SV201.
    assert_eq!(err_code("trait T { fn f(&self) }"), "SV201");
    assert_eq!(err_code("trait T { type Item }"), "SV201");
    assert_eq!(err_code("trait T { fn f(&self) fn g(&self); }"), "SV201");
}

#[test]
fn impl_item_rejections() {
    // Missing `for` between trait-ref and Self type.
    assert_eq!(err_code("impl Shape Rect { }"), "SV205");
    // Associated binding needs `= Type;` (§3.5).
    assert_eq!(err_code("impl Rect { type Item; }"), "SV205");
    assert_eq!(err_code("impl Rect { type Item = i64 }"), "SV201");
    // No const items in impls; garbage is SV205.
    assert_eq!(err_code("impl Rect { const X: i64 = 1; }"), "SV205");
    assert_eq!(err_code("impl Rect { let x = 1; }"), "SV205");
    // Impl methods need bodies: braces mandatory (SV204).
    assert_eq!(err_code("impl Rect { fn f(&self); }"), "SV204");
    // Unterminated bodies are SV205.
    assert_eq!(err_code("impl Rect { fn f(&self) { }"), "SV205");
    assert_eq!(err_code("trait T { fn f(&self);"), "SV205");
}

#[test]
fn mod_rejections_and_no_semicolon_after_block_decls() {
    assert_eq!(err_code("mod m { fn f() { }"), "SV205");
    assert_eq!(err_code("mod m { let x = 1; }"), "SV205");
    // Block-bodied top-level items end at `}` and take no `;` (§3);
    // consistently with struct/enum, a stray `;` is an expected-token
    // error at the next declaration.
    assert_eq!(err_code("trait T { };"), "SV205");
    assert_eq!(err_code("impl Rect { };"), "SV205");
    assert_eq!(err_code("pub mod m { };"), "SV205");
}

#[test]
fn projection_rejections_sv205() {
    assert_eq!(err_code("fn f<T>(x: <T Iterator>::Item) { }"), "SV205"); // no `as`
    assert_eq!(err_code("fn f<T>(x: <T as Iterator>) { }"), "SV205"); // no `::Assoc`
    assert_eq!(err_code("fn f<T>(x: <T as Iterator>::) { }"), "SV205"); // no assoc name
    assert_eq!(err_code("fn f<T>(x: <T as Iterator::Item) { }"), "SV205"); // no `>`
    assert_eq!(err_code("fn f<T>(x: <T as Iterator>::Item"), "SV205"); // truncated
}

fn let_parts(stmt: &Stmt) -> (&Option<TypeExpr>, &Expr) {
    let Stmt::Let { ty, value, .. } = stmt else {
        panic!("expected let, got {stmt:?}")
    };
    (ty, value)
}

fn cast_parts(expr: &Expr) -> (CastOp, &Expr, &TypeExpr) {
    let Expr::Cast {
        expr: inner,
        op,
        ty,
        ..
    } = expr
    else {
        panic!("expected cast, got {expr:?}")
    };
    (*op, inner, ty)
}

fn dyn_trait_segments(ty: &TypeExpr) -> &[nova_parser::lexer::Token] {
    let TypeExpr::Dyn { trait_ref, .. } = ty else {
        panic!("expected dyn type, got {ty:?}")
    };
    let TraitRef::Path { segments, .. } = trait_ref.as_ref() else {
        panic!("expected path trait ref, got {trait_ref:?}")
    };
    segments
}

fn path_type_name(ty: &TypeExpr) -> &str {
    let TypeExpr::Path { segments, .. } = ty else {
        panic!("expected path type, got {ty:?}")
    };
    segments[0].text.as_str()
}

#[test]
fn comments_and_trivia_roundtrip() {
    let src = "// hi\nfn f() { /* block */ let x = 1; }\n";
    let f = ok(src);
    assert_eq!(f.reconstruct(), src);
}

// -- dyn Trait types + casts (spec/dynamic.md DY-DYN/DY-CAST/DY-GRAMMAR) --

const DYN_TRAIT_FIXTURE: &str = include_str!("../../../conformance/legal/dynamic_dyn_trait.nova");

#[test]
fn dyn_trait_conformance_fixture_parses() {
    // conformance/legal/dynamic_dyn_trait.nova: owned + `&` dyn dispatch,
    // plain-`as` upcasts, `is`/`as?` on dyn.
    let f = ok(DYN_TRAIT_FIXTURE);
    assert_eq!(f.items.len(), 6);
    assert!(matches!(
        &f.items[0],
        Decl::Trait { name, .. } if name.text == "Shape"
    ));
    let Decl::Fn(func) = &f.items[5] else {
        panic!("expected main fn, got {:?}", f.items[5])
    };
    assert_eq!(func.name.text, "main");
    assert_eq!(func.body.stmts.len(), 7);

    // let d: &dyn Shape = &rect as dyn Shape;
    let (ty, value) = let_parts(&func.body.stmts[1]);
    let ty = ty.as_ref().expect("&dyn Shape annotation");
    assert_eq!(ty.span().slice(DYN_TRAIT_FIXTURE), "&dyn Shape");
    let TypeExpr::Ref { inner, mutable, .. } = ty else {
        panic!("expected &dyn, got {ty:?}")
    };
    assert!(mutable.is_none());
    assert_eq!(dyn_trait_segments(inner)[0].text, "Shape");
    assert_eq!(inner.span().slice(DYN_TRAIT_FIXTURE), "dyn Shape");
    assert_eq!(value.span().slice(DYN_TRAIT_FIXTURE), "&rect as dyn Shape");
    let (op, src_expr, cast_ty) = cast_parts(value);
    assert_eq!(op, CastOp::As);
    assert!(
        matches!(src_expr, Expr::Unary { mutable: None, .. }),
        "cast source is the whole `&rect`: {src_expr:?}"
    );
    assert_eq!(dyn_trait_segments(cast_ty)[0].text, "Shape");

    // if d is Rect { ... }
    let Stmt::BlockStmt(Expr::If { cond, .. }) = &func.body.stmts[3] else {
        panic!("expected if stmt, got {:?}", func.body.stmts[3])
    };
    let (op, _, cast_ty) = cast_parts(cond);
    assert_eq!(op, CastOp::Is);
    assert_eq!(path_type_name(cast_ty), "Rect");

    // match d as? &Circle { ... }
    let Stmt::BlockStmt(Expr::Match { scrutinee, .. }) = &func.body.stmts[4] else {
        panic!("expected match stmt, got {:?}", func.body.stmts[4])
    };
    let (op, _, cast_ty) = cast_parts(scrutinee);
    assert_eq!(op, CastOp::AsQuestion);
    let TypeExpr::Ref { inner, .. } = cast_ty else {
        panic!("expected &Circle cast target, got {cast_ty:?}")
    };
    assert_eq!(path_type_name(inner), "Circle");

    // let owned: dyn Shape = Rect { w: 2, h: 5 } as dyn Shape;
    let (ty, value) = let_parts(&func.body.stmts[5]);
    let ty = ty.as_ref().expect("dyn Shape annotation");
    assert_eq!(dyn_trait_segments(ty)[0].text, "Shape");
    let (op, src_expr, _) = cast_parts(value);
    assert_eq!(op, CastOp::As);
    assert!(matches!(src_expr, Expr::StructLit { .. }));

    // tail: match owned as? Rect { ... }
    let Expr::Match { scrutinee, .. } = func.body.tail.as_deref().expect("tail match") else {
        panic!("expected tail match")
    };
    let (op, _, cast_ty) = cast_parts(scrutinee);
    assert_eq!(op, CastOp::AsQuestion);
    assert_eq!(path_type_name(cast_ty), "Rect");

    assert_eq!(f.reconstruct(), DYN_TRAIT_FIXTURE);
}

#[test]
fn dyn_type_in_all_type_positions_and_generic_trait() {
    let src = r#"struct Holder { shape: dyn Shape, store: &mut dyn Store<i64>, }
type ShapeAlias = dyn Shape;
fn take(v: dyn Shape, w: &dyn Shape) -> dyn Shape { v }
fn boxed(v: Vec<dyn Shape>) -> (dyn Shape, i64) { fail .Todo; }
"#;
    let f = ok(src);
    // struct fields: plain dyn + `&mut` dyn with a fully applied generic trait
    let Decl::Struct { fields, .. } = &f.items[0] else {
        panic!("expected struct")
    };
    assert_eq!(dyn_trait_segments(&fields[0].ty)[0].text, "Shape");
    let TypeExpr::Ref { inner, mutable, .. } = &fields[1].ty else {
        panic!("expected &mut dyn field, got {:?}", fields[1].ty)
    };
    assert!(mutable.is_some());
    assert_eq!(fields[1].ty.span().slice(src), "&mut dyn Store<i64>");
    let TypeExpr::Dyn { trait_ref, .. } = inner.as_ref() else {
        panic!("expected dyn, got {inner:?}")
    };
    let TraitRef::Path { segments, args, .. } = trait_ref.as_ref() else {
        panic!("expected path trait ref, got {trait_ref:?}")
    };
    assert_eq!(segments[0].text, "Store");
    assert_eq!(args.len(), 1);
    assert!(matches!(&args[0], TypeArg::Type(t) if path_type_name(t) == "i64"));
    // type alias
    let Decl::TypeAlias { ty, .. } = &f.items[1] else {
        panic!("expected type alias")
    };
    assert_eq!(dyn_trait_segments(ty)[0].text, "Shape");
    // params (owned + borrowed) and return type
    let Decl::Fn(take) = &f.items[2] else {
        panic!("expected take fn")
    };
    let Param::Named { ty: p0, .. } = &take.params[0] else {
        panic!("param 0")
    };
    let Param::Named { ty: p1, .. } = &take.params[1] else {
        panic!("param 1")
    };
    assert_eq!(dyn_trait_segments(p0)[0].text, "Shape");
    assert!(
        matches!(p1, TypeExpr::Ref { inner, .. } if matches!(inner.as_ref(), TypeExpr::Dyn { .. }))
    );
    assert_eq!(
        dyn_trait_segments(take.ret.as_ref().unwrap())[0].text,
        "Shape"
    );
    // dyn nested in a generic argument and a tuple return type
    let Decl::Fn(boxed) = &f.items[3] else {
        panic!("expected boxed fn")
    };
    let Param::Named { ty: p0, .. } = &boxed.params[0] else {
        panic!("param 0")
    };
    let TypeExpr::Path { args, .. } = p0 else {
        panic!("expected Vec<...> param, got {p0:?}")
    };
    assert!(matches!(&args[0], TypeArg::Type(t) if matches!(t.as_ref(), TypeExpr::Dyn { .. })));
    let TypeExpr::Tuple { elems, .. } = boxed.ret.as_ref().unwrap() else {
        panic!("expected tuple return")
    };
    assert!(matches!(&elems[0], TypeExpr::Dyn { .. }));
    assert_eq!(f.reconstruct(), src);
    // Nested generic args closing on split `>>` inside a dyn trait ref.
    let nested = ok("fn f(x: dyn Trait<Vec<Vec<i64>>>) {}");
    assert_eq!(nested.reconstruct(), "fn f(x: dyn Trait<Vec<Vec<i64>>>) {}");
}

#[test]
fn dyn_malformed_forms_are_e_dyn004() {
    // Bare dyn, multi-trait `dyn A + B` (no + chains in v1), associated
    // bindings, and non-trait shapes are E-DYN004 in every type position.
    for src in [
        "fn main() { let x: dyn = 1; }",
        "fn f() -> dyn { fail .Todo; }",
        "fn main() { let d: dyn Shape + Named = rect as dyn Shape; }",
        "fn f(c: &dyn Container + Clone) {}",
        "fn main() { let d = rect as dyn Shape + Named; }",
        "fn main() { let d: dyn Trait<Item = i64> = x; }",
        "fn main() { let d: dyn &Shape = x; }",
        "fn main() { let d: dyn (Shape) = x; }",
    ] {
        assert_eq!(err_code(src), "E-DYN004", "src: {src}");
    }
    // The conformance illegal fixture carries the same primary code.
    let illegal = include_str!("../../../conformance/illegal/dynamic_dyn_multi_trait.nova");
    assert_eq!(err_code(illegal), "E-DYN004");
}

#[test]
fn dyn_and_is_remain_contextual_identifiers() {
    // `dyn`/`is` are contextual (DY-GRAMMAR): ordinary identifiers and
    // field names keep working outside type/cast position.
    let src = "fn f() -> i64 {\n    let dyn = 1;\n    let is = 2;\n    dyn + is\n}\n";
    let f = ok(src);
    assert_eq!(f.reconstruct(), src);
    ok("struct S { dyn: i64, is: i64 }");
    ok("fn g(x: i64) -> i64 { x.is }");
    // A variable named `dyn` as a cast source, target spelled `dyn Shape`.
    let f = ok("fn h() { let d: dyn Shape = dyn as dyn Shape; }");
    let Decl::Fn(func) = &f.items[0] else {
        panic!("fn")
    };
    let (_, value) = let_parts(&func.body.stmts[0]);
    let (op, src_expr, cast_ty) = cast_parts(value);
    assert_eq!(op, CastOp::As);
    assert!(
        matches!(src_expr, Expr::Path(p) if p.segments[0].text == "dyn"),
        "source is the variable `dyn`: {src_expr:?}"
    );
    assert_eq!(dyn_trait_segments(cast_ty)[0].text, "Shape");
}

#[test]
fn cast_forms_and_precedence() {
    // DY-CAST: `is`/`as`/`as?`/`as!`; cast binds looser than postfix
    // call/index/field/`?` and unary `&`, tighter than binary operators.
    let src = r#"fn f() -> Bool {
    let a = &rect as dyn Shape;
    let b = x.field as? &Circle;
    let c = m() as! Rect;
    let t = may()? as? Rect;
    let u = &mut y as dyn Shape;
    let v = e is Rect == true;
    e is dyn Shape
}
"#;
    let f = ok(src);
    let Decl::Fn(func) = &f.items[0] else {
        panic!("fn")
    };

    let (_, value) = let_parts(&func.body.stmts[0]);
    let (op, src_expr, _) = cast_parts(value);
    assert_eq!(op, CastOp::As);
    assert!(matches!(src_expr, Expr::Unary { mutable: None, .. }));

    let (_, value) = let_parts(&func.body.stmts[1]);
    let (op, src_expr, cast_ty) = cast_parts(value);
    assert_eq!(op, CastOp::AsQuestion);
    assert!(
        matches!(src_expr, Expr::Field { name, .. } if name.text == "field"),
        "cast applies to the field: {src_expr:?}"
    );
    assert!(matches!(cast_ty, TypeExpr::Ref { .. }));

    let (_, value) = let_parts(&func.body.stmts[2]);
    let (op, src_expr, cast_ty) = cast_parts(value);
    assert_eq!(op, CastOp::AsBang);
    assert!(matches!(src_expr, Expr::Call { .. }));
    assert_eq!(path_type_name(cast_ty), "Rect");
    assert_eq!(value.span().slice(src), "m() as! Rect");

    let (_, value) = let_parts(&func.body.stmts[3]);
    let (op, src_expr, _) = cast_parts(value);
    assert_eq!(op, CastOp::AsQuestion);
    assert!(
        matches!(src_expr, Expr::Try { .. }),
        "postfix `?` binds tighter than the cast: {src_expr:?}"
    );

    let (_, value) = let_parts(&func.body.stmts[4]);
    let (op, src_expr, _) = cast_parts(value);
    assert_eq!(op, CastOp::As);
    assert!(matches!(
        src_expr,
        Expr::Unary {
            mutable: Some(_),
            ..
        }
    ));

    // Cast is a multiplicative operand: `(e is Rect) == true`.
    let (_, value) = let_parts(&func.body.stmts[5]);
    let Expr::Binary { left, .. } = value else {
        panic!("expected == expression, got {value:?}")
    };
    let (op, _, _) = cast_parts(left);
    assert_eq!(op, CastOp::Is);

    // `is` with a dyn target; operator token text is preserved.
    let tail = func.body.tail.as_deref().expect("tail cast");
    let (op, _, cast_ty) = cast_parts(tail);
    assert_eq!(op, CastOp::Is);
    assert_eq!(dyn_trait_segments(cast_ty)[0].text, "Shape");
    let Expr::Cast { op_tok, .. } = tail else {
        panic!("cast");
    };
    assert_eq!(op_tok.text, "is");

    // A cast with no target type is an expected-token error.
    assert_eq!(err_code("fn f() { let x = e as?; }"), "SV205");
    assert_eq!(err_code("fn f() { let x = e is; }"), "SV205");
    assert_eq!(f.reconstruct(), src);
}

#[test]
fn chained_casts_are_e_dyn008() {
    // Casts are non-associative (DY-CAST): a second cast operator in the
    // same expression is rejected at parse time with E-DYN008.
    for src in [
        "fn f() { let x = e as? Rect as? Circle; }",
        "fn f() { let x = e is Rect is Bool; }",
        "fn f() { let x = e as Rect as dyn Shape; }",
    ] {
        assert_eq!(err_code(src), "E-DYN008", "src: {src}");
    }
    // Parenthesised casts are separate expressions and parse fine.
    ok("fn f() { let x = (e as? Rect) as? Circle; }");
}

#[test]
fn as_question_and_as_bang_are_single_tokens() {
    use nova_parser::lexer::{tokenize, TokenKind};
    let toks = tokenize("fn f() { let x = e as? Rect; let y = e as! Rect; }").unwrap();
    let casts: Vec<_> = toks
        .iter()
        .filter(|t| matches!(t.kind, TokenKind::AsQuestion | TokenKind::AsBang))
        .collect();
    assert_eq!(casts.len(), 2);
    assert_eq!(
        (casts[0].kind, casts[0].text.as_str()),
        (TokenKind::AsQuestion, "as?")
    );
    assert_eq!(
        (casts[1].kind, casts[1].text.as_str()),
        (TokenKind::AsBang, "as!")
    );
    // Spaced `as ?` stays two tokens (plain `as` + postfix `?`).
    let spaced = tokenize("e as ?").unwrap();
    assert!(spaced
        .iter()
        .any(|t| t.kind == TokenKind::As && t.text == "as"));
    assert!(spaced.iter().any(|t| t.kind == TokenKind::Question));
}

// ---------------------------------------------------------------------------
// Unicode 17.0.0 XID identifiers (GRAMMAR section 2.2). The tables are
// generated (Perl 17.0.0 UCD, tools/gen_unicode17_xid_ranges.pl) and must
// agree with the Python oracle and nova-lexer tables; U+1E6C0 TAI YO,
// new in Unicode 17, must lex as an identifier in all three lexers.

#[test]
fn unicode17_tai_yo_u1e6c0_is_identifier_in_parser_lexer() {
    use nova_parser::lexer::{is_xid_continue, is_xid_start_strict, tokenize, TokenKind};
    let tai_yo = '\u{1E6C0}';
    assert!(is_xid_start_strict(tai_yo));
    assert!(is_xid_continue(tai_yo));
    let toks = tokenize("\u{1E6C0}x").unwrap();
    assert_eq!(toks[0].kind, TokenKind::Ident);
    assert_eq!(toks[0].text, "\u{1E6C0}x");
    ok("fn f() -> i64 { let \u{1E6C0} = 41; \u{1E6C0} + 1 }");
}

#[test]
fn unicode17_emoji_rejected_in_parser_lexer() {
    use nova_parser::lexer::{is_xid_continue, is_xid_start, tokenize};
    assert!(!is_xid_start('\u{1F600}'));
    assert!(!is_xid_continue('\u{1F600}'));
    assert!(tokenize("\u{1F600}").is_err());
    assert!(tokenize("x\u{1F600}").is_err());
    assert!(parse("\u{1F600}").is_err());
}

#[test]
fn unicode17_xid_table_shape_and_edges() {
    use nova_parser::lexer::{
        is_xid_continue, is_xid_start, is_xid_start_strict, tokenize, TokenKind,
    };
    use nova_parser::unicode17_tables::{
        XID_CONTINUE_CODEPOINT_COUNT, XID_CONTINUE_RANGES, XID_START_CODEPOINT_COUNT,
        XID_START_RANGES,
    };
    // Exact generated-table sizes for Unicode 17.0.0 (Perl UCD), matching
    // the oracle and nova-lexer tables.
    assert_eq!(XID_START_RANGES.len(), 691);
    assert_eq!(XID_START_CODEPOINT_COUNT, 145_893);
    assert_eq!(XID_CONTINUE_RANGES.len(), 806);
    assert_eq!(XID_CONTINUE_CODEPOINT_COUNT, 149_221);
    for ranges in [XID_START_RANGES, XID_CONTINUE_RANGES] {
        assert!(ranges.windows(2).all(|w| w[0].1 < w[1].0));
    }
    // '_' is the Nova start extension; strict XID_Start excludes it,
    // XID_Continue includes it.
    assert!(!is_xid_start_strict('_'));
    assert!(is_xid_start('_'));
    assert!(is_xid_continue('_'));
    let toks = tokenize("_x1").unwrap();
    assert_eq!(toks[0].kind, TokenKind::Ident);
    // Non-ASCII decimal digits and combining marks continue but do not
    // start; U+00B2 SUPERSCRIPT TWO (No) is not XID_Continue (the old
    // is_alphanumeric approximation accepted it).
    for c in ['\u{0663}', '\u{0301}'] {
        assert!(!is_xid_start(c), "U+{:04X}", c as u32);
        assert!(is_xid_continue(c), "U+{:04X}", c as u32);
    }
    assert!(!is_xid_continue('\u{00B2}'));
    assert!(tokenize("a\u{00B2}").is_err());
}

// -- indexed types (GRAMMAR §3.3 indexed exception, spec/indexed.md) ----

fn path_args(ty: &TypeExpr) -> (&[nova_parser::lexer::Token], &[TypeArg]) {
    let TypeExpr::Path { segments, args, .. } = ty else {
        panic!("expected path type, got {ty:?}")
    };
    (segments.as_slice(), args.as_slice())
}

fn index_term(arg: &TypeArg) -> &IndexTerm {
    let TypeArg::Index(term) = arg else {
        panic!("expected index term arg, got {arg:?}")
    };
    term
}

/// The callee path + square/angle target of a `name[Target](...)` call.
fn generic_call_target(expr: &Expr) -> (&str, &TypeExpr) {
    let Expr::Call { callee, .. } = expr else {
        panic!("expected call, got {expr:?}")
    };
    let Expr::Path(path) = callee.as_ref() else {
        panic!("expected path callee, got {callee:?}")
    };
    let TypeArg::Type(target) = &path.type_args[0] else {
        panic!("expected a type target, got {:?}", path.type_args)
    };
    (path.segments[0].text.as_str(), target)
}

#[test]
fn indexed_first10_06_07_08_parse() {
    // examples/first10/06: `let mut a: Array[i64, 3] = [10, 20, 30];`
    let src06 = include_str!("../../../examples/first10/06-array-fixed.nova");
    let f = ok(src06);
    assert_eq!(f.reconstruct(), src06);
    let Decl::Fn(func) = &f.items[0] else {
        panic!("expected fn")
    };
    let (ty, _) = let_parts(&func.body.stmts[0]);
    let (segments, args) = path_args(ty.as_ref().unwrap());
    assert_eq!(segments[0].text, "Array");
    assert_eq!(ty.as_ref().unwrap().span().slice(src06), "Array[i64, 3]");
    assert!(matches!(&args[0], TypeArg::Type(t) if path_type_name(t) == "i64"));
    assert!(matches!(index_term(&args[1]), IndexTerm::Const { text, .. } if text == "3"));

    // examples/first10/07: `Tensor[i64, (2, 3)]` + multi-index `t[1, 2]`.
    let src07 = include_str!("../../../examples/first10/07-tensor-index.nova");
    let f = ok(src07);
    assert_eq!(f.reconstruct(), src07);
    let Decl::Fn(func) = &f.items[0] else {
        panic!("expected fn")
    };
    let (ty, _) = let_parts(&func.body.stmts[0]);
    let (segments, args) = path_args(ty.as_ref().unwrap());
    assert_eq!(segments[0].text, "Tensor");
    assert_eq!(
        ty.as_ref().unwrap().span().slice(src07),
        "Tensor[i64, (2, 3)]"
    );
    let IndexTerm::Shape { elems, .. } = index_term(&args[1]) else {
        panic!("expected shape, got {:?}", index_term(&args[1]))
    };
    assert_eq!(elems.len(), 2);
    assert!(matches!(&elems[0], IndexTerm::Const { text, .. } if text == "2"));
    assert!(matches!(&elems[1], IndexTerm::Const { text, .. } if text == "3"));
    // print(t[1, 2]);
    let Stmt::ExprStmt { expr, .. } = &func.body.stmts[1] else {
        panic!("expected print stmt")
    };
    let Expr::Call {
        args: call_args, ..
    } = expr
    else {
        panic!("expected print call")
    };
    assert!(
        matches!(&call_args[0].expr, Expr::MultiIndex { indices, .. } if indices.len() == 2),
        "t[1, 2] must be a multi-index: {:?}",
        call_args[0].expr
    );

    // examples/first10/08: `reshape_checked[Array[i64, 3]](v)` in a match.
    let src08 = include_str!("../../../examples/first10/08-reshape-checked.nova");
    let f = ok(src08);
    assert_eq!(f.reconstruct(), src08);
    let Decl::Fn(func) = &f.items[0] else {
        panic!("expected fn")
    };
    let Stmt::BlockStmt(Expr::Match { scrutinee, .. }) = &func.body.stmts[4] else {
        panic!("expected match stmt, got {:?}", func.body.stmts[4])
    };
    let (name, target) = generic_call_target(scrutinee);
    assert_eq!(name, "reshape_checked");
    assert_eq!(target.span().slice(src08), "Array[i64, 3]");
    let (segments, _) = path_args(target);
    assert_eq!(segments[0].text, "Array");
}

#[test]
fn indexed_exercises_15_16_parse() {
    // docs/exercises.md Exercise 15 snippet (verbatim).
    let src15 = r#"fn main() -> Result<Unit, str> !{alloc, IoWrite} {
    let mut v: Vec<i64> = Vec<i64>(capacity: 4);
    v.push(10);
    v.push(20);
    v.push(30);
    v.push(40);
    match reshape_checked[Array[i64, 2]](v) {
        .Ok(a) => print(a[1]),
        .Err(_) => print(-1),
    }
    Ok(())
}
"#;
    let f = ok(src15);
    assert_eq!(f.reconstruct(), src15);

    // docs/exercises.md Exercise 16 snippet (verbatim; Tensor target and
    // the `t[1, 1]` multi-index in the arm).
    let src16 = r#"fn main() -> Result<Unit, str> !{alloc, IoWrite} {
    let mut v: Vec<i64> = Vec<i64>(capacity: 4);
    v.push(10);
    v.push(20);
    v.push(30);
    v.push(40);
    match reshape_checked[Tensor[i64, (2, 2)]](v) {
        .Ok(t) => print(t[1, 1]),
        .Err(_) => print(-1),
    }
    Ok(())
}
"#;
    let f = ok(src16);
    assert_eq!(f.reconstruct(), src16);
    let Decl::Fn(func) = &f.items[0] else {
        panic!("expected fn")
    };
    let Stmt::BlockStmt(Expr::Match { scrutinee, .. }) = &func.body.stmts[5] else {
        panic!("expected match stmt, got {:?}", func.body.stmts[5])
    };
    let (name, target) = generic_call_target(scrutinee);
    assert_eq!(name, "reshape_checked");
    assert_eq!(target.span().slice(src16), "Tensor[i64, (2, 2)]");
}

#[test]
fn indexed_types_in_all_positions_and_index_terms() {
    // Index terms: literal, binder, Succ(binder), shapes `(N)`, `()`,
    // `(2, N)`, `[2, 3]`; nested indexed element type; dynamic `Bytes`
    // unchanged with no brackets.
    let src = r#"struct Holder<T, N: Nat> { a: Array[T, Succ(N)], t: Tensor[T, (2, N)], b: Bytes[N], d: Bytes }
type Fixed = Bytes[4];
fn f<T, N: Nat, S: Shape>(a: &Array[T, Succ(N)], t: Tensor[T, S], one: Tensor[T, (N)], zero: Tensor[T, ()], nest: Array[Tensor[i64, (2, 3)], 4], w: Vec<Array[i64, 3]>) -> Tensor[T, [2, 3]] { fail .Todo; }
impl<T, N: Nat> Array[T, N] { fn get(&self) -> i64 { 0 } }
"#;
    let f = ok(src);
    assert_eq!(f.reconstruct(), src);
    // struct field `a: Array[T, Succ(N)]`
    let Decl::Struct { fields, .. } = &f.items[0] else {
        panic!("expected struct")
    };
    let (_, args) = path_args(&fields[0].ty);
    assert!(matches!(index_term(&args[1]), IndexTerm::Succ { inner, .. }
        if matches!(inner.as_ref(), IndexTerm::Binder { tok, .. } if tok.text == "N")));
    // dynamic Bytes field: bare path, no args
    let (segments, args) = path_args(&fields[3].ty);
    assert_eq!(segments[0].text, "Bytes");
    assert!(args.is_empty());
    // fn params: shape binder `S`, 1-shape `(N)`, empty shape `()`
    let Decl::Fn(func) = &f.items[2] else {
        panic!("expected fn")
    };
    let param_ty = |i: usize| -> &TypeExpr {
        let Param::Named { ty, .. } = &func.params[i] else {
            panic!("param {i}")
        };
        ty
    };
    let (_, args) = path_args(param_ty(1));
    assert!(matches!(index_term(&args[1]), IndexTerm::Binder { tok, .. } if tok.text == "S"));
    let (_, args) = path_args(param_ty(2));
    assert!(
        matches!(index_term(&args[1]), IndexTerm::Shape { elems, .. }
        if elems.len() == 1 && matches!(&elems[0], IndexTerm::Binder { tok, .. } if tok.text == "N"))
    );
    // `&Array[T, Succ(N)]` head param: Ref over an indexed path
    let TypeExpr::Ref { inner, .. } = param_ty(0) else {
        panic!("expected &Array param")
    };
    let (_, args) = path_args(inner);
    assert!(matches!(index_term(&args[1]), IndexTerm::Succ { .. }));
    // return type: bracket-list shape `[2, 3]`
    let ret = func.ret.as_ref().unwrap();
    let (_, args) = path_args(ret);
    assert!(matches!(index_term(&args[1]), IndexTerm::Shape { elems, .. } if elems.len() == 2));
    assert_eq!(index_term(&args[1]).span().slice(src), "[2, 3]");
    // inherent impl head is an indexed type
    let Decl::Impl { ty, .. } = &f.items[3] else {
        panic!("expected impl")
    };
    let (segments, args) = path_args(ty);
    assert_eq!(segments[0].text, "Array");
    assert_eq!(args.len(), 2);
    // type alias `Bytes[4]`
    let Decl::TypeAlias { ty, .. } = &f.items[1] else {
        panic!("expected alias")
    };
    let (_, args) = path_args(ty);
    assert!(matches!(index_term(&args[0]), IndexTerm::Const { text, .. } if text == "4"));
    // cast target in indexed spelling parses (eligibility is semantic)
    ok("fn g(x: i64) -> i64 { let y = x as Array[i64, 3]; 0 }");
}

#[test]
fn reshape_square_calls_and_angle_vec_unchanged() {
    let src = r#"fn f(a: Array[i64, 6], v: Vec<i64>) -> Result<i64, str> {
    let t = reshape[Tensor[i64, (2, 3)]](a);
    let u = reshape_checked[Array[i64, 3]](v)?;
    let w = reshape<Array[i64, 3]>(v);
    Ok(t[1, 2] + u[0])
}
"#;
    let f = ok(src);
    assert_eq!(f.reconstruct(), src);
    let Decl::Fn(func) = &f.items[0] else {
        panic!("expected fn")
    };
    let (_, value) = let_parts(&func.body.stmts[0]);
    let (name, target) = generic_call_target(value);
    assert_eq!(name, "reshape");
    assert_eq!(target.span().slice(src), "Tensor[i64, (2, 3)]");
    let (_, value) = let_parts(&func.body.stmts[1]);
    let Expr::Try { expr, .. } = value else {
        panic!("expected postfix ? over reshape_checked: {value:?}")
    };
    let (name, target) = generic_call_target(expr);
    assert_eq!(name, "reshape_checked");
    assert_eq!(target.span().slice(src), "Array[i64, 3]");
    // the angle spelling of a reshape target still parses (lenient)
    let (_, value) = let_parts(&func.body.stmts[2]);
    let (name, target) = generic_call_target(value);
    assert_eq!(name, "reshape");
    assert_eq!(target.span().slice(src), "Array[i64, 3]");

    // Ordinary angle generics are unchanged, and nested `>>` still splits
    // around/inside indexed arguments losslessly.
    // `Vec<Vec<Array[i64, 3]>>`: the `]` closes Array, then `>>` splits
    // into the two Vec closes.
    let src2 = "fn g() -> Vec<Vec<Array[i64, 3]>> { fail .Todo; }\n";
    let f2 = ok(src2);
    assert_eq!(f2.reconstruct(), src2);
    let Decl::Fn(g) = &f2.items[0] else {
        panic!("expected fn")
    };
    let (segments, args) = path_args(g.ret.as_ref().unwrap());
    assert_eq!(segments[0].text, "Vec");
    assert!(matches!(&args[0], TypeArg::Type(t) if path_type_name(t) == "Vec"));
    // A reshape target that itself ends in a split `>>`.
    let src3 = "fn h(v: Vec<Vec<i64>>) -> i64 { let x = reshape_checked[Vec<Vec<i64>>](v); 0 }\n";
    let f3 = ok(src3);
    assert_eq!(f3.reconstruct(), src3);
    // A variable named `reshape` still indexes normally (rollback path).
    ok("fn k() -> i64 { let reshape = [7, 8]; reshape[0] }");
    // Square brackets stay an error on non-indexed path types (GRAMMAR §9).
    assert_eq!(err_code("fn f(x: Vec[i64]) { }"), "SV205");
    assert_eq!(err_code("fn f(x: Result[i64, str]) { }"), "SV205");
    // No arithmetic / runtime calls in index terms.
    assert_eq!(err_code("fn f<T, N: Nat>(a: Array[T, N + 1]) { }"), "SV205");
    assert_eq!(
        err_code("fn f(v: Vec<i64>) { let a: Array[i64, len(v)] = [1]; }"),
        "SV205"
    );
}

#[test]
fn multi_index_vs_single_index() {
    let src = "fn f(t: Tensor[i64, (2, 3)]) -> i64 { let a = t[4]; let b = t[1, 2]; let c = t[1, 2][0]; b }\n";
    let f = ok(src);
    assert_eq!(f.reconstruct(), src);
    let Decl::Fn(func) = &f.items[0] else {
        panic!("expected fn")
    };
    let (_, value) = let_parts(&func.body.stmts[0]);
    assert!(matches!(value, Expr::Index { .. }), "single: {value:?}");
    let (_, value) = let_parts(&func.body.stmts[1]);
    let Expr::MultiIndex { indices, .. } = value else {
        panic!("expected multi-index, got {value:?}")
    };
    assert_eq!(indices.len(), 2);
    assert_eq!(indices[0].span().slice(src), "1");
    assert_eq!(indices[1].span().slice(src), "2");
    // postfix chaining continues after a multi-index
    let (_, value) = let_parts(&func.body.stmts[2]);
    assert!(
        matches!(value, Expr::Index { base, .. } if matches!(base.as_ref(), Expr::MultiIndex { .. })),
        "chained: {value:?}"
    );
}

// -- trailing closures (GRAMMAR §5 postfix-op = call-args [trailing-closure]) --

/// Unpack a let value that must be a trailing call; returns
/// `(callee name, call args, block)`.
fn trailing_parts(expr: &Expr) -> (&str, &[CallArg], &Block) {
    let Expr::TrailingCall {
        call,
        lpipe,
        params,
        rpipe,
        block,
        ..
    } = expr
    else {
        panic!("expected trailing call, got {expr:?}")
    };
    let _ = (lpipe, params, rpipe);
    let Expr::Call { callee, args, .. } = call.as_ref() else {
        panic!("trailing call must wrap a call, got {call:?}")
    };
    let Expr::Path(p) = callee.as_ref() else {
        panic!("expected path callee, got {callee:?}")
    };
    (p.segments[0].text.as_str(), args.as_slice(), block.as_ref())
}

const TIMER03_FIXTURE: &str =
    include_str!("../../../conformance/legal/TIMER-legal-03-timeout-retry-budget.nova");

#[test]
fn timer03_timeout_retry_budget_fixture_parses() {
    // conformance/legal/TIMER-legal-03-timeout-retry-budget.nova:
    // two `retry(budget: ...) { ... }` trailing blocks in `run`.
    let f = ok(TIMER03_FIXTURE);
    assert_eq!(f.reconstruct(), TIMER03_FIXTURE);
    let Decl::Fn(run) = &f.items[1] else {
        panic!("expected run fn, got {:?}", f.items[1])
    };
    assert_eq!(run.name.text, "run");
    assert_eq!(run.body.stmts.len(), 9);

    // let r = retry(budget: budget) { flaky(&state) };
    let (_, value) = let_parts(&run.body.stmts[2]);
    assert_eq!(
        value.span().slice(TIMER03_FIXTURE),
        "retry(budget: budget) { flaky(&state) }"
    );
    let (name, args, block) = trailing_parts(value);
    assert_eq!(name, "retry");
    assert_eq!(args.len(), 1);
    assert!(matches!(&args[0].label, Some(l) if l.text == "budget"));
    assert!(
        matches!(block.tail.as_deref(), Some(Expr::Call { callee, .. })
            if matches!(callee.as_ref(), Expr::Path(p) if p.segments[0].text == "flaky")),
        "retry body tail is the flaky call: {:?}",
        block.tail
    );

    // let always = retry(budget: budget2) { let k = ...; ...; return ...; };
    let (_, value) = let_parts(&run.body.stmts[6]);
    assert_eq!(
        value.span().slice(TIMER03_FIXTURE),
        "retry(budget: budget2) {\n        let k = state2.get() + 1;\n        state2.set(k);\n        return Err(AttemptsErr.Io);\n    }"
    );
    let (name, args, block) = trailing_parts(value);
    assert_eq!(name, "retry");
    assert_eq!(args.len(), 1);
    assert!(matches!(&args[0].label, Some(l) if l.text == "budget"));
    assert_eq!(block.stmts.len(), 3);
    assert!(matches!(&block.stmts[0], Stmt::Let { .. }));
    assert!(matches!(&block.stmts[2], Stmt::Return { .. }));
    assert!(block.tail.is_none());
}

#[test]
fn trailing_timeout_retry_every_examples() {
    // The checker-oracle trailing forms (spec/timers.md §4-§6):
    // plain blocks for timeout/retry, `|tick|` header for every.
    let src = r#"fn run() -> Result<i64, TimeError> !{ClockRead, Suspend, IoWrite} {
    let r = timeout(Duration::millis_const(10)) {
        return sleep(Duration::millis_const(1));
    };
    let r2 = retry(budget: budget) { return Err("x"); }?;
    let a = every(start: now(), period: Duration::millis_const(10),
        policy: .SkipMissed) { |tick|
        print(tick.index);
        return Ok(());
    };
    Ok(0)
}
"#;
    let f = ok(src);
    assert_eq!(f.reconstruct(), src);
    let Decl::Fn(run) = &f.items[0] else {
        panic!("expected fn")
    };

    // timeout: plain block, no pipe header.
    let (_, value) = let_parts(&run.body.stmts[0]);
    let (name, args, block) = trailing_parts(value);
    assert_eq!(name, "timeout");
    assert_eq!(args.len(), 1);
    assert!(args[0].label.is_none());
    assert!(matches!(&block.stmts[0], Stmt::Return { .. }));

    // retry under postfix `?`: the trailing call is the `?` operand.
    let (_, value) = let_parts(&run.body.stmts[1]);
    let Expr::Try { expr, .. } = value else {
        panic!("expected postfix ? over trailing retry, got {value:?}")
    };
    let (name, args, _) = trailing_parts(expr);
    assert_eq!(name, "retry");
    assert!(matches!(&args[0].label, Some(l) if l.text == "budget"));

    // every: `|tick|` header preserved (pipes + one binding param).
    let (_, value) = let_parts(&run.body.stmts[2]);
    let Expr::TrailingCall {
        lpipe,
        params,
        rpipe,
        block: ev_block,
        ..
    } = value
    else {
        panic!("expected trailing every, got {value:?}")
    };
    assert!(lpipe.is_some() && rpipe.is_some());
    assert_eq!(params.len(), 1);
    assert!(matches!(&params[0].pattern, Pattern::Binding { tok, .. } if tok.text == "tick"));
    assert!(params[0].mutable.is_none() && params[0].ty.is_none());
    assert_eq!(ev_block.stmts.len(), 2);
    assert_eq!(
        value.span().slice(src),
        "every(start: now(), period: Duration::millis_const(10),\n        policy: .SkipMissed) { |tick|\n        print(tick.index);\n        return Ok(());\n    }"
    );
}

#[test]
fn trailing_closure_generic_call_with_pipe_params() {
    // GRAMMAR §5 worked form: par_map(on: xs, budget: 2) { |x| Ok(x) }.
    let src = "fn f() -> Result<i64, str> { let v = par_map(on: [1, 2, 3], budget: 2) { |x| Ok(x + 1) }; Ok(0) }";
    let f = ok(src);
    assert_eq!(f.reconstruct(), src);
    let Decl::Fn(func) = &f.items[0] else {
        panic!("expected fn")
    };
    let (_, value) = let_parts(&func.body.stmts[0]);
    let (name, args, block) = trailing_parts(value);
    assert_eq!(name, "par_map");
    assert_eq!(args.len(), 2);
    let Expr::TrailingCall { params, .. } = value else {
        panic!("trailing");
    };
    assert_eq!(params.len(), 1);
    assert!(matches!(&params[0].pattern, Pattern::Binding { tok, .. } if tok.text == "x"));
    // The closure body is the block tail: `Ok(x + 1)`.
    assert_eq!(
        block.tail.as_deref().unwrap().span().slice(src),
        "Ok(x + 1)"
    );
}

#[test]
fn trailing_block_only_after_call_args() {
    // A bare path followed by `{` is still a struct literal, not a
    // trailing call (postfix trailing applies only after call-args).
    let f = ok("fn f() -> i64 { let s = S { x: 1 }; s.x }");
    let Decl::Fn(func) = &f.items[0] else {
        panic!("expected fn")
    };
    let (_, value) = let_parts(&func.body.stmts[0]);
    assert!(matches!(value, Expr::StructLit { .. }), "got {value:?}");

    // A group or a field followed by `{` does not take a trailing
    // block: the enclosing let then fails for its missing `;`.
    assert_eq!(err_code("fn f() { let x = (foo()) { 1 }; }"), "SV201");
    assert_eq!(err_code("fn f() { let x = foo.bar { a: 1 }; }"), "SV201");

    // Method calls do take trailing blocks, and a trailing call used
    // as a statement is block-headed (no `;`, like the Python checker).
    ok("fn f() { let x = obj.run(1) { work() }; }");
    ok("fn f() { timeout(d) { work(); } }");
    assert_eq!(err_code("fn f() { timeout(d) { work(); }; }"), "SV203");
    // ... and as a block tail.
    let f = ok("fn f() -> i64 { retry(budget: b) { 1 } }");
    let Decl::Fn(func) = &f.items[0] else {
        panic!("expected fn")
    };
    assert!(matches!(
        func.body.tail.as_deref(),
        Some(Expr::TrailingCall { .. })
    ));
}

#[test]
fn trailing_block_does_not_eat_if_while_for_match_bodies() {
    // In an if/while/for condition or match scrutinee, the `{` after
    // a call opens the body/arms (GRAMMAR §4, no_struct_lit) — it must
    // not be consumed as a trailing block.
    let f = ok("fn f() -> i64 { if ready() { 1 } else { 2 } }");
    let Decl::Fn(func) = &f.items[0] else {
        panic!("expected fn")
    };
    let Expr::If {
        cond, then_block, ..
    } = func.body.tail.as_deref().unwrap()
    else {
        panic!("expected if tail");
    };
    assert!(matches!(cond.as_ref(), Expr::Call { .. }), "cond: {cond:?}");
    assert!(matches!(
        then_block.tail.as_deref(),
        Some(Expr::Literal { .. })
    ));

    // A lone while/for in a body is the block tail (block-headed).
    let f = ok("fn f() { while check() { tick(); } }");
    let Decl::Fn(func) = &f.items[0] else {
        panic!("expected fn")
    };
    assert!(func.body.stmts.is_empty());
    let Expr::While { cond, .. } = func.body.tail.as_deref().unwrap() else {
        panic!("expected while tail, got {:?}", func.body.tail)
    };
    assert!(matches!(cond.as_ref(), Expr::Call { .. }), "cond: {cond:?}");

    let f = ok("fn f() { for x in items() { consume(x); } }");
    let Decl::Fn(func) = &f.items[0] else {
        panic!("expected fn")
    };
    assert!(func.body.stmts.is_empty());
    let Expr::For { pattern, iter, .. } = func.body.tail.as_deref().unwrap() else {
        panic!("expected for tail, got {:?}", func.body.tail)
    };
    assert!(matches!(pattern.as_ref(), Pattern::Binding { tok, .. } if tok.text == "x"));
    assert!(matches!(iter.as_ref(), Expr::Call { .. }), "iter: {iter:?}");

    let f = ok("fn f() -> i64 { match compute() { _ => 0, } }");
    let Decl::Fn(func) = &f.items[0] else {
        panic!("expected fn")
    };
    let Expr::Match {
        scrutinee, arms, ..
    } = func.body.tail.as_deref().unwrap()
    else {
        panic!("expected match tail")
    };
    assert!(
        matches!(scrutinee.as_ref(), Expr::Call { .. }),
        "scrutinee: {scrutinee:?}"
    );
    assert_eq!(arms.len(), 1);

    // An unparenthesised struct literal remains banned as a condition.
    assert_eq!(
        err_code("fn f() -> Bool { if S { x: 1 } == y { true } else { false } }"),
        "SV201"
    );
}

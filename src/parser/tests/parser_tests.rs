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

#[test]
fn comments_and_trivia_roundtrip() {
    let src = "// hi\nfn f() { /* block */ let x = 1; }\n";
    let f = ok(src);
    assert_eq!(f.reconstruct(), src);
}

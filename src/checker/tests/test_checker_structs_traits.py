"""Checker tests: structs/enums/match exhaustiveness witness and
trait/impl coherence (associated types, orphan rule).

Per GRAMMAR.md §3.4 (struct/enum decls), §3.5 (traits/impls), §5.1
(match patterns + exhaustiveness witness), SPEC-0001 rows (Associated
types / Patterns) and DIAGNOSTICS.md (NOVA-TYPE007 coherence/orphan,
NOVA-TYPE011 non-exhaustive/redundant match, NOVA-TYPE012 guards).

Run from <Nova>/:
    PYTHONPATH=src python3 -m unittest discover -s src/checker/tests -v
"""
import sys
import unittest
from pathlib import Path

CHECKER_DIR = Path(__file__).resolve().parents[1]     # src/checker/
SRC_DIR = CHECKER_DIR.parent                          # src/
ROOT = SRC_DIR.parent                                 # <Nova>/
sys.path.insert(0, str(SRC_DIR))

from checker import ParseError, check_source  # noqa: E402


def codes(source):
    return [d.code for d in check_source(source)]


def diags(source):
    return check_source(source)


def messages(source):
    return " | ".join(d.message for d in check_source(source))


LEGAL = """
pub struct Point { x: i64, y: i64, }
pub enum Shape {
    .Circle(i64),
    .Rect(i64, i64),
    .Group { w: i64, h: i64 },
    .Unit,
}
pub trait Container {
    type Item;
    fn get(&self) -> Self::Item !{};
}
pub struct Box { v: i64, }
impl Container for Box {
    type Item = i64;
    fn get(&self) -> Self::Item !{} { self.v }
}
impl Point {
    fn area(&self) -> i64 !{} { self.x * self.y }
}
fn area(s: Shape) -> i64 !{} {
    match s {
        .Circle(r) => r * r,
        .Rect(w, h) when w > 0 => w * h,
        .Rect(_, _) => 0,
        .Group { w, .. } => w,
        .Unit => 0,
    }
}
fn use_box(b: Box) -> <Box as Container>::Item !{} { b.get() }
fn main(p: Point) -> i64 !{} {
    let mut q = Point { x: 1, y: p.x };
    q.x = q.x + q.area();
    let s: Shape = .Rect(3, 4);
    let a = area(s);
    match q {
        Point { x, y } => x + y + a,
    }
}
"""


class TestStructs(unittest.TestCase):
    def test_legal_program(self):
        self.assertEqual(diags(LEGAL), [])

    def test_field_access_and_shorthand_literal(self):
        src = """
        struct P { x: i64, y: i64, }
        fn f() -> i64 !{} {
            let x: i64 = 3;
            let p = P { x, y: 4 };
            p.x + p.y
        }
        """
        self.assertEqual(diags(src), [])

    def test_missing_field_in_literal(self):
        src = 'struct P { x: i64, y: i64, } fn f() -> i64 !{} { let p = P { x: 1 }; p.x }'
        self.assertIn("MISSING_FIELD", codes(src))
        self.assertIn("'y'", messages(src))

    def test_unknown_field_in_literal_and_access(self):
        src = 'struct P { x: i64, } fn f() -> i64 !{} { let p = P { x: 1, z: 2 }; p.x }'
        self.assertIn("UNKNOWN_FIELD", codes(src))
        src = 'struct P { x: i64, } fn f(p: P) -> i64 !{} { p.z }'
        self.assertIn("UNKNOWN_FIELD", codes(src))

    def test_duplicate_field_in_literal(self):
        src = 'struct P { x: i64, } fn f() -> i64 !{} { let p = P { x: 1, x: 2 }; p.x }'
        self.assertIn("DUPLICATE_FIELD", codes(src))

    def test_field_type_mismatch(self):
        src = 'struct P { x: i64, } fn f() -> i64 !{} { let p = P { x: "s" }; p.x }'
        self.assertIn("TYPE_MISMATCH", codes(src))

    def test_field_assign_requires_mut(self):
        src = 'struct P { x: i64, } fn f(p: P) -> i64 !{} { p.x = 2; p.x }'
        self.assertIn("IMMUTABLE_ASSIGN", codes(src))
        src = 'struct P { x: i64, } fn f() -> i64 !{} { let mut p = P { x: 1 }; p.x = "s"; p.x }'
        self.assertIn("TYPE_MISMATCH", codes(src))

    def test_field_access_on_non_struct(self):
        self.assertIn("TYPE_MISMATCH", codes("fn f(n: i64) -> i64 !{} { n.x }"))
        src = 'enum E { .A(i64), } fn f(e: E) -> i64 !{} { e.x }'
        self.assertIn("TYPE_MISMATCH", codes(src))

    def test_duplicate_struct_and_variant_and_field_decls(self):
        self.assertIn("DUPLICATE_DECL", codes(
            "struct P { x: i64, } struct P { y: i64, } fn f() -> i64 !{} { 0 }"))
        self.assertIn("DUPLICATE_VARIANT", codes(
            "enum E { .A, .A } fn f() -> i64 !{} { 0 }"))
        self.assertIn("DUPLICATE_FIELD", codes(
            "struct P { x: i64, x: i64, } fn f() -> i64 !{} { 0 }"))

    def test_unknown_struct_literal(self):
        src = "fn f() -> i64 !{} { let p = Nope { x: 1 }; 0 }"
        self.assertIn("UNKNOWN_TYPE", codes(src))

    def test_let_destructuring_and_borrow_of_field(self):
        src = """
        struct P { x: i64, y: i64, }
        fn f(p: P) -> i64 !{} { let P { x, y } = p; x + y }
        """
        self.assertEqual(diags(src), [])


class TestEnumsAndCtors(unittest.TestCase):
    def test_ctor_inferred_from_annotation_arg_and_return(self):
        src = """
        enum E { .A(i64), .B }
        fn take(e: E) -> i64 !{} { match e { .A(n) => n, .B => 0, } }
        fn make() -> E !{} { .A(7) }
        fn f() -> i64 !{} {
            let e: E = .B;
            take(.A(3)) + take(make()) + take(e)
        }
        """
        self.assertEqual(diags(src), [])

    def test_unknown_variant_expr_and_wrong_enum(self):
        src = "enum E { .A } fn f() -> i64 !{} { let e: E = .B; 0 }"
        self.assertIn("UNKNOWN_VARIANT", codes(src))
        src = "enum E { .A } enum F { .B } fn f() -> i64 !{} { let e: E = .B; 0 }"
        self.assertIn("UNKNOWN_VARIANT", codes(src))

    def test_ctor_arity_and_payload_type(self):
        base = "enum E { .A(i64, i64), .B }"
        self.assertIn("ARITY", codes(
            base + " fn f() -> i64 !{} { let e: E = .A(1); 0 }"))
        self.assertIn("TYPE_MISMATCH", codes(
            "enum E { .A(i64), .B } fn f() -> i64 !{} { let e: E = .A(\"s\"); 0 }"))

    def test_ambiguous_ctor_without_expected_type(self):
        src = """
        enum S1 { .Rect(i64), }
        enum S2 { .Rect(i64), }
        fn f() -> i64 !{} { let x = .Rect(1); 0 }
        """
        ds = diags(src)
        self.assertIn("UNKNOWN_VARIANT", [d.code for d in ds])
        self.assertTrue(any("ambiguous" in d.message for d in ds), ds)

    def test_unique_ctor_without_expected_type(self):
        src = """
        enum S1 { .Rect(i64), }
        fn f() -> i64 !{} { let x = .Rect(1); match x { .Rect(n) => n, } }
        """
        self.assertEqual(diags(src), [])

    def test_struct_variant_construction_and_missing_field(self):
        ok = """
        enum E { .Pt { x: i64, y: i64 }, .None }
        fn f() -> i64 !{} { let e: E = .Pt { x: 1, y: 2 }; match e { .Pt { x, y } => x + y, .None => 0, } }
        """
        self.assertEqual(diags(ok), [])
        bad = "enum E { .Pt { x: i64, y: i64 }, .None } fn f() -> i64 !{} { let e: E = .Pt { x: 1 }; 0 }"
        self.assertIn("MISSING_FIELD", codes(bad))


class TestMatchExhaustiveness(unittest.TestCase):
    def test_missing_variant_witness(self):
        src = "enum E { .A(i64), .B(i64, i64) } fn f(e: E) -> i64 !{} { match e { .A(x) => x, } }"
        ds = diags(src)
        self.assertIn("NON_EXHAUSTIVE_MATCH", [d.code for d in ds])
        self.assertTrue(any(".B(_, _)" in d.message for d in ds), ds)

    def test_guarded_arm_does_not_cover(self):
        src = """
        enum E { .A(i64), .B }
        fn f(e: E) -> i64 !{} {
            match e {
                .A(x) when x > 0 => x,
                .B => 0,
            }
        }
        """
        ds = diags(src)
        self.assertIn("NON_EXHAUSTIVE_MATCH", [d.code for d in ds])
        self.assertTrue(any(".A(_)" in d.message for d in ds), ds)

    def test_literal_payload_pattern_witness(self):
        src = "enum E { .A(i64), .B } fn f(e: E) -> i64 !{} { match e { .A(0) => 0, .B => 1, } }"
        ds = diags(src)
        self.assertTrue(any(".A(_)" in d.message for d in ds), ds)

    def test_nested_enum_witness(self):
        src = """
        enum I { .A, .B }
        enum O { .Wrap(I), .Empty }
        fn f(o: O) -> i64 !{} { match o { .Wrap(.A) => 1, .Empty => 0, } }
        """
        ds = diags(src)
        self.assertIn("NON_EXHAUSTIVE_MATCH", [d.code for d in ds])
        self.assertTrue(any(".Wrap(.B)" in d.message for d in ds), ds)
        ok = src.replace(".Wrap(.A) => 1,", ".Wrap(.A) => 1, .Wrap(.B) => 2,")
        self.assertEqual(diags(ok), [])

    def test_int_literals_need_catchall(self):
        src = "fn f(n: i64) -> i64 !{} { match n { 0 => 0, 1 => 1, } }"
        self.assertIn("NON_EXHAUSTIVE_MATCH", codes(src))
        ok = "fn f(n: i64) -> i64 !{} { match n { 0 => 0, _ => 1, } }"
        self.assertEqual(diags(ok), [])

    def test_result_and_option_witness(self):
        src = "fn f(r: Result<i64, str>) -> i64 !{} { match r { .Ok(x) => x, } }"
        ds = diags(src)
        self.assertTrue(any(".Err(_)" in d.message for d in ds), ds)
        src = "fn f(r: Option<i64>) -> i64 !{} { match r { .Some(x) => x, } }"
        ds = diags(src)
        self.assertTrue(any(".None" in d.message for d in ds), ds)

    def test_bool_and_catchall_are_exhaustive(self):
        self.assertEqual(diags(
            "fn f(b: Bool) -> i64 !{} { match b { true => 1, false => 0, } }"), [])
        self.assertEqual(diags(
            "enum E { .A, .B } fn f(e: E) -> i64 !{} { match e { .A => 1, other => 0, } }"), [])

    def test_structural_witness_for_struct_scrutinee(self):
        src = "struct P { x: i64, y: i64, } fn f(p: P) -> i64 !{} { match p { P { x: 0, .. } => 0, } }"
        ds = diags(src)
        self.assertIn("NON_EXHAUSTIVE_MATCH", [d.code for d in ds])
        self.assertTrue(any("P { .. }" in d.message for d in ds), ds)

    def test_empty_match_is_non_exhaustive(self):
        src = "enum E { .A, .B } fn f(e: E) -> i64 !{} { match e { } }"
        self.assertIn("NON_EXHAUSTIVE_MATCH", codes(src))

    def test_redundant_arm(self):
        src = "enum E { .A, .B } fn f(e: E) -> i64 !{} { match e { _ => 0, .A => 1, } }"
        self.assertIn("REDUNDANT_MATCH_ARM", codes(src))
        src = "enum E { .A, .B } fn f(e: E) -> i64 !{} { match e { .A => 1, .A => 2, .B => 0, } }"
        self.assertIn("REDUNDANT_MATCH_ARM", codes(src))

    def test_redundant_after_guarded_arm_is_fine(self):
        # a guarded arm does not cover, so the same pattern unguarded is useful
        src = """
        enum E { .A(i64), .B }
        fn f(e: E) -> i64 !{} {
            match e {
                .A(x) when x > 0 => x,
                .A(x) => x,
                .B => 0,
            }
        }
        """
        self.assertEqual(diags(src), [])

    def test_alternatives_and_at_binding(self):
        src = """
        enum E { .A, .B, .C(i64) }
        fn f(e: E) -> i64 !{} {
            match e {
                .A | .B => 1,
                whole @ .C(n) => n + match whole { .C(m) => m, _ => 0, },
            }
        }
        """
        # (inner match is exhaustive via catch-all; bindings merge per arm)
        self.assertEqual(diags(src), [])

    def test_pattern_arity_unknown_variant_and_field_errors(self):
        self.assertIn("ARITY", codes(
            "enum E { .A(i64, i64), .B } fn f(e: E) -> i64 !{} { match e { .A(x) => x, .B => 0, } }"))
        self.assertIn("UNKNOWN_VARIANT", codes(
            "enum E { .A, .B } fn f(e: E) -> i64 !{} { match e { .C => 0, _ => 1, } }"))
        self.assertIn("UNKNOWN_FIELD", codes(
            "struct P { x: i64, } fn f(p: P) -> i64 !{} { match p { P { z } => 0, _ => 1, } }"))
        self.assertIn("MISSING_FIELD", codes(
            "struct P { x: i64, y: i64, } fn f(p: P) -> i64 !{} { match p { P { x } => x, _ => 0, } }"))

    def test_guard_must_be_bool_and_arm_types_agree(self):
        src = "enum E { .A(i64), .B } fn f(e: E) -> i64 !{} { match e { .A(x) when x => x, _ => 0, } }"
        self.assertIn("GUARD_NOT_BOOL", codes(src))
        src = "enum E { .A, .B } fn f(e: E) -> i64 !{} { match e { .A => 1, .B => \"s\", } }"
        self.assertIn("TYPE_MISMATCH", codes(src))

    def test_match_is_block_statement_semi_forbidden(self):
        src = "fn f(b: Bool) -> i64 !{} { match b { true => 1, false => 0, }; 0 }"
        with self.assertRaises(ParseError) as cm:
            check_source(src)
        self.assertEqual(cm.exception.code, "SV203")

    def test_fail_arm_and_result_match(self):
        src = """
        enum E { .A, .B }
        fn f(e: E) -> Result<i64, str> !{} {
            match e { .A => Ok(1), .B => fail "x", }
        }
        """
        self.assertEqual(diags(src), [])


class TestTraitsAndImpls(unittest.TestCase):
    def test_legal_trait_impl_and_projection_types(self):
        self.assertEqual(diags(LEGAL), [])

    def test_missing_associated_type_binding(self):
        src = "trait T { type Item; } struct S { x: i64, } impl T for S { } fn f() -> i64 !{} { 0 }"
        ds = diags(src)
        self.assertIn("MISSING_ASSOC_TYPE", [d.code for d in ds])
        self.assertTrue(any("Item" in d.message for d in ds), ds)

    def test_unknown_associated_type_binding(self):
        src = """
        trait T { type Item; }
        struct S { x: i64, }
        impl T for S { type Item = i64; type Other = i64; }
        fn f() -> i64 !{} { 0 }
        """
        self.assertIn("UNKNOWN_ASSOC_TYPE", codes(src))

    def test_associated_type_default_and_gat_rejected(self):
        self.assertIn("ASSOC_DEFAULT_NOT_ALLOWED", codes(
            "trait T { type Item = i64; } fn f() -> i64 !{} { 0 }"))
        self.assertIn("GAT_NOT_ALLOWED", codes(
            "trait T { type Item<X>; } fn f() -> i64 !{} { 0 }"))
        self.assertIn("GAT_NOT_ALLOWED", codes(
            "trait T { type Item; } struct S { x: i64, } "
            "impl T for S { type Item<X> = i64; } fn f() -> i64 !{} { 0 }"))

    def test_missing_and_extra_trait_methods(self):
        src = """
        trait T { fn m(&self) -> i64 !{}; fn n(&self) -> i64 !{}; }
        struct S { x: i64, }
        impl T for S { fn m(&self) -> i64 !{} { 0 } }
        fn f() -> i64 !{} { 0 }
        """
        self.assertIn("MISSING_TRAIT_METHOD", codes(src))
        src = """
        trait T { fn m(&self) -> i64 !{}; }
        struct S { x: i64, }
        impl T for S { fn m(&self) -> i64 !{} { 0 } fn extra(&self) -> i64 !{} { 1 } }
        fn f() -> i64 !{} { 0 }
        """
        self.assertIn("UNKNOWN_TRAIT_METHOD", codes(src))

    def test_method_signature_mismatch(self):
        src = """
        trait T { fn m(&self) -> i64 !{}; }
        struct S { x: i64, }
        impl T for S { fn m(&self) -> str !{} { "s" } }
        fn f() -> i64 !{} { 0 }
        """
        self.assertIn("METHOD_SIGNATURE_MISMATCH", codes(src))

    def test_duplicate_impl_is_coherence_violation(self):
        src = """
        trait T { fn m(&self) -> i64 !{}; }
        struct S { x: i64, }
        impl T for S { fn m(&self) -> i64 !{} { 0 } }
        impl T for S { fn m(&self) -> i64 !{} { 1 } }
        fn f() -> i64 !{} { 0 }
        """
        self.assertEqual(codes(src), ["DUPLICATE_IMPL"])

    def test_orphan_rule_illegal(self):
        # trait not local (undefined in this file) and Self head not local
        src = "impl External for i64 { } fn f() -> i64 !{} { 0 }"
        ds = diags(src)
        self.assertIn("ORPHAN_RULE", [d.code for d in ds])
        self.assertTrue(any("NOVA-TYPE007" in d.message for d in ds), ds)
        src = "impl External for Result<i64, str> { } fn f() -> i64 !{} { 0 }"
        self.assertIn("ORPHAN_RULE", codes(src))
        src = "impl i64 { fn m(&self) -> i64 !{} { 0 } } fn f() -> i64 !{} { 0 }"
        self.assertIn("ORPHAN_RULE", codes(src))

    def test_orphan_rule_legal_directions(self):
        # trait local, Self head foreign (i64): legal
        src = """
        trait T { fn as_int(&self) -> i64 !{}; }
        impl T for i64 { fn as_int(&self) -> i64 !{} { 0 } }
        fn f() -> i64 !{} { 0 }
        """
        self.assertEqual(diags(src), [])
        # Self head local with a locally declared trait: legal (LEGAL covers it)

    def test_unknown_trait_on_local_self(self):
        src = "struct S { x: i64, } impl External for S { } fn f() -> i64 !{} { 0 }"
        self.assertIn("UNKNOWN_TRAIT", codes(src))

    def test_method_call_dispatch_and_effect_charging(self):
        src = """
        trait T { fn m(&self) -> i64 !{Suspend}; }
        struct S { x: i64, }
        impl T for S { fn m(&self) -> i64 !{Suspend} { sleep(1); self.x } }
        fn f(s: S) -> i64 !{Suspend} { s.m() }
        """
        self.assertEqual(diags(src), [])
        src = src.replace("fn f(s: S) -> i64 !{Suspend}", "fn f(s: S) -> i64 !{}")
        ds = diags(src)
        self.assertIn("MISSING_EFFECT", [d.code for d in ds])
        self.assertTrue(any("Suspend" in d.message for d in ds), ds)

    def test_inherent_method_call_and_mut_self(self):
        src = """
        struct C { n: i64, }
        impl C {
            fn inc(&mut self) -> i64 !{} { self.n = self.n + 1; self.n }
            fn get(&self) -> i64 !{} { self.n }
        }
        fn f() -> i64 !{} { let mut c = C { n: 1 }; c.inc() + c.get() }
        """
        self.assertEqual(diags(src), [])

    def test_unknown_method_call(self):
        src = "struct P { x: i64, } fn f(p: P) -> i64 !{} { p.nope() }"
        self.assertIn("UNKNOWN_NAME", codes(src))

    def test_projection_shorthand_and_qualified(self):
        src = """
        trait C { type Item; fn get(&self) -> Self::Item !{}; }
        struct B { v: i64, }
        impl C for B { type Item = i64; fn get(&self) -> Self::Item !{} { self.v } }
        fn f(b: B) -> B::Item !{} { b.get() }
        fn g(b: B) -> <B as C>::Item !{} { b.get() }
        """
        self.assertEqual(diags(src), [])

    def test_projection_unknown_assoc(self):
        src = """
        trait C { type Item; }
        struct B { v: i64, }
        impl C for B { type Item = i64; }
        fn f(b: B) -> <B as C>::Nope !{} { 0 }
        """
        self.assertIn("UNKNOWN_ASSOC_TYPE", codes(src))


class TestGenericsBasic(unittest.TestCase):
    def test_generic_struct_literal_inference_and_annotation(self):
        src = """
        struct Pair<A, B> { a: A, b: B, }
        fn f() -> i64 !{} { let p = Pair { a: 1, b: "s" }; p.a }
        """
        self.assertEqual(diags(src), [])
        bad = """
        struct Pair<A, B> { a: A, b: B, }
        fn f() -> i64 !{} { let p: Pair<i64, i64> = Pair { a: 1, b: "s" }; p.a }
        """
        self.assertIn("TYPE_MISMATCH", codes(bad))

    def test_generic_enum(self):
        src = """
        enum Opt<T> { .Some(T), .None }
        fn f(o: Opt<i64>) -> i64 !{} { match o { .Some(x) => x, .None => 0, } }
        fn g() -> i64 !{} { let o: Opt<i64> = .Some(3); f(o) }
        """
        self.assertEqual(diags(src), [])

    def test_generic_fn_capture_mismatch(self):
        ok = "fn id<T>(x: T) -> T !{} { x } fn f() -> i64 !{} { id(1) }"
        self.assertEqual(diags(ok), [])
        bad = "fn fst<T>(a: T, b: T) -> T !{} { a } fn f() -> i64 !{} { fst(1, \"s\") }"
        self.assertIn("TYPE_MISMATCH", codes(bad))

    def test_generic_arity_of_named_type(self):
        src = "struct P { x: i64, } fn f(p: P<i64>) -> i64 !{} { p.x }"
        self.assertIn("TYPE_MISMATCH", codes(src))


class TestFirst10Examples(unittest.TestCase):
    def test_enum_match_example_is_legal(self):
        src = (ROOT / "examples" / "first10" / "02-enum-match.nova").read_text(encoding="utf-8")
        self.assertEqual(diags(src), [])

    def test_option_match_example_is_legal(self):
        src = (ROOT / "examples" / "first10" / "09-option-match.nova").read_text(encoding="utf-8")
        self.assertEqual(diags(src), [])


if __name__ == "__main__":
    unittest.main()

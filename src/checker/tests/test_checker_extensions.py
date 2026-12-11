"""Checker tests for the indexed/alloc/labelled-args extensions:
labelled call args, list literals, `alloc[D]`/`promote[D]`, Option
methods, square-bracket indexed types + indexing, and the builtins
they need (Vec/chan/len/par_map/par_reduce/reshape).

Run from <Nova>/:
    PYTHONPATH=src python3 -m unittest checker.tests.test_checker_extensions -v
"""
import sys
import unittest
from pathlib import Path

CHECKER_DIR = Path(__file__).resolve().parents[1]
SRC_DIR = CHECKER_DIR.parent
sys.path.insert(0, str(SRC_DIR))

from checker import check_source  # noqa: E402


def codes(source):
    return [d.code for d in check_source(source)]


def diags(source):
    return check_source(source)


class TestLabelledArgs(unittest.TestCase):
    def test_user_fn_labelled_reorder(self):
        src = """
        fn g(a: i64, b: i64) -> i64 !{} { a - b }
        fn main() -> i64 !{} { g(b: 2, a: 5) }
        """
        self.assertEqual(diags(src), [])

    def test_unknown_label_rejected(self):
        src = """
        fn g(a: i64) -> i64 !{} { a }
        fn main() -> i64 !{} { g(c: 5) }
        """
        self.assertIn("UNKNOWN_NAME", codes(src))

    def test_missing_labelled_param_is_arity(self):
        src = """
        fn g(a: i64, b: i64) -> i64 !{} { a }
        fn main() -> i64 !{} { g(a: 5) }
        """
        self.assertIn("ARITY", codes(src))

    def test_chan_capacity_label(self):
        ok = """
        fn f() -> Result<i64, AllocError> !{alloc} {
            let c = chan<i64>(capacity: 1)?;
            Ok(0)
        }
        """
        self.assertEqual(diags(ok), [])
        bad = ok.replace("capacity: 1", "capacity: 0")
        self.assertIn("TYPE_MISMATCH", codes(bad))

    def test_vec_capacity_label(self):
        src = """
        fn f() -> i64 !{alloc} {
            let mut v = Vec<i64>(capacity: 3);
            v.push(1);
            v.len()
        }
        """
        self.assertEqual(diags(src), [])


class TestParBuiltins(unittest.TestCase):
    PRELUDE = """
        fn square(x: i64) -> Result<i64, str> !{} { Ok(x * x) }
    """

    def test_par_map_ok(self):
        src = self.PRELUDE + """
        fn f() -> Result<Unit, str> !{alloc, ThreadSpawn, sync} {
            let ys = par_map(on: [1, 2, 3], budget: 2, square);
            return Ok(());
        }
        """
        self.assertEqual(diags(src), [])

    def test_par_reduce_ok(self):
        src = """
        fn sub(a: i64, b: i64) -> Result<i64, str> !{} { Ok(a - b) }
        fn f() -> Result<Unit, str> !{alloc, ThreadSpawn, sync} {
            let r = par_reduce(on: [], init: 42, budget: 4, sub);
            return Ok(());
        }
        """
        self.assertEqual(diags(src), [])

    def test_budget_zero_and_negative_rejected(self):
        for budget in ("0", "-1"):
            src = self.PRELUDE + f"""
            fn f() -> Result<Unit, str> !{{alloc, ThreadSpawn, sync}} {{
                let ys = par_map(on: [1, 2, 3], budget: {budget}, square);
                return Ok(());
            }}
            """
            self.assertIn("TYPE_MISMATCH", codes(src), budget)

    def test_on_scalar_rejected(self):
        src = self.PRELUDE + """
        fn f() -> Result<Unit, str> !{alloc, ThreadSpawn, sync} {
            let ys = par_map(on: 5, budget: 2, square);
            return Ok(());
        }
        """
        self.assertIn("TYPE_MISMATCH", codes(src))


class TestListLiterals(unittest.TestCase):
    def test_array_literal_against_annotation(self):
        src = """
        fn f() -> i64 !{} {
            let a: Array[i64, 3] = [10, 20, 30];
            a[1]
        }
        """
        self.assertEqual(diags(src), [])

    def test_wrong_length_rejected(self):
        src = """
        fn f() -> i64 !{} {
            let a: Array[i64, 3] = [10, 20];
            0
        }
        """
        self.assertIn("TYPE_MISMATCH", codes(src))

    def test_heterogeneous_elements_rejected(self):
        src = 'fn f() -> i64 !{} { let xs = [1, "s"]; 0 }'
        self.assertIn("TYPE_MISMATCH", codes(src))

    def test_ragged_tensor_rejected(self):
        src = """
        fn f() -> i64 !{} {
            let t: Tensor[i64, (2, 2)] = [[1, 2], [3]];
            0
        }
        """
        self.assertIn("TYPE_MISMATCH", codes(src))

    def test_empty_list(self):
        src = "fn f() -> i64 !{} { let xs = []; 0 }"
        self.assertEqual(diags(src), [])


class TestAllocPromote(unittest.TestCase):
    def test_alloc_shared_ok(self):
        src = """
        fn f() -> Result<i64, AllocError> !{alloc} {
            let a = alloc[Shared] Vec<u8>(capacity: 4)?;
            Ok(0)
        }
        """
        self.assertEqual(diags(src), [])

    def test_alloc_heap_handle_variable_ok(self):
        src = """
        fn f() -> Result<i64, AllocError> !{alloc} {
            let mut h = ExplicitHeap(capacity: 16)?;
            let a = alloc[h] Vec<u8>(capacity: 4)?;
            free(a)?;
            grow(h, 64)?;
            Ok(0)
        }
        """
        self.assertEqual(diags(src), [])

    def test_user_runtime_heap_rejected(self):
        src = """
        fn f() -> Result<i64, AllocError> !{alloc} {
            let a = alloc[RuntimeHeap] Vec<u8>(capacity: 4)?;
            Ok(0)
        }
        """
        ds = diags(src)
        self.assertIn("UNKNOWN_ALLOC_DOMAIN", [d.code for d in ds])
        self.assertTrue(any("NOVA-A009" in d.message for d in ds), ds)

    def test_unknown_domain_rejected(self):
        src = """
        fn f() -> Result<i64, AllocError> !{alloc} {
            let a = alloc[Nowhere] Vec<u8>(capacity: 4)?;
            Ok(0)
        }
        """
        self.assertIn("UNKNOWN_ALLOC_DOMAIN", codes(src))

    def test_unbound_heap_variable_rejected(self):
        src = """
        fn f() -> Result<i64, AllocError> !{alloc} {
            let a = alloc[nope] Vec<u8>(capacity: 4)?;
            Ok(0)
        }
        """
        self.assertIn("UNKNOWN_ALLOC_DOMAIN", codes(src))

    def test_promote_ok_and_runtime_heap_rejected(self):
        ok = """
        fn f() -> Result<i64, AllocError> !{alloc} {
            let a = alloc[TaskScope] Vec<u8>(capacity: 4)?;
            let b = promote[Shared](a)?;
            Ok(0)
        }
        """
        self.assertEqual(diags(ok), [])
        bad = ok.replace("promote[Shared]", "promote[RuntimeHeap]")
        self.assertIn("UNKNOWN_ALLOC_DOMAIN", codes(bad))

    def test_free_arena_rejected(self):
        src = """
        fn f() -> Result<i64, AllocError> !{alloc} {
            let b = alloc[ScopeArena] Vec<u8>(capacity: 4)?;
            free(b)?;
            Ok(0)
        }
        """
        ds = diags(src)
        self.assertIn("TYPE_MISMATCH", [d.code for d in ds])
        self.assertTrue(any("NOVA-A006" in d.message for d in ds), ds)

    def test_grow_shared_handle_rejected(self):
        src = """
        fn f(h: Shared<Vec<u8>>) -> Result<i64, AllocError> !{alloc} {
            grow(h, 4)?;
            Ok(0)
        }
        """
        ds = diags(src)
        self.assertTrue(any("NOVA-A005" in d.message for d in ds), ds)


class TestOptionMethods(unittest.TestCase):
    def test_is_some_is_none_unwrap_or(self):
        src = """
        fn f(x: Option<i64>) -> i64 !{panic} {
            if x.isNone() {
                let y: i64 = x.unwrap_or(0);
                return y;
            }
            if x.isSome() {
                return x.unwrap();
            }
            x.unwrap_or(-1)
        }
        """
        self.assertEqual(diags(src), [])

    def test_unwrap_charges_panic(self):
        src = "fn f(x: Option<i64>) -> i64 !{} { x.unwrap() }"
        ds = diags(src)
        self.assertTrue(any(d.code == "MISSING_EFFECT" and "panic" in d.message
                            for d in ds), ds)

    def test_option_method_on_non_option_rejected(self):
        src = "fn f(x: i64) -> bool !{} { x.isSome() }"
        self.assertIn("TYPE_MISMATCH", codes(src))

    def test_unwrap_or_fallback_type_checked(self):
        src = 'fn f(x: Option<i64>) -> i64 !{} { x.unwrap_or("s") }'
        self.assertIn("TYPE_MISMATCH", codes(src))


class TestIndexedTypes(unittest.TestCase):
    def test_array_tensor_bytes_annotations(self):
        src = """
        fn f() -> i64 !{IoWrite} {
            let a: Array[i64, 3] = [1, 2, 3];
            let t: Tensor[i64, (2, 3)] = [[1, 2, 3], [4, 5, 6]];
            let b: Bytes[2] = b"hi";
            let d: Bytes = b"hi";
            print(len(b) + len(d));
            t[1, 2] + a[0]
        }
        """
        self.assertEqual(diags(src), [])

    def test_angle_indexed_spelling_tolerated(self):
        src = """
        fn f() -> i64 !{} {
            let a: Array<i64, 3> = [1, 2, 3];
            a[2]
        }
        """
        self.assertEqual(diags(src), [])

    def test_tensor_shape_must_be_tuple(self):
        src = """
        fn f() -> i64 !{} {
            let t: Tensor[i64, 3] = [1, 2, 3];
            0
        }
        """
        ds = diags(src)
        self.assertIn("TYPE_MISMATCH", [d.code for d in ds])
        self.assertTrue(any("NOVA-I001" in d.message for d in ds), ds)

    def test_const_index_out_of_bounds_rejected(self):
        src = """
        fn f() -> i64 !{} {
            let a: Array[i64, 3] = [1, 2, 3];
            a[3]
        }
        """
        ds = diags(src)
        self.assertTrue(any("NOVA-I009" in d.message for d in ds), ds)

    def test_dynamic_index_ok(self):
        src = """
        fn f(i: i64) -> i64 !{} {
            let a: Array[i64, 3] = [1, 2, 3];
            a[i]
        }
        """
        self.assertEqual(diags(src), [])

    def test_index_assign_mutability(self):
        ok = """
        fn f() -> i64 !{} {
            let mut a: Array[i64, 3] = [1, 2, 3];
            a[2] = 35;
            a[2]
        }
        """
        self.assertEqual(diags(ok), [])
        bad = ok.replace("let mut a", "let a")
        self.assertIn("IMMUTABLE_ASSIGN", codes(bad))

    def test_for_over_array(self):
        src = """
        fn f() -> i64 !{} {
            let a: Array[i64, 3] = [1, 2, 3];
            let mut total: i64 = 0;
            for x in a {
                total = total + x;
            }
            total
        }
        """
        self.assertEqual(diags(src), [])

    def test_reshape_ok_and_mismatches(self):
        ok = """
        fn f() -> i64 !{IoWrite} {
            let a: Array[i64, 6] = [1, 2, 3, 4, 5, 6];
            let t: Tensor[i64, (2, 3)] = reshape[Tensor[i64, (2, 3)]](a);
            print(t[4]);
            0
        }
        """
        self.assertEqual(diags(ok), [])
        elem_bad = ok.replace("Tensor[i64, (2, 3)]](a)", "Tensor[f64, (2, 3)]](a)")
        ds = diags(elem_bad)
        self.assertTrue(any("NOVA-I012" in d.message for d in ds), ds)
        numel_bad = ok.replace("(2, 3)", "(2, 2)")
        ds = diags(numel_bad)
        self.assertTrue(any("NOVA-I006" in d.message for d in ds), ds)

    def test_reshape_checked_returns_result(self):
        src = """
        fn f(v: Vec<i64>) -> i64 !{} {
            match reshape_checked[Array[i64, 3]](v) {
                .Ok(a) => a[2],
                .Err(_) => -1,
            }
        }
        """
        self.assertEqual(diags(src), [])

    def test_str_index_rejected(self):
        src = 'fn f() -> i64 !{} { let s: str = "hi"; s[0] }'
        self.assertIn("TYPE_MISMATCH", codes(src))


class TestUnannotatedEffects(unittest.TestCase):
    def test_no_effect_set_is_unchecked(self):
        # `fn main() {}` with no `!{...}`: effects are inferred, not
        # enforced (effects=None); annotated `!{}` fns still enforce.
        self.assertEqual(diags("fn main() { print(1); }"), [])
        ds = diags("fn main() !{} { print(1); }")
        self.assertTrue(any(d.code == "MISSING_EFFECT" for d in ds), ds)


if __name__ == "__main__":
    unittest.main()

"""REPL skeleton tests: persistence perms, commit/rollback, grants.

Named coverage (per task): commit keeps bindings and drops the
checkpoint, rollback restores bindings only (effects not undone), and
a grant revocation survives rollback (grants are not snapshotted).

Run from <Nova>/:
    python3 -m unittest tests.test_repl -v
    python3 -m unittest discover -s tests -v
"""
import importlib.util
import json
import os
import stat
import sys
import tempfile
import unittest
import warnings
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "tools" / "repl.py"

_spec = importlib.util.spec_from_file_location("nova_repl", TOOL)
repl = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = repl  # dataclasses need the registered module
_spec.loader.exec_module(repl)

Session = repl.Session
GrantDenied = repl.GrantDenied
CheckpointError = repl.CheckpointError


def mode_of(path) -> int:
    return stat.S_IMODE(os.stat(path).st_mode)


class ReplCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="nova-repl-test-")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.sess_dir = self.root / "sess"
        self.data = self.root / "data"
        self.session = Session(self.sess_dir)

    def reopen(self):
        self.session.close()
        self.session = Session(self.sess_dir)
        return self.session


class TestPersistence(ReplCase):
    @unittest.skipUnless(os.name == "posix", "POSIX modes")
    def test_dir_0700_files_0600(self):
        s = self.session
        s.eval_line("let mut x = 41;")
        self.assertEqual(mode_of(s.dir), 0o700)
        self.assertEqual(mode_of(s.state_path), 0o600)
        for p in s.dir.iterdir():
            self.assertEqual(mode_of(p), 0o600, p)

    @unittest.skipUnless(os.name == "posix", "POSIX modes")
    def test_loose_existing_modes_are_tightened_on_reopen(self):
        s = self.session
        s.bind("x", 1)
        s.close()
        os.chmod(self.sess_dir, 0o755)
        os.chmod(s.state_path, 0o644)
        s2 = Session(self.sess_dir)
        self.assertEqual(mode_of(s2.dir), 0o700)
        self.assertEqual(mode_of(s2.state_path), 0o600)
        self.assertEqual(s2.bindings["x"], 1)

    def test_bindings_and_mutability_survive_reload(self):
        s = self.session
        s.eval_line("let mut x = 41;")
        s.eval_line("let y = 1;")
        s.eval_line("x = x + 1;")
        s2 = self.reopen()
        self.assertEqual(s2.bindings, {"x": 42, "y": 1})
        self.assertTrue(s2.is_mutable("x"))
        self.assertFalse(s2.is_mutable("y"))
        # immutability is still enforced after reload
        with self.assertRaises(Exception):
            s2.eval_line("y = 2;")

    def test_functions_survive_reload(self):
        s = self.session
        s.eval_line("fn twice(n: i64) -> i64 { return n * 2; }")
        s2 = self.reopen()
        self.assertEqual(s2.eval_line("twice(21)").value, 42)

    def test_corrupt_state_raises_not_wipes(self):
        s = self.session
        s.bind("x", 1)
        s.close()
        s.state_path.write_text("{ not json", encoding="utf-8")
        with self.assertRaises(ValueError):
            Session(self.sess_dir)


class TestCheckpointRollbackCommit(ReplCase):
    def test_commit_keeps_bindings_and_drops_checkpoint(self):
        s = self.session
        s.eval_line("let mut x = 1;")
        s.checkpoint("c1")
        s.eval_line("x = 2;")
        self.assertEqual(s.commit("c1"), "c1")
        self.assertEqual(s.bindings["x"], 2)
        self.assertEqual(s.checkpoints(), [])
        with self.assertRaises(CheckpointError):
            s.rollback("c1")
        # commit persisted: a fresh session sees 2 and no checkpoint
        s2 = self.reopen()
        self.assertEqual(s2.bindings["x"], 2)
        self.assertEqual(s2.checkpoints(), [])

    def test_commit_without_checkpoint_just_persists(self):
        s = self.session
        s.bind("x", 7)
        self.assertIsNone(s.commit())
        self.assertEqual(self.reopen().bindings["x"], 7)

    def test_rollback_restores_bindings_only_effects_not_undone(self):
        s = self.session
        s.grant_fs(self.data)
        s.eval_line("let mut x = 1;")
        s.checkpoint("before")
        s.eval_line("x = 99;")
        s.eval_line("let extra = 5;")
        s.eval_line('print("hello");')
        target = self.data / "out.txt"
        s.write_text(target, "kept")

        self.assertEqual(s.rollback("before"), "before")
        self.assertEqual(s.bindings, {"x": 1})  # extra gone, x restored
        # effects NOT undone: print survived, granted file survived
        self.assertEqual(s.world.lines, ["hello"])
        self.assertIn(("print", "hello"), s.effects)
        self.assertTrue(target.is_file())
        self.assertEqual(target.read_text(encoding="utf-8"), "kept")
        self.assertIn(("fs.write", str(target.resolve())), s.effects)

    def test_rollback_latest_and_repeatable_named(self):
        s = self.session
        s.eval_line("let mut x = 1;")
        s.checkpoint("a")
        s.eval_line("x = 2;")
        s.checkpoint("b")
        s.eval_line("x = 3;")
        self.assertEqual(s.rollback(), "b")          # latest
        self.assertEqual(s.bindings["x"], 2)
        self.assertEqual(s.rollback("a"), "a")       # named; b discarded
        self.assertEqual(s.checkpoints(), ["a"])
        self.assertEqual(s.bindings["x"], 1)
        s.eval_line("x = 50;")
        s.rollback("a")                              # repeatable
        self.assertEqual(s.bindings["x"], 1)

    def test_rollback_restores_functions(self):
        s = self.session
        s.eval_line("fn f() -> i64 { return 1; }")
        s.checkpoint("f1")
        s.eval_line("fn f() -> i64 { return 2; }")
        self.assertEqual(s.eval_line("f()").value, 2)
        s.rollback("f1")
        self.assertEqual(s.eval_line("f()").value, 1)

    def test_rollback_unknown_or_none_raises(self):
        s = self.session
        with self.assertRaises(CheckpointError):
            s.rollback()
        s.checkpoint("here")
        with self.assertRaises(CheckpointError):
            s.rollback("nope")
        with self.assertRaises(CheckpointError):
            s.commit("nope")

    def test_auto_labels_and_recheckpoint_replaces(self):
        s = self.session
        s.bind("x", 1, mutable=True)
        a = s.checkpoint()
        b = s.checkpoint()
        self.assertNotEqual(a, b)
        self.assertEqual(s.checkpoints(), [a, b])
        s.bind("x", 2)
        s.checkpoint(a)  # replaces old "a" snapshot, moves to top
        s.bind("x", 3)
        s.rollback(a)
        self.assertEqual(s.bindings["x"], 2)

    def test_checkpoints_survive_reload(self):
        s = self.session
        s.eval_line("let mut x = 1;")
        s.checkpoint("snap")
        s.eval_line("x = 2;")
        s2 = self.reopen()
        s2.rollback("snap")
        self.assertEqual(s2.bindings["x"], 1)


class TestGrants(ReplCase):
    def test_deny_by_default_read_and_write(self):
        s = self.session
        target = self.data / "f.txt"
        self.data.mkdir()
        existing = self.data / "existing.txt"
        existing.write_text("secret", encoding="utf-8")
        with self.assertRaises(GrantDenied):
            s.write_text(target, "nope")
        self.assertFalse(target.exists())  # denied write touched nothing
        with self.assertRaises(GrantDenied):
            s.read_text(existing)
        # GrantDenied is a PermissionError for generic handlers
        with self.assertRaises(PermissionError):
            s.read_text(existing)

    def test_prefix_is_path_aware_not_string_prefix(self):
        s = self.session
        s.grant_fs(self.data)
        s.write_text(self.data / "sub" / "f.txt", "ok")
        self.assertEqual((self.data / "sub" / "f.txt").read_text(encoding="utf-8"), "ok")
        sibling = self.root / "data2" / "f.txt"
        with self.assertRaises(GrantDenied):
            s.write_text(sibling, "no")
        with self.assertRaises(GrantDenied):
            s.write_text(self.data / ".." / "data2" / "f.txt", "no")  # .. escape
        self.assertFalse(sibling.exists())

    def test_read_only_and_write_only_grants(self):
        s = self.session
        self.data.mkdir()
        f = self.data / "f.txt"
        f.write_text("data", encoding="utf-8")
        s.grant_fs(self.data, read=True, write=False)
        self.assertEqual(s.read_text(f), "data")
        with self.assertRaises(GrantDenied):
            s.write_text(f, "x")
        s.revoke_fs(self.data)
        s.grant_fs(self.data, read=False, write=True)
        s.write_text(f, "new")
        with self.assertRaises(GrantDenied):
            s.read_text(f)

    def test_revoke_denies_again(self):
        s = self.session
        s.grant_fs(self.data)
        self.assertTrue(s.allows_fs(self.data / "f.txt", "write"))
        self.assertTrue(s.revoke_fs(self.data))
        self.assertFalse(s.allows_fs(self.data / "f.txt", "write"))
        with self.assertRaises(GrantDenied):
            s.write_text(self.data / "f.txt", "x")

    def test_revoke_survives_rollback(self):
        """Core property: grants are not bindings -- rollback must not
        resurrect a revoked grant."""
        s = self.session
        s.grant_fs(self.data)
        s.eval_line("let mut x = 1;")
        s.checkpoint("granted")
        s.revoke_fs(self.data)
        s.eval_line("x = 2;")
        s.rollback("granted")
        self.assertEqual(s.bindings["x"], 1)  # bindings did roll back
        self.assertFalse(s.allows_fs(self.data / "f.txt", "write"))
        with self.assertRaises(GrantDenied):
            s.write_text(self.data / "f.txt", "x")
        with self.assertRaises(GrantDenied):
            s.read_text(self.data / "f.txt")

    def test_grant_after_checkpoint_survives_rollback(self):
        """Symmetric: rollback doesn't undo grants in either direction."""
        s = self.session
        s.eval_line("let mut x = 1;")
        s.checkpoint("before-grant")
        s.grant_fs(self.data)
        s.eval_line("x = 2;")
        s.rollback("before-grant")
        self.assertEqual(s.bindings["x"], 1)
        s.write_text(self.data / "f.txt", "still granted")  # must not raise

    def test_revoke_survives_reload(self):
        s = self.session
        s.grant_fs(self.data)
        s.revoke_fs(self.data)
        s2 = self.reopen()
        self.assertFalse(s2.allows_fs(self.data / "f.txt", "read"))
        with self.assertRaises(GrantDenied):
            s2.write_text(self.data / "f.txt", "x")

    def test_grants_persist_across_reload(self):
        s = self.session
        s.grant_fs(self.data, read=True, write=False)
        s2 = self.reopen()
        self.assertTrue(s2.allows_fs(self.data / "f.txt", "read"))
        self.assertFalse(s2.allows_fs(self.data / "f.txt", "write"))


class TestReplEval(ReplCase):
    def test_expression_and_persistent_scope(self):
        s = self.session
        s.eval_line("let mut x = 2;")
        result = s.eval_line("x * 21")
        self.assertEqual(result.value, 42)
        s.eval_line("x = x + 1;")
        self.assertEqual(s.eval_line("x").value, 3)

    def test_print_effect_recorded(self):
        s = self.session
        result = s.eval_line('print("hi");')
        self.assertEqual(result.output, ["hi"])
        self.assertEqual(s.world.lines, ["hi"])
        s.eval_line("print(true);")
        self.assertEqual(s.world.lines, ["hi", "true"])

    def test_fn_define_call_and_redefine(self):
        s = self.session
        s.eval_line("fn add(a: i64, b: i64) -> i64 { return a + b; }")
        self.assertEqual(s.eval_line("add(19, 23)").value, 42)
        self.assertEqual(s.call("add", 1, 2), 3)

    def test_fn_sees_repl_globals(self):
        s = self.session
        s.eval_line("let mut base = 40;")
        s.eval_line("fn plus(n: i64) -> i64 { return base + n; }")
        self.assertEqual(s.eval_line("plus(2)").value, 42)

    def test_trap_keeps_prior_bindings_and_output(self):
        s = self.session
        with self.assertRaises(Exception) as cm:
            s.eval_line('let mut x = 1; print("before"); let y = 1 / 0;')
        self.assertEqual(getattr(cm.exception, "kind", None), "div0")
        self.assertEqual(s.bindings.get("x"), 1)
        self.assertNotIn("y", s.bindings)
        self.assertEqual(s.world.lines, ["before"])

    def test_write_file_builtin_gated_and_survives_rollback(self):
        s = self.session
        target = self.data / "via-builtin.txt"
        with self.assertRaises(GrantDenied):
            s.eval_line(f'write_file("{target}", "no");')
        self.assertFalse(target.exists())
        s.grant_fs(self.data)
        s.eval_line("let mut x = 1;")
        s.checkpoint("c")
        s.eval_line(f'write_file("{target}", "yes");')
        s.eval_line("x = 2;")
        s.rollback("c")
        self.assertEqual(s.bindings["x"], 1)
        self.assertEqual(target.read_text(encoding="utf-8"), "yes")  # effect kept
        self.assertEqual(s.eval_line(f'read_file("{target}")').value, "yes")

    def test_meta_commands(self):
        s = self.session
        s.eval_line("let mut x = 1;")
        s.eval_line(":checkpoint snap")
        s.eval_line("x = 2;")
        result = s.eval_line(":rollback snap")
        self.assertEqual(result.value, "snap")
        self.assertEqual(s.bindings["x"], 1)
        s.eval_line(f":grant {self.data}")
        self.assertTrue(s.allows_fs(self.data / "f", "write"))
        s.eval_line(f":revoke {self.data}")
        self.assertFalse(s.allows_fs(self.data / "f", "write"))
        s.eval_line(":checkpoint snap2")
        s.eval_line("x = 5;")
        s.eval_line(":commit snap2")
        self.assertEqual(s.bindings["x"], 5)
        self.assertNotIn("snap2", s.checkpoints())

    def test_interactive_loop_drives_and_quits(self):
        printed, errors = [], []
        lines = iter([
            "let mut x = 20;",
            "x + 22",
            'print("loop");',
            ":checkpoint done",
            "x = 0;",
            ":rollback done",
            ":quit",
        ])
        rc = repl.run_interactive(
            self.session,
            input_fn=lambda _prompt="": next(lines),
            print_fn=printed.append,
            err_fn=errors.append,
        )
        self.assertEqual(rc, 0)
        self.assertEqual(errors, [])
        self.assertIn("42", printed)
        self.assertIn("loop", printed)
        self.assertEqual(self.session.bindings["x"], 20)
        self.assertTrue(self.session.closed)


class TestTransientBindings(ReplCase):
    """Non-JSON bindings (ChanValue/HandleValue) are transient: usable
    live, excluded from persisted bindings on save (never crashing it),
    and reported unavailable on reload with other bindings intact."""

    def test_chan_binding_eval_save_reload_reports_unavailable(self):
        s = self.session
        s.eval_line("let mut keep = 41;")
        s.eval_line("let c = chan(capacity: 2);")  # auto-save must not crash
        self.assertIn("c", s.bindings)
        self.assertEqual(type(s.bindings["c"]).__name__, "ChanValue")
        self.assertIn("c", s.transient_bindings)
        s.save()  # explicit save must not crash either
        state = json.loads(s.state_path.read_text(encoding="utf-8"))
        self.assertNotIn("c", state["bindings"])
        self.assertEqual(state["bindings"]["keep"]["value"], 41)
        markers = {e["name"]: e for e in state["transient_bindings"]}
        self.assertEqual(markers["c"]["type"], "ChanValue")
        s.close()

        with self.assertWarns(UserWarning) as cm:
            s2 = Session(self.sess_dir)
        self.assertIn("transient", str(cm.warning))
        self.assertIn("c", str(cm.warning))
        self.assertEqual(s2.bindings, {"keep": 41})  # intact; c unavailable
        self.assertIn("c", s2.transient_bindings)
        self.assertIn("c", s2.unavailable_bindings)
        self.assertTrue(any("transient" in w and "c" in w
                            for w in s2.load_warnings))

        # :load reports the same warning in its output
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            loaded = s2.eval_line(":load")
        self.assertTrue(any("transient" in ln and "c" in ln
                            for ln in loaded.output))

        # the marker survives a re-save in the reloaded session
        s2.eval_line("let y = 2;")
        s2.close()
        with self.assertWarns(UserWarning):
            s3 = Session(self.sess_dir)
        self.assertEqual(s3.bindings, {"keep": 41, "y": 2})
        self.assertIn("c", s3.unavailable_bindings)

    def test_chan_identity_shared_across_alias_and_lines(self):
        s = self.session
        s.eval_line("let c = chan(capacity: 1);")
        s.eval_line("let d = c;")
        s.bind("c2", s.bindings["c"])  # programmatic transient bind
        s.eval_line("send(c2, 7);")
        self.assertEqual(s.eval_line("recv(c)").value, 7)

    def test_handle_binding_is_transient(self):
        s = self.session
        s.eval_line("let keep = 3;")
        s.eval_line("let h = scope { spawn { 1 } };")
        self.assertEqual(type(s.bindings["h"]).__name__, "HandleValue")
        s.save()
        s.close()
        with self.assertWarns(UserWarning) as cm:
            s2 = Session(self.sess_dir)
        self.assertIn("h", str(cm.warning))
        self.assertIn("HandleValue", str(cm.warning))
        self.assertEqual(s2.bindings, {"keep": 3})
        self.assertIn("h", s2.unavailable_bindings)

    def test_checkpoint_with_chan_survives_save_and_reload(self):
        s = self.session
        s.eval_line("let mut keep = 1;")
        s.eval_line("let c = chan(capacity: 1);")
        s.checkpoint("withchan")  # checkpoint's save must not crash
        s.eval_line("keep = 2;")
        self.assertEqual(s.rollback("withchan"), "withchan")
        self.assertEqual(s.bindings["keep"], 1)
        self.assertIn("c", s.bindings)  # same process: channel still live
        s.close()
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            s2 = Session(self.sess_dir)
            with self.assertWarns(UserWarning):
                s2.rollback("withchan")
        self.assertEqual(s2.bindings, {"keep": 1})
        self.assertNotIn("c", s2.bindings)
        self.assertIn("c", s2.unavailable_bindings)


if __name__ == "__main__":
    unittest.main()

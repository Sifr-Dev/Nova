"""lsp_server tests: direct unit checks + live JSON-RPC over stdio.

Run:  python3 -m unittest tests.test_lsp_server
  or: python3 -m unittest discover -s tests
"""
import importlib.util
import json
import os
import select
import subprocess
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "tools" / "lsp_server.py"
FMT_TOOL = ROOT / "tools" / "nova_fmt.py"

_spec = importlib.util.spec_from_file_location("lsp_server", TOOL)
lsp = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = lsp  # dataclasses need the registered module
_spec.loader.exec_module(lsp)

_fmt_spec = importlib.util.spec_from_file_location("nova_fmt", FMT_TOOL)
fmt = importlib.util.module_from_spec(_fmt_spec)
sys.modules[_fmt_spec.name] = fmt  # dataclasses need the registered module
_fmt_spec.loader.exec_module(fmt)

URI = "file:///nova-test.nova"
GOOD_DOC = (
    "fn add_one(x: i64) -> i64 {\n"
    "    x + 1\n"
    "}\n"
    "\n"
    "fn main() -> Result[Unit, str] !{IoWrite} {\n"
    "    let y = add_one(41)?;\n"
    "    print(y);\n"
    "    Ok(())\n"
    "}\n"
)
BAD_DOC = (
    "fn main() -> Result[Unit, str] !{IoWrite} {\n"
    "    let y = 41\n"
    "    print(y)\n"
    "    Ok(())\n"
    "}\n"
)
GOOD_FIXED = (
    "fn main() -> Result[Unit, str] !{IoWrite} {\n"
    "    let y = 41;\n"
    "    print(y);\n"
    "    Ok(())\n"
    "}\n"
)


class LspClient:
    """Minimal Content-Length framed JSON-RPC client (raw fd reads)."""

    def __init__(self):
        self.proc = subprocess.Popen(
            [sys.executable, str(TOOL)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL)
        self.buf = b""
        self.notifications: list[dict] = []
        self._next_id = 0

    # -- transport ------------------------------------------------------
    def _fill(self, timeout: float = 5.0) -> None:
        ready, _, _ = select.select(
            [self.proc.stdout.fileno()], [], [], timeout)
        if not ready:
            raise AssertionError(
                f"timed out waiting for server output; buf={self.buf!r}")
        chunk = os.read(self.proc.stdout.fileno(), 65536)
        if not chunk:
            raise AssertionError("server closed stdout unexpectedly")
        self.buf += chunk

    def read_message(self, timeout: float = 5.0) -> dict:
        deadline = time.monotonic() + timeout
        while b"\r\n\r\n" not in self.buf:
            self._fill(max(deadline - time.monotonic(), 0.01))
        header, rest = self.buf.split(b"\r\n\r\n", 1)
        length = None
        for line in header.decode("ascii", "replace").split("\r\n"):
            name, _, value = line.partition(":")
            if name.strip().lower() == "content-length":
                length = int(value.strip())
        assert length is not None, f"no Content-Length in {header!r}"
        while len(rest) < length:
            self._fill(max(deadline - time.monotonic(), 0.01))
            _, rest = self.buf.split(b"\r\n\r\n", 1)
        body, self.buf = rest[:length], rest[length:]
        return json.loads(body.decode("utf-8"))

    def send(self, obj: dict) -> None:
        body = json.dumps(obj).encode("utf-8")
        self.proc.stdin.write(
            b"Content-Length: %d\r\n\r\n" % len(body) + body)
        self.proc.stdin.flush()

    # -- helpers ---------------------------------------------------------
    def request(self, method: str, params: dict | None = None) -> dict:
        self._next_id += 1
        req_id = self._next_id
        self.send({"jsonrpc": "2.0", "id": req_id, "method": method,
                   "params": params or {}})
        while True:
            msg = self.read_message()
            if "method" in msg:
                self.notifications.append(msg)
            elif msg.get("id") == req_id:
                return msg

    def notify(self, method: str, params: dict | None = None) -> None:
        self.send({"jsonrpc": "2.0", "method": method,
                   "params": params or {}})

    def wait_notification(self, method: str) -> dict:
        for i, msg in enumerate(self.notifications):
            if msg.get("method") == method:
                return self.notifications.pop(i)
        while True:
            msg = self.read_message()
            if msg.get("method") == method:
                return msg
            if "method" in msg:
                self.notifications.append(msg)

    def initialize(self) -> dict:
        resp = self.request("initialize", {
            "processId": None, "rootUri": None, "capabilities": {}})
        self.notify("initialized", {})
        return resp

    def did_open(self, text: str, uri: str = URI) -> dict:
        self.notify("textDocument/didOpen", {"textDocument": {
            "uri": uri, "languageId": "nova", "version": 1, "text": text}})
        return self.wait_notification(
            "textDocument/publishDiagnostics")["params"]

    def did_change(self, text: str, uri: str = URI, version: int = 2):
        self.notify("textDocument/didChange", {
            "textDocument": {"uri": uri, "version": version},
            "contentChanges": [{"text": text}]})
        return self.wait_notification(
            "textDocument/publishDiagnostics")["params"]

    def close(self) -> int | None:
        if self.proc.poll() is None:
            try:
                self.notify("exit")
            except (BrokenPipeError, OSError):
                pass
            try:
                rc = self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                rc = self.proc.wait(timeout=5)
        else:
            rc = self.proc.poll()
        for stream in (self.proc.stdin, self.proc.stdout):
            try:
                stream.close()
            except (OSError, ValueError):
                pass
        return rc


class IntegrationBase(unittest.TestCase):
    def setUp(self):
        self.client = LspClient()
        self.addCleanup(lambda: self.client.close())

    def assert_ok(self, resp: dict):
        self.assertNotIn("error", resp, resp)
        return resp.get("result")


class TestProtocol(IntegrationBase):
    def test_initialize_capabilities(self):
        result = self.assert_ok(self.client.initialize())
        caps = result["capabilities"]
        self.assertTrue(caps["hoverProvider"])
        self.assertTrue(caps["definitionProvider"])
        self.assertTrue(caps["completionProvider"])
        self.assertTrue(caps["documentFormattingProvider"])
        self.assertEqual(caps["textDocumentSync"], 1)
        self.assertEqual(result["serverInfo"]["name"], "nova-lsp")

    def test_unknown_method_errors_and_server_survives(self):
        self.client.initialize()
        resp = self.client.request("textDocument/references", {})
        self.assertEqual(resp["error"]["code"], -32601)
        resp = self.client.request("shutdown", {})
        self.assertIn("result", resp)
        self.assertIsNone(resp["result"])

    def test_shutdown_then_exit_is_zero(self):
        self.client.initialize()
        self.assert_ok(self.client.request("shutdown", {}))
        self.client.notify("exit")
        self.assertEqual(self.client.proc.wait(timeout=5), 0)


class TestDocumentFeatures(IntegrationBase):
    def setUp(self):
        super().setUp()
        self.client.initialize()
        published = self.client.did_open(GOOD_DOC)
        self.assertEqual(published["diagnostics"], [])

    def _req(self, method, line, char, **extra):
        params = {"textDocument": {"uri": URI},
                  "position": {"line": line, "character": char}}
        params.update(extra)
        return self.assert_ok(self.client.request(method, params))

    def test_hover_on_declaration_use_and_keyword(self):
        hover = self._req("textDocument/hover", 5, 14)
        self.assertIn("add_one", hover["contents"]["value"])
        self.assertIn("fn add_one", hover["contents"]["value"])
        self.assertEqual(hover["range"]["start"],
                         {"line": 5, "character": 12})
        kw = self._req("textDocument/hover", 5, 5)
        self.assertIn("**let**", kw["contents"]["value"])
        builtin = self._req("textDocument/hover", 6, 6)
        self.assertIn("print", builtin["contents"]["value"])

    def test_hover_on_whitespace_is_null(self):
        self.assertIsNone(self._req("textDocument/hover", 5, 0))

    def test_definition_stub(self):
        loc = self._req("textDocument/definition", 5, 14)
        self.assertEqual(loc["uri"], URI)
        self.assertEqual(loc["range"]["start"],
                         {"line": 0, "character": 3})
        self.assertEqual(loc["range"]["end"],
                         {"line": 0, "character": 10})
        # builtin with no in-document declaration resolves to null
        self.assertIsNone(self._req("textDocument/definition", 6, 6))

    def test_completion_filtered_by_prefix(self):
        result = self._req("textDocument/completion", 5, 16)
        labels = [i["label"] for i in result["items"]]
        self.assertEqual(labels, ["add_one"])
        self.assertFalse(result["isIncomplete"])

    def test_completion_empty_prefix_offers_keywords_and_types(self):
        result = self._req("textDocument/completion", 6, 4)
        labels = {i["label"] for i in result["items"]}
        self.assertTrue({"fn", "let", "match", "i64", "Result",
                         "add_one", "y"} <= labels)


class TestDiagnosticsLive(IntegrationBase):
    def setUp(self):
        super().setUp()
        self.client.initialize()

    def test_missing_semicolon_published_then_cleared(self):
        published = self.client.did_open(BAD_DOC)
        diags = published["diagnostics"]
        self.assertEqual([d["range"]["start"]["line"] for d in diags],
                         [1, 2])
        self.assertTrue(
            all(d["code"] == "missing-semicolon" for d in diags))
        self.assertTrue(
            all(d["severity"] == 1 for d in diags))
        published = self.client.did_change(GOOD_FIXED)
        self.assertEqual(published["diagnostics"], [])


class TestFormattingLive(IntegrationBase):
    def setUp(self):
        super().setUp()
        self.client.initialize()

    def _format(self):
        resp = self.client.request("textDocument/formatting", {
            "textDocument": {"uri": URI},
            "options": {"tabSize": 4, "insertSpaces": True}})
        return self.assert_ok(resp)

    def test_formatting_canonical_then_idempotent(self):
        messy = ("fn main() -> Result[Unit, str] !{IoWrite} {\r\n"
                 "\tlet y = 41;\n        print(y);\nOk(())\n}\n")
        self.client.did_open(messy)
        edits = self._format()
        self.assertEqual(len(edits), 1)
        self.assertEqual(edits[0]["newText"], GOOD_FIXED)
        self.assertEqual(edits[0]["newText"], fmt.format_text(messy))
        self.assertNotIn("\r", edits[0]["newText"])
        self.client.did_change(edits[0]["newText"])
        self.assertEqual(self._format(), [])

    def test_formatting_matches_nova_fmt_import_sort_and_wrap(self):
        # Cases the old LSP heuristic got wrong: grouped import
        # sorting and wrapping an over-width line at operators.
        messy = (
            "use zeta::thing;\n"
            "use std::fs;\n"
            "use apple::pie;\n"
            "use std::env;\n"
            "fn main() {\n"
            "    let value = aaaaaaaaaaaaaaaaaaaa + bbbbbbbbbbbbbbbbbbbb"
            " + cccccccccccccccccccc + dddddddddddddddddddd + eeee;\n"
            "}\n")
        self.client.did_open(messy)
        edits = self._format()
        self.assertEqual(len(edits), 1)
        self.assertEqual(edits[0]["newText"], fmt.format_text(messy))
        self.client.did_change(edits[0]["newText"])
        self.assertEqual(self._format(), [])


class TestDiagnosticsUnit(unittest.TestCase):
    def test_missing_semicolon_lines(self):
        diags = lsp.compute_diagnostics(BAD_DOC)
        self.assertEqual([d["range"]["start"]["line"] for d in diags],
                         [1, 2])

    def test_tail_expression_before_close_is_exempt(self):
        diags = lsp.compute_diagnostics(GOOD_DOC)
        self.assertEqual(diags, [])

    def test_first10_examples_clean_and_canonical(self):
        files = sorted((ROOT / "examples" / "first10").glob("*.nova"))
        self.assertTrue(files)
        for path in files:
            text = path.read_text(encoding="utf-8")
            self.assertEqual(lsp.compute_diagnostics(text), [],
                             f"{path.name}: unexpected diagnostics")
            self.assertEqual(lsp.format_text(text), text,
                             f"{path.name}: not formatter fixed-point")
            self.assertEqual(lsp.format_text(text), fmt.format_text(text),
                             f"{path.name}: LSP/CLI formatter divergence")


class TestFormatterUnit(unittest.TestCase):
    # lsp.format_text delegates to tools/nova_fmt.format_text, so every
    # expectation below is the CLI formatter's output, byte for byte.

    def test_reindent_preserves_blank_lines(self):
        # nova_fmt preserves blank lines (it collapses none); the old
        # LSP heuristic collapsed runs to a single blank line.
        messy = "fn a() {\n\n\nx;\n}\n\n\nfn b() {\n}\n"
        expected = "fn a() {\n\n\n    x;\n}\n\n\nfn b() {\n}\n"
        self.assertEqual(lsp.format_text(messy), expected)
        self.assertEqual(lsp.format_text(messy), fmt.format_text(messy))

    def test_long_line_wrapped_within_100_and_idempotent(self):
        src = ("fn main() {\n"
               "    let value = some_function("
               "aaaaaaaaaaaaaaaaaaaa, bbbbbbbbbbbbbbbbbbbb, "
               "cccccccccccccccccccc, dddddddddddddddddddd);\n}\n")
        out = lsp.format_text(src)
        self.assertTrue(all(len(ln) <= 100 for ln in out.splitlines()))
        self.assertIn("dddddddddddddddddddd,)", out)
        self.assertEqual(out, fmt.format_text(src))
        self.assertEqual(lsp.format_text(out), out)

    def test_trailing_comma_rules(self):
        src = ("fn main() {\n"
               "    let y = foo(a,);\n"
               "    let z = foo(\n"
               "        aaaaaaaaaaaaaaaaaaaa,\n"
               "        bbbbbbbbbbbbbbbbbbbb\n"
               "    );\n}\n")
        out = lsp.format_text(src)
        self.assertIn("foo(a)", out)
        self.assertIn("bbbbbbbbbbbbbbbbbbbb,", out)
        self.assertEqual(out, fmt.format_text(src))
        self.assertEqual(lsp.format_text(out), out)

    def test_crlf_and_tabs_normalized(self):
        out = lsp.format_text("fn m() {\r\n\tlet y = 1;\r\n}\r\n")
        self.assertEqual(out, "fn m() {\n    let y = 1;\n}\n")
        self.assertEqual(out, fmt.format_text("fn m() {\r\n\tlet y = 1;\r\n}\r\n"))

    def test_delegates_to_nova_fmt_module(self):
        self.assertIsNotNone(lsp._nova_fmt_module)
        self.assertEqual(Path(lsp._nova_fmt_module.__file__).resolve(),
                         FMT_TOOL.resolve())
        self.assertTrue(callable(lsp._nova_fmt_module.format_text))

    def test_byte_identical_to_nova_fmt_on_divergent_cases(self):
        # Each case diverged under the old heuristic: no import sort,
        # no operator/dot wrap, no ';' fixes, no enum/match trailing
        # commas, and ',}' mangling on single-line enum decls.
        cases = {
            "imports_sorted_grouped": (
                "use zeta::thing;\nuse std::fs;\nuse apple::pie;\n"
                "use std::env;\nuse .local::x;\nuse crate::y;\n"
                "fn main() {\n}\n"),
            "imports_group_blank_lines": (
                "use std::env;\nuse std::fs;\nuse external::x;\n"
                "use .local::y;\n"),
            "operator_wrap_no_comma": (
                "fn main() {\n"
                "    let value = aaaaaaaaaaaaaaaaaaaa"
                " + bbbbbbbbbbbbbbbbbbbb + cccccccccccccccccccc"
                " + dddddddddddddddddddd + eeee;\n}\n"),
            "method_chain_dot_wrap": (
                "fn main() {\n"
                "    let value = objectaaaaaaaaaaaaaaaaaaaa"
                ".methodbbbbbbbbbbbbbbbbbbbb()"
                ".methodcccccccccccccccccccc()"
                ".methoddddddddddddddd();\n}\n"),
            "missing_semicolon_added": (
                "fn main() {\n    let y = 41\n    print(y);\n}\n"),
            "stray_semicolon_after_block_removed": (
                "fn main() {\n    if true {\n        foo();\n    };\n}\n"),
            "match_arm_trailing_comma": (
                "fn main() {\n    match x {\n        .A => 1,\n"
                "        .B => 2\n    }\n}\n"),
            "enum_multiline_trailing_comma": "enum E {\n    A,\n    B\n}\n",
            "enum_singleline_trailing_comma_removed": "enum E { A, B, }\n",
        }
        for name, src in cases.items():
            with self.subTest(name=name):
                self.assertEqual(lsp.format_text(src), fmt.format_text(src))
                self.assertEqual(lsp.format_text(src),
                                 fmt.format_text(fmt.format_text(src)))

    def test_import_sort_expected_output(self):
        src = ("use zeta::thing;\nuse std::fs;\nuse apple::pie;\n"
               "use std::env;\nuse .local::x;\nuse crate::y;\n")
        self.assertEqual(
            lsp.format_text(src),
            "use std::env;\nuse std::fs;\n\n"
            "use apple::pie;\nuse zeta::thing;\n\n"
            "use .local::x;\nuse crate::y;\n")

    def test_operator_wrap_expected_output(self):
        src = ("fn main() {\n"
               "    let value = aaaaaaaaaaaaaaaaaaaa"
               " + bbbbbbbbbbbbbbbbbbbb + cccccccccccccccccccc"
               " + dddddddddddddddddddd + eeee;\n}\n")
        self.assertEqual(
            lsp.format_text(src),
            "fn main() {\n"
            "    let value = aaaaaaaaaaaaaaaaaaaa"
            " + bbbbbbbbbbbbbbbbbbbb + cccccccccccccccccccc +\n"
            "        dddddddddddddddddddd + eeee;\n}\n")

    def test_fallback_when_nova_fmt_unavailable(self):
        saved = lsp._nova_fmt_module
        try:
            lsp._nova_fmt_module = None
            out = lsp.format_text("fn m() {\r\n\tlet y = 1;\r\n}\r\n")
            self.assertEqual(out, "fn m() {\n    let y = 1;\n}\n")
            # Fallback is the old heuristic: imports left unsorted,
            # unlike the delegated CLI formatter.
            unsorted = "use zeta::thing;\nuse std::fs;\n"
            self.assertEqual(lsp.format_text(unsorted), unsorted)
            self.assertNotEqual(lsp.format_text(unsorted),
                                fmt.format_text(unsorted))
        finally:
            lsp._nova_fmt_module = saved
        self.assertIsNone(lsp._load_nova_fmt(Path("/nonexistent/nova_fmt.py")))


if __name__ == "__main__":
    unittest.main()

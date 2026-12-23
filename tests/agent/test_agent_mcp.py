import base64
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from noetis.agent import browser_bridge, mcp_server, tools
from noetis.app import config
from noetis.engines import openai_api, opencode_cli
from noetis.library.library import Library
from noetis.library.store import SCHEMA, Workspace, empty_discussion, empty_reader, write_json_atomic


def _seed_paper(lib: Library, pid: str = "a1b2c3d4e5f6") -> Workspace:
    ws = Workspace(lib.root / pid)
    ws.root.mkdir(parents=True, exist_ok=True)
    paper = {
        "schema": SCHEMA,
        "meta": {"title_en": "Dual-Cascaded Test-Time Training", "authors": "Alice, Bob", "year": "2026"},
        "blocks": [],
        "glossary": [],
        "references": [],
        "translation": {"done_pages": [], "en_pages": [], "gaps_checked": True},
    }
    write_json_atomic(ws.paper_path, paper)
    write_json_atomic(ws.reader_path, empty_reader())
    write_json_atomic(ws.discussion_path, empty_discussion())
    write_json_atomic(ws.item_path, {"added": "2026-12-01T00:00:00Z", "tags": [], "status": "unread", "starred": False})
    (ws.root / "extract").mkdir(exist_ok=True)
    (ws.root / "extract" / "page-001.txt").write_text(
        "1. Introduction\nDual-Cascaded TTT separates demonstration intent from execution progress.", encoding="utf-8"
    )
    (ws.root / "extract" / "page-002.txt").write_text(
        "2. Method\nRetrieval-TTT preloads fast weights while Execution-TTT updates online.", encoding="utf-8"
    )
    return ws


class AgentMcpTests(unittest.TestCase):
    def tearDown(self):
        browser_bridge.clear()

    def test_browser_bridge_requires_loopback_url(self):
        with self.assertRaises(ValueError):
            browser_bridge.register("https://evil.example.com/action", "a" * 32)
        with self.assertRaises(ValueError):
            browser_bridge.register("http://127.0.0.1:4321/action", "short")
        browser_bridge.register("http://127.0.0.1:4321/action", "a" * 32)
        self.assertTrue(browser_bridge.is_available())

    def test_mcp_initialize_list_and_library_tools(self):
        with tempfile.TemporaryDirectory() as tmp:
            lib = Library(Path(tmp))
            ws = _seed_paper(lib)

            init = mcp_server.handle_message(lib, {
                "jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"protocolVersion": "2025-03-26"},
            })
            self.assertEqual(init["result"]["serverInfo"]["name"], "noetis-research")
            self.assertIsNone(mcp_server.handle_message(lib, {"jsonrpc": "2.0", "method": "notifications/initialized"}))

            # Without desktop browser registered, only library tools are listed.
            listed = mcp_server.handle_message(lib, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
            names = [t["name"] for t in listed["result"]["tools"]]
            self.assertIn("library_search", names)
            self.assertIn("research_save_note", names)
            self.assertNotIn("browser_state", names)

            # With browser registered, browser tools appear too.
            browser_bridge.register("http://127.0.0.1:5555/action", "b" * 32)
            listed2 = mcp_server.handle_message(lib, {"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
            names2 = [t["name"] for t in listed2["result"]["tools"]]
            self.assertIn("browser_state", names2)
            self.assertIn("browser_screenshot", names2)

            # Execute library_search + library_read_paper + research_save_note with live run events.
            events = []
            run_id = tools.start_run(events.append, default_paper_id=ws.id, max_steps=5)
            try:
                res_search = mcp_server.handle_message(lib, {
                    "jsonrpc": "2.0", "id": 4, "method": "tools/call",
                    "params": {"name": "library_search", "arguments": {"query": "Retrieval-TTT"}},
                }, run_id=run_id)
                self.assertFalse(res_search["result"]["isError"])
                data = json.loads(res_search["result"]["content"][0]["text"])
                self.assertEqual(data["papers"][0]["paper_id"], ws.id)

                res_read = mcp_server.handle_message(lib, {
                    "jsonrpc": "2.0", "id": 5, "method": "tools/call",
                    "params": {"name": "library_read_paper", "arguments": {"pages": [2]}},
                }, run_id=run_id)
                read_data = json.loads(res_read["result"]["content"][0]["text"])
                self.assertEqual(read_data["pages"][0]["page"], 2)
                self.assertIn("Execution-TTT", read_data["pages"][0]["text"])

                res_note = mcp_server.handle_message(lib, {
                    "jsonrpc": "2.0", "id": 6, "method": "tools/call",
                    "params": {"name": "research_save_note", "arguments": {"markdown": "## Summary\n- Key finding"}},
                }, run_id=run_id)
                self.assertFalse(res_note["result"]["isError"])
                saved_note = (ws.load("reader") or {}).get("paper_note", {}).get("body", "")
                self.assertIn("Key finding", saved_note)
            finally:
                tools.end_run(run_id)

            self.assertTrue(any(e["tool"]["name"] == "library_search" and e["tool"]["status"] == "done" for e in events))
            self.assertTrue(any(e["tool"]["name"] == "research_save_note" and e["tool"]["status"] == "done" for e in events))

    def test_browser_screenshot_saves_png_and_returns_image_block(self):
        with tempfile.TemporaryDirectory() as tmp:
            lib = Library(Path(tmp) / "lib")
            lib.root.mkdir(parents=True, exist_ok=True)
            fake_png = base64.b64encode(b"\x89PNG\r\n\x1a\nfake").decode("ascii")
            with mock.patch.object(config, "HOME", Path(tmp) / "home"), \
                 mock.patch.object(browser_bridge, "call", return_value={
                     "mime_type": "image/png", "data_base64": fake_png,
                     "width": 800, "height": 600, "url": "https://arxiv.org", "title": "arXiv",
                 }):
                outcome = tools.execute(lib, "browser_screenshot", {})
                self.assertFalse(outcome["isError"])
                self.assertEqual(outcome["content"][1]["type"], "image")
                self.assertTrue(Path(outcome["image_path"]).is_file())

    def test_opencode_mcp_config_and_loopback_no_proxy(self):
        mcp = {"url": "http://127.0.0.1:8765/mcp", "headers": {"X-Token": "tok", "X-Noetis-Run": "r1"}}
        cfg = opencode_cli.agent_config(mcp)
        self.assertEqual(cfg["mcp"]["servers"]["noetis-research"]["type"], "remote")
        self.assertEqual(cfg["mcp"]["servers"]["noetis-research"]["url"], "http://127.0.0.1:8765/mcp")
        env = opencode_cli.environment(chat=True, mcp=mcp)
        self.assertIn("127.0.0.1", env["NO_PROXY"])
        self.assertIn("localhost", env["no_proxy"])
        perms = json.loads(env["OPENCODE_PERMISSION"])
        self.assertEqual(perms["bash"], "deny")
        self.assertEqual(perms["write"], "deny")
        self.assertEqual(perms["browser_state"], "allow")
        self.assertEqual(perms["library_search"], "allow")

    def test_openai_stream_with_tools_executes_tool_call_and_returns_final_answer(self):
        round1 = (
            b'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"call_1","type":"function","function":{"name":"library_search","arguments":"{\\"query\\":\\"TTT\\"}"}}]},"finish_reason":null}]}\n\n'
            b'data: {"choices":[{"delta":{},"finish_reason":"tool_calls"}]}\n\n'
            b'data: [DONE]\n\n'
        )
        round2 = (
            b'data: {"choices":[{"delta":{"content":"Found "},"finish_reason":null}]}\n\n'
            b'data: {"choices":[{"delta":{"content":"1 paper."},"finish_reason":"stop"}]}\n\n'
            b'data: [DONE]\n\n'
        )

        class _Resp:
            def __init__(self, raw):
                self._buf = io.BytesIO(raw)

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def __iter__(self):
                return iter(self._buf)

        calls = []
        responses = [_Resp(round1), _Resp(round2)]

        def fake_open(_o, _body, _cancel):
            return responses.pop(0)

        def fake_exec(name, args):
            calls.append((name, args))
            return {"isError": False, "text": '{"papers":[{"paper_id":"p1"}]}'}

        with mock.patch.object(openai_api, "_open_stream", side_effect=fake_open):
            out = "".join(openai_api.stream_with_tools(
                {"model": "gpt-test", "base_url": "https://api.example/v1", "api_key": "k"},
                [{"role": "user", "content": "Search TTT"}],
                tools.openai_tool_specs(include_browser=False),
                fake_exec,
            ))
        self.assertEqual(out, "Found 1 paper.")
        self.assertEqual(calls, [("library_search", {"query": "TTT"})])


if __name__ == "__main__":
    unittest.main()

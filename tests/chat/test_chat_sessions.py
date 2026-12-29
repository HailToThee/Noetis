"""统一会话编排：纯净追问、隔离 cwd、OpenAI 多轮缓存与 Responses 续聊。"""
import base64
import contextlib
import json
import tempfile
import threading
import types
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from noetis.chat import chat, chat_sessions, chat_store
from noetis.engines import chat_tools, engines, openai_api
from noetis.library.store import Workspace, write_json_atomic
from noetis.server.server import Handler

SEEN = []
RESPONSES = {"mode": "normal", "next": 1}


class FakeOpenAI(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, obj, ctype="application/json"):
        data = obj if isinstance(obj, bytes) else json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _sse(self, events):
        data = b"".join(b"data: " + json.dumps(e).encode() + b"\n\n" for e in events)
        self._send(200, data, "text/event-stream")

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        SEEN.append((self.path, body))
        if self.path.endswith("/chat/completions"):
            self._sse([{"choices": [{"delta": {"content": "聊天答"}, "finish_reason": "stop"}]}])
            return
        if RESPONSES["mode"] == "reject_prev" and body.get("previous_response_id"):
            self._send(404, {"error": {"message": "previous_response_id expired"}})
            return
        if RESPONSES["mode"] == "reject_store" and body.get("store"):
            self._send(400, {"error": {"message": "store not supported"}})
            return
        rid = f"resp_{RESPONSES['next']}"
        if body.get("previous_response_id"):
            rid = body["previous_response_id"].replace("resp_", "resp_next_", 1)
        else:
            RESPONSES["next"] += 1
        self._sse([
            {"type": "response.created", "response": {"id": rid}},
            {"type": "response.output_text.delta", "delta": "响应答"},
            {"type": "response.completed", "response": {"id": rid, "status": "completed",
                                                        "usage": {"input_tokens": 1, "output_tokens": 1}}},
        ])


class HandlerBase:
    def make_server(self, ws):
        class TestHandler(Handler):
            app = types.SimpleNamespace(
                token="test-token",
                lib=types.SimpleNamespace(ws=lambda pid: ws),
                location=types.SimpleNamespace(status="idle", request=lambda *a: contextlib.nullcontext()),
            )

            def log_message(self, *args):
                pass

        srv = ThreadingHTTPServer(("127.0.0.1", 0), TestHandler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        self.url = f"http://127.0.0.1:{srv.server_port}/api/p/test/chat"

    def post(self, body):
        req = urllib.request.Request(self.url, json.dumps(body).encode(),
                                     {"Content-Type": "application/json", "X-Token": "test-token"})
        with urllib.request.urlopen(req, timeout=10) as res:
            return [json.loads(line) for line in res.read().decode().splitlines()]


def make_long_pdf_ws(root: Path) -> Workspace:
    ws = Workspace(root)
    write_json_atomic(ws.paper_path, {"meta": {"title_en": "Long PDF"}, "blocks": []})
    write_json_atomic(ws.root / "reader.json", {})
    extract = ws.root / "extract"
    extract.mkdir(parents=True, exist_ok=True)
    pages = {
        1: "1. Introduction\n" + "intro filler " * 520,
        2: "2. Method\n" + "method filler " * 520,
        3: "3. Experiments\nchapter-three-unique " + "chapter filler " * 520,
        4: "4. Conclusion\n" + "conclusion filler " * 520,
    }
    for number, text in pages.items():
        (extract / f"page-{number:03d}.txt").write_text(text, encoding="utf-8")
    return ws


class PureFollowupTest(unittest.TestCase):
    def test_all_engines_followup_sends_clean_question_unless_explicit_focus_or_marks(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_json_atomic(root / "paper.json", {
                "meta": {"title_en": "Paper"},
                "blocks": [
                    {"id": "a", "type": "para", "page": 1, "en": "Alpha body " + "long " * 100},
                    {"id": "b", "type": "para", "page": 2, "en": "Beta body"},
                ],
            })
            write_json_atomic(root / "reader.json", {"notes": {
                "n": {"anchor": "b", "quote": "Beta quote", "color": "pink", "kind": "highlight"},
            }})
            ws = Workspace(root)
            for engine in ("opencode", "claude", "codex", "openai"):
                with self.subTest(engine=engine):
                    clean = chat.prompt(ws, [{"role": "user", "content": "继续解释"}], None, "", engine,
                                        followup=True, page=2)
                    self.assertEqual(clean, "读者现在问：继续解释")
                    self.assertNotIn("读者当前正在看", clean)
                    self.assertNotIn("Alpha body", clean)
                    quoted = chat.prompt(ws, [{"role": "user", "content": "这是什么"}], "b", "Beta quote", engine, followup=True)
                    self.assertIn("Beta quote", quoted)
                    self.assertIn("Beta body", quoted)
                    marks = chat.prompt(ws, [{"role": "user", "content": "我标红的说了什么"}], None, "", engine, followup=True)
                    self.assertIn("Beta quote", marks)

    def test_followup_with_a_long_foreign_quote_stays_clean(self):
        """第 5 轮那种“短中文提问 + 大段英文引文”：追问只带引用和问题，不重复语言规则。"""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_json_atomic(root / "paper.json", {
                "meta": {"title_en": "Paper"},
                "blocks": [{"id": "a", "type": "para", "page": 1, "en": "Alpha body"}],
            })
            write_json_atomic(root / "reader.json", {"notes": {}})
            ws = Workspace(root)
            quoted = chat.prompt(ws, [{"role": "user", "content": "这是什么意思"}], "a",
                                 "The model converges in three steps.", "opencode", followup=True)
            self.assertIn("The model converges in three steps.", quoted)
            self.assertIn("读者现在问：这是什么意思", quoted)
            self.assertNotIn("优先跟着读者当前提问", quoted)
            self.assertNotIn("用中文", quoted)
            self.assertNotIn("用英文", quoted)


class OpenAIChatHandlerTest(HandlerBase, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.api = ThreadingHTTPServer(("127.0.0.1", 0), FakeOpenAI)
        threading.Thread(target=cls.api.serve_forever, daemon=True).start()
        cls.api_base = f"http://127.0.0.1:{cls.api.server_address[1]}/v1"

    @classmethod
    def tearDownClass(cls):
        cls.api.shutdown()
        cls.api.server_close()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        SEEN.clear()
        RESPONSES.update(mode="normal", next=1)
        self.ws = Workspace(Path(self.tmp.name))
        write_json_atomic(self.ws.paper_path, {"meta": {"title_en": "OpenAI Test"}, "blocks": [
            {"id": "p1", "type": "para", "page": 1, "role": "abstract", "en": "Abstract", "zh": "摘要"},
            {"id": "p2", "type": "para", "page": 2, "en": "Body fact", "zh": "正文"},
        ]})
        write_json_atomic(self.ws.root / "reader.json", {})
        self.make_server(self.ws)

    def chat_model(self, model="m1", base=None):
        base = base or self.api_base
        ecfg = {"engine": "openai", "openai": {"base_url": base, "model": model, "api": "chat", "api_key": "k"}}
        m = {"id": model, "name": model, "engine": "openai", "model": model}
        return ecfg, m

    def responses_model(self, model="m1", base=None):
        base = base or self.api_base
        ecfg = {"engine": "openai", "openai": {"base_url": base, "model": model, "api": "responses", "api_key": "k"}}
        m = {"id": model, "name": model, "engine": "openai", "model": model}
        return ecfg, m

    def test_chat_completions_system_prefix_is_byte_identical_and_history_is_standard(self):
        ecfg, m = self.chat_model()
        with patch("noetis.server.server.config.load", return_value={}), \
                patch("noetis.server.server.chat_models.engine_cfg", return_value=(ecfg, m)):
            e1 = self.post({"text": "第一问"})
            tid = e1[0]["thread"]
            e2 = self.post({"text": "第二问", "thread": tid, "page": 9})
        self.assertEqual("".join(x.get("t", "") for x in e1), "聊天答")
        self.assertEqual(SEEN[0][0], "/v1/chat/completions")
        body1, body2 = SEEN[0][1], SEEN[1][1]
        self.assertEqual([x["role"] for x in body1["messages"]], ["system", "user"])
        self.assertEqual([x["role"] for x in body2["messages"]], ["system", "user", "assistant", "user"])
        self.assertEqual(body1["messages"][0]["content"], body2["messages"][0]["content"])
        self.assertEqual(body2["messages"][-1]["content"], "第二问")
        serialized = json.dumps(body2["messages"], ensure_ascii=False)
        self.assertNotIn("读者当前正在看", serialized)
        self.assertNotIn("读者：", serialized)

    def test_responses_state_and_model_switch_do_not_reuse_stale_previous_id(self):
        ecfg, m = self.responses_model("m1")
        with patch("noetis.server.server.config.load", return_value={}), \
                patch("noetis.server.server.chat_models.engine_cfg", return_value=(ecfg, m)):
            e1 = self.post({"text": "R1"})
            tid = e1[0]["thread"]
            saved = chat_store.get(self.ws, tid)
            first_id = saved["engine_sessions"]["openai_responses"]
            self.assertTrue(first_id.startswith("resp_"))
            e2 = self.post({"text": "R2", "thread": tid})
        first, second = SEEN[0][1], SEEN[1][1]
        self.assertIs(first["store"], True)
        self.assertNotIn("previous_response_id", first)
        self.assertIn("instructions", first)
        self.assertEqual(second["previous_response_id"], first_id)
        self.assertIs(second["store"], True)
        self.assertEqual(len(second["input"]), 1)
        self.assertEqual(second["input"][0]["content"][0]["text"], "R2")

        # 切换模型（或 base_url）后指纹变化：不复用旧 response id。
        ecfg2, m2 = self.responses_model("m2")
        with patch("noetis.server.server.config.load", return_value={}), \
                patch("noetis.server.server.chat_models.engine_cfg", return_value=(ecfg2, m2)):
            self.post({"text": "R3", "thread": tid})
        third = SEEN[2][1]
        self.assertNotIn("previous_response_id", third)
        self.assertIs(third["store"], True)
        saved = chat_store.get(self.ws, tid)
        self.assertTrue(saved["engine_sessions"]["openai_responses"].startswith("resp_"))
        self.assertIn("m2", saved["engine_session_meta"]["openai_responses"]["fingerprint"])

    def test_responses_previous_id_rejection_falls_back_and_clears_stale_id(self):
        ecfg, m = self.responses_model()
        with patch("noetis.server.server.config.load", return_value={}), \
                patch("noetis.server.server.chat_models.engine_cfg", return_value=(ecfg, m)):
            e1 = self.post({"text": "R1"})
            tid = e1[0]["thread"]
            RESPONSES["mode"] = "reject_prev"
            SEEN.clear()
            e2 = self.post({"text": "R2", "thread": tid})
        self.assertEqual("".join(x.get("t", "") for x in e2), "响应答")
        self.assertGreaterEqual(len(SEEN), 2)
        rejected = SEEN[0][1]
        fallback = SEEN[1][1]
        self.assertIn("previous_response_id", rejected)
        self.assertNotIn("previous_response_id", fallback)
        self.assertIs(fallback["store"], False)
        self.assertEqual([x["role"] for x in fallback["input"]], ["user", "assistant", "user"])
        saved = chat_store.get(self.ws, tid)
        self.assertNotIn("openai_responses", saved.get("engine_sessions") or {})
        # 下一轮不再携带失效的 previous_response_id。
        RESPONSES["mode"] = "normal"
        SEEN.clear()
        with patch("noetis.server.server.config.load", return_value={}), \
                patch("noetis.server.server.chat_models.engine_cfg", return_value=(ecfg, m)):
            self.post({"text": "R3", "thread": tid})
        self.assertNotIn("previous_response_id", SEEN[0][1])

    def test_chat_completions_long_pdf_keeps_pages_across_turns_and_history_documents(self):
        with tempfile.TemporaryDirectory() as directory:
            pdf_ws = make_long_pdf_ws(Path(directory))
            self.make_server(pdf_ws)
            ecfg, m = self.chat_model()
            doc_text = "DOCUMENT_SECRET_2026"
            documents = [{"name": "notes.txt", "data": base64.b64encode(doc_text.encode()).decode()}]
            with patch("noetis.server.server.config.load", return_value={}), \
                    patch("noetis.server.server.chat_models.engine_cfg", return_value=(ecfg, m)):
                e1 = self.post({"text": "讲一下第三章", "documents": documents})
                tid = e1[0]["thread"]
                self.post({"text": "第三章里的实验细节是什么？", "thread": tid})
        body1, body2 = SEEN[0][1], SEEN[1][1]
        self.assertIn("chapter-three-unique", body1["messages"][-1]["content"])
        # Chat Completions 是无状态多轮：seen_pages 不能导致第 2 轮丢页。
        self.assertIn("chapter-three-unique", body2["messages"][-1]["content"])
        self.assertEqual(body1["messages"][0]["content"], body2["messages"][0]["content"])
        # 第 1 轮上传的文档在第 2 轮历史里仍然保留。
        self.assertEqual(body2["messages"][1]["role"], "user")
        self.assertIn(doc_text, body2["messages"][1]["content"])

    def test_responses_fallback_full_body_reinjects_long_pdf_pages_skipped_by_incremental_turn(self):
        with tempfile.TemporaryDirectory() as directory:
            pdf_ws = make_long_pdf_ws(Path(directory))
            self.make_server(pdf_ws)
            ecfg, m = self.responses_model()
            with patch("noetis.server.server.config.load", return_value={}), \
                    patch("noetis.server.server.chat_models.engine_cfg", return_value=(ecfg, m)):
                e1 = self.post({"text": "讲一下第三章"})
                tid = e1[0]["thread"]
                RESPONSES["mode"] = "reject_prev"
                SEEN.clear()
                self.post({"text": "第三章里的实验细节是什么？", "thread": tid})
        self.assertGreaterEqual(len(SEEN), 2)
        rejected, fallback = SEEN[0][1], SEEN[1][1]
        self.assertIn("previous_response_id", rejected)
        self.assertNotIn("previous_response_id", fallback)
        self.assertIs(fallback["store"], False)
        last_user = fallback["input"][-1]
        self.assertEqual(last_user["role"], "user")
        self.assertIn("chapter-three-unique", json.dumps(last_user, ensure_ascii=False))

    def test_openai_selection_scope_excludes_full_paper_and_rejects_invalid_scope(self):
        messages = [{"role": "user", "content": "解释这句"}]
        selected = chat.openai_messages(
            self.ws, messages, anchor="p2", quote="", engine="openai", context_scope="selection",
        )
        system = selected[0]["content"]
        self.assertIn("本轮参考引用段落及相邻内容。其余正文未附入。", system)
        self.assertNotIn("Body fact", system)
        with self.assertRaisesRegex(ValueError, "Invalid paper context scope"):
            chat.openai_messages(self.ws, messages, None, "", "openai", context_scope="invalid")
        # selection 模式下，用户点名页码也不自动追加额外页面。
        with tempfile.TemporaryDirectory() as directory:
            pdf_ws = make_long_pdf_ws(Path(directory))
            selected_pdf = chat.openai_messages(
                pdf_ws, [{"role": "user", "content": "第 3 页讲什么"}],
                anchor="head", quote="some quote", engine="openai", context_scope="selection",
            )
            self.assertNotIn("chapter-three-unique", selected_pdf[0]["content"])
            self.assertNotIn("本轮新命中的页面原文", selected_pdf[-1]["content"])

    def test_fresh_prompt_receives_research_prompt_and_claude_image_note(self):
        cancel = threading.Event()
        with tempfile.TemporaryDirectory() as directory:
            image = Path(directory) / "shot.png"
            image.write_bytes(b"png")
            ecfg = {"engine": "claude", "claude": {"_fresh_prompt": "FULL_FRESH"}}
            captured = {}

            def fake_claude(c, text, cwd, cancel_event, on_model=None, meter=None):
                captured["config"] = dict(c)
                captured["text"] = text
                return iter(["ok"])

            with patch.object(chat.netcheck, "problem", return_value=None), \
                    patch.object(chat, "_stream_claude", side_effect=fake_claude):
                self.assertEqual("".join(chat.stream(ecfg, "问题", Path(directory), cancel, images=[image])), "ok")
            self.assertIn(str(image), captured["text"])
            self.assertIn(chat_tools.RESEARCH_PROMPT, captured["text"])
            self.assertTrue(captured["config"]["_fresh_prompt"].startswith("FULL_FRESH"))
            self.assertIn(str(image), captured["config"]["_fresh_prompt"])
            self.assertIn(chat_tools.RESEARCH_PROMPT, captured["config"]["_fresh_prompt"])

            codex_cfg = {"engine": "codex", "codex": {"_fresh_prompt": "FULL_FRESH"}}
            seen = {}

            def fake_run(options, text, cwd, images=None, cancel=None, meter=None):
                seen["options"] = options
                seen["text"] = text
                return "ok"

            with patch.object(chat.netcheck, "problem", return_value=None), \
                    patch.object(engines, "run", side_effect=fake_run):
                self.assertEqual(list(chat.stream(codex_cfg, "问题", Path(directory), cancel)), ["ok"])
            self.assertIn(chat_tools.CODEX_RESEARCH_PROMPT, seen["text"])
            self.assertIn(chat_tools.CODEX_RESEARCH_PROMPT, seen["options"]["codex"]["_fresh_prompt"])

    def test_cli_sessions_use_isolated_synced_workdirs_and_independent_engine_keys(self):
        self.ws.update("paper", lambda p: p.update(blocks=[]))
        (self.ws.root / "extract").mkdir()
        (self.ws.root / "extract" / "page-001.txt").write_text("page one", encoding="utf-8")
        (self.ws.root / "extract" / "page-001.chars.json").write_text("[]", encoding="utf-8")
        calls = []

        def fake_stream(ecfg, prompt_text, cwd, cancel, on_model, meter, **kwargs):
            calls.append((ecfg, prompt_text, cwd))
            engine = ecfg["engine"]
            if engine == "codex":
                sink = ecfg["codex"].get("_session_sink")
                if isinstance(sink, list):
                    sink.append("thr_new")
            yield "回答"

        home = Path(self.tmp.name) / "home"
        ecfg_c = {"engine": "claude", "claude": {"model": "opus"}}
        m_c = {"id": "c", "name": "C", "engine": "claude", "model": "opus"}
        ecfg_x = {"engine": "codex", "codex": {"model": ""}}
        m_x = {"id": "x", "name": "X", "engine": "codex", "model": ""}
        with patch("noetis.server.server.config.load", return_value={}), \
                patch.object(chat_sessions.config, "HOME", home), \
                patch.object(engines, "claude_path", return_value="claude"), \
                patch.object(engines, "claude_supports_session", return_value=True), \
                patch.object(engines, "codex_path", return_value="codex"), \
                patch.object(engines, "codex_supports_session", return_value=True), \
                patch("noetis.server.server.chat.stream", side_effect=fake_stream):
            with patch("noetis.server.server.chat_models.engine_cfg", return_value=(ecfg_c, m_c)):
                e1 = self.post({"text": "C1"})
                tid = e1[0]["thread"]
                e2 = self.post({"text": "C2", "thread": tid})
            with patch("noetis.server.server.chat_models.engine_cfg", return_value=(ecfg_x, m_x)):
                self.post({"text": "X1", "thread": tid})
        claude_work = home / "claude" / self.ws.id
        codex_work = home / "codex" / self.ws.id
        self.assertEqual((claude_work / "extract" / "page-001.txt").read_text(encoding="utf-8"), "page one")
        self.assertFalse((claude_work / "extract" / "page-001.chars.json").exists())
        self.assertEqual((codex_work / "extract" / "page-001.txt").read_text(encoding="utf-8"), "page one")
        self.assertFalse((codex_work / "extract" / "page-001.chars.json").exists())
        c1_ecfg, _, c1_cwd = calls[0]
        c2_ecfg, c2_prompt, c2_cwd = calls[1]
        x_ecfg, _, x_cwd = calls[2]
        self.assertEqual(c1_cwd, claude_work)
        self.assertEqual(c2_cwd, claude_work)
        self.assertEqual(x_cwd, codex_work)
        self.assertTrue(c1_ecfg["claude"]["_fresh_session"])
        self.assertTrue(c1_ecfg["claude"]["_session"])
        self.assertFalse(c2_ecfg["claude"]["_fresh_session"])
        self.assertEqual(c1_ecfg["claude"]["_session"], c2_ecfg["claude"]["_session"])
        self.assertEqual(c2_prompt, "读者现在问：C2")
        self.assertIn("_fresh_prompt", c2_ecfg["claude"])
        self.assertTrue(x_ecfg["codex"]["_fresh_session"])
        saved = chat_store.get(self.ws, tid)
        self.assertEqual(saved["engine_sessions"]["claude"], c1_ecfg["claude"]["_session"])
        self.assertEqual(saved["engine_sessions"]["codex"], "thr_new")


if __name__ == "__main__":
    unittest.main()

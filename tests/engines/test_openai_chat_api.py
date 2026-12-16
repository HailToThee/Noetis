"""OpenAI 兼容接口结构化多轮：Chat messages[]、system 降级、Responses 续聊与回退。"""
import io
import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from noetis.engines import openai_api
from noetis.engines.engines import EngineError

SEEN = []
MODE = {"value": ""}


class FakeAPI(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, data, ctype="application/json"):
        if not isinstance(data, bytes):
            data = json.dumps(data).encode()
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
            msgs = body.get("messages") or []
            if MODE["value"] == "reject_system" and any(m.get("role") == "system" for m in msgs):
                self._send(400, {"error": {"message": "system role is not supported by this model"}})
                return
            self._sse([
                {"choices": [{"delta": {"content": "聊天回答"}, "finish_reason": "stop"}]},
            ])
            return
        if body.get("previous_response_id") == "resp_bad":
            self._send(404, {"error": {"message": "previous_response_id not found"}})
            return
        if MODE["value"] == "reject_store" and body.get("store"):
            self._send(400, {"error": {"message": "store is not supported"}})
            return
        rid = "resp_1" if not body.get("previous_response_id") else "resp_2"
        self._sse([
            {"type": "response.created", "response": {"id": rid}},
            {"type": "response.output_text.delta", "delta": "回答"},
            {"type": "response.completed", "response": {"id": rid, "status": "completed",
                                                        "usage": {"input_tokens": 3, "output_tokens": 2}}},
        ])


class OpenAIChatApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeAPI)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.srv.server_address[1]}/v1"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def setUp(self):
        SEEN.clear()
        MODE["value"] = ""

    def chat_options(self):
        return {"base_url": self.base, "model": "m", "api": "chat", "api_key": "k"}

    def responses_options(self):
        return {"base_url": self.base, "model": "m", "api": "responses", "api_key": "k"}

    def test_chat_stream_sends_standard_messages_and_degrades_unsupported_system_role(self):
        messages = [
            {"role": "system", "content": "稳定系统前缀"},
            {"role": "user", "content": "第一问"},
            {"role": "assistant", "content": "第一答"},
            {"role": "user", "content": "第二问"},
        ]
        out = "".join(openai_api.stream(self.chat_options(), "", threading.Event(), messages=messages))
        self.assertEqual(out, "聊天回答")
        body = SEEN[-1][1]
        self.assertEqual([m["role"] for m in body["messages"]], ["system", "user", "assistant", "user"])
        self.assertEqual(body["messages"][0]["content"], "稳定系统前缀")
        self.assertEqual(body["messages"][-1]["content"], "第二问")
        self.assertEqual(body["stream"], True)
        self.assertNotIn("store", body)

        SEEN.clear()
        MODE["value"] = "reject_system"
        out = "".join(openai_api.stream(self.chat_options(), "", threading.Event(), messages=messages))
        self.assertEqual(out, "聊天回答")
        self.assertEqual(len(SEEN), 2)
        retried = SEEN[1][1]["messages"]
        self.assertNotIn("system", [m["role"] for m in retried])
        self.assertTrue(retried[0]["content"].startswith("稳定系统前缀\n\n第一问"))

    def test_chat_history_images_stay_in_original_user_turn(self):
        with tempfile.TemporaryDirectory() as directory:
            image = Path(directory) / "page.png"
            image.write_bytes(b"not-a-real-png-but-bytes")
            messages = [
                {"role": "system", "content": "sys"},
                {"role": "user", "content": "看图", "images": [image]},
                {"role": "assistant", "content": "看到了"},
                {"role": "user", "content": "继续"},
            ]
            out = "".join(openai_api.stream(self.chat_options(), "", threading.Event(), messages=messages))
            self.assertEqual(out, "聊天回答")
            sent = SEEN[-1][1]["messages"]
            first_user = sent[1]
            self.assertIsInstance(first_user["content"], list)
            self.assertEqual(first_user["content"][0], {"type": "text", "text": "看图"})
            self.assertEqual(first_user["content"][1]["type"], "image_url")
            self.assertTrue(first_user["content"][1]["image_url"]["url"].startswith("data:image/png;base64,"))
            self.assertEqual(sent[3]["content"], "继续")

    def test_stream_accepts_cancel_none(self):
        out = "".join(openai_api.stream(
            self.chat_options(), "", None,
            messages=[{"role": "system", "content": "sys"}, {"role": "user", "content": "q"}],
        ))
        self.assertEqual(out, "聊天回答")

    def test_responses_callback_only_after_completed_status_passes(self):
        def sse(events):
            return io.BytesIO(b"".join(
                b"data: " + json.dumps(ev).encode() + b"\n\n" for ev in events
            ))

        created = {"type": "response.created", "response": {"id": "resp_created"}}
        # 只有 response.created 后连接中断：不触发回调。
        got = []
        with self.assertRaises(Exception):
            list(openai_api._responses_pieces(
                sse([created, {"type": "response.output_text.delta", "delta": "半"}]), None, on_response=got.append))
        self.assertEqual(got, [])
        # response.failed / response.incomplete：校验失败，不触发回调。
        for terminal in (
            {"type": "response.failed", "response": {"id": "resp_fail", "status": "failed",
                                                     "error": {"message": "upstream failed"}}},
            {"type": "response.incomplete", "response": {"id": "resp_inc", "status": "incomplete",
                                                         "incomplete_details": {"reason": "max_output_tokens"}}},
        ):
            got = []
            with self.assertRaises(EngineError):
                list(openai_api._responses_pieces(sse([created, terminal]), None, on_response=got.append))
            self.assertEqual(got, [])
        # 仅在 response.completed 且校验通过后回调，没有 completed id 时用 created 暂存的 id。
        got = []
        pieces = list(openai_api._responses_pieces(sse([
            created,
            {"type": "response.output_text.delta", "delta": "完成"},
            {"type": "response.completed", "response": {"status": "completed",
                                                        "usage": {"input_tokens": 1, "output_tokens": 1}}},
        ]), None, on_response=got.append))
        self.assertEqual(pieces, ["完成"])
        self.assertEqual(got, ["resp_created"])

    def test_responses_store_true_captures_id_then_previous_sends_only_incremental(self):
        got = []
        first = [
            {"role": "system", "content": "稳定 instructions"},
            {"role": "user", "content": "第一问"},
        ]
        out = "".join(openai_api.stream(self.responses_options(), "", threading.Event(),
                                        messages=first, store=True, on_response=got.append))
        self.assertEqual(out, "回答")
        self.assertEqual(got[-1], "resp_1")
        first_body = SEEN[0][1]
        self.assertIs(first_body["store"], True)
        self.assertEqual(first_body["instructions"], "稳定 instructions")
        self.assertNotIn("previous_response_id", first_body)
        self.assertEqual(len(first_body["input"]), 1)

        second = first + [{"role": "assistant", "content": "第一答"}, {"role": "user", "content": "第二问"}]
        out = "".join(openai_api.stream(self.responses_options(), "", threading.Event(),
                                        messages=second, previous_response_id="resp_1", store=True,
                                        on_response=got.append))
        self.assertEqual(out, "回答")
        second_body = SEEN[1][1]
        self.assertEqual(second_body["previous_response_id"], "resp_1")
        self.assertIs(second_body["store"], True)
        self.assertEqual(second_body["instructions"], "稳定 instructions")
        self.assertEqual(len(second_body["input"]), 1)
        text = second_body["input"][0]["content"][0]["text"]
        self.assertEqual(text, "第二问")

    def test_responses_fallback_on_invalid_previous_or_store_rejected_is_store_false_full_input(self):
        messages = [
            {"role": "system", "content": "稳定 instructions"},
            {"role": "user", "content": "第一问"},
            {"role": "assistant", "content": "第一答"},
            {"role": "user", "content": "第二问"},
        ]
        cleared = []
        out = "".join(openai_api.stream(self.responses_options(), "", threading.Event(),
                                        messages=messages, previous_response_id="resp_bad", store=True,
                                        on_response=lambda rid: cleared.append(rid)))
        self.assertEqual(out, "回答")
        self.assertEqual(len(SEEN), 2)
        first_body = SEEN[0][1]
        self.assertEqual(first_body["previous_response_id"], "resp_bad")
        self.assertIs(first_body["store"], True)
        fallback = SEEN[1][1]
        self.assertIs(fallback["store"], False)
        self.assertNotIn("previous_response_id", fallback)
        self.assertEqual(fallback["instructions"], "稳定 instructions")
        self.assertEqual([m["role"] for m in fallback["input"]], ["user", "assistant", "user"])
        self.assertEqual(cleared[-1], None)

        SEEN.clear()
        MODE["value"] = "reject_store"
        out = "".join(openai_api.stream(self.responses_options(), "", threading.Event(),
                                        messages=[{"role": "system", "content": "sys"}, {"role": "user", "content": "q"}],
                                        store=True))
        self.assertEqual(out, "回答")
        self.assertEqual(len(SEEN), 2)
        self.assertIs(SEEN[0][1]["store"], True)
        self.assertIs(SEEN[1][1]["store"], False)
        self.assertEqual(SEEN[1][1]["instructions"], "sys")


if __name__ == "__main__":
    unittest.main()

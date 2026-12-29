"""Tests for streaming selection translation and Ollama / llama.cpp local provider."""
from __future__ import annotations

from contextlib import nullcontext
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.request import Request, urlopen

from noetis.app import config
from noetis.library.store import Workspace, write_json_atomic
from noetis.server import settings_api
from noetis.server.server import Handler
from noetis.translate import providers, rules


class _FakeResponse:
    def __init__(self, lines: list[bytes], content_type: str = "application/x-ndjson"):
        self._lines = lines
        self.headers = {"Content-Type": content_type}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def __iter__(self):
        return iter(self._lines)

    def read(self):
        return b"".join(self._lines)


class SelectionTranslateStreamTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        home = self.root / "home"
        home.mkdir(parents=True, exist_ok=True)
        for attr, val in (("HOME", home), ("CONFIG_PATH", home / "config.json")):
            p = patch.object(config, attr, val)
            p.start()
            self.addCleanup(p.stop)
        paper_dir = self.root / "paper"
        paper_dir.mkdir(parents=True, exist_ok=True)
        write_json_atomic(paper_dir / "paper.json", {"meta": {"title_en": "Demo"}, "blocks": [{"id": "b1", "en": "Hello world."}]})
        ws = Workspace(paper_dir)
        app = SimpleNamespace(
            token="test-token",
            lib=SimpleNamespace(ws=lambda pid: ws if pid == "paper" else None),
            location=SimpleNamespace(request=lambda *args: nullcontext(), status="idle"),
        )
        handler = type("StreamTranslationHandler", (Handler,), {"app": app, "log_message": lambda *args: None})
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.base = f"http://127.0.0.1:{self.srv.server_port}"
        self.token = "test-token"

    def _post_stream(self, payload: dict) -> list[dict]:
        req = Request(
            f"{self.base}/api/p/paper/translate-selection-stream",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json", "X-Token": self.token},
        )
        with urlopen(req, timeout=10) as resp:
            self.assertIn("application/x-ndjson", resp.headers.get("Content-Type", ""))
            return [json.loads(line.decode("utf-8")) for line in resp if line.strip()]

    def test_ollama_stream_hymt_prompt_and_deltas(self):
        cfg = config.load()
        cfg["selection_translation"]["provider"] = "ollama"
        cfg["selection_translation"]["ollama"] = {
            "url": "http://127.0.0.1:11434",
            "model": "hy-mt3-1.8b",
            "timeout": "30",
        }
        config.save(cfg)

        captured = {}

        def fake_urlopen(req, timeout=None):
            captured["url"] = req.full_url
            captured["body"] = json.loads(req.data.decode("utf-8"))
            lines = [
                json.dumps({"message": {"content": "你好"}, "done": False}).encode() + b"\n",
                json.dumps({"message": {"content": "，世界"}, "done": False}).encode() + b"\n",
                json.dumps({"message": {"content": "。"}, "done": True}).encode() + b"\n",
            ]
            return _FakeResponse(lines)

        with patch("noetis.server.http.urlopen", side_effect=fake_urlopen):
            events = self._post_stream({"text": "Hello world.", "from_lang": "en", "to_lang": "zh"})

        self.assertEqual(captured["url"], "http://127.0.0.1:11434/api/chat")
        self.assertTrue(captured["body"]["stream"])
        self.assertNotIn("think", captured["body"])
        self.assertIn("Translate the following segment into Chinese", captured["body"]["messages"][0]["content"])
        self.assertEqual([e.get("t") for e in events if "t" in e], ["你好", "，世界", "。"])
        self.assertTrue(events[-1]["done"])
        self.assertEqual(events[-1]["translation"], "你好，世界。")
        self.assertEqual(events[-1]["provider"], "ollama")

    def test_ollama_openai_compatible_sse_and_qwen_nothink(self):
        captured = {}

        def fake_urlopen(req, timeout=None):
            captured["url"] = req.full_url
            captured["body"] = json.loads(req.data.decode("utf-8"))
            lines = [
                b'data: {"choices":[{"delta":{"content":"\xe6\xb5\x8b\xe8\xaf\x95"}}]}\n',
                b'data: {"choices":[{"delta":{"content":"\xe6\x88\x90\xe5\x8a\x9f"}}]}\n',
                b"data: [DONE]\n",
            ]
            return _FakeResponse(lines, content_type="text/event-stream")

        with patch("noetis.server.http.urlopen", side_effect=fake_urlopen):
            chunks = list(providers.translate_stream(
                "Test success",
                {"provider": "ollama", "ollama": {"url": "http://127.0.0.1:8080/v1", "model": "qwen3-0.6b-mt"}},
                "en", "zh",
            ))

        self.assertEqual(captured["url"], "http://127.0.0.1:8080/v1/chat/completions")
        self.assertEqual("".join(chunks), "测试成功")

    def test_ollama_stream_restores_glossary_rules(self):
        cfg = config.load()
        cfg["selection_translation"]["provider"] = "ollama"
        cfg["selection_translation"]["ollama"] = {"url": "http://127.0.0.1:11434", "model": "hy-mt3-1.8b"}
        config.save(cfg)
        rules.save({"enabled": True, "rules": [{"source": "rollout", "target": "rollout", "enabled": True}]})

        def fake_urlopen(req, timeout=None):
            prompt = json.loads(req.data.decode("utf-8"))["messages"][0]["content"]
            tok = [w for w in prompt.split() if any(w.startswith(p) for p in ("XQ", "VZ", "YJ"))][0].strip(".,")
            lines = [
                json.dumps({"message": {"content": "在 " + tok[:2]}, "done": False}).encode() + b"\n",
                json.dumps({"message": {"content": tok[2:] + " 期间"}, "done": True}).encode() + b"\n",
            ]
            return _FakeResponse(lines)

        with patch("noetis.server.http.urlopen", side_effect=fake_urlopen):
            events = self._post_stream({"text": "During rollout", "from_lang": "en", "to_lang": "zh"})

        self.assertEqual(events[-1]["translation"], "在 rollout 期间")
        self.assertEqual(events[-2].get("text"), "在 rollout 期间")

    def test_settings_api_accepts_ollama_selection_provider(self):
        res = settings_api.save_config({
            "selection_translation": {
                "provider": "ollama",
                "ollama": {
                    "url": " https://api.siliconflow.cn/v1 ",
                    "model": " tencent/Hunyuan-MT-7B ",
                    "api_key": " sk-test-secret-9876 ",
                    "no_proxy": "1",
                    "timeout": "60",
                },
            }
        })
        saved = res["config"]["selection_translation"]
        self.assertEqual(saved["provider"], "ollama")
        self.assertEqual(saved["ollama"]["model"], "tencent/Hunyuan-MT-7B")
        self.assertEqual(saved["ollama"]["url"], "https://api.siliconflow.cn/v1")
        self.assertEqual(saved["ollama"]["api_key"], "••••9876")
        self.assertEqual(saved["ollama"]["no_proxy"], "1")
        # Updating another field preserves stored real api_key
        res2 = settings_api.save_config({
            "selection_translation": {
                "provider": "ollama",
                "ollama": {
                    "url": "https://api.siliconflow.cn/v1",
                    "model": "tencent/Hunyuan-MT-7B",
                    "api_key": "••••9876",
                    "no_proxy": "0",
                    "timeout": "45",
                },
            }
        })
        self.assertEqual(res2["config"]["selection_translation"]["ollama"]["api_key"], "••••9876")
        self.assertEqual(config.load()["selection_translation"]["ollama"]["api_key"], "sk-test-secret-9876")
        # Clearing api_key works
        res3 = settings_api.save_config({
            "selection_translation": {
                "provider": "ollama",
                "ollama": {"url": "http://127.0.0.1:11434", "model": "hy-mt3-1.8b", "clear_api_key": True},
            }
        })
        self.assertEqual(res3["config"]["selection_translation"]["ollama"]["api_key"], "")
        self.assertEqual(config.load()["selection_translation"]["ollama"]["api_key"], "")

    def test_ollama_openai_compatible_with_api_key_and_no_proxy(self):
        captured = {}

        def fake_urlopen(req, timeout=None, direct=False):
            captured["url"] = req.full_url
            captured["auth"] = req.get_header("Authorization")
            captured["direct"] = direct
            lines = [
                b'data: {"choices":[{"delta":{"content":"\xe7\x9b\xb4\xe8\xbf\x9e"}}]}\n',
                b'data: {"choices":[{"delta":{"content":"\xe6\xb5\x81\xe5\xbc\x8f"}}]}\n',
                b"data: [DONE]\n",
            ]
            return _FakeResponse(lines, content_type="text/event-stream")

        with patch("noetis.server.http.urlopen", side_effect=fake_urlopen):
            chunks = list(providers.translate_stream(
                "Direct stream",
                {
                    "provider": "ollama",
                    "ollama": {
                        "url": "https://api.siliconflow.cn/v1",
                        "model": "tencent/Hunyuan-MT-7B",
                        "api_key": "sk-sf-1234",
                        "no_proxy": "1",
                    },
                },
                "en", "zh",
            ))

        self.assertEqual(captured["url"], "https://api.siliconflow.cn/v1/chat/completions")
        self.assertEqual(captured["auth"], "Bearer sk-sf-1234")
        self.assertTrue(captured["direct"])
        self.assertEqual("".join(chunks), "直连流式")

    def test_groq_qwen3_sets_reasoning_effort_none_and_keep_alive(self):
        captured = {}

        def fake_urlopen(req, timeout=None):
            captured["url"] = req.full_url
            captured["conn"] = req.get_header("Connection")
            captured["body"] = json.loads(req.data.decode("utf-8"))
            lines = [
                b'data: {"choices":[{"delta":{"content":"\xe7\xa7\x92\xe5\x87\xba"}}]}\n',
                b"data: [DONE]\n",
            ]
            return _FakeResponse(lines, content_type="text/event-stream")

        with patch("noetis.server.http.urlopen", side_effect=fake_urlopen):
            chunks = list(providers.translate_stream(
                "Fast",
                {
                    "provider": "ollama",
                    "ollama": {
                        "url": "https://api.groq.com/openai/v1",
                        "model": "qwen/qwen3.8-27b",
                        "api_key": "gsk_test",
                    },
                },
                "en", "zh",
            ))

        self.assertEqual(captured["conn"], "keep-alive")
        self.assertEqual(captured["body"].get("reasoning_effort"), "none")
        self.assertEqual("".join(chunks), "秒出")


if __name__ == "__main__":
    unittest.main()

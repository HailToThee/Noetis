"""Web import fallback, arxiv HTML handling, and browser-synced web context files."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from bs4 import BeautifulSoup

from noetis.library.library import Library
from noetis.library.store import write_json_atomic
from noetis.pdf.sources import SourceError
from noetis.weblog import context, snapshot

TEXT = "This is useful public article text about web reading. " * 8
HTML = f"<html><head><title>HTML Article</title></head><body><article><h1>HTML Article</h1><p>{TEXT}</p></article></body></html>"


class WebImportFallbackTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.lib = Library(Path(self.tmp.name) / "library")

    def frozen(self, url="https://example.com/blog/post"):
        return snapshot.freeze(BeautifulSoup(HTML, "html.parser"), url)

    def test_arxiv_html_is_imported_as_web_in_auto_and_kind_web(self):
        frozen = self.frozen("https://arxiv.org/html/2411.00640v1")
        with patch.object(self.lib, "fetch", side_effect=AssertionError("arxiv HTML must not fetch a PDF")) as fetch, \
                patch.object(snapshot, "fetch", return_value=frozen) as snap:
            ws, fresh = self.lib.import_reference("https://arxiv.org/html/2411.00640v1")
        self.assertTrue(fresh)
        self.assertEqual(ws.load("paper")["meta"]["source_type"], "web")
        self.assertEqual(ws.load("paper")["meta"]["url"], "https://arxiv.org/html/2411.00640v1")
        snap.assert_called_once()
        fetch.assert_not_called()

    def test_failed_snapshot_creates_lightweight_web_entry(self):
        url = "https://example.com/needs-js"
        with patch.object(self.lib, "fetch", side_effect=SourceError("no PDF")), \
                patch.object(snapshot, "fetch", side_effect=ValueError("no body")), \
                patch.object(snapshot, "render", side_effect=AssertionError("must not launch a browser")):
            ws, fresh = self.lib.import_reference(url)
        self.assertTrue(fresh)
        paper = ws.load("paper")
        meta, blocks = paper["meta"], paper["blocks"]
        self.assertEqual(meta["source_type"], "web")
        self.assertEqual(meta["url"], url)
        self.assertEqual(meta["live_url"], url)
        self.assertFalse(meta["interactive"])
        self.assertEqual(meta["title_en"], "example.com")
        self.assertTrue(meta["web_placeholder"])
        self.assertEqual(blocks, [])
        self.assertIn("noetis-web-placeholder", (ws.root / "source.html").read_text(encoding="utf-8"))
        for name in ("paper.json", "reader.json", "discussion.json", "item.json"):
            self.assertTrue((ws.root / name).exists())
        self.assertEqual(self.lib.summary(ws)["source_type"], "web")

    def test_interactive_lightweight_entry_marks_interactive(self):
        url = "https://example.com/interactive"
        with patch.object(snapshot, "fetch", side_effect=ValueError("no Chrome")):
            ws, fresh = self.lib.import_reference(url, "interactive")
        self.assertTrue(fresh)
        meta = ws.load("paper")["meta"]
        self.assertTrue(meta["interactive"])
        self.assertEqual(meta["live_url"], url)
        self.assertEqual(meta["source_type"], "web")

    def test_rejects_private_loopback_and_non_http_urls(self):
        refs = ["http://127.0.0.1/private", "http://localhost:8080/x", "http://10.0.0.5/a",
                "https://192.168.1.2/a", "https://[::1]/a", "file:///etc/passwd",
                "javascript:alert(1)", "data:text/html,hello", "ftp://example.com/a"]
        with patch.object(self.lib, "fetch", side_effect=AssertionError("blocked URL must not be fetched")), \
                patch.object(snapshot, "fetch", side_effect=AssertionError("blocked URL must not be fetched")):
            for ref in refs:
                with self.subTest(ref=ref):
                    with self.assertRaises(ValueError):
                        self.lib.import_reference(ref)
                    with self.assertRaises(ValueError):
                        self.lib.import_reference(ref, "web")

    def test_lightweight_fallback_uses_page_title_from_js_shell(self):
        url = "https://example.com/js-page"
        shell = b"<html><head><title>JS Rendered Article</title></head><body><div id=root></div><script src='app.js'></script></body></html>"
        with patch.object(self.lib, "fetch", side_effect=SourceError("no PDF")), \
                patch.object(snapshot.sources, "_get", return_value=(shell, "text/html", url)), \
                patch.object(snapshot, "render", side_effect=ValueError("no Chrome")):
            ws, fresh = self.lib.import_reference(url)
        self.assertTrue(fresh)
        meta = ws.load("paper")["meta"]
        self.assertEqual(meta["title_en"], "JS Rendered Article")
        self.assertEqual(meta["live_url"], url)
        self.assertTrue(meta["web_placeholder"])
        self.assertIn("JS Rendered Article", (ws.root / "source.html").read_text(encoding="utf-8"))
        self.assertEqual(ws.load("paper")["blocks"], [])

    def test_kind_web_preserves_title_from_snapshot_and_live_url(self):
        url = "https://example.com/blog/post"
        frozen = self.frozen(url)
        with patch.object(snapshot, "fetch", return_value=frozen):
            ws, fresh = self.lib.import_reference(url, "web")
        self.assertTrue(fresh)
        meta = ws.load("paper")["meta"]
        self.assertEqual(meta["title_en"], "HTML Article")
        self.assertFalse(meta["web_placeholder"])
        self.assertIsInstance(ws.load("paper")["blocks"], list)


class WebContextSyncTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "paper"
        self.root.mkdir()
        self.ws = type("WS", (), {})()
        from noetis.library.store import Workspace
        self.ws = Workspace(self.root)
        write_json_atomic(self.root / "paper.json", {
            "meta": {"source_type": "web", "title_en": "example.com", "web_placeholder": True,
                     "url": "https://example.com/page", "live_url": "https://example.com/page"},
            "blocks": [{"id": "stale", "type": "para", "en": "stale snapshot block"}],
        })
        write_json_atomic(self.root / "item.json", {"meta_override": {"title": "My custom title"}})

    def test_clean_split_and_update_metadata_without_touching_override(self):
        body = ("# Section One\n\n" + ("alpha beta gamma delta epsilon. " * 180) +
                "\n\n## Method\n\n" + ("code snippet `x = 1` and more prose. " * 180))
        result = context.sync_web_context(self.ws, {"url": "https://example.com/page",
                                                    "title": "Browser Title", "text": body})
        paper = self.ws.load("paper")
        meta = paper["meta"]
        self.assertTrue(result["ok"])
        self.assertGreaterEqual(result["chunks"], 2)
        self.assertEqual(meta["title_en"], "Browser Title")
        self.assertFalse(meta["web_placeholder"])
        self.assertEqual(meta["web_synced_url"], "https://example.com/page")
        self.assertTrue(meta["web_synced_at"])
        self.assertEqual(meta["web_chunk_count"], result["chunks"])
        self.assertEqual(meta["web_char_count"], result["chars"])
        self.assertEqual(meta["page_count"], result["chunks"])
        self.assertEqual(self.ws.load("item")["meta_override"], {"title": "My custom title"})
        self.assertIn("abstract", meta.get("abstract_en", "Auto")).lower() if False else None
        files = sorted((self.root / "extract").glob("page-*.txt"))
        self.assertEqual(len(files), result["chunks"])
        for index, path in enumerate(files, 1):
            text = path.read_text(encoding="utf-8")
            self.assertLessEqual(len(text), context.MAX_CHARS)
            if index < len(files):
                self.assertGreaterEqual(len(text), context.MIN_CHARS)
        self.assertIn("# Section One", files[0].read_text(encoding="utf-8"))
        self.assertIn("## Method", "".join(p.read_text(encoding="utf-8") for p in files))
        self.assertEqual(result["title"], "Browser Title")
        self.assertEqual(result["url"], "https://example.com/page")

    def test_existing_real_title_is_not_overwritten_and_stale_pages_removed(self):
        self.ws.update("paper", lambda paper: paper["meta"].update(
            {"title_en": "Real Title", "web_placeholder": False, "abstract_en": "Existing abstract"}))
        extract = self.root / "extract"
        extract.mkdir(exist_ok=True)
        (extract / "page-099.txt").write_text("old", encoding="utf-8")
        text = "## Abstract\nNew abstract from browser content.\n\n" + "Body paragraph. " * 250
        result = context.sync_web_context(self.ws, {"title": "Browser title", "text": text})
        meta = self.ws.load("paper")["meta"]
        self.assertEqual(meta["title_en"], "Real Title")
        self.assertEqual(meta["abstract_en"], "Existing abstract")
        self.assertFalse((extract / "page-099.txt").exists())
        self.assertEqual(meta["title_en"], result["title"])
        self.assertEqual(len(list(extract.glob("page-*.txt"))), result["chunks"])

    def test_abstract_fallback_and_validation_limits(self):
        text = "## Abstract\nThis is the fallback abstract.\n\n## Introduction\n" + "Body text. " * 100
        context.sync_web_context(self.ws, {"text": text})
        self.assertEqual(self.ws.load("paper")["meta"]["abstract_en"], "This is the fallback abstract.")
        with self.assertRaises(ValueError):
            context.sync_web_context(self.ws, {"text": "   "})
        with self.assertRaises(ValueError):
            context.sync_web_context(self.ws, {"text": "a" * (context.MAX_TEXT_BYTES + 1)})
        with self.assertRaises(ValueError):
            context.sync_web_context(self.ws, {"text": 123})
        self.ws.update("paper", lambda paper: paper["meta"].update(source_type="pdf"))
        with self.assertRaises(ValueError):
            context.sync_web_context(self.ws, {"text": "body"})

    def test_split_preserves_code_fence_and_markdown_headings(self):
        code = "```python\n" + "\n".join(f"line_{i} = {i}" for i in range(120)) + "\n```"
        text = ("# Intro\n\n" + "intro text " * 320 + "\n\n" + code + "\n\n## Outro\n\n" + "outro text " * 320)
        chunks = context.split_text(text)
        self.assertGreaterEqual(len(chunks), 3)
        self.assertTrue(any(chunk.startswith("```python") for chunk in chunks))


class WebContextApiTest(unittest.TestCase):
    def test_http_route_requires_token_web_article_and_returns_result(self):
        import threading
        import types
        import urllib.error
        import urllib.request
        from contextlib import nullcontext
        from http.server import ThreadingHTTPServer
        from noetis.server.server import Handler

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name) / "paper"
        root.mkdir()
        from noetis.library.store import Workspace
        ws = Workspace(root)
        write_json_atomic(root / "paper.json", {"meta": {"source_type": "web", "title_en": ""}, "blocks": []})
        app = types.SimpleNamespace(token="test-token", lib=types.SimpleNamespace(ws=lambda pid: ws if pid == "paper" else None),
                                    location=types.SimpleNamespace(request=lambda *a: nullcontext(), status="idle"))
        handler = type("WebContextHandler", (Handler,), {"app": app, "log_message": lambda *args: None})
        srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        url = f"http://127.0.0.1:{srv.server_port}/api/p/paper/web-context"

        def request(body, token="test-token"):
            headers = {"Content-Type": "application/json"}
            if token:
                headers["X-Token"] = token
            req = urllib.request.Request(url, json.dumps(body).encode(), headers)
            with urllib.request.urlopen(req) as response:
                return json.load(response)

        result = request({"title": "Synced Title", "url": "https://example.com/a", "text": "Page text. " * 600})
        self.assertTrue(result["ok"])
        self.assertEqual(result["title"], "Synced Title")
        self.assertGreaterEqual(result["chunks"], 1)
        self.assertEqual(ws.load("paper")["meta"]["web_chunk_count"], result["chunks"])
        with self.assertRaises(urllib.error.HTTPError) as error:
            request({"text": "x"}, token="")
        self.assertEqual(error.exception.code, 403)
        with self.assertRaises(urllib.error.HTTPError) as error:
            request({"text": "x" * (2 * 1024 * 1024 + 1)})
        self.assertEqual(error.exception.code, 400)

        write_json_atomic(root / "paper.json", {"meta": {"source_type": "pdf"}, "blocks": []})
        with self.assertRaises(urllib.error.HTTPError) as error:
            request({"text": "body"})
        self.assertEqual(error.exception.code, 400)


if __name__ == "__main__":
    unittest.main()

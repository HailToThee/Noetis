import re
import tempfile
import unittest
from pathlib import Path

from noetis.library.library import Library
from noetis.library.passage_search import PassageIndex


class BuiltinBrowserTests(unittest.TestCase):
    def test_ensure_builtin_browser_creates_reusable_hidden_web_workspace(self):
        with tempfile.TemporaryDirectory() as tmp:
            lib = Library(Path(tmp))
            ws1 = lib.ensure_builtin_browser()
            ws2 = lib.ensure_builtin_browser()
            self.assertEqual(ws1.id, ws2.id)
            self.assertRegex(ws1.id, r"^[0-9a-f]{12}$")

            meta = (ws1.load("paper") or {}).get("meta") or {}
            self.assertEqual(meta.get("source_type"), "web")
            self.assertEqual(meta.get("live_url"), "https://www.google.com")
            self.assertEqual(meta.get("url"), "https://www.google.com")
            self.assertTrue(meta.get("web_browser"))
            self.assertTrue((ws1.root / "source.html").is_file())

            # Hidden from library list and cross-paper passage index
            self.assertEqual(lib.list(), [])
            (ws1.root / "extract").mkdir(exist_ok=True)
            (ws1.root / "extract" / "page-001.txt").write_text("Google search test", encoding="utf-8")
            idx = PassageIndex()
            passages, _ = idx.snapshot(lib)
            self.assertEqual(passages, [])


if __name__ == "__main__":
    unittest.main()

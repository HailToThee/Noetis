"""Synced browser text supersedes stale web blocks in chat, outline, prompts, and passage search."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from noetis.chat import chat, paper_text, pdf_context
from noetis.library.library import Library
from noetis.library.passage_search import PassageIndex, passages, rank
from noetis.library.store import Workspace, write_json_atomic


def web_ws(root: Path, pages: dict[int, str], *, blocks=None, meta=None):
    root.mkdir(parents=True, exist_ok=True)
    write_json_atomic(root / "paper.json", {
        "meta": {"source_type": "web", "title_en": "Web Article",
                 "url": "https://example.com/article", "venue": "example.com", **(meta or {})},
        "blocks": blocks if blocks is not None else [
            {"id": "stale-1", "type": "para", "en": "STALE SNAPSHOT BLOCK", "zh": "旧快照"},
            {"id": "stale-2", "type": "heading", "en": "Stale Heading"},
        ],
        "translation": {"done_pages": [], "en_pages": [], "gaps_checked": True},
    })
    extract = root / "extract"
    extract.mkdir(parents=True, exist_ok=True)
    for number, text in pages.items():
        (extract / f"page-{number:03d}.txt").write_text(text, encoding="utf-8")
    return Workspace(root)


class WebExtractContextTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.pages = {
            1: "# Introduction\n\n" + "web-unique alpha content. " * 120 + "\n\n## Method\n\n" + "method filler. " * 120,
            2: "# Results\n\n" + "result-unique beta finding. " * 120 + "\n\n# Conclusion\n\n" + "conclusion filler. " * 80,
        }
        self.ws = web_ws(self.root, self.pages, meta={"abstract_en": "Synced abstract."})

    def test_context_and_paper_context_prefer_synced_extract_over_blocks(self):
        context = chat._context(self.ws, None, "result-unique beta finding", None, page=2)
        self.assertIn("网页：《Web Article》", context)
        self.assertIn("result-unique beta finding", context)
        self.assertNotIn("STALE SNAPSHOT BLOCK", context)
        paper_context = chat._paper_context(self.ws)
        self.assertIn("网页正文", paper_context)
        self.assertIn("web-unique alpha", paper_context)
        self.assertIn("result-unique beta", paper_context)
        self.assertNotIn("STALE SNAPSHOT BLOCK", paper_context)
        self.assertEqual(chat.context_pages(self.ws, "result-unique", current_page=2), [1, 2])
        self.assertIn("Synced abstract.", chat._context(self.ws, None, ""))

    def test_abstract_fallback_from_markdown_and_outline_uses_headings(self):
        ws = web_ws(self.root / "two", {1: "# Title\n\n## Abstract\nFallback abstract text.\n\n## Intro\nBody."}, meta={})
        self.assertIn("Fallback abstract text.", chat._context(ws, None, ""))
        outline = paper_text.build_page_outline(paper_text.load_pages(ws))
        self.assertIn("## Abstract", outline)
        self.assertIn("## Intro", outline)
        plan = pdf_context.paper_plan(ws, budget=10)
        self.assertIn("网页", plan["text"])

    def test_web_prompts_use_read_grep_paths_and_web_wording_for_all_engines(self):
        for engine in ("claude", "opencode", "codex"):
            with self.subTest(engine=engine):
                prompt = chat.prompt(self.ws, [{"role": "user", "content": "总结网页"}], "head", "result-unique", engine, page=2)
                self.assertIn("extract/page-001.txt", prompt)
                self.assertIn("extract/page-002.txt", prompt)
                self.assertIn("Read", prompt)
                self.assertIn("Grep", prompt)
                self.assertIn("网页正文", prompt)
                self.assertIn("网页文章", prompt)
                self.assertNotIn("论文正文", prompt)
                self.assertNotIn("paper.json", prompt)
                self.assertNotIn("STALE SNAPSHOT BLOCK", prompt)
        msgs = chat.openai_messages(self.ws, [{"role": "user", "content": "result-unique"}], "head", "result-unique",
                                    "openai", page=2)
        self.assertIn("网页文章", msgs[0]["content"])
        self.assertIn("网页正文", msgs[0]["content"])
        self.assertIn("result-unique", msgs[-1]["content"])
        self.assertNotIn("STALE SNAPSHOT BLOCK", msgs[-1]["content"])

    def test_selection_context_prefers_synced_extract_and_followup_works(self):
        selected = "result-unique beta finding"
        turn = chat._turn_context(self.ws, "head", selected, None, page=2)
        self.assertIn(selected, turn)
        self.assertIn("result-unique", turn)
        self.assertIn("第 2 段", turn)
        self.assertNotIn("STALE SNAPSHOT BLOCK", turn)
        msgs = chat.openai_messages(self.ws, [{"role": "user", "content": selected}], "head", selected,
                                    "openai", page=2)
        self.assertIn("result-unique", msgs[-1]["content"])
        prompt = chat.prompt(self.ws, [{"role": "user", "content": selected}], "head", selected,
                             "opencode", followup=True, page=2)
        self.assertIn(selected, prompt)
        self.assertNotIn("extract/page-001.txt", prompt)

    def test_falls_back_to_blocks_when_no_extract_exists(self):
        ws = web_ws(self.root / "three", {}, meta={})
        context = chat._context(ws, "stale-1", "STALE SNAPSHOT BLOCK", None, page=1)
        self.assertIn("STALE SNAPSHOT BLOCK", context)
        whole = chat._paper_context(ws)
        self.assertIn("STALE SNAPSHOT BLOCK", whole)
        prompt = chat.prompt(ws, [{"role": "user", "content": "解释"}], "stale-1", "", "opencode")
        self.assertIn("paper.json", prompt)

    def test_selection_translation_uses_extract_context_not_stale_block(self):
        from noetis.translate import selection
        with patch("noetis.translate.selection.chat.stream", return_value=iter(["译文"])) as stream, \
                patch("noetis.translate.selection.config.load", return_value={"engine": "codex", "codex": {"model": "m"}}):
            result = selection.translate(self.ws, {"anchor": "stale-1", "text": "result-unique beta finding", "page": 2})
        self.assertEqual(result["translation"], "译文")
        prompt = stream.call_args.args[1]
        self.assertIn("result-unique beta finding", prompt)
        self.assertIn("result-unique", prompt)
        self.assertNotIn("STALE SNAPSHOT BLOCK", prompt)

    def test_passage_search_indexes_synced_extract_even_with_stale_blocks(self):
        rows = list(passages(self.ws))
        self.assertTrue(any("result-unique beta finding" in row.text for row in rows))
        self.assertFalse(any("STALE SNAPSHOT BLOCK" in row.text for row in rows))
        index = PassageIndex()
        lib = type("Lib", (), {"all": lambda _self: [self.ws]})()
        indexed, missing = index.snapshot(lib)
        self.assertEqual(missing, 0)
        hit = rank(indexed, "result-unique beta finding")[0]
        self.assertEqual((hit["paper"], hit["anchor"]), (self.ws.id, "page-2"))

    def test_long_web_context_uses_chunk_labels_and_budget(self):
        long_pages = {n: f"# Chunk {n}\n\n" + f"chunk-{n}-unique " + ("filler words " * 400) for n in range(1, 5)}
        ws = web_ws(self.root / "four", long_pages, meta={})
        plan = pdf_context.paper_plan(ws, query="chunk-2", budget=3500)
        self.assertIn("网页正文较长", plan["text"])
        self.assertIn("已附入段落", plan["text"])
        self.assertIn("未附入段落", plan["text"])
        self.assertIn("每段一个文件", plan["text"])
        self.assertLessEqual(len(plan["text"].split("：\n\n", 1)[-1]), 3500 + 50)


if __name__ == "__main__":
    unittest.main()

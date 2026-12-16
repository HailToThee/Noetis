"""PDF-only 论文（paper.json 的 blocks 为空）的问答上下文、大纲、页码定位和标记。"""
import json
import tempfile
import threading
import types
import unittest
import urllib.request
from contextlib import nullcontext
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from noetis.chat import chat, chat_store, paper_text
from noetis.library.store import Workspace, write_json_atomic


def make_ws(root: Path, pages: dict[int, str], meta: dict | None = None, blocks=None, reader=None):
    write_json_atomic(root / "paper.json", {"meta": meta or {}, "blocks": blocks or []})
    if reader is not None:
        write_json_atomic(root / "reader.json", reader)
    extract = root / "extract"
    extract.mkdir(exist_ok=True)
    for number, text in pages.items():
        (extract / f"page-{number:03d}.txt").write_text(text, encoding="utf-8")
    return Workspace(root)


class PdfTextHelpersTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_clean_text_hyphenation_keeps_normal_hyphens_formulas_and_lists(self):
        raw = "knowl-\nedge and well-\nknown state-of-\nthe-art; x-\ny; a - b; $a-b$\n- item\n1. one"
        cleaned = paper_text.clean_text(raw)
        self.assertIn("knowledge", cleaned)
        self.assertIn("well-known", cleaned)
        self.assertIn("state-of-the-art", cleaned)
        self.assertIn("x-y", cleaned)
        self.assertIn("a - b", cleaned)
        self.assertIn("$a-b$", cleaned)
        self.assertIn("- item", cleaned)
        self.assertEqual(paper_text.clean_text("us\x02ing"), "using")
        self.assertEqual(paper_text.load_pages(self.root), [])
        self.assertEqual(paper_text.build_page_outline([]), "")
        self.assertEqual(paper_text.relevant_pages([], "第 1 页"), [])
        self.assertEqual(paper_text.abstract_section([]), "")

    def test_outline_and_relevant_pages_cover_sections_captions_and_numbers(self):
        pages = {
            1: "Abstract\nAn abstract.\nFigure 1: System overview\n1. Introduction\nIntro text.\n",
            2: "2. Method\n2.1. Data collection\nSome text about apples.\n",
            3: "3. Experiments\nE = mc^2 (5)\n",
            4: "Table 1: Main results\nBanana result.\n",
            5: "Appendix A\nExtra proof.\n",
            6: "References\n[1] Someone.\n",
        }
        ws = make_ws(self.root, pages, meta={"title_en": "Test PDF"})
        loaded = paper_text.load_pages(ws)
        self.assertEqual([page.n for page in loaded], [1, 2, 3, 4, 5, 6])
        outline = paper_text.build_page_outline(loaded)
        for item in ("第1页", "Abstract", "1. Introduction", "Figure 1: System overview",
                     "2.1. Data collection", "Table 1: Main results", "Appendix A", "References"):
            self.assertIn(item, outline)
        self.assertEqual(paper_text.relevant_pages(loaded, "第 2 页")[0], 2)
        self.assertEqual(paper_text.relevant_pages(loaded, "page 2")[0], 2)
        self.assertEqual(paper_text.relevant_pages(loaded, "p.2")[0], 2)
        self.assertEqual(paper_text.relevant_pages(loaded, "第三章")[0], 3)
        self.assertEqual(paper_text.relevant_pages(loaded, "第 3 节")[0], 3)
        self.assertEqual(paper_text.relevant_pages(loaded, "Section 3")[0], 3)
        self.assertIn(4, paper_text.relevant_pages(loaded, "Table 1"))
        self.assertIn(1, paper_text.relevant_pages(loaded, "Figure 1"))
        self.assertIn(3, paper_text.relevant_pages(loaded, "Eq. 5"))
        self.assertIn(3, paper_text.relevant_pages(loaded, "公式 5"))
        self.assertIn(5, paper_text.relevant_pages(loaded, "附录 A"))
        self.assertEqual(paper_text.relevant_pages(loaded, "2.1")[0], 2)
        self.assertEqual(paper_text.relevant_pages(loaded, "banana")[0], 4)
        both = paper_text.relevant_pages(loaded, "第 1 页", current_page=2, ref_pages=[6])
        self.assertEqual(both[0], 1)
        self.assertIn(2, both)
        self.assertIn(6, both)

    def test_abstract_fallback_order(self):
        # 1) blocks 的 abstract 优先
        root = self.root / "one"
        root.mkdir()
        ws = make_ws(root, {1: "Abstract\nFrom extract.\n1. Introduction\nBody\n"},
                     meta={"abstract_en": "From meta", "abstract": "From generic meta"},
                     blocks=[{"id": "a", "type": "para", "role": "abstract", "zh": "来自块摘要"}])
        self.assertIn("摘要：来自块摘要", chat._context(ws, None, ""))
        # 2) blocks 没摘要时用 meta.abstract_en / meta.abstract
        root = self.root / "two"
        root.mkdir()
        ws = make_ws(root, {1: "Abstract\nFrom extract.\n1. Introduction\nBody\n"},
                     meta={"abstract_en": "From meta", "abstract": "From generic meta"})
        self.assertIn("摘要：From meta", chat._context(ws, None, ""))
        root = self.root / "three"
        root.mkdir()
        ws = make_ws(root, {1: "Abstract\nFrom extract.\n1. Introduction\nBody\n"}, meta={"abstract": "From generic meta"})
        self.assertIn("摘要：From generic meta", chat._context(ws, None, ""))
        # 3) 都没有时从 extract/page-001.txt 的 Abstract 段取
        root = self.root / "four"
        root.mkdir()
        ws = make_ws(root, {1: "Title\nAbstract\nFrom extract.\n1. Introduction\nBody\n"}, meta={})
        self.assertIn("摘要：From extract.", chat._context(ws, None, ""))
        self.assertNotIn("Body", chat._context(ws, None, "").split("摘要：", 1)[1])

    def test_pdf_selection_context_and_current_page(self):
        pages = {
            2: ("Paragraph before the quote.\n\n"
                "Middle paragraph with unique quoted sentence here.\n\n"
                "Paragraph after the quote.\n"),
            3: "Another page.\n",
        }
        ws = make_ws(self.root, pages, meta={"title_en": "Selection PDF"})
        selected = chat._context(ws, "head", "unique quoted sentence", None, page=2)
        self.assertIn("Paragraph before the quote.", selected)
        self.assertIn("unique quoted sentence", selected)
        self.assertIn("Paragraph after the quote.", selected)
        self.assertNotIn("读者当前正在看第 2 页", selected)
        turn = chat._turn_context(ws, "head", "unique quoted sentence", None, page=2)
        self.assertIn("Paragraph before the quote.", turn)
        self.assertIn("Paragraph after the quote.", turn)
        no_selection = chat._context(ws, None, "", None, page=2)
        self.assertIn("读者当前正在看第 2 页", no_selection)
        # 追问时如果没有主动划词引用，不重复注入“正在看第 X 页”以免干扰对话指代。
        no_selection_turn = chat._turn_context(ws, None, "", None, page=3)
        self.assertEqual(no_selection_turn, "")
        refs = [{"anchor": "head", "quote": "Another page.", "page": 3}]
        ref_ctx = chat._context(ws, "head", "unique quoted sentence", refs, page=2)
        self.assertIn("Another page.", ref_ctx)
        self.assertIn("第 3 页", ref_ctx)

    def test_marks_for_pdf_notes_sort_by_page_and_never_show_none(self):
        write_json_atomic(self.root / "paper.json", {"meta": {}, "blocks": []})
        write_json_atomic(self.root / "reader.json", {"notes": {
            "n5": {"id": "n5", "page": 5, "kind": "highlight", "color": "yellow", "quote": "later quote"},
            "n2": {"id": "n2", "page": 2, "kind": "note", "color": "pink", "quote": "earlier quote", "body": "想法"},
            "nn": {"id": "nn", "kind": "note", "color": "blue", "quote": "no page quote"},
        }})
        ws = Workspace(self.root)
        marks = chat._marks(ws)
        self.assertNotIn("[None]", marks)
        self.assertIn("- [第 2 页] 笔记：「earlier quote」", marks)
        self.assertIn("- [第 5 页] 划线：「later quote」", marks)
        self.assertIn("读者写道：想法", marks)
        self.assertLess(marks.index("[第 2 页]"), marks.index("[第 5 页]"))


class PdfPaperContextTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_short_paper_includes_all_pages_with_markers(self):
        ws = make_ws(self.root, {1: "Alpha short content.", 2: "Beta short content."}, meta={"title_en": "Short"})
        context = chat._paper_context(ws)
        self.assertIn("[第 1 页]\nAlpha short content.", context)
        self.assertIn("[第 2 页]\nBeta short content.", context)
        self.assertIn("未附入页面：无", context)
        self.assertNotIn("正文节选", context)

    def test_long_paper_outline_hit_pages_budget_and_filling_sections(self):
        pages = {
            1: "1. Introduction\nintro-unique " + "intro filler " * 520,
            2: "2. Method\nmethod-unique " + "method filler " * 520,
            3: "3. Results\nresults-other " + "results filler " * 520,
            4: "3.1. Specific Result\nhit-unique " + "hit filler " * 520,
            5: "4. Conclusion\nconclusion-unique " + "conclusion filler " * 520,
        }
        ws = make_ws(self.root, pages, meta={"title_en": "Long"})
        context = chat._paper_context(ws, query="3.1", current_page=None, ref_pages=None)
        header, body = context.split("：\n\n", 1)
        self.assertIn("论文按页大纲", body)
        self.assertIn("3.1. Specific Result", body)
        self.assertIn("hit-unique", body)
        self.assertIn("intro-unique", body)
        self.assertIn("method-unique", body)
        self.assertIn("conclusion-unique", body)
        self.assertNotIn("results-other", body)
        self.assertIn("已附入页面", header)
        self.assertIn("未附入页面", header)
        self.assertIn("extract/page-001.txt", header)
        self.assertIn("extract/page-NNN.txt", header)
        self.assertLessEqual(len(body), chat.PAPER_BUDGET)

    def test_pdf_prompt_tool_instructions_point_to_extract_pages(self):
        ws = make_ws(self.root, {1: "One.", 2: "Two.", 3: "Three."}, meta={"title_en": "Tool PDF"})
        for engine in ("claude", "opencode", "codex"):
            with self.subTest(engine=engine):
                prompt = chat.prompt(ws, [{"role": "user", "content": "总结论文"}], None, "", engine, page=1)
                self.assertIn("extract/page-001.txt", prompt)
                self.assertIn("extract/page-003.txt", prompt)
                self.assertIn("*.chars.json", prompt)
                self.assertIn("Read", prompt)
                self.assertIn("Grep", prompt)
                self.assertIn("shell", prompt)
                self.assertIn("bash", prompt)
                self.assertIn("不要写文件", prompt)
                self.assertNotIn("paper.json", prompt)

    def test_followup_sends_clean_question_for_all_engines_without_auto_pages(self):
        pages = {
            1: "1. Introduction\nintro-unique " + "intro filler " * 520,
            2: "2. Method\nmethod-unique " + "method filler " * 520,
            3: "3. Results\nresults-other Execution-TTT " + "results filler " * 520,
            4: "3.1. Specific Result\nhit-unique " + "hit filler " * 520,
            5: "4. Conclusion\nconclusion-unique " + "conclusion filler " * 520,
        }
        ws = make_ws(self.root, pages, meta={"title_en": "Follow PDF"})
        first = chat.prompt(ws, [{"role": "user", "content": "1. Introduction"}], None, "", "opencode", page=1)
        self.assertIn("intro-unique", first)
        seen = chat.context_pages(ws, "1. Introduction", 1, [])
        # OpenCode 追问不自动塞整页正文，避免劫持上文指代与膨胀 token；只发干净问题。
        follow_oc = chat.prompt(ws, [{"role": "user", "content": "Execution-TTT如何读取它"}], None, "", "opencode",
                                followup=True, page=3, seen_pages=seen)
        self.assertEqual(follow_oc, "读者现在问：Execution-TTT如何读取它")
        self.assertEqual(chat.context_pages(ws, "Execution-TTT如何读取它", 3, [], followup=True, seen_pages=seen, engine="opencode"), [])
        # 统一纯净追问：OpenAI/API 也不在聊天提示词里自动注入页面，显式增量由 openai_messages 单独构建。
        for engine in ("openai", "claude", "codex", "opencode"):
            with self.subTest(engine=engine):
                follow_kw = chat.prompt(ws, [{"role": "user", "content": "Execution-TTT如何读取它"}], None, "", engine,
                                        followup=True, page=3, seen_pages=seen)
                self.assertEqual(follow_kw, "读者现在问：Execution-TTT如何读取它")
                follow_sec = chat.prompt(ws, [{"role": "user", "content": "3.1"}], None, "", engine,
                                         followup=True, page=1, seen_pages=seen)
                self.assertEqual(follow_sec, "读者现在问：3.1")
                again = chat.prompt(ws, [{"role": "user", "content": "3.1"}], None, "", engine,
                                    followup=True, page=1, seen_pages={1, 2, 3, 4, 5})
                self.assertEqual(again, "读者现在问：3.1")
        # openai_messages 仍仅对显式章节做确定性增量页面，不按宽泛关键词/当前页乱塞。
        from noetis.chat import chat as chat_mod
        msgs = chat_mod.openai_messages(ws, [{"role": "user", "content": "3.1"}], None, "", "openai",
                                        followup=True, page=1, seen_pages=seen)
        self.assertIn("hit-unique", msgs[-1]["content"])
        self.assertNotIn("intro-unique", msgs[-1]["content"])
        kw_msgs = chat_mod.openai_messages(ws, [{"role": "user", "content": "Execution-TTT如何读取它"}], None, "",
                                           "openai", followup=True, page=3, seen_pages=seen)
        self.assertNotIn("results-other", kw_msgs[-1]["content"])
        self.assertEqual(kw_msgs[-1]["content"], "Execution-TTT如何读取它")


class PdfChatHandlerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ws = make_ws(Path(self.tmp.name), {1: "Page one text.", 2: "Page two text.", 3: "Page three text."},
                          meta={"title_en": "Handler PDF"})

    def start_server(self):
        ws = self.ws

        class TestHandler(types.SimpleNamespace):
            pass

        from noetis.server.server import Handler

        class HandlerImpl(Handler):
            app = types.SimpleNamespace(token="test-token", lib=types.SimpleNamespace(ws=lambda pid: ws),
                                        location=types.SimpleNamespace(status="idle", request=lambda *a: nullcontext()))

            def log_message(self, *args):
                pass

        srv = ThreadingHTTPServer(("127.0.0.1", 0), HandlerImpl)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        self.url = f"http://127.0.0.1:{srv.server_port}/api/p/test/chat"

    def test_handler_forwards_body_page_to_prompt_and_history(self):
        self.start_server()
        engine = {"engine": "openai"}
        model = {"id": "m", "name": "Model", "engine": "openai", "model": "test"}
        with patch("noetis.server.server.config.load", return_value={}), \
                patch("noetis.server.server.chat_models.engine_cfg", return_value=(engine, model)), \
                patch("noetis.server.server.chat.stream", side_effect=lambda *a, **k: iter(["回答"])) as stream:
            body = {"text": "这页讲什么", "page": 2}
            req = urllib.request.Request(self.url, json.dumps(body).encode(),
                                         {"Content-Type": "application/json", "X-Token": "test-token"})
            with urllib.request.urlopen(req, timeout=5) as res:
                events = [json.loads(line) for line in res.read().decode().splitlines()]
            self.assertTrue(events[-1].get("done"))
            sent = stream.call_args.args[1]
            self.assertIn("读者当前正在看第 2 页", sent)
            saved = chat_store.get(self.ws, events[0]["thread"])
            self.assertEqual(saved["messages"][0]["page"], 2)
            self.assertEqual(saved["messages"][0]["context_pages"], [1, 2, 3])

    def test_selection_scope_does_not_mark_unattached_full_pages_as_seen(self):
        pages = chat.context_pages(
            self.ws, "这段什么意思", current_page=2, ref_pages=[2],
            followup=False, seen_pages=None, context_scope="selection", has_focus=True,
        )
        self.assertEqual(pages, [])

    def test_clipped_page_is_not_recorded_as_fully_seen(self):
        clipped_dir = Path(self.tmp.name) / "clipped"
        clipped_dir.mkdir()
        long_ws = make_ws(
            clipped_dir,
            {1: "1. Intro\n" + ("A" * 2000), 2: "2. Method\n" + ("B" * 2000), 3: "3. Results\n" + ("C" * 2000)},
            meta={"title_en": "Clipped PDF"},
        )
        plan = chat.pdf_context.paper_plan(long_ws, query="第 1 到 2 页", budget=2800)
        self.assertIn("第 2 页为节选", plan["text"])
        self.assertEqual(plan["pages"], [1])
        self.assertNotIn(2, plan["pages"])

    def test_followup_does_not_inject_extract_tool_hint_or_passive_page(self):
        out = chat.prompt(
            self.ws, [{"role": "user", "content": "为我讲一下第三章"}],
            anchor=None, quote="", engine="opencode", followup=True, page=2, seen_pages=None,
        )
        self.assertEqual(out, "读者现在问：为我讲一下第三章")
        self.assertNotIn("extract/page-001.txt", out)
        self.assertNotIn("*.chars.json", out)
        self.assertNotIn("读者当前正在看", out)


if __name__ == "__main__":
    unittest.main()

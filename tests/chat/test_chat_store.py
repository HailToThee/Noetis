import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from noetis.chat import chat_store
from noetis.library.store import Workspace, write_json_atomic


class ChatStoreTest(unittest.TestCase):
    def test_empty_chat_can_be_created_renamed_and_deleted(self):
        with tempfile.TemporaryDirectory() as d:
            ws = Workspace(Path(d))
            write_json_atomic(ws.root / "chat.json", {})
            chat_store.append(ws, "t1", {"content": "q"}, "a", "m", "M")
            chat_store.rename(ws, "t1", "renamed")
            self.assertEqual(chat_store.get(ws, "t1")["title"], "renamed")
            chat_store.delete(ws, "t1")
            self.assertEqual(chat_store.threads(ws), [])

    def test_same_clock_tick_does_not_alias_threads_or_pinned_answers(self):
        with tempfile.TemporaryDirectory() as d, patch("time.time", return_value=1):
            ws = Workspace(Path(d))
            write_json_atomic(ws.paper_path, {"blocks": [{"id": "p1"}]})
            tids = [chat_store.new_id() for _ in range(10)]
            self.assertEqual(len(set(tids)), 10)
            user = {"content": "q", "anchor": "p1"}
            first = chat_store.append(ws, tids[0], user, "first answer", "m", "M")
            second = chat_store.append(ws, tids[0], user, "second answer", "m", "M")
            self.assertNotEqual(first["id"], second["id"])
            chat_store.pin(ws, tids[0], second["id"])
            self.assertEqual(ws.load("discussion")["entries"][0]["body"], "second answer")

    def test_threads_get_separate_opencode_sessions(self):
        with tempfile.TemporaryDirectory() as d:
            ws = Workspace(Path(d))
            write_json_atomic(ws.root / "chat.json", {})
            ids = iter(["ses_first", "ses_second"])
            first, first_fresh = chat_store.open_thread_session(ws, "t1", "opencode", lambda: next(ids))
            second, second_fresh = chat_store.open_thread_session(ws, "t2", "opencode", lambda: next(ids))
            self.assertTrue(first_fresh)
            self.assertTrue(second_fresh)
            self.assertNotEqual(first, second)
            chat_store.append(ws, "t1", {"content": "q1"}, "a1", "m", "M",
                              engine="opencode", engine_session=first)
            chat_store.append(ws, "t2", {"content": "q2"}, "a2", "m", "M",
                              engine="opencode", engine_session=second)
            self.assertEqual(chat_store.thread_engine_session(ws, "t1", "opencode"), first)
            self.assertEqual(chat_store.thread_engine_session(ws, "t2", "opencode"), second)
            self.assertNotIn("engine_sessions", ws.load("chat"))

    def test_pin_keeps_pdf_page_and_quote(self):
        with tempfile.TemporaryDirectory() as d:
            ws = Workspace(Path(d))
            write_json_atomic(ws.paper_path, {"blocks": [{"id": "p1"}]})
            write_json_atomic(ws.root / "chat.json", {})
            user = {"content": "q", "anchor": "head", "quote": "PDF 原话", "page": 7}
            msg = chat_store.append(ws, "t1", user, "answer", "m", "M")
            self.assertEqual((msg["page"], msg["quote"]), (7, "PDF 原话"))
            chat_store.pin(ws, "t1", msg["id"], page=9)
            entry = ws.load("discussion")["entries"][0]
            self.assertEqual(entry["page"], 7)
            self.assertEqual(entry["quote"], "PDF 原话")

    def test_pin_deduplicates_same_message_and_extracts_anchor_page(self):
        with tempfile.TemporaryDirectory() as d:
            ws = Workspace(Path(d))
            write_json_atomic(ws.paper_path, {"blocks": [{"id": "p6-1"}]})
            write_json_atomic(ws.root / "chat.json", {})
            user = {"content": "q", "anchor": "p6-1", "quote": "原话"}
            msg = chat_store.append(ws, "t1", user, "answer", "m", "M")
            first, created_first = chat_store.pin(ws, "t1", msg["id"], page=2)
            second, created_second = chat_store.pin(ws, "t1", msg["id"], page=2)
            entries = ws.load("discussion")["entries"]
            self.assertTrue(created_first)
            self.assertFalse(created_second)
            self.assertEqual(len(entries), 1)
            self.assertEqual(first["id"], second["id"])
            self.assertEqual(entries[0]["page"], 6)
            self.assertEqual(entries[0]["source_msg_id"], msg["id"])

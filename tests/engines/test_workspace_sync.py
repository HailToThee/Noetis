"""共享聊天工作目录同步与各引擎 PDF-only extract 接入。"""
import io
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from noetis.chat import chat
from noetis.engines import codex_lean, engines, qoder_cli, workspace_sync, zcode_cli


class FakeProc:
    def __init__(self, lines=(), err="", returncode=0):
        self.stdin = io.StringIO()
        self.stdout = iter(lines)
        self.stderr = io.StringIO(err)
        self.returncode = returncode
        self.killed = False

    def poll(self):
        return self.returncode

    def wait(self):
        return self.returncode

    def kill(self):
        self.killed = True


def claude_result(text):
    return [json.dumps({"type": "result", "subtype": "success", "result": text, "usage": {}}) + "\n"]


def seed_paper(root: Path):
    (root / "extract").mkdir(parents=True, exist_ok=True)
    (root / "paper.json").write_text('{"meta":{"title_en":"PDF"},"blocks":[]}', encoding="utf-8")
    (root / "reader.json").write_text('{"notes":{}}', encoding="utf-8")
    (root / "source.pdf").write_bytes(b"%PDF-1.7 original")
    (root / "extract" / "page-001.txt").write_text("page one text", encoding="utf-8")
    (root / "extract" / "page-002.txt").write_text("page two text", encoding="utf-8")
    (root / "extract" / "page-001.chars.json").write_text("[]", encoding="utf-8")


class WorkspaceSyncTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.source = Path(self.tmp.name) / "source"
        self.work = Path(self.tmp.name) / "work"
        seed_paper(self.source)

    def test_incremental_sync_cleans_stale_and_excludes_chars_pdf(self):
        self.work.mkdir()
        (self.work / "stale.txt").write_text("old", encoding="utf-8")
        (self.work / "olddir").mkdir()
        (self.work / "olddir" / "file.txt").write_text("old", encoding="utf-8")
        (self.work / "chat-media").mkdir()
        (self.work / "chat-media" / "keep.png").write_bytes(b"png")
        (self.work / "extract").mkdir()
        (self.work / "extract" / "page-099.txt").write_text("stale", encoding="utf-8")
        (self.work / "extract" / "page-001.chars.json").write_text("[]", encoding="utf-8")
        (self.work / "extract" / "nested").mkdir()
        (self.work / "extract" / "nested" / "page-001.txt").write_text("nested", encoding="utf-8")

        with mock.patch.object(workspace_sync.shutil, "copy2", wraps=workspace_sync.shutil.copy2) as copy:
            returned = workspace_sync.sync_chat_workspace(self.source, self.work)
        self.assertEqual(returned, self.work)
        copied = sorted(Path(call.args[0]).name for call in copy.call_args_list)
        self.assertEqual(copied, ["page-001.txt", "page-002.txt", "paper.json", "reader.json"])
        self.assertEqual((self.work / "extract" / "page-001.txt").read_text(encoding="utf-8"), "page one text")
        self.assertFalse((self.work / "extract" / "page-001.chars.json").exists())
        self.assertFalse((self.work / "source.pdf").exists())
        self.assertFalse((self.work / "stale.txt").exists())
        self.assertFalse((self.work / "olddir").exists())
        self.assertFalse((self.work / "extract" / "page-099.txt").exists())
        self.assertFalse((self.work / "extract" / "nested").exists())
        self.assertEqual((self.work / "chat-media" / "keep.png").read_bytes(), b"png")  # 不误删附件目录

        with mock.patch.object(workspace_sync.shutil, "copy2", wraps=workspace_sync.shutil.copy2) as copy:
            workspace_sync.sync_chat_workspace(self.source, self.work)
        self.assertEqual(copy.call_args_list, [])  # 未变化不重拷

        page = self.source / "extract" / "page-001.txt"
        page.write_text("page one updated", encoding="utf-8")
        old = page.stat()
        os.utime(page, ns=(old.st_atime_ns, old.st_mtime_ns + 1_000_000_000))
        with mock.patch.object(workspace_sync.shutil, "copy2", wraps=workspace_sync.shutil.copy2) as copy:
            workspace_sync.sync_chat_workspace(self.source, self.work)
        self.assertEqual([Path(call.args[0]).name for call in copy.call_args_list], ["page-001.txt"])
        self.assertEqual((self.work / "extract" / "page-001.txt").read_text(encoding="utf-8"), "page one updated")

        (self.source / "extract" / "page-002.txt").unlink()
        workspace_sync.sync_chat_workspace(self.source, self.work)
        self.assertFalse((self.work / "extract" / "page-002.txt").exists())

    def test_zcode_and_qoder_copy_extract_pages_without_chars(self):
        source = Path(self.tmp.name) / "zsource"
        seed_paper(source)
        seen = []

        def popen_z(args, **kwargs):
            cwd = Path(kwargs["cwd"])
            seen.append(("zcode", cwd, (cwd / "extract" / "page-001.txt").read_text(encoding="utf-8"),
                         (cwd / "extract" / "page-001.chars.json").exists()))
            return FakeProc(returncode=0)

        with mock.patch.object(zcode_cli, "path", return_value="zcode"), \
                mock.patch.object(zcode_cli.netcheck, "proxy_env", return_value=None), \
                mock.patch.object(zcode_cli.subprocess, "Popen", side_effect=popen_z), \
                mock.patch.object(engines, "_communicate", return_value=json.dumps({"response": "ok", "projection": {"status": "idle"}})):
            self.assertEqual(zcode_cli.run({"_chat": True}, "q", source, []), "ok")
        self.assertEqual(seen[0][1], Path(seen[0][1]))
        self.assertEqual(seen[0][2], "page one text")
        self.assertFalse(seen[0][3])

        seen.clear()

        def popen_q(args, cwd):
            seen.append(("qoder", Path(cwd), (Path(cwd) / "extract" / "page-001.txt").read_text(encoding="utf-8"),
                         (Path(cwd) / "extract" / "page-001.chars.json").exists()))
            return FakeProc(returncode=0)

        with mock.patch.object(qoder_cli, "path", return_value="qoder"), \
                mock.patch.object(engines, "_popen", side_effect=popen_q), \
                mock.patch.object(engines, "_communicate",
                                  return_value=json.dumps({"type": "result", "subtype": "success", "result": "ok"})):
            self.assertEqual(qoder_cli.run({"_chat": True}, "q", source, []), "ok")
        self.assertEqual(seen[0][2], "page one text")
        self.assertFalse(seen[0][3])

    def test_claude_and_codex_chat_workdirs_receive_extract_pages(self):
        source = Path(self.tmp.name) / "clsource"
        seed_paper(source)
        work = Path(self.tmp.name) / "claude-work"
        captured = {}

        def popen(args, cwd):
            captured["cwd"] = Path(cwd)
            captured["page"] = (Path(cwd) / "extract" / "page-001.txt").read_text(encoding="utf-8")
            captured["chars"] = (Path(cwd) / "extract" / "page-001.chars.json").exists()
            return FakeProc(claude_result("claude ok"))

        with mock.patch.object(engines, "claude_path", return_value="claude"), \
                mock.patch.object(engines, "_popen", side_effect=popen):
            out = "".join(chat._stream_claude(
                {"_workdir": str(work), "_source": str(source), "_chat": True},
                "q", source, threading.Event()))
        self.assertEqual(out, "claude ok")
        self.assertEqual(captured["cwd"], work)
        self.assertEqual(captured["page"], "page one text")
        self.assertFalse(captured["chars"])

        codex_source = Path(self.tmp.name) / "cxsource"
        seed_paper(codex_source)
        codex_work = Path(self.tmp.name) / "codex-work"
        calls = []

        def popen_cx(args, cwd):
            calls.append((list(args), Path(cwd)))
            self.assertEqual((Path(cwd) / "extract" / "page-001.txt").read_text(encoding="utf-8"), "page one text")
            self.assertFalse((Path(cwd) / "extract" / "page-001.chars.json").exists())
            return list(args)

        def communicate_cx(proc, prompt, timeout, cancel):
            Path(proc[proc.index("-o") + 1]).write_text("codex ok", encoding="utf-8")
            return json.dumps({"type": "thread.started", "thread_id": "thr_work"}) + "\n"

        with mock.patch.object(engines, "codex_path", return_value="codex"), \
                mock.patch.object(codex_lean, "args", return_value=[]), \
                mock.patch.object(engines, "_popen", side_effect=popen_cx), \
                mock.patch.object(engines, "_communicate", side_effect=communicate_cx):
            self.assertEqual(engines.run_codex(
                {"_chat": True, "_workdir": str(codex_work), "_source": str(codex_source)},
                "q", codex_source, []), "codex ok")
        self.assertEqual(calls[0][1], codex_work)


if __name__ == "__main__":
    unittest.main()

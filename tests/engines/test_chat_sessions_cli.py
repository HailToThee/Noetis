"""CLI 引擎有状态会话：Claude / Codex 参数、回退与探测。"""
import io
import json
import threading
import unittest
from pathlib import Path
from unittest import mock

from noetis.chat import chat
from noetis.engines import (agent_cli, codebuddy_cli, codex_lean, engines, qoder_cli,
                            zcode_cli)


class RecordStdin:
    def __init__(self):
        self.data = ""

    def write(self, value):
        self.data += value

    def close(self):
        pass


class FakeProc:
    def __init__(self, lines=(), err="", code=0):
        self.stdin = RecordStdin()
        self.stdout = iter(lines)
        self.stderr = io.StringIO(err)
        self.returncode = code

    def poll(self):
        return self.returncode

    def kill(self):
        pass

    def wait(self):
        return self.returncode


def claude_lines(text, session_id=None):
    init = {"type": "system", "subtype": "init", "model": "m"}
    if session_id:
        init["session_id"] = session_id
    result = {"type": "result", "subtype": "success", "result": text, "usage": {}}
    if session_id:
        result["session_id"] = session_id
    return [json.dumps(init) + "\n", json.dumps(result) + "\n"]


class ClaudeSessionTest(unittest.TestCase):
    def run_claude(self, c, procs, text="问题"):
        calls = []
        it = iter(procs)

        def popen(args, cwd):
            proc = next(it)
            calls.append({"args": list(args), "cwd": Path(cwd), "proc": proc})
            return proc

        with mock.patch.object(engines, "claude_path", return_value="claude"), \
                mock.patch.object(engines, "_popen", side_effect=popen):
            out = "".join(chat._stream_claude(c, text, Path("."), threading.Event()))
        for call in calls:
            call["prompt"] = call["proc"].stdin.data
        return out, calls

    def test_fresh_uses_session_id_and_resume_uses_resume_without_no_persistence(self):
        sink = []
        out, calls = self.run_claude({"_session": "sid-1", "_fresh_session": True, "_session_sink": sink,
                                      "model": "opus"}, [FakeProc(claude_lines("首答", "sid-norm"))])
        self.assertEqual(out, "首答")
        args = calls[0]["args"]
        self.assertIn("--session-id", args)
        self.assertEqual(args[args.index("--session-id") + 1], "sid-1")
        self.assertNotIn("--no-session-persistence", args)
        self.assertNotIn("--resume", args)
        self.assertEqual(sink[-1], "sid-norm")  # stream 里的 session_id 写回

        sink = []
        out, calls = self.run_claude({"_session": "sid-1", "_fresh_session": False, "_session_sink": sink},
                                     [FakeProc(claude_lines("追问答"))])
        self.assertEqual(out, "追问答")
        args = calls[0]["args"]
        self.assertIn("--resume", args)
        self.assertEqual(args[args.index("--resume") + 1], "sid-1")
        self.assertNotIn("--session-id", args)
        self.assertNotIn("--no-session-persistence", args)

    def test_stale_resume_rebuilds_uuid_and_uses_fresh_prompt(self):
        sink = []
        procs = [FakeProc([], "No conversation found with session ID: old-sid"), FakeProc(claude_lines("恢复答"))]
        out, calls = self.run_claude({"_session": "old-sid", "_fresh_session": False, "_session_sink": sink,
                                      "_fresh_prompt": "完整历史上下文"}, procs, text="本轮追问")
        self.assertEqual(out, "恢复答")
        self.assertEqual(len(calls), 2)
        first, second = calls
        self.assertIn("--resume", first["args"])
        self.assertIn("--session-id", second["args"])
        new_id = second["args"][second["args"].index("--session-id") + 1]
        self.assertNotEqual(new_id, "old-sid")
        self.assertEqual(second["prompt"], "完整历史上下文")
        self.assertNotIn("--no-session-persistence", second["args"])
        self.assertEqual(sink[0], new_id)

    def test_unknown_session_flag_degrades_to_stateless_with_fresh_prompt(self):
        sink = []
        procs = [FakeProc([], "error: unknown option '--session-id'"),
                 FakeProc(claude_lines("降级答", "ignored-session-id"))]
        out, calls = self.run_claude({"_session": "sid-x", "_fresh_session": True,
                                      "_fresh_prompt": "完整首轮上下文", "_session_sink": sink},
                                     procs, text="本轮")
        self.assertEqual(out, "降级答")
        self.assertEqual(len(calls), 2)
        self.assertIn("--session-id", calls[0]["args"])
        self.assertNotIn("--session-id", calls[1]["args"])
        self.assertNotIn("--resume", calls[1]["args"])
        self.assertIn("--no-session-persistence", calls[1]["args"])
        self.assertEqual(calls[1]["prompt"], "完整首轮上下文")
        # 降级为无状态后必须用 None 通知 handler 清掉失效 UUID，且无状态流里的 session_id 不应回写。
        self.assertEqual(sink, [None])

    def test_translation_run_claude_keeps_no_session_persistence(self):
        calls = []
        captured = {}

        def communicate(proc, text, timeout, cancel):
            captured["args"] = proc
            return json.dumps({"type": "result", "subtype": "success", "result": "译文", "usage": {}})

        def popen(args, cwd):
            calls.append(list(args))
            return list(args)

        with mock.patch.object(engines, "claude_path", return_value="claude"), \
                mock.patch.object(engines, "_popen", side_effect=popen), \
                mock.patch.object(engines, "_communicate", side_effect=communicate):
            self.assertEqual(engines.run_claude({"model": "opus", "lean": True}, "p", Path(".")), "译文")
        self.assertIn("--no-session-persistence", calls[0])
        self.assertNotIn("--session-id", calls[0])
        self.assertNotIn("--resume", calls[0])


class CodexSessionTest(unittest.TestCase):
    def run_once_capture(self, c):
        calls = []

        def popen(args, cwd):
            calls.append({"args": list(args), "cwd": Path(cwd)})
            return list(args)

        def communicate(proc, prompt, timeout, cancel):
            Path(proc[proc.index("-o") + 1]).write_text("回答", encoding="utf-8")
            return json.dumps({"type": "thread.started", "thread_id": "thr_1"}) + "\n"

        with mock.patch.object(engines, "codex_path", return_value="codex"), \
                mock.patch.object(codex_lean, "args", return_value=[]), \
                mock.patch.object(engines, "_popen", side_effect=popen), \
                mock.patch.object(engines, "_communicate", side_effect=communicate):
            out = engines.run_codex(c, "问题", Path("."), [])
        return out, calls

    def test_first_chat_omits_ephemeral_and_captures_thread_id(self):
        sink = []
        out, calls = self.run_once_capture({"_chat": True, "_session_sink": sink})
        self.assertEqual(out, "回答")
        args = calls[0]["args"]
        self.assertEqual(args[:2], ["codex", "exec"])
        self.assertNotIn("--ephemeral", args)
        self.assertIn("--sandbox", args)
        self.assertEqual(sink[-1], "thr_1")

    def test_resume_uses_resume_without_resume_unsupported_flags(self):
        calls = []

        def popen(args, cwd):
            calls.append(list(args))
            return list(args)

        def communicate(proc, prompt, timeout, cancel):
            Path(proc[proc.index("-o") + 1]).write_text("追问回答", encoding="utf-8")
            return json.dumps({"type": "thread.started", "thread_id": "thr_1"}) + "\n"

        with mock.patch.object(engines, "codex_path", return_value="codex"), \
                mock.patch.object(codex_lean, "args", return_value=[]), \
                mock.patch.object(engines, "_popen", side_effect=popen), \
                mock.patch.object(engines, "_communicate", side_effect=communicate):
            out = engines.run_codex({"_chat": True, "_session": "thr_1", "_fresh_session": False},
                                    "追问", Path("."), [])
        self.assertEqual(out, "追问回答")
        args = calls[0]
        self.assertEqual(args[:3], ["codex", "exec", "resume"])
        self.assertEqual(args[-1], "-")
        self.assertEqual(args[-2], "thr_1")
        self.assertLess(args.index("--json"), args.index("thr_1"))
        self.assertLess(args.index("--skip-git-repo-check"), args.index("thr_1"))
        self.assertIn("-c", args)
        self.assertIn('sandbox_mode="read-only"', args)
        self.assertNotIn("--sandbox", args)
        self.assertNotIn("--color", args)
        self.assertNotIn("--ephemeral", args)
        self.assertIn("--json", args)

    def test_translation_keeps_ephemeral(self):
        out, calls = self.run_once_capture({})
        self.assertEqual(out, "回答")
        self.assertIn("--ephemeral", calls[0]["args"])
        self.assertIn("--sandbox", calls[0]["args"])

    def test_resume_failure_retries_fresh_with_fresh_prompt_and_new_session(self):
        seen = []
        replies = [("", json.dumps({"type": "error", "message": "session not found"})),
                   ("新回答", json.dumps({"type": "thread.started", "thread_id": "thr_new"}))]

        def once(exe, c, prompt, cwd, images, cancel, extra):
            seen.append((dict(c), prompt))
            return replies[len(seen) - 1]

        sink = []
        with mock.patch.object(engines, "codex_path", return_value="codex"), \
                mock.patch.object(codex_lean, "args", return_value=[]), \
                mock.patch.object(engines, "_codex_once", side_effect=once):
            out = engines.run_codex(
                {"_chat": True, "_session": "old-thread", "_fresh_session": False,
                 "_fresh_prompt": "完整首轮上下文", "_session_sink": sink},
                "本轮追问", Path("."), [])
        self.assertEqual(out, "新回答")
        self.assertEqual(len(seen), 2)
        self.assertEqual(seen[0][0].get("_session"), "old-thread")
        self.assertEqual(seen[1][0].get("_session"), "")
        self.assertTrue(seen[1][0].get("_fresh_session"))
        self.assertEqual(seen[1][1], "完整首轮上下文")
        self.assertEqual(sink[-1], "thr_new")

    def test_help_probes_are_verified_and_other_cli_engines_stay_stateless(self):
        engines._command_help.cache_clear()
        engines._claude_help.cache_clear()
        with mock.patch.object(engines.subprocess, "run",
                               return_value=mock.Mock(returncode=0, stdout="Usage: codex exec resume [SESSION_ID]")):
            self.assertTrue(engines.codex_supports_session("codex"))
        engines._command_help.cache_clear()
        with mock.patch.object(engines.subprocess, "run",
                               return_value=mock.Mock(returncode=0, stdout="archive a session by id")):
            self.assertTrue(engines.codex_supports_archive("codex"))
        engines._command_help.cache_clear()
        engines._claude_help.cache_clear()
        with mock.patch.object(engines.subprocess, "run", side_effect=OSError("missing")):
            self.assertFalse(engines.archive_codex_session("codex", "sid"))
            self.assertFalse(engines.codex_supports_archive("codex"))
            self.assertTrue(engines.claude_supports_session("claude"))  # 探测失败按兼容尝试
        with mock.patch.object(codebuddy_cli, "_help", return_value="--session-id --resume"):
            self.assertTrue(codebuddy_cli.supports_session("codebuddy"))
            args = codebuddy_cli.build_args({"_chat": True, "_session": "s1", "_fresh_session": True})
            self.assertIn("--session-id", args)
            self.assertNotIn("--no-session-persistence", args)
            args = codebuddy_cli.build_args({"_chat": True, "_session": "s1", "_fresh_session": False})
            self.assertEqual(args[args.index("--resume") + 1], "s1")
            self.assertNotIn("--no-session-persistence", args)
        with mock.patch.object(codebuddy_cli, "_help", return_value="no session flags"):
            self.assertFalse(codebuddy_cli.supports_session("codebuddy"))
            args = codebuddy_cli.build_args({"_chat": True})
            self.assertIn("--no-session-persistence", args)
            self.assertNotIn("--session-id", args)
        for module in (zcode_cli, qoder_cli):
            with mock.patch.object(module, "_help", return_value="--resume --session-id"):
                self.assertFalse(module.supports_session("cli"))
        with mock.patch.object(agent_cli, "_help", return_value="--resume --session-id"):
            self.assertFalse(agent_cli.supports_session("grok", "grok"))
        self.assertFalse(engines.option_unknown(engines.EngineError("network down")))


if __name__ == "__main__":
    unittest.main()

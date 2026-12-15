"""Direct OpenCode calls must not depend on an Noetis-specific agent."""
import json
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from noetis.engines import engines, opencode_cli, usage


class OpenCodeRuntimeTest(unittest.TestCase):
    def test_dsml_tool_markup_is_not_shown_as_text(self):
        events = [
            {"type": "text", "part": {"id": "a", "text": '< | DSML | calls>\n< | DSML | invoke name="bash">\n< | DSML | parameter name="command" string="true">ls -la</ | DSML | parameter>\n</ | DSML | invoke>\n</ | DSML | calls>'}},
            {"type": "text", "part": {"id": "b", "text": "这是真正的回答。"}},
        ]
        text, error, used = opencode_cli.parse("\n".join(json.dumps(event) for event in events))
        self.assertEqual(text, "这是真正的回答。")
        self.assertEqual(error, "")
        self.assertEqual(opencode_cli.strip_protocol("正常文字"), "正常文字")

    def test_multi_step_usage_keeps_last_context_snapshot(self):
        events = [
            {"type": "step_finish", "part": {"tokens": {"input": 100, "output": 10, "reasoning": 2, "cache": {"read": 50, "write": 5}}}},
            {"type": "step_finish", "part": {"tokens": {"input": 300, "output": 20, "cache": {"read": 200, "write": 0}}}},
        ]
        text, error, used = opencode_cli.parse("\n".join(json.dumps(event) for event in events))
        self.assertEqual(text, "")
        self.assertEqual(error, "")
        self.assertEqual((used["input"], used["cached"], used["output"]), (655, 250, 32))
        self.assertEqual(used["last_context"], {"cached": 200, "fresh": 300, "output": 20})
        meter = usage.Meter("opencode")
        meter.add(**{key: value for key, value in used.items() if key != "last_context"}, context=used["last_context"])
        snap = meter.snapshot()
        self.assertEqual((snap["input"], snap["cached"], snap["output"]), (655, 250, 32))
        self.assertEqual(snap["context"], {"cached": 200, "fresh": 300, "output": 20})

    def test_dsml_only_answer_retries_once_without_tools(self):
        raw = json.dumps({"type": "text", "part": {"id": "a", "text": "< | DSML | calls>\n< | DSML | invoke name=\"bash\">\n</ | DSML | calls>"}})
        prompts = []

        def once(exe, c, prompt, source, images, cancel, work):
            prompts.append(prompt)
            if len(prompts) == 1:
                return "", "", {"input": 0, "output": 0, "cached": 0}, raw
            return "直接回答。", "", {"input": 0, "output": 0, "cached": 0}, ""

        with patch.object(opencode_cli, "path", return_value="opencode"), \
             patch.object(opencode_cli, "_once", side_effect=once):
            self.assertEqual(opencode_cli.run({"_chat": True}, "问题", Path.cwd(), []), "直接回答。")
        self.assertEqual(len(prompts), 2)
        self.assertIn("不要调用任何工具", prompts[1])

    def test_stale_agent_session_restarts_with_new_id(self):
        calls = []

        def once(exe, c, prompt, source, images, cancel, work):
            calls.append(c["_session"])
            if len(calls) == 1:
                return "", 'Agent not found: "noetis-chat"', {"input": 0, "output": 0, "cached": 0}, ""
            return "答案", "", {"input": 0, "output": 0, "cached": 0}, ""

        sink = []
        with patch.object(opencode_cli, "path", return_value="opencode"), \
             patch.object(opencode_cli, "_once", side_effect=once):
            text = opencode_cli.run({"_chat": True, "_session": "ses_old", "_session_sink": sink},
                                    "问题", Path.cwd(), [])
        self.assertEqual(text, "答案")
        self.assertEqual(calls[0], "ses_old")
        self.assertTrue(calls[1].startswith("ses_"))
        self.assertEqual(sink[-1], calls[1])

    def test_missing_agent_falls_back_without_agent_flag(self):
        calls = []

        def once(exe, c, prompt, source, images, cancel, work):
            calls.append(bool(c.get("_no_agent")))
            if len(calls) == 1:
                return "", 'Agent not found: "noetis-chat"', {"input": 0, "output": 0, "cached": 0}, ""
            return "答案", "", {"input": 0, "output": 0, "cached": 0}, ""

        with patch.object(opencode_cli, "path", return_value="opencode"), \
             patch.object(opencode_cli, "_once", side_effect=once):
            text = opencode_cli.run({"_chat": True}, "问题", Path.cwd(), [])
        self.assertEqual(text, "答案")
        self.assertEqual(calls, [False, True])

    def test_prompt_is_sent_directly_without_registering_or_selecting_an_agent(self):
        seen = []

        def start(args, **kwargs):
            root = Path(kwargs["cwd"])
            seen.append(root)
            config = json.loads(kwargs["env"]["OPENCODE_CONFIG_CONTENT"])
            self.assertNotIn("agent", config)
            rules = json.loads(kwargs["env"]["OPENCODE_PERMISSION"])
            self.assertEqual(rules["*"], "deny")
            self.assertEqual(rules["shell"], "deny")
            self.assertEqual(config["permission"], rules)
            self.assertFalse((root / ".opencode").exists())
            agent_config = json.loads((root / "opencode.json").read_text(encoding="utf-8"))
            self.assertIn("noetis-translate", agent_config["agents"])
            self.assertIn("noetis-chat", agent_config["agents"])
            self.assertEqual(Path(kwargs["env"]["PWD"]), root.resolve())
            self.assertEqual(args, ["opencode", "run", "--format", "json", "--title", "Noetis translation",
                                    "--agent", "noetis-translate"])
            return Mock(poll=Mock(return_value=0))

        with patch.object(opencode_cli, "path", return_value="opencode"), \
             patch.object(opencode_cli, "supports_archived", return_value=False), \
             patch.object(opencode_cli.subprocess, "Popen", side_effect=start), \
             patch.object(engines, "_communicate", return_value='{"type":"text","part":{"text":"translated"}}') as communicate:
            self.assertEqual(opencode_cli.run({}, "task", Path.cwd(), []), "translated")
            self.assertEqual(communicate.call_args.args[1], "task")
        self.assertTrue(seen)
        self.assertFalse(seen[0].exists())

    def test_failed_call_waits_for_process_exit_before_removing_workdir(self):
        seen = []
        proc = Mock(poll=Mock(return_value=None))

        def start(args, **kwargs):
            root = Path(kwargs["cwd"])
            seen.append(root)
            proc.wait.side_effect = lambda: self.assertTrue(root.exists())
            return proc

        with patch.object(opencode_cli, "path", return_value="opencode"), \
             patch.object(opencode_cli.subprocess, "Popen", side_effect=start), \
             patch.object(engines, "_communicate", side_effect=engines.EngineError("timeout")):
            with self.assertRaisesRegex(engines.EngineError, "timeout"):
                opencode_cli.run({}, "task", Path.cwd(), [])
        proc.kill.assert_called_once_with()
        proc.wait.assert_called_once_with()
        self.assertFalse(seen[0].exists())

    def test_runtime_does_not_disable_provider_config_or_user_login(self):
        with patch.dict(opencode_cli.os.environ, {"XDG_CONFIG_HOME": "existing-config"}):
            env = opencode_cli.environment()
            config = json.loads(env["OPENCODE_CONFIG_CONTENT"])
            self.assertNotIn("provider", config)
            self.assertEqual(env["XDG_CONFIG_HOME"], "existing-config")
            rules = json.loads(env["OPENCODE_PERMISSION"])
            self.assertEqual(rules["*"], "deny")
            self.assertEqual(rules["shell"], "deny")
            self.assertEqual(config["permission"], rules)

    def test_resolve_model_applies_reasoning_effort_to_variant_models(self):
        self.assertEqual(
            opencode_cli.resolve_model("opencode-go/deepseek-v4.1-flash#default", "none"),
            "opencode-go/deepseek-v4.1-flash#none",
        )
        self.assertEqual(
            opencode_cli.resolve_model("opencode-go/deepseek-v4.1-flash#default", "low"),
            "opencode-go/deepseek-v4.1-flash#low",
        )
        self.assertEqual(
            opencode_cli.resolve_model("opencode-go/deepseek-v4.1-flash", "none"),
            "opencode-go/deepseek-v4.1-flash",
        )
        args = opencode_cli.build_args("opencode", {"model": "opencode-go/deepseek-v4.1-flash#default", "reasoning_effort": "none"}, [])
        self.assertEqual(args[args.index("--model") + 1], "opencode-go/deepseek-v4.1-flash#none")

    def test_stream_yields_incremental_deltas_and_records_usage(self):
        import io
        lines = [
            json.dumps({"type": "text", "part": {"id": "p1", "text": "第一句"}}) + "\n",
            json.dumps({"type": "text", "part": {"id": "p1", "text": "第一句，继续"}}) + "\n",
            json.dumps({"type": "text", "part": {"id": "p2", "text": "第二段"}}) + "\n",
            json.dumps({"type": "step_finish", "part": {"tokens": {"input": 120, "output": 30, "reasoning": 5, "cache": {"read": 80, "write": 0}}}}) + "\n",
        ]
        proc = Mock(
            stdin=io.StringIO(),
            stdout=iter(lines),
            stderr=io.StringIO(""),
            poll=Mock(return_value=0),
            wait=Mock(return_value=0),
        )
        meter = usage.Meter("opencode")
        with patch.object(opencode_cli, "path", return_value="opencode"), \
             patch.object(opencode_cli.subprocess, "Popen", return_value=proc):
            pieces = list(opencode_cli.stream({"_chat": True}, "问题", Path.cwd(), [], meter=meter))
        self.assertEqual(pieces, ["第一句", "，继续", "\n\n", "第二段"])
        snap = meter.snapshot()
        self.assertEqual((snap["input"], snap["cached"], snap["output"]), (200, 80, 35))
        self.assertEqual(snap["context"], {"cached": 80, "fresh": 120, "output": 35})

    def test_stream_retries_stale_session_before_emitting(self):
        import io
        calls = []

        def fake_popen(args, **kwargs):
            calls.append(args)
            if len(calls) == 1:
                out = [json.dumps({"type": "error", "error": {"message": "Session not found"}}) + "\n"]
            else:
                out = [json.dumps({"type": "text", "part": {"id": "p1", "text": "恢复回答"}}) + "\n"]
            return Mock(stdin=io.StringIO(), stdout=iter(out), stderr=io.StringIO(""),
                        poll=Mock(return_value=0), wait=Mock(return_value=0))

        sink = []
        with patch.object(opencode_cli, "path", return_value="opencode"), \
             patch.object(opencode_cli, "supports_session", return_value=True), \
             patch.object(opencode_cli.subprocess, "Popen", side_effect=fake_popen):
            pieces = list(opencode_cli.stream({"_chat": True, "_session": "ses_old", "_session_sink": sink},
                                              "问题", Path.cwd(), []))
        self.assertEqual(pieces, ["恢复回答"])
        self.assertEqual(len(calls), 2)
        self.assertTrue(sink and sink[-1].startswith("ses_") and sink[-1] != "ses_old")

    def test_stream_falls_back_when_variant_unavailable(self):
        import io
        seen_models = []

        def fake_popen(args, **kwargs):
            seen_models.append(args[args.index("--model") + 1])
            if len(seen_models) == 1:
                out = [json.dumps({"type": "error", "error": {"message": "Variant unavailable for opencode-go/deepseek-v4.1-flash: none"}}) + "\n"]
            else:
                out = [json.dumps({"type": "text", "part": {"id": "p1", "text": "已自动降级到 low 档回答"}}) + "\n"]
            return Mock(stdin=io.StringIO(), stdout=iter(out), stderr=io.StringIO(""),
                        poll=Mock(return_value=0), wait=Mock(return_value=0))

        with patch.object(opencode_cli, "path", return_value="opencode"), \
             patch.object(opencode_cli.subprocess, "Popen", side_effect=fake_popen):
            pieces = list(opencode_cli.stream(
                {"_chat": True, "model": "opencode-go/deepseek-v4.1-flash#default", "reasoning_effort": "none"},
                "问题", Path.cwd(), [],
            ))
        self.assertEqual(pieces, ["已自动降级到 low 档回答"])
        self.assertEqual(seen_models, ["opencode-go/deepseek-v4.1-flash#none", "opencode-go/deepseek-v4.1-flash#low"])

    def test_sync_chat_files_copies_extract_without_chars_and_removes_stale(self):
        import os
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source"
            work = Path(directory) / "work"
            (source / "extract").mkdir(parents=True)
            work.mkdir()
            (source / "paper.json").write_text('{"blocks": []}', encoding="utf-8")
            (source / "reader.json").write_text('{"notes": {}}', encoding="utf-8")
            (source / "extract" / "page-001.txt").write_text("first page", encoding="utf-8")
            (source / "extract" / "page-002.txt").write_text("second page", encoding="utf-8")
            (source / "extract" / "page-001.chars.json").write_text("[]", encoding="utf-8")
            opencode_cli._sync_chat_files(source, work)
            self.assertEqual((work / "paper.json").read_text(encoding="utf-8"), '{"blocks": []}')
            self.assertEqual((work / "reader.json").read_text(encoding="utf-8"), '{"notes": {}}')
            self.assertEqual((work / "extract" / "page-001.txt").read_text(encoding="utf-8"), "first page")
            self.assertEqual((work / "extract" / "page-002.txt").read_text(encoding="utf-8"), "second page")
            self.assertFalse((work / "extract" / "page-001.chars.json").exists())
            # 目标目录里的过期页、误放的 chars.json 和子目录都要清掉。
            (work / "extract" / "page-009.txt").write_text("stale", encoding="utf-8")
            (work / "extract" / "page-002.chars.json").write_text("[]", encoding="utf-8")
            (work / "extract" / "nested").mkdir()
            (work / "extract" / "nested" / "page-001.txt").write_text("nested", encoding="utf-8")
            # 只重传大小或 mtime 变了的文件。
            page = source / "extract" / "page-001.txt"
            page.write_text("first page updated", encoding="utf-8")
            old = page.stat()
            os.utime(page, ns=(old.st_atime_ns, old.st_mtime_ns + 1_000_000_000))
            with patch.object(opencode_cli.shutil, "copy2", wraps=opencode_cli.shutil.copy2) as copy:
                opencode_cli._sync_chat_files(source, work)
            copied = [Path(call.args[0]).name for call in copy.call_args_list]
            self.assertEqual(copied, ["page-001.txt"])
            self.assertEqual((work / "extract" / "page-001.txt").read_text(encoding="utf-8"), "first page updated")
            self.assertFalse((work / "extract" / "page-009.txt").exists())
            self.assertFalse((work / "extract" / "page-002.chars.json").exists())
            self.assertFalse((work / "extract" / "nested").exists())
            # 源页删除后目标同步删除；源里的 chars.json 永远不会被带过去。
            (source / "extract" / "page-002.txt").unlink()
            opencode_cli._sync_chat_files(source, work)
            self.assertFalse((work / "extract" / "page-002.txt").exists())
            self.assertEqual((source / "extract" / "page-001.chars.json").read_text(encoding="utf-8"), "[]")
            self.assertFalse((work / "extract" / "page-001.chars.json").exists())

    def test_context_window_is_resolved_from_opencode_model_list(self):
        import io
        opencode_cli.model_context_windows.cache_clear()
        payload = json.dumps({
            "data": [
                {"providerID": "opencode-go", "id": "deepseek-v4.1-flash", "limit": {"context": 1000000, "output": 384000}},
                {"providerID": "opencode-go", "id": "hy4-flash", "limit": {"context": 1048576}},
            ]
        })
        lines = [
            json.dumps({"type": "text", "part": {"id": "p1", "text": "回答"}}) + "\n",
            json.dumps({"type": "step_finish", "part": {"tokens": {"input": 1000, "output": 200, "cache": {"read": 24000, "write": 0}}}}) + "\n",
        ]
        proc = Mock(stdin=io.StringIO(), stdout=iter(lines), stderr=io.StringIO(""),
                    poll=Mock(return_value=0), wait=Mock(return_value=0))
        meter = usage.Meter("opencode")
        with patch.object(opencode_cli, "path", return_value="opencode"), \
             patch.object(opencode_cli.subprocess, "run", return_value=Mock(returncode=0, stdout=payload)), \
             patch.object(opencode_cli.subprocess, "Popen", return_value=proc):
            pieces = list(opencode_cli.stream(
                {"_chat": True, "model": "opencode-go/deepseek-v4.1-flash#default"},
                "问题", Path.cwd(), [], meter=meter,
            ))
        self.assertEqual(pieces, ["回答"])
        self.assertEqual(meter.snapshot()["context_window"], 1000000)
        opencode_cli.model_context_windows.cache_clear()

    def test_build_args_includes_archived_when_supported(self):
        with patch.object(opencode_cli, "supports_archived", return_value=True), \
             patch.object(opencode_cli, "supports_session", return_value=True):
            args = opencode_cli.build_args("opencode", {"_chat": True, "_session": "ses_abc", "_title": "Noetis · Paper"}, [])
        self.assertEqual(
            args,
            ["opencode", "run", "--format", "json", "--title", "Noetis · Paper", "--archived",
             "--agent", "noetis-chat", "--session", "ses_abc"],
        )

    def test_stream_falls_back_without_archived_if_cli_rejects_flag(self):
        import io
        seen_args = []

        def fake_popen(args, **kwargs):
            seen_args.append(list(args))
            if "--archived" in args:
                out = [json.dumps({"type": "error", "error": {"message": "unknown flag: --archived"}}) + "\n"]
            else:
                out = [json.dumps({"type": "text", "part": {"id": "p1", "text": "兼容旧版回答"}}) + "\n"]
            return Mock(stdin=io.StringIO(), stdout=iter(out), stderr=io.StringIO(""),
                        poll=Mock(return_value=0), wait=Mock(return_value=0))

        with patch.object(opencode_cli, "path", return_value="opencode"), \
             patch.object(opencode_cli, "supports_archived", return_value=True), \
             patch.object(opencode_cli.subprocess, "Popen", side_effect=fake_popen):
            pieces = list(opencode_cli.stream({"_chat": True}, "问题", Path.cwd(), []))
        self.assertEqual(pieces, ["兼容旧版回答"])
        self.assertEqual(len(seen_args), 2)
        self.assertIn("--archived", seen_args[0])
        self.assertNotIn("--archived", seen_args[1])

"""Tests for Antigravity (agy) and OpenCode CLI model catalog fetching."""
from __future__ import annotations

import types
import unittest
from unittest.mock import patch

from noetis.app import cli_models


class CliModelsCatalogTests(unittest.TestCase):
    def setUp(self):
        with cli_models._cli_cache_lock:
            cli_models._cli_cache.clear()

    def tearDown(self):
        with cli_models._cli_cache_lock:
            cli_models._cli_cache.clear()

    def test_parse_agy_models_handles_tab_names_and_ignores_noise(self):
        raw = (
            "Fetching available models...\n"
            "\x1b[32mgemini-4-neon-high\x1b[0m\tGemini Neon (High)\n"
            "claude-opus-5-5-high\tClaude Opus 5.5 (High)\n"
            "gemini-4-neon-high\tDuplicate Ignored\n"
            "Not a valid model line\n"
        )
        rows = cli_models._parse_agy_models(raw)
        self.assertEqual(rows, [
            {"id": "gemini-4-neon-high", "name": "Gemini Neon (High)", "desc": ""},
            {"id": "claude-opus-5-5-high", "name": "Claude Opus 5.5 (High)", "desc": ""},
        ])

    def test_parse_opencode_models_parses_provider_slash_models(self):
        raw = (
            "opencode-go/deepseek-v4.1-flash\n"
            "opencode-go/claude-haiku-5-5\n"
            "opencode-go/deepseek-v4.1-flash\n"
            "warning: ignoring something\n"
            "\n"
        )
        rows = cli_models._parse_opencode_models(raw)
        self.assertEqual(rows, [
            {"id": "opencode-go/deepseek-v4.1-flash", "name": "opencode-go/deepseek-v4.1-flash", "desc": ""},
            {"id": "opencode-go/claude-haiku-5-5", "name": "opencode-go/claude-haiku-5-5", "desc": ""},
        ])

    def test_listing_probes_agy_and_opencode_with_cache_and_fresh(self):
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append(cmd)
            if "agy" in cmd[0]:
                return types.SimpleNamespace(returncode=0, stdout="gemini-4-neon-high\tGemini Neon (High)\n")
            return types.SimpleNamespace(returncode=0, stdout="opencode-go/gpt-6-luna\n")

        cfg = {"codex": {}, "agy": {}, "opencode": {}}
        with patch.object(cli_models, "claude", return_value={"default": "", "models": []}), \
             patch.object(cli_models, "codex", return_value={"default": "", "models": []}), \
             patch.object(cli_models.engines.agent_cli, "path", return_value="/usr/local/bin/agy"), \
             patch.object(cli_models.engines.opencode_cli, "path", return_value="/usr/local/bin/opencode"), \
             patch.object(cli_models.subprocess, "run", side_effect=fake_run):
            first = cli_models.listing(None, fresh=False, cfg=cfg)
            self.assertEqual(first["agy"]["models"][0]["id"], "gemini-4-neon-high")
            self.assertEqual(first["agy"]["models"][0]["name"], "Gemini Neon (High)")
            self.assertEqual(first["opencode"]["models"][0]["id"], "opencode-go/gpt-6-luna")
            self.assertEqual(len(calls), 2)

            # Second call within TTL hits cache
            second = cli_models.listing(None, fresh=False, cfg=cfg)
            self.assertEqual(len(calls), 2)
            self.assertEqual(second["agy"]["models"][0]["id"], "gemini-4-neon-high")

            # Calling listing() without cfg still returns cached catalogs without spawning subprocess
            cached_only = cli_models.listing(None, fresh=False, cfg=None)
            self.assertEqual(len(calls), 2)
            self.assertEqual(cached_only["opencode"]["models"][0]["id"], "opencode-go/gpt-6-luna")

            # fresh=True re-probes both CLIs
            cli_models.listing(None, fresh=True, cfg=cfg)
            self.assertEqual(len(calls), 4)


if __name__ == "__main__":
    unittest.main()

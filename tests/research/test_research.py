import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from noetis.agent import mcp_server, tools as agent_tools
from noetis.app import config
from noetis.engines import opencode_cli
from noetis.library.library import Library
from noetis.research import literature, runner, store, tools as research_tools


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=str(repo), check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(repo), check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=str(repo), check=True)
    (repo / "train.py").write_text("print('NOETIS_METRICS: {\"val_loss\": 2.0, \"acc\": 0.5}')\n", encoding="utf-8")
    subprocess.run(["git", "add", "train.py"], cwd=str(repo), check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=str(repo), check=True)


class ResearchTests(unittest.TestCase):
    def test_research_system_prompt_keeps_the_researchers_language(self):
        """中文提问不能因为系统提示词和检索到的论文是英文就被答成英文。"""
        self.assertIn("Reply in the language of the researcher's latest request",
                      research_tools.RESEARCH_SYSTEM_PROMPT)
        self.assertIn("never switch to English", research_tools.RESEARCH_SYSTEM_PROMPT)

    def test_git_worktree_experiment_tree_metrics_diff_and_mcp(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            _init_git_repo(repo)
            home = root / "home"
            lib = Library(root / "lib")
            lib.root.mkdir(parents=True, exist_ok=True)

            with mock.patch.object(config, "HOME", home):
                proj = store.create_project("TTT Study", description="Test worktree", repo_path=str(repo))
                pid = proj["id"]

                # Create baseline worktree via MCP tool inside an active research run
                events = []
                run_token = agent_tools.start_run(events.append, research_project_id=pid, max_steps=20)
                try:
                    listed = mcp_server.handle_message(lib, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, run_id=run_token)
                    names = [t["name"] for t in listed["result"]["tools"]]
                    self.assertIn("academic_search", names)
                    self.assertIn("experiment_create_worktree", names)
                    self.assertIn("worktree_write", names)

                    r1 = mcp_server.handle_message(lib, {
                        "jsonrpc": "2.0", "id": 2, "method": "tools/call",
                        "params": {"name": "experiment_create_worktree", "arguments": {"name": "baseline", "hypothesis": "base run"}},
                    }, run_id=run_token)
                    self.assertFalse(r1["result"]["isError"])
                    base_run = json.loads(r1["result"]["content"][0]["text"])
                    self.assertTrue(Path(base_run["worktree_path"]).is_dir())

                    # Run baseline command and verify NOETIS_METRICS auto-parsing
                    r2 = mcp_server.handle_message(lib, {
                        "jsonrpc": "2.0", "id": 3, "method": "tools/call",
                        "params": {"name": "experiment_run", "arguments": {"run_id": base_run["id"], "command": "python3 train.py", "wait": True}},
                    }, run_id=run_token)
                    self.assertFalse(r2["result"]["isError"])
                    run_out = json.loads(r2["result"]["content"][0]["text"])
                    self.assertEqual(run_out["status"], "done")
                    self.assertEqual(run_out["metrics"]["val_loss"], 2.0)

                    # Create child ablation branch, edit code inside isolated worktree, verify path jail + diff + metric delta
                    r3 = mcp_server.handle_message(lib, {
                        "jsonrpc": "2.0", "id": 4, "method": "tools/call",
                        "params": {"name": "experiment_create_worktree", "arguments": {"name": "ablation", "parent_run_id": base_run["id"]}},
                    }, run_id=run_token)
                    child_run = json.loads(r3["result"]["content"][0]["text"])

                    # Path escape must be rejected
                    bad = mcp_server.handle_message(lib, {
                        "jsonrpc": "2.0", "id": 5, "method": "tools/call",
                        "params": {"name": "worktree_write", "arguments": {"run_id": child_run["id"], "path": "../escape.txt", "content": "nope"}},
                    }, run_id=run_token)
                    self.assertTrue(bad["result"]["isError"])

                    # Valid write inside worktree
                    ok_w = mcp_server.handle_message(lib, {
                        "jsonrpc": "2.0", "id": 6, "method": "tools/call",
                        "params": {"name": "worktree_write", "arguments": {
                            "run_id": child_run["id"], "path": "train.py",
                            "content": "print('NOETIS_METRICS: {\"val_loss\": 1.5, \"acc\": 0.75}')\n",
                        }},
                    }, run_id=run_token)
                    self.assertFalse(ok_w["result"]["isError"])

                    # Run child experiment and verify main repo is untouched
                    mcp_server.handle_message(lib, {
                        "jsonrpc": "2.0", "id": 7, "method": "tools/call",
                        "params": {"name": "experiment_run", "arguments": {"run_id": child_run["id"], "command": "python3 train.py", "wait": True}},
                    }, run_id=run_token)
                    self.assertIn("2.0", (repo / "train.py").read_text(encoding="utf-8"))

                    diff = runner.get_diff(pid, child_run["id"])
                    self.assertTrue(diff["is_git"])
                    self.assertIn("1.5", diff["diff"])

                    tree = runner.build_tree(pid)
                    child_node = next(n for n in tree["nodes"] if n["id"] == child_run["id"])
                    self.assertEqual(child_node["parent_id"], base_run["id"])
                    self.assertEqual(child_node["metric_deltas"]["val_loss"], -0.5)
                    self.assertEqual(child_node["metric_deltas"]["acc"], 0.25)
                finally:
                    agent_tools.end_run(run_token)

    def test_academic_search_deduplicates_across_providers(self):
        fake_arxiv = [{"source": "arxiv", "title": "RoboDemo", "arxiv_id": "2611.32256", "doi": "", "url": "https://arxiv.org/abs/2611.32256"}]
        fake_s2 = [
            {"source": "semantic_scholar", "title": "RoboDemo", "arxiv_id": "2611.32256", "doi": "", "url": "https://arxiv.org/abs/2611.32256"},
            {"source": "semantic_scholar", "title": "WAM-TTT", "arxiv_id": "2607.06988", "doi": "", "url": "https://arxiv.org/abs/2607.06988"},
        ]
        with mock.patch.object(literature, "search_arxiv", return_value=fake_arxiv), \
             mock.patch.object(literature, "search_semantic_scholar", return_value=fake_s2), \
             mock.patch.object(literature, "search_openalex", return_value=[]):
            res = literature.search("TTT manipulation", source="all", limit=5)
            self.assertEqual([r["title"] for r in res["results"]], ["RoboDemo", "WAM-TTT"])

    def test_opencode_research_write_permissions_are_isolated_from_regular_chat(self):
        mcp = {"url": "http://127.0.0.1:9999/mcp", "headers": {"X-Token": "tok"}}
        ro_perms = json.loads(opencode_cli.environment(chat=True, mcp=mcp, research_write=False)["OPENCODE_PERMISSION"])
        rw_perms = json.loads(opencode_cli.environment(chat=True, mcp=mcp, research_write=True)["OPENCODE_PERMISSION"])
        self.assertEqual(ro_perms["bash"], "deny")
        self.assertEqual(ro_perms["write"], "deny")
        self.assertEqual(rw_perms["bash"], "allow")
        self.assertEqual(rw_perms["write"], "allow")
        self.assertEqual(rw_perms["edit"], "allow")
        self.assertEqual(rw_perms["experiment_create_worktree"], "allow")

    def test_research_api_projects_endpoint_returns_models_and_playbooks(self):
        from noetis.server import research_api

        class _FakeApp:
            token = "tok123"

        class _FakeHandler:
            app = _FakeApp()
            status = None
            payload = None

            def _json(self, code, obj):
                self.status = code
                self.payload = obj

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(config, "HOME", Path(tmp)):
                h = _FakeHandler()
                handled = research_api.handle_get(h, "/api/research/projects", "")
                self.assertTrue(handled)
                self.assertEqual(h.status, 200)
                self.assertIsInstance(h.payload["models"], list)
                self.assertIsInstance(h.payload["default_model"], str)
                self.assertGreaterEqual(len(h.payload["playbooks"]), 4)
                self.assertEqual(h.payload["token"], "tok123")


if __name__ == "__main__":
    unittest.main()

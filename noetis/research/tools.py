"""AutoResearch-specific tools (academic search, Git worktree experiments, sandboxed file ops) and playbooks."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from . import literature, runner, store

PLAYBOOKS: dict[str, dict[str, str]] = {
    "literature_review": {
        "id": "literature_review",
        "title": "文献综述",
        "prompt": (
            "Playbook: Literature Review.\n"
            "1. Search both the user's local Noetis library (`library_search`) and external databases "
            "(`academic_search` across arXiv/Semantic Scholar/OpenAlex).\n"
            "2. Read key local papers (`library_read_paper`) or browse project pages (`browser_navigate`/`browser_state`).\n"
            "3. Produce a structured synthesis: problem landscape, taxonomy/comparison table, key trade-offs, and actionable research gaps with citations."
        ),
    },
    "reproduce_paper": {
        "id": "reproduce_paper",
        "title": "论文复现",
        "prompt": (
            "Playbook: Reproduce Paper.\n"
            "1. Read the target paper's architecture, training setup, and evaluation details (`library_read_paper`).\n"
            "2. Create an isolated experiment worktree (`experiment_create_worktree`) for the baseline reproduction.\n"
            "3. Inspect and adapt code inside that worktree, run the experiment (`experiment_run`), log exact metrics "
            "(`experiment_log_metrics`), and report discrepancies vs. the paper."
        ),
    },
    "design_ablation": {
        "id": "design_ablation",
        "title": "消融实验",
        "prompt": (
            "Playbook: Design & Run Ablation.\n"
            "1. Inspect the current Experiment Tree (`experiment_tree`) and baseline diff/metrics.\n"
            "2. Propose focused ablation hypotheses and create child Git worktrees branching from the baseline (`parent_run_id`).\n"
            "3. Implement each minimal change, run experiments, record quantitative metrics (`experiment_log_metrics`), and compare deltas."
        ),
    },
    "compare_runs": {
        "id": "compare_runs",
        "title": "实验对比与分析",
        "prompt": (
            "Playbook: Compare Runs & Visualize.\n"
            "1. Inspect `experiment_tree`, `experiment_diff`, and `experiment_status` logs across branches.\n"
            "2. Build a crisp comparison table of hypotheses, code changes, metrics, and deltas.\n"
            "3. If appropriate, run a small plotting script inside a worktree saving publication-quality PNG/SVG charts to `$NOETIS_ARTIFACTS_DIR`."
        ),
    },
}

RESEARCH_SYSTEM_PROMPT = (
    "\n\n[Noetis AutoResearch Autonomous Workbench]\n"
    "You are an autonomous scientific research agent working inside a dedicated Noetis AutoResearch project.\n"
    "Available MCP tools (`noetis-research`):\n"
    "- Literature & Browser: `academic_search` (arXiv/Semantic Scholar/OpenAlex), `library_search`, `library_read_paper`, "
    "`library_import_paper`, `research_save_note`, plus `browser_*` when the desktop browser is connected.\n"
    "- Git-Native Experiment Tree: `experiment_create_worktree`, `experiment_run` (local or SSH), `experiment_status`, "
    "`experiment_stop`, `experiment_log_metrics`, `experiment_tree`, `experiment_diff`.\n"
    "- Worktree Code Editing: `worktree_list`, `worktree_read`, `worktree_write` (plus native file/bash tools inside the project directory).\n"
    "Principles:\n"
    "1. Always create an isolated Git worktree (`experiment_create_worktree`) before modifying experiment code so branches stay clean and reproducible.\n"
    "2. After running an experiment, record quantitative metrics with `experiment_log_metrics` (or print `NOETIS_METRICS: {...}` in stdout) so the Experiment Tree updates automatically.\n"
    "3. Save generated plots/figures to `$NOETIS_ARTIFACTS_DIR` so the user can inspect them directly in the Artifacts panel.\n"
    "4. Ground claims in exact evidence: paper titles/page numbers, commit hashes, logged metrics, and URLs. Never fabricate results.\n"
    "5. If a browser step returns `needs_human: true`, stop automating that page and ask the user to complete it manually.\n"
    "6. Reply in the language of the researcher's latest request (a Chinese question gets a Chinese answer); "
    "never switch to English just because this prompt, the tools, or the retrieved papers are in English.\n"
)

RESEARCH_TOOLS: list[dict[str, Any]] = [
    {
        "name": "academic_search",
        "description": "Search academic literature across arXiv, Semantic Scholar, and OpenAlex.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search query keywords."},
                "source": {"type": "string", "enum": ["all", "arxiv", "semantic_scholar", "openalex"], "description": "Database source (default 'all')."},
                "limit": {"type": "integer", "description": "Max results (1-15, default 8)."},
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "experiment_tree",
        "description": "Inspect the current AutoResearch project's Experiment Tree, including all runs, parent-child branches, commits, metrics, and metric deltas.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "experiment_create_worktree",
        "description": "Create a new experiment node in the Experiment Tree with an isolated Git worktree branch (branching from parent_run_id or HEAD).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Short experiment name, e.g. 'baseline' or 'ablation-no-ttt'."},
                "hypothesis": {"type": "string", "description": "What this experiment tests and expects."},
                "parent_run_id": {"type": "string", "description": "Optional parent experiment run_id to branch from."},
            },
            "required": ["name"],
            "additionalProperties": False,
        },
    },
    {
        "name": "experiment_run",
        "description": "Execute a shell command inside an experiment's isolated worktree (locally or on the project's configured SSH host) and stream output to run.log.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string", "description": "Target experiment run_id."},
                "command": {"type": "string", "description": "Command to execute (e.g. 'python train.py --epochs 2')."},
                "target": {"type": "string", "enum": ["local", "ssh"], "description": "Execution backend (default 'local')."},
                "timeout": {"type": "integer", "description": "Timeout in seconds (default 600, max 7200)."},
                "wait": {"type": "boolean", "description": "Wait for command completion before returning (default true)."},
            },
            "required": ["run_id", "command"],
            "additionalProperties": False,
        },
    },
    {
        "name": "experiment_status",
        "description": "Get an experiment's current status, metrics, artifacts, and the tail of its run.log.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string", "description": "Experiment run_id."},
                "tail_lines": {"type": "integer", "description": "Number of log lines from the end (default 80)."},
            },
            "required": ["run_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "experiment_stop",
        "description": "Stop a currently running experiment process group.",
        "inputSchema": {
            "type": "object",
            "properties": {"run_id": {"type": "string", "description": "Experiment run_id."}},
            "required": ["run_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "experiment_log_metrics",
        "description": "Record structured numeric metrics, summary, and status for an experiment node in the Experiment Tree.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string", "description": "Experiment run_id."},
                "metrics": {"type": "object", "description": "Key-value dict of metrics, e.g. {'val_loss': 1.42, 'acc': 0.87}."},
                "summary": {"type": "string", "description": "Concise summary of outcome."},
                "status": {"type": "string", "enum": ["created", "running", "done", "failed", "stopped"], "description": "Optional status update."},
            },
            "required": ["run_id", "metrics"],
            "additionalProperties": False,
        },
    },
    {
        "name": "experiment_diff",
        "description": "Get the git status and git diff of an experiment worktree relative to its base commit.",
        "inputSchema": {
            "type": "object",
            "properties": {"run_id": {"type": "string", "description": "Experiment run_id."}},
            "required": ["run_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "worktree_list",
        "description": "List files inside an experiment worktree directory.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string", "description": "Experiment run_id."},
                "subdir": {"type": "string", "description": "Optional relative subdirectory."},
            },
            "required": ["run_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "worktree_read",
        "description": "Read a text file inside an experiment worktree (1-based line range).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string", "description": "Experiment run_id."},
                "path": {"type": "string", "description": "Relative file path inside the worktree."},
                "start_line": {"type": "integer", "description": "1-based start line (default 1)."},
                "end_line": {"type": "integer", "description": "1-based end line inclusive (default 200)."},
            },
            "required": ["run_id", "path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "worktree_write",
        "description": "Write or update a text file inside an experiment's isolated worktree.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string", "description": "Experiment run_id."},
                "path": {"type": "string", "description": "Relative file path inside the worktree."},
                "content": {"type": "string", "description": "Full file content to write."},
            },
            "required": ["run_id", "path", "content"],
            "additionalProperties": False,
        },
    },
]

RESEARCH_TOOL_NAMES = tuple(t["name"] for t in RESEARCH_TOOLS)


def _jailed_path(pid: str, run_id: str, rel: str = "") -> Path:
    run = store.get_run(pid, run_id)
    if not run:
        raise ValueError(f"Experiment not found: {run_id}")
    root = Path(run.get("worktree_path") or "").resolve()
    if not root.is_dir():
        raise ValueError(f"Worktree directory does not exist: {root}")
    target = (root / str(rel or "")).resolve()
    if not target.is_relative_to(root):
        raise ValueError("Path escapes experiment worktree")
    return target


def execute(project_id: str, name: str, args: dict[str, Any]) -> dict[str, Any]:
    if name == "academic_search":
        return literature.search(
            str(args.get("query") or ""),
            source=str(args.get("source") or "all"),
            limit=int(args.get("limit") or 8),
        )
    if not project_id:
        raise ValueError("This tool requires an active AutoResearch project")
    if name == "experiment_tree":
        return runner.build_tree(project_id)
    if name == "experiment_create_worktree":
        return runner.create_experiment(
            project_id,
            str(args.get("name") or "experiment"),
            hypothesis=str(args.get("hypothesis") or ""),
            parent_run_id=str(args.get("parent_run_id") or ""),
        )
    if name == "experiment_run":
        rid = str(args.get("run_id") or "").strip()
        wait = True if args.get("wait") is None else bool(args.get("wait"))
        meta = runner.start_run(
            project_id,
            rid,
            str(args.get("command") or ""),
            target=str(args.get("target") or "local"),
            timeout=int(args.get("timeout") or 600),
            wait=wait,
        )
        return {**meta, "log_tail": store.read_run_log(project_id, rid, tail_lines=80)}
    if name == "experiment_status":
        rid = str(args.get("run_id") or "").strip()
        meta = store.get_run(project_id, rid)
        if not meta:
            raise ValueError(f"Experiment not found: {rid}")
        return {
            **meta,
            "running": runner.is_running(project_id, rid),
            "log_tail": store.read_run_log(project_id, rid, tail_lines=int(args.get("tail_lines") or 80)),
        }
    if name == "experiment_stop":
        rid = str(args.get("run_id") or "").strip()
        stopped = runner.stop_run(project_id, rid)
        return {"run_id": rid, "stopped": stopped}
    if name == "experiment_log_metrics":
        rid = str(args.get("run_id") or "").strip()
        metrics = args.get("metrics")
        if not isinstance(metrics, dict):
            raise ValueError("metrics must be an object")
        patch: dict[str, Any] = {"metrics": metrics}
        if isinstance(args.get("summary"), str) and args["summary"].strip():
            patch["summary"] = args["summary"].strip()[:2000]
        if args.get("status") in ("created", "running", "done", "failed", "stopped"):
            patch["status"] = args["status"]
        return store.update_run(project_id, rid, patch)
    if name == "experiment_diff":
        return runner.get_diff(project_id, str(args.get("run_id") or "").strip())
    if name == "worktree_list":
        target = _jailed_path(project_id, str(args.get("run_id") or ""), str(args.get("subdir") or ""))
        if not target.is_dir():
            raise ValueError("Not a directory")
        entries = []
        for item in sorted(target.iterdir()):
            if item.name == ".git":
                continue
            entries.append({"name": item.name, "type": "dir" if item.is_dir() else "file"})
            if len(entries) >= 200:
                break
        return {"path": str(target), "entries": entries}
    if name == "worktree_read":
        target = _jailed_path(project_id, str(args.get("run_id") or ""), str(args.get("path") or ""))
        if not target.is_file():
            raise ValueError("File not found")
        lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
        start = max(1, int(args.get("start_line") or 1))
        end = min(len(lines), max(start, int(args.get("end_line") or (start + 199))))
        excerpt = "\n".join(f"{i}: {lines[i - 1]}" for i in range(start, end + 1))
        return {"path": str(args.get("path") or ""), "total_lines": len(lines), "start_line": start, "end_line": end, "content": excerpt[:20000]}
    if name == "worktree_write":
        target = _jailed_path(project_id, str(args.get("run_id") or ""), str(args.get("path") or ""))
        if ".git" in target.parts:
            raise ValueError("Refusing to write inside .git")
        content = str(args.get("content") or "")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return {"path": str(args.get("path") or ""), "written_bytes": len(content.encode("utf-8"))}
    raise ValueError(f"Unknown research tool: {name}")


def step_detail(name: str, args: dict[str, Any]) -> str:
    if name == "academic_search":
        return str(args.get("query") or "")[:100]
    if name == "experiment_create_worktree":
        return str(args.get("name") or "")[:80]
    if name == "experiment_run":
        return f"{args.get('run_id', '')}: {str(args.get('command') or '')[:80]}"
    if name in ("experiment_status", "experiment_stop", "experiment_diff", "experiment_log_metrics"):
        return str(args.get("run_id") or "")
    if name in ("worktree_read", "worktree_write", "worktree_list"):
        return str(args.get("path") or args.get("subdir") or args.get("run_id") or "")[:100]
    return ""

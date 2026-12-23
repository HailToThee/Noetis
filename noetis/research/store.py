"""Persistent storage for AutoResearch projects, chat threads, and experiment tree runs."""
from __future__ import annotations

import re
import secrets
import shutil
from pathlib import Path
from typing import Any

from ..app import config
from ..library.store import dir_lock, now_iso, read_json, write_json_atomic

_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{4,40}$")


def root_dir() -> Path:
    path = config.HOME / "research"
    path.mkdir(parents=True, exist_ok=True)
    return path


def projects_dir() -> Path:
    path = root_dir() / "projects"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _safe_id(value: str, label: str = "id") -> str:
    clean = str(value or "").strip()
    if not _ID_RE.match(clean):
        raise ValueError(f"Invalid {label}: {clean!r}")
    return clean


def project_dir(pid: str) -> Path:
    return projects_dir() / _safe_id(pid, "project_id")


def runs_dir(pid: str) -> Path:
    return project_dir(pid) / "runs"


def run_dir(pid: str, run_id: str) -> Path:
    return runs_dir(pid) / _safe_id(run_id, "run_id")


def worktrees_dir(pid: str) -> Path:
    path = project_dir(pid) / "worktrees"
    path.mkdir(parents=True, exist_ok=True)
    return path


def list_projects() -> list[dict[str, Any]]:
    base = projects_dir()
    out = []
    for entry in sorted(base.iterdir()):
        if not entry.is_dir():
            continue
        meta = read_json(entry / "project.json", None)
        if not isinstance(meta, dict) or not meta.get("id"):
            continue
        runs = list_runs(meta["id"])
        meta["run_count"] = len(runs)
        meta["running_count"] = sum(1 for r in runs if r.get("status") == "running")
        out.append(meta)
    out.sort(key=lambda item: str(item.get("updated") or item.get("created") or ""), reverse=True)
    return out


def get_project(pid: str) -> dict[str, Any] | None:
    try:
        pdir = project_dir(pid)
    except ValueError:
        return None
    meta = read_json(pdir / "project.json", None)
    return meta if isinstance(meta, dict) else None


def create_project(name: str, *, description: str = "", repo_path: str = "",
                   ssh_host: str = "", ssh_remote_dir: str = "",
                   linked_papers: list[str] | None = None) -> dict[str, Any]:
    clean_name = str(name or "").strip()[:120]
    if not clean_name:
        raise ValueError("Project name is required")
    pid = "proj_" + secrets.token_hex(5)
    pdir = project_dir(pid)
    pdir.mkdir(parents=True, exist_ok=True)
    (pdir / "runs").mkdir(exist_ok=True)
    stamp = now_iso()
    clean_repo = str(Path(repo_path).expanduser().resolve()) if str(repo_path or "").strip() else ""
    meta = {
        "id": pid,
        "name": clean_name,
        "description": str(description or "").strip()[:2000],
        "repo_path": clean_repo,
        "ssh_host": str(ssh_host or "").strip()[:160],
        "ssh_remote_dir": str(ssh_remote_dir or "").strip()[:400],
        "linked_papers": [str(x).strip() for x in (linked_papers or []) if str(x).strip()][:50],
        "created": stamp,
        "updated": stamp,
    }
    with dir_lock(pdir):
        write_json_atomic(pdir / "project.json", meta)
        write_json_atomic(pdir / "chat.json", {"threads": []})
    return meta


def update_project(pid: str, patch: dict[str, Any]) -> dict[str, Any]:
    pdir = project_dir(pid)
    if not (pdir / "project.json").is_file():
        raise KeyError(pid)
    with dir_lock(pdir):
        meta = read_json(pdir / "project.json", {}) or {}
        if "name" in patch and str(patch["name"] or "").strip():
            meta["name"] = str(patch["name"]).strip()[:120]
        if "description" in patch:
            meta["description"] = str(patch["description"] or "").strip()[:2000]
        if "repo_path" in patch:
            raw = str(patch["repo_path"] or "").strip()
            meta["repo_path"] = str(Path(raw).expanduser().resolve()) if raw else ""
        if "ssh_host" in patch:
            meta["ssh_host"] = str(patch["ssh_host"] or "").strip()[:160]
        if "ssh_remote_dir" in patch:
            meta["ssh_remote_dir"] = str(patch["ssh_remote_dir"] or "").strip()[:400]
        if "linked_papers" in patch and isinstance(patch["linked_papers"], list):
            meta["linked_papers"] = [str(x).strip() for x in patch["linked_papers"] if str(x).strip()][:50]
        meta["updated"] = now_iso()
        write_json_atomic(pdir / "project.json", meta)
    return meta


def delete_project(pid: str) -> bool:
    pdir = project_dir(pid)
    if not pdir.exists():
        return False
    shutil.rmtree(pdir, ignore_errors=True)
    return True


def touch_project(pid: str) -> None:
    pdir = project_dir(pid)
    if not (pdir / "project.json").is_file():
        return
    with dir_lock(pdir):
        meta = read_json(pdir / "project.json", {}) or {}
        meta["updated"] = now_iso()
        write_json_atomic(pdir / "project.json", meta)


# ---------- Experiment Tree Runs ----------

def list_runs(pid: str) -> list[dict[str, Any]]:
    rbase = runs_dir(pid)
    if not rbase.is_dir():
        return []
    out = []
    for entry in sorted(rbase.iterdir()):
        if not entry.is_dir():
            continue
        meta = read_json(entry / "meta.json", None)
        if isinstance(meta, dict) and meta.get("id"):
            meta["artifacts"] = list_artifacts(pid, meta["id"])
            out.append(meta)
    out.sort(key=lambda item: str(item.get("created") or ""))
    return out


def get_run(pid: str, run_id: str) -> dict[str, Any] | None:
    try:
        rdir = run_dir(pid, run_id)
    except ValueError:
        return None
    meta = read_json(rdir / "meta.json", None)
    if not isinstance(meta, dict):
        return None
    meta["artifacts"] = list_artifacts(pid, run_id)
    return meta


def save_run(pid: str, run_meta: dict[str, Any]) -> dict[str, Any]:
    rid = _safe_id(run_meta["id"], "run_id")
    rdir = run_dir(pid, rid)
    rdir.mkdir(parents=True, exist_ok=True)
    (rdir / "artifacts").mkdir(exist_ok=True)
    with dir_lock(rdir):
        write_json_atomic(rdir / "meta.json", run_meta)
    touch_project(pid)
    return run_meta


def update_run(pid: str, run_id: str, patch: dict[str, Any]) -> dict[str, Any]:
    rdir = run_dir(pid, run_id)
    if not (rdir / "meta.json").is_file():
        raise KeyError(run_id)
    with dir_lock(rdir):
        meta = read_json(rdir / "meta.json", {}) or {}
        if "metrics" in patch and isinstance(patch["metrics"], dict):
            merged = dict(meta.get("metrics") or {})
            merged.update(patch["metrics"])
            patch = {**patch, "metrics": merged}
        meta.update(patch)
        meta["updated"] = now_iso()
        write_json_atomic(rdir / "meta.json", meta)
    touch_project(pid)
    return meta


def list_artifacts(pid: str, run_id: str) -> list[dict[str, Any]]:
    adir = run_dir(pid, run_id) / "artifacts"
    if not adir.is_dir():
        return []
    items = []
    for path in sorted(adir.iterdir()):
        if not path.is_file():
            continue
        ext = path.suffix.lower()
        kind = "image" if ext in (".png", ".jpg", ".jpeg", ".webp", ".svg") else ("markdown" if ext in (".md", ".txt", ".json", ".csv") else "file")
        items.append({
            "name": path.name,
            "kind": kind,
            "size": path.stat().st_size,
            "url": f"/api/research/projects/{pid}/runs/{run_id}/artifacts/{path.name}",
        })
    return items


def read_run_log(pid: str, run_id: str, tail_lines: int = 200) -> str:
    log_file = run_dir(pid, run_id) / "run.log"
    if not log_file.is_file():
        return ""
    lines = log_file.read_text(encoding="utf-8", errors="replace").splitlines()
    return "\n".join(lines[-max(1, min(2000, int(tail_lines or 200))):])


# ---------- Project Chat Threads ----------

def _chat_path(pid: str) -> Path:
    return project_dir(pid) / "chat.json"


def load_chat(pid: str) -> dict[str, Any]:
    data = read_json(_chat_path(pid), {"threads": []})
    return data if isinstance(data, dict) and isinstance(data.get("threads"), list) else {"threads": []}


def get_thread(pid: str, tid: str | None) -> dict[str, Any] | None:
    if not tid:
        return None
    for t in load_chat(pid)["threads"]:
        if t.get("id") == tid:
            return t
    return None


def new_thread_id() -> str:
    return "rt_" + secrets.token_hex(5)


def append_message(pid: str, tid: str, user_msg: dict[str, Any], assistant_text: str,
                   model_id: str, model_label: str, *, tool_steps: list[dict] | None = None,
                   engine: str | None = None, engine_session: str | None = None,
                   engine_session_meta: dict | None = None, engine_session_clear: bool = False,
                   provider: str | None = None) -> dict[str, Any]:
    pdir = project_dir(pid)
    stamp = now_iso()
    assistant = {
        "id": "rm_" + secrets.token_hex(5),
        "role": "assistant",
        "content": assistant_text,
        "model_id": model_id,
        "model": model_label,
        "tool_steps": list(tool_steps or []),
        "created": stamp,
    }
    if provider:
        assistant["provider"] = provider
    user_entry = {
        "id": "rm_" + secrets.token_hex(5),
        "role": "user",
        "content": str(user_msg.get("content") or ""),
        "playbook": str(user_msg.get("playbook") or ""),
        "created": stamp,
    }
    with dir_lock(pdir):
        data = load_chat(pid)
        threads = data["threads"]
        target = next((t for t in threads if t.get("id") == tid), None)
        if target is None:
            title = str(user_entry["content"]).strip().splitlines()[0][:48] or "AutoResearch"
            target = {"id": tid, "title": title, "created": stamp, "updated": stamp,
                      "model": model_id, "messages": [], "engine_sessions": {}, "engine_session_meta": {}}
            threads.insert(0, target)
        target["messages"].extend([user_entry, assistant])
        target["updated"] = stamp
        target["model"] = model_id
        sessions = dict(target.get("engine_sessions") or {})
        smeta = dict(target.get("engine_session_meta") or {})
        if engine:
            if engine_session_clear:
                sessions.pop(engine, None)
                smeta.pop(engine, None)
            elif engine_session:
                sessions[engine] = engine_session
                if engine_session_meta:
                    smeta[engine] = engine_session_meta
        target["engine_sessions"] = sessions
        target["engine_session_meta"] = smeta
        write_json_atomic(_chat_path(pid), data)
    touch_project(pid)
    return assistant


def delete_thread(pid: str, tid: str) -> bool:
    pdir = project_dir(pid)
    with dir_lock(pdir):
        data = load_chat(pid)
        before = len(data["threads"])
        data["threads"] = [t for t in data["threads"] if t.get("id") != tid]
        if len(data["threads"]) == before:
            return False
        write_json_atomic(_chat_path(pid), data)
    return True

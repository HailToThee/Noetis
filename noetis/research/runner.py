"""Git-native isolated worktree manager and local/SSH experiment runner for AutoResearch."""
from __future__ import annotations

import json
import os
import re
import secrets
import shlex
import signal
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from ..library.store import now_iso
from . import store

_METRICS_LINE = re.compile(r"NOETIS_METRICS:\s*(\{.*\})\s*$")
_proc_lock = threading.Lock()
_active_procs: dict[tuple[str, str], subprocess.Popen] = {}
_stopped_keys: set[tuple[str, str]] = set()


def _git(repo: Path, *args: str, timeout: float = 20.0) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args],
        cwd=str(repo),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


def is_git_repo(path: Path) -> bool:
    if not path or not path.is_dir():
        return False
    try:
        res = _git(path, "rev-parse", "--is-inside-work-tree", timeout=5.0)
        return res.returncode == 0 and res.stdout.strip() == "true"
    except (OSError, subprocess.SubprocessError):
        return False


def _head_commit(path: Path) -> str:
    try:
        res = _git(path, "rev-parse", "--short=10", "HEAD", timeout=5.0)
        return res.stdout.strip() if res.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def create_experiment(pid: str, name: str, *, hypothesis: str = "", parent_run_id: str = "") -> dict[str, Any]:
    proj = store.get_project(pid)
    if not proj:
        raise KeyError(pid)
    clean_name = str(name or "").strip()[:120] or "experiment"
    run_id = "exp_" + secrets.token_hex(4)
    parent = store.get_run(pid, parent_run_id) if parent_run_id else None

    repo_str = str(proj.get("repo_path") or "").strip()
    repo = Path(repo_str) if repo_str else None
    branch = ""
    base_commit = ""
    worktree_path = ""

    if repo and is_git_repo(repo):
        base_ref = "HEAD"
        if parent and parent.get("worktree_path") and Path(parent["worktree_path"]).is_dir():
            p_head = _head_commit(Path(parent["worktree_path"]))
            if p_head:
                base_ref = p_head
        elif parent and parent.get("head_commit"):
            base_ref = str(parent["head_commit"])
        base_commit = _git(repo, "rev-parse", "--short=10", base_ref).stdout.strip() or _head_commit(repo)
        wt = store.worktrees_dir(pid) / run_id
        branch = f"noetis-exp/{run_id}"
        res = _git(repo, "worktree", "add", "-b", branch, str(wt), base_commit or "HEAD")
        if res.returncode != 0:
            raise RuntimeError(f"Failed to create git worktree: {(res.stderr or res.stdout).strip()[:300]}")
        worktree_path = str(wt)
    else:
        fallback = repo if (repo and repo.is_dir()) else (store.run_dir(pid, run_id) / "workspace")
        fallback.mkdir(parents=True, exist_ok=True)
        worktree_path = str(fallback)

    stamp = now_iso()
    meta = {
        "id": run_id,
        "project_id": pid,
        "name": clean_name,
        "hypothesis": str(hypothesis or "").strip()[:2000],
        "parent_id": parent["id"] if parent else "",
        "branch": branch,
        "worktree_path": worktree_path,
        "base_commit": base_commit,
        "head_commit": base_commit,
        "command": "",
        "target": "local",
        "status": "created",
        "exit_code": None,
        "metrics": {},
        "summary": "",
        "created": stamp,
        "updated": stamp,
        "started": "",
        "finished": "",
    }
    return store.save_run(pid, meta)


def _kill_proc(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    try:
        if os.name != "nt":
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
        else:
            proc.terminate()
    except OSError:
        try:
            proc.terminate()
        except OSError:
            pass
    try:
        proc.wait(timeout=3)
    except subprocess.TimeoutExpired:
        try:
            if os.name != "nt":
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            else:
                proc.kill()
        except OSError:
            pass


def stop_run(pid: str, run_id: str) -> bool:
    key = (pid, run_id)
    with _proc_lock:
        proc = _active_procs.get(key)
        if proc is None:
            return False
        _stopped_keys.add(key)
    _kill_proc(proc)
    return True


def is_running(pid: str, run_id: str) -> bool:
    with _proc_lock:
        proc = _active_procs.get((pid, run_id))
        return proc is not None and proc.poll() is None


def start_run(pid: str, run_id: str, command: str, *, target: str = "local",
              timeout: int = 900, wait: bool = False) -> dict[str, Any]:
    proj = store.get_project(pid)
    run = store.get_run(pid, run_id)
    if not proj or not run:
        raise KeyError(run_id)
    cmd_text = str(command or "").strip()
    if not cmd_text:
        raise ValueError("command is required")
    target = "ssh" if str(target or "").strip().lower() == "ssh" else "local"
    if target == "ssh" and not str(proj.get("ssh_host") or "").strip():
        raise ValueError("Project ssh_host is not configured for remote SSH execution")

    key = (pid, run_id)
    with _proc_lock:
        existing = _active_procs.get(key)
        if existing is not None and existing.poll() is None:
            raise RuntimeError("This experiment is already running")
        _stopped_keys.discard(key)

    rdir = store.run_dir(pid, run_id)
    log_path = rdir / "run.log"
    artifacts_dir = rdir / "artifacts"
    artifacts_dir.mkdir(parents=True, exist_ok=True)
    wt = Path(run.get("worktree_path") or rdir)
    if target == "local" and not wt.is_dir():
        wt.mkdir(parents=True, exist_ok=True)

    env = dict(os.environ)
    env["NOETIS_RUN_ID"] = run_id
    env["NOETIS_PROJECT_ID"] = pid
    env["NOETIS_ARTIFACTS_DIR"] = str(artifacts_dir)

    if target == "ssh":
        host = str(proj["ssh_host"]).strip()
        r_remote = str(proj.get("ssh_remote_dir") or "").strip()
        remote_cmd = f"cd {shlex.quote(r_remote)} && {cmd_text}" if r_remote else cmd_text
        argv = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", host, remote_cmd]
        cwd = str(rdir)
    else:
        argv = ["/bin/bash", "-lc", cmd_text] if os.name != "nt" else ["cmd", "/c", cmd_text]
        cwd = str(wt)

    store.update_run(pid, run_id, {
        "command": cmd_text[:2000],
        "target": target,
        "status": "running",
        "exit_code": None,
        "started": now_iso(),
        "finished": "",
    })

    proc = subprocess.Popen(
        argv,
        cwd=cwd,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
        start_new_session=(os.name != "nt"),
    )
    with _proc_lock:
        _active_procs[key] = proc

    done_evt = threading.Event()
    max_s = max(10, min(7200, int(timeout or 900)))

    def worker():
        parsed_metrics: dict[str, Any] = {}
        timed_out = False
        deadline = time.monotonic() + max_s

        def watchdog():
            nonlocal timed_out
            while not done_evt.wait(0.5):
                if time.monotonic() >= deadline and proc.poll() is None:
                    timed_out = True
                    _kill_proc(proc)
                    return

        threading.Thread(target=watchdog, daemon=True).start()
        try:
            with log_path.open("a", encoding="utf-8") as fh:
                fh.write(f"\n=== [{now_iso()}] ({target}) $ {cmd_text} ===\n")
                fh.flush()
                if proc.stdout:
                    for line in proc.stdout:
                        fh.write(line)
                        fh.flush()
                        m = _METRICS_LINE.search(line.strip())
                        if m:
                            try:
                                obj = json.loads(m.group(1))
                                if isinstance(obj, dict):
                                    parsed_metrics.update(obj)
                            except ValueError:
                                pass
            if proc.stdout:
                try:
                    proc.stdout.close()
                except OSError:
                    pass
            rc = proc.wait()
        finally:
            done_evt.set()
            with _proc_lock:
                _active_procs.pop(key, None)
                stopped = key in _stopped_keys
                _stopped_keys.discard(key)

        new_head = _head_commit(wt) if target == "local" and is_git_repo(wt) else run.get("head_commit", "")
        status = "stopped" if stopped else ("timeout" if timed_out else ("done" if rc == 0 else "failed"))
        patch: dict[str, Any] = {
            "status": status,
            "exit_code": rc,
            "finished": now_iso(),
            "head_commit": new_head,
        }
        if parsed_metrics:
            patch["metrics"] = parsed_metrics
        try:
            store.update_run(pid, run_id, patch)
        except KeyError:
            pass

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    if wait:
        thread.join(timeout=max_s + 5)
    return store.get_run(pid, run_id) or run


def get_diff(pid: str, run_id: str, max_chars: int = 24000) -> dict[str, Any]:
    run = store.get_run(pid, run_id)
    if not run:
        raise KeyError(run_id)
    wt = Path(run.get("worktree_path") or "")
    if not is_git_repo(wt):
        return {"run_id": run_id, "is_git": False, "status": "", "diff": ""}
    base = str(run.get("base_commit") or "HEAD")
    status_out = _git(wt, "status", "--short").stdout.strip()
    diff_out = _git(wt, "diff", base).stdout
    truncated = len(diff_out) > max_chars
    return {
        "run_id": run_id,
        "is_git": True,
        "branch": run.get("branch", ""),
        "base_commit": base,
        "head_commit": _head_commit(wt),
        "status": status_out[:4000],
        "diff": diff_out[:max_chars],
        "truncated": truncated,
    }


def build_tree(pid: str) -> dict[str, Any]:
    runs = store.list_runs(pid)
    by_id = {r["id"]: r for r in runs}
    children_map: dict[str, list[str]] = {r["id"]: [] for r in runs}
    roots: list[str] = []
    for r in runs:
        parent_id = r.get("parent_id") or ""
        if parent_id and parent_id in by_id:
            children_map[parent_id].append(r["id"])
        else:
            roots.append(r["id"])

    nodes = []
    for r in runs:
        parent = by_id.get(r.get("parent_id") or "")
        deltas = {}
        if parent and isinstance(r.get("metrics"), dict) and isinstance(parent.get("metrics"), dict):
            for k, v in r["metrics"].items():
                pv = parent["metrics"].get(k)
                if isinstance(v, (int, float)) and isinstance(pv, (int, float)):
                    deltas[k] = round(v - pv, 6)
        nodes.append({
            **r,
            "running": is_running(pid, r["id"]),
            "children": children_map[r["id"]],
            "metric_deltas": deltas,
        })
    return {"project_id": pid, "roots": roots, "nodes": nodes}

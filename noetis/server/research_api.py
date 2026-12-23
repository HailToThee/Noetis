"""HTTP API and streaming AutoResearch chat handler for the dedicated /research workspace."""
from __future__ import annotations

import copy
import json
import threading
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

from ..agent import browser_bridge, tools as agent_tools
from ..app import config
from ..app.i18n import tr
from ..app.log import log
from ..chat import chat, chat_models, chat_sessions
from ..engines import engines, usage
from ..research import runner, store, tools as research_tools


def _project_context_prompt(app, proj: dict[str, Any], playbook_id: str, user_text: str,
                            past: list[dict], *, followup: bool) -> str:
    lines = [f"Research Project: {proj['name']} (id={proj['id']})"]
    if proj.get("description"):
        lines.append(f"Goal / Description: {proj['description']}")
    if proj.get("repo_path"):
        lines.append(f"Local Repository: {proj['repo_path']} (Git repo: {runner.is_git_repo(Path(proj['repo_path']))})")
    else:
        lines.append("Local Repository: (not bound — literature & browser research mode)")
    if proj.get("ssh_host"):
        lines.append(f"Remote SSH Host: {proj['ssh_host']}" + (f" (dir: {proj['ssh_remote_dir']})" if proj.get("ssh_remote_dir") else ""))

    linked = proj.get("linked_papers") or []
    if linked:
        paper_lines = []
        for pid in linked[:15]:
            ws = app.lib.ws(pid)
            if not ws:
                continue
            meta = (ws.load("paper") or {}).get("meta") or {}
            title = meta.get("title_zh") or meta.get("title_en") or pid
            paper_lines.append(f"- [{pid}] {title}")
        if paper_lines:
            lines.append("Linked Library Papers:\n" + "\n".join(paper_lines))

    tree = runner.build_tree(proj["id"])
    if tree["nodes"]:
        run_lines = []
        for n in tree["nodes"][-15:]:
            metrics = json.dumps(n.get("metrics") or {}, ensure_ascii=False)
            run_lines.append(f"- {n['id']} ({n['name']}, parent={n.get('parent_id') or 'root'}, status={n['status']}, commit={n.get('head_commit') or '-'}, metrics={metrics})")
        lines.append("Current Experiment Tree:\n" + "\n".join(run_lines))

    playbook = research_tools.PLAYBOOKS.get(playbook_id)
    pb_block = ("\n\n" + playbook["prompt"]) if playbook else ""

    if followup:
        return (pb_block + "\n\n" if pb_block else "") + user_text

    history_block = ""
    if past:
        hist_parts = []
        for m in past[-8:]:
            role = "Researcher" if m.get("role") == "user" else "Agent"
            hist_parts.append(f"{role}: {str(m.get('content') or '')[:1500]}")
        history_block = "\n\nRecent conversation:\n" + "\n\n".join(hist_parts)

    return "\n".join(lines) + research_tools.RESEARCH_SYSTEM_PROMPT + pb_block + history_block + "\n\nResearcher request:\n" + user_text


def handle_get(handler, path: str, query_raw: str) -> bool:
    app = handler.app
    if path == "/api/research/projects":
        cfg = config.load()
        listing = chat_models.listing(cfg)
        models = listing.get("models") or []
        default_id = listing.get("default") or (models[0]["id"] if models else "")
        handler._json(200, {
            "projects": store.list_projects(),
            "models": models,
            "default_model": default_id,
            "playbooks": list(research_tools.PLAYBOOKS.values()),
            "browser_available": browser_bridge.is_available(),
            "token": app.token,
        })
        return True

    if not path.startswith("/api/research/projects/"):
        return False

    parts = [p for p in path.split("/") if p]
    # ["api", "research", "projects", pid, ...]
    if len(parts) < 4:
        return False
    pid = parts[3]
    proj = store.get_project(pid)
    if not proj:
        handler._json(404, {"error": "Project not found"})
        return True

    if len(parts) == 4:
        handler._json(200, {
            "project": proj,
            "tree": runner.build_tree(pid),
            "threads": store.load_chat(pid)["threads"],
        })
        return True

    if len(parts) == 6 and parts[4] == "runs":
        rid = parts[5]
        run = store.get_run(pid, rid)
        if not run:
            handler._json(404, {"error": "Experiment not found"})
            return True
        q = parse_qs(query_raw)
        tail = int((q.get("tail") or ["200"])[0] or 200)
        handler._json(200, {
            "run": {**run, "running": runner.is_running(pid, rid)},
            "log": store.read_run_log(pid, rid, tail_lines=tail),
            "diff": runner.get_diff(pid, rid),
        })
        return True

    if len(parts) == 8 and parts[4] == "runs" and parts[6] == "artifacts":
        rid, name = parts[5], parts[7]
        adir = (store.run_dir(pid, rid) / "artifacts").resolve()
        target = (adir / name).resolve()
        if not target.is_relative_to(adir) or not target.is_file():
            handler._json(404, {"error": "Artifact not found"})
            return True
        handler._file(target)
        return True

    return False


def handle_post(handler, path: str, body: dict[str, Any]) -> bool:
    app = handler.app
    if path == "/api/research/projects":
        proj = store.create_project(
            name=str(body.get("name") or ""),
            description=str(body.get("description") or ""),
            repo_path=str(body.get("repo_path") or ""),
            ssh_host=str(body.get("ssh_host") or ""),
            ssh_remote_dir=str(body.get("ssh_remote_dir") or ""),
            linked_papers=body.get("linked_papers") if isinstance(body.get("linked_papers"), list) else [],
        )
        handler._json(200, {"project": proj})
        return True

    if not path.startswith("/api/research/projects/"):
        return False

    parts = [p for p in path.split("/") if p]
    if len(parts) < 5:
        return False
    pid = parts[3]
    action = parts[4]
    if not store.get_project(pid):
        handler._json(404, {"error": "Project not found"})
        return True

    if action == "update" and len(parts) == 5:
        handler._json(200, {"project": store.update_project(pid, body)})
        return True

    if action == "delete" and len(parts) == 5:
        for run in store.list_runs(pid):
            runner.stop_run(pid, run["id"])
        handler._json(200, {"deleted": store.delete_project(pid)})
        return True

    if action == "runs" and len(parts) == 5:
        run = runner.create_experiment(
            pid,
            str(body.get("name") or "experiment"),
            hypothesis=str(body.get("hypothesis") or ""),
            parent_run_id=str(body.get("parent_run_id") or ""),
        )
        handler._json(200, {"run": run, "tree": runner.build_tree(pid)})
        return True

    if action == "runs" and len(parts) == 7:
        rid, sub = parts[5], parts[6]
        if sub == "start":
            run = runner.start_run(
                pid, rid, str(body.get("command") or ""),
                target=str(body.get("target") or "local"),
                timeout=int(body.get("timeout") or 900),
                wait=False,
            )
            handler._json(200, {"run": run, "tree": runner.build_tree(pid)})
            return True
        if sub == "stop":
            stopped = runner.stop_run(pid, rid)
            handler._json(200, {"stopped": stopped, "tree": runner.build_tree(pid)})
            return True
        if sub == "metrics":
            metrics = body.get("metrics") if isinstance(body.get("metrics"), dict) else {}
            patch: dict[str, Any] = {"metrics": metrics}
            if isinstance(body.get("summary"), str):
                patch["summary"] = body["summary"][:2000]
            if body.get("status") in ("created", "running", "done", "failed", "stopped"):
                patch["status"] = body["status"]
            run = store.update_run(pid, rid, patch)
            handler._json(200, {"run": run, "tree": runner.build_tree(pid)})
            return True

    if action == "threads" and len(parts) == 7 and parts[6] == "delete":
        handler._json(200, {"deleted": store.delete_thread(pid, parts[5])})
        return True

    if action == "chat" and len(parts) == 5:
        _stream_chat(handler, pid, body)
        return True

    return False


def _stream_chat(handler, pid: str, body: dict[str, Any]) -> None:
    app = handler.app
    proj = store.get_project(pid)
    if not proj:
        handler._json(404, {"error": "Project not found"})
        return
    text = str(body.get("text") or "").strip()
    if not text:
        raise ValueError(tr("问题是空的"))

    playbook_id = str(body.get("playbook") or "").strip()
    thread = store.get_thread(pid, body.get("thread"))
    tid = thread["id"] if thread else store.new_thread_id()
    past = (thread or {}).get("messages", [])

    cfg = config.load()
    ecfg, m = chat_models.engine_cfg(cfg, body.get("model"))
    ecfg = copy.deepcopy(ecfg)
    model_label = chat_models.label(m)
    engine = m.get("engine") or ecfg.get("engine") or ""

    cap = chat_sessions.capability(ecfg)
    session = ""
    fresh_session = False
    if cap:
        stored_sessions = (thread or {}).get("engine_sessions") or {}
        stored_meta = ((thread or {}).get("engine_session_meta") or {}).get(cap.key) or {}
        stored = str(stored_sessions.get(cap.key) or "")
        if cap.fingerprint is not None:
            if stored and stored_meta.get("fingerprint") == cap.fingerprint:
                session, fresh_session = stored, False
            else:
                session, fresh_session = str(cap.new_session() or ""), True
        elif stored:
            session, fresh_session = stored, False
        else:
            session, fresh_session = str(cap.new_session() or ""), True
    followup = bool(cap and past and not fresh_session and session)

    handler.send_response(200)
    handler.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("Connection", "close")
    handler.end_headers()
    handler.close_connection = True

    cancel = threading.Event()
    send_lock = threading.Lock()
    pieces: list[str] = []
    tool_steps: list[dict[str, Any]] = []
    sink: list = []
    meter = usage.Meter(ecfg["engine"])

    def send(obj: dict[str, Any]):
        with send_lock:
            handler.wfile.write((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))
            handler.wfile.flush()

    def on_tool(ev: dict[str, Any]):
        t = ev.get("tool")
        if isinstance(t, dict):
            if tool_steps and tool_steps[-1]["name"] == t.get("name") and tool_steps[-1]["status"] == "running" and t.get("status") != "running":
                tool_steps[-1]["status"] = t.get("status")
                if t.get("detail"):
                    tool_steps[-1]["detail"] = t.get("detail")
            else:
                tool_steps.append({"name": t.get("name", ""), "status": t.get("status", "running"), "detail": t.get("detail", "")})
        send(ev)

    run_id = agent_tools.start_run(on_tool, research_project_id=pid, max_steps=32)
    base_url = getattr(app, "base_url", "") or ""
    if not base_url:
        srv = getattr(handler, "server", None)
        addr = getattr(srv, "server_address", None)
        if isinstance(addr, tuple) and len(addr) >= 2 and addr[1]:
            base_url = f"http://127.0.0.1:{addr[1]}"
    mcp_cfg = {
        "url": f"{base_url.rstrip('/')}/mcp",
        "headers": {"X-Token": app.token, "X-Noetis-Run": run_id},
    } if base_url else None

    repo_str = str(proj.get("repo_path") or "").strip()
    workdir = Path(repo_str) if (repo_str and Path(repo_str).is_dir()) else store.project_dir(pid)

    provider = engine if engine in engines.CLI_ENGINES else (m.get("preset") or "openai")

    try:
        send({"model": model_label, "provider": provider, "thread": tid})
        prompt_text = _project_context_prompt(app, proj, playbook_id, text, past, followup=followup)
        fresh_prompt = _project_context_prompt(app, proj, playbook_id, text, past, followup=False)

        ecfg["_agent_mode"] = True
        ecfg["_research_write"] = True

        if engine == "openai":
            sys_prompt = _project_context_prompt(app, proj, playbook_id, "", [], followup=False).rsplit("Researcher request:\n", 1)[0].strip()
            msgs = [{"role": "system", "content": sys_prompt}]
            for prev in past[-12:]:
                msgs.append({"role": prev.get("role", "user"), "content": str(prev.get("content") or "")})
            msgs.append({"role": "user", "content": text})
            o_opts = dict(ecfg.get("openai") or {})
            o_opts["_messages"] = msgs
            o_opts["_agent_tools"] = agent_tools.openai_tool_specs(run_id=run_id)
            o_opts["_tool_executor"] = lambda name, args: agent_tools.execute(app.lib, name, args, run_id=run_id)
            ecfg["openai"] = o_opts
        elif engine in ("opencode", "claude", "codex"):
            base_opts = ecfg.get(engine) if isinstance(ecfg.get(engine), dict) else {}
            cli_opts = {
                **(base_opts or {}),
                "_chat": True,
                "_research_write": True,
                "_workdir": str(workdir),
                "_source": str(workdir),
                "_session": session,
                "_fresh_session": fresh_session,
                "_session_sink": sink,
                "_fresh_prompt": fresh_prompt,
            }
            if engine == "opencode":
                cli_opts["_title"] = "AutoResearch · " + proj["name"][:50]
            if mcp_cfg:
                cli_opts["_mcp"] = mcp_cfg
            ecfg[engine] = cli_opts

        def seen(actual):
            nonlocal model_label
            if actual and actual != model_label:
                model_label = actual
                send({"model": actual})

        for piece in chat.stream(ecfg, prompt_text, workdir, cancel, seen, meter):
            pieces.append(piece)
            send({"t": piece})

        if sink:
            last = sink[-1]
            session = "" if last in (None, "") else str(last)
        stored_engine = cap.key if cap else None
        smeta = {"fingerprint": cap.fingerprint} if cap and cap.fingerprint is not None and session else None
        msg = store.append_message(
            pid, tid, {"content": text, "playbook": playbook_id}, "".join(pieces),
            m["id"], model_label, tool_steps=tool_steps,
            engine=stored_engine, engine_session=session or None,
            engine_session_meta=smeta, engine_session_clear=bool(cap and not session),
            provider=provider,
        )
        send({"done": True, "id": msg["id"], "tree": runner.build_tree(pid)})
    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
        cancel.set()
    except engines.Cancelled:
        pass
    except Exception as err:  # noqa: BLE001
        log.exception("AutoResearch 对话出错 %s", pid)
        try:
            send({"error": str(err)[:500]})
        except OSError:
            pass
    finally:
        agent_tools.end_run(run_id)

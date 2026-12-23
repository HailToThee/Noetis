"""OpenCode noninteractive adapter: stdin prompt, JSON events, attached images.

Reference: https://opencode.ai/docs/cli/ and /docs/permissions/.
Chat can continue one persisted session per paper; otherwise each call is fresh.
"""
import json
import os
import re
import secrets
import shutil
import string
import threading
import time
from contextlib import nullcontext
from functools import lru_cache
import subprocess
import tempfile
from pathlib import Path

from ..app.i18n import tr
from . import netcheck
from .chat_tools import opencode_permissions
from .workspace_sync import sync_chat_workspace


def path(c):
    return shutil.which(c.get("command") or "opencode")


def new_session_id() -> str:
    alphabet = string.ascii_letters + string.digits
    return "ses_" + "".join(secrets.choice(alphabet) for _ in range(26))


_PROTOCOL_RETRY = (
    "\n\n你上一条回答把内部工具调用标记（<|DSML|…>）当成了正文输出。"
    "现在不要调用任何工具、不要运行命令，直接依据上面已经提供的论文内容回答；"
    "如果材料不足，直接说明不足。"
)


@lru_cache(maxsize=8)
def _run_help(exe: str) -> str:
    try:
        return subprocess.run([exe, "run", "--help"], capture_output=True, text=True,
                              timeout=15, encoding="utf-8", errors="replace").stdout
    except (OSError, subprocess.SubprocessError):
        return ""


@lru_cache(maxsize=8)
def supports_session(exe: str) -> bool:
    return "--session" in _run_help(exe)


@lru_cache(maxsize=8)
def supports_archived(exe: str) -> bool:
    return "--archived" in _run_help(exe)


@lru_cache(maxsize=4)
def model_context_windows(exe: str) -> dict[str, int]:
    """Query OpenCode's model catalog once per process for real context window sizes."""
    try:
        res = subprocess.run([exe, "api", "model.list"], capture_output=True, text=True,
                             timeout=8, encoding="utf-8", errors="replace")
        if res.returncode != 0 or not res.stdout:
            return {}
        payload = json.loads(res.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        return {}
    items = payload.get("data", payload) if isinstance(payload, dict) else payload
    if not isinstance(items, list):
        return {}
    out: dict[str, int] = {}
    for m in items:
        if not isinstance(m, dict):
            continue
        ctx = (m.get("limit") or {}).get("context")
        if not isinstance(ctx, (int, float)) or ctx <= 0:
            continue
        ctx_int = int(ctx)
        prov = str(m.get("providerID") or m.get("provider") or "").strip()
        for mid in (m.get("id"), m.get("modelID")):
            mid_s = str(mid or "").strip()
            if not mid_s:
                continue
            if prov:
                out[f"{prov}/{mid_s}"] = ctx_int
            out.setdefault(mid_s, ctx_int)
    return out


def context_window_for(exe: str, model: str) -> int | None:
    base = str(model or "").strip().split("#", 1)[0].strip()
    if not base:
        return None
    windows = model_context_windows(exe)
    if base in windows:
        return windows[base]
    if "/" in base:
        short = base.split("/", 1)[1]
        if short in windows:
            return windows[short]
    return None


_VARIANT_FALLBACKS = {
    "none": ("low", ""),
    "minimal": ("low", ""),
    "medium": ("low", "high", ""),
    "xhigh": ("high", "max", ""),
    "ultra": ("max", "high", ""),
    "low": ("",),
    "high": ("",),
    "max": ("high", ""),
}


def resolve_model(model: str, effort: str = "") -> str:
    """Apply chat reasoning_effort override to OpenCode '#variant' model IDs."""
    model = str(model or "").strip()
    effort = str(effort or "").strip()
    if not model or not effort:
        return model
    if "#" in model:
        return model.rsplit("#", 1)[0] + "#" + effort
    return model


def _variant_fallback(error: str, effort: str, tried: set[str]) -> str | None:
    if "Variant unavailable" not in (error or "") or not effort:
        return None
    for candidate in _VARIANT_FALLBACKS.get(effort, ("",)):
        if candidate not in tried:
            return candidate
    return None


def build_args(exe, c, images):
    # Give every scripted run an explicit title. Otherwise OpenCode generates one
    # with its small_model (often a separate paid model) for each fresh session.
    title = c.get("_title") or ("Noetis chat" if c.get("_chat") else "Noetis translation")
    args = [exe, "run", "--format", "json", "--title", title]
    if not c.get("_no_archived") and supports_archived(exe):
        args += ["--archived"]
    if not c.get("_no_agent"):
        agent = "noetis-chat" if c.get("_chat") else "noetis-translate"
        args += ["--agent", agent]
    if c.get("_session") and supports_session(exe):
        args += ["--session", c["_session"]]
    model = resolve_model(c.get("model") or "", c.get("reasoning_effort") or "")
    if model:
        args += ["--model", model]
    for image in images:
        args += ["--file", str(Path(image).resolve())]
    return args


def _with_loopback_no_proxy(env: dict[str, str]) -> dict[str, str]:
    out = dict(env)
    for key in ("NO_PROXY", "no_proxy"):
        cur = [item.strip() for item in str(out.get(key) or "").split(",") if item.strip()]
        for host in ("127.0.0.1", "localhost"):
            if host not in cur:
                cur.append(host)
        out[key] = ",".join(cur)
    return out


def _mcp_allow_tools(mcp: dict | None) -> list[str]:
    if not mcp:
        return []
    from ..agent.tools import ALL_TOOL_NAMES
    return ["noetis-research*", "mcp__noetis-research__*", *ALL_TOOL_NAMES]


def agent_config(mcp: dict | None = None, *, research_write: bool = False) -> dict:
    base_allow = ("read", "glob", "grep", "list", "websearch", "webfetch", *_mcp_allow_tools(mcp))
    if research_write:
        allow = (*base_allow, "edit", "write", "patch", "bash", "shell")
        deny = ("*", "task", "subagent", "question")
    else:
        allow = base_allow
        deny = ("*", "shell", "bash", "edit", "write", "patch", "task", "subagent", "question")
    cfg: dict = {"agents": {
        "noetis-translate": {
            "description": "Noetis translation: no tools",
            "mode": "primary",
            "permissions": [{"action": action, "resource": "*", "effect": "deny"}
                            for action in ("*", "shell", "bash", "edit", "write", "patch", "task", "subagent", "question")],
        },
        "noetis-chat": {
            "description": "Noetis AutoResearch: project worktree" if research_write else ("Noetis chat: read-only research" + (" + AutoResearch MCP" if mcp else "")),
            "mode": "primary",
            "permissions": ([{"action": action, "resource": "*", "effect": "deny"} for action in deny]
                            + [{"action": action, "resource": "*", "effect": "allow"} for action in allow]),
        },
    }}
    if mcp and mcp.get("url"):
        cfg["mcp"] = {
            "servers": {
                "noetis-research": {
                    "type": "remote",
                    "url": str(mcp["url"]),
                    "headers": {str(k): str(v) for k, v in (mcp.get("headers") or {}).items()},
                }
            }
        }
    return cfg


def write_agent_config(work: Path, mcp: dict | None = None, *, research_write: bool = False) -> None:
    """Project-level agents keep shell/write tools hidden even when the user's
    global OpenCode config allows them."""
    target = work / "opencode.json"
    content = json.dumps(agent_config(mcp, research_write=research_write), ensure_ascii=False)
    try:
        if target.is_file() and target.read_text(encoding="utf-8") == content:
            return
    except OSError:
        pass
    target.write_text(content, encoding="utf-8")


def _sync_chat_files(source: Path, work: Path) -> None:
    """Backward-compatible wrapper for the shared workspace sync helper."""
    sync_chat_workspace(source, work)


def environment(chat=False, mcp: dict | None = None, *, research_write: bool = False):
    env = _with_loopback_no_proxy(dict(netcheck.proxy_env() or os.environ))
    permissions = opencode_permissions(chat)
    if chat:
        env["OPENCODE_ENABLE_EXA"] = "true"
    if chat and mcp:
        for tool in _mcp_allow_tools(mcp):
            permissions[tool] = "allow"
    if chat and research_write:
        for tool in ("edit", "write", "patch", "bash", "shell"):
            permissions[tool] = "allow"
    env.update(OPENCODE_DISABLE_AUTOUPDATE="true", OPENCODE_DISABLE_CLAUDE_CODE="true",
               OPENCODE_DISABLE_DEFAULT_PLUGINS="true",
               OPENCODE_PERMISSION=json.dumps(permissions))
    deny = ("task", "subagent", "question") if (chat and research_write) else ("shell", "bash", "edit", "write", "patch", "task", "subagent", "question")
    rules = [{"action": "*", "resource": "*", "effect": "deny"}]
    rules += [{"action": action, "resource": "*", "effect": "deny"} for action in deny]
    if chat:
        allow = ("read", "glob", "grep", "list", "websearch", "webfetch", *_mcp_allow_tools(mcp))
        if research_write:
            allow = (*allow, "edit", "write", "patch", "bash", "shell")
        rules += [{"action": action, "resource": "*", "effect": "allow"} for action in allow]
    env["OPENCODE_CONFIG_CONTENT"] = json.dumps({
        "autoupdate": False, "share": "disabled", "permission": permissions, "permissions": rules,
        **agent_config(mcp if chat else None, research_write=bool(chat and research_write)),
    })
    return env


def parse(out):
    texts, error, used = {}, "", {"input": 0, "output": 0, "cached": 0}
    for line in out.splitlines():
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if not isinstance(ev, dict):
            continue
        part = ev.get("part") or {}
        if ev.get("type") == "text" and not part.get("synthetic") and not part.get("ignored"):
            text = strip_protocol(str(part.get("text") or ""))
            if text:
                texts[part.get("id") or str(len(texts))] = text
        if ev.get("type") == "error":
            problem = ev.get("error") or {}
            error = str(problem.get("data", {}).get("message") or problem.get("message") or problem) if isinstance(problem, dict) else str(problem)
        if ev.get("type") == "step_finish":
            tokens = part.get("tokens") or {}
            cache = tokens.get("cache") or {}
            cached = int(cache.get("read") or 0)
            step_input = int(tokens.get("input") or 0) + cached + int(cache.get("write") or 0)
            step_output = int(tokens.get("output") or 0) + int(tokens.get("reasoning") or 0)
            used["input"] += step_input
            used["cached"] += cached
            used["output"] += step_output
            used["last_context"] = {"cached": cached, "fresh": step_input - cached, "output": step_output}
    return "\n\n".join(texts.values()).strip(), error, used


def strip_protocol(text: str) -> str:
    if not text or "DSML" not in text and "<tool_call" not in text.lower():
        return text
    text = re.sub(r"<[^>]*DSML[^>]*>.*?</[^>]*DSML[^>]*>", "", text, flags=re.I | re.S)
    text = re.sub(r"(?im)^.*<\s*[|｜]\s*DSML\s*[|｜].*$", "", text)
    text = re.sub(r"<[^>\n]*DSML[^>\n]*>", "", text, flags=re.I)
    text = re.sub(r"<tool_call\b.*?</tool_call>", "", text, flags=re.I | re.S)
    text = re.sub(r"<[^>\n]*tool_call[^>\n]*>", "", text, flags=re.I)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def has_protocol(raw: str) -> bool:
    return "DSML" in raw or "<tool_call" in raw.lower()


def _once(exe: str, c: dict, prompt: str, source: Path, images: list[Path], cancel, work: Path):
    from . import engines
    env = environment(bool(c.get("_chat")))
    if c.get("_chat"):
        sync_chat_workspace(source, work)
    write_agent_config(work)
    env["PWD"] = str(work.resolve())
    proc = subprocess.Popen(build_args(exe, c, images), cwd=work, env=env,
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, encoding="utf-8", errors="replace", creationflags=engines._NO_WINDOW)
    try:
        out = engines._communicate(proc, prompt, int(c.get("timeout") or 1200), cancel)
    finally:
        # Windows keeps the working directory locked until the process exits.
        if proc.poll() is None:
            proc.kill()
        proc.wait()
    text, error, used = parse(out)
    return text, error, used, out


def stream(c, prompt, cwd, images, cancel=None, meter=None):
    """Stream text deltas line-by-line from `opencode run --format json`."""
    from . import engines
    exe = path(c)
    if not exe:
        raise engines.EngineError(tr("找不到 OpenCode 命令，请先安装并配置模型"))
    c = dict(c)
    source = Path(c.get("_source") or cwd)
    if c.get("_workdir"):
        work = Path(c["_workdir"]).expanduser()
        work.mkdir(parents=True, exist_ok=True)
        context = nullcontext(work)
    else:
        context = tempfile.TemporaryDirectory(prefix="noetis-opencode-")

    with context as work:
        work_path = Path(work)

        def attempt(active_prompt: str):
            mcp = c.get("_mcp") if c.get("_chat") else None
            research_write = bool(c.get("_research_write"))
            env = environment(bool(c.get("_chat")), mcp=mcp, research_write=research_write)
            if c.get("_chat") and not research_write:
                sync_chat_workspace(source, work_path)
            write_agent_config(work_path, mcp=mcp, research_write=research_write)
            env["PWD"] = str(work_path.resolve())
            proc = subprocess.Popen(build_args(exe, c, images), cwd=work_path, env=env,
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    text=True, bufsize=1, encoding="utf-8", errors="replace",
                                    creationflags=engines._NO_WINDOW)

            def feed_stdin():
                try:
                    if proc.stdin:
                        proc.stdin.write(active_prompt)
                        proc.stdin.close()
                except OSError:
                    pass

            threading.Thread(target=feed_stdin, daemon=True).start()
            done = threading.Event()
            timed_out = [False]
            timeout_s = int(c.get("timeout") or 1200)
            deadline = time.monotonic() + timeout_s

            def watchdog():
                while not done.wait(0.2):
                    if cancel is not None and cancel.is_set():
                        if proc.poll() is None:
                            proc.kill()
                        return
                    if time.monotonic() >= deadline:
                        timed_out[0] = True
                        if proc.poll() is None:
                            proc.kill()
                        return

            threading.Thread(target=watchdog, daemon=True).start()
            emitted: dict[str, str] = {}
            emitted_order: list[str] = []
            emitted_any = False
            raw_lines: list[str] = []
            error = ""
            used: dict = {"input": 0, "output": 0, "cached": 0}
            try:
                for line in proc.stdout:
                    if cancel is not None and cancel.is_set():
                        raise engines.Cancelled()
                    raw_lines.append(line)
                    try:
                        ev = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(ev, dict):
                        continue
                    part = ev.get("part") or {}
                    if ev.get("type") == "text" and not part.get("synthetic") and not part.get("ignored"):
                        cleaned = strip_protocol(str(part.get("text") or ""))
                        if cleaned:
                            pid = str(part.get("id") or len(emitted_order))
                            prev = emitted.get(pid, "")
                            if pid not in emitted:
                                if emitted_any:
                                    yield "\n\n"
                                emitted_order.append(pid)
                                emitted[pid] = cleaned
                                emitted_any = True
                                yield cleaned
                            elif cleaned.startswith(prev) and len(cleaned) > len(prev):
                                delta = cleaned[len(prev):]
                                emitted[pid] = cleaned
                                emitted_any = True
                                yield delta
                    elif ev.get("type") == "error":
                        problem = ev.get("error") or {}
                        error = (str(problem.get("data", {}).get("message") or problem.get("message") or problem)
                                 if isinstance(problem, dict) else str(problem))
                    elif ev.get("type") == "step_finish":
                        tokens = part.get("tokens") or {}
                        cache = tokens.get("cache") or {}
                        cached = int(cache.get("read") or 0)
                        fresh = int(tokens.get("input") or 0) + int(cache.get("write") or 0)
                        output = int(tokens.get("output") or 0) + int(tokens.get("reasoning") or 0)
                        used["input"] += fresh + cached
                        used["cached"] += cached
                        used["output"] += output
                        used["last_context"] = {"cached": cached, "fresh": fresh, "output": output}
                err_text = proc.stderr.read() if proc.stderr else ""
                if cancel is not None and cancel.is_set():
                    raise engines.Cancelled()
                if timed_out[0]:
                    raise engines.EngineError(tr("OpenCode 超时（超过 {sec} 秒）", sec=timeout_s))
                if not error and proc.wait() != 0 and not emitted_any and err_text.strip():
                    error = err_text.strip()[-400:]
            finally:
                done.set()
                if proc.poll() is None:
                    proc.kill()
                proc.wait()
            full_text = "\n\n".join(emitted[pid] for pid in emitted_order).strip()
            return full_text, error, used, "".join(raw_lines), emitted_any

        tried_efforts = {str(c.get("reasoning_effort") or "")}
        text, error, used, raw, emitted_any = yield from attempt(prompt)
        retry_prompt = prompt
        while not emitted_any and error:
            next_effort = _variant_fallback(error, str(c.get("reasoning_effort") or ""), tried_efforts)
            if next_effort is None:
                break
            tried_efforts.add(next_effort)
            c["reasoning_effort"] = next_effort
            text, error, used, raw, emitted_any = yield from attempt(retry_prompt)
        if not emitted_any and error and c.get("_session") and any(token in error for token in ("Location not found", "Agent not found", "Session not found")):
            c["_session"] = new_session_id()
            sink = c.get("_session_sink")
            if isinstance(sink, list):
                sink.append(c["_session"])
            retry_prompt = c.get("_fresh_prompt") or prompt
            text, error, used, raw, emitted_any = yield from attempt(retry_prompt)
        if not emitted_any and error and "--archived" in error and not c.get("_no_archived"):
            c["_no_archived"] = True
            text, error, used, raw, emitted_any = yield from attempt(retry_prompt)
        if not emitted_any and error and "Agent not found" in error and not c.get("_no_agent"):
            c["_no_agent"] = True
            text, error, used, raw, emitted_any = yield from attempt(retry_prompt)
        if not emitted_any and c.get("_chat") and not error and not text and has_protocol(raw):
            retry = retry_prompt + _PROTOCOL_RETRY
            text, error, used, raw, emitted_any = yield from attempt(retry)
    if error or not text:
        if c.get("_chat") and has_protocol(raw):
            raise engines.EngineError(tr("模型返回了无效的工具调用标记，没有给出回答。请重试，或在设置里换一个模型。"))
        raise engines.EngineError(tr("OpenCode 没有给出结果：{msg}", msg=error or raw[-300:]))
    if meter is not None:
        last_ctx = used.pop("last_context", None)
        win = context_window_for(exe, c.get("model") or "")
        if any(used.values()):
            meter.add(**used, context=last_ctx, context_window=win)


def run(c, prompt, cwd, images, cancel=None, meter=None):
    from . import engines
    exe = path(c)
    if not exe:
        raise engines.EngineError(tr("找不到 OpenCode 命令，请先安装并配置模型"))
    source = Path(c.get("_source") or cwd)
    # Chat sessions must reopen from a stable directory; translations stay isolated.
    if c.get("_workdir"):
        work = Path(c["_workdir"]).expanduser()
        work.mkdir(parents=True, exist_ok=True)
        context = nullcontext(work)
    else:
        context = tempfile.TemporaryDirectory(prefix="noetis-opencode-")
    with context as work:
        tried_efforts = {str(c.get("reasoning_effort") or "")}
        text, error, used, raw = _once(exe, c, prompt, source, images, cancel, Path(work))
        retry_prompt = prompt
        while error:
            next_effort = _variant_fallback(error, str(c.get("reasoning_effort") or ""), tried_efforts)
            if next_effort is None:
                break
            tried_efforts.add(next_effort)
            c["reasoning_effort"] = next_effort
            text, error, used, raw = _once(exe, c, retry_prompt, source, images, cancel, Path(work))
        if error and c.get("_session") and any(token in error for token in ("Location not found", "Agent not found", "Session not found")):
            c["_session"] = new_session_id()
            sink = c.get("_session_sink")
            if isinstance(sink, list):
                sink.append(c["_session"])
            retry_prompt = c.get("_fresh_prompt") or prompt
            text, error, used, raw = _once(exe, c, retry_prompt, source, images, cancel, Path(work))
        if error and "--archived" in error and not c.get("_no_archived"):
            c["_no_archived"] = True
            text, error, used, raw = _once(exe, c, retry_prompt, source, images, cancel, Path(work))
        if error and "Agent not found" in error and not c.get("_no_agent"):
            c["_no_agent"] = True
            text, error, used, raw = _once(exe, c, retry_prompt, source, images, cancel, Path(work))
        if c.get("_chat") and not error and not text and has_protocol(raw):
            retry = retry_prompt + _PROTOCOL_RETRY
            text, error, used, raw = _once(exe, c, retry, source, images, cancel, Path(work))
    if error or not text:
        if c.get("_chat") and has_protocol(raw):
            raise engines.EngineError(tr("模型返回了无效的工具调用标记，没有给出回答。请重试，或在设置里换一个模型。"))
        raise engines.EngineError(tr("OpenCode 没有给出结果：{msg}", msg=error or raw[-300:]))
    if meter is not None:
        context = used.pop("last_context", None)
        win = context_window_for(exe, c.get("model") or "")
        if any(used.values()):
            meter.add(**used, context=context, context_window=win)
    return text

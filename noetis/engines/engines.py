"""翻译 / 回答用的模型后端。

- claude：本机的 Claude Code 无头模式（claude -p），用你已有的登录，不需要 Key；能自己读原页图核对公式和表格。
- codex：本机的 Codex CLI（codex exec），同样用已有登录，原页图作为附件发过去。
- grok / agy / cursor：Grok Build、Antigravity CLI、Cursor CLI，同样用已有登录，自己读原页图（见 agent_cli.py）。
- openai：任何 OpenAI 兼容接口（Ollama、智谱、硅基流动、DeepSeek、Gemini……），在设置里填地址、模型和 Key；
  Chat Completions 和 Responses 两种格式都行（见 openai_api.py）。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
from functools import lru_cache
from pathlib import Path
from uuid import uuid4

from ..app.i18n import tr
from .timing import stage
from . import agent_cli, codebuddy_cli, codex_lean, netcheck, usage, opencode_cli, zcode_cli, qoder_cli
from .workspace_sync import ensure_chat_workdir
from ..app.log import log




class EngineError(RuntimeError):
    pass


class OutputLimitReached(EngineError):
    """The provider explicitly reported an output token limit."""


class Cancelled(RuntimeError):
    pass


ENGINE_NAMES = {"claude": "Claude Code", "codex": "Codex CLI", "codebuddy": "CodeBuddy CLI", "opencode": "OpenCode CLI", "zcode": "ZCode CLI", **{k: v["name"] for k, v in agent_cli.SPECS.items()},
                "openai": "API", "none": "不翻译"}  # i18n-ok 显示时用 engine_name()
ENGINE_NAMES["qoder"] = "Qoder CN CLI"
CLI_ENGINES = ("claude", "codex", "codebuddy", "opencode", "zcode", "qoder", *agent_cli.ENGINES)  # 本机 CLI：起子进程、用已登录的订阅


def engine_name(engine: str | None) -> str:
    return tr("不翻译") if engine == "none" else ENGINE_NAMES.get(engine, engine or "")


def run(cfg: dict, prompt: str, cwd: Path, images: list[Path] | None = None, cancel: threading.Event | None = None,
        meter: usage.Meter | None = None) -> str:
    """meter：传了就把这次调用的 token 用量记进去（整篇翻译时用）。"""
    bad = netcheck.problem(cfg)
    if bad:
        raise EngineError(bad)
    try:
        with stage(meter, "model"):
            return _run(cfg, prompt, cwd, images, cancel, meter)
    except OutputLimitReached:
        raise
    except EngineError as e:
        raise EngineError(netcheck.explain(cfg, str(e))) from None


def _run(cfg: dict, prompt: str, cwd: Path, images: list[Path] | None, cancel: threading.Event | None, meter) -> str:
    engine = cfg.get("engine")
    if engine == "qoder":
        return qoder_cli.run(cfg["qoder"], prompt, cwd, images or [], cancel, meter)
    if engine == "opencode":
        return opencode_cli.run(cfg["opencode"], prompt, cwd, images or [], cancel, meter)
    if engine == "claude":
        return run_claude(cfg["claude"], prompt, cwd, cancel, meter)
    if engine == "codex":
        return run_codex(cfg["codex"], prompt, cwd, images or [], cancel, meter)
    if engine == "codebuddy":
        return codebuddy_cli.run(cfg["codebuddy"], prompt, cwd, images or [], cancel, meter)
    if engine == "zcode":
        return zcode_cli.run(cfg["zcode"], prompt, cwd, images or [], cancel, meter)
    if engine == "openai":
        return run_openai(cfg["openai"], prompt, images or [], cancel, meter)
    if engine in agent_cli.ENGINES:
        return agent_cli.run(engine, cfg[engine], prompt, cwd, cancel, meter)
    raise EngineError(tr("没有配置翻译引擎（设置 → 模型）"))


def image_mode(cfg: dict) -> str:
    """提示词里怎么说原页图：claude（和 grok / agy / cursor）自己用读文件的工具读；codex 和能看图的接口作为附件；其余没有图。"""
    engine = cfg.get("engine")
    if engine == "claude" or engine in agent_cli.ENGINES:
        return "claude"
    if engine in ("codex", "codebuddy", "opencode", "zcode", "qoder") or (engine == "openai" and cfg["openai"].get("vision")):
        return "attached"
    return "text"


def who(cfg: dict) -> str:
    engine = cfg.get("engine")
    if engine == "openai":
        return cfg["openai"].get("model") or "API"
    return engine if engine in CLI_ENGINES else ""


# ---------- 本机 CLI ----------
_NO_WINDOW = 0x08000000 if hasattr(subprocess, "CREATE_NO_WINDOW") else 0
# stream-json 比 json 多一条 rate_limit_event（订阅额度用了百分之几）；-p 下用它必须加 --verbose
_CLAUDE_ARGS = ["--output-format", "stream-json", "--verbose", "--allowedTools", "Read", "--strict-mcp-config",
                "--disable-slash-commands", "--no-session-persistence"]


def claude_path(c: dict) -> str | None:
    return shutil.which(c.get("command") or "claude")


def codex_path(c: dict) -> str | None:
    return shutil.which(c.get("command") or "codex")


def cli_path(engine: str, c: dict) -> str | None:
    """本机 CLI 的可执行文件；没装返回 None。"""
    if engine == "claude":
        return claude_path(c)
    if engine == "codex":
        return codex_path(c)
    if engine == "codebuddy":
        return codebuddy_cli.path(c)
    if engine == "opencode":
        return opencode_cli.path(c)
    if engine == "zcode":
        return zcode_cli.path(c)
    if engine == "qoder":
        return qoder_cli.path(c)
    return agent_cli.path(engine, c)


def new_claude_session_id() -> str:
    return str(uuid4())


@lru_cache(maxsize=8)
def _claude_help(exe: str) -> str:
    try:
        res = subprocess.run([exe, "--help"], capture_output=True, text=True, timeout=5,
                             encoding="utf-8", errors="replace", check=False)
        return res.stdout or ""
    except (OSError, subprocess.SubprocessError):
        return ""


def claude_supports_session(exe: str) -> bool:
    text = _claude_help(exe)
    if not text:
        # 探测不可用时按兼容路径尝试；旧版 CLI 报 unknown option 时 _stream_claude 会降级。
        return True
    return "--session-id" in text and "--resume" in text


@lru_cache(maxsize=16)
def _command_help(exe: str, args: tuple[str, ...]) -> str:
    try:
        res = subprocess.run([exe, *args, "--help"], capture_output=True, text=True, timeout=5,
                             encoding="utf-8", errors="replace", check=False)
        return res.stdout or ""
    except (OSError, subprocess.SubprocessError):
        return ""


def codex_supports_session(exe: str) -> bool:
    text = _command_help(exe, ("exec", "resume"))
    if not text:
        return True
    return "SESSION_ID" in text or "--last" in text


def codex_supports_archive(exe: str) -> bool:
    text = _command_help(exe, ("archive",))
    return bool(text) and ("archive" in text.lower() or "--help" in text.lower())


def archive_codex_session(exe: str, session_id: str) -> bool:
    """Best-effort archive; failures are intentionally silent."""
    if not session_id:
        return False
    try:
        res = subprocess.run([exe, "archive", str(session_id)], capture_output=True, text=True,
                             timeout=15, encoding="utf-8", errors="replace", check=False)
        return res.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _popen(args: list[str], cwd: Path):
    env = netcheck.proxy_env()
    if env is not None:
        existing = [item.strip() for item in str(env.get("NO_PROXY") or env.get("no_proxy") or "").split(",") if item.strip()]
        if "127.0.0.1" not in existing or "localhost" not in existing:
            env = dict(env)
            for host in ("127.0.0.1", "localhost"):
                if host not in existing:
                    existing.append(host)
            env["NO_PROXY"] = ",".join(existing)
    return subprocess.Popen(args, cwd=str(cwd), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, encoding="utf-8", errors="replace", creationflags=_NO_WINDOW,
                            env=env)


def run_claude(c: dict, prompt: str, cwd: Path, cancel=None, meter=None) -> str:
    exe = claude_path(c)
    if not exe:
        raise EngineError(tr("找不到 Claude Code 命令：{cmd}（先装好并登录 Claude Code）", cmd=c.get("command") or "claude"))
    args = [exe, "-p", *_CLAUDE_ARGS]
    if c.get("model"):
        args += ["--model", c["model"]]
    args += list(c.get("extra_args") or [])
    if c.get("reasoning_effort"):
        args += ["--effort", c["reasoning_effort"]]
    # lean（翻译时）：只给 Read 一个工具。--allowedTools 只是免确认，别的内置工具的定义照样每次都发，
    # 实测空调用固定上下文从约 3.2 万 token 降到约 5 千。用户设置（代理、默认模型、登录）照旧读。
    lean = CLAUDE_LEAN if c.get("lean") else []
    try:
        out = _communicate(_popen(args + lean, cwd), prompt, int(c.get("timeout") or 1200), cancel)
    except EngineError as e:
        if not lean or not option_unknown(e):
            raise
        log.warning("Claude Code 不认 --tools，照旧调用：%s", str(e)[-300:])
        out = _communicate(_popen(args, cwd), prompt, int(c.get("timeout") or 1200), cancel)
    events = _json_lines(out)
    res = next((e for e in reversed(events) if e.get("type") == "result"), None)
    if res is None:
        raise EngineError(tr("Claude Code 输出不是 JSON：{out}", out=out[:300]))
    if meter is not None:
        meter.add(**usage.from_claude(res, next((e for e in reversed(events) if e.get("type") == "rate_limit_event"), None)))
    if res.get("is_error") or res.get("subtype", "success") != "success":
        msg = str(res.get("result") or res.get("terminal_reason") or res.get("subtype"))
        if "limit" in msg.lower():
            msg += tr("（用量到上限了，等额度恢复后点“重试”，或在设置里换个引擎）")
        raise EngineError(tr("Claude Code 出错：{msg}", msg=msg))
    return res.get("result") or ""


_CONFIG_ERR = re.compile(r"config|mcp_servers|notify|unknown (field|key)|invalid", re.I)
_OPTION_ERR = re.compile(r"unknown option|--tools", re.I)
CLAUDE_LEAN = ["--tools", "Read"]  # 只给 Read 一个工具（见 run_claude）


def option_unknown(err) -> bool:
    """Claude Code 版本太旧、不认 --tools 时的报错。"""
    return bool(_OPTION_ERR.search(str(err)))


def for_translation(cfg: dict) -> dict:
    """翻译精简配置；问答在 chat_tools.for_chat 中附加只读研究工具。"""
    out = dict(cfg)
    for e in ("claude", "codex"):
        if isinstance(cfg.get(e), dict):
            out[e] = {**cfg[e], "lean": True}
    return out


_RESUME_ERR = re.compile(r"session|thread|resume|not found|no such|unknown option|unexpected argument|does not exist", re.I)


def _codex_session_id(out: str) -> str:
    for ev in _json_lines(out):
        for key in ("thread_id", "session_id", "threadId", "sessionId"):
            val = ev.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
        for nested_key in ("thread", "session"):
            nested = ev.get(nested_key)
            if isinstance(nested, dict):
                for key in ("id", "thread_id", "session_id"):
                    val = nested.get(key)
                    if isinstance(val, str) and val.strip():
                        return val.strip()
    return ""


def _codex_error_from_events(events: list[dict], out: str) -> str:
    errs = [str(e.get("message") or (e.get("error") or {}).get("message") or "")
            for e in events if e.get("type") in ("error", "turn.failed")]
    return next((m for m in reversed(errs) if m), "") or (out or "")[-300:]


def run_codex(c: dict, prompt: str, cwd: Path, images: list[Path], cancel=None, meter=None) -> str:
    """c["lean"]：不拉起用户 Codex 配置里的 MCP 服务（翻译时用，见 codex_lean）。
    这些覆盖参数让 Codex 报配置错误时，去掉它们照旧再调一次。"""
    exe = codex_path(c)
    if not exe:
        raise EngineError(tr("找不到 Codex 命令：{cmd}（先装好并登录 Codex CLI）", cmd=c.get("command") or "codex"))
    c = dict(c)
    cwd = ensure_chat_workdir(c, Path(cwd), "codex")
    lean = codex_lean.args() if c.get("lean") else []
    sink = c.get("_session_sink")

    def capture(out: str):
        sid = _codex_session_id(out)
        if sid and isinstance(sink, list):
            sink.append(sid)

    def attempt(cfg: dict, prompt_text: str) -> tuple[str, str, EngineError | None]:
        try:
            text, out = _codex_once(exe, cfg, prompt_text, cwd, images, cancel, lean)
        except EngineError as e:  # 配置覆盖不被认时 codex 直接退出、只写 stderr
            if not lean or not _CONFIG_ERR.search(str(e)) or _RESUME_ERR.search(str(e)):
                return "", "", e
            text, out = "", str(e)
        if not text and lean and _CONFIG_ERR.search(out or "") and not _RESUME_ERR.search(out or ""):
            log.warning("Codex 不认关掉 MCP 的参数，照旧调用：%s", (out or "")[-300:])
            try:
                text, out = _codex_once(exe, cfg, prompt_text, cwd, images, cancel, [])
            except EngineError as e:
                return "", out, e
        events = _json_lines(out)
        capture(out)
        if text:
            return text, out, None
        return text, out, EngineError(tr("Codex 没有给出结果：{msg}", msg=_codex_error_from_events(events, out)))

    resume_attempt = bool(c.get("_chat") and not c.get("_no_session") and c.get("_session") and not c.get("_fresh_session"))
    text, out, error = attempt(c, prompt)
    if error is not None and resume_attempt:
        fresh_cfg = {**c, "_session": "", "_fresh_session": True}
        fresh_prompt = str(c.get("_fresh_prompt") or prompt)
        text, out, error = attempt(fresh_cfg, fresh_prompt)
    if error is not None:
        if len(error.args) == 1 and isinstance(error.args[0], str) and error.args[0].startswith("Codex 没有给出结果"):
            raise error
        # Keep original error text for direct EngineError raised by _codex_once.
        raise EngineError(str(error))
    events = _json_lines(out)
    if meter is not None:
        for e in events:
            if e.get("type") == "turn.completed":
                meter.add(**usage.from_codex(e))
    return text


def _codex_once(exe: str, c: dict, prompt: str, cwd: Path, images: list[Path], cancel, extra: list[str]) -> tuple[str, str]:
    fd, last = tempfile.mkstemp(suffix=".txt", prefix="noetis-codex-")
    os.close(fd)
    chat_session = bool(c.get("_chat")) and not c.get("_no_session")
    resume_id = str(c.get("_session") or "") if chat_session and not c.get("_fresh_session") else ""
    if resume_id:
        # codex exec resume 不接受 --sandbox / --color；只传帮助里确认支持的选项。
        # 按官方用法 codex exec resume [OPTIONS] [SESSION_ID] [PROMPT]，选项必须在 SESSION_ID 前。
        args = [exe, "exec", "resume", "--skip-git-repo-check", "--json", "-o", last]
    else:
        sandbox_mode = "workspace-write" if c.get("_research_write") else "read-only"
        args = [exe, "exec", "--skip-git-repo-check", "--sandbox", sandbox_mode, "--color", "never", "--json", "-o", last]
        if not chat_session:
            args += ["--ephemeral"]
    if c.get("model"):
        args += ["--model", c["model"]]
    mcp = c.get("_mcp") if c.get("_chat") else None
    if isinstance(mcp, dict) and mcp.get("url"):
        args += ["-c", f'mcp_servers.noetis_research.url={json.dumps(str(mcp["url"]))}']
        headers = mcp.get("headers") or {}
        if headers:
            pairs = ", ".join(f"{json.dumps(str(k))} = {json.dumps(str(v))}" for k, v in headers.items())
            args += ["-c", f"mcp_servers.noetis_research.http_headers={{{pairs}}}"]
    for img in images:
        args += ["-i", str(img)]
    user_extra = list(c.get("extra_args") or [])
    if resume_id:
        filtered = []
        skip_next = False
        for arg in user_extra:
            if skip_next:
                skip_next = False
                continue
            if arg in ("--sandbox", "-s", "--color", "-C", "--cd", "--add-dir"):
                skip_next = True
                continue
            if str(arg).startswith(("--sandbox=", "--color=", "--cd=", "--add-dir=")):
                continue
            filtered.append(arg)
        user_extra = filtered
    args += user_extra
    for field, key in (("reasoning_effort", "model_reasoning_effort"), ("service_tier", "service_tier")):
        if c.get(field):
            args += ["-c", key + "=" + json.dumps(c[field])]
    args += extra
    if c.get("_chat"):
        # Codex dispatches built-in web search through its code-mode host.
        args += ["-c", "features.code_mode_host=true", "-c", 'web_search="live"']
    elif extra:
        args += ["-c", "features.code_mode_host=false"]
    if resume_id:
        # resume 不传 --sandbox，用配置覆盖强制只读沙箱，避免受用户全局 config.toml 影响。
        args += ["-c", 'sandbox_mode="read-only"', resume_id, "-"]
    else:
        args += ["-"]
    try:
        out = _communicate(_popen(args, cwd), prompt, int(c.get("timeout") or 1200), cancel)
        try:
            text = Path(last).read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            text = ""
    finally:
        Path(last).unlink(missing_ok=True)
    return text, out


def _json_lines(out: str) -> list[dict]:
    """CLI 一行一个 JSON 事件；夹杂的非 JSON 行跳过。"""
    events = []
    for line in (out or "").splitlines():
        line = line.strip()
        if line.startswith("{"):
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError:
                pass
    return events


def _communicate(proc, stdin_text: str, timeout: int, cancel) -> str:
    result = {}

    def talk():
        result["out"], result["err"] = proc.communicate(stdin_text)

    t = threading.Thread(target=talk, daemon=True)
    t.start()
    waited = 0.0
    while t.is_alive():
        t.join(0.5)
        waited += 0.5
        if cancel is not None and cancel.is_set():
            proc.kill()
            raise Cancelled()
        if waited > timeout:
            proc.kill()
            raise EngineError(tr("超过 {n} 秒没有结果", n=timeout))
    if proc.returncode not in (0, None) and not result.get("out"):
        raise EngineError((result.get("err") or "")[-500:] or tr("退出码 {code}", code=proc.returncode))
    return result.get("out", "")


# ---------- OpenAI 兼容接口 ----------
def run_openai(c: dict, prompt: str, images: list[Path], cancel=None, meter=None) -> str:
    from . import openai_api  # 它要用本文件的 EngineError，放这里免得循环导入
    return openai_api.complete(c, prompt, images, cancel, meter)


def parse_json(text: str):
    """从模型输出里取出 JSON（容忍 ```json 围栏和前后废话）。"""
    from .model_json import extract
    obj, error = extract(text)
    if obj is not None:
        return obj
    if error is None:
        raise EngineError(tr("模型输出里没有 JSON：{out}", out=text[:200]))
    raise EngineError(tr("模型输出的 JSON 格式有错（{err}），会自动重试", err=error))


def _version(exe: str) -> str:
    try:
        return subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=30,
                              creationflags=_NO_WINDOW).stdout.strip().splitlines()[0]
    except Exception:  # noqa: BLE001
        return ""


def test(cfg: dict) -> dict:
    """设置页“测试”按钮：真的让模型回一句，确认引擎能用。"""
    engine = cfg.get("engine")
    if engine in CLI_ENGINES:
        exe = cli_path(engine, cfg[engine])
        if not exe:
            return {"ok": False, "message": tr("找不到 {engine} 命令，先安装并登录", engine=engine)}
    if engine == "none":
        return {"ok": True, "message": tr("未启用自动翻译")}
    try:
        out = run(cfg, '只回复 JSON，不要别的文字：{"ok": true}', Path(tempfile.gettempdir()), None, None)  # i18n-ok
        parse_json(out)
        return {"ok": True, "message": tr("可以用：{out}", out=out.strip()[:40])}
    except (EngineError, Cancelled) as e:
        return {"ok": False, "message": str(e)[:300]}

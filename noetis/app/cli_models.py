"""Claude Code / Codex CLI 能选哪些模型，给设置页的下拉框用。

- Codex：设置页查询当前 CLI 的模型目录，旧 CLI 读取 ~/.codex/models_cache.json；按 CLI 的顺序列出可见项；
  默认模型是 ~/.codex/config.toml 里的 model。
- Claude：opus / sonnet / haiku 是 Claude Code 的别名，会用它支持的最新版；
  实际是哪个版本记在 .models-seen.json（见 chat_models.remember）：每次回答时记一次；
  另外 probe_claude() 在服务启动时把还没记过的别名查一遍（Claude Code 升级后重查），名单里一开始就有版本号。
  不指定模型时 Claude Code 用哪个（“跟随默认”）：~/.claude/settings.json 里写了 model 就是它，没写就看探测时记下的 _default。
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import os
import re
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from ..chat import chat_models
from . import codex_catalog
from ..engines import engines, netcheck
from .i18n import tr
from .log import log
from ..engines.presets import PRESETS

_probing = threading.Lock()
_cli_cache_lock = threading.Lock()
_cli_cache: dict[tuple[str, str], tuple[float, list[dict]]] = {}
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_MODEL_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@/#-]*$")
CLAUDE_ALIASES = [("opus", "Opus", "最强"), ("sonnet", "Sonnet", "快、省"), ("haiku", "Haiku", "最快最省")]  # i18n-ok 显示时用 _alias_desc()


def _alias_desc(alias: str) -> str:
    return {"opus": tr("最强"), "sonnet": tr("快、省"), "haiku": tr("最快最省")}.get(alias, "")


def codex(options=None, fresh=False) -> dict:
    """{"default": slug, "models": [{"id", "name", "desc"}]}；Codex 没装或没登录过就是空名单。"""
    out: list[dict] = []
    try:
        home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
        ms = [m for m in codex_catalog.models(home, options, fresh)
              if isinstance(m, dict) and m.get("visibility") == "list" and m.get("slug")]
        ms.sort(key=lambda m: m.get("priority", 99))
        out = [{"id": m["slug"], "name": m.get("display_name") or m["slug"], "desc": m.get("description") or "",
                "reasoning_levels": [r["effort"] for r in m.get("supported_reasoning_levels", []) if isinstance(r, dict) and r.get("effort")],
                "default_reasoning": m.get("default_reasoning_level") or ""} for m in ms]
    except (OSError, ValueError, AttributeError):
        pass
    default = chat_models.codex_default_model()
    if default and not any(m["id"] == default for m in out):
        out.insert(0, {"id": default, "name": default, "desc": "", "reasoning_levels": [], "default_reasoning": ""})
    return {"default": default, "models": out,
            "configured_reasoning": chat_models.codex_config_value("model_reasoning_effort"),
            "configured_tier": chat_models.codex_config_value("service_tier")}


def claude_default() -> str:
    """Claude Code 不指定模型时用的那个，显示名（Claude Opus 5.5）；不知道就空。"""
    try:
        model = json.loads((Path.home() / ".claude" / "settings.json").read_text(encoding="utf-8")).get("model") or ""
    except (OSError, ValueError, AttributeError):
        model = ""
    actual = (chat_models.actual_of(model) or model) if model else chat_models.actual_of("_default")
    if actual in ("opus", "sonnet", "haiku", "fable"):  # 别名还没查到对应版本
        return "Claude " + actual.capitalize()
    return chat_models.pretty(actual) if actual else ""


def claude() -> dict:
    """{"default": "Claude Opus 5.5", "models": [{"id": "opus", "name": "Opus", "desc": "最强", "actual": "Claude Opus 5.5"}]}"""
    try:
        settings = json.loads((Path.home() / ".claude" / "settings.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        settings = {}
    effort = os.environ.get("CLAUDE_CODE_EFFORT_LEVEL") or settings.get("effortLevel") or ""
    return {"configured_reasoning": effort, "default": claude_default(), "models": [{"id": a, "name": n, "desc": _alias_desc(a), "actual": chat_models.pretty(chat_models.actual_of(a)) if chat_models.actual_of(a) else ""}
                       for a, n, _ in CLAUDE_ALIASES]}


def probe_claude(c: dict, version: str) -> None:
    """让 Claude Code 报一下 opus / sonnet / haiku 现在各指向哪个版本。
    它启动时第一行（init 事件）就带着实际模型名，这时还没发请求；读到就结束进程，不花 token。"""
    exe = engines.claude_path(c)
    if not exe or (chat_models.actual_of("_claude_version") == version
                   and all(chat_models.actual_of(a) for a in [x for x, _, _ in CLAUDE_ALIASES] + ["_default"])):
        return
    if not _probing.acquire(blocking=False):  # 上一轮还没查完
        return
    try:
        _probe(exe, version)
    finally:
        _probing.release()


def _probe(exe: str, version: str) -> None:
    for alias in [a for a, _, _ in CLAUDE_ALIASES] + ["_default"]:  # _default：不带 --model，看它默认用哪个
        proc = engines._popen([exe, "-p", *([] if alias == "_default" else ["--model", alias]), "--output-format", "stream-json", "--verbose",
                               "--strict-mcp-config", "--disable-slash-commands", "--no-session-persistence"],
                              Path(tempfile.gettempdir()))
        try:
            proc.stdin.write(".")
            proc.stdin.close()
            for _, line in zip(range(20), proc.stdout):
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                if ev.get("type") == "system" and ev.get("subtype") == "init":
                    chat_models.remember(alias, ev.get("model", ""))
                    break
        except Exception:  # noqa: BLE001 —— 查不到就等第一次回答时再记
            log.info("查 Claude 别名 %s 失败", alias, exc_info=True)
        finally:
            proc.kill()
    chat_models.remember("_claude_version", version)


def _parse_agy_models(stdout: str) -> list[dict]:
    out: list[dict] = []
    seen: set[str] = set()
    for raw in (stdout or "").splitlines():
        line = _ANSI_RE.sub("", raw).strip()
        if not line:
            continue
        if "\t" in line:
            mid, name = line.split("\t", 1)
            mid, name = mid.strip(), name.strip()
        else:
            mid, name = line, line
        if not mid or mid in seen or not _MODEL_ID_RE.match(mid):
            continue
        seen.add(mid)
        out.append({"id": mid, "name": name or mid, "desc": ""})
    return out


def _parse_opencode_models(stdout: str) -> list[dict]:
    out: list[dict] = []
    seen: set[str] = set()
    for raw in (stdout or "").splitlines():
        line = _ANSI_RE.sub("", raw).strip()
        if not line or "/" not in line or any(ch.isspace() for ch in line):
            continue
        if line in seen or not _MODEL_ID_RE.match(line):
            continue
        seen.add(line)
        out.append({"id": line, "name": line, "desc": ""})
    return out


def _read_json_model(*paths: Path) -> str:
    for p in paths:
        try:
            val = json.loads(p.read_text(encoding="utf-8-sig")).get("model")
            if isinstance(val, str) and val.strip():
                return val.strip()
        except (OSError, ValueError, AttributeError):
            continue
    return ""


def _cached_cli_models(engine: str) -> list[dict]:
    with _cli_cache_lock:
        for (eng, _exe), (_ts, rows) in _cli_cache.items():
            if eng == engine and rows:
                return list(rows)
    return []


def _probe_cli_models(engine: str, exe: str | None, parser, fresh: bool = False) -> list[dict]:
    if not exe:
        return []
    key = (engine, exe)
    with _cli_cache_lock:
        when, previous = _cli_cache.get(key, (float("-inf"), None))
        if not fresh and previous is not None and time.monotonic() - when < 300:
            return list(previous)
    rows = None
    try:
        res = subprocess.run(
            [exe, "models"],
            cwd=tempfile.gettempdir(),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=15,
            encoding="utf-8",
            errors="replace",
            check=False,
            env=netcheck.proxy_env(),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if res.returncode == 0:
            parsed = parser(res.stdout)
            if parsed:
                rows = parsed
    except (OSError, subprocess.SubprocessError):
        pass
    with _cli_cache_lock:
        _, prev_now = _cli_cache.get(key, (float("-inf"), None))
        final = rows if rows is not None else (prev_now or [])
        _cli_cache[key] = (time.monotonic(), final)
        return list(final)


def agy(options=None, fresh: bool = False) -> dict:
    default = _read_json_model(Path.home() / ".gemini" / "antigravity-cli" / "settings.json")
    if options is not None:
        exe = engines.agent_cli.path("agy", options)
        rows = _probe_cli_models("agy", exe, _parse_agy_models, fresh=fresh)
    else:
        rows = _cached_cli_models("agy")
    out: dict = {"default": default, "models": rows}
    last = chat_models.actual_of("last-default:agy")
    if last:
        out["last_used"] = last
    return out


def opencode(options=None, fresh: bool = False) -> dict:
    default = _read_json_model(
        Path.home() / ".config" / "opencode" / "opencode.json",
        Path.home() / ".config" / "opencode" / "config.json",
    )
    if options is not None:
        exe = engines.opencode_cli.path(options)
        rows = _probe_cli_models("opencode", exe, _parse_opencode_models, fresh=fresh)
    else:
        rows = _cached_cli_models("opencode")
    out: dict = {"default": default, "models": rows}
    last = chat_models.actual_of("last-default:opencode")
    if last:
        out["last_used"] = last
    return out


def listing(codex_options=None, fresh=False, cfg: dict | None = None) -> dict:
    if cfg is not None:
        with ThreadPoolExecutor(max_workers=3) as pool:
            f_codex = pool.submit(codex, codex_options, fresh)
            f_agy = pool.submit(agy, cfg.get("agy") or {}, fresh)
            f_opencode = pool.submit(opencode, cfg.get("opencode") or {}, fresh)
            catalog = {
                "claude": claude(),
                "codex": f_codex.result(),
                "agy": f_agy.result(),
                "opencode": f_opencode.result(),
            }
    else:
        catalog = {"claude": claude(), "codex": codex(codex_options, fresh)}
        for eng, fn in (("agy", agy), ("opencode", opencode)):
            entry = fn(None, False)
            if entry.get("models") or entry.get("default") or entry.get("last_used"):
                catalog[eng] = entry
    for engine in engines.agent_cli.ENGINES:
        if engine in catalog:
            continue
        last = chat_models.actual_of("last-default:" + engine)
        if last:
            catalog[engine] = {"last_used": last}
    return catalog


def default_model(engine: str) -> str:
    if engine == "claude":
        return claude_default()
    if engine == "codex":
        catalog = codex()
        return next((m["name"] for m in catalog["models"] if m["id"] == catalog["default"]), catalog["default"])
    if engine in ("agy", "opencode"):
        catalog = agy() if engine == "agy" else opencode()
        return next((m["name"] for m in catalog["models"] if m["id"] == catalog["default"]), catalog["default"])
    return ""


def engine_label(cfg: dict) -> str:
    """文献库右上角的引擎标签：“Claude Code · Claude Opus 5.5”“DeepSeek · deepseek-v4-flash”。"""
    e = cfg.get("engine")
    if e == "openai":
        preset = next((p["name"] for p in PRESETS if p["id"] == cfg["openai"].get("preset")), "API")
        return f"{preset.split('（')[0]} · {cfg['openai'].get('model') or tr('未填模型')}"  # i18n-ok （ 是拆预设名
    name = engines.engine_name(e)
    if e in engines.CLI_ENGINES and not cfg[e].get("model"):
        return name + " · " + (default_model(e) or tr("跟随 CLI 默认（型号未确认）"))
    if e == "claude":  # 带上实际用的模型：Claude Code · Claude Opus 5.5
        m = cfg["claude"].get("model") or ""
        actual = chat_models.actual_of(m) if m else ""
        model = chat_models.pretty(actual) if actual else ("Claude " + m.capitalize() if m in ("opus", "sonnet", "haiku") else m) if m else claude_default()
    elif e == "codex":
        model = chat_models.label({"engine": "codex", "model": cfg["codex"].get("model") or ""})
    elif e in engines.CLI_ENGINES:
        model = cfg[e].get("model") or ""
    else:
        model = ""
    return f"{name} · {model}" if model and model != "GPT" else name

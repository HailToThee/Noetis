"""Unified stateful chat-session capability registry across engines."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable
from uuid import uuid4

from ..app import config
from ..engines import (agent_cli, codebuddy_cli, engines, openai_api, opencode_cli,
                       qoder_cli, zcode_cli)


@dataclass(frozen=True)
class SessionCapability:
    key: str
    kind: str  # "cli" | "responses"
    new_session: Callable[[], str]
    fingerprint: str | None = None


def capability(ecfg: dict) -> SessionCapability | None:
    engine = ecfg.get("engine") or ""
    if engine == "opencode":
        exe = opencode_cli.path(ecfg.get("opencode") or {})
        if exe and opencode_cli.supports_session(exe):
            return SessionCapability("opencode", "cli", opencode_cli.new_session_id)
    elif engine == "claude":
        exe = engines.claude_path(ecfg.get("claude") or {})
        if exe and engines.claude_supports_session(exe):
            return SessionCapability("claude", "cli", engines.new_claude_session_id)
    elif engine == "codex":
        exe = engines.codex_path(ecfg.get("codex") or {})
        if exe and engines.codex_supports_session(exe):
            return SessionCapability("codex", "cli", lambda: "")
    elif engine == "codebuddy":
        exe = codebuddy_cli.path(ecfg.get("codebuddy") or {})
        if exe and codebuddy_cli.supports_session(exe):
            return SessionCapability("codebuddy", "cli", codebuddy_cli.new_session_id)
    elif engine == "zcode":
        exe = zcode_cli.path(ecfg.get("zcode") or {})
        if exe and zcode_cli.supports_session(exe):
            return SessionCapability("zcode", "cli", lambda: str(uuid4()))
    elif engine == "qoder":
        exe = qoder_cli.path(ecfg.get("qoder") or {})
        if exe and qoder_cli.supports_session(exe):
            return SessionCapability("qoder", "cli", lambda: str(uuid4()))
    elif engine in agent_cli.ENGINES:
        exe = agent_cli.path(engine, ecfg.get(engine) or {})
        if exe and agent_cli.supports_session(engine, exe):
            return SessionCapability(engine, "cli", lambda: str(uuid4()))
    elif engine == "openai":
        o = ecfg.get("openai") or {}
        if openai_api.kind(o) == "responses":
            return SessionCapability("openai_responses", "responses", lambda: "",
                                     fingerprint=openai_api.session_fingerprint(o))
    return None


def isolated_workdir(engine: str, ws) -> Path:
    return config.HOME / str(engine) / ws.id

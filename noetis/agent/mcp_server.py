"""Streamable HTTP MCP JSON-RPC 2.0 server embedded in Noetis backend (/mcp)."""
from __future__ import annotations

from typing import Any

from .. import __version__
from . import tools

SUPPORTED_PROTOCOLS = ("2025-03-26", "2024-11-05")


def _error(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def _ok(req_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def handle_message(lib, payload: Any, *, run_id: str | None = None) -> dict[str, Any] | None:
    """Process one JSON-RPC 2.0 MCP message; returns None for notifications."""
    if not isinstance(payload, dict) or payload.get("jsonrpc") != "2.0":
        return _error(None, -32600, "Invalid JSON-RPC 2.0 request")
    method = str(payload.get("method") or "")
    req_id = payload.get("id")
    params = payload.get("params") if isinstance(payload.get("params"), dict) else {}

    # Notifications have no id and require no JSON-RPC response body.
    if method.startswith("notifications/") or ("id" not in payload and method == "initialized"):
        return None

    if method == "initialize":
        requested = str(params.get("protocolVersion") or "")
        version = requested if requested in SUPPORTED_PROTOCOLS else SUPPORTED_PROTOCOLS[0]
        return _ok(req_id, {
            "protocolVersion": version,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "noetis-research", "version": __version__},
        })

    if method == "ping":
        return _ok(req_id, {})

    if method == "tools/list":
        return _ok(req_id, {"tools": tools.tool_specs(run_id=run_id)})

    if method == "tools/call":
        name = str(params.get("name") or "").strip()
        if not name:
            return _error(req_id, -32602, "Missing tool name")
        arguments = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        outcome = tools.execute(lib, name, arguments, run_id=run_id)
        return _ok(req_id, {
            "content": outcome["content"],
            "isError": bool(outcome.get("isError")),
        })

    return _error(req_id, -32601, f"Method not found: {method}")

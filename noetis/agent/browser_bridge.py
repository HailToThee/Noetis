"""Loopback bridge between Python backend MCP/tools and Electron's live WebContentsView."""
from __future__ import annotations

import json
import re
import threading
import urllib.error
import urllib.request

_LOOPBACK_RE = re.compile(r"^http://127\.0\.0\.1:\d{2,5}/action$")
_lock = threading.Lock()
_url = ""
_secret = ""
_direct_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def register(url: str, secret: str) -> None:
    """Register Electron's ephemeral loopback browser-agent control endpoint."""
    clean_url = str(url or "").strip()
    clean_secret = str(secret or "").strip()
    if not _LOOPBACK_RE.match(clean_url):
        raise ValueError("Browser agent URL must be a local 127.0.0.1 /action endpoint")
    if len(clean_secret) < 16:
        raise ValueError("Browser agent secret is too short")
    with _lock:
        global _url, _secret
        _url = clean_url
        _secret = clean_secret


def clear() -> None:
    with _lock:
        global _url, _secret
        _url = ""
        _secret = ""


def is_available() -> bool:
    with _lock:
        return bool(_url and _secret)


def call(action: str, params: dict | None = None, *, timeout: float = 25.0) -> dict:
    with _lock:
        url, secret = _url, _secret
    if not url or not secret:
        raise RuntimeError("Built-in desktop browser is not connected (requires Noetis desktop app).")
    payload = json.dumps({"action": str(action), "params": params or {}}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        method="POST",
        headers={
            "Authorization": f"Bearer {secret}",
            "Content-Type": "application/json; charset=utf-8",
        },
    )
    try:
        with _direct_opener.open(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as err:
        raw = err.read().decode("utf-8", "replace")
        try:
            detail = json.loads(raw).get("error") or raw
        except ValueError:
            detail = raw
        raise RuntimeError(f"Browser action failed: {detail[:400]}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as err:
        raise RuntimeError(f"Could not reach built-in browser: {err}") from None
    if not isinstance(data, dict) or not data.get("ok"):
        raise RuntimeError(str((data or {}).get("error") or "Browser action failed"))
    return data.get("result") or {}

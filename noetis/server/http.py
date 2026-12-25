"""HTTPS with system trust and bundled roots, including in frozen builds."""
from __future__ import annotations

import ast
import base64
import fnmatch
import http.client
import io
import os
import re
import shutil
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from functools import lru_cache
from urllib.parse import urlparse

import certifi
import truststore

_PROXY_TTL = 10.0
_GNOME_TTL = _PROXY_TTL  # backward-compatible alias
_gnome_cache: tuple[float, dict[str, str], list[str]] = (0.0, {}, [])
_kde_cache: tuple[float, dict[str, str], list[str]] = (0.0, {}, [])
_LOOPBACK = {"localhost", "127.0.0.1", "::1", "0.0.0.0"}


class _IgnoreList(list):
    """NoProxyFor 列表；ReversedException 为真时它是“只对这些主机用代理”的列表。"""

    def __init__(self, items=(), reversed_exception: bool = False):
        super().__init__(items)
        self.reversed_exception = bool(reversed_exception)


@lru_cache(maxsize=4)
def _context(cafile: str | None, capath: str | None):
    context = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.options |= getattr(ssl, "OP_IGNORE_UNEXPECTED_EOF", 0)
    # Native trust handles macOS Keychain / Windows roots; certifi also makes
    # Linux and PyInstaller builds independent of build-machine CA paths.
    context.load_verify_locations(cafile=certifi.where())
    if cafile or capath:
        context.load_verify_locations(cafile=cafile or None, capath=capath or None)
    return context


def _unquote(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        return value[1:-1]
    return value


def _parse_gnome_proxies(output: str) -> tuple[dict[str, str], list[str]]:
    values: dict[tuple[str, str], str] = {}
    for line in (output or "").splitlines():
        parts = line.strip().split(None, 2)
        if len(parts) == 3:
            values[(parts[0], parts[1])] = parts[2]
    if _unquote(values.get(("org.gnome.system.proxy", "mode"), "")) != "manual":
        return {}, []
    http_host = _unquote(values.get(("org.gnome.system.proxy.http", "host"), ""))
    https_host = _unquote(values.get(("org.gnome.system.proxy.https", "host"), ""))
    try:
        http_port = int(values.get(("org.gnome.system.proxy.http", "port"), "0"))
    except ValueError:
        http_port = 0
    try:
        https_port = int(values.get(("org.gnome.system.proxy.https", "port"), "0"))
    except ValueError:
        https_port = 0
    same = values.get(("org.gnome.system.proxy", "use-same-proxy"), "").strip().lower() == "true"
    http_url = f"http://{http_host}:{http_port}" if http_host and http_port > 0 else ""
    https_url = f"http://{https_host}:{https_port}" if https_host and https_port > 0 else ""
    if same and http_url:
        https_url = http_url
    elif not https_url and http_url:
        https_url = http_url
    elif not http_url and https_url:
        http_url = https_url
    proxies: dict[str, str] = {}
    if http_url:
        proxies["http"] = http_url
    if https_url:
        proxies["https"] = https_url
    ignore: list[str] = []
    raw_ignore = values.get(("org.gnome.system.proxy", "ignore-hosts"), "")
    if raw_ignore.startswith("["):
        try:
            parsed = ast.literal_eval(raw_ignore)
            if isinstance(parsed, list):
                ignore = [str(item).strip() for item in parsed if str(item).strip()]
        except (SyntaxError, ValueError):
            ignore = []
    return proxies, ignore


def _gnome_proxies() -> tuple[dict[str, str], list[str]]:
    global _gnome_cache
    if not sys.platform.startswith("linux"):
        return {}, []
    now = time.monotonic()
    if now - _gnome_cache[0] < _GNOME_TTL:
        return dict(_gnome_cache[1]), list(_gnome_cache[2])
    exe = shutil.which("gsettings")
    if not exe:
        _gnome_cache = (now, {}, [])
        return {}, []
    try:
        res = subprocess.run([exe, "list-recursively", "org.gnome.system.proxy"],
                             capture_output=True, text=True, timeout=1.5, check=False)
        proxies, ignore = _parse_gnome_proxies(res.stdout) if res.returncode == 0 else ({}, [])
    except (OSError, subprocess.SubprocessError):
        proxies, ignore = {}, []
    _gnome_cache = (now, proxies, ignore)
    return dict(proxies), list(ignore)


def _parse_kioslaverc(text: str) -> dict[str, str]:
    """读取 kioslaverc 的 [Proxy Settings] 组（文件格式可能被测试直接喂入）。"""
    values: dict[str, str] = {}
    lines = (text or "").splitlines()
    has_sections = any(line.strip().startswith("[") and line.strip().endswith("]") for line in lines)
    in_group = not has_sections
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith(("#", ";")):
            continue
        if line.startswith("[") and line.endswith("]"):
            in_group = line[1:-1].strip().lower() == "proxy settings"
            continue
        if in_group and "=" in line:
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip()
    return values


def _parse_kde_proxies(data) -> tuple[dict[str, str], _IgnoreList]:
    """解析 KDE Proxy Settings 的 ProxyType/httpProxy/httpsProxy/NoProxyFor。"""
    values = _parse_kioslaverc(data) if isinstance(data, str) else {
        str(k): str(v) for k, v in (data or {}).items()
    }
    lowered = {str(k).lower(): v for k, v in values.items()}

    def get(key: str) -> str:
        return _unquote(str(lowered.get(key.lower(), "") or "")).strip()

    if get("ProxyType") != "1":
        return {}, _IgnoreList()

    def normalize(raw: str) -> str:
        raw = _unquote(str(raw or "")).strip()
        if not raw:
            return ""
        match = re.match(r"^([A-Za-z][A-Za-z0-9+.-]*)://(.*)$", raw)
        scheme = match.group(1).lower() if match else "http"
        rest = (match.group(2) if match else raw).strip()
        # KDE 常见格式是 "host port"；也兼容 "host:port" 与 "http://host:port"。
        if " " in rest:
            host, port = rest.rsplit(None, 1)
            rest = f"{host}:{port}" if port.isdigit() else rest.replace(" ", "")
        if match and scheme not in ("http", "https"):
            return ""
        if scheme not in ("http", "https"):
            scheme = "http"
        return f"{scheme}://{rest}"

    http_url = normalize(get("httpProxy"))
    https_url = normalize(get("httpsProxy"))
    if http_url and not https_url:
        https_url = http_url
    elif https_url and not http_url:
        http_url = https_url
    proxies: dict[str, str] = {}
    if http_url:
        proxies["http"] = http_url
    if https_url:
        proxies["https"] = https_url
    raw_ignore = get("NoProxyFor")
    ignore = [item.strip() for item in re.split(r"[,;]", raw_ignore) if item.strip()]
    reversed_exception = get("ReversedException").lower() in ("1", "true", "yes", "on")
    return proxies, _IgnoreList(ignore, reversed_exception)


_KREADCONFIG_KEYS = ("ProxyType", "httpProxy", "httpsProxy", "NoProxyFor", "ReversedException")


def _kde_proxies() -> tuple[dict[str, str], _IgnoreList]:
    global _kde_cache
    if not sys.platform.startswith("linux"):
        return {}, _IgnoreList()
    now = time.monotonic()
    if now - _kde_cache[0] < _PROXY_TTL:
        cached_ignore = _IgnoreList(_kde_cache[2], getattr(_kde_cache[2], "reversed_exception", False))
        return dict(_kde_cache[1]), cached_ignore
    proxies: dict[str, str] = {}
    ignore = _IgnoreList()
    for name in ("kreadconfig6", "kreadconfig5"):
        exe = shutil.which(name)
        if not exe:
            continue
        try:
            values: dict[str, str] = {}
            ok = True
            for key in _KREADCONFIG_KEYS:
                res = subprocess.run(
                    [exe, "--file", "kioslaverc", "--group", "Proxy Settings", "--key", key],
                    capture_output=True, text=True, timeout=1.5, check=False,
                )
                if res.returncode != 0:
                    ok = False
                    break
                values[key] = (res.stdout or "").strip()
            if ok:
                proxies, ignore = _parse_kde_proxies(values)
                break
        except (OSError, subprocess.SubprocessError):
            continue
    _kde_cache = (now, dict(proxies), ignore)
    return dict(proxies), _IgnoreList(ignore, ignore.reversed_exception)


def _pattern_ignored(host: str, raw: str) -> bool:
    pat = str(raw or "").lower().strip()
    if not pat:
        return False
    if pat == "*":
        return True
    if "*" in pat or "?" in pat:
        if fnmatch.fnmatchcase(host, pat):
            return True
        if pat.startswith("*.") and host == pat[2:]:
            return True
        return False
    if pat.startswith("."):
        return host.endswith(pat) or host == pat[1:]
    return host == pat or host.endswith("." + pat)


def _host_ignored(host: str | None, ignore_hosts: list[str]) -> bool:
    if not host:
        return False
    h = host.strip().lower().strip("[]")
    if h in _LOOPBACK or h.startswith("127.") or h.endswith(".local"):
        return True
    env_no = os.environ.get("no_proxy") or os.environ.get("NO_PROXY") or ""
    env_patterns = [p.strip() for p in env_no.split(",") if p.strip()]
    if env_patterns and any(_pattern_ignored(h, pat) for pat in env_patterns):
        return True
    if getattr(ignore_hosts, "reversed_exception", False):
        # ReversedException：NoProxyFor 里的主机才走代理，其余主机直连。
        allowed = [pat for pat in ignore_hosts if str(pat).strip()]
        return not any(_pattern_ignored(h, pat) for pat in allowed)
    return any(_pattern_ignored(h, pat) for pat in ignore_hosts)


def system_proxies() -> dict[str, str]:
    """Return environment/OS proxies, including GNOME/KDE manual proxies on Linux."""
    proxies = urllib.request.getproxies()
    if proxies.get("http") or proxies.get("https"):
        return proxies
    desktop, ignore = _gnome_proxies()
    if not desktop:
        desktop, ignore = _kde_proxies()
    if not desktop:
        return proxies
    # 反转白名单无法用标准 NO_PROXY 环境变量表达，避免误伤 CLI 代理语义：
    # urlopen() 内部仍会完整使用带 reversed_exception 的桌面代理判定。
    if getattr(ignore, "reversed_exception", False):
        return proxies
    merged = dict(proxies)
    merged.update(desktop)
    no_items = list(dict.fromkeys(["localhost", "127.0.0.1", "::1", *ignore]))
    merged["no"] = ",".join(no_items)
    return merged


def _target_host(url) -> str | None:
    raw = url.full_url if isinstance(url, urllib.request.Request) else str(url)
    return urlparse(raw).hostname


_POOL_LOCK = threading.Lock()
_POOL: dict[tuple, list[tuple[http.client.HTTPConnection, float]]] = {}
_POOL_MAX_PER_KEY = 4
_POOL_IDLE_TTL = 45.0


def _clear_pool() -> None:
    with _POOL_LOCK:
        items = [conn for bucket in _POOL.values() for conn, _ in bucket]
        _POOL.clear()
    for conn in items:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass


def _pool_get(key: tuple) -> http.client.HTTPConnection | None:
    now = time.monotonic()
    stale: list[http.client.HTTPConnection] = []
    chosen = None
    with _POOL_LOCK:
        bucket = _POOL.get(key)
        while bucket:
            conn, ts = bucket.pop()
            if now - ts < _POOL_IDLE_TTL and conn.sock is not None:
                chosen = conn
                break
            stale.append(conn)
        if bucket is not None and not bucket:
            _POOL.pop(key, None)
    for conn in stale:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass
    return chosen


def _pool_put(key: tuple, conn: http.client.HTTPConnection) -> None:
    if conn.sock is None:
        return
    overflow = None
    with _POOL_LOCK:
        bucket = _POOL.setdefault(key, [])
        if len(bucket) >= _POOL_MAX_PER_KEY:
            overflow, _ = bucket.pop(0)
        bucket.append((conn, time.monotonic()))
    if overflow is not None:
        try:
            overflow.close()
        except Exception:  # noqa: BLE001
            pass


class _PooledResponse:
    """File-like HTTPResponse wrapper that returns healthy keep-alive sockets to _POOL."""

    def __init__(self, key: tuple, conn: http.client.HTTPConnection, resp: http.client.HTTPResponse):
        self._key = key
        self._conn = conn
        self._resp = resp
        self.status = resp.status
        self.headers = resp.headers
        self._closed = False

    def read(self, amt: int | None = None) -> bytes:
        return self._resp.read(amt)

    def readline(self, limit: int = -1) -> bytes:
        return self._resp.readline(limit)

    def __iter__(self):
        while True:
            line = self._resp.readline()
            if not line:
                break
            yield line

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        reuse = False
        try:
            if not self._resp.will_close and self._conn.sock is not None:
                if not self._resp.isclosed():
                    # Drain tiny trailing chunked terminator (e.g. "0\r\n\r\n" right after SSE [DONE])
                    # without blocking if caller aborted mid-stream.
                    old_timeout = self._conn.sock.gettimeout()
                    try:
                        self._conn.sock.settimeout(0.05)
                        self._resp.read(256)
                    except OSError:
                        pass
                    finally:
                        if self._conn.sock is not None:
                            try:
                                self._conn.sock.settimeout(old_timeout)
                            except OSError:
                                pass
                reuse = self._resp.isclosed() and not self._resp.will_close and self._conn.sock is not None
        except Exception:  # noqa: BLE001
            reuse = False
        if reuse:
            _pool_put(self._key, self._conn)
        else:
            try:
                self._conn.close()
            except Exception:  # noqa: BLE001
                pass

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()
        return False


def _resolve_proxy_for_pool(scheme: str, host: str, direct: bool) -> str | None:
    if direct or not host:
        return None
    env_proxies = urllib.request.getproxies()
    if env_proxies.get("http") or env_proxies.get("https"):
        no_raw = env_proxies.get("no") or ""
        ignore = [item.strip() for item in no_raw.split(",") if item.strip()]
        if _host_ignored(host, ignore) or urllib.request.proxy_bypass(host):
            return None
        return env_proxies.get(scheme) or env_proxies.get("https") or env_proxies.get("http")
    desktop, ignore = _gnome_proxies()
    if not desktop:
        desktop, ignore = _kde_proxies()
    if desktop and not _host_ignored(host, ignore):
        return desktop.get(scheme) or desktop.get("https") or desktop.get("http")
    return None


def _make_pooled_conn(scheme: str, host: str, port: int, proxy_url: str | None,
                      timeout: float, context) -> tuple[http.client.HTTPConnection, str]:
    if proxy_url:
        p = urlparse(proxy_url)
        p_host = p.hostname
        p_port = p.port or 80
        if not p_host:
            raise OSError("invalid proxy host")
        if scheme == "https":
            conn = http.client.HTTPSConnection(p_host, p_port, timeout=timeout, context=context)
            tunnel_headers = None
            if p.username or p.password:
                creds = base64.b64encode(f"{p.username or ''}:{p.password or ''}".encode("utf-8")).decode("ascii")
                tunnel_headers = {"Proxy-Authorization": f"Basic {creds}"}
            conn.set_tunnel(host, port, headers=tunnel_headers)
            return conn, "relative"
        return http.client.HTTPConnection(p_host, p_port, timeout=timeout), "absolute"
    if scheme == "https":
        return http.client.HTTPSConnection(host, port, timeout=timeout, context=context), "relative"
    return http.client.HTTPConnection(host, port, timeout=timeout), "relative"


def _open_pooled(request: urllib.request.Request, timeout: float, direct: bool, context):
    parsed = urlparse(request.full_url)
    scheme = (parsed.scheme or "").lower()
    host = parsed.hostname
    if scheme not in ("http", "https") or not host:
        return None
    port = parsed.port or (443 if scheme == "https" else 80)
    proxy_url = _resolve_proxy_for_pool(scheme, host, direct)
    if proxy_url and (urlparse(proxy_url).scheme or "").lower() != "http":
        return None  # Let urllib handle non-HTTP proxy schemes if any.

    path_query = parsed.path or "/"
    if parsed.query:
        path_query = f"{path_query}?{parsed.query}"
    req_target = request.full_url if (proxy_url and scheme == "http") else path_query
    method = request.get_method()
    headers = {k: v for k, v in request.header_items() if k.lower() != "host"}
    headers["Connection"] = "keep-alive"
    if proxy_url and scheme == "http":
        p = urlparse(proxy_url)
        if p.username or p.password:
            creds = base64.b64encode(f"{p.username or ''}:{p.password or ''}".encode("utf-8")).decode("ascii")
            headers.setdefault("Proxy-Authorization", f"Basic {creds}")

    pool_key = (scheme, host, port, proxy_url or "", id(context) if scheme == "https" else 0)
    for attempt in range(2):
        conn = _pool_get(pool_key) if attempt == 0 else None
        reused = conn is not None
        if conn is None:
            conn, _ = _make_pooled_conn(scheme, host, port, proxy_url, timeout, context)
        else:
            conn.timeout = timeout
            if conn.sock is not None:
                try:
                    conn.sock.settimeout(timeout)
                except OSError:
                    pass
        try:
            conn.request(method, req_target, body=request.data, headers=headers)
            resp = conn.getresponse()
        except (http.client.HTTPException, OSError):
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass
            if reused and attempt == 0:
                continue
            raise
        if resp.status in (301, 302, 303, 307, 308):
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass
            return None  # Fall back to urllib redirect handling.
        if resp.status >= 400:
            body = resp.read(8192)
            if not resp.will_close and resp.isclosed() and conn.sock is not None:
                _pool_put(pool_key, conn)
            else:
                try:
                    conn.close()
                except Exception:  # noqa: BLE001
                    pass
            raise urllib.error.HTTPError(request.full_url, resp.status, resp.reason, resp.headers, io.BytesIO(body))
        return _PooledResponse(pool_key, conn, resp)
    return None


def urlopen(url, *args, direct: bool = False, **kwargs):
    # urllib can redirect an HTTP request to HTTPS, so use this context for
    # both schemes. It keeps hostname and certificate verification enabled.
    kwargs.setdefault("context", _context(os.environ.get("SSL_CERT_FILE"), os.environ.get("SSL_CERT_DIR")))
    if isinstance(url, urllib.request.Request) and (url.get_header("Connection") or "").lower() == "keep-alive":
        timeout = kwargs.get("timeout", args[1] if len(args) > 1 else 30)
        pooled = _open_pooled(url, timeout=float(timeout or 30), direct=direct, context=kwargs["context"])
        if pooled is not None:
            return pooled
    if direct:
        context = kwargs.pop("context")
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            urllib.request.HTTPSHandler(context=context),
        )
        return opener.open(url, *args, **kwargs)
    env_proxies = urllib.request.getproxies()
    if not (env_proxies.get("http") or env_proxies.get("https")):
        desktop, ignore = _gnome_proxies()
        if not desktop:
            desktop, ignore = _kde_proxies()
        if desktop and not _host_ignored(_target_host(url), ignore):
            context = kwargs.pop("context")
            opener = urllib.request.build_opener(
                urllib.request.ProxyHandler(desktop),
                urllib.request.HTTPSHandler(context=context),
            )
            return opener.open(url, *args, **kwargs)
    return urllib.request.urlopen(url, *args, **kwargs)

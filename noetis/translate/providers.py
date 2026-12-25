"""Selection-translation provider registry and HTTP adapters.

Each provider receives the same `(text, options, from_lang, to_lang)` contract.
Providers only translate plain text; the LLM path stays in selection.py.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import random
import threading
import uuid
from collections.abc import Iterator
from datetime import datetime, timezone
from urllib.error import HTTPError
from urllib.parse import quote, urlencode
from urllib.request import Request

from ..app.i18n import tr
from ..server import http

DEFAULT_TIMEOUT = 15
BAIDU_URL = "https://fanyi-api.baidu.com/api/trans/vip/translate"
ALIBABA_URL = "https://mt.aliyuncs.com/"
DEEPL_FREE = "https://api-free.deepl.com"
DEEPL_PRO = "https://api.deepl.com"
GOOGLE_URL = "https://translation.googleapis.com"


class ProviderError(RuntimeError):
    pass


FIELDS = {
    "llm": [],
    "baidu": [{"key": "appid", "label": "App ID", "placeholder": "百度翻译开放平台 AppID", "secret": False},
              {"key": "key", "label": "密钥", "placeholder": "App Secret Key", "secret": True}],
    "alibaba": [{"key": "access_key_id", "label": "AccessKey ID", "placeholder": "阿里云 AccessKey ID", "secret": False},
                {"key": "access_key_secret", "label": "AccessKey Secret", "placeholder": "阿里云 AccessKey Secret", "secret": True},
                {"key": "region", "label": "Region", "placeholder": "cn-hangzhou", "secret": False}],
    "deepl": [{"key": "api_key", "label": "Auth Key", "placeholder": "DeepL Auth Key（以 :fx 结尾为 Free）", "secret": True},
              {"key": "base_url", "label": "Base URL（可选）", "placeholder": "https://api-free.deepl.com 或 DeepLX 地址", "secret": False}],
    "google": [{"key": "api_key", "label": "API Key", "placeholder": "Google Translate API Key", "secret": True},
               {"key": "base_url", "label": "Endpoint（可选）", "placeholder": "https://translation.googleapis.com", "secret": False}],
    "local": [{"key": "url", "label": "本地服务地址", "placeholder": "http://127.0.0.1:8766", "secret": False},
              {"key": "timeout", "label": "超时（秒）", "placeholder": "60", "secret": False}],
    "ollama": [{"key": "url", "label": "服务地址", "placeholder": "http://127.0.0.1:11434 或 https://api.siliconflow.cn/v1", "secret": False},
               {"key": "model", "label": "模型名称", "placeholder": "hy-mt3-1.8b 或 tencent/Hunyuan-MT-7B", "secret": False},
               {"key": "api_key", "label": "API Key（可选）", "placeholder": "本地留空；云端 OpenAI 兼容接口填 sk-...", "secret": True},
               {"key": "no_proxy", "label": "跳过系统代理（直连）", "placeholder": "国内 API（如硅基流动）建议开启，避免绕代理变慢", "secret": False, "checkbox": True},
               {"key": "timeout", "label": "超时（秒）", "placeholder": "60", "secret": False}],
    "custom": [{"key": "url", "label": "URL", "placeholder": "https://example.com/translate", "secret": False},
               {"key": "method", "label": "Method", "placeholder": "POST 或 GET", "secret": False},
               {"key": "headers", "label": "Headers（JSON）", "placeholder": '{"Authorization":"Bearer <key>"}', "secret": False},
               {"key": "body", "label": "Body 模板", "placeholder": '{"text":"{{text}}","from":"{{from}}","to":"{{to}}"}', "secret": False},
               {"key": "response_path", "label": "响应 JSON 路径", "placeholder": "data.text 或 choices.0.message.content", "secret": False}],
}

PROVIDERS = {
    "llm": "跟随翻译模型",
    "baidu": "百度翻译",
    "alibaba": "阿里翻译",
    "deepl": "DeepL",
    "google": "Google 翻译",
    "local": "本地 CS/AI 英中 (CPU)",
    "ollama": "流式模型 (Ollama / OpenAI 兼容)",
    "custom": "自定义 HTTP API",
}


def schema() -> list[dict]:
    return [{"id": key, "name": name, "fields": FIELDS[key]} for key, name in PROVIDERS.items()]


def detect(text: str) -> str:
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    latin = sum(1 for ch in text if ch.isascii() and ch.isalpha())
    return "zh" if cjk > latin else "en"


def direction(text: str, from_lang: str, to_lang: str) -> tuple[str, str]:
    source = from_lang if from_lang in ("zh", "en") else detect(text)
    target = to_lang if to_lang in ("zh", "en") else ("en" if source == "zh" else "zh")
    return source, target


def _open(url: str, data=None, headers: dict | None = None, timeout: float = DEFAULT_TIMEOUT) -> bytes:
    request = Request(url, data=data, headers={"User-Agent": "Noetis", "Connection": "keep-alive", **(headers or {})})
    try:
        with http.urlopen(request, timeout=timeout) as response:
            return response.read()
    except HTTPError as error:
        detail = error.read(300).decode("utf-8", "replace")
        raise ProviderError(tr("翻译接口返回 {code}：{detail}", code=error.code, detail=detail)) from error
    except Exception as error:  # noqa: BLE001
        raise ProviderError(tr("翻译接口连不上：{msg}", msg=str(error)[:200])) from error


def _json(raw: bytes):
    try:
        return json.loads(raw.decode("utf-8"))
    except ValueError as error:
        raise ProviderError(tr("翻译接口返回了无法解析的内容")) from error


def _chunks(text: str, limit: int = 5000) -> list[str]:
    out, buf, size = [], [], 0
    for line in text.splitlines(keepends=True):
        if len(line) > limit:
            if buf: out.append("".join(buf)); buf, size = [], 0
            out.extend(line[i:i + limit] for i in range(0, len(line), limit))
            continue
        if size + len(line) > limit and buf:
            out.append("".join(buf)); buf, size = [], 0
        buf.append(line); size += len(line)
    if buf: out.append("".join(buf))
    return out or [text[:limit]]


def _baidu(text: str, o: dict, source: str, target: str) -> str:
    appid, key = str(o.get("appid") or "").strip(), str(o.get("key") or "").strip()
    if not appid or not key: raise ProviderError(tr("百度翻译还没填 AppID 或密钥"))
    sep = "\n\n" if "\n\n" in text else "\n"
    parts = []
    for chunk in _chunks(text):
        salt = str(random.randint(32768, 65536))
        sign = hashlib.md5((appid + chunk + salt + key).encode()).hexdigest()
        body = urlencode({"q": chunk, "from": source, "to": target, "appid": appid, "salt": salt, "sign": sign}).encode()
        data = _json(_open(BAIDU_URL, body, {"Content-Type": "application/x-www-form-urlencoded"}, float(o.get("timeout") or DEFAULT_TIMEOUT)))
        if data.get("error_code"): raise ProviderError(tr("百度翻译错误 {code}：{msg}", code=data["error_code"], msg=data.get("error_msg") or ""))
        parts.extend(str(item.get("dst") or "") for item in data.get("trans_result") or [])
    return sep.join(parts)


def _pe(value: str) -> str:
    return quote(str(value), safe="~")


def _alibaba(text: str, o: dict, source: str, target: str) -> str:
    access, secret = str(o.get("access_key_id") or "").strip(), str(o.get("access_key_secret") or "").strip()
    if not access or not secret: raise ProviderError(tr("阿里翻译还没填 AccessKey ID 或 Secret"))
    params = {"Action": "TranslateGeneral", "Format": "JSON", "Version": "2018-10-12", "AccessKeyId": access,
              "SignatureMethod": "HMAC-SHA1", "SignatureNonce": uuid.uuid4().hex, "SignatureVersion": "1.0",
              "Timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
              "RegionId": str(o.get("region") or "cn-hangzhou"), "SourceLanguage": source,
              "TargetLanguage": target, "SourceText": text, "Scene": "general", "FormatType": "text"}
    canonical = "&".join(f"{_pe(k)}={_pe(v)}" for k, v in sorted(params.items()))
    signature = base64.b64encode(hmac.new((secret + "&").encode(), ("GET&%2F&" + _pe(canonical)).encode(), hashlib.sha1).digest()).decode()
    data = _json(_open(ALIBABA_URL + "?" + canonical + "&Signature=" + _pe(signature), timeout=float(o.get("timeout") or DEFAULT_TIMEOUT)))
    code = str(data.get("Code") or "")
    if code and code != "200": raise ProviderError(tr("阿里翻译错误 {code}：{msg}", code=code, msg=data.get("Message") or ""))
    result = (data.get("Data") or {}).get("Translated")
    if not result: raise ProviderError(tr("阿里翻译没有返回译文"))
    return str(result)


def _deepl(text: str, o: dict, source: str, target: str) -> str:
    key = str(o.get("api_key") or "").strip()
    if not key: raise ProviderError(tr("DeepL 还没填 Auth Key"))
    base = str(o.get("base_url") or (DEEPL_FREE if key.endswith(":fx") else DEEPL_PRO)).rstrip("/")
    body = urlencode({"text": text, "target_lang": target.upper(), **({"source_lang": source.upper()} if source else {})}).encode()
    data = _json(_open(base + "/v2/translate", body, {"Authorization": "DeepL-Auth-Key " + key, "Content-Type": "application/x-www-form-urlencoded"}, float(o.get("timeout") or DEFAULT_TIMEOUT)))
    translations = data.get("translations") or []
    if not translations: raise ProviderError(tr("DeepL 没有返回译文"))
    return str(translations[0].get("text") or "")


def _google(text: str, o: dict, source: str, target: str) -> str:
    key = str(o.get("api_key") or "").strip()
    if not key: raise ProviderError(tr("Google 翻译还没填 API Key"))
    base = str(o.get("base_url") or GOOGLE_URL).rstrip("/")
    target_code = "zh-CN" if target == "zh" else "en"
    body = json.dumps({"q": text, "target": target_code, "format": "text", **({"source": "zh" if source == "zh" else "en"} if source else {})}).encode()
    data = _json(_open(base + "/language/translate/v2?key=" + quote(key), body, {"Content-Type": "application/json"}, float(o.get("timeout") or DEFAULT_TIMEOUT)))
    translations = (data.get("data") or {}).get("translations") or []
    if not translations: raise ProviderError(tr("Google 翻译没有返回译文"))
    return str(translations[0].get("translatedText") or "")


def _local_stream(text: str, o: dict, source: str, target: str,
                  cancel: threading.Event | None = None) -> Iterator[str]:
    if (source, target) != ("en", "zh"):
        raise ProviderError(tr("本地 CS/AI 模型只支持英译中"))
    base = str(o.get("url") or "http://127.0.0.1:8766").rstrip("/")
    body = json.dumps({"text": text, "source": source, "target": target, "stream": True}, ensure_ascii=False).encode()
    timeout = float(o.get("timeout") or 60)
    request = Request(base + "/translate", data=body, headers={"User-Agent": "Noetis", "Content-Type": "application/json"})
    try:
        with http.urlopen(request, timeout=timeout) as response:
            ctype = str(response.headers.get("Content-Type") or "").lower()
            if "ndjson" in ctype or "event-stream" in ctype:
                got = False
                for raw_line in response:
                    if cancel and cancel.is_set():
                        return
                    line = raw_line.decode("utf-8", "replace").strip()
                    if not line:
                        continue
                    if line.startswith("data:"):
                        line = line[5:].strip()
                        if line == "[DONE]":
                            break
                    try:
                        ev = json.loads(line)
                    except ValueError:
                        continue
                    if ev.get("error"):
                        raise ProviderError(tr("本地翻译失败：{msg}", msg=str(ev["error"])[:300]))
                    chunk = ev.get("t") or ev.get("delta") or ""
                    if chunk:
                        got = True
                        yield str(chunk)
                    if ev.get("done"):
                        break
                if not got:
                    raise ProviderError(tr("本地翻译没有返回译文"))
                return
            data = _json(response.read())
    except ProviderError:
        raise
    except HTTPError as error:
        detail = error.read(300).decode("utf-8", "replace")
        raise ProviderError(tr("本地翻译服务没有响应，请先启动 Noetis 本地翻译服务。{msg}",
                               msg=tr("翻译接口返回 {code}：{detail}", code=error.code, detail=detail))) from error
    except Exception as error:  # noqa: BLE001
        raise ProviderError(tr("本地翻译服务没有响应，请先启动 Noetis 本地翻译服务。{msg}",
                               msg=str(error)[:200])) from error
    if data.get("error"):
        raise ProviderError(tr("本地翻译失败：{msg}", msg=str(data["error"])[:300]))
    result = data.get("translation")
    if not result:
        raise ProviderError(tr("本地翻译没有返回译文"))
    yield str(result)


def _local(text: str, o: dict, source: str, target: str) -> str:
    return "".join(_local_stream(text, o, source, target))


def _ollama_messages(text: str, model: str, source: str, target: str) -> list[dict[str, str]]:
    tgt_name = "Chinese" if target == "zh" else "English"
    low = model.lower()
    if any(tag in low for tag in ("hy-mt", "hymt", "hunyuan")):
        return [{"role": "user", "content": f"Translate the following segment into {tgt_name}, without additional explanation.\n\n{text}"}]
    sys_prompt = (
        f"You are a professional academic translator. Translate the user text faithfully into concise, fluent "
        f"{'Simplified Chinese' if target == 'zh' else 'English'}. "
        "Keep model/dataset names, citations, numbers, and LaTeX math intact. Output ONLY the translation with no explanation."
    )
    return [{"role": "system", "content": sys_prompt}, {"role": "user", "content": text}]


def _ollama_stream(text: str, o: dict, source: str, target: str,
                   cancel: threading.Event | None = None) -> Iterator[str]:
    base = str(o.get("url") or "http://127.0.0.1:11434").strip().rstrip("/")
    model = str(o.get("model") or "hy-mt3-1.8b").strip()
    if not model:
        raise ProviderError(tr("本地模型还没填模型名称"))
    timeout = float(o.get("timeout") or 60)
    messages = _ollama_messages(text, model, source, target)
    is_openai_compat = base.endswith("/v1") or base.endswith("/chat/completions")
    if is_openai_compat:
        endpoint = base if base.endswith("/chat/completions") else (base + "/chat/completions")
        payload = {
            "model": model,
            "messages": messages,
            "stream": True,
            "temperature": 0.1,
            "top_p": 0.8,
            "max_tokens": max(256, min(4096, len(text) * 3)),
        }
        low_base, low_model = base.lower(), model.lower()
        if "groq.com" in low_base:
            if "qwen3" in low_model:
                payload["reasoning_effort"] = "none"
            elif "gpt-oss" in low_model:
                payload["reasoning_effort"] = "low"
        elif "siliconflow." in low_base:
            if any(tag in low_model for tag in ("qwen3", "glm-5", "ling", "deepseek-v4")):
                payload["enable_thinking"] = False
    else:
        endpoint = base if base.endswith("/api/chat") else (base + "/api/chat")
        payload = {
            "model": model,
            "messages": messages,
            "stream": True,
            "options": {
                "temperature": 0.1,
                "top_p": 0.8,
                "repeat_penalty": 1.05,
                "num_predict": max(256, min(4096, len(text) * 3)),
            },
        }
        if not any(tag in model.lower() for tag in ("hy-mt", "hymt", "hunyuan")):
            payload["think"] = False

    api_key = str(o.get("api_key") or "").strip()
    direct = str(o.get("no_proxy") or "").strip().lower() in ("1", "true", "yes", "on")
    req_headers = {"User-Agent": "Noetis", "Content-Type": "application/json", "Connection": "keep-alive"}
    if api_key:
        req_headers["Authorization"] = f"Bearer {api_key}"
    request = Request(
        endpoint,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers=req_headers,
    )
    got = False
    try:
        opened = http.urlopen(request, timeout=timeout, direct=True) if direct else http.urlopen(request, timeout=timeout)
        with opened as response:
            for raw_line in response:
                if cancel and cancel.is_set():
                    return
                line = raw_line.decode("utf-8", "replace").strip()
                if not line:
                    continue
                if is_openai_compat:
                    if not line.startswith("data:"):
                        continue
                    data_str = line[5:].strip()
                    if data_str == "[DONE]":
                        break
                    try:
                        ev = json.loads(data_str)
                    except ValueError:
                        continue
                    if ev.get("error"):
                        err = ev["error"]
                        msg = err.get("message") if isinstance(err, dict) else str(err)
                        raise ProviderError(tr("本地模型翻译失败：{msg}", msg=str(msg)[:300]))
                    choices = ev.get("choices") or []
                    delta = ((choices[0].get("delta") or {}) if choices else {})
                    chunk = delta.get("content") or ""
                    if chunk:
                        got = True
                        yield str(chunk)
                else:
                    try:
                        ev = json.loads(line)
                    except ValueError:
                        continue
                    if ev.get("error"):
                        raise ProviderError(tr("本地模型翻译失败：{msg}", msg=str(ev["error"])[:300]))
                    chunk = ((ev.get("message") or {}).get("content")) or ""
                    if chunk:
                        got = True
                        yield str(chunk)
                    if ev.get("done"):
                        break
    except ProviderError:
        raise
    except HTTPError as error:
        detail = error.read(300).decode("utf-8", "replace")
        raise ProviderError(tr("本地模型服务返回 {code}：{detail}", code=error.code, detail=detail)) from error
    except Exception as error:  # noqa: BLE001
        raise ProviderError(tr("本地模型服务连不上（请检查 Ollama / llama.cpp 是否已启动）：{msg}", msg=str(error)[:200])) from error
    if not got:
        raise ProviderError(tr("本地模型没有返回译文"))


def _ollama(text: str, o: dict, source: str, target: str) -> str:
    return "".join(_ollama_stream(text, o, source, target)).strip()


def _path(data, path: str):
    for part in str(path or "").split("."):
        if not part: continue
        data = data[int(part)] if isinstance(data, list) and part.isdigit() else data.get(part) if isinstance(data, dict) else None
    return data


def _custom(text: str, o: dict, source: str, target: str) -> str:
    url = str(o.get("url") or "").strip()
    if not url: raise ProviderError(tr("自定义翻译还没填 URL"))
    values = {"text": text, "from": source, "to": target}
    for key, value in values.items(): url = url.replace("{{" + key + "}}", quote(str(value)))
    headers = {}
    try:
        headers = json.loads(o.get("headers") or "{}") if isinstance(o.get("headers"), str) else dict(o.get("headers") or {})
    except ValueError:
        raise ProviderError(tr("自定义翻译 Headers 不是合法 JSON"))
    headers = {k: str(v).replace("{{text}}", text).replace("{{from}}", source).replace("{{to}}", target) for k, v in headers.items()}
    method = str(o.get("method") or "POST").upper()
    body = str(o.get("body") or '{"text":"{{text}}","from":"{{from}}","to":"{{to}}"}')
    body = body.replace("{{text}}", json.dumps(text)[1:-1]).replace("{{from}}", source).replace("{{to}}", target)
    if method == "GET":
        target_url = url + ("&" if "?" in url else "?") + urlencode({"text": text, "from": source, "to": target})
        raw = _open(target_url, headers=headers, timeout=float(o.get("timeout") or DEFAULT_TIMEOUT))
    else:
        raw = _open(url, body.encode(), {"Content-Type": "application/json", **headers}, float(o.get("timeout") or DEFAULT_TIMEOUT))
    data = _json(raw)
    result = _path(data, o.get("response_path") or "data.text")
    if result is None or result == "": raise ProviderError(tr("自定义翻译响应里找不到 {path}", path=o.get("response_path") or "data.text"))
    return str(result)


_ADAPTERS = {"baidu": _baidu, "alibaba": _alibaba, "deepl": _deepl, "google": _google, "local": _local, "ollama": _ollama, "custom": _custom}
_STREAM_ADAPTERS = {"local": _local_stream, "ollama": _ollama_stream}


def translate(text: str, options: dict, from_lang: str = "auto", to_lang: str = "auto") -> str:
    provider = str(options.get("provider") or "").lower()
    if provider == "llm": raise ProviderError(tr("llm 由对话模型处理"))
    adapter = _ADAPTERS.get(provider)
    if not adapter: raise ProviderError(tr("未知的划词翻译接口：{name}", name=provider))
    source, target = direction(text, from_lang, to_lang)
    return adapter(text, options.get(provider) or {}, source, target)


def translate_stream(text: str, options: dict, from_lang: str = "auto", to_lang: str = "auto",
                     cancel: threading.Event | None = None) -> Iterator[str]:
    provider = str(options.get("provider") or "").lower()
    if provider == "llm": raise ProviderError(tr("llm 由对话模型处理"))
    source, target = direction(text, from_lang, to_lang)
    stream_adapter = _STREAM_ADAPTERS.get(provider)
    if stream_adapter:
        yield from stream_adapter(text, options.get(provider) or {}, source, target, cancel)
        return
    adapter = _ADAPTERS.get(provider)
    if not adapter: raise ProviderError(tr("未知的划词翻译接口：{name}", name=provider))
    result = adapter(text, options.get(provider) or {}, source, target)
    if result:
        yield result

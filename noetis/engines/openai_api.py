"""OpenAI 兼容接口：两种格式都支持。

- chat：POST {base}/chat/completions，几乎所有服务商都支持（DeepSeek、智谱、Ollama……）。
- responses：POST {base}/responses，OpenAI 新接口；DeepSeek 等也已支持。中转站只开了这个时选它。

另外 models() 读 {base}/models，给设置页“获取模型列表”用。
"""
from __future__ import annotations

import base64
import json
import math
import mimetypes
import random
import re
import threading
import time
import urllib.error
import urllib.request
import uuid
from http.client import IncompleteRead
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Iterator

from .. import __version__
from ..server import http
from . import api_diagnostics, usage
from .engines import Cancelled, EngineError, OutputLimitReached
from .stream_recovery import StreamInterrupted, non_stream_body, unsupported_stream
from ..app.i18n import tr

def api_kinds() -> list[tuple[str, str]]:
    return [("chat", tr("Chat Completions（通用）")), ("responses", tr("Responses（OpenAI 新接口）"))]


def _hint(code: int) -> str:
    return {401: tr("（Key 不对或过期了）"), 402: tr("（余额不足）"), 403: tr("（没有权限用这个模型）"),
            404: tr("（地址、模型名或接口格式不对）"), 429: tr("（被限流了，稍后重试或换个模型）")}.get(code, "")


_SESSION = f"noetis-{uuid.uuid4()}"  # 每次启动一个，整个进程内不变


def kind(o: dict) -> str:
    return "responses" if o.get("api") == "responses" else "chat"


def _base(o: dict) -> str:
    base = (o.get("base_url") or "").strip().rstrip("/")
    if not base or not o.get("model"):
        raise EngineError(tr("API 没填地址或模型（设置 → 模型）"))
    return base


def _headers(o: dict, stream: bool = False) -> dict:
    # 要带 User-Agent：Python 默认的 "Python-urllib/x" 会被 Cloudflare 后面的接口（比如 OpenCode）直接拦掉，报 403 error code: 1010
    # x-opencode-session：OpenCode Go 要求带一个稳定的会话 ID，不带报 400 MissingSessionID；别的服务商会忽略这个头
    h = {"Content-Type": "application/json", "User-Agent": f"Noetis/{__version__}", "x-opencode-session": _SESSION}
    if stream:
        h["Accept"] = "text/event-stream"
    if o.get("api_key"):
        h["Authorization"] = "Bearer " + o["api_key"]
    return h


def session_fingerprint(o: dict) -> str:
    """Responses 续聊会话的配置指纹：切换模型或 base_url 时不能复用旧 response id。"""
    return f"{str(o.get('base_url') or '').strip().rstrip('/')}|{o.get('model') or ''}|{kind(o)}"


def _image_data_url(path) -> str:
    path = Path(path)
    mime = mimetypes.guess_type(str(path))[0] or "image/png"
    return "data:" + mime + ";base64," + base64.b64encode(path.read_bytes()).decode()


def _apply_body_options(o: dict, body: dict, k: str, stream: bool, temperature: float | None) -> dict:
    if o.get("reasoning_effort"):
        if k == "responses":
            body["reasoning"] = {"effort": o["reasoning_effort"]}
        else:
            body["reasoning_effort"] = o["reasoning_effort"]
    if o.get("service_tier"):
        body["service_tier"] = o["service_tier"]
    if temperature is not None and not o.get("reasoning_effort"):
        body["temperature"] = temperature
    if stream:
        body["stream"] = True
        if k == "chat":
            body["stream_options"] = {"include_usage": True}
    return body


def _body(o: dict, prompt: str, images: list[Path], stream: bool, temperature: float | None) -> dict:
    urls = ["data:" + (mimetypes.guess_type(str(p))[0] or "image/png") + ";base64," + base64.b64encode(p.read_bytes()).decode() for p in images] if o.get("vision") else []
    k = kind(o)
    if k == "responses":
        content = [{"type": "input_text", "text": prompt}] + [{"type": "input_image", "image_url": u} for u in urls]
        body = {"model": o["model"], "input": [{"role": "user", "content": content}], "store": False}
    else:
        content = [{"type": "text", "text": prompt}] + [{"type": "image_url", "image_url": {"url": u}} for u in urls] if urls else prompt
        body = {"model": o["model"], "messages": [{"role": "user", "content": content}]}
    return _apply_body_options(o, body, k, stream, temperature)


def _messages_content_parts(content, image_urls: list[str], *, text_type: str, image_type: str) -> list[dict]:
    parts: list[dict] = []
    if isinstance(content, list):
        parts.extend(content)
    elif isinstance(content, str):
        if content:
            parts.append({"type": text_type, "text": content})
    elif content:
        parts.append({"type": text_type, "text": str(content)})
    for url in image_urls:
        if image_type == "image_url":
            parts.append({"type": "image_url", "image_url": {"url": url}})
        else:
            parts.append({"type": "input_image", "image_url": url})
    if not parts:
        parts.append({"type": text_type, "text": ""})
    return parts


def _chat_messages(messages: list[dict], images: list[Path] | None = None) -> list[dict]:
    """把内部消息列表转成标准 Chat Completions messages；图片保留在原来那一轮。"""
    out = []
    for msg in messages or []:
        if not isinstance(msg, dict):
            continue
        role = str(msg.get("role") or "user")
        content = msg.get("content") or ""
        if role not in ("system", "user", "assistant", "tool"):
            continue
        if role == "system":
            out.append({"role": "system", "content": content if isinstance(content, str) else str(content)})
            continue
        urls = []
        for image in msg.get("images") or []:
            try:
                urls.append(_image_data_url(image))
            except OSError:
                continue
        if urls:
            parts = _messages_content_parts(content, urls, text_type="text", image_type="image_url")
            out.append({"role": role, "content": parts})
        else:
            out.append({"role": role, "content": content})
    if images:
        # 兼容显式通过 images= 传递当前轮附件的调用方。
        for msg in reversed(out):
            if msg.get("role") == "user":
                urls = []
                for image in images:
                    try:
                        urls.append(_image_data_url(image))
                    except OSError:
                        continue
                if urls:
                    msg["content"] = _messages_content_parts(msg.get("content") or "", urls, text_type="text", image_type="image_url")
                break
    return out


def _responses_split_system(messages: list[dict], instructions: str | None = None) -> tuple[str, list[dict]]:
    parts = []
    if instructions:
        parts.append(str(instructions))
    conv = []
    for msg in messages or []:
        if not isinstance(msg, dict):
            continue
        role = msg.get("role")
        if role == "system":
            content = msg.get("content") or ""
            if content:
                parts.append(str(content))
            continue
        if role in ("user", "assistant"):
            conv.append(msg)
    return "\n\n".join(part for part in parts if part), conv


def _responses_input_items(messages: list[dict], images: list[Path] | None = None) -> list[dict]:
    items = []
    # images 参数只用于没有任何图片消息时作为兼容附件追加到最后一条 user。
    image_added = False
    for msg in messages or []:
        role = msg.get("role")
        content = msg.get("content") or ""
        if role not in ("user", "assistant"):
            continue
        urls = []
        for image in msg.get("images") or []:
            try:
                urls.append(_image_data_url(image))
            except OSError:
                continue
        if role == "assistant":
            if isinstance(content, list):
                parts = content
            else:
                parts = [{"type": "output_text", "text": content if isinstance(content, str) else str(content)}]
            items.append({"role": "assistant", "content": parts})
        else:
            if images and msg is (messages[-1] if messages else None):
                for image in images:
                    try:
                        urls.append(_image_data_url(image))
                    except OSError:
                        continue
                image_added = bool(images)
            parts = _messages_content_parts(content, urls, text_type="input_text", image_type="input_image")
            items.append({"role": "user", "content": parts})
    if images and not image_added:
        # 很老的调用可能只有 images 没有消息角色，仍补到最后一个 user。
        for item in reversed(items):
            if item.get("role") == "user":
                urls = []
                for image in images:
                    try:
                        urls.append(_image_data_url(image))
                    except OSError:
                        continue
                item["content"] = _messages_content_parts(item.get("content") or [], urls, text_type="input_text", image_type="input_image")
                break
    return items


def _responses_current_messages(messages: list[dict]) -> list[dict]:
    """已有 previous_response_id 时只发最后一轮 assistant 之后的增量消息。"""
    conv = [msg for msg in messages if msg.get("role") in ("user", "assistant")]
    last_assistant = max((i for i, msg in enumerate(conv) if msg.get("role") == "assistant"), default=-1)
    tail = conv[last_assistant + 1:]
    if not tail and conv:
        tail = conv[-1:]
    return tail


def _structured_body(o: dict, messages: list[dict], *, stream: bool, temperature: float | None,
                     instructions: str | None = None, previous_response_id: str | None = None,
                     store: bool = False, images: list[Path] | None = None,
                     incremental: bool = False) -> dict:
    k = kind(o)
    if k == "chat":
        body = {"model": o["model"], "messages": _chat_messages(messages, images)}
        return _apply_body_options(o, body, k, stream, temperature)
    system_text, conv = _responses_split_system(messages, instructions)
    selected = _responses_current_messages(conv) if incremental else conv
    input_items = _responses_input_items(selected, images)
    body = {"model": o["model"], "input": input_items, "store": bool(store)}
    if system_text:
        body["instructions"] = system_text
    if previous_response_id:
        body["previous_response_id"] = previous_response_id
    return _apply_body_options(o, body, k, stream, temperature)


def _merge_system_into_first_user(body: dict) -> bool:
    msgs = body.get("messages")
    if not isinstance(msgs, list):
        return False
    system = [m for m in msgs if isinstance(m, dict) and m.get("role") == "system"]
    if not system:
        return False
    rest = [m for m in msgs if not (isinstance(m, dict) and m.get("role") == "system")]
    if not rest:
        rest = [{"role": "user", "content": ""}]
    text = "\n\n".join(str(m.get("content") or "") for m in system if m.get("content"))
    first = dict(rest[0])
    content = first.get("content")
    if isinstance(content, list):
        if text:
            first["content"] = [{"type": "text", "text": text}] + list(content)
    elif isinstance(content, str):
        first["content"] = (text + "\n\n" + content).strip() if text else content
    else:
        first["content"] = (text + "\n\n" + str(content or "")).strip() if text else str(content or "")
    rest[0] = first
    body["messages"] = rest
    return True


def _open(o: dict, body: dict, stream: bool):
    """发请求。有的模型（推理模型、Kimi K2 系列）不让改 temperature、有的接口不认 stream_options，报 400 时去掉再发。"""
    path = "/responses" if kind(o) == "responses" else "/chat/completions"
    for _ in range(5):
        req = urllib.request.Request(_base(o) + path, data=json.dumps(body).encode(), headers=_headers(o, stream))
        try:
            return api_diagnostics.capture(http.urlopen(req, timeout=int(o.get("timeout") or 600)), o)
        except urllib.error.HTTPError as e:
            detail = e.read(300).decode("utf-8", "replace")
            api_diagnostics.http_error(e, o, detail)
            e.close()
            low = detail.lower()
            if (e.code == 400 and kind(o) == "chat" and "system" in low
                    and any(word in low for word in ("role", "message", "support", "invalid", "unsupported", "not allowed"))
                    and _merge_system_into_first_user(body)):
                continue
            drop = next((k for k in ("temperature", "stream_options") if k in detail and k in body), None)
            if e.code == 400 and drop:
                body = {k: v for k, v in body.items() if k != drop}
                continue
            e.detail = detail
            raise


def _http_error(e: urllib.error.HTTPError) -> EngineError:
    return EngineError(tr("接口返回 {code}{hint}：{detail}", code=e.code, hint=_hint(e.code), detail=getattr(e, "detail", "")))


# ---------- 一次拿到整段（翻译用） ----------
# 接口没给 Retry-After 时每次等多久。限流多半按分钟算（每分钟请求数 / token 数），分段并行时几段一起撞上，
# 所以至少要能跨过一个整分钟：合计约 3 分钟，每次再随机错开 ±20%，免得几段同时醒来又一起被限流
_BACKOFF = (10, 20, 40, 60, 60)


def complete(o: dict, prompt: str, images: list[Path], cancel=None, meter=None) -> str:
    # 也用流式请求，收齐了再整段交出去：一次性返回要等整批译完才有第一个字节，推理模型一批常要好几分钟，
    # 持续收到片段可减少网关的空闲超时；首包迟到或网关总时限仍可能导致超时。
    # Let Ollama use the sampling parameters saved with the model.
    temperature = 0.2 if kind(o) == "chat" and o.get("preset") != "ollama" else None
    body = _body(o, prompt, images, True, temperature)
    text, used = "", {}
    for attempt in range(len(_BACKOFF) + 1):  # 限流、服务端错误、网络抖动：等一会儿再试
        if cancel is not None and cancel.is_set():
            raise Cancelled()
        try:
            text, used = _fetch(o, body, cancel)
            break
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503, 504, 524) and attempt < len(_BACKOFF):
                _sleep(_retry_after(e.headers.get("Retry-After"), _BACKOFF[attempt] * random.uniform(.8, 1.2)), cancel)
                continue
            raise _http_error(e)
        except (StreamInterrupted, IncompleteRead):
            if attempt < 1:
                _sleep(2, cancel)
                continue
            raise
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
            if attempt < 2:
                _sleep(5, cancel)
                continue
            raise EngineError(tr("连不上接口：{err}", err=e))
    if meter is not None:
        meter.add(**used)
    return text


def _fetch(o: dict, body: dict, cancel) -> tuple[str, dict]:
    """发请求、读完整个回答，给（全文, 用量）。请求放在线程里，点取消就不再等它（这次调用的回答丢掉），
    不然要等接口开始返回，常常要一分钟。"""
    if cancel is None:
        return _read(o, body, threading.Event())
    box: dict = {}

    def run():
        try:
            box["res"] = _read(o, body, cancel)
        except BaseException as e:  # 原样交回主线程，限流重试、连不上这些分支照旧
            box["err"] = e
    t = threading.Thread(target=run, daemon=True)
    t.start()
    while t.is_alive():
        t.join(0.3)
        if cancel.is_set() and t.is_alive():
            raise Cancelled()
    if "err" in box:
        raise box["err"]
    return box["res"]


def _read(o: dict, body: dict, cancel) -> tuple[str, dict]:
    try:
        response = _open(o, body, bool(body.get("stream")))
    except urllib.error.HTTPError as e:
        if not body.get("stream") or not unsupported_stream(e):
            raise
        if cancel.is_set():
            raise Cancelled()
        # Remember fallback within this call, including subsequent transport retries.
        plain = non_stream_body(body)
        body.clear()
        body.update(plain)
        response = _open(o, body, False)
    with response as r:
        if not body.get("stream") or "json" in r.headers.get("Content-Type", ""):  # 接口不认 stream，照旧一次性返回了整段
            res = json.loads(r.read())
            return (_responses_text(res) if kind(o) == "responses" else _chat_text(res)), usage.from_openai(res)
        last = _LastUsage()
        pieces = _responses_pieces(r, cancel, last) if kind(o) == "responses" else _chat_pieces(r, cancel, last)
        return "".join(pieces), last.used


class _LastUsage:
    """流式回答的用量只留最后一份：有的接口每一块都带上累计用量，一块一记就把一次调用记成了好几次。"""

    def __init__(self):
        self.used: dict = {}

    def add(self, **used):
        self.used = used


def _chat_text(res) -> str:
    try:
        choice = res["choices"][0]
        text = choice["message"]["content"] or ""
    except (KeyError, IndexError, TypeError):
        raise EngineError(tr("接口返回格式不对：{res}", res=str(res)[:300]))
    _check_finish(choice.get("finish_reason"))
    return text


def _responses_text(res) -> str:
    if not isinstance(res, dict):
        raise EngineError(tr("接口返回格式不对：{res}", res=str(res)[:300]))
    _check_response_status(res)
    if "output" not in res:
        raise EngineError(tr("接口返回格式不对：{res}", res=str(res)[:300]))
    return "".join(c.get("text") or "" for item in res["output"] if item.get("type") == "message"
                   for c in item.get("content") or [] if c.get("type") == "output_text")


def _truncated() -> EngineError:
    return OutputLimitReached(tr("模型输出被截断了。请提高服务商的单次输出上限，或改用支持更长输出的模型。"))


def _check_finish(reason) -> None:
    if reason == "length":
        raise _truncated()
    if reason == "content_filter":
        raise EngineError(tr("模型输出被服务商的内容过滤器中断了。"))


def _check_response_status(res: dict) -> None:
    if res.get("status") == "incomplete":
        reason = (res.get("incomplete_details") or {}).get("reason")
        if reason == "max_output_tokens":
            raise _truncated()
        raise EngineError(tr("模型未完成回答：{reason}", reason=reason or tr("接口没有提供原因")))
    if res.get("status") == "failed":
        raise EngineError(tr("接口返回出错：{err}", err=res.get("error")))


def _retry_after(value: str | None, default: float) -> float:
    """Retry-After 可以是秒数或 HTTP 日期；不合法时使用正常退避。"""
    if not value:
        return default
    try:
        seconds = float(value)
    except ValueError:
        try:
            seconds = parsedate_to_datetime(value).timestamp() - time.time()
        except (ValueError, TypeError, OverflowError):
            return default
    return max(0, seconds) if math.isfinite(seconds) else default


def _sleep(seconds: float, cancel) -> None:
    end = time.time() + min(seconds, 120)
    while time.time() < end:
        if cancel is not None and cancel.is_set():
            raise Cancelled()
        time.sleep(0.5)


# ---------- 逐字输出（问 AI 用） ----------
def _open_stream(o: dict, body: dict, cancel):
    try:
        return _open(o, body, True)
    except urllib.error.HTTPError as e:
        err = _http_error(e)
        err.status = getattr(e, "code", None)
        err.detail = getattr(e, "detail", "")
        raise err
    except EngineError:
        raise
    except Exception as e:  # noqa: BLE001
        raise EngineError(tr("连不上接口：{err}", err=e))


def _stream_body(o: dict, body: dict, cancel, meter=None, on_response=None) -> Iterator[str]:
    r = _open_stream(o, body, cancel)
    with r:
        if cancel is not None and cancel.is_set():
            raise Cancelled()
        if kind(o) == "responses":
            pieces = _responses_pieces(r, cancel, meter, on_response)
        else:
            pieces = _chat_pieces(r, cancel, meter)
        yield from _strip_think(pieces)


def _responses_fallback_allowed(err: Exception) -> bool:
    status = getattr(err, "status", None)
    if status in (400, 404, 422):
        return True
    if status is not None:
        return False
    low = str(err).lower()
    return any(token in low for token in (
        "previous_response", "previous response", "response_id", "response id", "store",
        "not found", "no such", "does not exist", "expired", "unsupported", "invalid request",
    ))


def stream(o: dict, text: str = "", cancel=None, meter=None, images: list[Path] | None = None, *,
           messages: list[dict] | None = None, instructions: str | None = None,
           previous_response_id: str | None = None, store: bool | None = None,
           on_response=None, fallback_messages: list[dict] | None = None) -> Iterator[str]:
    if cancel is not None and cancel.is_set():
        raise Cancelled()
    if messages is None:
        body = _body(o, text, images or [], True, None if kind(o) == "responses" else 0.4)
        yield from _stream_body(o, body, cancel, meter)
        return
    if kind(o) == "chat":
        body = _structured_body(o, messages, stream=True, temperature=0.4, images=images)
        yield from _stream_body(o, body, cancel, meter)
        return
    # Responses structured conversation: first turn sends instructions + full input + store;
    # followup with previous_response_id sends only the current incremental turn.
    effective_store = True if store is None else bool(store)
    full_source = fallback_messages if fallback_messages is not None else messages
    full_body = _structured_body(
        o, full_source, stream=True, temperature=None, instructions=instructions,
        previous_response_id=None, store=False, images=images, incremental=False,
    )
    body = _structured_body(
        o, messages, stream=True, temperature=None, instructions=instructions,
        previous_response_id=previous_response_id, store=effective_store, images=images,
        incremental=bool(previous_response_id),
    )
    emitted = False
    try:
        for piece in _stream_body(o, body, cancel, meter, on_response):
            if piece:
                emitted = True
            yield piece
    except EngineError as err:
        if emitted or (not previous_response_id and not effective_store):
            raise
        if not _responses_fallback_allowed(err):
            raise
        if on_response is not None:
            on_response(None)
    else:
        return
    # 第三方 /responses 网关不支持 store/previous_response_id，或 response id 已失效：
    # 无感降级为 store=False + 完整多轮 input[] + 同一份稳定 instructions。
    fallback = dict(full_body)
    fallback["store"] = False
    fallback.pop("previous_response_id", None)
    yield from _stream_body(o, fallback, cancel, meter, None)


def stream_with_tools(o: dict, messages: list[dict], tool_specs: list[dict], executor, cancel=None,
                      meter=None, *, max_rounds: int = 12) -> Iterator[str]:
    """OpenAI Chat Completions streaming loop with function calling for AutoResearch/Browser Agent."""
    if cancel is not None and cancel.is_set():
        raise Cancelled()
    chat_o = {**o, "api": "chat"}
    conv = _chat_messages(messages)
    for _round in range(max_rounds):
        if cancel is not None and cancel.is_set():
            raise Cancelled()
        body = {"model": chat_o["model"], "messages": conv, "tools": tool_specs, "tool_choice": "auto"}
        body = _apply_body_options(chat_o, body, "chat", stream=True, temperature=0.3)
        r = _open_stream(chat_o, body, cancel)
        content_parts: list[str] = []
        tool_calls_by_idx: dict[int, dict] = {}
        finish_reason = None
        with r:
            for ev in _events(r, cancel):
                if ev is None:
                    break
                if ev.get("error"):
                    raise EngineError(tr("接口返回出错：{err}", err=ev["error"]))
                if ev.get("usage") and meter is not None:
                    meter.add(**usage.from_openai(ev))
                choice = (ev.get("choices") or [{}])[0]
                if choice.get("finish_reason"):
                    finish_reason = choice["finish_reason"]
                delta = choice.get("delta") or {}
                piece = delta.get("content") or ""
                if piece:
                    content_parts.append(piece)
                    yield piece
                for tc in delta.get("tool_calls") or []:
                    idx = int(tc.get("index", 0))
                    slot = tool_calls_by_idx.setdefault(
                        idx, {"id": "", "type": "function", "function": {"name": "", "arguments": ""}}
                    )
                    if tc.get("id"):
                        slot["id"] = str(tc["id"])
                    fn = tc.get("function") or {}
                    if fn.get("name"):
                        slot["function"]["name"] += str(fn["name"])
                    if fn.get("arguments"):
                        slot["function"]["arguments"] += str(fn["arguments"])
        if finish_reason not in ("tool_calls", "function_call") and not tool_calls_by_idx:
            if finish_reason:
                _check_finish(finish_reason)
            return
        ordered_calls = [tool_calls_by_idx[i] for i in sorted(tool_calls_by_idx)]
        if not ordered_calls:
            return
        assistant_msg: dict = {"role": "assistant", "content": "".join(content_parts) or None, "tool_calls": ordered_calls}
        conv.append(assistant_msg)
        if content_parts:
            yield "\n\n"
        pending_images: list[Path] = []
        for call in ordered_calls:
            if cancel is not None and cancel.is_set():
                raise Cancelled()
            call_id = call.get("id") or f"call_{_round}_{len(conv)}"
            fn = call.get("function") or {}
            name = str(fn.get("name") or "")
            raw_args = str(fn.get("arguments") or "{}")
            try:
                parsed_args = json.loads(raw_args) if raw_args.strip() else {}
            except ValueError:
                parsed_args = {}
            outcome = executor(name, parsed_args)
            result_text = str((outcome or {}).get("text") or "")
            if outcome and outcome.get("image_path"):
                pending_images.append(Path(outcome["image_path"]))
            conv.append({"role": "tool", "tool_call_id": call_id, "content": result_text[:20000]})
        if pending_images and chat_o.get("vision", True):
            urls = []
            for img in pending_images[:2]:
                try:
                    urls.append(_image_data_url(img))
                except OSError:
                    continue
            if urls:
                conv.append({
                    "role": "user",
                    "content": _messages_content_parts(
                        "Here is the captured browser viewport screenshot from the previous tool call.",
                        urls, text_type="text", image_type="image_url",
                    ),
                })


_DONE, _EMPTY, _PARTIAL = object(), object(), object()


def _payload(data: list[str]):
    """一条事件的 data 行合起来：[DONE]、空事件、还没收完整的 JSON 分别给标记，否则给解析结果。"""
    payload = "\n".join(data).strip()
    if payload == "[DONE]":
        return _DONE
    if not payload:
        return _EMPTY
    try:
        return json.loads(payload)
    except json.JSONDecodeError:
        return _PARTIAL


def _events(r, cancel) -> Iterator[dict | None]:
    """按空行分隔 SSE 事件，同一事件的多个 data 行要合起来解析；[DONE] 给 None。
    有的中转接口事件之间只隔一个换行，或者最后一条后面没有空行就断开：
    已攒下的 data 本身就是完整 JSON 时，碰到下一行 data 或连接结束也照样交出去。"""
    data = []
    for raw in r:
        if cancel is not None and cancel.is_set():
            raise Cancelled()
        line = raw.decode("utf-8", "replace").rstrip("\r\n")
        is_data = line.startswith("data:") or line == "data"
        if data and (not line or is_data):
            ev = _payload(data)
            if not (ev is _PARTIAL and is_data):  # 还不完整又来了 data 行：一条事件拆成了多行，接着攒
                data.clear()
                if ev is _DONE:
                    api_diagnostics.observe(r, None)
                    yield None
                    return
                if ev is not _EMPTY:
                    yield _check_event(ev, r)
        if is_data:
            data.append(line.partition(":")[2].removeprefix(" "))
    if data:
        ev = _payload(data)
        if ev is _DONE:
            api_diagnostics.observe(r, None)
            yield None
        elif ev is not _EMPTY:
            yield _check_event(ev, r)


def _check_event(ev, response=None) -> dict:
    if ev is _PARTIAL:
        raise EngineError(tr("接口返回的流数据不是有效 JSON"))
    if not isinstance(ev, dict):
        raise EngineError(tr("接口返回的流数据格式不对"))
    api_diagnostics.observe(response, ev)
    return ev


def _chat_pieces(r, cancel, meter=None) -> Iterator[str]:
    finished = False
    for ev in _events(r, cancel):
        if ev is None:
            break  # [DONE] closes transport; finish_reason completes the answer.
        if ev.get("error"):
            raise EngineError(tr("接口返回出错：{err}", err=ev["error"]))
        if ev.get("usage") and meter is not None:
            meter.add(**usage.from_openai(ev))
        choice = (ev.get("choices") or [{}])[0]
        _check_finish(choice.get("finish_reason"))
        finished = finished or bool(choice.get("finish_reason"))
        yield (choice.get("delta") or {}).get("content") or ""
    if not finished:
        raise StreamInterrupted(tr("接口连接提前结束，回答未完成，请重试。"))


def _responses_pieces(r, cancel, meter=None, on_response=None) -> Iterator[str]:
    created_rid = ""
    for ev in _events(r, cancel):
        t = (ev or {}).get("type", "")
        if ev is None:
            break  # Responses requires a response.completed event.
        if t in ("response.created", "response.in_progress"):
            res = ev.get("response") or {}
            rid = res.get("id") or ev.get("response_id")
            if rid:
                created_rid = str(rid)
            continue
        if t in ("response.completed", "response.incomplete", "response.failed"):
            res = ev.get("response") or {}
            rid = str(res.get("id") or ev.get("response_id") or created_rid or "")
            _check_response_status({**res, "status": res.get("status") or t.split(".")[1]})
            if meter is not None:
                meter.add(**usage.from_openai(res))
            if t == "response.completed" and rid and on_response is not None:
                on_response(rid)
            return
        if t == "response.output_text.delta":
            yield ev.get("delta") or ""
        elif t == "error":
            err = (ev.get("response") or {}).get("error") or ev.get("error") or ev.get("message")
            raise EngineError(tr("接口返回出错：{err}", err=err))
    raise StreamInterrupted(tr("接口连接提前结束，回答未完成，请重试。"))


def _strip_think(pieces: Iterator[str]) -> Iterator[str]:
    """推理模型把思考过程包在 <think> 里，读者不需要看。"""
    thinking = False
    pending = ""
    for piece in pieces:
        pending += piece
        while pending:
            tag = "</think>" if thinking else "<think>"
            index = pending.find(tag)
            if index >= 0:
                if not thinking and index:
                    yield pending[:index]
                pending = pending[index + len(tag):]
                thinking = not thinking
                continue
            # 留下可能是下一个标签开头的后缀，下一片到来后再判断。
            keep = next((n for n in range(len(tag) - 1, 0, -1) if pending.endswith(tag[:n])), 0)
            visible = pending[:-keep] if keep else pending
            if not thinking and visible:
                yield visible
            pending = pending[-keep:] if keep else ""
            break
    if pending and not thinking:
        yield pending


# ---------- 模型列表 ----------
def models(o: dict) -> list[str]:
    """GET {base}/models，返回模型名（排好序）。"""
    base = (o.get("base_url") or "").strip().rstrip("/")
    if not base:
        raise EngineError(tr("先填接口地址"))
    req = urllib.request.Request(base + "/models", headers=_headers(o))
    try:
        with http.urlopen(req, timeout=20) as r:
            res = json.loads(r.read())
    except urllib.error.HTTPError as e:
        e.detail = e.read(300).decode("utf-8", "replace")
        e.close()
        raise _http_error(e)
    except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
        raise EngineError(tr("连不上接口：{err}", err=e))
    except json.JSONDecodeError:
        raise EngineError(tr("这个地址不提供模型列表，手填模型名"))
    items = res.get("data") if isinstance(res, dict) else res
    if not isinstance(items, list):  # Gemini 的旧格式是 {"models": [...]}
        items = (res or {}).get("models") or []
    ids = [str(m.get("id") or m.get("name") or "").removeprefix("models/") if isinstance(m, dict) else str(m) for m in items]
    return sorted({i for i in ids if i})

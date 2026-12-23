"""“问 AI”的对话记录：每篇论文一个 chat.json，里面可以有多个对话（像聊天客户端那样新建、切换、删除）。

{"threads": [{"id", "title", "model", "answer_style", "created", "updated",
              "messages": [{"role": "user", "content", "anchor", "quote", "note", "at"},
                           {"role": "assistant", "id", "content", "model", "answer_style", "anchor", "note", "at"}]}]}
旧版只有一个顶层 "messages"，读的时候当成第一个对话。
"""
from __future__ import annotations

import re
from uuid import uuid4

from ..app.i18n import tr
from . import answer_styles
from ..library.paperdata import add_discussion
from ..library.store import Workspace, now_iso


def _normalize(chat: dict) -> dict:
    if chat is None:
        chat = {}
    threads = chat.setdefault("threads", [])
    chat.pop("engine_sessions", None)  # deprecated: sessions are scoped to each thread
    legacy = chat.pop("messages", None)
    if legacy:
        threads.insert(0, {"id": "t-first", "title": _title(legacy[0].get("content", "")), "model": "",
                           "created": legacy[0].get("at", ""), "updated": legacy[-1].get("at", ""), "messages": legacy})
    for t in threads:
        t.setdefault("answer_style", answer_styles.DEFAULT)
        for m in t.get("messages", []):
            m.setdefault("answer_style", answer_styles.DEFAULT)
    return chat


def _title(q: str) -> str:
    q = " ".join((q or "").split())
    return (q[:22] + "…") if len(q) > 22 else (q or tr("新对话"))


def threads(ws: Workspace) -> list[dict]:
    """最近用过的在前。"""
    return sorted(_normalize(ws.load("chat")).get("threads", []), key=lambda t: t.get("updated", ""), reverse=True)


def get(ws: Workspace, tid: str | None) -> dict | None:
    return next((t for t in threads(ws) if t["id"] == tid), None) if tid else None


def new_id() -> str:
    return "t" + uuid4().hex


def thread_engine_session(ws: Workspace, tid: str, engine: str) -> str:
    thread = get(ws, tid) or {}
    return str(((thread.get("engine_sessions") or {}).get(engine)) or "")


def thread_engine_session_meta(ws: Workspace, tid: str, engine: str) -> dict:
    thread = get(ws, tid) or {}
    return dict((((thread.get("engine_session_meta") or {}).get(engine)) or {}))


def open_thread_session(ws: Workspace, tid: str, engine: str, new_session) -> tuple[str, bool]:
    session = thread_engine_session(ws, tid, engine)
    if session:
        return session, False
    return str(new_session()), True


def append(ws: Workspace, tid: str, user: dict, answer: str, model_id: str, model_name: str, used: dict | None = None,
           *, sources=None, missing=None, engine: str | None = None, engine_session: str | None = None,
           engine_session_meta: dict | None = None, engine_session_clear: bool = False,
           provider: str | None = None) -> dict:
    """存一问一答；对话不存在就新建（标题取第一个问题）。回答页边笔记里的问题时，同时写成那条笔记的回复。"""
    stamp = now_iso()
    style = answer_styles.parse(user.get("answer_style"))
    msg = {"id": "m" + uuid4().hex, "role": "assistant", "content": answer, "at": stamp,
           "model": model_name, "anchor": user.get("anchor"), "quote": user.get("quote"), "page": user.get("page"),
           "note": user.get("note"), "answer_style": style}
    if model_id:
        msg["model_id"] = model_id
    if provider:
        msg["provider"] = provider
    if user.get("answer_style_name"):
        msg["answer_style_name"] = user["answer_style_name"]
    if sources is not None:
        msg.update(sources=sources, missing=missing or [])
    if used and used.get("calls"):
        msg["usage"] = used  # 这条回答的 token 用量（usage.Meter 的快照）

    def apply(chat):
        _normalize(chat)
        t = next((x for x in chat["threads"] if x["id"] == tid), None)
        if not t:
            t = {"id": tid, "title": _title(user["content"]), "created": stamp, "messages": []}
            chat["threads"].append(t)
        t["messages"] += [{**user, "role": "user", "at": stamp, "answer_style": style}, msg]
        t.update(updated=stamp, model=model_id, answer_style=style, chat_options=user.get("chat_options", {}))
        if engine and engine_session_clear:
            t.setdefault("engine_sessions", {}).pop(engine, None)
            t.setdefault("engine_session_meta", {}).pop(engine, None)
        elif engine and engine_session:
            t.setdefault("engine_sessions", {})[engine] = engine_session
        if engine and engine_session_meta is not None:
            t.setdefault("engine_session_meta", {})[engine] = dict(engine_session_meta)
    ws.update("chat", apply)
    note_id = user.get("note")
    if note_id and answer.strip():
        disc = ws.load("discussion").get("entries", [])
        old = next((d for d in disc if d.get("reply_to") == note_id and d.get("kind") == "reply" and d.get("live")), None)
        entry = {"reply_to": note_id, "kind": "reply", "body": answer.strip(), "by": model_name, "live": True}
        if old:
            entry["id"] = old["id"]
        add_discussion(ws, [entry])
    return msg


def rename(ws: Workspace, tid: str, title: str) -> None:
    def apply(chat):
        for t in _normalize(chat)["threads"]:
            if t["id"] == tid:
                t["title"] = (title or "").strip()[:60] or t["title"]
    ws.update("chat", apply)


def delete(ws: Workspace, tid: str) -> None:
    ws.update("chat", lambda chat: _normalize(chat).update(threads=[t for t in chat["threads"] if t["id"] != tid]))


def _anchor_page(anchor: str | None) -> int | None:
    if not anchor:
        return None
    m = re.match(r"^p(\d+)(?:-|$)", str(anchor), re.I)
    return int(m.group(1)) if m else None


def pin(ws: Workspace, tid: str, mid: str, page: int | None = None) -> tuple[dict, bool]:
    """把一条回答放到页边，成为那段旁边的一条 AI 讨论；同一条回答幂等去重。"""
    t = get(ws, tid)
    msgs = (t or {}).get("messages", [])
    i = next((k for k, m in enumerate(msgs) if m.get("id") == mid and m.get("role") == "assistant"), None)
    if i is None:
        raise KeyError(mid)
    ans, q = msgs[i], (msgs[i - 1] if i and msgs[i - 1].get("role") == "user" else {})
    blocks = {b.get("id") for b in ws.load("paper").get("blocks", [])}
    entry = {"kind": "qa", "q": q.get("content", ""), "body": ans["content"], "by": ans.get("model", ""), "source_msg_id": mid}
    if ans.get("anchor") in blocks:
        entry["anchor"] = ans["anchor"]
    resolved_page = ans.get("page") or q.get("page") or _anchor_page(ans.get("anchor")) or _anchor_page(q.get("anchor")) or page
    if resolved_page:
        entry["page"] = int(resolved_page)
    quote = ans.get("quote") or q.get("quote")
    if quote:
        entry["quote"] = quote
    disc = ws.load("discussion").get("entries", [])
    existing = next((d for d in disc if d.get("source_msg_id") == mid), None)
    if existing is None:
        existing = next(
            (d for d in disc if d.get("kind") == "qa" and d.get("q") == entry["q"] and d.get("body") == entry["body"]
             and (not entry.get("page") or d.get("page") == entry["page"])),
            None,
        )
    if existing:
        entry["id"] = existing["id"]
        if not entry.get("page") and existing.get("page"):
            entry["page"] = existing["page"]
    add_discussion(ws, [entry])
    saved = next(
        (d for d in reversed(ws.load("discussion").get("entries", []))
         if (existing and d.get("id") == existing["id"]) or d.get("source_msg_id") == mid),
        entry,
    )
    return saved, existing is None

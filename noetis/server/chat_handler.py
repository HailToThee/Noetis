"""HTTP streaming for the reader chat, including attachment lifecycle."""
import json
import threading
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from ..chat import answer_styles, chat, chat_models, chat_store, documents, library_search
from ..app import config
from ..app.i18n import tr
from ..app.log import log
from ..engines import engines, opencode_cli, usage

def handle(self, ws, body: dict):
    """流式回答：一行一个 JSON，{"t": 片段} … 最后 {"done": true, "id": …} 或 {"error": …}。"""
    text = (body.get("text") or "").strip()
    if not text:
        raise ValueError(tr("问题是空的"))
    thread = chat_store.get(ws, body.get("thread"))
    tid = thread["id"] if thread else chat_store.new_id()
    style = answer_styles.parse(body.get("answer_style", (thread or {}).get("answer_style")))
    cfg = config.load()
    settings = cfg.get("answer_prompts", {})
    if not thread and "answer_style" not in body:
        style = settings.get("default", answer_styles.DEFAULT)
    template = next((item for item in settings.get("templates", []) if item["id"] == style), None)
    if answer_styles.custom_id(style) and template is None:
        if "answer_style" in body:
            raise ValueError(tr("该提示词已删除，请重新选择回答方式"))
        style = answer_styles.DEFAULT
    ecfg, m = chat_models.engine_cfg(cfg, body.get("model"))
    from ..chat import chat_options
    options = chat_options.apply(ecfg, body.get("chat_options"))
    session = ""
    fresh_session = False
    if m.get("engine") == "opencode":
        exe = opencode_cli.path(ecfg.get("opencode") or {})
        if exe and opencode_cli.supports_session(exe):
            session, fresh_session = chat_store.open_thread_session(
                ws, tid, "opencode", opencode_cli.new_session_id)
    images = []
    model = chat_models.label(m)
    refs = [{"anchor": str(r.get("anchor") or ""), "quote": str(r.get("quote") or "")[:1000],
             **({"page": int(r["page"])} if str(r.get("page") or "").isdigit() else {})}
            for r in (body.get("refs") or [])[:12] if isinstance(r, dict) and r.get("anchor")]
    first = refs[0] if refs else {}
    page = body.get("page") or first.get("page")
    user = {"content": text, "anchor": body.get("anchor") or first.get("anchor"), "quote": (body.get("quote") or first.get("quote") or "")[:1000],
            "page": int(page) if str(page or "").isdigit() else None,
            "note": body.get("note"), "refs": refs, "answer_style": style, "chat_options": options, "images": images}
    user["documents"] = documents.extract(body.get("documents"))
    if template:
        user["answer_style_name"] = template["name"]
    past = (thread or {}).get("messages", [])
    convo = [{"role": x["role"], "content": x["content"]} for x in past] + [{"role": "user", "content": text}]
    scope = body.get("library_scope")
    if scope is not None:
        user["library_scope"] = scope
    images = chat.receive_images(ws, body.get("images"), ecfg)
    user["images"] = images
    followup = bool(m.get("engine") == "opencode" and session and not fresh_session and past and scope is None)
    self.send_response(200)
    self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
    self.send_header("Cache-Control", "no-store")
    self.send_header("Connection", "close")
    self.end_headers()
    self.close_connection = True
    cancel = threading.Event()
    sources = None
    missing = []
    pieces: list[str] = []
    persisted = False
    meter = usage.Meter(ecfg["engine"])

    def send(obj):
        self.wfile.write((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))
        self.wfile.flush()
    try:
        send({"model": model, "thread": tid, "answer_style": style,
              **({"answer_style_name": template["name"]} if template else {}),
              "documents": [{k: f[k] for k in ("name", "truncated")} for f in user["documents"]]})
        def seen(actual):
            nonlocal model
            if m.get("engine") == "claude":
                chat_models.remember(m.get("model") or "_default", actual)
            elif not m.get("model"):
                chat_models.remember("last-default:" + m["engine"], actual)
            model = chat_models.pretty(actual)
            send({"model": model})
        attachments = chat.image_paths(ws, [user] if followup else past + [user])
        image_options = {"images": attachments} if attachments else {}
        with (TemporaryDirectory(prefix="noetis-chat-") if scope is not None else nullcontext(ws.root)) as directory:
            cwd = Path(directory)
            evidence = None
            if scope is not None:
                ecfg[ecfg["engine"]]["lean"] = True
                query = "\n".join([text] + [r["quote"] for r in refs if r["quote"]])
                found = library_search.retrieve(self.app.lib, self.app.lib.passage_index, scope, query, ecfg, cwd, meter, cancel)
                sources = found["sources"]
                missing = found["missing"]
                send({"sources": sources, "missing": missing})
                evidence = library_search.evidence_prompt(found)
            prompt_messages = [convo[-1]] if followup else convo
            seen_pages = {
                page for message in past if message.get("role") == "user"
                for page in (message.get("context_pages") or [])
                if chat._page_number(page) is not None
            }
            seen_pages = seen_pages or None
            fresh_prompt = ""
            if followup:
                fresh_prompt = chat.prompt(ws, convo, user["anchor"], user["quote"], ecfg["engine"], refs,
                                           answer_style=style, context_scope=body.get("context_scope", "paper"),
                                           evidence=evidence, custom_prompt=template["prompt"] if template else "",
                                           page=user.get("page"), seen_pages=seen_pages)
                fresh_prompt += documents.context((past + [user])[-chat.HISTORY:])
            prompt_text = chat.prompt(ws, prompt_messages, user["anchor"], user["quote"], ecfg["engine"], refs,
                                      answer_style=style, context_scope=body.get("context_scope", "paper"), evidence=evidence,
                                      custom_prompt=template["prompt"] if template else "", followup=followup,
                                      page=user.get("page"), seen_pages=seen_pages)
            prompt_text += documents.context([user] if followup else (past + [user])[-chat.HISTORY:])
            if scope is None and not ((ws.load("paper") or {}).get("blocks") or []):
                included = chat.context_pages(ws, text, user.get("page"), chat._ref_pages(refs),
                                              followup=followup, seen_pages=seen_pages,
                                              context_scope=body.get("context_scope", "paper"),
                                              has_focus=bool(user["anchor"] or refs or user["quote"]),
                                              engine=ecfg["engine"])
                if included:
                    user["context_pages"] = included
            sink: list[str] = []
            if scope is not None and not sources and not (refs or attachments or user["documents"]):
                pieces.append(tr("没有找到相关段落"))
                send({"t": pieces[-1]})
            else:
                if scope is not None:
                    image_options["library_scope"] = True
                if session:
                    meta = (ws.load("paper") or {}).get("meta") or {}
                    name = str(meta.get("title_zh") or meta.get("title_en") or ws.id)[:60]
                    opencode_options = {**(ecfg.get("opencode") or {}), "_session": session,
                                        "_workdir": str(config.HOME / "opencode" / ws.id),
                                        "_source": str(ws.root), "_session_sink": sink,
                                        "_title": "Noetis · " + name}
                    if fresh_prompt:
                        opencode_options["_fresh_prompt"] = fresh_prompt
                    ecfg["opencode"] = opencode_options
                try:
                    for piece in chat.stream(ecfg, prompt_text, cwd, cancel, seen, meter, **image_options):
                        pieces.append(piece)
                        send({"t": piece})
                finally:
                    if sink:
                        session = sink[-1]
        engine = "opencode" if m.get("engine") == "opencode" else None
        msg = chat_store.append(ws, tid, user, "".join(pieces), m["id"], model, meter.snapshot(), sources=sources, missing=missing,
                                engine=engine, engine_session=session if engine else None)
        persisted = True
        send({"done": True, "id": msg["id"], "usage": msg.get("usage")})
    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
        cancel.set()  # 读者点了停止或关了页面
        if pieces and not persisted:
            engine = "opencode" if m.get("engine") == "opencode" else None
            chat_store.append(ws, tid, {**user, "note": None}, "".join(pieces) + "\n\n" + tr("（已停止）"), m["id"], model,
                              meter.snapshot(), sources=sources, missing=missing, engine=engine,
                              engine_session=session if engine else None)
    except engines.Cancelled:
        pass
    except Exception as e:  # noqa: BLE001
        log.exception("对话出错 %s", ws.id)
        try:
            send({"error": str(e)[:500]})
        except OSError:
            pass
    finally:
        saved = chat_store.get(ws, tid) or {}
        retained = {name for message in saved.get("messages", [])
                    for name in message.get("images", [])}
        for path in chat.image_paths(ws, [{"images": images}]):
            if path.relative_to(ws.root.resolve()).as_posix() not in retained:
                path.unlink(missing_ok=True)

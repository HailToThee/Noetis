"""HTTP streaming for the reader chat, including stateful sessions and attachments."""
import copy
import json
import threading
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from ..agent import tools as agent_tools
from ..chat import answer_styles, chat, chat_models, chat_options, chat_sessions, chat_store, documents, library_search
from ..app import config
from ..app.i18n import tr
from ..app.log import log
from ..engines import engines, openai_api, usage
from ..engines.workspace_sync import sync_chat_workspace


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
    ecfg = copy.deepcopy(ecfg)
    options = chat_options.apply(ecfg, body.get("chat_options"))
    model = chat_models.label(m)
    refs = []
    for raw in body.get("refs") or []:
        if not isinstance(raw, dict) or not raw.get("anchor"):
            continue
        ref = {"anchor": str(raw.get("anchor") or ""), "quote": str(raw.get("quote") or "")[:1000]}
        if str(raw.get("page") or "").isdigit():
            ref["page"] = int(raw["page"])
        for field, limit in (("context", 2000), ("url", 1000), ("title", 300)):
            if isinstance(raw.get(field), str) and raw[field].strip():
                ref[field] = raw[field].strip()[:limit]
        refs.append(ref)
        if len(refs) >= 12:
            break
    first = refs[0] if refs else {}
    page = body.get("page") or first.get("page")
    selection_context = body.get("context")
    if not isinstance(selection_context, str):
        selection_context = first.get("context") or ""
    user = {"content": text, "anchor": body.get("anchor") or first.get("anchor"), "quote": (body.get("quote") or first.get("quote") or "")[:1000],
            "page": int(page) if str(page or "").isdigit() else None,
            "note": body.get("note"), "refs": refs, "answer_style": style, "chat_options": options, "images": []}
    if isinstance(selection_context, str) and selection_context.strip():
        user["context"] = selection_context[:2000]
    user["documents"] = documents.extract(body.get("documents"))
    if template:
        user["answer_style_name"] = template["name"]
    past = (thread or {}).get("messages", [])
    convo = [{"role": x["role"], "content": x["content"]} for x in past] + [{"role": "user", "content": text}]
    scope = body.get("library_scope")
    if scope is not None:
        user["library_scope"] = scope
    agent_mode = bool(body.get("agent_mode"))
    if agent_mode:
        user["agent_mode"] = True
    images = chat.receive_images(ws, body.get("images"), ecfg)
    user["images"] = images
    engine = m.get("engine") or ecfg.get("engine") or ""
    cap = chat_sessions.capability(ecfg) if scope is None else None
    session = ""
    fresh_session = False
    if cap:
        if cap.fingerprint is not None:
            stored = chat_store.thread_engine_session(ws, tid, cap.key)
            meta = chat_store.thread_engine_session_meta(ws, tid, cap.key)
            if stored and meta.get("fingerprint") == cap.fingerprint:
                session, fresh_session = stored, False
            else:
                session, fresh_session = str(cap.new_session() or ""), True
        else:
            session, fresh_session = chat_store.open_thread_session(ws, tid, cap.key, cap.new_session)
            session = str(session or "")
    followup = bool(cap and scope is None and past and not fresh_session and session)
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
    sink: list = []
    send_lock = threading.Lock()
    run_id = ""
    mcp_cfg = None

    def send(obj):
        with send_lock:
            self.wfile.write((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))
            self.wfile.flush()

    if agent_mode:
        ecfg["_agent_mode"] = True
        run_id = agent_tools.start_run(send, default_paper_id=ws.id)
        base_url = getattr(self.app, "base_url", "") or ""
        if not base_url:
            srv = getattr(self, "server", None)
            addr = getattr(srv, "server_address", None)
            if isinstance(addr, tuple) and len(addr) >= 2 and addr[1]:
                base_url = f"http://127.0.0.1:{addr[1]}"
        if base_url:
            mcp_cfg = {
                "url": f"{base_url.rstrip('/')}/mcp",
                "headers": {"X-Token": self.app.token, "X-Noetis-Run": run_id},
            }

    def stored_session_fields():
        nonlocal session
        if sink:
            last = sink[-1]
            session = "" if last in (None, "") else str(last)
        stored_engine = cap.key if cap else None
        session_meta = ({"fingerprint": cap.fingerprint}
                        if cap and cap.fingerprint is not None and session else None)
        clear = bool(cap and not session)
        return stored_engine, (session if session else None), session_meta, clear

    provider = engine if engine in engines.CLI_ENGINES else (m.get("preset") or "openai")

    try:
        send({"model": model, "provider": provider, "thread": tid, "answer_style": style,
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
        if scope is not None:
            directory_context = TemporaryDirectory(prefix="noetis-chat-")
        elif engine in engines.CLI_ENGINES:
            workdir = chat_sessions.isolated_workdir(engine, ws)
            workdir.mkdir(parents=True, exist_ok=True)
            try:
                sync_chat_workspace(ws.root, workdir)
            except OSError:
                pass
            directory_context = nullcontext(workdir)
        else:
            directory_context = nullcontext(ws.root)
        with directory_context as directory:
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
            seen_pages = {
                page for message in past if message.get("role") == "user"
                for page in (message.get("context_pages") or [])
                if chat._page_number(page) is not None
            }
            seen_pages = seen_pages or None
            prompt_followup = bool(followup and engine in engines.CLI_ENGINES)
            fresh_prompt = ""
            if prompt_followup:
                fresh_prompt = chat.prompt(ws, convo, user["anchor"], user["quote"], ecfg["engine"], refs,
                                           answer_style=style, context_scope=body.get("context_scope", "paper"),
                                           evidence=evidence, custom_prompt=template["prompt"] if template else "",
                                           page=user.get("page"), seen_pages=seen_pages, context=user.get("context", ""))
                fresh_prompt += documents.context((past + [user])[-chat.HISTORY:])
            prompt_messages = [convo[-1]] if prompt_followup else convo
            prompt_text = chat.prompt(ws, prompt_messages, user["anchor"], user["quote"], ecfg["engine"], refs,
                                      answer_style=style, context_scope=body.get("context_scope", "paper"), evidence=evidence,
                                      custom_prompt=template["prompt"] if template else "", followup=prompt_followup,
                                      page=user.get("page"), seen_pages=seen_pages, context=user.get("context", ""))
            prompt_text += documents.context([user] if prompt_followup else (past + [user])[-chat.HISTORY:])
            openai_msgs = None
            openai_full_msgs = None
            openai_api_kind = (openai_api.kind(ecfg.get("openai") or {})
                               if engine == "openai" else "")
            openai_previous_id = None
            if scope is None and engine == "openai" and openai_api_kind == "responses":
                openai_previous_id = (session if cap and cap.key == "openai_responses"
                                      and session and not fresh_session else None)
            if scope is None and engine == "openai":
                history_for_openai = list(past) + [{**user, "role": "user"}]
                openai_msgs = chat.openai_messages(
                    ws, history_for_openai, user["anchor"], user["quote"], engine, refs,
                    answer_style=style, context_scope=body.get("context_scope", "paper"), evidence=evidence,
                    custom_prompt=template["prompt"] if template else "", followup=followup,
                    page=user.get("page"), seen_pages=seen_pages, context=user.get("context", ""),
                    incremental=bool(openai_previous_id),
                )
                if openai_api_kind == "responses" and openai_previous_id:
                    openai_full_msgs = chat.openai_messages(
                        ws, history_for_openai, user["anchor"], user["quote"], engine, refs,
                        answer_style=style, context_scope=body.get("context_scope", "paper"), evidence=evidence,
                        custom_prompt=template["prompt"] if template else "", followup=followup,
                        page=user.get("page"), seen_pages=seen_pages, context=user.get("context", ""),
                        incremental=False,
                    )
            paper_has_blocks = bool((ws.load("paper") or {}).get("blocks") or [])
            web_extract = chat.uses_extract(ws, ws.load("paper") or {})
            if scope is None and not paper_has_blocks:
                if engine == "openai":
                    seed = chat._pdf_seed_pages(ws)
                    turn_pages = chat.openai_turn_pages(ws, text, seen_pages,
                                                        incremental=bool(openai_previous_id))
                    user["openai_seed_pages"] = seed
                    combined = sorted(set(seed) | set(seen_pages or []) | set(turn_pages))
                    if combined:
                        user["context_pages"] = combined
                else:
                    included = chat.context_pages(ws, text, user.get("page"), chat._ref_pages(refs),
                                                  followup=followup, seen_pages=seen_pages,
                                                  context_scope=body.get("context_scope", "paper"),
                                                  has_focus=bool(user["anchor"] or refs or user["quote"]),
                                                  engine=ecfg["engine"])
                    if included:
                        user["context_pages"] = included
            elif scope is None and web_extract:
                if engine == "openai":
                    seed = chat._pdf_seed_pages(ws)
                    turn_pages = chat.openai_turn_pages(ws, text, seen_pages,
                                                        incremental=bool(openai_previous_id))
                    user["openai_seed_pages"] = seed
                    combined = sorted(set(seed) | set(seen_pages or []) | set(turn_pages))
                    if combined:
                        user["context_pages"] = combined
                else:
                    included = chat.context_pages(ws, text, user.get("page"), chat._ref_pages(refs),
                                                  followup=followup, seen_pages=seen_pages,
                                                  context_scope=body.get("context_scope", "paper"),
                                                  has_focus=bool(user["anchor"] or refs or user["quote"]),
                                                  engine=ecfg["engine"])
                    if included:
                        user["context_pages"] = included
            stream_kwargs = {}
            if openai_msgs is not None:
                o_opts = dict(ecfg.get("openai") or {})
                o_opts["_messages"] = openai_msgs
                if agent_mode:
                    o_opts["_agent_tools"] = agent_tools.openai_tool_specs()
                    o_opts["_tool_executor"] = lambda name, args: agent_tools.execute(self.app.lib, name, args, run_id=run_id)
                elif openai_api_kind == "responses":
                    o_opts.update(_previous_response_id=openai_previous_id, _store_responses=True,
                                  _on_response=lambda rid: sink.append(rid))
                    if openai_full_msgs is not None:
                        o_opts["_fallback_messages"] = openai_full_msgs
                ecfg["openai"] = o_opts
            elif agent_mode and engine == "openai":
                o_opts = dict(ecfg.get("openai") or {})
                o_opts["_agent_tools"] = agent_tools.openai_tool_specs()
                o_opts["_tool_executor"] = lambda name, args: agent_tools.execute(self.app.lib, name, args, run_id=run_id)
                ecfg["openai"] = o_opts
            if scope is not None and not sources and not (refs or attachments or user["documents"]) and not agent_mode:
                pieces.append(tr("没有找到相关段落"))
                send({"t": pieces[-1]})
            else:
                if scope is not None:
                    image_options["library_scope"] = True
                if cap and cap.kind == "cli" and scope is None:
                    meta = (ws.load("paper") or {}).get("meta") or {}
                    name = str(meta.get("title_zh") or meta.get("title_en") or ws.id)[:60]
                    base_options = ecfg.get(engine) if isinstance(ecfg.get(engine), dict) else {}
                    cli_options = {**(base_options or {}),
                                   "_session": session,
                                   "_fresh_session": fresh_session,
                                   "_workdir": str(workdir),
                                   "_source": str(ws.root),
                                   "_session_sink": sink}
                    if engine == "opencode":
                        cli_options["_title"] = "Noetis · " + name
                    if fresh_prompt:
                        cli_options["_fresh_prompt"] = fresh_prompt
                    if agent_mode and mcp_cfg and engine in ("opencode", "claude", "codex"):
                        cli_options["_mcp"] = mcp_cfg
                    ecfg[engine] = cli_options
                elif scope is None and engine == "codex" and not cap:
                    base_codex = ecfg.get("codex") if isinstance(ecfg.get("codex"), dict) else {}
                    codex_opts = {**(base_codex or {}), "_no_session": True, "_chat": True,
                                  "_workdir": str(workdir), "_source": str(ws.root)}
                    if agent_mode and mcp_cfg:
                        codex_opts["_mcp"] = mcp_cfg
                    ecfg["codex"] = codex_opts
                elif agent_mode and mcp_cfg and engine in ("opencode", "claude", "codex"):
                    base_options = ecfg.get(engine) if isinstance(ecfg.get(engine), dict) else {}
                    ecfg[engine] = {**(base_options or {}), "_chat": True, "_mcp": mcp_cfg}
                try:
                    for piece in chat.stream(ecfg, prompt_text, cwd, cancel, seen, meter,
                                             **image_options, **stream_kwargs):
                        pieces.append(piece)
                        send({"t": piece})
                finally:
                    if sink:
                        last = sink[-1]
                        session = "" if last in (None, "") else str(last)
        stored_engine, engine_session, session_meta, session_clear = stored_session_fields()
        msg = chat_store.append(ws, tid, user, "".join(pieces), m["id"], model, meter.snapshot(), sources=sources, missing=missing,
                                engine=stored_engine, engine_session=engine_session,
                                engine_session_meta=session_meta, engine_session_clear=session_clear,
                                provider=provider)
        persisted = True
        send({"done": True, "id": msg["id"], "usage": msg.get("usage")})
    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
        cancel.set()  # 读者点了停止或关了页面
        if pieces and not persisted:
            stored_engine, engine_session, session_meta, session_clear = stored_session_fields()
            chat_store.append(ws, tid, {**user, "note": None}, "".join(pieces) + "\n\n" + tr("（已停止）"), m["id"], model,
                              meter.snapshot(), sources=sources, missing=missing, engine=stored_engine,
                              engine_session=engine_session, engine_session_meta=session_meta,
                              engine_session_clear=session_clear, provider=provider)
    except engines.Cancelled:
        pass
    except Exception as e:  # noqa: BLE001
        log.exception("对话出错 %s", ws.id)
        try:
            send({"error": str(e)[:500]})
        except OSError:
            pass
    finally:
        if run_id:
            agent_tools.end_run(run_id)
        saved = chat_store.get(ws, tid) or {}
        retained = {name for message in saved.get("messages", [])
                    for name in message.get("images", [])}
        for path in chat.image_paths(ws, [{"images": images}]):
            if path.relative_to(ws.root.resolve()).as_posix() not in retained:
                path.unlink(missing_ok=True)

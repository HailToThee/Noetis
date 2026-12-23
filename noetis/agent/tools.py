"""Unified Browser Agent & AutoResearch tool definitions, execution, and live step events."""
from __future__ import annotations

import base64
import json
import secrets
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from ..app import config
from ..chat import paper_text
from ..library.passage_search import PassageIndex, rank as rank_passages
from ..library.store import dir_lock, empty_reader, now_iso, write_json_atomic
from . import browser_bridge

MAX_STEPS_DEFAULT = 24
MAX_IMPORTS_PER_RUN = 5
MAX_READ_PAGES = 6
MAX_READ_CHARS = 18000
MAX_SAVED_SHOTS = 20

AUTORESEARCH_PROMPT = (
    "\n\n[AutoResearch & Built-in Browser Agent Mode]\n"
    "You have access to Noetis MCP tools (`noetis-research`) for active literature research and built-in browser control:\n"
    "- Local library tools: `library_search`, `library_read_paper`, `library_import_paper`, `research_save_note`.\n"
    "- Built-in browser tools (when desktop browser is connected): `browser_state`, `browser_screenshot`, "
    "`browser_navigate`, `browser_click`, `browser_type`, `browser_scroll`, `browser_back`.\n"
    "Guidelines:\n"
    "1. Plan concisely, inspect the current paper/webpage and local library first, then browse external sources only as needed.\n"
    "2. After `browser_navigate` or `browser_state`, use element refs like `e12` for `browser_click`/`browser_type`, "
    "and use `browser_screenshot` when you need to inspect figures, charts, architecture diagrams, or tables visually.\n"
    "3. If any browser result returns `needs_human: true` (login, payment, CAPTCHA, or anti-bot gate), STOP automating that page "
    "immediately and ask the user to complete it directly in the browser pane.\n"
    "4. Only import papers with `library_import_paper` or write notes with `research_save_note` when genuinely helpful or requested.\n"
    "5. Synthesize a clear, well-structured answer with explicit citations (paper titles, page numbers, and URLs).\n"
)


@dataclass
class ActiveRun:
    run_id: str
    emit: Callable[[dict], None]
    default_paper_id: str = ""
    research_project_id: str = ""
    max_steps: int = MAX_STEPS_DEFAULT
    steps: int = 0
    imports: int = 0
    lock: threading.Lock = field(default_factory=threading.Lock)


_runs_lock = threading.Lock()
_runs: dict[str, ActiveRun] = {}
_passage_index = PassageIndex()


def start_run(emit: Callable[[dict], None], *, default_paper_id: str = "",
              research_project_id: str = "", max_steps: int = MAX_STEPS_DEFAULT) -> str:
    run_id = secrets.token_hex(12)
    with _runs_lock:
        _runs[run_id] = ActiveRun(
            run_id=run_id, emit=emit, default_paper_id=default_paper_id,
            research_project_id=research_project_id, max_steps=max_steps,
        )
    return run_id


def end_run(run_id: str) -> None:
    if not run_id:
        return
    with _runs_lock:
        _runs.pop(run_id, None)


def _get_run(run_id: str | None) -> ActiveRun | None:
    if not run_id:
        return None
    with _runs_lock:
        return _runs.get(run_id)


def _emit_step(run: ActiveRun | None, name: str, status: str, detail: str = "") -> None:
    if not run:
        return
    try:
        run.emit({"tool": {"name": name, "status": status, "detail": detail[:180]}})
    except Exception:  # noqa: BLE001
        pass


BROWSER_TOOLS: list[dict[str, Any]] = [
    {
        "name": "browser_state",
        "description": "Read the current built-in browser URL, title, scroll position, compact interactive Accessibility Tree (with [eN] refs), and visible text excerpt.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "browser_screenshot",
        "description": "Capture a PNG screenshot of the current built-in browser viewport so you can inspect figures, charts, diagrams, or tables visually.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "browser_navigate",
        "description": "Navigate the built-in browser to a public http/https URL (e.g., arXiv, Google Scholar, project page) and return the updated page state.",
        "inputSchema": {
            "type": "object",
            "properties": {"url": {"type": "string", "description": "Public http/https URL to open."}},
            "required": ["url"],
            "additionalProperties": False,
        },
    },
    {
        "name": "browser_click",
        "description": "Click an interactive element in the built-in browser using its ref from browser_state (e.g. 'e12').",
        "inputSchema": {
            "type": "object",
            "properties": {"ref": {"type": "string", "description": "Element ref from browser_state, e.g. 'e12'."}},
            "required": ["ref"],
            "additionalProperties": False,
        },
    },
    {
        "name": "browser_type",
        "description": "Focus an input/search element by ref and type text into it (optionally pressing Enter to submit).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "ref": {"type": "string", "description": "Element ref from browser_state."},
                "text": {"type": "string", "description": "Text to type."},
                "clear": {"type": "boolean", "description": "Clear existing value first (default true)."},
                "submit": {"type": "boolean", "description": "Press Enter after typing (default false)."},
            },
            "required": ["ref", "text"],
            "additionalProperties": False,
        },
    },
    {
        "name": "browser_scroll",
        "description": "Scroll the built-in browser viewport and return the updated page state.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "direction": {"type": "string", "enum": ["down", "up", "top", "bottom"], "description": "Scroll direction (default 'down')."},
                "amount": {"type": "number", "description": "Fraction of viewport height to scroll (default 0.75)."},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "browser_back",
        "description": "Navigate back one page in the built-in browser history.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
]

LIBRARY_TOOLS: list[dict[str, Any]] = [
    {
        "name": "library_search",
        "description": "Search across all papers in the user's Noetis library (titles, authors, abstracts, notes, and full text passages).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search query keywords or topic."},
                "limit": {"type": "integer", "description": "Max results to return (1-15, default 8)."},
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "library_read_paper",
        "description": "Read a paper's outline or specific pages/sections from the Noetis library by paper_id.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "paper_id": {"type": "string", "description": "Paper ID from library_search (omit to read the current paper)."},
                "pages": {
                    "type": "array",
                    "items": {"type": "integer"},
                    "description": "Optional list of 1-based page numbers to read (max 6 pages per call).",
                },
                "outline_only": {"type": "boolean", "description": "If true, return only metadata, abstract, and page outline."},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "library_import_paper",
        "description": "Import a discovered paper or webpage (arXiv ID, DOI, PDF URL, or public webpage URL) into the user's Noetis library.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "ref": {"type": "string", "description": "arXiv ID (e.g. 2401.12345), DOI, PDF URL, or public webpage URL."},
                "kind": {"type": "string", "enum": ["auto", "pdf", "web"], "description": "Import mode (default 'auto')."},
            },
            "required": ["ref"],
            "additionalProperties": False,
        },
    },
    {
        "name": "research_save_note",
        "description": "Save or append a structured Markdown research summary or comparison table into a paper's notes.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "paper_id": {"type": "string", "description": "Target paper ID (omit to save to the current paper)."},
                "markdown": {"type": "string", "description": "Markdown content to save."},
                "mode": {"type": "string", "enum": ["append", "replace"], "description": "Whether to append to existing notes or replace (default 'append')."},
            },
            "required": ["markdown"],
            "additionalProperties": False,
        },
    },
]

from ..research import tools as research_tools

ALL_TOOL_NAMES = tuple(t["name"] for t in (*LIBRARY_TOOLS, *BROWSER_TOOLS, *research_tools.RESEARCH_TOOLS))


def tool_specs(*, include_browser: bool | None = None, include_research: bool | None = None,
               run_id: str | None = None) -> list[dict[str, Any]]:
    want_browser = browser_bridge.is_available() if include_browser is None else bool(include_browser)
    run = _get_run(run_id)
    want_research = bool(run and run.research_project_id) if include_research is None else bool(include_research)
    specs = list(LIBRARY_TOOLS)
    # Academic search (arXiv / Semantic Scholar / OpenAlex) is read-only and useful everywhere in AutoResearch mode.
    academic_spec = research_tools.RESEARCH_TOOLS[0]
    if want_research:
        specs.extend(research_tools.RESEARCH_TOOLS)
    else:
        specs.append(academic_spec)
    if want_browser:
        specs.extend(BROWSER_TOOLS)
    return specs


def openai_tool_specs(*, include_browser: bool | None = None, include_research: bool | None = None,
                      run_id: str | None = None) -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "function": {
                "name": spec["name"],
                "description": spec["description"],
                "parameters": spec["inputSchema"],
            },
        }
        for spec in tool_specs(include_browser=include_browser, include_research=include_research, run_id=run_id)
    ]


def _save_screenshot(data_base64: str) -> Path:
    folder = config.HOME / "agent-media"
    folder.mkdir(parents=True, exist_ok=True)
    name = f"shot-{int(time.time())}-{secrets.token_hex(4)}.png"
    target = folder / name
    target.write_bytes(base64.b64decode(data_base64))
    existing = sorted(folder.glob("shot-*.png"), key=lambda p: p.stat().st_mtime, reverse=True)
    for stale in existing[MAX_SAVED_SHOTS:]:
        stale.unlink(missing_ok=True)
    return target


def _format_browser_state(result: dict) -> str:
    lines = [
        f"URL: {result.get('url', '')}",
        f"Title: {result.get('title', '')}",
    ]
    scroll = result.get("scroll") or {}
    if scroll:
        lines.append(f"Scroll: y={scroll.get('y', 0)} / height={scroll.get('height', 0)}")
    if result.get("needs_human"):
        lines.append(f"NEEDS_HUMAN: {result.get('needs_human_reason') or 'User action required in browser pane.'}")
    elements = result.get("elements") or []
    if elements:
        lines.append("\nInteractive elements:")
        for el in elements[:120]:
            extra = []
            if el.get("value"):
                extra.append(f"value={el['value']!r}")
            if "checked" in el:
                extra.append(f"checked={el['checked']}")
            if el.get("disabled"):
                extra.append("disabled")
            if el.get("href"):
                extra.append(f"href={el['href']}")
            suffix = f" ({', '.join(extra)})" if extra else ""
            lines.append(f"[{el.get('ref')}] {el.get('role')} {el.get('name', '')!r}{suffix}")
    text = str(result.get("text") or "").strip()
    if text:
        lines.append("\nVisible page text:\n" + text[:6000])
    return "\n".join(lines)


def _run_library_search(lib, args: dict) -> dict:
    query = str(args.get("query") or "").strip()
    if not query:
        raise ValueError("query is required")
    limit = max(1, min(15, int(args.get("limit") or 8)))
    q_low = query.lower()
    terms = [t for t in q_low.split() if len(t) >= 2] or [q_low]

    # 1. Metadata match across visible library items
    meta_hits = []
    for item in lib.list():
        hay = " ".join(str(item.get(k) or "") for k in ("title_en", "title_zh", "authors", "venue", "abstract_en", "abstract_zh")).lower()
        score = sum(2 if t in str(item.get("title_en") or "").lower() or t in str(item.get("title_zh") or "").lower() else (1 if t in hay else 0) for t in terms)
        if score > 0:
            meta_hits.append((score, item))
    meta_hits.sort(key=lambda pair: (-pair[0], str(pair[1].get("title_en") or "")))

    # 2. Full-text passage search via PassageIndex
    passages, _ = _passage_index.snapshot(lib)
    passage_hits = rank_passages(passages, query, limit=limit) if passages else []

    out_papers = []
    seen_ids = set()
    for _score, item in meta_hits[:limit]:
        pid = item["id"]
        seen_ids.add(pid)
        out_papers.append({
            "paper_id": pid,
            "title": item.get("title_zh") or item.get("title_en") or pid,
            "title_en": item.get("title_en") or "",
            "authors": item.get("authors") or "",
            "year": item.get("year") or "",
            "source_type": item.get("source_type") or "pdf",
            "url": item.get("url") or "",
        })
    out_passages = []
    for hit in passage_hits[:limit]:
        pid = str(hit.get("paper") or "")
        title = str(hit.get("title") or pid)
        out_passages.append({
            "paper_id": pid,
            "title": title,
            "anchor": str(hit.get("anchor") or ""),
            "excerpt": str(hit.get("excerpt") or "")[:500],
        })
        if pid and pid not in seen_ids and len(out_papers) < limit:
            seen_ids.add(pid)
            out_papers.append({"paper_id": pid, "title": title})
    return {"query": query, "papers": out_papers, "passages": out_passages}


def _run_library_read(lib, args: dict, default_paper_id: str) -> dict:
    pid = str(args.get("paper_id") or default_paper_id or "").strip()
    ws = lib.ws(pid) if pid else None
    if not ws:
        raise ValueError(f"Paper not found: {pid}")
    paper = ws.load("paper") or {}
    meta = paper.get("meta") or {}
    pages = paper_text.load_pages(ws)
    outline = paper_text.build_page_outline(pages) if pages else ""
    abstract = str(meta.get("abstract_en") or meta.get("abstract") or "").strip()
    if not abstract and pages:
        abstract = paper_text.abstract_section(pages)
    result: dict[str, Any] = {
        "paper_id": ws.id,
        "title": meta.get("title_zh") or meta.get("title_en") or ws.id,
        "title_en": meta.get("title_en") or "",
        "authors": meta.get("authors") or "",
        "year": meta.get("year") or "",
        "url": meta.get("live_url") or meta.get("url") or "",
        "total_pages": len(pages),
        "abstract": abstract[:2000],
        "outline": outline[:4000],
    }
    if args.get("outline_only"):
        return result

    requested = args.get("pages")
    if pages:
        if isinstance(requested, list) and requested:
            wanted = [int(p) for p in requested if str(p).isdigit()][:MAX_READ_PAGES]
        else:
            wanted = [p.n for p in pages[:3]]
        page_map = {p.n: p.text for p in pages}
        chunks = []
        used = 0
        for num in wanted:
            txt = page_map.get(num, "")
            if not txt:
                continue
            budget = MAX_READ_CHARS - used
            if budget <= 0:
                break
            snippet = txt[:budget]
            chunks.append({"page": num, "text": snippet, "truncated": len(txt) > len(snippet)})
            used += len(snippet)
        result["pages"] = chunks
    else:
        blocks = paper.get("blocks") or []
        texts = []
        used = 0
        for blk in blocks:
            piece = str(blk.get("zh") or blk.get("en") or "").strip()
            if not piece:
                continue
            if used + len(piece) > MAX_READ_CHARS:
                break
            texts.append(piece)
            used += len(piece)
        result["text"] = "\n\n".join(texts)
    return result


def _run_library_import(lib, args: dict, run: ActiveRun | None) -> dict:
    ref = str(args.get("ref") or "").strip()
    if not ref:
        raise ValueError("ref is required")
    kind = str(args.get("kind") or "auto").strip()
    if kind not in ("auto", "pdf", "web"):
        kind = "auto"
    if run:
        with run.lock:
            if run.imports >= MAX_IMPORTS_PER_RUN:
                raise ValueError(f"Import limit reached ({MAX_IMPORTS_PER_RUN} papers per turn).")
            run.imports += 1
    ws, fresh = lib.import_reference(ref, kind)
    meta = (ws.load("paper") or {}).get("meta") or {}
    return {
        "paper_id": ws.id,
        "fresh": fresh,
        "title": meta.get("title_zh") or meta.get("title_en") or ws.id,
        "source_type": meta.get("source_type") or "pdf",
        "url": meta.get("live_url") or meta.get("url") or "",
    }


def _run_save_note(lib, args: dict, default_paper_id: str) -> dict:
    pid = str(args.get("paper_id") or default_paper_id or "").strip()
    ws = lib.ws(pid) if pid else None
    if not ws:
        raise ValueError(f"Paper not found: {pid}")
    markdown = str(args.get("markdown") or "").strip()
    if not markdown:
        raise ValueError("markdown is required")
    mode = str(args.get("mode") or "append").strip()
    if mode not in ("append", "replace"):
        mode = "append"
    with dir_lock(ws.root):
        reader = ws.load("reader") or empty_reader()
        note = dict(reader.get("paper_note") or {})
        old_body = str(note.get("body") or "").strip()
        stamp = now_iso()
        if mode == "append" and old_body:
            new_body = f"{old_body}\n\n---\n\n{markdown}"
        else:
            new_body = markdown
        note["body"] = new_body[:200_000]
        note["updated"] = stamp
        reader["paper_note"] = note
        write_json_atomic(ws.reader_path, reader)
    return {"paper_id": ws.id, "saved": True, "mode": mode, "chars": len(new_body)}


def _step_detail(name: str, args: dict) -> str:
    if name == "browser_navigate":
        return str(args.get("url") or "")[:120]
    if name == "browser_click":
        return str(args.get("ref") or "")
    if name == "browser_type":
        return f"{args.get('ref', '')}: {str(args.get('text') or '')[:60]}"
    if name == "browser_scroll":
        return str(args.get("direction") or "down")
    if name == "library_search":
        return str(args.get("query") or "")[:100]
    if name == "library_read_paper":
        pages = args.get("pages")
        return f"{args.get('paper_id') or 'current'}" + (f" p.{pages}" if pages else "")
    if name == "library_import_paper":
        return str(args.get("ref") or "")[:120]
    if name == "research_save_note":
        return str(args.get("paper_id") or "current")
    if name in research_tools.RESEARCH_TOOL_NAMES:
        return research_tools.step_detail(name, args)
    return ""


def execute(lib, name: str, arguments: dict | None = None, *, run_id: str | None = None) -> dict[str, Any]:
    """Execute one AutoResearch / Browser tool and return structured MCP-compatible content."""
    args = arguments if isinstance(arguments, dict) else {}
    run = _get_run(run_id)
    if run:
        with run.lock:
            if run.steps >= run.max_steps:
                msg = f"Agent step limit reached ({run.max_steps} tool calls). Summarize current findings now."
                _emit_step(run, name, "error", msg)
                return {"isError": True, "content": [{"type": "text", "text": msg}], "text": msg}
            run.steps += 1

    detail = _step_detail(name, args)
    _emit_step(run, name, "running", detail)
    default_pid = run.default_paper_id if run else ""

    try:
        if name.startswith("browser_"):
            action = name[len("browser_"):]
            result = browser_bridge.call(action, args)
            if action == "screenshot":
                shot_path = _save_screenshot(result["data_base64"])
                summary = (
                    f"Captured screenshot ({result.get('width')}x{result.get('height')}) of "
                    f"{result.get('title') or result.get('url')}. Saved at: {shot_path}"
                )
                _emit_step(run, name, "done", result.get("title") or result.get("url") or "")
                return {
                    "isError": False,
                    "text": summary,
                    "image_path": str(shot_path),
                    "content": [
                        {"type": "text", "text": summary},
                        {"type": "image", "data": result["data_base64"], "mimeType": result.get("mime_type", "image/png")},
                    ],
                }
            formatted = _format_browser_state(result)
            _emit_step(run, name, "done", result.get("title") or result.get("url") or detail)
            return {"isError": False, "text": formatted, "content": [{"type": "text", "text": formatted}]}

        if name == "library_search":
            data = _run_library_search(lib, args)
        elif name == "library_read_paper":
            data = _run_library_read(lib, args, default_pid)
        elif name == "library_import_paper":
            data = _run_library_import(lib, args, run)
        elif name == "research_save_note":
            data = _run_save_note(lib, args, default_pid)
        elif name in research_tools.RESEARCH_TOOL_NAMES:
            proj_id = run.research_project_id if run else ""
            data = research_tools.execute(proj_id, name, args)
        else:
            raise ValueError(f"Unknown tool: {name}")

        text = json.dumps(data, ensure_ascii=False, indent=2)
        _emit_step(run, name, "done", detail)
        return {"isError": False, "text": text, "content": [{"type": "text", "text": text}]}
    except Exception as error:  # noqa: BLE001
        msg = str(error)[:500]
        _emit_step(run, name, "error", msg)
        return {"isError": True, "text": msg, "content": [{"type": "text", "text": f"Error: {msg}"}]}

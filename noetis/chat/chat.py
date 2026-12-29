"""阅读页右侧的“问 AI”：提示词和流式输出（回答一个字一个字流出来）。

- 用哪个模型：chat_models.py（设置里的一张短名单）。
- 对话记录：chat_store.py（每篇论文可以有多个对话）。
- 上下文：论文标题、摘要、读者指着的段落和前后几段、读者引用的几处原文、术语表。
  读者的标记（按颜色分好的划线、笔记、问题）只在问题提到“标红的”“划线”“笔记”时才带上，
  提到具体颜色就只带那种颜色，所以可以问“我标红的那些公式之间有什么联系”。
  所有回答方式都附带已整理正文（超长论文按段节选）；Claude Code / Codex 还可读取本地文件。
"""
from __future__ import annotations

import json
import base64
import io
import re
import threading
from collections.abc import Iterator
from pathlib import Path
from uuid import uuid4

from . import answer_styles, documents
from ..engines import engines, netcheck, openai_api, opencode_cli, usage
from ..engines import chat_tools
from ..engines.workspace_sync import ensure_chat_workdir
from ..app.i18n import tr
from ..app.log import log
from ..translate.prompts import _block_text, _glossary_items
from ..library.store import Workspace
from . import paper_text, pdf_context

HISTORY = 12  # 带上最近几轮对话
COLOR_NAMES = {"yellow": "黄", "green": "绿", "blue": "蓝", "pink": "红"}  # i18n-ok
MARKS_BUDGET = 9000  # 标记部分最多带多少字
PAPER_BUDGET = 30000  # 各种问答方式都带上正文，长论文各段取节选，保留后面的结果和结论
FOLLOWUP_BUDGET = 12000  # PDF 会话追问只补新命中的页面，避免把整本正文再塞一遍


# ---------- 提示词 ----------
def _source_text(block: dict) -> str:
    if block.get("type") == "list":
        return "\n".join("- " + (item.get("en") or item.get("zh", "")) for item in block.get("items", []))
    text = block.get("en") or block.get("caption_en") or _block_text(block)
    if block.get("type") == "table":
        rows = block.get("head", []) + block.get("rows", [])
        text += "\n" + "\n".join(" | ".join(str(cell) for cell in row) for row in rows)
    return text


def _page_number(value) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    text = str(value or "").strip()
    return int(text) if text.isdigit() else None


def _ref_pages(refs: list[dict] | None) -> list[int]:
    pages = []
    for ref in refs or []:
        page = _page_number(ref.get("page"))
        if page is not None and page not in pages:
            pages.append(page)
    return pages


def _is_web(paper: dict | None) -> bool:
    return ((paper or {}).get("meta") or {}).get("source_type") == "web"


def _uses_extract(ws: Workspace, paper: dict | None = None) -> bool:
    paper = paper or ws.load("paper") or {}
    if not (paper.get("blocks") or []):
        return True
    return _is_web(paper) and bool(paper_text.load_pages(ws))


uses_extract = _uses_extract


def _unit(paper: dict | None) -> str:
    return "段" if _is_web(paper) else "页"


def _pdf_ref_context(pages, refs, primary_anchor, primary_quote, main_page, *, web=False) -> list[str]:
    """Extract/PDF 引用上下文：每处引用都给附近原文，不依赖 paper.json 的 block id。"""
    extra = [r for r in (refs or []) if r.get("anchor") != primary_anchor or (r.get("quote") or "") != primary_quote]
    if not extra:
        return []
    unit = "段" if web else "页"
    parts = []
    for ref in extra[:12]:
        quote = (ref.get("quote") or "").strip()
        ref_page = _page_number(ref.get("page")) or main_page
        found_page, nearby = paper_text.quote_context(pages, quote, ref_page) if quote else (None, "")
        page = found_page or ref_page
        label = f"[第 {page} {unit}]" if page else ("[网页]" if web else "[PDF]")
        body = ""
        if quote:
            body += f"读者选中：「{quote[:800]}」"
        if nearby:
            body += ("\n  附近原文：" if body else "附近原文：") + nearby[:1400]
        elif ref.get("context"):
            extra_context = str(ref.get("context") or "").strip()[:1600]
            if extra_context:
                body += ("\n  附近原文：" if body else "附近原文：") + extra_context
        if not body:
            body = "读者引用了这一处。"
        parts.append(f"{label} {body}")
    return parts


def _context(ws: Workspace, anchor: str | None, quote: str, refs: list[dict] | None = None, page: int | None = None,
             context: str = "") -> str:
    paper = ws.load("paper")
    meta = paper.get("meta", {})
    web = _is_web(paper)
    unit = "段" if web else "页"
    blocks = paper.get("blocks", []) or []
    pages = paper_text.load_pages(ws) if web else None
    if web and pages:
        blocks = []  # Synced browser text supersedes stale snapshot blocks.
    title = (meta.get('title_zh') or '') + (meta.get('title_en') or '')
    if web:
        site = meta.get('venue') or ''
        url = str(meta.get('web_synced_url') or meta.get('live_url') or meta.get('url') or '').strip()
        head = f"网页：《{title}》，{site}。" if site else f"网页：《{title}》。"  # i18n-ok
        lines = [head + (f"来源：{url}" if url else "")]  # i18n-ok
    else:
        lines = [f"论文：《{meta.get('title_zh') or ''}》{meta.get('title_en') or ''}，{meta.get('authors', '')[:200]}。"]  # i18n-ok
    abstract = next((_block_text(b) for b in blocks if b.get("role") == "abstract"), "")
    if not abstract:
        abstract = str(meta.get("abstract_en") or meta.get("abstract") or "").strip()
    if not abstract:
        if pages is None:
            pages = paper_text.load_pages(ws)
        abstract = paper_text.abstract_section(pages)
    if abstract:
        lines.append("摘要：" + abstract[:1500])  # i18n-ok
    if blocks:
        idx = next((i for i, b in enumerate(blocks) if b.get("id") == anchor), None)
        if idx is not None:
            h = next((b for b in reversed(blocks[:idx + 1]) if b.get("type") == "heading"), None)
            if h:
                lines.append(f"读者正在读的章节：{h.get('num', '')} {h.get('zh') or h.get('en', '')}")  # i18n-ok
            selected = {anchor, *(r.get("anchor") for r in refs or [])}
            near = [b for b in blocks[max(0, idx - 3): idx + 3] if b.get("id") not in selected]
            if near:
                lines.append("附近的段落：\n" + "\n\n".join(f"[{b['id']}] {_block_text(b)[:1200]}" for b in near))  # i18n-ok
            focus = blocks[idx]
            source, translation = _source_text(focus), _block_text(focus)
            lines.append(f"读者指着的段落 [{focus['id']}]：\n" + source)  # i18n-ok
            if translation and translation != source:
                lines.append("译文：" + translation)  # i18n-ok
        if quote:
            lines.append(f"读者选中的原话：「{quote}」")  # i18n-ok
        extra = [r for r in (refs or []) if r.get("anchor") != anchor or (r.get("quote") or "") != quote]
        if extra:
            by_id = {b.get("id"): b for b in blocks}
            parts = []
            for r in extra[:12]:
                b = by_id.get(r.get("anchor")) or {}
                q = (r.get("quote") or "").strip()
                body = (f"读者选中：「{q[:800]}」\n  所在段落：" if q else "") + _source_text(b)[:1200]
                if not b and r.get("context"):
                    body += "\n  附近原文：" + str(r.get("context") or "")[:1600]
                parts.append(f"[{r.get('anchor')}] " + body)  # i18n-ok
            lines.append("读者引用了这几处（问题可能是在问它们之间的关系）：\n" + "\n".join(parts))  # i18n-ok
        gl = _glossary_items(paper)
        if gl:
            lines.append("术语表：" + "；".join(gl[:80]))  # i18n-ok
        return "\n\n".join(lines)
    # Extract-only (PDF with no blocks, or a web article synced from the browser):
    # locate quotes and references by page/chunk text instead of block ids.
    if pages is None:
        pages = paper_text.load_pages(ws)
    selected = bool(anchor or refs or quote)
    if page is not None and not selected:
        lines.append(f"读者当前正在看第 {_page_number(page)} {unit}。")  # i18n-ok
    if quote:
        found_page, nearby = paper_text.quote_context(pages, quote, page)
        lines.append(f"读者选中的原话：「{quote}」")  # i18n-ok
        if nearby:
            lines.append(f"选中位置附近的原文（第 {found_page} {unit}）：\n{nearby[:1800]}")  # i18n-ok
        elif context:
            lines.append(f"选中位置附近的原文：\n{str(context)[:1800]}")  # i18n-ok
    elif anchor and anchor != "head" and page is not None:
        lines.append(f"读者当前正在看第 {_page_number(page)} {unit}。")  # i18n-ok
    extra_parts = _pdf_ref_context(pages, refs, anchor, quote, page, web=web)
    if extra_parts:
        lines.append("读者引用了这几处（问题可能是在问它们之间的关系）：\n" + "\n".join(extra_parts))  # i18n-ok
    gl = _glossary_items(paper)
    if gl:
        lines.append("术语表：" + "；".join(gl[:80]))  # i18n-ok
    return "\n\n".join(lines)


def _turn_context(ws: Workspace, anchor: str | None, quote: str, refs: list[dict] | None = None,
                  page: int | None = None, context: str = "") -> str:
    """Only the material explicitly added by this turn: active anchor paragraph or user quotes."""
    paper = ws.load("paper")
    meta = paper.get("meta", {})
    web = _is_web(paper)
    unit = "段" if web else "页"
    blocks = paper.get("blocks", []) or []
    if web and paper_text.load_pages(ws):
        blocks = []
    lines = []
    if not blocks:
        if not quote and not refs:
            return ""
        pages = paper_text.load_pages(ws)
        if quote:
            found_page, nearby = paper_text.quote_context(pages, quote, page)
            lines.append(f"读者选中的原话：「{quote}」")  # i18n-ok
            if nearby:
                lines.append(f"选中位置附近的原文（第 {found_page} {unit}）：\n{nearby[:1800]}")  # i18n-ok
            elif context:
                lines.append(f"选中位置附近的原文：\n{str(context)[:1800]}")  # i18n-ok
        extra_parts = _pdf_ref_context(pages, refs, anchor, quote, page, web=web)
        if extra_parts:
            lines.append("读者补充引用了这几处：\n" + "\n".join(extra_parts))  # i18n-ok
        return "\n\n".join(lines)
    idx = next((i for i, b in enumerate(blocks) if b.get("id") == anchor), None)
    extra = [r for r in (refs or []) if r.get("anchor") != anchor or (r.get("quote") or "") != quote]
    if idx is None and not quote and not extra:
        return ""
    title = (meta.get("title_zh") or "") + (meta.get("title_en") or "")
    if title:
        lines.append(f"{'网页' if web else '论文'}：《{title}》")  # i18n-ok
    if idx is not None:
        heading = next((b for b in reversed(blocks[:idx + 1]) if b.get("type") == "heading"), None)
        if heading:
            lines.append(f"读者正在读的章节：{heading.get('num', '')} {heading.get('zh') or heading.get('en', '')}")  # i18n-ok
        focus = blocks[idx]
        source, translation = _source_text(focus), _block_text(focus)
        lines.append(f"读者指着的段落 [{focus['id']}]：\n" + source)  # i18n-ok
        if translation and translation != source:
            lines.append("译文：" + translation)  # i18n-ok
    if quote:
        lines.append(f"读者选中的原话：「{quote}」")  # i18n-ok
    if extra:
        by_id = {b.get("id"): b for b in blocks}
        parts = []
        for r in extra[:12]:
            b = by_id.get(r.get("anchor")) or {}
            q = (r.get("quote") or "").strip()
            body = (f"读者选中：「{q[:800]}」\n  所在段落：" if q else "") + _source_text(b)[:1200]
            if not b and r.get("context"):
                body += "\n  附近原文：" + str(r.get("context") or "")[:1600]
            parts.append(f"[{r.get('anchor')}] " + body)  # i18n-ok
        lines.append("读者补充引用了这几处：\n" + "\n".join(parts))  # i18n-ok
    return "\n\n".join(lines)


def context_pages(ws: Workspace, query: str = "", current_page=None, ref_pages=None, *,
                  followup: bool = False, seen_pages=None,
                  context_scope: str = "paper", has_focus: bool = False, engine: str = "") -> list[int]:
    """本次提示词实际附入的 PDF 页码 / 网页段落，供会话追问去重。"""
    paper = ws.load("paper") or {}
    if paper.get("blocks") and not _uses_extract(ws, paper):
        return []
    if not followup and context_scope == "selection" and has_focus:
        return []
    if followup:
        return []
    plan = pdf_context.paper_plan(ws, query, current_page, ref_pages, PAPER_BUDGET)
    return plan.get("pages", [])


def _paper_context(ws: Workspace, query: str = "", current_page=None, ref_pages=None) -> str:
    """跨段或全文问题也能读到后面的结果；明确标出未提供的内容。"""
    paper = ws.load("paper")
    web = _is_web(paper)
    unit = "段" if web else "页"
    blocks = paper.get("blocks", []) or []
    if _uses_extract(ws, paper):
        plan = pdf_context.paper_plan(ws, query, current_page, ref_pages, PAPER_BUDGET)
        if not plan.get("text"):
            return ("网页正文尚未提供；只能依据摘要、引用和当前段落回答。" if web
                    else "论文正文尚未提供；只能依据摘要、引用和当前段落回答。")  # i18n-ok
        return plan["text"]
    parts = []
    for b in blocks:
        text = _source_text(b)
        if text:
            page = f"第 {b['page']} {unit}" if b.get("page") else ""  # i18n-ok
            parts.append(f"[{b.get('id', '')}] {page}\n{text}")
    if not parts:
        return ("网页正文尚未提供；只能依据摘要、引用和当前段落回答。" if web
                else "论文正文尚未提供；只能依据摘要、引用和当前段落回答。")  # i18n-ok
    complete = sum(map(len, parts)) + 2 * (len(parts) - 1) <= PAPER_BUDGET
    if not complete:
        limit = max(0, PAPER_BUDGET // len(parts) - 2)
        marker = "\n…（本段节选）…\n"  # i18n-ok
        clipped = []
        for part in parts:
            if len(part) > limit:
                room = max(0, limit - len(marker))
                head = (room + 1) // 2
                tail = room - head
                part = (part[:head] + marker + (part[-tail:] if tail else "")) if room else part[:limit]
            clipped.append(part)
        parts = clipped
    if web:
        label = "当前已导入的网页正文" if complete else "网页正文节选（长文超出上下文预算，各段只保留部分内容）"  # i18n-ok
    else:
        label = "当前已导入的正文" if complete else "正文节选（长文超出上下文预算，各段只保留部分内容）"  # i18n-ok
    total = paper.get("meta", {}).get("page_count")
    done = paper.get("translation", {}).get("done_pages")
    if total and done is not None and len(set(done)) < total:
        label += f"（只完成整理 {len(set(done))} / {total} {unit}）"  # i18n-ok
    missing_label = "段落" if web else "页面"
    return label + f"；没有提供的{missing_label}和省略部分不能视为已读：\n\n" + "\n\n".join(parts)  # i18n-ok


def _marks(ws: Workspace, colors: set[str] | None = None) -> str:
    """读者的全部标记，按颜色分组；每处带上所在段落的译文（含 $TeX$），这样问“红色那些公式”也答得上。"""
    paper = ws.load("paper")
    web = _is_web(paper)
    blocks = {b.get("id"): b for b in paper.get("blocks", [])}
    order = {b.get("id"): i for i, b in enumerate(paper.get("blocks", []))}
    notes = [n for n in (ws.load("reader").get("notes") or {}).values() if not n.get("deleted")]
    if not notes:
        return ""

    def mark_key(note):
        anchor = note.get("anchor")
        block = blocks.get(anchor) or {}
        page = _page_number(note.get("page"))
        if page is None:
            page = _page_number(block.get("page"))
        return (page if page is not None else 10 ** 9,
                order.get(anchor, 10 ** 9),
                str(note.get("created") or ""),
                str(note.get("id") or ""))

    notes.sort(key=mark_key)
    kinds = {"highlight": "划线", "note": "笔记", "question": "问题"}  # i18n-ok
    groups: dict[str, list[str]] = {}
    shown: set[str] = set()
    for n in notes:
        color = COLOR_NAMES.get(n.get("color") or "yellow", "黄") if n.get("quote") else "无颜色"  # i18n-ok
        if colors and color not in colors:
            continue
        b = blocks.get(n.get("anchor")) or {}
        anchor = n.get("anchor")
        page = _page_number(n.get("page")) or _page_number(b.get("page"))
        if anchor and anchor not in (None, "head") and (anchor in blocks or not page):
            location = f"[{anchor}]"
        elif page is not None:
            location = f"[第 {page} 页]"  # i18n-ok
        else:
            location = ""
        line = ("- " + (location + " " if location else "") + kinds.get(n.get("kind"), "笔记"))  # i18n-ok
        if n.get("quote"):
            line += f"：「{n['quote']}」" + ("（英文原文）" if n.get("side") == "en" else "")  # i18n-ok 发给模型的上下文
        if n.get("body"):
            line += f"；读者写道：{n['body'][:300]}"  # i18n-ok
        if b and b.get("id") not in shown:
            shown.add(b["id"])
            line += f"\n  所在段落：{_block_text(b)[:600]}"  # i18n-ok
        groups.setdefault(color, []).append(line)
    parts, used = [], 0
    for color in ["红", "黄", "绿", "蓝", "无颜色"]:  # i18n-ok
        for line in groups.get(color, []):
            if used > MARKS_BUDGET:
                break
            if not parts or not parts[-1].startswith(f"【{color}"):  # i18n-ok 发给模型的上下文
                parts.append(f"【{color}色】" if color != "无颜色" else "【没有颜色的笔记和问题】")  # i18n-ok
            parts.append(line)
            used += len(line)
    intro = (
        "读者在译文上做的标记（按颜色分组，读者说“红的”“黄色那些”就是指这里；每处附所在段落译文，行内公式是 $TeX$）：\n"
        if blocks else
        ("读者在网页上做的标记（按颜色分组，读者说“红的”“黄色那些”就是指这里）：\n" if web else
         "读者在论文上做的标记（按颜色分组，读者说“红的”“黄色那些”就是指这里）：\n")
    )  # i18n-ok
    return (intro + "\n".join(parts)
            + ("\n（标记太多，只列了一部分；Claude Code 可以 Read reader.json 看全部）" if used > MARKS_BUDGET else ""))  # i18n-ok


MARK_WORDS = re.compile(r"标[红黄绿蓝记了过的出注]|划线|划过|划的|画线|高亮|涂|颜色|[红黄绿蓝][色的]|笔记|批注|标记|我的问题|highlight", re.I)  # i18n-ok


def wants_marks(text: str) -> tuple[bool, set[str] | None]:
    """问题里提到“标红的”“划线”“我的笔记”这类词，才把读者的标记带上；提到具体颜色就只带那几种。"""
    if not MARK_WORDS.search(text or ""):
        return False, None
    colors = {c for c in "红黄绿蓝" if re.search(c + "[色的]|标" + c, text)}  # i18n-ok
    return True, (colors | {"无颜色"} if colors and re.search(r"笔记|问题|批注", text) else colors or None)  # i18n-ok


def _marks_summary(ws: Workspace) -> str:
    notes = [n for n in (ws.load("reader").get("notes") or {}).values() if not n.get("deleted")]
    if not notes:
        return ""
    counts: dict[str, int] = {}
    for n in notes:
        k = COLOR_NAMES.get(n.get("color") or "yellow", "黄") + "色" if n.get("quote") else "无颜色笔记"  # i18n-ok
        counts[k] = counts.get(k, 0) + 1
    subject = "网页" if _is_web(ws.load("paper") or {}) else "论文"
    return f"读者在{subject}上做过 " + str(len(notes)) + " 处标记（" + "、".join(f"{k} {v}" for k, v in counts.items()) + "），这次问题没提到，就没附上。"  # i18n-ok


def _style_prompt(paper: dict, answer_style: str, custom_prompt: str = "") -> str:
    """OpenAI system 用的风格段：不接 question，保证同一论文跨轮字节级一致（前缀缓存）。"""
    if custom_prompt:
        return "本次按读者设定的回答要求作答：\n" + custom_prompt + "\n\n"  # i18n-ok
    meta = paper.get("meta") if answer_style == answer_styles.DEFAULT else None
    return answer_styles.builtin_prompt(answer_style, meta)


def _openai_system_text(ws: Workspace, answer_style: str, custom_prompt: str = "", evidence: str | None = None,
                        context_scope: str = "paper", has_focus: bool = False) -> str:
    """跨轮字节级稳定的 OpenAI system 前缀：角色、回答风格、公式/引用规则、论文背景与固定正文快照。"""
    answer_style = answer_styles.parse(answer_style)
    paper = ws.load("paper") or {}
    web = _is_web(paper)
    style = _style_prompt(paper, answer_style, custom_prompt)
    if web:
        header = (
            "你在陪读者阅读一篇网页文章，回答他阅读时冒出来的问题。\n" + style  # i18n-ok
            + "区分“网页里写了什么”和“你的补充解释”，网页里没有的内容不要说成是网页说的。"  # i18n-ok
            "当前选中文字只是提问的重点，不限制可参考的网页内容范围；跨部分问题应结合已提供的正文，依据不足时明确说明。"  # i18n-ok
            "行内公式只用 $TeX$，行间公式只用 $$TeX$$。"  # i18n-ok
            r"不要用 \(\) 或 \[\]，不要把公式放进反引号或代码块。"  # i18n-ok
            "行间公式的 $$ 单独占一行。公式内部可以换行，但不要在公式中插入空行；多行推导使用 aligned 环境。"  # i18n-ok
            "保留完整的上下标、括号和单位。提到本文有编号的图、表、公式、章节、附录、算法、代码清单时写成链接，和网页正文一样：[表 3](#tab:3)、[图 2](#fig:2)、式 [(5)](#eq:5)、第 [2.1](#sec:2.1) 节、[附录 C](#sec:C)、[算法 1](#alg:1)、[代码清单 3](#lst:3)；"  # i18n-ok
            "引用文献也和正文一样：编号式写 [13]，作者-年份式写 [Jimenez 等人（2024）](#cite:Jimenez-2024)，键照网页正文里的写。"  # i18n-ok
            "其他位置说“第 4 段那段”，不要写 [p4-5] 这类内部编号。只输出回答本身，不要客套，不要重复问题。"  # i18n-ok
        )
    else:
        header = (
            "你在陪读者读一篇学术论文，回答他边读边冒出来的问题。\n" + style  # i18n-ok
            + "区分“论文里写了什么”和“你的补充解释”，论文里没有的内容不要说成是论文说的。"  # i18n-ok
            "当前段落和选中文字只是提问的重点，不限制可参考的论文范围；跨章节问题应结合已提供的正文，依据不足时明确说明。"  # i18n-ok
            "行内公式只用 $TeX$，行间公式只用 $$TeX$$。"  # i18n-ok
            r"不要用 \(\) 或 \[\]，不要把公式放进反引号或代码块。"  # i18n-ok
            "行间公式的 $$ 单独占一行。公式内部可以换行，但不要在公式中插入空行；多行推导使用 aligned 环境。"  # i18n-ok
            "保留完整的上下标、括号和单位。提到本文有编号的图、表、公式、章节、附录、算法、代码清单时写成链接，和论文正文一样：[表 3](#tab:3)、[图 2](#fig:2)、式 [(5)](#eq:5)、第 [2.1](#sec:2.1) 节、[附录 C](#sec:C)、[算法 1](#alg:1)、[代码清单 3](#lst:3)；"  # i18n-ok
            "引用文献也和正文一样：编号式写 [13]，作者-年份式写 [Jimenez 等人（2024）](#cite:Jimenez-2024)，键照论文正文里的写。"  # i18n-ok
            "其他位置说“第 4 页那段”，不要写 [p4-5] 这类内部编号。只输出回答本身，不要客套，不要重复问题。"  # i18n-ok
        )
    parts = [header]
    focus = _context(ws, None, "", None, None)
    if focus:
        parts.append(focus)
    if context_scope == "selection" and has_focus:
        parts.append("本轮参考引用段落及相邻内容。其余正文未附入。只依据已提供或已核对的材料回答。")  # i18n-ok
    else:
        whole = _paper_context(ws, query="", current_page=None, ref_pages=None)
        if whole:
            parts.append(whole)
    if evidence:
        parts.append(evidence)
    return "\n\n".join(part for part in parts if part)


def _message_images(ws: Workspace, message: dict | None) -> list[Path]:
    if not isinstance(message, dict):
        return []
    names = message.get("images")
    if not isinstance(names, list):
        return []
    paths = []
    root = ws.root.resolve()
    for name in names:
        candidate = None
        if isinstance(name, Path):
            candidate = name
        elif isinstance(name, str):
            if Path(name).is_absolute():
                candidate = Path(name)
            elif name:
                candidate = ws.root / name
        if candidate is None:
            continue
        try:
            resolved = candidate.resolve()
        except OSError:
            continue
        if resolved.is_relative_to(root) and resolved.is_file() and resolved not in paths:
            paths.append(resolved)
    return paths


def _pdf_seed_pages(ws: Workspace) -> list[int]:
    paper = ws.load("paper") or {}
    if paper.get("blocks") and not _uses_extract(ws, paper):
        return []
    return pdf_context.paper_plan(ws, query="", current_page=None, ref_pages=None, budget=PAPER_BUDGET).get("pages", [])


def _openai_turn_plan(ws: Workspace, ask: str, seen_pages=None, *, incremental: bool = False) -> dict:
    paper = ws.load("paper") or {}
    if paper.get("blocks") and not _uses_extract(ws, paper):
        return {"text": "", "pages": []}
    base = set(_pdf_seed_pages(ws))
    seen = ({n for n in (_page_number(value) for value in (seen_pages or [])) if n is not None}
            if incremental else set())
    return pdf_context.followup_plan(
        ws, ask, None, None, base | seen, PAPER_BUDGET, FOLLOWUP_BUDGET, explicit_only=True,
    )


def openai_turn_pages(ws: Workspace, ask: str, seen_pages=None, *, incremental: bool = False) -> list[int]:
    """OpenAI 当前轮仅对用户显式点名的章节/页码追加未附入的确定性增量页面。"""
    return _openai_turn_plan(ws, ask, seen_pages, incremental=incremental).get("pages", [])


def _openai_current_text(ws: Workspace, current: dict, ask: str, anchor: str | None, quote: str,
                         refs: list[dict] | None, page: int | None, seen_pages=None, *,
                         incremental: bool = False, extra_pages: bool = True, context: str = "") -> str:
    parts = []
    if anchor or quote or refs:
        focus = _turn_context(ws, anchor, quote, refs, page, context)
        if focus:
            parts.append(focus)
    doc_context = documents.context([current]) if current.get("documents") else ""
    if doc_context:
        parts.append(doc_context)
    if ask and extra_pages:
        plan = _openai_turn_plan(ws, ask, seen_pages, incremental=incremental)
        if plan.get("text"):
            parts.append(plan["text"])
    want, colors = wants_marks(ask)
    if want:
        marks = _marks(ws, colors)
        if marks:
            parts.append(marks)
    if not parts:
        return ask
    return "\n\n".join(parts + ([ask] if ask else []))


def openai_messages(ws: Workspace, messages: list[dict], anchor: str | None = None, quote: str = "",
                    engine: str = "openai", refs: list[dict] | None = None,
                    answer_style: str = answer_styles.DEFAULT, context_scope: str = "paper",
                    evidence: str | None = None, custom_prompt: str = "", followup: bool = False,
                    page: int | None = None, seen_pages=None, context: str = "", *, incremental: bool = False) -> list[dict]:
    """构建标准 OpenAI 多轮 messages[]：稳定 system + 干净历史 user/assistant + 本轮 user。"""
    if context_scope not in ("paper", "selection"):
        raise ValueError("Invalid paper context scope")
    history = list(messages or [])
    current = history[-1] if history else {"role": "user", "content": ""}
    past = history[:-1]
    ask = str(current.get("content") or "")
    has_focus = bool(anchor or refs or quote)
    selection_only = context_scope == "selection" and has_focus
    out = [{"role": "system", "content": _openai_system_text(
        ws, answer_style, custom_prompt, evidence,
        context_scope=context_scope, has_focus=has_focus)}]
    kept = []
    for msg in past[-HISTORY:]:
        if not isinstance(msg, dict) or msg.get("role") not in ("user", "assistant"):
            continue
        content = str(msg.get("content") or "")
        if msg["role"] == "user" and msg.get("documents"):
            doc_context = documents.context([msg])
            if doc_context:
                content = (doc_context + "\n\n" + content) if content else doc_context
        item = {"role": msg["role"], "content": content}
        if msg["role"] == "user":
            imgs = _message_images(ws, msg)
            if imgs:
                item["images"] = imgs
        kept.append(item)
    # 过滤掉开头不成对的 assistant，保持标准 user/assistant 交替历史。
    while kept and kept[0]["role"] != "user":
        kept.pop(0)
    out.extend(kept)
    current_content = _openai_current_text(
        ws, current, ask, anchor, quote, refs, page, seen_pages,
        incremental=incremental, extra_pages=not selection_only, context=context,
    )
    current_item = {"role": "user", "content": current_content}
    current_images = _message_images(ws, current)
    if current_images:
        current_item["images"] = current_images
    out.append(current_item)
    return out


def prompt(ws: Workspace, messages: list[dict], anchor: str | None, quote: str, engine: str, refs: list[dict] | None = None,
           answer_style: str = answer_styles.DEFAULT, context_scope: str = "paper", evidence: str | None = None,
           custom_prompt: str = "", followup: bool = False, page: int | None = None, seen_pages=None,
           context: str = "") -> str:
    answer_style = answer_styles.parse(answer_style)
    history = messages[-HISTORY:]
    convo = "\n\n".join(("读者" if m["role"] == "user" else "你") + "：" + m["content"] for m in history[:-1])  # i18n-ok
    ask = history[-1]["content"] if history else ""
    paper = ws.load("paper") or {}
    meta = paper.get("meta") or {}
    web = _is_web(paper)
    unit = "段" if web else "页"
    blocks = paper.get("blocks") or []
    extract = _uses_extract(ws, paper)
    pdf_only = extract
    if followup:
        # 追问保持极简：不塞规则、不加语言提示（首轮系统指令已去掉“用英文回答”的矛盾，
        # 再叠一句提醒只会多花 token，还破坏“纯追问 = 读者现在问：…”的约定）。
        parts = []
        focus = _turn_context(ws, anchor, quote, refs, page, context)
        if focus:
            parts.append("本轮补充的引用上下文：\n" + focus)  # i18n-ok
        want, colors = wants_marks(ask)
        if want:
            marks = _marks(ws, colors)
            if marks:
                parts.append(marks)
        parts.append(f"读者现在问：{ask}")  # i18n-ok
        return "\n\n".join(parts)
    tool = ""
    if pdf_only:
        if engine in engines.CLI_ENGINES:
            pdf_pages = paper_text.load_pages(ws)
            first_n = min((item.n for item in pdf_pages), default=1)
            last_n = max((item.n for item in pdf_pages), default=_page_number(meta.get("page_count")) or 1)
            files = (f"extract/page-{first_n:03d}.txt" if first_n == last_n
                     else f"extract/page-{first_n:03d}.txt … extract/page-{last_n:03d}.txt")
            if engine == "opencode":
                if web:
                    tool = (f"优先直接依据下面已提供的网页正文和大纲回答；需要核对公式、表格或章节细节时，先用大纲定位段落，"
                            f"再用 Read 读取当前目录的 {files} 对应的分段文件，或用 Grep 在 extract/page-*.txt 中精准检索；不要整本读取所有段落。"
                            "不要读取 extract 下的 *.chars.json；不要使用 shell、bash 或任何命令，不要写文件或修改文件。\n")  # i18n-ok
                else:
                    tool = (f"优先直接依据下面已提供的论文正文和大纲回答；需要核对公式、表格或章节细节时，先用大纲定位页码，"
                            f"再用 Read 读取当前目录的 {files} 对应的单页文件，或用 Grep 在 extract/page-*.txt 中精准检索；不要整本读取所有页面。"
                            "不要读取 extract 下的 *.chars.json；不要使用 shell、bash 或任何命令，不要写文件或修改文件。\n")  # i18n-ok
            elif engine == "claude":
                if web:
                    tool = (f"需要看原文细节时，先依据下面提供的大纲定位段落，再用 Read 工具读取当前目录的 {files}"
                            "（每段一个文件，路径格式 extract/page-NNN.txt）或按段用 Grep 精准检索；不要整本读取所有段落。"
                            "不要读取 extract 下的 *.chars.json；不要使用 shell、bash 或任何命令，不要写文件或修改文件。\n")  # i18n-ok
                else:
                    tool = (f"需要看原文细节时，先依据下面提供的大纲定位页码，再用 Read 工具读取当前目录的 {files}"
                            "（每页一个文件，路径格式 extract/page-NNN.txt）或按页用 Grep 精准检索；不要整本读取所有页面。"
                            "不要读取 extract 下的 *.chars.json；不要使用 shell、bash 或任何命令，不要写文件或修改文件。\n")  # i18n-ok
            else:
                if web:
                    tool = (f"需要看全文或节选中省略的内容时，先用大纲定位段落，再用 Read 读取当前目录的 {files}"
                            "（每段一个文件，路径格式 extract/page-NNN.txt），或用 Grep 精准检索；不要读取 extract 下的 *.chars.json，"
                            "不要使用 shell、bash 或任何命令，不要写文件或修改文件。\n")  # i18n-ok
                else:
                    tool = (f"需要看全文或节选中省略的内容时，先用大纲定位页码，再用 Read 读取当前目录的 {files}"
                            "（每页一个文件，路径格式 extract/page-NNN.txt），或用 Grep 精准检索；不要读取 extract 下的 *.chars.json，"
                            "不要使用 shell、bash 或任何命令，不要写文件或修改文件。\n")  # i18n-ok
    else:
        if engine == "claude":
            if web:
                tool = "需要看全文时，用 Read 工具读当前目录的 paper.json（blocks 里是网页正文原文和译文）；读者的全部标记在 reader.json 的 notes 里。\n"  # i18n-ok
            else:
                tool = "需要看全文时，用 Read 工具读当前目录的 paper.json（blocks 里是译文和原文）；读者的全部标记在 reader.json 的 notes 里。\n"  # i18n-ok
        if engine == "opencode":
            if web:
                tool = ("优先直接依据下面已提供的网页正文回答；只有当正文出现“节选省略”且确实需要核对具体公式、表格或细节时，"
                        "才用 Grep 在 paper.json 中精准检索相关片段。不要整本 Read paper.json，不要使用 shell、bash 或任何命令，不要写文件。\n")  # i18n-ok
            else:
                tool = ("优先直接依据下面已提供的论文正文回答；只有当正文出现“节选省略”且确实需要核对具体公式、表格或细节时，"
                        "才用 Grep 在 paper.json 中精准检索相关片段。不要整本 Read paper.json，不要使用 shell、bash 或任何命令，不要写文件。\n")  # i18n-ok
        elif engine in engines.CLI_ENGINES and engine != "claude":
            if web:
                tool = "需要看全文或节选中省略的内容时，可以只读当前目录的 paper.json（blocks 里是网页正文原文和译文）；读者的全部标记在 reader.json 的 notes 里。\n"  # i18n-ok
            else:
                tool = "需要看全文或节选中省略的内容时，可以只读当前目录的 paper.json（blocks 里是译文和原文）；读者的全部标记在 reader.json 的 notes 里。\n"  # i18n-ok
    if custom_prompt:
        style = "本次按读者设定的回答要求作答：\n" + custom_prompt + "\n\n"  # i18n-ok
    else:
        # 只传读者这句提问，绝不传 quote/refs：引用的英文原文不参与语言判断。
        style = answer_styles.builtin_prompt(answer_style, meta if answer_style == answer_styles.DEFAULT else None,
                                             question=ask)
    if evidence is not None:
        focus = _context(ws, anchor, quote, refs, page, context) if (anchor or refs or quote) else ""
        return "\n\n".join(filter(None, (style, evidence, focus, convo, ask)))
    if context_scope not in ("paper", "selection"):
        raise ValueError("Invalid paper context scope")
    want, colors = wants_marks(ask)
    marks = _marks(ws, colors) if want else _marks_summary(ws)
    focused = context_scope == "selection" and (anchor or refs or quote)
    whole = ("本轮参考引用段落及相邻内容。其余正文未附入。只依据已提供或已核对的材料回答。" if focused
             else _paper_context(ws, query=ask, current_page=page, ref_pages=_ref_pages(refs)))  # i18n-ok
    if web:
        role = (
            "你在陪读者阅读一篇网页文章，回答他阅读时冒出来的问题。\n" + style  # i18n-ok
            + "区分“网页里写了什么”和“你的补充解释”，网页里没有的内容不要说成是网页说的。"  # i18n-ok
            "当前选中文字只是提问的重点，不限制可参考的网页内容范围；跨部分问题应结合已提供的正文，依据不足时明确说明。"  # i18n-ok
            "行内公式只用 $TeX$，行间公式只用 $$TeX$$。"  # i18n-ok
            r"不要用 \(\) 或 \[\]，不要把公式放进反引号或代码块。"  # i18n-ok
            "行间公式的 $$ 单独占一行。公式内部可以换行，但不要在公式中插入空行；多行推导使用 aligned 环境。"  # i18n-ok
            "保留完整的上下标、括号和单位。提到本文有编号的图、表、公式、章节、附录、算法、代码清单时写成链接，和网页正文一样：[表 3](#tab:3)、[图 2](#fig:2)、式 [(5)](#eq:5)、第 [2.1](#sec:2.1) 节、[附录 C](#sec:C)、[算法 1](#alg:1)、[代码清单 3](#lst:3)；"  # i18n-ok
            "引用文献也和正文一样：编号式写 [13]，作者-年份式写 [Jimenez 等人（2024）](#cite:Jimenez-2024)，键照网页正文里的写。"  # i18n-ok
            "其他位置说“第 4 段那段”，不要写 [p4-5] 这类内部编号。只输出回答本身，不要客套，不要重复问题。\n" + tool + "\n"  # i18n-ok
        )
    else:
        role = (
            "你在陪读者读一篇学术论文，回答他边读边冒出来的问题。\n" + style  # i18n-ok
            + "区分“论文里写了什么”和“你的补充解释”，论文里没有的内容不要说成是论文说的。"  # i18n-ok
            "当前段落和选中文字只是提问的重点，不限制可参考的论文范围；跨章节问题应结合已提供的正文，依据不足时明确说明。"  # i18n-ok
            "行内公式只用 $TeX$，行间公式只用 $$TeX$$。"  # i18n-ok
            r"不要用 \(\) 或 \[\]，不要把公式放进反引号或代码块。"  # i18n-ok
            "行间公式的 $$ 单独占一行。公式内部可以换行，但不要在公式中插入空行；多行推导使用 aligned 环境。"  # i18n-ok
            "保留完整的上下标、括号和单位。提到本文有编号的图、表、公式、章节、附录、算法、代码清单时写成链接，和论文正文一样：[表 3](#tab:3)、[图 2](#fig:2)、式 [(5)](#eq:5)、第 [2.1](#sec:2.1) 节、[附录 C](#sec:C)、[算法 1](#alg:1)、[代码清单 3](#lst:3)；"  # i18n-ok
            "引用文献也和正文一样：编号式写 [13]，作者-年份式写 [Jimenez 等人（2024）](#cite:Jimenez-2024)，键照论文正文里的写。"  # i18n-ok
            "其他位置说“第 4 页那段”，不要写 [p4-5] 这类内部编号。只输出回答本身，不要客套，不要重复问题。\n" + tool + "\n"  # i18n-ok
        )
    return (role
            + _context(ws, anchor, quote, refs, page, context)
            + ("\n\n" + whole if whole else "")
            + ("\n\n" + marks if marks else "")
            + (f"\n\n之前的对话：\n{convo}" if convo else "")  # i18n-ok
            + f"\n\n读者现在问：{ask}")  # i18n-ok


# ---------- 流式输出 ----------
def receive_images(ws: Workspace, images, ecfg: dict) -> list[str]:
    """Validate clipboard images before persisting PNGs under this paper only."""
    if images is None:
        return []
    if not isinstance(images, list) or len(images) > 4:
        raise ValueError(tr("每次最多粘贴 4 张图片"))
    if images and ecfg.get("engine") != "openai" and engines.image_mode(ecfg) == "text":
        raise ValueError(tr("当前模型未启用看图，请选择支持图片的模型"))
    from PIL import Image
    prepared, total = [], 0
    for data in images:
        if not isinstance(data, str) or len(data) > 12 * 1024 * 1024:
            raise ValueError(tr("图片过大，单张最多 8 MB"))
        match = re.fullmatch(r"data:image/(?:png|jpeg|webp);base64,([A-Za-z0-9+/=]+)", data)
        if not match:
            raise ValueError(tr("仅支持 PNG、JPEG 或 WebP 图片"))
        raw = base64.b64decode(match[1], validate=True)
        total += len(raw)
        if len(raw) > 8 * 1024 * 1024 or total > 20 * 1024 * 1024:
            raise ValueError(tr("单张图片最多 8 MB，合计最多 20 MB"))
        try:
            with Image.open(io.BytesIO(raw)) as image:
                if image.format not in ("PNG", "JPEG", "WEBP") or image.width * image.height > 16000000:
                    raise ValueError(tr("图片格式不支持或尺寸过大"))
                image.load()
                out = io.BytesIO()
                image.convert("RGBA" if "A" in image.getbands() else "RGB").save(out, "PNG")
                if out.tell() > 8 * 1024 * 1024 or sum(map(len, prepared)) + out.tell() > 20 * 1024 * 1024:
                    raise ValueError(tr("图片转存后过大，请缩小图片后重新粘贴"))
                prepared.append(out.getvalue())
        except (OSError, Image.DecompressionBombError) as error:
            raise ValueError(tr("图片无法读取，请重新复制后粘贴")) from error
    names = []
    if prepared:
        folder = ws.root / "chat-media"
        folder.mkdir(exist_ok=True)
        if not folder.resolve().is_relative_to(ws.root.resolve()):
            raise ValueError(tr("图片目录无效"))
        for raw in prepared:
            name = "chat-media/" + uuid4().hex + ".png"
            with (ws.root / name).open("xb") as file:
                file.write(raw)
            names.append(name)
    return names


def image_paths(ws: Workspace, messages: list[dict]) -> list[Path]:
    paths = []
    for message in messages[-HISTORY:]:
        for name in message.get("images", []) if isinstance(message.get("images", []), list) else []:
            if isinstance(name, str) and re.fullmatch(r"chat-media/[0-9a-f]{32}\.png", name):
                path = (ws.root / name).resolve()
                if path.is_relative_to(ws.root.resolve()) and path.is_file() and path not in paths:
                    paths.append(path)
    return paths[-4:]


def stream(ecfg: dict, text: str, cwd: Path, cancel: threading.Event, on_model=None, meter=None, images: list[Path] | None = None, *, library_scope=False,
           messages: list[dict] | None = None, previous_response_id: str | None = None,
           store: bool | None = None, on_response=None,
           fallback_messages: list[dict] | None = None) -> Iterator[str]:
    """on_model(实际模型名)：Claude Code 开头会报它实际用的模型。meter：传了就记下这次回答的 token 用量。"""
    e = ecfg.get("engine")
    bad = netcheck.problem(ecfg)
    if bad:
        raise engines.EngineError(bad)
    images = images or []

    def append_fresh(extra: str):
        engine_cfg = ecfg.get(e)
        if isinstance(engine_cfg, dict) and engine_cfg.get("_fresh_prompt"):
            engine_cfg["_fresh_prompt"] = str(engine_cfg["_fresh_prompt"]) + extra

    if images and e == "openai":
        ecfg["openai"]["vision"] = True  # Explicit attachments enable multimodal payloads for this request only.
    if images and engines.image_mode(ecfg) == "text":
        raise engines.EngineError(tr("当前模型未启用看图，请选择支持图片的模型"))
    if images and engines.image_mode(ecfg) == "claude":
        image_note = "\n\n读者附上的图片，请用读图工具查看这些本地文件：\n" + "\n".join(str(path) for path in images)  # i18n-ok
        text += image_note
        append_fresh(image_note)
    agent_mode = bool(ecfg.get("_agent_mode"))
    if agent_mode:
        from ..agent import tools as agent_tools
        text += agent_tools.AUTORESEARCH_PROMPT
        append_fresh(agent_tools.AUTORESEARCH_PROMPT)
    try:
        if library_scope and e != "openai" and not agent_mode:
            ecfg[e]["lean"] = True
            if e == "opencode":
                yield from opencode_cli.stream(ecfg["opencode"], text, cwd, images, cancel, meter)
            else:
                yield engines.run(ecfg, text, cwd, images, cancel, meter)
            return
        if e in engines.CLI_ENGINES and not ecfg.get("_research_write"):
            research_prompt = chat_tools.CODEX_RESEARCH_PROMPT if e == "codex" else chat_tools.RESEARCH_PROMPT
            text += research_prompt
            append_fresh(research_prompt)
        if e == "claude":
            yield from _stream_claude(ecfg["claude"], text, cwd, cancel, on_model, meter)
        elif e == "openai":
            openai_options = ecfg["openai"]
            active_messages = messages if messages is not None else openai_options.get("_messages")
            agent_tool_specs = openai_options.get("_agent_tools")
            tool_executor = openai_options.get("_tool_executor")
            if active_messages is not None:
                if any(isinstance(m, dict) and m.get("images") for m in active_messages):
                    openai_options["vision"] = True
                api_options = {k: v for k, v in openai_options.items() if not k.startswith("_")}
                if agent_mode and agent_tool_specs and callable(tool_executor):
                    from ..agent import tools as agent_tools
                    augmented = [dict(m) for m in active_messages]
                    if augmented and augmented[0].get("role") == "system":
                        augmented[0]["content"] = str(augmented[0].get("content") or "") + agent_tools.AUTORESEARCH_PROMPT
                    else:
                        augmented.insert(0, {"role": "system", "content": agent_tools.AUTORESEARCH_PROMPT.strip()})
                    yield from openai_api.stream_with_tools(api_options, augmented, agent_tool_specs, tool_executor, cancel, meter)
                    return
                active_previous = (previous_response_id if previous_response_id is not None
                                   else openai_options.get("_previous_response_id"))
                active_store = store if store is not None else openai_options.get("_store_responses")
                active_callback = on_response if on_response is not None else openai_options.get("_on_response")
                active_fallback = (fallback_messages if fallback_messages is not None
                                   else openai_options.get("_fallback_messages"))
                yield from openai_api.stream(api_options, "", cancel, meter, images=None,
                                             messages=active_messages,
                                             previous_response_id=active_previous, store=active_store,
                                             on_response=active_callback,
                                             fallback_messages=active_fallback)
            else:
                api_options = {k: v for k, v in openai_options.items() if not k.startswith("_")}
                if agent_mode and agent_tool_specs and callable(tool_executor):
                    yield from openai_api.stream_with_tools(
                        api_options, [{"role": "user", "content": text}], agent_tool_specs, tool_executor, cancel, meter
                    )
                    return
                yield from openai_api.stream(api_options, text, cancel, meter, images=images)
        elif e == "opencode":
            options = chat_tools.for_chat(ecfg)
            yield from opencode_cli.stream(options["opencode"], text, cwd, images, cancel, meter)
        else:  # codex 没有逐字输出，整段给；不拉起用户的 MCP 和用不到的功能（见 codex_lean）
            options = chat_tools.for_chat(ecfg)
            if e in engines.agent_cli.ENGINES and on_model:
                options[e]["_report_model"] = on_model
            yield engines.run(options, text, cwd, images, cancel, meter)
    except engines.EngineError as err:
        raise engines.EngineError(netcheck.explain(ecfg, str(err))) from None


def _stream_claude(c: dict, text: str, cwd: Path, cancel, on_model=None, meter=None) -> Iterator[str]:
    """问答可读取、搜索论文和网页；单论文会话用稳定 UUID 持久化并隔离 cwd。"""
    exe = engines.claude_path(c)
    if not exe:
        raise engines.EngineError(tr("找不到 Claude Code 命令（先装好并登录 Claude Code）"))
    work_cwd = ensure_chat_workdir(c, Path(cwd), "claude", always=True)
    session = str(c.get("_session") or "")
    fresh_session = bool(c.get("_fresh_session"))
    sink = c.get("_session_sink")
    fresh_prompt = str(c.get("_fresh_prompt") or text)

    def remember_session(value):
        if not isinstance(value, str) or not value.strip():
            return
        value = value.strip()
        if isinstance(sink, list) and (not sink or sink[-1] != value):
            sink.append(value)

    if fresh_session and not session:
        session = engines.new_claude_session_id()
        remember_session(session)

    mcp = c.get("_mcp") if isinstance(c.get("_mcp"), dict) and c.get("_mcp", {}).get("url") else None
    mcp_file = None
    if mcp:
        mcp_file = work_cwd / ".noetis-mcp.json"
        mcp_payload = {"mcpServers": {"noetis-research": {
            "type": "http",
            "url": str(mcp["url"]),
            "headers": {str(k): str(v) for k, v in (mcp.get("headers") or {}).items()},
        }}}
        mcp_file.write_text(json.dumps(mcp_payload, ensure_ascii=False), encoding="utf-8")

    def build_args(*, stateless: bool = False, session_id: str = "", is_fresh: bool = False) -> list[str]:
        research_write = bool(c.get("_research_write"))
        base_tools = (chat_tools.READ_TOOLS + ",Edit,Write,Bash") if research_write else chat_tools.READ_TOOLS
        denied = "Agent,Task" if research_write else chat_tools.DENIED_TOOLS
        allowed = base_tools + (",mcp__noetis-research__*" if mcp_file else "")
        args = [exe, "-p", "--output-format", "stream-json", "--verbose", "--include-partial-messages",
                "--allowedTools", allowed, "--disallowedTools", denied,
                "--strict-mcp-config", "--disable-slash-commands"]
        if mcp_file:
            args += ["--mcp-config", str(mcp_file)]
        if stateless or not session_id:
            args += ["--no-session-persistence"]
        elif is_fresh:
            args += ["--session-id", session_id]
        else:
            args += ["--resume", session_id]
        if c.get("model"):
            args += ["--model", c["model"]]
        if c.get("reasoning_effort"):
            args += ["--effort", c["reasoning_effort"]]
        return args

    def attempt(active_text: str, args: list[str], *, with_tools: bool = True, remember: bool = True):
        """Yield pieces; retain whether any visible text was emitted before an error."""
        nonlocal_emitted[0] = False
        on_session = remember_session if remember else None
        try:
            research_write = bool(c.get("_research_write"))
            base_tools = (chat_tools.READ_TOOLS + ",Edit,Write,Bash") if research_write else chat_tools.READ_TOOLS
            source_args = args + ["--tools", base_tools] if with_tools else args
            for piece in _stream_once(source_args, active_text, work_cwd, cancel, on_model, meter, on_session):
                if piece:
                    nonlocal_emitted[0] = True
                yield piece
        except engines.EngineError as e:
            if with_tools and not nonlocal_emitted[0] and engines.option_unknown(e) and "--tools" in str(e):
                log.warning("Claude Code 不认 --tools，照旧调用：%s", str(e)[-300:])
                for piece in _stream_once(args, active_text, work_cwd, cancel, on_model, meter, on_session):
                    if piece:
                        nonlocal_emitted[0] = True
                    yield piece
                return
            raise

    nonlocal_emitted = [False]
    stateless = not session
    try:
        yield from attempt(text, build_args(stateless=stateless, session_id=session, is_fresh=fresh_session))
        return
    except engines.EngineError as e:
        if nonlocal_emitted[0]:
            raise
        message = str(e)
        low = message.lower()
        unknown_option = (engines.option_unknown(e) or "unknown option" in low or "unrecognized" in low
                          or "invalid option" in low or "no such option" in low)
        # 旧版 Claude CLI 不认 --session-id / --resume：降级成无状态 --no-session-persistence 重试一次。
        if session and not stateless and ("--session-id" in message or "--resume" in message) and unknown_option:
            log.warning("Claude Code 不认会话参数，降级为无状态：%s", message[-300:])
            if isinstance(sink, list):
                sink.append(None)
            nonlocal_emitted[0] = False
            yield from attempt(fresh_prompt, build_args(stateless=True), with_tools=True, remember=False)
            return
        # 会话不存在/过期：生成新 UUID，用 --session-id + _fresh_prompt 重试一次，并写回 sink。
        if session and not fresh_session and any(token in low for token in (
            "session", "conversation", "resume", "not found", "no such", "does not exist", "expired", "invalid",
        )) and "--tools" not in low:
            new_session = engines.new_claude_session_id()
            log.warning("Claude Code 会话失效，自动重建：%s", message[-300:])
            session = new_session
            fresh_session = True
            remember_session(new_session)
            nonlocal_emitted[0] = False
            yield from attempt(fresh_prompt, build_args(session_id=new_session, is_fresh=True), with_tools=True)
            return
        raise
    finally:
        if mcp_file:
            mcp_file.unlink(missing_ok=True)


def _stream_once(args: list[str], text: str, cwd: Path, cancel, on_model=None, meter=None, on_session=None) -> Iterator[str]:
    proc = engines._popen(args, cwd)
    proc.stdin.write(text)
    proc.stdin.close()
    done = threading.Event()

    def kill_on_cancel():
        while not done.wait(0.2):
            if cancel.is_set():
                if proc.poll() is None:
                    proc.kill()
                return

    threading.Thread(target=kill_on_cancel, daemon=True).start()
    got = False
    rate = None
    try:
        for line in proc.stdout:
            if cancel.is_set():
                raise engines.Cancelled()
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            if ev.get("session_id") and on_session:
                on_session(str(ev["session_id"]))
            if ev.get("type") == "system" and ev.get("subtype") == "init" and ev.get("model") and on_model:
                on_model(ev["model"])
            if ev.get("type") == "stream_event":
                d = (ev.get("event") or {}).get("delta") or {}
                if d.get("type") == "text_delta" and d.get("text"):
                    got = True
                    yield d["text"]
            elif ev.get("type") == "rate_limit_event":
                rate = ev
            elif ev.get("type") == "result":
                if meter is not None:
                    meter.add(**usage.from_claude(ev, rate))
                if ev.get("is_error"):
                    raise engines.EngineError(tr("Claude Code 出错：{detail}", detail=str(ev.get("result") or ev.get("subtype"))))
                if not got and ev.get("result"):
                    yield ev["result"]
                return
        err = proc.stderr.read()[-400:]
        if not got:
            raise engines.EngineError(err or tr("Claude Code 没有输出"))
    finally:
        if proc.poll() is None:
            proc.kill()
        done.set()  # 让 kill_on_cancel 线程退出

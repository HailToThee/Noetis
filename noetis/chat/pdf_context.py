"""PDF-only 上下文预算规划：短文全页、长文大纲+命中页+补充页，以及追问增量。"""
from __future__ import annotations

import re

from . import paper_text


def _page_number(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    text = str(value or "").strip()
    return int(text) if text.isdigit() else None


def _format_ranges(numbers) -> str:
    nums = sorted({int(n) for n in numbers})
    if not nums:
        return ""
    parts = []
    first = prev = nums[0]
    for n in nums[1:]:
        if n == prev + 1:
            prev = n
            continue
        parts.append(str(first) if first == prev else f"{first}-{prev}")
        first = prev = n
    parts.append(str(first) if first == prev else f"{first}-{prev}")
    return "、".join(parts)


def _page_phrase(numbers, unit: str = "页") -> str:
    text = _format_ranges(numbers)
    return f"第 {text} {unit}" if text else "无"


def _source_info(ws) -> tuple[bool, str]:
    meta = (ws.load("paper") or {}).get("meta") or {}
    web = meta.get("source_type") == "web"
    return web, ("段" if web else "页")


def _pdf_path_hint(pages) -> str:
    nums = [page.n for page in pages]
    if not nums:
        return "extract/page-NNN.txt"
    first, last = min(nums), max(nums)
    if first == last:
        return f"extract/page-{first:03d}.txt"
    return f"extract/page-{first:03d}.txt … extract/page-{last:03d}.txt"


def _clip_pdf_page(text: str, room: int, label: str = "本页节选") -> str:
    if room <= 0:
        return ""
    marker = f"\n…（{label}）…\n"  # i18n-ok
    if room <= len(marker) + 20:
        return text[:room]
    body = room - len(marker)
    head = (body + 1) // 2
    tail = body - head
    return text[:head] + marker + (text[-tail:] if tail > 0 else "")


def _add_pdf_chunks(chunks, order, page_by_n, numbers, remaining, *, allow_clip=True, unit: str = "页"):
    clipped = False
    label = "本段节选" if unit == "段" else "本页节选"
    for number in numbers:
        page = page_by_n.get(number)
        if page is None or number in order:
            continue
        prefix = f"[第 {number} {unit}]\n"
        chunk = prefix + page.text
        sep = 2 if chunks else 0
        if len(chunk) + sep <= remaining:
            chunks.append(chunk)
            order.append(number)
            remaining -= len(chunk) + sep
            continue
        room = remaining - sep - len(prefix)
        if allow_clip and room > 220:
            piece = _clip_pdf_page(page.text, room, label)
            if piece:
                chunks.append(prefix + piece)
                order.append(number)
                clipped = True
                remaining = 0
        break
    return remaining, clipped


def _filling_pages(pages) -> list[int]:
    """长文预算有余量时，依次补导言、方法、结论的页面。"""
    sections = paper_text.document_sections(pages)
    intro, method, conclusion = [], [], []
    refs_start = None
    for section in sections:
        title = (section.get("title") or "").lower()
        kind = section.get("kind")
        if kind == "named" and section.get("num") == "references":
            if refs_start is None and section.get("pages"):
                refs_start = min(section["pages"])
            continue
        numbers = list(section.get("pages") or [])
        if (kind == "section" and section.get("num") == "1") or re.search(r"\b(introduction|intro)\b", title):
            intro.extend(numbers)
        if re.search(r"method|approach|methodology|framework|architecture|formulation|algorithm|model|preliminar|background|related work", title):
            method.extend(numbers)
        if re.search(r"conclusion|discussion|limitation|summary|future work", title):
            conclusion.extend(numbers)
    valid = [page.n for page in pages]
    if not intro:
        intro = valid[:1]
    if not conclusion:
        if refs_start is not None:
            before = [n for n in valid if n < refs_start]
            conclusion = before[-1:] or valid[-1:]
        else:
            conclusion = valid[-1:]

    def unique(items):
        return list(dict.fromkeys(n for n in items if n in valid))

    queues = [unique(intro), unique(method), unique(conclusion)]
    out = []
    while any(queues):
        for queue in queues:
            while queue:
                number = queue.pop(0)
                if number not in out:
                    out.append(number)
                break
    return out


def paper_plan(ws, query: str = "", current_page=None, ref_pages=None, budget: int = 30000) -> dict:
    pages = paper_text.load_pages(ws)
    if not pages:
        return {"text": "", "pages": [], "completion": ""}
    web, unit = _source_info(ws)
    total_text = sum(len(page.text) for page in pages)
    hint = _pdf_path_hint(pages)
    all_numbers = [page.n for page in pages]
    if total_text <= budget:
        body = "\n\n".join(f"[第 {page.n} {unit}]\n{page.text}" for page in pages)
        if web:
            header = (f"当前已导入的网页正文（网页正文全文，共 {len(pages)} 段；已附入全部段落；未附入段落：无；"
                      f"段落文件：{hint}，路径格式 extract/page-NNN.txt）")
        else:
            header = (f"当前已导入的正文（PDF 原文全文，共 {len(pages)} 页；已附入全部页面；未附入页面：无；"
                      f"页面文件：{hint}，路径格式 extract/page-NNN.txt）")
        return {"text": header + "：\n\n" + body, "pages": all_numbers, "completion": ""}
    outline = paper_text.build_page_outline(pages)
    if web:
        outline_block = "网页按段大纲（章节标题与图题注）：\n" + (outline or "（未能识别章节标题）")  # i18n-ok
    else:
        outline_block = "论文按页大纲（章节标题与图表题注）：\n" + (outline or "（未能识别章节标题）")  # i18n-ok
    if len(outline_block) > budget:
        outline_block = _clip_pdf_page(outline_block, budget, "本段节选" if web else "本页节选")
    remaining = budget - len(outline_block)
    page_by_n = {page.n: page for page in pages}
    included: list[int] = []
    partial: list[int] = []
    hit_numbers = paper_text.relevant_pages(pages, query, current_page, ref_pages)
    hit_chunks: list[str] = []
    hit_header = ("命中段落全文：\n" if web else "命中页面全文：\n")  # i18n-ok
    if hit_numbers:
        section_cost = 2 + len(hit_header)
        if remaining - section_cost > 220:
            remaining -= section_cost
            remaining, clipped = _add_pdf_chunks(hit_chunks, included, page_by_n, hit_numbers, remaining, unit=unit)
            if clipped:
                # 只有最后一页可能是节选：included 最后加入的那一页。
                partial = [included[-1]]
            if not hit_chunks:
                remaining += section_cost
        # 若预算被大纲完全占满，仍保留大纲本身。
    filler_chunks: list[str] = []
    filler_header = ("补充段落全文（导言/方法/结论）：\n" if web else "补充页面全文（导言/方法/结论）：\n")  # i18n-ok
    if remaining > 100:
        candidates = [n for n in _filling_pages(pages) if n not in included]
        if candidates:
            section_cost = 2 + len(filler_header)
            if remaining - section_cost > 80:
                remaining -= section_cost
                for number in candidates:
                    if number in included:
                        continue
                    chunk = f"[第 {number} {unit}]\n{page_by_n[number].text}"
                    sep = 2 if filler_chunks else 0
                    if len(chunk) + sep <= remaining:
                        filler_chunks.append(chunk)
                        included.append(number)
                        remaining -= len(chunk) + sep
                if not filler_chunks:
                    remaining += section_cost
    body_parts = [outline_block]
    if hit_chunks:
        body_parts.append(hit_header + "\n\n".join(hit_chunks))
    if filler_chunks:
        body_parts.append(filler_header + "\n\n".join(filler_chunks))
    body = "\n\n".join(body_parts)
    included_sorted = sorted(set(included))
    remaining_pages = [number for number in all_numbers if number not in included_sorted]
    if web:
        label = (f"网页正文较长（共 {len(pages)} 段，正文 {total_text} 字，超过上下文预算）。"
                 f"已附入段落：{_page_phrase(included_sorted, unit)}；未附入段落：{_page_phrase(remaining_pages, unit)}。")
        if partial:
            label += f"其中{_page_phrase(partial, unit)}为节选。"  # i18n-ok
        label += (f"可用 Read/Grep 查看当前目录的 {hint}（每段一个文件，路径格式 extract/page-NNN.txt）；"
                  "未附入段落和省略部分不能视为已读。")
    else:
        label = (f"PDF 原文较长（共 {len(pages)} 页，正文 {total_text} 字，超过上下文预算）。"
                 f"已附入页面：{_page_phrase(included_sorted, unit)}；未附入页面：{_page_phrase(remaining_pages, unit)}。")
        if partial:
            label += f"其中{_page_phrase(partial, unit)}为节选。"  # i18n-ok
        label += (f"可用 Read/Grep 查看当前目录的 {hint}（每页一个文件，路径格式 extract/page-NNN.txt）；"
                  "未附入页面和省略部分不能视为已读。")
    full_pages = [n for n in included_sorted if n not in partial]
    return {"text": label + "：\n\n" + body, "pages": full_pages, "completion": ""}


def followup_plan(ws, query: str = "", current_page=None, ref_pages=None, seen_pages=None,
                  paper_budget: int = 30000, followup_budget: int = 12000, *, explicit_only: bool = True) -> dict:
    pages = paper_text.load_pages(ws)
    if not pages:
        return {"text": "", "pages": []}
    web, unit = _source_info(ws)
    if sum(len(page.text) for page in pages) <= paper_budget:
        # 短文第一次提问已附全部页面，追问不再重复。
        return {"text": "", "pages": []}
    if seen_pages is None:
        hits = paper_text.relevant_pages(pages, query, None, None, explicit_only=explicit_only)
    else:
        seen = {n for n in (_page_number(value) for value in seen_pages) if n is not None}
        hits = [n for n in paper_text.relevant_pages(pages, query, current_page, ref_pages, explicit_only=explicit_only)
                if n not in seen]
    page_by_n = {page.n: page for page in pages}
    order: list[int] = []
    chunks: list[str] = []
    budget = min(paper_budget, followup_budget)
    header = ("本轮新命中的网页段落原文（此前未附入）：\n" if web
              else "本轮新命中的页面原文（此前未附入）：\n")  # i18n-ok
    remaining = budget - len(header)
    clipped = False
    if hits:
        remaining, clipped = _add_pdf_chunks(chunks, order, page_by_n, hits, remaining, unit=unit)
    if not chunks:
        return {"text": "", "pages": []}
    full_order = order[:-1] if clipped and order else order
    return {"text": header + "\n\n".join(chunks), "pages": sorted(full_order)}

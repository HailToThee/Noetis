"""PDF-only 原文：按页读取 extract/page-*.txt，生成大纲、定位相关页和引用附近的原文。

只做文字层面的整理，不翻译、不调用模型；extract 缺失时静默返回空结果。
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re


_COMPOUND_LEFT = {
    "self", "well", "cross", "state", "multi", "non", "pre", "post", "sub", "anti", "co",
    "inter", "intra", "high", "low", "real", "time", "long", "short", "open", "closed",
    "end", "two", "three", "one", "first", "second", "third", "human", "robot", "task",
    "data", "model", "test", "train", "left", "right", "top", "bottom", "in", "out",
    "on", "off", "up", "down", "over", "under", "semi", "auto", "bio", "geo", "micro",
    "macro", "tele", "meta", "hyper", "ultra", "zero", "full", "half", "part", "all", "no",
}


@dataclass(frozen=True)
class Page:
    n: int
    text: str


def clean_text(text: str) -> str:
    """清理 PDF 提取文字：统一换行、去掉控制字符、拼回行尾断词。"""
    text = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    text = text.replace("\u00ad", "")
    # PDF 提取偶尔会把无对应 Unicode 的字形输出成控制字符（如 RoboDemo 里的 \x02），
    # 它们不是空白，直接去掉可避免把单词从中间断开。
    text = "".join(ch for ch in text if ch in "\n\t" or ord(ch) >= 32)
    # 行尾连字符断词：两端都是纯字母片段时去掉连字符和换行，拼回单词。
    # 常见的复合词前缀（well-known、self-attention 等）保留连字符；
    # 普通行内连字符、x - y、- 列表项和公式里的连字符不受影响。
    def join_break(match):
        left, right = match.group(1), match.group(2)
        return left + ("-" if left.lower() in _COMPOUND_LEFT else "") + right

    text = re.sub(
        r"(?<![A-Za-z0-9_-])([A-Za-z]{2,})-[ \t]*\n[ \t]*([a-z]{2,})(?![A-Za-z0-9_])",
        join_break,
        text,
    )
    # 其他位于字母之间的行尾连字符（如 state-of-\nthe-art）去掉换行、保留连字符。
    text = re.sub(r"(?<=[A-Za-z])-[ \t]*\n[ \t]*(?=[a-z])", "-", text)
    return text


def load_pages(source) -> list[Page]:
    """读取 ws.root/extract/page-*.txt，按页码排序；缺失或不可读时返回空列表。"""
    if isinstance(source, (str, Path)):
        root = Path(source)
    else:
        root = Path(source.root)
    extract = root / "extract"
    try:
        paths = list(extract.glob("page-*.txt"))
    except OSError:
        return []
    pages: list[Page] = []
    for path in paths:
        match = re.fullmatch(r"page-(\d+)\.txt", path.name)
        if not match or not path.is_file():
            continue
        try:
            raw = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        pages.append(Page(int(match.group(1)), clean_text(raw)))
    return sorted(pages, key=lambda page: page.n)


def _coerce_pages(pages) -> list[Page]:
    if pages is None:
        return []
    if isinstance(pages, dict):
        if ("text" in pages or "content" in pages) and ("n" in pages or "page" in pages):
            items = [pages]
        else:
            items = [{"n": key, "text": value} for key, value in pages.items()]
    else:
        items = list(pages)
    result = []
    for item in items:
        if isinstance(item, Page):
            result.append(item)
            continue
        if isinstance(item, dict):
            n = item.get("n", item.get("page", item.get("number")))
            text = item.get("text", item.get("content", ""))
        elif isinstance(item, (tuple, list)) and len(item) >= 2:
            n, text = item[0], item[1]
        else:
            n = getattr(item, "n", getattr(item, "page", None))
            text = getattr(item, "text", getattr(item, "content", ""))
        try:
            number = int(n)
        except (TypeError, ValueError):
            continue
        result.append(Page(number, clean_text(str(text or ""))))
    return sorted(result, key=lambda page: page.n)


def _normalize_line(line: str) -> str:
    return " ".join((line or "").split())


_CAPTION_RE = re.compile(
    r"^(?P<label>Figure|Fig\.?|Table)\s+(?P<num>\d+)\s*(?P<sep>[:.．：])\s*(?P<caption>.*)$",
    re.I,
)
_NUMBERED_NESTED = re.compile(r"^(\d+(?:\.\d+)+)\.?\s+(\S.*)$")
_NUMBERED_TOP = re.compile(r"^(\d+)\.\s+(\S.*)$")
_NUMBERED_TOP_BARE = re.compile(r"^(\d{1,2})\s+([A-Z][A-Za-z0-9\- ]{1,70})$")
_APPENDIX_SINGLE = re.compile(r"^([A-Z])\.\s+(\S.*)$")
_APPENDIX_NESTED = re.compile(r"^([A-Z](?:\.\d+)+)\.?\s+(\S.*)$")
_APPENDIX_NAMED = re.compile(r"^Appendix\s+([A-Z0-9]+)\.?\s*(?:[:：-]\s*)?(.*)$", re.I)
_NAMED_HEADINGS = {
    "abstract": "Abstract",
    "references": "References",
    "bibliography": "Bibliography",
    "acknowledgements": "Acknowledgements",
    "acknowledgments": "Acknowledgments",
}
_PROSE_WORDS = re.compile(r"\b(?:we|are|is|each|this|that|these|those|would|could|should|has|have|had|was|were|will|can)\b", re.I)


def _caption(line: str):
    match = _CAPTION_RE.match(line)
    if not match:
        return None
    label = "Table" if match.group("label").lower() == "table" else "Figure"
    num = str(int(match.group("num")))
    return {
        "kind": "caption",
        "num": num,
        "category": label.lower(),
        "label": f"{label} {num}",
        "title": match.group("caption").strip(),
    }


def _heading(line: str):
    s = _normalize_line(line)
    if not s or len(s) > 130:
        return None
    markdown = re.match(r"^(#{1,6})\s+(.+?)\s*#*\s*$", s)
    if markdown and markdown.group(2).strip():
        title = markdown.group(2).strip()
        return {"kind": "section", "num": "", "level": len(markdown.group(1)), "label": s, "title": title}
    named = re.fullmatch(r"(Abstract|References|Bibliography|Acknowledg(?:e)?ments)", s, re.I)
    if named:
        word = named.group(1).lower()
        return {"kind": "named", "num": word, "level": 1, "label": _NAMED_HEADINGS.get(word, named.group(1)), "title": named.group(1)}
    appendix = _APPENDIX_NAMED.match(s)
    if appendix and not appendix.group(2).rstrip().endswith("."):
        title = appendix.group(2).strip()
        if not title or (title[:1].isupper() and not _PROSE_WORDS.search(title)):
            return {"kind": "appendix", "num": appendix.group(1).upper(), "level": 1, "label": s,
                    "title": title, "explicit": True}
    for pattern, kind in ((_APPENDIX_NESTED, "appendix"), (_APPENDIX_SINGLE, "appendix")):
        match = pattern.match(s)
        if not match:
            continue
        num, title = match.group(1), match.group(2).strip()
        if not _valid_heading_title(title):
            return None
        level = 1 + num.count(".")
        return {"kind": kind, "num": num, "level": level, "label": s, "title": title}
    for pattern in (_NUMBERED_NESTED, _NUMBERED_TOP):
        match = pattern.match(s)
        if not match:
            continue
        num, title = match.group(1), match.group(2).strip()
        if "." not in num and (len(num) > 2 or int(num) > 99):
            return None
        if not _valid_heading_title(title):
            return None
        return {"kind": "section", "num": num, "level": len(num.split(".")), "label": s, "title": title}
    match = _NUMBERED_TOP_BARE.match(s)
    if match and int(match.group(1)) <= 30 and len(match.group(2).split()) <= 8 and not re.search(r"[:–—/]", match.group(2)):
        title = match.group(2).strip()
        if _valid_heading_title(title):
            num = match.group(1)
            return {"kind": "section", "num": num, "level": 1, "label": s, "title": title}
    return None


def _valid_heading_title(title: str) -> bool:
    title = (title or "").strip()
    if not title or len(title) > 115 or title.endswith((".", "。", "?", "？", ";", "；")):
        return False
    if not title[0].isupper() or not any(ch.isalpha() for ch in title):
        return False
    if _PROSE_WORDS.search(title):
        return False
    return True


def _scan(pages: list[Page]):
    raw_entries = []
    flat = []
    index = 0
    for page in pages:
        for line in page.text.splitlines():
            normalized = _normalize_line(line)
            if normalized:
                caption = _caption(normalized)
                if caption:
                    raw_entries.append({**caption, "page": page.n, "flat": index})
                else:
                    heading = _heading(line)
                    if heading:
                        raw_entries.append({**heading, "page": page.n, "flat": index})
            flat.append((page.n, line))
            index += 1
    # 去掉正文/公式换行被误认成附录标题的小写行（例如 “E. Learned gates g”）：
    # 单字母附录标题必须按 A、B、C… 的顺序出现；显式 “Appendix A” 不受此限。
    entries = []
    appendix_started = False
    next_letter = "A"
    for entry in raw_entries:
        if entry["kind"] == "appendix" and re.fullmatch(r"[A-Z]", entry["num"]):
            if entry.get("explicit"):
                appendix_started = True
                next_letter = chr(ord(entry["num"]) + 1)
                entries.append(entry)
                continue
            if entry["num"] == next_letter:
                appendix_started = True
                next_letter = chr(ord(entry["num"]) + 1)
                entries.append(entry)
            continue
        if entry.get("explicit"):
            appendix_started = True
        if entry["kind"] == "section" and appendix_started and "." not in entry["num"]:
            continue
        entries.append(entry)
    return entries, flat


def _sections(pages: list[Page]):
    entries, flat = _scan(pages)
    heads = [entry for entry in entries if entry["kind"] != "caption"]
    out = []
    for i, entry in enumerate(heads):
        end = len(flat)
        for nxt in heads[i + 1:]:
            if nxt["level"] <= entry["level"]:
                end = nxt["flat"]
                break
        seen, page_list = set(), []
        for page_n, _ in flat[entry["flat"]:end]:
            if page_n not in seen:
                seen.add(page_n)
                page_list.append(page_n)
        if not page_list:
            page_list = [entry["page"]]
        out.append({**entry, "pages": page_list})
    return out


def build_page_outline(pages) -> str:
    """紧凑的按页大纲：章节/附录标题和 Figure/Table 题注，一行一页。"""
    pages = _coerce_pages(pages)
    entries, _ = _scan(pages)
    by_page: dict[int, list[str]] = {}
    for entry in entries:
        if entry["kind"] == "caption":
            caption = _normalize_line(entry["title"])
            if len(caption) > 30:
                caption = caption[:30].rstrip() + "…"
            label = f"{entry['label']}: {caption}".rstrip(": ")
        else:
            label = entry["label"]
        by_page.setdefault(entry["page"], []).append(label)
    lines = []
    for page in pages:
        items = by_page.get(page.n)
        if items:
            lines.append(f"第{page.n}页 " + "；".join(items))
    if not lines:
        # 完全没有可识别标题时给每页第一行做兜底，方便长文按页定位。
        for page in pages:
            first = next((_normalize_line(line) for line in page.text.splitlines() if line.strip()), "")
            if first:
                lines.append(f"第{page.n}页 {first[:100]}")
    return "\n".join(lines)


def abstract_section(pages) -> str:
    """从第一页 extract 文字里取 Abstract 段落（给没有 meta.abstract 的旧论文兜底）。"""
    pages = _coerce_pages(pages)
    if not pages:
        return ""
    page = next((item for item in pages if item.n == 1), pages[0])
    lines = page.text.splitlines()
    for index, line in enumerate(lines):
        match = re.match(r"^\s*(?:#{1,6}\s*)?Abstract\b[.:：]?\s*(.*)$", line, re.I)
        if not match:
            continue
        parts = []
        rest = match.group(1).strip()
        if rest:
            parts.append(rest)
        for raw in lines[index + 1:]:
            text = _normalize_line(raw)
            if not text:
                continue
            if re.match(r"^#{1,6}\s+", text):
                break
            if re.match(r"^(?:Index Terms|Keywords?|Key words|CCS Concepts)\b", text, re.I):
                break
            if re.match(r"^(?:(?:\d+|[IVX]+)\.?\s+)?(?:Introduction|Background)\b", text, re.I) and len(text) <= 80:
                break
            if re.match(r"^\d+\.\s+[A-Z]", text):
                break
            parts.append(text)
        return re.sub(r"\s+", " ", " ".join(parts)).strip()
    return ""


def _page_value(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    text = str(value or "").strip()
    if text.isdigit():
        return int(text)
    return None


_CN_DIGITS = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}


def _cn_number(value: str):
    if not value:
        return None
    if value.isdigit():
        return int(value)
    if any(ch not in _CN_DIGITS and ch not in "十百" for ch in value):
        return None
    total = current = 0
    for ch in value:
        if ch in _CN_DIGITS:
            current = _CN_DIGITS[ch]
        elif ch == "十":
            total += (current or 1) * 10
            current = 0
        elif ch == "百":
            total += (current or 1) * 100
            current = 0
    result = total + current
    return result or None


def _norm_num(num: str) -> str:
    return str(num or "").strip().rstrip(".").upper()


def _section_pages(sections, target: str) -> list[int]:
    wanted = _norm_num(target)
    exact = [entry for entry in sections if _norm_num(entry["num"]) == wanted]
    if exact:
        return list(exact[0]["pages"])
    if "." not in wanted:
        prefix = [entry for entry in sections if _norm_num(entry["num"]).startswith(wanted + ".")]
        if prefix:
            out = []
            for entry in prefix:
                for page in entry["pages"]:
                    if page not in out:
                        out.append(page)
            return out
    return []


_CN_PAGE_RE = re.compile(r"第\s*([0-9零〇一二两三四五六七八九十百]+)\s*(?:[-–—~～到至]\s*([0-9零〇一二两三四五六七八九十百]+)\s*)?页")
_EN_PAGE_RE = re.compile(r"(?i)(?:\bpages?|\bpp?\.)\s*(\d+)(?:\s*[-–—~～]\s*(\d+))?")
_CN_SECTION_RE = re.compile(r"第\s*([0-9]+(?:\.[0-9]+)*|[零〇一二两三四五六七八九十百]+)\s*(?:章|节|部分|篇)")
_EN_SECTION_RE = re.compile(r"(?i)\b(?:chapter|section|sec\.?)\s*(\d+(?:\.\d+)*)")
_APPENDIX_QUERY_RE = re.compile(r"(?i)(?:\bappendix|附\s*录)\s*([A-Za-z](?:\.\d+)*|\d+)")
_STANDALONE_SECTION_RE = re.compile(r"(?<![\w.])(\d+(?:\.\d+)+)(?![\w.])")
_FIGURE_QUERY_RE = re.compile(r"(?:图|Figure|Fig\.?)\s*(\d+)", re.I)
_TABLE_QUERY_RE = re.compile(r"(?:表|Table)\s*(\d+)", re.I)
_EQUATION_QUERY_RE = re.compile(r"(?:公式|Equation|Eq\.?)\s*[（(]?\s*(\d+)|(?:第\s*)?式\s*[（(]?\s*(\d+)", re.I)
_QUERY_WORDS = re.compile(r"[A-Za-z][A-Za-z0-9\-]{1,}|[\u3400-\u9fff]+")
_STOP_TERMS = set(
    "a an and are as at be by do for from how in is it of on or that the this to what which with "
    "about can could explain please tell paper article section chapter figure fig table equation eq "
    "page pages paragraph show describe discuss summarize summary".split()
)
_CN_STOP = set("一下 什么 怎么 哪些 这个 那个 我们 你们 可以 请问 讲讲 讲一 解释 我的 那些 之间 关系 联系 论文 作者 帮我 给我 这一 一个 问题 哪些 如何 为什么".split())


def _masked(text: str, spans) -> str:
    chars = list(text)
    for start, end in spans:
        for i in range(max(0, start), min(len(chars), end)):
            chars[i] = " "
    return "".join(chars)


def _query_terms(text: str) -> list[str]:
    terms = []
    for word in _QUERY_WORDS.findall((text or "").casefold()):
        if "\u3400" <= word[0] <= "\u9fff":
            if len(word) == 1:
                continue
            if len(word) <= 6 and word not in _CN_STOP:
                terms.append(word)
            for i in range(len(word) - 1):
                pair = word[i:i + 2]
                if pair not in _CN_STOP:
                    terms.append(pair)
        elif word not in _STOP_TERMS and len(word) >= 2:
            terms.append(word)
    # 去重但保留顺序；单字/停用词已排除。
    return list(dict.fromkeys(terms))


def _label_pages(pages: list[Page], kind: str, number: int) -> list[int]:
    n = str(int(number))
    if kind == "figure":
        caption_re = re.compile(rf"^\s*(?:Figure|Fig\.?)\s*{n}(?!\d)\s*[:.．：]", re.I)
        mention_re = re.compile(rf"(?i)(?<![A-Za-z])(?:Figure|Fig\.?)\s*{n}(?!\d)")
    elif kind == "table":
        caption_re = re.compile(rf"^\s*Table\s*{n}(?!\d)\s*[:.．：]", re.I)
        mention_re = re.compile(rf"(?i)\bTable\s*{n}(?!\d)")
    else:
        caption_re = re.compile(rf"\(\s*{n}\s*\)\s*[.,;]?\s*$")
        mention_re = re.compile(rf"(?<!\d)\(\s*{n}\s*\)(?!\d)")
    caption_pages, mention_pages = [], []
    for page in pages:
        if any(caption_re.search(line.strip()) for line in page.text.splitlines()):
            caption_pages.append(page.n)
        if mention_re.search(page.text):
            mention_pages.append(page.n)
    return list(dict.fromkeys(caption_pages + mention_pages))


def relevant_pages(pages, query: str = "", current_page=None, ref_pages=None, *, explicit_only: bool = False) -> list[int]:
    """按查询里提到的页码、章节、图表公式、引用页、当前页和关键词给页面排序。

    返回的页面按优先级排列且不重复；结构化命中优先，关键词只做轻量补充。
    explicit_only=True 时只保留显式提到的页码/章节/图表公式和引用页，不做当前页与关键词猜测。
    """
    pages = _coerce_pages(pages)
    if not pages:
        return []
    valid = {page.n for page in pages}
    text = str(query or "")
    ordered: list[int] = []

    def add(value):
        number = _page_value(value)
        if number in valid and number not in ordered:
            ordered.append(number)

    def expand(first, second=None):
        lo = _cn_number(first) if isinstance(first, str) and not first.isdigit() else _page_value(first)
        hi = (_cn_number(second) if isinstance(second, str) and not second.isdigit() else _page_value(second)) if second is not None else lo
        if lo is None:
            return
        if hi is None:
            hi = lo
        lo, hi = sorted((lo, hi))
        if hi - lo > 100:
            hi = lo + 100
        for number in range(lo, hi + 1):
            add(number)

    # 1) 明确页码（第 3 页 / page 5 / p.3，含范围）
    page_spans = []
    page_matches = []
    for match in _CN_PAGE_RE.finditer(text):
        page_matches.append((match.start(), match.group(1), match.group(2)))
        page_spans.append(match.span())
    for match in _EN_PAGE_RE.finditer(text):
        page_matches.append((match.start(), match.group(1), match.group(2)))
        page_spans.append(match.span())
    for _, first, second in sorted(page_matches, key=lambda item: item[0]):
        expand(first, second)

    # 2) 章节/附录（第三章、第 3 节、Section 3、3.2、附录 A）
    section_spans = []
    section_matches = []
    for match in _CN_SECTION_RE.finditer(text):
        raw = match.group(1)
        number = _cn_number(raw) if not raw.isdigit() and "." not in raw else raw
        if number is not None:
            section_matches.append((match.start(), str(number)))
            section_spans.append(match.span())
    for match in _EN_SECTION_RE.finditer(text):
        section_matches.append((match.start(), match.group(1)))
        section_spans.append(match.span())
    for match in _APPENDIX_QUERY_RE.finditer(text):
        section_matches.append((match.start(), match.group(1).upper()))
        section_spans.append(match.span())
    masked = _masked(text, page_spans + section_spans)
    for match in _STANDALONE_SECTION_RE.finditer(masked):
        section_matches.append((match.start(), match.group(1)))
    sections = _sections(pages)
    targets = []
    for _, target in sorted(section_matches, key=lambda item: item[0]):
        target = _norm_num(target)
        if target and target not in targets:
            targets.append(target)
    for target in targets:
        for page_n in _section_pages(sections, target):
            add(page_n)

    # 3) 图、表、公式（同时屏蔽结构化片段，避免它们再被当成关键词）
    structured_spans = page_spans + section_spans
    figure_matches, table_matches, equation_matches = [], [], []
    for match in _FIGURE_QUERY_RE.finditer(text):
        figure_matches.append((match.start(), int(match.group(1))))
        structured_spans.append(match.span())
    for match in _TABLE_QUERY_RE.finditer(text):
        table_matches.append((match.start(), int(match.group(1))))
        structured_spans.append(match.span())
    for match in _EQUATION_QUERY_RE.finditer(text):
        number = match.group(1) or match.group(2)
        if number:
            equation_matches.append((match.start(), int(number)))
        structured_spans.append(match.span())
    structured_spans += [match.span() for match in _STANDALONE_SECTION_RE.finditer(masked)]
    for _, number in sorted(figure_matches, key=lambda item: item[0]):
        for page_n in _label_pages(pages, "figure", number):
            add(page_n)
    for _, number in sorted(table_matches, key=lambda item: item[0]):
        for page_n in _label_pages(pages, "table", number):
            add(page_n)
    for _, number in sorted(equation_matches, key=lambda item: item[0]):
        for page_n in _label_pages(pages, "equation", number):
            add(page_n)

    # 4) 引用页与读者当前页（保留传入顺序）
    for value in ref_pages or []:
        add(value)
    if explicit_only:
        return ordered
    add(current_page)

    # 5) 轻量关键词匹配：只补几页，按命中次数取前几页
    residual = _masked(text, structured_spans)
    terms = _query_terms(residual)
    if terms:
        folded = [(page, page.text.casefold()) for page in pages]
        scored = []
        for page, body in folded:
            score = sum(body.count(term) for term in terms)
            if score:
                scored.append((score, page.n))
        for _, page_n in sorted(scored, key=lambda item: (-item[0], item[1]))[:5]:
            add(page_n)
    return ordered


def _quote_pattern(quote: str):
    cleaned = re.sub(r"\s+", " ", clean_text(quote)).strip()
    if not cleaned:
        return None
    return re.compile(r"\s+".join(re.escape(part) for part in cleaned.split(" ")), re.I)


def _window(text: str, start: int, end: int, radius: int = 650) -> str:
    lo = max(0, start - radius)
    hi = min(len(text), end + radius)
    if lo > 0:
        newline = text.rfind("\n", max(0, lo - 120), lo)
        if newline != -1:
            lo = newline + 1
    if hi < len(text):
        newline = text.find("\n", hi, min(len(text), hi + 120))
        if newline != -1:
            hi = newline
    piece = text[lo:hi].strip()
    return ("…\n" if lo > 0 else "") + piece + ("\n…" if hi < len(text) else "")


def local_context(text: str, quote: str, radius: int = 1, max_chars: int = 2400) -> str:
    """返回引用文字所在段落及前后各 radius 个段落；没有空白分段时取前后窗口。"""
    if not text or not quote:
        return ""
    pattern = _quote_pattern(quote)
    if pattern is None:
        return ""
    match = pattern.search(text)
    if not match:
        return ""
    spans = []
    cursor = 0
    for sep in re.finditer(r"\n\s*\n", text):
        end = sep.start()
        if text[cursor:end].strip():
            spans.append((cursor, end))
        cursor = sep.end()
    if text[cursor:].strip():
        spans.append((cursor, len(text)))
    if len(spans) > 1:
        index = next((i for i, (a, b) in enumerate(spans) if a <= match.start() < b), None)
        if index is not None:
            chosen = spans[max(0, index - radius): min(len(spans), index + radius + 1)]
            pieces = []
            for a, b in chosen:
                piece = text[a:b].strip()
                if len(piece) > 1100:
                    if a <= match.start() < b:
                        piece = _window(text[a:b], match.start() - a, match.end() - a, 500)
                    else:
                        piece = piece[:1100].rstrip() + "…"
                pieces.append(piece)
            result = "\n\n".join(pieces)
            if len(result) > max_chars:
                found = pattern.search(result)
                if found:
                    before = max(0, found.start() - max_chars // 2)
                    after = min(len(result), found.end() + max_chars // 2)
                    result = ("…" if before else "") + result[before:after] + ("…" if after < len(result) else "")
            return result
    return _window(text, match.start(), match.end(), 700)


def quote_context(pages, quote: str, page=None, radius: int = 1) -> tuple[int | None, str]:
    """在指定页优先、其余页兜底地找到引用，返回 (页码, 附近原文)。"""
    pages = _coerce_pages(pages)
    preferred = _page_value(page)
    ordered = sorted(pages, key=lambda item: (item.n != preferred, item.n))
    for item in ordered:
        context = local_context(item.text, quote, radius=radius)
        if context:
            return item.n, context
    return None, ""


def document_sections(pages) -> list[dict]:
    """章节/附录/命名标题及其覆盖页码（供长文补导言、方法、结论页使用）。"""
    return _sections(_coerce_pages(pages))

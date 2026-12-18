"""Web pages synced from the integrated browser: clean text into chunk files.

The browser view extracts the visible article DOM and posts it to /web-context.
We keep the cleaned Markdown in extract/page-NNN.txt so every chat engine and
passage search can reuse the same per-chunk workspace layout as PDFs.
"""
from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path
from urllib.parse import urlparse

from ..app.i18n import tr
from ..library.store import dir_lock, now_iso, write_json_atomic

MAX_TEXT_BYTES = 2 * 1024 * 1024
MIN_CHARS = 3000
MAX_CHARS = 4500

_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_SPACES = re.compile(r"[ \t\u00a0\u1680\u2000-\u200a\u202f\u205f\u3000]+")


def clean_text(text: str) -> str:
    """Normalize line endings/whitespace while preserving Markdown structure."""
    text = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    text = text.replace("\u00ad", "")
    text = _CONTROL.sub("", text)
    lines = []
    in_fence = False
    for raw in text.split("\n"):
        stripped = raw.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            lines.append(raw.replace("\u00a0", " ").rstrip())
            continue
        if in_fence:
            lines.append(raw.replace("\u00a0", " ").rstrip())
            continue
        lead = re.match(r"^[ \t]*", raw).group(0).replace("\t", "    ")
        body = _SPACES.sub(" ", raw[len(lead):]).rstrip()
        lines.append(lead + body)
    cleaned = "\n".join(lines)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def _fence_spans(text: str) -> list[tuple[int, int]]:
    spans = []
    opened = None
    pos = 0
    for line in text.splitlines(keepends=True):
        if re.match(r"^\s*```", line):
            if opened is None:
                opened = pos
            else:
                spans.append((opened, pos + len(line)))
                opened = None
        pos += len(line)
    if opened is not None:
        spans.append((opened, len(text)))
    return spans


def _boundary(text: str, start: int, lo: int, hi: int, fences) -> int | None:
    window = text[start:start + hi]
    inside = lambda index: any(a < index < b for a, b in fences)

    def last(positions):
        valid = [index for index in positions if lo <= index <= hi and not inside(start + index)]
        return start + valid[-1] if valid else None

    # Prefer paragraph breaks, then headings, lines, and finally whitespace.
    paragraph = [match.start() for match in re.finditer(r"\n[ \t]*\n+", window)]
    cut = last(paragraph)
    if cut is not None:
        return cut
    heading = [match.start() for match in re.finditer(r"\n(?=#{1,6}\s)", window)]
    cut = last(heading)
    if cut is not None:
        return cut
    line = [match.start() for match in re.finditer(r"\n", window)]
    cut = last(line)
    if cut is not None:
        return cut
    space = [match.start() for match in re.finditer(r"\s+", window)]
    return last(space)


def split_text(text: str, minimum: int = MIN_CHARS, maximum: int = MAX_CHARS) -> list[str]:
    """Split cleaned text into 3000-4500 character chunks, preserving lines/Markdown."""
    text = clean_text(text)
    if not text:
        return []
    if len(text) <= maximum:
        return [text]
    fences = _fence_spans(text)
    chunks: list[str] = []
    pos, total = 0, len(text)
    while total - pos > maximum:
        cut = _boundary(text, pos, minimum, maximum, fences)
        if cut is None:
            cut = pos + maximum
        chunk = text[pos:cut].strip()
        if chunk:
            chunks.append(chunk)
        pos = cut
        while pos < total and text[pos].isspace():
            pos += 1
    tail = text[pos:].strip()
    if tail:
        if chunks and len(tail) < minimum and len(chunks[-1]) + 2 + len(tail) <= maximum:
            chunks[-1] = chunks[-1] + "\n\n" + tail
        else:
            chunks.append(tail)
    return chunks or [text]


def abstract_from_text(text: str) -> str:
    """Find an Abstract section, otherwise the first substantial paragraph."""
    text = clean_text(text)
    if not text:
        return ""
    match = re.search(r"(?im)^\s*(?:#{1,6}\s*)?abstract\b[\s:：.\-—–]*", text)
    if match:
        rest = text[match.end():]
        stop = re.search(
            r"(?im)^\s*(?:#{1,6}\s*|\d+\.\s*)?(?:introduction|keywords?|index terms|background|1\.\s+[A-Z])",
            rest,
        )
        candidate = rest[:stop.start()] if stop else rest[:4000]
        candidate = " ".join(candidate.split())
        if candidate:
            return candidate[:4000]
    for block in re.split(r"\n\s*\n", text):
        block = block.strip()
        if not block or block.startswith("#"):
            continue
        if len(block) >= 80:
            return " ".join(block.split())[:1200]
    first = next((line for line in text.splitlines() if line.strip() and not line.lstrip().startswith("#")), "")
    return " ".join(first.split())[:1200]


def _field(value, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(value.replace("\x00", " ").split())[:limit]


def _write_page(path: Path, text: str) -> None:
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    with open(temporary, "w", encoding="utf-8", newline="\n") as stream:
        stream.write(text)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def _is_placeholder_title(title: str, host: str, placeholder: bool) -> bool:
    if placeholder or not title:
        return True
    low = title.strip().lower().rstrip(".")
    host = (host or "").lower().rstrip(".")
    return bool(host) and low in {host, "www." + host, host.removeprefix("www.")}


def sync_web_context(ws, body: dict) -> dict:
    """Persist browser-extracted web text into extract/page-*.txt and paper.json."""
    if not isinstance(body, dict):
        raise ValueError(tr("请求格式不正确"))
    paper = ws.load("paper") or {}
    if (paper.get("meta") or {}).get("source_type") != "web":
        raise ValueError(tr("仅支持网页文章"))
    text = body.get("text")
    if not isinstance(text, str):
        raise ValueError(tr("缺少网页正文"))
    if len(text.encode("utf-8", "replace")) > MAX_TEXT_BYTES:
        raise ValueError(tr("网页正文过长（最多约 2 MB）"))
    cleaned = clean_text(text)
    if not cleaned:
        raise ValueError(tr("网页正文是空的"))
    if len(cleaned.encode("utf-8")) > MAX_TEXT_BYTES:
        raise ValueError(tr("网页正文过长（最多约 2 MB）"))
    chunks = split_text(cleaned)
    if not chunks:
        raise ValueError(tr("网页正文是空的"))
    supplied_url = _field(body.get("url"), 2048)
    supplied_title = _field(body.get("title"), 500)
    supplied_description = _field(body.get("description"), 1500)
    synced_at = now_iso()

    with dir_lock(ws.root):
        paper = ws.load("paper") or {}
        meta = paper.setdefault("meta", {})
        if meta.get("source_type") != "web":
            raise ValueError(tr("仅支持网页文章"))
        url = supplied_url or str(meta.get("web_synced_url") or meta.get("live_url") or meta.get("url") or "")
        host = urlparse(url).hostname or ""
        extract = ws.root / "extract"
        extract.mkdir(parents=True, exist_ok=True)
        expected = set()
        for index, chunk in enumerate(chunks, 1):
            name = f"page-{index:03d}.txt"
            expected.add(name)
            _write_page(extract / name, chunk)
        for path in sorted(extract.glob("page-*.txt")):
            if path.name in expected:
                continue
            try:
                if path.is_file() or path.is_symlink():
                    path.unlink()
            except OSError:
                pass

        existing_title = str(meta.get("title_en") or "").strip()
        if supplied_title and _is_placeholder_title(existing_title, host, bool(meta.get("web_placeholder"))):
            meta["title_en"] = supplied_title
            meta["web_placeholder"] = False
        if not str(meta.get("title_en") or "").strip():
            meta["title_en"] = host or url
        if not str(meta.get("abstract_en") or "").strip():
            abstract = supplied_description or abstract_from_text(cleaned)
            if abstract:
                meta["abstract_en"] = abstract
        text_hash = hashlib.sha256(cleaned.encode("utf-8")).hexdigest()
        meta["web_synced_at"] = synced_at
        meta["web_synced_url"] = url
        meta["web_synced_title"] = meta.get("title_en") or supplied_title or host
        meta["web_synced_hash"] = text_hash
        meta["web_char_count"] = len(cleaned)
        meta["web_chunk_count"] = len(chunks)
        meta["web_text_hash"] = text_hash
        meta["page_count"] = len(chunks)
        meta["pages"] = [{"n": index} for index in range(1, len(chunks) + 1)]
        write_json_atomic(ws.paper_path, paper)

    return {
        "ok": True,
        "chunks": len(chunks),
        "chars": len(cleaned),
        "title": meta.get("title_en") or supplied_title or host,
        "url": url,
        "synced_at": synced_at,
    }

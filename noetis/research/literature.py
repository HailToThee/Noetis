"""Academic literature search across arXiv, Semantic Scholar, and OpenAlex."""
from __future__ import annotations

import json
import re
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from typing import Any

from ..server import http as net_http

_USER_AGENT = "Noetis-AutoResearch/1.6 (https://github.com/HailToThee/Noetis)"
_ATOM_NS = {"atom": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom"}


def _get_bytes(url: str, *, timeout: float = 12.0, headers: dict[str, str] | None = None) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT, **(headers or {})})
    with net_http.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def search_arxiv(query: str, limit: int = 6) -> list[dict[str, Any]]:
    q = urllib.parse.quote(f"all:{query}")
    url = f"https://export.arxiv.org/api/query?search_query={q}&start=0&max_results={max(1, min(15, limit))}&sortBy=relevance"
    raw = _get_bytes(url, timeout=14.0)
    root = ET.fromstring(raw)
    items = []
    for entry in root.findall("atom:entry", _ATOM_NS):
        entry_id = (entry.findtext("atom:id", "", _ATOM_NS) or "").strip()
        arxiv_id = re.sub(r"^https?://arxiv\.org/abs/", "", entry_id).strip()
        title = re.sub(r"\s+", " ", (entry.findtext("atom:title", "", _ATOM_NS) or "")).strip()
        summary = re.sub(r"\s+", " ", (entry.findtext("atom:summary", "", _ATOM_NS) or "")).strip()
        published = (entry.findtext("atom:published", "", _ATOM_NS) or "")[:4]
        authors = [a.findtext("atom:name", "", _ATOM_NS).strip() for a in entry.findall("atom:author", _ATOM_NS)]
        items.append({
            "source": "arxiv",
            "title": title,
            "authors": ", ".join(a for a in authors[:6] if a) + (" et al." if len(authors) > 6 else ""),
            "year": published,
            "venue": "arXiv",
            "arxiv_id": arxiv_id,
            "doi": "",
            "url": f"https://arxiv.org/abs/{arxiv_id}" if arxiv_id else entry_id,
            "citations": None,
            "abstract": summary[:700],
        })
    return items


def search_semantic_scholar(query: str, limit: int = 6) -> list[dict[str, Any]]:
    params = urllib.parse.urlencode({
        "query": query,
        "limit": max(1, min(15, limit)),
        "fields": "title,authors,year,venue,abstract,citationCount,externalIds,url",
    })
    url = f"https://api.semanticscholar.org/graph/v1/paper/search?{params}"
    data = json.loads(_get_bytes(url, timeout=12.0, headers={"Accept": "application/json"}).decode("utf-8", "replace"))
    items = []
    for p in data.get("data") or []:
        ext = p.get("externalIds") or {}
        arxiv_id = str(ext.get("ArXiv") or "").strip()
        doi = str(ext.get("DOI") or "").strip()
        authors = [str(a.get("name") or "").strip() for a in (p.get("authors") or [])]
        paper_url = f"https://arxiv.org/abs/{arxiv_id}" if arxiv_id else (f"https://doi.org/{doi}" if doi else str(p.get("url") or ""))
        items.append({
            "source": "semantic_scholar",
            "title": str(p.get("title") or "").strip(),
            "authors": ", ".join(a for a in authors[:6] if a) + (" et al." if len(authors) > 6 else ""),
            "year": str(p.get("year") or ""),
            "venue": str(p.get("venue") or "").strip(),
            "arxiv_id": arxiv_id,
            "doi": doi,
            "url": paper_url,
            "citations": p.get("citationCount"),
            "abstract": str(p.get("abstract") or "").strip()[:700],
        })
    return items


def _reconstruct_openalex_abstract(inv_index: dict | None) -> str:
    if not isinstance(inv_index, dict) or not inv_index:
        return ""
    words: dict[int, str] = {}
    for word, positions in inv_index.items():
        if not isinstance(positions, list):
            continue
        for pos in positions:
            if isinstance(pos, int):
                words[pos] = str(word)
    return " ".join(words[i] for i in sorted(words))[:700]


def search_openalex(query: str, limit: int = 6) -> list[dict[str, Any]]:
    params = urllib.parse.urlencode({"search": query, "per-page": max(1, min(15, limit))})
    url = f"https://api.openalex.org/works?{params}"
    data = json.loads(_get_bytes(url, timeout=12.0, headers={"Accept": "application/json"}).decode("utf-8", "replace"))
    items = []
    for w in data.get("results") or []:
        doi = re.sub(r"^https?://doi\.org/", "", str(w.get("doi") or "")).strip()
        authors = [str((a.get("author") or {}).get("display_name") or "").strip() for a in (w.get("authorships") or [])]
        venue = str(((w.get("primary_location") or {}).get("source") or {}).get("display_name") or "").strip()
        landing = str((w.get("primary_location") or {}).get("landing_page_url") or w.get("id") or "")
        items.append({
            "source": "openalex",
            "title": str(w.get("title") or "").strip(),
            "authors": ", ".join(a for a in authors[:6] if a) + (" et al." if len(authors) > 6 else ""),
            "year": str(w.get("publication_year") or ""),
            "venue": venue,
            "arxiv_id": "",
            "doi": doi,
            "url": f"https://doi.org/{doi}" if doi else landing,
            "citations": w.get("cited_by_count"),
            "abstract": _reconstruct_openalex_abstract(w.get("abstract_inverted_index")),
        })
    return items


def search(query: str, *, source: str = "all", limit: int = 8) -> dict[str, Any]:
    clean_query = str(query or "").strip()
    if not clean_query:
        raise ValueError("query is required")
    limit = max(1, min(15, int(limit or 8)))
    src = str(source or "all").strip().lower()
    providers = {
        "arxiv": search_arxiv,
        "semantic_scholar": search_semantic_scholar,
        "openalex": search_openalex,
    }
    chosen = list(providers.keys()) if src == "all" else ([src] if src in providers else ["arxiv", "openalex"])
    per_source = max(3, min(limit, (limit + len(chosen) - 1) // len(chosen) + 2))

    merged: list[dict[str, Any]] = []
    errors: dict[str, str] = {}
    seen_keys: set[str] = set()
    for name in chosen:
        try:
            rows = providers[name](clean_query, limit=per_source)
        except Exception as err:  # noqa: BLE001
            errors[name] = str(err)[:200]
            continue
        for row in rows:
            title_key = re.sub(r"[^a-z0-9]+", "", str(row.get("title") or "").lower())
            dedup = row.get("arxiv_id") or row.get("doi") or title_key
            if not dedup or dedup in seen_keys:
                continue
            seen_keys.add(dedup)
            merged.append(row)
            if len(merged) >= limit:
                break
        if len(merged) >= limit:
            break
    return {"query": clean_query, "source": src, "results": merged[:limit], "errors": errors}

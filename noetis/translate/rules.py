"""User-defined translation glossary/rules for selection translation.

Supports both:
- Machine translation APIs (Baidu, Alibaba, DeepL, Google, Custom) via MT-safe
  placeholder protection and post-translation restoration.
- LLM translation via explicit matched-term prompt constraints.

Stored independently in ``config.HOME / "translation_rules.json"``.
"""
from __future__ import annotations

import re
from pathlib import Path
from threading import RLock

from ..app import config
from ..library.store import read_json, write_json_atomic

MAX_RULES = 500
_LOCK = RLock()
_ASCII_WORD = re.compile(r"[A-Za-z0-9]")


def rules_path() -> Path:
    return config.HOME / "translation_rules.json"


def _clean_rule(raw: dict) -> dict | None:
    if not isinstance(raw, dict):
        return None
    source = str(raw.get("source") or "").strip()
    if not source:
        return None
    target = str(raw.get("target") or "").strip() or source
    return {
        "source": source[:200],
        "target": target[:200],
        "case_sensitive": bool(raw.get("case_sensitive", False)),
        "enabled": bool(raw.get("enabled", True)),
    }


def normalize(data: dict | None) -> dict:
    data = data if isinstance(data, dict) else {}
    enabled = bool(data.get("enabled", True))
    seen: dict[tuple[str, bool], int] = {}
    cleaned: list[dict] = []
    for item in (data.get("rules") or []):
        rule = _clean_rule(item)
        if not rule:
            continue
        key = (rule["source"] if rule["case_sensitive"] else rule["source"].lower(), rule["case_sensitive"])
        if key in seen:
            cleaned[seen[key]] = rule
        else:
            seen[key] = len(cleaned)
            cleaned.append(rule)
        if len(cleaned) >= MAX_RULES:
            break
    return {"enabled": enabled, "rules": cleaned}


def parse_text(text: str) -> list[dict]:
    """Parse multiline rules: ``Transformer`` (keep verbatim) or ``source = target``."""
    rules: list[dict] = []
    for raw_line in str(text or "").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        match = re.split(r"\s*(?:=>|->|=|\t)\s*", line, maxsplit=1)
        source = match[0].strip()
        if not source:
            continue
        target = match[1].strip() if len(match) > 1 and match[1].strip() else source
        rules.append({"source": source, "target": target, "case_sensitive": False, "enabled": True})
    return normalize({"enabled": True, "rules": rules})["rules"]


def load() -> dict:
    with _LOCK:
        return normalize(read_json(rules_path(), {"enabled": True, "rules": []}))


def save(data: dict) -> dict:
    with _LOCK:
        cleaned = normalize(data)
        write_json_atomic(rules_path(), cleaned)
        return cleaned


def _active_rules(data: dict | None = None) -> list[dict]:
    cfg = normalize(load() if data is None else data)
    if not cfg["enabled"]:
        return []
    active = [r for r in cfg["rules"] if r.get("enabled", True)]
    active.sort(key=lambda r: len(r["source"]), reverse=True)
    return active


def _compile_rule(rule: dict) -> re.Pattern[str]:
    src = rule["source"]
    pattern = re.escape(src)
    # For case-insensitive English terms (e.g. Transformer, policy, rollout, LLM),
    # also match regular plural forms (Transformers, policies, rollouts, LLMs)
    # unless a more specific rule already matched earlier (rules are sorted longest-first).
    if not rule.get("case_sensitive") and (len(src) >= 3 or src.isupper()) and re.search(r"[A-Za-z]$", src):
        lower = src.lower()
        if re.search(r"[^aeiou]y$", lower):
            pattern = re.escape(src[:-1]) + r"(?:y|ies)"
        elif re.search(r"(?:s|x|z|ch|sh)$", lower):
            pattern = re.escape(src) + r"(?:es)?"
        else:
            pattern = re.escape(src) + r"s?"
    if _ASCII_WORD.match(src[0]):
        pattern = r"(?<![A-Za-z0-9_])" + pattern
    if _ASCII_WORD.match(src[-1]):
        pattern = pattern + r"(?![A-Za-z0-9_])"
    flags = 0 if rule.get("case_sensitive") else re.IGNORECASE
    return re.compile(pattern, flags)


def exact_match(text: str, data: dict | None = None) -> str | None:
    """If the entire selection equals one active rule source (or its plural), return its target directly."""
    stripped = str(text or "").strip()
    if not stripped:
        return None
    for rule in _active_rules(data):
        if _compile_rule(rule).fullmatch(stripped):
            return rule["target"]
    return None


def matched_rules(text: str, data: dict | None = None) -> list[dict]:
    """Return active rules that match at least once in ``text``."""
    out: list[dict] = []
    for rule in _active_rules(data):
        if _compile_rule(rule).search(text):
            out.append(rule)
    return out


_TAG_LEFT = ("XQ", "VZ", "YJ", "QK", "ZV", "JX", "WQ", "KV", "ZJ", "QX", "VK", "JW")
_TAG_RIGHT = ("K", "M", "W", "P", "B", "H", "N", "R", "D", "F", "G", "T")


def _next_token(index: int, text_upper: str, used: set[str]) -> str:
    """Generate distinct MT-safe placeholders without shared n-grams (safe under no_repeat_ngram_size)."""
    n = index
    while True:
        left = _TAG_LEFT[n % len(_TAG_LEFT)]
        right = _TAG_RIGHT[(n // len(_TAG_LEFT) + n) % len(_TAG_RIGHT)]
        cand = f"{left}{n}{right}"
        if cand not in text_upper and cand not in used:
            used.add(cand)
            return cand
        n += 1


def protect(text: str, data: dict | None = None) -> tuple[str, list[tuple[str, str]]]:
    """Replace matched glossary terms with MT-safe placeholders before calling MT APIs."""
    active = _active_rules(data)
    if not active or not text:
        return text, []
    text_upper = text.upper()
    used: set[str] = set()
    tokens: list[tuple[str, str]] = []
    protected = text

    for rule in active:
        regex = _compile_rule(rule)

        def repl(_match, target=rule["target"]):
            token = _next_token(len(tokens), text_upper, used)
            tokens.append((token, target))
            return token

        protected = regex.sub(repl, protected)
    return protected, tokens


def restore(translated: str, tokens: list[tuple[str, str]]) -> str:
    """Restore placeholders returned by MT APIs back to their configured target terms."""
    out = str(translated or "")
    for token, target in tokens:
        out = re.sub(re.escape(token), lambda _m, t=target: t, out, flags=re.IGNORECASE)
    return out


def prompt_instructions(text: str, data: dict | None = None) -> str:
    """Format matched rules as strict instructions for LLM selection translation."""
    hits = matched_rules(text, data)
    if not hits:
        return ""
    lines = [f"- {r['source']} -> {r['target']}" for r in hits[:40]]
    return (
        "Strictly follow these user-defined terminology rules whenever the term appears "
        "(do not translate terms whose target equals the source):\n"
        + "\n".join(lines)
        + "\n"
    )

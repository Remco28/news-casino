"""Schemas, deterministic ASCII/currency normalization, and output safety checks."""

from __future__ import annotations

import re
import unicodedata
from typing import Any
from urllib.parse import urlparse

CANONICAL_TOPICS: tuple[str, ...] = (
    "World",
    "Business",
    "Tech",
    "Science",
    "Culture",
    "Sports",
)

TOPIC_SET: frozenset[str] = frozenset(CANONICAL_TOPICS)

MAX_HEADLINE_LEN = 55
MAX_BLURB_LEN = 260
MAX_SOURCES_LEN = 48

STORY_ID_RE = re.compile(r"^\d{6}-[0-9a-f]{8}$")

# Explicit replacements before NFKD transliteration so facts/currencies aren't dropped.
_CHAR_MAP: dict[str, str] = {
    "\u2018": "'",
    "\u2019": "'",
    "\u201a": "'",
    "\u201b": "'",
    "\u201c": '"',
    "\u201d": '"',
    "\u201e": '"',
    "\u2013": "-",
    "\u2014": " - ",
    "\u2015": " - ",
    "\u2212": "-",
    "\u2026": "...",
    "\u00a0": " ",
    "\u2009": " ",
    "\u200b": "",
    "\ufeff": "",
    "£": "GBP ",
    "€": "EUR ",
    "¥": "JPY ",
    "¢": " cents",
    "°": " deg ",
    "×": "x",
    "÷": "/",
    "±": "+/-",
    "©": "(c)",
    "®": "(R)",
    "™": "(TM)",
    "ł": "l",
    "Ł": "L",
    "ø": "o",
    "Ø": "O",
    "đ": "d",
    "Đ": "D",
    "ß": "ss",
    "æ": "ae",
    "Æ": "AE",
    "œ": "oe",
    "Œ": "OE",
    "þ": "th",
    "Þ": "Th",
    "ð": "d",
    "Ð": "D",
}

_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{30,}\b"),
    re.compile(r"/home/[a-zA-Z0-9._-]+/"),
    re.compile(r"/etc/shadow|/etc/passwd"),
    re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
)

_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
_HTML_TAG_RE = re.compile(r"<[a-zA-Z!/][^>]*>")

PASS1_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "clusters": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "candidate_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                        "minItems": 1,
                        "maxItems": 3,
                    },
                    "topic": {"type": "string", "enum": list(CANONICAL_TOPICS)},
                    "rank": {"type": "integer", "minimum": 1},
                },
                "required": ["candidate_ids", "topic", "rank"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["clusters"],
    "additionalProperties": False,
}

PASS2_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "topic": {"type": "string", "enum": list(CANONICAL_TOPICS)},
        "headline": {"type": "string", "minLength": 8, "maxLength": 70},
        "blurb": {"type": "string", "minLength": 40, "maxLength": 340},
        "body": {
            "type": "array",
            "items": {"type": "string", "minLength": 20},
            "minItems": 1,
            "maxItems": 6,
        },
    },
    "required": ["topic", "headline", "blurb", "body"],
    "additionalProperties": False,
}


def to_plain_ascii(text: str) -> str:
    """Deterministically normalize Unicode text to printable ASCII (0x20-0x7E)."""
    if not isinstance(text, str):
        return ""
    out_chars: list[str] = []
    for ch in text:
        if ch in _CHAR_MAP:
            out_chars.append(_CHAR_MAP[ch])
        else:
            out_chars.append(ch)
    replaced = "".join(out_chars)
    normalized = unicodedata.normalize("NFKD", replaced)
    ascii_only = normalized.encode("ascii", "ignore").decode("ascii")
    # Collapse whitespace & control chars into single spaces.
    cleaned = re.sub(r"[\x00-\x1f\x7f]+", " ", ascii_only)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    # Tidy spacing around currency prefixes like "GBP  5bn" -> "GBP 5bn"
    cleaned = re.sub(r"\s+([,.;:!?])", r"\1", cleaned)
    return cleaned


def truncate_clean(text: str, max_len: int) -> str:
    """Truncate text cleanly at a sentence or word boundary without exceeding max_len."""
    if len(text) <= max_len:
        return text
    # Try last complete sentence that fits cleanly (and keeps >= 60% of budget).
    min_keep = int(max_len * 0.6)
    slice_head = text[:max_len]
    for sep in (". ", "! ", "? "):
        idx = slice_head.rfind(sep)
        if idx >= min_keep:
            return slice_head[: idx + 1].rstrip()
    # Fall back to word boundary with ellipsis.
    cut = text[: max(1, max_len - 3)]
    if " " in cut:
        cut = cut.rsplit(" ", 1)[0]
    cut = cut.rstrip(" ,;:-")
    return f"{cut}..."


def is_safe_http_url(url: str) -> bool:
    """Return True iff url is a clean http:// or https:// URL without embedded creds."""
    if not isinstance(url, str) or not url.strip():
        return False
    try:
        parsed = urlparse(url.strip())
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https"):
        return False
    if not parsed.hostname:
        return False
    if parsed.username or parsed.password:
        return False
    return True


def scan_for_secrets(text: str, extra_forbidden: tuple[str, ...] = ()) -> list[str]:
    """Return matched secret/PII pattern descriptions if any appear in output."""
    hits: list[str] = []
    for pat in _SECRET_PATTERNS:
        if pat.search(text):
            hits.append(pat.pattern)
    lowered = text.lower()
    for literal in extra_forbidden:
        if literal and literal.lower() in lowered:
            hits.append("forbidden_literal")
    return hits


def validate_and_sanitize_story(
    raw: dict[str, Any],
    fallback_topic: str,
    sources: list[dict[str, str]],
    extra_forbidden: tuple[str, ...] = (),
) -> tuple[dict[str, Any] | None, list[str]]:
    """Validate and sanitize Pass 2 output. Returns (clean_story, errors)."""
    errors: list[str] = []
    if not isinstance(raw, dict):
        return None, ["output is not an object"]

    topic = raw.get("topic")
    if topic not in TOPIC_SET:
        if fallback_topic in TOPIC_SET:
            topic = fallback_topic
        else:
            errors.append(f"invalid topic: {topic!r}")

    raw_headline = str(raw.get("headline") or "").strip()
    raw_blurb = str(raw.get("blurb") or "").strip()
    raw_body = raw.get("body")

    if not isinstance(raw_body, list) or not raw_body:
        errors.append("body must be a non-empty list of paragraphs")
        body_clean: list[str] = []
    else:
        body_clean = []
        for p in raw_body:
            if not isinstance(p, str):
                continue
            p_clean = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]+", " ", p)
            p_clean = re.sub(r"\s+", " ", p_clean).strip()
            if p_clean:
                if _HTML_TAG_RE.search(p_clean):
                    errors.append("body contains HTML tags")
                body_clean.append(p_clean)
        if not body_clean:
            errors.append("body paragraphs empty after cleaning")

    headline_ascii = to_plain_ascii(raw_headline)
    blurb_ascii = to_plain_ascii(raw_blurb)

    if len(headline_ascii) < 8:
        errors.append("headline too short after ASCII normalization")
    if len(blurb_ascii) < 40:
        errors.append("blurb too short after ASCII normalization")
    if _URL_RE.search(headline_ascii) or _URL_RE.search(blurb_ascii):
        errors.append("URL embedded in headline or blurb")
    if _HTML_TAG_RE.search(headline_ascii) or _HTML_TAG_RE.search(blurb_ascii):
        errors.append("HTML tag embedded in headline or blurb")

    headline_ascii = truncate_clean(headline_ascii, MAX_HEADLINE_LEN)
    blurb_ascii = truncate_clean(blurb_ascii, MAX_BLURB_LEN)

    # Validate attached sources (server-owned, never LLM-generated).
    clean_sources: list[dict[str, str]] = []
    seen_names: list[str] = []
    for src in sources:
        name = to_plain_ascii(str(src.get("name") or "")).strip()
        url = str(src.get("url") or "").strip()
        if not name or not is_safe_http_url(url):
            continue
        clean_sources.append({"name": name, "url": url})
        if name not in seen_names:
            seen_names.append(name)

    if not clean_sources:
        errors.append("no valid extracted sources attached")

    sources_label = truncate_clean(", ".join(seen_names), MAX_SOURCES_LEN)

    # Secret / PII output scan across every generated string.
    combined = "\n".join([headline_ascii, blurb_ascii, *body_clean])
    secret_hits = scan_for_secrets(combined, extra_forbidden=extra_forbidden)
    if secret_hits:
        errors.append(f"secret/PII pattern detected: {secret_hits[0]}")

    if errors:
        return None, errors

    return {
        "topic": topic,
        "headline": headline_ascii,
        "web_headline": raw_headline if len(raw_headline) <= 90 else headline_ascii,
        "blurb": blurb_ascii,
        "body": body_clean,
        "sources": clean_sources,
        "sources_label": sources_label,
    }, []

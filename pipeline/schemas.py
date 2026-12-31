"""Schemas, deterministic ASCII/currency/fraction normalization, and output safety checks."""

from __future__ import annotations

import re
import unicodedata
from typing import Any
from urllib.parse import unquote, urlparse

CANONICAL_TOPICS: tuple[str, ...] = (
    "World",
    "Politics",
    "Tech",
    "Business",
    "Science",
    "Local",
)

TOPIC_SET: frozenset[str] = frozenset(CANONICAL_TOPICS)

MAX_HEADLINE_LEN = 55
MIN_BLURB_LEN = 140
MAX_BLURB_LEN = 260
MAX_SOURCES_LEN = 48

STORY_ID_RE = re.compile(r"^\d{6}-[0-9a-f]{8}$")

# Explicit Unicode fractions mapped BEFORE NFKD so "1¼%" never becomes "114%".
_FRACTION_MAP: dict[str, str] = {
    "\u00bc": "1/4",
    "\u00bd": "1/2",
    "\u00be": "3/4",
    "\u2150": "1/7",
    "\u2151": "1/9",
    "\u2152": "1/10",
    "\u2153": "1/3",
    "\u2154": "2/3",
    "\u2155": "1/5",
    "\u2156": "2/5",
    "\u2157": "3/5",
    "\u2158": "4/5",
    "\u2159": "1/6",
    "\u215a": "5/6",
    "\u215b": "1/8",
    "\u215c": "3/8",
    "\u215d": "5/8",
    "\u215e": "7/8",
    "\u2044": "/",
}

# Explicit punctuation, currency, and Latin-extended replacements before NFKD.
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
    "₹": "INR ",
    "₩": "KRW ",
    "₽": "RUB ",
    "₴": "UAH ",
    "₺": "TRY ",
    "₦": "NGN ",
    "₱": "PHP ",
    "₫": "VND ",
    "฿": "THB ",
    "₪": "ILS ",
    "¢": " cents",
    "°": " deg ",
    "×": "x",
    "÷": "/",
    "±": "+/-",
    "µ": "u",
    "μ": "u",
    "≥": ">=",
    "≤": "<=",
    "≈": "~",
    "≠": "!=",
    "٫": ".",
    "٬": ",",
    "﹣": "-",
    "－": "-",
    "％": "%",
    "‰": " per mille",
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
    re.compile(r"[?&](?:token|api_key|apikey|secret|auth|password|key)=[^&\s]{8,}", re.IGNORECASE),
)

_URL_RE = re.compile(r"(?:https?://\S+|\bwww\.[A-Za-z0-9-]+\.[A-Za-z]{2,}\S*)", re.IGNORECASE)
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
        "blurb": {"type": "string", "minLength": 140, "maxLength": 340},
        "body": {
            "type": "array",
            "items": {"type": "string", "minLength": 20},
            "minItems": 2,
            "maxItems": 4,
        },
    },
    "required": ["topic", "headline", "blurb", "body"],
    "additionalProperties": False,
}


def has_unsafe_numeric_unicode(text: str) -> list[str]:
    """Detect unmapped currency/numeric/number-adjacent punctuation symbols that ASCII conversion could corrupt."""
    bad: list[str] = []
    n = len(text)
    for idx, ch in enumerate(text):
        if ord(ch) < 128 or ch in _FRACTION_MAP or ch in _CHAR_MAP:
            continue
        cat = unicodedata.category(ch)
        if cat in ("Sc", "No", "Nd"):
            bad.append(f"U+{ord(ch):04X}")
            continue
        prev_digit = idx > 0 and text[idx - 1].isdigit()
        next_digit = idx + 1 < n and text[idx + 1].isdigit()
        if (prev_digit or next_digit) and cat in ("Po", "Sm", "Pd", "Pc"):
            bad.append(f"U+{ord(ch):04X}")
    return bad


def to_plain_ascii(text: str) -> str:
    """Deterministically normalize Unicode text to printable ASCII (0x20-0x7E)."""
    if not isinstance(text, str):
        return ""
    out_chars: list[str] = []
    for idx, ch in enumerate(text):
        if ch in _FRACTION_MAP:
            # Separate leading digit from fraction: "1¼%" -> "1 1/4%"
            if idx > 0 and text[idx - 1].isdigit():
                out_chars.append(" ")
            out_chars.append(_FRACTION_MAP[ch])
        elif ch in _CHAR_MAP:
            out_chars.append(_CHAR_MAP[ch])
        else:
            out_chars.append(ch)
    replaced = "".join(out_chars)
    normalized = unicodedata.normalize("NFKD", replaced)
    ascii_only = normalized.encode("ascii", "ignore").decode("ascii")
    cleaned = re.sub(r"[\x00-\x1f\x7f]+", " ", ascii_only)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    cleaned = re.sub(r"\s+([,.;:!?%])", r"\1", cleaned)
    return cleaned


def truncate_clean(text: str, max_len: int) -> str:
    """Truncate text cleanly at a sentence or word boundary without exceeding max_len."""
    if len(text) <= max_len:
        return text
    min_keep = int(max_len * 0.6)
    slice_head = text[:max_len]
    for sep in (". ", "! ", "? "):
        idx = slice_head.rfind(sep)
        if idx >= min_keep:
            return slice_head[: idx + 1].rstrip()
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
    try:
        port = parsed.port
    except ValueError:
        return False
    if port is not None and port not in (80, 443):
        return False
    return True


def scan_for_secrets(text: str, extra_forbidden: tuple[str, ...] = ()) -> list[str]:
    """Return matched secret/PII pattern descriptions across raw and percent-decoded text."""
    hits: list[str] = []
    decoded = unquote(text)
    samples = (text,) if decoded == text else (text, decoded)
    for sample in samples:
        for pat in _SECRET_PATTERNS:
            if pat.search(sample) and pat.pattern not in hits:
                hits.append(pat.pattern)
        lowered = sample.lower()
        for literal in extra_forbidden:
            if literal and literal.lower() in lowered and "forbidden_literal" not in hits:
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

    # Reject unmapped Unicode currency/numeric characters before NFKD can drop them.
    bad_nums = has_unsafe_numeric_unicode(raw_headline + " " + raw_blurb)
    if bad_nums:
        errors.append(f"unmapped numeric/currency Unicode symbol: {', '.join(bad_nums)}")

    if not isinstance(raw_body, list) or len(raw_body) < 2 or len(raw_body) > 4:
        errors.append("body must contain 2 to 4 paragraphs")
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
                if _URL_RE.search(p_clean):
                    errors.append("URL embedded in body paragraph")
                body_clean.append(p_clean)
        if len(body_clean) < 2:
            errors.append("body must have at least 2 non-empty paragraphs")

    headline_ascii = to_plain_ascii(raw_headline)
    blurb_ascii = to_plain_ascii(raw_blurb)

    if len(headline_ascii) < 8:
        errors.append("headline too short after ASCII normalization")
    if len(blurb_ascii) < MIN_BLURB_LEN:
        errors.append(f"blurb shorter than {MIN_BLURB_LEN} chars after ASCII normalization")
    if _URL_RE.search(raw_headline) or _URL_RE.search(headline_ascii) or _URL_RE.search(blurb_ascii):
        errors.append("URL embedded in headline or blurb")
    if _HTML_TAG_RE.search(raw_headline) or _HTML_TAG_RE.search(headline_ascii) or _HTML_TAG_RE.search(blurb_ascii):
        errors.append("HTML tag embedded in headline or blurb")

    headline_ascii = truncate_clean(headline_ascii, MAX_HEADLINE_LEN)
    blurb_ascii = truncate_clean(blurb_ascii, MAX_BLURB_LEN)
    web_headline = raw_headline if len(raw_headline) <= 90 else headline_ascii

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

    # Scan EVERY final exported field including full web_headline and source URLs (F01).
    scan_fields = [
        raw_headline,
        web_headline,
        headline_ascii,
        raw_blurb,
        blurb_ascii,
        *body_clean,
        *(s["name"] for s in clean_sources),
        *(s["url"] for s in clean_sources),
    ]
    secret_hits = scan_for_secrets("\n".join(scan_fields), extra_forbidden=extra_forbidden)
    if secret_hits:
        errors.append(f"secret/PII pattern detected: {secret_hits[0]}")

    if errors:
        return None, errors

    return {
        "topic": topic,
        "headline": headline_ascii,
        "web_headline": web_headline,
        "blurb": blurb_ascii,
        "body": body_clean,
        "sources": clean_sources,
        "sources_label": sources_label,
    }, []

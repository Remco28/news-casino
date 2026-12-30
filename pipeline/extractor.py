"""SSRF-hardened RSS fetcher, URL canonicalizer, and article text extractor."""

from __future__ import annotations

import calendar
import html
import ipaddress
import re
import socket
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qsl, urlencode, urljoin, urlparse, urlunparse

import feedparser
import requests
import trafilatura

_TRACKING_PARAM_PREFIXES = ("utm_", "mc_", "fbclid", "gclid", "yclid", "igshid", "ns_", "at_")
_TRACKING_PARAMS = frozenset({"ref", "ref_src", "ref_url", "source", "cmpid", "ocid", "s"})
_HTML_TAG_RE = re.compile(r"<[^>]+>")


class SSRFError(ValueError):
    """Raised when a URL resolves to a blocked host, scheme, port, or non-public IP."""


class FetchTooLargeError(ValueError):
    """Raised when a streamed HTTP response exceeds the byte cap."""


@dataclass
class CandidateArticle:
    candidate_id: str
    feed_name: str
    topic: str
    canonical_url: str
    raw_title: str
    rss_teaser: str
    rss_body_text: str
    published_ts: int
    allowed_hosts: tuple[str, ...] = field(default_factory=tuple)


def canonicalize_url(url: str) -> str:
    """Normalize scheme/host, drop fragments and tracking parameters."""
    parsed = urlparse(url.strip())
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        raise SSRFError(f"Unsupported URL scheme: {scheme!r}")
    if parsed.username or parsed.password:
        raise SSRFError("Credentials in URL are forbidden")
    if not parsed.hostname:
        raise SSRFError("URL missing hostname")
    if parsed.port is not None and parsed.port not in (80, 443):
        raise SSRFError(f"Non-standard port blocked: {parsed.port}")

    host = parsed.hostname.lower().rstrip(".")
    netloc = host
    if parsed.port and not ((scheme == "http" and parsed.port == 80) or (scheme == "https" and parsed.port == 443)):
        netloc = f"{host}:{parsed.port}"

    kept_params = []
    for key, val in parse_qsl(parsed.query, keep_blank_values=False):
        kl = key.lower()
        if kl in _TRACKING_PARAMS or any(kl.startswith(p) for p in _TRACKING_PARAM_PREFIXES):
            continue
        kept_params.append((key, val))
    kept_params.sort()
    query = urlencode(kept_params, doseq=True)

    path = parsed.path or "/"
    if path != "/" and path.endswith("/"):
        path = path.rstrip("/")
    return urlunparse((scheme, netloc, path, "", query, ""))


def is_public_ip(ip_str: str) -> bool:
    """Return True only for globally routable public IPv4/IPv6 addresses."""
    try:
        addr = ipaddress.ip_address(ip_str)
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    return addr.is_global and not (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
    )


def validate_url_target(url: str, allowed_hosts: tuple[str, ...] = ()) -> str:
    """Validate URL syntax, optional host allowlist, and resolved public IPs."""
    canon = canonicalize_url(url)
    parsed = urlparse(canon)
    host = (parsed.hostname or "").lower()

    if allowed_hosts:
        allowed_lower = {h.lower().rstrip(".") for h in allowed_hosts}
        if host not in allowed_lower:
            raise SSRFError(f"Host {host!r} not in allowed_hosts")

    # Reject raw IP literals unless strictly public.
    try:
        ipaddress.ip_address(host)
        if not is_public_ip(host):
            raise SSRFError(f"Blocked non-public IP literal: {host}")
        return canon
    except ValueError:
        pass

    try:
        infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise SSRFError(f"DNS lookup failed for {host}: {exc}") from exc

    if not infos:
        raise SSRFError(f"No DNS records returned for {host}")

    for family, _, _, _, sockaddr in infos:
        ip_str = sockaddr[0]
        if not is_public_ip(ip_str):
            raise SSRFError(f"Host {host!r} resolved to non-public IP {ip_str}")

    return canon


def safe_fetch_bytes(
    url: str,
    *,
    allowed_hosts: tuple[str, ...] = (),
    user_agent: str = "NewsCasinoBot/1.0",
    connect_timeout: float = 10.0,
    read_timeout: float = 15.0,
    total_timeout: float = 25.0,
    max_redirects: int = 3,
    max_bytes: int = 2_097_152,
    session: requests.Session | None = None,
) -> tuple[bytes, str]:
    """Fetch a URL with SSRF checks on every redirect hop and streamed byte caps."""
    sess = session or requests.Session()
    headers = {"User-Agent": user_agent, "Accept": "text/html,application/xml,application/rss+xml,*/*;q=0.8"}
    current_url = url
    deadline = time.monotonic() + total_timeout

    for hop in range(max_redirects + 1):
        validate_url_target(current_url, allowed_hosts=allowed_hosts)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(f"Fetch exceeded total deadline ({total_timeout}s)")

        resp = sess.get(
            current_url,
            headers=headers,
            timeout=(min(connect_timeout, remaining), min(read_timeout, remaining)),
            allow_redirects=False,
            stream=True,
        )
        try:
            if resp.status_code in (301, 302, 303, 307, 308):
                location = resp.headers.get("Location")
                if not location:
                    raise ValueError(f"Redirect {resp.status_code} missing Location header")
                if hop >= max_redirects:
                    raise ValueError(f"Exceeded max redirects ({max_redirects})")
                current_url = urljoin(current_url, location)
                continue

            resp.raise_for_status()
            chunks: list[bytes] = []
            total_read = 0
            for chunk in resp.iter_content(chunk_size=16384):
                if time.monotonic() > deadline:
                    raise TimeoutError(f"Stream exceeded total deadline ({total_timeout}s)")
                if not chunk:
                    continue
                total_read += len(chunk)
                if total_read > max_bytes:
                    raise FetchTooLargeError(f"Response exceeded {max_bytes} byte cap")
                chunks.append(chunk)
            return b"".join(chunks), current_url
        finally:
            resp.close()

    raise ValueError("Redirect loop exhausted")


def strip_html_text(raw_html: str) -> str:
    if not raw_html:
        return ""
    text = _HTML_TAG_RE.sub(" ", raw_html)
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def _entry_timestamp(entry: Any, fallback_ts: int) -> int | None:
    """Return UTC Unix timestamp for an RSS entry, or None if missing/invalid."""
    for field_name in ("published_parsed", "updated_parsed"):
        parsed = entry.get(field_name)
        if parsed is not None:
            try:
                ts = int(calendar.timegm(parsed))
                # Reject bogus future timestamps (> 6h ahead) by clamping to now.
                if ts > fallback_ts + 21600:
                    return fallback_ts
                return ts
            except (TypeError, ValueError, OverflowError):
                continue
    return None


def fetch_feed_candidates(
    feed_cfg: dict[str, Any],
    *,
    now_ts: int,
    max_age_hours: int,
    is_seen_fn: Any,
    extraction_cfg: dict[str, Any],
    id_start: int = 1,
    session: requests.Session | None = None,
) -> tuple[list[CandidateArticle], dict[str, Any]]:
    """Fetch and normalize unseen recent entries from one RSS/Atom feed."""
    feed_name = str(feed_cfg["name"])
    feed_url = str(feed_cfg["url"])
    topic = str(feed_cfg["topic"])
    max_per_run = int(feed_cfg.get("max_per_run", 5))
    allowed_hosts = tuple(feed_cfg.get("allowed_hosts") or ())
    effective_max_age_hours = int(feed_cfg.get("max_age_hours", max_age_hours))
    age_cutoff = now_ts - effective_max_age_hours * 3600

    metric: dict[str, Any] = {
        "name": feed_name,
        "topic": topic,
        "fetched": 0,
        "skipped_old": 0,
        "skipped_seen": 0,
        "extracted": 0,
        "failed": 0,
        "error": None,
    }

    try:
        raw_bytes, _ = safe_fetch_bytes(
            feed_url,
            allowed_hosts=allowed_hosts,
            user_agent=extraction_cfg.get("user_agent", "NewsCasinoBot/1.0"),
            connect_timeout=float(extraction_cfg.get("connect_timeout_sec", 10)),
            read_timeout=float(extraction_cfg.get("read_timeout_sec", 15)),
            total_timeout=float(extraction_cfg.get("total_timeout_sec", 25)),
            max_redirects=int(extraction_cfg.get("max_redirects", 3)),
            max_bytes=int(extraction_cfg.get("max_feed_bytes", 5_242_880)),
            session=session,
        )
    except Exception as exc:
        metric["error"] = f"{type(exc).__name__}: fetch failed"
        return [], metric

    parsed = feedparser.parse(raw_bytes)
    candidates: list[CandidateArticle] = []
    next_id = id_start

    for entry in parsed.entries:
        if len(candidates) >= max_per_run:
            break
        raw_link = str(entry.get("link") or "").strip()
        raw_title = strip_html_text(str(entry.get("title") or ""))
        if not raw_link or not raw_title:
            continue

        try:
            canon_url = canonicalize_url(raw_link)
        except SSRFError:
            metric["failed"] += 1
            continue

        if is_seen_fn(canon_url):
            metric["skipped_seen"] += 1
            continue

        pub_ts = _entry_timestamp(entry, now_ts)
        if pub_ts is not None and pub_ts < age_cutoff:
            metric["skipped_old"] += 1
            continue
        effective_ts = pub_ts if pub_ts is not None else now_ts

        # Extract native RSS body/summary text.
        body_parts: list[str] = []
        if entry.get("content"):
            for item in entry["content"]:
                if isinstance(item, dict) and item.get("value"):
                    body_parts.append(strip_html_text(str(item["value"])))
        summary_text = strip_html_text(str(entry.get("summary") or ""))
        rss_body = max([summary_text, *body_parts], key=len, default="")
        teaser = rss_body[:320]

        candidates.append(
            CandidateArticle(
                candidate_id=f"c{next_id:03d}",
                feed_name=feed_name,
                topic=topic,
                canonical_url=canon_url,
                raw_title=raw_title[:220],
                rss_teaser=teaser,
                rss_body_text=rss_body,
                published_ts=effective_ts,
                allowed_hosts=allowed_hosts,
            )
        )
        next_id += 1
        metric["fetched"] += 1

    return candidates, metric


def extract_article_text(
    candidate: CandidateArticle,
    *,
    extraction_cfg: dict[str, Any],
    session: requests.Session | None = None,
) -> str | None:
    """2-tier extraction (RSS full text -> trafilatura), rejecting thin texts."""
    rss_threshold = int(extraction_cfg.get("rss_fulltext_threshold", 1500))
    min_chars = int(extraction_cfg.get("min_article_chars", 600))
    max_chars = int(extraction_cfg.get("max_article_chars", 6000))

    if len(candidate.rss_body_text) >= rss_threshold:
        return candidate.rss_body_text[:max_chars]

    extracted: str | None = None
    try:
        raw_bytes, final_url = safe_fetch_bytes(
            candidate.canonical_url,
            allowed_hosts=candidate.allowed_hosts,
            user_agent=extraction_cfg.get("user_agent", "NewsCasinoBot/1.0"),
            connect_timeout=float(extraction_cfg.get("connect_timeout_sec", 10)),
            read_timeout=float(extraction_cfg.get("read_timeout_sec", 15)),
            total_timeout=float(extraction_cfg.get("total_timeout_sec", 25)),
            max_redirects=int(extraction_cfg.get("max_redirects", 3)),
            max_bytes=int(extraction_cfg.get("max_article_bytes", 2_097_152)),
            session=session,
        )
        html_str = raw_bytes.decode("utf-8", errors="replace")
        extracted = trafilatura.extract(
            html_str,
            url=final_url,
            include_comments=False,
            include_tables=False,
            favor_precision=True,
        )
    except Exception:
        extracted = None

    best = (extracted or "").strip()
    if len(best) < len(candidate.rss_body_text):
        best = candidate.rss_body_text

    if len(best) < min_chars:
        return None
    return best[:max_chars]

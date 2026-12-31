"""SSRF-hardened RSS fetcher (IP-pinned against DNS rebinding), URL canonicalizer, and article extractor."""

from __future__ import annotations

import calendar
import html
import io
import ipaddress
import re
import socket
import ssl
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qsl, urlencode, urljoin, urlparse, urlunparse

import feedparser
import trafilatura
import urllib3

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
    try:
        parsed = urlparse(url.strip())
        port = parsed.port
    except ValueError as exc:
        raise SSRFError(f"Malformed URL: {exc}") from exc

    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        raise SSRFError(f"Unsupported URL scheme: {scheme!r}")
    if parsed.username or parsed.password:
        raise SSRFError("Credentials in URL are forbidden")
    if not parsed.hostname:
        raise SSRFError("URL missing hostname")
    if port is not None and port not in (80, 443):
        raise SSRFError(f"Non-standard port blocked: {port}")

    host = parsed.hostname.lower().rstrip(".")
    netloc = host
    if port and not ((scheme == "http" and port == 80) or (scheme == "https" and port == 443)):
        netloc = f"{host}:{port}"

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


def resolve_and_validate_target(url: str, allowed_hosts: tuple[str, ...] = ()) -> tuple[str, str]:
    """Validate URL syntax, host allowlist, and return (canonical_url, validated_public_ip)."""
    canon = canonicalize_url(url)
    parsed = urlparse(canon)
    host = (parsed.hostname or "").lower()

    if allowed_hosts:
        allowed_lower = {h.lower().rstrip(".") for h in allowed_hosts}
        if host not in allowed_lower:
            raise SSRFError(f"Host {host!r} not in allowed_hosts")

    try:
        ipaddress.ip_address(host)
        if not is_public_ip(host):
            raise SSRFError(f"Blocked non-public IP literal: {host}")
        return canon, host
    except ValueError:
        pass

    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise SSRFError(f"DNS lookup failed for {host}: {exc}") from exc

    if not infos:
        raise SSRFError(f"No DNS records returned for {host}")

    first_ip: str | None = None
    for _, _, _, _, sockaddr in infos:
        ip_str = sockaddr[0]
        if not is_public_ip(ip_str):
            raise SSRFError(f"Host {host!r} resolved to non-public IP {ip_str}")
        if first_ip is None:
            first_ip = ip_str

    assert first_ip is not None
    return canon, first_ip


def validate_url_target(url: str, allowed_hosts: tuple[str, ...] = ()) -> str:
    """Validate URL and return canonical URL (compat wrapper)."""
    canon, _ = resolve_and_validate_target(url, allowed_hosts=allowed_hosts)
    return canon


def _pinned_urllib3_request(
    url: str,
    *,
    pinned_ip: str,
    headers: dict[str, str],
    connect_timeout: float,
    read_timeout: float,
) -> urllib3.BaseHTTPResponse:
    """Connect directly to validated pinned_ip while preserving original Host header & TLS SNI."""
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    req_path = parsed.path or "/"
    if parsed.query:
        req_path = f"{req_path}?{parsed.query}"

    req_headers = dict(headers)
    req_headers["Host"] = host if port in (80, 443) else f"{host}:{port}"

    timeout = urllib3.Timeout(connect=connect_timeout, read=read_timeout)
    if parsed.scheme == "https":
        ctx = ssl.create_default_context()
        pool = urllib3.HTTPSConnectionPool(
            host=pinned_ip,
            port=port,
            maxsize=1,
            ssl_context=ctx,
            assert_hostname=host,
            server_hostname=host,
        )
    else:
        pool = urllib3.HTTPConnectionPool(host=pinned_ip, port=port, maxsize=1)

    # preload_content=False & retries=False ensure redirect bodies are NEVER buffered!
    resp = pool.urlopen(
        "GET",
        req_path,
        headers=req_headers,
        redirect=False,
        retries=False,
        preload_content=False,
        timeout=timeout,
    )
    # Attach pool so caller can cleanly close both response and pool.
    resp._nc_pool = pool  # type: ignore[attr-defined]
    return resp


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
    session: Any | None = None,
) -> tuple[bytes, str]:
    """Fetch a URL with IP-pinned SSRF checks on every redirect hop and streamed byte caps."""
    headers = {
        "User-Agent": user_agent,
        "Accept": "text/html,application/xml,application/rss+xml,*/*;q=0.8",
    }
    current_url = url
    deadline = time.monotonic() + total_timeout

    for hop in range(max_redirects + 1):
        canon_url, pinned_ip = resolve_and_validate_target(current_url, allowed_hosts=allowed_hosts)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(f"Fetch exceeded total deadline ({total_timeout}s)")

        c_to = min(connect_timeout, remaining)
        r_to = min(read_timeout, remaining)

        if session is not None:
            # Test double path (FakeSession in unit tests)
            resp = session.get(
                canon_url,
                headers=headers,
                timeout=(c_to, r_to),
                allow_redirects=False,
                stream=True,
            )
            status = resp.status_code
            resp_headers = resp.headers
            pool = None
        else:
            resp = _pinned_urllib3_request(
                canon_url,
                pinned_ip=pinned_ip,
                headers=headers,
                connect_timeout=c_to,
                read_timeout=r_to,
            )
            status = resp.status
            resp_headers = resp.headers
            pool = getattr(resp, "_nc_pool", None)

        try:
            if status in (301, 302, 303, 307, 308):
                location = resp_headers.get("Location") or resp_headers.get("location")
                if not location:
                    raise ValueError(f"Redirect {status} missing Location header")
                if hop >= max_redirects:
                    raise ValueError(f"Exceeded max redirects ({max_redirects})")
                current_url = urljoin(canon_url, location)
                continue

            if status >= 400:
                raise RuntimeError(f"HTTP {status}")

            chunks: list[bytes] = []
            total_read = 0

            def _get_response_sock() -> Any | None:
                conn_obj = getattr(resp, "_connection", None)
                sock = getattr(conn_obj, "sock", None)
                if sock is not None and hasattr(sock, "settimeout"):
                    return sock
                fp = getattr(resp, "_fp", None)
                for candidate in (
                    getattr(getattr(getattr(fp, "fp", None), "raw", None), "_sock", None),
                    getattr(getattr(fp, "raw", None), "_sock", None),
                    getattr(fp, "_sock", None),
                ):
                    if candidate is not None and hasattr(candidate, "settimeout"):
                        return candidate
                return None

            def _tighten_socket_timeout(rem: float) -> None:
                sock = _get_response_sock()
                if sock is not None:
                    try:
                        sock.settimeout(max(0.25, min(read_timeout, rem)))
                    except Exception:
                        pass

            if session is not None:
                for chunk in resp.iter_content(chunk_size=16384):
                    if time.monotonic() > deadline:
                        raise TimeoutError(f"Stream exceeded total deadline ({total_timeout}s)")
                    if not chunk:
                        continue
                    total_read += len(chunk)
                    if total_read > max_bytes:
                        raise FetchTooLargeError(f"Response exceeded {max_bytes} byte cap")
                    chunks.append(chunk)
            elif hasattr(resp, "read1"):
                # Use short single-recv read1() + per-read socket timeout clamping so a slow-drip
                # server can never hold a read open past total_timeout (F20).
                while True:
                    rem = deadline - time.monotonic()
                    if rem <= 0:
                        raise TimeoutError(f"Stream exceeded total deadline ({total_timeout}s)")
                    _tighten_socket_timeout(rem)
                    chunk = resp.read1(16384, decode_content=True)
                    if not chunk:
                        break
                    total_read += len(chunk)
                    if total_read > max_bytes:
                        raise FetchTooLargeError(f"Response exceeded {max_bytes} byte cap")
                    chunks.append(chunk)
            else:
                for chunk in resp.stream(16384, decode_content=True):
                    rem = deadline - time.monotonic()
                    if rem <= 0:
                        raise TimeoutError(f"Stream exceeded total deadline ({total_timeout}s)")
                    _tighten_socket_timeout(rem)
                    if not chunk:
                        continue
                    total_read += len(chunk)
                    if total_read > max_bytes:
                        raise FetchTooLargeError(f"Response exceeded {max_bytes} byte cap")
                    chunks.append(chunk)
            return b"".join(chunks), canon_url
        finally:
            if hasattr(resp, "release_conn"):
                resp.release_conn()
            if hasattr(resp, "close"):
                resp.close()
            if pool is not None:
                pool.close()

    raise ValueError("Redirect loop exhausted")


def strip_html_text(raw_html: str) -> str:
    if not raw_html:
        return ""
    text = _HTML_TAG_RE.sub(" ", raw_html)
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def _entry_timestamp(entry: Any, now_ts: int) -> int | None:
    """Return UTC Unix timestamp for an RSS entry, rejecting undated or >6h future entries."""
    for field_name in ("published_parsed", "updated_parsed"):
        parsed = entry.get(field_name)
        if parsed is not None:
            try:
                ts = int(calendar.timegm(parsed))
            except (TypeError, ValueError, OverflowError):
                continue
            # Reject bogus far-future timestamps (> 6h ahead) rather than clamping to now.
            if ts > now_ts + 21600:
                return None
            return ts
    return None


def fetch_feed_candidates(
    feed_cfg: dict[str, Any],
    *,
    now_ts: int,
    max_age_hours: int,
    is_seen_fn: Any,
    extraction_cfg: dict[str, Any],
    id_start: int = 1,
    session: Any | None = None,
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

    try:
        # Always pass BytesIO so feedparser can NEVER interpret raw_bytes as a local filename (F03).
        parsed = feedparser.parse(io.BytesIO(raw_bytes))
    except Exception as exc:
        metric["error"] = f"{type(exc).__name__}: parse failed"
        return [], metric

    entries = getattr(parsed, "entries", None) or []
    if getattr(parsed, "bozo", False) and not entries:
        bozo_exc = getattr(parsed, "bozo_exception", None)
        metric["error"] = f"Malformed feed: {type(bozo_exc).__name__ if bozo_exc else 'bozo'}"
        return [], metric

    candidates: list[CandidateArticle] = []
    next_id = id_start

    for entry in entries:
        if len(candidates) >= max_per_run:
            break
        raw_link = str(entry.get("link") or "").strip()
        raw_title = strip_html_text(str(entry.get("title") or ""))
        if not raw_link or not raw_title:
            continue

        # Enforce host allowlist + URL hygiene on EVERY candidate link upfront (F04, F08).
        try:
            canon_url = canonicalize_url(raw_link)
            host = (urlparse(canon_url).hostname or "").lower()
            if allowed_hosts:
                if host not in {h.lower().rstrip(".") for h in allowed_hosts}:
                    raise SSRFError(f"Article host {host!r} not in allowed_hosts")
            try:
                ipaddress.ip_address(host)
                if not is_public_ip(host):
                    raise SSRFError(f"Blocked non-public IP literal: {host}")
            except ValueError:
                pass
        except (SSRFError, ValueError):
            metric["failed"] += 1
            continue

        if is_seen_fn(canon_url):
            metric["skipped_seen"] += 1
            continue

        pub_ts = _entry_timestamp(entry, now_ts)
        if pub_ts is None or pub_ts < age_cutoff:
            metric["skipped_old"] += 1
            continue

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
                published_ts=pub_ts,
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
    session: Any | None = None,
) -> str | None:
    """2-tier extraction (RSS full text -> trafilatura), enforcing URL target safety on BOTH paths."""
    rss_threshold = int(extraction_cfg.get("rss_fulltext_threshold", 1500))
    min_chars = int(extraction_cfg.get("min_article_chars", 600))
    max_chars = int(extraction_cfg.get("max_article_chars", 6000))

    # Enforce host allowlist + public IP target validation BEFORE accepting either path (F04).
    try:
        validate_url_target(candidate.canonical_url, allowed_hosts=candidate.allowed_hosts)
    except (SSRFError, ValueError):
        return None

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
    except SSRFError:
        # Never fall back to RSS text if redirect/target failed SSRF checks!
        return None
    except Exception:
        extracted = None

    best = (extracted or "").strip()
    if len(best) < len(candidate.rss_body_text):
        best = candidate.rss_body_text

    if len(best) < min_chars:
        return None
    return best[:max_chars]

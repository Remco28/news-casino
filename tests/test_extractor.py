"""Unit tests for SSRF guards, URL canonicalization, and freshness cutoffs."""

import time
from email.utils import format_datetime
from datetime import datetime, timedelta, timezone

import pytest

from pipeline.extractor import (
    FetchTooLargeError,
    SSRFError,
    canonicalize_url,
    fetch_feed_candidates,
    is_public_ip,
    safe_fetch_bytes,
    validate_url_target,
)


def test_canonicalize_url_strips_tracking_and_fragment():
    url = "HTTPS://Example.COM/news/story/?utm_source=x&id=42&fbclid=abc#section"
    assert canonicalize_url(url) == "https://example.com/news/story?id=42"


def test_canonicalize_url_blocks_bad_schemes_creds_and_ports():
    for bad in (
        "file:///etc/passwd",
        "ftp://example.com/a",
        "https://user:pw@example.com/a",
        "https://example.com:8443/internal",
    ):
        with pytest.raises(SSRFError):
            canonicalize_url(bad)


def test_is_public_ip_rejects_private_loopback_link_local():
    assert is_public_ip("93.184.216.34")
    assert is_public_ip("2606:2800:220:1:248:1893:25c8:1946")
    for blocked in (
        "127.0.0.1",
        "10.0.0.5",
        "192.168.1.1",
        "169.254.169.254",
        "::1",
        "fe80::1",
        "fc00::1",
        "::ffff:127.0.0.1",
    ):
        assert not is_public_ip(blocked), f"Expected blocked: {blocked}"


def test_validate_url_target_enforces_allowed_hosts():
    with pytest.raises(SSRFError):
        validate_url_target("https://evil.example.org/x", allowed_hosts=("www.bbc.com",))


class _FakeResponse:
    def __init__(self, status_code: int, chunks: list[bytes], headers: dict[str, str] | None = None):
        self.status_code = status_code
        self._chunks = chunks
        self.headers = headers or {}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def iter_content(self, chunk_size: int = 16384):
        yield from self._chunks

    def close(self):
        pass


class _FakeSession:
    def __init__(self, responses: dict[str, _FakeResponse]):
        self._responses = responses

    def get(self, url, **kwargs):
        return self._responses[url]


def test_safe_fetch_blocks_redirect_to_localhost(monkeypatch):
    monkeypatch.setattr("pipeline.extractor.validate_url_target", lambda u, allowed_hosts=(): (
        (_ for _ in ()).throw(SSRFError("loopback")) if "127.0.0.1" in u else u
    ))
    sess = _FakeSession({
        "https://public.example/start": _FakeResponse(302, [], headers={"Location": "http://127.0.0.1/admin"}),
    })
    with pytest.raises(SSRFError):
        safe_fetch_bytes("https://public.example/start", session=sess)


def test_safe_fetch_enforces_streamed_byte_cap(monkeypatch):
    monkeypatch.setattr("pipeline.extractor.validate_url_target", lambda u, allowed_hosts=(): u)
    sess = _FakeSession({
        "https://public.example/big": _FakeResponse(200, [b"a" * 600, b"b" * 600]),
    })
    with pytest.raises(FetchTooLargeError):
        safe_fetch_bytes("https://public.example/big", max_bytes=1000, session=sess)


def test_fetch_feed_candidates_filters_old_and_seen(monkeypatch):
    now_dt = datetime.now(timezone.utc)
    now_ts = int(now_dt.timestamp())
    fresh_pub = format_datetime(now_dt - timedelta(hours=3))
    stale_pub = format_datetime(now_dt - timedelta(days=10))

    rss_xml = f"""<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0"><channel><title>Test Feed</title>
      <item>
        <title>Fresh Story Headline</title>
        <link>https://www.bbc.com/news/fresh?utm_source=rss</link>
        <pubDate>{fresh_pub}</pubDate>
        <description>Fresh summary text.</description>
      </item>
      <item>
        <title>Already Seen Story</title>
        <link>https://www.bbc.com/news/seen</link>
        <pubDate>{fresh_pub}</pubDate>
        <description>Seen summary text.</description>
      </item>
      <item>
        <title>Old Ten-Day Story</title>
        <link>https://www.bbc.com/news/old</link>
        <pubDate>{stale_pub}</pubDate>
        <description>Old summary text.</description>
      </item>
    </channel></rss>""".encode("utf-8")

    monkeypatch.setattr("pipeline.extractor.safe_fetch_bytes", lambda *a, **k: (rss_xml, "https://feeds.bbci.co.uk/news/world/rss.xml"))

    feed_cfg = {
        "name": "BBC World",
        "url": "https://feeds.bbci.co.uk/news/world/rss.xml",
        "topic": "World",
        "max_per_run": 5,
        "allowed_hosts": ["feeds.bbci.co.uk", "www.bbc.com"],
    }
    cands, metric = fetch_feed_candidates(
        feed_cfg,
        now_ts=now_ts,
        max_age_hours=72,
        is_seen_fn=lambda u: u == "https://www.bbc.com/news/seen",
        extraction_cfg={},
    )
    assert len(cands) == 1
    assert cands[0].canonical_url == "https://www.bbc.com/news/fresh"
    assert metric["skipped_seen"] == 1
    assert metric["skipped_old"] == 1

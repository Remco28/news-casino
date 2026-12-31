"""Unit tests for SSRF guards, URL canonicalization, and freshness cutoffs."""

import time
from email.utils import format_datetime
from datetime import datetime, timedelta, timezone

import pytest

from pipeline.extractor import (
    CandidateArticle,
    FetchTooLargeError,
    SSRFError,
    canonicalize_url,
    extract_article_text,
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


class _FakeUrllib3Response:
    def __init__(self, status: int, chunks: list[bytes], headers: dict[str, str] | None = None):
        self.status = status
        self._chunks = chunks
        self.headers = headers or {}
        self.stream_read = False

    def stream(self, amt: int = 16384, decode_content: bool = True):
        self.stream_read = True
        yield from self._chunks

    def release_conn(self):
        pass

    def close(self):
        pass


class _FakePool:
    def __init__(self, resp: _FakeUrllib3Response, recorded_calls: list[dict]):
        self._resp = resp
        self._recorded = recorded_calls

    def request(self, method, target, **kwargs):
        self._recorded.append({"method": method, "target": target, **kwargs})
        return self._resp

    def close(self):
        pass


def test_safe_fetch_blocks_redirect_to_localhost_and_skips_redirect_body(monkeypatch):
    def fake_resolve(u, allowed_hosts=()):
        if "127.0.0.1" in u:
            raise SSRFError("loopback")
        return u, "93.184.216.34"

    redirect_resp = _FakeUrllib3Response(
        302,
        [b"HUGE REDIRECT BODY"],
        headers={"Location": "http://127.0.0.1/admin"},
    )
    recorded: list[dict] = []

    def fake_pinned(url, *, pinned_ip, headers, connect_timeout, read_timeout):
        recorded.append({"url": url, "pinned_ip": pinned_ip, "headers": headers})
        return redirect_resp

    monkeypatch.setattr("pipeline.extractor.resolve_and_validate_target", fake_resolve)
    monkeypatch.setattr("pipeline.extractor._pinned_urllib3_request", fake_pinned)

    with pytest.raises(SSRFError):
        safe_fetch_bytes("https://public.example/start")
    assert not redirect_resp.stream_read
    assert recorded[0]["pinned_ip"] == "93.184.216.34"


def test_safe_fetch_enforces_streamed_byte_cap(monkeypatch):
    resp = _FakeUrllib3Response(200, [b"a" * 600, b"b" * 600])
    monkeypatch.setattr(
        "pipeline.extractor.resolve_and_validate_target",
        lambda u, allowed_hosts=(): (u, "93.184.216.34"),
    )
    monkeypatch.setattr(
        "pipeline.extractor._pinned_urllib3_request",
        lambda *a, **k: resp,
    )
    with pytest.raises(FetchTooLargeError):
        safe_fetch_bytes("https://public.example/big", max_bytes=1000)


def test_fetch_feed_candidates_filters_old_undated_future_malformed_and_offhost(monkeypatch, tmp_path):
    now_dt = datetime.now(timezone.utc)
    now_ts = int(now_dt.timestamp())
    fresh_pub = format_datetime(now_dt - timedelta(hours=3))
    stale_pub = format_datetime(now_dt - timedelta(days=10))
    future_pub = format_datetime(now_dt + timedelta(hours=24))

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
      <item>
        <title>Undated Story</title>
        <link>https://www.bbc.com/news/undated</link>
        <description>Missing pubDate must be rejected.</description>
      </item>
      <item>
        <title>Far Future Story</title>
        <link>https://www.bbc.com/news/future</link>
        <pubDate>{future_pub}</pubDate>
        <description>Future pubDate must be rejected.</description>
      </item>
      <item>
        <title>Malformed Port Story</title>
        <link>https://www.bbc.com:notaport/news/bad</link>
        <pubDate>{fresh_pub}</pubDate>
        <description>Bad port must not crash feed.</description>
      </item>
      <item>
        <title>Offhost Evil Story</title>
        <link>https://evil.example.org/phish</link>
        <pubDate>{fresh_pub}</pubDate>
        <description>{"Long full text payload " * 120}</description>
      </item>
    </channel></rss>""".encode("utf-8")

    monkeypatch.setattr("pipeline.extractor.safe_fetch_bytes", lambda *a, **k: (rss_xml, "https://feeds.bbci.co.uk/news/world/rss.xml"))
    monkeypatch.setattr(
        "pipeline.extractor.resolve_and_validate_target",
        lambda u, allowed_hosts=(): (
            (_ for _ in ()).throw(SSRFError("offhost"))
            if "evil.example.org" in u
            else (canonicalize_url(u), "93.184.216.34")
        ),
    )

    feed_cfg = {
        "name": "BBC World",
        "url": "https://feeds.bbci.co.uk/news/world/rss.xml",
        "topic": "World",
        "max_per_run": 10,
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
    assert metric["skipped_old"] == 3  # stale + undated + future
    assert metric["error"] is None

    # F03: feedparser must NEVER open a local file path when feed body contains a filename.
    secret_feed = tmp_path / "local_secret.xml"
    secret_feed.write_text(
        "<rss version='2.0'><channel><item><title>LOCAL_SECRET_FILE</title>"
        f"<link>https://www.bbc.com/news/leak</link><pubDate>{fresh_pub}</pubDate>"
        "</item></channel></rss>",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "pipeline.extractor.safe_fetch_bytes",
        lambda *a, **k: (str(secret_feed).encode("utf-8"), "https://feeds.bbci.co.uk/news/world/rss.xml"),
    )
    cands_secret, secret_metric = fetch_feed_candidates(
        feed_cfg, now_ts=now_ts, max_age_hours=72, is_seen_fn=lambda _: False, extraction_cfg={}
    )
    assert cands_secret == []
    # F17: Malformed / bozo feed with 0 entries must record a non-null error!
    assert secret_metric["error"] is not None


def test_safe_fetch_enforces_slow_drip_deadline_and_tightens_socket_timeout(monkeypatch):
    timeouts_seen: list[float] = []

    class _FakeSock:
        def settimeout(self, t: float):
            timeouts_seen.append(t)

    class _SlowDripResp:
        status = 200
        headers: dict[str, str] = {}
        _connection = type("_Conn", (), {"sock": _FakeSock()})()

        def read1(self, amt: int = 16384, decode_content: bool = True) -> bytes:
            time.sleep(0.08)
            return b"x"

        def release_conn(self):
            pass

        def close(self):
            pass

    monkeypatch.setattr(
        "pipeline.extractor.resolve_and_validate_target",
        lambda u, allowed_hosts=(): (u, "93.184.216.34"),
    )
    monkeypatch.setattr(
        "pipeline.extractor._pinned_urllib3_request",
        lambda *a, **k: _SlowDripResp(),
    )
    start = time.monotonic()
    with pytest.raises(TimeoutError):
        safe_fetch_bytes("https://public.example/slow", read_timeout=5.0, total_timeout=0.15)
    elapsed = time.monotonic() - start
    assert elapsed < 1.0
    assert timeouts_seen and timeouts_seen[0] <= 0.3


def test_extract_article_text_blocks_rss_fallback_on_ssrf(monkeypatch):
    monkeypatch.setattr(
        "pipeline.extractor.validate_url_target",
        lambda u, allowed_hosts=(): (_ for _ in ()).throw(SSRFError("off-host")),
    )
    cand = CandidateArticle(
        candidate_id="C1",
        feed_name="BBC World",
        topic="World",
        canonical_url="https://evil.example.org/story",
        raw_title="Offhost RSS Injection",
        rss_teaser="Short teaser",
        rss_body_text="Long injected article text " * 120,
        published_ts=1798617600,
        allowed_hosts=("www.bbc.com",),
    )
    assert extract_article_text(cand, extraction_cfg={}) is None

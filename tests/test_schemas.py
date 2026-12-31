"""Unit tests for schemas, ASCII/currency normalization, and secret scanning."""

from pipeline.schemas import (
    MAX_BLURB_LEN,
    MAX_HEADLINE_LEN,
    is_safe_http_url,
    scan_for_secrets,
    to_plain_ascii,
    truncate_clean,
    validate_and_sanitize_story,
)


def test_currency_fractions_and_punctuation_preserved_in_ascii():
    raw = "UK pledges £5bn, €12m, ₹500; dose 5µg (≥ 5%) and rates rose 1¼% to 1٫5% and 3½% — ‘bold’ plan for Łódź & Malmö…"
    out = to_plain_ascii(raw)
    assert "GBP 5bn" in out
    assert "EUR 12m" in out
    assert "INR 500" in out
    assert "5ug" in out
    assert ">= 5%" in out
    assert "1 1/4%" in out
    assert "1.5%" in out
    assert "3 1/2%" in out
    assert "114%" not in out
    assert "15%" not in out
    assert "5g" not in out
    assert "Lodz" in out
    assert "Malmo" in out
    assert "'" in out
    assert "..." in out
    assert all(32 <= ord(c) <= 126 for c in out)


def test_validate_story_rejects_unmapped_numeric_unicode():
    raw = {
        "topic": "Business",
        "headline": "Central Bank Adjusts Key Lending Rate",
        "blurb": (
            "Central bank officials raised the overnight benchmark by 50 basis points in ₮200 "
            "liquidity operations across commercial clearing houses on Tuesday afternoon."
        ),
        "body": [
            "Central bank officials raised the overnight benchmark by 50 basis points on Tuesday.",
            "Commercial clearing houses reported normal settlement volumes after the announcement.",
        ],
    }
    clean, errors = validate_and_sanitize_story(
        raw,
        fallback_topic="Business",
        sources=[{"name": "BBC Business", "url": "https://www.bbc.com/news/biz-1"}],
    )
    assert clean is None
    assert any("unmapped" in e.lower() for e in errors)


def test_truncate_clean_prefers_sentence_boundary():
    text = (
        "NASA scientists confirmed organic carbon molecules in Martian delta rock. "
        "The finding does not prove past life, as non-biological chemistry can form these compounds. "
        "Additional spectroscopy tests will run next month."
    )
    out = truncate_clean(text, 180)
    assert len(out) <= 180
    assert out.endswith(".")
    assert "spectroscopy" not in out


def test_url_safety_blocks_javascript_and_credentials():
    assert is_safe_http_url("https://www.bbc.com/news/world-123")
    assert not is_safe_http_url("javascript:alert(1)")
    assert not is_safe_http_url("data:text/html,<script>alert(1)</script>")
    assert not is_safe_http_url("https://user:pass@example.com/a")
    assert not is_safe_http_url("file:///etc/passwd")


def test_secret_scanner_blocks_leaks():
    assert scan_for_secrets("Contact frank@example.com for details")
    assert scan_for_secrets("Found key at /home/frank/.ssh/id_ed25519")
    assert scan_for_secrets("-----BEGIN OPENSSH PRIVATE KEY-----")
    assert not scan_for_secrets("Officials met in Geneva on Tuesday to discuss rail policy.")


def test_validate_and_sanitize_story_enforces_limits_and_server_sources():
    raw = {
        "topic": "Science",
        "headline": "European Space Agency Approves €2.4bn Lunar Relay Satellite Network",
        "blurb": "The European Space Agency approved €2.4bn for a lunar communications constellation on Tuesday. Engineers said the three-satellite relay will support south-pole rovers starting in 2029.",
        "body": [
            "The European Space Agency approved €2.4bn for a lunar communications constellation on Tuesday.",
            "Engineers said the relay will link south-pole surface missions with ground stations.",
        ],
    }
    sources = [
        {"name": "BBC Science", "url": "https://www.bbc.com/news/science-lunar"},
        {"name": "Evil", "url": "javascript:alert(1)"},
    ]
    clean, errors = validate_and_sanitize_story(raw, fallback_topic="Science", sources=sources)
    assert errors == []
    assert clean is not None
    assert len(clean["headline"]) <= MAX_HEADLINE_LEN
    assert len(clean["blurb"]) <= MAX_BLURB_LEN
    assert "EUR 2.4bn" in clean["blurb"]
    assert clean["sources"] == [{"name": "BBC Science", "url": "https://www.bbc.com/news/science-lunar"}]


def test_validate_story_rejects_secret_leak():
    raw = {
        "topic": "Tech",
        "headline": "Server Update Released Today",
        "blurb": (
            "A leaked file from /home/frank/.codex/auth.json appeared in a public diagnostics "
            "report published by security researchers on Tuesday afternoon in London."
        ),
        "body": [
            "A leaked file from /home/frank/.codex/auth.json appeared in a report.",
            "Security teams revoked the exposed credentials shortly after disclosure.",
        ],
    }
    clean, errors = validate_and_sanitize_story(
        raw,
        fallback_topic="Tech",
        sources=[{"name": "Ars", "url": "https://arstechnica.com/test"}],
    )
    assert clean is None
    assert any("secret/PII" in e for e in errors)


def test_validate_story_scans_long_web_headline_and_source_urls():
    # Secret sits past the 55-char Playdate headline truncation cutoff.
    raw = {
        "topic": "Tech",
        "headline": "Regional Power Grid Maintenance Schedule Released For /home/frank/.ssh/id_ed25519",
        "blurb": (
            "Grid operators published their spring maintenance timetable on Tuesday morning "
            "covering three coastal substations across northern New Jersey and southern New York."
        ),
        "body": [
            "Grid operators published their spring maintenance timetable on Tuesday morning.",
            "Work crews will isolate backup transformers overnight to avoid service disruptions.",
        ],
    }
    clean, errors = validate_and_sanitize_story(
        raw,
        fallback_topic="Tech",
        sources=[{"name": "Ars", "url": "https://arstechnica.com/grid"}],
    )
    assert clean is None
    assert any("secret/PII" in e for e in errors)

    # Secret inside percent-encoded canonicalized source URL must ALSO be blocked (F01).
    clean_raw = {**raw, "headline": "Regional Power Grid Maintenance Schedule Released"}
    clean2, errors2 = validate_and_sanitize_story(
        clean_raw,
        fallback_topic="Tech",
        sources=[{"name": "Ars", "url": "https://arstechnica.com/leak?email=frank%40example.com"}],
    )
    assert clean2 is None
    assert any("secret/PII" in e for e in errors2)


def test_validate_story_enforces_min_blurb_body_paragraphs_and_no_urls():
    base_sources = [{"name": "BBC World", "url": "https://www.bbc.com/news/world-1"}]

    # Blurb too short (< 120 chars) and 1-paragraph body
    short_raw = {
        "topic": "World",
        "headline": "Council Approves Budget Measure",
        "blurb": "The council approved the annual measure on Tuesday by a 9-2 vote.",
        "body": ["Only one paragraph here."],
    }
    clean, errors = validate_and_sanitize_story(short_raw, fallback_topic="World", sources=base_sources)
    assert clean is None
    assert any("blurb shorter than" in e for e in errors)
    assert any("2 to 4 paragraphs" in e for e in errors)

    # Raw URL and scheme-less www. URL embedded in body (F33)
    url_raw = {
        "topic": "World",
        "headline": "Council Approves Budget Measure",
        "blurb": (
            "The regional council approved its annual infrastructure spending measure on Tuesday "
            "by a 9-2 vote, directing funds toward bridge repairs and transit signaling upgrades."
        ),
        "body": [
            "The regional council approved its annual spending measure on Tuesday by a 9-2 vote.",
            "Full tables were posted at www.example.com/budget-2026 for public inspection.",
        ],
    }
    clean2, errors2 = validate_and_sanitize_story(url_raw, fallback_topic="World", sources=base_sources)
    assert clean2 is None
    assert any("URL embedded in body" in e for e in errors2)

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


def test_currency_and_punctuation_preserved_in_ascii():
    raw = "UK pledges £5bn and €12m — ‘bold’ plan for Łódź & Malmö…"
    out = to_plain_ascii(raw)
    assert "GBP 5bn" in out
    assert "EUR 12m" in out
    assert "Lodz" in out
    assert "Malmo" in out
    assert "'" in out
    assert "..." in out
    assert all(32 <= ord(c) <= 126 for c in out)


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
        "blurb": "A leaked file from /home/frank/.codex/auth.json appeared in a report on Tuesday afternoon.",
        "body": ["A leaked file from /home/frank/.codex/auth.json appeared in a report."],
    }
    clean, errors = validate_and_sanitize_story(
        raw,
        fallback_topic="Tech",
        sources=[{"name": "Ars", "url": "https://arstechnica.com/test"}],
    )
    assert clean is None
    assert any("secret/PII" in e for e in errors)

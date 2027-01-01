"""Contract & stress tests across all shared fixtures and Playdate logic invariants."""

from __future__ import annotations

import json
import pathlib
import re

from pipeline.schemas import CANONICAL_TOPICS, MAX_BLURB_LEN, MAX_HEADLINE_LEN, MAX_SOURCES_LEN, STORY_ID_RE

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
FIXTURES_DIR = REPO_ROOT / "fixtures"
LOGIC_LUA = REPO_ROOT / "playdate" / "source" / "logic.lua"


def _validate_playdate_fixture(path: pathlib.Path, expected_count: int, max_bytes: int) -> dict:
    raw = path.read_bytes()
    assert len(raw) <= max_bytes, f"{path.name} size {len(raw)} exceeds {max_bytes}"
    data = json.loads(raw.decode("utf-8"))
    assert data["schema_version"] == 1
    assert data["topics"] == list(CANONICAL_TOPICS)
    stories = data["stories"]
    assert len(stories) == expected_count

    seen_ids: set[str] = set()
    for s in stories:
        sid = s["id"]
        assert STORY_ID_RE.match(sid), f"Bad ID: {sid}"
        assert sid not in seen_ids, f"Duplicate ID: {sid}"
        seen_ids.add(sid)

        assert s["topic"] in CANONICAL_TOPICS
        assert 8 <= len(s["headline"]) <= MAX_HEADLINE_LEN
        assert 200 <= len(s["blurb"]) <= MAX_BLURB_LEN
        assert 1 <= len(s["sources"]) <= MAX_SOURCES_LEN

        # Strict printable ASCII for Playdate bitmap fonts.
        for field in ("headline", "blurb", "sources", "topic"):
            assert all(32 <= ord(c) <= 126 for c in s[field]), f"Non-ASCII in {field}: {s[field]!r}"

        # QR URL must stay compact (<= 60 chars -> low-density QR).
        qr_url = f"{data['web_base_url']}#{sid}"
        assert len(qr_url) <= 60
    return data


def test_daily_30_fixture_has_30_unique_stories_balanced_across_6_topics():
    data = _validate_playdate_fixture(FIXTURES_DIR / "daily-30.json", expected_count=30, max_bytes=30_000)
    headlines = [s["headline"] for s in data["stories"]]
    assert len(set(headlines)) == 30
    by_topic: dict[str, int] = {}
    for s in data["stories"]:
        by_topic[s["topic"]] = by_topic.get(s["topic"], 0) + 1
    assert set(by_topic.keys()) == set(CANONICAL_TOPICS)
    assert all(c == 5 for c in by_topic.values())


def test_stress_420_fixture_stays_well_under_playdate_budget():
    data = _validate_playdate_fixture(FIXTURES_DIR / "stress-420.json", expected_count=420, max_bytes=350_000)
    # Must span multiple days so Today's Wire vs Back Issues can be exercised at full scale.
    dates = {s["edition_date"] for s in data["stories"]}
    assert len(dates) >= 10


def test_edge_fixtures_valid():
    one = _validate_playdate_fixture(FIXTURES_DIR / "edge-1story.json", expected_count=1, max_bytes=4_000)
    assert one["stories"][0]["topic"] == "Science"
    assert "Antarctic" in one["stories"][0]["headline"] or "Ice" in one["stories"][0]["headline"]

    data = _validate_playdate_fixture(FIXTURES_DIR / "edge-1topic.json", expected_count=8, max_bytes=12_000)
    assert {s["topic"] for s in data["stories"]} == {"Tech"}
    assert "Pacific Nations" not in data["stories"][0]["headline"]


def test_lua_craps_2d6_odds_match_volume_tiers():
    src = LOGIC_LUA.read_text(encoding="utf-8")
    block_m = re.search(r"Logic\.CRAPS_SUM_TO_TOPIC\s*=\s*\{(.*?)\}", src, re.S)
    assert block_m, "CRAPS_SUM_TO_TOPIC table missing in logic.lua"
    entries = dict(
        (int(k), v)
        for k, v in re.findall(r"\[(\d+)\]\s*=\s*\"([A-Za-z]+)\"", block_m.group(1))
    )
    assert set(entries.keys()) == set(range(2, 13))

    ways_for_sum = {2: 1, 3: 2, 4: 3, 5: 4, 6: 5, 7: 6, 8: 5, 9: 4, 10: 3, 11: 2, 12: 1}
    topic_ways: dict[str, int] = {}
    for total, topic in entries.items():
        topic_ways[topic] = topic_ways.get(topic, 0) + ways_for_sum[total]

    assert sum(topic_ways.values()) == 36
    assert topic_ways == {
        "World": 8,
        "Politics": 8,
        "Tech": 7,
        "Business": 4,
        "Science": 4,
        "Local": 3,
        "Wildcard": 2,
    }

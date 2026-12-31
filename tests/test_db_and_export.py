"""Unit tests for SQLite archive, fail-closed init, expiry, export/publish guards, and orchestrator."""

import json
import pathlib
import sqlite3

import pytest

from pipeline import db
from pipeline.extractor import CandidateArticle
from pipeline.fetch_and_build import cmd_generate, cmd_publish, export_site
from pipeline.llm_adapter import LLMAuthError, LLMError


def _insert_dummy_stories(conn, count: int, base_ts: int, *, prefix: str = "s") -> None:
    for i in range(count):
        sid = db.generate_story_id(conn, base_ts, [f"https://example.com/{prefix}-{i}"])
        db.insert_story(
            conn,
            story_id=sid,
            now_ts=base_ts - i * 60,
            retention_days=14,
            topic="Science",
            headline=f"Science Wire Report Number {i + 1}",
            web_headline=f"Science Wire Report Number {i + 1}",
            blurb=(
                "Researchers confirmed repeatable test results across three European laboratories "
                "on Tuesday afternoon. Full measurement logs were published openly for peer review."
            ),
            body=[
                "Researchers confirmed repeatable test results in Geneva on Tuesday.",
                "Full measurement logs were published openly for independent peer review.",
            ],
            sources=[{"name": "Quanta", "url": f"https://www.quantamagazine.org/{prefix}-{i}"}],
            sources_label="Quanta",
            rank=i + 1,
        )
    conn.commit()


def test_open_existing_db_fails_closed_on_missing_zero_byte_or_empty_schema(tmp_path: pathlib.Path):
    with pytest.raises(db.ArchiveNotInitializedError):
        db.open_existing_db(tmp_path)

    # F05: 0-byte file must NOT silently initialize!
    (tmp_path / "news.sqlite3").write_bytes(b"")
    with pytest.raises(db.ArchiveNotInitializedError):
        db.open_existing_db(tmp_path)

    # Valid SQLite file lacking schema / initialized_at must also fail closed.
    conn = sqlite3.connect(str(tmp_path / "news.sqlite3"))
    conn.execute("CREATE TABLE other(x INT)")
    conn.commit()
    conn.close()
    with pytest.raises(db.ArchiveNotInitializedError):
        db.open_existing_db(tmp_path)

    # F05: Orphaned foreign-key row fails open_existing_db integrity check!
    fk_dir = tmp_path / "fk_bad"
    fk_conn = db.init_db(fk_dir)
    fk_conn.execute("PRAGMA foreign_keys=OFF")
    fk_conn.execute(
        "INSERT INTO story_sources(story_id, source_name, canonical_url) VALUES('missing-id', 'BBC', 'https://www.bbc.com/x')"
    )
    fk_conn.commit()
    fk_conn.close()
    with pytest.raises(db.ArchiveNotInitializedError, match="foreign_key_check"):
        db.open_existing_db(fk_dir)


def test_story_persistence_expiry_drop_guard_and_outage_recovery(tmp_path: pathlib.Path, monkeypatch):
    state_dir = tmp_path / "state"
    out_dir = tmp_path / "site_build"
    monkeypatch.setattr("pipeline.fetch_and_build.REPO_ROOT", tmp_path)

    conn = db.init_db(state_dir)
    now_ts = 1798617600  # 2026-12-30 08:00:00 UTC

    # Insert 11 unexpired stories and 1 expired story.
    _insert_dummy_stories(conn, 11, now_ts, prefix="live")
    old_ts = now_ts - 15 * 86400
    expired_id = db.generate_story_id(conn, old_ts, ["https://example.com/old"])
    db.insert_story(
        conn,
        story_id=expired_id,
        now_ts=old_ts,
        retention_days=14,
        topic="World",
        headline="Expired Two Weeks Ago Story",
        web_headline="Expired Two Weeks Ago Story",
        blurb="This story expired before today and must not appear in exports.",
        body=["Expired paragraph one.", "Expired paragraph two."],
        sources=[{"name": "BBC", "url": "https://www.bbc.com/old"}],
        sources_label="BBC",
        rank=1,
    )
    conn.commit()

    cfg = {
        "settings": {
            "state_dir": "state",
            "output_dir": "site_build",
            "retention_days": 14,
            "web_base_url": "https://remco28.github.io/news-casino/",
            "max_playdate_stories": 450,
            "max_playdate_bytes": 350000,
        },
        "publishing": {
            "git_remote_url": "git@github.com:Remco28/news-casino.git",
            "max_story_drop_ratio": 0.5,
        },
    }

    info = export_site(conn, cfg, now_ts=now_ts)
    assert info["active_stories"] == 11
    assert (out_dir / "edition_meta.json").exists()

    # Mark rev 1 as actually published so drop guard anchors to it.
    db.mark_edition_published(conn, info["rev"], now_ts)

    pd_data = json.loads((out_dir / "playdate.json").read_text(encoding="utf-8"))
    web_data = json.loads((out_dir / "web.json").read_text(encoding="utf-8"))
    assert pd_data["schema_version"] == 1
    assert len(pd_data["stories"]) == 11
    assert len(web_data["order"]) == 11
    assert expired_id not in web_data["stories"]

    # L01: Drop from 11 -> 5 (54.5% drop) MUST be refused by drop guard!
    conn.execute("DELETE FROM stories WHERE id NOT IN (SELECT id FROM stories WHERE expires_at > ? LIMIT 5)", (now_ts,))
    conn.commit()
    with pytest.raises(RuntimeError, match="drop guard"):
        export_site(conn, cfg, now_ts=now_ts)

    # F16: After a 14-day outage, natural expiry reduces expected baseline to 0 so 30-story recovery succeeds.
    recovery_ts = now_ts + 14 * 86400 + 3600
    _insert_dummy_stories(conn, 10, recovery_ts, prefix="rec")
    rec_info = export_site(conn, cfg, now_ts=recovery_ts)
    assert rec_info["active_stories"] == 10

    # F16: Uneven outage recovery — 15 older stories + 1 newer story published, then 5d later
    # the 15 older stories have expired -> exact expiry baseline is 1, so a 10-story recovery succeeds!
    uneven_dir = tmp_path / "uneven"
    uconn = db.init_db(uneven_dir)
    u_now = 1798617600
    _insert_dummy_stories(uconn, 15, u_now - 10 * 86400, prefix="old15")
    _insert_dummy_stories(uconn, 1, u_now, prefix="new1")
    u_cfg = {**cfg, "settings": {**cfg["settings"], "state_dir": "uneven", "output_dir": "uneven_out"}}
    u_info = export_site(uconn, u_cfg, now_ts=u_now)
    db.mark_edition_published(uconn, u_info["rev"], u_now)
    # 5 days later: all 15 old stories expired (15d old); only 1 from prior edition survives.
    # Add 5 fresh stories -> total 6 active (below linear estimate, but above exact surviving baseline 1!).
    later_ts = u_now + 5 * 86400
    _insert_dummy_stories(uconn, 5, later_ts, prefix="rec5")
    u_rec = export_site(uconn, u_cfg, now_ts=later_ts)
    assert u_rec["active_stories"] == 6
    uconn.close()

    # F05: Unattended 0-story export is refused without force_drop_guard.
    conn.execute("DELETE FROM stories")
    conn.commit()
    with pytest.raises(RuntimeError, match="0 active stories"):
        export_site(conn, cfg, now_ts=recovery_ts)

    conn.close()


def test_publish_refuses_synthetic_db_and_tampered_artifacts(tmp_path: pathlib.Path, monkeypatch):
    state_dir = tmp_path / "state"
    out_dir = tmp_path / "site_build"
    monkeypatch.setattr("pipeline.fetch_and_build.REPO_ROOT", tmp_path)

    conn = db.init_db(state_dir)
    now_ts = 1798617600
    _insert_dummy_stories(conn, 4, now_ts, prefix="pub")
    cfg = {
        "settings": {"state_dir": "state", "output_dir": "site_build"},
        "publishing": {"git_remote_url": "git@github.com:Remco28/news-casino.git"},
    }
    export_site(conn, cfg, now_ts=now_ts)
    (out_dir / "index.html").write_text("<html></html>", encoding="utf-8")

    # F06: Synthetic DB cannot be published.
    db.mark_synthetic_db(conn)
    with pytest.raises(RuntimeError, match="synthetic"):
        cmd_publish(cfg)

    # Remove synthetic flag; tamper web.json -> F15 digest verification must refuse!
    conn.execute("DELETE FROM meta WHERE key = 'synthetic'")
    conn.commit()
    conn.close()
    (out_dir / "web.json").write_text('{"generated_at": 1, "stories": {}}', encoding="utf-8")
    with pytest.raises(RuntimeError, match="web.json SHA-256 mismatch"):
        cmd_publish(cfg)


def test_seen_url_renewal_updates_timestamp_and_survives_prune(tmp_path: pathlib.Path):
    conn = db.init_db(tmp_path)
    old_ts = 1700000000
    new_ts = old_ts + 200 * 86400
    db.mark_url_seen(conn, "https://example.com/a", "Feed1", old_ts, status="published")
    db.mark_url_seen(conn, "https://example.com/a", "Feed1", new_ts, status="published")
    conn.commit()
    deleted = db.prune_seen_urls(conn, new_ts + 86400, history_days=180)
    assert deleted == 0
    assert db.is_url_seen(conn, "https://example.com/a", new_ts - 86400)
    conn.close()


def test_generate_dedupes_overlapping_feeds_enforces_worker_and_handles_outages(tmp_path: pathlib.Path, monkeypatch):
    state_dir = tmp_path / "state"
    out_dir = tmp_path / "site_build"
    monkeypatch.setattr("pipeline.fetch_and_build.REPO_ROOT", tmp_path)

    conn = db.init_db(state_dir)
    now_ts = 1798617600
    _insert_dummy_stories(conn, 5, now_ts, prefix="seed")
    cfg = {
        "settings": {
            "state_dir": "state",
            "output_dir": "site_build",
            "target_daily_stories": 5,
            "retention_days": 14,
            "max_run_seconds": 600,
        },
        "llm": {"provider": "claude_cli", "worker_user": None, "max_consecutive_failures": 3, "allow_single_retry": True},
        "extraction": {},
        "publishing": {"git_remote_url": "git@github.com:Remco28/news-casino.git", "max_story_drop_ratio": 0.5},
    }
    info1 = export_site(conn, cfg, now_ts=now_ts)
    db.mark_edition_published(conn, info1["rev"], now_ts)
    (out_dir / "index.html").write_text("<html></html>", encoding="utf-8")
    orig_playdate = (out_dir / "playdate.json").read_text(encoding="utf-8")
    conn.close()

    # F10: Production generate requires isolated worker by default when worker_user is unset.
    with pytest.raises(RuntimeError, match="Isolated worker required"):
        cmd_generate(cfg, {"feeds": []})

    # F17: All feeds failing records status="error", preserves last *published* playdate.json, updates status.json.
    def fake_fail_feed(feed, **kwargs):
        return [], {"name": feed["name"], "topic": feed["topic"], "fetched": 0, "skipped_seen": 0, "skipped_old": 0, "extracted": 0, "failed": 0, "error": "DNS fail"}

    monkeypatch.setattr("pipeline.fetch_and_build.fetch_feed_candidates", fake_fail_feed)
    res_outage = cmd_generate(
        cfg,
        {"feeds": [{"name": "BBC", "topic": "World", "url": "https://feeds.bbci.co.uk/rss.xml"}]},
        provider_override="mock",
    )
    assert res_outage["status"] == "error"
    assert res_outage["status_only_publishable"] is True
    assert (out_dir / "playdate.json").read_text(encoding="utf-8") == orig_playdate
    status_doc = json.loads((out_dir / "status.json").read_text(encoding="utf-8"))
    assert status_doc["status"] == "error"

    # R4: If an unpushed pending export exists in site_build (without published snapshot),
    # a subsequent outage must NOT mark that unpushed pending export publishable!
    r4_conn = db.open_existing_db(state_dir)
    _insert_dummy_stories(r4_conn, 2, now_ts + 3600, prefix="pending")
    export_site(r4_conn, cfg, now_ts=now_ts + 3600)
    r4_conn.close()
    res_outage_r4 = cmd_generate(
        cfg,
        {"feeds": [{"name": "BBC", "topic": "World", "url": "https://feeds.bbci.co.uk/rss.xml"}]},
        provider_override="mock",
    )
    assert res_outage_r4["status"] == "error"
    assert res_outage_r4["status_only_publishable"] is False

    # F18: Shared breaker counts Pass 1 + Pass 2 provider failures together (max 3 total calls, NOT 5!).
    class _AlwaysFailProvider:
        name = "claude_cli"
        def __init__(self):
            self.calls = 0
        def call_json(self, prompt, *, model_tier, json_schema, timeout_sec=90):
            self.calls += 1
            raise LLMError("provider down")

    failing_prov = _AlwaysFailProvider()
    def fake_one_cand(feed, **kwargs):
        c1 = CandidateArticle("C1", feed["name"], "World", "https://www.bbc.com/news/b1", "One", "t", "", now_ts, ("www.bbc.com",))
        c2 = CandidateArticle("C2", feed["name"], "Tech", "https://www.bbc.com/news/b2", "Two", "t", "", now_ts, ("www.bbc.com",))
        return [c1, c2], {"name": feed["name"], "topic": feed["topic"], "fetched": 2, "skipped_seen": 0, "skipped_old": 0, "extracted": 0, "failed": 0, "error": None}

    monkeypatch.setattr("pipeline.fetch_and_build.fetch_feed_candidates", fake_one_cand)
    monkeypatch.setattr("pipeline.fetch_and_build.extract_article_text", lambda c, **k: "Full extracted body " * 50)
    monkeypatch.setattr("pipeline.fetch_and_build.build_provider", lambda _: failing_prov)
    cmd_generate(
        cfg,
        {"feeds": [{"name": "BBC World", "topic": "World", "url": "https://feeds.bbci.co.uk/world.xml"}]},
        require_isolated_worker=False,
    )
    assert failing_prov.calls == 3
    monkeypatch.undo()
    monkeypatch.setattr("pipeline.fetch_and_build.REPO_ROOT", tmp_path)

    # F07: Overlapping feeds with identical canonical URL produce only 1 candidate and 1 story.
    dup_url = "https://www.bbc.com/news/shared-story"
    def fake_overlap_feed(feed, **kwargs):
        cand = CandidateArticle(
            candidate_id=f"C{kwargs.get('id_start', 1)}",
            feed_name=feed["name"],
            topic=feed["topic"],
            canonical_url=dup_url,
            raw_title="Shared Breaking Event Headline",
            rss_teaser="Teaser",
            rss_body_text="Long body text " * 80,
            published_ts=now_ts,
            allowed_hosts=("www.bbc.com",),
        )
        return [cand], {"name": feed["name"], "topic": feed["topic"], "fetched": 1, "skipped_seen": 0, "skipped_old": 0, "extracted": 0, "failed": 0, "error": None}

    monkeypatch.setattr("pipeline.fetch_and_build.fetch_feed_candidates", fake_overlap_feed)
    monkeypatch.setattr("pipeline.fetch_and_build.extract_article_text", lambda c, **k: "Full extracted article body " * 50)
    res_dup = cmd_generate(
        cfg,
        {
            "feeds": [
                {"name": "BBC World", "topic": "World", "url": "https://feeds.bbci.co.uk/world.xml"},
                {"name": "BBC US", "topic": "Politics", "url": "https://feeds.bbci.co.uk/us.xml"},
            ]
        },
        provider_override="mock",
    )
    assert res_dup["candidates"] == 1
    assert res_dup["stories_added"] == 1

    # F17 + F18: Partial auth failure after 1 story returns status="partial" (publishes completed work).
    class _PartialAuthProvider:
        name = "mock"
        def __init__(self):
            self.pass2_calls = 0
        def call_json(self, prompt, *, model_tier, json_schema, timeout_sec=90):
            if model_tier == "fast":
                return {
                    "clusters": [
                        {"candidate_ids": ["C1"], "topic": "World", "rank": 1},
                        {"candidate_ids": ["C2"], "topic": "Tech", "rank": 2},
                    ]
                }
            self.pass2_calls += 1
            if self.pass2_calls == 1:
                return {
                    "topic": "World",
                    "headline": "Council Approves Annual Maritime Safety Treaty",
                    "blurb": (
                        "Fourteen maritime delegations approved an updated vessel-tracking safety "
                        "treaty in Geneva on Tuesday afternoon. Coastal authorities will begin "
                        "sharing automated transponder feeds across regional corridors next month."
                    ),
                    "body": [
                        "Fourteen maritime delegations approved an updated vessel-tracking treaty in Geneva on Tuesday.",
                        "Coastal authorities will begin sharing transponder feeds across regional corridors next month.",
                    ],
                }
            raise LLMAuthError("OAuth expired mid-run")

    def fake_two_cands(feed, **kwargs):
        c1 = CandidateArticle("C1", feed["name"], "World", "https://www.bbc.com/news/one", "One", "t", "", now_ts, ("www.bbc.com",))
        c2 = CandidateArticle("C2", feed["name"], "Tech", "https://www.bbc.com/news/two", "Two", "t", "", now_ts, ("www.bbc.com",))
        return [c1, c2], {"name": feed["name"], "topic": feed["topic"], "fetched": 2, "skipped_seen": 0, "skipped_old": 0, "extracted": 0, "failed": 0, "error": None}

    monkeypatch.setattr("pipeline.fetch_and_build.fetch_feed_candidates", fake_two_cands)
    monkeypatch.setattr("pipeline.fetch_and_build.build_provider", lambda _: _PartialAuthProvider())
    res_partial = cmd_generate(
        cfg,
        {"feeds": [{"name": "BBC World", "topic": "World", "url": "https://feeds.bbci.co.uk/world.xml"}]},
        require_isolated_worker=False,
    )
    assert res_partial["status"] == "partial"
    assert res_partial["stories_added"] == 1
    assert res_partial["export"] is not None

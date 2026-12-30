"""Unit tests for SQLite archive, fail-closed init, expiry, and export guards."""

import json
import pathlib

import pytest

from pipeline import db
from pipeline.fetch_and_build import export_site


def test_open_existing_db_fails_closed(tmp_path: pathlib.Path):
    with pytest.raises(db.ArchiveNotInitializedError):
        db.open_existing_db(tmp_path)


def test_story_persistence_expiry_and_export(tmp_path: pathlib.Path, monkeypatch):
    state_dir = tmp_path / "state"
    out_dir = tmp_path / "site_build"
    monkeypatch.setattr("pipeline.fetch_and_build.REPO_ROOT", tmp_path)

    conn = db.init_db(state_dir)
    now_ts = 1798617600  # 2026-12-30 08:00:00 UTC

    # Insert 12 unexpired stories and 1 expired story.
    for i in range(12):
        sid = db.generate_story_id(conn, now_ts, [f"https://example.com/s{i}"])
        db.insert_story(
            conn,
            story_id=sid,
            now_ts=now_ts - i * 60,
            retention_days=14,
            topic="Science",
            headline=f"Science Wire Report Number {i + 1}",
            web_headline=f"Science Wire Report Number {i + 1}",
            blurb="Researchers confirmed repeatable test results in Geneva on Tuesday. Full lab logs were published openly.",
            body=["Researchers confirmed repeatable test results in Geneva on Tuesday."],
            sources=[{"name": "Quanta", "url": f"https://www.quantamagazine.org/s{i}"}],
            sources_label="Quanta",
            rank=i + 1,
        )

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
        body=["Expired."],
        sources=[{"name": "BBC", "url": "https://www.bbc.com/old"}],
        sources_label="BBC",
        rank=1,
    )
    conn.commit()

    cfg = {
        "settings": {
            "output_dir": "site_build",
            "web_base_url": "https://remco28.github.io/news-casino/",
            "max_playdate_stories": 450,
            "max_playdate_bytes": 350000,
        },
        "publishing": {"max_story_drop_ratio": 0.5},
    }

    info = export_site(conn, cfg, now_ts=now_ts)
    assert info["active_stories"] == 12

    pd_data = json.loads((out_dir / "playdate.json").read_text(encoding="utf-8"))
    web_data = json.loads((out_dir / "web.json").read_text(encoding="utf-8"))
    assert pd_data["schema_version"] == 1
    assert len(pd_data["stories"]) == 12
    assert len(web_data["order"]) == 12
    assert expired_id not in web_data["stories"]

    # Drop guard refuses catastrophic wipe (> 50% drop from 12 -> 2).
    conn.execute("DELETE FROM stories WHERE id NOT IN (SELECT id FROM stories LIMIT 2)")
    conn.commit()
    with pytest.raises(RuntimeError, match="drop guard"):
        export_site(conn, cfg, now_ts=now_ts)

    conn.close()

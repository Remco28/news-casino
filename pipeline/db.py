"""Authoritative SQLite archive for News Casino pipeline state and editions."""

from __future__ import annotations

import hashlib
import json
import pathlib
import sqlite3
import time
from datetime import datetime, timezone
from typing import Any

SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS stories (
    id TEXT PRIMARY KEY,
    edition_date TEXT NOT NULL,
    topic TEXT NOT NULL,
    headline TEXT NOT NULL,
    web_headline TEXT NOT NULL,
    blurb TEXT NOT NULL,
    body_json TEXT NOT NULL,
    sources_label TEXT NOT NULL,
    rank INTEGER NOT NULL DEFAULT 50,
    created_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_stories_expires ON stories(expires_at);
CREATE INDEX IF NOT EXISTS idx_stories_created ON stories(created_at DESC);

CREATE TABLE IF NOT EXISTS story_sources (
    story_id TEXT NOT NULL,
    source_name TEXT NOT NULL,
    canonical_url TEXT NOT NULL,
    PRIMARY KEY (story_id, canonical_url),
    FOREIGN KEY (story_id) REFERENCES stories(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS seen_urls (
    canonical_url TEXT PRIMARY KEY,
    feed_name TEXT NOT NULL,
    first_seen_at INTEGER NOT NULL,
    status TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_seen_urls_time ON seen_urls(first_seen_at);

CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at INTEGER NOT NULL,
    finished_at INTEGER,
    status TEXT NOT NULL,
    llm_provider TEXT NOT NULL,
    stories_added INTEGER NOT NULL DEFAULT 0,
    clusters_attempted INTEGER NOT NULL DEFAULT 0,
    clusters_failed INTEGER NOT NULL DEFAULT 0,
    total_active_stories INTEGER NOT NULL DEFAULT 0,
    feed_metrics_json TEXT NOT NULL DEFAULT '[]',
    error TEXT
);

CREATE TABLE IF NOT EXISTS editions (
    rev INTEGER PRIMARY KEY AUTOINCREMENT,
    generated_at INTEGER NOT NULL,
    edition_at INTEGER NOT NULL,
    story_count INTEGER NOT NULL,
    playdate_sha256 TEXT NOT NULL,
    published_at INTEGER,
    expiry_timestamps_json TEXT
);
"""


class ArchiveNotInitializedError(RuntimeError):
    """Raised when the authoritative SQLite DB is missing and --init was not passed."""


def db_path_for(state_dir: pathlib.Path) -> pathlib.Path:
    return state_dir / "news.sqlite3"


def _ensure_editions_expiry_column(conn: sqlite3.Connection) -> None:
    cols = {row["name"] for row in conn.execute("PRAGMA table_info(editions)").fetchall()}
    if "expiry_timestamps_json" not in cols:
        conn.execute("ALTER TABLE editions ADD COLUMN expiry_timestamps_json TEXT")


def _verify_sqlite_integrity(conn: sqlite3.Connection, label: str) -> None:
    qc = conn.execute("PRAGMA quick_check").fetchone()
    if qc is None or str(qc[0]).lower() != "ok":
        raise ArchiveNotInitializedError(f"{label} failed PRAGMA quick_check: {qc[0] if qc else 'empty'}")
    fk = conn.execute("PRAGMA foreign_key_check").fetchall()
    if fk:
        raise ArchiveNotInitializedError(f"{label} failed PRAGMA foreign_key_check ({len(fk)} violation(s))")


def init_db(state_dir: pathlib.Path) -> sqlite3.Connection:
    """Explicitly initialize a new or existing archive database."""
    state_dir.mkdir(parents=True, exist_ok=True)
    (state_dir / "backups").mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path_for(state_dir)))
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA_SQL)
    _ensure_editions_expiry_column(conn)
    conn.execute(
        "INSERT OR IGNORE INTO meta(key, value) VALUES('initialized_at', ?)",
        (str(int(time.time())),),
    )
    conn.execute(
        "INSERT OR IGNORE INTO meta(key, value) VALUES('schema_version', '1')"
    )
    conn.commit()
    return conn


REQUIRED_TABLES = frozenset(
    {"meta", "stories", "story_sources", "seen_urls", "runs", "editions"}
)


def open_existing_db(state_dir: pathlib.Path) -> sqlite3.Connection:
    """Fail closed if the archive database is missing, empty, or uninitialized."""
    path = db_path_for(state_dir)
    if not path.exists():
        raise ArchiveNotInitializedError(
            f"Archive DB missing at {path}. Run 'init' explicitly to bootstrap a fresh archive."
        )
    try:
        if path.stat().st_size == 0:
            raise ArchiveNotInitializedError(
                f"Archive DB at {path} is 0 bytes (damaged/uninitialized). "
                "Restore from pipeline/state/backups/ or run 'init' explicitly."
            )
    except OSError as exc:
        raise ArchiveNotInitializedError(f"Cannot stat archive DB at {path}: {exc}") from exc

    uri = f"file:{path.resolve()}?mode=rw"
    try:
        conn = sqlite3.connect(uri, uri=True)
    except sqlite3.DatabaseError as exc:
        raise ArchiveNotInitializedError(
            f"Cannot open archive DB at {path}: {exc}"
        ) from exc

    conn.row_factory = sqlite3.Row
    try:
        tables = {
            row["name"]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        missing = REQUIRED_TABLES - tables
        if missing:
            raise ArchiveNotInitializedError(
                f"Archive DB at {path} is missing tables ({', '.join(sorted(missing))}). "
                "Restore from backup or run 'init' explicitly."
            )
        init_row = conn.execute(
            "SELECT value FROM meta WHERE key = 'initialized_at'"
        ).fetchone()
        if init_row is None or not str(init_row["value"]).strip():
            raise ArchiveNotInitializedError(
                f"Archive DB at {path} lacks initialized_at metadata. "
                "Restore from backup or run 'init' explicitly."
            )
        conn.execute("PRAGMA foreign_keys=ON")
        _verify_sqlite_integrity(conn, f"Archive DB at {path}")
        _ensure_editions_expiry_column(conn)
    except ArchiveNotInitializedError:
        conn.close()
        raise
    except sqlite3.DatabaseError as exc:
        conn.close()
        raise ArchiveNotInitializedError(
            f"Archive DB at {path} failed integrity/schema check: {exc}"
        ) from exc
    return conn


def mark_synthetic_db(conn: sqlite3.Connection) -> None:
    """Tag an archive as containing synthetic fixture data so publish refuses it."""
    conn.execute(
        "INSERT OR REPLACE INTO meta(key, value) VALUES('synthetic', '1')"
    )
    conn.commit()


def is_synthetic_db(conn: sqlite3.Connection) -> bool:
    row = conn.execute("SELECT value FROM meta WHERE key = 'synthetic'").fetchone()
    if row is not None and str(row["value"]).strip() == "1":
        return True
    # Also detect legacy fixture-seeded or mock-generated databases lacking the meta tag.
    syn_run = conn.execute(
        "SELECT 1 FROM runs WHERE llm_provider IN ('fixture_seed', 'mock') LIMIT 1"
    ).fetchone()
    return syn_run is not None


def backup_db(conn: sqlite3.Connection, state_dir: pathlib.Path, keep: int = 7) -> pathlib.Path:
    """Create a verified SQLite backup snapshot and rotate old backups only after integrity passes."""
    backups_dir = state_dir / "backups"
    backups_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    dest = backups_dir / f"news-{stamp}.sqlite3"
    dst_conn = sqlite3.connect(str(dest))
    try:
        conn.backup(dst_conn)
        dst_conn.execute("PRAGMA foreign_keys=ON")
        _verify_sqlite_integrity(dst_conn, f"Backup snapshot {dest}")
    except Exception:
        dst_conn.close()
        try:
            dest.unlink()
        except OSError:
            pass
        raise
    finally:
        dst_conn.close()

    existing = sorted(backups_dir.glob("news-*.sqlite3"), reverse=True)
    for stale in existing[keep:]:
        try:
            stale.unlink()
        except OSError:
            pass
    return dest


def generate_story_id(conn: sqlite3.Connection, now_ts: int, canonical_urls: list[str]) -> str:
    """Generate a permanent collision-free YYMMDD-<8hex> story ID."""
    date_prefix = datetime.fromtimestamp(now_ts, tz=timezone.utc).strftime("%y%m%d")
    seed = date_prefix + "|" + "|".join(sorted(canonical_urls))
    attempt = 0
    while True:
        payload = seed if attempt == 0 else f"{seed}#{attempt}"
        suffix = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:8]
        candidate = f"{date_prefix}-{suffix}"
        row = conn.execute("SELECT 1 FROM stories WHERE id = ?", (candidate,)).fetchone()
        if row is None:
            return candidate
        attempt += 1


def is_url_seen(conn: sqlite3.Connection, canonical_url: str, cutoff_ts: int) -> bool:
    row = conn.execute(
        "SELECT first_seen_at FROM seen_urls WHERE canonical_url = ?",
        (canonical_url,),
    ).fetchone()
    return row is not None and int(row["first_seen_at"]) >= cutoff_ts


def mark_url_seen(
    conn: sqlite3.Connection,
    canonical_url: str,
    feed_name: str,
    now_ts: int,
    status: str = "processed",
) -> None:
    conn.execute(
        """
        INSERT INTO seen_urls(canonical_url, feed_name, first_seen_at, status)
        VALUES(?, ?, ?, ?)
        ON CONFLICT(canonical_url) DO UPDATE SET
            feed_name = excluded.feed_name,
            first_seen_at = excluded.first_seen_at,
            status = excluded.status
        """,
        (canonical_url, feed_name, now_ts, status),
    )


def prune_seen_urls(conn: sqlite3.Connection, now_ts: int, history_days: int = 180) -> int:
    cutoff = now_ts - history_days * 86400
    cur = conn.execute("DELETE FROM seen_urls WHERE first_seen_at < ?", (cutoff,))
    return cur.rowcount


def insert_story(
    conn: sqlite3.Connection,
    *,
    story_id: str,
    now_ts: int,
    retention_days: int,
    topic: str,
    headline: str,
    web_headline: str,
    blurb: str,
    body: list[str],
    sources: list[dict[str, str]],
    sources_label: str,
    rank: int,
    edition_date: str | None = None,
) -> None:
    resolved_edition_date = (
        edition_date
        if edition_date is not None
        else datetime.fromtimestamp(now_ts, tz=timezone.utc).strftime("%Y-%m-%d")
    )
    expires_at = now_ts + retention_days * 86400
    conn.execute(
        """
        INSERT INTO stories(
            id, edition_date, topic, headline, web_headline, blurb,
            body_json, sources_label, rank, created_at, expires_at
        )
        VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            story_id,
            resolved_edition_date,
            topic,
            headline,
            web_headline,
            blurb,
            json.dumps(body, ensure_ascii=False),
            sources_label,
            rank,
            now_ts,
            expires_at,
        ),
    )
    for src in sources:
        conn.execute(
            """
            INSERT OR IGNORE INTO story_sources(story_id, source_name, canonical_url)
            VALUES(?, ?, ?)
            """,
            (story_id, src["name"], src["url"]),
        )


def get_recent_headlines(conn: sqlite3.Connection, now_ts: int, days: int = 3) -> list[dict[str, str]]:
    cutoff = now_ts - days * 86400
    rows = conn.execute(
        "SELECT id, topic, headline FROM stories WHERE created_at >= ? ORDER BY created_at DESC LIMIT 120",
        (cutoff,),
    ).fetchall()
    return [{"id": r["id"], "topic": r["topic"], "headline": r["headline"]} for r in rows]


def get_active_stories(
    conn: sqlite3.Connection,
    now_ts: int,
    max_stories: int = 450,
) -> list[dict[str, Any]]:
    """Return unexpired stories newest-first, with attached verified sources."""
    rows = conn.execute(
        """
        SELECT id, edition_date, topic, headline, web_headline, blurb,
               body_json, sources_label, rank, created_at, expires_at
        FROM stories
        WHERE expires_at > ?
        ORDER BY created_at DESC, rank ASC, id ASC
        LIMIT ?
        """,
        (now_ts, max_stories),
    ).fetchall()
    stories: list[dict[str, Any]] = []
    for r in rows:
        src_rows = conn.execute(
            "SELECT source_name, canonical_url FROM story_sources WHERE story_id = ? ORDER BY source_name ASC",
            (r["id"],),
        ).fetchall()
        stories.append(
            {
                "id": r["id"],
                "edition_date": r["edition_date"],
                "topic": r["topic"],
                "headline": r["headline"],
                "web_headline": r["web_headline"],
                "blurb": r["blurb"],
                "body": json.loads(r["body_json"]),
                "sources_label": r["sources_label"],
                "sources": [{"name": s["source_name"], "url": s["canonical_url"]} for s in src_rows],
                "rank": int(r["rank"]),
                "timestamp": int(r["created_at"]),
                "expires_at": int(r["expires_at"]),
            }
        )
    return stories


def get_last_edition_at(conn: sqlite3.Connection) -> int:
    """Return timestamp when stories were most recently added (0 if never)."""
    row = conn.execute("SELECT MAX(created_at) AS ts FROM stories").fetchone()
    if row and row["ts"] is not None:
        return int(row["ts"])
    return 0


def get_last_published_edition(conn: sqlite3.Connection) -> dict[str, Any] | None:
    """Return the most recent edition that was actually published to gh-pages."""
    row = conn.execute(
        "SELECT rev, generated_at, edition_at, story_count, playdate_sha256, published_at, expiry_timestamps_json "
        "FROM editions WHERE published_at IS NOT NULL ORDER BY rev DESC LIMIT 1"
    ).fetchone()
    return dict(row) if row else None


def get_latest_exported_edition(conn: sqlite3.Connection) -> dict[str, Any] | None:
    """Return the most recent exported edition (published or pending publish)."""
    row = conn.execute(
        "SELECT rev, generated_at, edition_at, story_count, playdate_sha256, published_at, expiry_timestamps_json "
        "FROM editions ORDER BY rev DESC LIMIT 1"
    ).fetchone()
    return dict(row) if row else None


def record_edition(
    conn: sqlite3.Connection,
    *,
    generated_at: int,
    edition_at: int,
    story_count: int,
    playdate_sha256: str,
    expiry_timestamps: list[int] | None = None,
) -> int:
    exp_json = json.dumps(expiry_timestamps) if expiry_timestamps is not None else None
    cur = conn.execute(
        """
        INSERT INTO editions(generated_at, edition_at, story_count, playdate_sha256, expiry_timestamps_json)
        VALUES(?, ?, ?, ?, ?)
        """,
        (generated_at, edition_at, story_count, playdate_sha256, exp_json),
    )
    conn.commit()
    return int(cur.lastrowid)


def mark_edition_published(conn: sqlite3.Connection, rev: int, published_at: int) -> None:
    conn.execute("UPDATE editions SET published_at = ? WHERE rev = ?", (published_at, rev))
    conn.commit()


def record_run(
    conn: sqlite3.Connection,
    *,
    started_at: int,
    finished_at: int,
    status: str,
    llm_provider: str,
    stories_added: int,
    clusters_attempted: int,
    clusters_failed: int,
    total_active_stories: int,
    feed_metrics: list[dict[str, Any]],
    error: str | None = None,
) -> int:
    cur = conn.execute(
        """
        INSERT INTO runs(
            started_at, finished_at, status, llm_provider, stories_added,
            clusters_attempted, clusters_failed, total_active_stories,
            feed_metrics_json, error
        )
        VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            started_at,
            finished_at,
            status,
            llm_provider,
            stories_added,
            clusters_attempted,
            clusters_failed,
            total_active_stories,
            json.dumps(feed_metrics),
            error,
        ),
    )
    conn.commit()
    return int(cur.lastrowid)

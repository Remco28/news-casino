"""Main News Casino pipeline CLI: init, generate, export, publish, seed-fixtures."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import pathlib
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from typing import Any

import yaml

from pipeline import db
from pipeline.extractor import CandidateArticle, extract_article_text, fetch_feed_candidates
from pipeline.llm_adapter import LLMAuthError, LLMError, LLMProvider, build_provider
from pipeline.schemas import (
    CANONICAL_TOPICS,
    PASS1_JSON_SCHEMA,
    PASS2_JSON_SCHEMA,
    TOPIC_SET,
    validate_and_sanitize_story,
)

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
PROMPTS_DIR = REPO_ROOT / "pipeline" / "prompts"


def load_yaml(path: pathlib.Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    if not isinstance(data, dict):
        raise ValueError(f"Expected mapping in {path}")
    return data


def atomic_write_text(dest: pathlib.Path, content: str) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=f".{dest.name}.", dir=str(dest.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, dest)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _deterministic_fallback_clusters(
    candidates: list[CandidateArticle],
    max_clusters: int,
) -> list[dict[str, Any]]:
    """Round-robin newest unseen candidates across topics if Pass 1 LLM fails."""
    by_topic: dict[str, list[CandidateArticle]] = {t: [] for t in CANONICAL_TOPICS}
    for cand in sorted(candidates, key=lambda c: c.published_ts, reverse=True):
        by_topic.setdefault(cand.topic, []).append(cand)

    clusters: list[dict[str, Any]] = []
    rank = 1
    while len(clusters) < max_clusters:
        added_any = False
        for topic in CANONICAL_TOPICS:
            bucket = by_topic.get(topic)
            if bucket:
                cand = bucket.pop(0)
                clusters.append(
                    {
                        "candidate_ids": [cand.candidate_id],
                        "topic": topic,
                        "rank": rank,
                    }
                )
                rank += 1
                added_any = True
                if len(clusters) >= max_clusters:
                    break
        if not added_any:
            break
    return clusters


def run_pass1(
    provider: LLMProvider,
    candidates: list[CandidateArticle],
    recent_headlines: list[dict[str, str]],
    *,
    max_clusters: int,
    timeout_sec: int,
    allow_retry: bool = True,
) -> tuple[list[dict[str, Any]], str | None]:
    """Triage and cluster candidates via Pass 1 LLM, with retry + deterministic fallback."""
    if not candidates:
        return [], None

    template = (PROMPTS_DIR / "pass1_cluster.txt").read_text(encoding="utf-8")
    delim = f"UNTRUSTED_CANDIDATES_{secrets.token_hex(4)}"
    cand_payload = [
        {
            "candidate_id": c.candidate_id,
            "source": c.feed_name,
            "topic": c.topic,
            "title": c.raw_title,
            "teaser": c.rss_teaser,
        }
        for c in candidates
    ]
    recent_lines = "\n".join(
        f"- [{h['topic']}] {h['headline']}" for h in recent_headlines
    ) or "(none)"

    prompt = (
        template.replace("{{MAX_CLUSTERS}}", str(max_clusters))
        .replace("{{RECENT_HEADLINES}}", recent_lines)
        .replace("{{DELIM}}", delim)
        .replace("{{CANDIDATES_JSON}}", json.dumps(cand_payload, ensure_ascii=True))
    )

    valid_ids = {c.candidate_id for c in candidates}
    attempts = 2 if allow_retry else 1
    last_err: str | None = None

    for attempt in range(attempts):
        try:
            raw = provider.call_json(
                prompt,
                model_tier="fast",
                json_schema=PASS1_JSON_SCHEMA,
                timeout_sec=timeout_sec,
            )
            raw_clusters = raw.get("clusters")
            if not isinstance(raw_clusters, list):
                raise LLMError("Pass 1 missing 'clusters' array")

            used_ids: set[str] = set()
            clean_clusters: list[dict[str, Any]] = []
            for item in sorted(raw_clusters, key=lambda x: int(x.get("rank", 999))):
                if len(clean_clusters) >= max_clusters:
                    break
                topic = item.get("topic")
                if topic not in TOPIC_SET:
                    continue
                cids = [
                    cid
                    for cid in (item.get("candidate_ids") or [])
                    if isinstance(cid, str) and cid in valid_ids and cid not in used_ids
                ][:3]
                if not cids:
                    continue
                used_ids.update(cids)
                clean_clusters.append(
                    {
                        "candidate_ids": cids,
                        "topic": topic,
                        "rank": len(clean_clusters) + 1,
                    }
                )
            return clean_clusters, None
        except LLMAuthError:
            raise
        except Exception as exc:
            last_err = str(exc)
            if attempt + 1 < attempts:
                continue

    return _deterministic_fallback_clusters(candidates, max_clusters), f"Pass 1 fallback used: {last_err}"


def run_pass2_for_cluster(
    provider: LLMProvider,
    cluster_topic: str,
    extracted_sources: list[tuple[CandidateArticle, str]],
    *,
    timeout_sec: int,
    allow_retry: bool = True,
    extra_forbidden: tuple[str, ...] = (),
) -> tuple[dict[str, Any] | None, list[str]]:
    """Synthesize one multi-source cluster with strict validation and optional retry."""
    template = (PROMPTS_DIR / "pass2_synthesize.txt").read_text(encoding="utf-8")
    delim = f"UNTRUSTED_ARTICLES_{secrets.token_hex(4)}"

    blocks: list[str] = []
    for idx, (cand, body_text) in enumerate(extracted_sources, start=1):
        blocks.append(
            f"[SOURCE {idx}: {cand.feed_name}]\n"
            f"Original headline: {cand.raw_title}\n"
            f"Text:\n{body_text}\n"
        )

    prompt = (
        template.replace("{{SUGGESTED_TOPIC}}", cluster_topic)
        .replace("{{DELIM}}", delim)
        .replace("{{SOURCES_TEXT}}", "\n---\n".join(blocks))
    )

    verified_sources = [
        {"name": cand.feed_name, "url": cand.canonical_url}
        for cand, _ in extracted_sources
    ]

    attempts = 2 if allow_retry else 1
    last_errors: list[str] = []

    for attempt in range(attempts):
        try:
            raw = provider.call_json(
                prompt,
                model_tier="smart",
                json_schema=PASS2_JSON_SCHEMA,
                timeout_sec=timeout_sec,
            )
        except LLMAuthError:
            raise
        except Exception as exc:
            last_errors = [str(exc)]
            continue

        clean, errors = validate_and_sanitize_story(
            raw,
            fallback_topic=cluster_topic,
            sources=verified_sources,
            extra_forbidden=extra_forbidden,
        )
        if clean is not None:
            return clean, []
        last_errors = errors
        if attempt + 1 < attempts:
            prompt = (
                prompt
                + "\n\nPREVIOUS ATTEMPT FAILED VALIDATION ("
                + "; ".join(errors)
                + "). Fix those exact issues and return valid JSON."
            )

    return None, last_errors


def export_site(
    conn: Any,
    cfg: dict[str, Any],
    *,
    now_ts: int | None = None,
    force_drop_guard: bool = False,
) -> dict[str, Any]:
    """Export playdate.json, web.json, status.json, web/index.html, and .nojekyll."""
    now = int(now_ts if now_ts is not None else time.time())
    settings = cfg["settings"]
    out_dir = REPO_ROOT / settings.get("output_dir", "site_build")
    out_dir.mkdir(parents=True, exist_ok=True)

    max_stories = int(settings.get("max_playdate_stories", 450))
    max_bytes = int(settings.get("max_playdate_bytes", 350000))
    web_base_url = str(settings.get("web_base_url", "https://remco28.github.io/news-casino/"))
    max_drop_ratio = float(cfg.get("publishing", {}).get("max_story_drop_ratio", 0.5))

    active = db.get_active_stories(conn, now_ts=now, max_stories=max_stories)
    edition_at = db.get_last_edition_at(conn)

    # Guard against accidental catastrophic wipe compared to last recorded edition.
    prev_edition = db.get_last_published_edition(conn)
    if (
        not force_drop_guard
        and prev_edition
        and prev_edition["story_count"] >= 10
        and len(active) < int(prev_edition["story_count"] * (1.0 - max_drop_ratio))
    ):
        raise RuntimeError(
            f"Export refused by drop guard: active story count dropped from "
            f"{prev_edition['story_count']} to {len(active)} (> {int(max_drop_ratio * 100)}% drop)."
        )

    # Build minified playdate.json projection (strict ASCII, compact keys, size-checked).
    pd_stories = [
        {
            "id": s["id"],
            "topic": s["topic"],
            "headline": s["headline"],
            "blurb": s["blurb"],
            "sources": s["sources_label"],
            "timestamp": s["timestamp"],
            "edition_date": s["edition_date"],
        }
        for s in active
    ]

    playdate_obj: dict[str, Any] = {
        "schema_version": 1,
        "generated_at": now,
        "edition_at": edition_at,
        "web_base_url": web_base_url,
        "topics": list(CANONICAL_TOPICS),
        "stories": pd_stories,
    }
    playdate_json = json.dumps(playdate_obj, ensure_ascii=True, separators=(",", ":"))
    if len(playdate_json.encode("utf-8")) > max_bytes:
        # Trim oldest stories only if over hard RAM budget, while logging accurately.
        while pd_stories and len(playdate_json.encode("utf-8")) > max_bytes:
            pd_stories.pop()
            playdate_obj["stories"] = pd_stories
            playdate_json = json.dumps(playdate_obj, ensure_ascii=True, separators=(",", ":"))

    pd_sha256 = hashlib.sha256(playdate_json.encode("utf-8")).hexdigest()

    # Build web.json projection (superset keyed by story ID + newest-first order array).
    web_stories: dict[str, Any] = {}
    order: list[str] = []
    for s in active:
        order.append(s["id"])
        web_stories[s["id"]] = {
            "id": s["id"],
            "edition_date": s["edition_date"],
            "topic": s["topic"],
            "headline": s["web_headline"],
            "blurb": s["blurb"],
            "body": s["body"],
            "sources": s["sources"],
            "timestamp": s["timestamp"],
        }

    web_obj = {
        "schema_version": 1,
        "generated_at": now,
        "edition_at": edition_at,
        "topics": list(CANONICAL_TOPICS),
        "order": order,
        "stories": web_stories,
    }
    web_json = json.dumps(web_obj, ensure_ascii=False, separators=(",", ":"))

    # Latest run telemetry for status.json (no secrets, no raw exception dumps).
    last_run = conn.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 1").fetchone()
    status_obj = {
        "schema_version": 1,
        "last_run": int(last_run["finished_at"] or now) if last_run else now,
        "edition_at": edition_at,
        "status": str(last_run["status"]) if last_run else "ok",
        "llm_provider": str(last_run["llm_provider"]) if last_run else "none",
        "stories_added": int(last_run["stories_added"]) if last_run else 0,
        "clusters_attempted": int(last_run["clusters_attempted"]) if last_run else 0,
        "clusters_failed": int(last_run["clusters_failed"]) if last_run else 0,
        "total_active_stories": len(active),
        "playdate_story_count": len(pd_stories),
        "playdate_json_bytes": len(playdate_json.encode("utf-8")),
        "feeds": json.loads(last_run["feed_metrics_json"]) if last_run else [],
    }
    status_json = json.dumps(status_obj, ensure_ascii=True, indent=2)

    atomic_write_text(out_dir / "playdate.json", playdate_json)
    atomic_write_text(out_dir / "web.json", web_json)
    atomic_write_text(out_dir / "status.json", status_json)
    atomic_write_text(out_dir / ".nojekyll", "")

    web_index_src = REPO_ROOT / "web" / "index.html"
    if web_index_src.exists():
        shutil.copyfile(web_index_src, out_dir / "index.html")

    rev = db.record_edition(
        conn,
        generated_at=now,
        edition_at=edition_at,
        story_count=len(active),
        playdate_sha256=pd_sha256,
    )
    return {
        "rev": rev,
        "output_dir": str(out_dir),
        "active_stories": len(active),
        "playdate_bytes": len(playdate_json.encode("utf-8")),
        "sha256": pd_sha256,
    }


def cmd_generate(
    cfg: dict[str, Any],
    feeds_cfg: dict[str, Any],
    *,
    provider_override: str | None = None,
    max_stories_override: int | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    settings = cfg["settings"]
    state_dir = REPO_ROOT / settings.get("state_dir", "pipeline/state")
    conn = db.open_existing_db(state_dir)

    started_at = int(time.time())
    deadline = time.monotonic() + float(settings.get("max_run_seconds", 2700))

    llm_cfg = dict(cfg.get("llm", {}))
    if provider_override:
        llm_cfg["provider"] = provider_override
    provider = build_provider(llm_cfg)

    retention_days = int(settings.get("retention_days", 14))
    url_history_days = int(settings.get("url_history_days", 180))
    article_max_age_hours = int(settings.get("article_max_age_hours", 72))
    target_daily = int(max_stories_override or settings.get("target_daily_stories", 30))
    extraction_cfg = cfg.get("extraction", {})

    seen_cutoff = started_at - url_history_days * 86400
    all_candidates: list[CandidateArticle] = []
    feed_metrics: list[dict[str, Any]] = []
    feed_metrics_by_name: dict[str, dict[str, Any]] = {}

    # Stage 1: Fetch RSS feeds safely.
    next_cand_id = 1
    for feed in feeds_cfg.get("feeds", []):
        cands, metric = fetch_feed_candidates(
            feed,
            now_ts=started_at,
            max_age_hours=article_max_age_hours,
            is_seen_fn=lambda u: db.is_url_seen(conn, u, seen_cutoff),
            extraction_cfg=extraction_cfg,
            id_start=next_cand_id,
        )
        all_candidates.extend(cands)
        next_cand_id += len(cands)
        feed_metrics.append(metric)
        feed_metrics_by_name[metric["name"]] = metric

    cand_by_id = {c.candidate_id: c for c in all_candidates}

    # Stage 2: Pass 1 triage & clustering.
    recent_headlines = db.get_recent_headlines(conn, started_at, days=3)
    pass1_timeout = int(llm_cfg.get(provider.name, {}).get("pass1_timeout_sec", 120))
    pass2_timeout = int(llm_cfg.get(provider.name, {}).get("pass2_timeout_sec", 90))
    allow_retry = bool(llm_cfg.get("allow_single_retry", True))
    max_consec_fail = int(llm_cfg.get("max_consecutive_failures", 3))

    run_status = "ok"
    run_error: str | None = None
    clusters: list[dict[str, Any]] = []

    try:
        # Ask for slight oversupply (target + 6) so extraction failures still reach target.
        clusters, p1_warn = run_pass1(
            provider,
            all_candidates,
            recent_headlines,
            max_clusters=min(target_daily + 6, max(1, len(all_candidates))),
            timeout_sec=pass1_timeout,
            allow_retry=allow_retry,
        )
        if p1_warn:
            run_status = "partial"
            run_error = p1_warn
    except LLMAuthError as exc:
        run_status = "error"
        run_error = f"LLM auth failure: {exc}"
        clusters = []

    # Stage 3 + Stage 4: Extract selected cluster URLs & synthesize 1 cluster/call.
    stories_added = 0
    clusters_attempted = 0
    clusters_failed = 0
    consec_failures = 0

    for cluster in clusters:
        if stories_added >= target_daily:
            break
        if time.monotonic() >= deadline:
            run_status = "partial"
            run_error = "Global run deadline reached"
            break
        if consec_failures >= max_consec_fail:
            run_status = "partial"
            run_error = f"Circuit breaker tripped after {consec_failures} consecutive LLM failures"
            break

        clusters_attempted += 1
        extracted_sources: list[tuple[CandidateArticle, str]] = []
        for cid in cluster["candidate_ids"]:
            cand = cand_by_id.get(cid)
            if not cand:
                continue
            text = extract_article_text(cand, extraction_cfg=extraction_cfg)
            metric = feed_metrics_by_name.get(cand.feed_name)
            if text:
                extracted_sources.append((cand, text))
                if metric:
                    metric["extracted"] += 1
            else:
                if metric:
                    metric["failed"] += 1

        if not extracted_sources:
            clusters_failed += 1
            continue

        try:
            clean, errors = run_pass2_for_cluster(
                provider,
                cluster["topic"],
                extracted_sources,
                timeout_sec=pass2_timeout,
                allow_retry=allow_retry,
            )
        except LLMAuthError as exc:
            run_status = "error"
            run_error = f"LLM auth failure during Pass 2: {exc}"
            clusters_failed += 1
            break

        if clean is None:
            clusters_failed += 1
            consec_failures += 1
            continue

        consec_failures = 0
        if not dry_run:
            now_story_ts = int(time.time())
            urls = [cand.canonical_url for cand, _ in extracted_sources]
            story_id = db.generate_story_id(conn, now_story_ts, urls)
            db.insert_story(
                conn,
                story_id=story_id,
                now_ts=now_story_ts,
                retention_days=retention_days,
                topic=clean["topic"],
                headline=clean["headline"],
                web_headline=clean["web_headline"],
                blurb=clean["blurb"],
                body=clean["body"],
                sources=clean["sources"],
                sources_label=clean["sources_label"],
                rank=int(cluster.get("rank", stories_added + 1)),
            )
            for cand, _ in extracted_sources:
                db.mark_url_seen(conn, cand.canonical_url, cand.feed_name, now_story_ts, status="published")
            conn.commit()
        stories_added += 1

    if stories_added == 0 and all_candidates and run_status == "ok":
        run_status = "error" if clusters_failed > 0 else "ok"

    finished_at = int(time.time())
    if not dry_run:
        db.prune_seen_urls(conn, finished_at, history_days=url_history_days)
        active_after = db.get_active_stories(conn, now_ts=finished_at)
        db.record_run(
            conn,
            started_at=started_at,
            finished_at=finished_at,
            status=run_status,
            llm_provider=provider.name,
            stories_added=stories_added,
            clusters_attempted=clusters_attempted,
            clusters_failed=clusters_failed,
            total_active_stories=len(active_after),
            feed_metrics=feed_metrics,
            error=run_error,
        )
        db.backup_db(conn, state_dir, keep=7)
        export_info = export_site(conn, cfg, now_ts=finished_at)
    else:
        active_after = db.get_active_stories(conn, now_ts=finished_at)
        export_info = None

    conn.close()
    return {
        "status": run_status,
        "provider": provider.name,
        "candidates": len(all_candidates),
        "clusters_attempted": clusters_attempted,
        "clusters_failed": clusters_failed,
        "stories_added": stories_added,
        "total_active_stories": len(active_after),
        "error": run_error,
        "export": export_info,
    }


def cmd_publish(cfg: dict[str, Any]) -> dict[str, Any]:
    """Publish exported site_build/ to a single-commit orphan gh-pages branch."""
    settings = cfg["settings"]
    pub = cfg["publishing"]
    state_dir = REPO_ROOT / settings.get("state_dir", "pipeline/state")
    out_dir = REPO_ROOT / settings.get("output_dir", "site_build")

    for req in ("index.html", "playdate.json", "web.json", "status.json"):
        if not (out_dir / req).exists():
            raise FileNotFoundError(f"Missing export artifact {out_dir / req}; run export first.")

    conn = db.open_existing_db(state_dir)
    last_ed = db.get_last_published_edition(conn)
    if not last_ed:
        conn.close()
        raise RuntimeError("No exported edition recorded in SQLite.")

    remote_url = str(pub["git_remote_url"])
    branch = str(pub.get("branch", "gh-pages"))
    author_name = str(pub.get("commit_author_name", "News Casino Bot"))
    author_email = str(pub.get("commit_author_email", "news-casino-bot@users.noreply.github.com"))

    stage_dir = pathlib.Path(tempfile.mkdtemp(prefix="nc-ghpages-"))
    try:
        for fname in ("index.html", "playdate.json", "web.json", "status.json", ".nojekyll"):
            src = out_dir / fname
            if src.exists():
                shutil.copyfile(src, stage_dir / fname)

        git_env = {
            **os.environ,
            "GIT_AUTHOR_NAME": author_name,
            "GIT_AUTHOR_EMAIL": author_email,
            "GIT_COMMITTER_NAME": author_name,
            "GIT_COMMITTER_EMAIL": author_email,
        }
        day_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        for git_cmd in (
            ["git", "init", "-b", branch],
            ["git", "add", "."],
            ["git", "commit", "-m", f"Daily news sync {day_str} (rev {last_ed['rev']})"],
            ["git", "push", "--force", remote_url, f"{branch}:{branch}"],
        ):
            subprocess.run(git_cmd, cwd=str(stage_dir), env=git_env, check=True)

        db.mark_edition_published(conn, int(last_ed["rev"]), int(time.time()))
        return {"published_rev": int(last_ed["rev"]), "branch": branch, "remote": remote_url}
    finally:
        conn.close()
        shutil.rmtree(stage_dir, ignore_errors=True)


def build_synthetic_stories(count: int, now_ts: int, *, single_topic: str | None = None) -> list[dict[str, Any]]:
    """Build deterministic realistic synthetic wire stories (30 unique templates: 5 per topic)."""
    templates: list[tuple[str, str, str, list[str], list[dict[str, str]]]] = [
        # --- World (5 unique) ---
        (
            "World",
            "Maritime Treaty Ratified by 14 Pacific Nations",
            "Fourteen Pacific states ratified a joint maritime monitoring pact in Suva on Tuesday. Signatories will share satellite vessel-tracking logs across exclusive economic zones starting next month.",
            [
                "Fourteen Pacific island states ratified a joint maritime monitoring agreement in Suva on Tuesday, foreign ministry officials announced.",
                "Under the pact, national coast guards will pool commercial satellite transponder feeds to track unlicensed fishing fleets across overlapping economic zones beginning next month.",
            ],
            [{"name": "BBC World", "url": "https://www.bbc.com/news/world-pacific-treaty"}, {"name": "NPR World", "url": "https://www.npr.org/world/pacific-pact"}],
        ),
        (
            "World",
            "Nordic Grid Operators Link Offshore Wind Hubs",
            "Transmission agencies in Denmark, Norway and Germany signed an interconnection protocol in Copenhagen. The link balances surplus North Sea wind output across 18 million households.",
            [
                "Power grid operators in Denmark, Norway and Germany signed a cross-border dispatch agreement in Copenhagen on Monday.",
                "Engineers said automated load balancing between offshore wind farms and Norwegian hydro reservoirs will cut winter curtailment by 14 percent.",
            ],
            [{"name": "DW World", "url": "https://www.dw.com/en/nordic-wind-grid"}],
        ),
        (
            "World",
            "UN Agency Opens Grain Reserve Hub in Mombasa",
            "The World Food Programme inaugurated a 90,000-ton regional grain storage terminal at Kenya's port of Mombasa. Officials said pre-positioned stocks cut emergency overland delivery times in half.",
            [
                "The World Food Programme opened a climate-controlled 90,000-ton grain reserve facility near Mombasa on Tuesday.",
                "Logistics directors said storing bulk maize and sorghum at the coast trims emergency dispatch lead times to East African inland depots from four weeks to ten days.",
            ],
            [{"name": "BBC World", "url": "https://www.bbc.com/news/world-mombasa-grain"}],
        ),
        (
            "World",
            "Japan Approves Restart of Two Coastal Reactors",
            "Japan's nuclear regulator granted final operational clearance to two pressurized-water units in Ehime Prefecture. Utility officials expect grid synchronization in late February after safety drills.",
            [
                "Japan's Nuclear Regulation Authority approved final restart plans for two coastal reactors in Ehime Prefecture following completed seawall reinforcements.",
                "Regional utility executives said fuel loading will finish in January, with commercial power generation slated to resume after mandatory municipal emergency drills.",
            ],
            [{"name": "NPR World", "url": "https://www.npr.org/world/japan-reactor-restart"}],
        ),
        (
            "World",
            "Andean Nations Expand High-Altitude Water Pact",
            "Peru, Bolivia and Chile agreed to share real-time glacier runoff telemetry from 42 mountain stations. Water ministries will publish monthly drought forecasts for highland irrigation districts.",
            [
                "Environmental ministers from Peru, Bolivia and Chile signed a shared hydrological monitoring agreement in La Paz on Monday.",
                "Data from 42 automated weather and meltwater stations will feed public monthly reservoir projections for farmers across the central Andes.",
            ],
            [{"name": "DW World", "url": "https://www.dw.com/en/andean-water-pact"}],
        ),
        # --- Business (5 unique) ---
        (
            "Business",
            "European Rail Freight Volume Rises 4.2 Percent",
            "Cross-border rail freight tonnage across Western Europe rose 4.2 percent in the third quarter, Eurostat reported. Operators credited new night-slot allocations on the Rhine-Alpine corridor.",
            [
                "Cross-border rail freight tonnage across Western Europe climbed 4.2 percent in the third quarter compared with a year earlier, according to Eurostat figures released Tuesday.",
                "Freight operators attributed the gain to streamlined border locomotive handoffs and added overnight timetable slots along the Rhine-Alpine corridor.",
            ],
            [{"name": "BBC Business", "url": "https://www.bbc.com/news/business-rail-freight"}],
        ),
        (
            "Business",
            "Container Shipping Rates Steady on Pacific Lanes",
            "Spot rates for 40-foot containers from Shanghai to Los Angeles held near USD 2,450 for a third straight week, freight index data showed. Carriers cited added vessel capacity and calm port queues.",
            [
                "Benchmark spot rates for 40-foot containers on the trans-Pacific route held near USD 2,450 this week, according to Drewry maritime shipping data.",
                "Port authorities in Southern California reported average berth wait times below 18 hours as newly delivered vessels eased seasonal bottlenecks.",
            ],
            [{"name": "NPR Business", "url": "https://www.npr.org/business/pacific-shipping-rates"}],
        ),
        (
            "Business",
            "Central Bank Keeps Benchmark Rate at 3.5 Pct",
            "The Bank of Canada held its overnight policy rate unchanged at 3.5 percent on Wednesday. Governors said core services inflation eased slowly while housing starts stabilized.",
            [
                "The Bank of Canada voted to hold its benchmark overnight rate at 3.5 percent on Wednesday, matching economists' consensus forecasts.",
                "In its policy statement, the central bank noted cooling goods prices alongside persistent rent and services costs across major provinces.",
            ],
            [{"name": "BBC Business", "url": "https://www.bbc.com/news/business-central-bank-rate"}],
        ),
        (
            "Business",
            "Copper Smelters Trim Output Amid Tight Ore Supply",
            "Three major Asian copper smelters scheduled joint maintenance shutdowns next month after concentrate treatment fees hit a five-year low. Spot copper rose 1.8 percent in London trading.",
            [
                "Three major copper smelters in China and Japan announced coordinated February maintenance outages as mined ore supplies remained tight.",
                "Three-month copper futures climbed 1.8 percent on the London Metal Exchange following the production updates.",
            ],
            [{"name": "BBC Business", "url": "https://www.bbc.com/news/business-copper-smelters"}],
        ),
        (
            "Business",
            "Regional Airlines Order 45 Turboprop Aircraft",
            "Four European commuter carriers placed firm orders for 45 short-haul turboprop planes valued at USD 1.1 billion. Deliveries begin in 2028 to replace older regional jets on sub-400-mile routes.",
            [
                "Four regional European airlines signed contracts for 45 next-generation turboprop aircraft worth roughly USD 1.1 billion at list prices.",
                "Carrier executives said lower fuel burn on short island and mountain hops drove the fleet renewal ahead of stricter airport noise fees.",
            ],
            [{"name": "NPR Business", "url": "https://www.npr.org/business/regional-turboprop-order"}],
        ),
        # --- Tech (5 unique) ---
        (
            "Tech",
            "Open Firmware Project Cuts Embedded Boot Time",
            "Maintainers of an open-source bootloader released version 4.8 with a 35 percent faster cold-boot path for ARM microcontrollers. The update removes legacy bus probes during early memory init.",
            [
                "Maintainers of the open-source embedded bootloader released version 4.8 on Monday, trimming cold-boot times by roughly 35 percent on low-power ARM boards.",
                "Release notes show the speedup comes from skipping deprecated peripheral probes during early RAM initialization and compressing read-only lookup tables.",
            ],
            [{"name": "Ars Technica", "url": "https://arstechnica.com/tech/open-firmware-4-8"}, {"name": "The Register", "url": "https://www.theregister.com/2026/firmware_boot"}],
        ),
        (
            "Tech",
            "Browser Makers Ship Post-Quantum TLS by Default",
            "Chromium and Firefox enabled hybrid ML-KEM key exchange by default in stable desktop releases this week. Engineers said handshake overhead adds under two milliseconds on broadband links.",
            [
                "Developers behind Chromium and Firefox turned on hybrid post-quantum TLS key exchange for all stable desktop users this week.",
                "Network telemetry from major content delivery networks showed median handshake latency rising by less than two milliseconds.",
            ],
            [{"name": "Ars Technica", "url": "https://arstechnica.com/tech/post-quantum-tls"}],
        ),
        (
            "Tech",
            "Linux Kernel 6.19 Drops Legacy Parallel Support",
            "Kernel maintainers merged patches retiring unmaintained parallel-port scanner drivers ahead of the 6.19 release window. Roughly 42,000 lines of obsolete C code were removed from the tree.",
            [
                "Linux kernel subsystem maintainers finalized the removal of legacy parallel-port drivers slated for the upcoming 6.19 release.",
                "Contributors said the cleanup sheds roughly 42,000 lines of untested code that had no active hardware maintainers.",
            ],
            [{"name": "The Register", "url": "https://www.theregister.com/2026/linux_6_19"}],
        ),
        (
            "Tech",
            "Subsea Fiber Cable Links Lisbon to Fortaleza",
            "Consortium engineers completed final optical testing on a 6,200-kilometer Atlantic fiber cable connecting Portugal and Brazil. Commercial capacity opens next week at 240 terabits per second.",
            [
                "A telecom consortium finished end-to-end repeater testing on a 6,200-kilometer subsea fiber cable linking Lisbon and Fortaleza.",
                "Operators said the 12-fiber-pair system delivers up to 240 terabits per second and cuts round-trip latency between South America and southern Europe.",
            ],
            [{"name": "BBC Technology", "url": "https://www.bbc.com/news/technology-atlantic-cable"}],
        ),
        (
            "Tech",
            "Right-to-Repair Rules Take Effect for Laptops",
            "New state repair mandates took effect Tuesday requiring laptop makers to sell replacement batteries and schematics to independent shops for five years. Trade groups published parts catalogs online.",
            [
                "Updated electronics repair laws went into force Tuesday, requiring notebook manufacturers to supply OEM batteries, hinges and service manuals to independent repair shops.",
                "Consumer advocacy groups said parts pricing now matches authorized service-center rates across four major PC brands.",
            ],
            [{"name": "Ars Technica", "url": "https://arstechnica.com/tech/laptop-repair-rules"}],
        ),
        # --- Science (5 unique) ---
        (
            "Science",
            "Deep Borehole Core Maps Ancient Antarctic Ice",
            "Glaciologists recovered a 2.8-kilometer ice core from East Antarctica containing trapped air bubbles estimated at 1.2 million years old. Analysis will track shifts in glacial cycle length.",
            [
                "An international drilling team in East Antarctica extracted a continuous 2.8-kilometer ice core reaching bedrock, project coordinators confirmed Monday.",
                "Preliminary radar dating places the deepest basal layers at roughly 1.2 million years old, spanning the Mid-Pleistocene Transition.",
            ],
            [{"name": "Quanta Magazine", "url": "https://www.quantamagazine.org/antarctic-ice-core"}, {"name": "BBC Science", "url": "https://www.bbc.com/news/science-ice-core"}],
        ),
        (
            "Science",
            "Orbiter Maps Buried Water Ice on Mars Equator",
            "Radar soundings from Europe's Mars Express spacecraft revealed layered ice deposits three kilometers thick beneath equatorial dust plains. Researchers said the finding revises Martian climate models.",
            [
                "Scientists analyzing 15 years of Mars Express orbital radar data reported thick subsurface water-ice layers near the planet's equator.",
                "Planetary geologists said the buried deposits likely formed during an earlier era of higher axial tilt and were sealed beneath volcanic ash.",
            ],
            [{"name": "NASA Breaking News", "url": "https://www.nasa.gov/mars-equator-ice"}],
        ),
        (
            "Science",
            "Mathematicians Narrow Prime Gap Bound Again",
            "A collaborative number-theory paper tightened the upper bound on gaps between consecutive primes in short intervals. Reviewers verified the proof's sieve estimates using Lean formal checks.",
            [
                "A five-author preprint posted Monday improved the known upper bound on prime gaps within short numerical intervals.",
                "The team formally verified key analytic sieve lemmas in the Lean proof assistant prior to journal submission.",
            ],
            [{"name": "Quanta Magazine", "url": "https://www.quantamagazine.org/prime-gap-bound"}],
        ),
        (
            "Science",
            "Deep-Sea Survey Charts 14 New Hydrothermal Vents",
            "Oceanographers aboard a Woods Hole research vessel mapped 14 previously unknown hydrothermal vents along the Mid-Cayman Rise. Autonomous gliders sampled mineral plumes at 4,900 meters depth.",
            [
                "Marine geologists mapped 14 active hydrothermal vent chimneys along the Mid-Cayman Rise during a three-week autonomous sonar survey.",
                "Water samples collected at 4,900 meters showed high dissolved hydrogen concentrations supporting dense blind-shrimp colonies.",
            ],
            [{"name": "BBC Science", "url": "https://www.bbc.com/news/science-hydrothermal-vents"}],
        ),
        (
            "Science",
            "Solar Probe Completes Closest Corona Flyby",
            "NASA's Parker Solar Probe transmitted a healthy beacon signal after skimming 6.1 million kilometers above the solar surface. Telemetry from its magnetic field sensors will downlink next week.",
            [
                "Flight controllers at Johns Hopkins Applied Physics Laboratory received a nominal status tone from Parker Solar Probe after its latest perihelion pass.",
                "The spacecraft's carbon-composite shield withstood temperatures near 980 degrees Celsius while sampling fast solar wind streams.",
            ],
            [{"name": "NASA Breaking News", "url": "https://www.nasa.gov/parker-corona-flyby"}],
        ),
        # --- Politics (5 unique) ---
        (
            "Politics",
            "Senate Panel Advances Federal Aviation Safety Bill",
            "The Senate Commerce Committee voted 21-6 to advance a five-year aviation staffing and radar modernization bill. Floor debate is scheduled for mid-January.",
            [
                "The Senate Commerce Committee approved a bipartisan five-year aviation safety and air-traffic modernization package by a 21-6 vote on Tuesday.",
                "The measure authorizes hiring 3,000 additional controllers and accelerates replacement of aging terminal radar systems.",
            ],
            [{"name": "PBS NewsHour Politics", "url": "https://www.pbs.org/newshour/politics/aviation-safety-bill"}, {"name": "Politico Congress", "url": "https://www.politico.com/news/senate-faa-bill"}],
        ),
        (
            "Politics",
            "Supreme Court Sets Spring Oral Arguments on EPA",
            "The Supreme Court scheduled April oral arguments on state challenges to federal interstate air-quality enforcement rules. Lower courts split on how agencies weigh compliance costs.",
            [
                "The U.S. Supreme Court set April arguments in consolidated cases challenging the Environmental Protection Agency's interstate ozone enforcement formula.",
                "Briefs from 11 states contend federal regulators exceeded statutory authority under the Clean Air Act.",
            ],
            [{"name": "PBS NewsHour Politics", "url": "https://www.pbs.org/newshour/politics/scotus-epa-arguments"}],
        ),
        (
            "Politics",
            "House Passes Extension of Rural Broadband Grants",
            "The House voted 312-104 to extend federal rural fiber-optic construction grants through 2029. State broadband offices said the extension prevents delays on 400 pending county builds.",
            [
                "The House of Representatives passed a four-year reauthorization of rural fiber broadband matching grants by a 312-104 margin.",
                "State telecom directors had warned that existing grant obligation deadlines risked stalling active trenching contracts in mountainous counties.",
            ],
            [{"name": "Politico Congress", "url": "https://www.politico.com/news/house-broadband-grants"}],
        ),
        (
            "Politics",
            "Treasury Details Direct Tax Filing Pilot Expansion",
            "The Treasury Department expanded its direct electronic tax filing option to 25 states for the upcoming filing season. Officials estimated 30 million households qualify under current rules.",
            [
                "Treasury officials published final eligibility guidelines expanding the IRS direct electronic filing system to 25 participating states.",
                "The agency said standard W-2, Social Security and child tax credit returns will be supported when filing opens in late January.",
            ],
            [{"name": "BBC US & Canada", "url": "https://www.bbc.com/news/us-treasury-direct-file"}],
        ),
        (
            "Politics",
            "Bipartisan Governors Group Urges Grid Permitting",
            "Twelve state governors urged Congress to standardize interstate high-voltage transmission siting timelines. State energy offices cited seven-year queues for regional power lines.",
            [
                "Twelve Democratic and Republican governors signed a joint letter asking congressional leaders to streamline interstate transmission permitting.",
                "Regional grid operators report more than 1,400 gigawatts of generation projects waiting for high-voltage interconnection upgrades.",
            ],
            [{"name": "Politico Congress", "url": "https://www.politico.com/news/governors-grid-permitting"}],
        ),
        # --- Local (NY Metro / NJ — 5 unique) ---
        (
            "Local",
            "NJ Transit Adds Six Express Trains on Northeast Line",
            "NJ Transit will add six weekday peak express trains along the Northeast Corridor starting February 2. Commuters from New Brunswick and Metropark will see seven-minute faster runs to Penn Station.",
            [
                "NJ Transit approved timetable changes adding six weekday peak-direction express trains on the Northeast Corridor beginning February 2.",
                "Agency planners said newly delivered multilevel cars freed enough equipment to trim seven minutes off express runs from New Brunswick to New York Penn Station.",
            ],
            [{"name": "New Jersey Monitor", "url": "https://newjerseymonitor.com/nj-transit-express-trains"}, {"name": "NJ 101.5", "url": "https://nj1015.com/nj-transit-schedule-update"}],
        ),
        (
            "Local",
            "Gateway Tunnel Crews Finish Palisades Shaft Dig",
            "Contractors on the Hudson River Gateway rail tunnel completed excavation of the vertical ventilation shaft in North Bergen. Tunnel boring machines are scheduled to launch next spring.",
            [
                "Gateway Development Commission officials announced crews finished excavating the 120-foot ventilation shaft in North Bergen on Monday.",
                "Concrete lining work will proceed through winter ahead of assembling two hard-rock tunnel boring machines for the Palisades segment.",
            ],
            [{"name": "Gothamist", "url": "https://gothamist.com/news/gateway-tunnel-palisades-shaft"}],
        ),
        (
            "Local",
            "Port Authority Sets 2026 Newark Terminal Upgrades",
            "The Port Authority approved USD 185 million for AirTrain track replacements and new gate power hookups at Newark Liberty International Airport. Overnight maintenance begins in March.",
            [
                "Port Authority commissioners approved USD 185 million in capital spending for Newark Liberty's AirTrain guideway and Terminal B electrical upgrades.",
                "Airport operations staff said overnight shuttle buses will replace AirTrain segments between 1 a.m. and 4 a.m. during spring track work.",
            ],
            [{"name": "NJ 101.5", "url": "https://nj1015.com/newark-airport-airtrain-work"}, {"name": "Gothamist", "url": "https://gothamist.com/news/port-authority-newark-upgrades"}],
        ),
        (
            "Local",
            "New Jersey Expands Coastal Flood Sensor Network",
            "State environmental officials installed 28 new tide-gauge and street-flood sensors across Bergen, Hudson and Monmouth counties. Live water-level maps are now open to local emergency crews.",
            [
                "The New Jersey Department of Environmental Protection activated 28 solar-powered flood sensors along tidal rivers and coastal roadways.",
                "County emergency coordinators said minute-by-minute readings help crews close low-lying underpasses before peak king-tide surges.",
            ],
            [{"name": "New Jersey Monitor", "url": "https://newjerseymonitor.com/nj-flood-sensor-network"}],
        ),
        (
            "Local",
            "PATH Opens Upgraded Signal System on Hoboken Line",
            "PATH rail completed weekend testing of automatic train-control signals between Hoboken and 33rd Street. Officials said the upgrade allows tighter weekday rush-hour headways.",
            [
                "Port Authority engineers finished cutover testing for positive train control along the Hoboken-to-33rd Street PATH corridor over the weekend.",
                "Operations managers said the digital signaling supports running trains every three minutes during peak morning periods.",
            ],
            [{"name": "Gothamist", "url": "https://gothamist.com/news/path-hoboken-signal-upgrade"}, {"name": "Patch NJ", "url": "https://patch.com/new-jersey/hoboken/path-signals"}],
        ),
    ]

    stories: list[dict[str, Any]] = []
    # Interleave across topics so the first 30 stories contain 5 distinct stories per topic.
    per_topic: dict[str, list[tuple[str, str, str, list[str], list[dict[str, str]]]]] = {}
    for t in templates:
        per_topic.setdefault(t[0], []).append(t)
    ordered_templates: list[tuple[str, str, str, list[str], list[dict[str, str]]]] = []
    for round_idx in range(5):
        for topic_name in CANONICAL_TOPICS:
            ordered_templates.append(per_topic[topic_name][round_idx])

    for i in range(count):
        base = ordered_templates[i % len(ordered_templates)]
        topic = single_topic or base[0]
        day_offset = 0 if i < 30 else ((i - 30) // 30) + 1
        day_offset = min(day_offset, 13)
        ts = now_ts - day_offset * 86400 - (i % 30) * 180
        date_prefix = datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%y%m%d")
        edition_date = datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")
        suffix = hashlib.sha256(f"fixture-{count}-{topic}-{i}".encode()).hexdigest()[:8]
        headline = base[1] if i < len(ordered_templates) else f"{base[1][:47]} #{i + 1}"
        if len(headline) > 55:
            headline = headline[:55].rstrip()
        stories.append(
            {
                "id": f"{date_prefix}-{suffix}",
                "edition_date": edition_date,
                "topic": topic,
                "headline": headline,
                "web_headline": headline,
                "blurb": base[2],
                "body": base[3],
                "sources": base[4],
                "sources_label": ", ".join(s["name"] for s in base[4])[:48],
                "timestamp": ts,
                "rank": (i % 30) + 1,
            }
        )
    return stories


def cmd_seed_fixtures(cfg: dict[str, Any], *, also_populate_db: bool = True) -> dict[str, Any]:
    """Generate shared synthetic fixtures in fixtures/ and optionally export local site_build/."""
    now_ts = int(time.time())
    fixtures_dir = REPO_ROOT / "fixtures"
    fixtures_dir.mkdir(parents=True, exist_ok=True)
    web_base = str(cfg["settings"].get("web_base_url", "https://remco28.github.io/news-casino/"))

    specs = [
        ("daily-30.json", 30, None),
        ("stress-420.json", 420, None),
        ("edge-1story.json", 1, "Science"),
        ("edge-1topic.json", 8, "Tech"),
    ]
    written: dict[str, int] = {}
    for fname, count, single_topic in specs:
        stories = build_synthetic_stories(count, now_ts, single_topic=single_topic)
        payload = {
            "schema_version": 1,
            "generated_at": now_ts,
            "edition_at": now_ts,
            "web_base_url": web_base,
            "topics": list(CANONICAL_TOPICS),
            "stories": [
                {
                    "id": s["id"],
                    "topic": s["topic"],
                    "headline": s["headline"],
                    "blurb": s["blurb"],
                    "sources": s["sources_label"],
                    "timestamp": s["timestamp"],
                    "edition_date": s["edition_date"],
                }
                for s in stories
            ],
        }
        raw = json.dumps(payload, ensure_ascii=True, separators=(",", ":"))
        atomic_write_text(fixtures_dir / fname, raw)
        written[fname] = len(raw.encode("utf-8"))

    export_info = None
    if also_populate_db:
        state_dir = REPO_ROOT / cfg["settings"].get("state_dir", "pipeline/state")
        conn = db.init_db(state_dir)
        # Seed a realistic 2-day fixture (30 today + 18 yesterday = 48 stories) so both
        # Daily Shoe and Back Issues can be tested immediately in the web reader & Playdate!
        if not db.get_active_stories(conn, now_ts=now_ts):
            stories = build_synthetic_stories(48, now_ts)
            for s in stories:
                db.insert_story(
                    conn,
                    story_id=s["id"],
                    now_ts=s["timestamp"],
                    retention_days=14,
                    topic=s["topic"],
                    headline=s["headline"],
                    web_headline=s["web_headline"],
                    blurb=s["blurb"],
                    body=s["body"],
                    sources=s["sources"],
                    sources_label=s["sources_label"],
                    rank=s["rank"],
                )
            conn.commit()
            db.record_run(
                conn,
                started_at=now_ts - 4,
                finished_at=now_ts,
                status="ok",
                llm_provider="fixture_seed",
                stories_added=len(stories),
                clusters_attempted=len(stories),
                clusters_failed=0,
                total_active_stories=len(stories),
                feed_metrics=[{"name": "Fixture Wire", "topic": "World", "fetched": len(stories), "extracted": len(stories), "failed": 0, "error": None}],
            )
        export_info = export_site(conn, cfg, now_ts=now_ts, force_drop_guard=True)
        conn.close()

    return {"fixtures_bytes": written, "export": export_info}


def cmd_check_feeds(cfg: dict[str, Any], feeds_cfg: dict[str, Any]) -> dict[str, Any]:
    """Feasibility probe: test RSS fetch + 1-article trafilatura extraction for every feed."""
    now_ts = int(time.time())
    extraction_cfg = cfg.get("extraction", {})
    max_age_hours = int(cfg["settings"].get("article_max_age_hours", 72))
    results: list[dict[str, Any]] = []

    for feed in feeds_cfg.get("feeds", []):
        cands, metric = fetch_feed_candidates(
            feed,
            now_ts=now_ts,
            max_age_hours=max_age_hours,
            is_seen_fn=lambda _u: False,
            extraction_cfg=extraction_cfg,
        )
        sample_chars = 0
        sample_ok = False
        if cands:
            text = extract_article_text(cands[0], extraction_cfg=extraction_cfg)
            if text:
                sample_chars = len(text)
                sample_ok = True
        results.append(
            {
                "name": feed["name"],
                "topic": feed["topic"],
                "rss_error": metric["error"],
                "fresh_candidates": len(cands),
                "skipped_old": metric["skipped_old"],
                "sample_extracted": sample_ok,
                "sample_chars": sample_chars,
            }
        )
    return {"checked_at": now_ts, "feeds": results}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="News Casino backend pipeline")
    parser.add_argument("--config", default=str(REPO_ROOT / "pipeline" / "config.yaml"))
    parser.add_argument("--feeds", default=str(REPO_ROOT / "pipeline" / "feeds.yaml"))

    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init", help="Explicitly initialize a fresh SQLite archive")

    gen_p = sub.add_parser("generate", help="Fetch RSS, cluster, extract, synthesize, and export")
    gen_p.add_argument("--provider", choices=["claude_cli", "codex_cli", "mock"], default=None)
    gen_p.add_argument("--max-stories", type=int, default=None)
    gen_p.add_argument("--dry-run", action="store_true")

    exp_p = sub.add_parser("export", help="Export static JSON and web reader from SQLite")
    exp_p.add_argument("--force", action="store_true", help="Bypass drop-ratio guard")

    sub.add_parser("publish", help="Force-push exported site_build/ to single-commit orphan gh-pages")

    fix_p = sub.add_parser("seed-fixtures", help="Write shared synthetic fixtures and optional local site_build")
    fix_p.add_argument("--fixtures-only", action="store_true")

    sub.add_parser("status", help="Print archive summary")
    sub.add_parser("check-feeds", help="Test RSS parsing & article extraction feasibility for all feeds")

    args = parser.parse_args(argv)
    cfg = load_yaml(pathlib.Path(args.config))
    feeds_cfg = load_yaml(pathlib.Path(args.feeds))

    if args.command == "init":
        state_dir = REPO_ROOT / cfg["settings"].get("state_dir", "pipeline/state")
        conn = db.init_db(state_dir)
        conn.close()
        print(json.dumps({"ok": True, "db": str(db.db_path_for(state_dir))}))
        return 0

    if args.command == "generate":
        result = cmd_generate(
            cfg,
            feeds_cfg,
            provider_override=args.provider,
            max_stories_override=args.max_stories,
            dry_run=args.dry_run,
        )
        print(json.dumps(result, indent=2))
        return 0 if result["status"] != "error" else 1

    if args.command == "export":
        state_dir = REPO_ROOT / cfg["settings"].get("state_dir", "pipeline/state")
        conn = db.open_existing_db(state_dir)
        try:
            info = export_site(conn, cfg, force_drop_guard=args.force)
        finally:
            conn.close()
        print(json.dumps(info, indent=2))
        return 0

    if args.command == "publish":
        info = cmd_publish(cfg)
        print(json.dumps(info, indent=2))
        return 0

    if args.command == "seed-fixtures":
        info = cmd_seed_fixtures(cfg, also_populate_db=not args.fixtures_only)
        print(json.dumps(info, indent=2))
        return 0

    if args.command == "status":
        state_dir = REPO_ROOT / cfg["settings"].get("state_dir", "pipeline/state")
        conn = db.open_existing_db(state_dir)
        try:
            now = int(time.time())
            active = db.get_active_stories(conn, now_ts=now)
            last_ed = db.get_last_published_edition(conn)
            print(json.dumps({"active_stories": len(active), "last_edition": last_ed}, indent=2))
        finally:
            conn.close()
        return 0

    if args.command == "check-feeds":
        report = cmd_check_feeds(cfg, feeds_cfg)
        print(json.dumps(report, indent=2))
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())

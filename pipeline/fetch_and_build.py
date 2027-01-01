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
    scan_for_secrets,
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
    deadline: float | None = None,
    max_failures_remaining: int | None = None,
    call_metrics: dict[str, int] | None = None,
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
    provider_failures = 0

    for attempt in range(attempts):
        if max_failures_remaining is not None and provider_failures >= max_failures_remaining:
            break
        effective_timeout = timeout_sec
        if deadline is not None:
            remaining = int(deadline - time.monotonic())
            if remaining < 15:
                last_err = "Global run deadline reached"
                break
            effective_timeout = min(timeout_sec, remaining)
        try:
            raw = provider.call_json(
                prompt,
                model_tier="fast",
                json_schema=PASS1_JSON_SCHEMA,
                timeout_sec=effective_timeout,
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
            if call_metrics is not None:
                call_metrics["provider_failures"] = provider_failures
            return clean_clusters, None
        except LLMAuthError:
            provider_failures += 1
            if call_metrics is not None:
                call_metrics["provider_failures"] = provider_failures
            raise
        except Exception as exc:
            provider_failures += 1
            last_err = str(exc)
            if attempt + 1 < attempts:
                continue

    if call_metrics is not None:
        call_metrics["provider_failures"] = provider_failures
    return _deterministic_fallback_clusters(candidates, max_clusters), f"Pass 1 fallback used: {last_err}"


def run_pass2_for_cluster(
    provider: LLMProvider,
    cluster_topic: str,
    extracted_sources: list[tuple[CandidateArticle, str]],
    *,
    timeout_sec: int,
    allow_retry: bool = True,
    extra_forbidden: tuple[str, ...] = (),
    deadline: float | None = None,
    max_failures_remaining: int | None = None,
    call_metrics: dict[str, int] | None = None,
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
    provider_failures = 0

    for attempt in range(attempts):
        if max_failures_remaining is not None and provider_failures >= max_failures_remaining:
            break
        effective_timeout = timeout_sec
        if deadline is not None:
            remaining = int(deadline - time.monotonic())
            if remaining < 15:
                last_errors.append("Global run deadline reached")
                break
            effective_timeout = min(timeout_sec, remaining)
        try:
            raw = provider.call_json(
                prompt,
                model_tier="smart",
                json_schema=PASS2_JSON_SCHEMA,
                timeout_sec=effective_timeout,
            )
        except LLMAuthError:
            provider_failures += 1
            if call_metrics is not None:
                call_metrics["provider_failures"] = provider_failures
            raise
        except Exception as exc:
            provider_failures += 1
            last_errors = [str(exc)]
            continue

        clean, errors = validate_and_sanitize_story(
            raw,
            fallback_topic=cluster_topic,
            sources=verified_sources,
            extra_forbidden=extra_forbidden,
        )
        if clean is not None:
            if call_metrics is not None:
                call_metrics["provider_failures"] = provider_failures
            return clean, []
        # Editorial validation failures (e.g. short blurb) do NOT count as provider transport failures (N2).
        last_errors = errors
        if attempt + 1 < attempts:
            prompt = (
                prompt
                + "\n\nPREVIOUS ATTEMPT FAILED VALIDATION ("
                + "; ".join(errors)
                + "). Fix those exact issues and return valid JSON."
            )

    if call_metrics is not None:
        call_metrics["provider_failures"] = provider_failures
    return None, last_errors


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _build_status_payload(
    conn: Any,
    *,
    now: int,
    edition_at: int,
    total_active_stories: int,
    playdate_story_count: int,
    playdate_json_bytes: int,
) -> dict[str, Any]:
    last_run = conn.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 1").fetchone()
    return {
        "schema_version": 1,
        "last_run": int(last_run["finished_at"] or now) if last_run else now,
        "edition_at": edition_at,
        "status": str(last_run["status"]) if last_run else "ok",
        "llm_provider": str(last_run["llm_provider"]) if last_run else "none",
        "stories_added": int(last_run["stories_added"]) if last_run else 0,
        "clusters_attempted": int(last_run["clusters_attempted"]) if last_run else 0,
        "clusters_failed": int(last_run["clusters_failed"]) if last_run else 0,
        "total_active_stories": total_active_stories,
        "playdate_story_count": playdate_story_count,
        "playdate_json_bytes": playdate_json_bytes,
        "feeds": json.loads(last_run["feed_metrics_json"]) if last_run else [],
    }


def export_status_only(
    conn: Any,
    cfg: dict[str, Any],
    *,
    now_ts: int | None = None,
) -> bool:
    """Update status.json on total outage while preserving ONLY the last *published* bundle (R4).

    Returns True iff a verified last-published bundle is ready in output_dir for status-only push.
    """
    now = int(now_ts if now_ts is not None else time.time())
    settings = cfg["settings"]
    state_dir = REPO_ROOT / settings.get("state_dir", "pipeline/state")
    out_dir = REPO_ROOT / settings.get("output_dir", "site_build")
    out_dir.mkdir(parents=True, exist_ok=True)

    last_pub = db.get_last_published_edition(conn)

    pd_path = out_dir / "playdate.json"
    web_path = out_dir / "web.json"
    meta_path = out_dir / "edition_meta.json"
    snapshot_dir = state_dir / "published_snapshot"

    # If output_dir holds an unpushed pending export, restore the last published snapshot
    # so an outage run can NEVER publish an unpushed pending edition!
    verified_pub_bundle = False
    if last_pub is not None:
        def _bundle_matches_published(directory: pathlib.Path) -> bool:
            m_path = directory / "edition_meta.json"
            p_path = directory / "playdate.json"
            w_path = directory / "web.json"
            if not (m_path.exists() and p_path.exists() and w_path.exists()):
                return False
            try:
                m = json.loads(m_path.read_text(encoding="utf-8"))
                return (
                    int(m.get("rev", -1)) == int(last_pub["rev"])
                    and _sha256_bytes(p_path.read_bytes()) == last_pub["playdate_sha256"]
                    and _sha256_bytes(w_path.read_bytes()) == m.get("web_sha256")
                )
            except Exception:
                return False

        if _bundle_matches_published(out_dir):
            verified_pub_bundle = True
        elif _bundle_matches_published(snapshot_dir):
            for fname in ("playdate.json", "web.json", "index.html", ".nojekyll", "edition_meta.json"):
                src = snapshot_dir / fname
                if src.exists():
                    atomic_write_text(out_dir / fname, src.read_text(encoding="utf-8"))
            verified_pub_bundle = _bundle_matches_published(out_dir)

    edition_at = db.get_last_edition_at(conn)
    active = db.get_active_stories(conn, now_ts=now)
    pd_count = len(active)
    pd_bytes = 0
    if pd_path.exists():
        try:
            raw_pd = pd_path.read_bytes()
            pd_bytes = len(raw_pd)
            pd_doc = json.loads(raw_pd.decode("utf-8"))
            pd_count = len(pd_doc.get("stories") or [])
            edition_at = int(pd_doc.get("edition_at") or edition_at)
        except Exception:
            pass

    status_obj = _build_status_payload(
        conn,
        now=now,
        edition_at=edition_at,
        total_active_stories=len(active),
        playdate_story_count=pd_count,
        playdate_json_bytes=pd_bytes,
    )
    status_json = json.dumps(status_obj, ensure_ascii=True, indent=2)
    status_sha = _sha256_bytes(status_json.encode("utf-8"))
    atomic_write_text(out_dir / "status.json", status_json)

    if verified_pub_bundle and meta_path.exists():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            if isinstance(meta, dict):
                meta["status_sha256"] = status_sha
                meta["status_only"] = True
                atomic_write_text(
                    meta_path,
                    json.dumps(meta, ensure_ascii=True, indent=2),
                )
                return True
        except Exception:
            return False
    return False


def export_site(
    conn: Any,
    cfg: dict[str, Any],
    *,
    now_ts: int | None = None,
    force_drop_guard: bool = False,
    allow_empty: bool = False,
    extra_forbidden: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Export playdate.json, web.json, status.json, web/index.html, and edition_meta.json."""
    now = int(now_ts if now_ts is not None else time.time())
    settings = cfg["settings"]
    out_dir = REPO_ROOT / settings.get("output_dir", "site_build")
    out_dir.mkdir(parents=True, exist_ok=True)

    max_stories = int(settings.get("max_playdate_stories", 450))
    max_bytes = int(settings.get("max_playdate_bytes", 350000))
    retention_days = max(1, int(settings.get("retention_days", 14)))
    web_base_url = str(settings.get("web_base_url", "https://remco28.github.io/news-casino/"))
    max_drop_ratio = float(cfg.get("publishing", {}).get("max_story_drop_ratio", 0.5))

    active = db.get_active_stories(conn, now_ts=now, max_stories=max_stories)
    edition_at = db.get_last_edition_at(conn)

    if len(active) == 0 and not force_drop_guard and not allow_empty:
        raise RuntimeError(
            "Export refused: 0 active stories in archive (pass --force to export an empty edition)."
        )

    # Guard against accidental catastrophic wipe compared to last *published* edition.
    # Uses exact per-story expiry timestamps when recorded (F16), falling back to linear estimate.
    prev_edition = db.get_last_published_edition(conn)
    if not force_drop_guard and prev_edition and prev_edition["story_count"] >= 10:
        exp_json = prev_edition.get("expiry_timestamps_json")
        if exp_json:
            try:
                prev_expiries = json.loads(exp_json)
                expected_baseline = float(sum(1 for exp in prev_expiries if int(exp) > now))
            except Exception:
                expected_baseline = float(prev_edition["story_count"])
        else:
            ref_ts = int(
                prev_edition.get("edition_at")
                or prev_edition.get("published_at")
                or prev_edition["generated_at"]
            )
            elapsed_days = max(0.0, (now - ref_ts) / 86400.0)
            surviving_ratio = max(0.0, 1.0 - (elapsed_days / retention_days))
            expected_baseline = prev_edition["story_count"] * surviving_ratio

        min_allowed = expected_baseline * (1.0 - max_drop_ratio)
        if expected_baseline >= 10.0 and len(active) < min_allowed:
            raise RuntimeError(
                f"Export refused by drop guard: active story count dropped to {len(active)} "
                f"(expected surviving baseline {expected_baseline:.1f} from published count "
                f"{prev_edition['story_count']}; floor {min_allowed:.1f})."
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

    pd_sha256 = _sha256_bytes(playdate_json.encode("utf-8"))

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
    web_sha256 = _sha256_bytes(web_json.encode("utf-8"))

    # Defense-in-depth pre-export secret scan over final serialized artifacts.
    if scan_for_secrets(playdate_json, extra_forbidden) or scan_for_secrets(
        web_json, extra_forbidden
    ):
        raise RuntimeError(
            "Export aborted: secret or private local path detected in serialized feed JSON."
        )

    status_obj = _build_status_payload(
        conn,
        now=now,
        edition_at=edition_at,
        total_active_stories=len(active),
        playdate_story_count=len(pd_stories),
        playdate_json_bytes=len(playdate_json.encode("utf-8")),
    )
    status_json = json.dumps(status_obj, ensure_ascii=True, indent=2)
    status_sha256 = _sha256_bytes(status_json.encode("utf-8"))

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
        expiry_timestamps=[int(s["expires_at"]) for s in active],
    )
    edition_meta = {
        "rev": rev,
        "generated_at": now,
        "edition_at": edition_at,
        "story_count": len(active),
        "playdate_sha256": pd_sha256,
        "web_sha256": web_sha256,
        "status_sha256": status_sha256,
        "status_only": False,
    }
    atomic_write_text(
        out_dir / "edition_meta.json",
        json.dumps(edition_meta, ensure_ascii=True, indent=2),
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
    require_isolated_worker: bool = True,
) -> dict[str, Any]:
    settings = cfg["settings"]
    llm_cfg = dict(cfg.get("llm", {}))
    if provider_override:
        llm_cfg["provider"] = provider_override
    provider = build_provider(llm_cfg)

    if require_isolated_worker and provider.name != "mock" and not llm_cfg.get("worker_user"):
        raise RuntimeError(
            "Isolated worker required by default for production generation, but llm.worker_user is unset in config.yaml "
            "(pass --allow-unisolated-worker only for local dev smoke tests)."
        )

    state_dir = REPO_ROOT / settings.get("state_dir", "pipeline/state")
    conn = db.open_existing_db(state_dir)
    if provider.name == "mock" and not dry_run:
        # Tag mock-generated archives so cmd_publish() never pushes synthetic stories (F06).
        db.mark_synthetic_db(conn)

    started_at = int(time.time())
    run_edition_date = datetime.fromtimestamp(started_at, tz=timezone.utc).strftime("%Y-%m-%d")
    deadline = time.monotonic() + float(settings.get("max_run_seconds", 2280))

    retention_days = int(settings.get("retention_days", 14))
    url_history_days = int(settings.get("url_history_days", 180))
    article_max_age_hours = int(settings.get("article_max_age_hours", 72))
    target_daily = int(max_stories_override or settings.get("target_daily_stories", 30))
    extraction_cfg = cfg.get("extraction", {})

    seen_cutoff = started_at - url_history_days * 86400
    all_candidates: list[CandidateArticle] = []
    seen_run_urls: set[str] = set()
    feed_metrics: list[dict[str, Any]] = []
    feed_metrics_by_name: dict[str, dict[str, Any]] = {}

    run_status = "ok"
    run_error: str | None = None

    # Stage 1: Fetch RSS feeds safely and deduplicate identical canonical URLs across feeds.
    next_cand_id = 1
    for feed in feeds_cfg.get("feeds", []):
        if time.monotonic() >= deadline - 15:
            run_status = "partial"
            run_error = "Global run deadline reached during feed fetch"
            break
        cands, metric = fetch_feed_candidates(
            feed,
            now_ts=started_at,
            max_age_hours=article_max_age_hours,
            is_seen_fn=lambda u: db.is_url_seen(conn, u, seen_cutoff),
            extraction_cfg=extraction_cfg,
            id_start=next_cand_id,
        )
        deduped_cands: list[CandidateArticle] = []
        for cand in cands:
            if cand.canonical_url in seen_run_urls:
                metric["skipped_seen"] = int(metric.get("skipped_seen", 0)) + 1
                continue
            seen_run_urls.add(cand.canonical_url)
            deduped_cands.append(cand)
        all_candidates.extend(deduped_cands)
        next_cand_id += len(cands)
        feed_metrics.append(metric)
        feed_metrics_by_name[metric["name"]] = metric

    cand_by_id = {c.candidate_id: c for c in all_candidates}
    all_feeds_failed = bool(feed_metrics) and all(m.get("error") for m in feed_metrics)

    # Stage 2: Pass 1 triage & clustering (shares consecutive-failure budget with Pass 2).
    recent_headlines = db.get_recent_headlines(conn, started_at, days=3)
    pass1_timeout = int(llm_cfg.get(provider.name, {}).get("pass1_timeout_sec", 120))
    pass2_timeout = int(llm_cfg.get(provider.name, {}).get("pass2_timeout_sec", 90))
    allow_retry = bool(llm_cfg.get("allow_single_retry", True))
    max_consec_fail = int(llm_cfg.get("max_consecutive_failures", 3))

    clusters: list[dict[str, Any]] = []
    consec_failures = 0

    if all_feeds_failed:
        run_status = "error"
        run_error = "All feeds failed"
    elif all_candidates:
        remaining = int(deadline - time.monotonic())
        if remaining < 15:
            run_status = "partial"
            run_error = "Global run deadline reached before Pass 1"
        else:
            p1_metrics: dict[str, int] = {}
            try:
                # Ask for slight oversupply (target + 6) so extraction failures still reach target.
                clusters, p1_warn = run_pass1(
                    provider,
                    all_candidates,
                    recent_headlines,
                    max_clusters=min(target_daily + 6, max(1, len(all_candidates))),
                    timeout_sec=min(pass1_timeout, remaining),
                    allow_retry=allow_retry,
                    deadline=deadline,
                    max_failures_remaining=max_consec_fail,
                    call_metrics=p1_metrics,
                )
                if p1_warn:
                    run_status = "partial"
                    run_error = p1_warn
                    consec_failures += int(p1_metrics.get("provider_failures", 1))
                else:
                    consec_failures = 0
            except LLMAuthError as exc:
                run_status = "error"
                run_error = f"LLM auth failure: {exc}"
                clusters = []

    # Stage 3 + Stage 4: Extract selected cluster URLs & synthesize 1 cluster/call.
    stories_added = 0
    clusters_attempted = 0
    clusters_failed = 0

    for cluster in clusters:
        if stories_added >= target_daily:
            break
        remaining = int(deadline - time.monotonic())
        if remaining < 15:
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
            if time.monotonic() >= deadline - 15:
                break
            cand = cand_by_id.get(cid)
            if not cand:
                continue
            if not dry_run and db.is_url_seen(conn, cand.canonical_url, seen_cutoff):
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

        remaining = int(deadline - time.monotonic())
        if remaining < 15:
            run_status = "partial"
            run_error = "Global run deadline reached"
            break

        call_metrics: dict[str, int] = {}
        try:
            clean, errors = run_pass2_for_cluster(
                provider,
                cluster["topic"],
                extracted_sources,
                timeout_sec=min(pass2_timeout, remaining),
                allow_retry=allow_retry,
                deadline=deadline,
                max_failures_remaining=max(1, max_consec_fail - consec_failures),
                call_metrics=call_metrics,
            )
        except LLMAuthError as exc:
            clusters_failed += 1
            if stories_added > 0:
                run_status = "partial"
                run_error = f"LLM auth failure after {stories_added} stories: {exc}"
                print(f"WARNING: {run_error}", file=sys.stderr)
            else:
                run_status = "error"
                run_error = f"LLM auth failure during Pass 2: {exc}"
            break

        if clean is None:
            clusters_failed += 1
            consec_failures += int(call_metrics.get("provider_failures", 0))
            continue

        consec_failures = 0
        if not dry_run:
            fresh_sources = [
                (cand, text)
                for cand, text in extracted_sources
                if not db.is_url_seen(conn, cand.canonical_url, seen_cutoff)
            ]
            if not fresh_sources:
                continue
            now_story_ts = int(time.time())
            urls = [cand.canonical_url for cand, _ in fresh_sources]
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
                edition_date=run_edition_date,
            )
            for cand, _ in fresh_sources:
                db.mark_url_seen(conn, cand.canonical_url, cand.feed_name, now_story_ts, status="published")
            conn.commit()
        stories_added += 1

    if stories_added == 0 and all_candidates and run_status == "ok":
        run_status = "error" if clusters_failed > 0 else "ok"

    finished_at = int(time.time())
    status_only_publishable = False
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
        if run_status == "error" and stories_added == 0:
            status_only_publishable = export_status_only(conn, cfg, now_ts=finished_at)
            export_info = None
        else:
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
        "status_only_publishable": status_only_publishable,
    }


def cmd_publish(cfg: dict[str, Any], *, allow_empty: bool = False) -> dict[str, Any]:
    """Publish verified site_build/ to a single-commit orphan gh-pages branch."""
    settings = cfg["settings"]
    pub = cfg["publishing"]
    state_dir = REPO_ROOT / settings.get("state_dir", "pipeline/state")
    out_dir = REPO_ROOT / settings.get("output_dir", "site_build")

    for req in ("index.html", "playdate.json", "web.json", "status.json", "edition_meta.json"):
        if not (out_dir / req).exists():
            raise FileNotFoundError(f"Missing export artifact {out_dir / req}; run export first.")

    conn = db.open_existing_db(state_dir)
    try:
        if db.is_synthetic_db(conn):
            raise RuntimeError(
                "Publish refused: archive is tagged as synthetic fixture data."
            )

        meta_raw = (out_dir / "edition_meta.json").read_bytes()
        meta = json.loads(meta_raw.decode("utf-8"))
        status_only = bool(meta.get("status_only", False))

        expected_ed = (
            db.get_last_published_edition(conn)
            if status_only
            else db.get_latest_exported_edition(conn)
        )
        if not expected_ed:
            raise RuntimeError("No matching edition recorded in SQLite.")

        if int(meta.get("rev", -1)) != int(expected_ed["rev"]):
            raise RuntimeError(
                f"Publish refused: edition_meta rev {meta.get('rev')} != SQLite expected rev {expected_ed['rev']}."
            )

        # Read every published artifact into memory ONCE so staging has zero TOCTOU (F15).
        index_bytes = (out_dir / "index.html").read_bytes()
        pd_bytes = (out_dir / "playdate.json").read_bytes()
        web_bytes = (out_dir / "web.json").read_bytes()
        status_bytes = (out_dir / "status.json").read_bytes()
        nojekyll_path = out_dir / ".nojekyll"
        nojekyll_bytes = nojekyll_path.read_bytes() if nojekyll_path.exists() else b""

        pd_sha = _sha256_bytes(pd_bytes)
        web_sha = _sha256_bytes(web_bytes)
        status_sha = _sha256_bytes(status_bytes)

        if pd_sha != expected_ed["playdate_sha256"] or pd_sha != meta.get("playdate_sha256"):
            raise RuntimeError("Publish refused: playdate.json SHA-256 mismatch against recorded edition.")
        if web_sha != meta.get("web_sha256"):
            raise RuntimeError("Publish refused: web.json SHA-256 mismatch against edition_meta.json.")
        if status_sha != meta.get("status_sha256"):
            raise RuntimeError("Publish refused: status.json SHA-256 mismatch against edition_meta.json.")

        pd_text = pd_bytes.decode("utf-8")
        web_text = web_bytes.decode("utf-8")
        if scan_for_secrets(pd_text) or scan_for_secrets(web_text):
            raise RuntimeError("Publish refused: forbidden secret pattern detected in feed artifacts.")

        pd_doc = json.loads(pd_text)
        web_doc = json.loads(web_text)
        if (
            pd_doc.get("generated_at") != web_doc.get("generated_at")
            or pd_doc.get("generated_at") != meta.get("generated_at")
        ):
            raise RuntimeError("Publish refused: generated_at mismatch between playdate.json and web.json.")
        if not allow_empty and len(pd_doc.get("stories") or []) == 0:
            raise RuntimeError("Publish refused: playdate.json has 0 stories (pass --allow-empty to override).")

        remote_url = str(pub["git_remote_url"])
        branch = str(pub.get("branch", "gh-pages"))
        author_name = str(pub.get("commit_author_name", "News Casino Bot"))
        author_email = str(pub.get("commit_author_email", "news-casino-bot@users.noreply.github.com"))

        stage_dir = pathlib.Path(tempfile.mkdtemp(prefix="nc-ghpages-"))
        try:
            (stage_dir / "index.html").write_bytes(index_bytes)
            (stage_dir / "playdate.json").write_bytes(pd_bytes)
            (stage_dir / "web.json").write_bytes(web_bytes)
            (stage_dir / "status.json").write_bytes(status_bytes)
            (stage_dir / ".nojekyll").write_bytes(nojekyll_bytes)

            git_env = {
                **os.environ,
                "GIT_AUTHOR_NAME": author_name,
                "GIT_AUTHOR_EMAIL": author_email,
                "GIT_COMMITTER_NAME": author_name,
                "GIT_COMMITTER_EMAIL": author_email,
            }
            day_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
            commit_suffix = "status-only" if status_only else f"rev {expected_ed['rev']}"
            for git_cmd in (
                ["git", "init", "-b", branch],
                ["git", "add", "."],
                ["git", "commit", "-m", f"Daily news sync {day_str} ({commit_suffix})"],
                ["git", "push", "--force", remote_url, f"{branch}:{branch}"],
            ):
                subprocess.run(git_cmd, cwd=str(stage_dir), env=git_env, check=True)

            if not status_only:
                db.mark_edition_published(conn, int(expected_ed["rev"]), int(time.time()))
                # Save a verified snapshot of the published bundle so future outages preserve it (R4).
                snapshot_dir = state_dir / "published_snapshot"
                snapshot_dir.mkdir(parents=True, exist_ok=True)
                atomic_write_text(snapshot_dir / "index.html", index_bytes.decode("utf-8"))
                atomic_write_text(snapshot_dir / "playdate.json", pd_text)
                atomic_write_text(snapshot_dir / "web.json", web_text)
                atomic_write_text(snapshot_dir / ".nojekyll", nojekyll_bytes.decode("utf-8"))
                atomic_write_text(snapshot_dir / "edition_meta.json", meta_raw.decode("utf-8"))
            return {"published_rev": int(expected_ed["rev"]), "status_only": status_only, "branch": branch, "remote": remote_url}
        finally:
            shutil.rmtree(stage_dir, ignore_errors=True)
    finally:
        conn.close()


def build_synthetic_stories(count: int, now_ts: int, *, single_topic: str | None = None) -> list[dict[str, Any]]:
    """Build deterministic realistic synthetic wire stories (30 unique templates: 5 per topic)."""
    templates: list[tuple[str, str, str, list[str], list[dict[str, str]]]] = [
        # --- World (5 unique) ---
        (
            "World",
            "Maritime Treaty Ratified by 14 Pacific Nations",
            "Fourteen Pacific island states ratified a joint maritime monitoring pact in Suva on Tuesday after three years of talks. Signatories will share commercial satellite vessel-tracking logs across exclusive economic zones starting next month.",
            [
                "Fourteen Pacific island states ratified a joint maritime monitoring agreement in Suva on Tuesday, foreign ministry officials announced.",
                "Under the pact, national coast guards will pool commercial satellite transponder feeds to track unlicensed fishing fleets across overlapping economic zones beginning next month.",
            ],
            [{"name": "BBC World", "url": "https://www.bbc.com/news/world-pacific-treaty"}, {"name": "NPR World", "url": "https://www.npr.org/world/pacific-pact"}],
        ),
        (
            "World",
            "Nordic Grid Operators Link Offshore Wind Hubs",
            "Transmission agencies in Denmark, Norway and Germany signed an interconnection protocol in Copenhagen on Monday. The high-voltage link balances surplus North Sea wind output with Norwegian hydro storage across 18 million households.",
            [
                "Power grid operators in Denmark, Norway and Germany signed a cross-border dispatch agreement in Copenhagen on Monday.",
                "Engineers said automated load balancing between offshore wind farms and Norwegian hydro reservoirs will cut winter curtailment by 14 percent.",
            ],
            [{"name": "DW World", "url": "https://www.dw.com/en/nordic-wind-grid"}],
        ),
        (
            "World",
            "UN Agency Opens Grain Reserve Hub in Mombasa",
            "The World Food Programme inaugurated a climate-controlled 90,000-ton regional grain terminal at Kenya's port of Mombasa on Tuesday. Logistics officials said pre-positioned maize stocks cut emergency overland delivery times in half.",
            [
                "The World Food Programme opened a climate-controlled 90,000-ton grain reserve facility near Mombasa on Tuesday.",
                "Logistics directors said storing bulk maize and sorghum at the coast trims emergency dispatch lead times to East African inland depots from four weeks to ten days.",
            ],
            [{"name": "BBC World", "url": "https://www.bbc.com/news/world-mombasa-grain"}],
        ),
        (
            "World",
            "Japan Approves Restart of Two Coastal Reactors",
            "Japan's nuclear regulator granted final operational clearance to two pressurized-water units in Ehime Prefecture after seawall upgrades. Utility officials expect commercial grid synchronization in late February following safety drills.",
            [
                "Japan's Nuclear Regulation Authority approved final restart plans for two coastal reactors in Ehime Prefecture following completed seawall reinforcements.",
                "Regional utility executives said fuel loading will finish in January, with commercial power generation slated to resume after mandatory municipal emergency drills.",
            ],
            [{"name": "NPR World", "url": "https://www.npr.org/world/japan-reactor-restart"}],
        ),
        (
            "World",
            "Andean Nations Expand High-Altitude Water Pact",
            "Peru, Bolivia and Chile signed a hydrological pact in La Paz to share real-time glacier runoff telemetry from 42 mountain stations. Water ministries will publish monthly drought and reservoir forecasts for highland irrigation districts.",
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
            "Cross-border rail freight tonnage across Western Europe rose 4.2 percent in the third quarter from a year earlier, Eurostat reported Tuesday. Operators credited faster border locomotive handoffs and added night slots on the Rhine corridor.",
            [
                "Cross-border rail freight tonnage across Western Europe climbed 4.2 percent in the third quarter compared with a year earlier, according to Eurostat figures released Tuesday.",
                "Freight operators attributed the gain to streamlined border locomotive handoffs and added overnight timetable slots along the Rhine-Alpine corridor.",
            ],
            [{"name": "BBC Business", "url": "https://www.bbc.com/news/business-rail-freight"}],
        ),
        (
            "Business",
            "Container Shipping Rates Steady on Pacific Lanes",
            "Spot rates for 40-foot containers from Shanghai to Los Angeles held near USD 2,450 for a third consecutive week, Drewry freight data showed. Carriers cited newly delivered vessel capacity and berth wait times under 18 hours in California.",
            [
                "Benchmark spot rates for 40-foot containers on the trans-Pacific route held near USD 2,450 this week, according to Drewry maritime shipping data.",
                "Port authorities in Southern California reported average berth wait times below 18 hours as newly delivered vessels eased seasonal bottlenecks.",
            ],
            [{"name": "NPR Business", "url": "https://www.npr.org/business/pacific-shipping-rates"}],
        ),
        (
            "Business",
            "Central Bank Keeps Benchmark Rate at 3.5 Pct",
            "The Bank of Canada held its overnight policy rate unchanged at 3.5 percent on Wednesday, matching economists' consensus forecasts. Governors said core goods inflation eased steadily while rent costs and housing starts remained firm.",
            [
                "The Bank of Canada voted to hold its benchmark overnight rate at 3.5 percent on Wednesday, matching economists' consensus forecasts.",
                "In its policy statement, the central bank noted cooling goods prices alongside persistent rent and services costs across major provinces.",
            ],
            [{"name": "BBC Business", "url": "https://www.bbc.com/news/business-central-bank-rate"}],
        ),
        (
            "Business",
            "Copper Smelters Trim Output Amid Tight Ore Supply",
            "Three major Asian copper smelters scheduled joint February maintenance shutdowns after mined concentrate treatment fees fell to a five-year low. Three-month copper futures rose 1.8 percent in London Metal Exchange trading following the news.",
            [
                "Three major copper smelters in China and Japan announced coordinated February maintenance outages as mined ore supplies remained tight.",
                "Three-month copper futures climbed 1.8 percent on the London Metal Exchange following the production updates.",
            ],
            [{"name": "BBC Business", "url": "https://www.bbc.com/news/business-copper-smelters"}],
        ),
        (
            "Business",
            "Regional Airlines Order 45 Turboprop Aircraft",
            "Four European commuter carriers placed firm contracts for 45 short-haul turboprop aircraft valued at USD 1.1 billion at list prices. Deliveries begin in 2028 to replace aging regional jets on sub-400-mile island and mountain routes.",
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
            "Maintainers of an open-source bootloader released version 4.8 on Monday with a 35 percent faster cold-boot path for low-power ARM microcontrollers. The release skips legacy peripheral bus probes during early RAM initialization.",
            [
                "Maintainers of the open-source embedded bootloader released version 4.8 on Monday, trimming cold-boot times by roughly 35 percent on low-power ARM boards.",
                "Release notes show the speedup comes from skipping deprecated peripheral probes during early RAM initialization and compressing read-only lookup tables.",
            ],
            [{"name": "Ars Technica", "url": "https://arstechnica.com/tech/open-firmware-4-8"}, {"name": "The Register", "url": "https://www.theregister.com/2026/firmware_boot"}],
        ),
        (
            "Tech",
            "Browser Makers Ship Post-Quantum TLS by Default",
            "Chromium and Firefox enabled hybrid ML-KEM post-quantum key exchange by default in stable desktop releases this week. Network telemetry from major content delivery networks showed median handshake latency rising by under two milliseconds.",
            [
                "Developers behind Chromium and Firefox turned on hybrid post-quantum TLS key exchange for all stable desktop users this week.",
                "Network telemetry from major content delivery networks showed median handshake latency rising by less than two milliseconds.",
            ],
            [{"name": "Ars Technica", "url": "https://arstechnica.com/tech/post-quantum-tls"}],
        ),
        (
            "Tech",
            "Linux Kernel 6.19 Drops Legacy Parallel Support",
            "Linux kernel maintainers merged patches retiring unmaintained parallel-port scanner drivers ahead of the upcoming 6.19 release window. Contributors said the cleanup removes roughly 42,000 lines of obsolete C code with no active testers.",
            [
                "Linux kernel subsystem maintainers finalized the removal of legacy parallel-port drivers slated for the upcoming 6.19 release.",
                "Contributors said the cleanup sheds roughly 42,000 lines of untested code that had no active hardware maintainers.",
            ],
            [{"name": "The Register", "url": "https://www.theregister.com/2026/linux_6_19"}],
        ),
        (
            "Tech",
            "Subsea Fiber Cable Links Lisbon to Fortaleza",
            "Consortium engineers completed end-to-end optical testing on a 6,200-kilometer Atlantic subsea fiber cable linking Lisbon and Fortaleza. Commercial capacity opens next week at 240 terabits per second across 12 paired fiber strands.",
            [
                "A telecom consortium finished end-to-end repeater testing on a 6,200-kilometer subsea fiber cable linking Lisbon and Fortaleza.",
                "Operators said the 12-fiber-pair system delivers up to 240 terabits per second and cuts round-trip latency between South America and southern Europe.",
            ],
            [{"name": "BBC Technology", "url": "https://www.bbc.com/news/technology-atlantic-cable"}],
        ),
        (
            "Tech",
            "Right-to-Repair Rules Take Effect for Laptops",
            "Updated state electronics repair rules took effect Tuesday requiring notebook makers to sell OEM batteries, hinges and service manuals to independent shops for five years. Four major PC brands published public parts catalogs online.",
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
            "An international glaciology team recovered a continuous 2.8-kilometer ice core to bedrock in East Antarctica containing trapped air bubbles dated to 1.2 million years ago. Lab analysis will track shifts in ancient glacial cycle lengths.",
            [
                "An international drilling team in East Antarctica extracted a continuous 2.8-kilometer ice core reaching bedrock, project coordinators confirmed Monday.",
                "Preliminary radar dating places the deepest basal layers at roughly 1.2 million years old, spanning the Mid-Pleistocene Transition.",
            ],
            [{"name": "Quanta Magazine", "url": "https://www.quantamagazine.org/antarctic-ice-core"}, {"name": "BBC Science", "url": "https://www.bbc.com/news/science-ice-core"}],
        ),
        (
            "Science",
            "Orbiter Maps Buried Water Ice on Mars Equator",
            "Fifteen years of orbital radar soundings from Europe's Mars Express spacecraft revealed layered water-ice deposits three kilometers thick beneath equatorial dust plains. Geologists said the sealed beds formed during higher axial tilt.",
            [
                "Scientists analyzing 15 years of Mars Express orbital radar data reported thick subsurface water-ice layers near the planet's equator.",
                "Planetary geologists said the buried deposits likely formed during an earlier era of higher axial tilt and were sealed beneath volcanic ash.",
            ],
            [{"name": "NASA Breaking News", "url": "https://www.nasa.gov/mars-equator-ice"}],
        ),
        (
            "Science",
            "Mathematicians Narrow Prime Gap Bound Again",
            "A five-author number-theory preprint posted Monday tightened the proven upper bound on gaps between consecutive primes in short intervals. Contributors formally verified the paper's core analytic sieve lemmas inside the Lean assistant.",
            [
                "A five-author preprint posted Monday improved the known upper bound on prime gaps within short numerical intervals.",
                "The team formally verified key analytic sieve lemmas in the Lean proof assistant prior to journal submission.",
            ],
            [{"name": "Quanta Magazine", "url": "https://www.quantamagazine.org/prime-gap-bound"}],
        ),
        (
            "Science",
            "Deep-Sea Survey Charts 14 New Hydrothermal Vents",
            "Oceanographers aboard a Woods Hole research vessel mapped 14 previously unrecorded hydrothermal vent chimneys along the Mid-Cayman Rise. Autonomous gliders sampled hydrogen-rich mineral plumes at 4,900 meters below the sea surface.",
            [
                "Marine geologists mapped 14 active hydrothermal vent chimneys along the Mid-Cayman Rise during a three-week autonomous sonar survey.",
                "Water samples collected at 4,900 meters showed high dissolved hydrogen concentrations supporting dense blind-shrimp colonies.",
            ],
            [{"name": "BBC Science", "url": "https://www.bbc.com/news/science-hydrothermal-vents"}],
        ),
        (
            "Science",
            "Solar Probe Completes Closest Corona Flyby",
            "NASA's Parker Solar Probe transmitted a nominal beacon tone after skimming 6.1 million kilometers above the solar surface in 980-degree heat. Full telemetry from its magnetic field and solar wind sensors will downlink next week.",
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
            "The Senate Commerce Committee voted 21-6 on Tuesday to advance a five-year aviation staffing and terminal radar modernization bill. The measure authorizes hiring 3,000 air-traffic controllers ahead of floor debate scheduled in January.",
            [
                "The Senate Commerce Committee approved a bipartisan five-year aviation safety and air-traffic modernization package by a 21-6 vote on Tuesday.",
                "The measure authorizes hiring 3,000 additional controllers and accelerates replacement of aging terminal radar systems.",
            ],
            [{"name": "PBS NewsHour Politics", "url": "https://www.pbs.org/newshour/politics/aviation-safety-bill"}, {"name": "Politico Congress", "url": "https://www.politico.com/news/senate-faa-bill"}],
        ),
        (
            "Politics",
            "Supreme Court Sets Spring Oral Arguments on EPA",
            "The U.S. Supreme Court scheduled April oral arguments on consolidated challenges from 11 states to federal interstate ozone enforcement rules. Lower courts divided over how regulators weigh compliance costs under the Clean Air Act.",
            [
                "The U.S. Supreme Court set April arguments in consolidated cases challenging the Environmental Protection Agency's interstate ozone enforcement formula.",
                "Briefs from 11 states contend federal regulators exceeded statutory authority under the Clean Air Act.",
            ],
            [{"name": "PBS NewsHour Politics", "url": "https://www.pbs.org/newshour/politics/scotus-epa-arguments"}],
        ),
        (
            "Politics",
            "House Passes Extension of Rural Broadband Grants",
            "The House of Representatives voted 312-104 to extend federal rural fiber-optic matching grants through 2029. State telecom offices said the four-year reauthorization prevents contract delays across 400 pending county trenching builds.",
            [
                "The House of Representatives passed a four-year reauthorization of rural fiber broadband matching grants by a 312-104 margin.",
                "State telecom directors had warned that existing grant obligation deadlines risked stalling active trenching contracts in mountainous counties.",
            ],
            [{"name": "Politico Congress", "url": "https://www.politico.com/news/house-broadband-grants"}],
        ),
        (
            "Politics",
            "Treasury Details Direct Tax Filing Pilot Expansion",
            "The Treasury Department expanded the IRS direct electronic tax filing system to 25 states for the upcoming season. Officials estimated 30 million households with standard W-2 and Social Security returns qualify when filing opens next month.",
            [
                "Treasury officials published final eligibility guidelines expanding the IRS direct electronic filing system to 25 participating states.",
                "The agency said standard W-2, Social Security and child tax credit returns will be supported when filing opens in late January.",
            ],
            [{"name": "BBC US & Canada", "url": "https://www.bbc.com/news/us-treasury-direct-file"}],
        ),
        (
            "Politics",
            "Bipartisan Governors Group Urges Grid Permitting",
            "Twelve Democratic and Republican state governors urged Congress to standardize interstate high-voltage transmission siting timelines. Regional grid operators report more than 1,400 gigawatts of generation projects waiting in seven-year queues.",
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
            "NJ Transit approved timetable changes adding six weekday peak express trains on the Northeast Corridor starting February 2. Commuters from New Brunswick and Metropark will see seven-minute faster runs into New York Penn Station.",
            [
                "NJ Transit approved timetable changes adding six weekday peak-direction express trains on the Northeast Corridor beginning February 2.",
                "Agency planners said newly delivered multilevel cars freed enough equipment to trim seven minutes off express runs from New Brunswick to New York Penn Station.",
            ],
            [{"name": "New Jersey Monitor", "url": "https://newjerseymonitor.com/nj-transit-express-trains"}, {"name": "NJ 101.5", "url": "https://nj1015.com/nj-transit-schedule-update"}],
        ),
        (
            "Local",
            "Gateway Tunnel Crews Finish Palisades Shaft Dig",
            "Contractors on the Hudson River Gateway rail tunnel finished excavating the 120-foot vertical ventilation shaft in North Bergen on Monday. Concrete lining proceeds through winter before two hard-rock boring machines launch next spring.",
            [
                "Gateway Development Commission officials announced crews finished excavating the 120-foot ventilation shaft in North Bergen on Monday.",
                "Concrete lining work will proceed through winter ahead of assembling two hard-rock tunnel boring machines for the Palisades segment.",
            ],
            [{"name": "Gothamist", "url": "https://gothamist.com/news/gateway-tunnel-palisades-shaft"}],
        ),
        (
            "Local",
            "Port Authority Sets 2026 Newark Terminal Upgrades",
            "Port Authority commissioners approved USD 185 million for Newark Liberty AirTrain guideway replacements and Terminal B power hookups. Overnight shuttle buses will replace AirTrain segments between 1 a.m. and 4 a.m. starting in March.",
            [
                "Port Authority commissioners approved USD 185 million in capital spending for Newark Liberty's AirTrain guideway and Terminal B electrical upgrades.",
                "Airport operations staff said overnight shuttle buses will replace AirTrain segments between 1 a.m. and 4 a.m. during spring track work.",
            ],
            [{"name": "NJ 101.5", "url": "https://nj1015.com/newark-airport-airtrain-work"}, {"name": "Gothamist", "url": "https://gothamist.com/news/port-authority-newark-upgrades"}],
        ),
        (
            "Local",
            "New Jersey Expands Coastal Flood Sensor Network",
            "New Jersey environmental officials activated 28 solar-powered tide-gauge and street-flood sensors across Bergen, Hudson and Monmouth counties. Minute-by-minute water maps now alert county emergency crews ahead of peak king-tide surges.",
            [
                "The New Jersey Department of Environmental Protection activated 28 solar-powered flood sensors along tidal rivers and coastal roadways.",
                "County emergency coordinators said minute-by-minute readings help crews close low-lying underpasses before peak king-tide surges.",
            ],
            [{"name": "New Jersey Monitor", "url": "https://newjerseymonitor.com/nj-flood-sensor-network"}],
        ),
        (
            "Local",
            "PATH Opens Upgraded Signal System on Hoboken Line",
            "Port Authority engineers completed weekend cutover testing for automatic train-control signals between Hoboken and 33rd Street on PATH rail. Operations managers said digital signaling supports three-minute weekday rush-hour headways.",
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
    if single_topic and single_topic in per_topic:
        ordered_templates = list(per_topic[single_topic])
    else:
        ordered_templates = []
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
        # Isolate synthetic preview DB and output from production pipeline/state/ and site_build/.
        preview_cfg = {
            **cfg,
            "settings": {
                **cfg["settings"],
                "state_dir": "pipeline/fixture_state",
                "output_dir": "site_preview",
            },
        }
        fixture_state_dir = REPO_ROOT / "pipeline" / "fixture_state"
        conn = db.init_db(fixture_state_dir)
        db.mark_synthetic_db(conn)
        # Seed a realistic 2-day fixture (30 today + 18 yesterday = 48 stories) so both
        # Today's Wire and Back Issues can be tested immediately in the web reader & Playdate!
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
                    edition_date=s["edition_date"],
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
        export_info = export_site(conn, preview_cfg, now_ts=now_ts, force_drop_guard=True)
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
    gen_p.add_argument(
        "--require-isolated-worker",
        action="store_true",
        help="Require llm.worker_user in config.yaml (now enforced by default)",
    )
    gen_p.add_argument(
        "--allow-unisolated-worker",
        action="store_true",
        help="Explicit local-dev escape hatch permitting llm.worker_user: null",
    )

    exp_p = sub.add_parser("export", help="Export static JSON and web reader from SQLite")
    exp_p.add_argument("--force", action="store_true", help="Bypass drop-ratio and empty-edition guards")

    pub_p = sub.add_parser("publish", help="Force-push exported site_build/ to single-commit orphan gh-pages")
    pub_p.add_argument("--allow-empty", action="store_true", help="Allow publishing a 0-story edition")

    fix_p = sub.add_parser("seed-fixtures", help="Write shared synthetic fixtures and optional isolated site_preview")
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
            require_isolated_worker=not args.allow_unisolated_worker,
        )
        print(json.dumps(result, indent=2))
        if result["status"] != "error":
            return 0
        return 2 if result.get("status_only_publishable") else 1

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
        info = cmd_publish(cfg, allow_empty=args.allow_empty)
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
            last_pub = db.get_last_published_edition(conn)
            latest_exp = db.get_latest_exported_edition(conn)
            print(
                json.dumps(
                    {
                        "active_stories": len(active),
                        "last_published_edition": last_pub,
                        "latest_exported_edition": latest_exp,
                    },
                    indent=2,
                )
            )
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

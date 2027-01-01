# News Casino

An offline-first daily news ritual and tactile 3-game casino collection for the **Panic Playdate**, backed by an automated RSS + LLM wire-desk pipeline and a static GitHub Pages companion web reader.

See [SPEC.md](./SPEC.md) for the full architecture, data contracts, security boundaries, and hardware design.

## Components

- `pipeline/` — Python 3.12 backend with an authoritative SQLite archive (`news.sqlite3`), SSRF-hardened RSS + `trafilatura` extraction, Pass 1 clustering + Pass 2 dry AP/Reuters synthesis via locked-down `claude -p`, and single-commit orphan `gh-pages` publishing.
- `web/index.html` — Single-file mobile-first static broadsheet (`noindex, nofollow`, strict CSP, `textContent`-only rendering, `#<story-id>` QR deep links, topic filters, and pipeline health drawer).
- `playdate/` — Pure-Lua Playdate SDK 3.1.2 app featuring **Today's Wire + Back Issues**, 4-hour auto-sync cooldown, append-only clock-independent `dismissed.log`, zero-scroll wire cards (`[A] Done`, `[B] Keep`, `[Up/Right] QR`), on-demand built-in QR handoff, and three games: **News Roulette**, **Headline Craps**, and **Headline Slots**.

## Quick Start (WSL + Windows Simulator)

```bash
# 1. Run backend tests & seed synthetic fixtures + isolated local site_preview/
.venv/bin/pytest -v
.venv/bin/python -m pipeline.fetch_and_build seed-fixtures

# 2. Preview the companion web reader locally (never touches production pipeline/state/ or site_build/)
python3 -m http.server -d site_preview 8080
# Open http://localhost:8080

# 3. Compile the Playdate .pdx bundle (and stage/launch Windows Simulator with --sim)
./playdate/build.sh
./playdate/build.sh --sim
```

With no edition on the device, press **B** on the "No wire yet" screen to load the demo wire and try all three games, the story reader and QR codes offline.

### Rebuilding the Playdate art and sound

The sprites, launcher images and sounds are committed, so a normal build does not need this. After editing `playdate/art/`, rebuild them (needs `ffmpeg` for the sounds):

```bash
python3 -m venv /tmp/wire-art && /tmp/wire-art/bin/pip install -r playdate/art/requirements.txt
/tmp/wire-art/bin/python playdate/art/build_art.py
/tmp/wire-art/bin/python playdate/art/build_sounds.py
```

Font credits are in [playdate/source/fonts/CREDITS.md](./playdate/source/fonts/CREDITS.md).

## Production Pipeline (EliteDesk)

```bash
# Initialize a fresh SQLite archive explicitly (fail-closed safety)
.venv/bin/python -m pipeline.fetch_and_build init

# Run a daily generation + export (requires llm.worker_user in config.yaml by default)
.venv/bin/python -m pipeline.fetch_and_build generate

# Publish exported site_build/ to single-commit orphan gh-pages
.venv/bin/python -m pipeline.fetch_and_build publish
```

For local WSL development smoke tests without an `nc-llm` user, pass `--allow-unisolated-worker` explicitly (e.g. `.venv/bin/python -m pipeline.fetch_and_build generate --max-stories 5 --allow-unisolated-worker`).

System-level `systemd` unit templates (`deploy/news-casino.service` and `deploy/news-casino.timer`) include hardening instructions for isolating LLM execution under a dedicated `nc-llm` Unix user separate from the GitHub deploy key.

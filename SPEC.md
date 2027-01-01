# News Casino — Architecture & Implementation Spec (v1 Final)

*Updated after pre-code peer design review (Opus 5.6 + Astra 6.3) and Frank's locked product decisions (2026-12-30).*

---

## 1. Overview

**News Casino** is a personal daily news system that turns daily news into a finite, offline-first, tactile, read-once ritual on the **Panic Playdate** handheld, backed by an automated home-server pipeline and a static **GitHub Pages** companion web reader.

- **Backend (`pipeline/` on EliteDesk):** Scheduled Python 3.12 pipeline with an authoritative SQLite archive. Fetches curated RSS feeds (SSRF-hardened), triages and clusters duplicates with a fast LLM, extracts full article text via RSS + `trafilatura`, synthesizes dry 1990s AP/Reuters wire stories via a locked-down CLI LLM worker, sanitizes deterministically, and publishes static JSON + HTML to a single-commit orphan `gh-pages` branch.
- **Companion Web Reader (`web/index.html` → `gh-pages` root):** Zero-build mobile-first static broadsheet hosted at `https://remco28.github.io/news-casino/` (`noindex, nofollow`). Scanning a Playdate QR code opens that exact synthesized article and its verified original source links.
- **Playdate Client (`playdate/source/`):** Pure-Lua Playdate SDK 3.1.2 app with a **Today's Wire** (~30 today's stories) plus **Back Issues** (days 2–14), 3–6h auto-sync cooldown, append-only clock-independent dismissal history, zero-scroll wire cards with on-demand built-in QR handoff, and **three tactile casino games**: **News Roulette**, **Headline Craps**, and **Headline Slots**.

---

## 2. Canonical Topics & v1 Casino Games

Six canonical topics shared across feeds, LLM schemas, all three Playdate games, and the Web Reader:

| Topic | Code | Craps 2d6 Rolls | Ways / 36 | Roulette Fill | Slots Icon |
|---|---|---|---|---|---|
| `World` | `WLD` | `7`, `3` | 8 (22.2%) | Diagonal stripe | Globe |
| `Politics` | `POL` | `8`, `10` | 8 (22.2%) | Checker 2x2 | Capitol Dome |
| `Tech` | `TCH` | `6`, `11` | 7 (19.4%) | Fine halftone | Microchip |
| `Business` | `BIZ` | `9` | 4 (11.1%) | Horizontal stripe | Rising Chart |
| `Science` | `SCI` | `5` | 4 (11.1%) | Sparse dots | Flask |
| `Local` | `LOC` | `4` | 3 (8.3%) | Vertical stripe | Skyline / Pin |
| *(Wildcard)* | `WLD*` | `2`, `12` | 2 (5.6%) | *(Craps only)* | *(n/a)* |

---

## 3. Repository Structure

```text
news-casino/
├── pipeline/
│   ├── config.yaml              # Provider config, model tiers, limits, URLs
│   ├── feeds.yaml               # Curated RSS feeds across 6 topics with allowed_hosts
│   ├── prompts/
│   │   ├── pass1_cluster.txt    # Triage, intra-day & 3-day cross-day dedupe, clustering
│   │   └── pass2_synthesize.txt # Multi-source anti-bias AP/Reuters wire-desk prompt
│   ├── db.py                    # Authoritative SQLite archive, URL history (180d), backups
│   ├── schemas.py               # JSON Schemas, ASCII + currency normalization, secret scanner
│   ├── extractor.py             # SSRF-safe HTTP fetcher, RSS ingestion (72h cutoff), trafilatura
│   ├── llm_adapter.py           # Swappable Provider interface: claude_cli (+ gated codex_cli)
│   ├── fetch_and_build.py       # CLI: init, generate, export, publish, seed-fixtures, status
│   ├── run_daily.sh             # flock lockfile + generate + export + orphan gh-pages publish
│   └── requirements.txt         # feedparser, trafilatura, pyyaml, requests, pytest
├── deploy/
│   ├── news-casino.service      # System-level systemd service (dedicated service/LLM users)
│   └── news-casino.timer        # Daily timer (05:30 local, Persistent=true)
├── web/
│   └── index.html               # Single-file static mobile-first broadsheet (noindex, CSP)
├── playdate/
│   ├── build.sh                 # WSL helper: compile with Linux pdc + stage for Windows Simulator
│   ├── art/                     # Python that bakes every sprite, launcher card and sound (build-time only)
│   └── source/
│       ├── pdxinfo              # Bundle metadata
│       ├── ui.lua               # Shared presentation kit: sprite cache, fonts, wrap, wipe, shake, coins, toast
│       ├── images/ sounds/ fonts/ launcher/   # Baked assets (committed; images, sounds, launcher come from art/)
│       ├── main.lua             # Scene manager, Lobby (Today's Wire / Back Issues), System Menu
│       ├── store.lua            # Epoch offset, edition cache, append-only dismissed.log, Undo
│       ├── sync.lua             # Cooldown + playdate.update() HTTPS state machine + deviceWillLock
│       ├── audio.lua            # Sample kit: wheel, dice, reel and lever foley, one struck bell; mute setting
│       ├── reader.lua           # Zero-scroll wire card (scroll fallback), [A] Done [B] Keep [Up] QR
│       ├── qrcode.lua           # On-demand CoreLibs/qrcode overlay with quiet zone
│       └── games/
│           ├── roulette.lua     # Screen-aligned filled slices, 24 pegs, ball + flapper, dt physics
│           ├── craps.lua        # Accelerometer delta shake + A fallback, balanced 2d6 odds, Wildcard
│           └── slots.lua        # Crank-pull 3-reel one-armed bandit with 6 custom 1-bit icons
├── fixtures/                    # Shared synthetic editions (30-story, 420-story, edge cases)
└── tests/                       # pytest unit & integration tests + Lua logic tests
```

---

## 4. Data Contracts & Size Budgets

- **Story ID:** Permanent `YYMMDD-<8hex>` (e.g., `261230-a1b2c3d4`, 15 chars), assigned once when accepted in SQLite and never mutated across re-exports or retries. QR URL `https://remco28.github.io/news-casino/#261230-a1b2c3d4` is 54 chars (fits QR Version 4-L cleanly on 400×240).
- **Timestamps:** Integer UTC Unix seconds in JSON (`generated_at`, `edition_at`, `timestamp`). Playdate converts via `PLAYDATE_EPOCH_OFFSET = 946684800`.
- **ASCII & Currency Normalization:** Playdate `headline` (<= 55 chars), `blurb` (200–260 chars, hard cap 280), `sources` (<= 48 chars), and `topic` are strictly printable ASCII (`0x20`–`0x7E`) with explicit currency mapping (`£` → `GBP `, `€` → `EUR `, `¥` → `JPY `) before transliteration so facts are never corrupted.
- **Edition Projection:** `playdate.json` (minified, <= 450 stories) and `web.json` (keyed by story ID + `order` array, full 2–4 paragraph `body` and verified `{name, url}` sources) are both derived from SQLite. `edition_at` updates only when stories are added so clients can flag stale servers independently of `last_sync`.

---

## 5. Backend Security, Reliability & Publishing

1. **Prompt-Injection Isolation:** Run CLI LLM subprocesses under a dedicated unprivileged Linux user (`nc-llm`) with zero access to personal home files, SSH keys, or the repo-scoped GitHub deploy key. Pass 1 and Pass 2 both use `claude -p --tools "" --strict-mcp-config --disable-slash-commands --no-session-persistence --permission-prompts none --output-format json --json-schema <schema>` from an empty temp directory. `codex_cli` stays behind a verified isolation/canary gate before unattended use. Python owns all IDs, timestamps, and source URLs (attaching only sources that actually extracted) and scans output for secret/PII strings before publishing.
2. **SSRF Protection:** Curated feeds declare `allowed_hosts`. Fetcher disables automatic redirects, validates each hop (max 3), rejects private/loopback/link-local/reserved IPv4 & IPv6 addresses, enforces streamed decompressed byte limits (2 MB articles / 5 MB feeds) and elapsed timeouts.
3. **Fail-Closed Archive & Zero-Bloat Publishing:** Require explicit `init` for a fresh archive; otherwise abort rather than force-pushing an empty site. Enforce a 72h RSS freshness cutoff for daily feeds (with an explicit 168h / 7-day per-feed exception for slow weekly outlets like Quanta Magazine), reject undated/far-future RSS items, and retain 180-day URL history so slow feeds never resurface as new. Separate `generate` from `publish`; `run_daily.sh` stages verified `web/index.html`, `playdate.json`, `web.json`, `status.json`, and `.nojekyll` into a temp repo and force-pushes a single-commit orphan `gh-pages` branch using a GitHub noreply commit author and repo-scoped deploy key.
4. **Unattended Run Budget:** System-level `systemd` timer (`After=network-online.target`, `RuntimeMaxSec=45m`, lockfile in service runtime dir), Pass 1 retry + deterministic fallback, auth/provider circuit breaker (stop after auth error or 3 consecutive failures, publish whatever succeeded).

---

## 6. Companion Web Reader (`web/index.html`)

- Self-contained single HTML file with embedded CSS + vanilla JS, zero external network dependencies, mobile-first broadsheet styling, automatic light/dark mode, `<meta name="robots" content="noindex, nofollow">`, and restrictive CSP.
- Safe DOM rendering via `createElement` + `textContent`; source URLs verified through `new URL()` for `http:`/`https:`.
- `#<story-id>` deep linking with `cache: "no-cache"` retry on miss so CDN caching never falsely marks today's story expired; clean expired-story screen + chronological browse view filterable by the 6 topics + collapsible Pipeline Health drawer (`./status.json`) with stale-edition warning.

---

## 7. Playdate Client (`playdate/source/`)

- **Today's Wire + Back Issues:** Lobby defaults to the newest edition's unread stories (**Today's Wire**, ~30 stories) so Frank hits a crisp **"Table's Closed"** ending each day, with an easy toggle to **Back Issues** (days 2–14 unread stories) when desired. Lobby controls: **Left/Right** picks the game, **Up/Down** swaps the edition, **A** plays. With no edition on the device, **B** loads the demo wire. System Menu: **Sync Now**, **Undo last Done**, **Sound**.
- **Look & Sound ("The Wire Room"):** 1930s art deco, black-dominant 1-bit, Limelight display lettering. All art is pre-baked by `playdate/art/build_art.py` and sound by `playdate/art/build_sounds.py`; no rotation or dithering of sprites at runtime. Coordinates shared by the art and the Lua (reel, box and wheel positions) must be changed in both. Sound is mechanical foley with a single struck bell for wins: no music. Full-length spins and rolls play out, and **A** skips to the result. Reduce Flashing steadies the lamps and win flashes.
- **Sync & Lifecycle:** Immediate offline launch into Lobby with cached data. Auto-sync runs only if last successful sync is older than 4 hours (manual **"Sync Now"** in Lobby/System Menu always runs). Network connection creation happens strictly from `playdate.update()` (never inside `setEnabled` or input/menu callbacks so OS permission yields succeed). Bounded chunk reads (`<= getBytesAvailable()`, max 64 KB), `Accept-Encoding: identity`, `getError()` + HTTP status + `schema_version` validation, Wi-Fi disabled *before* decode, and pending edition swap deferred until Lobby. Full teardown in `deviceWillLock()`, `deviceWillSleep()`, and `gameWillTerminate()`.
- **Clock-Independent Read-Once Persistence:** Edition stored in `stories` datastore; dismissals appended to tiny `dismissed.log` (~16 bytes/story) and pruned only against validated server `generated_at`. Supports `"Undo last Done"` in System Menu.
- **Story Reader & QR:** Zero-scroll wire card (200–260 chars, automatic crank/D-pad scroll fallback on overflow), `*`/`_` markup escaping, **`[A] Done`**, **`[B] Keep Unread`**, **`[Up/Right] QR`**, plus scene-entry button debounce. On-demand `CoreLibs/qrcode` generation (`playdate.timer.updateTimers()` pumped every frame, plus extra encoder slices within an 18 ms frame budget, since the SDK alone takes about 9 s) centered on white with >= 4-module quiet zone and caption beside the code, using hardcoded `https://remco28.github.io/news-casino/` base URL.
- **Three Casino Games:**
  - **News Roulette:** Screen-aligned `fillEllipseInRect` + 6 distinct `setPattern` fills (zero rotation shimmer), 24 evenly spaced pegs, ivory ball that counter-orbits and drops under a springy top flapper, right-side topic legend highlighting the active slice, `dt`-scaled crank velocity + A-button fallback, minimum launch threshold.
  - **Headline Craps:** Accelerometer delta shake (`startAccelerometer`/`stopAccelerometer` strictly scoped to scene + lock/unlock) + A-button fallback, animated 2d6 dice, balanced 6-topic bell curve (`7,3 / 8,10 / 6,11 / 9 / 5 / 4` + Wildcard `2,12`), clean random Wildcard when rolled topic is empty.
  - **Headline Slots:** Crank-pull lever + A-button fallback, 3 reels locking left-to-right with 6 custom 1-bit pixel topic icons; 3-of-a-kind (`JACKPOT!`) or 2-of-a-kind (`MATCH!`) deals a story from the matched topic, while a 3-way mismatch lets you pick any of the 3 landed topics (`Left / Up / Right`, or `A` for center).

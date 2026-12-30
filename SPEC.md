# News Casino — Architecture & Implementation Spec

## 1. Overview

**News Casino** is a two-part personal news system designed to turn daily news into a finite, offline-first, tactile ritual on the **Panic Playdate** handheld, backed by an automated home-server pipeline and a static **GitHub Pages** web reader.

* **Backend (Home Server):** A scheduled Python pipeline fetches RSS feeds, extracts full article text, clusters duplicate coverage, and uses an LLM to synthesize fact-based, low-bias, anti-clickbait stories (~30/day). It publishes static JSON files to GitHub Pages.
* **Playdate Client (Lua SDK):** Syncs a lightweight JSON feed over Wi-Fi on launch, immediately disables Wi-Fi, caches stories locally, and presents them through tactile casino games (News Roulette, Headline Craps). Stories are read-once (deleted on dismiss) and expire after 14 days.
* **Companion Web Reader (GitHub Pages):** A single-file static HTML reader that displays the full synthesized articles and original source links. Scanning a 1-bit QR code on the Playdate opens the exact story on a phone.

---

## 2. Repository Structure

```text
news-casino/
├── pipeline/
│   ├── config.yaml              # LLM provider toggle, target volume, repo settings
│   ├── feeds.yaml               # RSS sources, default topics, per-feed caps
│   ├── prompts/
│   │   ├── pass1_cluster.txt    # Triage, dedupe, and cluster prompt
│   │   └── pass2_synthesize.txt # Multi-source anti-bias wire-service prompt
│   ├── llm_adapter.py           # Swappable adapter: Claude CLI, Codex CLI, Gemini API
│   ├── extractor.py             # 3-tier full-text extraction waterfall
│   ├── fetch_and_build.py       # Main orchestrator (ingest -> LLM -> prune -> write)
│   ├── run_daily.sh             # Cron/systemd wrapper: runs script + publish
│   └── requirements.txt         # feedparser, trafilatura, pyyaml, requests
├── docs/                        # GitHub Pages root
│   ├── index.html               # Single-file static web reader (#story-id deep links)
│   ├── playdate.json            # Lightweight minified 14-day rolling feed for Playdate
│   ├── web.json                 # Full 14-day rolling feed with articles & source URLs
│   └── status.json              # Pipeline health log (per-feed success/fail metrics)
└── playdate/
    └── source/
        ├── pdxinfo              # App metadata (name, author, bundleID, version)
        ├── main.lua             # Entry point, update loop, lobby, lifecycle hooks
        ├── sync.lua             # Non-blocking launch Wi-Fi fetch, split datastore cache
        ├── reader.lua           # Blurb view, footer, delete-on-dismiss
        ├── qrcode.lua           # Thin async wrapper around playdate.graphics.generateQRCode
        └── games/
            ├── roulette.lua     # Crank-driven wheel, dynamic slices, friction & ticks
            └── craps.lua        # Accelerometer dice roll mapped to topic bell curve
```

---

## 3. Data Schemas

### `pipeline/feeds.yaml`

```yaml
settings:
  target_daily_stories: 30
  retention_days: 14
  web_base_url: "https://remco28.github.io/news-casino/"

feeds:
  - name: "BBC World"
    url: "https://feeds.bbci.co.uk/news/world/rss.xml"
    topic: "World"
    max_per_run: 4
  - name: "Ars Technica"
    url: "https://feeds.arstechnica.com/arstechnica/index"
    topic: "Tech"
    max_per_run: 3
  - name: "Quanta Magazine"
    url: "https://api.quantamagazine.org/feed/"
    topic: "Science"
    max_per_run: 5
```

### `docs/playdate.json` (Lightweight — Playdate Client)

Minified JSON for Playdate's 16MB RAM. Plain ASCII only in `headline` and `blurb`. Short story IDs keep QR codes low-density and fast to scan.

```json
{
  "generated_at": 1766750400,
  "web_base_url": "https://remco28.github.io/news-casino/",
  "stories": [
    {
      "id": "1226-a1b2",
      "topic": "Science",
      "headline": "Perseverance Rover Finds Organic Carbon in Jezero Crater",
      "blurb": "NASA scientists confirmed organic carbon molecules in rock samples collected from an ancient river delta on Mars. The finding does not prove past life, as non-biological processes can also form these compounds.",
      "sources": "BBC, NPR, Quanta",
      "timestamp": 1766746800
    }
  ]
}
```

### `docs/web.json` (Full — Web Reader)

Keyed by story `id` for fast `#<story-id>` hash lookups.

```json
{
  "generated_at": 1766750400,
  "stories": {
    "1226-a1b2": {
      "id": "1226-a1b2",
      "topic": "Science",
      "headline": "Perseverance Rover Finds Organic Carbon in Jezero Crater",
      "blurb": "NASA scientists confirmed organic carbon molecules...",
      "body": [
        "Paragraph 1 (inverted pyramid lead)...",
        "Paragraph 2 (supporting facts & cross-referenced details)...",
        "Paragraph 3 (context or differing viewpoints attributed cleanly)..."
      ],
      "sources": [
        { "name": "BBC", "url": "https://www.bbc.com/..." },
        { "name": "NPR", "url": "https://www.npr.org/..." }
      ],
      "timestamp": 1766746800
    }
  }
}
```

### `docs/status.json` (Pipeline Health)

```json
{
  "last_run": 1766750400,
  "stories_added": 28,
  "total_active_stories": 395,
  "llm_provider": "claude_cli",
  "feeds": [
    { "name": "BBC World", "fetched": 4, "extracted": 4, "failed": 0, "error": null }
  ]
}
```

---

## 4. Backend Pipeline Specification

### A. Ingestion & 3-Tier Extraction Waterfall (`extractor.py`)

1. **RSS Standardization:** Parse all feeds in `feeds.yaml` via `feedparser`, respecting each feed's `max_per_run` and skipping URLs already processed in the last 14 days.
2. **Full-Text Extraction (run only on selected Pass 1 clusters):**
   * **Tier 1 (Native RSS):** If the RSS entry's `content`/`summary` exceeds 500 characters of clean text, use it directly.
   * **Tier 2 (`trafilatura`):** Fetch the URL and extract main article body via `trafilatura.extract()`.
   * **Tier 3 (Jina Reader Fallback):** If Tier 2 returns empty or fails, fetch `https://r.jina.ai/<article_url>` (with polite pacing / `429` handling).
   * **Failure Handling:** If all 3 tiers fail (e.g., hard paywall), log the failure to `status.json` and skip gracefully without crashing.

### B. Two-Pass LLM Pipeline & Swappable Adapter (`llm_adapter.py`)

Implement `call_llm(prompt, model_tier="fast"|"smart", json_schema=None)` supporting:

* **`claude_cli` (Default):** Shells out to `claude -p` (piping prompt via stdin, `--output-format json`, `--json-schema`, tools disabled and isolated cwd for prompt-injection safety; do **not** use `--bare` so subscription login is preserved).
  * `fast` -> Haiku (Pass 1)
  * `smart` -> Sonnet (Pass 2)
* **`codex_cli`:** Shells out to `codex exec` in non-interactive read-only mode with isolated cwd.
* **`gemini_api` (Optional fallback):** Uses `google-genai` SDK with structured JSON output.

**Pass 1 — Triage & Clustering (`fast` model):**
* Input: All candidate `(url, source_name, topic, raw_title, rss_teaser)` plus recent (~3 days) published headlines to avoid cross-day duplicate coverage.
* Task: Group duplicate coverage of the same event into clusters, drop fluff/listicles/already-covered rehashes, and select up to `target_daily_stories` (30) clusters balanced across topics.

**Pass 2 — Multi-Source Synthesis & Rewriting (`smart` model):**
* Input: Full extracted text of all 1–3 articles in a cluster.
* Task: Cross-check facts across sources, resolve or explicitly note disagreements, and output both the Playdate `blurb` and the web `body`.
* Post-processing in Python: deterministically normalize punctuation to plain ASCII (`'`, `"`, `-`) and enforce length limits before writing `playdate.json`.

### C. Editorial & Anti-AI Style Guide (`pass2_synthesize.txt`)

* **Voice:** 1990s AP / Reuters wire desk. Dry, concrete, attribution-heavy.
* **Structure:** Strict inverted pyramid (who, what, when, where in sentence 1). No throat-clearing intros (*"In a major development..."*) and **no wrap-up/conclusion sentences** (*"Only time will tell..."*, *"This marks a pivotal shift..."*). Stop when the facts end.
* **Anti-Clickbait:** Ignore sensational original headlines. Write a factual headline (< 55 chars) stating the actual outcome.
* **Banned Vocabulary:** Explicitly ban *delve, underscore, landscape, tapestry, pivotal, multifaceted, testament, sparks debate, raises questions, poised to, slams, blasts, touts,* and the *"not just X, but Y"* construction.
* **Playdate Formatting:** `blurb` strictly **plain ASCII** (straight quotes `' "`, standard hyphens `-`, no em-dashes or emojis).

### D. Pruning & Deployment (`run_daily.sh`)

* Guard with a lockfile (`flock`) against overlapping runs.
* Merge new stories into existing `playdate.json` and `web.json`, pruning entries older than 14 days (1,209,600 seconds).
* Write minified `playdate.json`, `web.json`, and `status.json`.
* Publish to GitHub Pages (prefer a dedicated `gh-pages` branch or squashed data history to avoid bloating main repo history).

---

## 5. Playdate App Specification (Lua SDK)

### A. Sync, Storage & Lifecycle (`sync.lua`)

* **Epoch Handling:** `playdate.getSecondsSinceEpoch()` uses **2000-01-01 UTC**; add `946684800` when comparing against Unix timestamps in `playdate.json`.
* **Split Datastore Persistence:**
  * `stories`: Cached array of downloaded stories (written only on sync/prune).
  * `seen_ids` + `etag`: Tiny rolling dictionary `{ [id] = timestamp }` (pruned after 21 days) plus saved HTTP `ETag`, fast to write on dismiss without flash-I/O stutters.
* **Non-Blocking Launch Sync:**
  1. Load local `stories` and `seen_ids`, prune expired entries immediately so the lobby is usable right away.
  2. In the background, enable Wi-Fi and issue a single HTTPS GET via `playdate.network.https.new(host, 443, reason)` sending `If-None-Match` when an `ETag` is cached.
  3. Accumulate response chunks in a table + `table.concat`, drain `getBytesAvailable()` in `setRequestCompleteCallback`, decode inside `pcall`, save on `200` (skip on `304`), and **immediately disable Wi-Fi** (`playdate.network.setEnabled(false)`).
  4. If offline, denied, or timed out, fail silently and keep using locally cached stories.
* **Read-Once Rule:** Mark a story as read/seen **on dismiss (pressing B)**, not on open. Provide a `"Keep Unread"` escape hatch in `playdate.getSystemMenu()`. Save state in `playdate.gameWillTerminate()` and `playdate.deviceWillSleep()`.

### B. Games (`games/`)

* **Lobby (`main.lua`):** Clean 1-bit menu to choose between **News Roulette** and **Headline Craps** (with unread story count and non-blocking sync badge). If unread count is 0, show an "All Caught Up" screen with a manual "Sync Now" option.
* **News Roulette (`roulette.lua`):**
  * Dynamically slice the wheel into `N` wedges based on topics that currently have `> 0` unread stories (weighted by unread count with a minimum readable slice angle).
  * Differentiate wedges using labels and distinct 1-bit dithering patterns.
  * Read `playdate.getCrankChange()` to impart angular velocity; apply friction decay with a springy top flapper and synthesized tick sound as each wedge peg passes the pointer. When velocity stops, open a random unread story from the winning topic.
* **Headline Craps (`craps.lua`):**
  * Enable accelerometer only while in this scene (`playdate.startAccelerometer()` on enter, `playdate.stopAccelerometer()` on exit), with an A-button fallback.
  * Detect shakes via acceleration delta (`|a - a_prev|`) to roll two 6-sided dice (`2–12`).
  * Map the 2d6 bell curve to topics by volume:
    * Common rolls (`6, 7, 8`) -> High-volume topics (e.g., World, Tech, Business).
    * Medium rolls (`4, 5, 9, 10`) -> Mid-volume topics (e.g., Science, Sports, Culture).
    * Rare rolls (`2, 3, 11, 12`) -> Slow/Wildcard topics or "Jackpot" (picks any random unread story).
  * If a rolled topic has 0 unread stories, gracefully fall back to the nearest populated topic.

### C. Story Reader & "Read on Phone" QR Code (`reader.lua`, `qrcode.lua`)

* **Layout:** Bold headline at top, blurb in the middle (crank-scrollable when needed), subtle footer at the bottom (`BBC, NPR · 2d ago` + `[A] QR  [B] Done`).
* **QR Code View:** Kick off `playdate.graphics.generateQRCode("<web_base_url>#<story.id>", size, callback)` asynchronously as soon as the story opens (canceling its timer on dismiss) so pressing **A** displays a crisp centered 1-bit QR code immediately. Pressing **A** or **B** returns to the story.
* **Dismiss:** Pressing **B** adds `story.id` to `seen_ids`, saves the tiny `seen_ids` datastore, removes the story from the in-memory unread pool, and returns to the active casino game.

---

## 6. Companion Web Reader (`docs/index.html`)

* Single self-contained HTML file (embedded CSS + vanilla JS, no build step).
* Fetches `./web.json` on load.
* **Deep Linking:** Checks `window.location.hash` (`#<story-id>`). If present, opens that exact synthesized article immediately in a clean, ad-free reading view with clickable original source links at the bottom and a "Back to All Stories" button.
* **Browse Mode:** If no hash is present, displays a calm, chronological newspaper view filterable by topic, plus a subtle link to view `status.json` health.

---

## 7. Implementation Order

1. **Phase 1 — Backend & Schemas:** Build `feeds.yaml`, `extractor.py`, `llm_adapter.py` (Claude CLI + Codex CLI), and `fetch_and_build.py`. Run locally to generate real `playdate.json`, `web.json`, and `status.json`.
2. **Phase 2 — Web Reader:** Build `docs/index.html`, verify `#<story-id>` deep linking locally, and enable GitHub Pages.
3. **Phase 3 — Playdate Core:** Build `sync.lua`, `reader.lua`, and `qrcode.lua` in the Playdate Simulator against the live GitHub Pages `playdate.json`.
4. **Phase 4 — Casino Games:** Implement `roulette.lua` (crank physics + ticks) and `craps.lua` (accelerometer + bell-curve mapping), then sideload `.pdx` to the Playdate.

# News Casino

An offline-first daily news ritual and tactile casino game collection for the **Panic Playdate**, backed by an automated RSS + LLM wire-desk pipeline and a static GitHub Pages companion reader.

See [SPEC.md](./SPEC.md) for the full architecture, data schemas, editorial guide, and phased implementation plan.

## Components

- `pipeline/` — Scheduled Python backend that fetches RSS feeds, extracts full article text, clusters duplicates, synthesizes dry AP/Reuters-style stories, and publishes static JSON feeds.
- `docs/` — GitHub Pages static companion web reader (`index.html`) plus rolling 14-day JSON feeds (`playdate.json`, `web.json`, `status.json`).
- `playdate/` — Pure-Lua Playdate SDK app featuring launch-only Wi-Fi sync, read-once story deletion, crank-driven **News Roulette**, accelerometer **Headline Craps**, and built-in QR handoff to the web reader.

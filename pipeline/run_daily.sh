#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON="${PYTHON:-$REPO_DIR/.venv/bin/python}"
LOCK_DIR="${RUNTIME_DIRECTORY:-$REPO_DIR/pipeline/state}"
mkdir -p "$LOCK_DIR"
LOCK_FILE="$LOCK_DIR/news-casino.lock"

exec 9>"$LOCK_FILE"
if ! flock -n 9; then
  echo "Another News Casino run is already in progress; exiting." >&2
  exit 0
fi

cd "$REPO_DIR"
"$PYTHON" -m pipeline.fetch_and_build generate
"$PYTHON" -m pipeline.fetch_and_build publish

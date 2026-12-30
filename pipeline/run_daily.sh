#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON="${PYTHON:-$REPO_DIR/.venv/bin/python}"
LOCK_DIR="$REPO_DIR/pipeline/state"
mkdir -p "$LOCK_DIR"
LOCK_FILE="$LOCK_DIR/news-casino.lock"

exec 9>"$LOCK_FILE"
if ! flock -n 9; then
  echo "Another News Casino run is already in progress; exiting." >&2
  exit 0
fi

cd "$REPO_DIR"
GEN_ARGS=()
if [[ "${REQUIRE_ISOLATED_WORKER:-0}" == "1" ]]; then
  GEN_ARGS+=(--require-isolated-worker)
fi

gen_rc=0
"$PYTHON" -m pipeline.fetch_and_build generate "${GEN_ARGS[@]}" || gen_rc=$?

if [[ "$gen_rc" -eq 0 ]]; then
  "$PYTHON" -m pipeline.fetch_and_build publish
  exit 0
elif [[ "$gen_rc" -eq 2 ]]; then
  # Outage/error run preserved last good feed and updated status.json; publish status then fail unit.
  "$PYTHON" -m pipeline.fetch_and_build publish
  exit 1
else
  exit "$gen_rc"
fi

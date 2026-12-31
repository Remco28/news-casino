#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SDK_DIR="${PLAYDATE_SDK_PATH:-$HOME/Developer/PlaydateSDK-3.1.2}"
PDC="$SDK_DIR/bin/pdc"
SRC_DIR="$REPO_DIR/playdate/source"
BUILD_DIR="$REPO_DIR/playdate/build"
PDX_OUT="$BUILD_DIR/NewsCasino.pdx"

if [[ ! -x "$PDC" ]]; then
  echo "Error: pdc not found at $PDC. Set PLAYDATE_SDK_PATH or install Playdate SDK." >&2
  exit 1
fi

# Always bundle the validated canonical fixture for Demo Wire (never stale local site_build/)
if [[ -f "$REPO_DIR/fixtures/daily-30.json" ]]; then
  cp "$REPO_DIR/fixtures/daily-30.json" "$SRC_DIR/demo_stories.json"
  python3 -c '
import json, sys
data = json.load(open(sys.argv[1], encoding="utf-8"))
valid = {"World", "Politics", "Tech", "Business", "Science", "Local"}
bad = [s.get("topic") for s in data.get("stories", []) if s.get("topic") not in valid]
if not data.get("stories") or bad:
    raise SystemExit(f"Invalid demo_stories.json topics: {bad[:5]}")
' "$SRC_DIR/demo_stories.json"
fi

mkdir -p "$BUILD_DIR"
rm -rf "$PDX_OUT"

echo "Compiling $SRC_DIR -> $PDX_OUT using $("$PDC" --version)"
PLAYDATE_SDK_PATH="$SDK_DIR" "$PDC" -v "$SRC_DIR" "$PDX_OUT"
echo "Built $PDX_OUT successfully."

# Optional: stage to Windows & launch Windows PlaydateSimulator.exe when --sim is passed
if [[ "${1:-}" == "--sim" ]]; then
  if [[ -d "/mnt/c/Users/$USER/windev" ]]; then
    WIN_STAGE_DIR="/mnt/c/Users/$USER/windev/PlaydateDev"
  else
    WIN_STAGE_DIR="/mnt/c/PlaydateDev"
  fi
  WIN_STAGE="$WIN_STAGE_DIR/NewsCasino.pdx"
  mkdir -p "$WIN_STAGE_DIR"
  rm -rf "$WIN_STAGE"
  cp -r "$PDX_OUT" "$WIN_STAGE"
  WIN_PATH="$(wslpath -w "$WIN_STAGE")"

  SIM_EXE="${PLAYDATE_WIN_SIM:-}"
  if [[ -z "$SIM_EXE" ]]; then
    for candidate in \
      "/mnt/c/Users/$USER/windev/PlaydateSDK/bin/PlaydateSimulator.exe" \
      "/mnt/c/Users/$USER/Documents/PlaydateSDK/bin/PlaydateSimulator.exe" \
      "/mnt/c/PlaydateSDK/bin/PlaydateSimulator.exe" \
      "/mnt/c/Program Files/PlaydateSDK/bin/PlaydateSimulator.exe"; do
      if [[ -x "$candidate" ]]; then
        SIM_EXE="$candidate"
        break
      fi
    done
  fi

  if [[ -n "$SIM_EXE" ]]; then
    WIN_SIM="$(wslpath -w "$SIM_EXE")"
    echo "Launching Windows Simulator: $WIN_SIM $WIN_PATH"
    /mnt/c/Windows/System32/cmd.exe /c start "" "$WIN_SIM" "$WIN_PATH" >/dev/null 2>&1
  else
    echo "Staged bundle to $WIN_PATH, but Windows PlaydateSimulator.exe was not found yet."
    echo "Set PLAYDATE_WIN_SIM or install the Windows Playdate SDK (matching version 3.1.2)."
  fi
fi

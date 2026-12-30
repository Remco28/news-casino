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

# Refresh bundled demo wire from fixtures/daily-30.json (or site_build/playdate.json)
if [[ -f "$REPO_DIR/site_build/playdate.json" ]]; then
  cp "$REPO_DIR/site_build/playdate.json" "$SRC_DIR/demo_stories.json"
elif [[ -f "$REPO_DIR/fixtures/daily-30.json" ]]; then
  cp "$REPO_DIR/fixtures/daily-30.json" "$SRC_DIR/demo_stories.json"
fi

mkdir -p "$BUILD_DIR"
rm -rf "$PDX_OUT"

echo "Compiling $SRC_DIR -> $PDX_OUT using $("$PDC" --version)"
PLAYDATE_SDK_PATH="$SDK_DIR" "$PDC" -v "$SRC_DIR" "$PDX_OUT"
echo "Built $PDX_OUT successfully."

# Optional: stage to Windows & launch Windows PlaydateSimulator.exe when --sim is passed
if [[ "${1:-}" == "--sim" ]]; then
  WIN_STAGE="/mnt/c/PlaydateDev/NewsCasino.pdx"
  mkdir -p "/mnt/c/PlaydateDev"
  rm -rf "$WIN_STAGE"
  cp -r "$PDX_OUT" "$WIN_STAGE"
  WIN_PATH="$(wslpath -w "$WIN_STAGE")"

  SIM_EXE=""
  for candidate in \
    "/mnt/c/Users/$USER/Documents/PlaydateSDK/bin/PlaydateSimulator.exe" \
    "/mnt/c/PlaydateSDK/bin/PlaydateSimulator.exe" \
    "/mnt/c/Program Files/PlaydateSDK/bin/PlaydateSimulator.exe"; do
    if [[ -x "$candidate" ]]; then
      SIM_EXE="$candidate"
      break
    fi
  done

  if [[ -n "$SIM_EXE" ]]; then
    echo "Launching Windows Simulator: $SIM_EXE $WIN_PATH"
    "$SIM_EXE" "$WIN_PATH" >/dev/null 2>&1 &
  else
    echo "Staged bundle to $WIN_PATH, but Windows PlaydateSimulator.exe was not found yet."
    echo "Install the Windows Playdate SDK (matching version 3.1.2) to launch the Simulator."
  fi
fi

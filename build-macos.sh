#!/bin/sh
# Build a self-contained app on a Mac with Python, Tk and PyInstaller installed.
set -eu
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
PYTHON=${PYTHON:-python3}
"$PYTHON" -c 'import tkinter, PyInstaller'
WORK=$(mktemp -d -t agy-build)
trap 'rm -rf "$WORK"' EXIT HUP INT TERM
"$PYTHON" -m PyInstaller --noconfirm --clean --windowed --onedir \
    --name 'Antigravity Patcher' --icon "$ROOT/assets/icon.icns" \
    --osx-bundle-identifier dev.antigravity.patcher \
    --distpath "$ROOT/dist" --workpath "$WORK/work" --specpath "$WORK/spec" \
    --paths "$ROOT" --exclude-module rich --exclude-module questionary \
    --exclude-module prompt_toolkit "$ROOT/agy_gui.py"
/usr/bin/codesign --verify --deep --strict "$ROOT/dist/Antigravity Patcher.app"
/usr/bin/ditto -c -k --sequesterRsrc --keepParent "$ROOT/dist/Antigravity Patcher.app" \
    "$ROOT/dist/Antigravity-Patcher-macOS-$(uname -m).zip"
printf '%s\n' "Built: $ROOT/dist/Antigravity Patcher.app"

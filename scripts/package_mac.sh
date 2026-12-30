#!/usr/bin/env bash
# Build LAN Save Sync.app and the receiver for the Mac this runs on.
#
#   scripts/package_mac.sh   ->  out/LANSaveSync-mac-<arch>.zip
#                                out/lan-save-sync-receiver-mac-<arch>.zip
#
# Needs: pip install -r windows/requirements-build.txt
# PYTHON chooses the interpreter. The apps need the macOS its Python was built for.
set -euo pipefail

cd "$(dirname "$0")/.."
PYTHON="${PYTHON:-python3}"
ARCH="$(uname -m)"
mkdir -p out

"$PYTHON" -m PyInstaller windows/SaveSync.spec --noconfirm --log-level WARN &
app=$!
"$PYTHON" -m PyInstaller receiver/Receiver.spec --noconfirm --log-level WARN &
receiver=$!
failed=0
wait "$app" || failed=1
wait "$receiver" || failed=1
[ "$failed" = 0 ] || { echo "error: a build failed" >&2; exit 1; }

codesign --verify --deep --strict "dist/LAN Save Sync.app"
codesign --verify --strict dist/lan-save-sync-receiver

# Zipped because a plain download loses the permission to run. ditto keeps the
# links and signatures inside the app.
rm -f "out/LANSaveSync-mac-$ARCH.zip" "out/lan-save-sync-receiver-mac-$ARCH.zip"
ditto -c -k --keepParent "dist/LAN Save Sync.app" "out/LANSaveSync-mac-$ARCH.zip"
ditto -c -k dist/lan-save-sync-receiver "out/lan-save-sync-receiver-mac-$ARCH.zip"
ls -lh out/*-mac-"$ARCH".zip

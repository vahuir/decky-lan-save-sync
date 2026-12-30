#!/usr/bin/env bash
# Build SaveSync.app and the receiver for the Mac this runs on.
#
#   scripts/package_mac.sh   ->  out/SaveSync-mac-<arch>.zip
#                                out/savesync-receiver-mac-<arch>.zip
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

codesign --verify --deep --strict dist/SaveSync.app
codesign --verify --strict dist/savesync-receiver

# Zipped because a plain download loses the permission to run. ditto keeps the
# links and signatures inside the app.
rm -f "out/SaveSync-mac-$ARCH.zip" "out/savesync-receiver-mac-$ARCH.zip"
ditto -c -k --keepParent dist/SaveSync.app "out/SaveSync-mac-$ARCH.zip"
ditto -c -k dist/savesync-receiver "out/savesync-receiver-mac-$ARCH.zip"
ls -lh out/*-mac-"$ARCH".zip

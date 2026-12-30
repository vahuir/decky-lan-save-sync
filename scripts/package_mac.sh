#!/usr/bin/env bash
# Build LANSaveSync.app and the storage for the Mac this runs on.
#
#   scripts/package_mac.sh   ->  out/LANSaveSync-mac-<arch>.zip
#                                out/LANSaveSync-storage-mac-<arch>.zip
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
"$PYTHON" -m PyInstaller storage/Storage.spec --noconfirm --log-level WARN &
storage=$!
failed=0
wait "$app" || failed=1
wait "$storage" || failed=1
[ "$failed" = 0 ] || { echo "error: a build failed" >&2; exit 1; }

codesign --verify --deep --strict dist/LANSaveSync.app
codesign --verify --strict dist/LANSaveSync-storage

# Zipped because a plain download loses the permission to run. ditto keeps the
# links and signatures inside the app.
rm -f "out/LANSaveSync-mac-$ARCH.zip" "out/LANSaveSync-storage-mac-$ARCH.zip"
ditto -c -k --keepParent dist/LANSaveSync.app "out/LANSaveSync-mac-$ARCH.zip"
ditto -c -k dist/LANSaveSync-storage "out/LANSaveSync-storage-mac-$ARCH.zip"
ls -lh out/*-mac-"$ARCH".zip

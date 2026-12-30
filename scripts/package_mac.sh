#!/usr/bin/env bash
# Build LANSaveSync.app and the storage for the Mac this runs on.
#
#   scripts/package_mac.sh   ->  out/LANSaveSync-mac-<arch>.tar.gz
#                                out/LANSaveSync-storage-mac-<arch>.tar.gz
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

# Packed because a plain download loses the permission to run. Not as a zip:
# plugin stores take the only zip of a release to be the plugin.
export COPYFILE_DISABLE=1  # No "._" files.
tar -czf "out/LANSaveSync-mac-$ARCH.tar.gz" -C dist LANSaveSync.app
tar -czf "out/LANSaveSync-storage-mac-$ARCH.tar.gz" -C dist LANSaveSync-storage

# What people will unpack has to be as valid as what was built.
check="$(mktemp -d)"
trap 'rm -rf "$check"' EXIT
tar -xzf "out/LANSaveSync-mac-$ARCH.tar.gz" -C "$check"
tar -xzf "out/LANSaveSync-storage-mac-$ARCH.tar.gz" -C "$check"
codesign --verify --deep --strict "$check/LANSaveSync.app"
codesign --verify --strict "$check/LANSaveSync-storage"
ls -lh out/*-mac-"$ARCH".tar.gz

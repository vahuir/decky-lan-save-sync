#!/usr/bin/env bash
#
# Assemble the Decky plugin zip.
#
# Builds the payload explicitly rather than copying the repository, so the
# package that lands on a handheld contains only what the plugin needs at
# runtime - no tests, no Windows companion, no build tooling.
#
# Expects the frontend to be built already (pnpm run build -> dist/index.js).
#
# Usage: scripts/package_plugin.sh [output-dir]

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT_DIR="${1:-${REPO_ROOT}/out}"
PLUGIN_NAME="$(python3 -c "import json;print(json.load(open('${REPO_ROOT}/plugin.json'))['name'])")"
ZIP_NAME="decky-local-saves-sync.zip"

cd "${REPO_ROOT}"

if [[ ! -s dist/index.js ]]; then
  echo "error: dist/index.js is missing. Run 'pnpm run build' first." >&2
  exit 1
fi

STAGE="$(mktemp -d)"
trap 'rm -rf "${STAGE}"' EXIT
PAYLOAD="${STAGE}/${PLUGIN_NAME}"
mkdir -p "${PAYLOAD}"

# Files Decky Loader needs at runtime. Plain mkdir/cp rather than
# "install -D", which is a GNU extension and absent on BSD/macOS.
mkdir -p "${PAYLOAD}/dist" "${PAYLOAD}/data"
cp plugin.json      "${PAYLOAD}/plugin.json"
cp package.json     "${PAYLOAD}/package.json"
cp main.py          "${PAYLOAD}/main.py"
cp dist/index.js    "${PAYLOAD}/dist/index.js"
cp data/gamedb.json "${PAYLOAD}/data/gamedb.json"
cp README.md        "${PAYLOAD}/README.md"
cp LICENSE          "${PAYLOAD}/LICENSE"

# The shared sync core, minus caches.
mkdir -p "${PAYLOAD}/py_modules"
cp -r py_modules/savesync "${PAYLOAD}/py_modules/"
find "${PAYLOAD}/py_modules" \( -name '__pycache__' -o -name '*.pyc' \) -prune -exec rm -rf {} +

mkdir -p "${OUT_DIR}"
rm -f "${OUT_DIR}/${ZIP_NAME}"
( cd "${STAGE}" && zip -qr "${OUT_DIR}/${ZIP_NAME}" "${PLUGIN_NAME}" )

echo "Packaged ${PLUGIN_NAME}"
unzip -l "${OUT_DIR}/${ZIP_NAME}"

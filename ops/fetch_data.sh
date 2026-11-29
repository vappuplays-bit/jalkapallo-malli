#!/usr/bin/env bash
# Kloonaa data-haaran ./data-hakemistoon (tai luo tyhjän, jos haaraa ei vielä ole).
set -euo pipefail
REMOTE="https://x-access-token:${GITHUB_TOKEN}@github.com/${GITHUB_REPOSITORY}.git"
rm -rf data
if git ls-remote --exit-code --heads "$REMOTE" data >/dev/null 2>&1; then
  git clone -q --depth 1 -b data "$REMOTE" data
  rm -rf data/.git
else
  mkdir -p data
fi
du -sh data || true

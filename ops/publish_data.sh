#!/usr/bin/env bash
# Julkaisee ./data-hakemiston data-haaraan yhtenä committina (force push),
# jotta repon historia ei paisu päivittäisistä datatiedostoista.
set -euo pipefail
REMOTE="https://x-access-token:${GITHUB_TOKEN}@github.com/${GITHUB_REPOSITORY}.git"
MSG="${1:-data}"
# Suoja: älä koskaan julkaise vajaata dataa (esim. jos haaran kloonaus epäonnistui)
if [ ! -s data/hist/matches.parquet ]; then
  echo "Julkaisu estetty: data/hist/matches.parquet puuttuu"
  exit 1
fi
cd data
rm -rf .git
git init -q
git config user.name "jalkapallo-malli-bot"
git config user.email "jalkapallo-malli-bot@users.noreply.github.com"
git checkout -q -b data
git add -A
git commit -q -m "$MSG $(date -u +%FT%TZ)"
git push -q -f "$REMOTE" data
echo "data-haara päivitetty"

#!/usr/bin/env bash
# Varmistusajo: käynnistää työnkulun käsin, jos sitä ei ole ajettu viimeisen N minuutin aikana
# (GitHubin ajastus voi viivästyä tai jäädä väliin).
# Käyttö: bash ops/ensure_run.sh <daily|pregame> [minuutit, oletus 30]
set -euo pipefail
wf="$1"
max_age="${2:-30}"
repo="${REPO:-vappuplays-bit/jalkapallo-malli}"
since=$(date -u -d "-${max_age} minutes" +%Y-%m-%dT%H:%M:%SZ)
recent=$(gh api "repos/$repo/actions/workflows/$wf.yml/runs?per_page=10" \
  --jq "[.workflow_runs[] | select(.created_at >= \"$since\")] | length")
if [ "$recent" -gt 0 ]; then
  echo "$wf: ajettu jo viimeisen $max_age min aikana ($recent ajoa)"
else
  gh api -X POST "repos/$repo/actions/workflows/$wf.yml/dispatches" -f ref=main
  echo "$wf: käynnistetty käsin $(date -u +%H:%M) UTC"
fi

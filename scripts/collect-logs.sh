#!/usr/bin/env bash
# Collect the full logs of the latest GitHub Actions runs (every job, every step) into ONE zip.
# Needs the GitHub CLI signed in once:  gh auth login
# Usage:  scripts/collect-logs.sh [number-of-runs]     (default 3)
set -uo pipefail
N="${1:-3}"
OUT="omni-ci-logs"
rm -rf "$OUT" "$OUT.zip"; mkdir "$OUT"
gh run list --limit "$N" --json databaseId,workflowName,conclusion,headBranch \
  -q '.[] | "\(.databaseId)\t\(.workflowName)\t\(.conclusion)\t\(.headBranch)"' | while IFS=$'\t' read -r id name concl branch; do
  echo "Downloading run $id ($name, $concl)..."
  d="$OUT/run-$id"; mkdir -p "$d"
  gh run view "$id" --log        > "$d/full.log"         2>&1
  gh run view "$id" --log-failed > "$d/failed-steps.log" 2>&1
  gh run view "$id"              > "$d/overview.txt"     2>&1
  echo "run $id  $name  $concl  ($branch)" >> "$OUT/SUMMARY.txt"
done
[ -f "$OUT/SUMMARY.txt" ] || { echo "No runs found. Inside the repo folder and signed in (gh auth status)?"; exit 1; }
zip -qr "$OUT.zip" "$OUT"
echo; echo "Done. Upload this file to Claude: $PWD/$OUT.zip"

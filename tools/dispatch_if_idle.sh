#!/usr/bin/env bash
set -euo pipefail

workflow=$1
healthy_minutes=$2
shift 2

cutoff=""
if [[ "$healthy_minutes" -gt 0 ]]; then
  cutoff=$(date -u -d "$healthy_minutes minutes ago" +%Y-%m-%dT%H:%M:%SZ)
fi

runs=$(gh run list --repo "$GITHUB_REPOSITORY" --workflow "$workflow" \
  --branch main --limit 20 --json databaseId,status,conclusion,updatedAt)
has_run=$(jq -er --arg self "$GITHUB_RUN_ID" --arg cutoff "$cutoff" '
  if type != "array" then error("Expected a workflow run list") else
  any(.[]; (.databaseId | tostring) != $self and (
    .status != "completed" or
    ($cutoff != "" and .conclusion == "success" and .updatedAt >= $cutoff)
  )) | tostring end
' <<<"$runs")
if [[ "$has_run" == "true" ]]; then
  echo "$workflow already has a queued, active, or recently successful run."
  exit 0
fi

gh workflow run "$workflow" --repo "$GITHUB_REPOSITORY" --ref main "$@"

#!/usr/bin/env bash
# Pre-flight for heavy commands on the shared 8 GB dev laptop (see docs/ENVIRONMENT.md).
# Refuses to continue when available memory is below the threshold (default 1.5 GiB).
set -euo pipefail
min_mb="${AGENTRAIL_MIN_FREE_MB:-1536}"
avail_mb=$(awk '/MemAvailable/ {print int($2/1024)}' /proc/meminfo)
if (( avail_mb < min_mb )); then
  echo "check-mem: only ${avail_mb} MiB available (< ${min_mb} MiB). Stop other heavy work first." >&2
  exit 1
fi
echo "check-mem: ${avail_mb} MiB available"

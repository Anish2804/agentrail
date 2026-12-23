#!/usr/bin/env bash
# Prints the path of the pinned k6, downloading it once (official release, checked against the hash below).
set -euo pipefail
version=v2.4.0
sha=5a5ecf23529ccf93135bc7e5b0c1cd5126ecf5f2672e22eed1556a0ab74abb87
dir="${XDG_CACHE_HOME:-$HOME/.cache}/agentrail/k6-$version"
if [[ ! -x "$dir/k6" ]]; then
  [[ "$(uname -sm)" == "Linux x86_64" ]] || { echo "k6: only linux-amd64 is pinned" >&2; exit 1; }
  tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT
  curl -fsSL -o "$tmp/k6.tar.gz" "https://github.com/grafana/k6/releases/download/$version/k6-$version-linux-amd64.tar.gz"
  echo "$sha  $tmp/k6.tar.gz" | sha256sum -c --quiet >&2
  mkdir -p "$dir"
  tar -xzf "$tmp/k6.tar.gz" -C "$tmp" "k6-$version-linux-amd64/k6"
  mv "$tmp/k6-$version-linux-amd64/k6" "$dir/k6"
fi
echo "$dir/k6"

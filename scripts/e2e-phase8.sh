#!/usr/bin/env bash
# Phase 8a gate (`make up` + `make up-gasless`): the indexer follows real contracts through real reorgs.
# Uses a private Anvil (:18546) forked from the local stack and a throwaway database, both removed at the end: the
# shared chain and the shared index are not touched. Checks: services/indexer/tests/live_gate.py.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
env_file="$root/.env"; [[ -f "$env_file" ]] || env_file="$root/.env.example"
set -a; source "$env_file"; set +a
export PATH="$root/.venv/bin:$HOME/.foundry/bin:$HOME/.local/bin:$PATH"
source "$root/scripts/lib/private-chain.sh"
: > "$out/phase8-indexer.log"
python "$root/services/indexer/tests/live_gate.py" --rpc "$rpc" --api "http://127.0.0.1:$port" --env "$out/phase6-env.txt" \
  --log "$out/phase8-indexer.log" --out "$out/phase8-31337.json" \
  || { echo "e2e-phase8: FAILED (log: $out/phase8-indexer.log)" >&2; tail -5 "$out/phase8-indexer.log" >&2; exit 1; }
echo "e2e-phase8: OK (index equals the contracts, through reorgs and a crash); report: $out/phase8-31337.json"

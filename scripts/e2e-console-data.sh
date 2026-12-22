#!/usr/bin/env bash
# Phase 8b gate (`make up` + `make up-gasless`): the console's data pages in a real browser, against real contracts.
# Private Anvil fork + throwaway database (scripts/lib/private-chain.sh), its own indexer (:18052) and console (:13002).
# services/indexer/tests/console_scene.py acts on the chain and reads the truth from the contracts;
# apps/web/e2e/data.e2e.mjs compares the pages with it: live updates, kill switch, a reorg, an indexer crash,
# axe (0 violations, both themes), phone width. Report: e2e-out/console-data-31337.json
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
env_file="$root/.env"; [[ -f "$env_file" ]] || env_file="$root/.env.example"
set -a; source "$env_file"; set +a
export PATH="$root/.venv/bin:$HOME/.foundry/bin:$HOME/.local/bin:$PATH" NEXT_TELEMETRY_DISABLED=1 GATE_INDEXER_PORT=18052
web=""
on_exit() { if [[ -n "$web" ]]; then kill "$web" 2>/dev/null || true; wait "$web" 2>/dev/null || true; fi; }
logs="$root/e2e-out"; mkdir -p "$logs"
(cd "$root" && pnpm --silent --filter @agentrail/sdk build && pnpm --silent --filter @agentrail/web build) > "$logs/console-data-build.log" 2>&1 \
  || { echo "e2e-console-data: build failed" >&2; tail -20 "$logs/console-data-build.log" >&2; exit 1; }
source "$root/scripts/lib/private-chain.sh"
console="http://localhost:13002"
# no facilitator on this port on purpose: the payments page must say so
export AGENTRAIL_RPC_URL="$rpc" AGENTRAIL_INDEXER_URL="http://127.0.0.1:$port" AGENTRAIL_FACILITATOR_URL="http://127.0.0.1:1" \
  AGENTRAIL_DEPLOYMENT="$dep" \
  CONSOLE_ALLOWED_HOSTS="localhost:13002" API_OPERATOR_TOKEN="$(openssl rand -hex 32)"
(cd "$root/apps/web" && exec node node_modules/next/dist/bin/next start --hostname 127.0.0.1 --port 13002) > "$logs/console-data-web.log" 2>&1 &
web=$!
for _ in $(seq 60); do curl -sf -o /dev/null "$console/design-system" && break; sleep 0.5; done
: > "$out/console-data-indexer.log"
CONSOLE_URL="$console" SCENE_ARGS="--rpc $rpc --api http://127.0.0.1:$port --env $out/phase6-env.txt --log $out/console-data-indexer.log" \
  node "$root/apps/web/e2e/data.e2e.mjs" "$logs/console-data-31337.json" \
  || { echo "e2e-console-data: FAILED (logs: $logs/console-data-web.log, $out/console-data-indexer.log)" >&2; exit 1; }
echo "e2e-console-data: OK (pages equal the contracts, live, through a reorg and an indexer crash); report: $logs/console-data-31337.json"

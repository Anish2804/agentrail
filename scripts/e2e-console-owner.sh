#!/usr/bin/env bash
# Phase 8c gate (`make up` + `make up-gasless`): onboarding, policy editor and kill switch in a real browser with a
# virtual passkey, through the real sponsor and bundler. Its own index (throwaway database, :18053) and three consoles:
# :13003 normal, :13004 whose sponsor is unreachable, :13005 whose bundler is. Every result is read from the contracts by
# apps/web/e2e/owner.e2e.mjs. Report: e2e-out/console-owner-31337.json
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
env_file="$root/.env"; [[ -f "$env_file" ]] || env_file="$root/.env.example"
set -a; source "$env_file"; set +a
export PATH="$root/.venv/bin:$HOME/.foundry/bin:$HOME/.local/bin:$PATH" NEXT_TELEMETRY_DISABLED=1
gate=console-owner; index_port=18053
source "$root/scripts/lib/gate-console.sh"
# buying compute jobs is a permission of the form only where the deployment names a marketplace; up-gasless deploys none
market=$(python3 -c "import json;print(json.load(open('$dep')).get('marketplace',''))")
if [[ -z "$market" || "$(cast code "$market" --rpc-url "$rpc")" == "0x" ]]; then
  (cd "$root/packages/contracts" && DEPLOYER_PRIVATE_KEY="$ANVIL_DEPLOYER_PRIVATE_KEY" \
    forge script script/DeployMarketplace.s.sol --rpc-url "$rpc" --broadcast -q) > "$logs/console-owner-market.log" 2>&1 \
    || { echo "e2e-console-owner: marketplace not deployed" >&2; tail -20 "$logs/console-owner-market.log" >&2; exit 1; }
fi
start_indexer
dead="http://127.0.0.1:1"
console 13003 "$bundler" "$sponsor"; console 13004 "$bundler" "$dead"; console 13005 "$dead" "$sponsor"
wait_ready 13003 13004 13005
GATE_RPC="$rpc" GATE_BUNDLER="$bundler" GATE_SPONSOR="$sponsor" GATE_DEPLOYMENT="$dep" GATE_INDEXER_PID="$indexer" \
  GATE_FUNDER_KEY="$ANVIL_DEPLOYER_PRIVATE_KEY" GATE_CONSOLE_SH="$root/scripts/console.sh" \
  node "$root/apps/web/e2e/owner.e2e.mjs" "$logs/console-owner-31337.json" \
  || { echo "e2e-console-owner: FAILED (logs: $logs/console-owner-{web,indexer}.log)" >&2; exit 1; }
echo "e2e-console-owner: OK (every change signed in the browser and read back from the contracts); report: $logs/console-owner-31337.json"

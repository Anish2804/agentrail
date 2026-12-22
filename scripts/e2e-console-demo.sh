#!/usr/bin/env bash
# Phase 8d gate (`make up` + `make up-gasless`): the whole demo from the UI. The demo's own launcher starts the actors
# (scripts/demo.sh); a real browser creates an account, leaks an agent key to the arena, pulls the kill switch and buys
# from an honest and a cheating provider. apps/web/e2e/demo.e2e.mjs checks every claim with its own contract reads.
# Own index (:18054) and consoles (:13006, and :13007 with the demo off). Report: e2e-out/console-demo-31337.json
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
env_file="$root/.env"; [[ -f "$env_file" ]] || env_file="$root/.env.example"
set -a; source "$env_file"; set +a
export PATH="$root/.venv/bin:$HOME/.foundry/bin:$HOME/.local/bin:$PATH" NEXT_TELEMETRY_DISABLED=1
[[ ! -f "$root/infra/demo/pids" ]] || { echo "e2e-console-demo: a demo is running (make demo-down)" >&2; exit 1; }
gate=console-demo; index_port=18054
on_exit() { "$root/scripts/demo.sh" down >/dev/null; }
source "$root/scripts/lib/gate-console.sh"
DEMO_CONSOLE=0 "$root/scripts/demo.sh" up
set -a; source "$root/infra/demo/gate.env"; set +a
start_indexer --marketplace "$DEMO_MARKETPLACE"
console 13006 "$bundler" "$sponsor" AGENTRAIL_DEMO=1; console 13007 "$bundler" "$sponsor"
wait_ready 13006 13007
GATE_RPC="$rpc" GATE_DEPLOYMENT="$dep" GATE_MARKETPLACE="$DEMO_MARKETPLACE" \
  node "$root/apps/web/e2e/demo.e2e.mjs" "$logs/console-demo-31337.json" \
  || { echo "e2e-console-demo: FAILED (logs: $logs/console-demo-*.log, packages/contracts/e2e-out/demo-*.log)" >&2; exit 1; }
# performance, accessibility, best practices, SEO of the main pages, with the data the demo just made
node "$root/apps/web/e2e/lighthouse.mjs" http://localhost:13006 "$logs/lighthouse.json" \
  || { echo "e2e-console-demo: Lighthouse below its floor (report: $logs/lighthouse.json)" >&2; exit 1; }
echo "e2e-console-demo: OK (attacks refused on-chain, cheater slashed, all from the UI); report: $logs/console-demo-31337.json"

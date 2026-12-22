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
rpc="http://127.0.0.1:${AGENTRAIL_ANVIL_PORT:-18545}"; dep="$root/packages/contracts/deployments/31337.json"
bundler="http://127.0.0.1:${AGENTRAIL_BUNDLER_PORT:-14337}"; sponsor="http://127.0.0.1:${AGENTRAIL_SPONSOR_PORT:-14338}"
logs="$root/e2e-out"; mkdir -p "$logs"
[[ "$(cast chain-id --rpc-url "$rpc")" == "31337" ]] || { echo "e2e-console-owner: not a local Anvil" >&2; exit 1; }
[[ -f "$dep" && "$(cast code "$(python3 -c "import json;print(json.load(open('$dep'))['factory'])")" --rpc-url "$rpc")" != "0x" ]] \
  || { echo "e2e-console-owner: no deployment (run make up-gasless)" >&2; exit 1; }
(cd "$root" && uv sync --frozen --quiet)
(cd "$root" && pnpm --silent --filter @agentrail/sdk build && pnpm --silent --filter @agentrail/web build) > "$logs/console-owner-build.log" 2>&1 \
  || { echo "e2e-console-owner: build failed" >&2; tail -20 "$logs/console-owner-build.log" >&2; exit 1; }

pg() { docker exec agentrail-postgres psql -q -v ON_ERROR_STOP=1 -U "${POSTGRES_USER:-agentrail}" -d "${POSTGRES_DB:-agentrail}" -c "$1"; }
db="agentrail_gate8c_$$"; pids=()
cleanup() {
  kill "${indexer:-}" 2>/dev/null || true
  for p in "${pids[@]}"; do kill "$p" 2>/dev/null || true; wait "$p" 2>/dev/null || true; done
  pg "DROP DATABASE IF EXISTS $db WITH (FORCE)" >/dev/null 2>&1 || true
}
trap cleanup EXIT
pg "CREATE DATABASE $db"
export DATABASE_URL="postgresql+asyncpg://${POSTGRES_USER:-agentrail}:${POSTGRES_PASSWORD:-agentrail_dev_only}@127.0.0.1:${AGENTRAIL_POSTGRES_PORT:-15433}/$db"
(cd "$root" && alembic -c infra/migrations/alembic.ini upgrade head 2>/dev/null)
INDEXER_SOURCES="$(agentrail-indexer sources --deployment "$dep")"
INDEXER_RPC_URL="$rpc" INDEXER_CHAIN_ID=31337 INDEXER_DATABASE_URL="$DATABASE_URL" INDEXER_PORT=18053 INDEXER_INTERVAL_S=0.2 \
  INDEXER_SOURCES="$INDEXER_SOURCES" agentrail-indexer run > "$logs/console-owner-indexer.log" 2>&1 &
indexer=$!; disown "$indexer" # the driver kills it on purpose

console() { # port, bundler, sponsor
  (cd "$root/apps/web" && AGENTRAIL_RPC_URL="$rpc" AGENTRAIL_INDEXER_URL="http://127.0.0.1:18053" AGENTRAIL_DEPLOYMENT="$dep" \
    AGENTRAIL_BUNDLER_URL="$2" AGENTRAIL_SPONSOR_URL="$3" CONSOLE_ALLOWED_HOSTS="localhost:$1" API_OPERATOR_TOKEN="$(openssl rand -hex 32)" \
    exec node node_modules/next/dist/bin/next start --hostname 127.0.0.1 --port "$1") >> "$logs/console-owner-web.log" 2>&1 &
  pids+=($!)
}
: > "$logs/console-owner-web.log"
dead="http://127.0.0.1:1"
console 13003 "$bundler" "$sponsor"; console 13004 "$bundler" "$dead"; console 13005 "$dead" "$sponsor"
for port in 13003 13004 13005; do
  for _ in $(seq 60); do curl -sf -o /dev/null "http://localhost:$port/design-system" && break; sleep 0.5; done
done
for _ in $(seq 60); do curl -sf -o /dev/null http://127.0.0.1:18053/v1/status && break; sleep 0.5; done
curl -sf -o /dev/null http://127.0.0.1:18053/v1/status \
  || { echo "e2e-console-owner: the indexer did not start" >&2; tail -20 "$logs/console-owner-indexer.log" >&2; exit 1; }
GATE_RPC="$rpc" GATE_BUNDLER="$bundler" GATE_SPONSOR="$sponsor" GATE_DEPLOYMENT="$dep" GATE_INDEXER_PID="$indexer" \
  GATE_FUNDER_KEY="$ANVIL_DEPLOYER_PRIVATE_KEY" GATE_CONSOLE_SH="$root/scripts/console.sh" \
  node "$root/apps/web/e2e/owner.e2e.mjs" "$logs/console-owner-31337.json" \
  || { echo "e2e-console-owner: FAILED (logs: $logs/console-owner-{web,indexer}.log)" >&2; exit 1; }
echo "e2e-console-owner: OK (every change signed in the browser and read back from the contracts); report: $logs/console-owner-31337.json"

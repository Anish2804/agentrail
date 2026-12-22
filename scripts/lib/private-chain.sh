# shellcheck shell=bash
# Sourced by the Phase 8 gates: a private Anvil (:18546) forked from the local stack, a throwaway database and a fresh
# ComputeMarketplace, all removed at the end, so reorgs touch neither the shared chain nor the shared index.
# Needs $root and .env; sets $rpc, $port, $dep, $out, $market and exports DATABASE_URL and INDEXER_*.
# Callers add their own cleanup in `on_exit`.
gate="$(basename "$0" .sh)"
shared="http://127.0.0.1:${AGENTRAIL_ANVIL_PORT:-18545}"; rpc="http://127.0.0.1:18546"; port="${GATE_INDEXER_PORT:-18051}"
dep="$root/packages/contracts/deployments/31337.json"
[[ "$(cast chain-id --rpc-url "$shared")" == "31337" ]] || { echo "$gate: not a local Anvil" >&2; exit 1; }
[[ -f "$dep" && "$(cast code "$(python3 -c "import json;print(json.load(open('$dep'))['factory'])")" --rpc-url "$shared")" != "0x" ]] \
  || { echo "$gate: no deployment (run make up-gasless)" >&2; exit 1; }
if cast chain-id --rpc-url "$rpc" >/dev/null 2>&1; then echo "$gate: port 18546 is in use" >&2; exit 1; fi
out="$root/packages/contracts/e2e-out"; mkdir -p "$out"
(cd "$root" && uv sync --frozen --quiet)
pg() { docker exec agentrail-postgres psql -q -v ON_ERROR_STOP=1 -U "${POSTGRES_USER:-agentrail}" -d "${POSTGRES_DB:-agentrail}" -c "$1"; }
db="agentrail_gate8_$$"
anvil --fork-url "$shared" --port 18546 --chain-id 31337 --hardfork osaka --silent & anvil_pid=$!
cleanup() {
  if declare -F on_exit >/dev/null; then on_exit; fi
  kill "$anvil_pid" 2>/dev/null || true; wait "$anvil_pid" 2>/dev/null || true
  pg "DROP DATABASE IF EXISTS $db WITH (FORCE)" >/dev/null 2>&1 || true
}
trap cleanup EXIT
for _ in $(seq 50); do cast chain-id --rpc-url "$rpc" >/dev/null 2>&1 && break; sleep 0.2; done
pg "CREATE DATABASE $db"
export DATABASE_URL="postgresql+asyncpg://${POSTGRES_USER:-agentrail}:${POSTGRES_PASSWORD:-agentrail_dev_only}@127.0.0.1:${AGENTRAIL_POSTGRES_PORT:-15433}/$db"
(cd "$root" && alembic -c infra/migrations/alembic.ini upgrade head 2>/dev/null)
(cd "$root/packages/contracts" && forge script script/Phase6Compute.s.sol --rpc-url "$rpc" --broadcast --slow -q \
  --gas-estimate-multiplier 300)
market=$(sed -n 's/^PHASE6_MARKETPLACE=//p' "$out/phase6-env.txt")
export INDEXER_RPC_URL="$rpc" INDEXER_CHAIN_ID=31337 INDEXER_DATABASE_URL="$DATABASE_URL" INDEXER_PORT="$port" INDEXER_INTERVAL_S=0.1
INDEXER_SOURCES="$(agentrail-indexer sources --deployment "$dep" --marketplace "$market")"; export INDEXER_SOURCES

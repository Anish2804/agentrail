# shellcheck shell=bash
# Sourced by the browser gates on the shared local stack (8c, 8d): a production build of the console, an indexer with a
# throwaway database, consoles on their own ports, all stopped at the end. Needs $root, .env, $gate and $index_port;
# sets $rpc, $dep, $bundler, $sponsor, $logs, $indexer and $pids. A gate adds its own cleanup in `on_exit`.
rpc="http://127.0.0.1:${AGENTRAIL_ANVIL_PORT:-18545}"; dep="$root/packages/contracts/deployments/31337.json"
bundler="http://127.0.0.1:${AGENTRAIL_BUNDLER_PORT:-14337}"; sponsor="http://127.0.0.1:${AGENTRAIL_SPONSOR_PORT:-14338}"
logs="$root/e2e-out"; mkdir -p "$logs"
[[ "$(cast chain-id --rpc-url "$rpc")" == "31337" ]] || { echo "e2e-$gate: not a local Anvil" >&2; exit 1; }
[[ -f "$dep" && "$(cast code "$(python3 -c "import json;print(json.load(open('$dep'))['factory'])")" --rpc-url "$rpc")" != "0x" ]] \
  || { echo "e2e-$gate: no deployment (run make up-gasless)" >&2; exit 1; }
(cd "$root" && uv sync --frozen --quiet)
(cd "$root" && pnpm --silent --filter @agentrail/sdk build && pnpm --silent --filter @agentrail/web build) > "$logs/$gate-build.log" 2>&1 \
  || { echo "e2e-$gate: build failed" >&2; tail -20 "$logs/$gate-build.log" >&2; exit 1; }

pg() { docker exec agentrail-postgres psql -q -v ON_ERROR_STOP=1 -U "${POSTGRES_USER:-agentrail}" -d "${POSTGRES_DB:-agentrail}" -c "$1"; }
db="agentrail_gate_$$"; pids=(); indexer=""
cleanup() {
  if declare -F on_exit >/dev/null; then on_exit; fi
  for p in "${pids[@]}" $indexer; do kill "$p" 2>/dev/null || true; done
  for p in "${pids[@]}"; do wait "$p" 2>/dev/null || true; done
  pg "DROP DATABASE IF EXISTS $db WITH (FORCE)" >/dev/null 2>&1 || true
}
trap cleanup EXIT

start_indexer() {  # extra `agentrail-indexer sources` arguments
  pg "CREATE DATABASE $db"
  local url sources
  url="postgresql+asyncpg://${POSTGRES_USER:-agentrail}:${POSTGRES_PASSWORD:-agentrail_dev_only}@127.0.0.1:${AGENTRAIL_POSTGRES_PORT:-15433}/$db"
  (cd "$root" && DATABASE_URL="$url" alembic -c infra/migrations/alembic.ini upgrade head 2>/dev/null)
  sources="$(agentrail-indexer sources --deployment "$dep" "$@")"
  INDEXER_RPC_URL="$rpc" INDEXER_CHAIN_ID=31337 INDEXER_DATABASE_URL="$url" INDEXER_PORT="$index_port" INDEXER_INTERVAL_S=0.2 \
    INDEXER_SOURCES="$sources" agentrail-indexer run > "$logs/$gate-indexer.log" 2>&1 &
  indexer=$!; disown "$indexer"  # a driver may kill it on purpose
}
: > "$logs/$gate-web.log"
console() {  # port bundler sponsor extra-env...
  local port="$1" b="$2" s="$3"; shift 3
  (cd "$root/apps/web" && exec env AGENTRAIL_RPC_URL="$rpc" AGENTRAIL_INDEXER_URL="http://127.0.0.1:$index_port" \
    AGENTRAIL_DEPLOYMENT="$dep" AGENTRAIL_BUNDLER_URL="$b" AGENTRAIL_SPONSOR_URL="$s" AGENTRAIL_DEMO=0 \
    CONSOLE_ALLOWED_HOSTS="localhost:$port" API_OPERATOR_TOKEN="$(openssl rand -hex 32)" "$@" \
    node node_modules/next/dist/bin/next start --hostname 127.0.0.1 --port "$port") >> "$logs/$gate-web.log" 2>&1 &
  pids+=($!)
}
wait_ready() {  # console ports
  local port
  for port in "$@"; do
    for _ in $(seq 60); do curl -sf -o /dev/null "http://localhost:$port/design-system" && break; sleep 0.5; done
  done
  for _ in $(seq 60); do curl -sf -o /dev/null "http://127.0.0.1:$index_port/v1/status" && return; sleep 0.5; done
  echo "e2e-$gate: the indexer did not start" >&2; tail -20 "$logs/$gate-indexer.log" >&2; exit 1
}

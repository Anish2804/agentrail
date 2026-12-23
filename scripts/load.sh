#!/usr/bin/env bash
# k6 load test (`make up` + `make up-gasless`): /verify and the read API under a constant request rate (ADR-057).
# Private Anvil (:18546), throwaway database, Redis DB 10 and its own facilitator (:18404), API (:18012) and indexer
# (:18056): the shared services are not touched. Defaults are tiny, to prove the scripts work on a laptop.
#   VERIFY_RPS=20 READ_RPS=20 DURATION=20s   for the benchmark machine: see docs/BENCHMARK_PLAN.md
# Report: e2e-out/load.json. Numbers from a laptop or CI are not benchmark results.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
env_file="$root/.env"; [[ -f "$env_file" ]] || env_file="$root/.env.example"
set -a; source "$env_file"; set +a
export PATH="$root/.venv/bin:$HOME/.foundry/bin:$HOME/.local/bin:$PATH"
k6="$("$root/scripts/lib/k6.sh")"
export VERIFY_RPS="${VERIFY_RPS:-20}" READ_RPS="${READ_RPS:-20}" DURATION="${DURATION:-20s}"
export FACILITATOR=http://127.0.0.1:18404 API=http://127.0.0.1:18012 INDEXER=http://127.0.0.1:18056
export GATE_INDEXER_PORT=18056
pids=(); work="$(mktemp -d)"
on_exit() { for p in "${pids[@]}"; do kill "$p" 2>/dev/null || true; done; wait "${pids[@]}" 2>/dev/null || true; rm -rf "$work"; }
source "$root/scripts/lib/private-chain.sh"
merchant=0x00000000000000000000000000000000004E2C4a
(cd "$root/packages/contracts" && PHASE4_MERCHANT=$merchant \
  forge script script/Phase4X402.s.sol --rpc-url "$rpc" --broadcast --slow -q --gas-estimate-multiplier 300)
set -a; source "$out/phase4-env.txt"; set +a
logs="$root/e2e-out"; mkdir -p "$logs"; rm -f "$logs"/load-*.log
name=$(cast call "$PHASE4_USDC" "name()(string)" --rpc-url "$rpc" | tr -d '"')
version=$(cast call "$PHASE4_USDC" "version()(string)" --rpc-url "$rpc" | tr -d '"')
redis="redis://127.0.0.1:${AGENTRAIL_REDIS_PORT:-16380}/10"
cd "$root"
FACILITATOR_RPC_URL="$rpc" FACILITATOR_CHAIN_ID=31337 FACILITATOR_DATABASE_URL="$DATABASE_URL" FACILITATOR_REDIS_URL="$redis" \
  FACILITATOR_PRIVATE_KEY="${ANVIL_FACILITATOR_KEY:-0x47e179ec197488593b187f80a00eb0da91f1b9d0b13f8733639f19c30a34926a}" \
  FACILITATOR_ASSETS="[{\"address\":\"$PHASE4_USDC\",\"name\":\"$name\",\"version\":\"$version\"}]" \
  FACILITATOR_PORT=18404 FACILITATOR_PERMIT2_ENABLED=false FACILITATOR_REQUESTS_PER_MINUTE=100000000 \
  python -m agentrail_facilitator.main > "$logs/load-facilitator.log" 2>&1 & pids+=($!)
API_FACILITATOR_URL=$FACILITATOR API_RPC_URL="$rpc" API_CHAIN_ID=31337 API_ASSET="$PHASE4_USDC" API_ASSET_NAME="$name" \
  API_ASSET_VERSION="$version" API_PAY_TO=$merchant API_REDIS_URL="$redis" API_PORT=18012 API_PUBLIC_BASE_URL=$API \
  python -m agentrail_api.main > "$logs/load-api.log" 2>&1 & pids+=($!)
python -m agentrail_indexer.main run > "$logs/load-indexer.log" 2>&1 & pids+=($!)
for url in $FACILITATOR $API $INDEXER; do
  for _ in $(seq 100); do curl -sf "$url/health" >/dev/null && break; sleep 0.3; done
  curl -sf "$url/health" >/dev/null || { echo "load: $url did not start (logs: $logs/load-*.log)" >&2; exit 1; }
done
# one payment, valid for the whole run; /verify changes nothing, so it can be checked again and again
required=$(curl -s -o /dev/null -D - "$API/v1/chain/block" | sed -n 's/^payment-required: //Ip' | tr -d '\r' \
  | python -c 'import base64,json,sys; d=json.loads(base64.b64decode(sys.stdin.read()))
for a in d["accepts"]: a["maxTimeoutSeconds"]=3600
print(base64.b64encode(json.dumps(d).encode()).decode())')
X402_SESSION_KEY="$PHASE4_AGENT_KEY" python -m agentrail_shared.x402.cli pay --required "$required" --rpc "$rpc" \
  --account "$PHASE4_ACCOUNT" --validator "$PHASE4_VALIDATOR" --slot 0 \
  | python -c 'import base64,json,sys; p=json.loads(base64.b64decode(sys.stdin.read()))
print(json.dumps({"x402Version":2,"paymentPayload":p,"paymentRequirements":p["accepted"]}))' > "$work/payment.json"
export PAYMENT="$work/payment.json" SUMMARY="$logs/load.json"
"$k6" run --quiet --no-usage-report "$root/benchmarks/k6/load.js" \
  || { echo "load: FAILED (logs: $logs/load-*.log)" >&2; exit 1; }
echo "load: OK (every answer correct, nothing dropped); report: $logs/load.json (not a benchmark result)"

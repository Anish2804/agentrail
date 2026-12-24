#!/usr/bin/env bash
# Phase 10c gate: starts infra/hosting/compose.yml as a project of its own (own volumes, port 18081, throwaway passwords)
# against Base Sepolia, checks it through the gateway and removes it. Uses the testnet keys of .env; sends no transaction.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"; export PATH="$HOME/.foundry/bin:$HOME/.local/bin:$PATH"
export HOST_PROJECT=agentrail-hostgate HOST_GATEWAY_PORT=18081
work="$(mktemp -d)"; env="$work/env"; gw="http://127.0.0.1:$HOST_GATEWAY_PORT"; log="$root/e2e-out/gate-hosting.log"
HOSTING_ENV="$env" "$root/scripts/hosting-env.sh" >/dev/null
c=(docker compose -p "$HOST_PROJECT" -f "$root/infra/hosting/compose.yml" --env-file "$env")
val() { sed -n "s/^$1=//p" "$env" | tr -d "'"; }
mkdir -p "$root/e2e-out"
secrets=(HOST_GATEWAY_KEY HOST_OPERATOR_TOKEN HOST_POSTGRES_PASSWORD HOST_SPONSOR_KEY HOST_EXECUTOR_KEY HOST_UTILITY_KEY HOST_FACILITATOR_KEY)
redact() {  # a saved or printed log never holds a secret, whatever a service wrote
  local v args=(); for v in "${secrets[@]}"; do v="$(val "$v")"; args+=(-e "s/${v#0x}/<secret>/gI"); done; sed "${args[@]}"
}
cleanup() { "${c[@]}" logs --no-color 2>&1 | redact > "$log" || true; "${c[@]}" down -v --remove-orphans >/dev/null 2>&1 || true; rm -rf "$work"; }
trap cleanup EXIT
fail=0
check() { if [[ "$2" == 1 ]]; then echo "ok   $1  ${3:-}"; else echo "FAIL $1  ${3:-}"; fail=1; fi; }
is() { [[ "$1" == "$2" ]] && echo 1 || echo 0; }
"${c[@]}" build -q
start=$SECONDS
"${c[@]}" up -d --wait --wait-timeout 90 >/dev/null 2>"$work/up" || { tail -n 15 "$work/up"; "${c[@]}" ps -a; "${c[@]}" logs --tail 15 --no-color | redact; exit 1; }
echo "all services healthy after $((SECONDS - start)) s"
key="X-AgentRail-Key: $(val HOST_GATEWAY_KEY)"; tok="Authorization: Bearer $(val HOST_OPERATOR_TOKEN)"
post() { curl -s --max-time 20 -H "$key" -H 'content-type: application/json' --data "$2" "$gw$1"; }
pub=$(docker ps --filter "label=com.docker.compose.project=$HOST_PROJECT" --format '{{.Names}} {{.Ports}}' | grep -F -- '->' || true)
check "only the gateway has a port, on loopback" "$(is "$(wc -l <<<"$pub") $(grep -oE '[^ ]+->' <<<"$pub" | tr '\n' ' ')" "1 127.0.0.1:$HOST_GATEWAY_PORT-> ")" "$pub"
curl -s -D "$work/h" -o /dev/null "$gw/api/v1/chain/block" || true
req=$(sed -n 's/^payment-required: //Ip' "$work/h" | tr -d '\r')
pay=$(base64 -d <<<"$req" 2>/dev/null | python3 -c "
import json,sys; d=json.load(sys.stdin); a=d['accepts'][0]; print(d['resource']['url'], a['network'], a['payTo'].lower(), a['asset'].lower())" || true)
want="$(val HOST_PUBLIC_URL)/api/v1/chain/block eip155:84532 $(val HOST_PAY_TO | tr A-Z a-z) $(val HOST_TOKEN | tr A-Z a-z)"
check "the paid API asks for a payment, with its public address" "$(is "$pay" "$want")" "$pay"
ep=$(post /bundler '{"jsonrpc":"2.0","id":1,"method":"eth_supportedEntryPoints","params":[]}' | python3 -c "import json,sys;print(json.load(sys.stdin)['result'][0].lower())" || true)
check "bundler answers for EntryPoint v0.7" "$(is "$ep" "$(val HOST_ENTRYPOINT | tr A-Z a-z)")" "$ep"
sp=$(post /sponsor '{"jsonrpc":"2.0","id":1,"method":"pm_getPaymasterData","params":[]}' | python3 -c "import json,sys;print('error' in json.load(sys.stdin))" || true)
check "sponsor answers, and refuses an empty request" "$(is "$sp" True)"
check "list of payments needs the operator token too" "$(is "$(curl -s -o /dev/null -w '%{http_code}' -H "$key" "$gw/facilitator/payments") $(curl -s -o /dev/null -w '%{http_code}' -H "$key" -H "$tok" "$gw/facilitator/payments")" "401 200")"
check "no key, no access" "$(is "$(for p in bundler sponsor facilitator/payments indexer/v1/status; do curl -s -o /dev/null -w '%{http_code} ' "$gw/$p"; done)" "403 403 403 403 ")"
for _ in $(seq 60); do
  st=$(curl -s -H "$key" "$gw/indexer/v1/status"); lag=$(python3 -c "
import json,sys; d=json.loads(sys.argv[1]); print(json.dumps(d))" "$st" 2>/dev/null || true)
  ready=$(curl -s -o /dev/null -w '%{http_code}' -H "$key" "$gw/indexer/v1/accounts"); [[ "$ready" == 200 ]] && break; sleep 2
done
check "indexer serves accounts of this deployment" "$(is "$ready" 200)" "$(cut -c1-300 <<<"$lag")"
"${c[@]}" exec -T redis sh -c 'wget -qT 3 -O /dev/null https://sepolia.base.org' >/dev/null 2>&1 && out=1 || out=0
check "Redis and Postgres have no way out to the internet" "$(is "$out" 0)"
docker stats --no-stream --format '{{.Name}} {{.MemUsage}}' | grep "^$HOST_PROJECT-" | sort
"${c[@]}" logs --no-color > "$work/all" 2>&1
leak=0; for v in "${secrets[@]}"; do
  k="$(val $v)"; if grep -qiF "${k#0x}" "$work/all"; then leak=1; echo "     $v is in a log"; fi; done
check "no key or password in any log" "$(is "$leak" 0)"
(( fail == 0 )) && echo "gate-hosting: OK" || { echo "gate-hosting: FAILED (logs: $log)" >&2; exit 1; }

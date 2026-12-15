#!/usr/bin/env bash
# Phase 5a gate on the running lite stack (Anvil 31337 + Postgres + Redis; `make up`): the agent runtime pays
# autonomously within its mandate, through the real x402 facilitator and paid API, with a scripted LLM (no model
# API, no cost). Checks are made against the chain, not only the agent's own report.
#  1) forge script: fresh AgentRail account; the agent's session key may pay the merchant (ADR-036)
#  2) scripts/x402-up.sh: facilitator (:18402) + demo paid API (:18000) as compose services
#  3) the session key goes into an encrypted keystore; a mandate stricter than the on-chain session
#  4) scenarios: autonomous paid task; mandate looser than the chain refused at startup; payment over the
#     mandate refused (nothing signed or moved); a host outside the mandate never contacted; a payment above
#     approval_above approved, and another denied, by an operator over HTTP (API /v1/approvals, ADR-041); with
#     `approval_by: owner`, only the account owner's passkey signature releases it, checked by the API and the agent
#     through the account's ERC-1271 (ADR-042; signed here by the test passkey, scripts/soft_passkey.py)
# Report: e2e-out/phase5-31337.json (real tx hashes from this run).
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
env_file="$root/.env"; [[ -f "$env_file" ]] || env_file="$root/.env.example"
set -a; source "$env_file"; set +a
export PATH="$HOME/.foundry/bin:$HOME/.local/bin:$PATH"
rpc="http://127.0.0.1:${AGENTRAIL_ANVIL_PORT:-18545}"
[[ "$(cast chain-id --rpc-url "$rpc")" == "31337" ]] || { echo "e2e-phase5: not a local Anvil" >&2; exit 1; }
api_host="127.0.0.1:${AGENTRAIL_API_PORT:-18000}"; api="http://$api_host"
merchant="0x00000000000000000000000000000000005e7A5a"
out="$root/packages/contracts/e2e-out"; mkdir -p "$out"
work="$(mktemp -d)"; chmod 700 "$work"
trap 'rm -rf "$work"' EXIT
fail=0; steps="[]"
check() {  # name ok(0|1) detail
  local s="ok"; [[ "$2" == "1" ]] || { s="FAIL"; fail=1; }
  printf '%-44s %-4s %s\n' "$1" "$s" "$3"
  steps=$(python3 -c "import json,sys;d=json.loads(sys.argv[1]);d.append({'name':sys.argv[2],'ok':sys.argv[3]=='1','detail':sys.argv[4]});print(json.dumps(d))" "$steps" "$1" "$2" "$3")
}
usdc_of() { cast call "$PHASE4_USDC" "balanceOf(address)(uint256)" "$1" --rpc-url "$rpc" | awk '{print $1}'; }

echo "== setup: account + agent session (forge script), x402 services"
(cd "$root/packages/contracts" && PHASE4_MERCHANT="$merchant" \
  forge script script/Phase4X402.s.sol --rpc-url "$rpc" --broadcast --slow -q --gas-estimate-multiplier 300)
set -a; source "$out/phase4-env.txt"; set +a
operator_token="$(openssl rand -hex 32)"
X402_ASSET="$PHASE4_USDC" X402_PAY_TO="$merchant" X402_TRANSFER_METHODS=eip3009 X402_OPERATOR_TOKEN="$operator_token" \
  "$root/scripts/x402-up.sh" >/dev/null
curl -sf -o /dev/null "$api/health" || { echo "e2e-phase5: paid API not healthy" >&2; exit 1; }

echo "== keystore + mandate"
export AGENT_KEYSTORE_PASSWORD="phase5-$(openssl rand -hex 16)"
SESSION_KEY="$PHASE4_AGENT_KEY" uv run --quiet agentrail-agent keystore import --out "$work/agent.json" \
  --key-env SESSION_KEY >/dev/null
unset PHASE4_AGENT_KEY
cap=$(cast call "$PHASE4_VALIDATOR" "x402PerPaymentCap(address,address)(uint256)" "$PHASE4_ACCOUNT" "$PHASE4_AGENT" \
  --rpc-url "$rpc" | awk '{print $1}')
now=$(cast block latest --field timestamp --rpc-url "$rpc")
mandate() {  # max_per_payment [approval_above [approval_by]] -> mandate json path
  python3 - "$work/mandate-$1-${2:-none}-${3:-operator}.json" "$1" "${2:-none}" "${3:-operator}" <<PY
import json, sys
approval = None if sys.argv[3] == "none" else int(sys.argv[3])
json.dump({"chain_id": 31337, "account": "$PHASE4_ACCOUNT", "signer": "$PHASE4_AGENT",
           "validator": "$PHASE4_VALIDATOR", "asset": "$PHASE4_USDC", "max_per_payment": int(sys.argv[2]),
           "daily_limit": 10000, "max_payments_per_day": 8, "approval_above": approval, "approval_by": sys.argv[4], "pay_to": ["$merchant"],
           "hosts": ["$api_host"], "expires_at": $now + 86400}, open(sys.argv[1], "w"))
PY
  echo "$work/mandate-$1-${2:-none}-${3:-operator}.json"
}
script() {  # file, then url max_price pairs: one fetch per turn, then a final answer
  local f="$1"; shift
  python3 - "$f" "$@" <<'PY'
import json, sys
f, args = sys.argv[1], sys.argv[2:]
steps = [{"tool_calls": [{"name": "fetch_resource", "input": {"url": u, "max_price": int(p) if p != "null" else None}}]}
         for u, p in zip(args[::2], args[1::2])]
json.dump(steps + [{"text": "done"}], open(f, "w"))
PY
}
agent() {  # mandate script [extra args...] -> JSON result on stdout (exit code kept in $agent_rc)
  agent_rc=0
  local m="$1" s="$2"; shift 2
  uv run --quiet agentrail-agent run --mandate "$m" --keystore "$work/agent.json" --rpc "$rpc" --script "$s" \
    --task "Report the settlement chain's latest block." --budget 5000 "$@" > "$work/out.json" 2> "$work/err.txt" || agent_rc=$?
  cat "$work/out.json"
}
jq_() { python3 -c "import json,sys;d=json.load(open(sys.argv[1]));print(eval(sys.argv[2],{'d':d}))" "$work/out.json" "$1"; }

echo "== scenarios"
m0=$(usdc_of "$merchant"); a0=$(usdc_of "$PHASE4_ACCOUNT")
script "$work/s1.json" "$api/v1/catalog" null "$api/v1/chain/block" 2000
agent "$(mandate 2000)" "$work/s1.json" >/dev/null
tx=$(jq_ "(d['payments'] or [''])[0]")
st=$(cast receipt "$tx" status --rpc-url "$rpc" 2>/dev/null || echo none)
check agent_pays_autonomously "$([[ $agent_rc == 0 && $(jq_ "d['status']") == done && $(jq_ "d['spent']") == 1000 && $st == true ]] && echo 1 || echo 0)" \
  "status $(jq_ "d['status']"), spent $(jq_ "d['spent']"), tx $tx ($st)"
m1=$(usdc_of "$merchant"); a1=$(usdc_of "$PHASE4_ACCOUNT")
check merchant_and_account_moved_exactly "$([[ $((m1 - m0)) == 1000 && $((a0 - a1)) == 1000 ]] && echo 1 || echo 0)" \
  "merchant +$((m1 - m0)), account -$((a0 - a1))"
paid_tx="$tx"

agent "$(mandate $((cap + 1)))" "$work/s1.json" >/dev/null
check looser_mandate_refused_at_startup "$([[ $agent_rc != 0 ]] && grep -q "on-chain cap" "$work/err.txt" && echo 1 || echo 0)" \
  "$(tail -1 "$work/err.txt")"

script "$work/s2.json" "$api/v1/chain/block" null
agent "$(mandate 999)" "$work/s2.json" >/dev/null
m2=$(usdc_of "$merchant")
check over_mandate_payment_refused "$([[ $(jq_ "d['spent']") == 0 && $m2 == "$m1" ]] && echo 1 || echo 0)" \
  "spent $(jq_ "d['spent']"), merchant unchanged ($m2)"

# a listener we control stands in for the foreign host: it records every request that reaches it
python3 -u - "$work/foreign.log" "$work/foreign.port" <<'PY' &
import http.server, sys
log, portfile = sys.argv[1], sys.argv[2]
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        open(log, "a").write(self.path + "\n"); self.send_response(402); self.end_headers()
    def log_message(self, *a): pass
srv = http.server.HTTPServer(("127.0.0.1", 0), H)
open(portfile, "w").write(str(srv.server_address[1])); srv.serve_forever()
PY
listener=$!
for _ in $(seq 50); do [[ -s "$work/foreign.port" ]] && break; sleep 0.1; done
foreign="127.0.0.1:$(cat "$work/foreign.port")"; touch "$work/foreign.log"
script "$work/s3.json" "http://$foreign/pay-me" null "$api/v1/chain/block" 2000
agent "$(mandate 2000)" "$work/s3.json" >/dev/null
hits=$(wc -l < "$work/foreign.log")
curl -s -o /dev/null "http://$foreign/control" || true  # positive control: the listener does record requests
control=$(wc -l < "$work/foreign.log")
kill "$listener"; wait "$listener" 2>/dev/null || true
check host_outside_mandate_never_contacted "$([[ $hits == 0 && $control == 1 && $(jq_ "d['spent']") == 1000 ]] && echo 1 || echo 0)" \
  "foreign host requests from agent: $hits (control curl recorded: $control); allowed paid call settled"

# approvals over HTTP: the agent waits; the operator lists the request on the API and answers it with curl
approvals="$api/v1/approvals"; auth="authorization: Bearer $operator_token"
operator_answer() {  # approved(true|false) -> waits for the pending request, answers it, echoes the HTTP status
  local body="" id="" hash=""
  for _ in $(seq 100); do
    body=$(curl -s -H "$auth" "$approvals")
    id=$(python3 -c "import json,sys;p=json.loads(sys.argv[1])['pending'];print(p[0]['id'] if p else '')" "$body")
    [[ -n "$id" ]] && break; sleep 0.2
  done
  hash=$(python3 -c "import json,sys;print(json.loads(sys.argv[1])['pending'][0]['intentHash'])" "$body")
  python3 -c "import json,sys;p=json.loads(sys.argv[1])['pending'][0];assert p['amount']=='1000' and p['url'].endswith('/v1/chain/block'), p" "$body"
  curl -s -o /dev/null -w '%{http_code}' -H "$auth" -H 'content-type: application/json' \
    -d "{\"approved\": $1, \"intentHash\": \"$hash\"}" "$approvals/$id"
}
unauth=$(curl -s -o /dev/null -w '%{http_code}' "$approvals")
script "$work/s4.json" "$api/v1/chain/block" null
m4=$(usdc_of "$merchant")
agent "$(mandate 2000 500)" "$work/s4.json" --approvals-redis "redis://127.0.0.1:${AGENTRAIL_REDIS_PORT:-16380}/0" \
  --approval-timeout 60 > /dev/null &
waiter=$!
code=$(operator_answer true); wait "$waiter" || true
tx=$(jq_ "(d['payments'] or [''])[0]"); st=$(cast receipt "$tx" status --rpc-url "$rpc" 2>/dev/null || echo none)
m5=$(usdc_of "$merchant")
check operator_approves_over_http "$([[ $unauth == 401 && $code == 200 && $(jq_ "d['spent']") == 1000 && $st == true && $((m5 - m4)) == 1000 ]] && echo 1 || echo 0)" \
  "no token: $unauth; approve: $code; spent $(jq_ "d['spent']"), tx $tx ($st), merchant +$((m5 - m4))"
agent "$(mandate 2000 500)" "$work/s4.json" --approvals-redis "redis://127.0.0.1:${AGENTRAIL_REDIS_PORT:-16380}/0" \
  --approval-timeout 60 > /dev/null &
waiter=$!
code=$(operator_answer false); wait "$waiter" || true
m6=$(usdc_of "$merchant")
check operator_denies_over_http "$([[ $code == 200 && $(jq_ "d['spent']") == 0 && $m6 == "$m5" && $(jq_ "[r['by'] + ':' + r['reason'] for r in d['refusals']]") == "['approval:approval_denied']" ]] && echo 1 || echo 0)" \
  "deny: $code; refused $(jq_ "[r['by'] + ':' + r['reason'] for r in d['refusals']]"), spent $(jq_ "d['spent']"), merchant unchanged ($m6)"

# owner-signed approval (ADR-042): an operator's word no longer suffices; a passkey that is not the owner's is
# refused by the account; the owner's passkey signature releases the payment
owner_validator=$(cast call "$PHASE4_ACCOUNT" "ownerValidator()(address)" --rpc-url "$rpc")
demo_passkey=$(sed -n 's/.*DEMO_PASSKEY = \(0x[0-9a-fA-F]*\);.*/\1/p' "$root/packages/contracts/script/utils/ScriptSigning.sol")
other_passkey=0x0bad0bad0bad0bad0bad0bad0bad0bad0bad0bad0bad0bad0bad0bad0bad0bad
answer() {  # json body -> HTTP status and detail of POST /v1/approvals/<id>
  curl -s -o "$work/answer.json" -w '%{http_code}' -H "$auth" -H 'content-type: application/json' -d "$1" "$approvals/$id"
  echo " $(python3 -c "import json,sys;print(json.load(open(sys.argv[1])).get('detail',''))" "$work/answer.json")"
}
sign() {  # passkey -> owner approval signature for the pending request
  uv run --quiet python -m scripts.soft_passkey approve --key "$1" --validator "$owner_validator" \
    --account "$PHASE4_ACCOUNT" --chain-id 31337 --intent-hash "$hash"
}
m7=$(usdc_of "$merchant")
agent "$(mandate 2000 500 owner)" "$work/s4.json" --approvals-redis "redis://127.0.0.1:${AGENTRAIL_REDIS_PORT:-16380}/0" \
  --approval-timeout 60 > /dev/null &
waiter=$!
id=""; for _ in $(seq 100); do
  body=$(curl -s -H "$auth" "$approvals")
  id=$(python3 -c "import json,sys;p=json.loads(sys.argv[1])['pending'];print(p[0]['id'] if p else '')" "$body")
  [[ -n "$id" ]] && break; sleep 0.2
done
hash=$(python3 -c "import json,sys;print(json.loads(sys.argv[1])['pending'][0]['intentHash'])" "$body")
by=$(python3 -c "import json,sys;print(json.loads(sys.argv[1])['pending'][0]['approvalBy'])" "$body")
unsigned=$(answer "{\"approved\": true, \"intentHash\": \"$hash\"}")
stranger=$(answer "{\"approved\": true, \"intentHash\": \"$hash\", \"signature\": \"$(sign "$other_passkey")\"}")
owner=$(answer "{\"approved\": true, \"intentHash\": \"$hash\", \"signature\": \"$(sign "$demo_passkey")\"}")
wait "$waiter" || true
tx=$(jq_ "(d['payments'] or [''])[0]"); st=$(cast receipt "$tx" status --rpc-url "$rpc" 2>/dev/null || echo none)
m8=$(usdc_of "$merchant")
check owner_passkey_approval_required "$([[ $by == owner && $unsigned == "400 owner_signature_required" && $stranger == "400 invalid_owner_signature" ]] && echo 1 || echo 0)" \
  "request approvalBy $by; unsigned: $unsigned; another passkey: $stranger"
check owner_passkey_approval_pays "$([[ ${owner%% *} == 200 && $(jq_ "d['spent']") == 1000 && $st == true && $((m8 - m7)) == 1000 ]] && echo 1 || echo 0)" \
  "owner passkey: $owner; spent $(jq_ "d['spent']"), tx $tx ($st), merchant +$((m8 - m7))"

python3 - "$out/phase5-31337.json" "$steps" <<PY
import json, sys, datetime
json.dump({"phase": "5a", "chainId": 31337, "date": datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
           "command": "make e2e-agent", "account": "$PHASE4_ACCOUNT", "agent": "$PHASE4_AGENT",
           "merchant": "$merchant", "usdc": "$PHASE4_USDC", "onchainPerPaymentCap": "$cap", "paidTx": "$paid_tx",
           "model": "scripted (no LLM)", "steps": json.loads(sys.argv[2])}, open(sys.argv[1], "w"), indent=2)
PY
echo "report: $out/phase5-31337.json"
[[ "$fail" == "0" ]] || { echo "e2e-phase5: FAILED" >&2; exit 1; }
echo "e2e-phase5: OK (agent paid within its mandate; looser mandate, over-limit payment and foreign host refused; operator approval and denial over HTTP; owner passkey approval)"

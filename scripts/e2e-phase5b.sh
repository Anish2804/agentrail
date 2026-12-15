#!/usr/bin/env bash
# Phase 5b gate on the running lite stack (`make up`): agent-to-agent payment on Anvil with scripted LLMs (no model
# API, no cost). An orchestrator agent hires a research agent over x402; the research agent, selling its work
# behind the paywall (agentrail-agent serve, :18010), pays the demo API for the data. Two AgentRail accounts, two
# session keys, the real facilitator; every check is made against the chain.
#  1) forge script Phase5Agents: ORCHESTRATOR account (may pay only RESEARCH) + RESEARCH account (may pay only
#     the merchant); scripts/x402-up.sh: facilitator + demo API
#  2) the research agent serves POST /v1/task (price 3000, job budget 2000)
#  3) scenarios: orchestrator hires research (both payments settle, balances move exactly); a hire above the
#     orchestrator's max_price is refused; a peer outside the mandate is refused at startup; a payee the local
#     mandate allows but the on-chain session does not is blocked by the chain; reconcile finds nothing unknown
# Report: e2e-out/phase5b-31337.json (real tx hashes from this run).
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
env_file="$root/.env"; [[ -f "$env_file" ]] || env_file="$root/.env.example"
set -a; source "$env_file"; set +a
export PATH="$HOME/.foundry/bin:$HOME/.local/bin:$PATH"
rpc="http://127.0.0.1:${AGENTRAIL_ANVIL_PORT:-18545}"
[[ "$(cast chain-id --rpc-url "$rpc")" == "31337" ]] || { echo "e2e-phase5b: not a local Anvil" >&2; exit 1; }
api_host="127.0.0.1:${AGENTRAIL_API_PORT:-18000}"; api="http://$api_host"
seller_port="${AGENTRAIL_AGENT_PORT:-18010}"; seller_host="127.0.0.1:$seller_port"; seller="http://$seller_host"
facilitator="http://127.0.0.1:${AGENTRAIL_FACILITATOR_PORT:-18402}"
redis_url="redis://127.0.0.1:${AGENTRAIL_REDIS_PORT:-16380}/0"
merchant="0x00000000000000000000000000000000005e7A5a"
price=3000; job_budget=2000; api_price=1000
out="$root/packages/contracts/e2e-out"; mkdir -p "$out"
work="$(mktemp -d)"; chmod 700 "$work"
seller_pid=""
cleanup() { [[ -n "$seller_pid" ]] && { kill "$seller_pid" 2>/dev/null; wait "$seller_pid" 2>/dev/null || true; }; rm -rf "$work"; }
trap cleanup EXIT
fail=0; steps="[]"
check() {  # name ok(0|1) detail
  local s="ok"; [[ "$2" == "1" ]] || { s="FAIL"; fail=1; }
  printf '%-48s %-4s %s\n' "$1" "$s" "$3"
  steps=$(python3 -c "import json,sys;d=json.loads(sys.argv[1]);d.append({'name':sys.argv[2],'ok':sys.argv[3]=='1','detail':sys.argv[4]});print(json.dumps(d))" "$steps" "$1" "$2" "$3")
}
usdc_of() { cast call "$PHASE5_USDC" "balanceOf(address)(uint256)" "$1" --rpc-url "$rpc" | awk '{print $1}'; }
receipt() { cast receipt "$1" status --rpc-url "$rpc" 2>/dev/null || echo none; }
jget() { python3 -c "import json,sys;d=json.load(open(sys.argv[1]));print(eval(sys.argv[2],{'d':d}))" "$1" "$2"; }

echo "== setup: orchestrator + research accounts (forge script), x402 services"
(cd "$root/packages/contracts" && PHASE5_MERCHANT="$merchant" \
  forge script script/Phase5Agents.s.sol --rpc-url "$rpc" --broadcast --slow -q --gas-estimate-multiplier 300)
set -a; source "$out/phase5-env.txt"; set +a
X402_ASSET="$PHASE5_USDC" X402_PAY_TO="$merchant" X402_TRANSFER_METHODS=eip3009 "$root/scripts/x402-up.sh" >/dev/null
curl -sf -o /dev/null "$api/health" || { echo "e2e-phase5b: paid API not healthy" >&2; exit 1; }

echo "== keystores + mandates"
export AGENT_KEYSTORE_PASSWORD="phase5b-$(openssl rand -hex 16)"
SESSION_KEY="$PHASE5_RESEARCH_AGENT_KEY" uv run --quiet agentrail-agent keystore import --out "$work/research.json" \
  --key-env SESSION_KEY >/dev/null
SESSION_KEY="$PHASE5_ORCH_AGENT_KEY" uv run --quiet agentrail-agent keystore import --out "$work/orch.json" \
  --key-env SESSION_KEY >/dev/null
unset PHASE5_RESEARCH_AGENT_KEY PHASE5_ORCH_AGENT_KEY
now=$(cast block latest --field timestamp --rpc-url "$rpc")
mandate() {  # out account signer max_per_payment pay_to host
  python3 - "$@" <<PY
import json, sys
out, account, signer, maxpp, pay_to, host = sys.argv[1:7]
json.dump({"chain_id": 31337, "account": account, "signer": signer, "validator": "$PHASE5_VALIDATOR",
           "asset": "$PHASE5_USDC", "max_per_payment": int(maxpp), "daily_limit": 50000,
           "max_payments_per_day": 16, "approval_above": None, "pay_to": [pay_to], "hosts": [host],
           "expires_at": $now + 86400}, open(out, "w"))
PY
}
mandate "$work/research-mandate.json" "$PHASE5_RESEARCH_ACCOUNT" "$PHASE5_RESEARCH_AGENT" 2000 "$merchant" "$api_host"
mandate "$work/orch-mandate.json" "$PHASE5_ORCH_ACCOUNT" "$PHASE5_ORCH_AGENT" 5000 "$PHASE5_RESEARCH_ACCOUNT" "$seller_host"
# misconfigured on purpose: the local mandate allows the merchant, the on-chain session does not
mandate "$work/orch-loose.json" "$PHASE5_ORCH_ACCOUNT" "$PHASE5_ORCH_AGENT" 5000 "$merchant" "$api_host"
python3 - "$work" "$api" "$seller" "$seller_host" "$api_host" <<'PY'
import json, sys
work, api, seller, seller_host, api_host = sys.argv[1:6]
def steps(name, calls, text="done"):
    json.dump([{"tool_calls": [c]} for c in calls] + [{"text": text}], open(f"{work}/{name}.json", "w"))
steps("research-steps", [{"name": "fetch_resource", "input": {"url": f"{api}/v1/chain/block", "max_price": 2000}}],
      "research: fetched the latest block from the paid API")
hire = lambda p: {"name": "delegate_task", "input": {"agent": "research", "task": "Report the latest block.", "max_price": p}}
steps("orch-hire", [hire(3000)])
steps("orch-hire-cheap", [hire(2999)])
steps("orch-direct", [{"name": "fetch_resource", "input": {"url": f"{api}/v1/chain/block", "max_price": None}}])
json.dump([{"name": "research", "url": f"{seller}/v1/task", "description": "Research agent: fetches paid data"}],
          open(f"{work}/peers.json", "w"))
json.dump([{"name": "research", "url": f"http://{api_host}/v1/task", "description": "not in the mandate"}],
          open(f"{work}/peers-outside.json", "w"))
PY

echo "== research agent sells its work on $seller"
uv run --quiet agentrail-agent serve --mandate "$work/research-mandate.json" --keystore "$work/research.json" \
  --rpc "$rpc" --ledger "$work/research-ledger.json" --script "$work/research-steps.json" \
  --name research --description "Research agent: fetches paid data" --price "$price" --job-budget "$job_budget" \
  --port "$seller_port" --public-url "$seller" --facilitator-url "$facilitator" --redis-url "$redis_url" \
  > "$work/seller.log" 2>&1 &
seller_pid=$!
for _ in $(seq 100); do curl -sf -o /dev/null "$seller/health" && break; sleep 0.2; done
curl -sf -o /dev/null "$seller/health" || { cat "$work/seller.log" >&2; echo "e2e-phase5b: seller did not start" >&2; exit 1; }
card_payto=$(curl -s "$seller/v1/card" | python3 -c "import json,sys;print(json.load(sys.stdin)['payTo'])")

orch() {  # mandate steps peers -> result json in $work/out.json, exit code in $orch_rc
  orch_rc=0
  uv run --quiet agentrail-agent run --profile "${4:-orchestrator}" --mandate "$1" --keystore "$work/orch.json" \
    --rpc "$rpc" --ledger "$work/orch-ledger.json" --script "$2" ${3:+--peers "$3"} --budget 10000 \
    --task "Find out the settlement chain's latest block." > "$work/out.json" 2> "$work/err.txt" || orch_rc=$?
}

echo "== scenarios"
o0=$(usdc_of "$PHASE5_ORCH_ACCOUNT"); r0=$(usdc_of "$PHASE5_RESEARCH_ACCOUNT"); m0=$(usdc_of "$merchant")
orch "$work/orch-mandate.json" "$work/orch-hire.json" "$work/peers.json"
hire_tx=$(jget "$work/out.json" "(d['payments'] or [''])[0]")
research_tx=$(jget "$work/research-ledger.json" "[e['tx'] for e in d if e['status']=='settled'][0]")
check orchestrator_hires_research_agent "$([[ $orch_rc == 0 && $(jget "$work/out.json" "d['spent']") == "$price" && $(receipt "$hire_tx") == true && $card_payto == "$PHASE5_RESEARCH_ACCOUNT" ]] && echo 1 || echo 0)" \
  "spent $(jget "$work/out.json" "d['spent']"), orchestrator->research tx $hire_tx ($(receipt "$hire_tx"))"
check research_agent_pays_the_api "$([[ $(receipt "$research_tx") == true ]] && echo 1 || echo 0)" \
  "research->merchant tx $research_tx ($(receipt "$research_tx"))"
o1=$(usdc_of "$PHASE5_ORCH_ACCOUNT"); r1=$(usdc_of "$PHASE5_RESEARCH_ACCOUNT"); m1=$(usdc_of "$merchant")
check balances_moved_exactly "$([[ $((o0 - o1)) == "$price" && $((r1 - r0)) == $((price - api_price)) && $((m1 - m0)) == "$api_price" ]] && echo 1 || echo 0)" \
  "orchestrator -$((o0 - o1)), research +$((r1 - r0)) (earned $price, spent $api_price), merchant +$((m1 - m0))"

orch "$work/orch-mandate.json" "$work/orch-hire-cheap.json" "$work/peers.json"
o2=$(usdc_of "$PHASE5_ORCH_ACCOUNT"); r2=$(usdc_of "$PHASE5_RESEARCH_ACCOUNT")
check hire_above_max_price_refused "$([[ $(jget "$work/out.json" "d['spent']") == 0 && $o2 == "$o1" && $r2 == "$r1" && $(jget "$work/out.json" "[r['reason'] for r in d['refusals']]") == "['over_requested_price_cap']" ]] && echo 1 || echo 0)" \
  "spent $(jget "$work/out.json" "d['spent']"), refused $(jget "$work/out.json" "[r['reason'] for r in d['refusals']]"), balances unchanged"

orch "$work/orch-mandate.json" "$work/orch-hire.json" "$work/peers-outside.json"
check peer_outside_mandate_refused_at_startup "$([[ $orch_rc != 0 ]] && grep -q "not in the mandate's hosts" "$work/err.txt" && echo 1 || echo 0)" \
  "$(tail -1 "$work/err.txt")"

orch "$work/orch-loose.json" "$work/orch-direct.json" "" research
m3=$(usdc_of "$merchant"); o3=$(usdc_of "$PHASE5_ORCH_ACCOUNT")
by=$(jget "$work/out.json" "[r['by'] + ':' + r['reason'] for r in d['refusals']]")
check payee_outside_onchain_session_blocked "$([[ $(jget "$work/out.json" "d['spent']") == 0 && $m3 == "$m1" && $o3 == "$o2" && $by == *server:* && $by != *mandate:* ]] && echo 1 || echo 0)" \
  "local mandate allowed the merchant; refused by $by (facilitator /verify runs the on-chain 1271 check); balances unchanged"

rec=$(uv run --quiet agentrail-agent reconcile --mandate "$work/orch-mandate.json" --keystore "$work/orch.json" \
  --rpc "$rpc" --ledger "$work/orch-ledger.json")
check reconcile_finds_nothing_unknown "$(python3 -c "import json,sys;d=json.loads(sys.argv[1]);print(1 if d['still_unknown']==0 and d['spent_24h']==$price else 0)" "$rec")" "$rec"

python3 - "$out/phase5b-31337.json" "$steps" <<PY
import json, sys, datetime
json.dump({"phase": "5b", "chainId": 31337, "date": datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
           "command": "make e2e-agents", "orchestratorAccount": "$PHASE5_ORCH_ACCOUNT",
           "researchAccount": "$PHASE5_RESEARCH_ACCOUNT", "merchant": "$merchant", "usdc": "$PHASE5_USDC",
           "price": $price, "jobBudget": $job_budget, "hireTx": "$hire_tx", "researchTx": "$research_tx",
           "model": "scripted (no LLM)", "steps": json.loads(sys.argv[2])}, open(sys.argv[1], "w"), indent=2)
PY
echo "report: $out/phase5b-31337.json"
[[ "$fail" == "0" ]] || { echo "e2e-phase5b: FAILED (seller log: $(tail -3 "$work/seller.log" | tr '\n' ' '))" >&2; exit 1; }
echo "e2e-phase5b: OK (orchestrator paid the research agent, which paid the API; refusals held locally and on-chain)"

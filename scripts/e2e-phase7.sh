#!/usr/bin/env bash
# Phase 7b gate on the local stack (`make up` + `make up-gasless`): a dishonest worker is slashed live and a false
# challenge is penalized, with every service running as its own process and no manual step in a dispute (ADR-048).
#  1) setup: marketplace, honest provider, account + compute session (Phase6Compute), then a second staked provider
#     whose worker runs in CHEAT_MODE, three registered verifiers (M = 2) and a funded challenger bot
#  2) services: two workers, verifiers 1 and 2 (3 stays offline: M-of-N tolerates it), the challenger bot
#  3) the agent buys from the honest provider: audited, left alone, finalized after the window
#  4) the agent buys from the cheater: the output matches the receipt, so the buyer is fooled; the bot re-runs the
#     job, posts its bond, collects two attestations and the provider's collateral is slashed
#  5) a griefer challenges an honest job and tells nobody the input: the worker defends itself, the bond is forfeited
# All checks read the chain. Report: e2e-out/phase7-31337.json (real tx hashes from this run).
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
env_file="$root/.env"; [[ -f "$env_file" ]] || env_file="$root/.env.example"
set -a; source "$env_file"; set +a
export PATH="$HOME/.foundry/bin:$HOME/.local/bin:$PATH"
rpc="http://127.0.0.1:${AGENTRAIL_ANVIL_PORT:-18545}"
bundler="http://127.0.0.1:${AGENTRAIL_BUNDLER_PORT:-14337}"
redis_url="redis://127.0.0.1:${AGENTRAIL_REDIS_PORT:-16380}/0"
honest_url="http://127.0.0.1:18020"; cheat_url="http://127.0.0.1:18021"
v1_url="http://127.0.0.1:18030"; v2_url="http://127.0.0.1:18031"; v3_url="http://127.0.0.1:18032"
bot_url="http://127.0.0.1:18040"
model="agentrail/reference-mlp@1"; price=250000; stake=100000000
[[ "$(cast chain-id --rpc-url "$rpc")" == "31337" ]] || { echo "e2e-phase7: not a local Anvil" >&2; exit 1; }
curl -sf -o /dev/null -X POST -H 'content-type: application/json' \
  -d '{"jsonrpc":"2.0","id":1,"method":"eth_chainId","params":[]}' "$bundler" \
  || { echo "e2e-phase7: bundler not reachable at $bundler (run make up-gasless)" >&2; exit 1; }
out="$root/packages/contracts/e2e-out"; mkdir -p "$out"
work="$(mktemp -d)"; chmod 700 "$work"
pids=()
cleanup() {
  for p in "${pids[@]}"; do kill "$p" 2>/dev/null || true; done
  for p in "${pids[@]}"; do wait "$p" 2>/dev/null || true; done
  rm -rf "$work"
}
trap cleanup EXIT
fail=0; steps="[]"
check() {  # name ok(0|1) detail
  local s="ok"; [[ "$2" == "1" ]] || { s="FAIL"; fail=1; }
  printf '%-44s %-4s %s\n' "$1" "$s" "$3"
  steps=$(python3 -c "import json,sys;d=json.loads(sys.argv[1]);d.append({'name':sys.argv[2],'ok':sys.argv[3]=='1','detail':sys.argv[4]});print(json.dumps(d))" "$steps" "$1" "$2" "$3")
}
abort() { echo "e2e-phase7: $1 (logs: $out/phase7-*.log)" >&2; exit 1; }
view() { cast call "$PHASE6_MARKETPLACE" "$@" --rpc-url "$rpc" | awk '{print $1}'; }
usdc_of() { cast call "$PHASE6_USDC" "balanceOf(address)(uint256)" "$1" --rpc-url "$rpc" | awk '{print $1}'; }
claimable() { view "claimable(address)(uint256)" "$1"; }
send() {  # key to sig args... -> tx hash (fails on revert)
  local key="$1"; shift
  cast send "$@" --private-key "$key" --rpc-url "$rpc" --json \
    | python3 -c "import json,sys;r=json.load(sys.stdin);assert r['status'] in ('0x1',1,True),r;print(r['transactionHash'])"
}
job_field() {  # jobId index -> field of jobOf (0 buyer .. 10 status)
  cast call "$PHASE6_MARKETPLACE" \
    "jobOf(uint256)((address,address,bytes32,bytes32,bytes32,uint128,uint128,uint128,uint48,uint48,uint8))" "$1" \
    --rpc-url "$rpc" | tr -d '()' | tr ',' '\n' | sed -n "$(($2 + 1))p" | awk '{print $1}'
}
active() {
  cast call "$PHASE6_MARKETPLACE" "providerOf(address)((address,bool,uint48,uint64,uint64,uint128,uint128,uint128))" "$1" \
    --rpc-url "$rpc" | tr -d '()' | cut -d, -f2 | tr -d ' '
}
wait_status() {  # jobId status -> 0 once reached (30 s)
  for _ in $(seq 100); do [[ "$(job_field "$1" 10)" == "$2" ]] && return 0; sleep 0.3; done; return 1
}
json_() { python3 -c "import json,sys;d=json.load(open(sys.argv[1]));print(eval(sys.argv[2],{'d':d}))" "$1" "$2"; }
audit() { curl -s "$bot_url/v1/audits/$1" > "$work/audit.json"; json_ "$work/audit.json" "d.get('$2')"; }

echo "== setup: marketplace, providers, verifiers, challenger"
(cd "$root/packages/contracts" && forge script script/Phase6Compute.s.sol --rpc-url "$rpc" --broadcast --slow -q \
  --gas-estimate-multiplier 300)
set -a; source "$out/phase6-env.txt"; set +a
deployer="$ANVIL_DEPLOYER_PRIVATE_KEY"
new_key() { echo "0x$(openssl rand -hex 32)"; }  # throwaway keys, this run only
cheat_key=$(new_key); cheat_signer_key=$(new_key); bot_key=$(new_key); griefer_key=$(new_key)
cheat=$(cast wallet address "$cheat_key"); bot=$(cast wallet address "$bot_key"); griefer=$(cast wallet address "$griefer_key")
v_keys=("$(new_key)" "$(new_key)" "$(new_key)")
for k in "${v_keys[@]}"; do
  send "$deployer" "$PHASE6_MARKETPLACE" "setVerifier(address,bool)" "$(cast wallet address "$k")" true >/dev/null
done
for a in "$cheat" "$bot" "$griefer"; do send "$deployer" "$a" --value 1ether >/dev/null; done
send "$deployer" "$PHASE6_USDC" "mint(address,uint256)" "$cheat" "$stake" >/dev/null
send "$deployer" "$PHASE6_USDC" "mint(address,uint256)" "$bot" 1000000 >/dev/null
send "$deployer" "$PHASE6_USDC" "mint(address,uint256)" "$griefer" 1000000 >/dev/null
send "$cheat_key" "$PHASE6_USDC" "approve(address,uint256)" "$PHASE6_MARKETPLACE" "$stake" >/dev/null
send "$cheat_key" "$PHASE6_MARKETPLACE" "register(address,uint128)" "$(cast wallet address "$cheat_signer_key")" "$stake" >/dev/null

echo "== services"
uv sync --frozen --quiet  # services run from the venv directly: a signal to them must not reach this script
py="$root/.venv/bin/python"
worker() {  # name provider signer-key relayer-key port extra-env...
  local name="$1" provider="$2" signer="$3" relayer="$4" port="$5"; shift 5
  env WORKER_RPC_URL="$rpc" WORKER_CHAIN_ID=31337 WORKER_MARKETPLACE="$PHASE6_MARKETPLACE" WORKER_PROVIDER="$provider" \
    WORKER_SIGNER_KEY="$signer" WORKER_RELAYER_KEY="$relayer" WORKER_REDIS_URL="$redis_url" WORKER_PORT="$port" \
    WORKER_PRICES="{\"$model\": $price}" WORKER_SETTLE_INTERVAL_S=1 \
    WORKER_VERIFIERS="[\"$v1_url\",\"$v2_url\",\"$v3_url\"]" "$@" \
    "$py" -m agentrail_worker.main serve > "$out/phase7-worker-$name.log" 2>&1 &
  pids+=($!)
}
worker honest "$PHASE6_PROVIDER" "$PHASE6_WORKER_SIGNER_KEY" "$PHASE6_PROVIDER_KEY" 18020
worker cheat "$cheat" "$cheat_signer_key" "$cheat_key" 18021 WORKER_CHEAT_MODE=lazy
for i in 0 1; do
  VERIFIER_RPC_URL="$rpc" VERIFIER_CHAIN_ID=31337 VERIFIER_MARKETPLACE="$PHASE6_MARKETPLACE" VERIFIER_KEY="${v_keys[$i]}" \
  VERIFIER_PORT="$((18030 + i))" "$py" -m agentrail_verifier.main verify > "$out/phase7-verifier-$((i + 1)).log" 2>&1 &
  pids+=($!)
done
CHALLENGER_RPC_URL="$rpc" CHALLENGER_CHAIN_ID=31337 CHALLENGER_MARKETPLACE="$PHASE6_MARKETPLACE" CHALLENGER_KEY="$bot_key" \
CHALLENGER_REDIS_URL="$redis_url" CHALLENGER_VERIFIERS="[\"$v1_url\",\"$v2_url\",\"$v3_url\"]" CHALLENGER_MAX_BOND=500000 \
CHALLENGER_INTERVAL_S=0.5 "$py" -m agentrail_verifier.main challenge > "$out/phase7-challenger.log" 2>&1 &
pids+=($!)
for u in "$honest_url" "$cheat_url" "$v1_url" "$v2_url" "$bot_url"; do
  for _ in $(seq 150); do curl -sf -o /dev/null "$u/health" && continue 2; sleep 0.2; done
  tail -n 5 "$out"/phase7-*.log >&2; abort "$u not healthy"
done
unregistered=0
VERIFIER_RPC_URL="$rpc" VERIFIER_CHAIN_ID=31337 VERIFIER_MARKETPLACE="$PHASE6_MARKETPLACE" VERIFIER_KEY="$griefer_key" \
VERIFIER_PORT=18033 timeout 20 "$py" -m agentrail_verifier.main verify > "$work/unreg.txt" 2>&1 || unregistered=$?
check unregistered_verifier_refuses_to_start "$([[ $unregistered == 1 ]] && grep -q 'is not a verifier' "$work/unreg.txt" && echo 1 || echo 0)" \
  "$(tail -1 "$work/unreg.txt")"

export AGENT_KEYSTORE_PASSWORD="phase7-$(openssl rand -hex 16)"
SESSION_KEY="$PHASE6_AGENT_KEY" uv run --quiet agentrail-agent keystore import --out "$work/agent.json" \
  --key-env SESSION_KEY >/dev/null
now=$(cast block latest --field timestamp --rpc-url "$rpc")
cat > "$work/mandate.json" <<JSON
{"chain_id": 31337, "account": "$PHASE6_ACCOUNT", "signer": "$PHASE6_AGENT", "validator": "$PHASE6_VALIDATOR",
 "marketplace": "$PHASE6_MARKETPLACE", "asset": "$PHASE6_USDC",
 "providers": {"honest": {"url": "$honest_url", "address": "$PHASE6_PROVIDER"},
               "cheap": {"url": "$cheat_url", "address": "$cheat"}},
 "models": ["$model"], "max_price_per_job": 1000000, "daily_limit": 5000000, "max_jobs_per_day": 10,
 "expires_at": $((now + 86400)), "auditors": ["$bot_url"]}
JSON
buy() {  # provider input-text -> result in $work/<provider>.json; prints the job id
  printf '%s' "$2" > "$work/input.txt"
  uv run --quiet agentrail-agent compute --mandate "$work/mandate.json" --keystore "$work/agent.json" --rpc "$rpc" \
    --bundler "$bundler" --provider "$1" --model "$model" --input-file "$work/input.txt" --ledger "$work/ledger.json" \
    > "$work/$1.json" 2> "$work/err.txt" || { cat "$work/$1.json" "$work/err.txt" >&2; return 1; }
  json_ "$work/$1.json" "d['jobId']"
}

echo "== an honest job is audited and left alone"
j1=$(buy honest "The package arrived two days early.") || abort "honest purchase failed"
sleep 3
check honest_job_not_challenged "$([[ $(job_field "$j1" 10) == 2 && $(audit "$j1" state) == accepted ]] && echo 1 || echo 0)" \
  "job $j1 status $(job_field "$j1" 10) (Submitted); the bot does not say whether it was sampled"
b64=$(printf 'The package arrived two days early.' | base64 -w0)
unchallenged=$(curl -s -o /dev/null -w '%{http_code}' -X POST -H 'content-type: application/json' \
  -d "{\"jobId\": $j1, \"input\": \"$b64\"}" "$v1_url/v1/attestations")
check verifier_signs_only_challenged_jobs "$([[ $unchallenged == 409 ]] && echo 1 || echo 0)" "HTTP $unchallenged"

echo "== a dishonest worker"
bot0=$(usdc_of "$bot"); refund0=$(claimable "$PHASE6_ACCOUNT")
j2=$(buy cheap "Terrible quality, it broke on day one.") || abort "purchase from the cheater failed"
check buyer_alone_is_fooled "$([[ $(json_ "$work/cheap.json" "d['status']") == done && $(json_ "$work/cheap.json" "d['outputHash']") == "$(job_field "$j2" 4)" ]] && echo 1 || echo 0)" \
  "job $j2: output matches the signed receipt, but the model never ran"
wait_status "$j2" 6 || true
for _ in $(seq 20); do [[ "$(audit "$j2" state)" == slashed ]] && break; sleep 0.3; done
slash_tx=$(audit "$j2" settleTx); challenge_tx=$(audit "$j2" challengeTx)
expected=$(audit "$j2" expectedOutputHash)
check cheater_slashed_without_manual_step "$([[ $(job_field "$j2" 10) == 6 && $(view "slashCount(address)(uint256)" "$cheat") == 1 && $(cast receipt "$slash_tx" status --rpc-url "$rpc") == true ]] && echo 1 || echo 0)" \
  "status $(job_field "$j2" 10) (Slashed), challenge $challenge_tx, verdict $slash_tx"
collateral=$(job_field "$j2" 6); reward=$((collateral / 2))
rerun=$("$py" - "$model" <<'PY'
import asyncio, sys
from agentrail_shared.compute import output_hash
from agentrail_shared.evm import to_hex
from agentrail_worker.models import load_manifest
from agentrail_worker.sandbox import Request, run_sandboxed
m = load_manifest()[sys.argv[1]]
print(to_hex(output_hash(asyncio.run(run_sandboxed(Request(m.name, m.path, b"Terrible quality, it broke on day one."))))))
PY
)
check verdict_matches_independent_rerun "$([[ $expected == "$rerun" && $rerun != "$(job_field "$j2" 4)" ]] && echo 1 || echo 0)" \
  "model output $rerun, receipt $(job_field "$j2" 4)"
refund=$(( $(claimable "$PHASE6_ACCOUNT") - refund0 ))
check buyer_refunded_in_full "$([[ $refund == "$price" ]] && echo 1 || echo 0)" "credit +$refund"
bot_claim=$(claimable "$bot"); send "$bot_key" "$PHASE6_MARKETPLACE" "claim()" >/dev/null
bot1=$(usdc_of "$bot")
check challenger_earns_the_reward "$([[ $bot_claim == $((price + reward)) && $((bot1 - bot0)) == "$reward" ]] && echo 1 || echo 0)" \
  "bond $price back + $reward (half of the $collateral collateral); balance +$((bot1 - bot0))"
q=$(curl -s -o /dev/null -w '%{http_code}' -X POST -H 'content-type: application/json' \
  -d "{\"buyer\": \"$PHASE6_ACCOUNT\", \"model\": \"$model\", \"input\": \"$b64\"}" "$cheat_url/v1/quotes")
check slashed_provider_takes_no_more_jobs "$([[ $(active "$cheat") == false && $q == 503 && $(claimable "$cheat") == 0 ]] && echo 1 || echo 0)" \
  "inactive on-chain, quote HTTP $q, nothing earned"

echo "== a false challenge"
j3=$(buy honest "Average product, does the job.") || abort "third purchase failed"
g0=$(usdc_of "$griefer"); [[ $(view "surplus()(uint256)") == 0 ]] || abort "unowned balance before the challenge"
p0=$(claimable "$PHASE6_PROVIDER"); f0=$(view "feesAccrued()(uint256)")
send "$griefer_key" "$PHASE6_USDC" "approve(address,uint256)" "$PHASE6_MARKETPLACE" "$price" >/dev/null
grief_tx=$(send "$griefer_key" "$PHASE6_MARKETPLACE" "challenge(uint256)" "$j3")
wait_status "$j3" 3 || true
g_loss=$((g0 - $(usdc_of "$griefer"))); fee=$(job_field "$j3" 7); p_gain=$(( $(claimable "$PHASE6_PROVIDER") - p0 )); f_gain=$(( $(view "feesAccrued()(uint256)") - f0 ))
defence_tx=$(curl -s "$honest_url/v1/jobs/$j3" | python3 -c "import json,sys;print(json.load(sys.stdin).get('finalizeTx') or '')")
check false_challenge_defeated "$([[ $(job_field "$j3" 10) == 3 && $(view "slashCount(address)(uint256)" "$PHASE6_PROVIDER") == 0 && $(active "$PHASE6_PROVIDER") == true ]] && echo 1 || echo 0)" \
  "challenge $grief_tx; job $j3 Finalized before its window ended, provider still active"
check griefer_loses_the_bond "$([[ $g_loss == "$price" && $(claimable "$griefer") == 0 && $p_gain == $((price - fee + price / 2)) && $f_gain == $((fee + price / 2)) ]] && echo 1 || echo 0)" \
  "griefer -$g_loss; provider +$p_gain (price - fee + half the bond), protocol +$f_gain; settled by $defence_tx"

echo "== settlement and solvency"
cast rpc evm_increaseTime 301 --rpc-url "$rpc" >/dev/null; cast rpc evm_mine --rpc-url "$rpc" >/dev/null
wait_status "$j1" 3 || true
check honest_job_finalized_after_window "$([[ $(job_field "$j1" 10) == 3 && $(audit "$j1" state) == passed ]] && echo 1 || echo 0)" \
  "job $j1 status $(job_field "$j1" 10) (Finalized); the bot now says: $(audit "$j1" state)"
bal=$(usdc_of "$PHASE6_MARKETPLACE"); owed=$(view "liabilities()(uint256)")
check marketplace_solvent "$([[ $bal == "$owed" ]] && echo 1 || echo 0)" "balance $bal, owed $owed"

python3 - "$out/phase7-31337.json" "$steps" <<PY
import json, sys, datetime
json.dump({"phase": "7b", "chainId": 31337, "date": datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
           "command": "make e2e-disputes", "marketplace": "$PHASE6_MARKETPLACE", "honestProvider": "$PHASE6_PROVIDER",
           "cheatingProvider": "$cheat", "challenger": "$bot", "griefer": "$griefer", "price": $price,
           "slashedJob": "$j2", "challengeTx": "$challenge_tx", "slashTx": "$slash_tx", "falseChallengeTx": "$grief_tx",
           "defenceTx": "$defence_tx", "steps": json.loads(sys.argv[2])}, open(sys.argv[1], "w"), indent=2)
PY
echo "report: $out/phase7-31337.json"
[[ "$fail" == "0" ]] || abort "FAILED"
echo "e2e-phase7: OK (cheating worker slashed live, buyer refunded, false challenge penalized, marketplace solvent)"

#!/usr/bin/env bash
# Phase 6b gate on the local stack (`make up` + `make up-gasless`: Anvil 31337, Redis, canonical EntryPoint v0.7,
# AgentRail bundler): an agent buys an inference job from a staked provider, the job completes and the escrow
# releases. Checks are made against the chain, not only the agent's or the worker's own report.
#  1) forge script Phase6Compute: ComputeMarketplace, staked provider (worker signer key separate from the stake
#     key), fresh AgentRail account whose session may only transfer USDC to the marketplace and call createJob
#  2) the compute worker (agentrail-worker serve, host process): quotes, Redis Streams scheduler, sandboxed ONNX
#  3) the Compute Buyer (agentrail-agent compute): quote -> ONE session UserOp (transfer + createJob) through the
#     bundler -> input -> output verified against the on-chain receipt
#  4) challenge window passes (Anvil time travel) -> the worker's settler finalizes -> the provider claims
#  5) refusals: price above the mandate (nothing sent), mandate looser than the session (startup), a tampered input
#     for the job (worker 422), and an independent re-run of the model reproduces the on-chain outputHash
#  6) the run_inference tool (ADR-046): `agentrail-agent run --profile compute` with a scripted model (no LLM) buys
#     a job through the agent loop (same input -> same on-chain outputHash), and a max_price below the quote is
#     refused by the tool with nothing sent
# Report: e2e-out/phase6-31337.json (real tx hashes from this run).
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
env_file="$root/.env"; [[ -f "$env_file" ]] || env_file="$root/.env.example"
set -a; source "$env_file"; set +a
export PATH="$HOME/.foundry/bin:$HOME/.local/bin:$PATH"
rpc="http://127.0.0.1:${AGENTRAIL_ANVIL_PORT:-18545}"
bundler="http://127.0.0.1:${AGENTRAIL_BUNDLER_PORT:-14337}"
redis_url="redis://127.0.0.1:${AGENTRAIL_REDIS_PORT:-16380}/0"
worker_port="${AGENTRAIL_WORKER_PORT:-18020}"; worker="http://127.0.0.1:$worker_port"
model="agentrail/reference-mlp@1"; price=250000
[[ "$(cast chain-id --rpc-url "$rpc")" == "31337" ]] || { echo "e2e-phase6: not a local Anvil" >&2; exit 1; }
curl -sf -o /dev/null -X POST -H 'content-type: application/json' \
  -d '{"jsonrpc":"2.0","id":1,"method":"eth_chainId","params":[]}' "$bundler" \
  || { echo "e2e-phase6: bundler not reachable at $bundler (run make up-gasless)" >&2; exit 1; }
out="$root/packages/contracts/e2e-out"; mkdir -p "$out"
work="$(mktemp -d)"; chmod 700 "$work"
worker_pid=""
cleanup() {
  if [[ -n "$worker_pid" ]]; then kill "$worker_pid" 2>/dev/null || true; wait "$worker_pid" 2>/dev/null || true; fi
  rm -rf "$work"
}
trap cleanup EXIT
fail=0; steps="[]"
check() {  # name ok(0|1) detail
  local s="ok"; [[ "$2" == "1" ]] || { s="FAIL"; fail=1; }
  printf '%-44s %-4s %s\n' "$1" "$s" "$3"
  steps=$(python3 -c "import json,sys;d=json.loads(sys.argv[1]);d.append({'name':sys.argv[2],'ok':sys.argv[3]=='1','detail':sys.argv[4]});print(json.dumps(d))" "$steps" "$1" "$2" "$3")
}
usdc_of() { cast call "$PHASE6_USDC" "balanceOf(address)(uint256)" "$1" --rpc-url "$rpc" | awk '{print $1}'; }
job_field() {  # jobId index -> field of jobOf (0 buyer .. 10 status)
  cast call "$PHASE6_MARKETPLACE" \
    "jobOf(uint256)((address,address,bytes32,bytes32,bytes32,uint128,uint128,uint128,uint48,uint48,uint8))" "$1" \
    --rpc-url "$rpc" | tr -d '()' | tr ',' '\n' | sed -n "$(($2 + 1))p" | awk '{print $1}'
}
jq_() { python3 -c "import json,sys;d=json.load(open(sys.argv[1]));print(eval(sys.argv[2],{'d':d}))" "$work/out.json" "$1"; }

echo "== setup: marketplace, staked provider, account + compute session (forge script)"
(cd "$root/packages/contracts" && forge script script/Phase6Compute.s.sol --rpc-url "$rpc" --broadcast --slow -q \
  --gas-estimate-multiplier 300)
set -a; source "$out/phase6-env.txt"; set +a

echo "== worker"
uv sync --frozen --quiet  # the worker runs from the venv directly: a signal to it must not reach this script
WORKER_RPC_URL="$rpc" WORKER_CHAIN_ID=31337 WORKER_MARKETPLACE="$PHASE6_MARKETPLACE" WORKER_PROVIDER="$PHASE6_PROVIDER" \
WORKER_SIGNER_KEY="$PHASE6_WORKER_SIGNER_KEY" WORKER_RELAYER_KEY="$PHASE6_PROVIDER_KEY" WORKER_REDIS_URL="$redis_url" \
WORKER_PRICES="{\"$model\": $price}" WORKER_PORT="$worker_port" WORKER_CONSUMERS=2 WORKER_SETTLE_INTERVAL_S=1 \
  "$root/.venv/bin/python" -m agentrail_worker.main serve > "$out/phase6-worker.log" 2>&1 &
worker_pid=$!
for _ in $(seq 100); do curl -sf -o /dev/null "$worker/health" && break; sleep 0.2; done
curl -sf -o /dev/null "$worker/health" || { cat "$out/phase6-worker.log" >&2; echo "e2e-phase6: worker not healthy" >&2; exit 1; }

echo "== keystore + compute mandate"
export AGENT_KEYSTORE_PASSWORD="phase6-$(openssl rand -hex 16)"
SESSION_KEY="$PHASE6_AGENT_KEY" uv run --quiet agentrail-agent keystore import --out "$work/agent.json" \
  --key-env SESSION_KEY >/dev/null
unset PHASE6_AGENT_KEY PHASE6_WORKER_SIGNER_KEY
now=$(cast block latest --field timestamp --rpc-url "$rpc")
mandate() {  # max_price_per_job -> path
  python3 - "$work/mandate-$1.json" "$1" <<PY
import json, sys
json.dump({"chain_id": 31337, "account": "$PHASE6_ACCOUNT", "signer": "$PHASE6_AGENT", "validator": "$PHASE6_VALIDATOR",
           "marketplace": "$PHASE6_MARKETPLACE", "asset": "$PHASE6_USDC",
           "providers": {"reference": {"url": "$worker", "address": "$PHASE6_PROVIDER"}},
           "models": ["$model"], "max_price_per_job": int(sys.argv[2]), "daily_limit": 5000000,
           "max_jobs_per_day": 10, "expires_at": $now + 86400}, open(sys.argv[1], "w"))
PY
  echo "$work/mandate-$1.json"
}
printf 'The package arrived two days early and works perfectly.' > "$work/input.txt"
buy() {  # mandate -> JSON result in $work/out.json (exit code in $buy_rc)
  buy_rc=0
  uv run --quiet agentrail-agent compute --mandate "$1" --keystore "$work/agent.json" --rpc "$rpc" --bundler "$bundler" \
    --provider reference --model "$model" --input-file "$work/input.txt" --ledger "$work/ledger.json" \
    > "$work/out.json" 2> "$work/err.txt" || buy_rc=$?
}

echo "== scenarios"
a0=$(usdc_of "$PHASE6_ACCOUNT"); mk0=$(usdc_of "$PHASE6_MARKETPLACE")
buy "$(mandate 1000000)"
job=$(jq_ "d.get('jobId', '')"); create_tx=$(jq_ "d.get('createTx', '')")
st=$(cast receipt "$create_tx" status --rpc-url "$rpc" 2>/dev/null || echo none)
check agent_buys_job_with_one_session_op "$([[ $buy_rc == 0 && $(jq_ "d['status']") == done && -n $job && $st == true ]] && echo 1 || echo 0)" \
  "status $(jq_ "d['status']"), job $job, userOp $(jq_ "d.get('userOpHash')"), tx $create_tx ($st)"
if [[ -z "$job" ]]; then  # nothing else can be checked without a job
  cat "$work/out.json" "$work/err.txt" >&2; echo "e2e-phase6: FAILED (worker log: $out/phase6-worker.log)" >&2; exit 1
fi
a1=$(usdc_of "$PHASE6_ACCOUNT"); mk1=$(usdc_of "$PHASE6_MARKETPLACE")
check escrow_holds_exact_price "$([[ $((a0 - a1)) == "$price" && $((mk1 - mk0)) == "$price" ]] && echo 1 || echo 0)" \
  "account -$((a0 - a1)), marketplace +$((mk1 - mk0))"
onchain_out=$(job_field "$job" 4); status=$(job_field "$job" 10)
check receipt_on_chain_matches_output "$([[ $status == 2 && $onchain_out == "$(jq_ "d['outputHash']")" ]] && echo 1 || echo 0)" \
  "status $status (Submitted), outputHash $onchain_out, receipt tx $(jq_ "d.get('receiptTx')")"
rerun=$(uv run --quiet python - "$work/input.txt" "$model" <<'PY'
import asyncio, sys
from agentrail_shared.compute import output_hash
from agentrail_shared.evm import to_hex
from agentrail_worker.models import load_manifest
from agentrail_worker.sandbox import Request, run_sandboxed
m = load_manifest()[sys.argv[2]]
print(to_hex(output_hash(asyncio.run(run_sandboxed(Request(m.name, m.path, open(sys.argv[1], "rb").read()))))))
PY
)
check independent_rerun_reproduces_output "$([[ $rerun == "$onchain_out" ]] && echo 1 || echo 0)" "re-run $rerun"

tampered=$(curl -s -o /dev/null -w '%{http_code}' -X POST -H 'content-type: application/json' \
  -d "{\"jobId\": $job, \"input\": \"$(printf 'something else' | base64)\"}" "$worker/v1/jobs")
check tampered_input_refused_by_worker "$([[ $tampered == 422 ]] && echo 1 || echo 0)" "HTTP $tampered"

claim0=$(cast call "$PHASE6_MARKETPLACE" "claimable(address)(uint256)" "$PHASE6_PROVIDER" --rpc-url "$rpc" | awk '{print $1}')
cast rpc evm_increaseTime 301 --rpc-url "$rpc" >/dev/null; cast rpc evm_mine --rpc-url "$rpc" >/dev/null
fin_tx=""
for _ in $(seq 60); do
  fin_tx=$(curl -s "$worker/v1/jobs/$job" | python3 -c "import json,sys;print(json.load(sys.stdin).get('finalizeTx') or '')")
  [[ -n "$fin_tx" ]] && break; sleep 0.5
done
fin_st=$(cast receipt "$fin_tx" status --rpc-url "$rpc" 2>/dev/null || echo none)
claim1=$(cast call "$PHASE6_MARKETPLACE" "claimable(address)(uint256)" "$PHASE6_PROVIDER" --rpc-url "$rpc" | awk '{print $1}')
fee=$(job_field "$job" 7)
check job_finalized_after_challenge_window "$([[ $(job_field "$job" 10) == 3 && $fin_st == true && $((claim1 - claim0)) == $((price - fee)) ]] && echo 1 || echo 0)" \
  "status $(job_field "$job" 10) (Finalized) by the worker's settler, tx $fin_tx ($fin_st); provider credit +$((claim1 - claim0)) (price $price - fee $fee)"
p0=$(usdc_of "$PHASE6_PROVIDER")
claim_tx=$(cast send "$PHASE6_MARKETPLACE" "claim()" --private-key "$PHASE6_PROVIDER_KEY" --rpc-url "$rpc" --json \
  | python3 -c "import json,sys;print(json.load(sys.stdin)['transactionHash'])")
p1=$(usdc_of "$PHASE6_PROVIDER")
check escrow_released_to_provider "$([[ $((p1 - p0)) == "$claim1" ]] && echo 1 || echo 0)" \
  "provider claimed +$((p1 - p0)), tx $claim_tx"

agent_run() {  # max_price(null|n) -> run report in $work/out.json (exit code in $run_rc)
  python3 - "$work/script.json" "$work/input.txt" "$model" "$1" <<'PY'
import json, sys
text = open(sys.argv[2]).read()
mp = None if sys.argv[4] == "null" else int(sys.argv[4])
call = {"name": "run_inference", "input": {"provider": "reference", "model": sys.argv[3], "input": text, "max_price": mp}}
json.dump([{"tool_calls": [call]}, {"text": "classified"}], open(sys.argv[1], "w"))
PY
  run_rc=0
  uv run --quiet agentrail-agent run --profile compute --compute-mandate "$(mandate 1000000)" --bundler "$bundler" \
    --keystore "$work/agent.json" --rpc "$rpc" --compute-ledger "$work/ledger.json" --script "$work/script.json" \
    --task "Classify the review." > "$work/out.json" 2> "$work/err.txt" || run_rc=$?
}
t0=$(usdc_of "$PHASE6_ACCOUNT")
agent_run null
t1=$(usdc_of "$PHASE6_ACCOUNT"); job2=$((job + 1)); tool_tx=$(jq_ "(d.get('payments') or [''])[0]")
tool_st=$(cast receipt "$tool_tx" status --rpc-url "$rpc" 2>/dev/null || echo none)
check agent_loop_buys_job_via_run_inference "$([[ $run_rc == 0 && $(jq_ "d['status']") == done && $(jq_ "d['spent']") == "$price" && $tool_st == true && $((t0 - t1)) == "$price" && $(job_field "$job2" 0) == "$PHASE6_ACCOUNT" && $(job_field "$job2" 4) == "$onchain_out" ]] && echo 1 || echo 0)" \
  "status $(jq_ "d['status']"), spent $(jq_ "d['spent']"), tx $tool_tx ($tool_st), job $job2 outputHash $(job_field "$job2" 4)"
agent_run $((price - 1))
t2=$(usdc_of "$PHASE6_ACCOUNT")
check tool_max_price_refused_nothing_sent "$([[ $(jq_ "d['spent']") == 0 && $(jq_ "d['refusals'][0]['reason']") == over_max_price && $t2 == "$t1" && $(cast call "$PHASE6_MARKETPLACE" "nextJobId()(uint256)" --rpc-url "$rpc") == $((job2 + 1)) ]] && echo 1 || echo 0)" \
  "refusals $(jq_ "d['refusals']"); account unchanged ($t2)"

a2=$(usdc_of "$PHASE6_ACCOUNT")
buy "$(mandate $((price - 1)))"
a3=$(usdc_of "$PHASE6_ACCOUNT")
check over_mandate_price_refused "$([[ $buy_rc == 3 && $(jq_ "d['reason']") == bad_quote && $a3 == "$a2" ]] && echo 1 || echo 0)" \
  "$(jq_ "d['reason']"): $(jq_ "d['detail']"); account unchanged ($a3)"

buy "$(mandate 5000001)"
check looser_mandate_refused_at_startup "$([[ $buy_rc != 0 ]] && grep -q "maxPerTx" "$work/err.txt" && echo 1 || echo 0)" \
  "$(tail -1 "$work/err.txt")"

health=$(curl -s "$worker/health")
check worker_consumers_alive "$(python3 -c "import json,sys;h=json.loads(sys.argv[1]);print(1 if h['ok'] and len(h['consumers'])==2 else 0)" "$health")" "$health"

python3 - "$out/phase6-31337.json" "$steps" <<PY
import json, sys, datetime
json.dump({"phase": "6b", "chainId": 31337, "date": datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
           "command": "make e2e-compute", "marketplace": "$PHASE6_MARKETPLACE", "account": "$PHASE6_ACCOUNT",
           "agent": "$PHASE6_AGENT", "provider": "$PHASE6_PROVIDER", "workerSigner": "$PHASE6_WORKER_SIGNER",
           "model": "$model", "price": $price, "jobId": "$job", "createTx": "$create_tx", "finalizeTx": "$fin_tx",
           "claimTx": "$claim_tx", "steps": json.loads(sys.argv[2])}, open(sys.argv[1], "w"), indent=2)
PY
echo "report: $out/phase6-31337.json"
[[ "$fail" == "0" ]] || { echo "e2e-phase6: FAILED (worker log: $out/phase6-worker.log)" >&2; exit 1; }
echo "e2e-phase6: OK (job bought with one session op, receipt verified, finalized after the window, escrow claimed; run_inference tool; refusals hold)"

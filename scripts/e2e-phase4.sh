#!/usr/bin/env bash
# Phase 4 gate on the running lite stack (Anvil 31337 + Postgres + Redis; `make up`). Driven with curl.
#  1) forge script: fresh AgentRail account; the agent's session key may pay the merchant over x402 (ADR-036).
#  2) alembic upgrade; facilitator (:18402) and demo paid API (:18000) start as local processes.
#  3) scenarios, each checked against the HTTP answer AND the chain / Postgres:
#     402 without payment · paid call settles on-chain · replay refused · wrong amount (signed / claimed) refused ·
#     expired refused · race: one payment sent 16x at once -> exactly one 200 · concurrency: 24 distinct payments
#     at once all settle · facilitator /settle sent 12x at once for one payment -> one tx · SDK createX402Fetch
#     pays · permit2 method (EOA, canonical proxy): pays, replay / amount / expiry / no approval refused, race ·
#     totals reconciled:
#     merchant balance delta == Transfer logs == settled rows, 0 duplicate nonces.
# Report: e2e-out/phase4-31337.json (real tx hashes from this run).
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
env_file="$root/.env"; [[ -f "$env_file" ]] || env_file="$root/.env.example"
set -a; source "$env_file"; set +a
export PATH="$HOME/.foundry/bin:$HOME/.local/bin:$PATH"
rpc="http://127.0.0.1:${AGENTRAIL_ANVIL_PORT:-18545}"
[[ "$(cast chain-id --rpc-url "$rpc")" == "31337" ]] || { echo "e2e-phase4: not a local Anvil" >&2; exit 1; }
db_url="postgresql+asyncpg://${POSTGRES_USER:-agentrail}:${POSTGRES_PASSWORD:-agentrail_dev_only}@127.0.0.1:${AGENTRAIL_POSTGRES_PORT:-15433}/${POSTGRES_DB:-agentrail}"
redis_url="redis://127.0.0.1:${AGENTRAIL_REDIS_PORT:-16380}/0"
# Anvil account #4 (public test key; local only): the facilitator's settlement signer.
fac_key="${ANVIL_FACILITATOR_KEY:-0x47e179ec197488593b187f80a00eb0da91f1b9d0b13f8733639f19c30a34926a}"
fac_port=18402; api_port=18000
fac="http://127.0.0.1:$fac_port"; api="http://127.0.0.1:$api_port"
merchant="0x00000000000000000000000000000000004E2C4a"
out="$root/packages/contracts/e2e-out"; mkdir -p "$out"
work="$(mktemp -d)"; pids=()
cleanup() {
  for p in "${pids[@]}"; do pkill -P "$p" 2>/dev/null || true; kill "$p" 2>/dev/null || true; done
  for p in "${pids[@]}"; do wait "$p" 2>/dev/null || true; done
  # uvicorn shuts down gracefully: return only once both ports are free, so a re-run can start at once
  for _ in $(seq 40); do
    curl -s -o /dev/null "$fac/health" || curl -s -o /dev/null "$api/health" || break
    sleep 0.25
  done
  rm -rf "$work"
}
trap cleanup EXIT

for port in $fac_port $api_port; do
  if curl -s -o /dev/null "http://127.0.0.1:$port/health"; then echo "e2e-phase4: port $port is busy" >&2; exit 1; fi
done

echo "== setup: account + agent session (forge script)"
(cd "$root/packages/contracts" && PHASE4_MERCHANT="$merchant" \
  forge script script/Phase4X402.s.sol --rpc-url "$rpc" --broadcast --slow -q --gas-estimate-multiplier 300)
set -a; source "$out/phase4-env.txt"; set +a
export X402_SESSION_KEY="$PHASE4_AGENT_KEY"

echo "== canonical Permit2 + x402ExactPermit2Proxy (vendored code), EOA payers for the permit2 method"
"$root/scripts/anvil-canonical.sh" "$rpc" | grep -i permit2
# Anvil accounts #5 (approves Permit2) and #6 (never approves): public test keys, local only
p2_key=0x8b3a350cf5c34c9194ca85829a2df0ec3153be0318b5e2d3348e872092edffba
p2_noapprove_key=0x92db14e403b83dfe3df233f83dfa3a0d7096f21ca9b0d6d6b8d88b2b4ec1564e
p2_payer=$(cast wallet address "$p2_key"); p2_noapprove=$(cast wallet address "$p2_noapprove_key")
permit2=0x000000000022D473030F116dDEE9F6B43aC78BA3
for a in "$p2_payer" "$p2_noapprove"; do
  cast send "$PHASE4_USDC" "mint(address,uint256)" "$a" 10000000 --private-key "$ANVIL_DEPLOYER_PRIVATE_KEY" \
    --rpc-url "$rpc" >/dev/null
done
cast send "$PHASE4_USDC" "approve(address,uint256)" "$permit2" 10000000 --private-key "$p2_key" --rpc-url "$rpc" >/dev/null

echo "== migrate + start facilitator and API"
(cd "$root" && DATABASE_URL="$db_url" uv run --frozen alembic -c infra/migrations/alembic.ini upgrade head >/dev/null)
FACILITATOR_RPC_URL="$rpc" FACILITATOR_CHAIN_ID=31337 FACILITATOR_PRIVATE_KEY="$fac_key" \
FACILITATOR_DATABASE_URL="$db_url" FACILITATOR_REDIS_URL="$redis_url" FACILITATOR_PORT=$fac_port \
FACILITATOR_ASSETS="[{\"address\":\"$PHASE4_USDC\",\"name\":\"USDC\",\"version\":\"2\"}]" \
  uv run --frozen python -m agentrail_facilitator.main > "$out/phase4-facilitator.log" 2>&1 & pids+=($!)
API_FACILITATOR_URL="$fac" API_RPC_URL="$rpc" API_CHAIN_ID=31337 API_ASSET="$PHASE4_USDC" API_PAY_TO="$merchant" \
API_REDIS_URL="$redis_url" API_PORT=$api_port API_PUBLIC_BASE_URL="$api" API_TRANSFER_METHODS=eip3009,permit2 \
  uv run --frozen python -m agentrail_api.main > "$out/phase4-api.log" 2>&1 & pids+=($!)
for url in "$fac/health" "$api/health"; do
  for _ in $(seq 60); do curl -sf -o /dev/null "$url" && break; sleep 0.5; done
  curl -sf -o /dev/null "$url" || { echo "e2e-phase4: $url not healthy; logs in $out" >&2; exit 1; }
done

usdc_of() { cast call "$PHASE4_USDC" "balanceOf(address)(uint256)" "$1" --rpc-url "$rpc" | awk '{print $1}'; }
x402() { (cd "$root" && uv run --frozen python -m agentrail_shared.x402.cli "$@"); }
# curl a URL; prints "<status> <PAYMENT-REQUIRED or PAYMENT-RESPONSE header value>"
call() {
  local url=$1; shift
  curl -s -o /dev/null -D "$work/h" -w '%{http_code}' "$@" "$url" > "$work/code"
  printf '%s %s\n' "$(cat "$work/code")" \
    "$(grep -i -E '^payment-(required|response):' "$work/h" | head -1 | cut -d' ' -f2 | tr -d '\r')"
}
field() { x402 decode "$1" | python3 -c "import json,sys;d=json.load(sys.stdin);print(d.get('$2') or '')"; }
pay() { x402 pay --required "$required" --rpc "$rpc" --account "$PHASE4_ACCOUNT" --validator "$PHASE4_VALIDATOR" "$@"; }
pay_p2() { X402_PAYER_KEY="$1" x402 pay --method permit2 --required "$required" --rpc "$rpc" "${@:2}"; }
fail=0; steps=()
check() { # name, ok(0/1), detail
  local mark="ok"; [[ "$2" == "1" ]] || { mark="FAIL"; fail=1; }
  printf '%-44s %-4s %s\n' "$1" "$mark" "$3"
  steps+=("{\"step\":\"$1\",\"ok\":$([[ $2 == 1 ]] && echo true || echo false),\"detail\":\"$3\"}")
}
# wait only for this step's curls (a bare `wait` would also wait for the facilitator and API processes)
jobs_=()
wait_jobs() { local p; for p in "${jobs_[@]}"; do wait "$p" || true; done; jobs_=(); }
url="$api/v1/chain/block"
m0=$(usdc_of "$merchant")

# 1. no payment -> 402 with requirements
read -r code required < <(call "$url")
check "no_payment_402" "$([[ $code == 402 && -n $required ]] && echo 1 || echo 0)" "HTTP $code"
price=$(x402 decode "$required" | python3 -c "import json,sys;print(json.load(sys.stdin)['accepts'][0]['amount'])")

# 2. paid call -> 200 + settled on-chain
sig=$(pay --slot 0)
read -r code resp < <(call "$url" -H "PAYMENT-SIGNATURE: $sig")
tx=$(field "$resp" transaction); ok=$(field "$resp" success)
status=$(cast receipt "$tx" status --rpc-url "$rpc" 2>/dev/null || echo none)
check "paid_call_settles" "$([[ $code == 200 && $ok == True && ( $status == 1* || $status == true ) ]] && echo 1 || echo 0)" "HTTP $code tx $tx"
paid_tx=$tx

# 3. replay of the same payment -> refused, no second transfer
read -r code _ < <(call "$url" -H "PAYMENT-SIGNATURE: $sig")
check "replay_refused" "$([[ $code == 402 ]] && echo 1 || echo 0)" "HTTP $code"

# 4. wrong amount: signed for less than the price (accepted unchanged) / accepted claims less
read -r code r1 < <(call "$url" -H "PAYMENT-SIGNATURE: $(pay --slot 1 --sign-amount $((price - 1)))")
reason1=$(field "$r1" error)
read -r code2 r2 < <(call "$url" -H "PAYMENT-SIGNATURE: $(pay --slot 1 --accepted-amount $((price - 1)))")
reason2=$(field "$r2" error)
check "wrong_amount_signed_refused" "$([[ $code == 402 ]] && echo 1 || echo 0)" "HTTP $code $reason1"
check "wrong_amount_claimed_refused" "$([[ $code2 == 402 ]] && echo 1 || echo 0)" "HTTP $code2 $reason2"

# 5. expired authorization -> refused
read -r code r3 < <(call "$url" -H "PAYMENT-SIGNATURE: $(pay --slot 1 --expired)")
check "expired_refused" "$([[ $code == 402 ]] && echo 1 || echo 0)" "HTTP $code $(field "$r3" error)"

# 6. race: one fresh payment sent 16 times at once -> exactly one 200
sig=$(pay --slot 2)
for i in $(seq 16); do
  curl -s -o /dev/null -w '%{http_code}\n' -H "PAYMENT-SIGNATURE: $sig" "$url" > "$work/race.$i" & jobs_+=($!)
done; wait_jobs
wins=$(cat "$work"/race.* | grep -c '^200$' || true)
check "race_16x_same_payment_one_200" "$([[ $wins == 1 ]] && echo 1 || echo 0)" "200s: $wins of 16"

# 7. concurrency: 24 distinct payments at once (slots 10..33) -> all 200
for s in $(seq 10 33); do pay --slot "$s" > "$work/sig.$s"; done
for s in $(seq 10 33); do
  curl -s -o /dev/null -w '%{http_code}\n' -H "PAYMENT-SIGNATURE: $(cat "$work/sig.$s")" "$url" > "$work/conc.$s" & jobs_+=($!)
done; wait_jobs
oks=$(cat "$work"/conc.* | grep -c '^200$' || true)
check "concurrent_24_distinct_all_200" "$([[ $oks == 24 ]] && echo 1 || echo 0)" "200s: $oks of 24"

# 8. facilitator /settle for one payment sent 12 times at once -> one transaction, same answer everywhere
fsig=$(pay --slot 40)
python3 - "$fsig" "$url" > "$work/freq.json" <<'PY'
import base64, json, sys
p = json.loads(base64.b64decode(sys.argv[1]))
print(json.dumps({"x402Version": 2, "paymentPayload": p, "paymentRequirements": p["accepted"]}))
PY
for i in $(seq 12); do
  curl -s -X POST -H 'content-type: application/json' --data @"$work/freq.json" "$fac/settle" > "$work/fs.$i" & jobs_+=($!)
done; wait_jobs
ftx=$(cat "$work"/fs.* | python3 -c "
import json,sys
rs=[json.loads(l) for l in sys.stdin.read().replace('}{','}\n{').splitlines() if l.strip()]
txs={r.get('transaction') for r in rs}; ok=all(r.get('success') for r in rs)
print(txs.pop() if len(txs)==1 and ok and len(rs)==12 else 'MISMATCH:'+repr(txs))")
check "facilitator_settle_12x_one_tx" "$([[ $ftx == 0x* ]] && echo 1 || echo 0)" "tx $ftx"

# 8b. the TypeScript SDK pays the same API (createX402Fetch picks a free slot itself)
(cd "$root" && pnpm -s --filter @agentrail/sdk build >/dev/null)
sdk=$(cd "$root/packages/sdk" && X402_URL="$url" X402_RPC="$rpc" X402_ACCOUNT="$PHASE4_ACCOUNT" \
  X402_VALIDATOR="$PHASE4_VALIDATOR" X402_ASSET="$PHASE4_USDC" X402_MAX_SLOTS="$PHASE4_MAX_TX_PER_DAY" \
  node examples/x402-pay.mjs)
sdk_tx=$(python3 -c "import json,sys;d=json.loads(sys.argv[1]);print(d['transaction'] if d['status']==200 and d['success'] else 'FAIL')" "$sdk")
check "sdk_createX402Fetch_pays" "$([[ $sdk_tx == 0x* ]] && echo 1 || echo 0)" "tx $sdk_tx"

# 8c. permit2 method: EOA payer -> Permit2 -> canonical x402ExactPermit2Proxy (vendored code on Anvil)
p2_offered=$(x402 decode "$required" | python3 -c "
import json,sys;print(any((r.get('extra') or {}).get('assetTransferMethod')=='permit2' for r in json.load(sys.stdin)['accepts']))")
check "permit2_offered_in_402" "$([[ $p2_offered == True ]] && echo 1 || echo 0)" "accepts has permit2: $p2_offered"
p2_before=$(usdc_of "$p2_payer")
sig=$(pay_p2 "$p2_key")
read -r code resp < <(call "$url" -H "PAYMENT-SIGNATURE: $sig")
p2_tx=$(field "$resp" transaction)
to=$(cast tx "$p2_tx" to --rpc-url "$rpc" 2>/dev/null || echo none)
status=$(cast receipt "$p2_tx" status --rpc-url "$rpc" 2>/dev/null || echo none)
p2_after=$(usdc_of "$p2_payer")
check "permit2_paid_call_settles" \
  "$([[ $code == 200 && ( $status == 1* || $status == true ) && ${to,,} == 0x402085c248eea27d92e8b30b2c58ed07f9e20001 \
       && $((p2_before - p2_after)) == "$price" ]] && echo 1 || echo 0)" "HTTP $code tx $p2_tx via proxy"
read -r code _ < <(call "$url" -H "PAYMENT-SIGNATURE: $sig")
check "permit2_replay_refused" "$([[ $code == 402 ]] && echo 1 || echo 0)" "HTTP $code"
read -r code r4 < <(call "$url" -H "PAYMENT-SIGNATURE: $(pay_p2 "$p2_key" --sign-amount $((price - 1)))")
check "permit2_wrong_amount_refused" "$([[ $code == 402 ]] && echo 1 || echo 0)" "HTTP $code $(field "$r4" error)"
read -r code r5 < <(call "$url" -H "PAYMENT-SIGNATURE: $(pay_p2 "$p2_key" --expired)")
check "permit2_expired_refused" "$([[ $code == 402 ]] && echo 1 || echo 0)" "HTTP $code $(field "$r5" error)"
read -r code r6 < <(call "$url" -H "PAYMENT-SIGNATURE: $(pay_p2 "$p2_noapprove_key")")
check "permit2_without_approval_refused" "$([[ $code == 402 ]] && echo 1 || echo 0)" "HTTP $code $(field "$r6" error)"
sig=$(pay_p2 "$p2_key")
for i in $(seq 8); do
  curl -s -o /dev/null -w '%{http_code}\n' -H "PAYMENT-SIGNATURE: $sig" "$url" > "$work/p2race.$i" & jobs_+=($!)
done; wait_jobs
wins=$(cat "$work"/p2race.* | grep -c '^200$' || true)
check "permit2_race_8x_one_200" "$([[ $wins == 1 ]] && echo 1 || echo 0)" "200s: $wins of 8"
p2_n=2

# 9. totals: chain vs Postgres
sleep 1
m1=$(usdc_of "$merchant")
expected_n=$((1 + 1 + 24 + 1 + 1))
transfers=$(cast logs --from-block 0 --address "$PHASE4_USDC" "Transfer(address indexed from,address indexed to,uint256 value)" \
  "$PHASE4_ACCOUNT" --rpc-url "$rpc" --json 2>/dev/null \
  | python3 -c "import json,sys;d=json.load(sys.stdin);print(len(d) if isinstance(d,list) else -1)" || echo -1)
# settled rows, distinct nonces, rows in any other state, and the methods used, for one payer and this run's token
db_rows() {
  (cd "$root" && DATABASE_URL="$db_url" PAYER="$1" ASSET="$PHASE4_USDC" uv run --frozen python - <<'PY'
import asyncio, os
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
async def main() -> None:
    e = create_async_engine(os.environ["DATABASE_URL"])
    async with e.connect() as c:
        q = ("SELECT status, count(*), count(DISTINCT nonce), string_agg(DISTINCT method, ',') FROM x402_payments"
             " WHERE lower(payer)=lower(:p) AND lower(asset)=lower(:a) GROUP BY status")
        rows = (await c.execute(text(q), {"p": os.environ["PAYER"], "a": os.environ["ASSET"]})).all()
    await e.dispose()
    settled = next((r for r in rows if r[0] == "settled"), ("settled", 0, 0, "-"))
    others = sum(r[1] for r in rows if r[0] != "settled")
    print(settled[1], settled[2], others, settled[3])
asyncio.run(main())
PY
  )
}
db=$(db_rows "$PHASE4_ACCOUNT")
read -r rows_settled distinct_nonces rows_other _ <<<"$db"
delta=$((m1 - m0))
check "merchant_delta_equals_payments" "$([[ $delta == $(((expected_n + p2_n) * price)) ]] && echo 1 || echo 0)" \
  "delta $delta = $((expected_n + p2_n)) x $price"
p2_spent=$((10000000 - $(usdc_of "$p2_payer"))); p2_untouched=$(usdc_of "$p2_noapprove")
check "permit2_payer_charged_exactly_twice" \
  "$([[ $p2_spent == $((p2_n * price)) && $p2_untouched == 10000000 ]] && echo 1 || echo 0)" \
  "spent $p2_spent; unapproved payer balance $p2_untouched"
check "transfer_logs_equal_payments" "$([[ $transfers == "$expected_n" ]] && echo 1 || echo 0)" "logs $transfers"
check "db_settled_rows_no_double_settle" \
  "$([[ $rows_settled == "$expected_n" && $distinct_nonces == "$expected_n" && $rows_other == 0 ]] && echo 1 || echo 0)" \
  "settled $rows_settled, distinct nonces $distinct_nonces, other $rows_other"
read -r p2_rows p2_nonces p2_other p2_methods <<<"$(db_rows "$p2_payer")"
read -r np_rows _ np_other _ <<<"$(db_rows "$p2_noapprove")"
check "db_permit2_rows_no_double_settle" \
  "$([[ $p2_rows == "$p2_n" && $p2_nonces == "$p2_n" && $p2_other == 0 && $p2_methods == permit2 \
       && $np_rows == 0 && $np_other == 0 ]] && echo 1 || echo 0)" \
  "settled $p2_rows ($p2_methods), other $p2_other; unapproved payer rows $np_rows"

{
  printf '{"phase":4,"chainId":31337,"date":"%s","account":"%s","merchant":"%s","usdc":"%s","price":"%s",' \
    "$(date -u +%FT%TZ)" "$PHASE4_ACCOUNT" "$merchant" "$PHASE4_USDC" "$price"
  printf '"paidTx":"%s","facilitatorTx":"%s","sdkTx":"%s","permit2Tx":"%s","steps":[%s]}\n' "$paid_tx" "$ftx" "$sdk_tx" "$p2_tx" \
    "$(IFS=,; echo "${steps[*]}")"
} > "$out/phase4-31337.json"
echo "report: $out/phase4-31337.json"
[[ "$fail" == "0" ]] || { echo "e2e-phase4: FAILED (logs: $out/phase4-{facilitator,api}.log)" >&2; exit 1; }
echo "e2e-phase4: OK (402 flow settled on-chain via eip3009 and permit2; replay, wrong amount, expiry refused; race and concurrency: 0 double settlements)"

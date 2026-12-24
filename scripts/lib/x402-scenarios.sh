# Phase 4 x402 gate scenarios, sourced by scripts/e2e-phase4.sh (Anvil) and scripts/gate-phase4-base-sepolia.sh.
# Each scenario is checked against the HTTP answer AND the chain / Postgres:
#   402 without payment · paid call settles on-chain · replay refused · wrong amount (signed / claimed) refused ·
#   expired refused · race: one payment sent RACE_N times at once -> exactly one 200 · CONC_N distinct payments at
#   once all settle · facilitator /settle sent FSETTLE_N times at once for one payment -> one tx · SDK
#   createX402Fetch pays · permit2 method (EOA, canonical proxy): pays, replay / amount / expiry / no approval
#   refused, race (P2RACE_N) · totals: merchant delta == Transfer logs == settled rows, 0 duplicate nonces.
# Inputs (set by the driver): root work rpc fac api merchant db_url chain_id from_block report gate_command
#   PHASE4_{USDC,ACCOUNT,VALIDATOR,MAX_TX_PER_DAY} X402_SESSION_KEY (exported) p2_key p2_noapprove_key
#   RACE_N CONC_N (<= 30) FSETTLE_N P2RACE_N SETTLE_WAIT_S LOGS_CHUNK. Output: $fail (0 = all checks passed), $report.
p2_payer=$(cast wallet address "$p2_key"); p2_noapprove=$(cast wallet address "$p2_noapprove_key")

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
# A payment was sent and refused for a reason. "402" alone proves nothing: a request without any payment gets it too.
refused() { # name, http code, error
  check "$1" "$([[ $2 == 402 && -n $3 && $3 != "$unpaid_error" ]] && echo 1 || echo 0)" "HTTP $2 $3"
}
# wait only for this step's curls, by pid
jobs_=()
wait_jobs() { local p; for p in "${jobs_[@]}"; do wait "$p" || true; done; jobs_=(); }
url="$api/v1/chain/block"
run_since=$(date -u +%Y-%m-%dT%H:%M:%SZ)  # Postgres checks count only rows created by this run
m0=$(usdc_of "$merchant"); p2_start=$(usdc_of "$p2_payer"); np_start=$(usdc_of "$p2_noapprove")

# 1. no payment -> 402 with requirements
read -r code required < <(call "$url")
check "no_payment_402" "$([[ $code == 402 && -n $required ]] && echo 1 || echo 0)" "HTTP $code"
unpaid_error=$(field "$required" error)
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
refused "wrong_amount_signed_refused" "$code" "$reason1"
refused "wrong_amount_claimed_refused" "$code2" "$reason2"

# 5. expired authorization -> refused
read -r code r3 < <(call "$url" -H "PAYMENT-SIGNATURE: $(pay --slot 1 --expired)")
refused "expired_refused" "$code" "$(field "$r3" error)"

# 6. race: one fresh payment sent RACE_N times at once -> exactly one 200
sig=$(pay --slot 2)
for i in $(seq "$RACE_N"); do
  curl -s -o /dev/null -w '%{http_code}\n' -H "PAYMENT-SIGNATURE: $sig" "$url" > "$work/race.$i" & jobs_+=($!)
done; wait_jobs
wins=$(cat "$work"/race.* | grep -c '^200$' || true)
check "race_${RACE_N}x_same_payment_one_200" "$([[ $wins == 1 ]] && echo 1 || echo 0)" "200s: $wins of $RACE_N"

# 7. concurrency: CONC_N distinct payments at once (slots 10..) -> all 200
conc_last=$((10 + CONC_N - 1))
for s in $(seq 10 "$conc_last"); do pay --slot "$s" > "$work/sig.$s"; done
for s in $(seq 10 "$conc_last"); do
  curl -s -o /dev/null -w '%{http_code}\n' -H "PAYMENT-SIGNATURE: $(cat "$work/sig.$s")" "$url" > "$work/conc.$s" & jobs_+=($!)
done; wait_jobs
oks=$(cat "$work"/conc.* | grep -c '^200$' || true)
check "concurrent_${CONC_N}_distinct_all_200" "$([[ $oks == "$CONC_N" ]] && echo 1 || echo 0)" "200s: $oks of $CONC_N"

# 8. facilitator /settle for one payment sent FSETTLE_N times at once -> one transaction, same answer everywhere
fsig=$(pay --slot 40)
python3 - "$fsig" "$url" > "$work/freq.json" <<'PY'
import base64, json, sys
p = json.loads(base64.b64decode(sys.argv[1]))
print(json.dumps({"x402Version": 2, "paymentPayload": p, "paymentRequirements": p["accepted"]}))
PY
for i in $(seq "$FSETTLE_N"); do
  curl -s -X POST -H 'content-type: application/json' --data @"$work/freq.json" "$fac/settle" > "$work/fs.$i" & jobs_+=($!)
done; wait_jobs
ftx=$(cat "$work"/fs.* | python3 -c "
import json,sys
rs=[json.loads(l) for l in sys.stdin.read().replace('}{','}\n{').splitlines() if l.strip()]
txs={r.get('transaction') for r in rs}; ok=all(r.get('success') for r in rs)
print(txs.pop() if len(txs)==1 and ok and len(rs)==$FSETTLE_N else 'MISMATCH:'+repr(txs))")
check "facilitator_settle_${FSETTLE_N}x_one_tx" "$([[ $ftx == 0x* ]] && echo 1 || echo 0)" "tx $ftx"

# 8b. the TypeScript SDK pays the same API (createX402Fetch picks a free slot itself)
(cd "$root" && pnpm -s --filter @agentrail/sdk build >/dev/null)
sdk=$(cd "$root/packages/sdk" && X402_URL="$url" X402_RPC="$rpc" X402_ACCOUNT="$PHASE4_ACCOUNT" \
  X402_VALIDATOR="$PHASE4_VALIDATOR" X402_ASSET="$PHASE4_USDC" X402_MAX_SLOTS="$PHASE4_MAX_TX_PER_DAY" \
  node examples/x402-pay.mjs)
sdk_tx=$(python3 -c "import json,sys;d=json.loads(sys.argv[1]);print(d['transaction'] if d['status']==200 and d['success'] else 'FAIL')" "$sdk")
check "sdk_createX402Fetch_pays" "$([[ $sdk_tx == 0x* ]] && echo 1 || echo 0)" "tx $sdk_tx"

# 8c. permit2 method: EOA payer -> Permit2 -> canonical x402ExactPermit2Proxy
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
refused "permit2_wrong_amount_refused" "$code" "$(field "$r4" error)"
read -r code r5 < <(call "$url" -H "PAYMENT-SIGNATURE: $(pay_p2 "$p2_key" --expired)")
refused "permit2_expired_refused" "$code" "$(field "$r5" error)"
read -r code r6 < <(call "$url" -H "PAYMENT-SIGNATURE: $(pay_p2 "$p2_noapprove_key")")
refused "permit2_without_approval_refused" "$code" "$(field "$r6" error)"
sig=$(pay_p2 "$p2_key")
for i in $(seq "$P2RACE_N"); do
  curl -s -o /dev/null -w '%{http_code}\n' -H "PAYMENT-SIGNATURE: $sig" "$url" > "$work/p2race.$i" & jobs_+=($!)
done; wait_jobs
wins=$(cat "$work"/p2race.* | grep -c '^200$' || true)
check "permit2_race_${P2RACE_N}x_one_200" "$([[ $wins == 1 ]] && echo 1 || echo 0)" "200s: $wins of $P2RACE_N"
p2_n=2

# 9. totals: chain vs Postgres
sleep "$SETTLE_WAIT_S"
m1=$(usdc_of "$merchant")
expected_n=$((1 + 1 + CONC_N + 1 + 1))
# Transfer logs from the account, queried in LOGS_CHUNK-block windows (public RPCs cap eth_getLogs ranges)
transfers=0; head=$(cast block-number --rpc-url "$rpc"); lo=$from_block
while (( lo <= head )); do
  hi=$((lo + LOGS_CHUNK - 1)); (( hi > head )) && hi=$head
  n=$(cast logs --from-block "$lo" --to-block "$hi" --address "$PHASE4_USDC" \
      "Transfer(address indexed from,address indexed to,uint256 value)" "$PHASE4_ACCOUNT" --rpc-url "$rpc" --json 2>/dev/null \
    | python3 -c "import json,sys;d=json.load(sys.stdin);print(len(d) if isinstance(d,list) else -1)" || echo -1)
  (( n >= 0 )) || { transfers=-1; break; }
  transfers=$((transfers + n)); lo=$((hi + 1))
done
# settled rows, distinct nonces, rows in any other state, and the methods used: one payer, this run's token, this run
db_rows() {
  (cd "$root" && DATABASE_URL="$db_url" PAYER="$1" ASSET="$PHASE4_USDC" SINCE="$run_since" uv run --frozen python - <<'PY'
import asyncio, os
from datetime import datetime
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
async def main() -> None:
    e = create_async_engine(os.environ["DATABASE_URL"])
    async with e.connect() as c:
        q = ("SELECT status, count(*), count(DISTINCT nonce), string_agg(DISTINCT method, ',') FROM x402_payments"
             " WHERE lower(payer)=lower(:p) AND lower(asset)=lower(:a) AND created_at >= :s GROUP BY status")
        since = datetime.fromisoformat(os.environ["SINCE"])
        rows = (await c.execute(text(q), {"p": os.environ["PAYER"], "a": os.environ["ASSET"], "s": since})).all()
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
p2_spent=$((p2_start - $(usdc_of "$p2_payer"))); p2_untouched=$(usdc_of "$p2_noapprove")
check "permit2_payer_charged_exactly_twice" \
  "$([[ $p2_spent == $((p2_n * price)) && $p2_untouched == "$np_start" ]] && echo 1 || echo 0)" \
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
  printf '{"phase":4,"chainId":%s,"date":"%s","command":"%s","account":"%s","validator":"%s","merchant":"%s",' \
    "$chain_id" "$(date -u +%FT%TZ)" "$gate_command" "$PHASE4_ACCOUNT" "$PHASE4_VALIDATOR" "$merchant"
  printf '"usdc":"%s","price":"%s","permit2Payer":"%s",' "$PHASE4_USDC" "$price" "$p2_payer"
  printf '"paidTx":"%s","facilitatorTx":"%s","sdkTx":"%s","permit2Tx":"%s","steps":[%s]}\n' "$paid_tx" "$ftx" "$sdk_tx" "$p2_tx" \
    "$(IFS=,; echo "${steps[*]}")"
} > "$report"
echo "report: $report"

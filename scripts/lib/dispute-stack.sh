# shellcheck shell=bash
# Sourced by the dispute gate (e2e-phase7.sh) and the local demo (demo.sh): a marketplace, an honest provider and one
# whose worker cheats, two of three verifiers and the challenger bot, each as its own process on throwaway keys.
# Needs $root, $rpc, $redis_url, $out, the service URLs, $model, $price, $stake, a `pids` array and the functions `abort`
# and `send`. Log files are $out/$stack_logs-*.log (default phase7).
stack_logs="${stack_logs:-phase7}"
for u in "$honest_url" "$cheat_url" "$v1_url" "$v2_url" "$bot_url"; do
  if curl -sf -o /dev/null --max-time 2 "$u/health"; then abort "$u is already in use (make demo-down?)"; fi
done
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
    "$py" -m agentrail_worker.main serve > "$out/$stack_logs-worker-$name.log" 2>&1 &
  pids+=($!)
}
worker honest "$PHASE6_PROVIDER" "$PHASE6_WORKER_SIGNER_KEY" "$PHASE6_PROVIDER_KEY" 18020
worker cheat "$cheat" "$cheat_signer_key" "$cheat_key" 18021 WORKER_CHEAT_MODE=lazy
for i in 0 1; do
  VERIFIER_RPC_URL="$rpc" VERIFIER_CHAIN_ID=31337 VERIFIER_MARKETPLACE="$PHASE6_MARKETPLACE" VERIFIER_KEY="${v_keys[$i]}" \
  VERIFIER_PORT="$((18030 + i))" "$py" -m agentrail_verifier.main verify > "$out/$stack_logs-verifier-$((i + 1)).log" 2>&1 &
  pids+=($!)
done
CHALLENGER_RPC_URL="$rpc" CHALLENGER_CHAIN_ID=31337 CHALLENGER_MARKETPLACE="$PHASE6_MARKETPLACE" CHALLENGER_KEY="$bot_key" \
CHALLENGER_REDIS_URL="$redis_url" CHALLENGER_VERIFIERS="[\"$v1_url\",\"$v2_url\",\"$v3_url\"]" CHALLENGER_MAX_BOND=500000 \
CHALLENGER_INTERVAL_S=0.5 "$py" -m agentrail_verifier.main challenge > "$out/$stack_logs-challenger.log" 2>&1 &
pids+=($!)
for u in "$honest_url" "$cheat_url" "$v1_url" "$v2_url" "$bot_url"; do
  for _ in $(seq 150); do curl -sf -o /dev/null "$u/health" && continue 2; sleep 0.2; done
  tail -n 5 "$out/$stack_logs"-*.log >&2; abort "$u not healthy"
done

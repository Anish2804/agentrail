#!/usr/bin/env bash
# Phase 2 milestone gate on the running lite stack (Anvil 31337 only).
# 1) forge script: deploys contracts, sets the account up with owner passkey ops, pre-signs every scenario step.
# 2) each step is sent as a real transaction; its outcome is read back from the chain (receipt status,
#    UserOperationEvent.success) and compared with the expectation:
#      success  = tx status 1 (and, for handleOps, the UserOp succeeded)
#      opfailed = tx status 1 but UserOperationEvent.success == false (validated, then refused in execution)
#      rejected = handleOps reverted (validation refused the op; nothing included)
#      reverted = plain call reverted (e.g. ERC-3009 settlement refused by ERC-1271)
#    and, for refused steps, the revert reason in the transaction trace (AA24, WindowLimitExceeded, ...).
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
env_file="$root/.env"; [[ -f "$env_file" ]] || env_file="$root/.env.example"
set -a; source "$env_file"; set +a
rpc="http://127.0.0.1:${AGENTRAIL_ANVIL_PORT:-18545}"
[[ "$(cast chain-id --rpc-url "$rpc")" == "31337" ]] || { echo "e2e-phase2: not a local Anvil" >&2; exit 1; }

cd "$root/packages/contracts"
mkdir -p e2e-out
forge script script/Phase2Guardrails.s.sol --rpc-url "$rpc" --broadcast --slow -q --gas-estimate-multiplier 300
steps="e2e-out/phase2-steps.txt"
declare -A addr
while read -r kind name value _; do [[ "$kind" == "addr" ]] && addr[$name]=$value; done < "$steps"

topic=$(cast keccak "UserOperationEvent(bytes32,address,address,uint256,bool,uint256,uint256)")
usdc_of() { cast call "${addr[usdc]}" "balanceOf(address)(uint256)" "$1" --rpc-url "$rpc" | awk '{print $1}'; }
fail=0
printf '%-40s %-9s %-9s %s\n' STEP EXPECTED OBSERVED 'TX / CHECK'
while read -r kind name to expect reason data; do
  [[ "$kind" == "step" ]] || continue
  out=$(timeout 120 cast send "$to" --data "$data" --private-key "$ANVIL_DEPLOYER_PRIVATE_KEY" --rpc-url "$rpc" \
        --gas-limit 3000000 --json 2>&1 || true)
  # cast send --json prints the mined receipt (also for reverted txs, since the gas limit is fixed).
  tx=$(echo "$out" | python3 -c "import json,sys;print(json.load(sys.stdin)['transactionHash'])" 2>/dev/null || true)
  [[ -n "$tx" ]] || { echo "e2e-phase2: no receipt for $name: $out" >&2; exit 1; }
  receipt=$(timeout 60 cast receipt "$tx" --rpc-url "$rpc" --json)
  observed=$(echo "$receipt" | python3 -c "
import json,sys
r=json.load(sys.stdin); status=int(r['status'],16)
ev=[l for l in r['logs'] if l['topics'] and l['topics'][0]=='$topic']
if status==0: print('rejected' if '$to'.lower()=='${addr[entrypoint]}'.lower() else 'reverted')
elif ev and int(ev[-1]['data'][2+64:2+128],16)==0: print('opfailed')
else: print('success')")
  mark="ok"; [[ "$observed" == "$expect" ]] || { mark="MISMATCH"; fail=1; }
  # The refusal must have the intended cause (not e.g. a bad nonce): check the revert reason in the trace.
  if [[ "$reason" != "-" ]]; then
    trace=$(timeout 180 cast run "$tx" --rpc-url "$rpc" 2>&1 || true)
    if grep -q -- "$reason" <<<"$trace"; then mark="$mark ($reason)"
    else mark="WRONG-REASON (want $reason)"; fail=1; fi
  fi
  printf '%-40s %-9s %-9s %s %s\n' "$name" "$expect" "$observed" "$tx" "$mark"
done < "$steps"

merchant=$(usdc_of "${addr[merchant]}"); stranger=$(usdc_of "${addr[stranger]}")
echo "merchant USDC (base units): $merchant (expected 3500000 = 2.5 session + 1.0 x402)"
echo "stranger USDC (base units): $stranger (expected 0)"
[[ "$merchant" == "3500000" && "$stranger" == "0" ]] || fail=1
paused=$(cast call "${addr[account]}" "isPaused()(bool)" --rpc-url "$rpc")
echo "account paused: $paused"
[[ "$fail" == "0" ]] || { echo "e2e-phase2: FAILED" >&2; exit 1; }
echo "e2e-phase2: OK (authorized payment succeeded; wrong recipient, over per-tx, over daily, after revoke, after pause all refused on-chain)"

#!/usr/bin/env bash
# Phase 1 gate on the running lite stack: broadcast the passkey UserOp script to Anvil, then verify the
# handleOps transaction on-chain (status, gas used, UserOperationEvent success) from its real receipt.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
env_file="$root/.env"; [[ -f "$env_file" ]] || env_file="$root/.env.example"
set -a; source "$env_file"; set +a
rpc="http://127.0.0.1:${AGENTRAIL_ANVIL_PORT:-18545}"

cd "$root/packages/contracts"
# EntryPoint requires the bundle tx to cover the ops' declared gas limits (as a real bundler sizes it), so the
# usage-based estimate gets headroom.
forge script script/LocalPasskeyUserOp.s.sol --rpc-url "$rpc" --broadcast --slow -q --gas-estimate-multiplier 300
run_json="broadcast/LocalPasskeyUserOp.s.sol/31337/run-latest.json"
tx=$(python3 -c "import json;d=json.load(open('$run_json'));print([t['hash'] for t in d['transactions'] if (t.get('function') or '').startswith('handleOps')][-1])")
receipt=$(cast receipt "$tx" --rpc-url "$rpc" --json)
status=$(echo "$receipt" | python3 -c "import json,sys;print(int(json.load(sys.stdin)['status'],16))")
gas=$(echo "$receipt" | python3 -c "import json,sys;print(int(json.load(sys.stdin)['gasUsed'],16))")
topic=$(cast keccak "UserOperationEvent(bytes32,address,address,uint256,bool,uint256,uint256)")
op_ok=$(echo "$receipt" | python3 -c "
import json,sys
r=json.load(sys.stdin)
ev=[l for l in r['logs'] if l['topics'][0]=='$topic']
print(int(ev[0]['data'][2+64:2+128],16) if ev else -1)")
[[ "$status" == "1" ]] || { echo "e2e-phase1: handleOps tx reverted ($tx)" >&2; exit 1; }
[[ "$op_ok" == "1" ]] || { echo "e2e-phase1: UserOperation not successful ($tx)" >&2; exit 1; }
echo "e2e-phase1: OK  handleOps tx $tx  status=1  userOp success=1  gasUsed=$gas (Anvil osaka: P-256 precompile path)"

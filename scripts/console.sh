#!/usr/bin/env bash
# Local console demo (Anvil 31337 only, ADR-043). Needs the lite stack (`make up`).
#   scripts/console.sh up                 fresh demo account + agent session (forge), x402 services with operator
#                                         routes, agent keystore + `approval_by: owner` mandate; writes
#                                         apps/web/.env.local (console server) and infra/console/local.env (agent)
#   scripts/console.sh owner X Y CRED     make the browser passkey (public key x, y, credential id) the account owner
#   scripts/console.sh request            the agent buys the demo API's /v1/chain/block (1000 base units, above its
#                                         approval limit of 500) and waits for the owner (prints the agent's JSON result)
#   scripts/console.sh fund ACCOUNT       20 test USDC for an account of the `make up-gasless` deployment
# Everything here is throwaway local state: Anvil keys, a generated operator token, a generated keystore password.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
env_file="$root/.env"; [[ -f "$env_file" ]] || env_file="$root/.env.example"
set -a; source "$env_file"; set +a
export PATH="$HOME/.foundry/bin:$HOME/.local/bin:$PATH"
rpc="http://127.0.0.1:${AGENTRAIL_ANVIL_PORT:-18545}"
api_host="127.0.0.1:${AGENTRAIL_API_PORT:-18000}"
redis_url="redis://127.0.0.1:${AGENTRAIL_REDIS_PORT:-16380}/0"
merchant="0x00000000000000000000000000000000005e7A5a"
state="$root/infra/console"
local_env="$state/local.env"

die() { echo "console: $*" >&2; exit 1; }
[[ "$(cast chain-id --rpc-url "$rpc" 2>/dev/null)" == "31337" ]] || die "no local Anvil on $rpc (run make up)"

load() { [[ -f "$local_env" ]] || die "run scripts/console.sh up first"; set -a; source "$local_env"; set +a; }

cmd_up() {
  mkdir -p "$state"; chmod 700 "$state"
  # on the `make up-gasless` deployment when it is on this chain: the indexer follows it, so the data pages show the demo
  local dep="$root/packages/contracts/deployments/31337.json" factory="" reuse=false
  [[ ! -f "$dep" ]] || factory=$(python3 -c "import json;print(json.load(open('$dep'))['factory'])")
  if [[ -n "$factory" && "$(cast code "$factory" --rpc-url "$rpc")" != "0x" ]]; then reuse=true; fi
  (cd "$root/packages/contracts" && PHASE4_MERCHANT="$merchant" PHASE4_REUSE="$reuse" \
    forge script script/Phase4X402.s.sol --rpc-url "$rpc" --broadcast --slow -q --gas-estimate-multiplier 300)
  local out="$root/packages/contracts/e2e-out/phase4-env.txt"
  local account usdc validator agent agent_key
  account=$(sed -n 's/^PHASE4_ACCOUNT=//p' "$out"); usdc=$(sed -n 's/^PHASE4_USDC=//p' "$out")
  validator=$(sed -n 's/^PHASE4_VALIDATOR=//p' "$out"); agent=$(sed -n 's/^PHASE4_AGENT=//p' "$out")
  agent_key=$(sed -n 's/^PHASE4_AGENT_KEY=//p' "$out")

  local token password
  token="$(openssl rand -hex 32)"; password="console-$(openssl rand -hex 16)"
  X402_ASSET="$usdc" X402_PAY_TO="$merchant" X402_TRANSFER_METHODS=eip3009 X402_OPERATOR_TOKEN="$token" \
    "$root/scripts/x402-up.sh" >/dev/null
  rm -f "$state/agent.json"
  SESSION_KEY="$agent_key" AGENT_KEYSTORE_PASSWORD="$password" \
    uv run --quiet agentrail-agent keystore import --out "$state/agent.json" --key-env SESSION_KEY >/dev/null

  local now
  now=$(cast block latest --field timestamp --rpc-url "$rpc")
  python3 - "$state/mandate.json" <<PY
import json, sys
json.dump({"chain_id": 31337, "account": "$account", "signer": "$agent", "validator": "$validator",
           "asset": "$usdc", "max_per_payment": 2000, "daily_limit": 10000, "max_payments_per_day": 8,
           "approval_above": 500, "approval_by": "owner", "pay_to": ["$merchant"], "hosts": ["$api_host"],
           "expires_at": $now + 86400}, open(sys.argv[1], "w"))
PY
  umask 077
  cat > "$local_env" <<ENV
CONSOLE_ACCOUNT=$account
CONSOLE_USDC=$usdc
CONSOLE_MERCHANT=$merchant
AGENT_KEYSTORE_PASSWORD=$password
ENV
  cat > "$root/apps/web/.env.local" <<ENV
API_OPERATOR_TOKEN=$token
AGENTRAIL_API_URL=http://$api_host
AGENTRAIL_RPC_URL=$rpc
AGENTRAIL_FACILITATOR_URL=http://127.0.0.1:${AGENTRAIL_FACILITATOR_PORT:-18402}
AGENTRAIL_INDEXER_URL=http://127.0.0.1:${AGENTRAIL_INDEXER_PORT:-18050}
AGENTRAIL_BUNDLER_URL=http://127.0.0.1:${AGENTRAIL_BUNDLER_PORT:-14337}
AGENTRAIL_SPONSOR_URL=http://127.0.0.1:${AGENTRAIL_SPONSOR_PORT:-14338}
AGENTRAIL_DEPLOYMENT=$dep
ENV
  echo "console: demo account $account (owner: the demo passkey; agent $agent, approval_by owner above 500)"
  echo "next:    make console, open http://localhost:13000/owner?account=$account"
}

cmd_owner() {
  [[ $# -eq 3 ]] || die "usage: scripts/console.sh owner X Y CREDENTIAL_ID"
  load
  (cd "$root/packages/contracts" && CONSOLE_ACCOUNT="$CONSOLE_ACCOUNT" CONSOLE_PASSKEY_X="$1" CONSOLE_PASSKEY_Y="$2" \
    CONSOLE_CREDENTIAL_ID="$3" forge script script/ConsoleOwner.s.sol --rpc-url "$rpc" --broadcast --slow -q \
    --gas-estimate-multiplier 1000)  # handleOps needs the op's gas limits up front, far above what it uses (AA95)
  echo "console: $CONSOLE_ACCOUNT is now owned by passkey x=$1"
}

cmd_fund() {
  [[ "${1:-}" =~ ^0x[0-9a-fA-F]{40}$ ]] || die "usage: scripts/console.sh fund ACCOUNT"
  local token
  token=$(python3 -c "import json;print(json.load(open('$root/packages/contracts/deployments/31337.json'))['token'])")
  cast send "$token" "mint(address,uint256)" "$1" 20000000 --rpc-url "$rpc" --private-key "$ANVIL_DEPLOYER_PRIVATE_KEY" >/dev/null
  echo "console: sent 20 test USDC to $1"
}

cmd_request() {
  load
  local work
  work="$(mktemp -d)"; trap 'rm -rf "$work"' RETURN
  python3 - "$work/script.json" "http://$api_host/v1/chain/block" 2000 <<'PY'
import json, sys
json.dump([{"tool_calls": [{"name": "fetch_resource", "input": {"url": sys.argv[2], "max_price": int(sys.argv[3])}}]},
           {"text": "done"}], open(sys.argv[1], "w"))
PY
  uv run --quiet agentrail-agent run --mandate "$state/mandate.json" --keystore "$state/agent.json" --rpc "$rpc" \
    --script "$work/script.json" --task "Report the settlement chain's latest block." --budget 5000 \
    --approvals-redis "$redis_url" --approval-timeout "${CONSOLE_APPROVAL_TIMEOUT:-300}"
}

case "${1:-}" in
  up) shift; cmd_up "$@" ;;
  fund) shift; cmd_fund "$@" ;;
  owner) shift; cmd_owner "$@" ;;
  request) shift; cmd_request "$@" ;;
  *) die "usage: scripts/console.sh up | owner X Y CREDENTIAL_ID | request | fund ACCOUNT" ;;
esac

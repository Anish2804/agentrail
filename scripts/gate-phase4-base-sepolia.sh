#!/usr/bin/env bash
# Phase 4 gate on Base Sepolia (84532), Circle USDC. TESTNET ONLY: the chain id is checked first; mainnet is refused.
# Needs `make up` (local Postgres + Redis hold the facilitator state) and in .env (never committed):
#   BASE_SEPOLIA_RPC_URL, BASE_SEPOLIA_DEPLOYER_PRIVATE_KEY (ETH + >= 0.2 test USDC: funds the account, permit2 payer),
#   BASE_SEPOLIA_BUNDLER_UTILITY_KEY (a little ETH: facilitator settlement signer for the gate),
#   BASE_SEPOLIA_SPONSOR_PRIVATE_KEY (address = merchant), BASE_SEPOLIA_BUNDLER_EXECUTOR_KEY (signs a permit2 payment
#   without approval; sends nothing).
# Steps: deploy the ADR-036 SessionKeyValidator once (recorded as sessionValidatorX402 in deployments/84532.json),
# fresh AgentRail account + agent session (Phase4X402Testnet.s.sol), Permit2 approval from the deployer, facilitator
# + API containers (image agentrail-python:local) for the duration of the gate, then scripts/lib/x402-scenarios.sh
# with smaller bursts (public RPC). Evidence: docs/evidence/phase4-base-sepolia.json (real tx hashes).
# ACCOUNT_SALT=<n> reuses a funded account whose setup op failed. --gas-estimate-multiplier 300: the EntryPoint needs
# more gas than the estimate before it runs an op (AA95 otherwise).
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
[[ -f "$root/.env" ]] || { echo "gate-phase4: .env with Base Sepolia keys required (see .env.example)" >&2; exit 2; }
set -a; source "$root/.env"; set +a
export PATH="$HOME/.foundry/bin:$HOME/.local/bin:$PATH"
for v in BASE_SEPOLIA_RPC_URL BASE_SEPOLIA_DEPLOYER_PRIVATE_KEY BASE_SEPOLIA_BUNDLER_UTILITY_KEY \
         BASE_SEPOLIA_SPONSOR_PRIVATE_KEY BASE_SEPOLIA_BUNDLER_EXECUTOR_KEY; do
  [[ -n "${!v:-}" ]] || { echo "gate-phase4: $v is not set in .env" >&2; exit 2; }
done
rpc="$BASE_SEPOLIA_RPC_URL"
chain=$(cast chain-id --rpc-url "$rpc")
[[ "$chain" == "84532" ]] || { echo "gate-phase4: RPC is chain $chain, not Base Sepolia (84532). Refusing." >&2; exit 1; }

USDC=0x036CbD53842c5426634e7929541eC2318f3dCF7e
PERMIT2=0x000000000022D473030F116dDEE9F6B43aC78BA3
dep="$root/packages/contracts/deployments/84532.json"
j() { python3 -c "import json;print(json.load(open('$dep')).get('$1',''))"; }
# a deployment since Phase 10 has only the current validator
session_validator() { python3 -c "import json;d=json.load(open('$dep'));print(d.get('sessionValidatorX402', d['sessionValidator']))"; }
deployer=$(cast wallet address "$BASE_SEPOLIA_DEPLOYER_PRIVATE_KEY")
signer=$(cast wallet address "$BASE_SEPOLIA_BUNDLER_UTILITY_KEY")
merchant=$(cast wallet address "$BASE_SEPOLIA_SPONSOR_PRIVATE_KEY")
usdc_of() { cast call "$USDC" "balanceOf(address)(uint256)" "$1" --rpc-url "$rpc" | awk '{print $1}'; }
eth_wei() { cast balance "$1" --rpc-url "$rpc"; }
d_eth0=$(eth_wei "$deployer"); s_eth0=$(eth_wei "$signer"); d_usdc0=$(usdc_of "$deployer")
echo "deployer $deployer  ETH $(cast from-wei "$d_eth0")  USDC(base units) $d_usdc0"
echo "signer   $signer  ETH $(cast from-wei "$s_eth0")  (facilitator settlement signer)"
echo "merchant $merchant  USDC(base units) $(usdc_of "$merchant")"
(( d_usdc0 >= 200000 )) || { echo "gate-phase4: deployer needs >= 0.2 test USDC (Circle faucet)" >&2; exit 2; }
(( s_eth0 >= 100000000000000 )) || { echo "gate-phase4: signer needs >= 0.0001 ETH" >&2; exit 2; }

out="$root/packages/contracts/e2e-out"; mkdir -p "$out" "$root/docs/evidence"
work="$(mktemp -d)"
fport=14402; aport=14400
fac="http://127.0.0.1:$fport"; api="http://127.0.0.1:$aport"
cleanup() {
  docker logs agentrail-gate-facilitator > "$out/phase4-84532-facilitator.log" 2>&1 || true
  docker logs agentrail-gate-api > "$out/phase4-84532-api.log" 2>&1 || true
  docker rm -f agentrail-gate-facilitator agentrail-gate-api >/dev/null 2>&1 || true
  rm -rf "$work"
}
trap cleanup EXIT

echo "== setup: ADR-036 SessionKeyValidator (once), fresh account + agent session"
base=$(cast base-fee --rpc-url "$rpc"); priority=1000000
seed="0x$(openssl rand -hex 32)"
(cd "$root/packages/contracts" && \
  DEPLOYER_PRIVATE_KEY="$BASE_SEPOLIA_DEPLOYER_PRIVATE_KEY" FACTORY="$(j factory)" PASSKEY_VALIDATOR="$(j passkeyValidator)" \
  SESSION_VALIDATOR="$(session_validator)" USDC="$USDC" MERCHANT="$merchant" AGENT_SEED="$seed" \
  MAX_FEE_WEI=$((2 * base + priority)) PRIORITY_FEE_WEI=$priority \
  forge script script/Phase4X402Testnet.s.sol --rpc-url "$rpc" --broadcast --slow -q --gas-estimate-multiplier 300)
set -a; source "$out/phase4-84532-env.txt"; set +a
X402_SESSION_KEY=$(cast keccak "$(cast abi-encode "f(string,bytes32)" "agentrail.phase4.agent" "$seed")")
export X402_SESSION_KEY
[[ "$(cast wallet address "$X402_SESSION_KEY")" == "$PHASE4_AGENT" ]] || { echo "gate-phase4: agent key mismatch" >&2; exit 1; }
if [[ "$(session_validator)" != "$PHASE4_VALIDATOR" ]]; then
  python3 - "$dep" "$PHASE4_VALIDATOR" <<'PY'
import json, sys
d = json.load(open(sys.argv[1])); d["sessionValidatorX402"] = sys.argv[2]
json.dump(d, open(sys.argv[1], "w"), indent=2); open(sys.argv[1], "a").write("\n")
PY
  echo "recorded sessionValidatorX402 $PHASE4_VALIDATOR in deployments/84532.json"
fi
echo "account $PHASE4_ACCOUNT  validator $PHASE4_VALIDATOR  agent $PHASE4_AGENT"

echo "== permit2: deployer approves Permit2 for 0.01 USDC (if needed)"
allow=$(cast call "$USDC" "allowance(address,address)(uint256)" "$deployer" "$PERMIT2" --rpc-url "$rpc" | awk '{print $1}')
if (( allow < 5000 )); then
  cast send "$USDC" "approve(address,uint256)" "$PERMIT2" 10000 --private-key "$BASE_SEPOLIA_DEPLOYER_PRIVATE_KEY" \
    --rpc-url "$rpc" >/dev/null
fi

echo "== facilitator + API containers (gate only)"
cd "$root"
compose=(docker compose --profile lite --profile x402)
"${compose[@]}" build -q migrate
"${compose[@]}" run --rm --no-deps migrate >/dev/null
db_in="postgresql+asyncpg://${POSTGRES_USER:-agentrail}:${POSTGRES_PASSWORD:-agentrail_dev_only}@postgres:5432/${POSTGRES_DB:-agentrail}"
docker rm -f agentrail-gate-facilitator agentrail-gate-api >/dev/null 2>&1 || true
FACILITATOR_RPC_URL="$rpc" FACILITATOR_PRIVATE_KEY="$BASE_SEPOLIA_BUNDLER_UTILITY_KEY" \
docker run -d --name agentrail-gate-facilitator --network agentrail_default --memory 256m -p 127.0.0.1:$fport:18402 \
  -e FACILITATOR_RPC_URL -e FACILITATOR_PRIVATE_KEY -e FACILITATOR_CHAIN_ID=84532 \
  -e FACILITATOR_DATABASE_URL="$db_in" -e FACILITATOR_REDIS_URL=redis://redis:6379/0 \
  -e FACILITATOR_HOST=0.0.0.0 -e FACILITATOR_PORT=18402 \
  agentrail-python:local python -m agentrail_facilitator.main >/dev/null
API_RPC_URL="$rpc" \
docker run -d --name agentrail-gate-api --network agentrail_default --memory 192m -p 127.0.0.1:$aport:18000 \
  -e API_RPC_URL -e API_CHAIN_ID=84532 -e API_FACILITATOR_URL=http://agentrail-gate-facilitator:18402 \
  -e API_ASSET="$USDC" -e API_ASSET_NAME=USDC -e API_ASSET_VERSION=2 -e API_PAY_TO="$merchant" \
  -e API_TRANSFER_METHODS=eip3009,permit2 -e API_REDIS_URL=redis://redis:6379/0 \
  -e API_HOST=0.0.0.0 -e API_PORT=18000 -e API_PUBLIC_BASE_URL="$api" \
  agentrail-python:local python -m agentrail_api.main >/dev/null
for u in "$fac/health" "$api/health"; do
  for _ in $(seq 60); do curl -sf -o /dev/null "$u" && break; sleep 1; done
  curl -sf -o /dev/null "$u" || { echo "gate-phase4: $u not healthy (logs in $out)" >&2; exit 1; }
done

db_url="postgresql+asyncpg://${POSTGRES_USER:-agentrail}:${POSTGRES_PASSWORD:-agentrail_dev_only}@127.0.0.1:${AGENTRAIL_POSTGRES_PORT:-15433}/${POSTGRES_DB:-agentrail}"
p2_key="$BASE_SEPOLIA_DEPLOYER_PRIVATE_KEY"; p2_noapprove_key="$BASE_SEPOLIA_BUNDLER_EXECUTOR_KEY"
chain_id=84532; from_block="$PHASE4_SETUP_BLOCK"; gate_command="make gate-phase4"
report="$root/docs/evidence/phase4-base-sepolia.json"
RACE_N=${RACE_N:-8}; CONC_N=${CONC_N:-8}; FSETTLE_N=${FSETTLE_N:-6}; P2RACE_N=${P2RACE_N:-4}; SETTLE_WAIT_S=6; LOGS_CHUNK=200
# shellcheck source=lib/x402-scenarios.sh
source "$root/scripts/lib/x402-scenarios.sh"

d_eth1=$(eth_wei "$deployer"); s_eth1=$(eth_wei "$signer")
# net: the deployer is also refunded as handleOps beneficiary
echo "ETH net change: deployer -$(cast from-wei $((d_eth0 - d_eth1)))  signer -$(cast from-wei $((s_eth0 - s_eth1)))"
[[ "$fail" == "0" ]] || { echo "gate-phase4: FAILED (logs: $out/phase4-84532-{facilitator,api}.log)" >&2; exit 1; }
echo "gate-phase4: OK on Base Sepolia (eip3009 smart account + permit2 EOA settled with Circle USDC; replay, amount, expiry refused; race and concurrency: 0 double settlements)"

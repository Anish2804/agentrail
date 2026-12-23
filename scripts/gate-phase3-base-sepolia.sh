#!/usr/bin/env bash
# Phase 3 gate on Base Sepolia (84532): gasless deploy + session-key UserOps, real hashes recorded in
# docs/evidence/phase3-base-sepolia.json. TESTNET ONLY: every step checks the chain id; mainnet is refused.
#
# Needs in .env (never committed): BASE_SEPOLIA_RPC_URL, BASE_SEPOLIA_DEPLOYER_PRIVATE_KEY (ETH for deploy, deposit and
# stakes + >= 0.2 test USDC from the Circle faucet), BASE_SEPOLIA_SPONSOR_PRIVATE_KEY (no funds),
# BASE_SEPOLIA_BUNDLER_EXECUTOR_KEY (a little ETH for handleOps), BASE_SEPOLIA_BUNDLER_UTILITY_KEY.
# Runs its own Alto (pinned image) and sponsor against the RPC for the duration of the gate, then stops them.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
[[ -f "$root/.env" ]] || { echo "gate-phase3: .env with Base Sepolia keys required (see .env.example)" >&2; exit 2; }
set -a; source "$root/.env"; set +a
export PATH="$HOME/.foundry/bin:$PATH"
for v in BASE_SEPOLIA_RPC_URL BASE_SEPOLIA_DEPLOYER_PRIVATE_KEY BASE_SEPOLIA_SPONSOR_PRIVATE_KEY \
         BASE_SEPOLIA_BUNDLER_EXECUTOR_KEY BASE_SEPOLIA_BUNDLER_UTILITY_KEY; do
  [[ -n "${!v:-}" ]] || { echo "gate-phase3: $v is not set in .env" >&2; exit 2; }
done
rpc="$BASE_SEPOLIA_RPC_URL"
chain=$(cast chain-id --rpc-url "$rpc")
[[ "$chain" == "84532" ]] || { echo "gate-phase3: RPC is chain $chain, not Base Sepolia (84532). Refusing." >&2; exit 1; }

USDC=0x036CbD53842c5426634e7929541eC2318f3dCF7e
deployer=$(cast wallet address "$BASE_SEPOLIA_DEPLOYER_PRIVATE_KEY")
executor=$(cast wallet address "$BASE_SEPOLIA_BUNDLER_EXECUTOR_KEY")
sponsor=$(cast wallet address "$BASE_SEPOLIA_SPONSOR_PRIVATE_KEY")
eth() { cast balance "$1" --rpc-url "$rpc" --ether; }
echo "deployer $deployer  ETH $(eth "$deployer")  USDC(base units) $(cast call $USDC 'balanceOf(address)(uint256)' "$deployer" --rpc-url "$rpc" | awk '{print $1}')"
echo "executor $executor  ETH $(eth "$executor")"
echo "sponsor  $sponsor (signer only, no funds needed)"

# ---- deploy (reused while still on-chain)
dep="$root/packages/contracts/deployments/84532.json"
pm=""; [[ -f "$dep" ]] && pm=$(python3 -c "import json;print(json.load(open('$dep'))['paymaster'])")
if [[ -z "$pm" || "$(cast code "$pm" --rpc-url "$rpc")" == "0x" ]]; then
  echo "gate-phase3: deploying to Base Sepolia"
  (cd "$root/packages/contracts" && \
    DEPLOYER_PRIVATE_KEY="$BASE_SEPOLIA_DEPLOYER_PRIVATE_KEY" SPONSOR_ADDRESS="$sponsor" \
    PAYMASTER_DEPOSIT_WEI="${PAYMASTER_DEPOSIT_WEI:-5000000000000000}" \
    PAYMASTER_STAKE_WEI="${PAYMASTER_STAKE_WEI:-1000000000000000}" \
    FACTORY_STAKE_WEI="${FACTORY_STAKE_WEI:-1000000000000000}" \
    MAX_COST_PER_OP_WEI="${MAX_COST_PER_OP_WEI:-2000000000000000}" \
    forge script script/Deploy.s.sol --rpc-url "$rpc" --broadcast --slow)
fi
j() { python3 -c "import json;print(json.load(open('$dep'))['$1'])"; }
[[ "$(j chainId)" == "84532" ]] || { echo "gate-phase3: deployment file is not for 84532" >&2; exit 1; }

# ---- bundler + sponsor for the duration of the gate
(cd "$root" && pnpm -r --filter @agentrail/sdk --filter @agentrail/bundler build >/dev/null)
mkdir -p "$root/e2e-out"
bport=14347; sport=14348
docker rm -f agentrail-gate-bundler >/dev/null 2>&1 || true
docker run -d --name agentrail-gate-bundler --memory 512m -p 127.0.0.1:$bport:3000 \
  ghcr.io/pimlicolabs/alto:v1.2.8@sha256:f2661042aadefc6a4fc9c5826a14404f574c7ef2de76bdf83fe6a0829137b3c5 \
  --entrypoints=0x0000000071727De22E5E9d8BAf0edAc6f37da032 \
  --executor-private-keys="$BASE_SEPOLIA_BUNDLER_EXECUTOR_KEY" --utility-private-key="$BASE_SEPOLIA_BUNDLER_UTILITY_KEY" \
  --rpc-url="$rpc" --port=3000 --safe-mode=false --min-entity-stake=0 --min-entity-unstake-delay=1 \
  --chain-type=op-stack --block-time=2000 --log-level=info >/dev/null
SPONSOR_RPC_URL="$rpc" SPONSOR_CHAIN_ID=84532 SPONSOR_ENTRYPOINT="$(j entryPoint)" SPONSOR_PAYMASTER="$(j paymaster)" \
SPONSOR_FACTORY="$(j factory)" SPONSOR_SESSION_VALIDATOR="$(j sessionValidator)" SPONSOR_TOKEN="$(j token)" \
SPONSOR_PRIVATE_KEY="$BASE_SEPOLIA_SPONSOR_PRIVATE_KEY" SPONSOR_TOKEN_PER_NATIVE="${SPONSOR_TOKEN_PER_NATIVE:-3000000000}" \
SPONSOR_REDIS_URL="redis://127.0.0.1:${AGENTRAIL_REDIS_PORT:-16380}/0" \
SPONSOR_PORT=$sport SPONSOR_PM_POSTOP_GAS_TOKEN=100000 \
  node "$root/packages/bundler/dist/sponsor/main.js" > "$root/e2e-out/gate-sponsor.log" 2>&1 &
sponsor_pid=$!
cleanup() { kill "$sponsor_pid" 2>/dev/null || true; docker rm -f agentrail-gate-bundler >/dev/null 2>&1 || true; }
trap cleanup EXIT
for _ in $(seq 1 60); do
  curl -sf "http://127.0.0.1:$sport/health" >/dev/null 2>&1 && \
  curl -sf -XPOST -H 'content-type: application/json' --data '{"jsonrpc":"2.0","id":1,"method":"eth_supportedEntryPoints","params":[]}' \
    "http://127.0.0.1:$bport" >/dev/null 2>&1 && break
  sleep 2
done

mkdir -p "$root/docs/evidence"
E2E_RPC_URL="$rpc" E2E_BUNDLER_URL="http://127.0.0.1:$bport" E2E_SPONSOR_URL="http://127.0.0.1:$sport" \
E2E_FUNDER_PRIVATE_KEY="$BASE_SEPOLIA_DEPLOYER_PRIVATE_KEY" E2E_DEPLOYMENT="$dep" \
E2E_REPORT="$root/docs/evidence/phase3-base-sepolia.json" \
  node "$root/packages/bundler/dist/e2e/phase3.js"
echo "gate-phase3: OK. Explorer: https://sepolia.basescan.org/address/$(j paymaster)"

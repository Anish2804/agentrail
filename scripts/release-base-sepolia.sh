#!/usr/bin/env bash
# Deploys all contracts to Base Sepolia (84532 only): Deploy.s.sol, then DeployMarketplace.s.sol, then checks that the
# chain runs this source tree. Without `--broadcast` it only simulates the first step and sends nothing.
# Deposit and stakes are test ETH; they stay withdrawable by the deployer. Keys come from .env.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
[[ -f "$root/.env" ]] || { echo "release: .env with BASE_SEPOLIA_* keys required" >&2; exit 2; }
set -a; source "$root/.env"; set +a
export PATH="$HOME/.foundry/bin:$HOME/.local/bin:$PATH"
rpc="$BASE_SEPOLIA_RPC_URL"
[[ "$(cast chain-id --rpc-url "$rpc")" == "84532" ]] || { echo "release: RPC is not Base Sepolia; refusing" >&2; exit 1; }
broadcast=0; [[ "${1:-}" == "--broadcast" ]] && broadcast=1
export DEPLOYER_PRIVATE_KEY="$BASE_SEPOLIA_DEPLOYER_PRIVATE_KEY"
SPONSOR_ADDRESS="$(cast wallet address "$BASE_SEPOLIA_SPONSOR_PRIVATE_KEY")"; export SPONSOR_ADDRESS
export PAYMASTER_DEPOSIT_WEI="${PAYMASTER_DEPOSIT_WEI:-1000000000000000}" PAYMASTER_STAKE_WEI="${PAYMASTER_STAKE_WEI:-500000000000000}"
export FACTORY_STAKE_WEI="${FACTORY_STAKE_WEI:-500000000000000}" MAX_COST_PER_OP_WEI="${MAX_COST_PER_OP_WEI:-2000000000000000}"
deployer=$(cast wallet address "$DEPLOYER_PRIVATE_KEY"); have=$(cast balance "$deployer" --rpc-url "$rpc")
need=$((PAYMASTER_DEPOSIT_WEI + PAYMASTER_STAKE_WEI + FACTORY_STAKE_WEI + 500000000000000)) # + gas, with a margin
echo "release: deployer $deployer has $(cast from-wei "$have") test ETH, needs $(cast from-wei "$need")"
python3 -c "import sys;sys.exit(int(sys.argv[1]) < int(sys.argv[2]))" "$have" "$need" || { echo "release: not enough test ETH" >&2; exit 2; }
dep="$root/packages/contracts/deployments/84532.json"
cd "$root/packages/contracts"
if [[ $broadcast == 0 ]]; then  # forge writes the file in a simulation too
  keep=$(mktemp); cp "$dep" "$keep"; trap 'cp "$keep" "$dep"; rm -f "$keep"' EXIT
  forge script script/Deploy.s.sol --rpc-url "$rpc" -q
  echo "release: simulation OK, nothing was sent"; exit 0
fi
[[ -z "$(git status --porcelain -- src script lib)" ]] || { echo "release: commit the contracts first" >&2; exit 1; }
forge script script/Deploy.s.sol --rpc-url "$rpc" --broadcast --slow -q
forge script script/DeployMarketplace.s.sol --rpc-url "$rpc" --broadcast --slow -q
[[ -z "$(tail -c1 "$dep")" ]] || echo >> "$dep"
cd "$root" && uv run --quiet python -m scripts.check_deployment --rpc "$rpc" "$dep"

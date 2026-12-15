#!/usr/bin/env bash
# Phase 4 gate on the running lite stack (Anvil 31337 + Postgres + Redis; `make up`). Driven with curl.
#  1) forge script: fresh AgentRail account; the agent's session key may pay the merchant over x402 (ADR-036).
#  2) canonical Permit2 + proxy (vendored code), EOA permit2 payers; scripts/x402-up.sh: migration, facilitator
#     (:18402) and demo paid API (:18000) as compose services.
#  3) scenarios: scripts/lib/x402-scenarios.sh (16x race, 24 concurrent, 12x /settle, 8x permit2 race).
# Report: e2e-out/phase4-31337.json (real tx hashes from this run).
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
env_file="$root/.env"; [[ -f "$env_file" ]] || env_file="$root/.env.example"
set -a; source "$env_file"; set +a
export PATH="$HOME/.foundry/bin:$HOME/.local/bin:$PATH"
rpc="http://127.0.0.1:${AGENTRAIL_ANVIL_PORT:-18545}"
[[ "$(cast chain-id --rpc-url "$rpc")" == "31337" ]] || { echo "e2e-phase4: not a local Anvil" >&2; exit 1; }
db_url="postgresql+asyncpg://${POSTGRES_USER:-agentrail}:${POSTGRES_PASSWORD:-agentrail_dev_only}@127.0.0.1:${AGENTRAIL_POSTGRES_PORT:-15433}/${POSTGRES_DB:-agentrail}"
fac="http://127.0.0.1:${AGENTRAIL_FACILITATOR_PORT:-18402}"; api="http://127.0.0.1:${AGENTRAIL_API_PORT:-18000}"
merchant="0x00000000000000000000000000000000004E2C4a"
out="$root/packages/contracts/e2e-out"; mkdir -p "$out"
work="$(mktemp -d)"
cleanup() {
  (cd "$root" && docker compose logs --no-color --no-log-prefix facilitator > "$out/phase4-facilitator.log" 2>&1 || true
   docker compose logs --no-color --no-log-prefix api > "$out/phase4-api.log" 2>&1 || true)
  rm -rf "$work"
}
trap cleanup EXIT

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
permit2=0x000000000022D473030F116dDEE9F6B43aC78BA3
for k in "$p2_key" "$p2_noapprove_key"; do
  cast send "$PHASE4_USDC" "mint(address,uint256)" "$(cast wallet address "$k")" 10000000 \
    --private-key "$ANVIL_DEPLOYER_PRIVATE_KEY" --rpc-url "$rpc" >/dev/null
done
cast send "$PHASE4_USDC" "approve(address,uint256)" "$permit2" 10000000 --private-key "$p2_key" --rpc-url "$rpc" >/dev/null

echo "== facilitator + API (compose services, profile x402)"
X402_ASSET="$PHASE4_USDC" X402_PAY_TO="$merchant" X402_TRANSFER_METHODS=eip3009,permit2 "$root/scripts/x402-up.sh"
for u in "$fac/health" "$api/health"; do
  curl -sf -o /dev/null "$u" || { echo "e2e-phase4: $u not healthy (docker compose logs facilitator api)" >&2; exit 1; }
done

chain_id=31337; from_block=0; report="$out/phase4-31337.json"; gate_command="make e2e-x402"
RACE_N=16; CONC_N=24; FSETTLE_N=12; P2RACE_N=8; SETTLE_WAIT_S=1; LOGS_CHUNK=1000000
# shellcheck source=lib/x402-scenarios.sh
source "$root/scripts/lib/x402-scenarios.sh"
[[ "$fail" == "0" ]] || { echo "e2e-phase4: FAILED (logs: $out/phase4-{facilitator,api}.log)" >&2; exit 1; }
echo "e2e-phase4: OK (402 flow settled on-chain via eip3009 and permit2; replay, wrong amount, expiry refused; race and concurrency: 0 double settlements)"

#!/usr/bin/env bash
# Phase 3 gate on the local stack (Anvil 31337): `make up` + `make up-gasless` first. Runs the TS driver
# (packages/bundler/src/e2e/phase3.ts) against the AgentRail bundler (Alto on the Base Sepolia gate) and the sponsor
# RPC; report in e2e-out/.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
env_file="$root/.env"; [[ -f "$env_file" ]] || env_file="$root/.env.example"
set -a; source "$env_file"; set +a
rpc="http://127.0.0.1:${AGENTRAIL_ANVIL_PORT:-18545}"
[[ "$(cast chain-id --rpc-url "$rpc")" == "31337" ]] || { echo "e2e-phase3: not a local Anvil" >&2; exit 1; }
(cd "$root" && pnpm -r --filter @agentrail/sdk --filter @agentrail/bundler build >/dev/null)
E2E_RPC_URL="$rpc" \
E2E_BUNDLER_URL="http://127.0.0.1:${AGENTRAIL_BUNDLER_PORT:-14337}" \
E2E_SPONSOR_URL="http://127.0.0.1:${AGENTRAIL_SPONSOR_PORT:-14338}" \
E2E_FUNDER_PRIVATE_KEY="$ANVIL_DEPLOYER_PRIVATE_KEY" \
E2E_DEPLOYMENT="$root/packages/contracts/deployments/31337.json" \
E2E_BUNDLER_CONTAINER=agentrail-bundler \
E2E_REPORT="$root/e2e-out/phase3-31337.json" \
  node "$root/packages/bundler/dist/e2e/phase3.js"

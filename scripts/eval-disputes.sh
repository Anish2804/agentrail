#!/usr/bin/env bash
# Scorecard E3 / E4 on the local stack: a fresh marketplace (Phase6Compute), then dispute_eval.py. JOBS / SEED override.
set -euo pipefail
cd "$(dirname "$0")/.."
env_file=.env; [[ -f "$env_file" ]] || env_file=.env.example
set -a; source "$env_file"; set +a
export PATH="$HOME/.foundry/bin:$HOME/.local/bin:$PATH"
rpc="http://127.0.0.1:${AGENTRAIL_ANVIL_PORT:-18545}"
[[ "$(cast chain-id --rpc-url "$rpc")" == "31337" ]] || { echo "eval-disputes: not a local Anvil" >&2; exit 1; }
mkdir -p e2e-out packages/contracts/e2e-out
(cd packages/contracts && forge script script/Phase6Compute.s.sol --rpc-url "$rpc" --broadcast --slow -q \
  --gas-estimate-multiplier 300)
uv run --frozen python services/compute-verifier/tests/dispute_eval.py --env packages/contracts/e2e-out/phase6-env.txt \
  --rpc "$rpc" --redis "redis://127.0.0.1:${AGENTRAIL_REDIS_PORT:-16380}/0" --jobs "${JOBS:-200}" --seed "${SEED:-1}" \
  --out e2e-out/disputes-eval.json 2> e2e-out/disputes-eval.log || { tail -5 e2e-out/disputes-eval.log >&2; exit 1; }

#!/usr/bin/env bash
# Generate fresh Base Sepolia TESTNET keys into the gitignored .env (never printed). Prints addresses only.
# Idempotent: keys already set in .env are kept. Never put mainnet keys here.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"; env="$root/.env"
export PATH="$HOME/.foundry/bin:$PATH"
[[ -f "$env" ]] || cp "$root/.env.example" "$env"
chmod 600 "$env"
for v in BASE_SEPOLIA_DEPLOYER_PRIVATE_KEY BASE_SEPOLIA_SPONSOR_PRIVATE_KEY \
         BASE_SEPOLIA_BUNDLER_EXECUTOR_KEY BASE_SEPOLIA_BUNDLER_UTILITY_KEY \
         BASE_SEPOLIA_VERIFIER_1_KEY BASE_SEPOLIA_VERIFIER_2_KEY BASE_SEPOLIA_FACILITATOR_KEY \
         BASE_SEPOLIA_PROVIDER_KEY BASE_SEPOLIA_PROVIDER_SIGNER_KEY BASE_SEPOLIA_RELAYER_KEY BASE_SEPOLIA_CHALLENGER_KEY \
         BASE_SEPOLIA_AGENT_KEY; do
  if ! grep -qE "^$v=0x[0-9a-fA-F]{64}$" "$env"; then
    cast wallet new --json | python3 -c "
import json,sys; k=json.load(sys.stdin)['data'][0]['private_key']
open('$env','a').write('$v='+k+'\n')"
  fi
  key=$(grep -E "^$v=" "$env" | tail -1 | cut -d= -f2)
  printf '%-36s %s\n' "$v" "$(cast wallet address "$key")"
done

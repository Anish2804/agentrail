#!/usr/bin/env bash
# Installs EntryPoint v0.7 (and its SenderCreator) at the canonical addresses on the local Anvil, from the vendored
# runtime bytecode in infra/anvil/entrypoint-v0.7.json (provenance inside). Verifies the code hash before and after.
# Idempotent. Local Anvil (31337) only.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
rpc="${1:-http://127.0.0.1:${AGENTRAIL_ANVIL_PORT:-18545}}"
[[ "$(cast chain-id --rpc-url "$rpc")" == "31337" ]] || { echo "anvil-canonical: not a local Anvil" >&2; exit 1; }
python3 - "$root/infra/anvil/entrypoint-v0.7.json" <<'PY' | while read -r name addr hash code; do
import json, sys
for c in json.load(open(sys.argv[1]))["contracts"]:
    print(c["name"].replace(" ", "_"), c["address"], c["codeKeccak"], c["code"])
PY
  [[ "$(cast keccak "$code")" == "$hash" ]] || { echo "anvil-canonical: vendored $name code hash mismatch" >&2; exit 1; }
  if [[ "$(cast keccak "$(cast code "$addr" --rpc-url "$rpc")")" != "$hash" ]]; then
    cast rpc anvil_setCode "$addr" "$code" --rpc-url "$rpc" >/dev/null
  fi
  [[ "$(cast keccak "$(cast code "$addr" --rpc-url "$rpc")")" == "$hash" ]] || { echo "anvil-canonical: $name not installed" >&2; exit 1; }
  echo "anvil-canonical: ${name//_/ } at $addr ($hash)"
done

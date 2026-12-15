#!/usr/bin/env bash
# Installs canonical contracts at their canonical addresses on the local Anvil from vendored runtime bytecode
# (provenance inside each file): infra/anvil/entrypoint-v0.7.json (EntryPoint v0.7 + SenderCreator) and
# infra/anvil/x402-permit2.json (Permit2 + x402ExactPermit2Proxy). Verifies the code hash before and after and sets
# any storage a file lists. Idempotent. Local Anvil (31337) only.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
rpc="${1:-http://127.0.0.1:${AGENTRAIL_ANVIL_PORT:-18545}}"
[[ "$(cast chain-id --rpc-url "$rpc")" == "31337" ]] || { echo "anvil-canonical: not a local Anvil" >&2; exit 1; }
python3 - "$root"/infra/anvil/entrypoint-v0.7.json "$root"/infra/anvil/x402-permit2.json <<'PY' |
import json, sys
for f in sys.argv[1:]:
    for c in json.load(open(f))["contracts"]:
        storage = ",".join(f"{k}={v}" for k, v in c.get("storage", {}).items()) or "-"
        print(c["name"].replace(" ", "_"), c["address"], c["codeKeccak"], storage, c["code"])
PY
while read -r name addr hash storage code; do
  [[ "$(cast keccak "$code")" == "$hash" ]] || { echo "anvil-canonical: vendored $name code hash mismatch" >&2; exit 1; }
  if [[ "$(cast keccak "$(cast code "$addr" --rpc-url "$rpc")")" != "$hash" ]]; then
    cast rpc anvil_setCode "$addr" "$code" --rpc-url "$rpc" >/dev/null
  fi
  [[ "$(cast keccak "$(cast code "$addr" --rpc-url "$rpc")")" == "$hash" ]] || { echo "anvil-canonical: $name not installed" >&2; exit 1; }
  if [[ "$storage" != "-" ]]; then
    IFS=, read -ra kv <<<"$storage"
    for e in "${kv[@]}"; do cast rpc anvil_setStorageAt "$addr" "${e%%=*}" "${e#*=}" --rpc-url "$rpc" >/dev/null; done
  fi
  echo "anvil-canonical: ${name//_/ } at $addr ($hash)"
done

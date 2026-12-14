#!/usr/bin/env bash
# Reproducibly build EntryPointSimulations v0.7 (used by the own bundler via an eth_call state override at the
# EntryPoint address; never deployed) from the pinned account-abstraction submodule with the upstream settings:
# solc 0.8.23, optimizer 1e6 runs, no viaIR, OZ v5.0.0, evm paris. The same pipeline must reproduce the canonical
# EntryPoint v0.7 runtime exactly (only the CBOR metadata hash and the SenderCreator immutable may differ), which is
# checked first. Usage: build-simulations.sh [build|check]   (check: the vendored artifact is byte-identical)
set -euo pipefail
mode="${1:-check}"
root="$(cd "$(dirname "$0")/../.." && pwd)"
export PATH="$HOME/.foundry/bin:$PATH"
lib="$root/packages/contracts/lib"
work="$(mktemp -d)"; trap 'rm -rf "$work"' EXIT
cp -r "$lib/account-abstraction/contracts" "$work/"
# OpenZeppelin v5.0.0, pinned by commit (CI checks submodules out shallow, without tags: fetch it if missing)
oz_commit=932fddf69a699a9a80fd2396fd1a2ab91cdda123
oz="$lib/openzeppelin-contracts"
git -C "$oz" cat-file -e "$oz_commit^{commit}" 2>/dev/null || git -C "$oz" fetch -q --depth 1 origin "$oz_commit"
mkdir "$work/oz" && git -C "$oz" archive "$oz_commit" contracts | tar -x -C "$work/oz"
cd "$work"
common=(--use 0.8.23 --optimize --optimizer-runs 1000000 --remappings @openzeppelin/contracts/=oz/contracts/ --evm-version paris -q)
forge build "${common[@]}" --via-ir --contracts contracts/core/EntryPoint.sol --out out-ep >/dev/null
forge build "${common[@]}" --contracts contracts/core/EntryPointSimulations.sol --out out-sim >/dev/null
python3 - "$root" "$mode" <<'PY'
import json, subprocess, sys
root, mode = sys.argv[1], sys.argv[2]
def keccak(h): return subprocess.run(["cast", "keccak", h], capture_output=True, text=True, check=True).stdout.strip()
ep = json.load(open("out-ep/EntryPoint.sol/EntryPoint.json"))["deployedBytecode"]
mine = bytearray.fromhex(ep["object"][2:])
canon_doc = json.load(open(f"{root}/infra/anvil/entrypoint-v0.7.json"))["contracts"]
canon = bytearray.fromhex(next(c["code"] for c in canon_doc if c["name"] == "EntryPoint v0.7")[2:])
for refs in ep.get("immutableReferences", {}).values():
    for r in refs:
        mine[r["start"]:r["start"] + r["length"]] = canon[r["start"]:r["start"] + r["length"]]
meta = int.from_bytes(mine[-2:], "big") + 2
if mine[:-meta] != canon[:-meta]:
    sys.exit("build-simulations: pipeline does NOT reproduce the canonical EntryPoint v0.7; refusing")
sim_art = json.load(open("out-sim/EntryPointSimulations.sol/EntryPointSimulations.json"))
sim = sim_art["deployedBytecode"]["object"]
abi = [e for e in sim_art["abi"] if e.get("name") in ("simulateValidation", "simulateHandleOp")]
art = {
    "_provenance": "EntryPointSimulations runtime from eth-infinitism/account-abstraction v0.7.0 (submodule 7af70c89), "
    "built by scripts/bundler/build-simulations.sh (solc 0.8.23, 1e6 runs, OZ v5.0.0, evm paris). The same pipeline "
    "reproduces the canonical EntryPoint v0.7 runtime byte-for-byte outside the CBOR metadata. GPL-3.0 upstream code: "
    "used only as eth_call state-override code by the bundler, never deployed, never linked into AgentRail contracts.",
    "keccak256": keccak(sim),
    "abi": abi,
    "runtime": sim,
}
target = f"{root}/infra/bundler/entrypoint-simulations-v0.7.json"
if mode == "build":
    json.dump(art, open(target, "w"), indent=2); open(target, "a").write("\n")
    print("build-simulations: wrote", target, art["keccak256"], len(sim) // 2 - 1, "bytes")
else:
    cur = json.load(open(target))
    if cur["runtime"] != sim or cur["keccak256"] != art["keccak256"] or cur["abi"] != abi:
        sys.exit("build-simulations: vendored artifact differs from a fresh build")
    print("build-simulations: vendored artifact reproduces", art["keccak256"])
PY

#!/usr/bin/env bash
# The compute side of the free hosting (ADR-066), Base Sepolia only: one worker, the two registered verifiers and the
# challenger, as systemd user services on this machine. They start a container per job (ADR-060), so they are not
# containers themselves. All listen on loopback only.
#   install   own copy of the code, models and settings in $state, so switching branches does not change what runs
#   register  funds the keys and registers the provider: prints the plan, BROADCAST=1 sends it (ask the user first)
#   up | down | status
#   run NAME  one service in the foreground (what systemd starts): worker, verifier-1, verifier-2, challenger
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"; export PATH="$HOME/.foundry/bin:$HOME/.local/bin:$PATH"
state="${COMPUTE_STATE:-$HOME/.local/share/agentrail-host}"; base="${COMPUTE_PORT_BASE:-18100}"
redis_port="${HOST_COMPUTE_REDIS_PORT:-18190}"; image=agentrail-python:host
names=(worker verifier-1 verifier-2 challenger); model="agentrail/reference-mlp@1"
stake=10000000 bond_money=1000000 price="${COMPUTE_PRICE:-50000}"  # 10, 1 and 0.05 USDC
interval="${COMPUTE_INTERVAL_S:-10}"
abort() { echo "hosting-compute: $*" >&2; exit 1; }
port() { case "$1" in worker) echo $((base + 20)) ;; verifier-1) echo $((base + 30)) ;; verifier-2) echo $((base + 31)) ;; challenger) echo $((base + 40)) ;; esac; }
load() {
  set -a; source "$root/.env"; set +a
  dep="$root/packages/contracts/deployments/84532.json"
  market="$(python3 -c "import json;print(json.load(open('$dep'))['marketplace'])")"
  token="$(python3 -c "import json;print(json.load(open('$dep'))['token'])")"
  rpc="${COMPUTE_RPC:-${HOST_RPC_URL:-${BASE_SEPOLIA_RPC_URL:-https://sepolia.base.org}}}"
  [[ "$(cast chain-id --rpc-url "$rpc")" == 84532 ]] || abort "the RPC is not Base Sepolia"
  for v in PROVIDER PROVIDER_SIGNER RELAYER CHALLENGER VERIFIER_1 VERIFIER_2 DEPLOYER_PRIVATE; do
    k="BASE_SEPOLIA_${v}_KEY"; [[ -n "${!k:-}" ]] || abort "$k is not set in .env (scripts/testnet-keys.sh)"
  done
  provider="$(cast wallet address "$BASE_SEPOLIA_PROVIDER_KEY")"; signer="$(cast wallet address "$BASE_SEPOLIA_PROVIDER_SIGNER_KEY")"
}
settings() {  # name -> its env file: every service gets only its own key
  local n="$1" p v1 v2; p="$(port "$n")"; v1="http://127.0.0.1:$(port verifier-1)"; v2="http://127.0.0.1:$(port verifier-2)"
  common() { printf '%s\n' "$1_RPC_URL=$rpc" "$1_CHAIN_ID=84532" "$1_MARKETPLACE=$market" "$1_SANDBOX_IMAGE=$image" \
    "$1_MODEL_DIR=$state/models" "$1_PORT=$p"; }
  case "$n" in
    worker) common WORKER; cat <<ENV
WORKER_PROVIDER=$provider
WORKER_SIGNER_KEY=$BASE_SEPOLIA_PROVIDER_SIGNER_KEY
WORKER_RELAYER_KEY=$BASE_SEPOLIA_RELAYER_KEY
WORKER_REDIS_URL=redis://127.0.0.1:$redis_port/0
WORKER_PRICES={"$model":$price}
WORKER_SETTLE_INTERVAL_S=$interval
WORKER_VERIFIERS=["$v1","$v2"]
ENV
      ;;
    verifier-*) common VERIFIER; k="BASE_SEPOLIA_VERIFIER_${n#verifier-}_KEY"; echo "VERIFIER_KEY=${!k}" ;;
    challenger) common CHALLENGER; cat <<ENV
CHALLENGER_KEY=$BASE_SEPOLIA_CHALLENGER_KEY
CHALLENGER_REDIS_URL=redis://127.0.0.1:$redis_port/1
CHALLENGER_VERIFIERS=["$v1","$v2"]
CHALLENGER_MAX_BOND=500000
CHALLENGER_INTERVAL_S=$interval
ENV
      ;;
  esac
}
tx() { # who-key to args...
  echo "  $(cast wallet address "$1" | cut -c1-8) -> ${*:2}"
  [[ "${BROADCAST:-}" == 1 ]] || return 0
  cast send "${@:2}" --private-key "$1" --rpc-url "$rpc" --json | python3 -c "
import json,sys; d=json.load(sys.stdin); d=d.get('data',d); d=d[0] if isinstance(d,list) else d
print('    ', d['transactionHash'], d['status']); sys.exit(d['status'] not in ('0x1', '1', 1, True, 'true'))"
}
num() { awk '{print $1}'; }

case "${1:-}" in
  install)
    load; umask 077; mkdir -p "$state/env"
    docker image inspect "$image" >/dev/null 2>&1 || abort "no image $image (make hosting-up builds it)"
    (cd "$root" && UV_PROJECT_ENVIRONMENT="$state/venv" uv sync --frozen --no-dev --no-editable --reinstall-package agentrail-worker \
      --reinstall-package agentrail-verifier --reinstall-package agentrail-shared --quiet)
    rm -rf "$state/models"; cp -r "$root/services/compute-worker/models" "$state/models"
    chmod -R a+rX "$state/models"  # public files, read in the job's container by a user without rights
    for n in "${names[@]}"; do settings "$n" > "$state/env/$n"; done
    if [[ -z "${COMPUTE_NO_UNITS:-}" ]]; then
      install -m 755 "$root/scripts/hosting-compute.sh" "$state/run.sh"
      units="$HOME/.config/systemd/user"; mkdir -p "$units"
      cat > "$units/agentrail-compute@.service" <<UNIT
[Unit]
Description=AgentRail compute %i (Base Sepolia)
StartLimitIntervalSec=0
[Service]
ExecStart=$state/run.sh run %i
Restart=always
RestartSec=15
MemoryMax=512M
[Install]
WantedBy=default.target
UNIT
      systemctl --user daemon-reload
    fi
    echo "hosting-compute: installed in $state" ;;
  run)
    n="${2:-}"; [[ " ${names[*]} " == *" $n "* ]] || abort "run ${names[*]}"
    set -a; while IFS='=' read -r k v; do export "$k=$v"; done < "$state/env/$n"; set +a
    case "$n" in
      worker) exec "$state/venv/bin/python" -m agentrail_worker.main serve ;;
      challenger) exec "$state/venv/bin/python" -m agentrail_verifier.main challenge ;;
      *) exec "$state/venv/bin/python" -m agentrail_verifier.main verify ;;
    esac ;;
  register)
    load; relayer="$(cast wallet address "$BASE_SEPOLIA_RELAYER_KEY")"; challenger="$(cast wallet address "$BASE_SEPOLIA_CHALLENGER_KEY")"
    d="$BASE_SEPOLIA_DEPLOYER_PRIVATE_KEY"
    balance() { cast call "$token" "balanceOf(address)(uint256)" "$1" --rpc-url "$rpc" | num; }
    known="$(cast call "$market" "providerOf(address)" "$provider" --rpc-url "$rpc")"
    [[ "${BROADCAST:-}" == 1 ]] && echo "sending:" || echo "plan (BROADCAST=1 sends it):"
    gas() { [[ "$(cast balance "$1" --rpc-url "$rpc")" != 0 ]] || tx "$d" "$1" --value "$2"; }
    gas "$provider" 0.0001ether; gas "$relayer" 0.0005ether; gas "$challenger" 0.0003ether
    [[ "$(balance "$challenger")" != 0 ]] || tx "$d" "$token" "transfer(address,uint256)" "$challenger" "$bond_money"
    if [[ "$known" =~ ^0x0*$ ]]; then
      (( $(balance "$provider") >= stake )) || tx "$d" "$token" "transfer(address,uint256)" "$provider" "$stake"
      tx "$BASE_SEPOLIA_PROVIDER_KEY" "$token" "approve(address,uint256)" "$market" "$stake"
      tx "$BASE_SEPOLIA_PROVIDER_KEY" "$market" "register(address,uint128)" "$signer" "$stake"
    else echo "  provider $provider is already registered"; fi ;;
  up)
    [[ -f "$state/env/worker" ]] || abort "not installed (hosting-compute.sh install)"
    docker compose -p agentrail-host -f "$root/infra/hosting/compose.yml" --env-file "$root/infra/hosting/.env" --profile compute up -d --wait compute-redis
    systemctl --user enable --now "${names[@]/#/agentrail-compute@}"
    for n in "${names[@]}"; do
      for _ in $(seq 60); do curl -sf -o /dev/null "http://127.0.0.1:$(port "$n")/health" && { echo "  $n is up"; continue 2; }; sleep 1; done
      journalctl --user -u "agentrail-compute@$n" -n 5 --no-pager; abort "$n is not healthy"
    done ;;
  down) systemctl --user disable --now "${names[@]/#/agentrail-compute@}"; echo "hosting-compute: stopped" ;;
  status) for n in "${names[@]}"; do echo "$n $(systemctl --user is-active "agentrail-compute@$n" || true) $(curl -s --max-time 3 "http://127.0.0.1:$(port "$n")/health" || true)"; done ;;
  *) abort "usage: scripts/hosting-compute.sh install | register | up | down | status | run NAME" ;;
esac

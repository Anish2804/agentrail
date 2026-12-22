#!/usr/bin/env bash
# The console demo with every actor running (local Anvil only, ADR-053). Needs `make up` and `make up-gasless`.
#   scripts/demo.sh up     console demo (scripts/console.sh up), then a marketplace with an honest and a cheating provider,
#                          two verifiers, the challenger bot, the demo buyer (:18060) and the indexer on it; turns the
#                          console's demo actions on in apps/web/.env.local
#   scripts/demo.sh down   stop what `up` started
# Throwaway keys, generated per run. Logs: packages/contracts/e2e-out/demo-*.log
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
env_file="$root/.env"; [[ -f "$env_file" ]] || env_file="$root/.env.example"
set -a; source "$env_file"; set +a
export PATH="$HOME/.foundry/bin:$HOME/.local/bin:$PATH"
state="$root/infra/demo"; pid_file="$state/pids"
abort() { echo "demo: $1" >&2; exit 1; }

down() {
  rm -f "$state/gate.env" "$state/agent.json" "$state/mandate.json"  # written by `up`, useless without its processes
  [[ -f "$pid_file" ]] || return 0
  while read -r pid started; do  # only the very processes `up` started: a reused pid has another start time
    [[ "$(ps -o lstart= -p "$pid" 2>/dev/null | tr -s ' ' _)" == "$started" ]] && kill "$pid" 2>/dev/null || true
  done < "$pid_file"
  rm -f "$pid_file"
}
case "${1:-}" in
  down) down; echo "demo: stopped"; exit 0 ;;
  up) ;;
  *) abort "usage: scripts/demo.sh up | down" ;;
esac

rpc="http://127.0.0.1:${AGENTRAIL_ANVIL_PORT:-18545}"
bundler="http://127.0.0.1:${AGENTRAIL_BUNDLER_PORT:-14337}"
redis_url="redis://127.0.0.1:${AGENTRAIL_REDIS_PORT:-16380}/0"
honest_url="http://127.0.0.1:18020"; cheat_url="http://127.0.0.1:18021"
v1_url="http://127.0.0.1:18030"; v2_url="http://127.0.0.1:18031"; v3_url="http://127.0.0.1:18032"
bot_url="http://127.0.0.1:18040"; buyer_port=18060
model="agentrail/reference-mlp@1"; price=250000; stake=100000000; stack_logs=demo
[[ "$(cast chain-id --rpc-url "$rpc" 2>/dev/null)" == "31337" ]] || abort "no local Anvil on $rpc (run make up)"
dep="$root/packages/contracts/deployments/31337.json"
[[ -f "$dep" && "$(cast code "$(python3 -c "import json;print(json.load(open('$dep'))['factory'])")" --rpc-url "$rpc")" != "0x" ]] \
  || abort "no deployment on this chain (run make up-gasless)"
out="$root/packages/contracts/e2e-out"; mkdir -p "$out" "$state"; chmod 700 "$state"
down
pids=(); done_=0
remember() {
  for p in "${pids[@]}"; do echo "$p $(ps -o lstart= -p "$p" | tr -s ' ' _)"; done > "$pid_file"
}
trap '[[ $done_ == 1 ]] || { for p in "${pids[@]}"; do kill "$p" 2>/dev/null || true; done; }' EXIT
send() {
  local key="$1"; shift
  cast send "$@" --private-key "$key" --rpc-url "$rpc" --json \
    | python3 -c "import json,sys;r=json.load(sys.stdin);assert r['status'] in ('0x1',1,True),r;print(r['transactionHash'])"
}

[[ "${DEMO_CONSOLE:-1}" == 0 ]] || "$root/scripts/console.sh" up
cd "$root"
# an honest provider is paid when its challenge window ends: one minute instead of five, so a viewer sees it
export COMPUTE_CHALLENGE_WINDOW=60
source "$root/scripts/lib/dispute-stack.sh"

umask 077
export AGENT_KEYSTORE_PASSWORD="demo-$(openssl rand -hex 16)" AGENTRAIL_DEMO_TOKEN="$(openssl rand -hex 32)"
rm -f "$state/agent.json"
SESSION_KEY="$PHASE6_AGENT_KEY" uv run --quiet agentrail-agent keystore import --out "$state/agent.json" \
  --key-env SESSION_KEY >/dev/null
cat > "$state/mandate.json" <<JSON
{"chain_id": 31337, "account": "$PHASE6_ACCOUNT", "signer": "$PHASE6_AGENT", "validator": "$PHASE6_VALIDATOR",
 "marketplace": "$PHASE6_MARKETPLACE", "asset": "$PHASE6_USDC",
 "providers": {"honest": {"url": "$honest_url", "address": "$PHASE6_PROVIDER"},
               "cheater": {"url": "$cheat_url", "address": "$cheat"}},
 "models": ["$model"], "max_price_per_job": 1000000, "daily_limit": 5000000, "max_jobs_per_day": 20,
 "expires_at": $(($(cast block latest --field timestamp --rpc-url "$rpc") + 86400)), "auditors": ["$bot_url"]}
JSON
DEMO_CHEATER_KEY="$cheat_key" "$py" -m scripts.demo_buyer --mandate "$state/mandate.json" --keystore "$state/agent.json" \
  --rpc "$rpc" --bundler "$bundler" --port "$buyer_port" > "$out/demo-buyer.log" 2>&1 &
pids+=($!)
for _ in $(seq 100); do curl -sf -o /dev/null "http://127.0.0.1:$buyer_port/health" && break; sleep 0.2; done
curl -sf -o /dev/null "http://127.0.0.1:$buyer_port/health" || { tail -5 "$out/demo-buyer.log" >&2; abort "the demo buyer did not start"; }

demo_env="AGENTRAIL_DEMO=1
AGENTRAIL_DEMO_BUYER_URL=http://127.0.0.1:$buyer_port
AGENTRAIL_DEMO_TOKEN=$AGENTRAIL_DEMO_TOKEN"
if [[ "${DEMO_CONSOLE:-1}" == 0 ]]; then
  printf '%s\nDEMO_MARKETPLACE=%s\n' "$demo_env" "$PHASE6_MARKETPLACE" > "$state/gate.env"  # the gate runs its own console and indexer
else
  printf '%s\n' "$demo_env" >> apps/web/.env.local
  "$root/scripts/indexer-up.sh" "$PHASE6_MARKETPLACE"
fi
remember; done_=1; disown -a
echo "demo: ready. Next: make console, then open http://localhost:13000/demo  (stop with make demo-down)"

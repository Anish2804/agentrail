#!/usr/bin/env bash
# The free hosting of ADR-065: the services on this machine (infra/hosting/compose.yml), public through Tailscale Funnel,
# the console on Vercel. Base Sepolia only.
#   up       builds and starts the services; they answer on loopback only
#   open     makes the gateway public at https://<this machine>.<tailnet>.ts.net   close: takes it back
#   down     closes it and stops the services (data is kept)      status: what runs, and the indexer's progress
#   console  writes the console's production settings to the linked Vercel project
#   deploy   publishes the console of the last commit there: only committed files of the console and its packages are sent
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"; export PATH="$HOME/.foundry/bin:$HOME/.local/bin:$PATH"
env="$root/infra/hosting/.env"; vercel_cli=69.10.0; port="${HOST_GATEWAY_PORT:-18080}"
abort() { echo "hosting: $*" >&2; exit 1; }
c() { docker compose -p agentrail-host -f "$root/infra/hosting/compose.yml" --env-file "$env" "$@"; }
val() { sed -n "s/^$1=//p" "$env" | tail -n 1; }
public() { tailscale status --json 2>/dev/null | python3 -c "import json,sys;print('https://'+json.load(sys.stdin)['CertDomains'][0])" 2>/dev/null \
  || abort "Tailscale is not connected, or HTTPS certificates are off in its DNS settings"; }
funnel() { tailscale funnel "$@" || abort "Tailscale refused: run  sudo tailscale set --operator=$USER  once, then try again"; }
close() { ! tailscale funnel status 2>/dev/null | grep -qF "127.0.0.1:$port" || funnel --https=443 off; }

case "${1:-}" in
  up)
    "$root/scripts/check-mem.sh"
    url="$(public)"; HOST_PUBLIC_URL="$url" HOST_GATEWAY_PORT="$port" "$root/scripts/hosting-env.sh"
    c build -q; c up -d --wait --wait-timeout 120
    echo "hosting: running on http://127.0.0.1:$port, not public (next: make hosting-open)" ;;
  open)
    [[ "$(curl -s --max-time 5 "http://127.0.0.1:$port/health")" == ok ]] || abort "the services are not running (make hosting-up)"
    [[ "$(val HOST_PUBLIC_URL)" == "$(public)" ]] || abort "the services were started for another address (make hosting-up)"
    funnel --bg "http://127.0.0.1:$port"; echo "hosting: public at $(public)" ;;
  close) close; echo "hosting: not public" ;;
  down) close; c --profile compute down; echo "hosting: stopped, data kept" ;;
  status)
    c ps --format 'table {{.Service}}\t{{.Status}}'; tailscale funnel status 2>&1 || true
    curl -s --max-time 10 -H @<(echo "X-AgentRail-Key: $(val HOST_GATEWAY_KEY)") "http://127.0.0.1:$port/indexer/v1/status"; echo ;;
  console)
    host="${CONSOLE_HOST:-agentrail-console.vercel.app}"; [[ -f "$root/.vercel/project.json" ]] || abort "no Vercel project linked"
    gw="$(val HOST_PUBLIC_URL)"
    put() { # the value goes through stdin: never on a command line
      printf '%s' "$2" | (cd "$root" && npx --yes "vercel@$vercel_cli" env add "$1" --environment production --force --yes "${3:---no-sensitive}" >/dev/null 2>&1 </dev/stdin) \
        || abort "could not set $1"; echo "  $1"; }
    put AGENTRAIL_RPC_URL "$(val HOST_RPC_URL)" --sensitive
    put AGENTRAIL_GATEWAY_URL "$gw"
    put AGENTRAIL_GATEWAY_KEY "$(val HOST_GATEWAY_KEY)" --sensitive
    put API_OPERATOR_TOKEN "$(val HOST_OPERATOR_TOKEN)" --sensitive
    put AGENTRAIL_INDEXER_URL "$gw/indexer"
    put AGENTRAIL_BUNDLER_URL "$gw/bundler"
    put AGENTRAIL_SPONSOR_URL "$gw/sponsor"
    put AGENTRAIL_FACILITATOR_URL "$gw/facilitator"
    put AGENTRAIL_API_URL "$gw/api"
    put AGENTRAIL_DEPLOYMENT "$(cat "$root/packages/contracts/deployments/84532.json")"
    put CONSOLE_ALLOWED_HOSTS "$host"
    echo "hosting: settings written; they count from the next deployment" ;;
  deploy)
    [[ -f "$root/.vercel/project.json" ]] || abort "no Vercel project linked"
    tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT
    git -C "$root" archive HEAD package.json pnpm-lock.yaml pnpm-workspace.yaml tsconfig.base.json packages/sdk packages/bundler apps/web | tar x -C "$tmp"
    mkdir "$tmp/.vercel"; cp "$root/.vercel/project.json" "$tmp/.vercel/"
    cd "$tmp" && npx --yes "vercel@$vercel_cli" deploy --prod --yes ;;
  *) abort "usage: scripts/hosting.sh up | open | close | down | status | console | deploy" ;;
esac

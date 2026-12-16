#!/usr/bin/env bash
# Console approvals gate (ADR-043) on the lite stack (`make up`): the owner approves and denies an agent's payment in
# a real browser with a real WebAuthn passkey (headless Chromium + CDP virtual authenticator), through the console
# (Next.js, :13000), the API and the account's ERC-1271. Checks against the chain, not only the page.
#  1) scripts/console.sh up: fresh demo account, x402 services with operator routes, agent with approval_by owner
#  2) console built and started (production build), its route guard probed with curl
#  3) apps/web/e2e/console.e2e.mjs: passkey created in the browser; refused by the account while not the owner;
#     made owner (scripts/console.sh owner); approval pays; denial pays nothing; tampered details never signed
#  4) the approved payment's receipt and the merchant's balance
# Report: e2e-out/console-31337.json
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
env_file="$root/.env"; [[ -f "$env_file" ]] || env_file="$root/.env.example"
set -a; source "$env_file"; set +a
export PATH="$HOME/.foundry/bin:$HOME/.local/bin:$PATH" NEXT_TELEMETRY_DISABLED=1 CONSOLE_APPROVAL_TIMEOUT=120
rpc="http://127.0.0.1:${AGENTRAIL_ANVIL_PORT:-18545}"
console_url="http://localhost:13000"
out_dir="$root/e2e-out"; mkdir -p "$out_dir"
"$root/scripts/check-mem.sh"

echo "== setup: demo account, x402 services, agent"
"$root/scripts/console.sh" up
set -a; source "$root/infra/console/local.env"; set +a

echo "== console: build + start"
pnpm --silent --filter @agentrail/sdk build
pnpm --silent --filter @agentrail/web build >/dev/null
(cd "$root/apps/web" && exec pnpm --silent start) > "$out_dir/console-web.log" 2>&1 &
web=$!
trap 'kill "$web" 2>/dev/null || true; pkill -P "$web" 2>/dev/null || true; wait "$web" 2>/dev/null || true' EXIT
for _ in $(seq 120); do curl -sf -o /dev/null "$console_url/approvals" && break; sleep 0.5; done
curl -sf -o /dev/null "$console_url/approvals" || { echo "e2e-console: console did not start" >&2; exit 1; }

fail=0; steps="[]"
check() {  # name ok(0|1) detail
  local s="ok"; [[ "$2" == "1" ]] || { s="FAIL"; fail=1; }
  printf '%-44s %-4s %s\n' "$1" "$s" "$3"
  steps=$(python3 -c "import json,sys;d=json.loads(sys.argv[1]);d.append({'name':sys.argv[2],'ok':sys.argv[3]=='1','detail':sys.argv[4]});print(json.dumps(d))" "$steps" "$1" "$2" "$3")
}
post() {  # extra curl args... -> "status body"
  local body
  body=$(curl -s -w ' %{http_code}' -X POST "$@" "$console_url/api/approvals/0123456789abcdef0123456789abcdef")
  echo "${body##* } ${body% *}"
}

echo "== route guard"
good=(-H "origin: $console_url" -H "content-type: application/json")
deny='{"approved": false, "intentHash": "0x'"$(printf 'ab%.0s' {1..32})"'"}'
approve_unsigned='{"approved": true, "intentHash": "0x'"$(printf 'ab%.0s' {1..32})"'"}'
r1=$(post -H "origin: http://evil.example" -H "content-type: application/json" -d "$deny")
r2=$(post -H "host: evil.example:13000" "${good[@]}" -d "$deny")
r3=$(post -H "origin: $console_url" -H "content-type: text/plain" -d "$deny")
r4=$(curl -s -o /dev/null -w '%{http_code}' -H "sec-fetch-site: cross-site" "$console_url/api/approvals")
check console_refuses_cross_site_requests "$([[ ${r1%% *} == 403 && ${r2%% *} == 403 && ${r3%% *} == 415 && $r4 == 403 ]] && echo 1 || echo 0)" \
  "foreign origin ${r1%% *}, rebound host ${r2%% *}, text/plain ${r3%% *}, cross-site read $r4"
r5=$(post "${good[@]}" -d "$approve_unsigned")
check console_never_approves_unsigned "$([[ $r5 == '400 {"error":"owner_signature_required"}' ]] && echo 1 || echo 0)" "$r5"

echo "== browser"
usdc_of() { cast call "$CONSOLE_USDC" "balanceOf(address)(uint256)" "$1" --rpc-url "$rpc" | awk '{print $1}'; }
m0=$(usdc_of "$CONSOLE_MERCHANT")
browser_ok=1
CONSOLE_URL="$console_url" CONSOLE_ACCOUNT="$CONSOLE_ACCOUNT" CONSOLE_SH="$root/scripts/console.sh" \
  node "$root/apps/web/e2e/console.e2e.mjs" "$out_dir/console-browser.json" || browser_ok=0
m1=$(usdc_of "$CONSOLE_MERCHANT")
tx=$(python3 -c "import json;print(json.load(open('$out_dir/console-browser.json')).get('paidTx',''))" 2>/dev/null || echo "")
st=$( [[ -n "$tx" ]] && cast receipt "$tx" status --rpc-url "$rpc" 2>/dev/null || echo none)
check browser_flow "$browser_ok" "see steps above (report e2e-out/console-browser.json)"
check approved_payment_settled_on_chain "$([[ $st == true && $((m1 - m0)) == 1000 ]] && echo 1 || echo 0)" \
  "tx $tx ($st), merchant +$((m1 - m0)) (one approval of three requests)"

python3 - "$out_dir/console-31337.json" "$steps" "$out_dir/console-browser.json" <<'PY'
import json, os, sys, datetime
browser = json.load(open(sys.argv[3])) if os.path.exists(sys.argv[3]) else {"steps": []}
json.dump({"gate": "console-approvals", "chainId": 31337, "date": datetime.date.today().isoformat(),
           "steps": json.loads(sys.argv[2]) + browser["steps"]}, open(sys.argv[1], "w"), indent=2)
PY
[[ $fail == 0 ]] || { echo "e2e-console: FAILED" >&2; exit 1; }
echo "e2e-console: OK (browser passkey created; refused while not owner; owner approval paid on-chain; denial and tampered details paid nothing; cross-site requests refused)"

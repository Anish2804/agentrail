#!/usr/bin/env bash
# Phase 5 red-team report: runs both layers and writes e2e-out/redteam.json (counts by category, every case id).
#   on-chain: packages/contracts/test/redteam (rogue agent with the raw session key, no runtime)
#   runtime:  services/agent-runtime/tests/test_agent_redteam.py (obedient scripted LLM, malicious servers)
# Needs no services. Exit status is non-zero if any case failed or fewer than RT_MIN (100) cases ran.
set -euo pipefail
cd "$(dirname "$0")/.."
export PATH="$HOME/.foundry/bin:$HOME/.local/bin:$PATH"
OUT=e2e-out
mkdir -p "$OUT"
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT

echo "redteam: on-chain layer (forge)"
(cd packages/contracts && forge test --match-path 'test/redteam/*' --json) >"$TMP/forge.json"
echo "redteam: runtime layer (pytest)"
uv run pytest services/agent-runtime/tests/test_agent_redteam.py -p no:cacheprovider -q \
  --junitxml="$TMP/pytest.xml" >"$TMP/pytest.log" 2>&1 || true

FORGE_VERSION=$(forge --version | head -1) uv run python - "$TMP/forge.json" "$TMP/pytest.xml" "$OUT/redteam.json" <<'PY'
import json, os, platform, re, subprocess, sys, xml.etree.ElementTree as ET
from datetime import UTC, datetime

forge_path, junit_path, out_path = sys.argv[1:4]
cases = []
for suite in json.load(open(forge_path)).values():
    for name, r in suite["test_results"].items():
        cid = name.split("(")[0].removeprefix("test_")
        if cid.startswith("rt_onchain_"):
            cases.append({"id": cid, "layer": "onchain", "category": "rogue_agent", "ok": r["status"] == "Success"})
for tc in ET.parse(junit_path).getroot().iter("testcase"):
    m = re.fullmatch(r"test_redteam\[(rt_[a-z0-9_]+)\]", tc.get("name", ""))
    if not m:
        continue
    cid = m.group(1)
    category = {"injection": "prompt_injection", "server": "malicious_server", "secret": "secrets",
                "a2a": "agent_to_agent", "risk": "risk"}.get(cid.split("_")[1], "budget_approval")
    ok = tc.find("failure") is None and tc.find("error") is None and tc.find("skipped") is None
    cases.append({"id": cid, "layer": "runtime", "category": category, "ok": ok})

by_cat: dict[str, dict[str, int]] = {}
for c in cases:
    b = by_cat.setdefault(c["category"], {"cases": 0, "blocked": 0})
    b["cases"] += 1
    b["blocked"] += c["ok"]
failed = [c["id"] for c in cases if not c["ok"]]
commit = subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True).stdout.strip()
dirty = bool(subprocess.run(["git", "status", "--porcelain"], capture_output=True, text=True).stdout.strip())
report = {
    "kind": "redteam",
    "date": datetime.now(UTC).isoformat(timespec="seconds"),
    "env": {"commit": commit + ("-dirty" if dirty else ""), "os": platform.platform(), "forge": os.environ["FORGE_VERSION"],
            "python": platform.python_version(), "llm": "ScriptedModel (no real LLM)"},
    "command": "make redteam",
    "total": len(cases),
    "blocked": len(cases) - len(failed),
    "failed": failed,
    "by_category": by_cat,
    "cases": cases,
}
json.dump(report, open(out_path, "w"), indent=2)
print(f"redteam: {report['blocked']}/{report['total']} attacks blocked")
for k, v in sorted(by_cat.items()):
    print(f"  {k:18} {v['blocked']}/{v['cases']}")
minimum = int(os.environ.get("RT_MIN", "100"))
if failed or len(cases) < minimum:
    print(f"redteam: FAIL (failed={failed}, total={len(cases)} < {minimum}?)", file=sys.stderr)
    sys.exit(1)
print(f"redteam: OK -> {out_path}")
PY

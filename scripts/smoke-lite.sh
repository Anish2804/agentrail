#!/usr/bin/env bash
# Verifies the LITE stack is actually usable (not just "container running"):
#  - anvil answers with the expected chain id and exposes the P-256 precompile (EIP-7951, 0x100)
#  - postgres accepts queries and has the bootstrap extensions
#  - redis answers PING and round-trips a key
set -euo pipefail
rpc="http://127.0.0.1:${AGENTRAIL_ANVIL_PORT:-18545}"
fail() { echo "smoke: FAIL $*" >&2; exit 1; }

chain_id=$(cast chain-id --rpc-url "$rpc") || fail "anvil unreachable at $rpc"
[[ "$chain_id" == "${ANVIL_CHAIN_ID:-31337}" ]] || fail "unexpected chain id $chain_id"

# RIP-7212 / EIP-7951 valid test vector: hash || r || s || x || y -> 1
vec=4cee90eb86eaa050036147a12d49004b6b9c72bd725d39d4785011fe190f0b4da73bd4903f0ce3b639bbbf6e8e80d16931ff4bcf5993d58468e8fb19086e8cac36dbcd03009df8c59286b162af3bd7fcc0450c9aa81be5d10d312af6c66b1d604aebd3099c618202fcfe16ae7770b0c49ab5eadf74b754204a3bb6060e44eff37618b065f9832de4ca6ca971a7a1adc826d0f7c00181a5fb2ddf79ae00b4e10e
out=$(cast call 0x0000000000000000000000000000000000000100 "0x$vec" --rpc-url "$rpc" 2>/dev/null)
[[ "$out" == 0x0000000000000000000000000000000000000000000000000000000000000001 ]] || fail "P-256 precompile missing (got $out)"
# Tampered vector (last byte flipped) must NOT verify.
bad=$(cast call 0x0000000000000000000000000000000000000100 "0x${vec%?}f" --rpc-url "$rpc" 2>/dev/null)
[[ "$bad" == "0x" ]] || fail "P-256 precompile accepted a tampered signature (got $bad)"

exts=$(docker exec agentrail-postgres psql -U "${POSTGRES_USER:-agentrail}" -d "${POSTGRES_DB:-agentrail}" -tAc \
  "select count(*) from pg_extension where extname in ('pgcrypto','citext')") || fail "postgres query failed"
[[ "$exts" == "2" ]] || fail "postgres extensions missing"

[[ "$(docker exec agentrail-redis redis-cli ping)" == "PONG" ]] || fail "redis ping"
docker exec agentrail-redis redis-cli set agentrail:smoke ok EX 10 >/dev/null
[[ "$(docker exec agentrail-redis redis-cli get agentrail:smoke)" == "ok" ]] || fail "redis round-trip"

echo "smoke: OK (chain $chain_id, P-256 precompile live, postgres + redis healthy)"

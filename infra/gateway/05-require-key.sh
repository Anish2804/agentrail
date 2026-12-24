#!/bin/sh
# Without a key a request that sends none would match it, so nginx must not start (ADR-063).
case "${GATEWAY_KEY:-}" in *[!0-9a-f]*) bad=1 ;; esac
if [ -n "${bad:-}" ] || [ "${#GATEWAY_KEY}" -ne 64 ]; then
  echo "gateway: GATEWAY_KEY must be 64 lowercase hex characters (openssl rand -hex 32)" >&2
  exit 1
fi

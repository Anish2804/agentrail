"""Canonical x402 / Permit2 addresses, the same on every chain. Verified on Base Sepolia 2026-12-14 with
eth_getCode (proxy PERMIT2() == Permit2); installed on Anvil from infra/anvil/x402-permit2.json."""

from typing import Final

PERMIT2: Final = "0x000000000022D473030F116dDEE9F6B43aC78BA3"
X402_EXACT_PERMIT2_PROXY: Final = "0x402085c248EeA27D92E8b30b2C58ed07f9E20001"

"""x402 error reason strings (specs/x402-specification-v2.md section 9), plus AgentRail-specific
reasons where the spec has no precise code. Reasons are stable identifiers: clients may branch on them."""

from __future__ import annotations

from typing import Final

INSUFFICIENT_FUNDS: Final = "insufficient_funds"
VALID_AFTER: Final = "invalid_exact_evm_payload_authorization_valid_after"
VALID_BEFORE: Final = "invalid_exact_evm_payload_authorization_valid_before"
VALUE_MISMATCH: Final = "invalid_exact_evm_payload_authorization_value_mismatch"
SIGNATURE: Final = "invalid_exact_evm_payload_signature"
RECIPIENT_MISMATCH: Final = "invalid_exact_evm_payload_recipient_mismatch"
INVALID_NETWORK: Final = "invalid_network"
INVALID_PAYLOAD: Final = "invalid_payload"
INVALID_REQUIREMENTS: Final = "invalid_payment_requirements"
INVALID_SCHEME: Final = "invalid_scheme"
UNSUPPORTED_SCHEME: Final = "unsupported_scheme"
INVALID_VERSION: Final = "invalid_x402_version"
INVALID_TX_STATE: Final = "invalid_transaction_state"
UNEXPECTED_VERIFY: Final = "unexpected_verify_error"
UNEXPECTED_SETTLE: Final = "unexpected_settle_error"
SETTLEMENT_PENDING: Final = "settlement_pending"

# AgentRail additions
NONCE_USED: Final = "invalid_exact_evm_payload_authorization_nonce_used"
"""The authorization's nonce is already used on the token (replay, or settled elsewhere)."""
ASSET_MISMATCH: Final = "invalid_exact_evm_payload_asset_mismatch"
REQUIREMENTS_MISMATCH: Final = "invalid_payment_requirements_mismatch"
"""`paymentPayload.accepted` differs from the server's `paymentRequirements`."""
TIMEOUT_TOO_LONG: Final = "invalid_exact_evm_payload_authorization_timeout"
"""validBefore lies further ahead than `maxTimeoutSeconds` allows."""
PAYLOAD_CONFLICT: Final = "invalid_payload_conflict"
"""A different payload was already settled or is settling under the same on-chain nonce."""
SIMULATION_FAILED: Final = "invalid_exact_evm_payload_simulation_failed"
PERMIT2_ALLOWANCE: Final = "permit2_allowance_required"

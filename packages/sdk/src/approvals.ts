import { hashTypedData, pad, type Address, type Hex } from "viem";
import { encodePasskeySignature, type WebAuthnAssertion } from "./passkey.js";

/**
 * Owner-signed payment approvals (ADR-042). An agent whose mandate says `approval_by: "owner"` pays above its
 * approval threshold only when the account owner's passkey signs `approvalDigest(intentHash)` and the account
 * accepts that signature through ERC-1271 (`isValidSignature`, routed to its owner validator).
 *
 * The passkey signs `ownerApprovalChallenge(...)`: the PasskeyValidator's account-bound `replaySafeHash` of the
 * approval digest. Encode the browser's assertion with `ownerApprovalSignature` and send it to the API as
 * `POST /v1/approvals/{id}` `{ approved: true, intentHash, signature }`.
 */
export function approvalTypedData(intentHash: Hex, chainId: number, account: Address) {
  return {
    domain: { name: "AgentRail Approvals", version: "1", chainId, verifyingContract: account },
    types: { PaymentApproval: [{ name: "intentHash", type: "bytes32" }] },
    primaryType: "PaymentApproval",
    message: { intentHash },
  } as const;
}

export function approvalDigest(intentHash: Hex, chainId: number, account: Address): Hex {
  return hashTypedData(approvalTypedData(intentHash, chainId, account));
}

/** `PasskeyValidator.replaySafeHash(account, hash)`, computed locally (EIP-712, domain salted with the account). */
export function passkeyReplaySafeHash(validator: Address, account: Address, chainId: number, hash: Hex): Hex {
  return hashTypedData({
    domain: {
      name: "AgentRail PasskeyValidator",
      version: "1",
      chainId,
      verifyingContract: validator,
      salt: pad(account, { size: 32 }),
    },
    types: { AgentRailMessage: [{ name: "hash", type: "bytes32" }] },
    primaryType: "AgentRailMessage",
    message: { hash },
  });
}

/** The 32-byte WebAuthn challenge the owner's passkey signs to approve the payment named by `intentHash`. */
export function ownerApprovalChallenge(
  ownerValidator: Address,
  account: Address,
  chainId: number,
  intentHash: Hex,
): Hex {
  return passkeyReplaySafeHash(
    ownerValidator,
    account,
    chainId,
    approvalDigest(intentHash, chainId, account),
  );
}

/** `ownerValidator || assertion`, the signature the API and the agent check against the account. */
export function ownerApprovalSignature(ownerValidator: Address, assertion: WebAuthnAssertion): Hex {
  return encodePasskeySignature(ownerValidator, assertion);
}

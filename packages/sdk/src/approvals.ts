import { hashTypedData, pad, sha256, stringToBytes, type Address, type Hex } from "viem";
import { encodePasskeySignature, type WebAuthnAssertion } from "./passkey.js";

/** The payment an approval request names (`agentrail_api.approvals.ApprovalRequest`, camelCase wire form). */
export interface ApprovalIntent {
  readonly id: string;
  readonly account: string;
  readonly signer: string;
  readonly url: string;
  readonly payTo: string;
  readonly asset: string;
  readonly network: string;
  readonly amount: string;
}

/**
 * The request's `intentHash`, recomputed from the fields shown to the owner (`agentrail_api.approvals.intent_hash`):
 * sha256 over Python's `json.dumps(fields, sort_keys=True, separators=(",", ":"))`, which escapes every character
 * outside printable ASCII as `\uXXXX`. The console signs only when this equals the hash the request carries, so what
 * the owner reads is what the agent's payment is bound to.
 */
export function approvalIntentHash(i: ApprovalIntent): Hex {
  const fields: Record<string, string> = {
    account: i.account.toLowerCase(),
    amount: i.amount,
    asset: i.asset.toLowerCase(),
    id: i.id,
    network: i.network,
    payTo: i.payTo.toLowerCase(),
    signer: i.signer.toLowerCase(),
    url: i.url,
  };
  const json = JSON.stringify(fields, Object.keys(fields).sort()).replace(
    /[^\x20-\x7e]/g,
    (c) => `\\u${c.charCodeAt(0).toString(16).padStart(4, "0")}`,
  );
  return sha256(stringToBytes(json));
}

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

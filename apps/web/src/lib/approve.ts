import { approvalIntentHash, ownerApprovalChallenge } from "@agentrail/sdk";
import type { Address, Hex } from "viem";
import type { PendingApproval } from "./types";
import { chainIdOf } from "./wire";

/**
 * Everything the page checks before it asks the passkey to sign (ADR-043). A refusal names the reason; nothing is
 * signed unless every check passes:
 *  - the fields shown to the owner hash to the request's intentHash (what is read is what the agent is bound to);
 *  - the request is for the chain the console reads, and the account answered with an owner validator;
 *  - the account is not paused (it would answer every signature invalid) and the request has not expired.
 */
export type Prepared =
  | { ok: true; challenge: Hex; ownerValidator: Address; chainId: number }
  | { ok: false; reason: PrepareRefusal };

export type PrepareRefusal =
  | "intent_mismatch"
  | "wrong_chain"
  | "not_an_agentrail_account"
  | "account_paused"
  | "expired";

export function prepareApproval(p: PendingApproval, consoleChainId: number, nowSeconds: number): Prepared {
  const r = p.request;
  if (approvalIntentHash(r) !== r.intentHash) return { ok: false, reason: "intent_mismatch" };
  const chainId = chainIdOf(r.network);
  if (chainId === null || chainId !== consoleChainId) return { ok: false, reason: "wrong_chain" };
  if (p.chain.ownerValidator === null) return { ok: false, reason: "not_an_agentrail_account" };
  if (p.chain.paused === true) return { ok: false, reason: "account_paused" };
  if (r.expiresAt <= nowSeconds) return { ok: false, reason: "expired" };
  return {
    ok: true,
    challenge: ownerApprovalChallenge(p.chain.ownerValidator, r.account, chainId, r.intentHash),
    ownerValidator: p.chain.ownerValidator,
    chainId,
  };
}

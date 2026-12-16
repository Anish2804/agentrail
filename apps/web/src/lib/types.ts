import type { Address, Hex } from "viem";

/** An approval request as `GET /v1/approvals` returns it (agentrail_api.approvals.ApprovalRequest). */
export interface ApprovalRequestWire {
  readonly id: string;
  readonly account: Address;
  readonly signer: Address;
  readonly url: string;
  readonly payTo: Address;
  readonly asset: Address;
  readonly network: string;
  readonly amount: string;
  readonly createdAt: number;
  readonly expiresAt: number;
  readonly intentHash: Hex;
  readonly approvalBy: "operator" | "owner";
}

/** What the console's server read from the chain for a request's account and asset. */
export interface ChainFacts {
  /** The account's owner validator; null when the account could not be read (not an AgentRail account). */
  readonly ownerValidator: Address | null;
  readonly paused: boolean | null;
  readonly asset: { readonly symbol: string; readonly decimals: number } | null;
}

export interface PendingApproval {
  readonly request: ApprovalRequestWire;
  readonly chain: ChainFacts;
}

export interface PendingResponse {
  /** Chain id of the console's RPC node; a request for another chain cannot be signed here. */
  readonly chainId: number;
  readonly pending: readonly PendingApproval[];
}

export interface OwnerResponse {
  readonly chainId: number;
  readonly account: Address;
  readonly ownerValidator: Address;
  readonly passkey: { readonly x: Hex; readonly y: Hex; readonly requireUV: boolean };
}

/** Error body of every console route: a stable code the page maps to a message. */
export interface ErrorBody {
  readonly error: string;
}

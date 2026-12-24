import type { Address, Hex } from "viem";
import type { TokenMeta } from "./index-types";
import type { Modules } from "./policy";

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

/** What the console may change on an account, read from the chain (`GET /api/accounts/<a>/admin`). */
export interface AdminResponse {
  readonly chainId: number;
  readonly account: Address;
  readonly modules: Modules;
  /** The compute marketplace agent keys may be allowed to buy from. */
  readonly marketplace: Address | null;
  readonly token: TokenMeta;
  readonly owner: { readonly x: Hex; readonly y: Hex };
  readonly paused: boolean;
  readonly hook: "none" | "spend_guard" | "other";
  readonly sessionsInstalled: boolean;
}

/** An agent key's allowed payees and calls, from the transaction that granted it, each confirmed by the contract. */
export interface GrantScope {
  readonly signer: Address;
  readonly recipients: readonly Address[];
  readonly calls: readonly { readonly target: Address; readonly selector: Hex }[];
}

/** The account a passkey owns or would own (`GET /api/setup`). */
export interface SetupResponse {
  readonly chainId: number;
  readonly modules: Modules;
  readonly token: TokenMeta;
  readonly account: Address;
  readonly deployed: boolean;
}

/** Error body of every console route: a stable code the page maps to a message. */
export interface ErrorBody {
  readonly error: string;
  /** A service's own words, for "Technical details" only. */
  readonly detail?: string;
}

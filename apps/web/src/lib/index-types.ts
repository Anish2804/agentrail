import type { Address, Hex } from "viem";

/** Answers of the indexer (services/indexer, ADR-050) and of the console routes built on them. */

export interface AsOf {
  readonly block: number;
  readonly hash: string | null;
  readonly time: number;
  readonly head: number;
}

export interface IndexedEvent {
  readonly seq: number;
  readonly block: number;
  readonly time: number;
  readonly tx: Hex;
  readonly logIndex: number;
  readonly address: Address;
  readonly contract: string;
  readonly name: string;
  readonly args: Readonly<Record<string, unknown>>;
}

export interface Rollback {
  readonly toBlock: number;
  readonly reason: string;
  readonly events: number;
}

export const JOB_STATUSES = [
  "created",
  "submitted",
  "challenged",
  "finalized",
  "reclaimed",
  "slashed",
] as const;
export type JobStatus = (typeof JOB_STATUSES)[number];

export interface Job {
  readonly seq: number;
  readonly marketplace: Address;
  readonly jobId: string;
  readonly status: JobStatus;
  readonly buyer: Address;
  readonly provider: Address;
  readonly modelId: Hex;
  readonly inputHash: Hex;
  readonly outputHash: Hex | null;
  readonly price: string;
  readonly collateral: string;
  readonly providerAmount: string | null;
  readonly fee: string | null;
  readonly deadline: number;
  readonly finalizeAfter: number | null;
  readonly challenger: Address | null;
  readonly bond: string | null;
  readonly verdictDeadline: number | null;
  readonly slashedAmount: string | null;
  readonly createdAt: number;
  readonly updatedAt: number;
  readonly lastTx: Hex;
}

export interface JobDetail extends Job {
  readonly events: readonly IndexedEvent[];
}

export interface AccountRow {
  readonly account: Address;
  readonly paused: boolean;
  readonly createdAt: number;
}

export type SessionState = "active" | "suspended" | "scheduled" | "expired" | "revoked";

export interface Session {
  readonly signer: Address;
  readonly validator: Address;
  readonly state: SessionState;
  readonly enabledTx: Hex;
  readonly token: Address;
  readonly maxPerTx: string;
  readonly dailyLimit: string;
  readonly maxTxPerDay: number;
  readonly allow1271: boolean;
  readonly validUntil: number;
}

export interface Account extends AccountRow {
  readonly sessions: readonly Session[];
  readonly caps: readonly { readonly asset: Address; readonly cap: string; readonly hook: Address }[];
}

export interface TokenMeta {
  readonly address: Address;
  readonly symbol: string;
  readonly decimals: number;
}

/** Read from the chain at `block`, not from the index. A null amount could not be read. */
export interface AccountLive {
  readonly block: number;
  readonly paused: boolean;
  readonly tokens: readonly (TokenMeta & { readonly balance: string })[];
  /** Spent in the trailing 24 hours, per cap (same order as `account.caps`) and per live session. */
  readonly capSpent: readonly (string | null)[];
  readonly sessionSpent: readonly ({ readonly amount: string; readonly count: number } | null)[];
}

export interface AccountResponse {
  readonly account: Account;
  readonly live: AccountLive;
}

export interface Provider {
  readonly marketplace: Address;
  readonly provider: Address;
  readonly signer: Address;
  readonly active: boolean;
  readonly jobs: number;
  readonly finalized: number;
  readonly slashed: number;
  readonly reclaimed: number;
  readonly earned: string;
  readonly slashedAmount: string;
}

export interface Payment {
  readonly id: Hex;
  readonly status: "settling" | "submitted" | "settled" | "failed";
  readonly network: string;
  readonly method: string;
  readonly asset: Address;
  readonly payer: Address;
  readonly payTo: Address;
  readonly amount: string;
  readonly transaction: Hex | null;
  readonly errorReason: string | null;
  readonly createdAt: string;
}

import type { Address, Hex } from "viem";
import {
  JOB_STATUSES,
  type Account,
  type AccountRow,
  type AsOf,
  type IndexedEvent,
  type Job,
  type JobDetail,
  type Payment,
  type Provider,
  type Rollback,
  type Session,
  type TokenMeta,
} from "./index-types";
import { int, obj, str, WireError } from "./parse";

/** Strict checks on indexer and facilitator answers: a page shows a checked value or an error, never a guess. */

type Obj = Record<string, unknown>;
const UNITS = /^[0-9]{1,78}$/;
const HASH = /^0x[0-9a-f]{64}$/;

/** Format only: the indexer sends checksummed addresses, and hashing them again would put keccak on every page. */
function addr(o: Obj, k: string): Address {
  const v = str(o, k);
  if (!/^0x[0-9a-fA-F]{40}$/.test(v)) throw new WireError(`${k}: not an address`);
  return v as Address;
}

function units(o: Obj, k: string): string {
  const v = str(o, k);
  if (!UNITS.test(v)) throw new WireError(`${k}: not an amount`);
  return v;
}

function hash(o: Obj, k: string): Hex {
  const v = str(o, k);
  if (!HASH.test(v)) throw new WireError(`${k}: not a hash`);
  return v as Hex;
}

function bool(o: Obj, k: string): boolean {
  const v = o[k];
  if (typeof v !== "boolean") throw new WireError(`${k}: not a boolean`);
  return v;
}

function oneOf<T extends string>(o: Obj, k: string, allowed: readonly T[]): T {
  const v = str(o, k);
  const found = allowed.find((a) => a === v);
  if (found === undefined) throw new WireError(`${k}: unknown value`);
  return found;
}

function opt<T>(o: Obj, k: string, parse: (o: Obj, k: string) => T): T | null {
  return o[k] === null || o[k] === undefined ? null : parse(o, k);
}

export function list<T>(v: unknown, key: string, parse: (v: unknown) => T): T[] {
  const items = obj(v, "response")[key];
  if (!Array.isArray(items)) throw new WireError(`${key}: not a list`);
  return items.map(parse);
}

export function parseAsOf(v: unknown): AsOf {
  const o = obj(v, "asOf");
  // block is start_block - 1 before anything is indexed, so -1 is possible
  if (typeof o.block !== "number" || typeof o.head !== "number") throw new WireError("asOf: no block");
  return { block: o.block, head: o.head, hash: opt(o, "hash", hash), time: int(o, "time") };
}

export function parseEvent(v: unknown): IndexedEvent {
  const o = obj(v, "event");
  return {
    seq: int(o, "seq"),
    block: int(o, "block"),
    time: int(o, "time"),
    tx: hash(o, "tx"),
    logIndex: int(o, "logIndex"),
    address: addr(o, "address"),
    contract: str(o, "contract"),
    name: str(o, "name"),
    args: obj(o.args, "args"),
  };
}

export function parseRollback(v: unknown): Rollback {
  const o = obj(v, "rollback");
  if (typeof o.toBlock !== "number" || !Number.isSafeInteger(o.toBlock)) throw new WireError("toBlock");
  return { toBlock: o.toBlock, reason: str(o, "reason"), events: int(o, "events") };
}

export function parseJob(v: unknown): Job {
  const o = obj(v, "job");
  return {
    seq: int(o, "seq"),
    marketplace: addr(o, "marketplace"),
    jobId: units(o, "jobId"),
    status: oneOf(o, "status", JOB_STATUSES),
    buyer: addr(o, "buyer"),
    provider: addr(o, "provider"),
    modelId: hash(o, "modelId"),
    inputHash: hash(o, "inputHash"),
    outputHash: opt(o, "outputHash", hash),
    price: units(o, "price"),
    collateral: units(o, "collateral"),
    providerAmount: opt(o, "providerAmount", units),
    fee: opt(o, "fee", units),
    deadline: int(o, "deadline"),
    finalizeAfter: opt(o, "finalizeAfter", int),
    challenger: opt(o, "challenger", addr),
    bond: opt(o, "bond", units),
    verdictDeadline: opt(o, "verdictDeadline", int),
    slashedAmount: opt(o, "slashedAmount", units),
    createdAt: int(o, "createdAt"),
    updatedAt: int(o, "updatedAt"),
    lastTx: hash(o, "lastTx"),
  };
}

export function parseJobDetail(v: unknown): JobDetail {
  return { ...parseJob(v), events: list(v, "events", parseEvent) };
}

export function parseAccountRow(v: unknown): AccountRow {
  const o = obj(v, "account");
  return { account: addr(o, "account"), paused: bool(o, "paused"), createdAt: int(o, "createdAt") };
}

function parseSession(v: unknown): Session {
  const o = obj(v, "session");
  const c = obj(o.config, "config");
  return {
    signer: addr(o, "signer"),
    validator: addr(o, "validator"),
    enabledTx: hash(o, "enabledTx"),
    state: oneOf(o, "state", ["active", "suspended", "scheduled", "expired", "revoked"]),
    token: addr(c, "token"),
    maxPerTx: units(c, "maxPerTx"),
    dailyLimit: units(c, "dailyLimit"),
    maxTxPerDay: Number(units(c, "maxTxPerDay")),
    allow1271: bool(c, "allow1271"),
    validUntil: Number(units(c, "validUntil")),
  };
}

export function parseAccount(v: unknown): Account {
  return {
    ...parseAccountRow(v),
    sessions: list(v, "sessions", parseSession),
    caps: list(v, "caps", (x) => {
      const c = obj(x, "cap");
      return { asset: addr(c, "asset"), cap: units(c, "cap"), hook: addr(c, "hook") };
    }),
  };
}

export function parseProvider(v: unknown): Provider {
  const o = obj(v, "provider");
  return {
    marketplace: addr(o, "marketplace"),
    provider: addr(o, "provider"),
    signer: addr(o, "signer"),
    active: bool(o, "active"),
    jobs: int(o, "jobs"),
    finalized: int(o, "finalized"),
    slashed: int(o, "slashed"),
    reclaimed: int(o, "reclaimed"),
    earned: units(o, "earned"),
    slashedAmount: units(o, "slashedAmount"),
  };
}

export function parseToken(v: unknown): TokenMeta {
  const o = obj(v, "token");
  const decimals = int(o, "decimals");
  if (decimals > 255) throw new WireError("decimals: too large");
  return { address: addr(o, "address"), symbol: str(o, "symbol"), decimals };
}

export function parsePayments(v: unknown): Payment[] {
  return list(v, "payments", (x) => {
    const o = obj(x, "payment");
    return {
      id: hash(o, "id"),
      status: oneOf(o, "status", ["settling", "submitted", "settled", "failed"]),
      network: str(o, "network"),
      method: str(o, "method"),
      asset: addr(o, "asset"),
      payer: addr(o, "payer"),
      payTo: addr(o, "payTo"),
      amount: units(o, "amount"),
      transaction: opt(o, "transaction", hash),
      errorReason: opt(o, "errorReason", str),
      createdAt: str(o, "createdAt"),
    };
  });
}

import type { Hex } from "viem";
import { RpcError } from "../common/jsonrpc.js";
import { REPUTATION, type Reputation } from "./reputation.js";
import { AA_ERRORS, type ValidatedOp } from "./validation.js";

export interface MempoolEntry {
  readonly hash: Hex;
  readonly v: ValidatedOp;
  readonly addedAt: number;
}

export interface MempoolLimits {
  readonly maxOps: number;
  readonly maxOpsPerUnstakedSender: number;
  readonly maxOpsPerUnstakedEntity: number;
}

/** Minimum fee increase for replacing an op with the same sender and nonce (both fee fields). */
export const REPLACEMENT_BUMP_PERCENT = 10n;

const key = (sender: string, nonce: bigint): string => `${sender.toLowerCase()}:${nonce.toString()}`;
const lower = (a: string | undefined): string | undefined => a?.toLowerCase();

/**
 * Validated user operations waiting for a bundle. Enforces: replacement by fee bump only, per-sender and
 * per-entity counts (staked entities are not limited), throttled / banned entities, and that no op uses another
 * pending op's sender as its factory or paymaster (or the reverse), so one op cannot invalidate another (ERC-7562).
 */
export class Mempool {
  private readonly byKey = new Map<string, MempoolEntry>();
  private readonly byHash = new Map<string, MempoolEntry>();

  constructor(
    private readonly limits: MempoolLimits,
    private readonly reputation: Reputation,
  ) {}

  get size(): number {
    return this.byHash.size;
  }

  get(hash: Hex): MempoolEntry | undefined {
    return this.byHash.get(hash.toLowerCase());
  }

  entries(): MempoolEntry[] {
    return [...this.byHash.values()];
  }

  /** Checks that need no simulation, so a banned entity or a too-cheap replacement fails fast. */
  precheck(v: Pick<ValidatedOp, "op" | "entities">): void {
    for (const a of [v.entities.sender, v.entities.factory, v.entities.paymaster]) {
      if (a !== undefined && this.reputation.status(a) === "banned")
        throw new RpcError(AA_ERRORS.bannedOrThrottled, `entity ${a} is banned`);
    }
    const existing = this.byKey.get(key(v.op.sender, v.op.nonce));
    if (existing !== undefined) {
      const o = existing.v.op;
      const bumped = (x: bigint): bigint => (x * (100n + REPLACEMENT_BUMP_PERCENT) + 99n) / 100n;
      if (
        v.op.maxFeePerGas < bumped(o.maxFeePerGas) ||
        v.op.maxPriorityFeePerGas < bumped(o.maxPriorityFeePerGas)
      )
        throw new RpcError(
          AA_ERRORS.invalidFields,
          `replacement underpriced: both fees must rise by at least ${REPLACEMENT_BUMP_PERCENT}%`,
        );
    }
  }

  add(hash: Hex, v: ValidatedOp, now = Date.now()): { replaced?: Hex } {
    this.precheck(v);
    const k = key(v.op.sender, v.op.nonce);
    const existing = this.byKey.get(k);
    const others = this.entries().filter((e) => e !== existing);
    if (existing === undefined && this.byHash.size >= this.limits.maxOps)
      throw new RpcError(AA_ERRORS.bannedOrThrottled, "mempool full");

    const sender = v.entities.sender.toLowerCase();
    const entitiesOf = (e: ValidatedOp): string[] =>
      [lower(e.entities.factory), lower(e.entities.paymaster)].filter((x): x is string => x !== undefined);
    for (const e of others) {
      if (entitiesOf(e.v).includes(sender))
        throw new RpcError(AA_ERRORS.bannedOpcode, "sender is a factory or paymaster of a pending op");
      if (entitiesOf(v).includes(e.v.entities.sender.toLowerCase()))
        throw new RpcError(AA_ERRORS.bannedOpcode, "factory or paymaster is the sender of a pending op");
    }

    const senderCount = others.filter((e) => e.v.entities.sender.toLowerCase() === sender).length;
    if (!v.stakedSender && senderCount >= this.limits.maxOpsPerUnstakedSender)
      throw new RpcError(
        AA_ERRORS.bannedOrThrottled,
        `sender has ${senderCount} pending ops (unstaked limit)`,
      );
    const checkEntity = (addr: string | undefined, staked: boolean): void => {
      if (addr === undefined) return;
      const a = addr.toLowerCase();
      const n = others.filter((e) => entitiesOf(e.v).includes(a)).length;
      const status = this.reputation.status(a);
      if (status === "throttled" && n >= REPUTATION.THROTTLED_ENTITY_MEMPOOL_COUNT)
        throw new RpcError(AA_ERRORS.bannedOrThrottled, `entity ${addr} is throttled`);
      if (!staked && n >= this.limits.maxOpsPerUnstakedEntity)
        throw new RpcError(AA_ERRORS.bannedOrThrottled, `unstaked entity ${addr} has too many pending ops`);
    };
    checkEntity(v.entities.factory, v.stakedFactory);
    checkEntity(v.entities.paymaster, v.stakedPaymaster);

    if (existing !== undefined) this.byHash.delete(existing.hash.toLowerCase());
    const entry: MempoolEntry = { hash, v, addedAt: now };
    this.byKey.set(k, entry);
    this.byHash.set(hash.toLowerCase(), entry);
    for (const a of [v.entities.sender, v.entities.factory, v.entities.paymaster])
      if (a !== undefined) this.reputation.seen(a);
    return existing === undefined ? {} : { replaced: existing.hash };
  }

  remove(hash: Hex): MempoolEntry | undefined {
    const e = this.byHash.get(hash.toLowerCase());
    if (e === undefined) return undefined;
    this.byHash.delete(hash.toLowerCase());
    this.byKey.delete(key(e.v.op.sender, e.v.op.nonce));
    return e;
  }

  /** Bundle candidates: each sender's lowest-nonce op, highest priority fee first (ties: oldest first). */
  candidates(): MempoolEntry[] {
    const first = new Map<string, MempoolEntry>();
    for (const e of this.byHash.values()) {
      const s = e.v.entities.sender.toLowerCase();
      const cur = first.get(s);
      if (cur === undefined || e.v.op.nonce < cur.v.op.nonce) first.set(s, e);
    }
    return [...first.values()].sort((a, b) => {
      const pa = a.v.op.maxPriorityFeePerGas;
      const pb = b.v.op.maxPriorityFeePerGas;
      return pa === pb ? a.addedAt - b.addedAt : pa > pb ? -1 : 1;
    });
  }

  clear(): void {
    this.byKey.clear();
    this.byHash.clear();
  }
}

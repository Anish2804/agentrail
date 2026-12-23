/**
 * What the bundler must not lose in a restart (ADR-058): the ops it accepted (the caller holds a hash and waits for a
 * receipt) and the reputation of entities (a ban must outlive the process). One bundler per executor key: the store is
 * not shared between instances.
 */
import type { Hex } from "viem";
import { formatUserOperationRequest } from "viem/account-abstraction";
import type { UserOp } from "@agentrail/sdk";
import type { Logger } from "../common/jsonrpc.js";
import { RpcError } from "../common/jsonrpc.js";
import type { Redis } from "../common/redis.js";
import { parseRpcUserOp } from "../common/userop.js";
import type { Mempool } from "./mempool.js";
import type { Reputation, ReputationEntry } from "./reputation.js";
import type { UserOpValidator } from "./validation.js";

export interface SavedOp {
  readonly hash: Hex;
  readonly op: UserOp;
  readonly addedAt: number;
}

export interface SavedReputation {
  readonly entries: readonly ReputationEntry[];
  /** When the counters last decayed, in ms. */
  readonly decayedAt: number;
}

export interface PoolStore {
  put(op: SavedOp): Promise<void>;
  remove(hashes: readonly Hex[]): Promise<void>;
  ops(): Promise<SavedOp[]>;
  saveReputation(r: SavedReputation): Promise<void>;
  reputation(): Promise<SavedReputation | undefined>;
}

export const encodeOp = (o: SavedOp): string =>
  JSON.stringify({ op: formatUserOperationRequest(o.op), addedAt: o.addedAt });

export function decodeOp(hash: Hex, raw: string): SavedOp {
  const w = JSON.parse(raw) as { op: unknown; addedAt: number };
  return { hash, op: parseRpcUserOp(w.op, true), addedAt: w.addedAt };
}

export class RedisPoolStore implements PoolStore {
  constructor(
    private readonly redis: Redis,
    private readonly prefix: string,
  ) {}

  async put(op: SavedOp): Promise<void> {
    await this.redis.hSet(`${this.prefix}:ops`, op.hash, encodeOp(op));
  }

  async remove(hashes: readonly Hex[]): Promise<void> {
    if (hashes.length > 0) await this.redis.hDel(`${this.prefix}:ops`, [...hashes]);
  }

  async ops(): Promise<SavedOp[]> {
    const all = await this.redis.hGetAll(`${this.prefix}:ops`);
    return Object.entries(all)
      .map(([hash, raw]) => decodeOp(hash as Hex, raw))
      .sort((a, b) => a.addedAt - b.addedAt);
  }

  async saveReputation(r: SavedReputation): Promise<void> {
    await this.redis.set(`${this.prefix}:reputation`, JSON.stringify(r));
  }

  async reputation(): Promise<SavedReputation | undefined> {
    const raw = await this.redis.get(`${this.prefix}:reputation`);
    return raw === null ? undefined : (JSON.parse(raw) as SavedReputation);
  }
}

const HOUR = 3_600_000;

/** Keeps the store equal to the mempool and the reputation, and fills both from it at the start. */
export class Persistence {
  /** Saved ops; those whose `put` has not returned yet are not in the mempool either and must not be removed. */
  readonly #saved = new Set<Hex>();
  readonly #writing = new Set<Hex>();
  #reputation = "";
  #decayedAt = Date.now();

  constructor(
    private readonly store: PoolStore,
    private readonly mempool: Mempool,
    private readonly reputation: Reputation,
    private readonly log: Logger,
  ) {}

  /** Before the op enters the mempool and the caller gets its hash. If this fails, the op is not accepted. */
  async accept(hash: Hex, op: UserOp, addedAt: number): Promise<void> {
    this.#writing.add(hash);
    try {
      await this.store.put({ hash, op, addedAt });
    } finally {
      this.#writing.delete(hash);
      this.#saved.add(hash);
    }
  }

  /**
   * Every saved op is validated again: the chain has moved on. One that was mined or has expired is refused and
   * forgotten; if the node cannot be asked, this throws and nothing is lost.
   */
  async restore(validator: Pick<UserOpValidator, "validate">): Promise<void> {
    const saved = await this.store.reputation();
    if (saved !== undefined) {
      this.#decayedAt = saved.decayedAt;
      this.reputation.load(saved.entries);
      this.decay();
    }
    const before = this.reputation.dump();
    let kept = 0;
    const ops = await this.store.ops();
    for (const { hash, op, addedAt } of ops) {
      this.#saved.add(hash);
      try {
        this.mempool.add(hash, await validator.validate(op), addedAt);
        kept++;
      } catch (e) {
        if (!(e instanceof RpcError)) throw e;
        this.log("op_not_restored", { userOpHash: hash, reason: e.message });
      }
    }
    this.reputation.load(before); // these ops were counted when they first came in
    await this.sync();
    this.log("restored", { ops: kept, refused: ops.length - kept, entities: before.length });
  }

  /** Forgets ops that left the mempool and saves the reputation if it changed. */
  async sync(): Promise<void> {
    const gone = [...this.#saved].filter((h) => this.mempool.get(h) === undefined && !this.#writing.has(h));
    await this.store.remove(gone);
    for (const h of gone) this.#saved.delete(h);
    const entries = this.reputation.dump().map(({ address, opsSeen, opsIncluded }) => ({
      address,
      opsSeen,
      opsIncluded,
    }));
    const next: SavedReputation = { entries, decayedAt: this.#decayedAt };
    const text = JSON.stringify(next);
    if (text === this.#reputation) return;
    await this.store.saveReputation(next);
    this.#reputation = text;
  }

  /** One decay per full hour since the last one, also for hours in which the bundler was down. */
  decay(now = Date.now()): void {
    const hours = Math.max(0, Math.floor((now - this.#decayedAt) / HOUR));
    // after 30 days every counter has reached zero
    for (let i = 0; i < Math.min(hours, 720); i++) this.reputation.decay();
    this.#decayedAt += hours * HOUR;
  }
}

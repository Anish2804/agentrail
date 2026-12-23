/**
 * What the sponsor must remember across restarts and share between instances (ADR-058): per sender, the ops it
 * sponsored lately (rate limit), its cooldown, and the sponsorships that may still be mined (T10 mirror); and how far
 * the chain has been searched for failed ops. One JSON record per sender, changed only under that sender's lock.
 */
import { randomUUID } from "node:crypto";
import type { Address } from "viem";
import type { Redis } from "../common/redis.js";
import { EMPTY, type SenderState } from "./policy.js";

export interface SponsorStore {
  read(sender: Address): Promise<SenderState>;
  /** Read, change, write as one step: no other change of this sender's record happens in between. */
  update<T>(sender: Address, change: (s: SenderState) => { state: SenderState; result: T }): Promise<T>;
  cursor(): Promise<bigint | undefined>;
  setCursor(block: bigint): Promise<void>;
}

/** The record is not available, so nothing can be sponsored. */
export class StoreError extends Error {}

interface Wire {
  readonly hits: number[];
  readonly coolUntil: number;
  readonly pending: { session: string; nonce: string; spend: string; expiresAt: number }[];
}

export function encodeState(s: SenderState): string {
  const wire: Wire = {
    hits: [...s.hits],
    coolUntil: s.coolUntil,
    pending: s.pending.map((p) => ({ ...p, nonce: p.nonce.toString(), spend: p.spend.toString() })),
  };
  return JSON.stringify(wire);
}

export function decodeState(raw: string): SenderState {
  const w = JSON.parse(raw) as Wire;
  return {
    hits: w.hits,
    coolUntil: w.coolUntil,
    pending: w.pending.map((p) => ({ ...p, nonce: BigInt(p.nonce), spend: BigInt(p.spend) })),
  };
}

/** For tests: same behaviour, nothing survives the process. */
export class MemoryStore implements SponsorStore {
  readonly #records = new Map<string, string>();
  #cursor: bigint | undefined;

  read(sender: Address): Promise<SenderState> {
    const raw = this.#records.get(sender.toLowerCase());
    return Promise.resolve(raw === undefined ? EMPTY : decodeState(raw));
  }

  async update<T>(
    sender: Address,
    change: (s: SenderState) => { state: SenderState; result: T },
  ): Promise<T> {
    const raw = this.#records.get(sender.toLowerCase());
    const { state, result } = change(raw === undefined ? EMPTY : decodeState(raw));
    this.#records.set(sender.toLowerCase(), encodeState(state));
    return Promise.resolve(result);
  }

  cursor(): Promise<bigint | undefined> {
    return Promise.resolve(this.#cursor);
  }

  setCursor(block: bigint): Promise<void> {
    this.#cursor = block;
    return Promise.resolve();
  }
}

const LOCK_MS = 5_000;
const WAIT_MS = 3_000;
const RETRY_MS = 25;
/** Longer than the day window of the rate limit and the longest cooldown (7 days). */
const KEEP_SECONDS = 8 * 86_400;

// A holder that was too slow has lost the lock, and then writes nothing.
const WRITE = `if redis.call('GET', KEYS[1]) ~= ARGV[1] then return 0 end
redis.call('SET', KEYS[2], ARGV[2], 'EX', ARGV[3])
return 1`;
const UNLOCK = `if redis.call('GET', KEYS[1]) == ARGV[1] then return redis.call('DEL', KEYS[1]) end return 0`;

export class RedisStore implements SponsorStore {
  constructor(
    private readonly redis: Redis,
    /** One namespace per chain and paymaster. */
    private readonly prefix: string,
  ) {}

  async read(sender: Address): Promise<SenderState> {
    return this.#parse(await this.redis.get(this.#key("sender", sender)));
  }

  async update<T>(
    sender: Address,
    change: (s: SenderState) => { state: SenderState; result: T },
  ): Promise<T> {
    const lock = this.#key("lock", sender);
    const token = randomUUID();
    const deadline = Date.now() + WAIT_MS;
    while (
      (await this.redis.set(lock, token, { condition: "NX", expiration: { type: "PX", value: LOCK_MS } })) ===
      null
    ) {
      if (Date.now() > deadline) throw new StoreError("sender is busy, try again");
      await new Promise((r) => setTimeout(r, RETRY_MS));
    }
    try {
      const { state, result } = change(await this.read(sender));
      const written = await this.redis.eval(WRITE, {
        keys: [lock, this.#key("sender", sender)],
        arguments: [token, encodeState(state), String(KEEP_SECONDS)],
      });
      if (written !== 1) throw new StoreError("lost the sender's lock, nothing recorded");
      return result;
    } finally {
      // If this fails the lock expires by itself.
      await this.redis.eval(UNLOCK, { keys: [lock], arguments: [token] }).catch(() => undefined);
    }
  }

  async cursor(): Promise<bigint | undefined> {
    const raw = await this.redis.get(`${this.prefix}:cursor`);
    return raw === null ? undefined : BigInt(raw);
  }

  async setCursor(block: bigint): Promise<void> {
    await this.redis.set(`${this.prefix}:cursor`, block.toString());
  }

  #key(kind: string, sender: Address): string {
    return `${this.prefix}:${kind}:${sender.toLowerCase()}`;
  }

  #parse(raw: string | null): SenderState {
    return raw === null ? EMPTY : decodeState(raw);
  }
}

/**
 * Entity reputation (ERC-7562 "Reputation scoring and throttling/banning"). Per address: opsSeen (ops that passed
 * validation and entered the mempool) and opsIncluded (ops seen on-chain in our bundles). Status:
 *   maxSeen = opsSeen / MIN_INCLUSION_RATE_DENOMINATOR
 *   banned    if maxSeen > opsIncluded + BAN_SLACK
 *   throttled if maxSeen > opsIncluded + THROTTLING_SLACK
 * Counters decay hourly (x 23/24). An entity blamed for a failed bundle (FailedOp AA1x factory / AA3x paymaster after
 * a successful simulation) is banned at once (opsSeen = 10000, opsIncluded = 0).
 */
export const REPUTATION = {
  MIN_INCLUSION_RATE_DENOMINATOR: 10,
  THROTTLING_SLACK: 10,
  BAN_SLACK: 50,
  /** ops of a throttled entity allowed in the mempool at once */
  THROTTLED_ENTITY_MEMPOOL_COUNT: 4,
} as const;

export type ReputationStatus = "ok" | "throttled" | "banned";

export interface ReputationEntry {
  address: string;
  opsSeen: number;
  opsIncluded: number;
}

export class Reputation {
  private readonly entries = new Map<string, ReputationEntry>();
  private readonly whitelist = new Set<string>();

  constructor(whitelist: readonly string[] = []) {
    for (const a of whitelist) this.whitelist.add(a.toLowerCase());
  }

  private entry(address: string): ReputationEntry {
    const k = address.toLowerCase();
    let e = this.entries.get(k);
    if (e === undefined) {
      e = { address: k, opsSeen: 0, opsIncluded: 0 };
      this.entries.set(k, e);
    }
    return e;
  }

  status(address: string): ReputationStatus {
    const k = address.toLowerCase();
    if (this.whitelist.has(k)) return "ok";
    const e = this.entries.get(k);
    if (e === undefined) return "ok";
    const maxSeen = Math.floor(e.opsSeen / REPUTATION.MIN_INCLUSION_RATE_DENOMINATOR);
    if (maxSeen > e.opsIncluded + REPUTATION.BAN_SLACK) return "banned";
    if (maxSeen > e.opsIncluded + REPUTATION.THROTTLING_SLACK) return "throttled";
    return "ok";
  }

  seen(address: string): void {
    this.entry(address).opsSeen++;
  }

  included(address: string): void {
    this.entry(address).opsIncluded++;
  }

  /** The entity caused a bundle to fail after its op simulated fine: ban it. */
  crashed(address: string): void {
    const e = this.entry(address);
    e.opsSeen = 10_000;
    e.opsIncluded = 0;
  }

  /** Hourly decay; entries that reach zero are dropped. */
  decay(): void {
    for (const [k, e] of this.entries) {
      e.opsSeen = Math.floor((e.opsSeen * 23) / 24);
      e.opsIncluded = Math.floor((e.opsIncluded * 23) / 24);
      if (e.opsSeen === 0 && e.opsIncluded === 0) this.entries.delete(k);
    }
  }

  set(entry: ReputationEntry): void {
    this.entries.set(entry.address.toLowerCase(), { ...entry, address: entry.address.toLowerCase() });
  }

  /** Replaces all entries. */
  load(entries: readonly ReputationEntry[]): void {
    this.entries.clear();
    for (const { address, opsSeen, opsIncluded } of entries) this.set({ address, opsSeen, opsIncluded });
  }

  dump(): (ReputationEntry & { status: ReputationStatus })[] {
    return [...this.entries.values()].map((e) => ({ ...e, status: this.status(e.address) }));
  }

  clear(): void {
    this.entries.clear();
  }
}

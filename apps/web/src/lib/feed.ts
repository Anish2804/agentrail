import type { AsOf, IndexedEvent, Rollback } from "./index-types";
import { parseAsOf, parseEvent, parseRollback } from "./index-wire";

/** What the page knows from the live stream. Pure, so a reorg can be tested without a browser. */
export interface Feed {
  /** Newest first, at most `KEEP`. */
  readonly events: readonly IndexedEvent[];
  readonly tip: AsOf | null;
  readonly rollback: Rollback | null;
  /** Changes whenever indexed data changed: lists re-read when it does. */
  readonly version: number;
}

export const KEEP = 200;
export const emptyFeed: Feed = { events: [], tip: null, rollback: null, version: 0 };

export type FeedMessage =
  | { readonly kind: "start"; readonly events: readonly IndexedEvent[]; readonly tip: AsOf }
  | { readonly kind: "event"; readonly event: IndexedEvent }
  | { readonly kind: "rollback"; readonly rollback: Rollback }
  | { readonly kind: "tip"; readonly tip: AsOf };

export function parseMessage(kind: "event" | "rollback" | "tip", data: string): FeedMessage {
  const v: unknown = JSON.parse(data);
  if (kind === "event") return { kind, event: parseEvent(v) };
  if (kind === "rollback") return { kind, rollback: parseRollback(v) };
  return { kind, tip: parseAsOf(v) };
}

export function reduceFeed(f: Feed, m: FeedMessage): Feed {
  switch (m.kind) {
    case "start":
      return { events: m.events.slice(0, KEEP), tip: m.tip, rollback: null, version: f.version + 1 };
    case "event":
      if (f.events.some((e) => e.seq === m.event.seq)) return f; // sent again after a reconnect
      return { ...f, events: [m.event, ...f.events].slice(0, KEEP), version: f.version + 1 };
    case "rollback":
      return {
        ...f,
        events: f.events.filter((e) => e.block <= m.rollback.toBlock),
        rollback: m.rollback,
        version: f.version + 1,
      };
    case "tip":
      return { ...f, tip: m.tip };
  }
}

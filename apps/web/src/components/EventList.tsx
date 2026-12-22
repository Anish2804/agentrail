"use client";
import Link from "next/link";
import { describe } from "../lib/describe";
import { shortAddress } from "../lib/format";
import type { IndexedEvent } from "../lib/index-types";
import { StatusIcon } from "./StatusPill";
import { RelativeTime, TokenAmount, TxHash } from "./values";

/** On-chain events in plain words. `liveAfter`: events with a higher seq arrived while the page was open. */
export function EventList({
  events,
  liveAfter,
  label,
}: {
  events: readonly IndexedEvent[];
  liveAfter?: number;
  label: string;
}) {
  return (
    <ul
      aria-label={label}
      className="divide-y divide-border-subtle rounded-md border border-border-default bg-bg-surface-1"
    >
      {events.map((e) => {
        const d = describe(e);
        const fresh = liveAfter !== undefined && e.seq > liveAfter;
        return (
          <li
            key={e.seq}
            data-testid="event"
            data-event={`${e.contract}.${e.name}`}
            data-seq={e.seq}
            data-tx={e.tx}
            className={`flex flex-wrap items-center gap-x-4 gap-y-1 px-4 py-3 ${fresh ? "row-new" : ""}`}
          >
            <StatusIcon kind={d.tone} />
            <div className="min-w-0 flex-1 basis-60">
              {d.href === null ? (
                <span className="text-sm text-text-primary">{d.title}</span>
              ) : (
                <Link className="text-sm text-text-primary underline-offset-4 hover:underline" href={d.href}>
                  {d.title}
                </Link>
              )}
              {d.parties.length > 0 && (
                <p className="flex flex-wrap gap-x-3 text-xs text-text-secondary">
                  {d.parties.map((p) => (
                    <span key={p.label}>
                      {p.label}{" "}
                      <span className="font-mono" title={p.address}>
                        {shortAddress(p.address)}
                      </span>
                    </span>
                  ))}
                </p>
              )}
            </div>
            {d.amount !== null && (
              <span className="text-sm">
                <TokenAmount value={d.amount.value} of={d.amount.of} />
              </span>
            )}
            <span className="flex items-center gap-3 text-sm">
              <RelativeTime at={e.time} />
              <TxHash tx={e.tx} />
            </span>
          </li>
        );
      })}
    </ul>
  );
}

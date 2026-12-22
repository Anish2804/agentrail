"use client";
import { pageMessages } from "../lib/messages-pages";
import { AddressChip } from "../components/AddressChip";
import { DataTable } from "../components/DataTable";
import { PageHeader } from "../components/layout";
import { EmptyState, Loaded } from "../components/states";
import { StatusPill } from "../components/StatusPill";
import { useRead } from "../components/useRead";
import { TokenAmount } from "../components/values";
import type { Provider } from "../lib/index-types";
import { list, parseProvider } from "../lib/index-wire";

const m = pageMessages.providers;

const count = (head: string, key: "jobs" | "finalized" | "reclaimed" | "slashed") => ({
  head,
  align: "right" as const,
  cell: (r: Provider) => <span className="numeric">{r[key]}</span>,
});

export function ProvidersView() {
  const read = useRead("/api/index/providers?limit=200", (v) => list(v, "providers", parseProvider));
  return (
    <>
      <PageHeader title={m.title} subtitle={m.subtitle} />
      <Loaded read={read}>
        {(rows) =>
          rows.length === 0 ? (
            <EmptyState title={m.empty} hint={m.emptyHint} />
          ) : (
            <DataTable
              label={m.title}
              rows={rows}
              rowKey={(r) => `${r.marketplace}-${r.provider}`}
              rowProps={(r) => ({ "data-provider": r.provider, "data-slashed": String(r.slashed) })}
              columns={[
                { head: m.provider, cell: (r) => <AddressChip address={r.provider} label={m.provider} /> },
                {
                  head: m.state,
                  cell: (r) => (
                    <StatusPill
                      kind={r.active ? "allow" : "pending"}
                      label={r.active ? m.active : m.inactive}
                    />
                  ),
                },
                count(m.jobs, "jobs"),
                count(m.paid, "finalized"),
                count(m.refunded, "reclaimed"),
                count(m.slashed, "slashed"),
                {
                  head: m.earned,
                  align: "right",
                  cell: (r) => <TokenAmount value={r.earned} of={r.marketplace} />,
                },
                {
                  head: m.lost,
                  align: "right",
                  cell: (r) => <TokenAmount value={r.slashedAmount} of={r.marketplace} />,
                },
              ]}
            />
          )
        }
      </Loaded>
    </>
  );
}

"use client";
import { pageMessages } from "../lib/messages-pages";
import { AddressChip } from "../components/AddressChip";
import { DataTable } from "../components/DataTable";
import { PageHeader } from "../components/layout";
import { EmptyState, Loaded } from "../components/states";
import { StatusPill } from "../components/StatusPill";
import { useRead } from "../components/useRead";
import { AccountLink, TokenAmount, TxHash } from "../components/values";
import type { Payment } from "../lib/index-types";
import { parsePayments } from "../lib/index-wire";

const m = pageMessages.payments;
const POLL_MS = 2_000;

const KIND = {
  settling: "pending",
  submitted: "pending",
  settled: "allow",
  failed: "block",
} as const satisfies Record<Payment["status"], string>;

export function PaymentsView() {
  const read = useRead("/api/payments", parsePayments, POLL_MS);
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
              rowKey={(r) => r.id}
              rowProps={(r) => ({ "data-status": r.status, "data-tx": r.transaction ?? "" })}
              columns={[
                {
                  head: m.status,
                  cell: (r) => (
                    <span title={r.errorReason ?? m.source}>
                      <StatusPill kind={KIND[r.status]} label={m.states[r.status]} />
                    </span>
                  ),
                },
                {
                  head: m.amount,
                  align: "right",
                  cell: (r) => <TokenAmount value={r.amount} of={r.asset} />,
                },
                { head: m.payer, cell: (r) => <AccountLink address={r.payer} /> },
                { head: m.payTo, cell: (r) => <AddressChip address={r.payTo} label={m.payTo} /> },
                {
                  head: m.created,
                  // the facilitator's clock, not the chain's: an absolute time
                  cell: (r) => (
                    <time dateTime={r.createdAt} className="numeric text-text-secondary">
                      {new Date(r.createdAt).toLocaleString("en-GB")}
                    </time>
                  ),
                },
                {
                  head: m.transaction,
                  cell: (r) => (r.transaction === null ? m.none : <TxHash tx={r.transaction} />),
                },
              ]}
            />
          )
        }
      </Loaded>
    </>
  );
}

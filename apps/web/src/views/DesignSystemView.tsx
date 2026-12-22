"use client";
import { pageMessages } from "../lib/messages-pages";
import { useState } from "react";
import { AddressChip } from "../components/AddressChip";
import { Button } from "../components/Button";
import { DataTable } from "../components/DataTable";
import { Checkbox, Input, Select, Textarea } from "../components/Field";
import { Dialog } from "../components/Dialog";
import { useChainNow } from "../components/IndexProvider";
import { Card, Facts, PageHeader, Section } from "../components/layout";
import { PolicyRail, StepRail } from "../components/rails";
import { EmptyState, ErrorState, Skeleton } from "../components/states";
import { StatusPill } from "../components/StatusPill";
import { AmountCell, RelativeTime, TxHash } from "../components/values";
import type { TokenMeta } from "../lib/index-types";

const m = pageMessages.designSystem;
const token: TokenMeta = {
  address: "0x1111111111111111111111111111111111111111",
  symbol: "USDC",
  decimals: 6,
};
const sampleTx = `0x${"ab".repeat(32)}`;
const swatches = [
  ["bg-canvas", "bg-bg-canvas"],
  ["bg-surface-1", "bg-bg-surface-1"],
  ["bg-surface-2", "bg-bg-surface-2"],
  ["bg-surface-3", "bg-bg-surface-3"],
  ["bg-inset", "bg-bg-inset"],
  ["accent", "bg-accent"],
  ["allow", "bg-allow"],
  ["block", "bg-block"],
  ["pending", "bg-pending"],
  ["info", "bg-info"],
  ["danger-solid", "bg-danger-solid"],
] as const;

export function DesignSystemView() {
  const now = useChainNow();
  const [dialog, setDialog] = useState(false);
  return (
    <>
      <PageHeader title={m.title} subtitle={m.subtitle} />
      <Section title="Color">
        <ul className="grid grid-cols-2 gap-3 sm:grid-cols-4 lg:grid-cols-6">
          {swatches.map(([name, cls]) => (
            <li key={name} className="text-xs text-text-secondary">
              <span className={`mb-1 block h-10 rounded-sm border border-border-default ${cls}`} />
              {name}
            </li>
          ))}
        </ul>
      </Section>
      <Section title="Type">
        <p className="font-display text-3xl font-semibold tracking-tight">Guardrails you can see</p>
        <p className="mt-2 text-base">Interface text in Inter, 14px.</p>
        <p className="mt-2 font-mono text-sm">0x1111 mono for addresses and hashes</p>
      </Section>
      <Section title="Button">
        <div className="flex flex-wrap items-center gap-3">
          {(["primary", "secondary", "ghost", "danger"] as const).map((v) => (
            <Button key={v} variant={v}>
              {v}
            </Button>
          ))}
          {(["sm", "md", "lg"] as const).map((s) => (
            <Button key={s} size={s}>
              {s}
            </Button>
          ))}
          <Button disabled>disabled</Button>
          <Button variant="primary" loading>
            loading
          </Button>
        </div>
      </Section>
      <Section title="Input, Select, Textarea, Checkbox">
        <div className="flex flex-wrap items-start gap-4">
          <Input label="Daily limit" defaultValue="5.00" />
          <Input label="Recipient" defaultValue="0x12" error="That isn't a valid address." />
          <Input label="Disabled" defaultValue="5.00" disabled />
          <Input label="With a hint" hint="What to enter." />
          <Textarea label="May pay" hint="One address per line." defaultValue={token.address} />
          <Checkbox label="May pay with x402" defaultChecked />
          <Select
            label="Status"
            options={[
              ["", "All"],
              ["paid", "Paid"],
            ]}
          />
        </div>
      </Section>
      <Section title="StatusPill">
        <div className="flex flex-wrap gap-3">
          <StatusPill kind="allow" label="Allowed" />
          <StatusPill kind="block" label="Blocked" />
          <StatusPill kind="pending" label="Pending" />
          <StatusPill kind="info" label="Info" />
        </div>
      </Section>
      <Section title="Dialog">
        <Button
          onClick={() => {
            setDialog(true);
          }}
        >
          Open dialog
        </Button>
        {dialog && (
          <Dialog
            title="Example dialog"
            onClose={() => {
              setDialog(false);
            }}
          >
            <p className="mt-4 text-sm text-text-secondary">
              Escape closes it and focus returns to the button.
            </p>
          </Dialog>
        )}
      </Section>
      <Section title="Values">
        <Card>
          <Facts
            items={[
              ["AmountCell", <AmountCell key="a" value="1250500000" token={token} />],
              ["AmountCell, unknown token", <AmountCell key="u" value="1250500000" token={null} />],
              ["AddressChip", <AddressChip key="c" address={token.address} label="example address" />],
              ["TxHash", <TxHash key="t" tx={sampleTx} />],
              ["RelativeTime", <RelativeTime key="r" at={now - 125} />],
            ]}
          />
        </Card>
      </Section>
      <Section title="PolicyRail">
        <Card className="space-y-5">
          <PolicyRail label="Within the limit" spent="1250000" limit="5000000" token={token} />
          <PolicyRail label="Close to the limit" spent="4500000" limit="5000000" token={token} />
          <PolicyRail label="At the limit" spent="5000000" limit="5000000" token={token} />
          <PolicyRail label="Unreadable" spent={null} limit="5000000" token={token} />
        </Card>
      </Section>
      <Section title="StepRail">
        <Card>
          <StepRail
            steps={[
              { label: "Done", state: "done", at: now - 90, tx: sampleTx },
              { label: "Failed", state: "failed", at: now - 30, tx: sampleTx },
              { label: "Waiting", state: "current", at: now + 300, tx: null, until: "ends" },
            ]}
          />
        </Card>
      </Section>
      <Section title="DataTable">
        <DataTable
          label="Example table"
          rows={[
            { id: "1", amount: "250000" },
            { id: "2", amount: "1000000" },
          ]}
          rowKey={(r) => r.id}
          columns={[
            { head: "Row", cell: (r) => r.id },
            { head: "Amount", align: "right", cell: (r) => <AmountCell value={r.amount} token={token} /> },
          ]}
        />
      </Section>
      <Section title="Loading, empty, failed">
        <div className="space-y-4">
          <Skeleton rows={2} />
          <EmptyState title="Nothing here yet." hint="What will show up here, and what makes it appear." />
          <ErrorState code="rpc_unreachable" onRetry={() => undefined} />
        </div>
      </Section>
    </>
  );
}

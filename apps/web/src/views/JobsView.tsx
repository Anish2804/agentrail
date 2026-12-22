"use client";
import { pageMessages } from "../lib/messages-pages";
import Link from "next/link";
import { useState } from "react";
import { AddressChip } from "../components/AddressChip";
import { DataTable } from "../components/DataTable";
import { Select } from "../components/Field";
import { PageHeader } from "../components/layout";
import { EmptyState, Loaded } from "../components/states";
import { StatusPill } from "../components/StatusPill";
import { useRead } from "../components/useRead";
import { AccountLink, RelativeTime, TokenAmount } from "../components/values";
import { JOB_STATUSES } from "../lib/index-types";
import { list, parseJob } from "../lib/index-wire";
import { JOB_TONE, modelName } from "../lib/jobs";
import { ListFooter, PAGE } from "./ListFooter";

const m = pageMessages.jobs;

export function JobsView() {
  const [status, setStatus] = useState("");
  const [limit, setLimit] = useState(PAGE);
  const where = status === "" ? "" : `&status=${status}`;
  const read = useRead(`/api/index/jobs?limit=${limit}${where}`, (v) => list(v, "jobs", parseJob));
  return (
    <>
      <PageHeader title={m.title} subtitle={m.subtitle}>
        <Select
          label={m.status}
          value={status}
          data-testid="job-status"
          onChange={(e) => {
            setStatus(e.target.value);
          }}
          options={[
            ["", m.all] as const,
            ...JOB_STATUSES.map((s) => [s, pageMessages.jobStatus[s]] as const),
          ]}
        />
      </PageHeader>
      <Loaded read={read}>
        {(rows) =>
          rows.length === 0 ? (
            <EmptyState title={m.empty} hint={m.emptyHint} />
          ) : (
            <>
              <DataTable
                label={m.title}
                rows={rows}
                rowKey={(r) => `${r.marketplace}-${r.jobId}`}
                rowProps={(r) => ({ "data-job": r.jobId, "data-status": r.status })}
                columns={[
                  {
                    head: m.job,
                    cell: (r) => (
                      <Link
                        className="text-accent hover:text-accent-hover"
                        href={`/jobs/${r.marketplace}/${r.jobId}`}
                      >
                        #{r.jobId}
                      </Link>
                    ),
                  },
                  {
                    head: m.status,
                    cell: (r) => (
                      <StatusPill kind={JOB_TONE[r.status]} label={pageMessages.jobStatus[r.status]} />
                    ),
                  },
                  { head: m.model, cell: (r) => modelName(r.modelId) ?? m.unknownModel },
                  { head: m.buyer, cell: (r) => <AccountLink address={r.buyer} /> },
                  { head: m.provider, cell: (r) => <AddressChip address={r.provider} label={m.provider} /> },
                  {
                    head: m.price,
                    align: "right",
                    cell: (r) => <TokenAmount value={r.price} of={r.marketplace} />,
                  },
                  { head: m.updated, cell: (r) => <RelativeTime at={r.updatedAt} /> },
                ]}
              />
              <ListFooter shown={rows.length} limit={limit} onMore={setLimit} />
            </>
          )
        }
      </Loaded>
    </>
  );
}

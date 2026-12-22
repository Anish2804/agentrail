"use client";
import { pageMessages } from "../lib/messages-pages";
import { useState } from "react";
import { CopyButton } from "../components/CopyButton";
import { DataTable } from "../components/DataTable";
import { PageHeader } from "../components/layout";
import { EmptyState, Loaded } from "../components/states";
import { StatusPill } from "../components/StatusPill";
import { useRead } from "../components/useRead";
import { AccountLink, RelativeTime } from "../components/values";
import { list, parseAccountRow } from "../lib/index-wire";
import { ListFooter, PAGE } from "./ListFooter";

const m = pageMessages.accounts;

export function AccountsView() {
  const [limit, setLimit] = useState(PAGE);
  const read = useRead(`/api/index/accounts?limit=${limit}`, (v) => list(v, "accounts", parseAccountRow));
  return (
    <>
      <PageHeader title={m.title} subtitle={m.subtitle} />
      <Loaded read={read}>
        {(rows) =>
          rows.length === 0 ? (
            <EmptyState title={m.empty} hint={m.emptyHint} />
          ) : (
            <>
              <DataTable
                label={m.title}
                rows={rows}
                rowKey={(r) => r.account}
                rowProps={(r) => ({ "data-account": r.account, "data-paused": String(r.paused) })}
                columns={[
                  {
                    head: m.account,
                    cell: (r) => (
                      <span className="inline-flex items-center gap-1">
                        <AccountLink address={r.account} />
                        <CopyButton text={r.account} label={m.account} />
                      </span>
                    ),
                  },
                  {
                    head: m.state,
                    cell: (r) => (
                      <StatusPill
                        kind={r.paused ? "block" : "allow"}
                        label={r.paused ? m.paused : m.active}
                      />
                    ),
                  },
                  { head: m.created, cell: (r) => <RelativeTime at={r.createdAt} /> },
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

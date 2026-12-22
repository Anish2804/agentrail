"use client";
import Link from "next/link";
import { AddressChip } from "../components/AddressChip";
import { EventList } from "../components/EventList";
import { KillSwitch } from "../components/KillSwitch";
import { Card, Facts, PageHeader, Section } from "../components/layout";
import { PolicyRail } from "../components/rails";
import { EmptyState, Loaded } from "../components/states";
import { StatusPill } from "../components/StatusPill";
import { useRead } from "../components/useRead";
import { AmountCell, RelativeTime } from "../components/values";
import type { AccountLive, AccountResponse, Session, TokenMeta } from "../lib/index-types";
import { list, parseEvent } from "../lib/index-wire";
import { errorMessage, messages } from "../lib/messages";
import { pageMessages } from "../lib/messages-pages";
import type { AdminResponse } from "../lib/types";
import { SESSION_KIND } from "./session";

const m = pageMessages.accounts;

const tokenOf = (live: AccountLive, address: string): TokenMeta | null =>
  live.tokens.find((t) => t.address.toLowerCase() === address.toLowerCase()) ?? null;

export function AccountView({ address, kill }: { address: string; kill: boolean }) {
  // from the chain alone, so the kill switch also works while the indexer is down
  const admin = useRead(`/api/accounts/${address}/admin`, (v) => v as AdminResponse, 5_000);
  // re-read every few seconds as well: spending windows and balances change without an indexed event
  const read = useRead(`/api/accounts/${address}`, (v) => v as AccountResponse, 5_000);
  const activity = useRead(`/api/index/events?limit=50&party=${address}`, (v) =>
    list(v, "events", parseEvent),
  );
  return (
    <>
      <PageHeader title={m.account} subtitle={<AddressChip address={address} label={m.account} />}>
        {admin.error !== null && admin.error !== "not_managed" && (
          <p className="text-sm text-text-secondary" data-testid="admin-error">
            {errorMessage(admin.error)}
          </p>
        )}
        {admin.data !== null && (
          <div className="flex flex-wrap items-center gap-4">
            <Link
              className="text-sm text-accent hover:text-accent-hover"
              href={`/accounts/${address}/policy`}
            >
              {pageMessages.policy.link}
            </Link>
            <KillSwitch
              admin={admin.data}
              startOpen={kill}
              onConfirmed={() => {
                admin.retry();
                read.retry();
              }}
            />
          </div>
        )}
      </PageHeader>
      {read.error === "not_indexed" ? (
        <EmptyState title={m.notAccount} hint={m.notAccountHint} />
      ) : (
        <Loaded read={read} rows={5}>
          {({ account, live }) => (
            <>
              {live.paused && (
                <p
                  role="status"
                  data-testid="paused-banner"
                  className="mb-4 flex flex-wrap items-center gap-3 rounded-md bg-block-subtle p-4 text-sm text-text-primary"
                >
                  <StatusPill kind="block" label={m.paused} />
                  {m.pausedBanner}
                </p>
              )}
              <p className="text-xs text-text-tertiary" data-testid="live-block">
                {messages.common.fromChain} {live.block}
              </p>

              <Section title={m.balances}>
                {live.tokens.length === 0 ? (
                  <p className="text-sm text-text-secondary">{m.noBalances}</p>
                ) : (
                  <div className="flex flex-wrap gap-4">
                    {live.tokens.map((t) => (
                      <Card key={t.address}>
                        <p
                          className="font-display text-xl"
                          data-testid="balance"
                          data-units={t.balance}
                          data-token={t.address}
                        >
                          <AmountCell value={t.balance} token={t} />
                        </p>
                      </Card>
                    ))}
                  </div>
                )}
              </Section>

              <Section title={m.caps} hint={m.capsHint}>
                {account.caps.length === 0 ? (
                  <p className="text-sm text-text-secondary">{m.noCaps}</p>
                ) : (
                  <div className="space-y-3">
                    {account.caps.map((c, i) => {
                      const token = tokenOf(live, c.asset);
                      return (
                        <Card key={`${c.hook}-${c.asset}`}>
                          <PolicyRail
                            label={token?.symbol ?? c.asset}
                            spent={live.capSpent[i] ?? null}
                            limit={c.cap}
                            token={token ?? rawUnits(c.asset)}
                          />
                        </Card>
                      );
                    })}
                  </div>
                )}
              </Section>

              <Section title={m.sessions}>
                {account.sessions.length === 0 ? (
                  <p className="text-sm text-text-secondary">{m.noSessions}</p>
                ) : (
                  <div className="space-y-3">
                    {account.sessions.map((s, i) => (
                      <SessionCard
                        key={`${s.validator}-${s.signer}`}
                        session={s}
                        spent={live.sessionSpent[i] ?? null}
                        token={tokenOf(live, s.token) ?? rawUnits(s.token)}
                      />
                    ))}
                  </div>
                )}
              </Section>
            </>
          )}
        </Loaded>
      )}

      <Section title={m.activity} hint={m.activityNote}>
        <Loaded read={activity}>
          {(events) =>
            events.length === 0 ? (
              <EmptyState title={m.noActivity} />
            ) : (
              <EventList label={m.activity} events={events} />
            )
          }
        </Loaded>
      </Section>
    </>
  );
}

/** A token whose metadata can't be read (or native ETH): shown in base units, labelled as such. */
function rawUnits(address: Session["token"]): TokenMeta {
  return { address, symbol: messages.common.unknownToken, decimals: 0 };
}

function SessionCard({
  session: s,
  spent,
  token,
}: {
  session: Session;
  spent: AccountLive["sessionSpent"][number];
  token: TokenMeta;
}) {
  const usable = s.state === "active" || s.state === "suspended";
  return (
    <Card>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <AddressChip address={s.signer} label={pageMessages.approvals.agent} />
        <span data-testid="session-state" data-state={s.state}>
          <StatusPill kind={SESSION_KIND[s.state]} label={pageMessages.sessionState[s.state]} />
        </span>
      </div>
      {usable && (
        <div className="mt-4">
          <PolicyRail label={m.daily} spent={spent?.amount ?? null} limit={s.dailyLimit} token={token} />
        </div>
      )}
      <div className="mt-4">
        <Facts
          items={[
            [m.perPayment, <AmountCell key="p" value={s.maxPerTx} token={token} />],
            [m.count, `${spent === null ? messages.common.unreadable : spent.count} / ${s.maxTxPerDay}`],
            [m.expires, <RelativeTime key="e" at={s.validUntil} />],
            [m.x402, s.allow1271 ? m.yes : m.no],
          ]}
        />
      </div>
      {s.allow1271 && usable && <p className="mt-3 text-xs text-text-tertiary">{m.x402Note}</p>}
    </Card>
  );
}

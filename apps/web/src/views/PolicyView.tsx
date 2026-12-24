"use client";
import type { Address } from "viem";
import Link from "next/link";
import { useState } from "react";
import { AddressChip } from "../components/AddressChip";
import { Button } from "../components/Button";
import { Input } from "../components/Field";
import { GrantFields, NEW_GRANT } from "../components/GrantFields";
import { KillSwitch } from "../components/KillSwitch";
import { Card, Facts, PageHeader, Section } from "../components/layout";
import { authorityOf, OwnerAction } from "../components/OwnerAction";
import { PolicyRail } from "../components/rails";
import { Loaded } from "../components/states";
import { StatusPill } from "../components/StatusPill";
import { useRead } from "../components/useRead";
import { AmountCell, RelativeTime } from "../components/values";
import { formatAmount } from "../lib/format";
import type { AccountResponse, Session } from "../lib/index-types";
import { pageMessages } from "../lib/messages-pages";
import { buysCompute, parseAmount, type Change, type GrantForm } from "../lib/policy";
import type { AdminResponse, GrantScope } from "../lib/types";
import { SESSION_KIND } from "./session";

const m = pageMessages.policy;
const same = (a: string, b: string) => a.toLowerCase() === b.toLowerCase();

export function PolicyView({ address }: { address: string }) {
  const admin = useRead(`/api/accounts/${address}/admin`, (v) => v as AdminResponse, 5_000);
  const account = useRead(`/api/accounts/${address}`, (v) => v as AccountResponse, 5_000);
  const scopes = useRead(
    `/api/accounts/${address}/scopes`,
    (v) => (v as { scopes: readonly GrantScope[] }).scopes,
  );
  const refresh = () => {
    admin.retry();
    account.retry();
    scopes.retry();
  };
  return (
    <>
      <PageHeader
        title={m.title}
        subtitle={
          <>
            {m.subtitle}{" "}
            <Link className="text-accent underline hover:text-accent-hover" href={`/accounts/${address}`}>
              {m.back}
            </Link>
          </>
        }
      >
        {admin.data !== null && <KillSwitch admin={admin.data} onConfirmed={refresh} />}
      </PageHeader>
      <Loaded read={admin}>
        {(a) => (
          <>
            {a.paused && <StatusPill kind="block" label={pageMessages.accounts.paused} />}
            <Loaded read={account}>
              {(acc) => <Editor admin={a} account={acc} scopes={scopes.data} onConfirmed={refresh} />}
            </Loaded>
          </>
        )}
      </Loaded>
    </>
  );
}

function Editor({
  admin,
  account: { account, live },
  scopes,
  onConfirmed,
}: {
  admin: AdminResponse;
  account: AccountResponse;
  scopes: readonly GrantScope[] | null;
  onConfirmed: () => void;
}) {
  const [asked, setAsked] = useState<{ change: Change; replaces: boolean } | null>(null);
  const [editing, setEditing] = useState<string | null>(null);
  const [formKey, setFormKey] = useState(0);
  const { token } = admin;
  const capAt = account.caps.findIndex((c) => same(c.asset, token.address));
  const cap = account.caps[capAt];
  const keys = account.sessions.filter((s) => s.state !== "revoked");
  const managed = keys.filter((s) => same(s.validator, admin.modules.sessionValidator));
  const edited = managed.find((s) => editing !== null && same(s.signer, editing));
  const scopeOf = (signer: string) => scopes?.find((s) => same(s.signer, signer)) ?? null;
  const ask = (change: Change, replaces = false) => {
    setAsked({ change, replaces });
  };

  return (
    <>
      <Section title={m.cap} hint={m.capHint}>
        <Card className="space-y-4">
          {cap === undefined ? (
            <p className="text-sm text-text-secondary">{m.capNone}</p>
          ) : (
            <PolicyRail label={m.capNow} spent={live.capSpent[capAt] ?? null} limit={cap.cap} token={token} />
          )}
          {admin.hook === "other" ? (
            <p className="text-sm text-text-secondary">{m.capOther}</p>
          ) : (
            <CapForm
              key={cap?.cap ?? "none"}
              symbol={token.symbol}
              decimals={token.decimals}
              current={cap?.cap ?? null}
              onSave={(v) => {
                const c = { asset: token.address, cap: v };
                ask(
                  admin.hook === "none" ? { kind: "install_caps", caps: [c] } : { kind: "set_cap", cap: c },
                );
              }}
            />
          )}
        </Card>
      </Section>

      <Section title={m.keys}>
        {keys.length === 0 ? (
          <p className="text-sm text-text-secondary">{pageMessages.accounts.noSessions}</p>
        ) : (
          <div className="space-y-3">
            {managed.map((s) => (
              <KeyCard
                key={s.signer}
                session={s}
                scope={scopeOf(s.signer)}
                scopesRead={scopes !== null}
                admin={admin}
                onEdit={() => {
                  setEditing(s.signer);
                  setFormKey((k) => k + 1);
                }}
                onRevoke={() => {
                  ask({ kind: "revoke", signer: s.signer });
                }}
              />
            ))}
          </div>
        )}
      </Section>

      <Section title={edited === undefined ? m.add : m.editing}>
        <Card>
          {edited !== undefined && (
            <Button
              className="mb-4"
              size="sm"
              onClick={() => {
                setEditing(null);
                setFormKey((k) => k + 1);
              }}
            >
              {m.cancelEdit}
            </Button>
          )}
          <GrantFields
            key={formKey}
            account={admin.account}
            token={token}
            marketplace={admin.marketplace}
            lockSigner={edited !== undefined}
            initial={
              edited === undefined
                ? NEW_GRANT
                : formOf(edited, scopeOf(edited.signer), token.decimals, admin.marketplace)
            }
            calls={edited === undefined ? [] : (scopeOf(edited.signer)?.calls ?? [])}
            onReview={(grant) => {
              ask(
                { kind: "grant", install: !admin.sessionsInstalled, grant },
                keys.some((s) => same(s.signer, grant.signer)),
              );
            }}
          />
        </Card>
      </Section>

      {asked !== null && (
        <OwnerAction
          authority={authorityOf(admin, cap !== undefined)}
          change={asked.change}
          replacesKey={asked.replaces}
          onClose={() => {
            setAsked(null);
          }}
          onConfirmed={() => {
            setEditing(null);
            setFormKey((k) => k + 1);
            onConfirmed();
          }}
        />
      )}
    </>
  );
}

function CapForm({
  symbol,
  decimals,
  current,
  onSave,
}: {
  symbol: string;
  decimals: number;
  current: string | null;
  onSave: (cap: bigint) => void;
}) {
  const [text, setText] = useState(current === null ? "" : formatAmount(current, decimals));
  const [error, setError] = useState<string | null>(null);
  const parsed = parseAmount(text, decimals);
  return (
    <form
      noValidate
      className="flex flex-wrap items-end gap-3"
      onSubmit={(e) => {
        e.preventDefault();
        setError(typeof parsed === "string" ? pageMessages.fieldErrors[parsed] : null);
        if (typeof parsed === "bigint") onSave(parsed);
      }}
    >
      <Input
        label={`${m.capAmount} ${symbol}`}
        name="cap"
        inputMode="decimal"
        value={text}
        onChange={(e) => {
          setText(e.target.value);
        }}
        {...(error === null ? {} : { error })}
      />
      <Button
        type="submit"
        data-testid="save-cap"
        disabled={typeof parsed === "bigint" && parsed.toString() === current}
      >
        {m.saveCap}
      </Button>
      {current !== null && (
        <Button
          variant="ghost"
          onClick={() => {
            onSave(0n);
          }}
        >
          {m.removeCap}
        </Button>
      )}
    </form>
  );
}

function KeyCard({
  session: s,
  scope,
  scopesRead,
  admin,
  onEdit,
  onRevoke,
}: {
  session: Session;
  scope: GrantScope | null;
  scopesRead: boolean;
  admin: AdminResponse;
  onEdit: () => void;
  onRevoke: () => void;
}) {
  const token = same(s.token, admin.token.address) ? admin.token : null;
  return (
    <Card>
      <div data-testid="key" data-signer={s.signer} data-state={s.state}>
        <div className="flex flex-wrap items-center justify-between gap-3">
          <AddressChip address={s.signer} label={pageMessages.change.key} />
          <StatusPill kind={SESSION_KIND[s.state]} label={pageMessages.sessionState[s.state]} />
        </div>
        <div className="mt-4">
          <Facts
            items={[
              [pageMessages.grant.perPayment, <AmountCell key="p" value={s.maxPerTx} token={token} />],
              [pageMessages.grant.daily, <AmountCell key="d" value={s.dailyLimit} token={token} />],
              [pageMessages.grant.count, String(s.maxTxPerDay)],
              [pageMessages.accounts.expires, <RelativeTime key="e" at={s.validUntil} />],
              [
                pageMessages.accounts.x402,
                s.allow1271 ? pageMessages.accounts.yes : pageMessages.accounts.no,
              ],
              ...(scope === null
                ? []
                : [
                    [
                      m.canPay,
                      <span key="r" className="font-mono text-xs break-all" data-testid="can-pay">
                        {scope.recipients.join(" ")}
                      </span>,
                    ] as const,
                    [
                      pageMessages.grant.compute,
                      <span key="j" data-testid="can-buy-compute">
                        {buysCompute(scope, admin.marketplace)
                          ? pageMessages.accounts.yes
                          : pageMessages.accounts.no}
                      </span>,
                    ] as const,
                    [
                      m.canCall,
                      <span key="c" className="font-mono text-xs break-all">
                        {scope.calls.length === 0
                          ? pageMessages.change.noCalls
                          : scope.calls.map((c) => `${c.target} ${c.selector}`).join(" ")}
                      </span>,
                    ] as const,
                  ]),
            ]}
          />
        </div>
        {scopesRead && scope === null && (
          <p className="mt-3 text-sm text-text-secondary" data-testid="scope-unknown">
            {m.scopeUnknown}
          </p>
        )}
        <div className="mt-4 flex gap-3">
          <Button size="sm" onClick={onEdit} disabled={!scopesRead || token === null} data-testid="edit-key">
            {m.edit}
          </Button>
          <Button size="sm" variant="ghost" onClick={onRevoke} data-testid="revoke-key">
            {m.revoke}
          </Button>
        </div>
      </div>
    </Card>
  );
}

function formOf(
  s: Session,
  scope: GrantScope | null,
  decimals: number,
  marketplace: Address | null,
): GrantForm {
  const compute = scope !== null && buysCompute(scope, marketplace);
  return {
    signer: s.signer,
    perPayment: formatAmount(s.maxPerTx, decimals),
    daily: formatAmount(s.dailyLimit, decimals),
    count: String(s.maxTxPerDay),
    days: "30",
    recipients: (scope?.recipients ?? [])
      .filter((r) => !compute || marketplace === null || !same(r, marketplace))
      .join("\n"),
    x402: s.allow1271,
    compute,
  };
}

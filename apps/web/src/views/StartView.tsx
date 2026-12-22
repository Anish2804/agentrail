"use client";
import { encodePasskeyInitData } from "@agentrail/sdk";
import Link from "next/link";
import { useEffect, useState, type ReactNode } from "react";
import { AddressChip } from "../components/AddressChip";
import { Button } from "../components/Button";
import { CopyButton } from "../components/CopyButton";
import { Input } from "../components/Field";
import { GrantFields, NEW_GRANT } from "../components/GrantFields";
import { CheckIcon } from "../components/icons";
import { Card, PageHeader } from "../components/layout";
import { authorityOf, OwnerAction, type Authority } from "../components/OwnerAction";
import { Loaded } from "../components/states";
import { useRead } from "../components/useRead";
import { errorMessage, messages } from "../lib/messages";
import {
  createOwnerPasskey,
  PasskeyError,
  storedPasskey,
  storePasskey,
  type CreatedPasskey,
} from "../lib/passkey";
import { parseAmount, type Change } from "../lib/policy";
import type { AdminResponse, SetupResponse } from "../lib/types";

const m = messages.start;

/** Onboarding. Every step's state is read back (passkey on this device, account and key on-chain), so a reload or a
 *  second visit continues where things really are. The cap comes first: no agent ever has a key without one. */
export function StartView() {
  const [key, setKey] = useState<CreatedPasskey | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    setKey(storedPasskey());
  }, []);

  async function create() {
    setBusy(true);
    setError(null);
    try {
      const k = await createOwnerPasskey();
      storePasskey(k);
      setKey(k);
    } catch (e) {
      setError(errorMessage(e instanceof PasskeyError ? e.code : "failed"));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="max-w-3xl">
      <PageHeader title={m.title} subtitle={m.subtitle} />
      <ol className="space-y-4">
        <Step n={1} title={key === null ? m.passkey : m.ready} hint={m.passkeyHint} done={key !== null}>
          {key === null && (
            <Button
              variant="primary"
              loading={busy}
              onClick={() => void create()}
              data-testid="start-passkey"
            >
              {m.create}
            </Button>
          )}
          {error !== null && (
            <p role="alert" className="mt-3 text-sm text-block">
              {error}
            </p>
          )}
        </Step>
        {key === null ? (
          <>
            <Step n={2} title={m.account} hint={m.accountHint} done={false} />
            <Step n={3} title={m.agent} hint={m.agentHint} done={false} />
          </>
        ) : (
          <AccountSteps passkey={key} />
        )}
      </ol>
    </div>
  );
}

function AccountSteps({ passkey: k }: { passkey: CreatedPasskey }) {
  const setup = useRead(
    `/api/setup?x=${k.x}&y=${k.y}&credential=${k.credentialId}`,
    (v) => v as SetupResponse,
  );
  const [cap, setCap] = useState("50");
  const [error, setError] = useState<string | null>(null);
  const [asked, setAsked] = useState<{ authority: Authority; change: Change } | null>(null);
  return (
    <>
      <Step
        n={2}
        title={setup.data?.deployed === true ? m.created : m.account}
        hint={m.accountHint}
        done={setup.data?.deployed === true}
      >
        <Loaded read={setup} rows={1}>
          {(s) => (
            <>
              <span data-testid="new-account" data-account={s.account} data-deployed={s.deployed}>
                <AddressChip address={s.account} label={messages.accounts.account} />
              </span>
              {!s.deployed && (
                <form
                  noValidate
                  className="mt-3 flex flex-wrap items-end gap-3"
                  onSubmit={(e) => {
                    e.preventDefault();
                    const v = parseAmount(cap, s.token.decimals);
                    setError(typeof v === "string" ? messages.fieldErrors[v] : null);
                    if (typeof v === "string") return;
                    setAsked({
                      change: { kind: "install_caps", caps: [{ asset: s.token.address, cap: v }] },
                      authority: {
                        target: {
                          chainId: s.chainId,
                          account: s.account,
                          modules: s.modules,
                          create: {
                            ownerInitData: encodePasskeyInitData(k.x, k.y, true, k.credentialId),
                            salt: 0n,
                          },
                        },
                        credentialId: k.credentialId,
                        token: s.token,
                        hasCap: true,
                      },
                    });
                  }}
                >
                  <Input
                    label={`${m.capAmount} (${s.token.symbol})`}
                    name="cap"
                    inputMode="decimal"
                    value={cap}
                    onChange={(e) => {
                      setCap(e.target.value);
                    }}
                    {...(error === null ? {} : { error })}
                  />
                  <Button type="submit" variant="primary" data-testid="create-account">
                    {m.createAccount}
                  </Button>
                </form>
              )}
            </>
          )}
        </Loaded>
      </Step>
      {setup.data?.deployed === true ? (
        <AgentSteps account={setup.data.account} />
      ) : (
        <Step n={3} title={m.agent} hint={m.agentHint} done={false} />
      )}
      {asked !== null && (
        <OwnerAction
          authority={asked.authority}
          change={asked.change}
          onClose={() => {
            setAsked(null);
          }}
          onConfirmed={setup.retry}
        />
      )}
    </>
  );
}

function AgentSteps({ account }: { account: string }) {
  const admin = useRead(`/api/accounts/${account}/admin`, (v) => v as AdminResponse);
  const [change, setChange] = useState<Change | null>(null);
  const granted = admin.data?.sessionsInstalled === true;
  const command = `make console-fund ACCOUNT=${account}`;
  return (
    <>
      <Step n={3} title={granted ? m.granted : m.agent} hint={m.agentHint} done={granted}>
        <Loaded read={admin}>
          {(a) => (
            <>
              {!granted && (
                <GrantFields
                  account={a.account}
                  token={a.token}
                  initial={NEW_GRANT}
                  calls={[]}
                  lockSigner={false}
                  onReview={(grant) => {
                    setChange({ kind: "grant", install: true, grant });
                  }}
                />
              )}
              {change !== null && (
                <OwnerAction
                  authority={authorityOf(a, a.hook === "spend_guard")}
                  change={change}
                  onClose={() => {
                    setChange(null);
                  }}
                  onConfirmed={admin.retry}
                />
              )}
            </>
          )}
        </Loaded>
      </Step>
      {granted && (
        <Step n={4} title={m.fund} hint={m.fundHint} done={false}>
          {admin.data.chainId === 31337 && (
            <div className="text-sm text-text-secondary">
              {m.fundLocal}
              <div className="mt-2 flex items-start gap-2 rounded-sm bg-bg-inset p-3">
                <code className="min-w-0 flex-1 font-mono text-xs break-all text-text-primary">
                  {command}
                </code>
                <CopyButton text={command} label="command" />
              </div>
            </div>
          )}
          <Link
            className="mt-3 inline-block text-sm text-accent hover:text-accent-hover"
            href={`/accounts/${account}`}
          >
            {m.open}
          </Link>
        </Step>
      )}
    </>
  );
}

function Step({
  n,
  title,
  hint,
  done,
  children,
}: {
  n: number;
  title: string;
  hint: string;
  done: boolean;
  children?: ReactNode;
}) {
  return (
    <li data-testid={`step-${n}`} data-done={done}>
      <Card>
        <div className="flex gap-3">
          <span
            className={`flex size-7 shrink-0 items-center justify-center rounded-full border text-sm ${done ? "border-allow text-allow" : "border-border-strong text-text-secondary"}`}
          >
            {done ? <CheckIcon /> : n}
          </span>
          <div className="min-w-0 flex-1">
            <h2 className="text-md font-medium text-text-primary">{title}</h2>
            <p className="mt-0.5 mb-3 text-sm text-text-secondary">{hint}</p>
            {children}
          </div>
        </div>
      </Card>
    </li>
  );
}

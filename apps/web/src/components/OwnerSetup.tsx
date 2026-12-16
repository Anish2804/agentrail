"use client";
import { useEffect, useState } from "react";
import { isAddress } from "viem";
import { errorMessage, messages } from "../lib/messages";
import { createOwnerPasskey, PasskeyError, type CreatedPasskey } from "../lib/passkey";
import type { ErrorBody, OwnerResponse } from "../lib/types";
import { Button } from "./Button";
import { CopyButton } from "./CopyButton";
import { KeyIcon } from "./icons";
import { StatusPill } from "./StatusPill";

const m = messages.owner;
const STORE = "agentrail.console.passkey"; // public values only (x, y, credential id)

type Check =
  | { state: "idle" }
  | { state: "owner" }
  | { state: "not_owner" }
  | { state: "error"; message: string };

export function OwnerSetup() {
  const [key, setKey] = useState<CreatedPasskey | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [account, setAccount] = useState("");
  const [check, setCheck] = useState<Check>({ state: "idle" });

  useEffect(() => {
    const saved = localStorage.getItem(STORE);
    if (saved !== null) setKey(JSON.parse(saved) as CreatedPasskey);
    const a = new URLSearchParams(window.location.search).get("account");
    if (a !== null) setAccount(a);
  }, []);

  async function create() {
    setBusy(true);
    setError(null);
    try {
      const k = await createOwnerPasskey();
      localStorage.setItem(STORE, JSON.stringify(k));
      setKey(k);
      setCheck({ state: "idle" });
    } catch (e) {
      setError(errorMessage(e instanceof PasskeyError ? e.code : "failed"));
    } finally {
      setBusy(false);
    }
  }

  async function checkOwner() {
    if (key === null || !isAddress(account, { strict: false })) return;
    const res = await fetch(`/api/owner?account=${account}`, { cache: "no-store" });
    if (!res.ok) {
      setCheck({ state: "error", message: errorMessage(((await res.json()) as ErrorBody).error) });
      return;
    }
    const o = (await res.json()) as OwnerResponse;
    const same =
      o.passkey.x.toLowerCase() === key.x.toLowerCase() && o.passkey.y.toLowerCase() === key.y.toLowerCase();
    setCheck({ state: same ? "owner" : "not_owner" });
  }

  const command = key === null ? "" : `make console-owner X=${key.x} Y=${key.y} CRED=${key.credentialId}`;

  return (
    <section aria-labelledby="owner-title" className="max-w-3xl">
      <header className="mb-6">
        <h1 id="owner-title" className="font-display text-2xl tracking-tight text-text-primary">
          {m.title}
        </h1>
        <p className="mt-1 text-sm text-text-secondary">{m.subtitle}</p>
      </header>

      <Button variant="primary" onClick={() => void create()} disabled={busy} data-testid="create-passkey">
        <KeyIcon />
        {busy ? m.creating : m.create}
      </Button>
      {error !== null && (
        <p className="mt-3 text-sm text-block" role="alert">
          {error}
        </p>
      )}

      {key !== null && (
        <div
          className="mt-6 space-y-4 rounded-md border border-border-default bg-bg-surface-1 p-4"
          data-testid="passkey"
        >
          <StatusPill kind="allow" label={m.created} />
          <Field label={`${m.publicKey} x`} value={key.x} testId="pk-x" />
          <Field label={`${m.publicKey} y`} value={key.y} testId="pk-y" />
          <Field label={m.credential} value={key.credentialId} testId="pk-cred" />
          <div>
            <p className="text-sm text-text-secondary">{m.nextStep}</p>
            <div className="mt-2 flex items-start gap-2 rounded-sm bg-bg-inset p-3">
              <code
                className="min-w-0 flex-1 font-mono text-xs break-all text-text-primary"
                data-testid="owner-command"
              >
                {command}
              </code>
              <CopyButton text={command} label="command" />
            </div>
          </div>
          <form
            className="flex flex-wrap items-end gap-2"
            onSubmit={(e) => {
              e.preventDefault();
              void checkOwner();
            }}
          >
            <label className="flex min-w-0 flex-1 flex-col gap-1 text-sm text-text-secondary">
              {m.checkLabel}
              <input
                className="min-h-9 rounded-sm border border-border-strong bg-bg-inset px-2 font-mono text-sm text-text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
                value={account}
                onChange={(e) => {
                  setAccount(e.target.value.trim());
                }}
                placeholder="0x…"
                spellCheck={false}
                data-testid="owner-account"
              />
            </label>
            <Button type="submit" data-testid="check-owner">
              {m.check}
            </Button>
          </form>
          <div aria-live="polite" data-testid="owner-check" data-state={check.state}>
            {check.state === "owner" && <StatusPill kind="allow" label={m.isOwner} />}
            {check.state === "not_owner" && <StatusPill kind="pending" label={m.notOwner} />}
            {check.state === "error" && <StatusPill kind="block" label={check.message} />}
          </div>
        </div>
      )}
    </section>
  );
}

function Field({ label, value, testId }: { label: string; value: string; testId: string }) {
  return (
    <div>
      <div className="flex items-center gap-2 text-sm text-text-tertiary">
        {label}
        <CopyButton text={value} label={label} />
      </div>
      <code className="font-mono text-xs break-all text-text-primary" data-testid={testId}>
        {value}
      </code>
    </div>
  );
}

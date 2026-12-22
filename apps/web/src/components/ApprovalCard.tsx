"use client";
import { useState } from "react";
import { prepareApproval } from "../lib/approve";
import { displayUrl, formatAmount, remaining } from "../lib/format";
import { errorMessage } from "../lib/messages";
import { pageMessages } from "../lib/messages-pages";
import { PasskeyError, signWithPasskey } from "../lib/passkey";
import type { ErrorBody, PendingApproval } from "../lib/types";
import { AddressChip } from "./AddressChip";
import { Button } from "./Button";
import { KeyIcon } from "./icons";
import { StatusPill } from "./StatusPill";

const m = pageMessages.approvals;

export type Outcome = { kind: "approved" | "denied"; id: string };

type Phase =
  { step: "idle" } | { step: "signing" } | { step: "sending" } | { step: "error"; message: string };

async function send(id: string, body: object): Promise<{ ok: true } | { ok: false; error: string }> {
  const res = await fetch(`/api/approvals/${id}`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(body),
  });
  if (res.ok) return { ok: true };
  try {
    return { ok: false, error: ((await res.json()) as ErrorBody).error };
  } catch {
    return { ok: false, error: "generic" };
  }
}

export function ApprovalCard({
  item,
  chainId,
  now,
  onDecided,
}: {
  item: PendingApproval;
  chainId: number;
  now: number;
  onDecided: (o: Outcome) => void;
}) {
  const [phase, setPhase] = useState<Phase>({ step: "idle" });
  const r = item.request;
  const asset = item.chain.asset;
  const amount = asset === null ? `${r.amount} (base units)` : formatAmount(r.amount, asset.decimals);
  const symbol = asset?.symbol ?? m.unknownAsset;
  const prepared = prepareApproval(item, chainId, now);
  const busy = phase.step === "signing" || phase.step === "sending";

  async function approve() {
    const p = prepareApproval(item, chainId, Math.floor(Date.now() / 1000));
    if (!p.ok) {
      setPhase({ step: "error", message: pageMessages.refusals[p.reason] });
      return;
    }
    setPhase({ step: "signing" });
    let signature;
    try {
      signature = await signWithPasskey(p.challenge, p.ownerValidator);
    } catch (e) {
      setPhase({ step: "error", message: errorMessage(e instanceof PasskeyError ? e.code : "failed") });
      return;
    }
    setPhase({ step: "sending" });
    const res = await send(r.id, { approved: true, intentHash: r.intentHash, signature });
    if (res.ok) onDecided({ kind: "approved", id: r.id });
    else setPhase({ step: "error", message: errorMessage(res.error) });
  }

  async function deny() {
    setPhase({ step: "sending" });
    const res = await send(r.id, { approved: false, intentHash: r.intentHash });
    if (res.ok) onDecided({ kind: "denied", id: r.id });
    else setPhase({ step: "error", message: errorMessage(res.error) });
  }

  return (
    <article
      className="rounded-md border border-border-default bg-bg-surface-1 p-4"
      aria-labelledby={`req-${r.id}`}
      data-testid="approval"
      data-request-id={r.id}
    >
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <StatusPill kind="pending" label={m.needsApproval} />
          <h2 id={`req-${r.id}`} className="mt-2 text-lg text-text-primary">
            <span className="font-display text-2xl tracking-tight tabular-nums" data-testid="amount">
              {amount}
            </span>{" "}
            <span className="text-text-secondary" data-testid="symbol">
              {symbol}
            </span>
          </h2>
          <p className="mt-1 text-sm text-text-secondary">
            {m.for}{" "}
            <span className="font-mono text-text-primary" data-testid="url">
              {displayUrl(r.url)}
            </span>
          </p>
        </div>
        <div className="flex gap-2">
          <Button onClick={() => void deny()} disabled={busy} data-testid="deny">
            {m.deny}
          </Button>
          <Button
            variant="primary"
            onClick={() => void approve()}
            disabled={busy || !prepared.ok}
            data-testid="approve"
          >
            <KeyIcon />
            {phase.step === "signing" ? m.signing : phase.step === "sending" ? m.sending : m.approve}
          </Button>
        </div>
      </div>

      <dl className="mt-4 grid grid-cols-1 gap-x-6 gap-y-2 text-sm sm:grid-cols-2">
        <Row label={m.to}>
          <AddressChip address={r.payTo} label={m.to} />
        </Row>
        <Row label={m.agent}>
          <AddressChip address={r.signer} label={m.agent} />
        </Row>
        <Row label={m.account}>
          <AddressChip address={r.account} label={m.account} />
        </Row>
        <Row label={m.network}>
          <span className="font-mono">{r.network}</span>
        </Row>
        <Row label={m.expires}>
          <span className="tabular-nums">{remaining(r.expiresAt - now)}</span>
        </Row>
        <Row label={m.intent}>
          <span className="font-mono text-xs break-all text-text-secondary" title={r.intentHash}>
            {r.intentHash}
          </span>
        </Row>
      </dl>

      <p className="mt-3 text-xs text-text-tertiary">
        {r.approvalBy === "owner" ? m.ownerOnly : m.operatorOk}
      </p>
      {!prepared.ok && (
        <p className="mt-3 text-sm text-block" role="status" data-testid="refusal">
          {pageMessages.refusals[prepared.reason]}
        </p>
      )}
      {phase.step === "error" && (
        <p className="mt-3 text-sm text-block" role="alert" data-testid="error">
          {phase.message}
        </p>
      )}
    </article>
  );
}

function Row({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex min-w-0 items-baseline gap-2">
      <dt className="w-28 shrink-0 text-text-tertiary">{label}</dt>
      <dd className="min-w-0">{children}</dd>
    </div>
  );
}

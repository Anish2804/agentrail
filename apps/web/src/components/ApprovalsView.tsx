"use client";
import { useCallback, useEffect, useState } from "react";
import { errorMessage } from "../lib/messages";
import { pageMessages } from "../lib/messages-pages";
import type { ErrorBody, PendingResponse } from "../lib/types";
import { ApprovalCard, type Outcome } from "./ApprovalCard";
import { StatusPill } from "./StatusPill";

const POLL_MS = 2_000;
const m = pageMessages.approvals;

export function ApprovalsView() {
  const [data, setData] = useState<PendingResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [outcomes, setOutcomes] = useState<Outcome[]>([]);
  const [now, setNow] = useState(() => Math.floor(Date.now() / 1000));

  const load = useCallback(async () => {
    try {
      const res = await fetch("/api/approvals", { cache: "no-store" });
      if (!res.ok) {
        setError(errorMessage(((await res.json()) as ErrorBody).error));
        return;
      }
      setData((await res.json()) as PendingResponse);
      setError(null);
    } catch {
      setError(errorMessage("generic"));
    }
  }, []);

  useEffect(() => {
    void load();
    const poll = setInterval(() => void load(), POLL_MS);
    const tick = setInterval(() => {
      setNow(Math.floor(Date.now() / 1000));
    }, 1_000);
    return () => {
      clearInterval(poll);
      clearInterval(tick);
    };
  }, [load]);

  const decided = new Set(outcomes.map((o) => o.id));
  const pending = (data?.pending ?? []).filter((p) => !decided.has(p.request.id));

  return (
    <section aria-labelledby="approvals-title">
      <header className="mb-6">
        <h1 id="approvals-title" className="font-display text-2xl tracking-tight text-text-primary">
          {m.title}
        </h1>
        <p className="mt-1 text-sm text-text-secondary">{m.subtitle}</p>
      </header>

      <div aria-live="polite" className="space-y-3">
        {error !== null && (
          <p
            className="rounded-md border border-border-default bg-block-subtle p-3 text-sm text-block"
            role="alert"
          >
            {error}
          </p>
        )}
        {outcomes.map((o) => (
          <div key={o.id} data-testid="outcome" data-kind={o.kind}>
            <StatusPill
              kind={o.kind === "approved" ? "allow" : "block"}
              label={o.kind === "approved" ? m.approved : m.denied}
            />
          </div>
        ))}
      </div>

      <div className="mt-4 space-y-4">
        {data !== null && pending.length === 0 && error === null && (
          <div
            className="rounded-md border border-dashed border-border-default p-8 text-center"
            data-testid="empty"
          >
            <p className="text-text-primary">{m.empty}</p>
            <p className="mt-1 text-sm text-text-tertiary">{m.emptyHint}</p>
          </div>
        )}
        {data !== null &&
          pending.map((p) => (
            <ApprovalCard
              key={p.request.id}
              item={p}
              chainId={data.chainId}
              now={now}
              onDecided={(o) => {
                setOutcomes((prev) => [o, ...prev].slice(0, 5));
              }}
            />
          ))}
      </div>
    </section>
  );
}

import type { ReactNode } from "react";
import type { TokenMeta } from "../lib/index-types";
import { formatMoney, percentOf } from "../lib/format";
import { messages } from "../lib/messages";
import type { Step } from "../lib/jobs";
import { CheckIcon, ClockIcon, OctagonIcon } from "./icons";
import { RelativeTime, TxHash } from "./values";

const NEAR_LIMIT = 80;

/** The rail: spent vs limit. The numbers are the message; the bar only shows them. */
export function PolicyRail({
  label,
  spent,
  limit,
  token,
}: {
  label: string;
  /** Null: could not be read, shown as such and never as zero. */
  spent: string | null;
  limit: string;
  token: TokenMeta;
}) {
  const pct = spent === null ? 0 : percentOf(spent, limit);
  const fill = pct >= 100 ? "bg-block" : pct >= NEAR_LIMIT ? "bg-pending" : "bg-allow";
  const text =
    spent === null
      ? messages.common.unreadable
      : `${formatMoney(spent, token.decimals)} of ${formatMoney(limit, token.decimals)} ${token.symbol}`;
  return (
    <div data-testid="policy-rail" data-spent={spent ?? ""}>
      <div className="flex flex-wrap justify-between gap-x-4 text-sm">
        <span className="text-text-secondary">{label}</span>
        <span className="numeric text-text-primary">{text}</span>
      </div>
      <div
        role="meter"
        aria-label={label}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={Math.round(pct)}
        aria-valuetext={text}
        className="mt-2 h-1 overflow-hidden rounded-full bg-bg-surface-3"
      >
        <div className={`h-full ${fill}`} style={{ width: `${pct}%` }} />
      </div>
    </div>
  );
}

const stepStyle: Readonly<Record<Step["state"], { cls: string; icon: ReactNode }>> = {
  done: { cls: "border-allow text-allow", icon: <CheckIcon /> },
  current: { cls: "border-pending text-pending", icon: <ClockIcon /> },
  failed: { cls: "border-block text-block", icon: <OctagonIcon /> },
};

/** Lifecycle rail: only steps that really happened, then the one being waited for. */
export function StepRail({ steps }: { steps: readonly Step[] }) {
  return (
    <ol data-testid="step-rail">
      {steps.map((s, i) => (
        <li key={`${s.label}-${i}`} className="relative flex gap-3 pb-5 last:pb-0" data-state={s.state}>
          {i < steps.length - 1 && (
            <span aria-hidden="true" className="absolute top-7 bottom-0 left-3.5 w-px bg-border-strong" />
          )}
          <span
            className={`flex size-7 shrink-0 items-center justify-center rounded-full border bg-bg-surface-1 ${stepStyle[s.state].cls}`}
          >
            {stepStyle[s.state].icon}
          </span>
          <span className="min-w-0 pt-1 text-sm">
            <span className="block text-text-primary">{s.label}</span>
            <span className="flex flex-wrap items-center gap-x-3 text-text-secondary">
              <span>
                {s.until !== undefined && `${s.until} `}
                <RelativeTime at={s.at} />
              </span>
              {s.tx !== null && <TxHash tx={s.tx} />}
            </span>
          </span>
        </li>
      ))}
    </ol>
  );
}

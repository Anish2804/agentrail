import { CheckIcon, ClockIcon, InfoIcon, OctagonIcon } from "./icons";

const styles = {
  allow: { cls: "bg-allow-subtle text-allow", Icon: CheckIcon },
  block: { cls: "bg-block-subtle text-block", Icon: OctagonIcon },
  pending: { cls: "bg-pending-subtle text-pending", Icon: ClockIcon },
  info: { cls: "bg-info-subtle text-info", Icon: InfoIcon },
} as const;

/** Status = color + icon + word, never color alone. */
export function StatusPill({ kind, label }: { kind: keyof typeof styles; label: string }) {
  const { cls, Icon } = styles[kind];
  return (
    <span className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-xs font-medium ${cls}`}>
      <Icon />
      {label}
    </span>
  );
}

/** The pill's icon alone, for rows whose text already says what happened. */
export function StatusIcon({ kind }: { kind: keyof typeof styles }) {
  const { cls, Icon } = styles[kind];
  return (
    <span className={`inline-flex size-6 shrink-0 items-center justify-center rounded-full ${cls}`}>
      <Icon />
    </span>
  );
}

import type { ReactNode } from "react";
import { errorMessage, messages } from "../lib/messages";
import { Button } from "./Button";
import { OctagonIcon } from "./icons";

export function Skeleton({ rows = 3 }: { rows?: number }) {
  return (
    <div role="status" aria-label={messages.common.loading} className="space-y-2" data-testid="loading">
      {Array.from({ length: rows }, (_, i) => (
        <div key={i} className="h-10 rounded-sm bg-bg-surface-2" />
      ))}
    </div>
  );
}

export function EmptyState({ title, hint }: { title: string; hint?: string }) {
  return (
    <div
      className="rounded-md border border-dashed border-border-default p-8 text-center"
      data-testid="empty"
    >
      <p className="text-text-primary">{title}</p>
      {hint !== undefined && <p className="mt-1 text-sm text-text-secondary">{hint}</p>}
    </div>
  );
}

/** What went wrong in plain words, what to do, and the code for whoever has to look into it. */
export function ErrorState({ code, onRetry }: { code: string; onRetry?: () => void }) {
  return (
    <div
      role="alert"
      data-testid="error-state"
      data-code={code}
      className="rounded-md border border-border-default bg-block-subtle p-4"
    >
      <p className="flex items-start gap-2 text-sm text-block">
        <span className="mt-0.5">
          <OctagonIcon />
        </span>
        {errorMessage(code)}
      </p>
      {onRetry !== undefined && (
        <Button className="mt-3" onClick={onRetry}>
          {messages.common.retry}
        </Button>
      )}
    </div>
  );
}

/** Loading, failed, or the data. */
export function Loaded<T>({
  read,
  rows,
  children,
}: {
  read: { readonly data: T | null; readonly error: string | null; readonly retry: () => void };
  rows?: number;
  children: (data: T) => ReactNode;
}) {
  if (read.error !== null) return <ErrorState code={read.error} onRetry={read.retry} />;
  if (read.data === null) return <Skeleton {...(rows === undefined ? {} : { rows })} />;
  return <>{children(read.data)}</>;
}

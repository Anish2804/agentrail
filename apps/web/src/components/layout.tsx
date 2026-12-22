import type { ReactNode } from "react";

export function PageHeader({
  title,
  subtitle,
  children,
}: {
  title: ReactNode;
  subtitle?: ReactNode;
  children?: ReactNode;
}) {
  return (
    <header className="mb-6 flex flex-wrap items-end justify-between gap-4">
      <div className="min-w-0">
        <h1 className="font-display text-2xl font-semibold tracking-tight text-text-primary">{title}</h1>
        {subtitle !== undefined && <p className="mt-1 max-w-prose text-sm text-text-secondary">{subtitle}</p>}
      </div>
      {children}
    </header>
  );
}

export function Section({ title, hint, children }: { title: string; hint?: string; children: ReactNode }) {
  return (
    <section className="mt-8" aria-label={title}>
      <h2 className="text-md font-medium text-text-primary">{title}</h2>
      {hint !== undefined && <p className="mt-0.5 text-sm text-text-secondary">{hint}</p>}
      <div className="mt-3">{children}</div>
    </section>
  );
}

export function Card({ children, className = "" }: { children: ReactNode; className?: string }) {
  return (
    <div className={`rounded-md border border-border-default bg-bg-surface-1 p-4 ${className}`}>
      {children}
    </div>
  );
}

/** Label/value pairs. */
export function Facts({ items }: { items: readonly (readonly [string, ReactNode])[] }) {
  return (
    <dl className="grid gap-x-8 gap-y-3 sm:grid-cols-2 lg:grid-cols-3">
      {items.map(([k, v]) => (
        <div key={k} className="min-w-0">
          <dt className="text-xs text-text-tertiary">{k}</dt>
          <dd className="mt-0.5 text-sm break-words text-text-primary">{v}</dd>
        </div>
      ))}
    </dl>
  );
}

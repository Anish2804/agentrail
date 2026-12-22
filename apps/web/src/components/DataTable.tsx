import type { ReactNode } from "react";

export interface Column<T> {
  readonly head: string;
  readonly cell: (row: T) => ReactNode;
  readonly align?: "right";
}

/** A table that becomes stacked cards below 768px. Explicit roles keep it a table when CSS changes its display. */
export function DataTable<T>({
  label,
  columns,
  rows,
  rowKey,
  rowProps,
}: {
  label: string;
  columns: readonly Column<T>[];
  rows: readonly T[];
  rowKey: (row: T) => string;
  rowProps?: (row: T) => Readonly<Record<`data-${string}`, string>>;
}) {
  return (
    <table role="table" aria-label={label} className="block w-full text-sm md:table">
      <thead role="rowgroup" className="sr-only md:not-sr-only md:table-header-group">
        <tr role="row">
          {columns.map((c) => (
            <th
              key={c.head}
              role="columnheader"
              scope="col"
              className={`border-b border-border-default px-3 py-2 text-xs font-medium text-text-tertiary ${c.align === "right" ? "text-right" : "text-left"}`}
            >
              {c.head}
            </th>
          ))}
        </tr>
      </thead>
      <tbody role="rowgroup" className="block space-y-3 md:table-row-group">
        {rows.map((r) => (
          <tr
            key={rowKey(r)}
            role="row"
            className="block rounded-md border border-border-default bg-bg-surface-1 p-3 md:table-row md:border-0 md:bg-transparent md:p-0 md:hover:bg-bg-surface-1"
            {...rowProps?.(r)}
          >
            {columns.map((c) => (
              <td
                key={c.head}
                role="cell"
                className={`flex min-h-8 items-center justify-between gap-4 md:table-cell md:border-b md:border-border-subtle md:px-3 md:py-2.5 ${c.align === "right" ? "md:text-right" : ""}`}
              >
                <span aria-hidden="true" className="text-xs text-text-tertiary md:hidden">
                  {c.head}
                </span>
                <span className="min-w-0">{c.cell(r)}</span>
              </td>
            ))}
          </tr>
        ))}
      </tbody>
    </table>
  );
}

/** The smallest strict checks. No viem here: this file is on every page (size budget, `e2e/budgets.mjs`). */

export class WireError extends Error {
  override name = "WireError";
}

export function obj(v: unknown, what: string): Record<string, unknown> {
  if (typeof v !== "object" || v === null || Array.isArray(v)) throw new WireError(`${what}: not an object`);
  return v as Record<string, unknown>;
}

export function str(o: Record<string, unknown>, k: string): string {
  const v = o[k];
  if (typeof v !== "string") throw new WireError(`${k}: not a string`);
  return v;
}

export function int(o: Record<string, unknown>, k: string): number {
  const v = o[k];
  if (typeof v !== "number" || !Number.isSafeInteger(v) || v < 0)
    throw new WireError(`${k}: not a whole number`);
  return v;
}

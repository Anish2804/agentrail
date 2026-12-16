import { formatUnits } from "viem";

/** Exact amount (never rounded): base units -> decimal string. */
export function formatAmount(amount: string, decimals: number): string {
  return formatUnits(BigInt(amount), decimals);
}

export function shortAddress(a: string): string {
  return a.length > 12 ? `${a.slice(0, 6)}…${a.slice(-4)}` : a;
}

/** "in 1m 05s" style remaining time; "expired" at or below zero. */
export function remaining(seconds: number): string {
  if (seconds <= 0) return "expired";
  const m = Math.floor(seconds / 60);
  const s = seconds % 60;
  return m > 0 ? `${m}m ${String(s).padStart(2, "0")}s` : `${s}s`;
}

/** host + path of a URL for display; the raw string when it does not parse. */
export function displayUrl(url: string): string {
  try {
    const u = new URL(url);
    return `${u.host}${u.pathname}${u.search}`;
  } catch {
    return url;
  }
}

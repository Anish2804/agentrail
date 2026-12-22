import { formatUnits } from "viem";

/** Exact amount (never rounded): base units -> decimal string. */
export function formatAmount(amount: string, decimals: number): string {
  return formatUnits(BigInt(amount), decimals);
}

/** Exact amount for tables: grouped thousands and at least two decimals ("1,250.50"), never rounded. */
export function formatMoney(amount: string, decimals: number): string {
  const [whole = "0", fraction = ""] = formatAmount(amount, decimals).split(".");
  const grouped = whole.replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  const padded = fraction.padEnd(Math.min(2, decimals), "0");
  return padded === "" ? grouped : `${grouped}.${padded}`;
}

/** `part` of `whole` in percent, for a bar's width only (0..100). A zero limit with spending is full. */
export function percentOf(part: string, whole: string): number {
  const p = BigInt(part);
  const w = BigInt(whole);
  if (p === 0n) return 0;
  if (p >= w) return 100;
  return Number((p * 10_000n) / w) / 100;
}

export function shortAddress(a: string): string {
  return a.length > 12 ? `${a.slice(0, 6)}…${a.slice(-4)}` : a;
}

function span(seconds: number): string {
  if (seconds < 60) return `${seconds}s`;
  if (seconds < 3_600) return `${Math.floor(seconds / 60)}m`;
  if (seconds < 86_400) return `${Math.floor(seconds / 3_600)}h`;
  return `${Math.floor(seconds / 86_400)}d`;
}

/** "12s ago", "in 5m", "now". */
export function relativeTime(at: number, now: number): string {
  const d = Math.floor(now) - at;
  if (d === 0) return "now";
  return d > 0 ? `${span(d)} ago` : `in ${span(-d)}`;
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

/** Block explorer page of a transaction; null on a chain without one (local Anvil). */
export function explorerTx(chainId: number | null, tx: string): string | null {
  return chainId === 84532 ? `https://sepolia.basescan.org/tx/${tx}` : null;
}

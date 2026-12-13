/**
 * Integer-only money helpers. AgentRail never represents money as a float:
 * every amount is a bigint in the token's base units (USDC = 6 decimals).
 */
export const USDC_DECIMALS = 6;

export class AmountFormatError extends Error {
  override readonly name = "AmountFormatError";
}

const DECIMAL_RE = /^(0|[1-9]\d*)(?:\.(\d+))?$/;

/** Parse a human decimal string ("1.5") into base units (1_500_000n). Rejects excess precision. */
export function parseUnits(value: string, decimals: number = USDC_DECIMALS): bigint {
  if (!Number.isInteger(decimals) || decimals < 0 || decimals > 36) {
    throw new AmountFormatError(`invalid decimals: ${decimals}`);
  }
  const match = DECIMAL_RE.exec(value.trim());
  if (!match) throw new AmountFormatError(`not a non-negative decimal string: "${value}"`);
  const whole = match[1] ?? "0";
  const frac = match[2] ?? "";
  if (frac.length > decimals) {
    throw new AmountFormatError(`"${value}" has more than ${decimals} fractional digits`);
  }
  return BigInt(whole) * 10n ** BigInt(decimals) + BigInt(frac.padEnd(decimals, "0") || "0");
}

/** Format base units as an exact decimal string (no rounding, trailing zeros trimmed). */
export function formatUnits(amount: bigint, decimals: number = USDC_DECIMALS): string {
  if (!Number.isInteger(decimals) || decimals < 0 || decimals > 36) {
    throw new AmountFormatError(`invalid decimals: ${decimals}`);
  }
  const negative = amount < 0n;
  const abs = negative ? -amount : amount;
  const base = 10n ** BigInt(decimals);
  const whole = abs / base;
  const frac = (abs % base).toString().padStart(decimals, "0").replace(/0+$/, "");
  return `${negative ? "-" : ""}${whole}${frac ? `.${frac}` : ""}`;
}

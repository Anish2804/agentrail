import { describe, expect, it } from "vitest";
import { AmountFormatError, formatUnits, parseUnits } from "../src/units.js";

describe("parseUnits", () => {
  it.each([
    ["0", 0n],
    ["1", 1_000_000n],
    ["1.5", 1_500_000n],
    ["0.000001", 1n],
    ["500", 500_000_000n],
    ["  2.25 ", 2_250_000n],
  ])("parses %s", (input, expected) => {
    expect(parseUnits(input)).toBe(expected);
  });

  it.each(["", "-1", "1.", ".5", "01", "1e6", "1.0000001", "NaN", "1,5"])("rejects %j", (input) => {
    expect(() => parseUnits(input)).toThrow(AmountFormatError);
  });

  it("supports 18 decimals without precision loss", () => {
    expect(parseUnits("123456789.123456789012345678", 18)).toBe(123456789123456789012345678n);
  });
});

describe("formatUnits", () => {
  it.each([
    [0n, "0"],
    [1n, "0.000001"],
    [1_500_000n, "1.5"],
    [500_000_000n, "500"],
    [-2_250_000n, "-2.25"],
  ])("formats %s", (input, expected) => {
    expect(formatUnits(input)).toBe(expected);
  });

  it("round-trips", () => {
    for (const v of [0n, 1n, 999_999n, 10n ** 30n + 7n]) expect(parseUnits(formatUnits(v))).toBe(v);
  });

  it("rejects invalid decimals", () => {
    expect(() => formatUnits(1n, -1)).toThrow(AmountFormatError);
  });
});

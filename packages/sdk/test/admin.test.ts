import { decodeAbiParameters, decodeFunctionData, size, slice } from "viem";
import { describe, expect, it } from "vitest";
import {
  agentAccountAbi,
  dummyPasskeySignature,
  encodeInstallSpendGuard,
  encodePasskeySignature,
  encodeSetCap,
  encodeSetPaused,
  spendGuardHookAbi,
} from "../src/index.js";

const HOOK = "0x00000000000000000000000000000000000000A1" as const;
const USDC = "0x00000000000000000000000000000000000000b2" as const;

describe("owner changes", () => {
  it("encodes the kill switch in both directions", () => {
    for (const paused of [true, false])
      expect(decodeFunctionData({ abi: agentAccountAbi, data: encodeSetPaused(paused) })).toEqual({
        functionName: "setPaused",
        args: [paused],
      });
  });

  it("installs the spend guard as a hook (module type 4) with its caps", () => {
    const { functionName, args } = decodeFunctionData({
      abi: agentAccountAbi,
      data: encodeInstallSpendGuard(HOOK, [{ asset: USDC, cap: 5n }]),
    });
    expect([functionName, args[0], args[1]]).toEqual(["installModule", 4n, HOOK]);
    const [assets, caps] = decodeAbiParameters(
      [{ type: "address[]" }, { type: "uint128[]" }],
      args[2] as `0x${string}`,
    );
    expect([assets.map((a) => a.toLowerCase()), caps]).toEqual([[USDC], [5n]]);
  });

  it("changes a cap through configureModule", () => {
    const outer = decodeFunctionData({
      abi: agentAccountAbi,
      data: encodeSetCap(HOOK, { asset: USDC, cap: 0n }),
    });
    expect([outer.functionName, outer.args[0]]).toEqual(["configureModule", HOOK]);
    const inner = decodeFunctionData({ abi: spendGuardHookAbi, data: outer.args[1] as `0x${string}` });
    expect([inner.functionName, inner.args[1]]).toEqual(["setCap", 0n]);
  });

  it("the placeholder signature is not shorter than a real browser assertion", () => {
    const dummy = dummyPasskeySignature(HOOK);
    const real = encodePasskeySignature(HOOK, {
      authenticatorData: `0x${"11".repeat(37)}`,
      clientDataJSON: `{"type":"webauthn.get","challenge":"${"A".repeat(43)}","origin":"http://localhost:13000","crossOrigin":false}`,
      r: 1n,
      s: 1n,
    });
    expect(slice(dummy, 0, 20).toLowerCase()).toBe(HOOK.toLowerCase());
    expect(size(dummy)).toBeGreaterThanOrEqual(size(real));
  });
});

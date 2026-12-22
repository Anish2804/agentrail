import {
  bytesToHex,
  concat,
  encodeAbiParameters,
  encodeFunctionData,
  sha256,
  stringToBytes,
  type Address,
  type Hex,
} from "viem";
import { agentAccountAbi, spendGuardHookAbi } from "./generated/abis.js";
import { encodePasskeySignature } from "./passkey.js";

/** Owner-only account changes (validated by the owner's passkey, ADR-018 to ADR-020). */

export interface AssetCap {
  readonly asset: Address;
  /** Rolling 24 h outflow cap in the asset's base units. 0 stops guarding the asset. */
  readonly cap: bigint;
}

/** The kill switch. */
export function encodeSetPaused(paused: boolean): Hex {
  return encodeFunctionData({ abi: agentAccountAbi, functionName: "setPaused", args: [paused] });
}

/** `installModule(hook type 4, spendGuard, abi.encode(assets, caps))`. */
export function encodeInstallSpendGuard(hook: Address, caps: readonly AssetCap[]): Hex {
  const init = encodeAbiParameters(
    [{ type: "address[]" }, { type: "uint128[]" }],
    [caps.map((c) => c.asset), caps.map((c) => c.cap)],
  );
  return encodeFunctionData({ abi: agentAccountAbi, functionName: "installModule", args: [4n, hook, init] });
}

/** `configureModule(spendGuard, setCap(asset, cap))`. */
export function encodeSetCap(hook: Address, c: AssetCap): Hex {
  const data = encodeFunctionData({
    abi: spendGuardHookAbi,
    functionName: "setCap",
    args: [c.asset, c.cap],
  });
  return encodeFunctionData({ abi: agentAccountAbi, functionName: "configureModule", args: [hook, data] });
}

/** Placeholder owner signature for gas estimation: well-formed, never valid, and as long as a browser's assertion
 *  (some browsers add members to clientDataJSON), so preVerificationGas is not under-estimated. */
export function dummyPasskeySignature(validator: Address): Hex {
  const challenge = "A".repeat(43);
  const clientDataJSON = `{"type":"webauthn.get","challenge":"${challenge}","origin":"https://${"a".repeat(60)}","crossOrigin":false,"other_keys_can_be_added_here":"${"x".repeat(120)}"}`;
  const authenticatorData = concat([sha256(bytesToHex(stringToBytes("dummy"))), "0x05", "0xffffffff"]);
  const filler = BigInt(`0x${"7f".repeat(32)}`);
  return encodePasskeySignature(validator, { authenticatorData, clientDataJSON, r: filler, s: filler });
}

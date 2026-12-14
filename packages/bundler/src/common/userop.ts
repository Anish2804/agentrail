import { getAddress, isAddress, isHex, type Address, type Hex } from "viem";
import type { UserOp } from "@agentrail/sdk";

/** Boundary validation of an ERC-7677 / ERC-4337 v0.7 RPC user operation (hex-encoded quantities). */
export class InvalidUserOpError extends Error {}

const MAX_UINT128 = (1n << 128n) - 1n;

function obj(v: unknown): Record<string, unknown> {
  if (typeof v !== "object" || v === null || Array.isArray(v))
    throw new InvalidUserOpError("userOp must be an object");
  return v as Record<string, unknown>;
}

function address(o: Record<string, unknown>, k: string): Address {
  const v = o[k];
  if (typeof v !== "string" || !isAddress(v)) throw new InvalidUserOpError(`userOp.${k} must be an address`);
  return getAddress(v);
}

function bytes(o: Record<string, unknown>, k: string, optional = false): Hex | undefined {
  const v = o[k];
  if (v === undefined || v === null) {
    if (optional) return undefined;
    throw new InvalidUserOpError(`userOp.${k} is required`);
  }
  if (typeof v !== "string" || !isHex(v) || v.length % 2 !== 0)
    throw new InvalidUserOpError(`userOp.${k} must be hex bytes`);
  return v;
}

function quantity(o: Record<string, unknown>, k: string, max: bigint, optional = false): bigint | undefined {
  const v = o[k];
  if (v === undefined || v === null) {
    if (optional) return undefined;
    throw new InvalidUserOpError(`userOp.${k} is required`);
  }
  if (typeof v !== "string" || !/^0x[0-9a-fA-F]{1,64}$/.test(v))
    throw new InvalidUserOpError(`userOp.${k} must be a hex quantity`);
  const n = BigInt(v);
  if (n > max) throw new InvalidUserOpError(`userOp.${k} out of range`);
  return n;
}

/**
 * Parses an RPC user operation. With `withPaymaster` (bundler input) the paymaster fields are parsed too and must be
 * all present or all absent; the sponsor (ERC-7677 input) ignores them.
 */
export function parseRpcUserOp(raw: unknown, withPaymaster = false): UserOp {
  const o = obj(raw);
  const factory = o.factory === undefined || o.factory === null ? undefined : address(o, "factory");
  const op: UserOp = {
    sender: address(o, "sender"),
    nonce: quantity(o, "nonce", (1n << 256n) - 1n) ?? 0n,
    callData: bytes(o, "callData") ?? "0x",
    callGasLimit: quantity(o, "callGasLimit", MAX_UINT128) ?? 0n,
    verificationGasLimit: quantity(o, "verificationGasLimit", MAX_UINT128) ?? 0n,
    preVerificationGas: quantity(o, "preVerificationGas", MAX_UINT128) ?? 0n,
    maxFeePerGas: quantity(o, "maxFeePerGas", MAX_UINT128) ?? 0n,
    maxPriorityFeePerGas: quantity(o, "maxPriorityFeePerGas", MAX_UINT128) ?? 0n,
    signature: bytes(o, "signature", true) ?? "0x",
  };
  const withFactory: UserOp =
    factory === undefined ? op : { ...op, factory, factoryData: bytes(o, "factoryData", true) ?? "0x" };
  if (!withPaymaster) return withFactory;
  if (o.paymaster === undefined || o.paymaster === null) {
    for (const k of ["paymasterData", "paymasterVerificationGasLimit", "paymasterPostOpGasLimit"])
      if (o[k] !== undefined && o[k] !== null)
        throw new InvalidUserOpError(`userOp.${k} given without paymaster`);
    return withFactory;
  }
  return {
    ...withFactory,
    paymaster: address(o, "paymaster"),
    paymasterVerificationGasLimit: quantity(o, "paymasterVerificationGasLimit", MAX_UINT128) ?? 0n,
    paymasterPostOpGasLimit: quantity(o, "paymasterPostOpGasLimit", MAX_UINT128) ?? 0n,
    paymasterData: bytes(o, "paymasterData", true) ?? "0x",
  };
}

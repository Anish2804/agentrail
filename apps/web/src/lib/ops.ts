import { encodeCreateAccount, ENTRYPOINT_V07, maxCostOf, userOpHash, type UserOp } from "@agentrail/sdk";
import { hexToBigInt, isAddressEqual, toHex, type Address, type Hex } from "viem";
import { formatUserOperationRequest } from "viem/account-abstraction";
import type { Attempt } from "./attacks";
import { encodeChange, type Change, type Modules } from "./policy";
import { addr, int, obj, str, WireError } from "./wire";

/** Owner operations: built by the page, priced by the console server, checked and signed here (ADR-052). */

/** What a change needs to know about the account. */
export interface OpTarget {
  readonly chainId: number;
  readonly account: Address;
  readonly modules: Modules;
  /** Set for an account that does not exist yet: the operation creates it. */
  readonly create: { readonly ownerInitData: Hex; readonly salt: bigint } | null;
}

export interface OpRequest {
  readonly sender: Address;
  readonly callData: Hex;
  readonly factoryData: Hex | null;
}

export function opRequest(t: OpTarget, c: Change): OpRequest {
  return {
    sender: t.account,
    callData: encodeChange(c, t.modules),
    factoryData: t.create === null ? null : encodeCreateAccount(t.create.ownerInitData, t.create.salt),
  };
}

const HEX = /^0x([0-9a-f]{2})*$/i;
const QUANTITY = /^0x[0-9a-f]{1,64}$/i;

function bytes(o: Record<string, unknown>, k: string): Hex {
  const v = str(o, k);
  if (!HEX.test(v)) throw new WireError(`${k}: not bytes`);
  return v as Hex;
}

function quantity(o: Record<string, unknown>, k: string): bigint {
  const v = str(o, k);
  if (!QUANTITY.test(v)) throw new WireError(`${k}: not a quantity`);
  return hexToBigInt(v as Hex);
}

/** A user operation in the bundler's JSON shape. */
export function parseUserOp(v: unknown): UserOp {
  const o = obj(v, "op");
  return {
    sender: addr(o, "sender"),
    nonce: quantity(o, "nonce"),
    callData: bytes(o, "callData"),
    callGasLimit: quantity(o, "callGasLimit"),
    verificationGasLimit: quantity(o, "verificationGasLimit"),
    preVerificationGas: quantity(o, "preVerificationGas"),
    maxFeePerGas: quantity(o, "maxFeePerGas"),
    maxPriorityFeePerGas: quantity(o, "maxPriorityFeePerGas"),
    signature: bytes(o, "signature"),
    ...(o.factory === undefined ? {} : { factory: addr(o, "factory"), factoryData: bytes(o, "factoryData") }),
    ...(o.paymaster === undefined
      ? {}
      : {
          paymaster: addr(o, "paymaster"),
          paymasterData: bytes(o, "paymasterData"),
          paymasterVerificationGasLimit: quantity(o, "paymasterVerificationGasLimit"),
          paymasterPostOpGasLimit: quantity(o, "paymasterPostOpGasLimit"),
        }),
  };
}

/** Most the account may pay for gas itself (testnet fees are far below this). */
export const MAX_OWN_GAS_WEI = 10n ** 16n;

export type Unsignable = "op_changed" | "wrong_chain" | "fee_too_high";

/** The server prices the operation, but the page decides what is signed: same account, same change, same factory call,
 *  same chain, and a bounded fee when the account pays for itself. */
export function checkPrepared(
  t: OpTarget,
  want: OpRequest,
  op: UserOp,
  chainId: number,
): { ok: true; hash: Hex; sponsored: boolean } | { ok: false; reason: Unsignable } {
  if (chainId !== t.chainId) return { ok: false, reason: "wrong_chain" };
  const same = (a: Hex | null | undefined, b: Hex | null | undefined) =>
    (a ?? "").toLowerCase() === (b ?? "").toLowerCase();
  if (
    !isAddressEqual(op.sender, want.sender) ||
    !same(op.callData, want.callData) ||
    !same(op.factoryData, want.factoryData) ||
    !same(op.factory, want.factoryData === null ? null : t.modules.factory)
  )
    return { ok: false, reason: "op_changed" };
  const sponsored = op.paymaster !== undefined;
  if (!sponsored && maxCostOf(op) > MAX_OWN_GAS_WEI) return { ok: false, reason: "fee_too_high" };
  return { ok: true, hash: userOpHash(op, chainId, ENTRYPOINT_V07), sponsored };
}

export type OpStatus =
  | { readonly state: "pending" }
  | { readonly state: "confirmed" | "reverted"; readonly tx: Hex; readonly block: number };

export function parseOpStatus(v: unknown): OpStatus {
  const o = obj(v, "status");
  if (o.state === "pending") return { state: "pending" };
  if (o.state !== "confirmed" && o.state !== "reverted") throw new WireError("state: unknown value");
  return { state: o.state, tx: bytes(o, "tx"), block: int(o, "block") };
}

export function parseOpRequest(v: unknown): OpRequest {
  const o = obj(v, "request");
  return {
    sender: addr(o, "sender"),
    callData: bytes(o, "callData"),
    factoryData: o.factoryData === null ? null : bytes(o, "factoryData"),
  };
}

/** JSON shape of an operation (bundler RPC style), read back by `parseUserOp`. */
export function toWire(op: UserOp): Record<string, unknown> {
  return { ...formatUserOperationRequest(op) };
}

/** An arena attempt, as the page posts it. */
export function parseAttempt(v: unknown): Attempt {
  const o = obj(v, "attempt");
  if (o.kind === "op") {
    const op = parseUserOp(o.op);
    if (op.factory !== undefined || op.paymaster !== undefined) throw new WireError("op: agent key only");
    return { kind: "op", op };
  }
  if (o.kind !== "x402") throw new WireError("kind: unknown");
  const a = obj(o.authorization, "authorization");
  return {
    kind: "x402",
    signature: bytes(o, "signature"),
    authorization: {
      from: addr(a, "from"),
      to: addr(a, "to"),
      value: quantity(a, "value"),
      validAfter: quantity(a, "validAfter"),
      validBefore: quantity(a, "validBefore"),
      nonce: bytes(a, "nonce"),
    },
  };
}

export function attemptWire(a: Attempt): Record<string, unknown> {
  if (a.kind === "op") return { kind: a.kind, op: toWire(a.op) };
  const { value, validAfter, validBefore } = a.authorization;
  return {
    ...a,
    authorization: {
      ...a.authorization,
      value: toHex(value),
      validAfter: toHex(validAfter),
      validBefore: toHex(validBefore),
    },
  };
}

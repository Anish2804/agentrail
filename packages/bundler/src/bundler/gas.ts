import {
  encodeAbiParameters,
  getAbiItem,
  hexToBytes,
  toFunctionSelector,
  type AbiParameter,
  type Address,
  type Hex,
} from "viem";
import { entryPoint07Abi, toPackedUserOperation } from "viem/account-abstraction";
import type { UserOp } from "@agentrail/sdk";
import type { TraceCall, ValidationTrace } from "./tracer.js";
import { SEL, SENDER_CREATOR } from "./rules.js";

/**
 * preVerificationGas: the op's share of the bundle's calldata and fixed costs, which the EntryPoint cannot meter
 * (L1 chains; the OP-stack L1 data fee is not included, see ADR-034). Values as used by the reference bundler.
 */
export const PVG_OVERHEAD = {
  fixed: 21_000n,
  perUserOp: 18_300n,
  perUserOpWord: 4n,
  zeroByte: 4n,
  nonZeroByte: 16n,
  bundleSize: 1n,
} as const;

/** Placeholder written into the op's own preVerificationGas field so the result does not depend on it. */
const PVG_PLACEHOLDER = 0x0fffffn;

const handleOps = getAbiItem({ abi: entryPoint07Abi, name: "handleOps" });
/** The PackedUserOperation tuple type, taken from the EntryPoint ABI's handleOps(PackedUserOperation[], address). */
const PACKED_TUPLE: AbiParameter = { ...handleOps.inputs[0], type: "tuple" };

export function calcPreVerificationGas(op: UserOp): bigint {
  const packed = toPackedUserOperation({ ...op, preVerificationGas: PVG_PLACEHOLDER });
  const bytes = hexToBytes(encodeAbiParameters([PACKED_TUPLE], [packed]));
  let cost = 0n;
  for (const b of bytes) cost += b === 0 ? PVG_OVERHEAD.zeroByte : PVG_OVERHEAD.nonZeroByte;
  const words = BigInt(Math.ceil(bytes.length / 32));
  return (
    cost +
    PVG_OVERHEAD.fixed / PVG_OVERHEAD.bundleSize +
    PVG_OVERHEAD.perUserOp +
    PVG_OVERHEAD.perUserOpWord * words
  );
}

export const POST_OP_SELECTOR: Hex = toFunctionSelector("postOp(uint8,bytes,uint256,uint256)");
export const INNER_HANDLE_OP_SELECTOR: Hex = toFunctionSelector(
  getAbiItem({ abi: entryPoint07Abi, name: "innerHandleOp" }),
);

/** Margins on measured gas (validation: warm/cold differences and the EntryPoint's own accounting). */
const pct = (g: bigint, percent: bigint): bigint => (g * (100n + percent) + 99n) / 100n;

export interface GasEstimate {
  readonly preVerificationGas: bigint;
  readonly verificationGasLimit: bigint;
  readonly callGasLimit: bigint;
  readonly paymasterVerificationGasLimit?: bigint;
  readonly paymasterPostOpGasLimit?: bigint;
}

export class ExecutionReverted extends Error {
  constructor(readonly revertData: Hex | undefined) {
    super("execution reverted");
  }
}

/**
 * Derives gas limits from a VALIDATION_TRACER trace of simulateHandleOp: factory + account validation frames,
 * paymaster validation frame, and, inside innerHandleOp, the execution call to the sender and postOp.
 */
export function gasFromTrace(op: UserOp, trace: ValidationTrace, entryPoint: Address): GasEstimate {
  const lower = (a: string): string => a.toLowerCase();
  const sender = lower(op.sender);
  let creation = 0n;
  let account = 0n;
  let paymaster = 0n;
  let exec: TraceCall | undefined;
  let postOp: TraceCall | undefined;
  for (const seg of trace.segments) {
    const to = lower(seg.to);
    if (to === lower(SENDER_CREATOR) && seg.sel === SEL.createSender) creation += BigInt(seg.gasUsed);
    else if (to === sender && seg.sel === SEL.validateUserOp) account += BigInt(seg.gasUsed);
    else if (
      op.paymaster !== undefined &&
      to === lower(op.paymaster) &&
      seg.sel === SEL.validatePaymasterUserOp
    )
      paymaster += BigInt(seg.gasUsed);
    else if (to === lower(entryPoint) && seg.sel === INNER_HANDLE_OP_SELECTOR) {
      for (const c of seg.calls) {
        if (c.depth !== 2) continue;
        if (lower(c.to) === sender) exec = c;
        else if (
          op.paymaster !== undefined &&
          lower(c.to) === lower(op.paymaster) &&
          c.sel === POST_OP_SELECTOR
        )
          postOp = c;
      }
    }
  }
  if (exec?.err !== undefined && exec.err !== null) throw new ExecutionReverted(exec.out as Hex | undefined);
  const base: GasEstimate = {
    preVerificationGas: calcPreVerificationGas(op),
    verificationGasLimit: pct(creation + account, 20n) + 20_000n,
    // the EntryPoint passes exactly callGasLimit to the call; 63/64 of it must cover the measured use
    callGasLimit: exec === undefined ? 0n : pct((BigInt(exec.gasUsed) * 64n) / 63n, 10n),
  };
  if (op.paymaster === undefined) return base;
  return {
    ...base,
    paymasterVerificationGasLimit: pct(paymaster, 20n) + 10_000n,
    paymasterPostOpGasLimit: postOp === undefined ? 0n : pct(BigInt(postOp.gasUsed), 20n) + 5_000n,
  };
}

/** Limits used for the estimation simulation where the client left them at zero. */
export const ESTIMATION_LIMITS = {
  verificationGasLimit: 1_500_000n,
  callGasLimit: 2_000_000n,
  paymasterVerificationGasLimit: 500_000n,
  paymasterPostOpGasLimit: 300_000n,
} as const;

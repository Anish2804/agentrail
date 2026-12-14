import { readFileSync } from "node:fs";
import {
  decodeErrorResult,
  decodeFunctionResult,
  encodeFunctionData,
  keccak256,
  numberToHex,
  type Abi,
  type Address,
  type Hex,
  type PublicClient,
} from "viem";
import { entryPoint07Abi, toPackedUserOperation } from "viem/account-abstraction";
import type { UserOp } from "@agentrail/sdk";
import { VALIDATION_TRACER, type ValidationTrace } from "./tracer.js";
import type { StakeInfo } from "./rules.js";

/** EntryPointSimulations v0.7 (vendored, reproducible: scripts/bundler/build-simulations.sh). */
export interface SimulationsArtifact {
  readonly abi: Abi;
  readonly runtime: Hex;
  readonly keccak256: Hex;
}

export function loadSimulations(path?: string): SimulationsArtifact {
  const url = path ?? new URL("../../../../infra/bundler/entrypoint-simulations-v0.7.json", import.meta.url);
  const art = JSON.parse(readFileSync(url, "utf8")) as SimulationsArtifact;
  if (keccak256(art.runtime) !== art.keccak256)
    throw new Error("EntryPointSimulations artifact hash mismatch");
  return art;
}

export interface ReturnInfo {
  readonly preOpGas: bigint;
  readonly prefund: bigint;
  readonly accountValidationData: bigint;
  readonly paymasterValidationData: bigint;
  readonly paymasterContext: Hex;
}

export interface ValidationResult {
  readonly returnInfo: ReturnInfo;
  readonly senderInfo: StakeInfo;
  readonly factoryInfo: StakeInfo;
  readonly paymasterInfo: StakeInfo;
  readonly aggregator: Address;
}

export interface ExecutionResult {
  readonly preOpGas: bigint;
  readonly paid: bigint;
  readonly accountValidationData: bigint;
  readonly paymasterValidationData: bigint;
}

/** An EntryPoint FailedOp / FailedOpWithRevert, or another revert, from simulation or handleOps. */
export class SimulationFailed extends Error {
  constructor(
    readonly reason: string,
    readonly opIndex: number | undefined,
    readonly inner: Hex | undefined,
  ) {
    super(reason);
  }
}

export function decodeRevert(data: Hex): SimulationFailed {
  try {
    const e = decodeErrorResult({ abi: entryPoint07Abi, data });
    if (e.errorName === "FailedOp") return new SimulationFailed(e.args[1], Number(e.args[0]), undefined);
    if (e.errorName === "FailedOpWithRevert")
      return new SimulationFailed(e.args[1], Number(e.args[0]), e.args[2]);
    // viem's decoder also returns Solidity's built-in Error(string), which the ABI's types do not list
    const name: string = e.errorName;
    if (name === "Error")
      return new SimulationFailed(String((e.args as readonly unknown[])[0]), undefined, undefined);
    return new SimulationFailed(e.errorName, undefined, data);
  } catch {
    try {
      const e = decodeErrorResult({
        abi: [{ type: "error", name: "Error", inputs: [{ type: "string" }] }],
        data,
      });
      return new SimulationFailed(e.args[0], undefined, undefined);
    } catch {
      return new SimulationFailed(`reverted (${data.slice(0, 10)})`, undefined, data);
    }
  }
}

/** Validation data -> aggregator / sigFailed, validAfter, validUntil (0 = no expiry). */
export function parseValidationData(vd: bigint): {
  aggregator: Address;
  validAfter: bigint;
  validUntil: bigint;
} {
  const mask48 = (1n << 48n) - 1n;
  return {
    aggregator: numberToHex(vd & ((1n << 160n) - 1n), { size: 20 }),
    validUntil: (vd >> 160n) & mask48,
    validAfter: (vd >> 208n) & mask48,
  };
}

export type StateOverride = Record<string, Record<string, unknown>>;

interface RawTraceClient {
  request(args: { method: string; params: unknown[] }): Promise<unknown>;
}

const SIMULATION_GAS = 30_000_000n;

/** Runs EntryPointSimulations in eth_call / debug_traceCall with its code overriding the EntryPoint address. */
export class EntryPointSim {
  constructor(
    private readonly client: PublicClient,
    readonly entryPoint: Address,
    private readonly sim: SimulationsArtifact,
  ) {}

  private overrides(extra?: StateOverride): StateOverride {
    const epKey = this.entryPoint.toLowerCase();
    const merged: StateOverride = {};
    for (const [k, v] of Object.entries(extra ?? {})) merged[k.toLowerCase()] = v;
    merged[epKey] = { ...(merged[epKey] ?? {}), code: this.sim.runtime };
    return merged;
  }

  private async trace(data: Hex, extra?: StateOverride): Promise<ValidationTrace> {
    const raw = this.client as unknown as RawTraceClient;
    return (await raw.request({
      method: "debug_traceCall",
      params: [
        { to: this.entryPoint, data, gas: numberToHex(SIMULATION_GAS) },
        "latest",
        { tracer: VALIDATION_TRACER, stateOverrides: this.overrides(extra) },
      ],
    })) as ValidationTrace;
  }

  /** eth_call without tracing (unsafe mode): returns the raw output or throws SimulationFailed. */
  private async call(data: Hex): Promise<Hex> {
    const raw = this.client as unknown as RawTraceClient;
    try {
      return (await raw.request({
        method: "eth_call",
        params: [{ to: this.entryPoint, data, gas: numberToHex(SIMULATION_GAS) }, "latest", this.overrides()],
      })) as Hex;
    } catch (e) {
      const data = revertDataOf(e);
      if (data !== undefined) throw decodeRevert(data);
      throw e;
    }
  }

  /** simulateValidation; with `traced` also returns the ERC-7562 trace. Throws SimulationFailed on revert. */
  async simulateValidation(
    op: UserOp,
    traced: boolean,
  ): Promise<{ result: ValidationResult; trace: ValidationTrace | undefined }> {
    const data = encodeFunctionData({
      abi: this.sim.abi,
      functionName: "simulateValidation",
      args: [toPackedUserOperation(op)],
    });
    let out: Hex;
    let trace: ValidationTrace | undefined;
    if (traced) {
      trace = await this.trace(data);
      if (trace.err !== null) throw decodeRevert(trace.out as Hex);
      out = trace.out as Hex;
    } else {
      out = await this.call(data);
    }
    return { result: decodeValidationResult(this.sim.abi, out), trace };
  }

  /** simulateHandleOp (validation + execution, signature failures reported not reverted), traced for gas. */
  async simulateHandleOp(
    op: UserOp,
    stateOverride?: StateOverride,
  ): Promise<{ result: ExecutionResult; trace: ValidationTrace }> {
    const data = encodeFunctionData({
      abi: this.sim.abi,
      functionName: "simulateHandleOp",
      args: [toPackedUserOperation(op), "0x0000000000000000000000000000000000000000", "0x"],
    });
    const trace = await this.trace(data, stateOverride);
    if (trace.err !== null) throw decodeRevert(trace.out as Hex);
    const r = decodeFunctionResult({
      abi: this.sim.abi,
      functionName: "simulateHandleOp",
      data: trace.out as Hex,
    }) as {
      preOpGas: bigint;
      paid: bigint;
      accountValidationData: bigint;
      paymasterValidationData: bigint;
    };
    return {
      result: {
        preOpGas: r.preOpGas,
        paid: r.paid,
        accountValidationData: r.accountValidationData,
        paymasterValidationData: r.paymasterValidationData,
      },
      trace,
    };
  }
}

function decodeValidationResult(abi: Abi, out: Hex): ValidationResult {
  const r = decodeFunctionResult({ abi, functionName: "simulateValidation", data: out }) as {
    returnInfo: ReturnInfo;
    senderInfo: StakeInfo;
    factoryInfo: StakeInfo;
    paymasterInfo: StakeInfo;
    aggregatorInfo: { aggregator: Address };
  };
  return {
    returnInfo: r.returnInfo,
    senderInfo: r.senderInfo,
    factoryInfo: r.factoryInfo,
    paymasterInfo: r.paymasterInfo,
    aggregator: r.aggregatorInfo.aggregator,
  };
}

/** Finds the revert data in a viem / JSON-RPC error chain (eth_call returns it as error.data). */
export function revertDataOf(e: unknown): Hex | undefined {
  let cur: unknown = e;
  for (let i = 0; i < 8 && typeof cur === "object" && cur !== null; i++) {
    const o = cur as { data?: unknown; cause?: unknown };
    if (typeof o.data === "string" && /^0x[0-9a-fA-F]*$/.test(o.data) && o.data.length >= 10)
      return o.data as Hex;
    if (typeof o.data === "object" && o.data !== null) {
      const d = (o.data as { data?: unknown }).data;
      if (typeof d === "string" && /^0x[0-9a-fA-F]*$/.test(d) && d.length >= 10) return d as Hex;
    }
    cur = o.cause;
  }
  return undefined;
}

export { entryPoint07Abi };

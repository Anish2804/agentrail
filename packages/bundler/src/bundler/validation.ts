import { getAddress, type Address, type Hex, type PublicClient } from "viem";
import type { UserOp } from "@agentrail/sdk";
import { RpcError } from "../common/jsonrpc.js";
import { EntryPointSim, parseValidationData, SimulationFailed, type ValidationResult } from "./entrypoint.js";
import { calcPreVerificationGas } from "./gas.js";
import { checkRules, isStaked, type StakeInfo, type Violation } from "./rules.js";
import type { ValidationTrace } from "./tracer.js";

/** ERC-4337 bundler RPC error codes (ERC-7769). */
export const AA_ERRORS = {
  invalidFields: -32602,
  rejectedByEpOrAccount: -32500,
  rejectedByPaymaster: -32501,
  bannedOpcode: -32502,
  shortDeadline: -32503,
  bannedOrThrottled: -32504,
  stakeTooLow: -32505,
  unsupportedAggregator: -32506,
  invalidSignature: -32507,
  executionReverted: -32521,
} as const;

/** An op must stay valid at least this long after it is accepted. */
export const MIN_VALIDITY_SECONDS = 30n;

export interface Entities {
  readonly sender: Address;
  readonly factory: Address | undefined;
  readonly paymaster: Address | undefined;
}

export interface ValidatedOp {
  readonly op: UserOp;
  readonly entities: Entities;
  readonly result: ValidationResult;
  /** storage addresses the validation touched (other than the sender's own), for bundle conflict checks */
  readonly accessedAddresses: ReadonlySet<string>;
  readonly stakedSender: boolean;
  readonly stakedFactory: boolean;
  readonly stakedPaymaster: boolean;
  readonly validUntil: bigint;
}

export interface ValidatorOptions {
  readonly safeMode: boolean;
  readonly minStake: bigint;
  readonly minUnstakeDelaySec: bigint;
  readonly maxVerificationGas: bigint;
}

export function entitiesOf(op: UserOp): Entities {
  return {
    sender: getAddress(op.sender),
    factory: op.factory === undefined ? undefined : getAddress(op.factory),
    paymaster: op.paymaster === undefined ? undefined : getAddress(op.paymaster),
  };
}

function failedToRpc(e: SimulationFailed): RpcError {
  const data = e.inner === undefined ? undefined : { reason: e.reason, revertData: e.inner };
  const code = e.reason.startsWith("AA3") ? AA_ERRORS.rejectedByPaymaster : AA_ERRORS.rejectedByEpOrAccount;
  return new RpcError(code, e.reason, data);
}

export function violationsToRpc(v: readonly Violation[]): RpcError {
  const stakeOnly = v.every((x) => x.code === AA_ERRORS.stakeTooLow);
  return new RpcError(
    stakeOnly ? AA_ERRORS.stakeTooLow : AA_ERRORS.bannedOpcode,
    `ERC-7562 violation: ${v.map((x) => `${x.rule} ${x.message}`).join("; ")}`,
    { violations: v.map((x) => ({ rule: x.rule, entity: x.entity, message: x.message })) },
  );
}

/** Validates user operations: field checks, simulateValidation, signature / time range, ERC-7562 rules. */
export class UserOpValidator {
  constructor(
    private readonly client: PublicClient,
    private readonly sim: EntryPointSim,
    private readonly opts: ValidatorOptions,
  ) {}

  /** Cheap checks that need no simulation. */
  preflight(op: UserOp, baseFee: bigint): void {
    const bad = (m: string): never => {
      throw new RpcError(AA_ERRORS.invalidFields, m);
    };
    if (op.maxPriorityFeePerGas > op.maxFeePerGas) bad("maxPriorityFeePerGas above maxFeePerGas");
    if (op.maxFeePerGas < baseFee) bad(`maxFeePerGas ${op.maxFeePerGas} below base fee ${baseFee}`);
    if (op.verificationGasLimit > this.opts.maxVerificationGas)
      bad("verificationGasLimit above bundler maximum");
    if ((op.paymasterVerificationGasLimit ?? 0n) > this.opts.maxVerificationGas)
      bad("paymasterVerificationGasLimit above bundler maximum");
    const minPvg = calcPreVerificationGas(op);
    if (op.preVerificationGas < minPvg) bad(`preVerificationGas ${op.preVerificationGas} below ${minPvg}`);
    if (op.signature === "0x") bad("signature is empty");
  }

  /** Full validation. Throws RpcError with an ERC-4337 code; returns what the mempool and bundler need. */
  async validate(op: UserOp): Promise<ValidatedOp> {
    const entities = entitiesOf(op);
    let result: ValidationResult;
    let trace: ValidationTrace | undefined;
    try {
      ({ result, trace } = await this.sim.simulateValidation(op, this.opts.safeMode));
    } catch (e) {
      if (e instanceof SimulationFailed) throw failedToRpc(e);
      throw e;
    }
    const account = parseValidationData(result.returnInfo.accountValidationData);
    const pm = parseValidationData(result.returnInfo.paymasterValidationData);
    const one = "0x0000000000000000000000000000000000000001";
    const zero = "0x0000000000000000000000000000000000000000";
    if (account.aggregator === one)
      throw new RpcError(AA_ERRORS.invalidSignature, "account signature check failed");
    if (pm.aggregator === one)
      throw new RpcError(AA_ERRORS.invalidSignature, "paymaster signature check failed");
    if (account.aggregator !== zero || result.aggregator !== zero)
      throw new RpcError(AA_ERRORS.unsupportedAggregator, "signature aggregators are not supported");

    const now = (await this.client.getBlock({ blockTag: "latest" })).timestamp;
    const until = [account.validUntil, pm.validUntil].filter((x) => x !== 0n);
    const validUntil = until.length === 0 ? 0n : until.reduce((a, b) => (a < b ? a : b));
    const validAfter = account.validAfter > pm.validAfter ? account.validAfter : pm.validAfter;
    if (validAfter > now) throw new RpcError(AA_ERRORS.shortDeadline, `not valid until ${validAfter}`);
    if (validUntil !== 0n && validUntil < now + MIN_VALIDITY_SECONDS)
      throw new RpcError(AA_ERRORS.shortDeadline, `expires at ${validUntil}, too soon`);

    const stakes: Partial<Record<"factory" | "account" | "paymaster", StakeInfo>> = {
      account: result.senderInfo,
    };
    if (entities.factory !== undefined) stakes.factory = result.factoryInfo;
    if (entities.paymaster !== undefined) stakes.paymaster = result.paymasterInfo;
    const accessed = new Set<string>();
    if (trace !== undefined) {
      const violations = checkRules(trace, {
        entryPoint: this.sim.entryPoint,
        sender: entities.sender,
        ...(entities.factory === undefined ? {} : { factory: entities.factory }),
        ...(entities.paymaster === undefined ? {} : { paymaster: entities.paymaster }),
        stakes,
        minStake: this.opts.minStake,
        minUnstakeDelaySec: this.opts.minUnstakeDelaySec,
        paymasterContextLength: (result.returnInfo.paymasterContext.length - 2) / 2,
      });
      if (violations.length > 0) throw violationsToRpc(violations);
      for (const seg of trace.segments)
        for (const a of Object.keys(seg.storage))
          if (a.toLowerCase() !== entities.sender.toLowerCase()) accessed.add(a.toLowerCase());
    }
    const staked = (s: StakeInfo): boolean => isStaked(s, this.opts.minStake, this.opts.minUnstakeDelaySec);
    return {
      op,
      entities,
      result,
      accessedAddresses: accessed,
      stakedSender: staked(result.senderInfo),
      stakedFactory: entities.factory !== undefined && staked(result.factoryInfo),
      stakedPaymaster: entities.paymaster !== undefined && staked(result.paymasterInfo),
      validUntil,
    };
  }
}

export type { Hex };

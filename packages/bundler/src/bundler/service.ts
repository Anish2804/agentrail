import { getAddress, type Address, type Hex, type PublicClient } from "viem";
import { formatUserOperationRequest, getUserOperationHash } from "viem/account-abstraction";
import type { UserOp } from "@agentrail/sdk";
import { RpcError, type Logger } from "../common/jsonrpc.js";
import { SimulationFailed, type EntryPointSim, type StateOverride } from "./entrypoint.js";
import type { Executor } from "./executor.js";
import {
  calcPreVerificationGas,
  ESTIMATION_LIMITS,
  ExecutionReverted,
  gasFromTrace,
  type GasEstimate,
} from "./gas.js";
import type { Mempool } from "./mempool.js";
import type { BundlerMetrics } from "./metrics.js";
import type { Persistence } from "./store.js";
import type { Reputation } from "./reputation.js";
import { AA_ERRORS, entitiesOf, type UserOpValidator } from "./validation.js";
import type { UserOpLookup } from "./lookup.js";

export interface ServiceDeps {
  readonly client: PublicClient;
  readonly chainId: number;
  readonly entryPoint: Address;
  readonly sim: EntryPointSim;
  readonly validator: UserOpValidator;
  readonly mempool: Mempool;
  readonly reputation: Reputation;
  readonly persistence: Pick<Persistence, "accept">;
  readonly executor: Executor;
  readonly lookup: UserOpLookup;
  readonly metrics: BundlerMetrics;
  readonly log: Logger;
}

const max = (a: bigint, b: bigint): bigint => (a > b ? a : b);

/** Balance given to a self-paying sender during estimation so the prefund never limits the simulation. */
const ESTIMATION_BALANCE = 10n ** 24n;

export class BundlerService {
  constructor(private readonly d: ServiceDeps) {}

  checkEntryPoint(ep: Address): void {
    if (getAddress(ep) !== this.d.entryPoint)
      throw new RpcError(AA_ERRORS.invalidFields, `unsupported EntryPoint ${ep}`);
  }

  hash(op: UserOp): Hex {
    return getUserOperationHash({
      userOperation: op,
      entryPointAddress: this.d.entryPoint,
      entryPointVersion: "0.7",
      chainId: this.d.chainId,
    });
  }

  async sendUserOperation(op: UserOp, ep: Address): Promise<Hex> {
    this.checkEntryPoint(ep);
    this.d.metrics.opsReceived.inc();
    try {
      const hash = this.hash(op);
      const block = await this.d.client.getBlock({ blockTag: "latest" });
      this.d.validator.preflight(op, block.baseFeePerGas ?? 0n);
      this.d.mempool.precheck({ op, entities: entitiesOf(op) });
      const t0 = performance.now();
      const v = await this.d.validator.validate(op);
      this.d.metrics.validationSeconds.observe((performance.now() - t0) / 1000);
      const now = Date.now();
      await this.d.persistence.accept(hash, op, now);
      const { replaced } = this.d.mempool.add(hash, v, now);
      this.d.metrics.mempoolSize.set(this.d.mempool.size);
      this.d.log("userop_accepted", {
        userOpHash: hash,
        sender: op.sender,
        nonce: op.nonce.toString(),
        ...(replaced === undefined ? {} : { replaced }),
      });
      return hash;
    } catch (e) {
      const code = e instanceof RpcError ? String(e.code) : "internal";
      this.d.metrics.opsRejected.inc({ code });
      if (e instanceof RpcError)
        this.d.log("userop_rejected", { sender: op.sender, code, reason: e.message });
      throw e;
    }
  }

  async estimateUserOperationGas(
    op: UserOp,
    ep: Address,
    stateOverride?: StateOverride,
  ): Promise<GasEstimate> {
    this.checkEntryPoint(ep);
    const simOp: UserOp = {
      ...op,
      verificationGasLimit: max(op.verificationGasLimit, ESTIMATION_LIMITS.verificationGasLimit),
      callGasLimit: max(op.callGasLimit, ESTIMATION_LIMITS.callGasLimit),
      preVerificationGas: calcPreVerificationGas(op),
      ...(op.paymaster === undefined
        ? {}
        : {
            paymasterVerificationGasLimit: max(
              op.paymasterVerificationGasLimit ?? 0n,
              ESTIMATION_LIMITS.paymasterVerificationGasLimit,
            ),
            paymasterPostOpGasLimit: max(
              op.paymasterPostOpGasLimit ?? 0n,
              ESTIMATION_LIMITS.paymasterPostOpGasLimit,
            ),
          }),
    };
    const overrides: StateOverride = { ...(stateOverride ?? {}) };
    if (op.paymaster === undefined) {
      const k = op.sender.toLowerCase();
      const existing = Object.entries(overrides).find(([a]) => a.toLowerCase() === k);
      if (existing === undefined || existing[1].balance === undefined)
        overrides[k] = { ...(existing?.[1] ?? {}), balance: `0x${ESTIMATION_BALANCE.toString(16)}` };
    }
    try {
      const { trace } = await this.d.sim.simulateHandleOp(simOp, overrides);
      const g = gasFromTrace(simOp, trace, this.d.entryPoint);
      // preVerificationGas depends on the encoded limits: recompute with the estimated ones
      const withLimits: UserOp = { ...op, ...g };
      return { ...g, preVerificationGas: calcPreVerificationGas(withLimits) };
    } catch (e) {
      if (e instanceof SimulationFailed)
        throw new RpcError(
          e.reason.startsWith("AA3") ? AA_ERRORS.rejectedByPaymaster : AA_ERRORS.rejectedByEpOrAccount,
          e.reason,
          e.inner === undefined ? undefined : { revertData: e.inner },
        );
      if (e instanceof ExecutionReverted)
        throw new RpcError(
          AA_ERRORS.executionReverted,
          "execution reverted",
          e.revertData === undefined ? undefined : { revertData: e.revertData },
        );
      throw e;
    }
  }

  async getUserOperationReceipt(hash: Hex): Promise<unknown> {
    return this.d.lookup.receipt(hash);
  }

  async getUserOperationByHash(hash: Hex): Promise<unknown> {
    const mined = await this.d.lookup.byHash(hash);
    if (mined !== null) return mined;
    const pending = this.d.mempool.get(hash);
    if (pending === undefined) return null;
    return {
      userOperation: formatUserOperationRequest(pending.v.op),
      entryPoint: this.d.entryPoint,
      transactionHash: null,
      blockHash: null,
      blockNumber: null,
    };
  }
}

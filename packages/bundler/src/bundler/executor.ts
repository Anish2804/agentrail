import {
  decodeEventLog,
  encodeFunctionData,
  type Account,
  type Address,
  type Chain,
  type Hex,
  type PublicClient,
  type TransactionReceipt,
  type WalletClient,
  type Transport,
} from "viem";
import { entryPoint07Abi, toPackedUserOperation } from "viem/account-abstraction";
import { RpcError, type Logger } from "../common/jsonrpc.js";
import { decodeRevert, revertDataOf } from "./entrypoint.js";
import type { Mempool, MempoolEntry } from "./mempool.js";
import type { Reputation } from "./reputation.js";
import type { UserOpValidator, ValidatedOp } from "./validation.js";
import type { BundlerMetrics } from "./metrics.js";

export interface ExecutorOptions {
  readonly entryPoint: Address;
  readonly beneficiary: Address;
  readonly maxBundleGas: bigint;
  readonly maxBundleOps: number;
  readonly replaceAfterBlocks: number;
  readonly maxReplacements: number;
}

export interface BundleResult {
  readonly transactionHash: Hex;
  readonly userOpHashes: readonly Hex[];
  readonly status: "success" | "reverted";
  readonly replacements: number;
}

/** Gas a bundle needs beyond the ops' own limits (handleOps loop, beneficiary transfer). */
const BUNDLE_OVERHEAD = 50_000n;
/** Minimum fee bump geth accepts for a same-nonce replacement is 10%; use 12.5%. */
const bump = (x: bigint): bigint => (x * 1125n + 999n) / 1000n;

const opGas = (v: ValidatedOp): bigint =>
  v.op.preVerificationGas +
  v.op.verificationGasLimit +
  v.op.callGasLimit +
  (v.op.paymasterVerificationGasLimit ?? 0n) +
  (v.op.paymasterPostOpGasLimit ?? 0n);

/**
 * Builds and submits handleOps bundles from the mempool. One bundle in flight at a time (calls are serialised).
 */
export class Executor {
  private busy: Promise<BundleResult | undefined> = Promise.resolve(undefined);

  constructor(
    private readonly client: PublicClient,
    private readonly wallet: WalletClient<Transport, Chain, Account>,
    private readonly validator: UserOpValidator,
    private readonly mempool: Mempool,
    private readonly reputation: Reputation,
    private readonly metrics: BundlerMetrics,
    private readonly opts: ExecutorOptions,
    private readonly log: Logger,
  ) {}

  /** Builds and sends one bundle if the mempool has includable ops. Serialised with any bundle in flight. */
  sendBundle(): Promise<BundleResult | undefined> {
    const next = this.busy.then(
      () => this.doSendBundle(),
      () => this.doSendBundle(),
    );
    this.busy = next.catch(() => undefined);
    return next;
  }

  private drop(e: MempoolEntry, why: string): void {
    this.mempool.remove(e.hash);
    this.metrics.opsDropped.inc({ reason: why.split(":")[0] ?? why });
    this.log("op_dropped", { userOpHash: e.hash, reason: why });
  }

  /** Revalidates candidates and selects a conflict-free set within the gas and size limits. */
  async selectOps(baseFee: bigint, priorityFee: bigint): Promise<MempoolEntry[]> {
    const chosen: MempoolEntry[] = [];
    const senders = new Set<string>();
    const touched = new Set<string>();
    const paymasterSpend = new Map<string, bigint>();
    let gas = BUNDLE_OVERHEAD;
    for (const e of this.mempool.candidates()) {
      if (chosen.length >= this.opts.maxBundleOps) break;
      const { op } = e.v;
      // not profitable at the current fees: leave it in the mempool
      if (op.maxFeePerGas < baseFee + priorityFee || op.maxPriorityFeePerGas < priorityFee) continue;
      const ents = [e.v.entities.sender, e.v.entities.factory, e.v.entities.paymaster];
      if (ents.some((a) => a !== undefined && this.reputation.status(a) === "banned")) {
        this.drop(e, "banned entity");
        continue;
      }
      let v: ValidatedOp;
      try {
        v = await this.validator.validate(op);
      } catch (err) {
        // only a verdict about the op removes it; if the node cannot be asked, the op stays
        if (!(err instanceof RpcError)) throw err;
        this.drop(e, `revalidation: ${err.message}`);
        continue;
      }
      const sender = v.entities.sender.toLowerCase();
      // one op per sender; an op may not touch storage of another op's sender in the same bundle, nor be touched
      if (senders.has(sender) || touched.has(sender)) continue;
      if ([...v.accessedAddresses].some((a) => senders.has(a))) continue;
      if (gas + opGas(v) > this.opts.maxBundleGas) continue;
      if (v.entities.paymaster !== undefined) {
        const pm = v.entities.paymaster;
        const spent = (paymasterSpend.get(pm) ?? 0n) + v.result.returnInfo.prefund;
        const deposit = await this.client.readContract({
          address: this.opts.entryPoint,
          abi: entryPoint07Abi,
          functionName: "balanceOf",
          args: [pm],
        });
        if (spent > deposit) continue;
        paymasterSpend.set(pm, spent);
      }
      chosen.push({ ...e, v });
      senders.add(sender);
      for (const a of v.accessedAddresses) touched.add(a);
      gas += opGas(v);
    }
    return chosen;
  }

  private async doSendBundle(): Promise<BundleResult | undefined> {
    if (this.mempool.size === 0) return undefined;
    const block = await this.client.getBlock({ blockTag: "latest" });
    const baseFee = block.baseFeePerGas ?? 0n;
    const priorityFee = await this.client.estimateMaxPriorityFeePerGas();
    let ops = await this.selectOps(baseFee, priorityFee);

    // estimate; drop ops the EntryPoint rejects (FailedOp names the index) and blame their factory / paymaster
    let gasLimit = 0n;
    for (let attempt = 0; ops.length > 0; attempt++) {
      const data = this.encode(ops);
      try {
        gasLimit = await this.client.estimateGas({
          account: this.wallet.account,
          to: this.opts.entryPoint,
          data,
        });
        break;
      } catch (err) {
        const revert = revertDataOf(err);
        const failed = revert === undefined ? undefined : decodeRevert(revert);
        if (failed?.opIndex === undefined || attempt > ops.length) throw err;
        const bad = ops[failed.opIndex];
        if (bad === undefined) throw err;
        if (failed.reason.startsWith("AA1") && bad.v.entities.factory !== undefined)
          this.reputation.crashed(bad.v.entities.factory);
        if (failed.reason.startsWith("AA3") && bad.v.entities.paymaster !== undefined)
          this.reputation.crashed(bad.v.entities.paymaster);
        this.drop(bad, `handleOps: ${failed.reason}`);
        ops = ops.filter((o) => o !== bad);
      }
    }
    if (ops.length === 0) return undefined;

    const data = this.encode(ops);
    const nonce = await this.client.getTransactionCount({
      address: this.wallet.account.address,
      blockTag: "pending",
    });
    let maxPriorityFeePerGas = priorityFee;
    let maxFeePerGas = baseFee * 2n + priorityFee;
    const gas = (gasLimit * 12n) / 10n;
    const sent: Hex[] = [];
    let receipt: TransactionReceipt | undefined;
    for (let r = 0; r <= this.opts.maxReplacements && receipt === undefined; r++) {
      if (r > 0) {
        maxPriorityFeePerGas = bump(maxPriorityFeePerGas);
        maxFeePerGas = bump(maxFeePerGas);
        this.metrics.bundleReplacements.inc();
      }
      try {
        sent.push(
          await this.wallet.sendTransaction({
            to: this.opts.entryPoint,
            data,
            gas,
            nonce,
            maxFeePerGas,
            maxPriorityFeePerGas,
          }),
        );
      } catch (err) {
        // a previous attempt may have been mined meanwhile ("nonce too low"); the wait below finds it
        if (sent.length === 0) throw err;
      }
      receipt = await this.waitForAny(sent, this.opts.replaceAfterBlocks);
    }
    if (receipt === undefined) {
      this.log("bundle_stuck", { nonce, attempts: sent.length });
      throw new RpcError(-32603, "bundle not mined after replacements");
    }

    const included = this.includedHashes(receipt);
    for (const e of ops) {
      if (!included.has(e.hash.toLowerCase())) continue;
      this.mempool.remove(e.hash);
      for (const a of [e.v.entities.sender, e.v.entities.factory, e.v.entities.paymaster])
        if (a !== undefined) this.reputation.included(a);
    }
    this.metrics.bundlesSent.inc({ status: receipt.status });
    this.metrics.opsIncluded.inc({}, included.size);
    this.metrics.bundleGasUsed.observe(Number(receipt.gasUsed));
    this.log("bundle", {
      tx: receipt.transactionHash,
      status: receipt.status,
      ops: ops.length,
      gasUsed: receipt.gasUsed.toString(),
      replacements: sent.length - 1,
    });
    return {
      transactionHash: receipt.transactionHash,
      userOpHashes: ops.map((o) => o.hash),
      status: receipt.status,
      replacements: sent.length - 1,
    };
  }

  private encode(ops: readonly MempoolEntry[]): Hex {
    return encodeFunctionData({
      abi: entryPoint07Abi,
      functionName: "handleOps",
      args: [ops.map((o) => toPackedUserOperation(o.v.op)), this.opts.beneficiary],
    });
  }

  /** Waits until any of the sent transactions is mined, or `blocks` new blocks pass. */
  private async waitForAny(hashes: readonly Hex[], blocks: number): Promise<TransactionReceipt | undefined> {
    const start = await this.client.getBlockNumber({ cacheTime: 0 });
    for (;;) {
      for (const h of hashes) {
        try {
          return await this.client.getTransactionReceipt({ hash: h });
        } catch {
          // not mined yet
        }
      }
      if ((await this.client.getBlockNumber({ cacheTime: 0 })) >= start + BigInt(blocks)) return undefined;
      await new Promise((r) => setTimeout(r, 250));
    }
  }

  private includedHashes(receipt: TransactionReceipt): Set<string> {
    const out = new Set<string>();
    for (const l of receipt.logs) {
      if (l.address.toLowerCase() !== this.opts.entryPoint.toLowerCase()) continue;
      try {
        const ev = decodeEventLog({ abi: entryPoint07Abi, data: l.data, topics: l.topics });
        if (ev.eventName === "UserOperationEvent") out.add(ev.args.userOpHash.toLowerCase());
      } catch {
        // other EntryPoint events
      }
    }
    return out;
  }
}

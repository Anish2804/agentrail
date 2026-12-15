import {
  decodeEventLog,
  decodeFunctionData,
  getAbiItem,
  numberToHex,
  sliceHex,
  hexToBigInt,
  size,
  type Address,
  type Hex,
  type Log,
  type PublicClient,
} from "viem";
import { entryPoint07Abi, formatUserOperationRequest, getUserOperationHash } from "viem/account-abstraction";
import type { UserOp } from "@agentrail/sdk";

/** EntryPoint v0.7 PackedUserOperation as decoded from handleOps calldata. */
export interface PackedOp {
  readonly sender: Address;
  readonly nonce: bigint;
  readonly initCode: Hex;
  readonly callData: Hex;
  readonly accountGasLimits: Hex;
  readonly preVerificationGas: bigint;
  readonly gasFees: Hex;
  readonly paymasterAndData: Hex;
  readonly signature: Hex;
}

/** Inverse of toPackedUserOperation (v0.7 field layout). */
export function unpackUserOp(p: PackedOp): UserOp {
  const hi = (h: Hex): bigint => hexToBigInt(sliceHex(h, 0, 16));
  const lo = (h: Hex): bigint => hexToBigInt(sliceHex(h, 16, 32));
  const op: UserOp = {
    sender: p.sender,
    nonce: p.nonce,
    callData: p.callData,
    verificationGasLimit: hi(p.accountGasLimits),
    callGasLimit: lo(p.accountGasLimits),
    preVerificationGas: p.preVerificationGas,
    maxPriorityFeePerGas: hi(p.gasFees),
    maxFeePerGas: lo(p.gasFees),
    signature: p.signature,
  };
  const withFactory: UserOp =
    size(p.initCode) >= 20
      ? {
          ...op,
          factory: sliceHex(p.initCode, 0, 20),
          factoryData: size(p.initCode) > 20 ? sliceHex(p.initCode, 20) : "0x",
        }
      : op;
  if (size(p.paymasterAndData) < 52) return withFactory;
  return {
    ...withFactory,
    paymaster: sliceHex(p.paymasterAndData, 0, 20),
    paymasterVerificationGasLimit: hexToBigInt(sliceHex(p.paymasterAndData, 20, 36)),
    paymasterPostOpGasLimit: hexToBigInt(sliceHex(p.paymasterAndData, 36, 52)),
    paymasterData: size(p.paymasterAndData) > 52 ? sliceHex(p.paymasterAndData, 52) : "0x",
  };
}

const USER_OP_EVENT = getAbiItem({ abi: entryPoint07Abi, name: "UserOperationEvent" });

interface DecodedLog {
  readonly name: string;
  readonly args: Record<string, unknown>;
}

function decodeEp(l: Log, entryPoint: Address): DecodedLog | undefined {
  if (l.address.toLowerCase() !== entryPoint.toLowerCase()) return undefined;
  try {
    const ev = decodeEventLog({ abi: entryPoint07Abi, data: l.data, topics: l.topics });
    return { name: ev.eventName, args: ev.args as Record<string, unknown> };
  } catch {
    return undefined;
  }
}

/** The logs that belong to one op inside a bundle: after the previous op's UserOperationEvent (or BeforeExecution). */
export function opLogs(
  logs: readonly Log[],
  userOpHash: Hex,
  entryPoint: Address,
): { own: Log[]; event?: Log } {
  const target = userOpHash.toLowerCase();
  let start = 0;
  for (let i = 0; i < logs.length; i++) {
    const l = logs[i];
    if (l === undefined) continue;
    const ev = decodeEp(l, entryPoint);
    if (ev?.name === "BeforeExecution") start = i + 1;
    if (ev?.name !== "UserOperationEvent") continue;
    if (String(ev.args.userOpHash).toLowerCase() === target) return { own: logs.slice(start, i), event: l };
    start = i + 1;
  }
  return { own: [] };
}

/** eth_getUserOperationReceipt / eth_getUserOperationByHash from chain logs (mempool lookups are the caller's). */
export class UserOpLookup {
  constructor(
    private readonly client: PublicClient,
    private readonly entryPoint: Address,
    private readonly chainId: number,
    private readonly lookbackBlocks: bigint,
  ) {}

  private async findEvent(hash: Hex): Promise<Log | undefined> {
    const latest = await this.client.getBlockNumber({ cacheTime: 0 });
    const fromBlock = latest > this.lookbackBlocks ? latest - this.lookbackBlocks : 0n;
    const logs = await this.client.getLogs({
      address: this.entryPoint,
      event: USER_OP_EVENT,
      args: { userOpHash: hash },
      fromBlock,
      toBlock: "latest", // the node's own head, never a cached number
    });
    return logs.at(-1);
  }

  async receipt(hash: Hex): Promise<Record<string, unknown> | null> {
    const ev = await this.findEvent(hash);
    if (ev?.transactionHash === undefined || ev.transactionHash === null) return null;
    const receipt = await this.client.getTransactionReceipt({ hash: ev.transactionHash });
    const { own } = opLogs(receipt.logs, hash, this.entryPoint);
    const d = decodeEp(ev, this.entryPoint);
    if (d === undefined) return null;
    let reason: Hex | undefined;
    for (const l of own) {
      const x = decodeEp(l, this.entryPoint);
      if (x?.name === "UserOperationRevertReason") reason = x.args.revertReason as Hex;
    }
    const q = (v: unknown): Hex => numberToHex(v as bigint);
    return {
      userOpHash: hash,
      entryPoint: this.entryPoint,
      sender: d.args.sender,
      nonce: q(d.args.nonce),
      paymaster: d.args.paymaster,
      actualGasCost: q(d.args.actualGasCost),
      actualGasUsed: q(d.args.actualGasUsed),
      success: d.args.success,
      ...(reason === undefined ? {} : { reason }),
      logs: own,
      receipt: {
        transactionHash: receipt.transactionHash,
        transactionIndex: numberToHex(receipt.transactionIndex),
        blockHash: receipt.blockHash,
        blockNumber: numberToHex(receipt.blockNumber),
        from: receipt.from,
        to: receipt.to,
        cumulativeGasUsed: numberToHex(receipt.cumulativeGasUsed),
        gasUsed: numberToHex(receipt.gasUsed),
        effectiveGasPrice: numberToHex(receipt.effectiveGasPrice),
        status: receipt.status === "success" ? "0x1" : "0x0",
        logs: receipt.logs,
      },
    };
  }

  async byHash(hash: Hex): Promise<Record<string, unknown> | null> {
    const ev = await this.findEvent(hash);
    if (ev?.transactionHash === undefined || ev.transactionHash === null) return null;
    const tx = await this.client.getTransaction({ hash: ev.transactionHash });
    let ops: readonly PackedOp[];
    try {
      const call = decodeFunctionData({ abi: entryPoint07Abi, data: tx.input });
      if (call.functionName !== "handleOps") return null;
      ops = call.args[0];
    } catch {
      return null; // bundled by a contract or via handleAggregatedOps: not decodable from the top-level input
    }
    for (const p of ops) {
      const op = unpackUserOp(p);
      const h = getUserOperationHash({
        userOperation: op,
        entryPointAddress: this.entryPoint,
        entryPointVersion: "0.7",
        chainId: this.chainId,
      });
      if (h.toLowerCase() !== hash.toLowerCase()) continue;
      return {
        userOperation: formatUserOperationRequest(op),
        entryPoint: this.entryPoint,
        transactionHash: tx.hash,
        blockHash: tx.blockHash,
        blockNumber: numberToHex(tx.blockNumber),
      };
    }
    return null;
  }
}

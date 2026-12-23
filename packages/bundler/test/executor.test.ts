import { describe, expect, it } from "vitest";
import {
  encodeAbiParameters,
  encodeErrorResult,
  encodeEventTopics,
  numberToHex,
  pad,
  type Address,
  type Hex,
} from "viem";
import { privateKeyToAccount } from "viem/accounts";
import { entryPoint07Abi } from "viem/account-abstraction";
import type { UserOp } from "@agentrail/sdk";
import { RpcError } from "../src/common/jsonrpc.js";
import { Executor } from "../src/bundler/executor.js";
import { Mempool } from "../src/bundler/mempool.js";
import { createBundlerMetrics } from "../src/bundler/metrics.js";
import { Reputation } from "../src/bundler/reputation.js";
import type { UserOpValidator, ValidatedOp } from "../src/bundler/validation.js";

const EP: Address = "0x0000000071727De22E5E9d8BAf0edAc6f37da032";
const PAYMASTER: Address = "0x3333333333333333333333333333333333333333";
const EXECUTOR = privateKeyToAccount(`0x${"ab".repeat(32)}`);
const H = (n: number): Hex => pad(numberToHex(n), { size: 32 });
const sender = (n: number): Address => pad(numberToHex(n), { size: 20 });
const userOpEvent = (hash: Hex, who: Address) => ({
  address: EP,
  topics: encodeEventTopics({
    abi: entryPoint07Abi,
    eventName: "UserOperationEvent",
    args: { userOpHash: hash, sender: who, paymaster: PAYMASTER },
  }),
  data: encodeAbiParameters(
    [{ type: "uint256" }, { type: "bool" }, { type: "uint256" }, { type: "uint256" }],
    [0n, true, 1000n, 100n],
  ),
});

function validated(n: number, prefund = 0n, paymaster = true): ValidatedOp {
  const op: UserOp = {
    sender: sender(n),
    nonce: 0n,
    callData: "0x",
    callGasLimit: 100_000n,
    verificationGasLimit: 100_000n,
    preVerificationGas: 50_000n,
    maxFeePerGas: 10n * 10n ** 9n,
    maxPriorityFeePerGas: 2n * 10n ** 9n,
    signature: "0x01",
    ...(paymaster
      ? {
          paymaster: PAYMASTER,
          paymasterVerificationGasLimit: 50_000n,
          paymasterPostOpGasLimit: 0n,
          paymasterData: "0x",
        }
      : {}),
  };
  return {
    op,
    entities: { sender: op.sender, factory: undefined, paymaster: op.paymaster },
    result: {
      returnInfo: {
        preOpGas: 0n,
        prefund,
        accountValidationData: 0n,
        paymasterValidationData: 0n,
        paymasterContext: "0x",
      },
      senderInfo: { stake: 0n, unstakeDelaySec: 0n },
      factoryInfo: { stake: 0n, unstakeDelaySec: 0n },
      paymasterInfo: { stake: 0n, unstakeDelaySec: 0n },
      aggregator: "0x0000000000000000000000000000000000000000",
    },
    accessedAddresses: new Set(),
    stakedSender: false,
    stakedFactory: false,
    stakedPaymaster: true,
    validUntil: 0n,
  };
}

interface Sent {
  nonce: number;
  maxFeePerGas: bigint;
  maxPriorityFeePerGas: bigint;
  hash: Hex;
}

/** Fake chain: block number advances on every query; a tx is "mined" once its hash is in `mineable`. */
function harness(opts: {
  estimateFailures?: Hex[];
  validation?: Error;
  mineFromAttempt?: number;
  deposit?: bigint;
  events?: unknown[];
}) {
  const sent: Sent[] = [];
  const estimateCalls: Hex[] = [];
  let block = 100n;
  const failures = [...(opts.estimateFailures ?? [])];
  const client = {
    getBlock: () => Promise.resolve({ baseFeePerGas: 1n * 10n ** 9n, timestamp: 1000n }),
    estimateMaxPriorityFeePerGas: () => Promise.resolve(2n * 10n ** 9n),
    estimateGas: ({ data }: { data: Hex }) => {
      estimateCalls.push(data);
      const f = failures.shift();
      if (f !== undefined)
        return Promise.reject(Object.assign(new Error("reverted"), { cause: { data: f } }));
      return Promise.resolve(500_000n);
    },
    getTransactionCount: () => Promise.resolve(7),
    getBlockNumber: () => Promise.resolve((block += 1n)),
    readContract: () => Promise.resolve(opts.deposit ?? 10n ** 20n),
    getTransactionReceipt: ({ hash }: { hash: Hex }) => {
      const i = sent.findIndex((s) => s.hash === hash);
      if (i < 0 || i < (opts.mineFromAttempt ?? 0)) return Promise.reject(new Error("not found"));
      return Promise.resolve({
        transactionHash: hash,
        status: "success",
        gasUsed: 400_000n,
        logs: opts.events ?? [],
      });
    },
  };
  const wallet = {
    account: EXECUTOR,
    sendTransaction: (tx: { nonce: number; maxFeePerGas: bigint; maxPriorityFeePerGas: bigint }) => {
      const hash = H(9000 + sent.length);
      sent.push({ ...tx, hash });
      return Promise.resolve(hash);
    },
  };
  const reputation = new Reputation();
  const mempool = new Mempool(
    { maxOps: 100, maxOpsPerUnstakedSender: 4, maxOpsPerUnstakedEntity: 100 },
    reputation,
  );
  const validator = {
    validate: (op: UserOp) =>
      opts.validation === undefined
        ? Promise.resolve(byOp.get(op) ?? validated(0))
        : Promise.reject(opts.validation),
  };
  const byOp = new Map<UserOp, ValidatedOp>();
  const add = (hash: Hex, v: ValidatedOp) => {
    byOp.set(v.op, v);
    mempool.add(hash, v);
  };
  const logs: [string, Record<string, unknown>][] = [];
  const executor = new Executor(
    client as never,
    wallet as never,
    validator as unknown as UserOpValidator,
    mempool,
    reputation,
    createBundlerMetrics(),
    {
      entryPoint: EP,
      beneficiary: EXECUTOR.address,
      maxBundleGas: 10_000_000n,
      maxBundleOps: 16,
      replaceAfterBlocks: 2,
      maxReplacements: 3,
    },
    (e, f) => logs.push([e, f]),
  );
  return { executor, mempool, reputation, sent, estimateCalls, add, logs };
}

describe("executor", () => {
  it("drops the op a FailedOp names, bans its paymaster (AA3x), and bundles the rest", async () => {
    const failed = encodeErrorResult({
      abi: entryPoint07Abi,
      errorName: "FailedOp",
      args: [0n, "AA33 reverted"],
    });
    const h = harness({ estimateFailures: [failed] });
    h.add(H(1), validated(1));
    h.add(H(2), validated(2, 0n, false));
    const r = await h.executor.sendBundle();
    expect(h.estimateCalls).toHaveLength(2);
    expect(r?.userOpHashes).toHaveLength(1);
    expect(h.reputation.status(PAYMASTER)).toBe("banned");
    expect(h.logs.find(([e]) => e === "op_dropped")?.[1].reason).toMatch(/AA33/);
  });

  it("an outage of the node drops nothing; a verdict about the op does", async () => {
    const h = harness({ validation: new Error("fetch failed") });
    h.add(H(1), validated(1));
    await expect(h.executor.sendBundle()).rejects.toThrow("fetch failed");
    expect(h.mempool.size).toBe(1);
    const bad = harness({ validation: new RpcError(-32500, "AA25 invalid account nonce") });
    bad.add(H(1), validated(1));
    await bad.executor.sendBundle();
    expect(bad.mempool.size).toBe(0);
  });

  it("resends a stuck bundle with the same nonce and fees bumped 12.5%", async () => {
    const h = harness({ mineFromAttempt: 2 });
    h.add(H(1), validated(1));
    const r = await h.executor.sendBundle();
    expect(h.sent.map((s) => s.nonce)).toEqual([7, 7, 7]);
    const [a, b, c] = h.sent;
    expect(b?.maxPriorityFeePerGas).toBe(((a?.maxPriorityFeePerGas ?? 0n) * 1125n + 999n) / 1000n);
    expect(c?.maxFeePerGas).toBe(((b?.maxFeePerGas ?? 0n) * 1125n + 999n) / 1000n);
    expect(r?.replacements).toBe(2);
    expect(r?.transactionHash).toBe(c?.hash);
  });

  it("gives up after maxReplacements without dropping the ops", async () => {
    const h = harness({ mineFromAttempt: 99 });
    h.add(H(1), validated(1));
    await expect(h.executor.sendBundle()).rejects.toThrow(/not mined/);
    expect(h.sent).toHaveLength(4);
    expect(h.mempool.size).toBe(1);
  });

  it("skips ops whose paymaster deposit cannot cover the bundle, and unprofitable ops", async () => {
    const h = harness({ deposit: 5n });
    h.add(H(1), validated(1, 3n));
    h.add(H(2), validated(2, 3n)); // 3 + 3 > 5
    const cheap = validated(3, 0n, false);
    h.add(H(3), { ...cheap, op: { ...cheap.op, maxFeePerGas: 2n * 10n ** 9n } }); // < base 1 + priority 2 gwei
    const picked = await h.executor.selectOps(1n * 10n ** 9n, 2n * 10n ** 9n);
    expect(picked.map((e) => e.hash)).toEqual([H(1)]);
    expect(h.mempool.size).toBe(3);
  });

  it("removes included ops (UserOperationEvent in the receipt) and credits their entities", async () => {
    const h = harness({ events: [userOpEvent(H(1), sender(1))] });
    h.add(H(1), validated(1));
    const r = await h.executor.sendBundle();
    expect(r?.status).toBe("success");
    expect(h.mempool.size).toBe(0);
    expect(h.reputation.dump().find((e) => e.address === PAYMASTER.toLowerCase())?.opsIncluded).toBe(1);
  });

  it("keeps ops the receipt does not show as included", async () => {
    const h = harness({ events: [] });
    h.add(H(1), validated(1));
    await h.executor.sendBundle();
    expect(h.mempool.size).toBe(1);
  });
});

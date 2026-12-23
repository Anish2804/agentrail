import { describe, expect, it } from "vitest";
import { numberToHex, pad, type Address, type Hex } from "viem";
import type { UserOp } from "@agentrail/sdk";
import { Mempool } from "../src/bundler/mempool.js";
import { Reputation } from "../src/bundler/reputation.js";
import {
  decodeOp,
  encodeOp,
  Persistence,
  type PoolStore,
  type SavedOp,
  type SavedReputation,
} from "../src/bundler/store.js";
import { entitiesOf, type ValidatedOp } from "../src/bundler/validation.js";
import { RpcError } from "../src/common/jsonrpc.js";

const PAYMASTER: Address = "0x3333333333333333333333333333333333333333";
const H = (n: number): Hex => pad(numberToHex(n), { size: 32 });
const HOUR = 3_600_000;
const op = (n: number): UserOp => ({
  sender: pad(numberToHex(n), { size: 20 }),
  nonce: 1n << 70n,
  callData: "0x1234",
  callGasLimit: 1n,
  verificationGasLimit: 2n,
  preVerificationGas: 3n,
  maxFeePerGas: 4n,
  maxPriorityFeePerGas: 5n,
  paymaster: PAYMASTER,
  paymasterVerificationGasLimit: 6n,
  paymasterPostOpGasLimit: 7n,
  paymasterData: "0xab",
  signature: "0x01",
});
const validate = (o: UserOp): Promise<ValidatedOp> =>
  Promise.resolve({ op: o, entities: entitiesOf(o) } as unknown as ValidatedOp);

class FakeStore implements PoolStore {
  readonly saved = new Map<Hex, string>();
  rep: SavedReputation | undefined;
  put(o: SavedOp) {
    this.saved.set(o.hash, encodeOp(o));
    return Promise.resolve();
  }
  remove(hashes: readonly Hex[]) {
    for (const h of hashes) this.saved.delete(h);
    return Promise.resolve();
  }
  ops() {
    return Promise.resolve([...this.saved].map(([h, raw]) => decodeOp(h, raw)));
  }
  saveReputation(r: SavedReputation) {
    this.rep = r;
    return Promise.resolve();
  }
  reputation() {
    return Promise.resolve(this.rep);
  }
}

function bundler(store: PoolStore) {
  const reputation = new Reputation();
  const mempool = new Mempool(
    { maxOps: 100, maxOpsPerUnstakedSender: 4, maxOpsPerUnstakedEntity: 100 },
    reputation,
  );
  const persistence = new Persistence(store, mempool, reputation, () => undefined);
  const accept = async (n: number) => {
    await persistence.accept(H(n), op(n), n);
    mempool.add(H(n), await validate(op(n)), n);
  };
  return { reputation, mempool, persistence, accept };
}

describe("bundler persistence", () => {
  it("an op survives its encoding", () => {
    const saved = { hash: H(1), op: op(1), addedAt: 5 };
    const back = decodeOp(H(1), encodeOp(saved));
    expect(back.addedAt).toBe(5);
    expect(encodeOp(back)).toBe(encodeOp(saved));
    expect(back.op.nonce).toBe(1n << 70n);
  });

  it("a new process has the accepted ops, their age and the reputation, each op counted once", async () => {
    const store = new FakeStore();
    const a = bundler(store);
    await a.accept(1);
    await a.accept(2);
    a.reputation.crashed(op(9).sender);
    await a.persistence.sync();
    const b = bundler(store);
    await b.persistence.restore({ validate });
    expect(b.mempool.entries().map((e) => [e.hash, e.addedAt])).toEqual([
      [H(1), 1],
      [H(2), 2],
    ]);
    expect(b.reputation.status(op(9).sender)).toBe("banned");
    expect(b.reputation.dump().find((e) => e.address === PAYMASTER)?.opsSeen).toBe(2);
  });

  it("an op that the chain now refuses is forgotten; an outage forgets nothing", async () => {
    const store = new FakeStore();
    await bundler(store).accept(1);
    await expect(
      bundler(store).persistence.restore({ validate: () => Promise.reject(new Error("fetch failed")) }),
    ).rejects.toThrow("fetch failed");
    expect(store.saved.size).toBe(1);
    const b = bundler(store);
    await b.persistence.restore({ validate: () => Promise.reject(new RpcError(-32500, "AA25")) });
    expect(b.mempool.size).toBe(0);
    expect(store.saved.size).toBe(0);
  });

  it("ops that left the mempool leave the store, but not one that is just being accepted", async () => {
    const store = new FakeStore();
    const a = bundler(store);
    await a.accept(1);
    await a.accept(2);
    a.mempool.remove(H(1));
    let release = (): void => undefined;
    const put = store.put.bind(store);
    store.put = async (o) => {
      await put(o);
      await new Promise<void>((r) => (release = r));
    };
    const pending = a.persistence.accept(H(3), op(3), 3);
    await Promise.resolve();
    await a.persistence.sync();
    expect([...store.saved.keys()]).toEqual([H(2), H(3)]);
    release();
    await pending;
  });

  it("counters decay for the hours in which the bundler was down, and not again after a restart", async () => {
    const store = new FakeStore();
    store.rep = {
      entries: [{ address: PAYMASTER, opsSeen: 2400, opsIncluded: 0 }],
      decayedAt: Date.now() - 2.5 * HOUR,
    };
    const seen = async () => {
      const b = bundler(store);
      await b.persistence.restore({ validate });
      return b.reputation.dump()[0]?.opsSeen;
    };
    expect(await seen()).toBe(2204); // 2400 x (23/24)^2
    expect(await seen()).toBe(2204);
  });
});

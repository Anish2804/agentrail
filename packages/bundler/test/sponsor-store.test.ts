import { afterAll, beforeAll, describe, expect, it } from "vitest";
import type { Address, PublicClient } from "viem";
import { redisClient } from "../src/common/redis.js";
import { FailureWatch } from "../src/sponsor/failures.js";
import { EMPTY, recordSponsored } from "../src/sponsor/policy.js";
import { decodeState, encodeState, MemoryStore, RedisStore } from "../src/sponsor/store.js";

const ACCOUNT = "0x1111111111111111111111111111111111111111" as Address;
const OTHER = "0x2222222222222222222222222222222222222222" as Address;
/** Redis database of these tests only (the Python suites use 10-15). */
const URL = `redis://127.0.0.1:${process.env.AGENTRAIL_REDIS_PORT ?? "16380"}/9`;

const probe = redisClient(URL);
probe.on("error", () => undefined);
const available = await Promise.race([
  probe.connect().then(
    () => true,
    () => false,
  ),
  new Promise<boolean>((r) =>
    setTimeout(() => {
      r(false);
    }, 2_000),
  ),
]);
if (!available) probe.destroy();
if (!available && process.env.AGENTRAIL_REQUIRE_SERVICES === "1") throw new Error("Redis is required here");

describe.skipIf(!available)("RedisStore", () => {
  const prefix = `test:${process.pid}:${Date.now()}`;
  const second = redisClient(URL);
  second.on("error", () => undefined);
  beforeAll(async () => {
    await second.connect();
  });
  afterAll(async () => {
    const keys = await probe.keys(`${prefix}*`);
    if (keys.length > 0) await probe.del(keys);
    second.destroy();
    probe.destroy();
  });

  it("another instance reads what the first one wrote", async () => {
    const entry = { session: OTHER, nonce: 1n << 70n, spend: 10n ** 30n, expiresAt: 100 };
    await new RedisStore(probe, prefix).update(ACCOUNT, (s) => ({
      state: recordSponsored(s, 10, entry),
      result: undefined,
    }));
    const b = new RedisStore(second, prefix);
    expect((await b.read(ACCOUNT)).pending).toEqual([entry]);
    expect(await b.read(OTHER)).toEqual(EMPTY);
  });

  it("no change is lost when two instances write at the same time", async () => {
    const a = new RedisStore(probe, `${prefix}:c`);
    const b = new RedisStore(second, `${prefix}:c`);
    await Promise.all(
      Array.from({ length: 20 }, (_, i) =>
        (i % 2 === 0 ? a : b).update(ACCOUNT, (s) => ({ state: recordSponsored(s, 10), result: undefined })),
      ),
    );
    expect((await a.read(ACCOUNT)).hits).toHaveLength(20);
  });

  it("a refused change writes nothing and frees the lock", async () => {
    const s = new RedisStore(probe, `${prefix}:r`);
    await expect(
      s.update(ACCOUNT, () => {
        throw new Error("refused");
      }),
    ).rejects.toThrow("refused");
    expect(await s.read(ACCOUNT)).toEqual(EMPTY);
    expect(await probe.exists(`${prefix}:r:lock:${ACCOUNT}`)).toBe(0);
  });

  it("a holder that lost its lock writes nothing", async () => {
    const p = `${prefix}:l`;
    const s = new RedisStore(probe, p);
    const read = s.read.bind(s);
    s.read = async (a) => {
      await second.set(`${p}:lock:${ACCOUNT}`, "someone else");
      return read(a);
    };
    await expect(
      s.update(ACCOUNT, (x) => ({ state: recordSponsored(x, 10), result: undefined })),
    ).rejects.toThrow("lost the sender's lock");
    expect(await read(ACCOUNT)).toEqual(EMPTY);
    expect(await second.get(`${p}:lock:${ACCOUNT}`)).toBe("someone else");
  });

  it("keeps the search position", async () => {
    const s = new RedisStore(probe, prefix);
    expect(await s.cursor()).toBeUndefined();
    await s.setCursor(12n);
    expect(await new RedisStore(second, prefix).cursor()).toBe(12n);
  });
});

it("a record survives its encoding", () => {
  const s = recordSponsored(EMPTY, 5, { session: OTHER, nonce: 3n, spend: 2n ** 200n, expiresAt: 9 });
  expect(decodeState(encodeState(s))).toEqual(s);
});

describe("FailureWatch", () => {
  const at = { entryPoint: OTHER, paymaster: OTHER };
  function chain(head: bigint, failedAt: bigint[]) {
    const ranges: [bigint, bigint][] = [];
    const client = {
      getBlockNumber: () => Promise.resolve(head),
      getBlock: (p: { blockNumber: bigint }) => Promise.resolve({ timestamp: p.blockNumber * 2n }),
      getContractEvents: (p: { fromBlock: bigint; toBlock: bigint }) => {
        ranges.push([p.fromBlock, p.toBlock]);
        const inside = [...failedAt, head].filter((b) => b >= p.fromBlock && b <= p.toBlock);
        return Promise.resolve(
          inside.map((b) => ({
            blockNumber: b,
            args: { success: !failedAt.includes(b), sender: ACCOUNT, userOpHash: "0x" },
          })),
        );
      },
    } as unknown as PublicClient;
    return { client, ranges };
  }
  const run = async (client: PublicClient, store: MemoryStore) => {
    const times: number[] = [];
    await new FailureWatch(client, store, at, (_s, t) => {
      times.push(t);
      return Promise.resolve();
    }).poll();
    return times;
  };

  it("finds a failure mined while the sponsor was down, at its block's time", async () => {
    const store = new MemoryStore();
    await store.setCursor(100n);
    const c = chain(600n, [350n]);
    expect(await run(c.client, store)).toEqual([700]);
    expect(await store.cursor()).toBe(600n);
    expect(c.ranges[0]?.[0]).toBe(95n);
    for (const [from, to] of c.ranges) expect(to - from).toBeLessThan(200n);
  });

  it("looks back a bounded distance without a cursor, or with one from another chain", async () => {
    const fresh = chain(10_000n, []);
    await run(fresh.client, new MemoryStore());
    expect(fresh.ranges[0]?.[0]).toBe(8_000n);
    const store = new MemoryStore();
    await store.setCursor(9_999n);
    expect(await run(chain(50n, [20n]).client, store)).toEqual([40]);
    expect(await store.cursor()).toBe(50n);
  });

  it("does not move past a failure it could not report", async () => {
    const store = new MemoryStore();
    await store.setCursor(100n);
    const w = new FailureWatch(chain(150n, [120n]).client, store, at, () =>
      Promise.reject(new Error("store down")),
    );
    await expect(w.poll()).rejects.toThrow("store down");
    expect(await store.cursor()).toBe(100n);
  });
});

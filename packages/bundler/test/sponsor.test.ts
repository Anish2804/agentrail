import { describe, expect, it } from "vitest";
import {
  encodeFunctionData,
  hashTypedData,
  recoverTypedDataAddress,
  type Address,
  type Hex,
  type PublicClient,
} from "viem";
import { privateKeyToAccount } from "viem/accounts";
import {
  decodePaymasterData,
  encodeExecute,
  encodeSessionCallData,
  mockUSDCAbi,
  PaymasterMode,
  sponsorshipTypedData,
  type UserOp,
} from "@agentrail/sdk";
import { loadConfig, type SponsorConfig } from "../src/sponsor/config.js";
import {
  checkSender,
  decodeSessionCalls,
  EMPTY,
  evaluateSession,
  pendingTotals,
  recordSponsored,
  strike,
  tokenSpend,
} from "../src/sponsor/policy.js";
import { handle, RPC_ERRORS } from "../src/sponsor/rpc.js";
import { ACCOUNT_IDS, Sponsor } from "../src/sponsor/sponsor.js";
import { MemoryStore, StoreError, type SponsorStore } from "../src/sponsor/store.js";
import { parseRpcUserOp } from "../src/common/userop.js";

const TOKEN = "0x00000000000000000000000000000000000000cc" as Address;
const MERCHANT = "0x00000000000000000000000000000000000ca5e1" as Address;
const ACCOUNT = "0x1111111111111111111111111111111111111111" as Address;
const AGENT = "0x00000000000000000000000000000000000a6e17" as Address;
const EP = "0x0000000071727De22E5E9d8BAf0edAc6f37da032" as Address;
const SPONSOR_KEY = "0x5b5b5b5b5b5b5b5b5b5b5b5b5b5b5b5b5b5b5b5b5b5b5b5b5b5b5b5b5b5b5b5b";

const transfer = (to: Address, amount: bigint) =>
  ({
    to: TOKEN,
    data: encodeFunctionData({ abi: mockUSDCAbi, functionName: "transfer", args: [to, amount] }),
  }) as const;

describe("decodeSessionCalls / tokenSpend", () => {
  it("decodes single and batch, sums only token.transfer", () => {
    const single = decodeSessionCalls(encodeSessionCallData([transfer(MERCHANT, 5n)]));
    expect(single).toHaveLength(1);
    expect(tokenSpend(single ?? [], TOKEN)).toBe(5n);
    const batch = decodeSessionCalls(
      encodeSessionCallData([
        transfer(MERCHANT, 2n),
        { to: MERCHANT, data: "0x12345678" },
        transfer(MERCHANT, 3n),
      ]),
    );
    expect(batch).toHaveLength(3);
    expect(tokenSpend(batch ?? [], TOKEN)).toBe(5n);
    expect(tokenSpend(batch ?? [], MERCHANT)).toBe(0n);
  });

  it("returns null for owner ops and malformed data", () => {
    expect(decodeSessionCalls(encodeExecute([transfer(MERCHANT, 1n)]))).toBeNull();
    expect(decodeSessionCalls("0x8dd7712f00")).toBeNull();
    expect(decodeSessionCalls("0x")).toBeNull();
  });
});

describe("evaluateSession (T10 mirror)", () => {
  const session = { active: true, validAfter: 0, validUntil: 1_000, dailyLimit: 8n, maxTxPerDay: 3 };
  const base = {
    session,
    onChain: { sum: 0n, count: 0 },
    pending: { sum: 0n, count: 0 },
    spend: 1n,
    now: 10,
  };

  it("accepts within limits", () => {
    expect(evaluateSession(base)).toEqual({ ok: true });
    expect(
      evaluateSession({ ...base, onChain: { sum: 4n, count: 1 }, pending: { sum: 3n, count: 1 } }),
    ).toEqual({ ok: true });
  });

  it.each([
    ["inactive", { session: { ...session, active: false } }, /not active/],
    ["expired", { now: 1_001 }, /validity/],
    [
      "over cap (on-chain + pending + this)",
      { onChain: { sum: 5n, count: 0 }, pending: { sum: 3n, count: 1 } },
      /daily cap/,
    ],
    ["over count", { onChain: { sum: 0n, count: 2 }, pending: { sum: 0n, count: 1 } }, /op count/],
  ])("refuses %s", (_name, override, reason) => {
    const d = evaluateSession({ ...base, ...override });
    expect(d.ok).toBe(false);
    if (!d.ok) expect(d.reason).toMatch(reason);
  });
});

describe("sender record", () => {
  const entry = (nonce: bigint, spend: bigint, expiresAt: number) => ({
    session: AGENT.toLowerCase(),
    nonce,
    spend,
    expiresAt,
  });

  it("counts entries until their nonce is consumed or they have expired", () => {
    let s = recordSponsored(EMPTY, 10, entry(1n, 2n, 100));
    s = recordSponsored(s, 10, entry(2n, 4n, 100));
    expect(pendingTotals(s, AGENT, 10, 0n)).toEqual({ sum: 6n, count: 2 });
    expect(pendingTotals(s, AGENT, 10, 2n)).toEqual({ sum: 4n, count: 1 });
    expect(pendingTotals(s, AGENT, 100, 0n).count).toBe(2); // validUntil is inclusive
    expect(pendingTotals(s, AGENT, 101, 0n)).toEqual({ sum: 0n, count: 0 });
    expect(pendingTotals(s, MERCHANT, 10, 0n).count).toBe(0);
  });

  it("the nonce of one lane says nothing about an op in another", () => {
    const s = recordSponsored(EMPTY, 10, entry(0n, 5n, 100));
    expect(pendingTotals(s, AGENT, 10, 1n << 64n).sum).toBe(5n);
  });

  it("a cheaper op with the same nonce does not lower the count: either may be mined", () => {
    let s = recordSponsored(EMPTY, 10, entry(0n, 5n, 100));
    s = recordSponsored(s, 20, entry(0n, 0n, 90));
    expect(pendingTotals(s, AGENT, 100, 0n)).toEqual({ sum: 5n, count: 1 });
  });

  it("rate limits per minute and per day", () => {
    const limits = { opsPerMinute: 2, opsPerDay: 3 };
    let s = recordSponsored(recordSponsored(EMPTY, 0), 1);
    expect(checkSender(s, limits, 2).ok).toBe(false);
    expect(checkSender(s, limits, 61).ok).toBe(true);
    s = recordSponsored(s, 61);
    expect(checkSender(s, limits, 200).ok).toBe(false);
    expect(checkSender(s, limits, 86_402).ok).toBe(true);
  });

  it("a strike cools the sender down, and an older one never shortens it", () => {
    const limits = { opsPerMinute: 2, opsPerDay: 3 };
    const s = strike(strike(EMPTY, 100, 60), 50, 60);
    expect(checkSender(s, limits, 159).ok).toBe(false);
    expect(checkSender(s, limits, 160).ok).toBe(true);
  });
});

const ENV = {
  SPONSOR_RPC_URL: "http://127.0.0.1:18545",
  SPONSOR_CHAIN_ID: "31337",
  SPONSOR_ENTRYPOINT: EP,
  SPONSOR_PAYMASTER: "0x3333333333333333333333333333333333333333",
  SPONSOR_FACTORY: "0x2222222222222222222222222222222222222222",
  SPONSOR_SESSION_VALIDATOR: "0x4444444444444444444444444444444444444444",
  SPONSOR_TOKEN: TOKEN,
  SPONSOR_PRIVATE_KEY: SPONSOR_KEY,
  SPONSOR_TOKEN_PER_NATIVE: "3000000000",
  SPONSOR_REDIS_URL: "redis://127.0.0.1:16380/9",
};

describe("loadConfig", () => {
  it("loads a valid environment", () => {
    const c = loadConfig(ENV);
    expect(c.chainId).toBe(31337);
    expect(c.tokenPerNative).toBe(3_000_000_000n);
    expect(c.port).toBe(14338);
  });

  it.each([
    ["mainnet", { SPONSOR_CHAIN_ID: "1" }, /not allowed/],
    ["missing key", { SPONSOR_PRIVATE_KEY: "" }, /required/],
    ["short key", { SPONSOR_PRIVATE_KEY: "0x1234" }, /32 bytes/],
    ["bad address", { SPONSOR_PAYMASTER: "0x12" }, /address/],
    ["no price", { SPONSOR_TOKEN_PER_NATIVE: "" }, /required/],
    ["bad ttl", { SPONSOR_TTL_SECONDS: "5" }, /TTL/],
    ["bad bigint", { SPONSOR_PM_POSTOP_GAS_TOKEN: "1e5" }, /base-10/],
  ])("rejects %s", (_n, override, err) => {
    expect(() => loadConfig({ ...ENV, ...override })).toThrow(err);
  });
});

describe("parseRpcUserOp", () => {
  const raw = {
    sender: ACCOUNT,
    nonce: "0x1",
    callData: "0xabcd",
    callGasLimit: "0x10",
    verificationGasLimit: "0x20",
    preVerificationGas: "0x30",
    maxFeePerGas: "0x40",
    maxPriorityFeePerGas: "0x1",
    signature: "0x",
  };

  it("parses quantities and optional factory", () => {
    const op = parseRpcUserOp({ ...raw, factory: ENV.SPONSOR_FACTORY, factoryData: "0x01" });
    expect(op.nonce).toBe(1n);
    expect(op.factoryData).toBe("0x01");
    expect(parseRpcUserOp(raw).factory).toBeUndefined();
  });

  it.each([
    [{ ...raw, sender: "0x12" }, /sender/],
    [{ ...raw, nonce: 5 }, /nonce/],
    [{ ...raw, callGasLimit: `0x1${"0".repeat(32)}` }, /range/],
    [{ ...raw, callData: "0xabc" }, /hex bytes/],
    [{ ...raw, callData: undefined }, /required/],
    [[], /object/],
  ])("rejects %#", (input, err) => {
    expect(() => parseRpcUserOp(input)).toThrow(err);
  });
});

// ---------------------------------------------------------------- Sponsor + RPC with a fake chain

interface ChainState {
  windowSum: bigint;
  windowCount: bigint;
  paused: boolean;
  allowance: bigint;
  accountId: string;
}

function fakeClient(state: ChainState): PublicClient {
  const reads: Record<string, (args: readonly unknown[]) => unknown> = {
    accountId: () => state.accountId,
    config: () => ({
      maxCostPerOp: 10n ** 17n,
      minTokenPerNative: 1n,
      postOpOverheadGas: 45_000,
      minPostOpGas: 60_000,
    }),
    paused: () => state.paused,
    sessionOf: () => ({
      validAfter: 0,
      validUntil: 2_000_000_000,
      token: TOKEN,
      dailyLimit: 8_000_000n,
      maxTxPerDay: 10,
    }),
    isSessionActive: () => true,
    spentInWindow: () => [state.windowSum, state.windowCount],
    getNonce: () => 0n,
    allowance: () => state.allowance,
    balanceOf: () => 10n ** 12n,
  };
  return {
    getBlockNumber: () => Promise.resolve(1n),
    readContract: (p: { functionName: string; args?: readonly unknown[] }) => {
      const f = reads[p.functionName];
      if (f === undefined) throw new Error(`unexpected read ${p.functionName}`);
      return Promise.resolve(f(p.args ?? []));
    },
  } as unknown as PublicClient;
}

const rpcOp = (callData: Hex) => ({
  sender: ACCOUNT,
  nonce: "0x0",
  callData,
  callGasLimit: "0x30d40",
  verificationGasLimit: "0x61a80",
  preVerificationGas: "0xea60",
  maxFeePerGas: "0x3b9aca00",
  maxPriorityFeePerGas: "0x3b9aca00",
  signature: "0x",
});

function setup(over: Partial<ChainState> = {}, store: SponsorStore = new MemoryStore()) {
  const state: ChainState = {
    windowSum: 0n,
    windowCount: 0n,
    paused: false,
    allowance: 10n ** 12n,
    accountId: ACCOUNT_IDS[0] ?? "",
    ...over,
  };
  const cfg: SponsorConfig = loadConfig(ENV);
  const sponsor = new Sponsor(cfg, fakeClient(state), privateKeyToAccount(SPONSOR_KEY), store, () =>
    Promise.resolve(1_000),
  );
  const logs: string[] = [];
  const call = (method: string, params: unknown[], id: number | string = 1) =>
    handle(sponsor, { jsonrpc: "2.0", id, method, params }, (e) => logs.push(e)) as Promise<{
      id: unknown;
      result?: {
        paymaster: Address;
        paymasterData: Hex;
        paymasterVerificationGasLimit: Hex;
        paymasterPostOpGasLimit: Hex;
        isFinal?: boolean;
      };
      error?: { code: number; message: string };
    }>;
  return { cfg, sponsor, call, logs };
}

const pay = (amount: bigint) => encodeSessionCallData([transfer(MERCHANT, amount)]);

describe("pm_getPaymasterData", () => {
  it("signs a sponsorship the paymaster will accept (signature recovers to the sponsor)", async () => {
    const { call, cfg } = setup();
    const res = await call("pm_getPaymasterData", [
      rpcOp(pay(1_000_000n)),
      EP,
      "0x7a69",
      { sessionSigner: AGENT },
    ]);
    expect(res.error).toBeUndefined();
    const r = res.result;
    if (r === undefined) throw new Error("no result");
    expect(r.paymaster).toBe(cfg.paymaster);
    expect(r.paymasterPostOpGasLimit).toBe("0x0");
    const d = decodePaymasterData(r.paymasterData);
    expect(d.mode).toBe(PaymasterMode.Sponsored);
    expect(d.validUntil).toBe(1_000 + cfg.ttlSeconds);
    const op: UserOp = {
      ...parseRpcUserOp(rpcOp(pay(1_000_000n))),
      paymaster: r.paymaster,
      paymasterVerificationGasLimit: BigInt(r.paymasterVerificationGasLimit),
      paymasterPostOpGasLimit: BigInt(r.paymasterPostOpGasLimit),
    };
    const td = sponsorshipTypedData({ op, paymaster: cfg.paymaster, chainId: 31337, sponsorship: d });
    expect(hashTypedData(td)).toMatch(/^0x/);
    expect(await recoverTypedDataAddress({ ...td, signature: d.signature })).toBe(
      privateKeyToAccount(SPONSOR_KEY).address,
    );
  });

  it("token mode carries the configured price and a postOp gas limit", async () => {
    const { call } = setup();
    const res = await call("pm_getPaymasterData", [
      rpcOp(pay(1n)),
      EP,
      "0x7a69",
      { mode: "token", sessionSigner: AGENT },
    ]);
    const d = decodePaymasterData(res.result?.paymasterData ?? "0x");
    expect(d.mode).toBe(PaymasterMode.Token);
    expect(d.tokenPerNative).toBe(3_000_000_000n);
    expect(res.result?.paymasterPostOpGasLimit).toBe("0x13880");
  });

  it("T10: refuses a session op that would exceed the daily cap, counting its own pending sponsorships", async () => {
    const { call } = setup({ windowSum: 5_000_000n, windowCount: 1n });
    expect(
      (await call("pm_getPaymasterData", [rpcOp(pay(2_000_000n)), EP, "0x7a69", { sessionSigner: AGENT }]))
        .error,
    ).toBeUndefined();
    // 5 on-chain + 2 pending + 2 > 8: refused although on-chain alone (5 + 2) would pass.
    const res = await call("pm_getPaymasterData", [
      rpcOp(pay(2_000_000n)),
      EP,
      "0x7a69",
      { sessionSigner: AGENT },
    ]);
    expect(res.error?.code).toBe(RPC_ERRORS.refused);
    expect(res.error?.message).toMatch(/daily cap/);
  });

  it.each([
    ["agent op without sessionSigner", {}, {}, /sessionSigner/],
    ["paused paymaster", { sessionSigner: AGENT }, { paused: true }, /paused/],
    [
      "non-AgentRail sender",
      { sessionSigner: AGENT },
      { accountId: "other.account" },
      /not an AgentRail account/,
    ],
    ["token mode without allowance", { mode: "token", sessionSigner: AGENT }, { allowance: 0n }, /allowance/],
  ])("refuses: %s", async (_n, ctx, state, reason) => {
    const { call, logs } = setup(state);
    const res = await call("pm_getPaymasterData", [rpcOp(pay(1n)), EP, "0x7a69", ctx]);
    expect(res.error?.code).toBe(RPC_ERRORS.refused);
    expect(res.error?.message).toMatch(reason);
    expect(logs).toContain("refused");
  });

  it("refuses wrong EntryPoint or chain, and over-cap gas", async () => {
    const { call } = setup();
    expect(
      (await call("pm_getPaymasterData", [rpcOp(pay(1n)), MERCHANT, "0x7a69", {}])).error?.message,
    ).toMatch(/EntryPoint/);
    expect((await call("pm_getPaymasterData", [rpcOp(pay(1n)), EP, "0x1", {}])).error?.message).toMatch(
      /chain/,
    );
    const huge = { ...rpcOp(pay(1n)), maxFeePerGas: "0xe8d4a51000" }; // 1000 gwei: 0.72 ETH > 0.1 ETH cap
    expect(
      (await call("pm_getPaymasterData", [huge, EP, "0x7a69", { sessionSigner: AGENT }])).error?.message,
    ).toMatch(/per-op cap/);
  });

  it("refuses initCode from another factory; owner ops need no session context", async () => {
    const { call } = setup();
    const foreign = {
      ...rpcOp(encodeExecute([transfer(MERCHANT, 1n)])),
      factory: MERCHANT,
      factoryData: "0x",
    };
    expect((await call("pm_getPaymasterData", [foreign, EP, "0x7a69", {}])).error?.message).toMatch(
      /factory/,
    );
    const owner = await call("pm_getPaymasterData", [
      rpcOp(encodeExecute([transfer(MERCHANT, 1n)])),
      EP,
      "0x7a69",
      null,
    ]);
    expect(owner.error).toBeUndefined();
  });

  it("struck senders are refused", async () => {
    const { call, sponsor } = setup();
    await sponsor.strike(ACCOUNT, 1_000);
    expect(
      (await call("pm_getPaymasterData", [rpcOp(pay(1n)), EP, "0x7a69", { sessionSigner: AGENT }])).error
        ?.message,
    ).toMatch(/cooling down/);
  });

  it("a restarted sponsor still counts what it signed before", async () => {
    const store = new MemoryStore();
    const params = [rpcOp(pay(5_000_000n)), EP, "0x7a69", { sessionSigner: AGENT }];
    expect((await setup({}, store).call("pm_getPaymasterData", params)).error).toBeUndefined();
    expect((await setup({}, store).call("pm_getPaymasterData", params)).error?.message).toMatch(/daily cap/);
  });

  it("requests at the same time cannot pass the cap together", async () => {
    const { call } = setup();
    const results = await Promise.all(
      [0, 1, 2].map((n) =>
        call("pm_getPaymasterData", [
          { ...rpcOp(pay(3_000_000n)), nonce: `0x${n}` },
          EP,
          "0x7a69",
          { sessionSigner: AGENT },
        ]),
      ),
    );
    expect(results.filter((x) => x.error === undefined)).toHaveLength(2); // 3 x 3 > 8
  });

  it("signs nothing when the record cannot be written", async () => {
    class Broken extends MemoryStore {
      override update(): Promise<never> {
        return Promise.reject(new StoreError("down"));
      }
    }
    const res = await setup({}, new Broken()).call("pm_getPaymasterData", [
      rpcOp(pay(1n)),
      EP,
      "0x7a69",
      { sessionSigner: AGENT },
    ]);
    expect(res.result).toBeUndefined();
    expect(res.error).toBeDefined();
  });
});

describe("JSON-RPC envelope", () => {
  it("stub data is not final and carries a placeholder signature", async () => {
    const { call } = setup();
    const res = await call("pm_getPaymasterStubData", [rpcOp(pay(1n)), EP, "0x7a69", { mode: "token" }]);
    expect(res.result?.isFinal).toBe(false);
    expect(decodePaymasterData(res.result?.paymasterData ?? "0x").mode).toBe(PaymasterMode.Token);
  });

  it.each([
    [{ jsonrpc: "2.0", id: 1, method: "eth_chainId", params: [] }, RPC_ERRORS.methodNotFound],
    [{ jsonrpc: "1.0", id: 1, method: "x", params: [] }, RPC_ERRORS.invalidRequest],
    [{ jsonrpc: "2.0", id: {}, method: "x", params: [] }, RPC_ERRORS.invalidRequest],
    [[], RPC_ERRORS.invalidRequest],
    [
      { jsonrpc: "2.0", id: 1, method: "pm_getPaymasterData", params: [{}, EP, "0x7a69"] },
      RPC_ERRORS.invalidParams,
    ],
    [
      { jsonrpc: "2.0", id: 1, method: "pm_getPaymasterData", params: [{}, "nope", "0x7a69"] },
      RPC_ERRORS.invalidParams,
    ],
    [
      { jsonrpc: "2.0", id: 1, method: "pm_getPaymasterData", params: [{}, EP, 31337] },
      RPC_ERRORS.invalidParams,
    ],
    [
      {
        jsonrpc: "2.0",
        id: 1,
        method: "pm_getPaymasterData",
        params: [rpcOp("0x"), EP, "0x7a69", { mode: "free" }],
      },
      RPC_ERRORS.invalidParams,
    ],
    [
      {
        jsonrpc: "2.0",
        id: 1,
        method: "pm_getPaymasterData",
        params: [rpcOp("0x"), EP, "0x7a69", { sessionSigner: 5 }],
      },
      RPC_ERRORS.invalidParams,
    ],
  ])("error code for %j", async (body, code) => {
    const { sponsor } = setup();
    const res = (await handle(sponsor, body, () => undefined)) as { error?: { code: number } };
    expect(res.error?.code).toBe(code);
  });

  it("pm_sponsorAddress returns the signer", async () => {
    const { call } = setup();
    expect((await call("pm_sponsorAddress", [])) as unknown).toMatchObject({
      result: privateKeyToAccount(SPONSOR_KEY).address,
    });
  });
});

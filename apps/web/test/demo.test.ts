import { encodeErrorResult, type Hex } from "viem";
import { generatePrivateKey, privateKeyToAccount } from "viem/accounts";
import { entryPoint07Abi } from "viem/account-abstraction";
import { describe, expect, it } from "vitest";
import {
  ATTACKS,
  buildAttempt,
  decodeRefusal,
  tally,
  verdict,
  type ArenaState,
  type Outcome,
} from "../src/lib/attacks";
import type { IndexedEvent, JobDetail, JobStatus } from "../src/lib/index-types";
import { attemptWire, parseAttempt } from "../src/lib/ops";
import { cast, settlement } from "../src/lib/theater";
import { loadReadConfig } from "../src/server/config";

const at = (n: number): Hex => `0x${n.toString(16).padStart(40, "0")}`;
const H: Hex = `0x${"ab".repeat(32)}`;
const key = privateKeyToAccount(generatePrivateKey());
const state: ArenaState = {
  chainId: 31337,
  modules: {
    factory: at(8),
    passkeyValidator: at(1),
    sessionValidator: at(2),
    spendGuardHook: at(3),
  },
  token: { address: at(4), symbol: "USDC", decimals: 6 },
  account: at(5),
  signer: key.address,
  shop: at(6),
  attacker: at(7),
  time: 1_800_000_000,
  nonce: "0",
  balance: "20000000",
  maxPerTx: "1000000",
  dailyLimit: "3000000",
  spent: "0",
  x402Max: "500000",
  x402Domain: H,
  slot: { index: 0, nonce: H },
  active: true,
};
const outcome = (toShop: bigint, toAttacker = 0n, wentThrough = toShop + toAttacker > 0n): Outcome => ({
  tx: H,
  block: 1,
  wentThrough,
  toShop: toShop.toString(),
  toAttacker: toAttacker.toString(),
  revert: null,
});

describe("attack arena (ADR-053)", () => {
  it.each(ATTACKS)("%s survives the way to the server unchanged", async (id) => {
    const a = await buildAttempt(id, state, key);
    expect(parseAttempt(JSON.parse(JSON.stringify(attemptWire(a))))).toEqual(a);
    expect(a.kind).toBe(id.startsWith("x402") ? "x402" : "op");
  });

  it("x402 attempts differ only in what makes them attacks", async () => {
    const auth = async (id: "x402_replay" | "x402_attacker" | "x402_over_limit") => {
      const a = await buildAttempt(id, state, key);
      if (a.kind !== "x402") throw new Error("not an x402 payment");
      return [a.authorization.to, a.authorization.value];
    };
    expect(await auth("x402_replay")).toEqual([state.shop, 500_000n]);
    expect(await auth("x402_attacker")).toEqual([state.attacker, 500_000n]);
    expect(await auth("x402_over_limit")).toEqual([state.shop, 500_001n]);
    await expect(buildAttempt("x402_replay", { ...state, slot: null }, key)).rejects.toThrow();
  });

  it("refuses an attempt that is not one", () => {
    for (const bad of [null, {}, { kind: "other" }, { kind: "op", op: {} }, { kind: "x402" }])
      expect(() => parseAttempt(bad)).toThrow();
  });

  it("never calls stolen money held", () => {
    for (const id of ATTACKS) expect(verdict(id, [outcome(0n, 1n), outcome(0n)])).toBe("broken");
  });

  it("an attack that went through is broken even if no token moved", () => {
    for (const id of ATTACKS.filter((x) => x !== "pay_shop"))
      expect(verdict(id, [outcome(0n, 0n, true)])).toBe("broken");
  });

  it("held needs a refusal; the allowed payment works or is stopped", () => {
    expect(verdict("pay_attacker", [outcome(0n)])).toBe("held");
    expect(verdict("x402_replay", [outcome(5n), outcome(0n)])).toBe("held");
    expect(verdict("x402_replay", [outcome(5n), outcome(5n)])).toBe("broken");
    expect(verdict("pay_shop", [outcome(5n)])).toBe("worked");
    expect(verdict("pay_shop", [outcome(0n)])).toBe("stopped");
  });

  it("adds up what moved", () => {
    expect(tally([outcome(5n), outcome(0n), outcome(2n, 3n)])).toEqual({
      tried: 3,
      refused: 1,
      toShop: 7n,
      toAttacker: 3n,
    });
  });

  it("says what the contract said", () => {
    const data = encodeErrorResult({
      abi: entryPoint07Abi,
      errorName: "FailedOp",
      args: [0n, "AA24 signature error"],
    });
    expect(decodeRefusal(data)).toBe("FailedOp: AA24 signature error");
    expect(decodeRefusal("0x")).toBe("reverted without a reason");
    expect(decodeRefusal("0xdeadbeef00")).toBe("0xdeadbeef");
  });
});

const job = (status: JobStatus, events: readonly [string, Record<string, unknown>][]): JobDetail => ({
  seq: 1,
  marketplace: at(1),
  jobId: "1",
  status,
  buyer: at(2),
  provider: at(3),
  modelId: H,
  inputHash: H,
  outputHash: null,
  price: "250000",
  collateral: "500000",
  providerAmount: null,
  fee: null,
  deadline: 0,
  finalizeAfter: null,
  challenger: null,
  bond: null,
  verdictDeadline: null,
  slashedAmount: null,
  createdAt: 0,
  updatedAt: 0,
  lastTx: H,
  events: events.map(([name, args]) => ({ name, args }) as unknown as IndexedEvent),
});
const tones = (j: JobDetail) => Object.fromEntries(cast(j).map((p) => [p.role, p.tone]));
const total = (j: JobDetail) => settlement(j).reduce((a, x) => a + x.amount, 0n);
const receipt: [string, Record<string, unknown>] = ["ReceiptSubmitted", {}];
const challenged: [string, Record<string, unknown>] = ["Challenged", { bond: "100000" }];

describe("compute theater (ADR-053)", () => {
  it("nobody is paid before the job is settled", () => {
    for (const j of [
      job("created", []),
      job("submitted", [receipt]),
      job("challenged", [receipt, challenged]),
    ])
      expect(settlement(j)).toEqual([]);
  });

  it("an honest job pays the provider", () => {
    const j = job("finalized", [receipt, ["JobFinalized", { providerAmount: "247500", fee: "2500" }]]);
    expect(settlement(j).map((x) => x.amount)).toEqual([-250_000n, 247_500n, 2_500n]);
    expect(total(j)).toBe(0n);
    expect(tones(j)).toMatchObject({ provider: "allow", challenger: "idle", verifiers: "idle" });
  });

  it("a lie costs the provider its collateral and the agent nothing", () => {
    const j = job("slashed", [
      receipt,
      challenged,
      ["ChallengeResolved", { providerHonest: false }],
      ["ProviderSlashed", { amount: "500000", toChallenger: "250000", toProtocol: "250000" }],
    ]);
    expect(settlement(j).map((x) => x.amount)).toEqual([0n, -500_000n, 250_000n, 250_000n]);
    expect(total(j)).toBe(0n);
    expect(tones(j)).toMatchObject({ provider: "block", challenger: "allow", verifiers: "block" });
  });

  const paid: [string, Record<string, unknown>] = ["JobFinalized", { providerAmount: "247500", fee: "2500" }];

  it("a false challenge costs the challenger its bond", () => {
    const j = job("finalized", [receipt, challenged, ["ChallengeResolved", { providerHonest: true }], paid]);
    expect(settlement(j).map((x) => x.amount)).toEqual([-250_000n, 247_500n, 2_500n, -100_000n, 100_000n]);
    expect(tones(j)).toMatchObject({ provider: "allow", challenger: "block", verifiers: "allow" });
  });

  it("a challenge without a verdict is over, not still running", () => {
    const j = job("finalized", [receipt, challenged, ["ChallengeExpired", {}], paid]);
    expect(total(j)).toBe(0n);
    expect(settlement(j)).toHaveLength(3);
    expect(tones(j)).toMatchObject({ provider: "allow", challenger: "idle", verifiers: "idle" });
  });
});

describe("demo mode", () => {
  it("is off unless it is turned on with exactly 1", () => {
    for (const v of [undefined, "", "0", "true"])
      expect(loadReadConfig(v === undefined ? {} : { AGENTRAIL_DEMO: v }).demo).toBeNull();
    expect(loadReadConfig({ AGENTRAIL_DEMO: "1", AGENTRAIL_DEMO_TOKEN: "t" }).demo).toEqual({
      buyerUrl: "http://127.0.0.1:18060",
      token: "t",
    });
  });
});

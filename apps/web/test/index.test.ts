import { describe as group, expect, it } from "vitest";
import { describe } from "../src/lib/describe";
import { emptyFeed, KEEP, parseMessage, reduceFeed, type Feed } from "../src/lib/feed";
import { explorerTx, formatMoney, percentOf, relativeTime } from "../src/lib/format";
import type { IndexedEvent, JobDetail } from "../src/lib/index-types";
import {
  parseAccount,
  parseEvent,
  parseJobDetail,
  parsePayments,
  parseProvider,
} from "../src/lib/index-wire";
import { jobSteps, modelName } from "../src/lib/jobs";
import { loadConfig, loadReadConfig } from "../src/server/config";
import { indexerPath } from "../src/server/indexer";

const A = "0x1111111111111111111111111111111111111111";
const B = "0x2222222222222222222222222222222222222222";
const H = `0x${"ab".repeat(32)}`;

const ev = (
  seq: number,
  block: number,
  name = "JobCreated",
  args: Record<string, unknown> = {},
): IndexedEvent =>
  parseEvent({
    seq,
    block,
    time: 1_800_000_000 + block,
    tx: H,
    logIndex: 0,
    address: A,
    contract: "ComputeMarketplace",
    name,
    args: { jobId: "1", ...args },
  });
const tip = (block: number) => ({ block, head: block, hash: null, time: 1_800_000_000 + block });

group("live feed", () => {
  const start = reduceFeed(emptyFeed, { kind: "start", events: [ev(2, 11), ev(1, 10)], tip: tip(11) });

  it("removes what a reorg removed and keeps the rest", () => {
    let f: Feed = reduceFeed(start, { kind: "event", event: ev(3, 12) });
    f = reduceFeed(f, parseMessage("rollback", JSON.stringify({ toBlock: 10, reason: "reorg", events: 2 })));
    expect(f.events.map((e) => e.seq)).toEqual([1]);
    f = reduceFeed(f, { kind: "event", event: ev(5, 11) });
    expect(f.events.map((e) => e.seq)).toEqual([5, 1]);
    expect(f.version).toBe(start.version + 3);
  });

  it("starts over when the chain does", () => {
    const f = reduceFeed(start, parseMessage("rollback", '{"toBlock":-1,"reason":"reset","events":2}'));
    expect(f.events).toEqual([]);
  });

  it("ignores an event it already has and keeps a bounded list", () => {
    expect(reduceFeed(start, { kind: "event", event: ev(2, 11) })).toBe(start);
    let f = start;
    for (let i = 3; i < KEEP + 50; i++) f = reduceFeed(f, { kind: "event", event: ev(i, i) });
    expect(f.events).toHaveLength(KEEP);
    expect(f.events[0]?.seq).toBe(KEEP + 49);
  });

  it("a new block alone does not make lists re-read", () => {
    const f = reduceFeed(start, { kind: "tip", tip: tip(12) });
    expect([f.version, f.tip?.block]).toEqual([start.version, 12]);
  });

  it("refuses malformed messages", () => {
    expect(() => parseMessage("event", '{"seq":1}')).toThrow();
    expect(() => parseMessage("rollback", '{"toBlock":"1","reason":"x","events":0}')).toThrow();
  });
});

group("amounts and times", () => {
  it.each([
    ["1250500000", 6, "1,250.50"],
    ["1", 6, "0.000001"],
    ["0", 6, "0.00"],
    ["1234567", 0, "1,234,567"],
    ["123456789012345678901234567890", 18, "123,456,789,012.34567890123456789"],
    ["5", 1, "0.5"],
  ])("formats %s with %i decimals exactly", (v, d, want) => {
    expect(formatMoney(v, d)).toBe(want);
  });

  it("bar widths stay within 0..100", () => {
    expect(["0", "1", "50", "99", "100", "200"].map((v) => percentOf(v, "100"))).toEqual([
      0, 1, 50, 99, 100, 100,
    ]);
    expect([percentOf("0", "0"), percentOf("1", "0")]).toEqual([0, 100]);
  });

  it("says how long ago or until when", () => {
    expect([0, 12, 61, 7200, 200_000, -300].map((d) => relativeTime(1_000_000 - d, 1_000_000))).toEqual([
      "now",
      "12s ago",
      "1m ago",
      "2h ago",
      "2d ago",
      "in 5m",
    ]);
  });

  it("links to an explorer only where one exists", () => {
    expect(explorerTx(84532, H)).toBe(`https://sepolia.basescan.org/tx/${H}`);
    expect([explorerTx(31337, H), explorerTx(null, H)]).toEqual([null, null]);
  });
});

group("event sentences", () => {
  it("names the amount's token source, the parties and the page", () => {
    const d = describe(ev(1, 1, "JobCreated", { price: "250000", buyer: A, provider: B }));
    expect(d.amount).toEqual({ value: "250000", of: A });
    expect(d.parties.map((p) => p.address)).toEqual([A, B]);
    expect(d.href).toBe(`/jobs/${A}/1`);
  });

  it("tells a verdict's two outcomes and a pause's two directions apart", () => {
    const tones = [true, false].map(
      (providerHonest) => describe(ev(1, 1, "ChallengeResolved", { providerHonest })).tone,
    );
    expect(tones).toEqual(["allow", "block"]);
    const pause = (paused: boolean) =>
      describe({ ...ev(1, 1, "PausedSet", { paused }), contract: "AgentAccount" });
    expect([pause(true).tone, pause(false).tone]).toEqual(["block", "allow"]);
    expect(pause(true).href).toBe(`/accounts/${A}`);
  });

  it("shows a reverted operation as blocked, and a cap in its own token", () => {
    const op = (success: boolean) =>
      describe({ ...ev(1, 1, "UserOperationEvent", { success, sender: B }), contract: "EntryPoint" });
    expect([op(true).tone, op(false).tone, op(true).href]).toEqual(["allow", "block", `/accounts/${B}`]);
    const cap = { ...ev(1, 1, "CapSet", { cap: "5", asset: B, account: A }), contract: "SpendGuardHook" };
    expect(describe(cap).amount).toEqual({ value: "5", of: B });
  });

  it("falls back to the event's own name", () => {
    expect(describe(ev(1, 1, "StakeAdded")).title).toBe("Stake added");
  });
});

const job = (status: string, names: string[], over: Record<string, unknown> = {}): JobDetail =>
  parseJobDetail({
    seq: 1,
    marketplace: A,
    jobId: "10",
    status,
    buyer: A,
    provider: B,
    modelId: H,
    inputHash: H,
    outputHash: null,
    price: "250000",
    collateral: "375000",
    providerAmount: null,
    fee: null,
    deadline: 500,
    finalizeAfter: 600,
    challenger: null,
    bond: null,
    verdictDeadline: 700,
    slashedAmount: null,
    createdAt: 1,
    updatedAt: 2,
    lastTx: H,
    events: names.map((n, i) => ({ ...ev(i + 1, i + 1, n) })),
    ...over,
  });

group("job progress", () => {
  it.each([
    ["created", ["JobCreated"], ["done", "current"], 500],
    ["submitted", ["JobCreated", "ReceiptSubmitted"], ["done", "done", "current"], 600],
    [
      "challenged",
      ["JobCreated", "ReceiptSubmitted", "Challenged"],
      ["done", "done", "done", "current"],
      700,
    ],
  ])("%s waits for its next step", (status, names, states, at) => {
    const steps = jobSteps(job(status, names));
    expect(steps.map((s) => s.state)).toEqual(states);
    expect(steps.at(-1)?.at).toBe(at);
  });

  it("a finished job waits for nothing and shows only what happened", () => {
    const slashed = ["JobCreated", "ReceiptSubmitted", "Challenged", "ProviderSlashed", "ChallengeResolved"];
    expect(jobSteps(job("slashed", slashed)).map((s) => s.state)).toEqual(["done", "done", "done", "failed"]);
    expect(jobSteps(job("finalized", ["JobCreated", "ReceiptSubmitted", "JobFinalized"]))).toHaveLength(3);
  });

  it("names the reference model by its on-chain id", () => {
    expect(modelName("0x2cf4732fe0d26fc689b0489222568ad51207e527efeb9d253f38bae38c635528")).toBe(
      "agentrail/reference-mlp@1",
    ); // agentrail_shared.compute.model_id
    expect(modelName(H)).toBeNull();
  });
});

group("answers are checked", () => {
  const account = {
    account: A,
    paused: false,
    createdAt: 1,
    sessions: [
      {
        signer: B,
        validator: A,
        enabledTx: `0x${"ab".repeat(32)}`,
        state: "active",
        config: {
          token: A,
          maxPerTx: "5",
          dailyLimit: "50",
          maxTxPerDay: "20",
          allow1271: true,
          validUntil: "1800000000",
          validAfter: "0",
        },
      },
    ],
    caps: [{ asset: A, cap: "9", hook: B }],
  };

  it("an account", () => {
    expect(parseAccount(account).sessions[0]).toMatchObject({ maxTxPerDay: 20, validUntil: 1_800_000_000 });
    expect(() => parseAccount({ ...account, paused: "no" })).toThrow();
    expect(() => parseAccount({ ...account, caps: [{ asset: A, cap: "9.5", hook: B }] })).toThrow();
  });

  it("jobs, providers and payments", () => {
    expect(() => job("lost", [])).toThrow();
    expect(() => job("created", [], { price: "2.5E+5" })).toThrow();
    expect(() => parseProvider({ marketplace: A, provider: B })).toThrow();
    expect(() => parsePayments({ payments: [{ id: H, status: "paid" }] })).toThrow();
  });
});

group("console routes", () => {
  it("reach only the indexer reads the pages use", () => {
    const q = (s = "") => new URLSearchParams(s);
    expect(indexerPath("jobs", q("limit=5&status=created"))).toBe("/v1/jobs?limit=5&status=created");
    expect(indexerPath(`jobs/${A}/12`, q())).toBe(`/v1/jobs/${A}/12`);
    for (const bad of [
      "../metrics",
      "metrics",
      "stream",
      "jobs/../../health",
      `jobs/${A}/-1`,
      "",
      "status/x",
    ]) {
      expect(indexerPath(bad, q())).toBeNull();
    }
    expect(indexerPath("status", q("x=1"))).toBeNull();
    expect(indexerPath("events", q(`party=${encodeURIComponent("a&b=c")}`))).toBe(
      "/v1/events?party=a%26b%3Dc",
    );
  });

  it("read-only pages need no secret, operator pages do", () => {
    expect(loadReadConfig({ AGENTRAIL_INDEXER_URL: "http://i:1//" }).indexerUrl).toBe("http://i:1");
    expect(() => loadConfig({})).toThrow("API_OPERATOR_TOKEN");
    expect(loadConfig({ API_OPERATOR_TOKEN: "t".repeat(32) }).facilitatorUrl).toBe("http://127.0.0.1:18402");
  });
});

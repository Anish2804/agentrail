import {
  agentAccountAbi,
  encodeExecute,
  encodeInstallSpendGuard,
  encodePasskeyInitData,
  encodeSetPaused,
  ENTRYPOINT_V07,
  userOpHash,
  type SessionGrant,
  type UserOp,
} from "@agentrail/sdk";
import { concat, encodeFunctionData, getAddress, toFunctionSelector, type Address, type Hex } from "viem";
import { entryPoint07Abi } from "viem/account-abstraction";
import { describe, expect, it } from "vitest";
import { checkPrepared, opRequest, parseOpRequest, parseUserOp, toWire, type OpTarget } from "../src/lib/ops";
import { matchCommands } from "../src/lib/palette";
import {
  buysCompute,
  CREATE_JOB,
  decodeChange,
  encodeChange,
  grantFromHandleOps,
  parseGrant,
  x402PaymentLimit,
  type Change,
  type GrantForm,
  type Modules,
} from "../src/lib/policy";
import { reviewChange } from "../src/lib/review";
import { loadDeployment, parseDeployment } from "../src/server/config";
import { relayable } from "../src/server/ops";

const at = (n: number): Address => getAddress(`0x${n.toString(16).padStart(40, "0")}`);
const ACCOUNT = at(0xacc);
const AGENT = at(0xa9e);
const SHOP = at(0x50);
const TOKEN = at(0x7);
const M: Modules = {
  factory: at(0xf),
  passkeyValidator: at(0xb1),
  sessionValidator: at(0xb2),
  spendGuardHook: at(0xb3),
};
const EMPTY32: Hex = `0x${"00".repeat(32)}`;
const MARKET = at(0x3a3a);
const JOB = { target: MARKET, selector: CREATE_JOB };
const D = { ...M, chainId: 31337, token: TOKEN, marketplace: MARKET };
const grant: SessionGrant = {
  signer: AGENT,
  config: {
    validAfter: 940,
    validUntil: 87_400,
    token: TOKEN,
    maxPerTx: 1_000_000n,
    dailyLimit: 10_000_000n,
    maxTxPerDay: 20,
    allow1271: true,
  },
  recipients: [SHOP],
  calls: [{ target: at(0x99), selector: "0x12345678" }],
};
const CHANGES: Change[] = [
  { kind: "pause" },
  { kind: "unpause" },
  { kind: "install_caps", caps: [{ asset: TOKEN, cap: 5n }] },
  { kind: "set_cap", cap: { asset: TOKEN, cap: 0n } },
  { kind: "grant", install: true, grant },
  { kind: "grant", install: false, grant },
  { kind: "revoke", signer: AGENT },
];

describe("owner changes", () => {
  it.each(CHANGES)("$kind reads back as exactly what was asked", (c) => {
    expect(decodeChange(encodeChange(c, M), M)).toEqual(c);
  });

  it("anything else is not a change the console signs or relays", () => {
    const f = (functionName: "installModule" | "uninstallModule", args: readonly [bigint, Address, Hex]) =>
      encodeFunctionData({ abi: agentAccountAbi, functionName, args });
    const others: Hex[] = [
      "0x",
      "0x12345678",
      encodeExecute([{ to: SHOP, data: "0x" }]),
      f("uninstallModule", [4n, M.spendGuardHook, "0x"]),
      f("installModule", [1n, at(0xbad), "0x"]),
      f("installModule", [2n, M.sessionValidator, "0x"]),
      encodeInstallSpendGuard(at(0xbad), [{ asset: TOKEN, cap: 1n }]),
      encodeChange({ kind: "revoke", signer: AGENT }, { ...M, sessionValidator: at(0xbad) }),
      encodeFunctionData({ abi: agentAccountAbi, functionName: "upgradeToAndCall", args: [at(0xbad), "0x"] }),
      concat([encodeSetPaused(false), "0x00"]), // trailing bytes the review would not show
      encodeSetPaused(true).slice(0, -2) as Hex,
    ];
    for (const data of others) {
      expect(decodeChange(data, M)).toBeNull();
      expect(relayable({ sender: ACCOUNT, callData: data, factoryData: null }, D)).toBe(false);
    }
  });

  it("an account is created only through createAccount", () => {
    const t = target({
      ownerInitData: encodePasskeyInitData(`0x${"11".repeat(32)}`, `0x${"22".repeat(32)}`, true, "0x01"),
      salt: 0n,
    });
    const r = opRequest(t, { kind: "install_caps", caps: [{ asset: TOKEN, cap: 5n }] });
    expect(relayable(r, D)).toBe(true);
    expect(relayable({ ...r, factoryData: "0x12345678" }, D)).toBe(false);
    expect(relayable({ ...r, factoryData: concat([r.factoryData ?? "0x", "0x00"]) }, D)).toBe(false);
  });

  it("finds a key's payees in the transaction that granted it", () => {
    const op = (sender: Address, callData: Hex) => ({
      sender,
      nonce: 0n,
      initCode: "0x" as Hex,
      callData,
      accountGasLimits: EMPTY32,
      preVerificationGas: 0n,
      gasFees: EMPTY32,
      paymasterAndData: "0x" as Hex,
      signature: "0x" as Hex,
    });
    const g = encodeChange({ kind: "grant", install: false, grant }, M);
    const later = { ...grant, recipients: [at(0x51)] };
    const tx = (...ops: ReturnType<typeof op>[]) =>
      encodeFunctionData({ abi: entryPoint07Abi, functionName: "handleOps", args: [ops, SHOP] });
    expect(grantFromHandleOps(tx(op(at(1), g), op(ACCOUNT, g)), ACCOUNT, AGENT, M)).toEqual(grant);
    expect(
      grantFromHandleOps(
        tx(op(ACCOUNT, g), op(ACCOUNT, encodeChange({ kind: "grant", install: false, grant: later }, M))),
        ACCOUNT,
        AGENT,
        M,
      ),
    ).toEqual(later);
    expect(grantFromHandleOps(tx(op(at(1), g)), ACCOUNT, AGENT, M)).toBeNull();
    expect(grantFromHandleOps(tx(op(ACCOUNT, g)), ACCOUNT, SHOP, M)).toBeNull();
    expect(grantFromHandleOps("0x1234", ACCOUNT, AGENT, M)).toBeNull();
  });
});

function target(create: OpTarget["create"] = null): OpTarget {
  return { chainId: 31337, account: ACCOUNT, modules: M, create };
}

describe("what the passkey is asked to sign", () => {
  const t = target();
  const want = opRequest(t, { kind: "unpause" });
  const op: UserOp = {
    sender: ACCOUNT,
    nonce: 3n,
    callData: want.callData,
    callGasLimit: 100_000n,
    verificationGasLimit: 500_000n,
    preVerificationGas: 60_000n,
    maxFeePerGas: 1_000_000_000n,
    maxPriorityFeePerGas: 1n,
    signature: "0x",
  };
  const paid: UserOp = {
    ...op,
    paymaster: at(0x9a),
    paymasterData: "0x01",
    paymasterVerificationGasLimit: 1n,
    paymasterPostOpGasLimit: 0n,
  };

  it("is the hash of the reviewed operation, computed here", () => {
    expect(checkPrepared(t, want, op, 31337)).toEqual({
      ok: true,
      hash: userOpHash(op, 31337, ENTRYPOINT_V07),
      sponsored: false,
    });
    expect(checkPrepared(t, want, paid, 31337)).toMatchObject({ ok: true, sponsored: true });
  });

  it.each<[string, Partial<UserOp>, number, string]>([
    ["another change", { callData: encodeSetPaused(true) }, 31337, "op_changed"],
    ["another account", { sender: at(5) }, 31337, "op_changed"],
    ["an added factory", { factory: M.factory, factoryData: "0x01" }, 31337, "op_changed"],
    ["an added factory without data", { factory: at(6) }, 31337, "op_changed"],
    ["another chain", {}, 84532, "wrong_chain"],
    ["an absurd fee", { maxFeePerGas: 10n ** 12n }, 31337, "fee_too_high"],
  ])("refuses %s", (_name, over, chain, reason) => {
    expect(checkPrepared(t, want, { ...op, ...over }, chain)).toEqual({ ok: false, reason });
  });

  it("refuses another factory for a new account", () => {
    const n = target({ ownerInitData: "0x01", salt: 0n });
    const w = opRequest(n, { kind: "install_caps", caps: [] });
    const good = { ...op, callData: w.callData, factory: M.factory, factoryData: w.factoryData ?? "0x" };
    expect(checkPrepared(n, w, good, 31337).ok).toBe(true);
    expect(checkPrepared(n, w, { ...good, factory: at(6) }, 31337).ok).toBe(false);
    expect(checkPrepared(n, w, { ...good, factoryData: "0x02" }, 31337).ok).toBe(false);
  });

  it("survives the trip through JSON, and malformed answers are refused", () => {
    expect(parseUserOp(JSON.parse(JSON.stringify(toWire(paid))))).toEqual(paid);
    expect(parseOpRequest(JSON.parse(JSON.stringify(want)))).toEqual(want);
    for (const bad of [{ ...toWire(op), nonce: 3 }, { ...toWire(op), callData: "0x1" }, null])
      expect(() => parseUserOp(bad)).toThrow();
  });
});

describe("agent key form", () => {
  const form: GrantForm = {
    signer: AGENT,
    perPayment: "1",
    daily: "10",
    count: "20",
    days: "1",
    recipients: `${SHOP}\n${SHOP.toLowerCase()}, `,
    x402: true,
    compute: false,
  };
  const ctx = {
    account: ACCOUNT,
    token: { address: TOKEN, decimals: 6 },
    now: 1_000,
    calls: grant.calls,
    marketplace: MARKET,
  };

  it("becomes the grant it describes, and keeps the calls of the key it edits", () => {
    expect(parseGrant({ ...form, recipients: SHOP }, ctx)).toEqual({ ok: true, grant });
    const twice = parseGrant(form, ctx);
    expect(twice.ok && twice.grant.recipients).toHaveLength(1);
  });

  it.each<[keyof GrantForm, string | boolean, string]>([
    ["signer", "0x12", "address"],
    ["signer", at(0), "address"],
    ["signer", "0x00000000000000000000000000000000005e7A5a", "address"], // wrong checksum: a typo
    ["recipients", "0x00000000000000000000000000000000005e7A5a", "address"],
    ["signer", ACCOUNT, "own_address"],
    ["perPayment", "0", "amount"],
    ["perPayment", "1.0000001", "amount"],
    ["perPayment", "-1", "amount"],
    ["perPayment", "9".repeat(40), "amount_too_large"],
    ["daily", "0.5", "daily_below_payment"],
    ["count", "0", "count_range"],
    ["count", "257", "count_range"],
    ["count", "1.5", "count_range"],
    ["days", "366", "days_range"],
    ["recipients", "", "recipients_needed"],
    ["recipients", `${SHOP} nope`, "address"],
    ["recipients", ACCOUNT, "own_address"],
    ["recipients", Array.from({ length: 65 }, (_, i) => at(i + 1)).join("\n"), "recipients_too_many"],
  ])("refuses %s = %s", (field, value, error) => {
    const r = parseGrant({ ...form, [field]: value }, ctx);
    expect(r.ok ? {} : r.errors).toEqual({ [field]: error });
  });

  it("buying compute jobs is one permission: the marketplace as payee and its createJob", () => {
    expect(CREATE_JOB).toBe(
      toFunctionSelector("createJob((address,address,bytes32,bytes32,uint128,uint48,uint48,uint256),bytes)"),
    );
    const on = parseGrant({ ...form, recipients: SHOP, compute: true }, ctx);
    if (!on.ok) throw new Error("refused");
    expect(on.grant).toEqual({ ...grant, recipients: [SHOP, MARKET], calls: [...grant.calls, JOB] });
    expect(buysCompute(on.grant, MARKET)).toBe(true);
    // half of it is not the permission
    expect(buysCompute({ ...on.grant, calls: grant.calls }, MARKET)).toBe(false);
    expect(buysCompute({ ...on.grant, recipients: [SHOP] }, MARKET)).toBe(false);
    expect(buysCompute(on.grant, null)).toBe(false);
    // editing keeps it once, and unticking removes both halves
    const again = { ...ctx, calls: on.grant.calls };
    expect(parseGrant({ ...form, recipients: SHOP, compute: true }, again)).toEqual(on);
    expect(parseGrant({ ...form, recipients: SHOP }, again)).toEqual({ ok: true, grant });
    expect(parseGrant({ ...form, recipients: "", compute: true }, ctx)).toMatchObject({
      ok: true,
      grant: { recipients: [MARKET] },
    });
  });

  it("the marketplace is no ordinary payee, and it counts toward the most payees", () => {
    for (const compute of [true, false])
      expect(parseGrant({ ...form, recipients: MARKET, compute }, ctx)).toEqual({
        ok: false,
        errors: { recipients: "marketplace_payee" },
      });
    const full = { ...form, recipients: Array.from({ length: 64 }, (_, i) => at(i + 0x100)).join() };
    expect(parseGrant(full, ctx).ok).toBe(true);
    expect(parseGrant({ ...full, compute: true }, ctx)).toMatchObject({
      errors: { recipients: "recipients_too_many" },
    });
    expect(
      parseGrant({ ...form, recipients: "", compute: true }, { ...ctx, marketplace: null }),
    ).toMatchObject({
      errors: { recipients: "recipients_needed" },
    });
  });

  it("knows the limit the contract puts on one x402 payment", () => {
    expect(x402PaymentLimit(1_000_000n, 10_000_000n, 20)).toBe(500_000n);
    expect(x402PaymentLimit(1_000_000n, 64_000_000n, 64)).toBe(1_000_000n);
    const tiny = { ...form, perPayment: "0.000001", daily: "0.000001" };
    expect(parseGrant(tiny, ctx)).toMatchObject({ ok: false, errors: { count: "too_small_for_x402" } });
    expect(parseGrant({ ...tiny, x402: false }, ctx).ok).toBe(true);
  });
});

describe("review", () => {
  const token = { address: TOKEN, symbol: "USDC", decimals: 6 };
  const ctx = {
    account: ACCOUNT,
    token,
    marketplace: MARKET,
    creates: false,
    hasCap: true,
    replacesKey: false,
  };

  it("shows every limit and every address of a grant in full", () => {
    const all = JSON.stringify(reviewChange({ kind: "grant", install: false, grant }, ctx).lines);
    for (const v of [
      "Up to 0.50 USDC each, 20 a day (UTC): 10.00 USDC a day on top of the limits above",

      ACCOUNT,
      AGENT,
      SHOP,
      `${at(0x99)} 0x12345678`,
      "1.00 USDC",
      "10.00 USDC",
      "1970-01-02 00:16 UTC",
    ])
      expect(all).toContain(v);
  });

  it("says whether a key may buy compute jobs, from the decoded grant", () => {
    const line = (g: SessionGrant) =>
      reviewChange({ kind: "grant", install: false, grant: g }, ctx).lines.find(
        (l) => l.label === "May buy compute jobs",
      )?.values;
    expect(line(grant)).toEqual(["No"]);
    const both = { ...grant, recipients: [SHOP, MARKET], calls: [JOB] };
    expect(line(both)).toEqual([`Yes, on the marketplace ${MARKET}`]);
    expect(line({ ...both, calls: [{ ...JOB, selector: "0x12345678" }] })).toEqual(["No"]);
  });

  it("warns when a key's budget starts over, a cap is missing or removed", () => {
    const g: Change = { kind: "grant", install: false, grant };
    expect(reviewChange(g, ctx).warnings).toHaveLength(0);
    expect(reviewChange(g, { ...ctx, replacesKey: true, hasCap: false }).warnings).toHaveLength(2);
    const off = reviewChange({ kind: "set_cap", cap: { asset: TOKEN, cap: 0n } }, ctx);
    expect([off.danger, off.warnings.length]).toEqual([true, 1]);
  });

  it("does not give another asset's amount the console token's name", () => {
    const r = reviewChange({ kind: "set_cap", cap: { asset: SHOP, cap: 5n } }, ctx);
    expect(JSON.stringify(r.lines)).toContain(`5 base units (${SHOP})`);
  });
});

describe("command palette", () => {
  const all = ["Go to Jobs", "Pause / Unpause account", "Theme: Dark", "Go to Approvals"].map((label) => ({
    id: label,
    label,
    run: () => undefined,
  }));
  it("matches every word, best starts first", () => {
    expect(matchCommands(all, "").map((c) => c.id)).toHaveLength(4);
    expect(matchCommands(all, "pa").map((c) => c.id)).toEqual(["Pause / Unpause account"]);
    expect(matchCommands(all, "go app").map((c) => c.id)).toEqual(["Go to Approvals"]);
    expect(matchCommands(all, "zzz")).toEqual([]);
  });
});

describe("deployment file", () => {
  it("is used only when complete", () => {
    expect(parseDeployment(JSON.stringify({ ...D, extra: 1 }))).toEqual(D);
    expect(parseDeployment(JSON.stringify({ ...D, marketplace: undefined })).marketplace).toBeNull();
    expect(() => parseDeployment(JSON.stringify({ ...D, marketplace: "0x12" }))).toThrow("marketplace");
    expect(() => parseDeployment(JSON.stringify({ ...D, factory: "0x12" }))).toThrow("factory");
    expect(() => parseDeployment(JSON.stringify({ ...D, chainId: undefined }))).toThrow("chainId");
    // the setting may hold the JSON itself instead of a path
    expect(loadDeployment(JSON.stringify(D))).toEqual(D);
    expect(() => loadDeployment('{"chainId":1}')).toThrow("token");
    expect(loadDeployment("/no/such/file.json")).toBeNull();
  });
});

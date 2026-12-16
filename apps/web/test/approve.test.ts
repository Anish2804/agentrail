import { approvalIntentHash, ownerApprovalChallenge } from "@agentrail/sdk";
import type { Address } from "viem";
import { describe, expect, it } from "vitest";
import { prepareApproval } from "../src/lib/approve";
import type { ApprovalRequestWire, PendingApproval } from "../src/lib/types";

const validator: Address = "0x3333333333333333333333333333333333333333";
const base = {
  id: "0123456789abcdef0123456789abcdef",
  account: "0x1111111111111111111111111111111111111111" as Address,
  signer: "0x2222222222222222222222222222222222222222" as Address,
  url: "http://127.0.0.1:18000/v1/chain/block",
  payTo: "0x00000000000000000000000000000000005e7A5a" as Address,
  asset: "0x036CbD53842c5426634e7929541eC2318f3dCF7e" as Address,
  network: "eip155:31337",
  amount: "1000",
  createdAt: 100,
  expiresAt: 160,
  approvalBy: "owner" as const,
};
const request: ApprovalRequestWire = { ...base, intentHash: approvalIntentHash(base) };
const item = (
  r: Partial<ApprovalRequestWire> = {},
  chain: Partial<PendingApproval["chain"]> = {},
): PendingApproval => ({
  request: { ...request, ...r },
  chain: {
    ownerValidator: validator,
    paused: false,
    asset: { symbol: "USDC", decimals: 6 },
    ...chain,
  },
});

describe("prepareApproval (what the page checks before the passkey signs)", () => {
  it("builds the owner approval challenge for a consistent request", () => {
    expect(prepareApproval(item(), 31337, 120)).toEqual({
      ok: true,
      challenge: ownerApprovalChallenge(validator, request.account, 31337, request.intentHash),
      ownerValidator: validator,
      chainId: 31337,
    });
  });

  const tampered: [string, Partial<ApprovalRequestWire>][] = [
    ["a different amount than the hash covers", { amount: "999999" }],
    ["a different payee", { payTo: "0x00000000000000000000000000000000DeaDBeef" }],
    ["a different URL", { url: "http://127.0.0.1:18000/v1/other" }],
    ["a different hash", { intentHash: `0x${"00".repeat(32)}` }],
  ];
  it.each(tampered)("refuses to sign when the page would show %s", (_n, r) => {
    expect(prepareApproval(item(r), 31337, 120)).toEqual({ ok: false, reason: "intent_mismatch" });
  });

  it("refuses another chain, a non-AgentRail account, a paused account and an expired request", () => {
    expect(prepareApproval(item(), 84532, 120)).toEqual({ ok: false, reason: "wrong_chain" });
    expect(prepareApproval(item({}, { ownerValidator: null }), 31337, 120)).toEqual({
      ok: false,
      reason: "not_an_agentrail_account",
    });
    expect(prepareApproval(item({}, { paused: true }), 31337, 120)).toEqual({
      ok: false,
      reason: "account_paused",
    });
    expect(prepareApproval(item(), 31337, 160)).toEqual({ ok: false, reason: "expired" });
  });
});

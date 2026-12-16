import { describe, expect, it } from "vitest";
import { chainIdOf, parseApprovalRequest, parseDecision, parsePendingList } from "../src/lib/wire";

export const request = {
  id: "0123456789abcdef0123456789abcdef",
  account: "0x1111111111111111111111111111111111111111",
  signer: "0x2222222222222222222222222222222222222222",
  url: "http://127.0.0.1:18000/v1/chain/block",
  payTo: "0x00000000000000000000000000000000005e7A5a",
  asset: "0x036CbD53842c5426634e7929541eC2318f3dCF7e",
  network: "eip155:84532",
  amount: "1000",
  createdAt: 1_800_000_000,
  expiresAt: 1_800_000_060,
  intentHash: `0x${"ab".repeat(32)}`,
  approvalBy: "owner",
};

describe("API responses", () => {
  it("parses the pending list", () => {
    expect(parsePendingList({ pending: [request] })).toEqual([request]);
    expect(parseApprovalRequest({ ...request, approvalBy: undefined }).approvalBy).toBe("operator");
  });

  it.each([
    ["id", { id: "../../etc" }],
    ["amount", { amount: "-1" }],
    ["amount", { amount: "1.5" }],
    ["intentHash", { intentHash: "0x12" }],
    ["payTo", { payTo: "not-an-address" }],
    ["approvalBy", { approvalBy: "anyone" }],
    ["expiresAt", { expiresAt: "soon" }],
  ])("refuses a malformed %s", (_k, override) => {
    expect(() => parseApprovalRequest({ ...request, ...override })).toThrow();
  });

  it("refuses a response without a list", () => {
    expect(() => parsePendingList({ pending: "x" })).toThrow();
    expect(() => parsePendingList(null)).toThrow();
  });
});

describe("decisions from the page", () => {
  const intentHash = request.intentHash;
  const signature = `0x${"aa".repeat(20)}${"bb".repeat(300)}`;

  it("accepts a signed approval and an unsigned denial", () => {
    expect(parseDecision({ approved: true, intentHash, signature })).toEqual({
      approved: true,
      intentHash,
      signature,
    });
    expect(parseDecision({ approved: false, intentHash })).toEqual({ approved: false, intentHash });
    // a signature sent with a denial is dropped, not forwarded
    expect(parseDecision({ approved: false, intentHash, signature })).toEqual({
      approved: false,
      intentHash,
    });
  });

  it("never forwards an approval without the owner's signature", () => {
    expect(() => parseDecision({ approved: true, intentHash })).toThrow("owner_signature_required");
  });

  it.each([
    { approved: "yes", intentHash },
    { approved: true, intentHash: "0xAB" },
    { approved: true, intentHash, signature: "0xzz" },
    { approved: true, intentHash, signature: 42 },
    [],
  ])("refuses %j", (body) => {
    expect(() => parseDecision(body)).toThrow();
  });
});

describe("chainIdOf", () => {
  it("reads eip155 networks only", () => {
    expect(chainIdOf("eip155:84532")).toBe(84532);
    expect(chainIdOf("eip155:31337")).toBe(31337);
    expect(chainIdOf("solana:mainnet")).toBeNull();
    expect(chainIdOf("eip155:")).toBeNull();
    expect(chainIdOf("eip155:1x")).toBeNull();
  });
});

import { decodeAbiParameters, slice, type Address, type Hex } from "viem";
import { describe, expect, it } from "vitest";
import {
  approvalDigest,
  ownerApprovalChallenge,
  ownerApprovalSignature,
  passkeyReplaySafeHash,
} from "../src/index.js";
import v from "../../contracts/test/vectors/approval_vectors.json" with { type: "json" };

const account = v.account as Address;
const validator = v.ownerValidator as Address;
const intentHash = v.intentHash as Hex;

describe("owner-signed approvals (ADR-042), against ApprovalVectors.t.sol", () => {
  it("computes the approval digest the account was asked about", () => {
    expect(approvalDigest(intentHash, v.chainId, account)).toBe(v.approvalDigest);
  });

  it("computes the validator's replay-safe hash, the passkey's challenge", () => {
    expect(passkeyReplaySafeHash(validator, account, v.chainId, v.approvalDigest as Hex)).toBe(
      v.replaySafeHash,
    );
    expect(ownerApprovalChallenge(validator, account, v.chainId, intentHash)).toBe(v.replaySafeHash);
  });

  it("encodes an assertion exactly as the signature the account accepted", () => {
    const [r, s, , , authenticatorData, clientDataJSON] = decodeAbiParameters(
      [
        { type: "uint256" },
        { type: "uint256" },
        { type: "uint256" },
        { type: "uint256" },
        { type: "bytes" },
        { type: "string" },
      ],
      slice(v.signature as Hex, 20),
    );
    const sig = ownerApprovalSignature(validator, { r, s, authenticatorData, clientDataJSON });
    expect(sig.toLowerCase()).toBe(v.signature.toLowerCase());
  });

  it("binds the payment, the chain and the account", () => {
    const other: Hex = `0x${"11".repeat(32)}`;
    const d = approvalDigest(intentHash, v.chainId, account);
    expect(approvalDigest(other, v.chainId, account)).not.toBe(d);
    expect(approvalDigest(intentHash, 84532, account)).not.toBe(d);
    expect(approvalDigest(intentHash, v.chainId, validator)).not.toBe(d);
  });
});

import intents from "../../contracts/test/vectors/approval_intent_vectors.json" with { type: "json" };
import { approvalIntentHash } from "../src/index.js";

describe("approvalIntentHash (ADR-043), against agentrail_api.approvals.intent_hash", () => {
  it.each(intents.cases)("$name", (c) => {
    expect(approvalIntentHash(c.fields)).toBe(c.intentHash);
  });

  it("changes with every field the owner is shown", () => {
    const base = intents.cases[0]?.fields;
    if (base === undefined) throw new Error("no vectors");
    const h = approvalIntentHash(base);
    for (const k of Object.keys(base) as (keyof typeof base)[]) {
      const changed = { ...base, [k]: k === "amount" ? "1001" : `${base[k]}x` };
      expect(approvalIntentHash(changed), k).not.toBe(h);
    }
  });
});

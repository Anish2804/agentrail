import { describe, expect, it } from "vitest";
import { decodeAbiParameters, hashTypedData, slice, stringToBytes, type Hex } from "viem";
import { privateKeyToAccount } from "viem/accounts";
import {
  base64Url,
  base64UrlChallenge,
  decodePaymasterData,
  dummySessionSignature,
  encodeBatch,
  encodeExecute,
  encodePasskeySignature,
  encodePaymasterData,
  encodeSessionCallData,
  encodeSingle,
  EXECUTE_USER_OP_SELECTOR,
  maxCostOf,
  MODE_BATCH,
  MODE_SINGLE,
  P256_N,
  PaymasterMode,
  signSessionUserOp,
  sponsorshipTypedData,
  tokenCost,
  userOpHash,
  type UserOp,
} from "../src/index.js";
import vectors from "../../contracts/test/vectors/sdk_hashes.json" with { type: "json" };

const A = "0x00000000000000000000000000000000000000a1" as const;
const B = "0x00000000000000000000000000000000000000b2" as const;

export const vectorOp: UserOp = {
  sender: "0x1111111111111111111111111111111111111111",
  nonce: 7n,
  factory: "0x2222222222222222222222222222222222222222",
  factoryData: "0xdeadbeef",
  callData: "0xcafebabe",
  callGasLimit: 300_000n,
  verificationGasLimit: 400_000n,
  preVerificationGas: 60_000n,
  maxFeePerGas: 3_000_000_000n,
  maxPriorityFeePerGas: 1_000_000_000n,
  paymaster: "0x3333333333333333333333333333333333333333",
  paymasterVerificationGasLimit: 150_000n,
  paymasterPostOpGasLimit: 80_000n,
  paymasterData: "0x",
  signature: "0x",
};

describe("ERC-7579 encoding", () => {
  it("single = target || value || data", () => {
    expect(encodeSingle({ to: A, value: 5n, data: "0xabcd" })).toBe(`0x${A.slice(2)}${"0".repeat(63)}5abcd`);
  });

  it("execute picks single for one call and batch for several", () => {
    const one = encodeExecute([{ to: A }]);
    const two = encodeExecute([{ to: A }, { to: B, data: "0x01" }]);
    const [m1] = decodeAbiParameters([{ type: "bytes32" }, { type: "bytes" }], slice(one, 4));
    const [m2, data2] = decodeAbiParameters([{ type: "bytes32" }, { type: "bytes" }], slice(two, 4));
    expect(m1).toBe(MODE_SINGLE);
    expect(m2).toBe(MODE_BATCH);
    expect(data2).toBe(encodeBatch([{ to: A }, { to: B, data: "0x01" }]));
    expect(() => encodeExecute([])).toThrow();
  });

  it("session callData is executeUserOp.selector || execute(...)", () => {
    const cd = encodeSessionCallData([{ to: A }]);
    expect(slice(cd, 0, 4)).toBe(EXECUTE_USER_OP_SELECTOR);
    expect(slice(cd, 4)).toBe(encodeExecute([{ to: A }]));
  });
});

describe("cross-checked hashes (packages/contracts/test/vectors/sdk_hashes.json, asserted by forge too)", () => {
  it("userOpHash matches EntryPoint v0.7", () => {
    const op = { ...vectorOp, paymasterData: vectors.paymasterData as Hex };
    expect(userOpHash(op, vectors.chainId, vectors.entryPoint as Hex)).toBe(vectors.userOpHash);
  });

  it("sponsorship digest matches AgentPaymaster.getHash", () => {
    const td = sponsorshipTypedData({
      op: vectorOp,
      paymaster: vectorOp.paymaster as Hex,
      chainId: vectors.chainId,
      sponsorship: {
        mode: PaymasterMode.Token,
        tokenPerNative: 3_000_000_000n,
        validAfter: 100,
        validUntil: 2_000_000_000,
      },
    });
    expect(hashTypedData(td)).toBe(vectors.sponsorshipDigest);
  });
});

describe("paymasterData", () => {
  const sig = `0x${"11".repeat(65)}` as const;

  it("round-trips both modes", () => {
    const s = { mode: PaymasterMode.Sponsored, tokenPerNative: 0n, validAfter: 5, validUntil: 9 } as const;
    expect(decodePaymasterData(encodePaymasterData(s, sig))).toEqual({ ...s, signature: sig });
    const t = {
      mode: PaymasterMode.Token,
      tokenPerNative: 3000n * 10n ** 6n,
      validAfter: 0,
      validUntil: 9,
    } as const;
    const enc = encodePaymasterData(t, sig);
    expect((enc.length - 2) / 2).toBe(110);
    expect(decodePaymasterData(enc)).toEqual({ ...t, signature: sig });
  });

  it("rejects bad input", () => {
    expect(() =>
      encodePaymasterData({ mode: 0, tokenPerNative: 0n, validAfter: 0, validUntil: 1 }, "0x12"),
    ).toThrow();
    expect(() => decodePaymasterData(`0x02${"00".repeat(77)}`)).toThrow(/mode/);
    expect(() => decodePaymasterData(`0x00${"00".repeat(70)}`)).toThrow(/78/);
  });

  it("tokenCost rounds up like the contract", () => {
    expect(tokenCost(10n ** 18n, 3000n * 10n ** 6n)).toBe(3000n * 10n ** 6n);
    expect(tokenCost(1n, 3000n * 10n ** 6n)).toBe(1n);
    expect(tokenCost(0n, 5n)).toBe(0n);
  });

  it("maxCost sums every gas limit", () => {
    expect(maxCostOf(vectorOp)).toBe((300_000n + 400_000n + 60_000n + 150_000n + 80_000n) * 3_000_000_000n);
  });
});

describe("session signature", () => {
  it("is validator || signer || EIP-191 signature over userOpHash", async () => {
    const key = privateKeyToAccount(`0x${"0a".repeat(32)}`);
    const sig = await signSessionUserOp({
      op: vectorOp,
      chainId: 84532,
      sessionValidator: A,
      sessionKey: key,
    });
    expect(slice(sig, 0, 20)).toBe(A);
    expect(slice(sig, 20, 40).toLowerCase()).toBe(key.address.toLowerCase());
    expect((sig.length - 2) / 2).toBe(105);
    const expected = await key.signMessage({ message: { raw: userOpHash(vectorOp, 84532) } });
    expect(slice(sig, 40)).toBe(expected);
    expect((dummySessionSignature(A, key.address).length - 2) / 2).toBe(105);
  });
});

describe("passkey", () => {
  const json = '{"type":"webauthn.get","challenge":"abc","origin":"https://x"}';

  it("finds challenge/type byte indices and normalises s", () => {
    const enc = encodePasskeySignature(A, {
      authenticatorData: "0x01",
      clientDataJSON: json,
      r: 1n,
      s: P256_N - 1n,
    });
    const [r, s, ci, ti, ad, cd] = decodeAbiParameters(
      [
        { type: "uint256" },
        { type: "uint256" },
        { type: "uint256" },
        { type: "uint256" },
        { type: "bytes" },
        { type: "string" },
      ],
      slice(enc, 20),
    );
    expect([r, s, ci, ti, ad, cd]).toEqual([1n, 1n, 23n, 1n, "0x01", json]);
  });

  it("rejects clientDataJSON without challenge", () => {
    expect(() =>
      encodePasskeySignature(A, { authenticatorData: "0x", clientDataJSON: "{}", r: 1n, s: 1n }),
    ).toThrow();
  });

  it("base64url matches RFC 4648 vectors", () => {
    const enc = (s: string) => base64Url(stringToBytes(s));
    expect(["", "f", "fo", "foo", "foob", "fooba", "foobar"].map(enc)).toEqual([
      "",
      "Zg",
      "Zm8",
      "Zm9v",
      "Zm9vYg",
      "Zm9vYmE",
      "Zm9vYmFy",
    ]);
    expect(base64UrlChallenge(`0x${"fb".repeat(32)}`)).toBe("-_v7".repeat(10) + "-_s");
  });
});

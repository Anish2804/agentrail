import { describe, expect, it } from "vitest";
import { toHex, type Address, type Hex } from "viem";
import { privateKeyToAccount } from "viem/accounts";
import {
  createX402Fetch,
  decodeX402Header,
  encodeX402Header,
  paymentResponse,
  sessionReplaySafeHash,
  signX402Authorization,
  transferWithAuthorizationDigest,
  x402Nonce,
  x402SessionId,
  X402Error,
  type PaymentPayload,
  type PaymentRequired,
  type X402ChainReader,
} from "../src/index.js";
import v from "../../contracts/test/vectors/x402_vectors.json" with { type: "json" };

const key = privateKeyToAccount(toHex(BigInt(v.signerKey), { size: 32 }));
const account = v.account as Address;
const validator = v.validator as Address;
const auth = {
  from: account,
  to: v.to as Address,
  value: BigInt(v.value),
  validAfter: BigInt(v.validAfter),
  validBefore: BigInt(v.validBefore),
  nonce: v.nonce as Hex,
};

describe("x402 vectors (X402Vectors.t.sol)", () => {
  it("matches the validator's session id, slot nonce, digests and signature", async () => {
    expect(key.address).toBe(v.signer);
    const sid = x402SessionId(key.address, BigInt(v.sessionNonce));
    expect(sid).toBe(v.sessionId);
    expect(x402Nonce(account, sid, BigInt(v.day), BigInt(v.slot))).toBe(v.nonce);
    const digest = transferWithAuthorizationDigest(v.tokenDomainSeparator as Hex, auth);
    expect(digest).toBe(v.transferDigest);
    expect(sessionReplaySafeHash(v.chainId, validator, account, digest)).toBe(v.replaySafeHash);
    const sig = await signX402Authorization({
      chainId: v.chainId,
      validator,
      sessionKey: key,
      authorization: auth,
      slot: BigInt(v.slot),
      tokenDomainSeparator: v.tokenDomainSeparator as Hex,
    });
    expect(sig.toLowerCase()).toBe(v.signature.toLowerCase());
  });

  it("round-trips headers", () => {
    const obj = { a: "é", n: 1 };
    expect(decodeX402Header(encodeX402Header(obj))).toEqual(obj);
    expect(() => decodeX402Header("%%%")).toThrow(X402Error);
  });
});

const required: PaymentRequired = {
  x402Version: 2,
  resource: { url: "http://api.test/v1/x" },
  accepts: [
    {
      scheme: "exact",
      network: `eip155:${String(v.chainId)}`,
      amount: "1000",
      asset: v.token,
      payTo: v.to,
      maxTimeoutSeconds: 60,
      extra: { name: "USDC", version: "2" },
    },
  ],
};

function fakeChain(used: Set<string>): X402ChainReader {
  const sid = x402SessionId(key.address, BigInt(v.sessionNonce));
  return {
    now: () => Promise.resolve(BigInt(v.validAfter) + 60n),
    x402Nonce: (acct, _signer, day, slot) => Promise.resolve(x402Nonce(acct, sid, day, slot)),
    domainSeparator: () => Promise.resolve(v.tokenDomainSeparator as Hex),
    nonceUsed: (_t, _a, nonce) => Promise.resolve(used.has(nonce)),
  };
}

function server(settle: (p: PaymentPayload) => { ok: boolean; reason?: string }) {
  const seen: PaymentPayload[] = [];
  const f = (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    const req = new Request(input, init);
    const sig = req.headers.get("PAYMENT-SIGNATURE");
    if (sig === null) {
      return Promise.resolve(
        new Response("{}", { status: 402, headers: { "PAYMENT-REQUIRED": encodeX402Header(required) } }),
      );
    }
    const p = decodeX402Header(sig) as PaymentPayload;
    seen.push(p);
    const r = settle(p);
    const body = {
      success: r.ok,
      errorReason: r.reason,
      transaction: r.ok ? "0xabc" : "",
      network: "eip155:31337",
    };
    return Promise.resolve(
      new Response(r.ok ? '{"ok":true}' : "{}", {
        status: r.ok ? 200 : 402,
        headers: { "PAYMENT-RESPONSE": encodeX402Header(body) },
      }),
    );
  };
  return { f, seen };
}

const opts = (f: typeof fetch, used = new Set<string>(), maxAmount = 10_000n) => ({
  account,
  validator,
  sessionKey: key,
  chainId: v.chainId,
  assets: [v.token as Address],
  maxAmount,
  maxSlots: 3,
  chain: fakeChain(used),
  fetch: f,
});

describe("createX402Fetch", () => {
  it("answers a 402 with a session payment and returns the paid response", async () => {
    const s = server(() => ({ ok: true }));
    const res = await createX402Fetch(opts(s.f))("http://api.test/v1/x");
    expect(res.status).toBe(200);
    expect(paymentResponse(res)?.transaction).toBe("0xabc");
    const p = s.seen[0];
    expect(p?.accepted.amount).toBe("1000");
    expect(p?.payload.authorization.from).toBe(account);
    expect(p?.payload.authorization.value).toBe("1000");
    expect(p?.payload.signature.length).toBe(2 + 2 * (20 + 20 + 65 + 192 + 32));
  });

  it("uses a new slot per payment, skips slots used on-chain, releases refused ones", async () => {
    const sid = x402SessionId(key.address, BigInt(v.sessionNonce));
    const day = (BigInt(v.validAfter) + 60n) / 86_400n;
    const used = new Set([x402Nonce(account, sid, day, 0n)]);
    let refuse = true;
    const s = server(() =>
      refuse ? { ok: false, reason: "invalid_exact_evm_payload_signature" } : { ok: true },
    );
    const pay = createX402Fetch(opts(s.f, used));
    expect((await pay("http://api.test/v1/x")).status).toBe(402); // slot 1 refused -> released
    refuse = false;
    await pay("http://api.test/v1/x"); // slot 1 again
    await pay("http://api.test/v1/x"); // slot 2
    const nonces = s.seen.map((p) => p.payload.authorization.nonce);
    expect(nonces).toEqual([1n, 1n, 2n].map((i) => x402Nonce(account, sid, day, i)));
    await expect(pay("http://api.test/v1/x")).rejects.toThrow(/no free x402 slot/);
  });

  it("refuses prices above maxAmount and unknown assets without signing", async () => {
    const s = server(() => ({ ok: true }));
    await expect(createX402Fetch(opts(s.f, new Set(), 999n))("http://api.test/v1/x")).rejects.toThrow(
      /exceeds maxAmount/,
    );
    const other = { ...opts(s.f), assets: ["0x0000000000000000000000000000000000000001" as Address] };
    await expect(createX402Fetch(other)("http://api.test/v1/x")).rejects.toThrow(/no acceptable requirement/);
    expect(s.seen).toHaveLength(0);
  });

  it("passes non-402 responses through", async () => {
    const f = (() => Promise.resolve(new Response("hi", { status: 200 }))) as typeof fetch;
    expect(await (await createX402Fetch(opts(f))("http://api.test/free")).text()).toBe("hi");
  });
});

/**
 * x402 v2 client (`exact` scheme, `eip3009` transfer method) for AgentRail smart accounts.
 *
 * The agent pays from its smart account with a session key: the ERC-3009 authorization is validated by the token
 * through ERC-1271, and the session signature is
 * `validator(20) || signer(20) || ECDSA(replaySafeHash)(65) || abi.encode(authorization)(192) || abi.encode(slot)(32)`
 * (ADR-009, ADR-036). The ERC-3009 nonce must be the session's slot nonce for the chain's current UTC day:
 * `x402Nonce(account, signer, day, slot)`, slot < maxTxPerDay, value <= x402PerPaymentCap.
 *
 * `createX402Fetch` wraps `fetch`: a 402 with a PAYMENT-REQUIRED header is answered once with a PAYMENT-SIGNATURE,
 * but only if the price is within `maxAmount` and the requirement matches the configured network and asset.
 */
import {
  concat,
  encodeAbiParameters,
  keccak256,
  toHex,
  stringToHex,
  type Address,
  type Hex,
  type LocalAccount,
  type PublicClient,
} from "viem";
import { mockUSDCAbi, sessionKeyValidatorAbi } from "./generated/abis.js";

export const PAYMENT_REQUIRED_HEADER = "PAYMENT-REQUIRED";
export const PAYMENT_SIGNATURE_HEADER = "PAYMENT-SIGNATURE";
export const PAYMENT_RESPONSE_HEADER = "PAYMENT-RESPONSE";
export const SECONDS_PER_DAY = 86_400n;
export const X402_NONCE_TAG = keccak256(stringToHex("agentrail.x402.nonce.v1"));

const TRANSFER_WITH_AUTHORIZATION_TYPEHASH = keccak256(
  stringToHex(
    "TransferWithAuthorization(address from,address to,uint256 value,uint256 validAfter,uint256 validBefore,bytes32 nonce)",
  ),
);
const VALIDATOR_DOMAIN_TYPEHASH = keccak256(
  stringToHex(
    "EIP712Domain(string name,string version,uint256 chainId,address verifyingContract,bytes32 salt)",
  ),
);
const MESSAGE_TYPEHASH = keccak256(stringToHex("AgentRailMessage(bytes32 hash)"));

// ------------------------------------------------------------------ wire types (x402 v2)

export interface ResourceInfo {
  readonly url: string;
  readonly description?: string;
  readonly mimeType?: string;
  readonly serviceName?: string;
}

export interface PaymentRequirements {
  readonly scheme: string;
  readonly network: string;
  readonly amount: string;
  readonly asset: string;
  readonly payTo: string;
  readonly maxTimeoutSeconds: number;
  readonly extra?: Readonly<Record<string, unknown>>;
}

export interface PaymentRequired {
  readonly x402Version: number;
  readonly error?: string;
  readonly resource: ResourceInfo;
  readonly accepts: readonly PaymentRequirements[];
}

export interface Eip3009Authorization {
  readonly from: Address;
  readonly to: Address;
  readonly value: bigint;
  readonly validAfter: bigint;
  readonly validBefore: bigint;
  readonly nonce: Hex;
}

export interface PaymentPayload {
  readonly x402Version: 2;
  readonly resource?: ResourceInfo;
  readonly accepted: PaymentRequirements;
  readonly payload: {
    readonly signature: Hex;
    readonly authorization: Readonly<Record<keyof Eip3009Authorization, string>>;
  };
}

export interface SettleResponse {
  readonly success: boolean;
  readonly errorReason?: string;
  readonly payer?: string;
  readonly transaction: string;
  readonly network: string;
  readonly amount?: string;
}

export class X402Error extends Error {
  override readonly name = "X402Error";
}

// ------------------------------------------------------------------ header codec (base64 of UTF-8 JSON)

export function encodeX402Header(value: unknown): string {
  const bytes = new TextEncoder().encode(JSON.stringify(value));
  let bin = "";
  for (const b of bytes) bin += String.fromCharCode(b);
  return btoa(bin);
}

export function decodeX402Header(header: string): unknown {
  let bin: string;
  try {
    bin = atob(header.trim());
  } catch {
    throw new X402Error("x402 header is not base64");
  }
  const bytes = Uint8Array.from(bin, (c) => c.charCodeAt(0));
  return JSON.parse(new TextDecoder().decode(bytes)) as unknown;
}

/** The PAYMENT-RESPONSE of a paid response, if any. */
export function paymentResponse(res: Response): SettleResponse | undefined {
  const h = res.headers.get(PAYMENT_RESPONSE_HEADER);
  return h === null ? undefined : (decodeX402Header(h) as SettleResponse);
}

// ------------------------------------------------------------------ hashes (mirror SessionKeyValidator / ERC-3009)

/** SessionKeyValidator `_sessionId`: keccak256(abi.encode(signer, uint64 sessionNonce)). */
export function x402SessionId(signer: Address, sessionNonce: bigint): Hex {
  return keccak256(encodeAbiParameters([{ type: "address" }, { type: "uint64" }], [signer, sessionNonce]));
}

/** SessionKeyValidator `x402Nonce`: ERC-3009 nonce of the `slot`-th 1271 payment on UTC `day` (ADR-036). */
export function x402Nonce(account: Address, sessionId: Hex, day: bigint, slot: bigint): Hex {
  return keccak256(
    encodeAbiParameters(
      [
        { type: "bytes32" },
        { type: "address" },
        { type: "bytes32" },
        { type: "uint256" },
        { type: "uint256" },
      ],
      [X402_NONCE_TAG, account, sessionId, day, slot],
    ),
  );
}

/** EIP-712 digest of an ERC-3009 TransferWithAuthorization under the token's domain separator. */
export function transferWithAuthorizationDigest(domainSeparator: Hex, a: Eip3009Authorization): Hex {
  const struct = keccak256(
    encodeAbiParameters(
      [
        { type: "bytes32" },
        { type: "address" },
        { type: "address" },
        { type: "uint256" },
        { type: "uint256" },
        { type: "uint256" },
        { type: "bytes32" },
      ],
      [TRANSFER_WITH_AUTHORIZATION_TYPEHASH, a.from, a.to, a.value, a.validAfter, a.validBefore, a.nonce],
    ),
  );
  return keccak256(concat(["0x1901", domainSeparator, struct]));
}

/** SessionKeyValidator `replaySafeHash(account, digest)`: binds chain, validator and account. */
export function sessionReplaySafeHash(
  chainId: number,
  validator: Address,
  account: Address,
  digest: Hex,
): Hex {
  const domain = keccak256(
    encodeAbiParameters(
      [
        { type: "bytes32" },
        { type: "bytes32" },
        { type: "bytes32" },
        { type: "uint256" },
        { type: "address" },
        { type: "bytes32" },
      ],
      [
        VALIDATOR_DOMAIN_TYPEHASH,
        keccak256(stringToHex("AgentRail SessionKeyValidator")),
        keccak256(stringToHex("1")),
        BigInt(chainId),
        validator,
        toHex(BigInt(account), { size: 32 }),
      ],
    ),
  );
  const struct = keccak256(
    encodeAbiParameters([{ type: "bytes32" }, { type: "bytes32" }], [MESSAGE_TYPEHASH, digest]),
  );
  return keccak256(concat(["0x1901", domain, struct]));
}

/** ERC-1271 session signature for `transferWithAuthorization(..., bytes signature)` from an AgentRail account. */
export async function signX402Authorization(args: {
  readonly chainId: number;
  readonly validator: Address;
  readonly sessionKey: LocalAccount;
  readonly authorization: Eip3009Authorization;
  readonly slot: bigint;
  readonly tokenDomainSeparator: Hex;
}): Promise<Hex> {
  const { sessionKey, authorization: a } = args;
  if (sessionKey.sign === undefined) throw new X402Error("session key account cannot sign raw hashes");
  const safe = sessionReplaySafeHash(
    args.chainId,
    args.validator,
    a.from,
    transferWithAuthorizationDigest(args.tokenDomainSeparator, a),
  );
  const ecdsa = await sessionKey.sign({ hash: safe });
  const preimage = encodeAbiParameters(
    [
      { type: "address" },
      { type: "address" },
      { type: "uint256" },
      { type: "uint256" },
      { type: "uint256" },
      { type: "bytes32" },
    ],
    [a.from, a.to, a.value, a.validAfter, a.validBefore, a.nonce],
  );
  return concat([
    args.validator,
    sessionKey.address,
    ecdsa,
    preimage,
    encodeAbiParameters([{ type: "uint256" }], [args.slot]),
  ]);
}

// ------------------------------------------------------------------ chain reads

/** What the client reads from the chain. `chainReader` implements it with a viem PublicClient. */
export interface X402ChainReader {
  /** Latest block timestamp (the chain's clock decides the UTC day and the validity window). */
  now(): Promise<bigint>;
  x402Nonce(account: Address, signer: Address, day: bigint, slot: bigint): Promise<Hex>;
  domainSeparator(token: Address): Promise<Hex>;
  nonceUsed(token: Address, authorizer: Address, nonce: Hex): Promise<boolean>;
}

export function chainReader(client: PublicClient, validator: Address): X402ChainReader {
  return {
    now: async () => (await client.getBlock({ blockTag: "latest" })).timestamp,
    x402Nonce: (account, signer, day, slot) =>
      client.readContract({
        address: validator,
        abi: sessionKeyValidatorAbi,
        functionName: "x402Nonce",
        args: [account, signer, day, slot],
      }),
    domainSeparator: (token) =>
      client.readContract({ address: token, abi: mockUSDCAbi, functionName: "DOMAIN_SEPARATOR" }),
    nonceUsed: (token, authorizer, nonce) =>
      client.readContract({
        address: token,
        abi: mockUSDCAbi,
        functionName: "authorizationState",
        args: [authorizer, nonce],
      }),
  };
}

// ------------------------------------------------------------------ fetch wrapper

export interface X402FetchOptions {
  /** The paying AgentRail smart account. */
  readonly account: Address;
  /** SessionKeyValidator installed on the account. */
  readonly validator: Address;
  /** The agent's session key (scoped by the on-chain session; never the owner key). */
  readonly sessionKey: LocalAccount;
  readonly chainId: number;
  /** Assets the client will pay with (checksummed or not). */
  readonly assets: readonly Address[];
  /** Largest single payment the client accepts, in asset base units. */
  readonly maxAmount: bigint;
  /** The session's maxTxPerDay: slots are tried from 0 up to this bound. */
  readonly maxSlots: number;
  readonly chain: X402ChainReader;
  readonly fetch?: typeof fetch;
}

function pick(required: PaymentRequired, o: X402FetchOptions): PaymentRequirements {
  const network = `eip155:${String(o.chainId)}`;
  const assets = new Set(o.assets.map((a) => a.toLowerCase()));
  const req = required.accepts.find(
    (r) =>
      r.scheme === "exact" &&
      r.network === network &&
      assets.has(r.asset.toLowerCase()) &&
      (r.extra?.assetTransferMethod ?? "eip3009") === "eip3009",
  );
  if (req === undefined)
    throw new X402Error(`no acceptable requirement (want exact / ${network} / known asset)`);
  if (!/^(0|[1-9][0-9]{0,77})$/.test(req.amount)) throw new X402Error("requirement amount is not a uint");
  if (BigInt(req.amount) > o.maxAmount) {
    throw new X402Error(`price ${req.amount} exceeds maxAmount ${o.maxAmount.toString()}`);
  }
  return req;
}

/**
 * `fetch` that pays x402 `exact` challenges from an AgentRail account. One payment attempt per call; the request body
 * must be replayable (string, bytes, FormData, URLSearchParams), not a one-shot stream.
 */
export function createX402Fetch(o: X402FetchOptions): typeof fetch {
  const base = o.fetch ?? globalThis.fetch.bind(globalThis);
  const reserved = new Set<string>(); // day:slot signed by this client (unused nonces are released on failure)

  async function freeSlot(asset: Address, day: bigint): Promise<{ slot: bigint; nonce: Hex }> {
    for (let i = 0; i < o.maxSlots; i++) {
      const key = `${day.toString()}:${String(i)}`;
      if (reserved.has(key)) continue;
      reserved.add(key);
      const nonce = await o.chain.x402Nonce(o.account, o.sessionKey.address, day, BigInt(i));
      if (!(await o.chain.nonceUsed(asset, o.account, nonce))) return { slot: BigInt(i), nonce };
    }
    throw new X402Error("no free x402 slot left today (session maxTxPerDay reached)");
  }

  async function pay(required: PaymentRequired): Promise<{ header: string; release: () => void }> {
    const req = pick(required, o);
    const asset = req.asset as Address;
    const now = await o.chain.now();
    const day = now / SECONDS_PER_DAY;
    const { slot, nonce } = await freeSlot(asset, day);
    const authorization: Eip3009Authorization = {
      from: o.account,
      to: req.payTo as Address,
      value: BigInt(req.amount),
      validAfter: now - 60n,
      validBefore: now + BigInt(req.maxTimeoutSeconds),
      nonce,
    };
    const signature = await signX402Authorization({
      chainId: o.chainId,
      validator: o.validator,
      sessionKey: o.sessionKey,
      authorization,
      slot,
      tokenDomainSeparator: await o.chain.domainSeparator(asset),
    });
    const payload: PaymentPayload = {
      x402Version: 2,
      resource: required.resource,
      accepted: req,
      payload: {
        signature,
        authorization: {
          from: authorization.from,
          to: authorization.to,
          value: authorization.value.toString(),
          validAfter: authorization.validAfter.toString(),
          validBefore: authorization.validBefore.toString(),
          nonce,
        },
      },
    };
    const key = `${day.toString()}:${slot.toString()}`;
    return { header: encodeX402Header(payload), release: () => reserved.delete(key) };
  }

  return async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    const request = new Request(input, init);
    const first = await base(request.clone());
    const challenge = first.status === 402 ? first.headers.get(PAYMENT_REQUIRED_HEADER) : null;
    if (challenge === null) return first;
    const { header, release } = await pay(decodeX402Header(challenge) as PaymentRequired);
    const headers = new Headers(request.headers);
    headers.set(PAYMENT_SIGNATURE_HEADER, header);
    const paid = await base(new Request(request, { headers }));
    const settled = paymentResponse(paid);
    // Refused before or at settlement: the nonce is unused, so the slot can be signed again. A pending settlement
    // may still land, so its slot stays reserved.
    if (paid.status === 402 && settled?.success !== true && settled?.errorReason !== "settlement_pending")
      release();
    return paid;
  };
}

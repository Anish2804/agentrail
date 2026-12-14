import {
  concat,
  hexToBigInt,
  keccak256,
  numberToHex,
  pad,
  size,
  slice,
  type Address,
  type Hex,
  type TypedDataDefinition,
} from "viem";
import { accountGasLimitsOf, gasFeesOf, initCodeOf, type UserOp } from "./userop.js";

/** AgentPaymaster modes (first byte of paymasterData). */
export const PaymasterMode = { Sponsored: 0, Token: 1 } as const;
export type PaymasterMode = (typeof PaymasterMode)[keyof typeof PaymasterMode];

/** EIP-712 types of AgentPaymaster.SPONSORSHIP_TYPEHASH (domain "AgentRail Paymaster" / "1"). */
export const sponsorshipTypes = {
  Sponsorship: [
    { name: "sender", type: "address" },
    { name: "nonce", type: "uint256" },
    { name: "initCodeHash", type: "bytes32" },
    { name: "callDataHash", type: "bytes32" },
    { name: "accountGasLimits", type: "bytes32" },
    { name: "preVerificationGas", type: "uint256" },
    { name: "gasFees", type: "bytes32" },
    { name: "paymasterVerificationGasLimit", type: "uint256" },
    { name: "paymasterPostOpGasLimit", type: "uint256" },
    { name: "mode", type: "uint8" },
    { name: "tokenPerNative", type: "uint256" },
    { name: "validAfter", type: "uint48" },
    { name: "validUntil", type: "uint48" },
  ],
} as const;

export interface Sponsorship {
  readonly mode: PaymasterMode;
  /** Token base units per 1e18 wei (TOKEN mode); 0 for SPONSORED. */
  readonly tokenPerNative: bigint;
  readonly validAfter: number;
  readonly validUntil: number;
}

/** What the sponsor signer signs. `op` must already carry the paymaster gas limits it will be submitted with. */
export function sponsorshipTypedData(params: {
  readonly op: UserOp;
  readonly paymaster: Address;
  readonly chainId: number;
  readonly sponsorship: Sponsorship;
}): TypedDataDefinition<typeof sponsorshipTypes, "Sponsorship"> {
  const { op, sponsorship: s } = params;
  return {
    domain: {
      name: "AgentRail Paymaster",
      version: "1",
      chainId: params.chainId,
      verifyingContract: params.paymaster,
    },
    types: sponsorshipTypes,
    primaryType: "Sponsorship",
    message: {
      sender: op.sender,
      nonce: op.nonce,
      initCodeHash: keccak256(initCodeOf(op)),
      callDataHash: keccak256(op.callData),
      accountGasLimits: accountGasLimitsOf(op),
      preVerificationGas: op.preVerificationGas,
      gasFees: gasFeesOf(op),
      paymasterVerificationGasLimit: op.paymasterVerificationGasLimit ?? 0n,
      paymasterPostOpGasLimit: op.paymasterPostOpGasLimit ?? 0n,
      mode: s.mode,
      tokenPerNative: s.tokenPerNative,
      validAfter: s.validAfter,
      validUntil: s.validUntil,
    },
  };
}

/** paymasterData (after the 52-byte static fields): mode | validUntil | validAfter | [tokenPerNative] | signature. */
export function encodePaymasterData(s: Sponsorship, signature: Hex): Hex {
  if (size(signature) !== 65) throw new Error("sponsor signature must be 65 bytes");
  const head = concat([
    numberToHex(s.mode, { size: 1 }),
    numberToHex(s.validUntil, { size: 6 }),
    numberToHex(s.validAfter, { size: 6 }),
  ]);
  return s.mode === PaymasterMode.Token
    ? concat([head, pad(numberToHex(s.tokenPerNative), { size: 32 }), signature])
    : concat([head, signature]);
}

export function decodePaymasterData(data: Hex): Sponsorship & { readonly signature: Hex } {
  const mode = Number(hexToBigInt(slice(data, 0, 1)));
  if (mode !== PaymasterMode.Sponsored && mode !== PaymasterMode.Token)
    throw new Error(`unknown mode ${mode}`);
  const expected = mode === PaymasterMode.Token ? 110 : 78;
  if (size(data) !== expected) throw new Error(`paymasterData must be ${expected} bytes`);
  const validUntil = Number(hexToBigInt(slice(data, 1, 7)));
  const validAfter = Number(hexToBigInt(slice(data, 7, 13)));
  const tokenPerNative = mode === PaymasterMode.Token ? hexToBigInt(slice(data, 13, 45)) : 0n;
  return { mode, validUntil, validAfter, tokenPerNative, signature: slice(data, expected - 65, expected) };
}

/** Well-formed placeholder signature for gas estimation (recovers to an unrelated address; validation returns SIG_FAILED). */
export const DUMMY_SPONSOR_SIGNATURE: Hex = `0x${"ff".repeat(32)}${"7f".repeat(32)}1c`;

/** ceil(nativeCost * tokenPerNative / 1e18), the contract's `tokenCost`. */
export function tokenCost(nativeCostWei: bigint, tokenPerNative: bigint): bigint {
  const p = nativeCostWei * tokenPerNative;
  return p / 10n ** 18n + (p % 10n ** 18n === 0n ? 0n : 1n);
}

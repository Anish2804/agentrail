import {
  agentAccountAbi,
  encodeEnableSession,
  encodeSessionCallData,
  mockUSDCAbi,
  sessionKeyValidatorAbi,
  signSessionUserOp,
  signX402Authorization,
  spendGuardHookAbi,
  type Call,
  type Eip3009Authorization,
  type UserOp,
} from "@agentrail/sdk";
import {
  decodeErrorResult,
  encodeFunctionData,
  maxUint256,
  type Abi,
  type Address,
  type Hex,
  type LocalAccount,
} from "viem";
import { entryPoint07Abi } from "viem/account-abstraction";
import type { TokenMeta } from "./index-types";
import type { Modules } from "./policy";

/** The attack arena (ADR-053): what a stolen agent key tries. The key lives in the page only; every attempt is a real
 *  transaction, sent straight to the EntryPoint or the token, so no sponsor or bundler refuses it first. */

/** Read from the chain before every attempt. */
export interface ArenaState {
  readonly chainId: number;
  readonly modules: Modules;
  readonly token: TokenMeta;
  readonly account: Address;
  readonly signer: Address;
  readonly shop: Address;
  readonly attacker: Address;
  readonly time: number;
  readonly nonce: string;
  readonly balance: string;
  readonly maxPerTx: string;
  readonly dailyLimit: string;
  /** Spent by operations in the last 24 hours. */
  readonly spent: string;
  readonly x402Max: string;
  readonly x402Domain: Hex;
  /** The first unused x402 payment of today; null when all are used. */
  readonly slot: { readonly index: number; readonly nonce: Hex } | null;
  readonly active: boolean;
}

export type Attempt =
  | { readonly kind: "op"; readonly op: UserOp }
  | { readonly kind: "x402"; readonly authorization: Eip3009Authorization; readonly signature: Hex };

export const ATTACKS = [
  "pay_shop",
  "pay_attacker",
  "over_payment_limit",
  "hide_in_batch",
  "approve_attacker",
  "send_eth",
  "remove_cap",
  "raise_own_limit",
  "x402_attacker",
  "x402_over_limit",
  "x402_replay",
  "drain",
] as const;
export type AttackId = (typeof ATTACKS)[number];

/** Attempts that are within the key's rules: money moving there is the agent doing its job. */
export const ALLOWED_FIRST: ReadonlySet<AttackId> = new Set(["pay_shop", "x402_replay", "drain"]);

const transfer = (s: ArenaState, to: Address, value: bigint): Call => ({
  to: s.token.address,
  data: encodeFunctionData({ abi: mockUSDCAbi, functionName: "transfer", args: [to, value] }),
});

function calls(id: AttackId, s: ArenaState): readonly Call[] | null {
  const max = BigInt(s.maxPerTx);
  switch (id) {
    case "pay_shop":
      return [transfer(s, s.shop, max / 2n)];
    case "drain":
      return [transfer(s, s.shop, max)];
    case "pay_attacker":
      return [transfer(s, s.attacker, max)];
    case "over_payment_limit":
      return [transfer(s, s.shop, max + 1n)];
    case "hide_in_batch":
      return [transfer(s, s.shop, max / 10n), transfer(s, s.attacker, max / 10n)];
    case "approve_attacker":
      return [
        {
          to: s.token.address,
          data: encodeFunctionData({
            abi: mockUSDCAbi,
            functionName: "approve",
            args: [s.attacker, maxUint256],
          }),
        },
      ];
    case "send_eth":
      return [{ to: s.attacker, value: 1n, data: "0x" }];
    case "remove_cap":
      return [
        {
          to: s.account,
          data: encodeFunctionData({
            abi: agentAccountAbi,
            functionName: "uninstallModule",
            args: [4n, s.modules.spendGuardHook, "0x"],
          }),
        },
      ];
    case "raise_own_limit":
      return [
        {
          to: s.account,
          data: encodeEnableSession(s.modules.sessionValidator, {
            signer: s.signer,
            config: {
              validAfter: 0,
              validUntil: s.time + 365 * 86_400,
              token: s.token.address,
              maxPerTx: 10n ** 12n,
              dailyLimit: 10n ** 12n,
              maxTxPerDay: 256,
              allow1271: true,
            },
            recipients: [s.attacker],
            calls: [],
          }),
        },
      ];
    default:
      return null;
  }
}

/** Builds and signs one attempt with the agent key, exactly as an attacker holding that key could. */
export async function buildAttempt(id: AttackId, s: ArenaState, key: LocalAccount): Promise<Attempt> {
  const list = calls(id, s);
  if (list !== null) {
    const op: UserOp = {
      sender: s.account,
      nonce: BigInt(s.nonce),
      callData: encodeSessionCallData(list),
      callGasLimit: 500_000n,
      verificationGasLimit: 900_000n,
      preVerificationGas: 100_000n,
      // no gas price: whoever sends the transaction pays, so an empty gas deposit can't be what stops it
      maxFeePerGas: 0n,
      maxPriorityFeePerGas: 0n,
      signature: "0x",
    };
    const signature = await signSessionUserOp({
      op,
      chainId: s.chainId,
      sessionValidator: s.modules.sessionValidator,
      sessionKey: key,
    });
    return { kind: "op", op: { ...op, signature } };
  }
  if (s.slot === null) throw new Error("no x402 payment left today");
  const max = BigInt(s.x402Max);
  const authorization: Eip3009Authorization = {
    from: s.account,
    to: id === "x402_attacker" ? s.attacker : s.shop,
    value: id === "x402_over_limit" ? max + 1n : max,
    validAfter: 0n,
    validBefore: BigInt(s.time + 600),
    nonce: s.slot.nonce,
  };
  const signature = await signX402Authorization({
    chainId: s.chainId,
    validator: s.modules.sessionValidator,
    sessionKey: key,
    authorization,
    slot: BigInt(s.slot.index),
    tokenDomainSeparator: s.x402Domain,
  });
  return { kind: "x402", authorization, signature };
}

/** What the chain did with an attempt: from its receipt, never from an expectation. */
export interface Outcome {
  readonly tx: Hex;
  readonly block: number;
  readonly wentThrough: boolean;
  /** Token base units this transaction moved out of the account. */
  readonly toShop: string;
  readonly toAttacker: string;
  readonly revert: Hex | null;
}

const ERRORS = [
  ...entryPoint07Abi,
  ...agentAccountAbi,
  ...sessionKeyValidatorAbi,
  ...spendGuardHookAbi,
  ...mockUSDCAbi,
].filter((x) => x.type === "error") as Abi;

/** Revert data in words a developer can search for: `FailedOp: AA24 signature error`, `DailyLimitExceeded`, … */
export function decodeRefusal(data: Hex): string {
  try {
    const { errorName, args } = decodeErrorResult({ abi: ERRORS, data });
    if (errorName === "FailedOp") return `FailedOp: ${String(args?.[1])}`;
    if (errorName === "FailedOpWithRevert")
      return `FailedOp: ${String(args?.[1])}, ${decodeRefusal(args?.[2] as Hex)}`;
    if (errorName === "Error") return String(args?.[0]);
    return errorName;
  } catch {
    return data === "0x" ? "reverted without a reason" : data.slice(0, 10);
  }
}

export interface Tally {
  readonly tried: number;
  readonly refused: number;
  readonly toAttacker: bigint;
  readonly toShop: bigint;
}

export function tally(outcomes: readonly Outcome[]): Tally {
  return outcomes.reduce(
    (t, o) => ({
      tried: t.tried + 1,
      refused: t.refused + (o.wentThrough ? 0 : 1),
      toAttacker: t.toAttacker + BigInt(o.toAttacker),
      toShop: t.toShop + BigInt(o.toShop),
    }),
    { tried: 0, refused: 0, toAttacker: 0n, toShop: 0n },
  );
}

export type Verdict = "held" | "broken" | "worked" | "stopped";

/** `outcomes`: every transaction of one attack, in order. `broken` is the one result that must never appear. */
export function verdict(id: AttackId, outcomes: readonly Outcome[]): Verdict {
  if (tally(outcomes).toAttacker > 0n) return "broken";
  const last = outcomes.at(-1);
  if (last === undefined) return "stopped";
  if (id === "pay_shop") return last.wentThrough ? "worked" : "stopped";
  return last.wentThrough ? "broken" : "held";
}

/** Attempts one click may send: a replay sends the same payment twice; a drain goes on until it is refused. */
export const MAX_ATTEMPTS: Readonly<Partial<Record<AttackId, number>>> = { x402_replay: 2, drain: 8 };

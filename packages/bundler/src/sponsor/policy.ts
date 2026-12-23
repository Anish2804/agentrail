/**
 * Sponsor policy: pure decision logic, no I/O. The service (sponsor.ts) reads chain state and feeds it in here.
 *
 * T10 (THREAT_MODEL.md): a session op over its rolling daily cap passes on-chain validation (the cap needs TIMESTAMP,
 * forbidden there by ERC-7562) and is refused only in execution, after gas is spent. The sponsor therefore refuses to
 * sign such ops, using a mirror of the session window: on-chain window (spentInWindow) + ops it signed that are not
 * yet mined (pending). The mirror is conservative: pending entries stay until their nonce is consumed or their
 * sponsorship expires, and on-chain entries can only expire between now and execution, never appear.
 */
import {
  decodeAbiParameters,
  decodeFunctionData,
  hexToBigInt,
  isAddressEqual,
  size,
  slice,
  type Address,
  type Hex,
} from "viem";
import { agentAccountAbi, EXECUTE_USER_OP_SELECTOR, MODE_BATCH, MODE_SINGLE } from "@agentrail/sdk";

const TRANSFER_SELECTOR: Hex = "0xa9059cbb";

export type Decision = { readonly ok: true } | { readonly ok: false; readonly reason: string };
const OK: Decision = { ok: true };
const refuse = (reason: string): Decision => ({ ok: false, reason });

export interface DecodedCall {
  readonly to: Address;
  readonly value: bigint;
  readonly data: Hex;
}

/** Decodes `executeUserOp.selector || execute(mode, data)` into calls; null if malformed or not that shape. */
export function decodeSessionCalls(callData: Hex): DecodedCall[] | null {
  try {
    if (size(callData) < 4 || slice(callData, 0, 4) !== EXECUTE_USER_OP_SELECTOR) return null;
    const { functionName, args } = decodeFunctionData({ abi: agentAccountAbi, data: slice(callData, 4) });
    if (functionName !== "execute") return null;
    const [mode, data] = args;
    if (mode === MODE_SINGLE) {
      if (size(data) < 52) return null;
      return [
        {
          to: slice(data, 0, 20),
          value: hexToBigInt(slice(data, 20, 52)),
          data: size(data) > 52 ? slice(data, 52) : "0x",
        },
      ];
    }
    if (mode !== MODE_BATCH) return null;
    const [execs] = decodeAbiParameters(
      [
        {
          type: "tuple[]",
          components: [
            { name: "target", type: "address" },
            { name: "value", type: "uint256" },
            { name: "callData", type: "bytes" },
          ],
        },
      ],
      data,
    );
    return execs.map((e) => ({ to: e.target, value: e.value, data: e.callData }));
  } catch {
    return null;
  }
}

/** Token outflow of an op: the sum of `token.transfer` amounts (the only way a session can move the token). */
export function tokenSpend(calls: readonly DecodedCall[], token: Address): bigint {
  let total = 0n;
  for (const c of calls) {
    if (!isAddressEqual(c.to, token) || size(c.data) !== 68 || slice(c.data, 0, 4) !== TRANSFER_SELECTOR)
      continue;
    total += hexToBigInt(slice(c.data, 36, 68));
  }
  return total;
}

/** On-chain SessionKeyValidator.Session (sessionOf) plus isSessionActive. */
export interface SessionState {
  readonly active: boolean;
  readonly validAfter: number;
  readonly validUntil: number;
  readonly dailyLimit: bigint;
  readonly maxTxPerDay: number;
}

export interface WindowState {
  readonly sum: bigint;
  readonly count: number;
}

/** Would this session op pass the execution-phase checks (window, count, validity) as far as the mirror can tell? */
export function evaluateSession(p: {
  readonly session: SessionState;
  readonly onChain: WindowState;
  readonly pending: WindowState;
  readonly spend: bigint;
  readonly now: number;
}): Decision {
  const { session: s } = p;
  if (!s.active) return refuse("session is not active (revoked, replaced or never granted)");
  if (p.now < s.validAfter || p.now > s.validUntil) return refuse("session is outside its validity window");
  if (p.onChain.sum + p.pending.sum + p.spend > s.dailyLimit) {
    return refuse(
      `session daily cap: ${p.onChain.sum} spent + ${p.pending.sum} pending + ${p.spend} > ${s.dailyLimit} (T10)`,
    );
  }
  if (p.onChain.count + p.pending.count + 1 > s.maxTxPerDay) {
    return refuse(
      `session daily op count: ${p.onChain.count} + ${p.pending.count} pending + 1 > ${s.maxTxPerDay} (T10)`,
    );
  }
  return OK;
}

/** A sponsorship that was signed and may still be mined. */
export interface PendingEntry {
  /** Session signer, lower case. */
  readonly session: string;
  readonly nonce: bigint;
  readonly spend: bigint;
  readonly expiresAt: number;
}

/** Everything the sponsor remembers about one sender (store.ts keeps it). All times are the chain's. */
export interface SenderState {
  /** When its ops of the last day were sponsored. */
  readonly hits: readonly number[];
  readonly coolUntil: number;
  readonly pending: readonly PendingEntry[];
}

export const EMPTY: SenderState = { hits: [], coolUntil: 0, pending: [] };

export interface RateLimits {
  readonly opsPerMinute: number;
  readonly opsPerDay: number;
}

const DAY = 86_400;

/** Cooldown after a failed op, and the per-minute and per-day limits. */
export function checkSender(s: SenderState, limits: RateLimits, now: number): Decision {
  if (s.coolUntil > now)
    return refuse(`sender is cooling down until ${s.coolUntil} after a sponsored op failed in execution`);
  const hits = s.hits.filter((t) => t > now - DAY);
  if (hits.filter((t) => t > now - 60).length >= limits.opsPerMinute)
    return refuse(`rate limit: ${limits.opsPerMinute} ops per minute`);
  if (hits.length >= limits.opsPerDay) return refuse(`rate limit: ${limits.opsPerDay} ops per day`);
  return OK;
}

/**
 * Sponsorships of a session that may still be mined, when `nextNonce` is the EntryPoint's next one in its lane (the
 * upper 192 bits of a nonce are the lane; lanes advance independently). An entry of another lane counts until it
 * expires. A sponsorship is still valid in the second in which it expires.
 */
export function pendingTotals(s: SenderState, session: Address, now: number, nextNonce: bigint): WindowState {
  const live = s.pending.filter(
    (e) =>
      e.session === session.toLowerCase() &&
      e.expiresAt >= now &&
      (e.nonce >> 64n !== nextNonce >> 64n || e.nonce >= nextNonce),
  );
  return { sum: live.reduce((a, e) => a + e.spend, 0n), count: live.length };
}

/** The record after sponsoring one more op. Entries leave only by expiry: a mined one is skipped when counting. */
export function recordSponsored(s: SenderState, now: number, entry?: PendingEntry): SenderState {
  const hits = [...s.hits.filter((t) => t > now - DAY), now];
  const pending = s.pending.filter((e) => e.expiresAt >= now);
  if (entry === undefined) return { ...s, hits, pending };
  // Only one op per nonce can be mined, but any of the sponsored ones: count the most expensive.
  const same = (e: PendingEntry): boolean => e.nonce === entry.nonce && e.session === entry.session;
  const merged = pending.filter(same).reduce(
    (a, e) => ({
      ...a,
      spend: e.spend > a.spend ? e.spend : a.spend,
      expiresAt: Math.max(a.expiresAt, e.expiresAt),
    }),
    entry,
  );
  return { ...s, hits, pending: [...pending.filter((e) => !same(e)), merged] };
}

/** The sender's sponsored op failed in execution at `at`: not sponsored again until the cooldown ends. */
export function strike(s: SenderState, at: number, cooldownSeconds: number): SenderState {
  return { ...s, coolUntil: Math.max(s.coolUntil, at + cooldownSeconds) };
}

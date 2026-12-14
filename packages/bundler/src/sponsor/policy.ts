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

interface PendingEntry {
  readonly nonce: bigint;
  readonly spend: bigint;
  readonly expiresAt: number;
}

/** Ops the sponsor signed for a session that may not be mined yet. Keyed by account + session signer. */
export class PendingLedger {
  readonly #entries = new Map<string, PendingEntry[]>();

  static key(account: Address, signer: Address): string {
    return `${account.toLowerCase()}:${signer.toLowerCase()}`;
  }

  /** Pending totals after dropping entries that expired or whose nonce the EntryPoint already consumed. */
  totals(key: string, now: number, nextNonce: bigint): WindowState {
    const live = (this.#entries.get(key) ?? []).filter((e) => e.expiresAt > now && e.nonce >= nextNonce);
    if (live.length === 0) this.#entries.delete(key);
    else this.#entries.set(key, live);
    return { sum: live.reduce((a, e) => a + e.spend, 0n), count: live.length };
  }

  add(key: string, entry: PendingEntry): void {
    // A re-sponsored op with the same nonce replaces the earlier one (only one of them can be mined).
    const rest = (this.#entries.get(key) ?? []).filter((e) => e.nonce !== entry.nonce);
    this.#entries.set(key, [...rest, entry]);
  }
}

/** Sliding-window per-sender rate limit (per minute and per day). In memory: one sponsor instance (Phase 9: Redis). */
export class RateLimiter {
  readonly #hits = new Map<string, number[]>();

  constructor(
    private readonly perMinute: number,
    private readonly perDay: number,
  ) {}

  check(sender: Address, now: number): Decision {
    const hits = (this.#hits.get(sender.toLowerCase()) ?? []).filter((t) => t > now - 86_400);
    this.#hits.set(sender.toLowerCase(), hits);
    if (hits.filter((t) => t > now - 60).length >= this.perMinute)
      return refuse(`rate limit: ${this.perMinute} ops per minute`);
    if (hits.length >= this.perDay) return refuse(`rate limit: ${this.perDay} ops per day`);
    return OK;
  }

  record(sender: Address, now: number): void {
    const k = sender.toLowerCase();
    this.#hits.set(k, [...(this.#hits.get(k) ?? []), now]);
  }
}

/** Senders whose sponsored op failed in execution: not sponsored again until the cooldown ends. */
export class Strikes {
  readonly #until = new Map<string, number>();

  constructor(private readonly cooldownSeconds: number) {}

  strike(sender: Address, now: number): void {
    this.#until.set(sender.toLowerCase(), now + this.cooldownSeconds);
  }

  check(sender: Address, now: number): Decision {
    const until = this.#until.get(sender.toLowerCase());
    return until !== undefined && until > now
      ? refuse(`sender is cooling down until ${until} after a sponsored op failed in execution`)
      : OK;
  }
}

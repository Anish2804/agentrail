import { getAddress, isAddress, type Address, type Hex } from "viem";
import type { ApprovalRequestWire } from "./types";

/** Strict checks on what crosses into the console (from the API, or from the page into a route). */

const HEX32 = /^0x[0-9a-f]{64}$/;
const HEX_SIG = /^0x[0-9a-fA-F]{42,4096}$/;
const ID = /^[0-9a-f]{32}$/;
const AMOUNT = /^[0-9]{1,78}$/;

export class WireError extends Error {
  override name = "WireError";
}

export function obj(v: unknown, what: string): Record<string, unknown> {
  if (typeof v !== "object" || v === null || Array.isArray(v)) throw new WireError(`${what}: not an object`);
  return v as Record<string, unknown>;
}

export function str(o: Record<string, unknown>, k: string): string {
  const v = o[k];
  if (typeof v !== "string") throw new WireError(`${k}: not a string`);
  return v;
}

export function addr(o: Record<string, unknown>, k: string): Address {
  const v = str(o, k);
  // other services may send any casing: normalized here, so that no later encoding trips over it
  if (!isAddress(v, { strict: false })) throw new WireError(`${k}: not an address`);
  return getAddress(v);
}

export function int(o: Record<string, unknown>, k: string): number {
  const v = o[k];
  if (typeof v !== "number" || !Number.isSafeInteger(v) || v < 0)
    throw new WireError(`${k}: not a whole number`);
  return v;
}

export function isRequestId(id: string): boolean {
  return ID.test(id);
}

export function parseApprovalRequest(v: unknown): ApprovalRequestWire {
  const o = obj(v, "request");
  const id = str(o, "id");
  if (!ID.test(id)) throw new WireError("id: malformed");
  const amount = str(o, "amount");
  if (!AMOUNT.test(amount)) throw new WireError("amount: malformed");
  const intentHash = str(o, "intentHash");
  if (!HEX32.test(intentHash)) throw new WireError("intentHash: malformed");
  const approvalBy = o.approvalBy ?? "operator";
  if (approvalBy !== "operator" && approvalBy !== "owner") throw new WireError("approvalBy: unknown");
  return {
    id,
    account: addr(o, "account"),
    signer: addr(o, "signer"),
    url: str(o, "url"),
    payTo: addr(o, "payTo"),
    asset: addr(o, "asset"),
    network: str(o, "network"),
    amount,
    createdAt: int(o, "createdAt"),
    expiresAt: int(o, "expiresAt"),
    intentHash: intentHash as Hex,
    approvalBy,
  };
}

export function parsePendingList(v: unknown): ApprovalRequestWire[] {
  const pending = obj(v, "response").pending;
  if (!Array.isArray(pending)) throw new WireError("pending: not a list");
  return pending.map(parseApprovalRequest);
}

export interface DecisionBody {
  readonly approved: boolean;
  readonly intentHash: Hex;
  readonly signature?: Hex;
}

/** A decision from the page. Approvals must carry the owner's passkey signature: the console never approves
 *  on the operator token alone (ADR-043), so a cross-site request could at worst deny. */
export function parseDecision(v: unknown): DecisionBody {
  const o = obj(v, "decision");
  if (typeof o.approved !== "boolean") throw new WireError("approved: not a boolean");
  const intentHash = str(o, "intentHash");
  if (!HEX32.test(intentHash)) throw new WireError("intentHash: malformed");
  const sig = o.signature;
  if (sig !== undefined && (typeof sig !== "string" || !HEX_SIG.test(sig))) {
    throw new WireError("signature: malformed");
  }
  if (o.approved && sig === undefined) throw new WireError("owner_signature_required");
  return o.approved
    ? { approved: true, intentHash: intentHash as Hex, signature: sig as Hex }
    : { approved: false, intentHash: intentHash as Hex };
}

/** `eip155:<id>` -> id; null for anything else. */
export function chainIdOf(network: string): number | null {
  const m = /^eip155:([0-9]{1,15})$/.exec(network);
  return m?.[1] === undefined ? null : Number(m[1]);
}

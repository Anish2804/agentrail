import { getAddress, hexToBigInt, keccak256, type Address, type Hex } from "viem";
import type { TraceSegment, ValidationTrace } from "./tracer.js";

/**
 * ERC-7562 validation rules applied to a VALIDATION_TRACER trace of EntryPointSimulations.simulateValidation (v0.7).
 * Pure function: the caller supplies the entities and their stake. Rule ids follow ERC-7562.
 */

export const SENDER_CREATOR: Address = "0xEFC2c1444eBCC4Db75e7613d20C6a62fF67A167C";
export const SEL = {
  createSender: "0x570e1a36",
  validateUserOp: "0x19822f7c",
  validatePaymasterUserOp: "0x52b7512c",
  depositTo: "0xb760faf9",
} as const;

/** Opcodes banned in validation for every entity (OP-011). BALANCE / SELFBALANCE are allowed for staked entities (OP-080). */
const BANNED = new Set([
  "GASPRICE",
  "GASLIMIT",
  "DIFFICULTY",
  "PREVRANDAO",
  "TIMESTAMP",
  "BASEFEE",
  "BLOCKHASH",
  "NUMBER",
  "ORIGIN",
  "COINBASE",
  "SELFDESTRUCT",
  "BLOBHASH",
  "BLOBBASEFEE",
  "INVALID",
]);

/** How far past keccak(A || x) a slot still counts as associated with A (struct members, arrays). */
const ASSOCIATED_RANGE = 128n;

export type EntityKind = "factory" | "account" | "paymaster";

export interface StakeInfo {
  readonly stake: bigint;
  readonly unstakeDelaySec: bigint;
}

export interface RuleContext {
  readonly entryPoint: Address;
  readonly sender: Address;
  readonly factory?: Address;
  readonly paymaster?: Address;
  readonly stakes: Readonly<Partial<Record<EntityKind, StakeInfo>>>;
  readonly minStake: bigint;
  readonly minUnstakeDelaySec: bigint;
  /** paymaster context returned by validation (non-empty context requires a staked paymaster) */
  readonly paymasterContextLength: number;
}

export interface Violation {
  readonly rule: string;
  readonly entity: EntityKind;
  readonly message: string;
  /** ERC-4337 RPC error code: -32502 (opcode / storage), -32505 (stake too low) */
  readonly code: -32502 | -32505;
}

export function isStaked(s: StakeInfo | undefined, minStake: bigint, minDelay: bigint): boolean {
  return s !== undefined && s.stake >= minStake && s.unstakeDelaySec >= minDelay;
}

const lower = (a: string): string => a.toLowerCase();

/** keccak preimages whose first word is a left-padded address -> base slots associated with that address. */
export function associatedSlots(preimages: readonly string[]): Map<string, bigint[]> {
  const out = new Map<string, bigint[]>();
  for (const pre of preimages) {
    if (pre.length < 2 + 64) continue;
    const word = pre.slice(2, 66);
    if (!word.startsWith("000000000000000000000000")) continue;
    const addr = `0x${word.slice(24)}`;
    const base = hexToBigInt(keccak256(pre as Hex));
    const list = out.get(addr);
    if (list === undefined) out.set(addr, [base]);
    else list.push(base);
  }
  return out;
}

function isAssociated(slot: bigint, addr: string, assoc: Map<string, bigint[]>): boolean {
  const bases = assoc.get(lower(addr));
  return bases?.some((b) => slot >= b && slot < b + ASSOCIATED_RANGE) ?? false;
}

function classify(seg: TraceSegment, ctx: RuleContext): EntityKind | undefined {
  const to = lower(seg.to);
  if (to === lower(SENDER_CREATOR) && seg.sel === SEL.createSender) return "factory";
  if (to === lower(ctx.sender) && seg.sel === SEL.validateUserOp) return "account";
  if (ctx.paymaster !== undefined && to === lower(ctx.paymaster) && seg.sel === SEL.validatePaymasterUserOp)
    return "paymaster";
  return undefined; // the EntryPoint's own helper calls (e.g. _validateSenderAndPaymaster)
}

function entityAddress(kind: EntityKind, ctx: RuleContext): string | undefined {
  if (kind === "factory") return ctx.factory;
  if (kind === "paymaster") return ctx.paymaster;
  return ctx.sender;
}

/** Returns every violation (empty = the op may enter the mempool). */
export function checkRules(trace: ValidationTrace, ctx: RuleContext): Violation[] {
  const v: Violation[] = [];
  const assoc = associatedSlots(trace.keccak);
  const staked = (k: EntityKind): boolean => isStaked(ctx.stakes[k], ctx.minStake, ctx.minUnstakeDelaySec);
  const sender = lower(ctx.sender);
  const ep = lower(ctx.entryPoint);
  const add = (rule: string, entity: EntityKind, message: string, code: -32502 | -32505 = -32502): void => {
    v.push({ rule, entity, message, code });
  };

  for (const seg of trace.segments) {
    const kind = classify(seg, ctx);
    if (kind === undefined) continue;
    const self = entityAddress(kind, ctx);
    const selfLower = self === undefined ? undefined : lower(self);

    // Opcodes
    for (const [op, n] of Object.entries(seg.ops)) {
      if (n === 0) continue;
      if (BANNED.has(op)) add("OP-011", kind, `${kind} uses banned opcode ${op}`);
      else if ((op === "BALANCE" || op === "SELFBALANCE") && !staked(kind))
        add("OP-080", kind, `unstaked ${kind} uses ${op}`, -32505);
      else if (op === "CREATE") add("OP-031", kind, `${kind} uses CREATE`);
    }
    if (seg.gasMisuse > 0) {
      const at = (seg.gasMisuseAt ?? []).map((g) => `${g.addr}@${String(g.pc)} -> ${g.next}`).join(", ");
      add("OP-012", kind, `${kind} uses the GAS value other than as call gas${at === "" ? "" : ` (${at})`}`);
    }
    if (seg.oog) add("OP-020", kind, `${kind} ran out of gas in validation`);

    // CREATE2: once, by the factory, and it must create the sender (OP-031)
    if (seg.create2.length > 0) {
      if (kind !== "factory") add("OP-031", kind, `${kind} uses CREATE2`);
      else if (seg.create2.length > 1) add("OP-031", kind, "factory uses CREATE2 more than once");
      else if (lower(seg.create2[0] ?? "") !== sender)
        add("OP-031", kind, "factory CREATE2 does not create the sender");
    }

    // Addresses without code (OP-041); the sender itself during deployment is allowed (OP-042)
    for (const nc of seg.noCode) {
      if (kind === "factory" && lower(nc.addr) === sender) continue;
      add("OP-041", kind, `${kind} ${nc.op} on address without code ${nc.addr}`);
    }

    // Calls: into the EntryPoint only depositTo or a plain value transfer (OP-052/053/054); value only to the EntryPoint (OP-061)
    for (const c of seg.calls) {
      const to = lower(c.to);
      if (to === ep && c.sel !== SEL.depositTo && c.sel !== "0x")
        add("OP-054", kind, `${kind} calls EntryPoint method ${c.sel}`);
      if ((c.type === "CALL" || c.type === "CALLCODE") && c.value !== "0" && c.value !== "" && to !== ep)
        add("OP-061", kind, `${kind} sends value to ${c.to}`);
    }

    // Storage (STO-010 / 021 / 022 / 031 / 032 / 033); transient storage follows the same rules
    for (const [addr, slots] of Object.entries(seg.storage)) {
      const a = lower(addr);
      if (a === sender) continue; // STO-010
      for (const [rawSlot, access] of Object.entries(slots)) {
        const slotHex = rawSlot.startsWith("t:") ? rawSlot.slice(2) : rawSlot;
        const slot = hexToBigInt(slotHex as Hex);
        const isWrite = access.includes("w");
        if (a === selfLower) {
          if (!staked(kind))
            add("STO-031", kind, `unstaked ${kind} accesses its own storage ${rawSlot}`, -32505);
          continue;
        }
        if (isAssociated(slot, sender, assoc)) {
          // associated storage of a not-yet-deployed sender needs a staked factory (STO-022)
          if (ctx.factory !== undefined && !staked("factory"))
            add(
              "STO-022",
              kind,
              `sender-associated storage of ${addr} during deployment needs a staked factory`,
              -32505,
            );
          continue; // STO-021
        }
        if (selfLower !== undefined && isAssociated(slot, selfLower, assoc)) {
          if (!staked(kind))
            add("STO-032", kind, `unstaked ${kind} accesses its associated storage in ${addr}`, -32505);
          continue;
        }
        if (!isWrite && staked(kind)) continue; // STO-033
        add(
          "STO-021",
          kind,
          `${kind} ${isWrite ? "writes" : "reads"} storage ${rawSlot} of ${getAddress(addr)} not associated with the sender`,
        );
      }
    }
  }

  if (ctx.paymaster !== undefined && ctx.paymasterContextLength > 0 && !staked("paymaster"))
    add("EREP-050", "paymaster", "paymaster returns a context but is not staked", -32505);
  return v;
}

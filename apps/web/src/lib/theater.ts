import type { IndexedEvent, JobDetail } from "./index-types";
import { pageMessages } from "./messages-pages";

/** The compute theater: who did what to one job, from the job's own events only. */

const m = pageMessages.theater;
export type Role = "agent" | "provider" | "challenger" | "verifiers" | "escrow";

export interface Part {
  readonly role: Role;
  readonly tone: "info" | "allow" | "pending" | "block" | "idle";
  readonly text: string;
  readonly address: string | null;
}

export interface Money {
  readonly who: string;
  /** Signed change in base units. */
  readonly amount: bigint;
}

const find = (job: JobDetail, name: string): IndexedEvent | undefined =>
  job.events.findLast((e) => e.name === name);
const units = (e: IndexedEvent | undefined, k: string): bigint => {
  const v = e?.args[k];
  return typeof v === "string" && /^[0-9]+$/.test(v) ? BigInt(v) : 0n;
};

export function cast(job: JobDetail): Part[] {
  const delivered = find(job, "ReceiptSubmitted") !== undefined;
  const challenged = find(job, "Challenged");
  const verdict = find(job, "ChallengeResolved");
  const expired = find(job, "ChallengeExpired") !== undefined;
  const lied = verdict?.args.providerHonest === false;
  const over = ["finalized", "reclaimed", "slashed"].includes(job.status);
  return [
    { role: "agent", tone: "info", text: m.agentPaid, address: job.buyer },
    {
      role: "provider",
      address: job.provider,
      ...(job.status === "slashed"
        ? { tone: "block" as const, text: m.providerSlashed }
        : job.status === "finalized"
          ? { tone: "allow" as const, text: m.providerPaid }
          : job.status === "reclaimed"
            ? { tone: "block" as const, text: m.providerLate }
            : delivered
              ? { tone: "pending" as const, text: m.providerDelivered }
              : { tone: "pending" as const, text: m.providerWorking }),
    },
    {
      role: "challenger",
      address: job.challenger,
      ...(challenged === undefined
        ? { tone: "idle" as const, text: over ? m.challengerPassed : m.challengerWatching }
        : expired
          ? { tone: "idle" as const, text: m.challengerExpired }
          : verdict === undefined
            ? { tone: "pending" as const, text: m.challengerObjected }
            : lied
              ? { tone: "allow" as const, text: m.challengerRight }
              : { tone: "block" as const, text: m.challengerWrong }),
    },
    {
      role: "verifiers",
      address: null,
      ...(challenged === undefined
        ? { tone: "idle" as const, text: m.verifiersIdle }
        : expired
          ? { tone: "idle" as const, text: m.verifiersExpired }
          : verdict === undefined
            ? { tone: "pending" as const, text: m.verifiersWorking }
            : lied
              ? { tone: "block" as const, text: m.verifiersWrong }
              : { tone: "allow" as const, text: m.verifiersRight }),
    },
    {
      role: "escrow",
      tone: over ? "allow" : "pending",
      text: over ? m.escrowEmpty : m.escrowHolds,
      address: job.marketplace,
    },
  ];
}

/** Who ended up with what. Empty until the job is settled; the amounts always add up to zero. */
export function settlement(job: JobDetail): Money[] {
  const price = BigInt(job.price);
  if (job.status === "finalized") {
    const e = find(job, "JobFinalized");
    // the split of a lost bond is not in the events, so it is not guessed
    const bond = find(job, "ChallengeResolved") === undefined ? 0n : units(find(job, "Challenged"), "bond");
    return [
      { who: m.roles.agent, amount: -price },
      { who: m.roles.provider, amount: units(e, "providerAmount") },
      { who: m.protocol, amount: units(e, "fee") },
      ...(bond === 0n
        ? []
        : [
            { who: m.roles.challenger, amount: -bond },
            { who: m.bondShared, amount: bond },
          ]),
    ];
  }
  if (job.status === "slashed") {
    const e = find(job, "ProviderSlashed");
    return [
      { who: m.agentRefunded, amount: 0n },
      { who: m.roles.provider, amount: -units(e, "amount") },
      { who: m.roles.challenger, amount: units(e, "toChallenger") },
      { who: m.protocol, amount: units(e, "toProtocol") },
    ];
  }
  return job.status === "reclaimed" ? [{ who: m.agentRefunded, amount: 0n }] : [];
}

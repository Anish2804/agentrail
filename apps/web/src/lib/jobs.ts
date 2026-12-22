import { pageMessages } from "./messages-pages";
import { keccak256, toBytes } from "viem";
import type { IndexedEvent, Job, JobDetail } from "./index-types";

/** Models the console knows by name: `modelId` on-chain is keccak256 of the manifest id. */
const KNOWN_MODELS = ["agentrail/reference-mlp@1"];
const NAMES = new Map(KNOWN_MODELS.map((n) => [keccak256(toBytes(n)) as string, n]));

export function modelName(id: string): string | null {
  return NAMES.get(id) ?? null;
}

export const JOB_TONE = {
  created: "info",
  submitted: "pending",
  challenged: "pending",
  finalized: "allow",
  reclaimed: "info",
  slashed: "block",
} as const satisfies Record<Job["status"], string>;

export interface Step {
  readonly label: string;
  readonly state: "done" | "current" | "failed";
  /** When it happened (done, failed), or when the wait ends (current). */
  readonly at: number;
  readonly tx: string | null;
  readonly until?: string;
}

/** What happened to a job, from its own events only, then what it is waiting for. Nothing is assumed ahead. */
export function jobSteps(job: JobDetail): Step[] {
  const t = pageMessages.jobSteps;
  const happened: Readonly<Record<string, readonly [string, Step["state"]]>> = {
    JobCreated: [t.created, "done"],
    ReceiptSubmitted: [t.receipt, "done"],
    Challenged: [t.challenged, "done"],
    JobFinalized: [t.paid, "done"],
    JobReclaimed: [t.refunded, "failed"],
    ProviderSlashed: [t.slashed, "failed"],
  };
  const steps = job.events.flatMap((e: IndexedEvent): Step[] => {
    const found = Object.hasOwn(happened, e.name) ? happened[e.name] : undefined;
    return found === undefined ? [] : [{ label: found[0], state: found[1], at: e.time, tx: e.tx }];
  });
  const wait = (label: string, at: number | null, until: string) => {
    if (at !== null) steps.push({ label, state: "current", at, tx: null, until });
  };
  if (job.status === "created") wait(t.awaitReceipt, job.deadline, t.deadline);
  if (job.status === "submitted") wait(t.awaitWindow, job.finalizeAfter, t.ends);
  if (job.status === "challenged") wait(t.awaitVerdict, job.verdictDeadline, t.ends);
  return steps;
}

"use client";
import Link from "next/link";
import { CheckIcon } from "../components/icons";
import { Card, PageHeader } from "../components/layout";
import { ErrorState } from "../components/states";
import { useOwnAccount } from "../components/useOwnAccount";
import { useRead } from "../components/useRead";
import { list, parseEvent, parseJob } from "../lib/index-wire";
import type { IndexedEvent } from "../lib/index-types";
import { pageMessages } from "../lib/messages-pages";
import { obj, str } from "../lib/parse";

const m = pageMessages.demo;
const LINKS = {
  account: "/start",
  attack: "/arena",
  stop: "/arena",
  honest: "/theater",
  cheat: "/theater",
} as const;
type StepId = keyof typeof LINKS;

/** Done, not done, or null: could not be checked. Always from the chain or the index, never remembered. */
type Done = Readonly<Record<StepId, boolean | null>>;

const events = (v: unknown): readonly IndexedEvent[] => list(v, "events", parseEvent);
const NONE = `0x${"0".repeat(40)}`;

export function DemoView() {
  const demo = useRead("/api/demo", (v) => v);
  const own = useOwnAccount();
  const account = own.state === "ready" ? own.setup.account : NONE;
  const mine = useRead(`/api/index/events?limit=200&party=${account}`, events);
  const buyer = useRead("/api/demo/compute", (v) => str(obj(v, "setup"), "account"));
  const jobs = useRead(`/api/index/jobs?limit=100&buyer=${buyer.data ?? NONE}`, (v) =>
    list(v, "jobs", parseJob),
  );

  const mineHas = (name: string, test: (e: IndexedEvent) => boolean) =>
    own.state === "none"
      ? false
      : own.state !== "ready" || mine.data === null
        ? null
        : mine.data.some((e) => e.name === name && test(e));
  const jobIs = (status: string) =>
    buyer.data === null || jobs.data === null ? null : jobs.data.some((j) => j.status === status);
  const done: Done = {
    account: own.state === "ready" ? true : own.state === "none" ? false : null,
    attack: mineHas("SessionSpend", () => true),
    stop: mineHas("PausedSet", (e) => e.args.paused === true),
    honest: jobIs("finalized"),
    cheat: jobIs("slashed"),
  };

  return (
    <div className="max-w-3xl">
      <PageHeader title={m.title} subtitle={m.subtitle} />
      {demo.error !== null && (
        <div className="mb-4">
          <ErrorState code={demo.error} onRetry={demo.retry} />
        </div>
      )}
      <ol className="space-y-4">
        {(Object.keys(LINKS) as StepId[]).map((id, i) => {
          const [title, text] = m.steps[id];
          return (
            <li key={id} data-testid={`demo-${id}`} data-done={done[id] ?? "unknown"}>
              <Card className="flex items-start gap-3">
                <span
                  className={`flex size-7 shrink-0 items-center justify-center rounded-full border text-sm ${done[id] === true ? "border-allow text-allow" : "border-border-strong text-text-secondary"}`}
                >
                  {done[id] === true ? (
                    <>
                      <CheckIcon />
                      <span className="sr-only">{m.done}</span>
                    </>
                  ) : (
                    i + 1
                  )}
                </span>
                <div className="min-w-0 flex-1">
                  <h2 className="text-md font-medium text-text-primary">{title}</h2>
                  <p className="mt-0.5 text-sm text-text-secondary">{text}</p>
                </div>
                <Link
                  className="text-sm text-accent hover:text-accent-hover"
                  href={LINKS[id]}
                  aria-label={`${m.open}: ${title}`}
                >
                  {m.open}
                </Link>
              </Card>
            </li>
          );
        })}
      </ol>
    </div>
  );
}

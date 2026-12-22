"use client";
import Link from "next/link";
import { useEffect, useState } from "react";
import { AddressChip } from "../components/AddressChip";
import { Button } from "../components/Button";
import { Input } from "../components/Field";
import { Card, PageHeader, Section } from "../components/layout";
import { StepRail } from "../components/rails";
import { ErrorState, Loaded, Skeleton } from "../components/states";
import { StatusPill } from "../components/StatusPill";
import { useRead, useToken } from "../components/useRead";
import { AmountCell } from "../components/values";
import { list, parseJob, parseJobDetail } from "../lib/index-wire";
import type { JobDetail } from "../lib/index-types";
import { JOB_TONE, jobSteps } from "../lib/jobs";
import { pageMessages } from "../lib/messages-pages";
import { postJson, readJson, RouteError } from "../lib/request";
import { cast, settlement, type Part } from "../lib/theater";

const m = pageMessages.theater;
const POLL_MS = 500;

interface Setup {
  readonly marketplace: string;
  readonly account: string;
}
interface Buy {
  readonly id: string;
  readonly state: "buying" | "done" | "refused" | "failed";
  readonly provider: "honest" | "cheater";
  readonly jobId?: string;
  readonly output?: string;
  readonly error?: string;
}

export function TheaterView() {
  const setup = useRead("/api/demo/compute", (v) => v as Setup);
  return (
    <>
      <PageHeader title={m.title} subtitle={m.subtitle} />
      <Loaded read={setup}>{(s) => <Stage marketplace={s.marketplace} />}</Loaded>
    </>
  );
}

function Stage({ marketplace }: { marketplace: string }) {
  const [input, setInput] = useState<string>(m.sample);
  const [buy, setBuy] = useState<Buy | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [asking, setAsking] = useState<Buy["provider"] | null>(null);

  async function order(provider: Buy["provider"]) {
    setAsking(provider);
    setError(null);
    try {
      setBuy((await postJson("/api/demo/compute", { provider, input })) as Buy);
    } catch (e) {
      setError(e instanceof RouteError ? e.code : "generic");
    } finally {
      setAsking(null);
    }
  }

  const id = buy?.id;
  const buying = buy?.state === "buying";
  useEffect(() => {
    if (id === undefined || !buying) return;
    const stop = new AbortController();
    const timer = setInterval(() => {
      readJson(`/api/demo/compute?id=${id}`, stop.signal)
        .then((v) => {
          setBuy(v as Buy);
        })
        .catch((e: unknown) => {
          if (!stop.signal.aborted) setError(e instanceof RouteError ? e.code : "generic");
        });
    }, POLL_MS);
    return () => {
      stop.abort();
      clearInterval(timer);
    };
  }, [id, buying]);

  return (
    <>
      <Card>
        <Input
          label={m.input}
          value={input}
          maxLength={500}
          onChange={(e) => {
            setInput(e.target.value);
          }}
        />
        <div className="mt-4 flex flex-wrap gap-3">
          {(["honest", "cheater"] as const).map((p) => (
            <Button
              key={p}
              variant={p === "honest" ? "primary" : "secondary"}
              loading={asking === p}
              disabled={buying || asking !== null || input.trim() === ""}
              data-testid={`buy-${p}`}
              onClick={() => void order(p)}
            >
              {m[p]}
            </Button>
          ))}
        </div>
      </Card>
      {error !== null && (
        <div className="mt-4">
          <ErrorState code={error} />
        </div>
      )}
      {buy !== null && (
        <Section title={m.answer}>
          <Card>
            <div
              data-testid="buy"
              data-state={buy.state}
              data-provider={buy.provider}
              data-job={buy.jobId ?? ""}
            >
              {buy.state === "buying" && <StatusPill kind="pending" label={m.waiting} />}
              {buy.state === "done" && (
                <>
                  <pre className="overflow-x-auto rounded-sm bg-bg-inset p-3 font-mono text-sm" tabIndex={0}>
                    {buy.output}
                  </pre>
                  <p className="mt-2 text-sm text-text-secondary">{m.fooled}</p>
                </>
              )}
              {(buy.state === "refused" || buy.state === "failed") && (
                <p role="alert" className="text-sm text-block">
                  {m.refused}: {buy.error}
                </p>
              )}
            </div>
          </Card>
        </Section>
      )}
      {buy?.jobId !== undefined && (
        <Play key={buy.jobId} marketplace={marketplace} jobId={buy.jobId} buying={buying} />
      )}
    </>
  );
}

/** The job as the chain tells it, once it is there: the id is known a moment before the job exists. */
function Play({ marketplace, jobId, buying }: { marketplace: string; jobId: string; buying: boolean }) {
  const newest = useRead(`/api/index/jobs?limit=20&marketplace=${marketplace}`, (v) =>
    list(v, "jobs", parseJob).map((j) => j.jobId),
  );
  if (newest.data?.includes(jobId) === true) return <Existing marketplace={marketplace} jobId={jobId} />;
  if (newest.error !== null) return <ErrorState code={newest.error} onRetry={newest.retry} />;
  return buying ? <Skeleton /> : null;
}

function Existing({ marketplace, jobId }: { marketplace: string; jobId: string }) {
  const read = useRead(`/api/index/jobs/${marketplace}/${jobId}`, parseJobDetail);
  return <Loaded read={read}>{(job) => <Job job={job} />}</Loaded>;
}

function Job({ job }: { job: JobDetail }) {
  const token = useToken(job.marketplace);
  const money = settlement(job);
  return (
    <>
      <Section title={m.who}>
        <ul className="grid gap-3 sm:grid-cols-2 lg:grid-cols-5" data-testid="cast">
          {cast(job).map((p) => (
            <Actor key={p.role} part={p} />
          ))}
        </ul>
      </Section>
      <div className="grid gap-x-8 lg:grid-cols-2">
        <Section title={m.progress}>
          <Card>
            <span className="mb-4 block" data-testid="theater-job" data-state={job.status}>
              <StatusPill kind={JOB_TONE[job.status]} label={pageMessages.jobStatus[job.status]} />
            </span>
            <StepRail steps={jobSteps(job)} />
            <Link
              className="mt-4 inline-block text-sm text-accent hover:text-accent-hover"
              href={`/jobs/${job.marketplace}/${job.jobId}`}
            >
              {m.open}
            </Link>
          </Card>
        </Section>
        <Section title={m.money} hint={m.moneyHint}>
          <Card>
            {money.length === 0 ? (
              <p className="text-sm text-text-secondary">{m.unsettled}</p>
            ) : (
              <dl className="space-y-2" data-testid="settlement">
                {money.map((x) => (
                  <div
                    key={x.who}
                    className="flex justify-between gap-4 text-sm"
                    data-amount={x.amount.toString()}
                  >
                    <dt className="text-text-secondary">{x.who}</dt>
                    <dd className="numeric">
                      {x.amount > 0n && "+"}
                      <AmountCell value={x.amount.toString()} token={token} />
                    </dd>
                  </div>
                ))}
              </dl>
            )}
          </Card>
        </Section>
      </div>
    </>
  );
}

const BORDER = {
  idle: "border-border-default",
  info: "border-info",
  allow: "border-allow",
  pending: "border-pending",
  block: "border-block",
} as const satisfies Record<Part["tone"], string>;

function Actor({ part: p }: { part: Part }) {
  return (
    <li
      className={`rounded-md border bg-bg-surface-1 p-4 ${BORDER[p.tone]}`}
      data-testid="actor"
      data-role={p.role}
      data-tone={p.tone}
    >
      <h3 className="text-sm font-medium text-text-primary">{m.roles[p.role]}</h3>
      <p className="mt-1 text-sm text-text-secondary">{p.text}</p>
      {p.address !== null && (
        <p className="mt-2">
          <AddressChip address={p.address} label={m.roles[p.role]} />
        </p>
      )}
    </li>
  );
}

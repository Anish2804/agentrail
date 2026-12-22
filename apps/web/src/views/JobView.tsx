"use client";
import { pageMessages } from "../lib/messages-pages";
import { AddressChip } from "../components/AddressChip";
import { EventList } from "../components/EventList";
import { Card, Facts, PageHeader, Section } from "../components/layout";
import { StepRail } from "../components/rails";
import { Loaded } from "../components/states";
import { StatusPill } from "../components/StatusPill";
import { useRead } from "../components/useRead";
import { AccountLink, TokenAmount } from "../components/values";
import { parseJobDetail } from "../lib/index-wire";
import { JOB_TONE, jobSteps, modelName } from "../lib/jobs";
import { messages } from "../lib/messages";

const m = pageMessages.jobs;

const Hash = ({ value }: { value: string }) => <span className="font-mono text-xs break-all">{value}</span>;

export function JobView({ marketplace, jobId }: { marketplace: string; jobId: string }) {
  const read = useRead(`/api/index/jobs/${marketplace}/${jobId}`, parseJobDetail);
  return (
    <>
      <PageHeader title={`${m.job} #${jobId}`} />
      <Loaded read={read} rows={5}>
        {(job) => {
          const amount = (v: string) => <TokenAmount value={v} of={job.marketplace} />;
          return (
            <>
              <span data-testid="job-state" data-state={job.status}>
                <StatusPill kind={JOB_TONE[job.status]} label={pageMessages.jobStatus[job.status]} />
              </span>
              <Section title={m.progress}>
                <Card>
                  <StepRail steps={jobSteps(job)} />
                </Card>
              </Section>
              <Section title={messages.common.details}>
                <Card>
                  <Facts
                    items={[
                      [m.price, amount(job.price)],
                      [m.collateral, amount(job.collateral)],
                      ...(job.fee === null ? [] : [[m.fee, amount(job.fee)] as const]),
                      [m.buyer, <AccountLink key="b" address={job.buyer} />],
                      [m.provider, <AddressChip key="p" address={job.provider} label={m.provider} />],
                      [
                        m.marketplace,
                        <AddressChip key="m" address={job.marketplace} label={m.marketplace} />,
                      ],
                      [m.model, modelName(job.modelId) ?? <Hash key="mo" value={job.modelId} />],
                      [m.input, <Hash key="i" value={job.inputHash} />],
                      ...(job.outputHash === null
                        ? []
                        : [[m.output, <Hash key="o" value={job.outputHash} />] as const]),
                    ]}
                  />
                </Card>
              </Section>
              <Section title={m.events}>
                <EventList label={m.events} events={[...job.events].reverse()} />
              </Section>
            </>
          );
        }}
      </Loaded>
    </>
  );
}

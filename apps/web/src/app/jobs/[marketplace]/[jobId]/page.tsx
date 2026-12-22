import { pageMessages } from "../../../../lib/messages-pages";
import type { Metadata } from "next";
import { JobView } from "../../../../views/JobView";

export const metadata: Metadata = { title: pageMessages.jobs.job };

export default async function Page({ params }: { params: Promise<{ marketplace: string; jobId: string }> }) {
  const { marketplace, jobId } = await params;
  return <JobView marketplace={marketplace} jobId={jobId} />;
}

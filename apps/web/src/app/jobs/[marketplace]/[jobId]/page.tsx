import type { Metadata } from "next";
import { JobView } from "../../../../views/JobView";
import { messages } from "../../../../lib/messages";

export const metadata: Metadata = { title: messages.jobs.job };

export default async function Page({ params }: { params: Promise<{ marketplace: string; jobId: string }> }) {
  const { marketplace, jobId } = await params;
  return <JobView marketplace={marketplace} jobId={jobId} />;
}

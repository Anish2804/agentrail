import type { Metadata } from "next";
import { JobsView } from "../../views/JobsView";
import { messages } from "../../lib/messages";

export const metadata: Metadata = { title: messages.jobs.title };

export default function Page() {
  return <JobsView />;
}

import { pageMessages } from "../../lib/messages-pages";
import type { Metadata } from "next";
import { JobsView } from "../../views/JobsView";

export const metadata: Metadata = { title: pageMessages.jobs.title };

export default function Page() {
  return <JobsView />;
}

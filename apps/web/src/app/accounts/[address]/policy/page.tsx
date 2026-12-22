import type { Metadata } from "next";
import { pageMessages } from "../../../../lib/messages-pages";
import { PolicyView } from "../../../../views/PolicyView";

export const metadata: Metadata = { title: pageMessages.policy.title };

export default async function Page({ params }: { params: Promise<{ address: string }> }) {
  return <PolicyView address={(await params).address} />;
}

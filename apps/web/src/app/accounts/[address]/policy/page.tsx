import type { Metadata } from "next";
import { messages } from "../../../../lib/messages";
import { PolicyView } from "../../../../views/PolicyView";

export const metadata: Metadata = { title: messages.policy.title };

export default async function Page({ params }: { params: Promise<{ address: string }> }) {
  return <PolicyView address={(await params).address} />;
}

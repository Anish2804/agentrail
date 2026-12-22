import type { Metadata } from "next";
import { AccountView } from "../../../views/AccountView";
import { messages } from "../../../lib/messages";

export const metadata: Metadata = { title: messages.accounts.account };

export default async function Page({ params }: { params: Promise<{ address: string }> }) {
  return <AccountView address={(await params).address} />;
}

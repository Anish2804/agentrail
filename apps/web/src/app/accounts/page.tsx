import type { Metadata } from "next";
import { AccountsView } from "../../views/AccountsView";
import { messages } from "../../lib/messages";

export const metadata: Metadata = { title: messages.accounts.title };

export default function Page() {
  return <AccountsView />;
}

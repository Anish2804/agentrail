import { pageMessages } from "../../lib/messages-pages";
import type { Metadata } from "next";
import { AccountsView } from "../../views/AccountsView";

export const metadata: Metadata = { title: pageMessages.accounts.title };

export default function Page() {
  return <AccountsView />;
}

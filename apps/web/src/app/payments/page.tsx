import { pageMessages } from "../../lib/messages-pages";
import type { Metadata } from "next";
import { PaymentsView } from "../../views/PaymentsView";

export const metadata: Metadata = { title: pageMessages.payments.title };

export default function Page() {
  return <PaymentsView />;
}

import type { Metadata } from "next";
import { PaymentsView } from "../../views/PaymentsView";
import { messages } from "../../lib/messages";

export const metadata: Metadata = { title: messages.payments.title };

export default function Page() {
  return <PaymentsView />;
}

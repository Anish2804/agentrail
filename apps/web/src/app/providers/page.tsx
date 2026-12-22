import type { Metadata } from "next";
import { ProvidersView } from "../../views/ProvidersView";
import { messages } from "../../lib/messages";

export const metadata: Metadata = { title: messages.providers.title };

export default function Page() {
  return <ProvidersView />;
}

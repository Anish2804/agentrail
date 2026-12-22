import { pageMessages } from "../../lib/messages-pages";
import type { Metadata } from "next";
import { ProvidersView } from "../../views/ProvidersView";

export const metadata: Metadata = { title: pageMessages.providers.title };

export default function Page() {
  return <ProvidersView />;
}

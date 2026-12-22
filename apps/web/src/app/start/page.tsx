import type { Metadata } from "next";
import { pageMessages } from "../../lib/messages-pages";
import { StartView } from "../../views/StartView";

export const metadata: Metadata = { title: pageMessages.start.title };

export default function Page() {
  return <StartView />;
}

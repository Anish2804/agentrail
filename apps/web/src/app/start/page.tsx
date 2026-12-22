import type { Metadata } from "next";
import { messages } from "../../lib/messages";
import { StartView } from "../../views/StartView";

export const metadata: Metadata = { title: messages.start.title };

export default function Page() {
  return <StartView />;
}

import type { Metadata } from "next";
import { messages } from "../../lib/messages";
import { DemoView } from "../../views/DemoView";

export const metadata: Metadata = { title: messages.demo.title };

export default function Page() {
  return <DemoView />;
}

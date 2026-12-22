import type { Metadata } from "next";
import { pageMessages } from "../../lib/messages-pages";
import { DemoView } from "../../views/DemoView";

export const metadata: Metadata = { title: pageMessages.demo.title };

export default function Page() {
  return <DemoView />;
}

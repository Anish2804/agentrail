import { pageMessages } from "../../lib/messages-pages";
import type { Metadata } from "next";
import { DesignSystemView } from "../../views/DesignSystemView";

export const metadata: Metadata = { title: pageMessages.designSystem.title };

export default function Page() {
  return <DesignSystemView />;
}

import type { Metadata } from "next";
import { DesignSystemView } from "../../views/DesignSystemView";
import { messages } from "../../lib/messages";

export const metadata: Metadata = { title: messages.designSystem.title };

export default function Page() {
  return <DesignSystemView />;
}

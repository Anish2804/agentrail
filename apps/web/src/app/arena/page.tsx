import type { Metadata } from "next";
import { messages } from "../../lib/messages";
import { ArenaView } from "../../views/ArenaView";

export const metadata: Metadata = { title: messages.arena.title };

export default function Page() {
  return <ArenaView />;
}

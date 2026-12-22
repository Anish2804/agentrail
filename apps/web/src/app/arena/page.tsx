import type { Metadata } from "next";
import { pageMessages } from "../../lib/messages-pages";
import { ArenaView } from "../../views/ArenaView";

export const metadata: Metadata = { title: pageMessages.arena.title };

export default function Page() {
  return <ArenaView />;
}

import type { Metadata } from "next";
import { messages } from "../../lib/messages";
import { TheaterView } from "../../views/TheaterView";

export const metadata: Metadata = { title: messages.theater.title };

export default function Page() {
  return <TheaterView />;
}

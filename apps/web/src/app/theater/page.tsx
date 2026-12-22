import type { Metadata } from "next";
import { pageMessages } from "../../lib/messages-pages";
import { TheaterView } from "../../views/TheaterView";

export const metadata: Metadata = { title: pageMessages.theater.title };

export default function Page() {
  return <TheaterView />;
}

import { pageMessages } from "../../../lib/messages-pages";
import type { Metadata } from "next";
import { AccountView } from "../../../views/AccountView";

export const metadata: Metadata = { title: pageMessages.accounts.account };

export default async function Page({
  params,
  searchParams,
}: {
  params: Promise<{ address: string }>;
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const kill = (await searchParams).kill === "1"; // from the command palette: opens the review, signs nothing
  return <AccountView key={String(kill)} address={(await params).address} kill={kill} />;
}

"use client";
import Link from "next/link";
import { usePathname } from "next/navigation";
import type { ReactNode } from "react";
import { messages } from "../lib/messages";
import {
  ChipIcon,
  HomeIcon,
  OwnerIcon,
  PaletteIcon,
  PlayIcon,
  PlusIcon,
  ServerIcon,
  ShieldIcon,
  StageIcon,
  SwapIcon,
  TargetIcon,
  WalletIcon,
} from "./icons";
import { CommandPalette } from "./CommandPalette";
import { useIndex } from "./IndexProvider";
import { StatusPill } from "./StatusPill";
import { ThemeToggle } from "./ThemeToggle";

const m = messages.nav;
const NAV = [
  { href: "/", label: m.overview, Icon: HomeIcon },
  { href: "/approvals", label: m.approvals, Icon: ShieldIcon },
  { href: "/accounts", label: m.accounts, Icon: WalletIcon },
  { href: "/payments", label: m.payments, Icon: SwapIcon },
  { href: "/jobs", label: m.jobs, Icon: ChipIcon },
  { href: "/providers", label: m.providers, Icon: ServerIcon },
  { href: "/demo", label: m.demo, Icon: PlayIcon },
  { href: "/arena", label: m.arena, Icon: TargetIcon },
  { href: "/theater", label: m.theater, Icon: StageIcon },
  { href: "/start", label: m.start, Icon: PlusIcon },
  { href: "/owner", label: m.owner, Icon: OwnerIcon },
  { href: "/design-system", label: m.designSystem, Icon: PaletteIcon },
] as const;

export function AppShell({ children }: { children: ReactNode }) {
  const path = usePathname();
  return (
    <div className="md:grid md:min-h-screen md:grid-cols-[15rem_minmax(0,1fr)]">
      <div className="border-b border-border-subtle bg-bg-surface-1 md:border-r md:border-b-0">
        <div className="md:sticky md:top-0 md:p-3">
          <nav aria-label={m.label}>
            <p className="px-4 py-3 font-display text-md font-semibold tracking-tight md:px-3">
              {messages.appName}
            </p>
            <ul className="flex gap-1 overflow-x-auto px-3 pb-2 md:flex-col md:px-0">
              {NAV.map(({ href, label, Icon }) => {
                const here = href === "/" ? path === "/" : path === href || path.startsWith(`${href}/`);
                return (
                  <li key={href}>
                    <Link
                      href={href}
                      aria-current={here ? "page" : undefined}
                      className={`flex min-h-11 items-center gap-3 rounded-sm px-3 text-sm whitespace-nowrap md:min-h-9 ${here ? "bg-bg-surface-3 text-text-primary" : "text-text-secondary hover:bg-bg-surface-2 hover:text-text-primary"}`}
                    >
                      <Icon />
                      {label}
                    </Link>
                  </li>
                );
              })}
            </ul>
          </nav>
        </div>
      </div>
      <div className="min-w-0">
        <header className="flex min-h-14 flex-wrap items-center justify-end gap-x-4 gap-y-2 border-b border-border-subtle px-4 py-2 md:px-8">
          <CommandPalette />
          <LiveStatus />
          <ThemeToggle />
        </header>
        <main id="main" tabIndex={-1} className="mx-auto max-w-7xl px-4 py-8 focus:outline-none md:px-8">
          {children}
        </main>
      </div>
    </div>
  );
}

/** Which chain, how current, and whether the page is still being updated. */
export function LiveStatus() {
  const { feed, connection, chainId } = useIndex();
  const t = messages.live;
  const lag = feed.tip === null ? 0 : feed.tip.head - feed.tip.block;
  const [kind, label] =
    connection === "offline"
      ? (["block", t.offline] as const)
      : connection === "connecting"
        ? (["pending", t.connecting] as const)
        : lag > 2
          ? (["pending", t.behind] as const)
          : (["allow", t.live] as const);
  return (
    <div
      // on phones a line of its own from the start: what arrives later must not push the page down
      className="order-last flex w-full items-center justify-end gap-x-3 text-sm whitespace-nowrap text-text-secondary md:order-none md:w-auto"
      data-testid="live-status"
      data-connection={connection}
      data-block={feed.tip?.block ?? ""}
    >
      {chainId !== null && <span>{messages.networks[chainId] ?? `Chain ${chainId}`}</span>}
      {feed.tip !== null && (
        <span className="numeric">
          {t.block} {feed.tip.block}
        </span>
      )}
      <StatusPill kind={kind} label={label} />
    </div>
  );
}

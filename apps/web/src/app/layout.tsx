import type { Metadata } from "next";
import Link from "next/link";
import type { ReactNode } from "react";
import { messages } from "../lib/messages";
import "./globals.css";

export const metadata: Metadata = { title: messages.appName, robots: { index: false, follow: false } };

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="en">
      <body className="bg-bg-canvas text-text-primary">
        <a
          href="#main"
          className="sr-only focus:not-sr-only focus:absolute focus:top-2 focus:left-2 focus:rounded-sm focus:bg-bg-surface-2 focus:p-2"
        >
          Skip to content
        </a>
        <header className="border-b border-border-subtle">
          <div className="mx-auto flex max-w-5xl items-center gap-6 px-4 py-3">
            <span className="font-display text-md font-semibold tracking-tight">{messages.appName}</span>
            <nav aria-label="Main" className="flex gap-4 text-sm">
              <Link className="text-text-secondary hover:text-text-primary" href="/approvals">
                {messages.nav.approvals}
              </Link>
              <Link className="text-text-secondary hover:text-text-primary" href="/owner">
                {messages.nav.owner}
              </Link>
            </nav>
          </div>
        </header>
        <main id="main" className="mx-auto max-w-5xl px-4 py-8">
          {children}
        </main>
      </body>
    </html>
  );
}

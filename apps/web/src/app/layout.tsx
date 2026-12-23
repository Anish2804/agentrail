import type { Metadata } from "next";
import { headers } from "next/headers";
import type { ReactNode } from "react";
import { AppShell } from "../components/AppShell";
import { IndexProvider } from "../components/IndexProvider";
import { messages } from "../lib/messages";
import { THEME_SCRIPT } from "../lib/theme";
import "./globals.css";

export const metadata: Metadata = {
  title: { default: messages.appName, template: `%s · ${messages.appName}` },
  description: messages.description,
  robots: { index: false, follow: false },
};

export default async function RootLayout({ children }: { children: ReactNode }) {
  // reading the request also makes every page render per request, which the nonce needs (ADR-059)
  const nonce = (await headers()).get("x-nonce") ?? undefined;
  return (
    // the theme script sets data-theme before React runs
    <html lang="en" suppressHydrationWarning>
      <head>
        <script nonce={nonce} dangerouslySetInnerHTML={{ __html: THEME_SCRIPT }} />
      </head>
      <body className="bg-bg-canvas text-text-primary">
        <a
          href="#main"
          className="sr-only focus:not-sr-only focus:absolute focus:top-2 focus:left-2 focus:z-10 focus:rounded-sm focus:bg-bg-surface-2 focus:p-2"
        >
          {messages.skip}
        </a>
        <IndexProvider>
          <AppShell>{children}</AppShell>
        </IndexProvider>
      </body>
    </html>
  );
}

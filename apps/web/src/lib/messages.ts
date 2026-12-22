/** English message catalog (DESIGN_SYSTEM.md section 9: plain words, name the decider, say what to do next). */
export const messages = {
  appName: "AgentRail Console",
  description: "Accounts, limits, payments and compute jobs of AI agents, live from the chain.",
  skip: "Skip to content",
  nav: {
    label: "Main",
    overview: "Overview",
    approvals: "Approvals",
    accounts: "Accounts",
    payments: "Payments",
    jobs: "Compute jobs",
    providers: "Providers",
    demo: "Guided demo",
    arena: "Attack arena",
    theater: "Compute theater",
    start: "New account",
    owner: "Owner passkey",
    designSystem: "Design system",
  },
  theme: { label: "Theme", system: "System", dark: "Dark", light: "Light" },
  networks: { 31337: "Local Anvil", 84532: "Base Sepolia (testnet)" } as Readonly<Record<number, string>>,
  live: {
    connecting: "Connecting",
    live: "Live",
    behind: "Catching up",
    offline: "Offline",
    block: "block",
    rollback: "The chain replaced recent blocks. What they contained was removed from these pages.",
  },
  common: {
    retry: "Try again",
    loading: "Loading",
    details: "Technical details",
    showMore: "Show more",
    newest: "Showing the newest 200.",
    unknownToken: "base units",
    unreadable: "couldn't be read",
    asOf: "From the indexer at block",
    fromChain: "Read from the chain at block",
  },
  overview: {
    title: "Overview",
    subtitle: "Everything your agents and their compute providers do on-chain, as it happens.",
    feed: "Live activity",
    empty: "Nothing has happened yet.",
    emptyHint:
      "Payments, agent keys, compute jobs and kill-switch changes show up here as they are confirmed.",
  },
  palette: {
    open: "Search or run a command",
    label: "Command palette",
    placeholder: "Search pages, accounts and actions",
    none: "Nothing matches.",
    goTo: "Go to",
    account: "Account",
    openAddress: "Open account",
    theme: "Theme",
  },
  errors: {
    rpc_unreachable: "The chain's RPC node is not reachable.",
    indexer_unreachable: "The indexer is not reachable. Start it with `make up-indexer`.",
    indexer_not_ready: "The indexer has not indexed anything yet. It should catch up in a moment.",
    indexer_error: "The indexer gave an answer the console can't use.",
    not_indexed: "Not found. It may not exist on this chain, or a chain reorganization removed it.",
    not_found_here: "Not found.",
    bad_query: "That request isn't valid.",
    invalid_account: "That isn't a valid address.",
    not_a_token: "That address isn't a token.",
    facilitator_unreachable: "The x402 facilitator is not reachable. Start it with `make console-up`.",
    facilitator_error: "The facilitator gave an answer the console can't use.",
    payments_not_enabled: "The facilitator's payment list is off (no operator token). Run `make console-up`.",
    page_crashed: "This page stopped working. Nothing was sent. Try again, or open another page.",
    generic: "Something went wrong.",
  },
  copy: {
    copy: "Copy",
    copied: "Copied",
  },
} as const;

const known: Record<string, string> = { ...messages.errors };

/** `messages-pages.ts` adds the errors that only its pages can meet. */
export function addErrors(more: Readonly<Record<string, string>>): void {
  Object.assign(known, more);
}

export function errorMessage(code: string): string {
  return Object.hasOwn(known, code) ? (known[code] ?? "") : `${messages.errors.generic} (${code})`;
}

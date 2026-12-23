import type { IndexedEvent } from "./index-types";

/** Plain-English line for an on-chain event (DESIGN_SYSTEM.md section 9). Pure: only what the event itself says. */
export type Tone = "allow" | "block" | "pending" | "info";

export interface Description {
  readonly tone: Tone;
  readonly title: string;
  /** Base units, and where its token is known from (a token or a marketplace address). */
  readonly amount: { readonly value: string; readonly of: string } | null;
  readonly parties: readonly { readonly label: string; readonly address: string }[];
  readonly href: string | null;
}

type Args = IndexedEvent["args"];
const text = (a: Args, k: string): string => (typeof a[k] === "string" ? a[k] : "");
const yes = (a: Args, k: string): boolean => a[k] === true;

type Rule = (
  a: Args,
  e: IndexedEvent,
) => {
  tone?: Tone;
  title: string;
  amount?: string;
  token?: string;
  parties?: readonly (readonly [string, string])[];
};

const RULES: Readonly<Record<string, Rule>> = {
  "ComputeMarketplace.JobCreated": () => ({
    title: "Compute job bought, price held in escrow",
    amount: "price",
    parties: [
      ["buyer", "buyer"],
      ["provider", "provider"],
    ],
  }),
  "ComputeMarketplace.ReceiptSubmitted": () => ({ title: "Provider delivered a signed result" }),
  "ComputeMarketplace.JobFinalized": () => ({
    tone: "allow",
    title: "Provider paid for the job",
    amount: "providerAmount",
  }),
  "ComputeMarketplace.JobReclaimed": () => ({
    tone: "pending",
    title: "Buyer refunded: no result in time",
    amount: "refund",
  }),
  "ComputeMarketplace.Challenged": () => ({
    tone: "pending",
    title: "Result challenged with a bond",
    amount: "bond",
    parties: [["challenger", "challenger"]],
  }),
  "ComputeMarketplace.ChallengeResolved": (a) =>
    yes(a, "providerHonest")
      ? { tone: "allow", title: "Verifiers confirmed the result: challenge rejected" }
      : { tone: "block", title: "Verifiers proved the result wrong" },
  "ComputeMarketplace.ChallengeExpired": () => ({ title: "Challenge ended without a verdict" }),
  "ComputeMarketplace.ProviderSlashed": () => ({
    tone: "block",
    title: "Provider slashed",
    amount: "amount",
    parties: [["provider", "provider"]],
  }),
  "ComputeMarketplace.ProviderRegistered": () => ({
    title: "Provider joined with a stake",
    amount: "stake",
    parties: [["provider", "provider"]],
  }),
  "ComputeMarketplace.ActiveSet": (a) => ({
    tone: yes(a, "active") ? "allow" : "pending",
    title: yes(a, "active") ? "Provider is taking jobs" : "Provider stopped taking jobs",
    parties: [["provider", "provider"]],
  }),
  "ComputeMarketplace.PausedSet": (a) => ({
    tone: yes(a, "paused") ? "block" : "allow",
    title: yes(a, "paused") ? "Marketplace paused" : "Marketplace unpaused",
  }),
  "ComputeMarketplace.Claimed": () => ({
    title: "Credit withdrawn from the marketplace",
    amount: "amount",
    parties: [["account", "account"]],
  }),
  "AgentAccountFactory.AccountCreated": () => ({
    tone: "allow",
    title: "Account created",
    parties: [["account", "account"]],
  }),
  "AgentAccount.PausedSet": (a) => ({
    tone: yes(a, "paused") ? "block" : "allow",
    title: yes(a, "paused") ? "Kill switch on: account paused" : "Kill switch off: account unpaused",
  }),
  "AgentAccount.OwnerRecovered": () => ({
    tone: "pending",
    title: "Guardians replaced the owner passkey: account paused",
  }),
  "SessionKeyValidator.SessionEnabled": () => ({
    tone: "allow",
    title: "Agent key granted",
    parties: [
      ["account", "account"],
      ["agent key", "signer"],
    ],
  }),
  "SessionKeyValidator.SessionRevoked": () => ({
    tone: "block",
    title: "Agent key revoked",
    parties: [
      ["account", "account"],
      ["agent key", "signer"],
    ],
  }),
  "SessionKeyValidator.SessionSpend": () => ({
    title: "Counted against the agent key's daily limit",
    parties: [
      ["account", "account"],
      ["agent key", "signer"],
    ],
  }),
  "SpendGuardHook.CapSet": () => ({
    title: "Spending cap set",
    amount: "cap",
    token: "asset",
    parties: [["account", "account"]],
  }),
  "SpendGuardHook.Outflow": () => ({
    title: "Spending counted against the cap",
    amount: "amount",
    token: "asset",
    parties: [["account", "account"]],
  }),
  "Token.Transfer": () => ({
    title: "Token transfer",
    amount: "value",
    parties: [
      ["from", "from"],
      ["to", "to"],
    ],
  }),
  "EntryPoint.UserOperationEvent": (a) => ({
    tone: yes(a, "success") ? "allow" : "block",
    title: yes(a, "success") ? "Account operation confirmed" : "Account operation reverted",
    parties: [["account", "sender"]],
  }),
  "PasskeyValidator.PasskeySet": () => ({ title: "Owner passkey set", parties: [["account", "account"]] }),
};

/** "StakeAdded" -> "Stake added": for events without a sentence of their own. */
function words(name: string): string {
  const spaced = name.replace(/([a-z0-9])([A-Z])/g, "$1 $2").toLowerCase();
  return spaced.charAt(0).toUpperCase() + spaced.slice(1);
}

function link(e: IndexedEvent): string | null {
  const job = text(e.args, "jobId");
  if (e.contract === "ComputeMarketplace" && job !== "") return `/jobs/${e.address}/${job}`;
  if (e.contract === "AgentAccount") return `/accounts/${e.address}`;
  const account = text(e.args, "account");
  const owned = ["AgentAccountFactory", "SessionKeyValidator", "SpendGuardHook", "PasskeyValidator"];
  if (account !== "" && owned.includes(e.contract)) return `/accounts/${account}`;
  const sender = text(e.args, "sender");
  return e.contract === "EntryPoint" && sender !== "" ? `/accounts/${sender}` : null;
}

export function describe(e: IndexedEvent): Description {
  const key = `${e.contract}.${e.name}`;
  const d = RULES[key]?.(e.args, e) ?? { title: words(e.name) };
  const value = d.amount === undefined ? "" : text(e.args, d.amount);
  const of = d.token === undefined ? e.address : text(e.args, d.token);
  const parties = (d.parties ?? []).map(([label, k]) => ({ label, address: text(e.args, k) }));
  return {
    tone: d.tone ?? "info",
    title: d.title,
    amount: value === "" ? null : { value, of },
    parties: e.contract === "AgentAccount" ? [{ label: "account", address: e.address }] : parties,
    href: link(e),
  };
}

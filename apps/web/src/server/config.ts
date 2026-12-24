import { readFileSync } from "node:fs";
import { isAddress, type Address } from "viem";
import type { Modules } from "../lib/policy";

/** Console server settings (ADR-043, ADR-051). The operator token never leaves this process: the browser talks only
 *  to the console's own routes, which add it when they call the API or the facilitator. */
export interface ReadConfig {
  readonly rpcUrl: string;
  readonly indexerUrl: string;
  readonly bundlerUrl: string;
  readonly sponsorUrl: string;
  /** Path of a deployment JSON (`packages/contracts/deployments/<chain>.json`), or that JSON itself where the server has
   *  no such file (Vercel, ADR-065). Owner changes need it, reading does not. */
  readonly deployment: string | null;
  /** Local demo actions (test money, attack arena, demo buyer): off unless `AGENTRAIL_DEMO=1` (ADR-053). */
  readonly demo: { readonly buyerUrl: string; readonly token: string } | null;
  /** Host headers the console answers (DNS rebinding guard), e.g. `localhost:13000`. */
  readonly allowedHosts: readonly string[];
}

export interface ConsoleConfig extends ReadConfig {
  readonly apiUrl: string;
  readonly facilitatorUrl: string;
  readonly operatorToken: string;
}

export class ConfigError extends Error {
  override name = "ConfigError";
}

/** The contracts of one deployment, checked when it is read. */
export interface Deployment extends Modules {
  readonly chainId: number;
  readonly token: Address;
  /** Null: a deployment without the compute market. */
  readonly marketplace: Address | null;
}

export function parseDeployment(text: string): Deployment {
  const v = JSON.parse(text) as Record<string, unknown>;
  const at = (k: string): Address => {
    const a = v[k];
    if (typeof a !== "string" || !isAddress(a)) throw new ConfigError(`deployment: no ${k}`);
    return a;
  };
  if (typeof v.chainId !== "number") throw new ConfigError("deployment: no chainId");
  return {
    chainId: v.chainId,
    token: at("token"),
    marketplace: v.marketplace === undefined ? null : at("marketplace"),
    factory: at("factory"),
    passkeyValidator: at("passkeyValidator"),
    sessionValidator: at("sessionValidator"),
    spendGuardHook: at("spendGuardHook"),
  };
}

/** Read on every use: `make up-gasless` may redeploy while the console runs. */
export function loadDeployment(source: string | null): Deployment | null {
  if (source === null) return null;
  if (source.trimStart().startsWith("{")) return parseDeployment(source);
  let text;
  try {
    text = readFileSync(source, "utf8");
  } catch {
    return null;
  }
  return parseDeployment(text);
}

type Env = Readonly<Record<string, string | undefined>>;

const url = (v: string | undefined, fallback: string) => (v ?? fallback).replace(/\/+$/, "");

/** What the read-only pages (accounts, jobs, activity) need: no secret. */
export function loadReadConfig(env: Env = process.env): ReadConfig {
  return {
    rpcUrl: env.AGENTRAIL_RPC_URL ?? "http://127.0.0.1:18545",
    indexerUrl: url(env.AGENTRAIL_INDEXER_URL, "http://127.0.0.1:18050"),
    bundlerUrl: url(env.AGENTRAIL_BUNDLER_URL, "http://127.0.0.1:14337"),
    sponsorUrl: url(env.AGENTRAIL_SPONSOR_URL, "http://127.0.0.1:14338"),
    deployment: env.AGENTRAIL_DEPLOYMENT ?? null,
    demo:
      env.AGENTRAIL_DEMO === "1"
        ? {
            buyerUrl: url(env.AGENTRAIL_DEMO_BUYER_URL, "http://127.0.0.1:18060"),
            token: env.AGENTRAIL_DEMO_TOKEN ?? "",
          }
        : null,
    allowedHosts: (env.CONSOLE_ALLOWED_HOSTS ?? "localhost:13000,127.0.0.1:13000")
      .split(",")
      .map((h) => h.trim().toLowerCase())
      .filter((h) => h !== ""),
  };
}

export function loadConfig(env: Env = process.env): ConsoleConfig {
  const operatorToken = env.API_OPERATOR_TOKEN ?? "";
  if (operatorToken.length < 32) {
    throw new ConfigError(
      "API_OPERATOR_TOKEN is not set (>= 32 characters, the same token the API was started with)",
    );
  }
  return {
    ...loadReadConfig(env),
    apiUrl: url(env.AGENTRAIL_API_URL, "http://127.0.0.1:18000"),
    facilitatorUrl: url(env.AGENTRAIL_FACILITATOR_URL, "http://127.0.0.1:18402"),
    operatorToken,
  };
}

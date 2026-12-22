/** Console server settings (ADR-043, ADR-051). The operator token never leaves this process: the browser talks only
 *  to the console's own routes, which add it when they call the API or the facilitator. */
export interface ReadConfig {
  readonly rpcUrl: string;
  readonly indexerUrl: string;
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

type Env = Readonly<Record<string, string | undefined>>;

const url = (v: string | undefined, fallback: string) => (v ?? fallback).replace(/\/+$/, "");

/** What the read-only pages (accounts, jobs, activity) need: no secret. */
export function loadReadConfig(env: Env = process.env): ReadConfig {
  return {
    rpcUrl: env.AGENTRAIL_RPC_URL ?? "http://127.0.0.1:18545",
    indexerUrl: url(env.AGENTRAIL_INDEXER_URL, "http://127.0.0.1:18050"),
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

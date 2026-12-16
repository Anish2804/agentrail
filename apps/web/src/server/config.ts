/** Console server settings (ADR-043). The operator token never leaves this process: the browser talks only to the
 *  console's own routes, which add it when they call the API. */
export interface ConsoleConfig {
  readonly apiUrl: string;
  readonly operatorToken: string;
  readonly rpcUrl: string;
  /** Host headers the console answers (DNS rebinding guard), e.g. `localhost:13000`. */
  readonly allowedHosts: readonly string[];
}

export class ConfigError extends Error {
  override name = "ConfigError";
}

export function loadConfig(env: Readonly<Record<string, string | undefined>> = process.env): ConsoleConfig {
  const operatorToken = env.API_OPERATOR_TOKEN ?? "";
  if (operatorToken.length < 32) {
    throw new ConfigError(
      "API_OPERATOR_TOKEN is not set (>= 32 characters, the same token the API was started with)",
    );
  }
  const hosts = (env.CONSOLE_ALLOWED_HOSTS ?? "localhost:13000,127.0.0.1:13000")
    .split(",")
    .map((h) => h.trim().toLowerCase())
    .filter((h) => h !== "");
  return {
    apiUrl: (env.AGENTRAIL_API_URL ?? "http://127.0.0.1:18000").replace(/\/+$/, ""),
    operatorToken,
    rpcUrl: env.AGENTRAIL_RPC_URL ?? "http://127.0.0.1:18545",
    allowedHosts: hosts,
  };
}

import { ChainReader } from "./chain";
import { loadConfig, loadReadConfig, type ConsoleConfig, type ReadConfig } from "./config";
import { guard } from "./guard";
import { fail } from "./respond";

let read: { config: ReadConfig; chain: ChainReader } | undefined;
let full: { config: ConsoleConfig; chain: ChainReader } | undefined;

/** Lazily built per server process (config errors surface on the first request, not at build time). */
export function readContext(): { config: ReadConfig; chain: ChainReader } {
  if (read === undefined) {
    const config = loadReadConfig();
    read = { config, chain: new ChainReader(config.rpcUrl) };
  }
  return read;
}

export function context(): { config: ConsoleConfig; chain: ChainReader } {
  full ??= { config: loadConfig(), chain: readContext().chain };
  return full;
}

/** Guard for read-only routes: the context, or the refusal to return. */
export function guardedRead(req: Request): ReturnType<typeof readContext> | Response {
  const ctx = readContext();
  const g = guard(req, ctx.config.allowedHosts, false);
  return g.ok ? ctx : fail(g.status, g.reason);
}

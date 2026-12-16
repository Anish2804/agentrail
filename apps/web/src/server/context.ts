import { ChainReader } from "./chain";
import { loadConfig, type ConsoleConfig } from "./config";

let ctx: { config: ConsoleConfig; chain: ChainReader } | undefined;

/** Lazily built per server process (config errors surface on the first request, not at build time). */
export function context(): { config: ConsoleConfig; chain: ChainReader } {
  if (ctx === undefined) {
    const config = loadConfig();
    ctx = { config, chain: new ChainReader(config.rpcUrl) };
  }
  return ctx;
}

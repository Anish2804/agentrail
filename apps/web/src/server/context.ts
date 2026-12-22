import { ChainReader } from "./chain";
import {
  loadConfig,
  loadDeployment,
  loadReadConfig,
  type Deployment,
  type ConsoleConfig,
  type ReadConfig,
} from "./config";
import { Demo } from "./demo";
import { guard } from "./guard";
import { WireError } from "../lib/wire";
import { OpError, OwnerOps } from "./ops";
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

/** The deployment the console may change accounts of, or the refusal: missing, or for another chain than the RPC's. */
export async function deployment(ctx: ReturnType<typeof readContext>): Promise<Deployment | Response> {
  let d;
  try {
    d = loadDeployment(ctx.config.deploymentPath);
  } catch {
    return fail(500, "no_deployment");
  }
  if (d === null) return fail(500, "no_deployment");
  try {
    return (await ctx.chain.getChainId()) === d.chainId ? d : fail(500, "wrong_chain");
  } catch {
    return fail(502, "rpc_unreachable");
  }
}

/** Runs an owner-operation route: guard, deployment, and the refusals as stable codes. */
export async function ownerRoute(
  req: Request,
  mutating: boolean,
  run: (ops: OwnerOps) => Promise<Response>,
): Promise<Response> {
  const ctx = readContext();
  const g = guard(req, ctx.config.allowedHosts, mutating);
  if (!g.ok) return fail(g.status, g.reason);
  const d = await deployment(ctx);
  if (d instanceof Response) return d;
  try {
    return await run(
      new OwnerOps(ctx.chain.client, d.chainId, d, ctx.config.bundlerUrl, ctx.config.sponsorUrl),
    );
  } catch (e) {
    if (e instanceof OpError) return fail(e.status, e.code, e.detail);
    if (e instanceof WireError || e instanceof SyntaxError) return fail(400, "bad_operation");
    return fail(502, "rpc_unreachable");
  }
}

/** Runs a local demo route: guard, demo mode on, a deployment on Anvil. */
export async function demoRoute(
  req: Request,
  mutating: boolean,
  run: (demo: Demo, d: Deployment, ctx: ReturnType<typeof readContext>) => Promise<Response>,
): Promise<Response> {
  const ctx = readContext();
  const g = guard(req, ctx.config.allowedHosts, mutating);
  if (!g.ok) return fail(g.status, g.reason);
  if (ctx.config.demo === null) return fail(404, "demo_off");
  const d = await deployment(ctx);
  if (d instanceof Response) return d;
  try {
    const demo = await Demo.open(ctx.chain.client, ctx.config.rpcUrl, d);
    return demo === null ? fail(404, "demo_off") : await run(demo, d, ctx);
  } catch (e) {
    if (e instanceof WireError || e instanceof SyntaxError) return fail(400, "bad_operation");
    return fail(502, "rpc_unreachable");
  }
}

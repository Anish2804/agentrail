import { context } from "../../../server/context";
import { guard } from "../../../server/guard";
import { fail, json } from "../../../server/respond";
import type { PendingResponse } from "../../../lib/types";
import { parsePendingList, WireError } from "../../../lib/wire";

export const dynamic = "force-dynamic";

/** Pending approval requests from the API, with what the chain says about each account and asset. */
export async function GET(req: Request): Promise<Response> {
  let ctx;
  try {
    ctx = context();
  } catch (e) {
    return fail(500, e instanceof Error ? e.message : "console_misconfigured");
  }
  const g = guard(req, ctx.config.allowedHosts, false);
  if (!g.ok) return fail(g.status, g.reason);

  let res: Response;
  try {
    res = await fetch(`${ctx.config.apiUrl}/v1/approvals`, {
      headers: { authorization: `Bearer ${ctx.config.operatorToken}` },
      cache: "no-store",
      signal: AbortSignal.timeout(5_000),
    });
  } catch {
    return fail(502, "api_unreachable");
  }
  if (res.status === 401) return fail(502, "operator_token_rejected");
  if (res.status === 404) return fail(502, "approvals_not_enabled");
  if (!res.ok) return fail(502, "api_error");

  let requests;
  try {
    requests = parsePendingList(await res.json());
  } catch (e) {
    return fail(502, e instanceof WireError ? `api_bad_response: ${e.message}` : "api_bad_response");
  }
  try {
    const chainId = await ctx.chain.getChainId();
    const pending = await Promise.all(
      requests.map(async (request) => ({
        request,
        chain: await ctx.chain.facts(request.account, request.asset),
      })),
    );
    const body: PendingResponse = { chainId, pending };
    return json(body);
  } catch {
    return fail(502, "rpc_unreachable");
  }
}

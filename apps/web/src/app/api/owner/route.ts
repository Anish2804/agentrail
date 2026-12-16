import { isAddress } from "viem";
import { context } from "../../../server/context";
import { guard } from "../../../server/guard";
import { fail, json } from "../../../server/respond";

export const dynamic = "force-dynamic";

/** The account's current owner passkey, read from its owner validator (to confirm a rotation worked). */
export async function GET(req: Request): Promise<Response> {
  let ctx;
  try {
    ctx = context();
  } catch (e) {
    return fail(500, e instanceof Error ? e.message : "console_misconfigured");
  }
  const g = guard(req, ctx.config.allowedHosts, false);
  if (!g.ok) return fail(g.status, g.reason);
  const account = new URL(req.url).searchParams.get("account") ?? "";
  if (!isAddress(account, { strict: false })) return fail(400, "invalid_account");
  try {
    const owner = await ctx.chain.owner(account);
    return owner === null ? fail(404, "not_an_agentrail_account") : json(owner);
  } catch {
    return fail(502, "rpc_unreachable");
  }
}

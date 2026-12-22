import { isAddress } from "viem";
import { deployment, guardedRead } from "../../../../../server/context";
import { fail, json } from "../../../../../server/respond";

export const dynamic = "force-dynamic";

/** What the owner can change, from the chain alone: the kill switch must work while the indexer is down. */
export async function GET(
  req: Request,
  { params }: { params: Promise<{ address: string }> },
): Promise<Response> {
  const ctx = guardedRead(req);
  if (ctx instanceof Response) return ctx;
  const { address } = await params;
  if (!isAddress(address, { strict: false })) return fail(400, "invalid_account");
  const d = await deployment(ctx);
  if (d instanceof Response) return d;
  try {
    const admin = await ctx.chain.admin(address, d);
    return admin === null ? fail(404, "not_managed") : json(admin);
  } catch {
    return fail(502, "rpc_unreachable");
  }
}

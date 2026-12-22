import { isAddress } from "viem";
import { parseAccount } from "../../../../../lib/index-wire";
import { deployment, guardedRead } from "../../../../../server/context";
import { askIndexer } from "../../../../../server/indexer";
import { fail, json } from "../../../../../server/respond";

export const dynamic = "force-dynamic";

/** Whom each agent key may pay and what it may call. */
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
  const res = await askIndexer(ctx.config, `/v1/accounts/${address}`);
  if (!res.ok) return res;
  let account;
  try {
    account = parseAccount(await res.json());
  } catch {
    return fail(502, "indexer_error");
  }
  try {
    return json({ scopes: await ctx.chain.scopes(account, d) });
  } catch {
    return fail(502, "rpc_unreachable");
  }
}

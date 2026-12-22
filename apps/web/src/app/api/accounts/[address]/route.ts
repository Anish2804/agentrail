import { isAddress } from "viem";
import type { AccountResponse } from "../../../../lib/index-types";
import { parseAccount } from "../../../../lib/index-wire";
import { WireError } from "../../../../lib/wire";
import { guardedRead } from "../../../../server/context";
import { askIndexer } from "../../../../server/indexer";
import { fail, json } from "../../../../server/respond";

export const dynamic = "force-dynamic";

/** One account: its history from the indexer; pause state, balances and spending from the chain, now. */
export async function GET(
  req: Request,
  { params }: { params: Promise<{ address: string }> },
): Promise<Response> {
  const ctx = guardedRead(req);
  if (ctx instanceof Response) return ctx;
  const { address } = await params;
  if (!isAddress(address, { strict: false })) return fail(400, "invalid_account");
  const res = await askIndexer(ctx.config, `/v1/accounts/${address}`);
  if (!res.ok) return res;
  let account;
  try {
    account = parseAccount(await res.json());
  } catch (e) {
    return fail(502, e instanceof WireError ? `indexer_bad_response: ${e.message}` : "indexer_error");
  }
  try {
    const body: AccountResponse = { account, live: await ctx.chain.live(account) };
    return json(body);
  } catch {
    return fail(502, "rpc_unreachable");
  }
}

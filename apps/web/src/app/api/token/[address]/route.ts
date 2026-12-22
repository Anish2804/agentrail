import { isAddress } from "viem";
import { guardedRead } from "../../../../server/context";
import { fail, json } from "../../../../server/respond";

export const dynamic = "force-dynamic";

/** Symbol and decimals of a token, or of the token a marketplace is paid in. */
export async function GET(
  req: Request,
  { params }: { params: Promise<{ address: string }> },
): Promise<Response> {
  const ctx = guardedRead(req);
  if (ctx instanceof Response) return ctx;
  const { address } = await params;
  if (!isAddress(address, { strict: false })) return fail(400, "invalid_account");
  const token = await ctx.chain.tokenOf(address);
  return token === null ? fail(404, "not_a_token") : json(token);
}

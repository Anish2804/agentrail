import { isAddress } from "viem";
import { demoRoute } from "../../../../server/context";
import { fail, json } from "../../../../server/respond";

export const dynamic = "force-dynamic";

/** What the attacker can read about the account and its stolen key, all at one block. */
export function GET(req: Request): Promise<Response> {
  return demoRoute(req, false, async (demo, d, ctx) => {
    const q = new URL(req.url).searchParams;
    const [account, signer] = [q.get("account") ?? "", q.get("signer") ?? ""];
    if (!isAddress(account) || !isAddress(signer)) return fail(400, "bad_query");
    return json(await demo.state(account, signer, await ctx.chain.token(d)));
  });
}

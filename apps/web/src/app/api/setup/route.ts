import { encodePasskeyInitData } from "@agentrail/sdk";
import type { Hex } from "viem";
import { deployment, guardedRead } from "../../../server/context";
import { fail, json } from "../../../server/respond";

export const dynamic = "force-dynamic";

/** The account this passkey owns, or would own once created. */
export async function GET(req: Request): Promise<Response> {
  const ctx = guardedRead(req);
  if (ctx instanceof Response) return ctx;
  const q = new URL(req.url).searchParams;
  const [x, y, id] = [q.get("x") ?? "", q.get("y") ?? "", q.get("credential") ?? ""];
  if (![x, y].every((v) => /^0x[0-9a-f]{64}$/.test(v)) || !/^0x([0-9a-f]{2}){1,1023}$/.test(id))
    return fail(400, "bad_query");
  const d = await deployment(ctx);
  if (d instanceof Response) return d;
  try {
    return json(await ctx.chain.setup(encodePasskeyInitData(x as Hex, y as Hex, true, id as Hex), d));
  } catch {
    return fail(502, "rpc_unreachable");
  }
}
